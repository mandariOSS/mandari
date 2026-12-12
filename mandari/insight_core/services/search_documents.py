# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Elasticsearch Document Builders.

Converts Django OParl model instances to Elasticsearch document dicts.
Single source of truth for both signal-based indexing and bulk reindex.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Container, Iterable
from types import SimpleNamespace
from typing import Any

from django.db.models.functions import Substr
from mandari_dokumente.standardtexte import entfernen as ohne_standardzeilen

from insight_core.services import personenbezug
from insight_core.services.search_arten import art_ohne_vorgang
from insight_search import standardtexte

#: Textvorschau eines Vorgangs: höchstens so viele Zeichen je Datei und insgesamt
PREVIEW_CHARS_PER_FILE = 5000
PREVIEW_CHARS_TOTAL = 25000
#: Reihenfolge der Dateien in der Vorschau, wie im Ingestor (``get_files_with_text_for_papers``): nach Kennung.
#: Ohne feste Reihenfolge lieferte die Datenbank sie je nach Lage der Zeilen, und dasselbe Dokument fiel in
#: Live- und Schattenindex verschieden aus; über der Grenze auch mit anderen Dateien (Issue #527).
PREVIEW_FILE_ORDER = ("id",)

#: Höchstens so viele Zeichen des Volltexts einer Datei kommen in den Suchindex (``text_content``). Bis zu dieser
#: Stelle ist der Text auffindbar, auch in langen Dokumenten wie Haushaltsplänen; hervorheben kann Elasticsearch
#: davon nur die erste Million Zeichen (``index.highlight.max_analyzed_offset``,
#: ``search_service.HIGHLIGHT_MAX_ANALYZED_OFFSET``). Die Grenze hält jedes Dokument und damit jede Bulk-Anfrage
#: begrenzt (ohne Steuerzeichen höchstens vier Bytes je Zeichen). Der Ingestor nutzt denselben Wert
#: (``ingestor/src/indexing/document_builders.py``, ``FILE_TEXT_MAX_CHARS``), damit beide Wege dasselbe Dokument
#: schreiben.
INDEX_TEXT_MAX_CHARS = 5_000_000

#: Steuerzeichen außer Tabulator und Zeilenumbruch: Für die Suche bedeutungslos, in JSON aber als ``\uXXXX``
#: sechsmal so groß wie im Text. ``file_to_doc`` entfernt sie (wie der Ingestor).
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def paper_to_doc(paper, files=None, dokumente_mit_angaben: bool | None = None) -> dict[str, Any]:
    """Convert an OParlPaper to a Elasticsearch document.

    Args:
        paper: OParlPaper instance.
        files: Optional queryset/list of related OParlFile objects with text_content.
               If None, auto-fetches from DB via paper.files (vom Text nur der Anfang, den die Vorschau nutzt).
        dokumente_mit_angaben: Nennt ein Dokument des Vorgangs Angaben zu Privatpersonen (Issue #1560)? Der Aufbau
               des Index ermittelt das je Abschnitt mit; ``None``: eine eigene Abfrage (``personenbezug``).
    """
    # Build file contents preview for semantic search / paper-boosting
    if files is None:
        try:
            auswahl = (
                paper.files.filter(
                    deleted=False,
                    source_missing_since__isnull=True,
                    text_content__isnull=False,
                    text_extraction_status="completed",
                )
                .order_by(*PREVIEW_FILE_ORDER)
                .values_list("file_name", Substr("text_content", 1, PREVIEW_CHARS_PER_FILE))
            )
        except Exception:
            auswahl = []
        files = [SimpleNamespace(file_name=file_name, text_content=anfang) for file_name, anfang in auswahl]

    file_names: list[str] = []
    file_texts: list[str] = []
    # Die Prüfung auf Personenbezug sieht die Anfänge vollständig: Auch eine Formularzeile kann ihr Auslöser sein
    pruef_texte: list[str] = []
    total_len = 0
    max_per_file = PREVIEW_CHARS_PER_FILE
    max_total = PREVIEW_CHARS_TOTAL

    # Standardtexte der Kommune (Formularzeilen, Issue #1824) zählen nicht für die Gewichtung des Vorgangs
    standard = standardtexte.fuer(paper.body_id)
    for f in files:
        if f.file_name:
            file_names.append(f.file_name)
        if f.text_content and total_len < max_total:
            anfang = f.text_content[:max_per_file].strip()
            pruef_texte.append(anfang)
            chunk = ohne_standardzeilen(anfang, standard).strip()
            if not chunk:
                continue
            file_texts.append(chunk)
            total_len += len(chunk)

    file_contents_preview = "\n\n".join(file_texts)
    if len(file_contents_preview) > max_total:
        file_contents_preview = file_contents_preview[:max_total]
    # Vorlagen mit kritischem Personenbezug stehen ohne Text und Namen ihrer Dokumente im Index (Issue #1560);
    # über Titel und Vorlagennummer bleiben sie auffindbar
    if personenbezug.ohne_volltext(paper, pruef_texte, dokumente_mit_angaben):
        file_contents_preview = ""
        file_names = []

    # Gremien über Beratungen (Consultations) auflösen — ermöglicht den
    # Ausschuss-Filter in der Suche. Die Consultation-raw_json enthält die
    # OParl-Organization-URLs.
    organization_names: list[str] = []
    try:
        org_refs: set[str] = set()
        for consultation in paper.consultations.all():
            refs = (consultation.raw_json or {}).get("organization", [])
            if isinstance(refs, str):
                refs = [refs]
            org_refs.update(r for r in refs if r)
        if org_refs:
            from insight_core.models import OParlOrganization

            # Nur Gremien aus der Quelle der Vorlage: Die Beratungen nennen sie nur als Kennung (Text)
            organization_names = list(
                OParlOrganization.objects.filter(external_id__in=org_refs, body__source__bodies__id=paper.body_id)
                .values_list("name", flat=True)
                .distinct()
            )
    except Exception:
        organization_names = []

    return {
        "id": str(paper.id),
        "type": "paper",
        "body_id": str(paper.body_id) if paper.body_id else None,
        "name": paper.name or "",
        "reference": paper.reference or "",
        "paper_type": paper.paper_type or "",
        "date": paper.date.isoformat() if paper.date else None,
        "oparl_created": paper.oparl_created.isoformat() if paper.oparl_created else None,
        "oparl_modified": paper.oparl_modified.isoformat() if paper.oparl_modified else None,
        "file_contents_preview": file_contents_preview,
        "file_names": file_names,
        "organization_names": organization_names,
    }


def meeting_to_doc(meeting) -> dict[str, Any]:
    """Convert an OParlMeeting to a Elasticsearch document."""
    org_names = []
    with contextlib.suppress(Exception):
        org_names = [org.name for org in meeting.organizations.all() if org.name]

    name = meeting.eigener_name()
    if not name:
        with contextlib.suppress(Exception):
            name = meeting.get_display_name()

    return {
        "id": str(meeting.id),
        "type": "meeting",
        "body_id": str(meeting.body_id) if meeting.body_id else None,
        "name": name,
        "organization_names": org_names,
        "location_name": meeting.location_name or "",
        "start": meeting.start.isoformat() if meeting.start else None,
        "end": meeting.end.isoformat() if meeting.end else None,
        "cancelled": meeting.cancelled,
        "oparl_modified": meeting.oparl_modified.isoformat() if meeting.oparl_modified else None,
    }


def person_to_doc(person) -> dict[str, Any]:
    """Convert an OParlPerson to a Elasticsearch document."""
    name = person.name or ""
    if not name:
        with contextlib.suppress(Exception):
            name = person.display_name

    return {
        "id": str(person.id),
        "type": "person",
        "body_id": str(person.body_id) if person.body_id else None,
        "name": name,
        "given_name": person.given_name or "",
        "family_name": person.family_name or "",
        "title": person.title or "",
        "oparl_modified": person.oparl_modified.isoformat() if person.oparl_modified else None,
    }


def organization_to_doc(org) -> dict[str, Any]:
    """Convert an OParlOrganization to a Elasticsearch document."""
    return {
        "id": str(org.id),
        "type": "organization",
        "body_id": str(org.body_id) if org.body_id else None,
        "name": org.name or "",
        "short_name": org.short_name or "",
        "organization_type": org.organization_type or "",
        "classification": org.classification or "",
        "oparl_modified": org.oparl_modified.isoformat() if org.oparl_modified else None,
    }


def file_to_doc(file, context_info: dict[str, Any] | None = None) -> dict[str, Any]:
    """Convert an OParlFile to a Elasticsearch document.

    Args:
        file: OParlFile instance.
        context_info: Kontext aus ``file_contexts`` (Gremien, Sitzung, TOP); ein leeres Dict heißt „ohne
                      Sitzung“. ``None``: Der Kontext wird für diese eine Datei nachgeschlagen.

    Der Volltext ist auf ``INDEX_TEXT_MAX_CHARS`` Zeichen gekürzt, ohne Steuerzeichen (außer Tabulator und
    Zeilenumbruch) und ohne die Standardtexte der Kommune (Formularzeilen, Issue #1824); die Vorschau ebenso.
    """
    volltext = _CONTROL_CHARS.sub("", (file.text_content or "")[:INDEX_TEXT_MAX_CHARS])
    text_content = standardtexte.entfernen(file.body_id, volltext)
    text_preview = text_content[:500].strip()
    if len(text_content) > 500:
        text_preview += "..."
    # Kein Volltext und kein Dateiname im Index bei kritischem Personenbezug (Issue #1560): nach Art und Titel des
    # Vorgangs oder nach Angaben zu Privatpersonen in einem seiner Dokumente. Auch Dateinamen nennen Personen
    # („Einwendung Beispiel.pdf“). Die Datei bleibt über Titel und Nummer ihres Vorgangs auffindbar
    name, file_name = file.name or "", file.file_name or ""
    # ``_vorgang_mit_angaben``: vom Aufbau des Index mitgeladen (``search_projection``), sonst eine eigene Abfrage
    vorgang_mit_angaben = getattr(file, "_vorgang_mit_angaben", None)
    # Geprüft wird der Text vor dem Entfernen der Standardzeilen: Auch eine Formularzeile kann der Auslöser sein
    if personenbezug.ohne_volltext(file.paper if file.paper_id else None, [volltext], vorgang_mit_angaben):
        text_content = ""
        text_preview = ""
        name, file_name = "Dokument", ""

    doc = {
        "id": str(file.id),
        "type": "file",
        "body_id": str(file.body_id) if file.body_id else None,
        "name": name,
        "file_name": file_name,
        "mime_type": file.mime_type or "",
        "access_url": file.access_url or "",
        "text_content": text_content,
        "text_preview": text_preview,
        "paper_id": str(file.paper_id) if file.paper_id else None,
        "paper_name": file.paper.name if file.paper else None,
        "paper_reference": file.paper.reference if file.paper else None,
        # Art des Vorgangs (Originalwert, leer ohne Art): Der Filter „Art“ wirkt so auch bei Dateien schon in der
        # Abfrage, vor der Tiefe (Issue #1906)
        "paper_type": (file.paper.paper_type or "") if file.paper else None,
        "meeting_id": str(file.meeting_id) if file.meeting_id else None,
        "oparl_modified": file.oparl_modified.isoformat() if file.oparl_modified else None,
        # Context fields (Gremium, Sitzung, TOP)
        "organization_names": [],
        "meeting_name": None,
        "meeting_date": None,
        "agenda_number": None,
        # Unterlage ohne Vorgang: Tagesordnungspunkt und abgeleitete Art (Anfragen, die eine Quelle nur als Punkt
        # liefert, ``search_arten``); mit Vorgang gilt dessen Art
        "agenda_item_id": None,
        "art": None,
    }

    if context_info is None:
        # Einzelne Datei (Signal, reindex_elasticsearch): Kontext hier nachschlagen
        context_info = _single_file_context(file)
    if context_info:
        doc["organization_names"] = context_info.get("organization_names", [])
        doc["meeting_name"] = context_info.get("meeting_name")
        doc["meeting_date"] = context_info.get("meeting_date")
        doc["agenda_number"] = context_info.get("agenda_number")
    if not file.paper_id:
        punkt = (context_info or {}).get("agenda_item_id")
        doc["agenda_item_id"] = str(punkt) if punkt else None
        # Der Dateiname nennt manchmal Personen; die Art selbst nennt keine, daher auch bei gekürztem Namen
        doc["art"] = art_ohne_vorgang((context_info or {}).get("agenda_name"), file.file_name, file.name) or None

    return doc


def _single_file_context(file: Any) -> dict[str, Any]:
    """Kontext einer einzelnen Datei; ein Fehler darf das Speichern (Signal) nicht verhindern."""
    try:
        return file_contexts([file]).get(file.pk, {})
    except Exception:
        return {}


_ZIFFERN = re.compile(r"([0-9]+)")


def natural_key(text: str) -> tuple[tuple[int, int | str], ...]:
    """Natürliche Sortierung: Zahlen als Zahlen, ``…/consultation/9`` vor ``…/consultation/10``."""
    return tuple((0, int(teil)) if index % 2 else (1, teil) for index, teil in enumerate(_ZIFFERN.split(text)) if teil)


def _consultation_rank(consultation: Any, sitzungen: Container[str]) -> tuple[bool, bool, tuple[Any, ...]]:
    """
    Reihenfolge der Beratungen eines Vorgangs, unabhängig vom Zeitpunkt: zuerst die federführende
    (``authoritative``), dann eine mit Sitzung im Bestand (``sitzungen``: Kennungen der Sitzungen, die es gibt
    und die nicht zurückgenommen sind), dann nach Kennung der Quelle, natürlich sortiert.
    """
    hat_sitzung = bool(consultation.meeting_external_id) and consultation.meeting_external_id in sitzungen
    return (not consultation.authoritative, not hat_sitzung, natural_key(consultation.external_id or ""))


def file_contexts(files: Iterable[Any]) -> dict[Any, dict[str, Any]]:
    """
    Kontext je Datei (Gremien, Sitzung, Tagesordnungspunkt), gebündelt für beliebig viele Dateien.

    Höchstens fünf Abfragen: Beratungen, vorhandene Sitzungen der Beratungen, gewählte Sitzungen mit ihren
    Gremien, Tagesordnungspunkte. Dazu kommt nur für eine Sitzung ohne benannte Gremien, deren Gremien die
    Quelle nennt, die Namensauflösung von ``get_display_name``. Die Dateien brauchen ``pk``, ``paper_id``
    und ``meeting_id``.

    Kette: Datei → Vorgang → Beratung → Sitzung (→ Gremien) und Tagesordnungspunkt; ohne Sitzung über die
    Beratung gilt die Sitzung, an der die Datei direkt hängt. Je Vorgang zählt eine Beratung nach
    ``_consultation_rank``: federführend, mit Sitzung im Bestand, kleinste Kennung (natürlich sortiert).
    Von mandari Session zurückgenommene Beratungen, Sitzungen und Tagesordnungspunkte bleiben außen vor,
    wie in der Dokumentliste (``withdrawn_q``).

    Rückgabe: Datei (``pk``) → ``{organization_names, organization_ids, meeting_name, meeting_date, agenda_number}``; leer,
    wenn sich keine Sitzung findet. Hängt eine Datei ohne Vorgang an einem Tagesordnungspunkt (``agenda_item_id``),
    kommen ``agenda_item_id`` und ``agenda_name`` dazu und dessen Nummer als ``agenda_number`` (eine Abfrage mehr).
    """
    from django.db.models import Q

    from hub.ris.selectors import with_reference_checks
    from insight_core.models import OParlAgendaItem, OParlConsultation, OParlMeeting, withdrawn_q

    dateien = list(files)
    vorgaenge = {datei.paper_id for datei in dateien if datei.paper_id}
    beratung_je_vorgang: dict[Any, Any] = {}
    if vorgaenge:
        beratungen = list(
            with_reference_checks(OParlConsultation.objects.filter(paper_id__in=vorgaenge))
            .exclude(withdrawn_q())
            .only("pk", "paper_id", "external_id", "authoritative", "meeting_external_id", "agenda_item_external_id")
        )
        # Sitzung und Punkt einer anderen Quelle gelten als unbekannt
        for beratung in beratungen:
            if not beratung.meeting_in_source:
                beratung.meeting_external_id = None
            if not beratung.agenda_item_in_source:
                beratung.agenda_item_external_id = None
        verweise = {b.meeting_external_id for b in beratungen if b.meeting_external_id}
        vorhanden: set[str] = set()
        if verweise:
            vorhanden = set(
                OParlMeeting.objects.filter(external_id__in=verweise)
                .exclude(withdrawn_q())
                .values_list("external_id", flat=True)
            )
        for kandidat in beratungen:
            bisher = beratung_je_vorgang.get(kandidat.paper_id)
            if bisher is None or _consultation_rank(kandidat, vorhanden) < _consultation_rank(bisher, vorhanden):
                beratung_je_vorgang[kandidat.paper_id] = kandidat

    mit_sitzung = [b for b in beratung_je_vorgang.values() if b.meeting_external_id]
    sitzungen_ext = {b.meeting_external_id for b in mit_sitzung}
    sitzungen_pk = {datei.meeting_id for datei in dateien if datei.meeting_id}
    sitzung_je_ext: dict[str, Any] = {}
    sitzung_je_pk: dict[Any, Any] = {}
    if sitzungen_ext or sitzungen_pk:
        for geladen in (
            OParlMeeting.objects.filter(Q(external_id__in=sitzungen_ext) | Q(pk__in=sitzungen_pk))
            .exclude(withdrawn_q())
            .prefetch_related("organizations")
        ):
            sitzung_je_ext[geladen.external_id] = geladen
            sitzung_je_pk[geladen.pk] = geladen

    punkte_ext = {b.agenda_item_external_id for b in mit_sitzung if b.agenda_item_external_id}
    nummer_je_punkt: dict[str, Any] = {}
    if punkte_ext:
        nummer_je_punkt = dict(
            OParlAgendaItem.objects.filter(external_id__in=punkte_ext)
            .exclude(withdrawn_q())
            .values_list("external_id", "number")
        )

    # Unterlagen ohne Vorgang am Tagesordnungspunkt (OParl ``auxiliaryFile``/``resolutionFile``): Name und Nummer
    punkte_ohne_vorgang = {
        punkt for datei in dateien if not datei.paper_id and (punkt := getattr(datei, "agenda_item_id", None))
    }
    punkt_je_pk: dict[Any, tuple[Any, Any]] = {}
    if punkte_ohne_vorgang:
        punkt_je_pk = {
            pk: (name, number)
            for pk, name, number in OParlAgendaItem.objects.filter(pk__in=punkte_ohne_vorgang, deleted=False)
            .exclude(withdrawn_q())
            .values_list("pk", "name", "number")
        }

    kontexte: dict[Any, dict[str, Any]] = {}
    for datei in dateien:
        sitzung: Any = None
        nummer: str | None = None
        beratung: Any = beratung_je_vorgang.get(datei.paper_id) if datei.paper_id else None
        if beratung is not None and beratung.meeting_external_id:
            sitzung = sitzung_je_ext.get(beratung.meeting_external_id)
            if beratung.agenda_item_external_id:
                nummer = nummer_je_punkt.get(beratung.agenda_item_external_id)
        if sitzung is None and datei.meeting_id:
            sitzung = sitzung_je_pk.get(datei.meeting_id)
        punkt_pk = getattr(datei, "agenda_item_id", None) if not datei.paper_id else None
        punkt = punkt_je_pk.get(punkt_pk) if punkt_pk else None
        if sitzung is None:
            kontexte[datei.pk] = {"agenda_item_id": punkt_pk, "agenda_name": punkt[0]} if punkt else {}
            continue
        kontexte[datei.pk] = {
            "organization_names": [org.name for org in sitzung.organizations.all() if org.name],
            # Kennungen derselben Gremien (Feld ``gremium_ids`` der Abbildung 3, Issue #940); ``file_to_doc`` liest sie
            # nicht, die Abbildung 2 bleibt unverändert
            "organization_ids": sorted(str(org.pk) for org in sitzung.organizations.all() if org.name),
            "meeting_name": sitzung.get_display_name(),
            "meeting_date": sitzung.start.isoformat() if sitzung.start else None,
            "agenda_number": nummer if punkt is None else (punkt[1] or nummer),
        }
        if punkt is not None:
            kontexte[datei.pk].update(agenda_item_id=punkt_pk, agenda_name=punkt[0])
    return kontexte
