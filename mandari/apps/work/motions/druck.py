# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Druckansicht eines Dokuments für die Satz-Kette (Issue #1584).

Die Druckansicht setzt den Text mit derselben Kette wie die Seitenansicht des Editors (``frontend/satz/druck.ts``).
Für das PDF geht sie samt allen Dateien an headless Chromium (``apps/common/pdf_chromium.py``); dieselbe Ansicht ist
unter ``documents/<id>/druck/`` im Browser zu sehen (Kontrolle, Druck aus dem Browser).

Das Paket für Chromium baut ``apps/common/satz_druck.py``, das auch Session für Vorlagen nutzt (Issue #150).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django.utils.html import escape

from apps.common import satz_druck
from apps.common.satz_druck import DruckNichtMoeglichError

from .export_service import (
    MAX_PDF_TABLE_CELLS,
    PDF_TABLES_TOO_LARGE,
    ExportTooLargeError,
    clean_editor_html,
    get_signature_text,
    table_cell_count,
)
from .satz import satz_konfig

if TYPE_CHECKING:
    from .models import Motion

__all__ = ["DRUCK_ATTRIBUTE", "DruckNichtMoeglichError", "druck_dateien", "druck_inhalt", "druck_kontext"]

#: data-Attribute, die die Druckansicht braucht (der Export entfernt sonst alle Editor-Attribute)
DRUCK_ATTRIBUTE = frozenset({"data-page-break", "data-rahmen"})


def druck_inhalt(motion: Motion) -> str:
    """Bereinigter Text des Dokuments samt Signaturblock der Vorlage, wie ihn die Druckansicht setzt."""
    # Seitenumbrüche und Tabellen ohne Rahmen (#1600) setzt die Satz-Kette aus den data-Attributen
    inhalt = clean_editor_html(motion.content or "", behalten=DRUCK_ATTRIBUTE)
    if table_cell_count(inhalt) > MAX_PDF_TABLE_CELLS:
        raise ExportTooLargeError(PDF_TABLES_TOO_LARGE)
    signatur = get_signature_text(motion)
    if signatur:
        zeilen = "<br>".join(escape(zeile) for zeile in signatur.splitlines())
        inhalt += f'<p data-signatur="true">{zeilen}</p>'
    return inhalt


def druck_kontext(motion: Motion, *, paket: bool) -> dict[str, Any]:
    """Kontext der Druckansicht; ``paket`` = flache Dateinamen für Chromium statt Adressen der Ablage."""
    konfig = satz_konfig(motion.letterhead)
    # Beim generierten Briefkopf steht der Titel im Kopf der ersten Seite (wie im Editor und im bisherigen PDF)
    konfig["titel"] = motion.title
    # Als Entwurf gekennzeichnet: Wasserzeichen quer über jeder Seite (#1600)
    konfig["wasserzeichen"] = "Entwurf" if motion.draft_mark else ""
    inhalt = druck_inhalt(motion)
    if paket:
        # Chromium liest keine fremden Server: Bilder aus dem Text vorher abgesichert laden und einbetten
        from apps.work.pdf_bilder import inline_remote_images

        inhalt = inline_remote_images(inhalt)
    return {"title": motion.title, "konfig": konfig, "inhalt": inhalt, "paket": paket}


def druck_dateien(motion: Motion) -> dict[str, bytes]:
    """Alle Dateien für die PDF-Erzeugung über Chromium."""
    kontext = druck_kontext(motion, paket=True)
    # Seitenzahl eines treu übernommenen PDFs (#1600) in ihrer eigenen Schrift
    seitenzahl = kontext["konfig"]["briefpapier"].get("seitenzahl")
    return satz_druck.paket(kontext, zusatz_schriften=[seitenzahl["schluessel"]] if seitenzahl else [])
