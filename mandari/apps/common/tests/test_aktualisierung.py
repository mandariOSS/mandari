# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Automatische Updates, Seite der Anwendung (Issue #1949): welche Version kommt ohne Freigabe, welche wird gemeldet.

``update.sh --auto`` liest die Zeilen von ``manage.py neue_version`` (test_update_skript.py); hier stehen die Regeln.
Kein Test fragt GitHub: ``httpx.get`` ist ersetzt.
"""

from __future__ import annotations

import io
from typing import Any

import httpx
import pytest
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.common import aktualisierung
from apps.common.aktualisierung import Version
from apps.common.doctor import Kontext, Status
from apps.common.doctor.version import pruefe_aktualisierung

LAUFEND = Version(0, 16, 1)


def _release(tag: str, text: str = "", **mehr: Any) -> dict[str, Any]:
    return {"tag_name": tag, "body": text, "draft": False, "prerelease": False, **mehr}


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Antwort der Releases-Liste; der Test füllt sie."""
    releases: list[dict[str, Any]] = []

    def get(url: str, **optionen: Any) -> httpx.Response:
        assert url == aktualisierung.RELEASES and optionen["timeout"]
        return httpx.Response(200, json=releases, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(aktualisierung, "laufende_version", lambda: LAUFEND)
    return releases


def test_die_laufende_version_steht_in_pyproject() -> None:
    assert aktualisierung.laufende_version() >= Version(0, 15, 5)


@pytest.mark.parametrize("tag", ["v0.16", "0.16.1", "v0.16.1-rc1", "probe-basis", "v0.16.1\nZIEL v9.9.9", ""])
def test_nur_release_tags_zaehlen(tag: str) -> None:
    assert aktualisierung.lies_tag(tag) is None


def test_patch_der_linie_und_neue_linie_getrennt() -> None:
    stand = aktualisierung.auswerten(
        LAUFEND,
        [_release(t) for t in ("v0.17.0", "v0.16.10", "v0.16.9", "v0.16.1", "v0.15.9", "v0.17.1")],
    )

    assert (stand.patch, stand.neue_linie) == (Version(0, 16, 10), Version(0, 17, 1))
    assert stand.ziel(aktualisierung.PATCH) == Version(0, 16, 10)
    assert stand.ziel(aktualisierung.ALLE) == Version(0, 17, 1)
    assert stand.ziel("aus") is None


def test_entwuerfe_und_vorabversionen_zaehlen_nicht() -> None:
    stand = aktualisierung.auswerten(LAUFEND, [_release("v0.16.2", prerelease=True), _release("v0.17.0", draft=True)])
    assert (stand.patch, stand.neue_linie) == (None, None)


def test_eine_neue_hauptversion_kommt_nie_von_selbst() -> None:
    stand = aktualisierung.auswerten(LAUFEND, [_release("v1.0.0"), _release("v0.16.2")])

    assert stand.neue_linie == Version(1, 0, 0)
    assert stand.ziel(aktualisierung.ALLE) == Version(0, 16, 2)


def test_sicherheitskorrekturen_der_neuen_linien_auch_aus_uebersprungenen_versionen() -> None:
    sicher = "### Behoben\n- x\n\n### Sicherheit\n- y"
    assert aktualisierung.auswerten(LAUFEND, [_release("v0.18.0"), _release("v0.17.0", sicher)]).sicherheit
    # Die Patch-Version der eigenen Linie kommt ohnehin
    assert not aktualisierung.auswerten(LAUFEND, [_release("v0.17.0"), _release("v0.16.2", sicher)]).sicherheit
    assert not aktualisierung.auswerten(LAUFEND, [_release("v0.17.0", "Mehr Sicherheit beim Anmelden")]).sicherheit


@pytest.mark.parametrize(
    ("modus", "zeilen"),
    [
        ("patch", ["LAUFEND v0.16.1", "ZIEL v0.16.2", "NEU v0.17.0 sicherheit"]),
        ("alle", ["LAUFEND v0.16.1", "ZIEL v0.17.0"]),
    ],
)
def test_ausgabe_fuer_update_sh(github: list[dict[str, Any]], modus: str, zeilen: list[str]) -> None:
    github += [_release("v0.17.0", "### Sicherheit\n- y"), _release("v0.16.2")]
    ausgabe = io.StringIO()
    call_command("neue_version", "--modus", modus, stdout=ausgabe)
    assert ausgabe.getvalue().splitlines() == zeilen


def _stoerung(monkeypatch: pytest.MonkeyPatch, art: str) -> None:
    def get(url: str, **optionen: Any) -> httpx.Response:
        if art == "netz":
            raise httpx.ConnectError("getaddrinfo intern.example fehlgeschlagen")
        antworten: dict[str, dict[str, Any]] = {
            "status": {"status_code": 403},
            "json": {"status_code": 200, "text": "<html>"},
            "form": {"status_code": 200, "json": {"message": "x"}},
        }
        return httpx.Response(**antworten[art], request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", get)


@pytest.mark.parametrize("art", ["netz", "status", "json", "form"])
def test_nicht_abrufbar_ist_ein_fehler_ohne_fremden_text(monkeypatch: pytest.MonkeyPatch, art: str) -> None:
    _stoerung(monkeypatch, art)
    with pytest.raises(CommandError, match="nicht abrufbar") as fehler:
        call_command("neue_version")
    assert "intern.example" not in str(fehler.value)


# ---------------------------------------------------------------------------------------------- doctor


@pytest.mark.parametrize("modus", ["", "aus", "ja"])
def test_doctor_fragt_ohne_auto_update_nirgends(settings: Any, monkeypatch: pytest.MonkeyPatch, modus: str) -> None:
    settings.AUTO_UPDATE = modus
    monkeypatch.setattr(httpx, "get", lambda *a, **k: pytest.fail("keine Anfrage ohne AUTO_UPDATE"))
    befund = pruefe_aktualisierung(Kontext())
    assert befund.status is Status.UEBERSPRUNGEN and "--auto-einrichten" in befund.hinweis


@pytest.mark.parametrize(
    ("tags", "status", "meldung"),
    [
        (["v0.16.1"], Status.OK, "v0.16.1 ist die jüngste Version"),
        (["v0.16.2", "v0.17.0"], Status.WARNUNG, "v0.16.2 ist erschienen und kommt in der nächsten Nacht"),
        (["v0.17.0"], Status.WARNUNG, "v0.17.0 wartet auf Ihre Freigabe"),
    ],
)
def test_doctor_zeigt_den_stand(
    settings: Any, github: list[dict[str, Any]], tags: list[str], status: Status, meldung: str
) -> None:
    settings.AUTO_UPDATE = "patch"
    github += [_release(tag) for tag in tags]
    befund = pruefe_aktualisierung(Kontext())
    assert befund.status is status and meldung in befund.meldung


def test_doctor_ohne_netz_warnt(settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    settings.AUTO_UPDATE = "patch"
    _stoerung(monkeypatch, "netz")
    befund = pruefe_aktualisierung(Kontext())
    assert befund.status is Status.WARNUNG and "ConnectError" in befund.meldung
    assert "intern.example" not in befund.meldung + befund.hinweis


# ---------------------------------------------------------------------------------------------- Meldung


def _melden(monkeypatch: pytest.MonkeyPatch, text: str, betreff: str = "Update auf v0.16.2 eingespielt") -> str:
    monkeypatch.setattr("sys.stdin", io.StringIO(text))
    ausgabe = io.StringIO()
    call_command("betriebsmeldung", "--betreff", betreff, stdout=ausgabe)
    return ausgabe.getvalue()


@pytest.mark.django_db
def test_meldung_geht_an_die_empfaenger_der_betriebsalarme(settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    settings.INSIGHT_ALERT_EMAILS = ["betrieb@example.org", "technik@example.org"]
    ausgabe = _melden(monkeypatch, "Alles gut.\n", betreff="Update\neingespielt")

    assert ausgabe == "Mail an 2 Empfänger übergeben.\n", "Adressen gehören nicht ins Protokoll"
    assert [m.subject for m in mail.outbox] == ["[mandari] Update eingespielt"]
    assert mail.outbox[0].to == ["betrieb@example.org", "technik@example.org"]
    assert "Alles gut." in mail.outbox[0].body and str(settings.SITE_URL) in mail.outbox[0].body


@pytest.mark.django_db
def test_meldung_ohne_empfaenger_oder_text_scheitert_sichtbar(settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    settings.INSIGHT_ALERT_EMAILS = []
    settings.INSIGHT_MODERATION_EMAILS = []
    with pytest.raises(CommandError, match="Keine Empfänger"):
        _melden(monkeypatch, "Text")
    with pytest.raises(CommandError, match="Kein Text"):
        _melden(monkeypatch, "  \n")
    assert mail.outbox == []
