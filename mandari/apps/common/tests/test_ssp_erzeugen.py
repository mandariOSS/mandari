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
import uuid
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
    reqs = plan["system-security-plan"]["control-implementation"]["implemented-requirements"]
    muss = [r for r in reqs if {"name": "modal_verb", "value": "MUSS", "ns": ssp.NS_MODALVERB} in r["props"]]
    assert len(muss) == 20
    assert all(r["by-components"][0]["implementation-status"]["state"] == "implemented" for r in muss)
    # Jede MUSS-Anforderung des Katalogs muss den Filter für Bronze passieren, sonst bliebe eine
    # Pflichtanforderung mit falscher Stufe in der Auswertung unsichtbar.
    katalog = ssp.katalog_lesen(ssp.AUSZUG)
    erwartet = {"Grundschutz_" + kid for kid, (_, verb, stufe) in katalog.items() if verb == "MUSS"}
    assert {stufe for _, verb, stufe in katalog.values() if verb == "MUSS"} == {"normal-SdT"}
    im_filter = {
        r["control-id"]
        for r in reqs
        if {p["name"]: p["value"] for p in r["props"]} == {"modal_verb": "MUSS", "sec_level": "normal-SdT"}
    }
    assert im_filter == erwartet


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
        ({"status": "implemented", "nachweise": []}, "implemented ohne Nachweis"),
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


@pytest.mark.parametrize("wert", [dt.datetime(2026, 12, 14), "2026-12-14"])
def test_pruefdatum_nur_als_datum(wert: object) -> None:
    ssp = _skript()
    daten = copy.deepcopy(ssp.laden())
    daten["plan"]["geprueft_am"] = wert
    assert any("geprueft_am ist kein Datum" in f for f in ssp.fehler_der_quelle(daten))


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


@pytest.mark.parametrize("mit_label", [False, True], ids=["id-ist-kennung", "kennung-im-label"])
def test_katalog_abgleich(tmp_path: Path, mit_label: bool) -> None:
    ssp = _skript()
    daten = ssp.laden()
    erste = daten["anforderung"][0]

    def kontrolle(kid: str, titel: str, verb: str, stufe: str) -> dict[str, Any]:
        # Der BSI-Katalog führt die Kennung seit dem Stand 2026-12-18 als label, die id ist eine UUID
        label = [{"name": "label", "value": kid}] if mit_label else []
        return {
            "id": f"_{uuid.uuid4()}" if mit_label else kid,
            "title": titel,
            "props": [*label, {"name": "sec_level", "value": stufe}],
            "parts": [{"name": "statement", "props": [{"name": "modal_verb", "value": verb}]}],
        }

    katalog: dict[str, Any] = {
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
    fehler = ssp.katalog_abgleichen(daten, ssp.katalog_lesen(pfad))
    assert "DEV.99.1: fehlt in grundschutz.toml" in fehler
    assert any(f.startswith(f"{erste['id']}: Katalog sagt") for f in fehler)
    assert not any(f.startswith("GC.") for f in fehler)
    # eine passende Anforderung meldet der Abgleich nicht
    zweite = daten["anforderung"][1]
    katalog["catalog"]["groups"][0]["controls"].append(
        kontrolle(zweite["id"], zweite["titel"], zweite["modalverb"], zweite["stufe"])
    )
    pfad.write_text(json.dumps(katalog), encoding="utf-8")
    fehler = ssp.katalog_abgleichen(daten, ssp.katalog_lesen(pfad))
    assert not any(f.startswith(f"{zweite['id']}:") for f in fehler)


def test_auszug_deckt_die_quelle_genau_ab() -> None:
    """Gegen den Auszug fällt jede fehlende oder geänderte Anforderung auf, auch ohne den BSI-Katalog."""
    ssp = _skript()
    daten = ssp.laden()
    auszug = ssp.katalog_lesen(ssp.AUSZUG)
    assert ssp.katalog_abgleichen(daten, auszug) == []
    assert ssp.AUSZUG.read_text(encoding="utf-8") == ssp.auszug_text(auszug, daten["plan"]["katalog_stand"])

    ohne = copy.deepcopy(daten)
    entfernt = ohne["anforderung"].pop(0)
    assert ssp.katalog_abgleichen(ohne, auszug) == [f"{entfernt['id']}: fehlt in grundschutz.toml"]

    anders = copy.deepcopy(daten)
    anders["anforderung"][0]["stufe"] = "erhöht" if anders["anforderung"][0]["stufe"] == "normal-SdT" else "normal-SdT"
    assert [f.split(":")[0] for f in ssp.katalog_abgleichen(anders, auszug)] == [anders["anforderung"][0]["id"]]


def test_quellfehler_vor_dem_katalogabgleich(monkeypatch: pytest.MonkeyPatch) -> None:
    """Eine unvollständige Quelle meldet ihre Fehler, statt im Katalogabgleich abzubrechen."""
    ssp = _skript()
    daten = copy.deepcopy(ssp.laden())
    del daten["anforderung"][0]["titel"]
    monkeypatch.setattr(ssp, "laden", lambda: daten)
    assert ssp.main(["--pruefen", "--katalog", str(ssp.AUSZUG)]) == 1
