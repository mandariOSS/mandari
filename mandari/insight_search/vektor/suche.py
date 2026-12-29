# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Suche nach Bedeutung für die hybride Suche und „Ähnliche Vorgänge“ (Issue #1694).

``bedeutung`` liefert die nächsten Abschnitte zu einer Suchanfrage als Treffer, die der Suchdienst wie einen weiteren
Index in seine Rangfusion nimmt (``insight_core.services.search_service``, Reciprocal Rank Fusion): Ein Vorgang, den
die Wörter und die Bedeutung finden, steigt; einer, den nur die Bedeutung findet („Radwege an Schulen“ →
„Sichere Schulwege für den Fahrradverkehr“), kommt dazu. Sichtbarkeit und Kommune filtern in derselben Abfrage
(``speicher.suche``).

Ein Tagesordnungspunkt (eigener Abschnitt) zählt für seine Sitzung: Die Suche zeigt die Sitzung mit dem
Punkt als Ausschnitt und springt zu ihm (``tagesordnungspunkte``).

``aehnliche_vorgaenge`` sucht zur mittleren Richtung eines Vorgangs (Titel und erste Abschnitte) die nächsten
anderen Vorgänge derselben Kommunen; ein Tagesordnungspunkt zählt für seine Vorlage, Punkte ohne Vorlage liefert
``aehnliche`` getrennt. Ob beides gilt, entscheidet in einer Kommune mit eigenem Portal dessen Schalter (Epic #2040),
sonst ``SUCHE_HYBRID`` (``aktiv``). Ohne pgvector bleibt alles bei Wörtern.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable, Mapping, Sequence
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
#: Höchstens so viele ähnliche Tagesordnungspunkte ohne Vorlage
AEHNLICHE_PUNKTE: Final = 3


def verfuegbar() -> bool:
    """pgvector eingerichtet (ohne Blick auf den Schalter)?"""
    try:
        return speicher.verfuegbar()
    except DatabaseError:
        return False


def aktiv(body_ids: Sequence[object] | None = None, vorgabe: bool | None = None) -> bool:
    """
    Sucht eine Suche in diesen Kommunen auch nach Bedeutung (und ist pgvector eingerichtet)?

    In genau einer Kommune mit freigeschaltetem Portal entscheidet dessen Schalter, an wie aus; sonst
    ``SUCHE_HYBRID``, auch über mehrere Kommunen hinweg. ``vorgabe`` geht beidem vor: der Schalter eines Portals in der
    Vorschau (``insight_core.portal.bedeutung_der_vorschau``).
    """
    an = vorgabe if vorgabe is not None else _schalter_der_kommune(body_ids)
    return (settings.SUCHE_HYBRID == "aktiv" if an is None else an) and verfuegbar()


def _schalter_der_kommune(body_ids: Sequence[object] | None) -> bool | None:
    if body_ids is None or len(body_ids) != 1:
        return None
    from insight_core.kommunenportal import sucht_nach_bedeutung

    return sucht_nach_bedeutung(body_ids[0])


@dataclass(frozen=True)
class Treffer:
    """
    Gruppe eines Abschnitts (``paper``, ``meeting``, ``file``) mit Kennung, Abstand und Fundstelle: Datei mit Spanne
    oder Tagesordnungspunkt (``top_id``, Gruppe ist seine Sitzung).
    """

    kind: str
    key: str
    abstand: float
    datei_id: str | None
    anfang: int
    ende: int
    top_id: str | None = None


def _gruppe(fund: speicher.Fund) -> tuple[str, str]:
    if fund.art == "vorgang":
        return "paper", str(fund.objekt_id)
    if fund.art == "sitzung":
        return "meeting", str(fund.objekt_id)
    if fund.art == "top" and fund.sitzung_id is not None:
        # Ein Punkt gehört zu seiner Sitzung; seine Vorlage findet ihr eigener Abschnitt
        return "meeting", str(fund.sitzung_id)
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
        arten += ["sitzung", "top"]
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
            top_id=str(fund.objekt_id) if fund.art == "top" else None,
        )
    return list(gesehen.values())


def tagesordnungspunkte(kennungen: Iterable[str]) -> dict[str, dict[str, Any]]:
    """
    Gefundene Tagesordnungspunkte je Kennung (Nummer, Name, Sitzung, Vorlagen; ``search_projection.iter_agenda_items``)
    für Ausschnitt und Sprungmarke. Punkte, die inzwischen nichtöffentlich oder gelöscht sind, fehlen.
    """
    from insight_core.services.search_projection import iter_agenda_items

    gueltig: list[uuid.UUID] = []
    for kennung in dict.fromkeys(kennungen):
        try:
            gueltig.append(uuid.UUID(str(kennung)))
        except ValueError:
            continue
    return {str(k): dokument for k, dokument in iter_agenda_items(gueltig) if dokument is not None}


def top_auszug(punkt: Mapping[str, Any], laenge: int = 320) -> str:
    """Ausschnitt eines Tagesordnungspunkts: „TOP 5: Name · Vorlage V/0001/2026“."""
    from .abschnitte import bereinige

    nummer = str(punkt.get("number") or "").strip()
    text = bereinige(str(punkt.get("name") or ""))
    text = f"TOP {nummer}: {text}" if nummer else text
    aktenzeichen = [str(v.get("reference")) for v in punkt.get("papers") or [] if v.get("reference")]
    if aktenzeichen:
        text += " · Vorlage " + ", ".join(aktenzeichen[:3])
    return text if len(text) <= laenge else text[:laenge].rsplit(" ", 1)[0] + " …"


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


@dataclass(frozen=True)
class Aehnliche:
    """„Ähnliche Vorgänge“: Kennungen der Vorgänge und der Tagesordnungspunkte ohne Vorlage, ähnlichster zuerst."""

    vorgaenge: list[str]
    tagesordnungspunkte: list[str]


def aehnliche(
    vorgang_id: uuid.UUID, body_ids: Sequence[str] | None, limit: int = 5, vorgabe: bool | None = None
) -> Aehnliche:
    """
    Die ähnlichsten anderen Vorgänge (sichtbar, gleiche Kommunen) und bis zu ``AEHNLICHE_PUNKTE`` Tagesordnungspunkte
    ohne Vorlage (Berichte, Anfragen, Anregungen), einen Tag im Cache. Ein Punkt mit Vorlage zählt für die Vorlage.
    ``vorgabe`` wie bei ``aktiv``.
    """
    leer = Aehnliche(vorgaenge=[], tagesordnungspunkte=[])
    if not aktiv(body_ids, vorgabe):
        return leer
    kommunen = sorted(str(k) for k in body_ids) if body_ids is not None else None
    schluessel = f"vektor-aehnlich:2:{settings.VEKTOR_MODELL}:{vorgang_id}:{','.join(kommunen or ['*'])}:{limit}"
    gemerkt = cache.get(schluessel)
    if isinstance(gemerkt, dict):
        return Aehnliche(
            vorgaenge=[str(k) for k in gemerkt.get("vorgaenge", [])],
            tagesordnungspunkte=[str(k) for k in gemerkt.get("tagesordnungspunkte", [])],
        )
    try:
        schwerpunkt = speicher.schwerpunkt_des_vorgangs(vorgang_id)
        if schwerpunkt is None:
            return leer
        funde = speicher.suche(
            schwerpunkt,
            body_ids=kommunen,
            arten=["vorgang", "top", "datei"],
            ohne_vorgang=vorgang_id,
            limit=ABSCHNITTE,
            max_abstand=MAX_ABSTAND,
        )
    except DatabaseError as fehler:
        logger.warning("Ähnliche Vorgänge nicht ermittelbar: %s", type(fehler).__name__)
        return leer
    vorgaenge: list[str] = []
    punkte: list[str] = []
    # Punkte der Sitzungen, in denen der Vorgang selbst beraten wird, fehlen: Fehlt in der Quelle die Verknüpfung
    # zwischen Beratung und Punkt, wäre sonst der eigene Punkt des Vorgangs „ähnlich“ (erst bei Bedarf abgefragt)
    eigene_sitzungen: set[uuid.UUID] | None = None
    for fund in funde:
        kennung = str(fund.vorgang_id or "")
        if kennung:
            if kennung not in vorgaenge and len(vorgaenge) < limit:
                vorgaenge.append(kennung)
        elif fund.art == "top" and len(punkte) < AEHNLICHE_PUNKTE:
            if eigene_sitzungen is None:
                from insight_core.services.search_projection import meetings_of_paper

                eigene_sitzungen = meetings_of_paper(vorgang_id)
            if fund.sitzung_id not in eigene_sitzungen:
                punkte.append(str(fund.objekt_id))
        if len(vorgaenge) >= limit and len(punkte) >= AEHNLICHE_PUNKTE:
            break
    cache.set(schluessel, {"vorgaenge": vorgaenge, "tagesordnungspunkte": punkte}, AEHNLICHE_CACHE)
    return Aehnliche(vorgaenge=vorgaenge, tagesordnungspunkte=punkte)


def aehnliche_vorgaenge(
    vorgang_id: uuid.UUID, body_ids: Sequence[str] | None, limit: int = 5, vorgabe: bool | None = None
) -> list[str]:
    """Kennungen der ähnlichsten anderen Vorgänge (sichtbar, gleiche Kommunen), einen Tag im Cache (``aehnliche``)."""
    return aehnliche(vorgang_id, body_ids, limit, vorgabe).vorgaenge
