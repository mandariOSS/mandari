# SPDX-License-Identifier: AGPL-3.0-or-later
"""Einbettungsdienst über die OpenAI-kompatible Schnittstelle (Issue #1694)."""

from __future__ import annotations

import dataclasses
from typing import Any

import httpx
import pytest
from django.core.cache import cache
from django.test import override_settings

from insight_search.vektor import einbettung

DIENST = einbettung.Einbettungsdienst(
    name="lokal", base_url="http://einbettung:80/v1/", modell="BAAI/bge-m3", api_key="geheim"
)


class _Antwort:
    def __init__(self, status: int, daten: Any = None, headers: dict[str, str] | None = None) -> None:
        self.status_code = status
        self._daten = daten
        self.headers = headers or {}

    def json(self) -> Any:
        return self._daten


@pytest.fixture
def aufrufe(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """httpx.post ohne Netz: Antwort mit Vektoren der Länge 2 (umgekehrte Reihenfolge, wie manche Dienste)."""
    liste: list[dict[str, Any]] = []

    def post(url: str, *, json: dict[str, Any], headers: dict[str, str], timeout: float) -> _Antwort:
        liste.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        daten = [{"index": i, "embedding": [3.0, 4.0 + i]} for i in range(len(json["input"]))]
        return _Antwort(200, {"data": list(reversed(daten))})

    monkeypatch.setattr(httpx, "post", post)
    return liste


@override_settings(VEKTOR_DIMENSIONEN=2)
def test_reihenfolge_normierung_und_stapel(aufrufe: list[dict[str, Any]]) -> None:
    vektoren = DIENST.einbetten([f"Text {i}" for i in range(einbettung.STAPEL + 3)])

    assert len(aufrufe) == 2
    assert aufrufe[0]["url"] == "http://einbettung:80/v1/embeddings"
    assert aufrufe[0]["json"]["model"] == "BAAI/bge-m3"
    assert aufrufe[0]["headers"] == {"Authorization": "Bearer geheim"}
    assert vektoren[0] == pytest.approx([0.6, 0.8])
    assert all(abs(sum(w * w for w in v) - 1) < 1e-9 for v in vektoren)


def test_schluessel_nie_im_repr() -> None:
    assert "geheim" not in repr(DIENST)


@pytest.mark.parametrize(
    ("antwort", "fehler"),
    [
        (_Antwort(429), einbettung.EinbettungNichtVerfuegbarError),
        (_Antwort(503), einbettung.EinbettungNichtVerfuegbarError),
        (_Antwort(401), einbettung.EinbettungAbgelehntError),
        (_Antwort(200, {"daten": []}), einbettung.EinbettungAbgelehntError),
        (_Antwort(200, {"data": [{"index": 0, "embedding": [1.0, 0.0, 0.0]}]}), einbettung.EinbettungAbgelehntError),
    ],
)
@override_settings(VEKTOR_DIMENSIONEN=2)
def test_fehler(monkeypatch: pytest.MonkeyPatch, antwort: _Antwort, fehler: type[Exception]) -> None:
    monkeypatch.setattr(httpx, "post", lambda *a, **k: antwort)

    with pytest.raises(fehler):
        DIENST.einbetten(["Text"])


@override_settings(VEKTOR_DIMENSIONEN=2)
def test_mit_versuchen_wartet_der_stapel_bei_ueberlastung(monkeypatch: pytest.MonkeyPatch) -> None:
    antworten = [_Antwort(429), _Antwort(503), _Antwort(200, {"data": [{"index": 0, "embedding": [3.0, 4.0]}]})]
    gewartet: list[float] = []
    monkeypatch.setattr(httpx, "post", lambda *a, **k: antworten.pop(0))
    monkeypatch.setattr(einbettung.time, "sleep", gewartet.append)

    vektoren = dataclasses.replace(DIENST, versuche=3).einbetten(["Text"])

    assert vektoren[0] == pytest.approx([0.6, 0.8])
    assert len(gewartet) == 2
    assert einbettung.WARTE_ANFANG <= gewartet[0] <= 2 * einbettung.WARTE_ANFANG
    assert 2 * einbettung.WARTE_ANFANG <= gewartet[1] <= 4 * einbettung.WARTE_ANFANG


@override_settings(VEKTOR_DIMENSIONEN=2)
def test_wartezeit_laut_retry_after(monkeypatch: pytest.MonkeyPatch) -> None:
    antworten = [
        _Antwort(429, headers={"retry-after": "1"}),
        _Antwort(429, headers={"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}),
        _Antwort(200, {"data": [{"index": 0, "embedding": [3.0, 4.0]}]}),
    ]
    gewartet: list[float] = []
    monkeypatch.setattr(httpx, "post", lambda *a, **k: antworten.pop(0))
    monkeypatch.setattr(einbettung.time, "sleep", gewartet.append)

    dataclasses.replace(DIENST, versuche=3).einbetten(["Text"])

    assert 1.0 <= gewartet[0] <= 2.0  # nach Retry-After
    assert 2 * einbettung.WARTE_ANFANG <= gewartet[1] <= 4 * einbettung.WARTE_ANFANG  # Datum: eigene Wartezeit


def test_versuche_enden_mit_dem_fehler_und_abgelehnt_wird_nie_wiederholt(monkeypatch: pytest.MonkeyPatch) -> None:
    aufrufe: list[int] = []
    monkeypatch.setattr(einbettung.time, "sleep", lambda _: None)

    def post(*_: Any, **__: Any) -> _Antwort:
        aufrufe.append(1)
        return _Antwort(429)

    monkeypatch.setattr(httpx, "post", post)
    with pytest.raises(einbettung.EinbettungNichtVerfuegbarError):
        dataclasses.replace(DIENST, versuche=4).einbetten(["Text"])
    assert len(aufrufe) == 4

    def abgelehnt(*_: Any, **__: Any) -> _Antwort:
        aufrufe.append(1)
        return _Antwort(401)

    aufrufe.clear()
    monkeypatch.setattr(httpx, "post", abgelehnt)
    with pytest.raises(einbettung.EinbettungAbgelehntError):
        dataclasses.replace(DIENST, versuche=4).einbetten(["Text"])
    assert len(aufrufe) == 1


def test_wartezeit_nie_ueber_der_grenze(monkeypatch: pytest.MonkeyPatch) -> None:
    gewartet: list[float] = []
    monkeypatch.setattr(einbettung.time, "sleep", gewartet.append)
    monkeypatch.setattr(einbettung.random, "random", lambda: 0.99)
    monkeypatch.setattr(httpx, "post", lambda *a, **k: _Antwort(429, headers={"retry-after": "60"}))

    with pytest.raises(einbettung.EinbettungNichtVerfuegbarError):
        dataclasses.replace(DIENST, versuche=8).einbetten(["Text"])

    assert len(gewartet) == 7
    assert max(gewartet) <= einbettung.WARTE_HOECHSTENS


def test_lauf_ueber_den_bestand_wartet_bei_ueberlastung(monkeypatch: pytest.MonkeyPatch) -> None:
    from insight_search.management.commands import vektorindex

    monkeypatch.setattr(einbettung, "dienst_fuer_dokumente", lambda: DIENST)

    assert DIENST.versuche == 1
    assert vektorindex.Command._dienst().versuche == vektorindex.VERSUCHE_BESTAND > 1


def test_netzfehler_heisst_nicht_verfuegbar(monkeypatch: pytest.MonkeyPatch) -> None:
    def post(*_: Any, **__: Any) -> None:
        raise httpx.ConnectTimeout("zu langsam")

    monkeypatch.setattr(httpx, "post", post)

    with pytest.raises(einbettung.EinbettungNichtVerfuegbarError):
        DIENST.einbetten(["Text"])


@override_settings(VEKTOR_LOKAL_URL="", VEKTOR_DOKUMENTE="lokal")
def test_ohne_lokalen_dienst_keine_anfragevektoren() -> None:
    assert einbettung.lokaler_dienst() is None
    assert einbettung.dienst_fuer_dokumente() is None
    assert einbettung.anfrage_vektor("Radwege an Schulen") is None


@override_settings(VEKTOR_LOKAL_URL="http://einbettung:80/v1", VEKTOR_DIMENSIONEN=2)
def test_anfragevektor_ueber_den_lokalen_dienst_mit_cache(aufrufe: list[dict[str, Any]]) -> None:
    cache.clear()

    erster = einbettung.anfrage_vektor("  Radwege   an Schulen ")
    zweiter = einbettung.anfrage_vektor("Radwege an Schulen")

    # Im Cache als float16 (2 Byte je Dimension)
    assert erster == pytest.approx([0.6, 0.8])
    assert zweiter == pytest.approx([0.6, 0.8], abs=1e-3)
    assert len(aufrufe) == 1
    assert aufrufe[0]["json"]["input"] == ["Radwege an Schulen"]
    assert aufrufe[0]["timeout"] == einbettung.ANFRAGE_TIMEOUT
    assert "Authorization" not in aufrufe[0]["headers"]


@override_settings(VEKTOR_LOKAL_URL="http://einbettung:80/v1", VEKTOR_DIMENSIONEN=2)
def test_anfragevektor_ohne_dienst_heisst_nur_woerter(monkeypatch: pytest.MonkeyPatch) -> None:
    cache.clear()
    aufrufe: list[str] = []

    def post(*_: Any, **__: Any) -> _Antwort:
        aufrufe.append("post")
        return _Antwort(503)

    monkeypatch.setattr(httpx, "post", post)

    assert einbettung.anfrage_vektor("Radwege an Schulen") is None
    # Danach eine Pause: Die nächsten Suchen warten nicht erneut auf den gestörten Dienst
    assert einbettung.anfrage_vektor("Schulwege") is None
    assert aufrufe == ["post"]


@override_settings(VEKTOR_DOKUMENTE="anbieter", VEKTOR_ANBIETER_MODELL="bge-m3")
def test_anbieter_ueber_die_ki_einstellungen_ohne_die_schalter_der_funktionen(monkeypatch: pytest.MonkeyPatch) -> None:
    """``VEKTOR_DOKUMENTE=anbieter`` ist der Schalter; „KI im Bürgerportal“ darf aus bleiben."""
    from apps.common import ki_anbieter

    def nie(*_args: object) -> None:
        raise AssertionError("der Schalter des Bürgerportals gilt hier nicht")

    monkeypatch.setattr(ki_anbieter, "endpunkt_fuer_insight", nie)
    monkeypatch.setattr(ki_anbieter, "endpunkt_der_einstellungen", lambda: "kein Schlüssel gespeichert")
    assert einbettung.dienst_fuer_dokumente() is None

    endpunkt = ki_anbieter.KiEndpunkt(
        anbieter="hetzner",
        anzeigename="Hetzner",
        verarbeitungsort="EU",
        base_url="https://inference.example/v1",
        api_key="schluessel",
        modell="chatmodell",
    )
    monkeypatch.setattr(ki_anbieter, "endpunkt_der_einstellungen", lambda: endpunkt)
    dienst = einbettung.dienst_fuer_dokumente()

    assert dienst is not None
    assert dienst.base_url == "https://inference.example/v1"
    assert dienst.modell == "bge-m3" and dienst.api_key == "schluessel"
