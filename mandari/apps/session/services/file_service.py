# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Datei-Service für Session-Anlagen (Issue #25).

Bietet:
- Validierung von Dateityp und Dateigröße
- Virenscan-Hook (per Setting konfigurierbar, standardmäßig No-Op)
- Text-Extraktion für die Session-Suche (best effort)
- sichere Auslieferung: MIME-Typ aus der Endung (Positivliste), im Browser angezeigt nur PDF und
  Rasterbilder, alles andere als Download; immer ``nosniff``, außer bei PDF eine Sandbox-CSP
"""

import copy
import logging
from collections.abc import Set
from pathlib import PurePosixPath
from typing import Any, Final

from django.conf import settings
from django.http import FileResponse
from django.utils.module_loading import import_string

from apps.common import pdf_word

logger = logging.getLogger(__name__)

# Erlaubte Dateiendungen für Anlagen (Verwaltungs-Alltag)
ALLOWED_EXTENSIONS = {
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".odt",
    ".ods",
    ".odp",
    ".txt",
    ".csv",
    ".rtf",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
}

#: Endung → MIME-Typ. Den Typ bestimmt der Server, nie die Angabe des hochladenden Browsers.
MIME_TYPES = {
    ".pdf": "application/pdf",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".odt": "application/vnd.oasis.opendocument.text",
    ".ods": "application/vnd.oasis.opendocument.spreadsheet",
    ".odp": "application/vnd.oasis.opendocument.presentation",
    ".txt": "text/plain",
    ".csv": "text/csv",
    ".rtf": "application/rtf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
}

#: Nur diese Typen zeigt der Browser an. Alles andere – HTML, SVG, Text, Office – kommt als Download.
INLINE_MIME_TYPES = frozenset({"application/pdf", "image/png", "image/jpeg", "image/gif"})

#: Für alle Antworten außer angezeigten PDFs: kein Skript, kein Formular, eigener (leerer) Ursprung.
#: Angezeigte PDFs erhalten sie nicht, weil Browser PDFs in einer Sandbox nicht darstellen.
SANDBOX_CSP = "default-src 'none'; style-src 'unsafe-inline'; sandbox"

# Maximale Dateigröße in MB (per Setting überschreibbar)
MAX_FILE_SIZE_MB = getattr(settings, "SESSION_FILE_MAX_SIZE_MB", 50)

# Größenlimit für die Text-Extraktion (große Dateien überspringen)
TEXT_EXTRACTION_MAX_SIZE_MB = 25

#: Office-Formate vor 2007 und RTF: kein XML, das ``mandari_dokumente.office`` lesen könnte
ALTE_OFFICE_FORMATE: Final = frozenset({".doc", ".xls", ".ppt", ".rtf"})


class FileValidationError(Exception):
    """Validierungsfehler beim Datei-Upload (nutzerfreundliche Meldung)."""


def validate_upload(uploaded_file) -> None:
    """
    Validiert eine hochgeladene Datei (Typ + Größe).

    Raises:
        FileValidationError: bei unerlaubtem Typ oder Überschreitung der Größe
    """
    name = uploaded_file.name or ""
    extension = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""
    if extension not in ALLOWED_EXTENSIONS:
        raise FileValidationError(
            f"Dateityp '{extension or 'unbekannt'}' ist nicht erlaubt. Erlaubt: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
        )

    max_bytes = MAX_FILE_SIZE_MB * 1024 * 1024
    if uploaded_file.size > max_bytes:
        raise FileValidationError(
            f"Datei '{name}' ist zu groß ({uploaded_file.size / (1024 * 1024):.1f} MB). "
            f"Maximal erlaubt: {MAX_FILE_SIZE_MB} MB."
        )

    scan_upload(uploaded_file)


def scan_upload(uploaded_file) -> None:
    """
    Virenscan-Hook.

    Ist ``SESSION_FILE_SCAN_HOOK`` (dotted path auf ein Callable) gesetzt,
    wird die Datei damit geprüft. Das Callable erhält das UploadedFile und
    muss bei Befund eine Exception mit nutzerfreundlicher Meldung werfen.
    Ohne Konfiguration: No-Op (Hook vorbereitet für z. B. ClamAV).

    Ist ein Hook eingerichtet, lässt er sich aber nicht laden, wird die Datei abgelehnt: Eine
    eingerichtete Prüfung fällt nie stillschweigend aus.
    """
    hook_path = getattr(settings, "SESSION_FILE_SCAN_HOOK", None)
    if not hook_path:
        return
    try:
        hook = import_string(hook_path)
    except ImportError:
        logger.error("SESSION_FILE_SCAN_HOOK '%s' konnte nicht geladen werden.", hook_path)
        raise FileValidationError(
            "Der Virenscan ist gerade nicht verfügbar – die Datei wurde nicht angenommen. "
            "Bitte später erneut versuchen oder den Sitzungsdienst informieren."
        ) from None
    hook(uploaded_file)


#: Beim Abschluss eingefrorene Dokumente der Ablage (``SessionFile.erzeugt_aus``, Issue #154): aus einer Sitzung …
AUS_SITZUNG: Final = ("niederschrift", "einladung")
#: … bzw. aus einem TOP (Kennung des TOPs)
AUS_TOP: Final = ("beschlussauszug",)


def file_parent(session_file: Any) -> Any:
    """
    Elternobjekt einer Anlage (Vorlage, TOP, Sitzung oder eingereichter Antrag); None ohne Zuordnung. Ein beim
    Abschluss eingefrorenes Dokument (Niederschrift, Einladung, Beschlussauszug) hängt nur an seiner Akte; für die
    Rechte zählt die Sitzung, aus der es entstand (``eingefroren_aus``).
    """
    if session_file.paper_id:
        return session_file.paper
    if session_file.agenda_item_id:
        return session_file.agenda_item
    if session_file.meeting_id:
        return session_file.meeting
    if getattr(session_file, "erzeugt_aus", None):
        return eingefroren_aus(session_file)
    if getattr(session_file, "application_id", None):
        return session_file.application
    return None


def eingefroren_aus(session_file: Any) -> Any:
    """
    Sitzung, aus der ein eingefrorenes Dokument entstand (beim Beschlussauszug die des TOPs); None, wenn es sie nicht
    mehr gibt. Je Objekt nur eine Abfrage.
    """
    if not hasattr(session_file, "_eingefroren_aus"):
        from apps.session.models import SessionAgendaItem, SessionMeeting

        kennung, art = session_file.erzeugt_aus, session_file.dokumentart
        sitzung = None
        top = None
        if art in AUS_SITZUNG:
            sitzung = SessionMeeting.objects.filter(tenant_id=session_file.tenant_id, pk=kennung).first()
        elif art in AUS_TOP:
            top = (
                SessionAgendaItem.objects.filter(meeting__tenant_id=session_file.tenant_id, pk=kennung)
                .select_related("meeting")
                .first()
            )
            sitzung = top.meeting if top is not None else None
        session_file._eingefroren_aus = sitzung
        session_file._eingefrorener_top = top
    return session_file._eingefroren_aus


def eingefrorener_top(session_file: Any) -> Any:
    """TOP, aus dem ein eingefrorener Beschlussauszug entstand; None bei Niederschrift und Einladung."""
    eingefroren_aus(session_file)
    return session_file._eingefrorener_top


def is_application_file(session_file: Any) -> bool:
    """Anhang eines eingereichten Antrags, der (noch) an keiner Vorlage, Sitzung oder TOP hängt (#584)."""
    return bool(
        getattr(session_file, "application_id", None)
        and not (session_file.paper_id or session_file.agenda_item_id or session_file.meeting_id)
    )


#: Meldung, wenn jemand die öffentliche Fassung der Niederschrift wie eine gewöhnliche Anlage ändern will
PROTOCOL_FILE_MESSAGE = (
    "Diese Datei ist die öffentliche Fassung der Niederschrift. Sie entsteht beim Veröffentlichen der Niederschrift "
    "und lässt sich nur dort erneuern oder zurücknehmen."
)


def is_public_protocol_file(session_file: Any) -> bool:
    """
    Ist die Datei die öffentliche Fassung einer Niederschrift (``SessionProtocol.public_file``, Issue #318)?

    Sie hängt als Anlage an der Sitzung, gehört aber zum Ablauf der Niederschrift: Inhalt, Name, Sichtbarkeit
    und Bestand ändert nur ``protocol_publication`` (Veröffentlichen, Berichtigen, Zurücknehmen).
    """
    from apps.session.models import SessionProtocol

    return bool(session_file.pk) and SessionProtocol.objects.filter(public_file_id=session_file.pk).exists()


def is_non_public(session_file: Any) -> bool:
    """Ist die Anlage selbst oder ihr Elternobjekt nichtöffentlich? (Kennzeichen im Protokoll, Issue #221)."""
    if not session_file.is_public or is_application_file(session_file):
        return True
    parent = file_parent(session_file)
    if parent is None:
        return False
    if session_file.agenda_item_id:
        return not (parent.is_public and parent.meeting.is_public)
    return not parent.is_public


def is_confidential(session_file: Any) -> bool:
    """
    Ist die Anlage selbst, ihre Vorlage oder ihr TOP vertraulich? (Issue #774) Ein nichtöffentliches eingefrorenes
    Dokument (Niederschrift, Einladung, Beschlussauszug) ist es, wenn es einen vertraulichen TOP zeigt.
    """
    parent = file_parent(session_file)
    if session_file.is_confidential or getattr(parent, "is_confidential", False):
        return True
    if session_file.is_public or not getattr(session_file, "erzeugt_aus", None) or parent is None:
        return False
    if session_file.paper_id or session_file.agenda_item_id or session_file.meeting_id:
        return False
    top = eingefrorener_top(session_file)
    if top is not None:
        return bool(top.is_confidential)
    return bool(parent.agenda_items.filter(is_confidential=True).exists())


def non_public_allowed(permissions: Set[str], session_file: Any) -> bool:
    """
    Darf, wer diese Rechte hat, die Anlage im Rahmen seines Fachrechts anfassen?

    Nichtöffentliche Anlagen und Anlagen an nichtöffentlichen Vorlagen, Sitzungen oder TOPs nur mit
    dem passenden NÖ-Sichtrecht – das Bearbeitungsrecht allein genügt nicht.
    """
    from apps.session.rechte.pruefung import als_zugriff

    return als_zugriff(permissions).sieht(session_file)


def file_visible(permissions: Set[str], session_file: Any) -> bool:
    """
    Darf, wer genau diese Berechtigungen hat, die Anlage sehen/herunterladen?

    Die eine Regel für Anlagen – Download-View und Sitzungsmappe (Issue #218) prüfen beide hiermit:
    - Basis-Sichtberechtigung des Elternobjekts (view_papers/view_meetings, Anhang eines Antrags: view_applications)
    - NÖ-Anlage oder NÖ-Elternobjekt (beim TOP auch die NÖ-Sitzung): zusätzlich die NÖ-Berechtigung bzw. deren
      Geltungsbereich

    Die Regel selbst steht in der zentralen Prüfung (``Zugriff.sieht_anlage``, Issue #773).
    """
    from apps.session.rechte.pruefung import als_zugriff

    return als_zugriff(permissions).sieht_anlage(session_file)


def file_visible_as_non_public(permissions: Set[str], session_file: Any) -> bool:
    """
    Sähe, wer diese Rechte hat, die Anlage auch, wenn sie nichtöffentlich wäre?

    Für Fassungen, die abgelöst wurden, während die Anlage oder ihr Elternobjekt nichtöffentlich war
    (``file_version_service.nur_mit_noe``): Ihr Inhalt bleibt dem NÖ-Sichtrecht vorbehalten, auch wenn die Anlage
    später freigegeben wurde. Dieselbe Regel wie :func:`file_visible`, nur mit der Anlage als nichtöffentlich.
    """
    als_noe = copy.copy(session_file)
    als_noe.is_public = False
    return file_visible(permissions, als_noe)


def download_name(session_file: Any) -> str:
    """
    Dateiname für Downloads und das OParl-Feld ``fileName``: der Anzeigename der Anlage.

    Nie der Speichername – seit der Deduplizierung (Issue #226) teilen sich Anlagen mit
    gleichem Inhalt eine Datei, deren Name aus einem anderen (womöglich nichtöffentlichen)
    Upload stammen kann. Fehlt dem Anzeigenamen die Endung, kommt sie vom Speichernamen.
    """
    stored = str(session_file.file.name or "") if session_file.file else ""
    return display_file_name(session_file.name, stored)


def display_file_name(name: Any, stored_name: str = "") -> str:
    """Anzeigename als Dateiname: ohne Pfad und Steuerzeichen, fehlende Endung vom Speichernamen."""
    name = str(name or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if ch.isprintable()).strip()
    stored = PurePosixPath(stored_name) if stored_name else None
    if not name:
        name = "Anlage"
    if not PurePosixPath(name).suffix and stored is not None and stored.suffix:
        name += stored.suffix
    return name[:255]


def blob_download_name(name: Any, blob: Any) -> str:
    """Dateiname einer Fassung (Anlage oder Vorlagenfassung) mit Endung vom gespeicherten Inhalt."""
    stored = str(blob.file.name or "") if blob is not None and blob.file else ""
    return display_file_name(name, stored)


def mime_type_for_name(name: str) -> str:
    """MIME-Typ aus der Dateiendung (Positivliste ``MIME_TYPES``), sonst ``application/octet-stream``."""
    suffix = PurePosixPath(str(name or "").replace("\\", "/")).suffix.lower()
    return MIME_TYPES.get(suffix, "application/octet-stream")


def file_response(handle: Any, filename: str, *, inline: bool = False) -> FileResponse:
    """
    Anlage ausliefern – die eine Stelle für OParl, geschützten Download und Fassungen.

    Der Typ kommt aus der Endung des Dateinamens, nie aus dem gespeicherten Wert des hochladenden
    Browsers. Im Browser angezeigt (``inline``) werden nur PDF und Rasterbilder; alles andere ist ein
    Download. ``nosniff`` verhindert, dass der Browser den Typ selbst errät.
    """
    mime_type = mime_type_for_name(filename)
    show = inline and mime_type in INLINE_MIME_TYPES
    response = FileResponse(handle, as_attachment=not show, filename=filename, content_type=mime_type)
    response["X-Content-Type-Options"] = "nosniff"
    if not (show and mime_type == "application/pdf"):
        response["Content-Security-Policy"] = SANDBOX_CSP
    return response


def extract_text(data: bytes, mime_type: str, file_name: str) -> str:
    """
    Text aus einer Anlage extrahieren (Grundlage für die Session-Suche): PDF, Text und Office-Dateien. Alte
    Office-Formate (DOC, XLS, PPT, RTF) liest nur LibreOffice; ihr Text kommt aus der PDF-Fassung (Issue #1774).

    Best effort: Fehler werden geloggt, der Upload schlägt dadurch nie fehl.
    """
    if len(data) > TEXT_EXTRACTION_MAX_SIZE_MB * 1024 * 1024:
        return ""
    try:
        from insight_core.services.document_extraction import extract_text_from_file

        # Anlagen in Session (auch nichtöffentliche): nur Erkennung im eigenen Betrieb (Issue #950)
        if pdf_word.endung(file_name) in ALTE_OFFICE_FORMATE:
            if not pdf_word.verfuegbar():
                return ""
            data, mime_type, file_name = pdf_word.office_zu_pdf(data, file_name), "application/pdf", "anlage.pdf"
        text, _ocr_used, _pages, _method = extract_text_from_file(data, mime_type, file_name, allow_external=False)
        return text or ""
    except pdf_word.WordPdfNichtMoeglichError as fehler:
        logger.warning("Kein Text aus Office-Datei: %s", fehler)
        return ""
    except Exception:
        logger.exception("Text-Extraktion für '%s' fehlgeschlagen.", file_name)
        return ""
