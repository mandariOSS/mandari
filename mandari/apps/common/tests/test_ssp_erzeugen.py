# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sicherheitsplan nach Grundschutz++ für die openCode-Badges (Issue #1942): ``scripts/ssp_erzeugen.py``.

openCode liest ``SystemSecurityPlan.json`` (OSCAL 1.1.3) und zählt je Stufe die Anforderungen mit Präfix
``Grundschutz_DEV``/``_TEST``/``_ASST``/``_KONF``, passender ``sec_level`` und ``modal_verb``; jede muss bei jeder
Komponente ``implemented`` oder ``not-applicable`` sein. Die Tests bilden diese Auswertung nach.
"""

from __future__ import annotations

import copy
import datetime as dt
import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

WURZEL = Path(__file__).resolve().parents[4]
SKRIPT = WURZEL / "scripts" / "ssp_erzeugen.py"

pytestmark = pytest.mark.skipif(not SKRIPT.exists(), reason="Skript nur im Repository")

#: Stufen der Badge-Konfiguration von openCode (badge-config, ``grundschutzConfig``)
STUFEN = {
    "bronze": ({"normal-SdT"}, {"MUSS"}),
    "silber": ({"normal-SdT"}, {"MUSS", "SOLLTE"}),
    "gold": ({"normal-SdT", "erhöht"}, {"MUSS", "SOLLTE", "KANN"}),
}
PRAEFIXE = ("Grundschutz_DEV", "Grundschutz_TEST", "Grundschutz_ASST", "Grundschutz_KONF")
#: OSCAL-Token (control-id), ohne Unicode-Klassen: die Kennungen sind ASCII
TOKEN = re.compile(r"^[A-Za-z_][A-Za-z0-9._-]*$")


def _skript() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ssp_erzeugen", SKRIPT)
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = modul
    spec.loader.exec_module(modul)
    return modul


def _offen(plan: dict[str, Any], stufe: str) -> list[str]:
    """Anforderungen, an denen die Stufe scheitert (Nachbildung von ``EvaluateSSPAnyComponent``)."""
    sec_level, modal_verb = STUFEN[stufe]
    offen = []
    for req in plan["system-security-plan"]["control-implementation"]["implemented-requirements"]:
        if not req["control-id"].startswith(PRAEFIXE):
            continue
        props = {p["name"]: p["value"] for p in req.get("props", [])}
        if props.get("sec_level") not in sec_level or props.get("modal_verb") not in modal_verb:
            continue
        for komponente in req.get("by-components", []):
            if komponente["implementation-status"]["state"] not in ("implemented", "not-applicable"):
                offen.append(req["control-id"])
    return offen


def test_datei_ist_aktuell() -> None:
    ssp = _skript()
    daten = ssp.laden()
    erwartet = ssp.als_json(ssp.plan_erzeugen(daten))
    assert (WURZEL / "SystemSecurityPlan.json").read_text(encoding="utf-8") == erwartet, (
        "python scripts/ssp_erzeugen.py ausführen"
    )


def test_quelle_ohne_fehler() -> None:
    ssp = _skript()
    assert ssp.fehler_der_quelle(ssp.laden()) == []


def test_alle_vier_praktiken_und_feste_kennungen() -> None:
    ssp = _skript()
    plan = ssp.plan_erzeugen(ssp.laden())
    reqs = plan["system-security-plan"]["control-implementation"]["implemented-requirements"]
    assert {r["control-id"].split(".")[0] for r in reqs} == set(PRAEFIXE)
    assert all(TOKEN.match(r["control-id"]) for r in reqs)
    uuids = [r["uuid"] for r in reqs] + [k["uuid"] for r in reqs for k in r["by-components"]]
    assert len(uuids) == len(set(uuids))
    # gleiche Quelle, gleiche Datei: feste UUIDs, keine Zeitstempel aus der Uhr
    assert ssp.als_json(ssp.plan_erzeugen(ssp.laden())) == ssp.als_json(plan)


def test_bronze_ist_erfuellt() -> None:
    """Alle MUSS-Anforderungen (Stufe normal) sind umgesetzt oder begründet nicht anwendbar."""
    ssp = _skript()
    plan = ssp.plan_erzeugen(ssp.laden())
    assert _offen(plan, "bronze") == []
    muss = [
        r
        for r in plan["system-security-plan"]["control-implementation"]["implemented-requirements"]
        if {"name": "modal_verb", "value": "MUSS", "ns": ssp.NS_MODALVERB} in r["props"]
    ]
    assert len(muss) == 20
    assert all(r["by-components"][0]["implementation-status"]["state"] == "implemented" for r in muss)


def test_auswertung_scheitert_an_offener_anforderung() -> None:
    ssp = _skript()
    plan = ssp.plan_erzeugen(ssp.laden())
    kaputt = copy.deepcopy(plan)
    req = next(
        r
        for r in kaputt["system-security-plan"]["control-implementation"]["implemented-requirements"]
        if r["control-id"] == "Grundschutz_DEV.1.1"
    )
    req["by-components"][0]["implementation-status"]["state"] = "partial"
    assert _offen(kaputt, "bronze") == ["Grundschutz_DEV.1.1"]


def test_teilweise_umgesetztes_steht_offen_da() -> None:
    """Silber und Gold scheitern heute ehrlich an Lücken; die Begründung nennt, was fehlt."""
    ssp = _skript()
    daten = ssp.laden()
    offen = [a for a in daten["anforderung"] if a["status"] in ("partial", "planned")]
    assert offen
    assert all(a.get("umsetzung") for a in offen)
    plan = ssp.plan_erzeugen(daten)
    assert set(_offen(plan, "silber")) == {
        "Grundschutz_" + a["id"] for a in offen if a["modalverb"] in ("MUSS", "SOLLTE") and a["stufe"] == "normal-SdT"
    }


def test_nachweise_werden_links_auf_main() -> None:
    ssp = _skript()
    plan = ssp.plan_erzeugen(ssp.laden())
    links = [
        link["href"]
        for r in plan["system-security-plan"]["control-implementation"]["implemented-requirements"]
        for k in r["by-components"]
        for link in k.get("links", [])
    ]
    assert links
    assert all(href.startswith("https://github.com/mandariOSS/mandari/blob/main/") for href in links)


@pytest.mark.parametrize(
    ("aenderung", "erwartet"),
    [
        ({"status": "erledigt"}, "status nicht in"),
        ({"nachweise": ["gibt/es/nicht.md"]}, "Nachweis gibt/es/nicht.md gibt es nicht"),
        ({"grund": "betrieb"}, "grund gibt es nur bei not-applicable"),
        ({"status": "not-applicable", "grund": "unbekannt"}, "grund 'unbekannt' fehlt"),
        ({"stufe": "hoch"}, "stufe nicht in"),
        ({"umsetzung": ""}, "weder umsetzung noch grund"),
    ],
)
def test_fehler_in_der_quelle(aenderung: dict[str, Any], erwartet: str) -> None:
    ssp = _skript()
    daten = copy.deepcopy(ssp.laden())
    daten["anforderung"][0].update(aenderung)
    if aenderung.get("umsetzung") == "":
        daten["anforderung"][0].pop("grund", None)
    fehler = ssp.fehler_der_quelle(daten)
    assert any(erwartet in f for f in fehler), fehler


def test_doppelte_kennung() -> None:
    ssp = _skript()
    daten = copy.deepcopy(ssp.laden())
    daten["anforderung"].append(copy.deepcopy(daten["anforderung"][0]))
    assert any("doppelt" in f for f in ssp.fehler_der_quelle(daten))


def test_pruefung_faellig_nach_sechs_monaten() -> None:
    ssp = _skript()
    daten = {"plan": {"geprueft_am": dt.date(2026, 12, 14)}}
    assert ssp.pruefung_faellig(daten, heute=dt.date(2027, 6, 1)) is None
    assert ssp.pruefung_faellig(daten, heute=dt.date(2027, 7, 1)) == 199


def test_katalog_abgleich(tmp_path: Path) -> None:
    ssp = _skript()
    daten = ssp.laden()
    erste = daten["anforderung"][0]

    def kontrolle(kid: str, titel: str, verb: str, stufe: str) -> dict[str, Any]:
        return {
            "id": kid,
            "title": titel,
            "props": [{"name": "sec_level", "value": stufe}],
            "parts": [{"name": "statement", "props": [{"name": "modal_verb", "value": verb}]}],
        }

    katalog = {
        "catalog": {
            "groups": [
                {
                    "id": "DEV",
                    "controls": [
                        kontrolle(erste["id"], erste["titel"], "SOLLTE", erste["stufe"]),
                        kontrolle("DEV.99.1", "Neu", "MUSS", "normal-SdT"),
                    ],
                },
                {"id": "GC", "controls": [kontrolle("GC.1.1", "Andere Praktik", "MUSS", "normal-SdT")]},
            ]
        }
    }
    pfad = tmp_path / "katalog.json"
    pfad.write_text(json.dumps(katalog), encoding="utf-8")
    fehler = ssp.katalog_abgleichen(daten, pfad)
    assert "DEV.99.1: fehlt in grundschutz.toml" in fehler
    assert any(f.startswith(f"{erste['id']}: Katalog sagt") for f in fehler)
    assert not any(f.startswith("GC.") for f in fehler)
