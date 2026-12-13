# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Aktueller Stand der Suchdokumente aus dem RIS-Bestand (Abonnement ``suchindex``, Issue #526).

Das Abonnement (``insight_search.abonnement``) und der Vollbau des Schattenindex
(``manage.py suchindex_schatten aufbauen``) fragen hier, welche Dokumente zu einer Liste von
Kennungen gehören. Gebaut wird mit den Dokumentbauern aus ``search_documents`` (dieselben wie für
``reindex_elasticsearch``); was in den Index gehört, steht in ``indexable``:

- Vorgänge, Sitzungen, Personen, Gremien: ohne Löschmarkierung der Quelle;
- Dateien: zusätzlich mit erkanntem Text und in der Quelle weiter abrufbar (Löschabgleich, #787).

Ein Objekt, das es nicht mehr gibt oder das nicht mehr in den Index gehört, liefert ``None``: Das
Abonnement löscht dann sein Dokument. So ergibt jedes Ereignis den aktuellen Stand, unabhängig davon,
was das Ereignis selbst meldet, und ein wiederholtes oder verspätetes Ereignis schadet nicht.

Vorgänge werden mit ihren Beratungen und der Textvorschau ihrer Dateien vorgeladen (nur die ersten
Zeichen, die ``paper_to_doc`` nutzt), damit ein Batch nicht je Vorgang mehrere Abfragen stellt. Dateien
lösen ihren Kontext (Sitzung, Gremien, Tagesordnungspunkt) je Block von bis zu 200 Dateien gemeinsam auf
(``search_documents.file_contexts``, Issue #821); ihre Texte werden danach in kleinen Abschnitten geladen,
schon in der Datenbank auf ``INDEX_TEXT_MAX_CHARS`` Zeichen gekürzt.

Welche Dokumente eine Änderung außer dem eigenen betrifft, bestimmen ``related_paper_ids``,
``related_file_ids``, ``context_file_ids``, ``meetings_of_organizations`` und ``papers_of_organizations``.
Sie liefern eine Obermenge: Jedes Dokument wird ohnehin aus dem aktuellen Bestand gebaut, ein Dokument zu
viel kostet nur Arbeit.

**Abbildung 3** (Issue #940): Mit ``abbildung=3`` ergänzt ``search_zusatz`` die Dokumente je Abschnitt um Zeit,
Stand, Gremien, Orte und die Felder für Inhalte aus Session; mit der Abbildung 2 (Standard) bleiben sie, wie sie sind.
Welche Abbildung ein Index hat, sagt ``insight_search.indices.belegung``.

Tagesordnungspunkte haben kein Dokument im Suchindex, aber eigene Abschnitte in der Vektorsuche (Issue #1694):
``iter_agenda_items`` baut sie, ``agenda_item_ids`` findet die Punkte, die eine Sitzung oder Vorlage betrifft.

**Ablage (Übergang):** Laut Schichtenmodell (``docs/adr/20260929-schichtenmodell.md``) gehört die
Suchindex-Projektion nach ``hub/projections`` und liest den RIS-Bestand über die Lese-Fassade
``hub/ris/selectors.py``; ``insight_core`` behält nur den Bestand. Das Modul zieht spätestens mit dem
Umschalten (Issue #527) dorthin um; bis dahin liegen die Lesezugriffe gebündelt hier.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Iterator
from itertools import batched
from typing import Any, Final, NamedTuple

from django.db.models import Exists, OuterRef, Prefetch, Q, QuerySet, Subquery
from django.db.models.functions import Substr

from insight_core.models import (
    OParlAgendaItem,
    OParlConsultation,
    OParlFile,
    OParlMeeting,
    OParlOrganization,
    OParlPaper,
    OParlPerson,
)
from insight_core.services import personen_sichtbarkeit, personenbezug, search_zusatz
from insight_core.services.search_documents import (
    INDEX_TEXT_MAX_CHARS,
    PREVIEW_CHARS_PER_FILE,
    PREVIEW_FILE_ORDER,
    file_contexts,
    file_to_doc,
    meeting_to_doc,
    organization_to_doc,
    paper_to_doc,
    person_to_doc,
)
from insight_search.indices import ABBILDUNG_ALT, ABBILDUNG_NEU

INDEXES: Final = ("papers", "meetings", "persons", "organizations", "files")
#: Kennungen je Datenbankabfrage; Dateien tragen ihren ganzen Text, deshalb weniger
_CHUNK: Final = 200
_CHUNK_FILES: Final = 10


#: Vorgeladene Textvorschau der Dateien eines Vorgangs (Attribut am Vorgang)
_VORSCHAU: Final = "suchindex_dateien"
#: Vorgeladener, auf ``INDEX_TEXT_MAX_CHARS`` gekürzter Text einer Datei (Attribut an der Datei)
_SUCHTEXT: Final = "suchindex_text"


class _DateiVorschau(NamedTuple):
    """Was ``paper_to_doc`` von einer Datei liest: Dateiname und die ersten Zeichen des Texts."""

    file_name: str | None
    text_content: str | None


def _indexierbare_dateien() -> QuerySet[OParlFile]:
    return OParlFile.objects.filter(
        deleted=False,
        source_missing_since__isnull=True,
        text_content__isnull=False,
        text_extraction_status="completed",
    )


def indexable(index: str) -> QuerySet[Any]:
    """Alle Objekte, die in den Suchindex ``index`` gehören (ohne Vorladen)."""
    if index == "papers":
        return OParlPaper.objects.filter(deleted=False)
    if index == "meetings":
        return OParlMeeting.objects.filter(deleted=False)
    if index == "persons":
        # Nur Personen mit laufendem Amt (Issue #1560); die übrigen filtert auch die Abfrage (``search_service``)
        return personen_sichtbarkeit.nur_oeffentliche(OParlPerson.objects.all())
    if index == "organizations":
        return OParlOrganization.objects.filter(deleted=False)
    if index == "files":
        return _indexierbare_dateien()
    raise ValueError(f"Unbekannter Suchindex: {index}")


def _vorgeladen(index: str, abfrage: QuerySet[Any]) -> QuerySet[Any]:
    if index == "papers":
        # Dieselbe Auswahl wie paper_to_doc ohne Vorladen; vom Text nur, was die Vorschau nutzt
        dateien = (
            _indexierbare_dateien()
            .only("id", "paper_id", "file_name")
            .annotate(text_anfang=Substr("text_content", 1, PREVIEW_CHARS_PER_FILE))
            .order_by(*PREVIEW_FILE_ORDER)
        )
        # ``_dokumente_mit_angaben``: Angaben zu Privatpersonen in irgendeinem nicht gelöschten Dokument des Vorgangs
        # (Issue #1560), auch in einem, dessen Texterkennung noch läuft und das deshalb in der Vorschau fehlt. Als
        # Unterabfrage in der Abfrage der Vorgänge, ohne Abfrage je Vorgang
        mit_angaben = OParlFile.objects.filter(personenbezug.mit_angaben_q(), paper_id=OuterRef("pk"), deleted=False)
        abfrage = abfrage.annotate(_dokumente_mit_angaben=Exists(mit_angaben))
        return abfrage.prefetch_related("consultations", Prefetch("files", queryset=dateien, to_attr=_VORSCHAU))
    if index == "meetings":
        return abfrage.prefetch_related("organizations")
    if index == "files":
        # Vom Text nur, was in den Index kommt: Ein Abschnitt hält so nie mehrere große Volltexte im Speicher
        # ``_vorgang_mit_angaben``: Nennt ein Dokument desselben Vorgangs Angaben zu Privatpersonen (Issue #1560)?
        # Als Unterabfrage, damit der Aufbau keine Abfrage je Datei braucht
        geschwister = OParlFile.objects.filter(
            personenbezug.mit_angaben_q(), paper_id=OuterRef("paper_id"), deleted=False
        )
        gekuerzt: QuerySet[Any] = (
            abfrage.select_related("paper")
            .defer("text_content")
            .annotate(
                **{_SUCHTEXT: Substr("text_content", 1, INDEX_TEXT_MAX_CHARS)},
                _vorgang_mit_angaben=Exists(geschwister),
            )
        )
        return gekuerzt
    return abfrage


def _mit_suchtext(datei: Any) -> Any:
    """Den vorgeladenen, gekürzten Text als ``text_content`` setzen (sonst lüde Django den vollen Text nach)."""
    if hasattr(datei, _SUCHTEXT):
        datei.text_content = getattr(datei, _SUCHTEXT)
    return datei


def build(index: str, obj: Any) -> dict[str, Any]:
    """Suchdokument zu einem Objekt (Dokumentbauer aus ``search_documents``)."""
    if index == "papers":
        vorgeladen = getattr(obj, _VORSCHAU, None)
        if vorgeladen is None:
            return paper_to_doc(obj)
        return paper_to_doc(
            obj,
            files=[_DateiVorschau(datei.file_name, datei.text_anfang) for datei in vorgeladen],
            dokumente_mit_angaben=getattr(obj, "_dokumente_mit_angaben", None),
        )
    if index == "meetings":
        return meeting_to_doc(obj)
    if index == "persons":
        return person_to_doc(obj)
    if index == "organizations":
        return organization_to_doc(obj)
    if index == "files":
        return file_to_doc(_mit_suchtext(obj))
    raise ValueError(f"Unbekannter Suchindex: {index}")


def iter_documents(
    index: str, ids: Iterable[uuid.UUID], *, abbildung: int = ABBILDUNG_ALT
) -> Iterator[tuple[uuid.UUID, dict[str, Any] | None]]:
    """Je Kennung das aktuelle Dokument oder ``None`` (Dokument gehört nicht in den Index).

    Gelesen wird in Abschnitten; ein Dokument entsteht erst, wenn der Aufrufer es abholt, damit nie
    viele Dateitexte gleichzeitig im Speicher liegen. ``abbildung``: Abbildung des Zielindex (Felder der Abbildung 3
    nur dort).
    """
    kennungen = list(dict.fromkeys(ids))
    if index == "files":
        yield from _iter_files(kennungen, abbildung)
        return
    for start in range(0, len(kennungen), _CHUNK):
        abschnitt = kennungen[start : start + _CHUNK]
        objekte = {obj.pk: obj for obj in _vorgeladen(index, indexable(index).filter(pk__in=abschnitt))}
        dokumente = _gebaut(index, list(objekte.values()), abbildung)
        for kennung in abschnitt:
            yield kennung, dokumente.get(kennung)


def _gebaut(index: str, objekte: list[Any], abbildung: int) -> dict[Any, dict[str, Any]]:
    """Dokumente eines Abschnitts (ohne Dateien) je Kennung; ab der Abbildung 3 mit ihren Feldern."""
    paare = [(obj, build(index, obj)) for obj in objekte]
    if abbildung >= ABBILDUNG_NEU:
        search_zusatz.ergaenzen(index, paare)
    return {obj.pk: dokument for obj, dokument in paare}


def _iter_files(
    kennungen: list[uuid.UUID], abbildung: int = ABBILDUNG_ALT
) -> Iterator[tuple[uuid.UUID, dict[str, Any] | None]]:
    """
    Dateien in Blöcken von ``_CHUNK``: der Kontext je Block mit wenigen Abfragen (``file_contexts``), die
    Texte danach in Abschnitten von ``_CHUNK_FILES``. Je Block also 1 + höchstens 5 + Block/``_CHUNK_FILES``
    Abfragen, gleich an wie vielen Vorgängen und Sitzungen die Dateien hängen; mit der Abbildung 3 je Abschnitt
    wenige mehr (``search_zusatz``).
    """
    if abbildung < ABBILDUNG_NEU:
        for kennung, obj, kontext in _iter_file_objects(kennungen):
            yield kennung, (None if obj is None else file_to_doc(_mit_suchtext(obj), context_info=kontext))
        return
    for abschnitt in batched(_iter_file_objects(kennungen), _CHUNK_FILES):
        paare = [(obj, file_to_doc(_mit_suchtext(obj), context_info=kontext)) for _k, obj, kontext in abschnitt if obj]
        search_zusatz.ergaenzen("files", paare, {k: kontext for k, obj, kontext in abschnitt if obj is not None})
        dokumente = {obj.pk: dokument for obj, dokument in paare}
        for kennung, _obj, _kontext in abschnitt:
            yield kennung, dokumente.get(kennung)


def iter_files_with_text(ids: Iterable[uuid.UUID]) -> Iterator[tuple[uuid.UUID, dict[str, Any] | None, str | None]]:
    """
    Wie ``iter_documents("files", …)`` und dazu der Text der Datei, wie er im Bestand steht (auf
    ``INDEX_TEXT_MAX_CHARS`` gekürzt, ohne weitere Bereinigung), für die Abschnitte der Vektorsuche (Issue #1694):
    Ihre Lage im Text gilt so auch für ``file_text_spans``. Ohne Text im Suchdokument (etwa wegen Angaben zu
    Privatpersonen im Vorgang) ist auch der Text ``None``.
    """
    for kennung, obj, kontext in _iter_file_objects(list(dict.fromkeys(ids))):
        if obj is None:
            yield kennung, None, None
            continue
        dokument = file_to_doc(_mit_suchtext(obj), context_info=kontext)
        yield kennung, dokument, (obj.text_content or None) if dokument.get("text_content") else None


def file_text_spans(spans: Iterable[tuple[uuid.UUID, int, int]]) -> dict[tuple[uuid.UUID, int, int], str]:
    """
    Ausschnitte ``text_content[anfang:ende]`` aus Dateien, die in den Suchindex gehören (Fundstellen der Vektorsuche,
    Issue #1694); eine Abfrage für alle. Je Datei wird nur der Bereich gelesen, der ihre Ausschnitte umfasst.

    Regeln wie im Suchdokument (``file_to_doc``): Dateien zurückgenommener Vorgänge und Sitzungen fehlen, ebenso
    Ausschnitte bei kritischem Personenbezug nach Art und Titel des Vorgangs oder mit Angaben zu Privatpersonen im
    Ausschnitt (Issue #1560). Angaben in einem anderen Dokument des Vorgangs prüft das Abonnement ``vektorindex``: Es
    löscht dann die Abschnitte aller Dateien des Vorgangs. Die Prüfung aller Texte je Seite der Suche wäre zu teuer.
    """
    from django.db.models import Case, CharField, Value, When

    from insight_core.models import withdrawn_q

    bereiche: dict[uuid.UUID, tuple[int, int]] = {}
    gewuenscht = list(dict.fromkeys(spans))
    for kennung, anfang, ende in gewuenscht:
        von, bis = bereiche.get(kennung, (anfang, ende))
        bereiche[kennung] = (min(von, anfang), max(bis, ende))
    if not bereiche:
        return {}
    teil = Case(
        *(
            When(pk=kennung, then=Substr("text_content", von + 1, max(0, bis - von)))
            for kennung, (von, bis) in bereiche.items()
        ),
        default=Value(""),
        output_field=CharField(),
    )
    dateien = (
        _indexierbare_dateien()
        .filter(pk__in=list(bereiche))
        .exclude(withdrawn_q("paper"))
        .exclude(withdrawn_q("meeting"))
        .select_related("paper")
        .defer("text_content", "raw_json")
        .annotate(_teil=teil)
    )
    ergebnis: dict[tuple[uuid.UUID, int, int], str] = {}
    for datei in dateien:
        von = bereiche[datei.pk][0]
        for kennung, anfang, ende in gewuenscht:
            if kennung != datei.pk:
                continue
            text = (datei._teil or "")[anfang - von : ende - von]
            paper = datei.paper if datei.paper_id else None
            if text and not personenbezug.ohne_volltext(paper, [text], False):
                ergebnis[(kennung, anfang, ende)] = text
    return ergebnis


def _oeffentliche_punkte() -> QuerySet[OParlAgendaItem]:
    """Tagesordnungspunkte mit eigenem Abschnitt: öffentlich, nicht gelöscht, Sitzung im Index (``indexable``)."""
    return OParlAgendaItem.objects.filter(public=True, deleted=False, meeting__deleted=False)


def iter_agenda_items(ids: Iterable[uuid.UUID]) -> Iterator[tuple[uuid.UUID, dict[str, Any] | None]]:
    """
    Je Kennung das Dokument eines Tagesordnungspunkts für die Abschnitte der Vektorsuche (Issue #1694) oder ``None``.

    Das Dokument nennt Nummer und Name des Punkts, seine Sitzung (Name, Beginn, Gremien wie ``meeting_to_doc``) und
    die Vorlagen, die unter ihm beraten werden (``hub.ris.selectors.papers_of_agenda_items``: ohne zurückgenommene
    Beratungen und Vorlagen; gelöschte fehlen auch). ``None`` bekommen nichtöffentliche und gelöschte Punkte, Punkte
    ohne Namen und Punkte einer gelöschten Sitzung: Ihre Abschnitte verschwinden. Je Block von ``_CHUNK`` Punkten
    vier Abfragen.
    """
    from hub.ris.selectors import papers_of_agenda_items

    for block in batched(dict.fromkeys(ids), _CHUNK):
        punkte = {
            punkt.pk: punkt
            for punkt in _oeffentliche_punkte()
            .filter(pk__in=block)
            .select_related("meeting")
            .prefetch_related("meeting__organizations")
        }
        vorlagen = papers_of_agenda_items(punkte.values())
        sitzungen: dict[uuid.UUID, dict[str, Any]] = {}
        for kennung in block:
            punkt = punkte.get(kennung)
            name = str(punkt.name or "").strip() if punkt is not None else ""
            if punkt is None or not name:
                yield kennung, None
                continue
            # Die Punkte einer Sitzung stehen meist im selben Block: ihr Kopf einmal je Sitzung
            sitzung = sitzungen.get(punkt.meeting_id)
            if sitzung is None:
                sitzung = sitzungen[punkt.meeting_id] = meeting_to_doc(punkt.meeting)
            yield (
                kennung,
                {
                    "id": str(kennung),
                    "body_id": sitzung["body_id"],
                    "meeting_id": sitzung["id"],
                    "meeting_name": sitzung["name"],
                    "start": sitzung["start"],
                    "organization_names": sitzung["organization_names"],
                    "number": str(punkt.number or "").strip(),
                    "name": name,
                    "papers": [
                        {
                            "id": str(vorlage.pk),
                            "reference": vorlage.reference or "",
                            "name": vorlage.name or "",
                            "paper_type": vorlage.paper_type or "",
                        }
                        for vorlage in vorlagen.get(kennung, [])
                        if not vorlage.deleted
                    ],
                },
            )


def agenda_item_ids(*, meetings: Iterable[uuid.UUID] = (), papers: Iterable[uuid.UUID] = ()) -> set[uuid.UUID]:
    """
    Tagesordnungspunkte, deren Abschnitt von Sitzungen bzw. Vorlagen abhängt (Abonnement ``vektorindex``,
    Issue #1694): alle Punkte der Sitzungen (Name, Beginn und Gremien stehen im Abschnitt; auch nichtöffentliche und
    gelöschte, deren Abschnitte dann verschwinden) und die Punkte, unter denen die Vorlagen beraten werden (Aktenzeichen
    und Titel stehen im Abschnitt). Eine Obermenge wie ``related_paper_ids``.
    """
    ergebnis: set[uuid.UUID] = set()
    for block in batched(dict.fromkeys(meetings), _CHUNK):
        ergebnis.update(OParlAgendaItem.objects.filter(meeting_id__in=block).values_list("pk", flat=True))
    for block in batched(dict.fromkeys(papers), _CHUNK):
        punkte = OParlConsultation.objects.filter(paper_id__in=block, agenda_item_external_id__isnull=False).values(
            "agenda_item_external_id"
        )
        ergebnis.update(OParlAgendaItem.objects.filter(external_id__in=punkte).values_list("pk", flat=True))
    return ergebnis


def full_build_agenda_item_ids(body_ids: Iterable[uuid.UUID] = ()) -> Iterator[uuid.UUID]:
    """Kennungen aller Tagesordnungspunkte mit eigenem Abschnitt, auf Kommunen begrenzt (leer = alle), nach Kennung."""
    kommunen = list(body_ids)
    abfrage = _oeffentliche_punkte()
    if kommunen:
        abfrage = abfrage.filter(meeting__body_id__in=kommunen)
    yield from abfrage.order_by("pk").values_list("pk", flat=True).iterator(chunk_size=_CHUNK * 10)


def meetings_of_paper(paper_id: uuid.UUID) -> set[uuid.UUID]:
    """
    Sitzungen im Bestand, in denen ein Vorgang beraten wird (``meeting_external_id`` seiner Beratungen, Sitzung aus
    der Quelle der Beratung wie ``hub.ris.selectors.consultation_meeting_in_source``). Eine Abfrage.
    """
    from hub.ris.selectors import meeting_in_consultation_source

    sitzung = OParlMeeting.objects.filter(
        meeting_in_consultation_source(), external_id=OuterRef("meeting_external_id")
    ).values("pk")[:1]
    return {
        kennung
        for kennung in OParlConsultation.objects.filter(paper_id=paper_id, meeting_external_id__isnull=False)
        .annotate(sitzung=Subquery(sitzung))
        .values_list("sitzung", flat=True)
        if kennung is not None
    }


def full_build_ids(index: str, body_ids: Iterable[uuid.UUID] = ()) -> Iterator[uuid.UUID]:
    """Kennungen aller Objekte eines Index für einen Vollbau, auf Kommunen begrenzt (leer = alle), nach Kennung."""
    yield from _bestand(index, body_ids).order_by("pk").values_list("pk", flat=True).iterator(chunk_size=_CHUNK * 10)


def _iter_file_objects(kennungen: list[uuid.UUID]) -> Iterator[tuple[uuid.UUID, Any, dict[str, Any]]]:
    """Dateien mit vorgeladenem, gekürztem Text und ihrem Kontext; ``None`` für Dateien außerhalb des Index."""
    for start in range(0, len(kennungen), _CHUNK):
        block = kennungen[start : start + _CHUNK]
        koepfe = {
            kopf.pk: kopf
            for kopf in indexable("files").filter(pk__in=block).only("id", "paper_id", "meeting_id", "agenda_item_id")
        }
        kontexte = file_contexts(koepfe.values())
        for teil in range(0, len(block), _CHUNK_FILES):
            abschnitt = block[teil : teil + _CHUNK_FILES]
            objekte = {obj.pk: obj for obj in _vorgeladen("files", indexable("files").filter(pk__in=abschnitt))}
            for kennung in abschnitt:
                obj = objekte.pop(kennung, None)
                if obj is None:
                    yield kennung, None, {}
                    continue
                kopf = koepfe.get(kennung)
                if kopf is None or (kopf.paper_id, kopf.meeting_id, kopf.agenda_item_id) != (
                    obj.paper_id,
                    obj.meeting_id,
                    obj.agenda_item_id,
                ):
                    # Zwischen beiden Abfragen neu zugeordnet: Kontext dieser Datei einzeln
                    kontext = file_contexts([obj]).get(kennung, {})
                else:
                    kontext = kontexte.get(kennung, {})
                yield kennung, obj, kontext


def related_paper_ids(aggregate_type: str, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, uuid.UUID]:
    """Vorgang je Datei bzw. Beratung (Objekt → Vorgang); sein Dokument hängt von ihnen ab (Textvorschau, Gremien).

    Gelöschte Objekte zählen mit: Auch ihr Wegfall ändert das Dokument des Vorgangs.
    """
    kennungen = list(ids)
    if not kennungen:
        return {}
    modell: type[OParlFile] | type[OParlConsultation]
    if aggregate_type == "File":
        modell = OParlFile
    elif aggregate_type == "Consultation":
        modell = OParlConsultation
    else:
        return {}
    ergebnis: dict[uuid.UUID, uuid.UUID] = {}
    for start in range(0, len(kennungen), _CHUNK):
        abschnitt = kennungen[start : start + _CHUNK]
        for objekt, vorgang in modell.objects.filter(pk__in=abschnitt, paper_id__isnull=False).values_list(
            "pk", "paper_id"
        ):
            ergebnis[objekt] = vorgang
    return ergebnis


def files_affecting_siblings(ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    """Dateien, deren Stand die übrigen Dateien ihres Vorgangs ändern kann (Issue #1560).

    Ihr Text nennt jetzt Angaben zu Privatpersonen (``personenbezug.mit_angaben_q``), oder sie tragen keinen Text mehr
    (gelöscht, Text verworfen oder nach Frist gelöscht): Dann verlieren oder gewinnen die Geschwister ihren Volltext.
    Ein erkannter Text ohne Angaben ändert sie nicht. Ersetzt ein neuer Text ohne Angaben unmittelbar einen mit Angaben,
    bleiben die Geschwister bis zu ihrem nächsten Neubau ohne Volltext (die sichere Richtung).
    """
    kennungen = list(ids)
    ohne_text = Q(deleted=True) | Q(text_content__isnull=True) | Q(text_content="")
    ergebnis: set[uuid.UUID] = set()
    for start in range(0, len(kennungen), _CHUNK):
        abschnitt = kennungen[start : start + _CHUNK]
        ergebnis.update(
            OParlFile.objects.filter(pk__in=abschnitt)
            .filter(ohne_text | personenbezug.mit_angaben_q())
            .values_list("pk", flat=True)
        )
    return ergebnis


def related_file_ids(aggregate_type: str, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, uuid.UUID]:
    """Indexierbare Dateien eines Vorgangs bzw. einer Sitzung (Datei → Objekt).

    Ihr Dokument übernimmt Name und Aktenzeichen des Vorgangs bzw. Name und Datum der Sitzung, an der
    sie direkt hängen. Dateien, die nicht in den Index gehören, betrifft die Änderung nicht.
    """
    kennungen = list(ids)
    if aggregate_type == "Paper":
        feld = "paper_id"
    elif aggregate_type == "Meeting":
        feld = "meeting_id"
    else:
        return {}
    ergebnis: dict[uuid.UUID, uuid.UUID] = {}
    for start in range(0, len(kennungen), _CHUNK):
        abschnitt = kennungen[start : start + _CHUNK]
        for datei, objekt in _indexierbare_dateien().filter(**{f"{feld}__in": abschnitt}).values_list("pk", feld):
            ergebnis[datei] = objekt
    return ergebnis


def _pairs(
    abfrage: QuerySet[Any], feld: str, werte: Iterable[Any], spalten: tuple[str, str]
) -> Iterator[tuple[Any, Any]]:
    """``values_list(*spalten)`` für ``feld__in`` in Abschnitten von ``_CHUNK``."""
    for abschnitt in batched(dict.fromkeys(werte), _CHUNK):
        yield from abfrage.filter(**{f"{feld}__in": abschnitt}).values_list(*spalten)


def _files_of_papers(objekt_und_vorgang: Iterable[tuple[uuid.UUID, uuid.UUID]]) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """(Datei, Objekt) für die indexierbaren Dateien der Vorgänge aus Paaren (Objekt, Vorgang)."""
    objekte_je_vorgang: dict[uuid.UUID, set[uuid.UUID]] = {}
    for objekt, vorgang in objekt_und_vorgang:
        objekte_je_vorgang.setdefault(vorgang, set()).add(objekt)
    return [
        (datei, objekt)
        for datei, vorgang in _pairs(_indexierbare_dateien(), "paper_id", objekte_je_vorgang, ("pk", "paper_id"))
        for objekt in objekte_je_vorgang[vorgang]
    ]


def context_file_ids(aggregate_type: str, ids: Iterable[uuid.UUID]) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """
    Indexierbare Dateien, deren Kontext (``meeting_name``, ``meeting_date``, ``organization_names``,
    ``agenda_number``) über eine Beratung vom Objekt abhängt, als (Datei, Objekt), Issue #821:

    - Sitzung: Dateien der Vorgänge, die in ihr beraten werden (Beratung mit ihrer Kennung);
    - Tagesordnungspunkt: Dateien der Vorgänge, die unter ihm beraten werden, und Dateien ohne Vorgang, die direkt
      an ihm hängen (Nummer und abgeleitete Art aus seinem Namen, ``search_arten``, Issue #1906);
    - Beratung: Dateien ihres Vorgangs (welche Beratung den Kontext stellt, kann sich ändern).

    Dateien, die direkt an einer Sitzung hängen, liefert ``related_file_ids``.
    """
    kennungen = list(ids)
    if not kennungen:
        return []
    beratungen = OParlConsultation.objects.filter(paper_id__isnull=False)
    if aggregate_type == "Consultation":
        return _files_of_papers(_pairs(beratungen, "pk", kennungen, ("pk", "paper_id")))
    from hub.ris.selectors import consultation_agenda_item_in_source, consultation_meeting_in_source

    modell: type[OParlMeeting] | type[OParlAgendaItem]
    # Nur Beratungen aus der Quelle der Sitzung bzw. des Punkts
    if aggregate_type == "Meeting":
        modell, feld = OParlMeeting, "meeting_external_id"
        beratungen = beratungen.filter(consultation_meeting_in_source())
    elif aggregate_type == "AgendaItem":
        modell, feld = OParlAgendaItem, "agenda_item_external_id"
        beratungen = beratungen.filter(consultation_agenda_item_in_source())
    else:
        return []
    objekt_je_kennung = dict(_pairs(modell.objects.all(), "pk", kennungen, ("external_id", "pk")))
    dateien = _files_of_papers(
        (objekt_je_kennung[kennung], vorgang)
        for kennung, vorgang in _pairs(beratungen, feld, objekt_je_kennung, (feld, "paper_id"))
    )
    if aggregate_type == "AgendaItem":
        ohne_vorgang = _indexierbare_dateien().filter(paper_id__isnull=True)
        dateien += list(_pairs(ohne_vorgang, "agenda_item_id", kennungen, ("pk", "agenda_item_id")))
    return dateien


def papers_consulted_in(aggregate_type: str, ids: Iterable[uuid.UUID]) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """
    Vorgänge, die unter den Tagesordnungspunkten bzw. in den Sitzungen beraten werden, als (Vorgang, Objekt): Ihr Stand
    (Feld ``stand`` der Abbildung 3, ``search_zusatz``) hängt vom Ergebnis des Punkts ab, von der Absage und vom Beginn
    der Sitzung. Nur Beratungen aus der Quelle des Punkts bzw. der Sitzung.
    """
    from hub.ris.selectors import consultation_agenda_item_in_source, consultation_meeting_in_source

    kennungen = list(ids)
    if not kennungen:
        return []
    beratungen = OParlConsultation.objects.filter(paper_id__isnull=False)
    modell: type[OParlMeeting] | type[OParlAgendaItem]
    if aggregate_type == "AgendaItem":
        modell, feld = OParlAgendaItem, "agenda_item_external_id"
        beratungen = beratungen.filter(consultation_agenda_item_in_source())
    elif aggregate_type == "Meeting":
        modell, feld = OParlMeeting, "meeting_external_id"
        beratungen = beratungen.filter(consultation_meeting_in_source())
    else:
        return []
    objekt_je_kennung = dict(_pairs(modell.objects.all(), "pk", kennungen, ("external_id", "pk")))
    return [
        (vorgang, objekt_je_kennung[kennung])
        for kennung, vorgang in _pairs(beratungen, feld, objekt_je_kennung, (feld, "paper_id"))
    ]


def meetings_of_organizations(ids: Iterable[uuid.UUID]) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """Sitzungen der Gremien als (Sitzung, Gremium): Ihr Dokument nennt die Gremien (``organization_names``)."""
    zuordnung = OParlMeeting.organizations.through.objects.all()
    return list(_pairs(zuordnung, "oparlorganization_id", ids, ("oparlmeeting_id", "oparlorganization_id")))


def papers_of_organizations(ids: Iterable[uuid.UUID]) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """
    Vorgänge, deren Beratungen das Gremium nennen, als (Vorgang, Gremium): ``paper_to_doc`` löst
    ``organization_names`` über ``raw_json["organization"]`` der Beratungen auf.

    Gesucht wird im Text der Verweise, eine Abfrage je Kommune für alle ihre Gremien des Batches und nur
    unter den Beratungen dieser Kommune (Index auf ``body_id``): Beim ersten Abgleich einer Kommune
    kommen viele Gremien auf einmal. Ein Verweis, der die Kennung nur enthält (``…/organization/12`` für
    ``…/organization/1``), ergibt eine harmlose Obermenge.
    """
    gremien_je_kommune: dict[uuid.UUID | None, dict[str, uuid.UUID]] = {}
    for abschnitt in batched(dict.fromkeys(ids), _CHUNK):
        for gremium, kennung, gremium_kommune in OParlOrganization.objects.filter(pk__in=abschnitt).values_list(
            "pk", "external_id", "body_id"
        ):
            if kennung:
                gremien_je_kommune.setdefault(gremium_kommune, {})[kennung] = gremium
    ergebnis: list[tuple[uuid.UUID, uuid.UUID]] = []
    for kommune, gremien in gremien_je_kommune.items():
        nennt = Q()
        for kennung in gremien:
            nennt |= Q(raw_json__organization__icontains=kennung)
        beratungen = OParlConsultation.objects.filter(nennt, paper_id__isnull=False)
        if kommune is not None:
            beratungen = beratungen.filter(Q(body_id=kommune) | Q(body_id__isnull=True))
        for vorgang, verweise in beratungen.values_list("paper_id", "raw_json__organization").distinct():
            text = (verweise if isinstance(verweise, str) else json.dumps(verweise, ensure_ascii=False)).lower()
            ergebnis.extend((vorgang, gremium) for kennung, gremium in gremien.items() if kennung.lower() in text)
    return ergebnis


def count_documents(index: str, body_ids: Iterable[uuid.UUID] = ()) -> int:
    """Zahl der Dokumente eines Index, auf Kommunen begrenzt (leer = alle)."""
    return _bestand(index, body_ids).count()


def iter_all_documents(
    index: str, body_ids: Iterable[uuid.UUID] = (), *, abbildung: int = ABBILDUNG_ALT
) -> Iterator[dict[str, Any]]:
    """Alle Dokumente eines Index für den Vollbau, auf Kommunen begrenzt (leer = alle), nach Kennung.

    ``abbildung``: Abbildung des Zielindex (Felder der Abbildung 3 nur dort, ``search_zusatz``).
    """
    if index == "files":
        # Erst die Kennungen, dann wie im Abonnement: Kontext je Block gebündelt, Texte in kleinen Abschnitten
        kennungen = _bestand(index, body_ids).order_by("pk").values_list("pk", flat=True)
        for block in batched(kennungen.iterator(chunk_size=_CHUNK * 10), _CHUNK):
            for _, dokument in _iter_files(list(block), abbildung):
                if dokument is not None:
                    yield dokument
        return
    objekte = _vorgeladen(index, _bestand(index, body_ids).order_by("pk")).iterator(chunk_size=_CHUNK)
    if abbildung < ABBILDUNG_NEU:
        for obj in objekte:
            yield build(index, obj)
        return
    for abschnitt in batched(objekte, _CHUNK):
        yield from _gebaut(index, list(abschnitt), abbildung).values()


def _bestand(index: str, body_ids: Iterable[uuid.UUID]) -> QuerySet[Any]:
    kommunen = list(body_ids)
    abfrage = indexable(index)
    return abfrage.filter(body_id__in=kommunen) if kommunen else abfrage
