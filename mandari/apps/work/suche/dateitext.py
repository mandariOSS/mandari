# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Text hochgeladener Dateien für die Suche (Issue #1698).

Dateien an Dokumenten (``MotionDocument``) werden mit der gemeinsamen Texterkennung gelesen
(``insight_core.services.document_extraction``: Textebene, sonst Erkennung aus dem Bild, nur im eigenen Betrieb,
``allow_external=False``). Der Text landet ausschließlich verschlüsselt im Suchindex, nie als Klartext in der
Datenbank. Dateien aus einem Import (``text_content`` gesetzt) tragen keinen eigenen Text: Ihr Inhalt steht schon
im Dokument und wird dort gefunden.

Die Erkennung kostet Sekunden je Datei; sie läuft deshalb nur im Abonnement ``work.suche.dateien`` (Warteschlange
``ocr``) und beim Aufbau, nie in einer Anfrage. ``WORK_SUCHE_OCR_SEITEN`` begrenzt die erkannten Seiten.
"""

from __future__ import annotations

import logging
from typing import Any

from django.conf import settings

logger = logging.getLogger(__name__)

#: Größere Dateien werden nicht gelesen (wie die Grenze für Anlagen)
MAX_BYTES = 50 * 1024 * 1024


def text_der_datei(dokument: Any) -> str:
    """Text einer Datei an einem Dokument; leer, wenn sie keinen hat, zu groß ist oder nicht lesbar."""
    if (dokument.text_content or "").strip():
        return ""
    if not dokument.file or (dokument.file_size or 0) > MAX_BYTES:
        return ""
    from insight_core.services.document_extraction import extract_text_from_file

    try:
        with dokument.file.open("rb") as datei:
            daten = datei.read(MAX_BYTES + 1)
    except OSError:
        logger.warning("Suchindex: Datei %s nicht lesbar", dokument.pk)
        return ""
    if len(daten) > MAX_BYTES:
        return ""
    seiten = int(getattr(settings, "WORK_SUCHE_OCR_SEITEN", 50))
    try:
        text, _ocr, _seiten, _methode = extract_text_from_file(
            daten, dokument.mime_type or None, dokument.filename or "", seiten, allow_external=False
        )
    except Exception:  # noqa: BLE001 – eine unlesbare Datei darf den Index nicht aufhalten
        logger.warning("Suchindex: Texterkennung für Datei %s gescheitert", dokument.pk, exc_info=True)
        return ""
    return text or ""
