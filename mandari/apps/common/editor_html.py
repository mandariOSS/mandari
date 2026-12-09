# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Positivliste für HTML aus dem Editor (Dokumente, Redebeiträge, Vorlagen; Work und Session).

Der Editor (TipTap, ``frontend/editor/index.ts``) erzeugt einen festen Satz an Elementen und
Attributen. Gespeichertes HTML stammt aber vom Client und aus Importen; es wird deshalb beim
Speichern und bei jeder Ausgabe als HTML auf genau diesen Satz reduziert. Im Projekt gibt es
keine Bibliothek dafür (kein bleach/nh3), daher wie in ``apps/work/meetings/sanitize.py`` eine
eigene, bewusst enge Positivliste auf Basis von ``html.parser``:

- nur Elemente und Attribute des Editor-Schemas; Ereignis-Attribute gibt es nie
- Links nur mit http(s), mailto, tel oder relativ; Bilder nur http(s), relativ oder als
  eingebettetes Rasterbild (``data:image/png|jpeg|gif|webp;base64``), dessen Daten mit der Signatur eines
  dieser Formate beginnen
- Tabellenzellen überspannen höchstens ``MAX_TABLE_SPAN`` Spalten und ``MAX_TABLE_ROW_SPAN`` Zeilen
- ``style`` nur mit Ausrichtung, Einzug, Farben, Breiten, einer Schrift des Schriftsatzes (``apps/common/schriften.py``)
  und einer Schriftgröße in Punkt; Klassen nur die des Editors
- Inhalt von ``script``, ``style``, ``iframe`` & Co. entfällt ganz, andere unbekannte
  Elemente fallen weg, ihr Text bleibt
- Text und Attributwerte werden neu maskiert; die Ausgabe ist wohlgeformt und idempotent
"""

from __future__ import annotations

import base64
import re
from collections import Counter
from html import escape
from html.parser import HTMLParser

from django.utils.safestring import SafeString, mark_safe

from apps.common import schriften

ALLOWED_TAGS = frozenset(
    {
        "p",
        "br",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "strong",
        "b",
        "em",
        "i",
        "u",
        "s",
        "strike",
        "del",
        "ins",
        "sub",
        "sup",
        "code",
        "pre",
        "blockquote",
        "hr",
        "ul",
        "ol",
        "li",
        "a",
        "span",
        "mark",
        "div",
        "label",
        "input",
        "img",
        "table",
        "caption",
        "colgroup",
        "col",
        "thead",
        "tbody",
        "tfoot",
        "tr",
        "th",
        "td",
    }
)

VOID_TAGS = frozenset({"br", "hr", "img", "input", "col"})

#: Elemente, deren Inhalt komplett entfällt (Skript, Styles, eingebettete Fremddokumente)
DROP_CONTENT_TAGS = frozenset(
    {
        "script",
        "style",
        "iframe",
        "frame",
        "frameset",
        "object",
        "embed",
        "noscript",
        "noembed",
        "noframes",
        "template",
        "textarea",
        "select",
        "svg",
        "math",
        "title",
        "head",
        "xmp",
        "plaintext",
    }
)

GLOBAL_ATTRS = frozenset(
    {
        "class",
        "style",
        "data-type",
        "data-checked",
        "data-comment-id",
        "data-resolved",
        "data-color",
        "data-page-break",
        "contenteditable",
    }
)

TAG_ATTRS: dict[str, frozenset[str]] = {
    "a": frozenset({"href", "target", "rel"}),
    "img": frozenset({"src", "alt", "title", "width", "height"}),
    "table": frozenset({"data-rahmen"}),
    "td": frozenset({"colspan", "rowspan", "colwidth"}),
    "th": frozenset({"colspan", "rowspan", "colwidth"}),
    "col": frozenset({"span"}),
    "ol": frozenset({"start", "type"}),
    "input": frozenset({"type", "checked", "disabled"}),
    # @-Erwähnung in den Notizen der Fraktionssitzung (Issue #874): erwähnte und erwähnende Mitgliedschaft;
    # Platzhalter im Vorlageneditor von Session (Issue #150): Schlüssel des Werts, den die Ausgabe einsetzt
    "span": frozenset({"data-id", "data-von", "data-platzhalter"}),
}

BOOLEAN_ATTRS = frozenset({"checked", "disabled"})

#: Klassen, die der Editor selbst setzt (Links, Tabellen, Bilder, Kommentare, Seitenumbruch)
ALLOWED_CLASSES = frozenset(
    {
        "text-primary-600",
        "underline",
        "hover:text-primary-700",
        "editor-table",
        "editor-image",
        "comment-mark",
        "comment-mark--resolved",
        "page-break",
        "erwaehnung",
    }
)
_CLASS_PATTERN_RE = re.compile(r"^language-[A-Za-z0-9_+-]{1,40}$")

#: Längster Wert einer erlaubten Stilangabe; längere verwirft die Bereinigung, bevor ein Muster läuft
MAX_STYLE_VALUE = 64
# Die Klammerinhalte haben eine feste Obergrenze und keinen vorangestellten Leerraum-Teil: Zwei Wiederholungen,
# die dieselben Leerzeichen annehmen, brauchen bei langen Eingaben quadratische Zeit
_COLOR = r"(?:#[0-9a-fA-F]{3,8}|rgba?\([\d.,%\s]{1,48}\)|hsla?\([\d.,%\sdeg]{1,48}\)|[a-zA-Z]{3,20})"
_LENGTH = r"(?:0|\d{1,5}(?:\.\d{1,3})?(?:px|em|rem|%|pt|mm|cm))"
STYLE_RULES: dict[str, re.Pattern[str]] = {
    "text-align": re.compile(r"^(?:left|right|center|justify|start|end)$"),
    # Negativ: Tabelle eines treu übernommenen PDFs, die links über den Satzspiegel ragt
    "margin-left": re.compile(rf"^-?{_LENGTH}$"),
    # Absatzformat treu übernommener PDFs (Issue #1600): Abstand vor/nach, Zeilenabstand, Einzüge, Tabulatorweite
    "margin-top": re.compile(rf"^-?{_LENGTH}$"),
    "margin-bottom": re.compile(rf"^-?{_LENGTH}$"),
    # Negativ: Absatz, dessen Zeile im Original über den Satzspiegel ragt
    "margin-right": re.compile(rf"^-?{_LENGTH}$"),
    "line-height": re.compile(rf"^(?:{_LENGTH}|\d(?:\.\d{{1,3}})?)$"),
    "padding-top": re.compile(rf"^{_LENGTH}$"),
    "padding-left": re.compile(rf"^{_LENGTH}$"),
    "padding-right": re.compile(rf"^{_LENGTH}$"),
    "text-indent": re.compile(rf"^-?{_LENGTH}$"),
    "tab-size": re.compile(rf"^{_LENGTH}$"),
    # Auch große Lücken einer Zeile (Unterschriften nebeneinander) stehen als Wortabstand der Leerzeichen davor
    "word-spacing": re.compile(r"^-?\d{1,3}(?:\.\d{1,3})?pt$"),
    "letter-spacing": re.compile(r"^-?0(?:\.\d{1,3})?pt$"),
    "color": re.compile(rf"^{_COLOR}$"),
    "background-color": re.compile(rf"^{_COLOR}$"),
    "width": re.compile(rf"^{_LENGTH}$"),
    "min-width": re.compile(rf"^{_LENGTH}$"),
    # Zellrahmen einer Tabelle mit Rahmen aus einem treu übernommenen PDF (#1600): Stärke, durchgezogen, Farbe
    "border-top": re.compile(rf"^{_LENGTH} solid {_COLOR}$"),
    "border-right": re.compile(rf"^{_LENGTH} solid {_COLOR}$"),
    "border-bottom": re.compile(rf"^{_LENGTH} solid {_COLOR}$"),
    "border-left": re.compile(rf"^{_LENGTH} solid {_COLOR}$"),
}
_PUNKT_RE = re.compile(r"^(\d{1,2}(?:\.\d{1,2})?)pt$")

#: Seiten in der Reihenfolge der CSS-Kurzformen
_SEITEN = ("top", "right", "bottom", "left")
_RAHMEN_KURZFORMEN = ("border-width", "border-style", "border-color")
_RAHMEN_ARTEN = frozenset(
    {"none", "hidden", "dotted", "dashed", "solid", "double", "groove", "ridge", "inset", "outset"}
)
_RAHMEN_BREITE_RE = re.compile(rf"^(?:{_LENGTH}|thin|medium|thick)$")
#: Längste Rahmen-Kurzform: vier Werte, etwa vier verschiedene ``rgb(…)``-Farben (die erzeugten Seitenangaben prüft
#: danach wieder ``MAX_STYLE_VALUE``)
MAX_RAHMEN_KURZFORM = 4 * MAX_STYLE_VALUE
#: Ein Wert einer Kurzform: Farbe mit Klammer (Leerzeichen darin gehören dazu) oder ein Wort
_KURZFORM_TEIL_RE = re.compile(r"(?:rgba?|hsla?)\([^()]{0,48}\)|[^\s()]+")


def _vier_seiten(wert: str) -> list[str] | None:
    """Werte einer Kurzform (1–4 Angaben: oben, rechts, unten, links) je Seite."""
    teile = _KURZFORM_TEIL_RE.findall(wert)
    if not 1 <= len(teile) <= 4 or "".join(teile).replace(" ", "") != wert.replace(" ", ""):
        return None
    oben = teile[0]
    rechts = teile[1] if len(teile) > 1 else oben
    unten = teile[2] if len(teile) > 2 else oben
    links = teile[3] if len(teile) > 3 else rechts
    return [oben, rechts, unten, links]


def _rahmen_teil_gueltig(k: int, teil: str) -> bool:
    """Teil ``k`` eines Rahmens (0 Breite, 1 Art, 2 Farbe) ist gültig."""
    if k == 0:
        return _RAHMEN_BREITE_RE.match(teil) is not None
    if k == 1:
        return teil.lower() in _RAHMEN_ARTEN
    return _COLOR_RE.match(teil) is not None


def _seite_zerlegen(wert: str) -> list[str | None] | None:
    """``border-top`` usw.: [Breite, Art, Farbe] in beliebiger Folge, fehlende Teile ``None``; ungültig: ``None``."""
    teile = _KURZFORM_TEIL_RE.findall(wert)
    if not 1 <= len(teile) <= 3 or "".join(teile).replace(" ", "") != wert.replace(" ", ""):
        return None
    ergebnis: list[str | None] = [None, None, None]
    for teil in teile:
        if teil.lower() in _RAHMEN_ARTEN:
            k = 1
        elif _RAHMEN_BREITE_RE.match(teil):
            k = 0
        else:
            k = 2
        if ergebnis[k] is not None or not _rahmen_teil_gueltig(k, teil):
            return None
        ergebnis[k] = teil
    return ergebnis


def _rahmen_zerlegen(angaben: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """
    Rahmen einer Zelle mit allen vier Seiten je Seite angeben. Der Editor schreibt Stile über das CSSOM (ProseMirror
    setzt ``style.cssText``), und Chromium fasst vier vorhandene Seiten dabei zu ``border-width``, ``border-style`` und
    ``border-color`` zusammen. Ohne Zerlegen verwarf die Positivliste beim Sichern den ganzen Rahmen (#1600).

    Wie die Kaskade im Browser: Breite, Art und Farbe jeder Seite in der Reihenfolge der Angaben, eine spätere gewinnt.
    Ungültige Angaben zählen nicht. Die Seiten stehen an der Stelle der ersten Rahmenangabe.
    """
    if not any(name in _RAHMEN_KURZFORMEN for name, _ in angaben):
        return angaben
    seiten: dict[str, list[str | None]] = {seite: [None, None, None] for seite in _SEITEN}
    ergebnis: list[tuple[str, str]] = []
    stelle: int | None = None
    for name, wert in angaben:
        seite = name.removeprefix("border-")
        if name in _RAHMEN_KURZFORMEN:
            k = _RAHMEN_KURZFORMEN.index(name)
            werte = _vier_seiten(wert) if len(wert) <= MAX_RAHMEN_KURZFORM else None
            # Wie der Browser: Eine ungültige Angabe (``border-width: bogus``) zählt nicht
            if werte is not None and all(_rahmen_teil_gueltig(k, w) for w in werte):
                for s, w in zip(_SEITEN, werte, strict=True):
                    seiten[s][k] = w
        elif name.startswith("border-") and seite in seiten:
            teile = _seite_zerlegen(wert) if len(wert) <= MAX_STYLE_VALUE else None
            if teile is not None:
                seiten[seite] = teile
        else:
            ergebnis.append((name, wert))
            continue
        if stelle is None:
            stelle = len(ergebnis)
    rahmen = [(f"border-{seite}", " ".join(t for t in teile if t)) for seite, teile in seiten.items() if all(teile)]
    stelle = len(ergebnis) if stelle is None else stelle
    return [*ergebnis[:stelle], *rahmen, *ergebnis[stelle:]]


def _schriftgroesse_ok(wert: str) -> bool:
    treffer = _PUNKT_RE.match(wert)
    return treffer is not None and schriften.groesse_zulaessig(float(treffer.group(1)))


def _schriftart_ok(wert: str) -> bool:
    # Genau eine Schrift des Satzes (mit oder ohne Anführungszeichen), kein Stapel: Andere Schriften gibt es im PDF nicht
    return "," not in wert and schriften.finden(wert) is not None


def _schrift_kanonisch(wert: str) -> str:
    """Ein Alias (Calibri, Arial …) wird zum Familiennamen des Satzes; schon richtige Angaben bleiben unverändert."""
    schrift = schriften.finden(wert)
    if schrift is None or wert.strip().strip("\"'") == schrift.name:
        return wert
    return f'"{schrift.name}"'


#: Stilangaben, die eine Prüffunktion statt eines Musters brauchen (Schriftsatz, Grenzen der Größe)
STYLE_CHECKS = {
    "font-family": _schriftart_ok,
    "font-size": _schriftgroesse_ok,
}

_NUMBER_LIST_RE = re.compile(r"^\d{1,5}(?:,\d{1,5})*$")
# \Z statt $: „$“ ließe einen abschließenden Zeilenumbruch zu, den int() schluckt, die Zählung der Tabellenfelder im
# Export aber nicht als Zahl erkennt
_NUMBER_RE = re.compile(r"^\d{1,5}\Z")
_COMMENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_PLATZHALTER_RE = re.compile(r"[a-z_]{1,40}")
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_COLOR_RE = re.compile(rf"^{_COLOR}$")
_SCHEME_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")
_CONTROL_RE = re.compile(r"[\x00-\x20\x7f]+")
_DATA_IMAGE_RE = re.compile(r"^data:image/(?:png|jpeg|jpg|gif|webp);base64,([A-Za-z0-9+/=]+)$")
#: So viele Zeichen der Base64-Daten genügen für die Dateisignatur (16 Zeichen ergeben 12 Bytes)
_SIGNATURE_CHARS = 16
_SIGNATURE_PREFIX_RE = re.compile(r"^[A-Za-z0-9+/]{16}")

#: Größte Spannweite einer Tabellenzelle über Spalten. Der Editor verbindet nur vorhandene Zellen; größere Werte kosten
#: beim Anzeigen und beim PDF-Export Speicher für jedes überspannte Feld, ohne dass es die Zellen dazu gibt.
MAX_TABLE_SPAN = 64
#: Größte Spannweite über Zeilen. Lange Tabellen mit einer verbundenen Zelle am Rand (eine Rubrik über viele Zeilen)
#: sind üblich: Eine enge Grenze nähme ihnen beim Öffnen im Editor still die Verbindung. Die Kosten im PDF-Export
#: begrenzt die Zählung der Tabellenfelder (``export_service.MAX_PDF_TABLE_CELLS``).
MAX_TABLE_ROW_SPAN = 1000

LINK_SCHEMES = frozenset({"http", "https", "mailto", "tel"})
IMAGE_SCHEMES = frozenset({"http", "https"})
REL_TOKENS = frozenset({"noopener", "noreferrer", "nofollow", "ugc"})


def _safe_url(value: str, schemes: frozenset[str]) -> str | None:
    """URL mit erlaubtem Schema oder relativ; sonst ``None``. Steuerzeichen zählen nicht als Trennung."""
    compact = _CONTROL_RE.sub("", value)
    if not compact:
        return None
    match = _SCHEME_RE.match(compact)
    if match is None:
        # Ohne Schema: nur relative Pfade und Anker, keine "\\"-Tricks
        return value.strip() if "\\" not in compact else None
    return value.strip() if match.group(1).lower() in schemes else None


def bildart(data: bytes) -> str:
    """Bildart (``image/png`` …) eines Rasterbilds an seiner Dateisignatur, sonst leer (siehe ``is_raster_image``)."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return ""


def is_raster_image(data: bytes) -> bool:
    """
    Beginnen die Bytes mit der Dateisignatur eines Rasterbilds (PNG, JPEG, GIF, WebP)?

    Die Angabe der Bildart in einer ``data:``-Adresse oder im Antwortkopf eines Servers ist frei wählbar. Was ein
    Programm später mit den Daten tut, entscheidet es am Inhalt: Die PDF-Erzeugung etwa behandelt alles, was wie
    Text beginnt, als Vektorgrafik. Zugelassen ist deshalb nur, was an der Signatur als Rasterbild erkennbar ist.
    """
    return bool(bildart(data))


def _is_raster_data_url(payload: str) -> bool:
    """Signatur am Anfang der Base64-Daten prüfen, ohne das ganze Bild zu dekodieren."""
    if not _SIGNATURE_PREFIX_RE.match(payload):
        # Kürzer als jede Bilddatei oder Füllzeichen am Anfang: nicht eindeutig dekodierbar
        return False
    try:
        return is_raster_image(base64.b64decode(payload[:_SIGNATURE_CHARS]))
    except ValueError:
        return False


def _clean_style(value: str) -> str | None:
    angaben = []
    for declaration in value.split(";"):
        if ":" not in declaration:
            continue
        prop, _, raw = declaration.partition(":")
        angaben.append((prop.strip().lower(), raw.strip()))
    kept = []
    for prop, raw in _rahmen_zerlegen(angaben):
        if len(raw) > MAX_STYLE_VALUE:
            continue
        rule = STYLE_RULES.get(prop)
        check = STYLE_CHECKS.get(prop)
        if (rule is not None and rule.match(raw)) or (check is not None and check(raw)):
            kept.append(f"{prop}: {_schrift_kanonisch(raw) if prop == 'font-family' else raw}")
    return "; ".join(kept) or None


def _clean_class(value: str) -> str | None:
    kept = [c for c in value.split() if c in ALLOWED_CLASSES or _CLASS_PATTERN_RE.match(c)]
    return " ".join(kept) or None


def _clean_attr(tag: str, name: str, value: str | None) -> str | None:
    """Bereinigter Attributwert oder ``None`` (Attribut entfällt)."""
    if name in BOOLEAN_ATTRS:
        return name
    if value is None:
        return None
    if name == "class":
        return _clean_class(value)
    if name == "style":
        return _clean_style(value)
    if name == "href":
        return _safe_url(value, LINK_SCHEMES)
    if name == "src":
        compact = _CONTROL_RE.sub("", value)
        embedded = _DATA_IMAGE_RE.match(compact)
        if embedded is not None:
            # Die Bildart der Adresse genügt nicht: Die Daten selbst müssen ein Rasterbild sein
            return compact if _is_raster_data_url(embedded.group(1)) else None
        return None if compact.lower().startswith("data:") else _safe_url(value, IMAGE_SCHEMES)
    if name == "target":
        return "_blank" if value == "_blank" else None
    if name == "rel":
        tokens = [t for t in value.lower().split() if t in REL_TOKENS]
        return " ".join(tokens) or None
    if name in ("colspan", "rowspan"):
        limit = MAX_TABLE_SPAN if name == "colspan" else MAX_TABLE_ROW_SPAN
        return value if _NUMBER_RE.match(value) and 1 <= int(value) <= limit else None
    if name in ("span", "start", "width", "height"):
        return value if _NUMBER_RE.match(value) else None
    if name == "colwidth":
        return value if _NUMBER_LIST_RE.match(value) else None
    if name == "type":
        if tag == "input":
            return "checkbox" if value.lower() == "checkbox" else None
        return value if value in ("1", "a", "A", "i", "I") else None
    if name == "data-type":
        return value if value in ("taskList", "taskItem", "mention") else None
    if name == "data-rahmen":
        # Tabelle ohne Rahmen oder mit den Rahmen des Originals (treu übernommenes PDF, #1600)
        return value if value in ("ohne", "treu") else None
    if name in ("data-checked", "data-resolved", "data-page-break"):
        return value if value in ("true", "false") else None
    if name in ("data-id", "data-von"):
        return value if _UUID_RE.match(value) else None
    if name == "data-comment-id":
        return value if _COMMENT_ID_RE.match(value) else None
    if name == "data-platzhalter":
        return value if _PLATZHALTER_RE.fullmatch(value) else None
    if name == "data-color":
        return value if len(value) <= MAX_STYLE_VALUE and _COLOR_RE.match(value) else None
    if name == "contenteditable":
        return "false" if value == "false" else None
    if name in ("alt", "title"):
        return value
    return None


class _EditorHtmlParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.open_tags: list[str] = []
        # Wie oft jede Marke gerade offen ist: Die Frage „ist sie offen?“ kostet so nichts, statt bei jeder
        # Endmarke die ganze Liste zu durchsuchen (quadratisch bei vielen offenen Marken)
        self._open_count: Counter[str] = Counter()
        self._drop_depth = 0

    def _render_start(self, tag: str, attrs: list[tuple[str, str | None]]) -> str | None:
        allowed = GLOBAL_ATTRS | TAG_ATTRS.get(tag, frozenset())
        rendered: list[str] = []
        seen: set[str] = set()
        for raw_name, raw_value in attrs:
            name = raw_name.lower()
            if name in seen or name not in allowed:
                continue
            value = _clean_attr(tag, name, raw_value)
            if value is None:
                continue
            seen.add(name)
            rendered.append(f' {name}="{escape(value, quote=True)}"')
        if tag == "img" and "src" not in seen:
            return None  # Bild ohne zulässige Quelle ergibt nichts
        if tag == "input" and "type" not in seen:
            return None  # nur Kontrollkästchen der Aufgabenlisten
        if tag == "a" and "target" in seen and "rel" not in seen:
            rendered.append(' rel="noopener noreferrer nofollow"')
        return f"<{tag}{''.join(rendered)}>"

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if self._drop_depth:
            if tag in DROP_CONTENT_TAGS:
                self._drop_depth += 1
            return
        if tag in DROP_CONTENT_TAGS:
            self._drop_depth = 1
            return
        if tag not in ALLOWED_TAGS:
            return
        rendered = self._render_start(tag, attrs)
        if rendered is None:
            return
        self.parts.append(rendered)
        if tag not in VOID_TAGS:
            self.open_tags.append(tag)
            self._open_count[tag] += 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if self._drop_depth or tag not in ALLOWED_TAGS:
            return
        if tag in VOID_TAGS:
            rendered = self._render_start(tag, attrs)
            if rendered is not None:
                self.parts.append(rendered)
        else:
            # <p/> u. ä.: als leeres Element ausgeben
            rendered = self._render_start(tag, attrs)
            if rendered is not None:
                self.parts.append(f"{rendered}</{tag}>")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._drop_depth:
            if tag in DROP_CONTENT_TAGS:
                self._drop_depth -= 1
            return
        if tag in VOID_TAGS or self._open_count[tag] <= 0:
            return
        while self.open_tags:
            open_tag = self.open_tags.pop()
            self._open_count[open_tag] -= 1
            self.parts.append(f"</{open_tag}>")
            if open_tag == tag:
                break

    def handle_data(self, data: str) -> None:
        if not self._drop_depth and data:
            self.parts.append(escape(data, quote=False))

    def get_html(self) -> str:
        while self.open_tags:
            self.parts.append(f"</{self.open_tags.pop()}>")
        return "".join(self.parts)


def sanitize_editor_html(value: str | None) -> str:
    """HTML aus dem Editor auf die Positivliste reduzieren (Speichern und Ausgabe)."""
    if not value:
        return ""
    parser = _EditorHtmlParser()
    parser.feed(value)
    parser.close()
    return parser.get_html()


def safe_editor_html(value: str | None) -> SafeString:
    """Bereinigtes Editor-HTML, im Template ohne weiteres Maskieren ausgebbar."""
    return mark_safe(sanitize_editor_html(value))
