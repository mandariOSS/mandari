# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Feste Reihenfolge der Dateien in der Vorschau eines Vorgangs (Issue #527).

Die Vorschau (``file_contents_preview``) hängt die Anfänge der Dateitexte aneinander. Ohne feste Reihenfolge lieferte
die Datenbank die Dateien je nach Lage der Zeilen: Der Vergleich vor dem Umschalten der Suche auf das Abonnement fand
in Darmstadt 33 von 60 Vorgängen, deren Vorschau im Schattenindex dieselben Texte in anderer Reihenfolge enthielt als
im Live-Index. Über der Grenze von 25.000 Zeichen kamen sogar andere Dateien in die Vorschau. Alle drei Wege bauen
die Vorschau jetzt in derselben Reihenfolge wie der Ingestor: nach Kennung der Datei.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from insight_core.models import OParlBody, OParlFile, OParlPaper
from insight_core.services.search_documents import PREVIEW_CHARS_PER_FILE, PREVIEW_CHARS_TOTAL, paper_to_doc
from insight_core.services.search_projection import iter_documents

pytestmark = pytest.mark.django_db

#: Kennungen absichtlich nicht in der Reihenfolge des Anlegens
KENNUNGEN = (
    uuid.UUID("cccccccc-0000-5000-8000-000000000000"),
    uuid.UUID("aaaaaaaa-0000-5000-8000-000000000000"),
    uuid.UUID("bbbbbbbb-0000-5000-8000-000000000000"),
)


def _datei(body: OParlBody, vorgang: OParlPaper, kennung: uuid.UUID, text: str) -> OParlFile:
    return OParlFile.objects.create(
        id=kennung,
        external_id=f"https://ris.example/file/{kennung}",
        body=body,
        paper=vorgang,
        name="Anlage",
        file_name=f"{text[:1]}.pdf",
        mime_type="application/pdf",
        text_content=text,
        text_extraction_status="completed",
    )


def _vorgang(kommune: Any, texte: list[str]) -> OParlPaper:
    body = kommune("Beispielstadt")
    vorgang = OParlPaper.objects.create(external_id=f"https://ris.example/paper/{uuid.uuid4()}", body=body)
    for kennung, text in zip(KENNUNGEN, texte, strict=True):
        _datei(body, vorgang, kennung, text)
    return vorgang


def test_vorschau_nach_kennung_der_datei(kommune: Any) -> None:
    vorgang = _vorgang(kommune, ["C-Beschluss", "A-Vorlage", "B-Anlage"])

    einzeln = paper_to_doc(OParlPaper.objects.get(pk=vorgang.pk))
    vollbau = dict(iter_documents("papers", [vorgang.pk]))[vorgang.pk]

    erwartet = "A-Vorlage\n\nB-Anlage\n\nC-Beschluss"
    assert einzeln["file_contents_preview"] == erwartet
    assert vollbau is not None and vollbau["file_contents_preview"] == erwartet
    assert einzeln["file_names"] == vollbau["file_names"] == ["A.pdf", "B.pdf", "C.pdf"]


def test_ueber_der_grenze_immer_dieselben_dateien(kommune: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Über der Gesamtgrenze bestimmt die Reihenfolge, welche Dateien in die Vorschau kommen."""
    monkeypatch.setattr("insight_core.services.search_documents.PREVIEW_CHARS_TOTAL", 2 * PREVIEW_CHARS_PER_FILE)
    lang = PREVIEW_CHARS_PER_FILE
    vorgang = _vorgang(kommune, ["C" * lang, "A" * lang, "B" * lang])

    einzeln = paper_to_doc(OParlPaper.objects.get(pk=vorgang.pk))
    vollbau = dict(iter_documents("papers", [vorgang.pk]))[vorgang.pk]

    assert vollbau is not None
    assert einzeln["file_contents_preview"] == vollbau["file_contents_preview"]
    assert set(einzeln["file_contents_preview"]) <= {"A", "B", "\n"}
    assert PREVIEW_CHARS_TOTAL > 2 * PREVIEW_CHARS_PER_FILE  # die echte Grenze bleibt unverändert
