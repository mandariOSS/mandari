# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Kritischer Personenbezug im Ingestor (Issue #1560): Schreibt der Ingestor den Suchindex (Abonnement ``suchindex`` noch
nicht aktiv), gelten dieselben Regeln wie in Django (``mandari_dokumente.personenbezug``). Vorgänge mit Personenbezug
stehen ohne Texte und Namen ihrer Dokumente im Index; das partielle Update überschreibt dabei auch früher geschriebene
Texte.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

from src.indexing.document_builders import file_to_doc, paper_to_doc


def _vorgang(paper_type: str = "Beschlussvorlage", name: str = "Neue Bänke im Südpark") -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        body_id=uuid.uuid4(),
        name=name,
        reference="V/0001/2026",
        paper_type=paper_type,
        date=None,
        oparl_created=None,
        oparl_modified=None,
    )


def _datei(text: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        body_id=uuid.uuid4(),
        name="Anlage 1",
        file_name="einwendung_mustermann.pdf",
        mime_type="application/pdf",
        text_content=text,
        paper_id=uuid.uuid4(),
        meeting_id=None,
        oparl_modified=None,
    )


UNAUFFAELLIG = "Die Verwaltung stellt zwölf Bänke auf."
MIT_ANGABEN = "Frau Erika Mustermann, geb. am 12.08.1964, wohnhaft in der Musterstraße 1"


def test_vorgang_ohne_texte_und_dateinamen() -> None:
    datei = SimpleNamespace(file_name="anlage.pdf", text_content=UNAUFFAELLIG)
    assert paper_to_doc(_vorgang(), files=[datei])["file_contents_preview"] == UNAUFFAELLIG

    # Nach Art, nach den Texten oder weil ein anderes Dokument des Vorgangs Angaben nennt (Abfrage des Speichers)
    for doc in (
        paper_to_doc(_vorgang(paper_type="Bauantrag"), files=[datei]),
        paper_to_doc(_vorgang(), files=[SimpleNamespace(file_name="anlage.pdf", text_content=MIT_ANGABEN)]),
        paper_to_doc(_vorgang(), files=[datei], ohne_volltext=True),
    ):
        assert doc["file_contents_preview"] == "" and doc["file_names"] == []
        # Über Titel und Vorlagennummer bleibt der Vorgang auffindbar
        assert doc["name"] and doc["reference"] == "V/0001/2026"


def test_datei_ohne_text_und_namen() -> None:
    doc = file_to_doc(_datei(UNAUFFAELLIG))
    assert doc["text_content"] == UNAUFFAELLIG and doc["file_name"] == "einwendung_mustermann.pdf"

    for doc in (file_to_doc(_datei(MIT_ANGABEN)), file_to_doc(_datei(UNAUFFAELLIG), vorgang_ohne_volltext=True)):
        assert (doc["text_content"], doc["text_preview"], doc["name"], doc["file_name"]) == ("", "", "Dokument", "")
