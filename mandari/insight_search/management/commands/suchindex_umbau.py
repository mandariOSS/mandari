# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Neue Abbildung der Suchindizes neben der alten aufbauen, vergleichen und über Aliasse umstellen (Issue #940).

    manage.py suchindex_umbau status                       # Belegung der Namen, weitere Indizes, Platz, Heap
    manage.py suchindex_umbau aufbauen                     # <index>_v3 aus dem Bestand (alle Indizes)
    manage.py suchindex_umbau aufbauen --index papers --kommune <uuid>   # Probe (lässt sich nicht umstellen)
    manage.py suchindex_umbau nachholen                    # Ereignisse seit dem Aufbau in die neuen Indizes
    manage.py suchindex_umbau vergleichen [--stichprobe 200] [--json] [--streng]
    manage.py suchindex_umbau umstellen --ja               # Namen in einem Aufruf auf <index>_v3 legen
    manage.py suchindex_umbau zurueck --ja [--auf 2]       # Namen zurück auf die vorige Abbildung
    manage.py suchindex_umbau loeschen --version 2 --ja    # nicht mehr benötigte Indizes löschen

Der Ablauf steht in ``insight_search.umbau`` und in DEPLOYMENT.md („Suchindex: neue Abbildung“). ``aufbauen`` liest
den ganzen Bestand wie ``reindex_elasticsearch``: als eigener Prozess außerhalb der Hauptlast starten, nicht im
Worker. ``umstellen``, ``zurueck`` und ``loeschen`` stehen im Sicherheitsprotokoll; scheitert der Eintrag, unterbleibt
der Eingriff.

Der Vergleich gibt den Exit-Code 0 auch bei Abweichungen; ``--streng`` liefert dann 1. Ausgegeben werden nur
Kennungen, Zahlen und Feldnamen, nie Inhalte.
"""

from __future__ import annotations

import json
import sys
import uuid
from dataclasses import asdict
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction
from django.utils import timezone

from apps.events.eingriffe import record_command
from insight_search import abonnement, umbau
from insight_search.indices import ABBILDUNG_ALT, ABBILDUNG_NEU, ABBILDUNGEN, INDEXES


def _mb(anzahl: int | None) -> str:
    return "-" if anzahl is None else f"{anzahl / (1024 * 1024):.1f} MB"


def _gb(anzahl: int) -> str:
    return f"{anzahl / 1024**3:.1f} GB"


class Command(BaseCommand):
    help = "Neue Abbildung der Suchindizes: status, aufbauen, nachholen, vergleichen, umstellen, zurueck, loeschen."

    def add_arguments(self, parser: CommandParser) -> None:
        unter = parser.add_subparsers(dest="aktion", required=True)
        status = unter.add_parser("status", help="Belegung der Namen, weitere Indizes, Platz und Heap.")
        status.add_argument("--json", action="store_true", help="Ergebnis als JSON.")

        aufbauen = unter.add_parser("aufbauen", help="Indizes der neuen Abbildung aus dem Bestand bauen.")
        self._auswahl(aufbauen)
        aufbauen.add_argument(
            "--kommune", action="append", default=[], metavar="UUID", help="Nur diese Kommunen (Probe, mehrfach)."
        )
        aufbauen.add_argument(
            "--neu", action="store_true", help="Vorhandenen Index der Abbildung löschen und neu bauen."
        )
        aufbauen.add_argument(
            "--abgebrochen",
            action="store_true",
            help="Mit --neu: auch einen Index auf „laeuft“ ersetzen (nur, wenn kein Aufbau mehr läuft).",
        )

        nachholen = unter.add_parser("nachholen", help="Ereignisse seit dem Aufbau in die neuen Indizes nachholen.")
        self._auswahl(nachholen)

        vergleichen = unter.add_parser("vergleichen", help="Alten und neuen Index vergleichen (Zahlen, Stichprobe).")
        self._auswahl(vergleichen)
        vergleichen.add_argument("--stichprobe", type=int, default=200, help="Dokumente je Index (200).")
        vergleichen.add_argument("--beispiele", type=int, default=5, help="Kennungen je Befund (5).")
        vergleichen.add_argument("--seed", type=int, default=None, help="Zufallsstart der Stichprobe.")
        vergleichen.add_argument("--json", action="store_true", help="Ergebnis als JSON (z. B. für ein Protokoll).")
        vergleichen.add_argument("--streng", action="store_true", help="Exit-Code 1 bei Abweichungen.")

        umstellen = unter.add_parser("umstellen", help="Namen auf die neue Abbildung legen (ein Aufruf).")
        self._auswahl(umstellen)
        umstellen.add_argument("--ja", action="store_true", help="Wirklich umstellen.")
        umstellen.add_argument(
            "--ohne-abonnement",
            action="store_true",
            help="Auch umstellen, wenn das Abonnement suchindex nicht in die Live-Indizes schreibt.",
        )

        zurueck = unter.add_parser("zurueck", help="Namen zurück auf die vorige Abbildung legen.")
        self._auswahl(zurueck, version=False)
        zurueck.add_argument("--ja", action="store_true", help="Wirklich zurückstellen.")
        zurueck.add_argument("--auf", type=int, choices=ABBILDUNGEN, default=ABBILDUNG_ALT, help="Ziel (2).")

        loeschen = unter.add_parser("loeschen", help="Indizes einer Abbildung löschen, die nicht live sind.")
        self._auswahl(loeschen, version=False)
        loeschen.add_argument("--version", type=int, choices=ABBILDUNGEN, required=True, help="Abbildung.")
        loeschen.add_argument("--ja", action="store_true", help="Wirklich löschen.")
        loeschen.add_argument(
            "--abgebrochen",
            action="store_true",
            help="Auch einen Index auf „laeuft“ löschen (nur, wenn kein Aufbau mehr läuft).",
        )

    @staticmethod
    def _auswahl(parser: CommandParser, *, version: bool = True) -> None:
        parser.add_argument(
            "--index", action="append", default=[], choices=INDEXES, help="Index (mehrfach); sonst alle."
        )
        if version:
            parser.add_argument(
                "--version", type=int, choices=ABBILDUNGEN, default=ABBILDUNG_NEU, help="Abbildung (3)."
            )

    def handle(self, *args: Any, **options: Any) -> None:
        es = abonnement.client()
        aktion = options["aktion"]
        try:
            getattr(self, f"_{aktion}")(es, options)
        except umbau.UmbauError as exc:
            raise CommandError(str(exc)) from exc

    @staticmethod
    def _indizes(angaben: list[str]) -> list[str]:
        return [index for index in INDEXES if index in angaben] if angaben else list(INDEXES)

    def _protokoll(self, aktion: str, **details: Any) -> None:
        """Eingriff vorab im Sicherheitsprotokoll festhalten: Scheitert der Eintrag, unterbleibt der Eingriff."""
        with transaction.atomic():
            record_command("suchindex_umbau", f"suchindex_umbau_{aktion}", **details)

    # --- status ---------------------------------------------------------------------------------

    def _status(self, es: Any, options: dict[str, Any]) -> None:
        stand = umbau.stand(es)
        if options["json"]:
            self.stdout.write(json.dumps(stand.as_dict(), ensure_ascii=False, indent=2, default=str))
            return
        self.stdout.write(f"Schalter SEARCH_INDEX_SUBSCRIPTION: {stand.schalter_abonnement}")
        self.stdout.write(f"Abbildung bei Neuinstallation (SEARCH_INDEX_ABBILDUNG): {stand.abbildung_neuinstallation}")
        self.stdout.write(
            f"Abonnement {abonnement.NAME}: Cursor {stand.cursor if stand.cursor is not None else '-'} "
            f"von {stand.hoechste_folgenummer}"
        )
        if stand.fehler:
            self.stdout.write(self.style.WARNING(f"Elasticsearch nicht abfragbar ({stand.fehler})."))
            return
        for zeile in stand.indizes:
            hinter = zeile.live or "fehlt"
            art = "Alias" if zeile.alias else "ohne Alias"
            self.stdout.write(
                f"  {zeile.index:14} → {hinter:16} ({art}, Abbildung {zeile.abbildung_live})  "
                f"{zeile.live_dokumente:>10} Dokumente  {_mb(zeile.live_bytes):>10}"
            )
            if zeile.nachlauf_ab is not None:
                self.stdout.write(
                    self.style.WARNING(
                        f"      Nachlauf nach dem Wechsel steht ab Folgenummer {zeile.nachlauf_ab} aus: "
                        "den letzten Befehl (umstellen bzw. zurueck) oder nachholen wiederholen"
                    )
                )
            for weiterer in zeile.weitere:
                meta = weiterer["meta"]
                angaben = ", ".join(
                    f"{schluessel} {meta[schluessel]}"
                    for schluessel in ("aufbau", "stand", "abgeloest_bei", "kommunen")
                    if meta.get(schluessel) not in (None, "")
                )
                self.stdout.write(
                    f"      {weiterer['name']:16} {weiterer['dokumente']:>10} Dokumente  "
                    f"{_mb(weiterer['bytes']):>10}  {angaben}"
                )
        for knoten in stand.knoten:
            self.stdout.write(
                f"Knoten {knoten['knoten']}: Platte frei {_gb(knoten['platte_frei_bytes'])} von "
                f"{_gb(knoten['platte_gesamt_bytes'])}, Heap {_mb(knoten['heap_belegt_bytes'])} von "
                f"{_mb(knoten['heap_max_bytes'])}"
            )
        frei = sum(knoten["platte_frei_bytes"] for knoten in stand.knoten)
        hinweis = f"Platzbedarf eines Neuaufbaus etwa {_gb(stand.bedarf_bytes)} (alte Indizes × {umbau.ZUSCHLAG})"
        if stand.knoten and stand.bedarf_bytes > frei * 0.8:
            self.stdout.write(self.style.WARNING(hinweis + ": mehr als 80 % des freien Platzes, erst Platz schaffen."))
        else:
            self.stdout.write(hinweis)

    # --- aufbauen und nachholen ------------------------------------------------------------------

    def _aufbauen(self, es: Any, options: dict[str, Any]) -> None:
        try:
            kommunen = [uuid.UUID(angabe) for angabe in options["kommune"]]
        except ValueError:
            raise CommandError("--kommune: Kennung einer Kommune (UUID) angeben.") from None
        if options["abgebrochen"] and not options["neu"]:
            raise CommandError("--abgebrochen nur mit --neu.")
        ergebnisse = umbau.aufbauen(
            es,
            version=options["version"],
            indizes=self._indizes(options["index"]),
            kommunen=kommunen,
            ersetzen=options["neu"],
            abgebrochen=options["abgebrochen"],
        )
        nicht_verfuegbar = abgelehnt = 0
        for werte in ergebnisse.values():
            zahlen = ", ".join(
                f"{name} {anzahl}"
                for name, anzahl in werte.items()
                if name not in ("name", "stand", "vollstaendig") and anzahl
            )
            self.stdout.write(f"  {werte['name']:18} Stand {werte['stand']}  {zahlen or 'nichts'}")
            nicht_verfuegbar += int(werte.get("unavailable") or 0)
            abgelehnt += int(werte.get("rejected") or 0)
        if abgelehnt:
            raise CommandError(
                f"Elasticsearch hat {abgelehnt} Dokumente abgelehnt (Log: „Suchindex: Dokument abgelehnt“). "
                "Ursache beheben, dann mit --neu noch einmal aufbauen; so lässt sich der Index nicht umstellen."
            )
        if nicht_verfuegbar:
            raise CommandError("Elasticsearch war zeitweise nicht verfügbar; mit --neu noch einmal aufbauen.")
        if kommunen:
            self.stdout.write("Teilaufbau (nur gewählte Kommunen): zum Prüfen, nicht zum Umstellen.")
        self.stdout.write(self.style.SUCCESS("Aufbau abgeschlossen. Weiter: nachholen, vergleichen."))

    def _nachholen(self, es: Any, options: dict[str, Any]) -> None:
        ergebnis = umbau.nachholen(es, version=options["version"], indizes=self._indizes(options["index"]))
        self._nachholen_ausgeben("Nachgeholt", ergebnis)

    def _nachholen_ausgeben(self, titel: str, ergebnis: dict[str, Any]) -> None:
        if ergebnis.get("nachlauf"):
            self._nachholen_ausgeben("Nachlauf nach dem Wechsel", ergebnis["nachlauf"])
        if ergebnis.get("von") is None:
            self.stdout.write(f"{titel}: nichts (kein Index offen)")
            return
        zahlen = ", ".join(
            f"{name} {anzahl}" for name, anzahl in ergebnis.items() if name not in ("von", "bis", "nachlauf") and anzahl
        )
        self.stdout.write(f"{titel}: Folgenummern {ergebnis['von']} bis {ergebnis['bis']}, {zahlen or 'nichts'}")

    # --- vergleichen ----------------------------------------------------------------------------

    def _vergleichen(self, es: Any, options: dict[str, Any]) -> None:
        ergebnisse = umbau.vergleichen(
            es,
            version=options["version"],
            indizes=self._indizes(options["index"]),
            stichprobe=max(0, options["stichprobe"]),
            seed=options["seed"],
            beispiele=max(0, options["beispiele"]),
        )
        abweichung = not all(vergleich.gleich for vergleich in ergebnisse)
        if options["json"]:
            daten = {
                "zeitpunkt": timezone.now().isoformat(),
                "cursor": umbau.cursor(),
                "abweichung": abweichung,
                "indizes": [{**asdict(vergleich), "gleich": vergleich.gleich} for vergleich in ergebnisse],
            }
            self.stdout.write(json.dumps(daten, ensure_ascii=False, indent=2))
        else:
            for vergleich in ergebnisse:
                zeile = (
                    f"{vergleich.index:14} {vergleich.alt} {vergleich.alt_dokumente}  "
                    f"{vergleich.neu} {vergleich.neu_dokumente}  "
                    f"Stichprobe {vergleich.stichprobe}: fehlt {vergleich.fehlt}, abweichend {vergleich.abweichend}, "
                    f"älter {vergleich.aelter}"
                )
                self.stdout.write(zeile if vergleich.gleich else self.style.WARNING(zeile))
                for kommune, alt, neu in vergleich.kommunen_abweichend[:20]:
                    self.stdout.write(f"    Kommune {kommune}: {alt} → {neu}")
                if len(vergleich.kommunen_abweichend) > 20:
                    self.stdout.write(f"    … {len(vergleich.kommunen_abweichend) - 20} weitere Kommunen")
                if vergleich.felder:
                    self.stdout.write("    Felder: " + ", ".join(f"{feld} {n}" for feld, n in vergleich.felder.items()))
                for titel, beispiele in (
                    ("fehlt", vergleich.beispiele_fehlt),
                    ("abweichend", vergleich.beispiele_abweichend),
                ):
                    if beispiele:
                        self.stdout.write(f"    {titel}: {', '.join(beispiele)}")
                if vergleich.aelter:
                    self.stdout.write("    Neuer Index hinkt hinterher: nachholen, dann noch einmal vergleichen.")
        if abweichung and options["streng"]:
            sys.exit(1)

    # --- umstellen, zurueck, loeschen ------------------------------------------------------------

    def _umstellen(self, es: Any, options: dict[str, Any]) -> None:
        if not options["ja"]:
            raise CommandError("Umstellen nur mit --ja (vorher vergleichen).")
        indizes = self._indizes(options["index"])
        self._protokoll("umstellen", version=options["version"], indizes=indizes, cursor=umbau.cursor())
        wechsel = umbau.umstellen(
            es, version=options["version"], indizes=indizes, ohne_abonnement=options["ohne_abonnement"]
        )
        self._wechsel_ausgeben(wechsel)
        self.stdout.write(
            self.style.SUCCESS(
                f"Umgestellt auf Abbildung {wechsel.version}. Rückweg: manage.py suchindex_umbau zurueck --ja"
            )
        )

    def _zurueck(self, es: Any, options: dict[str, Any]) -> None:
        if not options["ja"]:
            raise CommandError("Zurückstellen nur mit --ja.")
        indizes = self._indizes(options["index"])
        self._protokoll("zurueck", version=options["auf"], indizes=indizes, cursor=umbau.cursor())
        wechsel = umbau.zurueck(es, auf=options["auf"], indizes=indizes)
        self._wechsel_ausgeben(wechsel)
        self.stdout.write(self.style.SUCCESS(f"Zurück auf Abbildung {wechsel.version}."))

    def _wechsel_ausgeben(self, wechsel: umbau.Wechsel) -> None:
        for index, (vorher, nachher) in wechsel.indizes.items():
            self.stdout.write(f"  {index:14} {vorher or '-'} → {nachher}")
        for index, klon in wechsel.klone.items():
            self.stdout.write(f"  {index:14} alter Index für den Rückweg geklont nach {klon}")
        if wechsel.nachholen_vorher:
            self._nachholen_ausgeben("Vorher nachgeholt", wechsel.nachholen_vorher)
        self._nachholen_ausgeben("Nachher nachgeholt", wechsel.nachholen_nachher)

    def _loeschen(self, es: Any, options: dict[str, Any]) -> None:
        if not options["ja"]:
            raise CommandError("Löschen nur mit --ja.")
        indizes = self._indizes(options["index"])
        self._protokoll("loeschen", version=options["version"], indizes=indizes)
        geloescht = umbau.loeschen(es, version=options["version"], indizes=indizes, abgebrochen=options["abgebrochen"])
        self.stdout.write(f"Gelöscht: {', '.join(geloescht) or 'nichts vorhanden'}")
