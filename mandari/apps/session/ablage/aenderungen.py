# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Änderungsprotokoll der Ablage (Issue #154) und der Änderungsfeed der Schnittstelle (``api``).

Jede Änderung an einer Akte oder einem Dokument (Anlage) hinterlässt in derselben Transaktion einen Eintrag mit Art,
Kennung, Aktion und Zeitpunkt, nie Inhalte (``SessionAblageAenderung``). Die Einträge entstehen an den Modellen
(``signale.py``), damit jeder Weg zählt: Befehle, Fassungsdienst, Veröffentlichung der Niederschrift, Verwaltung.

**Reihenfolge:** Die Einträge eines Mandanten entstehen nacheinander (``_nacheinander``, Advisory-Sperre je Mandant
bis zum Ende der Transaktion). So vergibt die Datenbank ihre Folgenummern in der Reihenfolge des Festschreibens, und
ein Cursor rückt nie über einen Eintrag hinweg, der noch festgeschrieben wird (er fehlte dem Abnehmer sonst für
immer). Die Sperre nimmt erst der Eintrag selbst, am Ende der fachlichen Änderung; gleichzeitige Befehle eines
Mandanten warten nur dort aufeinander.

Der Feed gibt die Einträge eines Mandanten in ihrer Reihenfolge aus. Der Cursor ist opak und an den Mandanten gebunden
(``hub.api.changes.encode_cursor`` mit eigenem Abschnitt): Ein Cursor eines anderen Mandanten oder Feeds gilt nicht
(``CursorExpiredError``), ebenso einer, der älter als die Aufbewahrung von zwölf Monaten ist (``AUFBEWAHRUNG_TAGE``).
Einträge danach löscht ``aufraeumen`` (Verwaltungsbefehl ``ablage_feed_aufraeumen``, täglich); ein Abnehmer, der so
lange nicht gelesen hat, gleicht die Akten neu ab und liest den Feed ohne Cursor. Der Abnehmer liest danach Akte bzw. Dokument nach; Gelöschtes erfährt er als ``geloescht``.
Ein eigener Feed statt der Ereignisse der Drehscheibe, weil die Ablage Nichtöffentliches und Dokumente ohne Ratsbezug
enthält, die im kanonischen RIS-Modell nicht vorkommen, und weil er auch ohne ``SESSION_EVENTS`` gilt.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import timedelta
from typing import Final

from django.db import connection, transaction
from django.utils import timezone

from apps.session.models import SessionAblageAenderung, SessionTenant
from hub.api import changes

#: Abschnitt der Cursor dieses Feeds (``changes.encode_cursor``)
EPOCH: Final = "ablage"
DEFAULT_LIMIT: Final = 100
MAX_LIMIT: Final = 1000
#: Gültigkeit eines Cursors; Einträge bleiben einen Tag länger, damit ein gültiger Cursor nichts verpasst
AUFBEWAHRUNG_TAGE: Final = 365

AKTE: Final = SessionAblageAenderung.AKTE
DOKUMENT: Final = SessionAblageAenderung.DOKUMENT
GEAENDERT: Final = SessionAblageAenderung.GEAENDERT
GELOESCHT: Final = SessionAblageAenderung.GELOESCHT


def vermerken(tenant_id: uuid.UUID, art: str, objekt: uuid.UUID, aktion: str = GEAENDERT) -> None:
    """Eintrag ins Änderungsprotokoll (in der laufenden Transaktion, nach den übrigen Einträgen des Mandanten)."""
    with transaction.atomic():
        _nacheinander([tenant_id])
        SessionAblageAenderung.objects.create(tenant_id=tenant_id, art=art, objekt=objekt, aktion=aktion)


def vermerken_viele(eintraege: Iterable[tuple[uuid.UUID, str, uuid.UUID]], aktion: str = GEAENDERT) -> int:
    """Viele Einträge ``(Mandant, Art, Objekt)`` auf einmal (Bestand, Aktenplan); liefert ihre Zahl."""
    zeilen = [
        SessionAblageAenderung(tenant_id=tenant_id, art=art, objekt=objekt, aktion=aktion)
        for tenant_id, art, objekt in eintraege
    ]
    if not zeilen:
        return 0
    with transaction.atomic():
        _nacheinander({zeile.tenant_id for zeile in zeilen})
        SessionAblageAenderung.objects.bulk_create(zeilen, batch_size=2000)
    return len(zeilen)


def _nacheinander(mandanten: Iterable[uuid.UUID]) -> None:
    """
    Einträge je Mandant nacheinander, bis die Transaktion endet (``pg_advisory_xact_lock``; mehrere Mandanten in fester
    Reihenfolge, damit sich zwei Läufe nicht gegenseitig sperren). Nur PostgreSQL; SQLite (Tests) schreibt ohnehin
    nacheinander.
    """
    if connection.vendor != "postgresql":
        return
    with connection.cursor() as cursor:
        for kennung in sorted(_sperrkennung(mandant) for mandant in set(mandanten)):
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [kennung])


def _sperrkennung(mandant: uuid.UUID) -> int:
    """Schlüssel der Advisory-Sperre (64 Bit mit Vorzeichen wie ``bigint``)."""
    kennung = hashlib.blake2b(f"session.ablage.aenderung:{mandant}".encode(), digest_size=8).digest()
    return int.from_bytes(kennung, "big", signed=True)


@dataclass(frozen=True)
class Eintrag:
    cursor: str
    art: str
    objekt: uuid.UUID
    aktion: str
    zeitpunkt: object


@dataclass(frozen=True)
class Seite:
    eintraege: list[Eintrag]
    cursor: str
    weitere: bool


def cursor_fuer(tenant: SessionTenant, folgenummer: int) -> str:
    return changes.encode_cursor(tenant.pk, folgenummer, timezone.localdate(), EPOCH)


def lesen(tenant: SessionTenant, *, after: str | None, limit: int = DEFAULT_LIMIT) -> Seite:
    """
    Höchstens ``limit`` Einträge hinter ``after`` (ohne: ab dem ersten). Wirft ``hub.api.http.BadRequestError`` für
    keinen Cursor und ``hub.api.changes.CursorExpiredError`` für einen fremden.
    """
    ab = 0
    if after:
        cursor = changes.decode_cursor(tenant.pk, after, EPOCH)
        if (timezone.localdate() - cursor.day).days > AUFBEWAHRUNG_TAGE:
            raise changes.CursorExpiredError
        ab = cursor.seq
    limit = max(1, min(int(limit), MAX_LIMIT))
    zeilen = _zeilen(tenant, ab, limit)
    # Der zuletzt gelesene Eintrag ist schon aufgeräumt: Dahinter kann ungelesen etwas fehlen (ein Abnehmer, der einen
    # Rückstand seitenweise liest, hat einen frischen Cursor auf alte Einträge), also Neuabgleich. Geprüft nach dem
    # Lesen der Seite: Aufgeräumt wird nach Alter, ein gelöschter ungelesener Eintrag nimmt den älteren zuletzt
    # gelesenen mit; so fällt auch ein Aufräumen auf, das gleichzeitig läuft
    if ab and not SessionAblageAenderung.objects.filter(tenant=tenant, id=ab).exists():
        raise changes.CursorExpiredError
    weitere = len(zeilen) > limit
    zeilen = zeilen[:limit]
    eintraege = [
        Eintrag(
            cursor=cursor_fuer(tenant, zeile.id),
            art=zeile.art,
            objekt=zeile.objekt,
            aktion=zeile.aktion,
            zeitpunkt=zeile.zeitpunkt,
        )
        for zeile in zeilen
    ]
    stand = eintraege[-1].cursor if eintraege else (after or cursor_fuer(tenant, 0))
    return Seite(eintraege=eintraege, cursor=stand, weitere=weitere)


def _zeilen(tenant: SessionTenant, ab: int, limit: int) -> list[SessionAblageAenderung]:
    """Höchstens ``limit + 1`` Einträge hinter der Folgenummer ``ab`` (der letzte zeigt nur, ob es weitere gibt)."""
    return list(SessionAblageAenderung.objects.filter(tenant=tenant, id__gt=ab).order_by("id")[: limit + 1])


def aufraeumen() -> int:
    """
    Einträge löschen, die älter als die Aufbewahrung (und einen Tag) sind; liefert ihre Zahl.

    Je Mandant nur ein lückenloser Anfang nach Folgenummer: Zeitpunkt und Folgenummer können sich bei gleichzeitigem
    Schreiben überholen. Ein alter Eintrag hinter einem jüngeren bleibt, bis auch der alt ist. So nimmt jeder
    gelöschte ungelesene Eintrag den zuletzt gelesenen mit, und ``lesen`` erkennt die Lücke (410).
    """
    grenze = timezone.now() - timedelta(days=AUFBEWAHRUNG_TAGE + 1)
    alt = SessionAblageAenderung.objects.filter(zeitpunkt__lt=grenze)
    geloescht = 0
    for tenant_id in alt.values_list("tenant_id", flat=True).distinct():
        auswahl = alt.filter(tenant_id=tenant_id)
        erster_bleibender = (
            SessionAblageAenderung.objects.filter(tenant_id=tenant_id, zeitpunkt__gte=grenze)
            .order_by("id")
            .values_list("id", flat=True)
            .first()
        )
        if erster_bleibender is not None:
            auswahl = auswahl.filter(id__lt=erster_bleibender)
        anzahl, _ = auswahl.delete()
        geloescht += anzahl
    return geloescht
