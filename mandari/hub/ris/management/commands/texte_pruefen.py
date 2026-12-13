# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Befehl ``texte_pruefen``: erkennbar kaputte Texte im Bestand finden und ihre Neuerkennung gedrosselt anfordern
(Issue #940, ``hub/ris/neuerkennung.py``).

    python manage.py texte_pruefen                         # Probelauf: zählen, nichts ändern
    python manage.py texte_pruefen --ausfuehren            # anfordern (nur mit TEXT_EXTRACTION_RUNNER=worker)
    python manage.py texte_pruefen --pruefen 50000 --offen 500 --ausfuehren
    python manage.py texte_pruefen --body <uuid> --grund fast_leer --ausfuehren
    python manage.py texte_pruefen --von-vorn               # Stand verwerfen, vom Anfang prüfen

Geprüft werden erledigte Texte abgelegter Dateien, aufsteigend nach Kennung ab dem Stand des letzten Laufs
(``--pruefen`` je Lauf, Standard ``TEXT_NEUERKENNUNG_PRUEFEN``). Angefordert wird nur, solange weniger als ``--offen``
Neuerkennungen ausstehen (Standard ``TEXT_NEUERKENNUNG_OFFEN``, sonst 200). Den Rest plant der Zeitplan
``texterkennung_einplanen`` je Quelle nach den wartenden Dateien ein; der Suchindex folgt über das Abonnement. Falsche
Kodierung und Zeichensalat ändert die Neuerkennung nur mit ``TEXT_EXTRACTION_BEREINIGEN=true``.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from mandari_dokumente import textpruefung

from hub.ris import neuerkennung
from insight_core.models import OParlBody
from insight_core.services.text_extraction_job import runner_is_worker

#: Obergrenze ausstehender Neuerkennungen, wenn weder ``--offen`` noch ``TEXT_NEUERKENNUNG_OFFEN`` sie setzen
STANDARD_OFFEN = 200
_URSACHEN = {
    neuerkennung.OHNE_SCHALTER: "ohne TEXT_EXTRACTION_BEREINIGEN (die Erkennung lieferte denselben Text)",
    neuerkennung.SCHON_AUS_DEM_BILD: "Text schon aus dem Bild erkannt",
    neuerkennung.KEIN_PDF: "kein PDF",
}


class Command(BaseCommand):
    help = "Kaputte Texte im Bestand finden und ihre Neuerkennung gedrosselt anfordern (Standard: Probelauf)"

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--ausfuehren", action="store_true", help="Wirklich anfordern (nur mit TEXT_EXTRACTION_RUNNER=worker)"
        )
        parser.add_argument("--pruefen", type=int, default=0, help="Höchstens so viele Dateien prüfen")
        parser.add_argument("--offen", type=int, default=0, help="Höchstens so viele Neuerkennungen ausstehend")
        parser.add_argument("--body", default=None, help="Nur Dateien dieser Kommune (UUID)")
        parser.add_argument(
            "--grund", action="append", choices=list(textpruefung.GRUENDE), help="Nur diese Gründe (mehrfach)"
        )
        parser.add_argument("--von-vorn", action="store_true", help="Stand verwerfen und vom Anfang prüfen")

    def handle(self, *args: Any, **options: Any) -> None:
        ausfuehren = bool(options["ausfuehren"])
        if ausfuehren and not runner_is_worker():
            raise CommandError(
                "texte_pruefen fordert Neuerkennungen an, die nur die Aufträge der Anwendung ausführen; "
                "das braucht TEXT_EXTRACTION_RUNNER=worker (ohne --ausfuehren zählt der Befehl nur)."
            )
        body_id = None
        if options["body"]:
            body = OParlBody.objects.filter(pk=options["body"]).first()
            if body is None:
                raise CommandError(f"Kommune mit ID {options['body']} nicht gefunden.")
            body_id = body.pk
        grenze = int(options["offen"] or 0) or neuerkennung.offen_grenze() or STANDARD_OFFEN
        ergebnis = neuerkennung.pruefen(
            max_pruefen=int(options["pruefen"] or 0) or neuerkennung.pruefen_je_lauf(),
            grenze=grenze,
            body_id=body_id,
            gruende=options["grund"] or textpruefung.GRUENDE,
            ausfuehren=ausfuehren,
            von_vorn=bool(options["von_vorn"]),
        )
        self.stdout.write(f"Geprüft: {ergebnis.geprueft} Texte")
        for grund in textpruefung.GRUENDE:
            if ergebnis.befunde[grund]:
                self.stdout.write(
                    f"  {grund}: {ergebnis.befunde[grund]} Befunde, {ergebnis.angefordert[grund]} angefordert"
                )
        for ursache, anzahl in sorted(ergebnis.ohne_wirkung.items()):
            self.stdout.write(f"  ohne Anforderung, {_URSACHEN.get(ursache, ursache)}: {anzahl}")
        if ergebnis.schon_angefordert:
            self.stdout.write(f"  derselbe Inhalt schon einmal angefordert: {ergebnis.schon_angefordert}")
        if ergebnis.ueber_grenze:
            self.stdout.write(
                self.style.WARNING(
                    f"  über der Obergrenze ({ergebnis.offen} von {ergebnis.grenze} ausstehend): "
                    f"{ergebnis.ueber_grenze}, ein späterer Lauf prüft sie wieder"
                )
            )
        stand = (
            "Durchlauf beendet, der nächste Lauf beginnt von vorn"
            if ergebnis.durchlauf_beendet
            else (f"weiter ab {ergebnis.bis}")
        )
        if ausfuehren:
            gesamt = sum(ergebnis.angefordert.values())
            self.stdout.write(self.style.SUCCESS(f"Angefordert: {gesamt} Neuerkennungen ({stand})"))
        else:
            self.stdout.write(self.style.WARNING(f"Probelauf: nichts geändert, auch der Stand nicht ({stand})"))
