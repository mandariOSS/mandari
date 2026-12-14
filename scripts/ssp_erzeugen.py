#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
System Security Plan (OSCAL 1.1.3) aus ``sicherheit/grundschutz.toml`` erzeugen (Issue #1942).

openCode wertet für die Grundschutz++-Badges ``SystemSecurityPlan.json`` im Standard-Branch aus:
je Anforderung die Eigenschaften ``modal_verb`` und ``sec_level`` und den Umsetzungsstand je
Komponente. Gepflegt wird der Stand in ``sicherheit/grundschutz.toml``; dieses Skript macht daraus
die JSON-Datei, immer gleich (feste UUIDs, feste Reihenfolge), damit die CI vergleichen kann.

    python scripts/ssp_erzeugen.py                 # schreibt SystemSecurityPlan.json
    python scripts/ssp_erzeugen.py --pruefen       # prüft Datei und Quelle (CI)
    python scripts/ssp_erzeugen.py --pruefen --katalog Grundschutz++-resolved_catalog.json
                                                   # zusätzlich Abgleich mit dem BSI-Katalog

Nur Standardbibliothek, läuft ohne die Abhängigkeiten der Anwendung.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import tomllib
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

WURZEL = Path(__file__).resolve().parent.parent
QUELLE = WURZEL / "sicherheit" / "grundschutz.toml"
ZIEL = WURZEL / "SystemSecurityPlan.json"

REPOSITORY = "https://github.com/mandariOSS/mandari"
NACHWEIS_BASIS = f"{REPOSITORY}/blob/main/"
NAMENSRAUM = uuid.uuid5(uuid.NAMESPACE_URL, f"{REPOSITORY}/SystemSecurityPlan.json")

#: Präfix der Kennungen, wie DevGuard und die Badge-API sie erwarten (Grundschutz++ ohne „++“)
PRAEFIX = "Grundschutz_"
NS_STUFE = (
    "https://github.com/BSI-Bund/Stand-der-Technik-Bibliothek/tree/main/documentation/namespaces/security_level.csv"
)
NS_MODALVERB = (
    "https://github.com/BSI-Bund/Stand-der-Technik-Bibliothek/tree/main/documentation/namespaces/modal_verbs.csv"
)

STATUS = ("implemented", "partial", "planned", "not-applicable")
MODALVERBEN = ("MUSS", "SOLLTE", "KANN")
STUFEN = ("normal-SdT", "erhöht")
PRAKTIKEN = ("DEV", "TEST", "ASST", "KONF")
#: Nach so vielen Tagen ohne Prüfung warnt ``--pruefen`` (halbjährliche Prüfung, sicherheit/README.md)
PRUEFUNG_TAGE = 183


def _uuid(name: str) -> str:
    return str(uuid.uuid5(NAMENSRAUM, name))


def laden(pfad: Path = QUELLE) -> dict[str, Any]:
    with pfad.open("rb") as datei:
        return tomllib.load(datei)


def beschreibung(anforderung: dict[str, Any], gruende: dict[str, str]) -> str:
    teile = []
    if (grund := anforderung.get("grund")) and grund in gruende:
        teile.append(gruende[grund])
    if umsetzung := anforderung.get("umsetzung"):
        teile.append(umsetzung)
    return " ".join(teile)


def fehler_der_quelle(daten: dict[str, Any], wurzel: Path = WURZEL) -> list[str]:
    """Inhaltliche Fehler in ``grundschutz.toml`` (leer = in Ordnung)."""
    fehler: list[str] = []
    plan = daten.get("plan", {})
    for feld in ("titel", "geprueft_am", "geaendert_am", "katalog", "katalog_stand", "geltungsbereich"):
        if feld not in plan:
            fehler.append(f"[plan] ohne {feld}")
    for feld in ("geprueft_am", "geaendert_am"):
        if feld in plan and not isinstance(plan[feld], dt.date):
            fehler.append(f"[plan] {feld} ist kein Datum (JJJJ-MM-TT ohne Anführungszeichen)")
    gruende = daten.get("gruende", {})
    gesehen: set[str] = set()
    for nummer, anforderung in enumerate(daten.get("anforderung", []), start=1):
        kid = anforderung.get("id", f"#{nummer}")
        if kid in gesehen:
            fehler.append(f"{kid}: doppelt")
        gesehen.add(kid)
        if kid.split(".")[0] not in PRAKTIKEN:
            fehler.append(f"{kid}: Praktik nicht in {PRAKTIKEN}")
        for feld in ("titel", "modalverb", "stufe", "status"):
            if not anforderung.get(feld):
                fehler.append(f"{kid}: {feld} fehlt")
        if anforderung.get("modalverb") not in MODALVERBEN:
            fehler.append(f"{kid}: modalverb nicht in {MODALVERBEN}")
        if anforderung.get("stufe") not in STUFEN:
            fehler.append(f"{kid}: stufe nicht in {STUFEN}")
        status = anforderung.get("status")
        if status not in STATUS:
            fehler.append(f"{kid}: status nicht in {STATUS}")
        grund = anforderung.get("grund")
        if grund is not None and grund not in gruende:
            fehler.append(f"{kid}: grund {grund!r} fehlt in [gruende]")
        if grund is not None and status != "not-applicable":
            fehler.append(f"{kid}: grund gibt es nur bei not-applicable")
        if not beschreibung(anforderung, gruende):
            fehler.append(f"{kid}: weder umsetzung noch grund")
        if status == "implemented" and not anforderung.get("nachweise") and not anforderung.get("umsetzung"):
            fehler.append(f"{kid}: implemented ohne Umsetzung und Nachweis")
        for pfad in anforderung.get("nachweise", []):
            if not (wurzel / pfad).exists():
                fehler.append(f"{kid}: Nachweis {pfad} gibt es nicht")
    if not gesehen:
        fehler.append("keine [[anforderung]]")
    return fehler


def plan_erzeugen(daten: dict[str, Any]) -> dict[str, Any]:
    plan = daten["plan"]
    gruende = daten.get("gruende", {})
    komponente = _uuid("komponente:mandari")
    geaendert = dt.datetime.combine(plan["geaendert_am"], dt.time(), tzinfo=dt.UTC)

    anforderungen = []
    for anforderung in daten["anforderung"]:
        kid = anforderung["id"]
        eintrag: dict[str, Any] = {
            "component-uuid": komponente,
            "uuid": _uuid(f"umsetzung:{kid}:mandari"),
            "description": beschreibung(anforderung, gruende),
            "implementation-status": {"state": anforderung["status"]},
        }
        if nachweise := anforderung.get("nachweise"):
            eintrag["links"] = [{"href": NACHWEIS_BASIS + pfad, "rel": "evidence"} for pfad in nachweise]
        anforderungen.append(
            {
                "uuid": _uuid(f"anforderung:{kid}"),
                "control-id": PRAEFIX + kid,
                "props": [
                    {"name": "modal_verb", "value": anforderung["modalverb"], "ns": NS_MODALVERB},
                    {"name": "sec_level", "value": anforderung["stufe"], "ns": NS_STUFE},
                ],
                "by-components": [eintrag],
                "remarks": anforderung["titel"],
            }
        )

    grenze = plan["geltungsbereich"]
    if ausserhalb := plan.get("nicht_im_geltungsbereich"):
        grenze = f"{grenze}\n\nNicht im Geltungsbereich: {ausserhalb}"

    return {
        "system-security-plan": {
            "uuid": _uuid("plan"),
            "metadata": {
                "title": plan["titel"],
                "last-modified": geaendert.isoformat().replace("+00:00", "Z"),
                "version": plan["geaendert_am"].isoformat(),
                "oscal-version": "1.1.3",
                "links": [
                    {"href": f"{NACHWEIS_BASIS}sicherheit/grundschutz.toml", "rel": "source"},
                    {"href": f"{NACHWEIS_BASIS}sicherheit/README.md", "rel": "reference"},
                ],
                "remarks": (
                    f"Erzeugt aus sicherheit/grundschutz.toml mit scripts/ssp_erzeugen.py. "
                    f"Katalog: Grundschutz++, Stand {plan['katalog_stand']}. "
                    f"Zuletzt geprüft am {plan['geprueft_am'].isoformat()}."
                ),
            },
            "import-profile": {"href": plan["katalog"]},
            "system-characteristics": {
                "system-ids": [{"identifier-type": "https://ietf.org/rfc/rfc4122", "id": _uuid("system:mandari")}],
                "system-name": "mandari",
                "system-name-short": "mandari",
                "description": plan["geltungsbereich"],
                "system-information": {
                    "information-types": [
                        {
                            "uuid": _uuid("informationsart:projekt"),
                            "title": "Informationen des Softwareprojekts",
                            "description": (
                                "Quellcode, Dokumentation, Konfiguration, Releases und Stücklisten (öffentlich), "
                                "gemeldete Sicherheitslücken vor der Veröffentlichung (vertraulich), Geheimnisse "
                                "der CI und Signaturschlüssel (streng vertraulich). Inventar: sicherheit/README.md."
                            ),
                        }
                    ]
                },
                "status": {"state": "operational"},
                "authorization-boundary": {"description": grenze},
            },
            "system-implementation": {
                "users": [
                    {
                        "uuid": _uuid("nutzer:projektleitung"),
                        "title": "Projektleitung",
                        "description": (
                            "Maintainer mit Schreibrecht: Freigaben, Releases, Sicherheitsmeldungen, Zugänge, "
                            "Geheimnisse und Signaturschlüssel, Prüfung dieses Plans."
                        ),
                    },
                    {
                        "uuid": _uuid("nutzer:mitwirkende"),
                        "title": "Mitwirkende",
                        "description": "Ändern ausschließlich über Pull Requests nach CONTRIBUTING.md.",
                    },
                ],
                "components": [
                    {
                        "uuid": komponente,
                        "type": "software",
                        "title": "mandari",
                        "description": (
                            "Ratsinformationssystem, Fraktionsarbeit und Bürgerportal als Webanwendung "
                            "(Django, PostgreSQL, Valkey), ausgeliefert als Container-Images mit Compose- und "
                            "Kubernetes-Konfiguration."
                        ),
                        "status": {"state": "operational"},
                        "links": [{"href": REPOSITORY, "rel": "reference"}],
                    }
                ],
            },
            "control-implementation": {
                "description": (
                    "Umsetzung der Anforderungen aus den Praktiken Entwicklung (DEV), Änderungen und Tests "
                    "(TEST), Informationen und Assets (ASST) und Konfiguration (KONF) von Grundschutz++."
                ),
                "implemented-requirements": anforderungen,
            },
        }
    }


def als_json(plan: dict[str, Any]) -> str:
    return json.dumps(plan, ensure_ascii=False, indent=2) + "\n"


def katalog_abgleichen(daten: dict[str, Any], katalog_pfad: Path) -> list[str]:
    """Kennung, Titel, Modalverb und Stufe gegen den aufgelösten BSI-Katalog (OSCAL) prüfen."""
    katalog = json.loads(katalog_pfad.read_text(encoding="utf-8"))

    def kontrollen(knoten: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
        for eintrag in knoten:
            for kontrolle in eintrag.get("controls", []):
                yield kontrolle
                yield from kontrollen([kontrolle])
            yield from kontrollen(eintrag.get("groups", []))

    erwartet: dict[str, tuple[str, str, str]] = {}
    for kontrolle in kontrollen(katalog["catalog"]["groups"]):
        if kontrolle["id"].split(".")[0] not in PRAKTIKEN:
            continue
        stufe = next((p["value"] for p in kontrolle.get("props", []) if p["name"] == "sec_level"), "")
        verb = next(
            (
                p["value"]
                for teil in kontrolle.get("parts", [])
                if teil.get("name") == "statement"
                for p in teil.get("props", [])
                if p["name"] == "modal_verb"
            ),
            "",
        )
        erwartet[kontrolle["id"]] = (kontrolle["title"], verb, stufe)

    fehler = []
    vorhanden = {a["id"]: a for a in daten["anforderung"]}
    for kid in sorted(set(erwartet) - set(vorhanden)):
        fehler.append(f"{kid}: fehlt in grundschutz.toml")
    for kid in sorted(set(vorhanden) - set(erwartet)):
        fehler.append(f"{kid}: nicht im Katalog")
    for kid in sorted(set(erwartet) & set(vorhanden)):
        titel, verb, stufe = erwartet[kid]
        a = vorhanden[kid]
        if (a["titel"], a["modalverb"], a["stufe"]) != (titel, verb, stufe):
            fehler.append(f"{kid}: Katalog sagt {titel!r}, {verb}, {stufe}")
    return fehler


def pruefung_faellig(daten: dict[str, Any], heute: dt.date | None = None) -> int | None:
    """Tage seit der letzten Prüfung, wenn sie länger als ``PRUEFUNG_TAGE`` zurückliegt."""
    heute = heute or dt.date.today()
    tage = (heute - daten["plan"]["geprueft_am"]).days
    return tage if tage > PRUEFUNG_TAGE else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pruefen", action="store_true", help="nichts schreiben, nur prüfen")
    parser.add_argument("--katalog", type=Path, help="aufgelöster Grundschutz++-Katalog (JSON) zum Abgleich")
    args = parser.parse_args(argv)

    daten = laden()
    fehler = fehler_der_quelle(daten)
    if args.katalog:
        fehler += katalog_abgleichen(daten, args.katalog)
    if fehler:
        print("sicherheit/grundschutz.toml:", file=sys.stderr)
        for zeile in fehler:
            print(f"  - {zeile}", file=sys.stderr)
        return 1

    inhalt = als_json(plan_erzeugen(daten))
    if not args.pruefen:
        ZIEL.write_text(inhalt, encoding="utf-8", newline="\n")
        print(f"{ZIEL.name} geschrieben ({len(daten['anforderung'])} Anforderungen)")
        return 0

    if not ZIEL.exists() or ZIEL.read_text(encoding="utf-8") != inhalt:
        print(
            "SystemSecurityPlan.json passt nicht zu sicherheit/grundschutz.toml: "
            "python scripts/ssp_erzeugen.py ausführen und das Ergebnis committen.",
            file=sys.stderr,
        )
        return 1
    if (tage := pruefung_faellig(daten)) is not None:
        hinweis = f"Die letzte Prüfung des Sicherheitsplans liegt {tage} Tage zurück (geprueft_am in sicherheit/grundschutz.toml)."
        print(f"::warning::{hinweis}" if os.environ.get("GITHUB_ACTIONS") else f"Warnung: {hinweis}")
    print(f"SystemSecurityPlan.json ist aktuell ({len(daten['anforderung'])} Anforderungen).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
