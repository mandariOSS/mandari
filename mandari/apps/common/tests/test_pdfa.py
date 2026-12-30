# SPDX-License-Identifier: AGPL-3.0-or-later
"""PDF/A-2b aus HTML (Issue #1795): alle Schriften eingebettet, Farbprofil, Metadaten, gleiche Seiten wie sonst."""

from __future__ import annotations

import io
from datetime import UTC, datetime

from pypdf import PdfReader

from apps.common.pdf import html_to_pdf
from apps.common.pdfa import html_to_pdfa
from apps.common.tests.pdfa_pruefung import abweichungen

HTML = """<!DOCTYPE html><html><head><style>
@page { size: a4; margin: 2cm; } body { font-family: Helvetica, Arial; font-size: 11pt; }
code { font-family: Courier; } ul { list-style-type: square; }
</style></head><body>
<h1 style="font-family: 'Times New Roman'">Niederschrift</h1>
<p>Der Rat <b>beschließt</b> <i>einstimmig</i> <b><i>fett kursiv</i></b>: 1.200 € für „Bänke“ – sofort.</p>
<p><font face="Courier">Schreibmaschine</font> <code>x = 1</code> <a href="https://example.org/">Verweis</a></p>
<ul><li>Erstens</li><li>Zweitens ☐ offen ☑ erledigt</li></ul>
<ol><li>Eins</li></ol>
<table><tr><th>Ja</th><td>12</td></tr></table>
</body></html>"""


def test_html_wird_pdfa() -> None:
    zeitpunkt = datetime(2026, 12, 30, 8, 15, tzinfo=UTC)
    pdf = html_to_pdfa(HTML, titel="Niederschrift Rat & Ausschuss", zeitpunkt=zeitpunkt)
    assert abweichungen(pdf) == []
    leser = PdfReader(io.BytesIO(pdf))
    assert leser.metadata is not None
    assert leser.metadata.title == "Niederschrift Rat & Ausschuss"
    assert leser.metadata.creation_date == zeitpunkt
    text = leser.pages[0].extract_text()
    for stelle in ("beschließt", "1.200 €", "„Bänke“", "Schreibmaschine", "[ ] offen", "[x] erledigt"):
        assert stelle in text


def test_das_uebliche_pdf_bleibt_unveraendert() -> None:
    """Die Umwandlung stellt reportlab nur für ihre Dauer um."""
    html_to_pdfa(HTML, titel="A")
    assert any("Helvetica" in problem for problem in abweichungen(html_to_pdf(HTML)))
