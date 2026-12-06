# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Standardtexte je Kommune im Ingestor (Issue #1824): Schreibt der Ingestor den Suchindex, fallen die gelernten
Formularzeilen der Kommune wie in Django aus dem Text (``mandari_dokumente.standardtexte``). Die Zeilen liest er aus
der Django-Tabelle ``suche_standardtext``; fehlt sie (älteres Schema), bleibt der Text unverändert.
"""

from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

from mandari_dokumente.standardtexte import normalisiere

from src.indexing.document_builders import file_to_doc, paper_to_doc
from src.storage.database import DatabaseStorage

TEXT = (
    "Zwölf neue Bänke im Südpark\n"
    "Demographie, Gleichstellung, Inklusion, Klimaschutz, Migration\n"
    "Antragstellerin: SPD-Fraktion\n"
    "Der Oberbürgermeister\n"
)
STANDARD = frozenset(
    normalisiere(zeile)
    for zeile in ("Demographie, Gleichstellung, Inklusion, Klimaschutz, Migration", "Der Oberbürgermeister")
)


def _datei(text: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        body_id=uuid.uuid4(),
        name="Vorlage",
        file_name="vorlage.pdf",
        mime_type="application/pdf",
        text_content=text,
        paper_id=None,
        meeting_id=None,
        oparl_modified=None,
    )


def test_datei_und_vorschau_ohne_standardzeilen() -> None:
    doc = file_to_doc(_datei(TEXT), standard=STANDARD)
    assert doc["text_content"] == "Zwölf neue Bänke im Südpark\nAntragstellerin: SPD-Fraktion\n"
    assert "Klimaschutz" not in doc["text_preview"]
    # Ohne gelernte Zeilen unverändert
    assert file_to_doc(_datei(TEXT))["text_content"] == TEXT


def test_vorschau_des_vorgangs_ohne_standardzeilen() -> None:
    vorgang = SimpleNamespace(
        id=uuid.uuid4(),
        body_id=uuid.uuid4(),
        name="Bänke",
        reference="V/0001/2026",
        paper_type="Beschlussvorlage",
        date=None,
        oparl_created=None,
        oparl_modified=None,
    )
    nur_formular = SimpleNamespace(file_name="formular.pdf", text_content="Der Oberbürgermeister\n")
    doc = paper_to_doc(vorgang, files=[nur_formular, _datei(TEXT)], standard=STANDARD)
    assert doc["file_contents_preview"] == "Zwölf neue Bänke im Südpark\nAntragstellerin: SPD-Fraktion"
    assert doc["file_names"] == ["formular.pdf", "vorlage.pdf"]


class _Ergebnis:
    def __init__(self, zeilen: list[str]) -> None:
        self._zeilen = zeilen

    def scalars(self) -> list[str]:
        return self._zeilen


class _Sitzung:
    def __init__(self, zeilen: list[str] | None) -> None:
        self.zeilen = zeilen
        self.parameter: dict[str, Any] = {}

    async def execute(self, _statement: Any, parameter: dict[str, Any]) -> _Ergebnis:
        if self.zeilen is None:
            raise RuntimeError('relation "suche_standardtext" does not exist')
        self.parameter = parameter
        return _Ergebnis(self.zeilen)


def _speicher(sitzung: _Sitzung) -> DatabaseStorage:
    storage = DatabaseStorage(database_url="postgresql+asyncpg://nicht/benutzt")

    @asynccontextmanager
    async def get_session() -> Any:
        yield sitzung

    storage.get_session = get_session  # type: ignore[method-assign]
    return storage


def test_standardzeilen_aus_der_tabelle_und_ohne_tabelle_leer() -> None:
    kommune = uuid.uuid4()
    sitzung = _Sitzung(["der oberbürgermeister"])
    assert asyncio.run(_speicher(sitzung).standardzeilen(kommune)) == frozenset({"der oberbürgermeister"})
    assert sitzung.parameter == {"id": kommune}
    assert asyncio.run(_speicher(_Sitzung(None)).standardzeilen(kommune)) == frozenset()
