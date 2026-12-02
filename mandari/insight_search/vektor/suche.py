# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Suche nach Bedeutung für die hybride Suche und „Ähnliche Vorgänge“ (Issue #1694).

``bedeutung`` liefert die nächsten Abschnitte zu einer Suchanfrage als Treffer, die der Suchdienst wie einen weiteren
Index in seine Rangfusion nimmt (``insight_core.services.search_service``, Reciprocal Rank Fusion): Ein Vorgang, den
die Wörter und die Bedeutung finden, steigt; einer, den nur die Bedeutung findet („Radwege an Schulen“ →
„Sichere Schulwege für den Fahrradverkehr“), kommt dazu. Sichtbarkeit und Kommune filtern in derselben Abfrage
(``speicher.suche``).

``aehnliche_vorgaenge`` sucht zur mittleren Richtung eines Vorgangs (Titel und erste Abschnitte) die nächsten
anderen Vorgänge derselben Kommunen. Beides ist aus, solange ``SUCHE_HYBRID`` nicht ``aktiv`` ist oder pgvector fehlt;
dann bleibt alles bei Wörtern.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Final

from django.conf import settings
from django.core.cache import cache
from django.db import DatabaseError

from . import einbettung, speicher

logger = logging.getLogger(__name__)

#: Höchstens so viele Abschnitte je Anfrage; daraus entstehen meist 20 bis 60 Gruppen
ABSCHNITTE: Final = 150
#: Kosinus-Abstand, bis zu dem ein Abschnitt als Treffer zählt: Ähnlichkeit ab 0,4. Gemessen mit bge-m3 (ADR): Die
#: erwarteten Treffer liegen im unteren Zehntel bei 0,48; eine Grenze bei 0,45 kostete schon einen Pflichtfall
MAX_ABSTAND: Final = 0.6
#: „Ähnliche Vorgänge“ je Vorgang im Cache (Sekunden)
AEHNLICHE_CACHE: Final = 24 * 3600


def verfuegbar() -> bool:
    """pgvector eingerichtet (ohne Blick auf den Schalter)?"""
    try:
        return speicher.verfuegbar()
    except DatabaseError:
        return False


def aktiv() -> bool:
    """Hybride Suche eingeschaltet (``SUCHE_HYBRID``) und pgvector eingerichtet?"""
    return settings.SUCHE_HYBRID == "aktiv" and verfuegbar()


@dataclass(frozen=True)
class Treffer:
    """Gruppe eines Abschnitts (``paper``, ``meeting``, ``file``) mit Kennung, Abstand und Fundstelle."""

    kind: str
    key: str
    abstand: float
    datei_id: str | None
    anfang: int
    ende: int


def _gruppe(fund: speicher.Fund) -> tuple[str, str]:
    if fund.art == "vorgang":
        return "paper", str(fund.objekt_id)
    if fund.art == "sitzung":
        return "meeting", str(fund.objekt_id)
    if fund.vorgang_id is not None:
        return "paper", str(fund.vorgang_id)
    if fund.sitzung_id is not None:
        return "meeting", str(fund.sitzung_id)
    return "file", str(fund.objekt_id)


def arten_fuer(gewichte: dict[str, float] | Any) -> list[str]:
    """Arten der Abschnitte, die zu den Indizes mit Gewicht passen (Reiter der Suche)."""
    arten = []
    if float(gewichte.get("papers", 0) or 0) > 0:
        arten.append("vorgang")
    if float(gewichte.get("meetings", 0) or 0) > 0:
        arten.append("sitzung")
    if float(gewichte.get("files", 0) or 0) > 0:
        arten.append("datei")
    return arten


def bedeutung(
    query: str,
    *,
    body_ids: Sequence[str] | None,
    arten: Sequence[str],
    datum_von: str | None = None,
    datum_bis: str | None = None,
    organisation_id: uuid.UUID | None = None,
) -> list[Treffer]:
    """Treffer nach Bedeutung in Rangfolge, je Gruppe nur der beste Abschnitt; leer, wenn das nicht geht."""
    if not query.strip() or not arten or (body_ids is not None and not body_ids):
        return []
    vektor = einbettung.anfrage_vektor(query)
    if vektor is None:
        return []
    try:
        funde = speicher.suche(
            vektor,
            body_ids=body_ids,
            organisation_id=organisation_id,
            arten=arten,
            datum_von=datum_von,
            datum_bis=datum_bis,
            limit=ABSCHNITTE,
            max_abstand=MAX_ABSTAND,
        )
    except DatabaseError as fehler:
        logger.warning("Suche nach Bedeutung fehlgeschlagen, nur Wörter: %s", type(fehler).__name__)
        return []
    gesehen: dict[tuple[str, str], Treffer] = {}
    for fund in funde:
        kind, key = _gruppe(fund)
        if (kind, key) in gesehen:
            continue
        gesehen[(kind, key)] = Treffer(
            kind=kind,
            key=key,
            abstand=fund.abstand,
            datei_id=str(fund.objekt_id) if fund.art == "datei" else None,
            anfang=fund.anfang,
            ende=fund.ende,
        )
    return list(gesehen.values())


def auszuege(treffer: Iterable[Treffer], laenge: int = 320) -> dict[str, str]:
    """Fundstellen (bereinigter Anfang des Abschnitts) je Datei-Kennung, eine Abfrage für alle."""
    from insight_core.services.search_projection import file_text_spans

    from .abschnitte import bereinige

    spannen = {
        t.datei_id: (uuid.UUID(t.datei_id), t.anfang, t.ende) for t in treffer if t.datei_id and t.ende > t.anfang
    }
    if not spannen:
        return {}
    texte = file_text_spans(spannen.values())
    ergebnis: dict[str, str] = {}
    for datei_id, spanne in spannen.items():
        text = bereinige(texte.get(spanne, ""))
        if text:
            ergebnis[datei_id] = text if len(text) <= laenge else text[:laenge].rsplit(" ", 1)[0] + " …"
    return ergebnis


def aehnliche_vorgaenge(vorgang_id: uuid.UUID, body_ids: Sequence[str] | None, limit: int = 5) -> list[str]:
    """Kennungen der ähnlichsten anderen Vorgänge (sichtbar, gleiche Kommunen), einen Tag im Cache."""
    if not aktiv():
        return []
    kommunen = sorted(str(k) for k in body_ids) if body_ids is not None else None
    schluessel = f"vektor-aehnlich:{settings.VEKTOR_MODELL}:{vorgang_id}:{','.join(kommunen or ['*'])}:{limit}"
    gemerkt = cache.get(schluessel)
    if isinstance(gemerkt, list):
        return [str(k) for k in gemerkt]
    try:
        schwerpunkt = speicher.schwerpunkt_des_vorgangs(vorgang_id)
        if schwerpunkt is None:
            return []
        funde = speicher.suche(
            schwerpunkt,
            body_ids=kommunen,
            arten=["vorgang", "datei"],
            ohne_vorgang=vorgang_id,
            limit=ABSCHNITTE,
            max_abstand=MAX_ABSTAND,
        )
    except DatabaseError as fehler:
        logger.warning("Ähnliche Vorgänge nicht ermittelbar: %s", type(fehler).__name__)
        return []
    ergebnis: list[str] = []
    for fund in funde:
        kennung = str(fund.vorgang_id or "")
        if kennung and kennung not in ergebnis:
            ergebnis.append(kennung)
        if len(ergebnis) >= limit:
            break
    cache.set(schluessel, ergebnis, AEHNLICHE_CACHE)
    return ergebnis
