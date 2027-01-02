# SPDX-License-Identifier: AGPL-3.0-or-later
"""CycloneDX-VEX für eine mandari-Version aus Trivy-Befunden und unseren Bewertungen (Issue #1942).

openCode liest für die Badges „Umfassende Sicherheit“ (VULNERABILITY_CVE_AGE, RELEASE_WITHOUT_VULNERABILITIES) ein
VEX-Dokument, auf das ``security-insights.yml`` verweist. Dieses Skript erzeugt es:

1. Eingabe sind die Trivy-Berichte (``trivy sbom --format json``) über die SBOMs aus ``scripts/build_sbom.sh``, also
   die ausgelieferten Abhängigkeiten von Anwendung, Ingestor und Frontend.
2. Zu jedem Befund kommt eine Bewertung aus ``sicherheit/vex-bewertungen.toml`` oder aus den Ausnahmen von pip-audit
   (``mandari/pip-audit-ausnahmen.json``). Ohne Bewertung steht der Befund auf ``in_triage``: offen, und so zählt
   ihn auch openCode.
3. ``analysis.firstIssued`` ist der Zeitpunkt, an dem wir den Befund zum ersten Mal gesehen haben. Er steht in einer
   Zustandsdatei (``--stand``) und bleibt über Läufe und Paketversionen hinweg gleich.
4. Befunde in Paketen der Distribution (Container-Images) tragen deren Einschätzung, etwa „keine Korrektur geplant“
   (Feld ``Status`` von Trivy). Offen bleiben sie trotzdem, solange wir sie nicht selbst bewertet haben.
5. Jeder Befund trägt eine CVSS-Bewertung, denn openCode wertet nur solche aus. Fehlt in den Quellen ein CVSS-Wert,
   steht die Untergrenze der Schweregradstufe da, mit dieser Begründung im Feld ``justification``.

    python scripts/vex_erzeugen.py --version main --stand vex/stand.json --ausgabe vex/main.cdx.json trivy/*.json

Hat sich außer den Zeitstempeln nichts geändert, bleibt eine vorhandene Ausgabedatei unverändert. Das Skript bricht
nie wegen offener Befunde ab; das VEX zeigt den Stand, wie er ist. Eine Übersicht der offenen
Befunde ab CVSS 7 geht nach stdout (im Workflow in die Zusammenfassung).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import tomllib
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

WURZEL = Path(__file__).resolve().parent.parent
BEWERTUNGEN = WURZEL / "sicherheit" / "vex-bewertungen.toml"
PIP_AUDIT_AUSNAHMEN = WURZEL / "mandari" / "pip-audit-ausnahmen.json"

# Zustände nach CycloneDX 1.6 (vulnerability.analysis.state); die ersten vier zählen bei openCode als behandelt.
BEHANDELT = {"resolved", "resolved_with_pedigree", "false_positive", "not_affected"}
ZUSTAENDE = BEHANDELT | {"exploitable", "in_triage"}
BEGRUENDUNGEN = {
    "code_not_present",
    "code_not_reachable",
    "requires_configuration",
    "requires_dependency",
    "requires_environment",
    "protected_by_compiler",
    "protected_at_runtime",
    "protected_at_perimeter",
    "protected_by_mitigating_control",
}
REAKTIONEN = {"can_not_fix", "will_not_fix", "update", "rollback", "workaround_available"}

# Untergrenzen der CVSS-Stufen (CVSS v3.1, Abschnitt 5) für Befunde ohne CVSS-Wert in den Quellen.
STUFEN_UNTERGRENZE = {"CRITICAL": 9.0, "HIGH": 7.0, "MEDIUM": 4.0, "LOW": 0.1}
GRENZE_HOCH = 7.0

# Einschätzung der Distribution zu Befunden ohne korrigierte Version (Trivy, Feld „Status“)
STATUS_DER_DISTRIBUTION = {
    "affected": "Die Distribution hat noch keine Korrektur veröffentlicht. Sie kommt mit dem nächsten Image, sobald es sie gibt.",
    "under_investigation": "Die Distribution prüft den Befund noch.",
    "fix_deferred": "Die Distribution hat die Korrektur zurückgestellt.",
    "will_not_fix": "Die Distribution plant für diese Fassung keine Korrektur.",
    "end_of_life": "Die Distribution pflegt dieses Paket nicht mehr.",
}
UMFANG = "Ausgelieferte Abhängigkeiten aus scripts/build_sbom.sh (Anwendung, Ingestor, Frontend)"


@dataclass(frozen=True)
class Bewertung:
    kennung: str
    zustand: str
    detail: str
    bewertet_am: dt.date | None
    paket: str = ""
    begruendung: str = ""
    reaktionen: tuple[str, ...] = ()
    gueltig_bis: dt.date | None = None

    def passt(self, kennungen: set[str], purl: str) -> bool:
        if self.kennung not in kennungen:
            return False
        return not self.paket or purl_ohne_version(purl) == purl_ohne_version(self.paket)


def purl_ohne_version(purl: str) -> str:
    """``pkg:pypi/django@5.2.1`` → ``pkg:pypi/django`` (Qualifier und Unterpfad fallen mit weg).

    PyPI-Namen kommen normalisiert zurück (klein, ``_`` und ``.`` als ``-``, PEP 503), wie Trivy sie in den purl
    schreibt: ``python_multipart`` in einer Bewertung passt so zu ``pkg:pypi/python-multipart`` im Befund.
    """
    rest = purl.split("?", 1)[0].split("#", 1)[0]
    # Bei npm-Namensräumen steht ein @ vorn (pkg:npm/%40scope/name@1.0); nur das letzte @ trennt die Version.
    kopf, _, letzter = rest.rpartition("/")
    if "@" in letzter:
        letzter = letzter.rsplit("@", 1)[0]
    if kopf == "pkg:pypi":
        letzter = re.sub(r"[-_.]+", "-", letzter).lower()
    return f"{kopf}/{letzter}" if kopf else letzter


def _datum(wert: Any, wo: str) -> dt.date:
    if isinstance(wert, dt.datetime):
        return wert.date()
    if isinstance(wert, dt.date):
        return wert
    try:
        return dt.date.fromisoformat(str(wert))
    except ValueError as exc:
        raise ValueError(f"{wo}: {wert!r} ist kein Datum JJJJ-MM-TT") from exc


def bewertungen_laden(toml_pfad: Path, pip_audit_pfad: Path) -> list[Bewertung]:
    """Bewertungen aus der TOML-Datei und den pip-audit-Ausnahmen; Fehler im Format brechen ab."""
    bewertungen: list[Bewertung] = []
    if toml_pfad.exists():
        daten = tomllib.loads(toml_pfad.read_text(encoding="utf-8"))
        for nr, eintrag in enumerate(daten.get("bewertung", []), start=1):
            wo = f"{toml_pfad.name}, Bewertung {nr} ({eintrag.get('kennung', '?')})"
            zustand = eintrag.get("zustand", "")
            if zustand not in ZUSTAENDE:
                raise ValueError(f"{wo}: zustand {zustand!r} unbekannt, erlaubt: {sorted(ZUSTAENDE)}")
            begruendung = eintrag.get("begruendung", "")
            if zustand == "not_affected" and begruendung not in BEGRUENDUNGEN:
                raise ValueError(f"{wo}: not_affected braucht begruendung aus {sorted(BEGRUENDUNGEN)}")
            reaktionen = tuple(eintrag.get("reaktion", []))
            if unbekannt := set(reaktionen) - REAKTIONEN:
                raise ValueError(f"{wo}: reaktion {sorted(unbekannt)} unbekannt, erlaubt: {sorted(REAKTIONEN)}")
            if not str(eintrag.get("detail", "")).strip():
                raise ValueError(f"{wo}: detail fehlt (Begründung in Worten)")
            bewertungen.append(
                Bewertung(
                    kennung=str(eintrag["kennung"]),
                    zustand=zustand,
                    detail=str(eintrag["detail"]).strip(),
                    bewertet_am=_datum(eintrag.get("bewertet_am"), wo),
                    paket=str(eintrag.get("paket", "")),
                    begruendung=begruendung,
                    reaktionen=reaktionen,
                    gueltig_bis=_datum(eintrag["gueltig_bis"], wo) if "gueltig_bis" in eintrag else None,
                )
            )
    if pip_audit_pfad.exists():
        # Eine Ausnahme von pip-audit heißt: keine korrigierte Version, betroffener Teil läuft bei uns nicht.
        for eintrag in json.loads(pip_audit_pfad.read_text(encoding="utf-8")).get("ausnahmen", []):
            # Die Ausnahmen nennen Paket und Version („pillow 13.0.0“), der Vergleich läuft über den Namen
            name = str(eintrag.get("paket") or "").strip().partition(" ")[0]
            for kennung in [eintrag["kennung"], *eintrag.get("aliase", [])]:
                bewertungen.append(
                    Bewertung(
                        kennung=str(kennung),
                        zustand="not_affected",
                        detail=f"Ausnahme in pip-audit: {eintrag.get('grund', '')}".strip(),
                        # Die Ausnahmen tragen kein Datum der Bewertung, nur ihr Ablaufdatum
                        bewertet_am=None,
                        paket=f"pkg:pypi/{name}" if name else "",
                        begruendung="code_not_reachable",
                        gueltig_bis=_datum(eintrag["bis"], pip_audit_pfad.name),
                    )
                )
    return bewertungen


def _methode(vektor: str, ist_v2: bool) -> str:
    if ist_v2:
        return "CVSSv2"
    if vektor.startswith("CVSS:4.0/"):
        return "CVSSv4"
    if vektor.startswith("CVSS:3.0/"):
        return "CVSSv3"
    return "CVSSv31"


def _stufe(punkte: float) -> str:
    if punkte >= 9.0:
        return "critical"
    if punkte >= 7.0:
        return "high"
    if punkte >= 4.0:
        return "medium"
    if punkte > 0:
        return "low"
    return "none"


def bewertungen_cvss(befund: dict[str, Any]) -> list[dict[str, Any]]:
    """CVSS-Bewertungen eines Trivy-Befunds; die Quelle des Schweregrads zuerst, dann NVD, dann der Rest.

    Gibt es keinen CVSS-Wert, steht die Untergrenze der Schweregradstufe da, offen als abgeleitet gekennzeichnet.
    """
    cvss: dict[str, dict[str, Any]] = befund.get("CVSS") or {}
    reihenfolge = [befund.get("SeveritySource", ""), "nvd", *sorted(cvss)]
    gesehen: set[str] = set()
    ergebnis: list[dict[str, Any]] = []
    for quelle in reihenfolge:
        if not quelle or quelle in gesehen or quelle not in cvss:
            continue
        gesehen.add(quelle)
        werte = cvss[quelle]
        # CVSS v3.1 zuerst: Danach richten sich NVD und die meisten Hinweise; v4 und v2 folgen
        for vektor_feld, punkte_feld, ist_v2 in (
            ("V3Vector", "V3Score", False),
            ("V40Vector", "V40Score", False),
            ("V2Vector", "V2Score", True),
        ):
            punkte = werte.get(punkte_feld)
            if punkte is None:
                continue
            vektor = str(werte.get(vektor_feld, ""))
            bewertung: dict[str, Any] = {
                "source": {"name": quelle},
                "score": float(punkte),
                "severity": _stufe(float(punkte)),
                "method": _methode(vektor, ist_v2),
            }
            if vektor:
                bewertung["vector"] = vektor
            ergebnis.append(bewertung)
    # openCode nimmt die erste CVSS-Bewertung der Liste: v2 nach hinten (stabile Sortierung)
    ergebnis.sort(key=lambda b: b["method"] == "CVSSv2")
    if ergebnis:
        return ergebnis
    stufe = str(befund.get("Severity", "UNKNOWN")).upper()
    punkte = STUFEN_UNTERGRENZE.get(stufe, 0.0)
    return [
        {
            "source": {"name": "mandari"},
            "score": punkte,
            "severity": stufe.lower() if stufe in STUFEN_UNTERGRENZE else "unknown",
            "method": "CVSSv31",
            "justification": (
                f"Kein CVSS-Wert in den Quellen; Untergrenze der Stufe {stufe} nach CVSS v3.1 eingesetzt."
                if stufe in STUFEN_UNTERGRENZE
                else "Kein CVSS-Wert und kein Schweregrad in den Quellen."
            ),
        }
    ]


def _zeit(wert: dt.datetime) -> str:
    return wert.astimezone(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def befunde_lesen(berichte: list[Path]) -> list[dict[str, Any]]:
    """Alle Befunde der Trivy-Berichte, je Kennung und Paket (purl) einmal."""
    befunde: dict[tuple[str, str], dict[str, Any]] = {}
    for bericht in berichte:
        daten = json.loads(bericht.read_text(encoding="utf-8"))
        for ergebnis in daten.get("Results") or []:
            for befund in ergebnis.get("Vulnerabilities") or []:
                purl = (befund.get("PkgIdentifier") or {}).get("PURL") or (
                    f"pkg:generic/{befund.get('PkgName', '?')}@{befund.get('InstalledVersion', '')}"
                )
                befunde.setdefault((befund["VulnerabilityID"], purl), {**befund, "_purl": purl})
    return [befunde[schluessel] for schluessel in sorted(befunde)]


def vex_bauen(
    befunde: list[dict[str, Any]],
    bewertungen: list[Bewertung],
    stand: dict[str, str],
    version: str,
    jetzt: dt.datetime,
    umfang: str = UMFANG,
) -> tuple[dict[str, Any], list[str]]:
    """Das VEX-Dokument und Warnungen (abgelaufene Bewertungen); ``stand`` wird um neue Befunde ergänzt."""
    warnungen: list[str] = []
    eintraege: list[dict[str, Any]] = []
    # Jedes affects.ref braucht eine Komponente mit dieser bom-ref im selben Dokument (CycloneDX 1.6)
    komponenten: dict[str, dict[str, Any]] = {}
    for befund in befunde:
        kennung = befund["VulnerabilityID"]
        purl = befund["_purl"]
        komponenten.setdefault(
            purl,
            {
                "type": "library",
                "bom-ref": purl,
                "name": str(befund.get("PkgName") or purl_ohne_version(purl).rpartition("/")[2]),
                **({"version": str(befund["InstalledVersion"])} if befund.get("InstalledVersion") else {}),
                "purl": purl,
            },
        )
        kennungen = {kennung, *(befund.get("VendorIDs") or [])}
        schluessel = f"{kennung}|{purl_ohne_version(purl)}"
        erstmals = stand.setdefault(schluessel, _zeit(jetzt))

        analyse: dict[str, Any] = {"state": "in_triage", "firstIssued": erstmals, "lastUpdated": _zeit(jetzt)}
        eigenschaften: list[dict[str, str]] = []
        bewertung = next((b for b in bewertungen if b.passt(kennungen, purl)), None)
        if bewertung and bewertung.gueltig_bis and bewertung.gueltig_bis < jetzt.date():
            warnungen.append(
                f"Bewertung von {kennung} ({purl}) ist am {bewertung.gueltig_bis} abgelaufen: wieder offen"
            )
            bewertung = None
        if bewertung:
            analyse["state"] = bewertung.zustand
            analyse["detail"] = bewertung.detail
            if bewertung.begruendung:
                analyse["justification"] = bewertung.begruendung
            if bewertung.reaktionen:
                analyse["response"] = list(bewertung.reaktionen)
            if bewertung.bewertet_am:
                beantwortet = dt.datetime.combine(bewertung.bewertet_am, dt.time(), tzinfo=dt.UTC)
                eigenschaften.append({"name": "firstResponded", "value": _zeit(beantwortet)})
        elif not befund.get("FixedVersion") and befund.get("Status") in STATUS_DER_DISTRIBUTION:
            analyse["detail"] = STATUS_DER_DISTRIBUTION[befund["Status"]]
            analyse["response"] = ["can_not_fix"]
        if befund.get("FixedVersion"):
            eigenschaften.append({"name": "mandari:korrigiert_in", "value": str(befund["FixedVersion"])})

        eintrag: dict[str, Any] = {
            "bom-ref": f"{kennung}@{purl}",
            "id": kennung,
            "ratings": bewertungen_cvss(befund),
            "affects": [{"ref": purl}],
            "analysis": analyse,
        }
        quelle = befund.get("DataSource") or {}
        if quelle.get("Name"):
            eintrag["source"] = {"name": quelle["Name"], **({"url": quelle["URL"]} if quelle.get("URL") else {})}
        if befund.get("CweIDs"):
            eintrag["cwes"] = [int(c.split("-", 1)[1]) for c in befund["CweIDs"] if c.split("-", 1)[-1].isdigit()]
        if befund.get("Title") or befund.get("Description"):
            eintrag["description"] = str(befund.get("Title") or befund.get("Description"))[:1000]
        if befund.get("PrimaryURL"):
            eintrag["advisories"] = [{"url": befund["PrimaryURL"]}]
        if befund.get("PublishedDate"):
            eintrag["published"] = befund["PublishedDate"]
        if andere := sorted(kennungen - {kennung}):
            eintrag["references"] = [{"id": k, "source": {"name": "GitHub Advisory Database"}} for k in andere]
        if eigenschaften:
            eintrag["properties"] = eigenschaften
        eintraege.append(eintrag)

    dokument = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "serialNumber": f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, f'https://github.com/mandariOSS/mandari/vex/{version}/{_zeit(jetzt)}')}",
        "version": 1,
        "metadata": {
            "timestamp": _zeit(jetzt),
            "component": {
                "type": "application",
                "bom-ref": f"mandari@{version}",
                "name": "mandari",
                "version": version,
                "purl": f"pkg:github/mandariOSS/mandari@{version}",
                "externalReferences": [{"type": "vcs", "url": "https://github.com/mandariOSS/mandari"}],
            },
            "supplier": {"name": "mandari", "url": ["https://mandari.de"]},
            "properties": [{"name": "mandari:umfang", "value": umfang}],
        },
        "components": [komponenten[purl] for purl in sorted(komponenten)],
        # Auch ohne Befunde eine Liste: openCode erwartet das Feld.
        "vulnerabilities": eintraege,
    }
    return dokument, warnungen


def ohne_zeitstempel(dokument: dict[str, Any]) -> dict[str, Any]:
    """Das Dokument ohne die Angaben, die sich bei jedem Lauf ändern (Zeitpunkt, Seriennummer, lastUpdated)."""
    kopie: dict[str, Any] = json.loads(json.dumps(dokument))
    kopie.pop("serialNumber", None)
    kopie.get("metadata", {}).pop("timestamp", None)
    for eintrag in kopie.get("vulnerabilities", []):
        eintrag.get("analysis", {}).pop("lastUpdated", None)
    return kopie


def uebersicht(dokument: dict[str, Any], warnungen: list[str]) -> str:
    """Kurzbericht in Markdown: Anzahl je Zustand, offene Befunde ab CVSS 7."""
    eintraege = dokument["vulnerabilities"]
    zaehler: dict[str, int] = {}
    offen_hoch: list[str] = []
    for e in eintraege:
        zustand = e["analysis"]["state"]
        zaehler[zustand] = zaehler.get(zustand, 0) + 1
        punkte = e["ratings"][0]["score"]
        if zustand not in BEHANDELT and punkte >= GRENZE_HOCH:
            offen_hoch.append(f"- `{e['id']}` in `{e['affects'][0]['ref']}` (CVSS {punkte}, {zustand})")
    version = dokument["metadata"]["component"]["version"]
    zeilen = [f"### VEX für mandari {version}", "", f"{len(eintraege)} Befunde"]
    zeilen += [f"- {zustand}: {anzahl}" for zustand, anzahl in sorted(zaehler.items())]
    zeilen += ["", f"Offen ab CVSS {GRENZE_HOCH}: {len(offen_hoch)}", *offen_hoch]
    if warnungen:
        zeilen += ["", "Warnungen:", *(f"- {w}" for w in warnungen)]
    return "\n".join(zeilen) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("berichte", nargs="*", type=Path, help="Trivy-Berichte (JSON)")
    parser.add_argument("--version", required=True, help="Version oder Zweig, z. B. v0.16.0 oder main")
    parser.add_argument("--stand", required=True, type=Path, help="Zustandsdatei mit dem ersten Auftreten je Befund")
    parser.add_argument("--ausgabe", required=True, type=Path, help="Zieldatei für das VEX (CycloneDX JSON)")
    parser.add_argument("--bewertungen", type=Path, default=BEWERTUNGEN)
    parser.add_argument("--pip-audit-ausnahmen", type=Path, default=PIP_AUDIT_AUSNAHMEN)
    parser.add_argument("--umfang", default=UMFANG, help="Was das VEX abdeckt, etwa ein Image mit Digest")
    parser.add_argument("--jetzt", help="Zeitpunkt (ISO 8601), nur für Tests")
    args = parser.parse_args(argv)

    jetzt = dt.datetime.fromisoformat(args.jetzt) if args.jetzt else dt.datetime.now(dt.UTC)
    try:
        bewertungen = bewertungen_laden(args.bewertungen, args.pip_audit_ausnahmen)
    except (ValueError, KeyError, tomllib.TOMLDecodeError) as exc:
        print(f"Bewertungen nicht lesbar: {exc}", file=sys.stderr)
        return 2

    stand: dict[str, str] = {}
    if args.stand.exists():
        stand = json.loads(args.stand.read_text(encoding="utf-8")).get("erstmals", {})
    dokument, warnungen = vex_bauen(
        befunde_lesen(args.berichte), bewertungen, stand, args.version, jetzt, umfang=args.umfang
    )

    # Hat sich außer den Zeitstempeln nichts geändert, bleibt die Datei, wie sie ist (kein Commit je Lauf)
    vorher = json.loads(args.ausgabe.read_text(encoding="utf-8")) if args.ausgabe.exists() else None
    if vorher is None or ohne_zeitstempel(vorher) != ohne_zeitstempel(dokument):
        args.ausgabe.parent.mkdir(parents=True, exist_ok=True)
        args.ausgabe.write_text(json.dumps(dokument, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    args.stand.parent.mkdir(parents=True, exist_ok=True)
    args.stand.write_text(
        json.dumps({"erstmals": dict(sorted(stand.items()))}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(uebersicht(dokument, warnungen), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
