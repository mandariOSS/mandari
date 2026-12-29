# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Eigener Abholweg je Quelle (``sync_config["fetch_via"]``, ``src/sync/abholwege.py``): Der Ingestor liest die Objekte bei
einem Dienst der Installation und fragt die Kommune nicht selbst. Ohne Netz und ohne Datenbank.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from mandari_oparl import IdBases

from src.client.source_options import SourceFetchOptions
from src.config import settings
from src.sync import abholwege, datenabgleich
from src.sync import orchestrator as orchestrator_module
from src.sync.orchestrator import SyncOrchestrator, SyncResult
from src.sync.processor import OParlProcessor

ADRESSE = "https://ris.example.de/oparl/system"
FENSTER = {"start": "23:00", "end": "01:00"}
MITTAGS = datetime(2026, 12, 29, 11, 0, tzinfo=UTC)


class _Speicher:
    def __init__(self, source: Any) -> None:
        self.source = source
        self.id_bases = IdBases()

    async def get_source_by_url(self, url: str) -> Any:
        return self.source


class _Weg:
    laeufe: list[tuple[Any, bool]] = []

    def __init__(self, orchestrator: SyncOrchestrator, source: Any) -> None:
        self.source = source

    async def run(self, full: bool = False) -> SyncResult:
        _Weg.laeufe.append((self.source, full))
        return SyncResult(source_url=self.source.url, source_name=self.source.name, success=True, full=full)


class _KeinAbruf:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        raise AssertionError("Quelle mit eigenem Abholweg bei der Kommune abgerufen")


def _quelle(**sync_config: Any) -> SimpleNamespace:
    return SimpleNamespace(id="quelle-1", url=ADRESSE, name="Musterstadt", is_active=True, sync_config=sync_config)


@pytest.fixture
def fehlversuche(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[str, str]]]:
    gemerkt: list[tuple[str, str]] = []

    async def merken(self: Any, url: str, error: str, error_kind: str | None = None) -> None:
        gemerkt.append((url, error))

    monkeypatch.setattr(SyncOrchestrator, "_record_source_failure", merken)
    monkeypatch.setattr(orchestrator_module, "OParlClient", _KeinAbruf)
    monkeypatch.setattr(abholwege, "_wege", {})
    monkeypatch.setattr(settings, "ingestor_modules", "")
    abholwege._module_laden.cache_clear()
    _Weg.laeufe = []
    yield gemerkt
    abholwege._module_laden.cache_clear()


def _orchestrator(source: Any) -> SyncOrchestrator:
    orchestrator = SyncOrchestrator.__new__(SyncOrchestrator)
    orchestrator.storage = _Speicher(source)  # type: ignore[assignment]
    orchestrator.processor = OParlProcessor()
    orchestrator.max_concurrent = 2
    orchestrator._parallel_mode = False
    return orchestrator


@pytest.mark.parametrize("source_type", ["oparl", "scraper:sessionnet"])
@pytest.mark.parametrize("full", [False, True])
async def test_quelle_laeuft_ueber_ihren_weg(fehlversuche: list, source_type: str, full: bool) -> None:
    abholwege.register("dienst", _Weg)
    quelle = _quelle(source_type=source_type, fetch_via="dienst")

    result = await _orchestrator(quelle).sync_body_url(ADRESSE, full=full, body_filter="Musterdorf")

    assert result.success and result.full is full
    assert _Weg.laeufe == [(quelle, full)]
    assert fehlversuche == []


async def test_fehlender_weg_schlaegt_fehl_statt_die_kommune_zu_fragen(fehlversuche: list) -> None:
    result = await _orchestrator(_quelle(fetch_via="dienst")).sync_body_url(ADRESSE)

    assert not result.success
    assert "„dienst“ fehlt" in result.errors[0]
    assert fehlversuche == [(ADRESSE, result.errors[0])]


async def test_abbruch_im_weg_zaehlt_an_der_quelle(fehlversuche: list) -> None:
    class Kaputt(_Weg):
        async def run(self, full: bool = False) -> SyncResult:
            raise ConnectionError("Dienst antwortet nicht")

    abholwege.register("dienst", Kaputt)
    result = await _orchestrator(_quelle(fetch_via="dienst")).sync_body_url(ADRESSE)

    assert not result.success
    assert fehlversuche == [(ADRESSE, "Abholweg „dienst“: ConnectionError: Dienst antwortet nicht")]


async def test_gemeldeter_fehlschlag_zaehlt_einmal_an_der_quelle(fehlversuche: list) -> None:
    class Gescheitert(_Weg):
        async def run(self, full: bool = False) -> SyncResult:
            return SyncResult(source_url=ADRESSE, source_name="Musterstadt", success=False, errors=["Zugang abgelehnt"])

    abholwege.register("dienst", Gescheitert)
    result = await _orchestrator(_quelle(fetch_via="dienst")).sync_body_url(ADRESSE)

    assert not result.success
    assert fehlversuche == [(ADRESSE, "Zugang abgelehnt")]


async def test_halb_geladenes_modul_meldet_nichts_an(
    fehlversuche: list, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    kopf = "from src.sync.abholwege import register\n"
    (tmp_path / "weg_ganz.py").write_text(kopf + "register('ganz', lambda o, s: None)\n", encoding="utf-8")
    (tmp_path / "weg_halb.py").write_text(kopf + "register('halb', lambda o, s: None)\n1 / 0\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(settings, "ingestor_modules", "weg_ganz,weg_halb")

    result = await _orchestrator(_quelle(fetch_via="halb")).sync_body_url(ADRESSE)

    assert "weg_halb: ZeroDivisionError" in result.errors[0]
    assert set(abholwege._wege) == {"ganz"}


def test_leerer_abholweg_ist_keiner() -> None:
    quelle = _quelle(fetch_via="  ")
    assert SourceFetchOptions.from_sync_config(quelle.sync_config).fetch_via is None
    assert not datenabgleich.eigener_abholweg(quelle.sync_config)


async def test_module_der_installation_melden_ihren_weg_an(fehlversuche: list, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ein nicht ladbares Modul hält die anderen nicht auf; seine Quellen nennen es als Grund."""

    class Modul(ModuleType):
        def __init__(self) -> None:
            super().__init__("eigenes_modul")
            abholwege.register("dienst", _Weg)

    class Finder:
        @staticmethod
        def find_spec(name: str, *_: Any) -> Any:
            if name != "eigenes_modul":
                return None
            from importlib.machinery import ModuleSpec

            loader = SimpleNamespace(create_module=lambda spec: Modul(), exec_module=lambda module: None)
            return ModuleSpec(name, loader)  # type: ignore[arg-type]

    monkeypatch.setattr(sys, "meta_path", [Finder, *sys.meta_path])
    monkeypatch.setattr(settings, "ingestor_modules", " gibt_es_nicht , eigenes_modul ")
    try:
        assert (await _orchestrator(_quelle(fetch_via="dienst")).sync_body_url(ADRESSE)).success
        anderer = await _orchestrator(_quelle(fetch_via="anderer")).sync_body_url(ADRESSE)
    finally:
        sys.modules.pop("eigenes_modul", None)

    assert anderer.errors == ["Abholweg „anderer“ fehlt (nicht ladbar: gibt_es_nicht: ModuleNotFoundError)"]


def test_name_nur_einmal_vergeben(fehlversuche: list) -> None:
    abholwege.register("dienst", _Weg)
    abholwege.register("dienst", _Weg)  # dasselbe Modul noch einmal geladen
    with pytest.raises(ValueError, match="schon angemeldet"):
        abholwege.register("dienst", lambda orchestrator, source: _Weg(orchestrator, source))


async def test_abruffenster_haelt_der_dienst_ein(fehlversuche: list, monkeypatch: pytest.MonkeyPatch) -> None:
    """Der Lauf gilt auch mittags, Dateien der Kommune lädt der Ingestor weiter nur im Fenster."""
    ohne = SourceFetchOptions.from_sync_config({"sync_window": FENSTER})
    mit = SourceFetchOptions.from_sync_config({"sync_window": FENSTER, "fetch_via": "dienst"})

    assert ohne.run_window == ohne.sync_window == ohne.full_sync_window is not None
    assert mit.run_window is None and mit.full_sync_window is None
    assert mit.outside_sync_window(MITTAGS)

    abholwege.register("dienst", _Weg)

    class Uhr(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return MITTAGS.astimezone(tz) if tz else MITTAGS.replace(tzinfo=None)

    monkeypatch.setattr(orchestrator_module, "datetime", Uhr)
    result = await _orchestrator(_quelle(sync_window=FENSTER, fetch_via="dienst")).sync_body_url(ADRESSE)
    assert result.success and not result.outside_window
    assert (await _orchestrator(_quelle(sync_window=FENSTER)).sync_body_url(ADRESSE)).outside_window


async def test_kein_datenabgleich_bei_der_kommune(fehlversuche: list) -> None:
    quelle = _quelle(fetch_via="dienst")
    assert datenabgleich.faellig(_quelle()) and not datenabgleich.faellig(quelle)

    ergebnis = await datenabgleich.gleiche_ab(None, quelle, client_factory=_KeinAbruf)
    assert "kein Abruf bei der Kommune" in ergebnis.hinweis
