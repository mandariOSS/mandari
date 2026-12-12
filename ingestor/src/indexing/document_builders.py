"""
Entity -> Elasticsearch Document Converters.

Teildokumente: Die vollständigen Suchdokumente baut Django
(mandari/insight_core/services/search_documents.py). Der Ingestor liefert nur
die Felder, die er aus seinen eigenen Zeilen kennt, und schreibt sie per
partiellem Update (siehe elasticsearch.py). Felder, die allein Django setzt,
dürfen hier nicht auftauchen, sonst überschriebe jeder Sync die Werte des
Portals (Issue #429): siehe ``DJANGO_ONLY_FIELDS``.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from typing import Any

from mandari_dokumente import personenbezug
from mandari_dokumente.standardtexte import entfernen as ohne_standardzeilen

# Felder, die nur die Portal-Indexierung (Django) setzt. Der Ingestor lässt sie weg;
# das partielle Update erhält sie in vorhandenen Dokumenten.
DJANGO_ONLY_FIELDS = frozenset(
    {
        "organization_names",  # Gremienfilter (Vorlagen über Beratungen, Sitzungen über M2M, Dateien über Kontext)
        "access_url",
        "paper_name",
        "paper_reference",
        "meeting_name",
        "meeting_date",
        "agenda_number",
        "agenda_item_id",  # Unterlagen ohne Vorgang: Tagesordnungspunkt und abgeleitete Art (Issue #1906)
        "art",
    }
)


def _with_name(doc: dict[str, Any], name: str | None) -> dict[str, Any]:
    """Name nur setzen, wenn vorhanden: Für namenlose Sitzungen/Personen bildet Django einen Ersatznamen."""
    if name:
        doc["name"] = name
    return doc


#: So viele Zeichen je Datei fließen in die Gewichtung eines Vorgangs ein (``file_contents_preview``)
FILE_PREVIEW_CHARS = 5000

#: Höchstens so viele Zeichen des Volltexts einer Datei kommen in den Suchindex (``text_content``); derselbe
#: Wert wie ``INDEX_TEXT_MAX_CHARS`` in Django (``insight_core/services/search_documents.py``), damit beide
#: Wege dasselbe Dokument schreiben. Bis zu dieser Stelle ist der Text auffindbar, auch in langen Dokumenten
#: wie Haushaltsplänen; hervorheben kann Elasticsearch davon nur die erste Million Zeichen
#: (``index.highlight.max_analyzed_offset``). Die Grenze hält jedes Dokument und damit jede Bulk-Anfrage
#: begrenzt (ohne Steuerzeichen höchstens vier Bytes je Zeichen).
FILE_TEXT_MAX_CHARS = 5_000_000

#: Steuerzeichen außer Tabulator und Zeilenumbruch: Für die Suche bedeutungslos, in JSON aber als ``\uXXXX``
#: sechsmal so groß wie im Text. ``file_to_doc`` entfernt sie (wie Django).
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def paper_to_doc(
    paper, files=None, standard: Collection[str] = frozenset(), *, ohne_volltext: bool = False
) -> dict[str, Any]:
    """Convert a Paper SQLAlchemy row to a partial Elasticsearch document (organization_names kommt von Django).

    Args:
        paper: Paper SQLAlchemy row.
        files: Optional list of File rows with text_content.
               If None, file_contents_preview will be empty (no ORM auto-fetch in ingestor).
        standard: Standardzeilen der Kommune (``storage.standardzeilen``, Issue #1824); sie zählen wie in Django nicht
               für die Gewichtung.
        ohne_volltext: Der Vorgang hat kritischen Personenbezug (``storage.vorgaenge_ohne_volltext``, Issue #1560).
               Dann stehen wie in Django weder Texte noch Namen seiner Dokumente im Index, auch wenn Art, Titel und
               die übergebenen Texte unauffällig sind; über Titel und Vorlagennummer bleibt er auffindbar.
    """
    file_names: list[str] = []
    file_texts: list[str] = []
    total_len = 0
    max_per_file = FILE_PREVIEW_CHARS
    max_total = 25000

    for f in files or []:
        if f.file_name:
            file_names.append(f.file_name)
        if f.text_content and total_len < max_total:
            chunk = ohne_standardzeilen(f.text_content[:max_per_file], standard).strip()
            if not chunk:
                continue
            file_texts.append(chunk)
            total_len += len(chunk)

    file_contents_preview = "\n\n".join(file_texts)
    if len(file_contents_preview) > max_total:
        file_contents_preview = file_contents_preview[:max_total]
    texte = [f.text_content for f in files or []]
    if ohne_volltext or personenbezug.ohne_volltext(paper.paper_type, paper.name, texte):
        file_contents_preview = ""
        file_names = []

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
    }


def meeting_to_doc(meeting) -> dict[str, Any]:
    """Convert a Meeting SQLAlchemy row to a partial Elasticsearch document.

    organization_names und der Ersatzname namenloser Sitzungen kommen von Django.
    """
    doc = {
        "id": str(meeting.id),
        "type": "meeting",
        "body_id": str(meeting.body_id) if meeting.body_id else None,
        "location_name": meeting.location_name or "",
        "start": meeting.start.isoformat() if meeting.start else None,
        "end": meeting.end.isoformat() if meeting.end else None,
        "cancelled": meeting.cancelled,
        "oparl_modified": meeting.oparl_modified.isoformat() if meeting.oparl_modified else None,
    }
    return _with_name(doc, meeting.name)


def person_to_doc(person) -> dict[str, Any]:
    """Convert a Person SQLAlchemy row to a partial Elasticsearch document (Ersatzname kommt von Django)."""
    doc = {
        "id": str(person.id),
        "type": "person",
        "body_id": str(person.body_id) if person.body_id else None,
        "given_name": person.given_name or "",
        "family_name": person.family_name or "",
        "title": person.title or "",
        "oparl_modified": person.oparl_modified.isoformat() if person.oparl_modified else None,
    }
    return _with_name(doc, person.name)


def organization_to_doc(org) -> dict[str, Any]:
    """Convert an Organization SQLAlchemy row to a Elasticsearch document."""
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


def file_to_doc(
    file, standard: Collection[str] = frozenset(), *, vorgang_ohne_volltext: bool = False
) -> dict[str, Any]:
    """Convert a File SQLAlchemy row to a partial Elasticsearch document.

    access_url, paper_name/paper_reference und der Kontext (Gremien, Sitzung, TOP)
    kommen von Django und bleiben beim partiellen Update erhalten. Der Volltext ist auf
    ``FILE_TEXT_MAX_CHARS`` Zeichen gekürzt, ohne Steuerzeichen (außer Tabulator und Zeilenumbruch) und ohne die
    Standardzeilen der Kommune (``standard``, Issue #1824, wie in Django); die Vorschau ebenso.

    Kritischer Personenbezug (Issue #1560, wie in Django): Gehört der Vorgang der Datei dazu
    (``vorgang_ohne_volltext``, ``storage.vorgaenge_ohne_volltext``) oder nennt ihr eigener Text Angaben zu
    Privatpersonen, stehen weder Text noch Dateiname im Index. Das partielle Update überschreibt dann auch einen früher
    geschriebenen Text.
    """
    volltext = _CONTROL_CHARS.sub("", (file.text_content or "")[:FILE_TEXT_MAX_CHARS])
    text_content = ohne_standardzeilen(volltext, standard)
    text_preview = text_content[:500].strip()
    if len(text_content) > 500:
        text_preview += "..."
    name, file_name = file.name or "", file.file_name or ""
    # Geprüft wird der Text vor dem Entfernen der Standardzeilen: Auch eine Formularzeile kann der Auslöser sein
    if vorgang_ohne_volltext or personenbezug.im_text(volltext):
        text_content = text_preview = ""
        name, file_name = "Dokument", ""

    return {
        "id": str(file.id),
        "type": "file",
        "body_id": str(file.body_id) if file.body_id else None,
        "name": name,
        "file_name": file_name,
        "mime_type": file.mime_type or "",
        "text_content": text_content,
        "text_preview": text_preview,
        "paper_id": str(file.paper_id) if file.paper_id else None,
        "meeting_id": str(file.meeting_id) if file.meeting_id else None,
        "oparl_modified": file.oparl_modified.isoformat() if file.oparl_modified else None,
    }
