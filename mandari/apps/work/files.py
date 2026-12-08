# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anhänge im Work-Portal: Speicherpfade und geschützte Auslieferung.

Anhänge von Aufgaben, Fraktionssitzungen, der Sitzungsvorbereitung, Support-Tickets und
Briefköpfe gehören einer Organisation und oft nur einem Teil ihrer Mitglieder; Datenexporte
nach Art. 15/20 DSGVO gehören genau einer Person. Sie gehen deshalb nie über den allgemeinen
``/media/``-Weg hinaus (``PROTECTED_PREFIXES`` stehen in ``PROTECTED_MEDIA_PREFIXES`` von
``mandari/media.py``), sondern nur über Download-Views, die Organisation, Sichtbarkeit und
Rechte prüfen. Neue Dateien erhalten zufällige Namen; der Originalname steht im Modell und
wird beim Download gesetzt.
"""

from __future__ import annotations

import logging
import mimetypes
import uuid
from collections.abc import Iterable
from pathlib import PurePosixPath
from typing import Any

from django.db import transaction
from django.http import FileResponse, Http404
from django.utils import timezone

from apps.common.uploads import is_embeddable

logger = logging.getLogger(__name__)

TASK_ATTACHMENTS = "tasks/attachments/"
FACTION_ATTACHMENTS = "faction/attachments/"
MEETING_DOCUMENTS = "meetings/documents/"
SUPPORT_ATTACHMENTS = "support/attachments/"
LETTERHEADS = "motions/letterheads/"
#: Anhänge an Dokumenten (Anträge, Anfragen …) – Import und eigene Uploads (#584)
MOTION_DOCUMENTS = "motions/documents/"
#: Datenexporte: ``exports/<organisation>/<mitgliedschaft>/…``, Download nur über ``work:export_download``
DATA_EXPORTS = "exports/"

#: Upload-Präfixe, die nur über zugriffsgeprüfte Views ausgeliefert werden.
PROTECTED_PREFIXES = (
    TASK_ATTACHMENTS,
    FACTION_ATTACHMENTS,
    MEETING_DOCUMENTS,
    SUPPORT_ATTACHMENTS,
    LETTERHEADS,
    MOTION_DOCUMENTS,
    DATA_EXPORTS,
)

#: Längste übernommene Dateiendung (".docx", ".jpeg" …); alles darüber fällt weg.
_MAX_SUFFIX = 10


def _random_name(prefix: str, filename: str) -> str:
    """``<prefix>JJJJ/MM/<zufall><endung>`` – der Originalname taucht im Pfad nicht auf."""
    suffix = PurePosixPath((filename or "").replace("\\", "/")).suffix.lower()
    if len(suffix) > _MAX_SUFFIX or not suffix[1:].isalnum():
        suffix = ""
    return f"{prefix}{timezone.now():%Y/%m}/{uuid.uuid4().hex}{suffix}"


def task_attachment_path(instance: Any, filename: str) -> str:
    return _random_name(TASK_ATTACHMENTS, filename)


def faction_attachment_path(instance: Any, filename: str) -> str:
    return _random_name(FACTION_ATTACHMENTS, filename)


def meeting_document_path(instance: Any, filename: str) -> str:
    return _random_name(MEETING_DOCUMENTS, filename)


def support_attachment_path(instance: Any, filename: str) -> str:
    return _random_name(SUPPORT_ATTACHMENTS, filename)


def letterhead_path(instance: Any, filename: str) -> str:
    return _random_name(LETTERHEADS, filename)


def motion_document_path(instance: Any, filename: str) -> str:
    return _random_name(MOTION_DOCUMENTS, filename)


class AttachmentDisplayMixin:
    """Anzeige eines Anhangs mit ``file_size`` und ``mime_type`` (Aufgaben, Fraktions-TOPs)."""

    file_size: Any
    mime_type: Any

    @property
    def size_human(self) -> str:
        """Menschenlesbare Dateigröße."""
        size = self.file_size
        if size < 1024:
            return f"{size} B"
        if size < 1024 * 1024:
            return f"{size / 1024:.1f} KB"
        return f"{size / (1024 * 1024):.1f} MB"

    @property
    def icon_name(self) -> str:
        """Lucide Icon-Name basierend auf MIME-Typ."""
        if self.mime_type.startswith("image/"):
            return "image"
        if self.mime_type == "application/pdf":
            return "file-text"
        if self.mime_type.startswith("video/"):
            return "film"
        if self.mime_type.startswith("audio/"):
            return "music"
        if "spreadsheet" in self.mime_type or "excel" in self.mime_type:
            return "table"
        if "presentation" in self.mime_type or "powerpoint" in self.mime_type:
            return "presentation"
        return "file"


def attachment_response(fieldfile: Any, filename: str = "", *, allow_pdf_inline: bool = False) -> FileResponse:
    """
    Datei eines Anhangs nach bestandener Zugriffsprüfung ausliefern.

    Eingebettet (``inline``) gehen nur Bilder hinaus und – für die Vorschau im Browser – PDF,
    wenn ``allow_pdf_inline`` gesetzt ist. Alles andere kommt als Download. Der Inhaltstyp
    folgt der Dateiendung, nicht der beim Hochladen gemeldeten Angabe.
    """
    if not fieldfile:
        raise Http404("Datei nicht gefunden.")
    name = filename or PurePosixPath(fieldfile.name).name
    try:
        handle = fieldfile.open("rb")
    except (FileNotFoundError, ValueError, OSError):
        raise Http404("Datei nicht gefunden.") from None
    suffix = PurePosixPath(name).suffix.lower()
    pdf_vorschau = allow_pdf_inline and suffix == ".pdf"
    inline = is_embeddable(name) or pdf_vorschau
    content_type = mimetypes.guess_type(name)[0] if inline else None
    response = FileResponse(
        handle,
        as_attachment=not inline,
        filename=name,
        content_type=content_type or "application/octet-stream",
    )
    response["X-Content-Type-Options"] = "nosniff"
    if pdf_vorschau:
        # Die PDF-Vorschau steht in einem iframe derselben Herkunft (Vorbereitung, Fraktionssitzung). Ohne den
        # Reverse Proxy (Kubernetes, Entwicklung) setzte die XFrameOptionsMiddleware sonst DENY.
        response["X-Frame-Options"] = "SAMEORIGIN"
    response["Cache-Control"] = "private, no-store"
    return response


def remove_files_on_commit(files: Iterable[Any]) -> None:
    """
    Dateien (``FieldFile``) gelöschter Einträge erst nach erfolgreicher Transaktion aus dem Speicher entfernen;
    bricht die Transaktion ab, bleiben sie. Fehlt eine Datei schon, ist das kein Fehler.
    """
    stored = [(fieldfile.storage, fieldfile.name) for fieldfile in files if fieldfile and fieldfile.name]
    if not stored:
        return

    def remove() -> None:
        for storage, name in stored:
            try:
                if storage.exists(name):
                    storage.delete(name)
            except OSError:
                logger.warning("Datei eines gelöschten Eintrags konnte nicht entfernt werden: %s", name)

    transaction.on_commit(remove)


def remove_organization_exports_on_commit(organization: Any) -> None:
    """
    Verzeichnis der Datenexporte einer Organisation (``exports/<organisation>/``) nach erfolgreicher Transaktion
    entfernen, wenn die Organisation gelöscht wird (Demo nach der Frist, Issue #1575). Die Exporte liegen außerhalb
    der Dateifelder; ihre Einträge verschwinden mit den Mitgliedschaften.
    """
    import shutil
    from pathlib import Path

    from django.conf import settings

    directory = Path(settings.MEDIA_ROOT) / DATA_EXPORTS / str(organization.pk)

    def remove() -> None:
        try:
            if directory.exists():
                shutil.rmtree(directory)
        except OSError:
            logger.error("Datenexporte einer gelöschten Organisation konnten nicht entfernt werden: %s", directory)

    transaction.on_commit(remove)
