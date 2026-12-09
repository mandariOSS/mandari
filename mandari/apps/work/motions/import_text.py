# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Text und Gliederung importierter Dateien für den Editor (Issue #620).

**PDF.** pypdf liefert im einfachen Modus die Wörter zuverlässig, verliert aber je nach
Erzeuger die Zeilen: Manche Dateien kommen als eine einzige Zeile je Seite, andere mit einem
Zeilenumbruch nach jedem Wort. Der Layout-Modus bildet Zeilen und Absatzabstände nach, zerreißt
dafür bei Blocksatz und Zeichenabständen Wörter („Te m p o r e d u z i e r u n g“). Deshalb
kommen die Zeilen aus dem Layout-Modus und die Wortabstände aus dem einfachen Modus. Absätze
entstehen aus Leerzeilen, Aufzählungszeichen und kurzen Zeilen; getrennte Wörter am Zeilenende
werden wieder zusammengesetzt. Früher landete eine ganze Seite in einem einzigen Absatz.

**DOCX.** Der Word-Import liegt seit dem Vorlageneditor von Session (Issue #150) in
``apps/common/dokumentimport.py``; Work importiert ihn weiter von hier.

Die Ausgabe geht anschließend durch ``apps.work.sanitize.sanitize_editor_html``.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from html import escape
from io import BytesIO
from typing import Any

from apps.common.dokumentimport import (
    DocxTooLargeError,
    check_docx_package,
    docx_to_html,
    html_to_text,
)

__all__ = [
    "MAX_PDF_IMPORT_PAGES",
    "MAX_PDF_IMPORT_SECONDS",
    "DocxTooLargeError",
    "check_docx_package",
    "docx_to_html",
    "html_to_text",
    "merge_layout_lines",
    "paragraphs_from_lines",
    "paragraphs_to_html",
    "pdf_page_lines",
    "text_paragraphs",
]

logger = logging.getLogger(__name__)

# =============================================================================
# PDF
# =============================================================================

#: Zeilenanfänge, die einen neuen Absatz beginnen: 1. / 1) / 2.1 / a) / IV. / (3) / Aufzählungszeichen
_LIST_MARKER_RE = re.compile(
    r"^(?:\d{1,2}(?:\.\d{1,2})*[.)]|\d{1,2}(?:\.\d{1,2})+|[a-hA-H][.)]|[IVX]{1,4}\.|\(\d{1,2}\)|\([a-h]\)"
    r"|[•▪◦●■‣∙·*\-–])\s"
)
#: Seitenzahlen in Kopf- oder Fußzeile („3“, „- 3 -“, „Seite 3 von 5“, „3/5“)
_PAGE_NUMBER_RE = re.compile(r"^[-–]?\s*(?:Seite\s+)?\d{1,3}(?:\s*(?:von|/)\s*\d{1,3})?\s*[-–]?$", re.IGNORECASE)
#: Wörter nach einem Ergänzungsstrich („Rats- und Gremienarbeit“) – dort bleibt der Strich stehen
_KEEP_HYPHEN_BEFORE = frozenset({"und", "oder", "bzw.", "bzw", "sowie", "bis", "als", "wie", "u.", "o.", "&"})
_ENDS_WITH_HYPHENATED_WORD_RE = re.compile(r"[A-Za-zÄÖÜäöüß]-$")

#: Kürzer als dieser Anteil einer vollen Zeile: Die Zeile beendet ihren Absatz (Überschrift,
#: Anschrift, letzte Zeile eines Absatzes).
SHORT_LINE_SHARE = 0.6
#: Mindestens dieser Anteil: Die letzte Zeile einer Seite läuft auf der nächsten weiter.
FULL_LINE_SHARE = 0.8


def _extract(page: Any, *, layout: bool) -> str:
    try:
        if layout:
            return str(page.extract_text(extraction_mode="layout") or "")
        return str(page.extract_text() or "")
    except Exception as exc:  # beschädigte Seiten, exotische Schriften
        logger.warning("PDF-Seite nicht lesbar (%s-Modus): %s", "Layout" if layout else "Text", type(exc).__name__)
        return ""


def merge_layout_lines(plain: str, layout: str) -> list[str]:
    """Zeilen aus dem Layout-Modus mit den Wortabständen des einfachen Modus.

    Für jede Layout-Zeile wird ihre Zeichenfolge (ohne Leerraum) im einfachen Text gesucht und
    mit dessen Abständen wiedergegeben. Findet sie sich dort nicht (andere Reihenfolge, etwa
    bei Wasserzeichen oder Spalten), bleibt die Layout-Zeile mit einfachen Leerzeichen stehen.
    Leere Layout-Zeilen bleiben leer – sie tragen die Absatzabstände.
    """
    chars: list[str] = []
    gap_before: list[bool] = []
    pending_gap = False
    for ch in plain:
        if ch.isspace():
            pending_gap = True
            continue
        chars.append(ch)
        gap_before.append(pending_gap)
        pending_gap = False
    stream = "".join(chars)

    lines: list[str] = []
    cursor = 0
    for raw in layout.splitlines():
        key = "".join(raw.split())
        if not key:
            lines.append("")
            continue
        pos = stream.find(key, cursor)
        if pos < 0:
            pos = stream.find(key)
        if pos < 0:
            lines.append(" ".join(raw.split()))
            continue
        end = pos + len(key)
        parts = [chars[pos]]
        for i in range(pos + 1, end):
            if gap_before[i]:
                parts.append(" ")
            parts.append(chars[i])
        lines.append("".join(parts))
        cursor = end
    return lines


#: Grenzen für das Lesen eines PDFs mit Zeilen und Abständen im laufenden Seitenaufruf: Seiten und Gesamtzeit.
#: Darüber hinaus liest der Import nicht weiter; die vollständige Datei bleibt Anhang des Dokuments.
MAX_PDF_IMPORT_PAGES = 500
MAX_PDF_IMPORT_SECONDS = 45.0


def pdf_page_lines(data: bytes) -> tuple[list[list[str]], int] | None:
    """
    Zeilen je Seite (Leerzeilen = Abstand) und Seitenzahl; ``None``, wenn pypdf die Datei nicht öffnet.

    Gelesen wird im aufrufenden Prozess, weil nur pypdf hier Zeilen und Abstände liefert. Vorher liest ein eigener
    Prozess mit Speicher- und Zeitgrenze die Textebene (``pdf_readable_within_limits``); scheitert er an einer
    Grenze, gilt die Datei hier als nicht lesbar (``None``) und geht wie ein Scan an die Texterkennung. Die Liste
    kann kürzer sein als die Seitenzahl (``MAX_PDF_IMPORT_PAGES``, ``MAX_PDF_IMPORT_SECONDS``).
    """
    import time

    from insight_core.services.document_extraction import pdf_readable_within_limits

    if not pdf_readable_within_limits(data):
        logger.warning("PDF nicht innerhalb der Grenzen lesbar, weiter mit der Texterkennung")
        return None
    try:
        from pypdf import PdfReader

        reader = PdfReader(BytesIO(data))
        pages = list(reader.pages)
    except Exception as exc:
        logger.warning("PDF nicht lesbar: %s", type(exc).__name__)
        return None

    result: list[list[str]] = []
    deadline = time.monotonic() + MAX_PDF_IMPORT_SECONDS
    for page in pages[:MAX_PDF_IMPORT_PAGES]:
        if time.monotonic() > deadline:
            logger.warning("PDF-Import: Zeitgrenze nach %s von %s Seiten", len(result), len(pages))
            break
        plain = _extract(page, layout=False)
        if not plain.strip():
            result.append([])
            continue
        layout = _extract(page, layout=True)
        result.append(merge_layout_lines(plain, layout) if layout.strip() else plain.splitlines())
    return result, len(pages)


def _without_page_numbers(lines: list[str]) -> list[str]:
    """Entfernt eine reine Seitenzahl als erste oder letzte Textzeile der Seite."""
    content = [i for i, line in enumerate(lines) if line.strip()]
    drop = {i for i in (content[:1] + content[-1:]) if _PAGE_NUMBER_RE.match(lines[i].strip())}
    return [line for i, line in enumerate(lines) if i not in drop]


def _join_lines(lines: list[str]) -> str:
    """Setzt umbrochene Zeilen zu einem Absatz zusammen (inkl. Silbentrennung)."""
    text = lines[0]
    for nxt in lines[1:]:
        if _ENDS_WITH_HYPHENATED_WORD_RE.search(text):
            first_word = nxt.split(" ", 1)[0]
            if nxt[:1].islower() and first_word not in _KEEP_HYPHEN_BEFORE:
                text = text[:-1] + nxt  # getrenntes Wort: gynäko-/logische
            elif nxt[:1].isupper() or nxt[:1].isdigit():
                text += nxt  # Bindestrich-Wort: Ad-hoc-/Maßnahmen, E-/Mail
            else:
                text += " " + nxt  # Ergänzungsstrich: Rats-/und Gremienarbeit
        else:
            text += " " + nxt
    return " ".join(text.split())


def paragraphs_from_lines(pages: list[list[str]], blank_separates: bool = False) -> list[str]:
    """Absätze aus Zeilen je Seite.

    Ein neuer Absatz beginnt nach einem größeren Abstand als dem üblichen Zeilenabstand, bei
    einem Aufzählungszeichen, nach einer Zeile mit Doppelpunkt und nach einer kurzen Zeile.
    Ein Absatz läuft über die Seitengrenze, wenn die letzte Zeile voll ist und die nächste
    klein beginnt.
    """
    entries_per_page: list[list[tuple[str, int]]] = []
    gap_counts: Counter[int] = Counter()
    lengths: list[int] = []
    for lines in pages:
        entries: list[tuple[str, int]] = []
        blank = 0
        for line in _without_page_numbers(lines):
            text = " ".join(line.split())
            if not text:
                blank += 1
                continue
            if entries:
                gap_counts[blank] += 1
            entries.append((text, blank))
            lengths.append(len(text))
            blank = 0
        entries_per_page.append(entries)
    if not lengths:
        return []

    lengths.sort()
    full = lengths[min(len(lengths) - 1, int(len(lengths) * 0.9))]
    # Üblicher Zeilenabstand: der kleinste Abstand, der oft genug vorkommt. Manche Dateien setzen im
    # Layout-Modus zwischen jede Zeile eine Leerzeile – dann trennt erst ein größerer Abstand Absätze.
    # Bei wenigen Zeilen oder Texterkennung (``blank_separates``) trennt jede Leerzeile.
    transitions = sum(gap_counts.values())
    normal_gap = 0
    if not blank_separates and transitions >= 5:
        normal_gap = min((gap for gap, n in gap_counts.items() if n >= 0.2 * transitions), default=0)

    paragraphs: list[str] = []
    current: list[str] = []
    previous: str | None = None
    for entries in entries_per_page:
        for index, (text, gap) in enumerate(entries):
            if previous is None:
                starts_new = True
            elif index == 0:
                starts_new = not (len(previous) >= FULL_LINE_SHARE * full and text[:1].islower())
            else:
                starts_new = (
                    gap > normal_gap
                    or bool(_LIST_MARKER_RE.match(text))
                    or previous.endswith(":")
                    or len(previous) < SHORT_LINE_SHARE * full
                )
            if starts_new and current:
                paragraphs.append(_join_lines(current))
                current = []
            current.append(text)
            previous = text
    if current:
        paragraphs.append(_join_lines(current))
    return paragraphs


def text_paragraphs(text: str) -> list[str]:
    """Absätze aus reinem Text (z. B. Texterkennung): Leerzeilen trennen Seiten und Absätze."""
    return paragraphs_from_lines([text.replace("\r\n", "\n").split("\n")], blank_separates=True)


#: Typografische Ligaturen aus PDF-Schriften (ﬁ, ﬂ …) als einzelne Buchstaben – für Suche und Bearbeitung
_LIGATURES = str.maketrans({"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl", "ﬆ": "st"})


def paragraphs_to_html(paragraphs: list[str]) -> str:
    return "\n".join(f"<p>{escape(p.translate(_LIGATURES), quote=False)}</p>" for p in paragraphs if p.strip())
