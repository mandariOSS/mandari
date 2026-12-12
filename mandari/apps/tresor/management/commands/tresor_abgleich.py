# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Tresor und Hauptdatenbank abgleichen (Issue #1696): regelmäßig und nach jeder Wiederherstellung.

Eine Löschung soll bestehen bleiben, egal welche Seite aus einer älteren Sicherung kommt:

1. **Vorgemerkte Vernichtungen nachholen** (``--nur-vernichten`` beschränkt den Lauf darauf; regelmäßig ausführen):
   Schlüssel, deren Vernichtung das Sicherheitsprotokoll der Hauptdatenbank nennt, die es im Tresor aber noch gibt –
   weil die Vernichtung nach dem Commit scheiterte oder der Tresor aus einer älteren Sicherung kommt –, werden mit dem
   ursprünglichen Anlass vernichtet.
2. **Vergebene Schlüssel nachtragen:** Kommt der Tresor aus einer älteren Sicherung, stehen danach vergebene Schlüssel
   dort als Vorrat. Jeder Schlüssel, den ein Inhaber trägt, wird als vergeben markiert, damit er nicht ein zweites Mal
   hinausgeht. Fehlt ein Schlüssel, den ein Inhaber trägt, ohne dass er vernichtet ist, meldet der Befehl das (die
   Angaben dieser Person sind verloren; sie liegen nur noch in der Sicherung des Tresors).
3. **Hauptdatenbank älter** (zurückgespielt): Konten und gelöschte Personen, deren Schlüssel laut Tresor vernichtet ist,
   werden erneut gelöscht; bei einer abgelaufenen Löschfrist (Session-Person bleibt mit Namen) wird nur die Kennung
   geleert.

    python manage.py tresor_abgleich                          # nur zählen
    python manage.py tresor_abgleich --apply                  # abgleichen (nach einer Wiederherstellung)
    python manage.py tresor_abgleich --nur-vernichten --apply # nur Schritt 1 (regelmäßig, etwa stündlich)

Ausgegeben werden nur Anzahlen.
"""

from __future__ import annotations

from typing import Any

from django.apps import apps
from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.common.einmalig import EinmaligMixin
from apps.tresor import dienst
from apps.tresor.models import Personenschluessel, Vernichtung
from apps.tresor.router import tresor_datenbank

#: Anlässe, bei denen der Inhaber selbst gelöscht wurde (nicht nur seine Angaben)
INHABER_GELOESCHT = {
    Vernichtung.Anlass.KONTO_GELOESCHT,
    Vernichtung.Anlass.PERSON_GELOESCHT,
    Vernichtung.Anlass.BUERGERDATEN_GELOESCHT,
}


class Command(EinmaligMixin, BaseCommand):
    help = "Tresor und Hauptdatenbank abgleichen: Vernichtungen nachholen, Löschungen nach Wiederherstellungen halten"
    sperre = "tresor_abgleich"
    sperre_ttl = 900

    def liest_nur(self, options: dict[str, Any]) -> bool:
        # Nur der stündliche Teil (--nur-vernichten --apply) läuft als Zeitplan im Worker; Zählen und der volle
        # Abgleich nach einer Wiederherstellung laufen immer von Hand
        return not (options.get("apply") and options.get("nur_vernichten"))

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--apply", action="store_true", help="abgleichen statt nur zählen")
        parser.add_argument("--nur-vernichten", action="store_true", help="nur vorgemerkte Vernichtungen nachholen")

    def handle(self, *args: Any, **options: Any) -> None:
        anwenden = bool(options["apply"])
        db = tresor_datenbank()

        # 1. Vorgemerkte Vernichtungen nachholen
        vorgemerkt = dienst.vernichtungen_laut_hauptdatenbank()
        offen = list(Personenschluessel.objects.using(db).filter(pk__in=list(vorgemerkt)).values_list("pk", flat=True))
        if anwenden:
            for kennung in offen:
                dienst.vernichten(kennung, vorgemerkt[kennung] or Vernichtung.Anlass.ABGLEICH)
        if options["nur_vernichten"]:
            self.stdout.write(f"{'abgeglichen' if anwenden else 'Trockenlauf'}: {len(offen)} offene Vernichtungen")
            return

        vernichtet = dict(Vernichtung.objects.using(db).values_list("schluessel_id", "anlass"))
        for kennung in offen:
            vernichtet.setdefault(kennung, vorgemerkt[kennung] or Vernichtung.Anlass.ABGLEICH)

        # 2. Vergebene Schlüssel nachtragen, fehlende melden
        getragen: set[Any] = set()
        for label in dienst.INHABER_MODELLE:
            getragen.update(
                apps.get_model(label)
                ._base_manager.filter(personenschluessel__isnull=False)
                .values_list("personenschluessel", flat=True)
            )
        im_vorrat = Personenschluessel.objects.using(db).filter(pk__in=list(getragen), vergeben_am__isnull=True)
        nachgetragen = im_vorrat.count()
        if anwenden and nachgetragen:
            im_vorrat.update(vergeben_am=timezone.now())
        vorhanden = set(Personenschluessel.objects.using(db).filter(pk__in=list(getragen)).values_list("pk", flat=True))
        fehlend = len(getragen - vorhanden - set(vernichtet))

        # 3. Inhaber in der Hauptdatenbank mit vernichtetem Schlüssel
        geloescht = geleert = 0
        for label in dienst.INHABER_MODELLE:
            model = apps.get_model(label)
            for inhaber in model._base_manager.filter(personenschluessel__in=list(vernichtet)):
                if vernichtet[inhaber.personenschluessel] in INHABER_GELOESCHT:
                    geloescht += 1
                    if anwenden:
                        inhaber.delete()
                else:
                    geleert += 1
                    if anwenden:
                        model._base_manager.filter(pk=inhaber.pk).update(personenschluessel=None)

        modus = "abgeglichen" if anwenden else "Trockenlauf"
        self.stdout.write(
            f"{modus}: {len(offen)} offene Vernichtungen, {nachgetragen} vergebene Schlüssel im Vorrat, "
            f"{geloescht} Inhaber erneut gelöscht, {geleert} Schlüsselkennungen geleert, {fehlend} Schlüssel fehlen"
        )
        if fehlend:
            self.stderr.write(
                f"{fehlend} Inhaber tragen einen Schlüssel, den der Tresor weder kennt noch als vernichtet führt. "
                "Ist der richtige Tresor eingespielt?"
            )
