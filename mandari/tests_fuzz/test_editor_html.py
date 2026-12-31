# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Positivlisten für HTML mit Zufallsdaten (Issue #2076).

Die Ausgabe wird ohne die Leser der Anwendung geprüft: Sie besteht nur aus Marken in genau der erlaubten Schreibweise
und aus Text ohne spitze Klammern. Was der Browser daraus macht, steht damit fest; ein Skript kann nicht entstehen.
"""

from __future__ import annotations

import re
from html import unescape

from hypothesis import given, settings
from zufallsdaten import veraenderter_text

from apps.common.dokumentformate.docx import docx_schreiben
from apps.common.dokumentformate.modell import lesen
from apps.common.dokumentformate.odt import odt_schreiben
from apps.common.dokumentformate.text import markdown_schreiben, text_schreiben
from apps.common.editor_html import ALLOWED_TAGS, GLOBAL_ATTRS, LINK_SCHEMES, TAG_ATTRS, sanitize_editor_html
from apps.common.schriften import SCHRIFTEN
from apps.work.meetings import sanitize

BILD = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
VORLAGEN = (
    '<h2 style="text-align: center">Antrag</h2><p>Der Rat <strong>beschließt</strong> <em>Folgendes</em>:</p>'
    '<ol start="3" type="a"><li><p>Punkt</p></li></ol><p><a href="https://example.org/?a=1&amp;b=2">Quelle</a></p>',
    '<table class="editor-table" style="border: 1pt solid #ccc"><colgroup><col span="2"></colgroup><tbody><tr>'
    '<th colspan="2" colwidth="120,80">Kopf</th></tr><tr><td rowspan="2">1</td><td>2</td></tr></tbody></table>',
    f'<p style="font-family: Calibri; font-size: 11pt; color: rgb(1, 2, 3)">Text</p><img src="{BILD}" alt="Bild">'
    '<div data-page-break="true" class="page-break"></div><hr>',
    '<ul data-type="taskList"><li data-checked="true"><label><input type="checkbox" checked></label><div>x</div></li>'
    '</ul><span class="comment-mark" data-comment-id="abc">Mark</span><pre><code class="language-py">1 < 2</code></pre>',
)
BAUSTEINE = (
    "<script>alert(1)</script>",
    "<scr<script>ipt>",
    "<svg/onload=alert(1)>",
    "<img src=x onerror=alert(1)>",
    '<a href="javascript:alert(1)">',
    '<a href="java\tscript:alert(1)">',
    '<a href="&#106;avascript:alert(1)">',
    '<a href="data:text/html,<script>">',
    '<p style="background:url(javascript:alert(1))">',
    '<p style="color: red; } body { display: none">',
    "<math><mtext><table><mglyph><style><!--</style><img title='--&gt;&lt;img src=1 onerror=alert(1)&gt;'>",
    "<noscript><p title='</noscript><img src=x onerror=alert(1)>'>",
    "<template>",
    "<plaintext>",
    "<textarea>",
    "<!--",
    "--!>",
    "<![CDATA[",
    "<?php",
    "</",
    "<p",
    '"',
    "'",
    "=",
    "&lt;script&gt;",
    "&#0;",
    "&#xD800;",
    "&",
    "<table>" * 30,
    "<b>" * 200,
    "</b>" * 200,
    '<td colspan="99999">',
    '<ol start="99999">',
)

#: Auch Großbuchstaben und Leerraum: ``<SCRIPT>`` zählt damit als Marke und fällt bei der Positivliste durch
MARKE = re.compile(r'<(/?)([a-z][a-z0-9]*)((?:\s+[a-z-]+(?:="[^"<>]*")?)*)\s*>', re.IGNORECASE)
ATTRIBUT = re.compile(r'\s+([a-z-]+)(?:="([^"<>]*)")?', re.IGNORECASE)
SCHEMA = re.compile(r"^\s*([a-z][a-z0-9+.-]*):", re.IGNORECASE)


def _pruefen(html: str, marken: frozenset[str], attribute: dict[str, frozenset[str]]) -> None:
    rest = MARKE.sub("", html)
    assert "<" not in rest and ">" not in rest, rest[:200]
    for ende, marke, angaben in MARKE.findall(html):
        assert marke in marken
        assert not (ende and angaben)
        for name, roh in ATTRIBUT.findall(angaben):
            assert name in attribute.get(marke, frozenset()) | GLOBAL_ATTRS and attribute, name
            wert = "".join(zeichen for zeichen in unescape(roh) if zeichen > " ")
            schema = SCHEMA.match(wert)
            if name == "href" and schema:
                assert schema.group(1).lower() in LINK_SCHEMES, wert
            if name == "src" and schema:
                assert schema.group(1).lower() in {"http", "https"} or wert.startswith("data:image/"), wert[:60]
            if name == "style":
                assert not re.search(r"url|expression|import|[{}\\@]", wert, re.IGNORECASE), wert


@given(html=veraenderter_text(VORLAGEN, BAUSTEINE))
def test_editor(html: str) -> None:
    sauber = sanitize_editor_html(html)
    _pruefen(sauber, ALLOWED_TAGS, TAG_ATTRS)
    assert sanitize_editor_html(sauber) == sauber, "Beim zweiten Speichern ändert sich nichts mehr"


@given(html=veraenderter_text(VORLAGEN, BAUSTEINE))
def test_redebeitrag(html: str) -> None:
    sauber = sanitize.sanitize_speech_html(html)
    _pruefen(sauber, sanitize.ALLOWED_TAGS, {})
    assert sanitize.sanitize_speech_html(sauber) == sauber


@given(html=veraenderter_text(VORLAGEN, BAUSTEINE))
def test_ausgabe_als_text(html: str) -> None:
    bloecke = lesen(sanitize_editor_html(html))
    text_schreiben(bloecke).encode("utf-8")
    markdown_schreiben(bloecke, titel="Antrag").encode("utf-8")


@given(html=veraenderter_text(VORLAGEN, BAUSTEINE))
def test_ausgabe_als_datei(html: str) -> None:
    """Word und OpenDocument: Steuerzeichen und leere Tabellen dürfen den Export nicht scheitern lassen."""
    angaben = {
        "schrift": next(iter(SCHRIFTEN)),
        "groesse": 11.0,
        "raender": {"top": 25, "right": 20, "bottom": 20, "left": 25},
    }
    sauber = sanitize_editor_html(html)
    assert docx_schreiben(lesen(sauber), **angaben)[:2] == b"PK"
    assert odt_schreiben(lesen(sauber), **angaben)[:2] == b"PK"


test_ausgabe_als_datei = settings(max_examples=max(20, settings().max_examples // 5))(test_ausgabe_als_datei)
