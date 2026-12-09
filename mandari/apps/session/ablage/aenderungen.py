# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Änderungsprotokoll der Ablage (Issue #154) und der Änderungsfeed der Schnittstelle (``api``).

Jede Änderung an einer Akte oder einem Dokument (Anlage) hinterlässt in derselben Transaktion einen Eintrag mit Art,
Kennung, Aktion und Zeitpunkt, nie Inhalte (``SessionAblageAenderung``). Die Einträge entstehen an den Modellen
(``signale.py``), damit jeder Weg zählt: Befehle, Fassungsdienst, Veröffentlichung der Niederschrift, Verwaltung.

Der Feed gibt die Einträge eines Mandanten in ihrer Reihenfolge aus. Der Cursor ist opak und an den Mandanten gebunden
(``hub.api.changes.encode_cursor`` mit eigenem Abschnitt): Ein Cursor eines anderen Mandanten oder Feeds gilt nicht
(``CursorExpiredError``), ebenso einer, der älter als die Aufbewahrung von zwölf Monaten ist (``AUFBEWAHRUNG_TAGE``).
Einträge danach löscht ``aufraeumen`` (Verwaltungsbefehl ``ablage_feed_aufraeumen``, täglich); ein Abnehmer, der so
lange nicht gelesen hat, gleicht die Akten neu ab und liest den Feed ohne Cursor. Der Abnehmer liest danach Akte bzw. Dokument nach; Gelöschtes erfährt er als ``geloescht``.
Ein eigener Feed statt der Ereignisse der Drehscheibe, weil die Ablage Nichtöffentliches und Dokumente ohne Ratsbezug
enthält, die im kanonischen RIS-Modell nicht vorkommen, und weil er auch ohne ``SESSION_EVENTS`` gilt.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Final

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
    """Eintrag ins Änderungsprotokoll (in der laufenden Transaktion)."""
    SessionAblageAenderung.objects.create(tenant_id=tenant_id, art=art, objekt=objekt, aktion=aktion)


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
    zeilen = list(SessionAblageAenderung.objects.filter(tenant=tenant, id__gt=ab).order_by("id")[: limit + 1])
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


def aufraeumen() -> int:
    """Einträge löschen, die älter als die Aufbewahrung (und einen Tag) sind; liefert ihre Zahl."""
    grenze = timezone.now() - timedelta(days=AUFBEWAHRUNG_TAGE + 1)
    geloescht, _ = SessionAblageAenderung.objects.filter(zeitpunkt__lt=grenze).delete()
    return int(geloescht)
