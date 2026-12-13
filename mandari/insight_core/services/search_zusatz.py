# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Felder der Abbildung 3 des Suchindex (Issue #940): Zeit, Stand, Gremien, Orte und Felder für Inhalte aus Session.

Nur für Indizes mit der Abbildung 3 (``insight_search.indices``): ``search_projection`` ergänzt die Dokumente der
Dokumentbauer (``search_documents``) je Abschnitt hier, mit wenigen Abfragen für den ganzen Abschnitt. Dokumente der
Abbildung 2 bleiben unverändert, damit der alte Index bis zur Umstellung genau so weiterläuft wie bisher.

- ``zeit``: Datum des Vorgangs, Beginn der Sitzung; bei Dateien das Datum der Sitzung, sonst das des Vorgangs.
- ``stand``: Ergebnis der letzten öffentlichen Beratung mit Ergebnis im festen Vokabular (``ergebnis.einordnen``:
  beschlossen, abgelehnt, kenntnis, vertagt, verwiesen, abgesetzt), ``sonstiges`` für ein Ergebnis außerhalb des
  Vokabulars, ``offen`` ohne Ergebnis. Bewusst ohne Bezug zum heutigen Tag (anders als der Satz ``paper_status``): Das
  Feld ändert sich nur, wenn sich ein Ergebnis ändert, und das meldet ein Ereignis (``abonnement.affected``).
  Dateien tragen den Stand ihres Vorgangs.
- ``gremium_ids``: Kennungen der Gremien wie ``organization_names`` (Vorgang: Gremien der Beratungen aus derselben
  Quelle; Sitzung: ihre Gremien; Datei: Gremien der Sitzung, die ihren Kontext stellt).
- ``orte``: Stadtteile über Namen: der Bezirk eines beratenden Bezirksgremiums („Bezirksvertretung Hiltrup“ →
  „Hiltrup“) und Ortsteile der Kommune, die der Titel nennt (``search_absicht.daten_der_kommune``, dieselbe Liste wie
  die Erkennung „Stadtteil“). Bei Vorgängen dazu Stadtteile über Flächen (``stadtteile.stadtteile_der_vorgaenge``,
  Ortsband über Flächen): Ein sichtbarer Ort des Vorgangs liegt in der Fläche, Sammelvorlagen ausgenommen. Heißt eine
  Fläche wie ein Ortsteil der Liste, steht dessen Schreibweise im Feld. Ändern sich die Orte, meldet das
  ``ris.paper.located`` (nur in Kommunen mit Flächen).
- ``quelle``, ``oeffentlich``, ``dokumentart``, ``mandant_id``, ``wahlperiode``: für Inhalte aus mandari Session
  vorgesehen (Vorlage, Tagesordnungspunkt, Niederschrift, Anlagentext je Körperschaft, Gremium und Wahlperiode). Das
  RIS schreibt ``ris``, wahr, die Art des Dokuments und lässt Mandant und Wahlperiode leer.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any, Final

from insight_search.indices import STAND_OFFEN, STAND_SONSTIGES
from insight_search.komposita import falte

from .stadtteile import stadtteile_der_vorgaenge

#: Dokumentart je Index (Feld ``dokumentart``)
DOKUMENTART: Final[Mapping[str, str]] = {
    "papers": "vorlage",
    "meetings": "sitzung",
    "files": "anlage",
    "persons": "person",
    "organizations": "gremium",
}
QUELLE_RIS: Final = "ris"
#: Längste Folge von Wörtern, in der ein Ortsteil im Titel stehen kann
_MAX_ORTSWOERTER: Final = 4


def _uuid(wert: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(wert))
    except (TypeError, ValueError, AttributeError):
        return None


def gemeinsam(index: str) -> dict[str, Any]:
    """Felder, die jedes Dokument aus dem RIS in der Abbildung 3 trägt."""
    return {
        "quelle": QUELLE_RIS,
        "oeffentlich": True,
        "dokumentart": DOKUMENTART[index],
        "mandant_id": None,
        "wahlperiode": None,
    }


# --- Stand ----------------------------------------------------------------------------------------------------------


def stand_aus(eintraege: Iterable[tuple[datetime | None, bool, Any, Any]]) -> str:
    """
    Stand aus (Beginn der Sitzung, abgesagt, Ergebnis, öffentlich) je Beratung: Ergebnis der letzten öffentlichen
    Beratung mit Ergebnis (ohne abgesagte Sitzungen; Beratungen ohne Datum zählen nur, wenn keine datierte ein Ergebnis
    hat), sonst ``offen``.
    """
    from .ergebnis import einordnen

    beste: tuple[bool, datetime | None, str] | None = None
    for beginn, abgesagt, roh, oeffentlich in eintraege:
        text = " ".join(str(roh or "").split())
        if abgesagt or oeffentlich is False or not text:
            continue
        kandidat = (beginn is not None, beginn, einordnen(text) or STAND_SONSTIGES)
        if beste is None or (kandidat[0], kandidat[1] or datetime.min) > (beste[0], beste[1] or datetime.min):
            beste = kandidat
    return beste[2] if beste is not None else STAND_OFFEN


def vorgang_staende(paper_ids: Iterable[Any]) -> dict[uuid.UUID, str]:
    """Stand je Vorgang (``stand_aus``) in einer Abfrage; Vorgänge ohne Beratung mit Ergebnis sind ``offen``."""
    from django.db.models import OuterRef, Subquery

    from hub.ris.selectors import agenda_item_in_consultation_source, meeting_in_consultation_source
    from insight_core.models import OParlAgendaItem, OParlConsultation, OParlMeeting, withdrawn_q

    ids = list(dict.fromkeys(k for k in (_uuid(p) for p in paper_ids) if k is not None))
    if not ids:
        return {}
    # Sitzung und Punkt nur aus der Quelle der Beratung, ohne zurückgenommene (wie ``statuses_for_papers``)
    sitzungen = OParlMeeting.objects.filter(
        meeting_in_consultation_source(), external_id=OuterRef("meeting_external_id")
    ).exclude(withdrawn_q())
    punkte = (
        OParlAgendaItem.objects.filter(
            agenda_item_in_consultation_source(), external_id=OuterRef("agenda_item_external_id")
        )
        .exclude(withdrawn_q())
        .exclude(withdrawn_q("meeting"))
    )
    zeilen = (
        OParlConsultation.objects.filter(paper_id__in=ids)
        .exclude(withdrawn_q())
        .annotate(
            sitzung_beginn=Subquery(sitzungen.values("start")[:1]),
            sitzung_abgesagt=Subquery(sitzungen.values("cancelled")[:1]),
            ergebnis=Subquery(punkte.values("result")[:1]),
            oeffentlich=Subquery(punkte.values("public")[:1]),
        )
        .values_list("paper_id", "sitzung_beginn", "sitzung_abgesagt", "ergebnis", "oeffentlich")
    )
    je_vorgang: dict[uuid.UUID, list[tuple[datetime | None, bool, Any, Any]]] = defaultdict(list)
    for vorgang, beginn, abgesagt, ergebnis, oeffentlich in zeilen:
        je_vorgang[vorgang].append((beginn, bool(abgesagt), ergebnis, oeffentlich))
    return {kennung: stand_aus(je_vorgang.get(kennung, ())) for kennung in ids}


# --- Gremien --------------------------------------------------------------------------------------------------------


def gremien_der_vorgaenge(papers: Sequence[Any]) -> dict[uuid.UUID, list[str]]:
    """
    Kennungen der Gremien je Vorgang wie ``organization_names`` in ``paper_to_doc``: aus den Verweisen der Beratungen
    (``raw_json["organization"]``), nur Gremien aus der Quelle der Vorlage. Die Beratungen sind vorgeladen; zwei
    Abfragen für alle Vorgänge.
    """
    from insight_core.models import OParlBody, OParlOrganization

    verweise: dict[uuid.UUID, set[str]] = {}
    for paper in papers:
        refs: set[str] = set()
        for beratung in paper.consultations.all():
            werte = (beratung.raw_json or {}).get("organization", [])
            refs.update(w for w in ([werte] if isinstance(werte, str) else werte or []) if isinstance(w, str) and w)
        verweise[paper.pk] = refs
    alle = set().union(*verweise.values()) if verweise else set()
    if not alle:
        return {paper.pk: [] for paper in papers}
    quelle_je_kommune = dict(
        OParlBody.objects.filter(pk__in={p.body_id for p in papers if p.body_id}).values_list("pk", "source_id")
    )
    je_verweis: dict[str, list[tuple[uuid.UUID, Any]]] = defaultdict(list)
    for verweis, gremium, quelle in OParlOrganization.objects.filter(external_id__in=alle).values_list(
        "external_id", "pk", "body__source_id"
    ):
        je_verweis[verweis].append((gremium, quelle))
    ergebnis: dict[uuid.UUID, list[str]] = {}
    for paper in papers:
        eigene_quelle = quelle_je_kommune.get(paper.body_id)
        ergebnis[paper.pk] = sorted(
            {
                str(gremium)
                for verweis in verweise[paper.pk]
                for gremium, gremium_quelle in je_verweis.get(verweis, ())
                if eigene_quelle is not None and gremium_quelle == eigene_quelle
            }
        )
    return ergebnis


# --- Orte -----------------------------------------------------------------------------------------------------------


def _stadtteile_je_kommune(body_ids: Iterable[Any]) -> dict[Any, list[Any]]:
    """Stadtteile je Kommune (``search_absicht.daten_der_kommune``, eine Stunde zwischengespeichert)."""
    from insight_core.models import OParlBody

    from .search_absicht import daten_der_kommune

    kommunen = OParlBody.objects.in_bulk([k for k in dict.fromkeys(body_ids) if k])
    return {kennung: daten_der_kommune(body)[1] for kennung, body in kommunen.items()}


def mit_flaechen(orte: list[str], flaechen: Iterable[str], stadtteile: Sequence[Any]) -> list[str]:
    """Stadtteile über Namen und über Flächen zusammen; ein Flächenname in der Schreibweise des gleichnamigen Ortsteils
    (``falte``), damit Filter und Gewichtung einen Namen sehen."""
    schreibweise = {falte(t.name): t.name for t in stadtteile}
    dazu = [schreibweise.get(falte(name), name) for name in flaechen]
    return sorted(dict.fromkeys([*orte, *dazu]))


def orte_aus(titel: str | None, gremien: Iterable[str], stadtteile: Sequence[Any]) -> list[str]:
    """Stadtteile, deren Bezirksgremium unter ``gremien`` ist oder deren Name als ganze Wörter im Titel steht."""
    if not stadtteile:
        return []
    namen = set(gremien)
    woerter = [falte(w) for w in str(titel or "").replace("-", " ").replace("/", " ").split()]
    folgen = {
        "".join(woerter[anfang : anfang + laenge])
        for laenge in range(1, _MAX_ORTSWOERTER + 1)
        for anfang in range(len(woerter) - laenge + 1)
    }
    gefunden = [t.name for t in stadtteile if (set(t.gremien) & namen) or falte(t.name) in folgen]
    return sorted(dict.fromkeys(gefunden))


# --- Ergänzen -------------------------------------------------------------------------------------------------------


def ergaenzen(
    index: str, paare: Sequence[tuple[Any, dict[str, Any]]], kontexte: Mapping[Any, Any] | None = None
) -> None:
    """
    Ergänzt die Dokumente ``paare`` (Objekt, Dokument) eines Abschnitts um die Felder der Abbildung 3 (an Ort und
    Stelle). ``kontexte``: Kontext je Datei aus ``file_contexts`` (mit ``organization_ids``).
    """
    if not paare:
        return
    stadtteile = _stadtteile_je_kommune(obj.body_id for obj, _doc in paare) if index != "persons" else {}
    if index == "papers":
        staende = vorgang_staende(obj.pk for obj, _doc in paare)
        gremien = gremien_der_vorgaenge([obj for obj, _doc in paare])
        flaechen = stadtteile_der_vorgaenge((obj.pk, obj.body_id) for obj, _doc in paare)
        for obj, doc in paare:
            doc.update(gemeinsam(index))
            doc["zeit"] = doc.get("date")
            doc["stand"] = staende.get(obj.pk, STAND_OFFEN)
            doc["gremium_ids"] = gremien.get(obj.pk, [])
            eigene = stadtteile.get(obj.body_id, [])
            doc["orte"] = mit_flaechen(
                orte_aus(doc.get("name"), doc.get("organization_names") or [], eigene),
                flaechen.get(obj.pk, []),
                eigene,
            )
    elif index == "meetings":
        for obj, doc in paare:
            doc.update(gemeinsam(index))
            doc["zeit"] = doc.get("start")
            doc["gremium_ids"] = sorted(str(org.pk) for org in obj.organizations.all())
            doc["orte"] = orte_aus(
                doc.get("name"), doc.get("organization_names") or [], stadtteile.get(obj.body_id, [])
            )
    elif index == "files":
        staende = vorgang_staende(obj.paper_id for obj, _doc in paare if obj.paper_id)
        for obj, doc in paare:
            doc.update(gemeinsam(index))
            paper = obj.paper if obj.paper_id else None
            datum = getattr(paper, "date", None)
            doc["zeit"] = doc.get("meeting_date") or (datum.isoformat() if datum else None)
            doc["stand"] = staende.get(obj.paper_id) if obj.paper_id else None
            kontext = (kontexte or {}).get(obj.pk) or {}
            doc["gremium_ids"] = list(kontext.get("organization_ids") or [])
            doc["orte"] = orte_aus(
                doc.get("paper_name") or doc.get("name"),
                doc.get("organization_names") or [],
                stadtteile.get(obj.body_id, []),
            )
    elif index == "organizations":
        for obj, doc in paare:
            doc.update(gemeinsam(index))
            doc["orte"] = orte_aus(None, [doc.get("name") or ""], stadtteile.get(obj.body_id, []))
    else:
        for _obj, doc in paare:
            doc.update(gemeinsam(index))
