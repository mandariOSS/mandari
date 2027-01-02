# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vektorsuche verwalten (Issue #1694, DEPLOYMENT.md „Vektorsuche“).

    manage.py vektorindex status [--json]          # Schalter, pgvector, Abschnitte, ausstehend, Abonnement
    manage.py vektorindex einrichten [--kommune UUID]  # Erweiterung, Spalte und Index; dazu eigener Index je Kommune
    manage.py vektorindex pruefen                  # Einbettungsdienste mit einem Probesatz aufrufen
    manage.py vektorindex aufbauen [--kommune UUID] [--index tops] [--einbetten]
    manage.py vektorindex einbetten [--parallel 4] [--hoechstens N]

``aufbauen`` schreibt die Abschnitte des ganzen Bestands (oder der gewählten Kommunen), ohne ``--einbetten`` nur die
Abschnitte: schnell, ohne Einbettungsdienst. ``einbetten`` holt danach die Vektoren aller ausstehenden Abschnitte, mit
``--parallel`` in mehreren Strängen (der Anbieter begrenzt die Anfragen je Minute). Beides lässt sich abbrechen und
neu starten: Unveränderte Abschnitte mit Vektor bleiben, wie sie sind. Als eigener Prozess starten, nicht im Worker.

Ausgegeben werden nur Zahlen und Kennungen, nie Inhalte.
"""

from __future__ import annotations

import dataclasses
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from itertools import batched
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import connection

from insight_search import schatten
from insight_search.vektor import abonnement, einbettung, projektion, speicher

INDEXE = abonnement.INDEXE
#: Objekte je Block beim Aufbauen und Einbetten
BLOCK = 50
#: Versuche je Stapel im Lauf über den Bestand: nach ``Retry-After`` des Anbieters, sonst 2, 4, 8 … höchstens 60 s
VERSUCHE_BESTAND = 30
#: Probesatz für ``pruefen`` und die Mindestübereinstimmung zweier Dienste desselben Modells
PROBESATZ = "Sichere Schulwege für den Radverkehr"
MINDEST_KOSINUS = 0.99


class Command(BaseCommand):
    help = "Vektorsuche: status, einrichten, pruefen, aufbauen, einbetten."

    def add_arguments(self, parser: CommandParser) -> None:
        unter = parser.add_subparsers(dest="aktion", required=True)
        status = unter.add_parser("status", help="Schalter, pgvector, Abschnitte, ausstehend, Abonnement.")
        status.add_argument("--json", action="store_true")
        einrichten = unter.add_parser("einrichten", help="Erweiterung vector, Spalte und Index, soweit sie fehlen.")
        einrichten.add_argument(
            "--kommune",
            action="append",
            default=[],
            metavar="UUID",
            help="Dazu ein eigener Index für diese Kommune (gebuchtes Kommunenportal), ohne die Tabelle zu sperren.",
        )
        unter.add_parser("pruefen", help="Einbettungsdienste mit einem Probesatz aufrufen.")
        aufbauen = unter.add_parser("aufbauen", help="Abschnitte des Bestands schreiben (Erstbefüllung).")
        aufbauen.add_argument("--kommune", action="append", default=[], metavar="UUID")
        aufbauen.add_argument("--index", action="append", default=[], choices=INDEXE)
        aufbauen.add_argument("--einbetten", action="store_true", help="Gleich einbetten (sonst: einbetten danach).")
        einbetten = unter.add_parser("einbetten", help="Vektoren für ausstehende Abschnitte holen.")
        einbetten.add_argument("--parallel", type=int, default=1, help="Stränge (Standard 1).")
        einbetten.add_argument("--hoechstens", type=int, default=0, help="Höchstens so viele Objekte (0 = alle).")

    def handle(self, *args: Any, **options: Any) -> None:
        aktion = options["aktion"]
        if aktion == "status":
            self._status(json_ausgabe=options["json"])
        elif aktion == "einrichten":
            self._einrichten(self._kommunen(options))
        elif aktion == "pruefen":
            self._pruefen()
        elif aktion == "aufbauen":
            self._aufbauen(options)
        else:
            self._einbetten(options)

    # --- status, einrichten, pruefen --------------------------------------------------------------

    def _status(self, *, json_ausgabe: bool) -> None:
        abo = schatten.subscription_status(abonnement.NAME, abonnement.TYPES)
        stand: dict[str, Any] = {
            "VEKTORSUCHE": settings.VEKTORSUCHE,
            "SUCHE_HYBRID": settings.SUCHE_HYBRID,
            "VEKTOR_MODELL": settings.VEKTOR_MODELL,
            "VEKTOR_DIMENSIONEN": settings.VEKTOR_DIMENSIONEN,
            "VEKTOR_DOKUMENTE": settings.VEKTOR_DOKUMENTE,
            "lokaler_dienst": bool(settings.VEKTOR_LOKAL_URL),
            "abschnitte": speicher.kennzahlen(),
            "abonnement": {
                "vorhanden": abo.vorhanden,
                "zustand": abo.zustand,
                "offen": abo.offen,
                "rueckstand_sekunden": round(abo.rueckstand_sekunden),
                "geparkt": abo.geparkt,
            },
        }
        if json_ausgabe:
            self.stdout.write(json.dumps(stand, ensure_ascii=False, indent=1))
            return
        for name in ("VEKTORSUCHE", "SUCHE_HYBRID", "VEKTOR_MODELL", "VEKTOR_DIMENSIONEN", "VEKTOR_DOKUMENTE"):
            self.stdout.write(f"{name}: {stand[name]}")
        self.stdout.write(f"Lokaler Einbettungsdienst: {'eingetragen' if stand['lokaler_dienst'] else 'fehlt'}")
        abschnitte = stand["abschnitte"]
        self.stdout.write(f"pgvector eingerichtet: {'ja' if abschnitte['verfuegbar'] else 'nein'}")
        for art, zahlen in abschnitte["arten"].items():
            self.stdout.write(f"  {art}: {zahlen['abschnitte']} Abschnitte, {zahlen['ausstehend']} ausstehend")
        if "mb_gesamt" in abschnitte:
            self.stdout.write(f"Platz: {abschnitte['mb_gesamt']} MB, davon Indizes {abschnitte['mb_indizes']} MB")
        a = stand["abonnement"]
        if not a["vorhanden"]:
            self.stdout.write(f"Abonnement {abonnement.NAME}: noch nicht angelegt")
        else:
            self.stdout.write(
                f"Abonnement {abonnement.NAME}: {a['zustand']}, {a['offen']} offen, "
                f"Rückstand {a['rueckstand_sekunden']} s, geparkt {a['geparkt'] or 0}"
            )

    def _einrichten(self, kommunen: list[uuid.UUID]) -> None:
        if connection.vendor != "postgresql":
            raise CommandError("Die Vektorsuche braucht PostgreSQL.")
        with connection.cursor() as cursor:
            schritte = speicher.einrichten(cursor)
        if not speicher.verfuegbar():
            raise CommandError("pgvector ist auf diesem Server nicht verfügbar (Image deploy/postgres).")
        self.stdout.write("\n".join(schritte) if schritte else "Alles schon eingerichtet.")
        for kommune in kommunen:
            beginn = time.perf_counter()
            with connection.cursor() as cursor:
                neu = speicher.index_der_kommune(cursor, kommune)
            dauer = f"angelegt in {time.perf_counter() - beginn:.0f} s" if neu else "schon vorhanden"
            self.stdout.write(f"{speicher.indexname(kommune)}: {dauer}")

    def _pruefen(self) -> None:
        """
        Beide Dienste mit demselben Probesatz; ihre Vektoren müssen fast gleich sein (Kosinus über 0,99): Anfragen
        bettet der lokale Dienst ein, Dokumente gegebenenfalls der Anbieter, verglichen wird beides miteinander.
        """
        dienste = {"lokal": einbettung.lokaler_dienst(), "dokumente": einbettung.dienst_fuer_dokumente()}
        fehler = False
        vektoren: dict[str, list[float]] = {}
        for rolle, dienst in dienste.items():
            if dienst is None:
                self.stdout.write(f"{rolle}: nicht eingerichtet")
                continue
            beginn = time.perf_counter()
            try:
                vektor = dienst.einbetten([PROBESATZ])[0]
            except (einbettung.EinbettungNichtVerfuegbarError, einbettung.EinbettungAbgelehntError) as ausnahme:
                self.stdout.write(f"{rolle} ({dienst.name}): Fehler {ausnahme}")
                fehler = True
                continue
            dauer = (time.perf_counter() - beginn) * 1000
            vektoren[rolle] = vektor
            self.stdout.write(f"{rolle} ({dienst.name}): {len(vektor)} Dimensionen, {dauer:.0f} ms")
        if len(vektoren) == 2 and dienste["lokal"] != dienste["dokumente"]:
            kosinus = sum(a * b for a, b in zip(vektoren["lokal"], vektoren["dokumente"], strict=True))
            self.stdout.write(f"Übereinstimmung lokal/Dokumente: Kosinus {kosinus:.4f}")
            if kosinus < MINDEST_KOSINUS:
                self.stdout.write(
                    "Die Dienste liefern nicht dasselbe Modell (VEKTOR_LOKAL_MODELL, VEKTOR_ANBIETER_MODELL)."
                )
                fehler = True
        if fehler:
            raise CommandError("Mindestens ein Einbettungsdienst antwortet nicht wie erwartet.")

    # --- aufbauen ---------------------------------------------------------------------------------

    def _aufbauen(self, options: dict[str, Any]) -> None:
        self._braucht_pgvector()
        kommunen = self._kommunen(options)
        dienst = self._dienst() if options["einbetten"] else None
        for index in [i for i in INDEXE if not options["index"] or i in options["index"]]:
            gesamt = projektion.Bilanz()
            beginn = time.perf_counter()
            for block in batched(projektion.kennungen_fuer_aufbau(index, kommunen), BLOCK):
                gesamt.addiere(projektion.aktualisieren(index, projektion.quellen(index, list(block)), dienst))
                if gesamt.objekte % 5000 < BLOCK:
                    self.stdout.write(f"{index}: {gesamt.als_dict()} nach {time.perf_counter() - beginn:.0f} s")
            self.stdout.write(f"{index} fertig: {gesamt.als_dict()} in {time.perf_counter() - beginn:.0f} s")

    # --- einbetten --------------------------------------------------------------------------------

    def _einbetten(self, options: dict[str, Any]) -> None:
        self._braucht_pgvector()
        dienst = self._dienst()
        objekte = projektion.ausstehende_objekte(options["hoechstens"])
        self.stdout.write(f"{len(objekte)} Objekte mit ausstehenden Abschnitten")
        bloecke = [
            (index, [kennung for _, kennung in block])
            for index in INDEXE
            for block in batched([o for o in objekte if o[0] == index], BLOCK)
        ]
        beginn = time.perf_counter()
        erledigt = projektion.Bilanz()

        def arbeiten(auftrag: tuple[str, list[uuid.UUID]]) -> projektion.Bilanz:
            index, kennungen = auftrag
            try:
                return projektion.aktualisieren(index, projektion.quellen(index, kennungen), dienst)
            finally:
                connection.close()  # Verbindung dieses Strangs

        with ThreadPoolExecutor(max_workers=max(1, options["parallel"])) as pool:
            for nummer, bilanz in enumerate(pool.map(arbeiten, bloecke), start=1):
                erledigt.eingebettet += bilanz.eingebettet
                erledigt.objekte += bilanz.objekte
                if nummer % 20 == 0 or nummer == len(bloecke):
                    dauer = time.perf_counter() - beginn
                    self.stdout.write(
                        f"{erledigt.objekte}/{len(objekte)} Objekte, {erledigt.eingebettet} Abschnitte eingebettet, "
                        f"{erledigt.eingebettet / max(dauer, 0.001):.1f} je s"
                    )

    # --- Hilfen -----------------------------------------------------------------------------------

    @staticmethod
    def _kommunen(options: dict[str, Any]) -> list[uuid.UUID]:
        try:
            return [uuid.UUID(k) for k in options["kommune"]]
        except ValueError:
            raise CommandError("--kommune: Kennung einer Kommune (UUID) angeben.") from None

    @staticmethod
    def _braucht_pgvector() -> None:
        if not speicher.verfuegbar():
            raise CommandError("pgvector ist nicht eingerichtet: zuerst manage.py vektorindex einrichten.")

    @staticmethod
    def _dienst() -> einbettung.Einbettungsdienst:
        dienst = einbettung.dienst_fuer_dokumente()
        if dienst is None:
            raise CommandError(
                "Kein Einbettungsdienst für Dokumente: VEKTOR_LOKAL_URL bzw. bei VEKTOR_DOKUMENTE=anbieter Schlüssel "
                "und Adresse in den KI-Einstellungen (DEPLOYMENT.md, „Vektorsuche“)."
            )
        # Ein Lauf über den Bestand wartet bei 429 oder 5xx, statt am ersten Stapel über der Ratengrenze abzubrechen
        return dataclasses.replace(dienst, versuche=VERSUCHE_BESTAND)
