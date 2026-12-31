# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Word-Dateien (DOCX) als Editor-HTML, gemeinsam für Work und Session.

Absätze und Tabellen in Dokumentreihenfolge (Tabellen fielen früher ganz weg, etwa die
Unterschriften eines Antrags), Nummerierung als ``<ol>`` mit Ebenen, Aufzählungen als ``<ul>``,
weiche Zeilenumbrüche als ``<br>``, Links, Inhalte aus Steuerelementen und Überarbeitungen
(ohne gelöschten Text). „Listenabsatz“ ohne Nummerierung bleibt ein normaler Absatz.

Work nutzt den Import für Dokumente (Issue #620, ``apps/work/motions/import_text.py`` mit dem PDF-Teil),
Session für den Word-Import in den Vorlageneditor (Issue #150). Die Ausgabe geht anschließend durch
``apps.common.editor_html.sanitize_editor_html``.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from html import escape, unescape
from io import BytesIO
from typing import Any

logger = logging.getLogger(__name__)

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _w(tag: str) -> str:
    return f"{{{_W_NS}}}{tag}"


#: Inline-Container, deren Läufe zum Absatz gehören (Überarbeitung „eingefügt“, Felder, Steuerelemente …)
_INLINE_CONTAINERS = frozenset(
    _w(t) for t in ("ins", "smartTag", "fldSimple", "customXml", "moveTo", "sdt", "sdtContent", "dir", "bdo")
)
_OL_TYPES = {"lowerLetter": "a", "upperLetter": "A", "lowerRoman": "i", "upperRoman": "I"}
_ALIGNMENTS = {"center": "center", "right": "right", "end": "right"}


@dataclass
class _ListItem:
    level: int
    kind: str  # "ol" oder "ul"
    ol_type: str | None
    start: int
    html: str


def _numbering_formats(document: Any) -> dict[tuple[str, str], str]:
    """(numId, Ebene) → Zahlenformat (decimal, bullet, lowerLetter …) aus numbering.xml."""
    try:
        numbering = document.part.numbering_part.element
    except Exception:
        return {}
    abstract: dict[str, dict[str, str]] = {}
    for definition in numbering.findall(_w("abstractNum")):
        levels: dict[str, str] = {}
        for lvl in definition.findall(_w("lvl")):
            fmt = lvl.find(_w("numFmt"))
            levels[lvl.get(_w("ilvl"), "0")] = fmt.get(_w("val"), "decimal") if fmt is not None else "decimal"
        abstract[definition.get(_w("abstractNumId"), "")] = levels
    formats: dict[tuple[str, str], str] = {}
    for num in numbering.findall(_w("num")):
        ref = num.find(_w("abstractNumId"))
        if ref is None:
            continue
        for ilvl, fmt in abstract.get(ref.get(_w("val"), ""), {}).items():
            formats[(num.get(_w("numId"), ""), ilvl)] = fmt
    return formats


def _num_pr(paragraph: Any) -> tuple[str, str] | None:
    """numId und Ebene aus dem Absatz oder seiner Formatvorlage (inkl. Basisvorlagen)."""
    candidates = [paragraph._p.pPr]
    try:
        style = paragraph.style
        for _ in range(10):  # Basisvorlagen-Kette, gegen Zyklen begrenzt
            if style is None:
                break
            candidates.append(style.element.pPr)
            style = style.base_style
    except Exception:
        pass
    for ppr in candidates:
        if ppr is None or ppr.numPr is None:
            continue
        num_id = ppr.numPr.numId
        if num_id is None:
            continue
        ilvl = ppr.numPr.ilvl
        return str(num_id.val), str(ilvl.val if ilvl is not None else 0)
    return None


def _style_name(paragraph: Any) -> str:
    try:
        return (paragraph.style.name or "").lower() if paragraph.style is not None else ""
    except Exception:
        return ""


def _hyperlink_target(element: Any, paragraph: Any) -> str | None:
    rel_id = element.get(f"{{{_R_NS}}}id")
    if not rel_id:
        return None
    try:
        rel = paragraph.part.rels[rel_id]
    except KeyError:
        return None
    target = str(rel.target_ref) if rel.is_external else ""
    return target if re.match(r"^(?:https?:|mailto:)", target, re.IGNORECASE) else None


def _run_html(run: Any) -> str:
    text = run.text or ""
    if not text:
        return ""
    html = escape(text.replace("\t", " "), quote=False).replace("\n", "<br>")
    if run.bold:
        html = f"<strong>{html}</strong>"
    if run.italic:
        html = f"<em>{html}</em>"
    if run.underline:
        html = f"<u>{html}</u>"
    if run.font is not None and run.font.strike:
        html = f"<s>{html}</s>"
    return html


def _inline_html(container: Any, paragraph: Any) -> str:
    from docx.text.run import Run

    parts: list[str] = []
    for child in container.iterchildren():
        tag = child.tag
        if tag == _w("r"):
            parts.append(_run_html(Run(child, paragraph)))
        elif tag == _w("hyperlink"):
            inner = _inline_html(child, paragraph)
            href = _hyperlink_target(child, paragraph)
            parts.append(f'<a href="{escape(href)}">{inner}</a>' if href and inner else inner)
        elif tag in _INLINE_CONTAINERS:
            parts.append(_inline_html(child, paragraph))
        # w:del, w:moveFrom (gelöschter Text), w:pPr, Kommentarmarken: entfallen
    return "".join(parts)


_ADJACENT_MARKS_RE = re.compile(r"</(strong|em|u|s)><\1>")


def _trim_edge_breaks(html: str) -> str:
    """
    Leerraum und Zeilenumbrüche (``<br>``) am Anfang und Ende entfernen.

    Von beiden Enden her statt mit einem regulären Ausdruck: Ein Muster für das Ende, das an jeder Stelle eines
    langen Leerraums im Absatz neu ansetzt, braucht quadratische Zeit.
    """
    start, end = 0, len(html)
    while start < end:
        if html.startswith("<br>", start):
            start += 4
        elif html[start].isspace():
            start += 1
        else:
            break
    while end > start:
        if html.endswith("<br>", start, end):
            end -= 4
        elif html[end - 1].isspace():
            end -= 1
        else:
            break
    return html[start:end]


def _paragraph_inline(paragraph: Any) -> str:
    html = _inline_html(paragraph._p, paragraph)
    # Nur Leerraum/Umbrüche: leerer Absatz
    if not re.sub(r"<br>|<[^>]+>|\s", "", html):
        return ""
    # Word teilt formatierten Text in viele Läufe: <strong>a</strong><strong>b</strong> → <strong>ab</strong>
    html = _ADJACENT_MARKS_RE.sub("", html)
    return _trim_edge_breaks(html)


def _alignment(paragraph: Any) -> str | None:
    ppr = paragraph._p.pPr
    jc = ppr.find(_w("jc")) if ppr is not None else None
    return _ALIGNMENTS.get(jc.get(_w("val"), "")) if jc is not None else None


def _heading_tag(style_name: str) -> str | None:
    if style_name in ("title", "titel") or style_name.startswith(("heading 1", "überschrift 1")):
        return "h1"
    if style_name.startswith(("heading 2", "überschrift 2")):
        return "h2"
    if style_name.startswith(("heading 3", "überschrift 3")):
        return "h3"
    return None


def _render_lists(items: list[_ListItem]) -> str:
    """Verschachtelte Listen aus flachen Einträgen mit Ebene."""
    out: list[str] = []

    def render(start: int, level: int) -> int:
        first = items[start]
        attrs = ""
        if first.kind == "ol":
            if first.ol_type:
                attrs += f' type="{first.ol_type}"'
            if first.start > 1:
                attrs += f' start="{first.start}"'
        out.append(f"<{first.kind}{attrs}>")
        i = start
        while i < len(items) and items[i].level >= level:
            item = items[i]
            if item.level > level:
                # Tiefere Ebene ohne übergeordneten Eintrag: eigene Liste
                i = render(i, item.level)
                continue
            if item.kind != first.kind:
                break
            out.append(f"<li><p>{item.html}</p>")
            i += 1
            while i < len(items) and items[i].level > level:
                i = render(i, items[i].level)
            out.append("</li>")
        out.append(f"</{first.kind}>")
        return i

    index = 0
    while index < len(items):
        index = render(index, items[index].level)
    return "".join(out)


#: Höchstens so viele Zellen wandelt der Import je Tabelle um; darüber rettet er nur den Text (``docx_to_html``)
MAX_TABLE_CELLS = 20_000

#: Höchstens so viele Zeichen Zelleninhalt erzeugt der Import für alle Tabellen eines Dokuments zusammen. Die
#: Folgezeilen einer über mehrere Zeilen verbundenen Zelle wiederholen den Inhalt der obersten Zelle; ohne Grenze
#: wüchse die Ausgabe mit Inhalt mal Zeilen. Ist das Budget aufgebraucht, rettet der Import nur noch den Text.
MAX_TABLE_HTML_CHARS = 5_000_000


class _TableTooLargeError(Exception):
    """Die Tabelle hat mehr Zellen oder mehr Inhalt, als der Import umwandelt."""


def _table_html(table: Any, chars: list[int] | None = None) -> str:
    """
    Tabelle als HTML. Gelesen werden die tatsächlichen Zellen jeder Zeile (``w:tc``), nicht ``row.cells``:
    python-docx entfaltet dort jede Zelle so oft, wie ihre Spanne (``gridSpan``) angibt, und die Spanne steht
    ungeprüft in der Datei. Eine über mehrere Spalten verbundene Zelle erscheint so von selbst einmal. Bei einer
    über mehrere Zeilen verbundenen Zelle steht in den Folgezeilen wie bisher der Inhalt der obersten Zelle.

    ``chars`` ist das verbleibende Zeichenbudget des Dokuments (ein Element, wird fortgeschrieben).
    """
    from docx.table import _Cell

    rows: list[str] = []
    has_text = False
    budget = MAX_TABLE_CELLS
    if chars is None:
        chars = [MAX_TABLE_HTML_CHARS]
    # Rasterspalte -> Zelle, die dort eine Verbindung über mehrere Zeilen beginnt bzw. zuletzt eigenen Inhalt hatte
    above: dict[int, Any] = {}
    for row in table.rows:
        cells_html: list[str] = []
        row_has_text = False
        # Zeilen können am Anfang Rasterspalten überspringen (``gridBefore``)
        offset = int(getattr(row._tr, "grid_before", 0) or 0)
        for tc in row._tr.tc_lst:
            budget -= 1
            if budget < 0:
                raise _TableTooLargeError
            source = tc
            if tc.vMerge == "continue":
                source = above.get(offset, tc)
            else:
                above[offset] = tc
            offset += max(int(tc.grid_span or 1), 1)
            cell = _Cell(source, table)
            inner = "".join(f"<p>{html}</p>" for html in (_paragraph_inline(p) for p in cell.paragraphs) if html)
            chars[0] -= len(inner)
            if chars[0] < 0:
                raise _TableTooLargeError
            row_has_text = row_has_text or bool(inner)
            cells_html.append(f"<td>{inner or '<p></p>'}</td>")
        if row_has_text:  # leere Abstandszeilen entfallen
            has_text = True
            rows.append("<tr>" + "".join(cells_html) + "</tr>")
    if not has_text:
        return ""  # leere Layout-Tabellen (z. B. Briefkopf-Raster) entfallen
    return "<table><tbody>" + "".join(rows) + "</tbody></table>"


def _table_text(table: Any) -> str:
    """
    Text einer Tabelle für den Rückfall ohne Tabellenaufbau: jeder Absatz einmal, Absätze durch Leerzeichen getrennt.

    Gelesen werden die Textknoten (``w:t``) je Absatz; Tabulatoren und Umbrüche im Absatz trennen wie ein
    Leerzeichen, damit aus „10“ und „20“ nicht „1020“ wird. ``itertext()`` über die Tabelle lieferte denselben Text
    mehrfach, weil die Elemente von python-docx ihren Text auch selbst ausgeben.
    """
    text_tag = _w("t")
    breaks = {_w("tab"), _w("br"), _w("cr")}
    paragraphs = []
    for paragraph in table._tbl.iter(_w("p")):
        pieces = []
        for node in paragraph.iter():
            if node.tag == text_tag:
                pieces.append(node.text or "")
            elif node.tag in breaks:
                pieces.append(" ")
        text = " ".join("".join(pieces).split())
        if text:
            paragraphs.append(text)
    return " ".join(paragraphs)


def _iter_blocks(parent: Any, container: Any) -> Any:
    """Absätze und Tabellen in Dokumentreihenfolge, auch innerhalb von Inhaltssteuerelementen."""
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    for child in parent.iterchildren():
        if child.tag == _w("p"):
            yield Paragraph(child, container)
        elif child.tag == _w("tbl"):
            yield Table(child, container)
        elif child.tag == _w("sdt"):
            content = child.find(_w("sdtContent"))
            if content is not None:
                yield from _iter_blocks(content, container)


#: Grenzen des entpackten DOCX-Pakets. python-docx liest jedes Teil vollständig in den Speicher und baut aus den
#: XML-Teilen Bäume, die ein Vielfaches ihrer Größe belegen; geprüft war bisher nur die gepackte Größe der Datei.
MAX_DOCX_PARTS = 5_000
MAX_DOCX_XML_BYTES = 25 * 1024 * 1024
MAX_DOCX_TOTAL_BYTES = 150 * 1024 * 1024


class DocxTooLargeError(ValueError):
    """Das entpackte DOCX-Paket ist größer, als der Import im laufenden Seitenaufruf verarbeitet."""


def check_docx_package(data: bytes) -> None:
    """
    Entpackte Größe eines DOCX-Pakets prüfen, bevor python-docx es liest (``DocxTooLargeError``).

    Maßgeblich sind die Größen aus dem Verzeichnis des Archivs. Diese setzt der Absender; dass ein Teil beim Lesen
    nicht größer wird als angegeben, stellt erst ``_paket_mit_wahren_groessen`` sicher. Kein gültiges Archiv ist kein
    Fall für diese Prüfung; das meldet python-docx wie bisher.
    """
    import zipfile

    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            parts = archive.infolist()
    except zipfile.BadZipFile:
        return
    if len(parts) > MAX_DOCX_PARTS:
        raise DocxTooLargeError("zu viele Teile")
    total = sum(part.file_size for part in parts)
    xml = sum(part.file_size for part in parts if part.filename.lower().endswith((".xml", ".rels")))
    if total > MAX_DOCX_TOTAL_BYTES or xml > MAX_DOCX_XML_BYTES:
        raise DocxTooLargeError("entpackt zu groß")


#: Stückgröße beim Entpacken eines Teils (``_paket_mit_wahren_groessen``)
_DOCX_LESEBLOCK = 1024 * 1024


def _paket_mit_wahren_groessen(data: bytes) -> bytes:
    """
    Das Paket neu verpackt, jedes Teil höchstens so groß wie im Verzeichnis angegeben.

    ``ZipFile.read``, mit dem python-docx die Teile liest, entpackt ein Teil in einem einzigen Schritt (bis 2 GiB)
    und kürzt erst danach auf die angegebene Größe: Ein Teil mit kleiner Angabe und großem Strom belegte so den
    Speicher, obwohl ``check_docx_package`` die Angaben geprüft hat. Hier wird jedes Teil in Stücken gelesen, die
    ``zipfile`` auf die angegebene Größe begrenzt (zusammen höchstens ``MAX_DOCX_TOTAL_BYTES``), und unkomprimiert
    in ein neues Paket geschrieben; python-docx liest nur dieses.

    Nur ein Verzeichnis, das sich nicht öffnen lässt, gibt die Daten unverändert zurück (kein Archiv: das meldet
    python-docx wie bisher). Fehler beim Lesen eines Teils (etwa eine falsche Prüfsumme) gehen an den Aufrufer, nie
    zurück zum ursprünglichen Paket.
    """
    import zipfile

    try:
        archive = zipfile.ZipFile(BytesIO(data))
    except zipfile.BadZipFile:
        return data
    ausgabe = BytesIO()
    gelesen = 0
    with archive, zipfile.ZipFile(ausgabe, "w", zipfile.ZIP_STORED) as neu:
        for info in archive.infolist():
            if info.is_dir():
                continue
            stuecke: list[bytes] = []
            with archive.open(info) as teil:
                while stueck := teil.read(_DOCX_LESEBLOCK):
                    gelesen += len(stueck)
                    if gelesen > MAX_DOCX_TOTAL_BYTES:
                        raise DocxTooLargeError("entpackt zu groß")
                    stuecke.append(stueck)
            neu.writestr(info.filename, b"".join(stuecke))
    return ausgabe.getvalue()


def docx_to_html(data: bytes) -> str:
    """Editor-HTML aus einer DOCX-Datei (vor der Bereinigung durch die Positivliste)."""
    from docx import Document
    from docx.table import Table

    check_docx_package(data)
    document = Document(BytesIO(_paket_mit_wahren_groessen(data)))
    formats = _numbering_formats(document)
    body = document.element.body
    container = document._body

    parts: list[str] = []
    pending: list[_ListItem] = []
    counters: dict[tuple[str, int], int] = {}
    table_chars = [MAX_TABLE_HTML_CHARS]

    def flush() -> None:
        if pending:
            parts.append(_render_lists(pending))
            pending.clear()

    for block in _iter_blocks(body, container):
        if isinstance(block, Table):
            flush()
            try:
                parts.append(_table_html(block, table_chars))
            except Exception as exc:  # unregelmäßige Tabellen: Text der Zellen retten
                logger.warning("DOCX-Tabelle nicht lesbar: %s", type(exc).__name__)
                text = _table_text(block)
                if text:
                    parts.append(f"<p>{escape(text, quote=False)}</p>")
            continue

        inline = _paragraph_inline(block)
        if not inline:
            continue
        style_name = _style_name(block)
        heading = _heading_tag(style_name)
        if heading:
            # Überschriften mit Gliederungsnummer bleiben Überschriften
            flush()
            parts.append(f"<{heading}>{inline}</{heading}>")
            continue
        num = _num_pr(block)
        fmt = formats.get(num, "decimal") if num else None
        if num and num[0] != "0" and fmt != "none":
            level = int(num[1]) if num[1].isdecimal() else 0
            key = (num[0], level)
            counters[key] = counters.get(key, 0) + 1
            # Eine höhere Ebene beginnt die tieferen neu (Word-Standard)
            for other in [k for k in counters if k[0] == num[0] and k[1] > level]:
                del counters[other]
            kind = "ul" if fmt == "bullet" else "ol"
            pending.append(
                _ListItem(level=level, kind=kind, ol_type=_OL_TYPES.get(fmt or ""), start=counters[key], html=inline)
            )
            continue
        if style_name.startswith("list bullet"):
            pending.append(_ListItem(level=0, kind="ul", ol_type=None, start=1, html=inline))
            continue

        flush()
        if style_name == "quote" or style_name.startswith(("block", "intense quote")):
            parts.append(f"<blockquote><p>{inline}</p></blockquote>")
            continue
        align = _alignment(block)
        style = f' style="text-align: {align}"' if align else ""
        parts.append(f"<p{style}>{inline}</p>")
    flush()
    return "\n".join(p for p in parts if p)


def html_to_text(html: str) -> str:
    """Suchtext aus Editor-HTML: Blöcke als Zeilen, Tags entfernt."""
    text = re.sub(r"<br\s*/?>|</(?:p|h[1-6]|li|td|tr|blockquote)>", "\n", html)
    text = unescape(re.sub(r"<[^>]+>", "", text))
    return "\n".join(line.strip() for line in text.splitlines() if line.strip())
