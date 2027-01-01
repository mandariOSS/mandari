# SPDX-License-Identifier: AGPL-3.0-or-later
"""
VEX für die openCode-Badges (Issue #1942): ``scripts/vex_erzeugen.py``.

openCode wertet ein CycloneDX-VEX nur aus, wenn jeder Befund eine CVSS-Bewertung und ``analysis.firstIssued`` trägt;
offen bleibt jeder Befund ab CVSS 7, der nicht als behoben, nicht betroffen oder Fehlalarm bewertet ist. Geprüft
an Trivy-Befunden im Format von ``trivy sbom --format json``.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SKRIPT = Path(__file__).resolve().parents[4] / "scripts" / "vex_erzeugen.py"

pytestmark = pytest.mark.skipif(not SKRIPT.exists(), reason="Skript nur im Repository")

JETZT = dt.datetime(2026, 12, 14, 3, 0, tzinfo=dt.UTC)


def _skript() -> ModuleType:
    spec = importlib.util.spec_from_file_location("vex_erzeugen", SKRIPT)
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    # Dataclasses im Skript schlagen ihr Modul in sys.modules nach
    sys.modules[spec.name] = modul
    spec.loader.exec_module(modul)
    return modul


def _befund(kennung: str = "CVE-2026-0001", purl: str = "pkg:pypi/django@6.1.4", **mehr: Any) -> dict[str, Any]:
    befund: dict[str, Any] = {
        "VulnerabilityID": kennung,
        "VendorIDs": ["GHSA-aaaa-bbbb-cccc"],
        "PkgName": purl.split("/")[-1].split("@")[0],
        "PkgIdentifier": {"PURL": purl},
        "InstalledVersion": purl.rsplit("@", 1)[-1],
        "FixedVersion": "6.1.5",
        "SeveritySource": "ghsa",
        "Severity": "HIGH",
        "CVSS": {
            "ghsa": {
                "V3Vector": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:N/A:N",
                "V3Score": 7.5,
                "V40Vector": "CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:N/VA:N/SC:N/SI:N/SA:N",
                "V40Score": 8.7,
            },
            "nvd": {"V2Vector": "AV:N/AC:L/Au:N/C:P/I:N/A:N", "V2Score": 5.0},
        },
    }
    befund.update(mehr)
    return befund


def _bericht(tmp_path: Path, *befunde: dict[str, Any], name: str = "trivy.json") -> Path:
    pfad = tmp_path / name
    pfad.write_text(json.dumps({"Results": [{"Target": "Python", "Vulnerabilities": list(befunde)}]}), encoding="utf-8")
    return pfad


def _bewertungen(tmp_path: Path, inhalt: str) -> Path:
    pfad = tmp_path / "bewertungen.toml"
    pfad.write_text(inhalt, encoding="utf-8")
    return pfad


def _lauf(
    tmp_path: Path,
    berichte: list[Path],
    bewertungen: Path | None = None,
    version: str = "main",
    jetzt: dt.datetime = JETZT,
    ausnahmen: Path | None = None,
) -> dict[str, Any]:
    m = _skript()
    ausgabe = tmp_path / f"{version}.cdx.json"
    argv = [
        *map(str, berichte),
        "--version",
        version,
        "--stand",
        str(tmp_path / "stand.json"),
        "--ausgabe",
        str(ausgabe),
        "--bewertungen",
        str(bewertungen or tmp_path / "fehlt.toml"),
        "--pip-audit-ausnahmen",
        str(ausnahmen or tmp_path / "fehlt.json"),
        "--jetzt",
        jetzt.isoformat(),
    ]
    assert m.main(argv) == 0
    dokument: dict[str, Any] = json.loads(ausgabe.read_text(encoding="utf-8"))
    return dokument


def test_befund_ohne_bewertung_ist_offen_und_traegt_erstes_auftreten(tmp_path: Path) -> None:
    vex = _lauf(tmp_path, [_bericht(tmp_path, _befund())])
    [eintrag] = vex["vulnerabilities"]
    assert eintrag["id"] == "CVE-2026-0001"
    assert eintrag["affects"] == [{"ref": "pkg:pypi/django@6.1.4"}]
    assert eintrag["analysis"]["state"] == "in_triage"
    assert eintrag["analysis"]["firstIssued"] == "2026-12-14T03:00:00Z"
    assert vex["metadata"]["component"]["version"] == "main"
    assert vex["specVersion"] == "1.6"


def test_erstes_auftreten_bleibt_ueber_laeufe_und_paketversionen_gleich(tmp_path: Path) -> None:
    _lauf(tmp_path, [_bericht(tmp_path, _befund())])
    spaeter = JETZT + dt.timedelta(days=3)
    vex = _lauf(tmp_path, [_bericht(tmp_path, _befund(purl="pkg:pypi/django@6.1.5"))], jetzt=spaeter)
    [eintrag] = vex["vulnerabilities"]
    assert eintrag["analysis"]["firstIssued"] == "2026-12-14T03:00:00Z"
    assert eintrag["analysis"]["lastUpdated"] == "2026-12-17T03:00:00Z"


def test_bewertung_ueber_ghsa_kennung_und_paket(tmp_path: Path) -> None:
    bewertungen = _bewertungen(
        tmp_path,
        """
[[bewertung]]
kennung = "GHSA-aaaa-bbbb-cccc"
paket = "pkg:pypi/django"
zustand = "not_affected"
begruendung = "code_not_reachable"
detail = "Die betroffene Funktion rufen wir nicht auf."
bewertet_am = 2026-12-15
""",
    )
    vex = _lauf(
        tmp_path,
        [_bericht(tmp_path, _befund(), _befund(purl="pkg:pypi/andere@1.0"))],
        bewertungen,
    )
    django, andere = sorted(vex["vulnerabilities"], key=lambda e: e["affects"][0]["ref"])[::-1]
    assert django["analysis"]["state"] == "not_affected"
    assert django["analysis"]["justification"] == "code_not_reachable"
    assert {"name": "firstResponded", "value": "2026-12-15T00:00:00Z"} in django["properties"]
    # Die Bewertung nennt ein Paket: Derselbe Befund in einem anderen Paket bleibt offen
    assert andere["analysis"]["state"] == "in_triage"


def test_ausnahme_von_pip_audit_mit_version_im_paketnamen_zaehlt_als_bewertung(tmp_path: Path) -> None:
    """In pip-audit-ausnahmen.json steht „pillow 13.0.0“, im Befund ``pkg:pypi/pillow@13.0.0``."""
    ausnahmen = tmp_path / "ausnahmen.json"
    ausnahme = {
        "kennung": "GHSA-dddd-eeee-ffff",
        "aliase": ["CVE-2026-0001"],
        "paket": "Django 6.1.0",
        "grund": "Die betroffene Funktion rufen wir nicht auf.",
        "bis": (JETZT.date() + dt.timedelta(days=30)).isoformat(),
    }
    ausnahmen.write_text(json.dumps({"ausnahmen": [ausnahme]}), encoding="utf-8")
    vex = _lauf(
        tmp_path,
        [_bericht(tmp_path, _befund(), _befund(purl="pkg:pypi/andere@1.0"))],
        ausnahmen=ausnahmen,
    )
    zustaende = {e["affects"][0]["ref"].split("@")[0]: e["analysis"]["state"] for e in vex["vulnerabilities"]}
    assert zustaende == {"pkg:pypi/django": "not_affected", "pkg:pypi/andere": "in_triage"}


def test_abgelaufene_bewertung_macht_den_befund_wieder_offen(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bewertungen = _bewertungen(
        tmp_path,
        """
[[bewertung]]
kennung = "CVE-2026-0001"
zustand = "false_positive"
detail = "Trivy ordnet das Paket falsch zu."
bewertet_am = 2026-11-01
gueltig_bis = 2026-12-01
""",
    )
    vex = _lauf(tmp_path, [_bericht(tmp_path, _befund())], bewertungen)
    assert vex["vulnerabilities"][0]["analysis"]["state"] == "in_triage"
    assert "abgelaufen" in capsys.readouterr().out


def test_cvss_v3_der_schweregradquelle_steht_vorn_v2_hinten(tmp_path: Path) -> None:
    vex = _lauf(tmp_path, [_bericht(tmp_path, _befund())])
    methoden = [(r["source"]["name"], r["method"], r["score"]) for r in vex["vulnerabilities"][0]["ratings"]]
    assert methoden[0] == ("ghsa", "CVSSv31", 7.5)
    assert methoden[1] == ("ghsa", "CVSSv4", 8.7)
    assert methoden[-1] == ("nvd", "CVSSv2", 5.0)


def test_ohne_cvss_gilt_die_untergrenze_der_stufe_mit_begruendung(tmp_path: Path) -> None:
    vex = _lauf(tmp_path, [_bericht(tmp_path, _befund(CVSS=None, Severity="CRITICAL"))])
    [bewertung] = vex["vulnerabilities"][0]["ratings"]
    assert bewertung["method"] == "CVSSv31"
    assert bewertung["score"] == 9.0
    assert "Untergrenze" in bewertung["justification"]


def test_ohne_befunde_steht_eine_leere_liste_da(tmp_path: Path) -> None:
    vex = _lauf(tmp_path, [_bericht(tmp_path)])
    assert vex["vulnerabilities"] == []


def test_paket_der_distribution_ohne_korrektur_traegt_deren_einschaetzung_und_bleibt_offen(tmp_path: Path) -> None:
    """Images bringen Debian-Pakete mit; ohne korrigierte Version sagt das VEX, woran es liegt."""
    debian = "pkg:deb/debian/libtiff6@4.7.0-3?arch=amd64&distro=debian-13.8"
    ohne = _befund("CVE-2026-0002", debian, FixedVersion="", Status="will_not_fix")
    mit = _befund("CVE-2026-0003", debian, FixedVersion="4.7.0-4", Status="fixed")
    dokument = _lauf(tmp_path, [_bericht(tmp_path, ohne, mit)])

    analyse = {e["id"]: e["analysis"] for e in dokument["vulnerabilities"]}
    assert analyse["CVE-2026-0002"]["state"] == "in_triage"
    assert analyse["CVE-2026-0002"]["response"] == ["can_not_fix"]
    assert "plant für diese Fassung keine Korrektur" in analyse["CVE-2026-0002"]["detail"]
    assert "response" not in analyse["CVE-2026-0003"]


def test_eigene_bewertung_geht_der_distribution_vor(tmp_path: Path) -> None:
    debian = "pkg:deb/debian/libtiff6@4.7.0-3?arch=amd64&distro=debian-13.8"
    bewertungen = _bewertungen(
        tmp_path,
        """
[[bewertung]]
kennung = "CVE-2026-0002"
zustand = "not_affected"
begruendung = "code_not_reachable"
bewertet_am = 2026-12-01
detail = "Das Werkzeug wird nicht aufgerufen."
""",
    )
    befund = _befund("CVE-2026-0002", debian, FixedVersion="", Status="affected")
    dokument = _lauf(tmp_path, [_bericht(tmp_path, befund)], bewertungen)

    analyse = dokument["vulnerabilities"][0]["analysis"]
    assert analyse["state"] == "not_affected"
    assert analyse["detail"] == "Das Werkzeug wird nicht aufgerufen."
    assert "response" not in analyse


def test_derselbe_befund_aus_zwei_berichten_einmal(tmp_path: Path) -> None:
    vex = _lauf(
        tmp_path,
        [_bericht(tmp_path, _befund(), name="a.json"), _bericht(tmp_path, _befund(), name="b.json")],
    )
    assert len(vex["vulnerabilities"]) == 1


@pytest.mark.parametrize(
    ("inhalt", "meldung"),
    [
        ('zustand = "not_affected"\ndetail = "x"\nbewertet_am = 2026-12-14', "begruendung"),
        ('zustand = "egal"\ndetail = "x"\nbewertet_am = 2026-12-14', "zustand"),
        ('zustand = "false_positive"\nbewertet_am = 2026-12-14', "detail"),
        ('zustand = "exploitable"\nreaktion = ["beten"]\ndetail = "x"\nbewertet_am = 2026-12-14', "reaktion"),
    ],
)
def test_fehlerhafte_bewertung_bricht_ab(tmp_path: Path, inhalt: str, meldung: str) -> None:
    m = _skript()
    pfad = _bewertungen(tmp_path, f'[[bewertung]]\nkennung = "CVE-1"\n{inhalt}\n')
    with pytest.raises(ValueError, match=meldung):
        m.bewertungen_laden(pfad, tmp_path / "fehlt.json")


@pytest.mark.parametrize(
    ("purl", "erwartet"),
    [
        ("pkg:pypi/django@6.1.4", "pkg:pypi/django"),
        ("pkg:npm/%40tiptap/core@3.0.0", "pkg:npm/%40tiptap/core"),
        ("pkg:npm/@tiptap/core@3.0.0?x=1", "pkg:npm/@tiptap/core"),
        ("pkg:pypi/django", "pkg:pypi/django"),
        # PyPI-Namen normalisiert wie im purl von Trivy (PEP 503)
        ("pkg:pypi/python_multipart@0.0.20", "pkg:pypi/python-multipart"),
        ("pkg:pypi/Zope.Interface", "pkg:pypi/zope-interface"),
        ("pkg:npm/Some_Pkg@1.0.0", "pkg:npm/Some_Pkg"),
    ],
)
def test_purl_ohne_version(purl: str, erwartet: str | None) -> None:
    assert _skript().purl_ohne_version(purl) == erwartet


def test_bewertung_mit_unterstrich_passt_zum_normalisierten_purl(tmp_path: Path) -> None:
    bewertungen = _bewertungen(
        tmp_path,
        '[[bewertung]]\nkennung = "CVE-2026-0001"\npaket = "pkg:pypi/python_multipart"\n'
        'zustand = "not_affected"\nbegruendung = "code_not_reachable"\ndetail = "x"\nbewertet_am = 2026-12-14\n',
    )
    vex = _lauf(tmp_path, [_bericht(tmp_path, _befund(purl="pkg:pypi/python-multipart@0.0.20"))], bewertungen)
    assert vex["vulnerabilities"][0]["analysis"]["state"] == "not_affected"


def test_jeder_verweis_hat_eine_komponente(tmp_path: Path) -> None:
    vex = _lauf(
        tmp_path,
        [_bericht(tmp_path, _befund(), _befund("CVE-2026-0002"), _befund(purl="pkg:npm/lodash@4.17.20"))],
    )
    refs = {k["bom-ref"] for k in vex["components"]}
    assert refs == {"pkg:npm/lodash@4.17.20", "pkg:pypi/django@6.1.4"}
    assert all(ziel["ref"] in refs for e in vex["vulnerabilities"] for ziel in e["affects"])
    django = next(k for k in vex["components"] if k["name"] == "django")
    assert django == {
        "type": "library",
        "bom-ref": "pkg:pypi/django@6.1.4",
        "name": "django",
        "version": "6.1.4",
        "purl": "pkg:pypi/django@6.1.4",
    }


def test_bewertungsdatei_im_repository_ist_gueltig() -> None:
    m = _skript()
    m.bewertungen_laden(m.BEWERTUNGEN, m.PIP_AUDIT_AUSNAHMEN)


def test_nur_neue_zeitstempel_lassen_die_datei_unveraendert(tmp_path: Path) -> None:
    erster = _lauf(tmp_path, [_bericht(tmp_path, _befund())])
    zweiter = _lauf(tmp_path, [_bericht(tmp_path, _befund())], jetzt=JETZT + dt.timedelta(days=1))
    assert zweiter == erster
    dritter = _lauf(
        tmp_path, [_bericht(tmp_path, _befund(), _befund("CVE-2026-0002"))], jetzt=JETZT + dt.timedelta(days=2)
    )
    assert len(dritter["vulnerabilities"]) == 2
    assert dritter["metadata"]["timestamp"] == "2026-12-16T03:00:00Z"
