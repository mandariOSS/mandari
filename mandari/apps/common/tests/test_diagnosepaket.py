# SPDX-License-Identifier: AGPL-3.0-or-later
"""Diagnosepaket ohne Angaben zu Personen und Installation (deploy/scripts/diagnosepaket.py, #2076, ASST.3.8)."""

from __future__ import annotations

import importlib.util
import re
import time
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[4]
UMGEBUNG = {
    "DOMAIN": "ratsinfo.beispielstadt.example",
    "ALLOWED_HOSTS": "ratsinfo.beispielstadt.example,localhost",
    "POSTGRES_PASSWORD": "sehr-geheim-4711",
    "DATABASE_URL": "postgresql://mandari:anderes-geheimnis@postgres:5432/mandari",
    "SECRET_KEY": "django-geheim-0123",
    "WORKER_HEAVY_MEM_LIMIT": "3g",
    "OIDC_PROVIDER_ENABLED": "true",
}


@pytest.fixture(scope="module")
def paket() -> ModuleType:
    spec = importlib.util.spec_from_file_location("diagnosepaket", REPO / "deploy" / "scripts" / "diagnosepaket.py")
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


@pytest.mark.parametrize(
    ("zeile", "erwartet"),
    [
        ("Mail an anna@example.org gescheitert", r"Mail an <mail-\w{6}> gescheitert"),
        ("203.0.113.7 - GET /insight/", r"<ip-\w{6}> - GET /insight/"),
        ("Client 2001:db8:1::7, Port 443", r"Client <ip-\w{6}>, Port 443"),
        ("GET /insight/suche/?q=Frau+Beispiel&seite=2 200", r"GET /insight/suche/\?<entfernt> 200"),
        ("/work/fraktion-muster/motions/", r"/work/<organisation-\w{6}>/motions/"),
        ("Vorgang 0f8fad5b-d9cb-469f-a165-70867728950e fehlt", r"Vorgang <kennung-\w{6}> fehlt"),
        ("https://ratsinfo.beispielstadt.example/insight/", r"https://<rechner-\w{6}>/insight/"),
        ("host srv-rathaus-01 up", r"host <rechner-\w{6}> up"),
        ("postgresql://mandari:anderes-geheimnis@postgres:5432", r"postgresql://<geheim>@postgres:5432"),
        ("wert sehr-geheim-4711 im Text", r"wert <geheim> im Text"),
        ("Authorization: Bearer abc.def-123456", r"Authorization: Bearer <geheim>"),
        ('{"api_key": "sk-12345", "n": 1}', r'\{"api_key": "<geheim>", "n": 1\}'),
        ("DE89 3704 0044 0532 0130 00 und 0251 4920123", r"<iban-\w{6}> und <rufnummer-\w{6}>"),
    ],
)
def test_angaben_werden_ersetzt(paket: ModuleType, zeile: str, erwartet: str) -> None:
    ergebnis = paket.Anonymisierung(UMGEBUNG, "srv-rathaus-01").text(zeile)
    assert re.fullmatch(erwartet, ergebnis), ergebnis


@pytest.mark.parametrize(
    "zeile",
    [
        "2026-12-31T12:05:33.123456Z worker | Runner gestartet (events_tasks), 127.0.0.1:8000, [::1]:8000",
        "elasticsearch 8.19.27, Python 3.14.2, mandari v0.16.0",
        "ConnectionError: https://ris.muster.example/oparl/v1/body/1 HTTP 503 nach 30.0 s",
        "sha256:c1efdcedd00af2207bddcf9adea4043be7b9ddeadd6a974fbe583f7747a0dc10",
        'Traceback: File "/app/apps/work/motions/services.py", line 446, in _call_endpunkt',
    ],
)
def test_technische_angaben_bleiben_lesbar(paket: ModuleType, zeile: str) -> None:
    assert paket.Anonymisierung(UMGEBUNG, "srv-rathaus-01").text(zeile) == zeile


def test_gleiche_angabe_gleiche_zeichenkette_und_je_paket_neu(paket: ModuleType) -> None:
    text = "203.0.113.7 kommt, 203.0.113.8 kommt, 203.0.113.7 geht"
    erstes, zweites = (paket.Anonymisierung().text(text) for _ in range(2))
    a, b, c = re.findall(r"<ip-\w{6}>", erstes)
    assert a == c != b
    assert erstes != zweites, "zwei Pakete dürfen sich nicht verknüpfen lassen"


def test_einstellungen_nennen_werte_nur_wenn_harmlos(paket: ModuleType, tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("# Kommentar\n" + "\n".join(f"{n}={w}" for n, w in UMGEBUNG.items()) + "\nLEER=\n", encoding="utf-8")
    zeilen = paket.schalter(paket.umgebung_lesen(env)).splitlines()
    assert {"OIDC_PROVIDER_ENABLED=true", "WORKER_HEAVY_MEM_LIMIT=3g", "SECRET_KEY=<gesetzt>", "LEER="} <= set(zeilen)
    assert "DOMAIN=<gesetzt>" in zeilen and "geheim-" not in "\n".join(zeilen)


def test_datei_anonymisieren_ohne_zu_ueberschreiben(
    paket: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    quelle, ziel = tmp_path / "log.txt", tmp_path / "aus.txt"
    quelle.write_text("Mail an anna@example.org", encoding="utf-8")
    argumente = ["--aus", str(quelle), "--nach", str(ziel), "--env", str(tmp_path / "fehlt")]
    assert paket.main(argumente) == 0
    assert "anna" not in ziel.read_text(encoding="utf-8")
    assert "nichts verschickt" in capsys.readouterr().out
    with pytest.raises(FileExistsError):
        paket.main(argumente)


def test_grosse_protokolle_bleiben_schnell(paket: ModuleType) -> None:
    for baustein in ("a", "a.", "0 ", "1:", "/work/", "x@", "token", "A1b2-", "http://", "DE12 ", "?a=b&"):
        beginn = time.perf_counter()
        paket.Anonymisierung(UMGEBUNG).text(baustein * (100_000 // len(baustein)))
        assert time.perf_counter() - beginn < 3, baustein
