# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Beschlusskontrolle in Work auf beiden Wegen vergleichen, vor dem Umschalten auf ``RIS_DECISION_TRACKING=bestand``
(Issue #538, DEPLOYMENT.md „Beschluss-Tracking aus dem RIS-Bestand“).

Je Organisation mit einer Kommune, die mit einer aktiven Verwaltung in mandari Session verknüpft ist, liest der Befehl
die Beschlüsse wie der bisherige Weg (``session``) und wie der Weg über den RIS-Bestand mit den Angaben der Verwaltung
(``bestand``), unabhängig vom eingestellten Schalter, und meldet:

- ``fehlen``: Beschlüsse der Verwaltung, die im Bestand (noch) nicht stehen, etwa weil die OParl-Schnittstelle des
  Mandanten nicht freigeschaltet ist oder der Spiegel sie noch nicht übernommen hat. Sie wären nach dem Umschalten in
  Work nicht zu sehen.
- ``zusätzlich``: Punkte im Bestand aus einem verknüpften Mandanten, die der bisherige Weg nicht zeigt, etwa weil der
  Spiegel eine Vertagung, Absetzung oder Löschung noch nicht übernommen hat. Sie stünden nach dem Umschalten ohne die
  Angaben der Verwaltung in der Liste.
- ``abweichend``: Beschlüsse, deren Angaben (Ergebnis, Beschlussnummer, Stand, Frist, Vermerk, Zeitpunkt,
  Zuständigkeit) sich auf den beiden Wegen unterscheiden.
- die Zahlen im Kopf der Liste auf beiden Wegen; im Bestand zählen auch Beschlüsse anderer Quellen der Kommunen mit.

Der Befehl liest nur und gibt keine Inhalte aus, nur Zahlen und mit ``--kennungen`` die Kennungen der betroffenen
Session-Tagesordnungspunkte. Er endet mit Fehler, wenn etwas fehlt oder abweicht. Er entfällt mit dem bisherigen Weg.

    python manage.py beschlusskontrolle_vergleich [--organisation <slug>] [--kennungen]
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils import timezone

from apps.tenants.models import Organization
from apps.work.ris import beschluesse, selectors
from hub.ris import selectors as ris

#: Zahlen im Kopf der Liste, in dieser Reihenfolge ausgegeben.
ZAHLEN = ("open", "in_progress", "done", "deferred", "overdue", "total")


def _angaben(item: Any) -> tuple[Any, ...]:
    """Was die Seiten je Beschluss zeigen; Umsetzung (Stand, Frist) nur bei angenommenen."""
    angenommen = item.ergebnis == "approved"  # geltendes Ergebnis, im Bestand auch abgeleitet (Issue #538)
    return (
        item.ergebnis,
        item.resolution_number or "",
        item.implementation_status if angenommen else None,
        item.implementation_deadline if angenommen else None,
        item.vermerk or "",
        item.stand,
        item.zustaendig or "",
    )


class Command(BaseCommand):
    help = "Vergleicht die Beschlusskontrolle in Work auf dem bisherigen Weg und aus dem RIS-Bestand (liest nur)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--organisation", default="", help="Nur diese Organisation (Kurzname in der Adresse).")
        parser.add_argument(
            "--kennungen", action="store_true", help="Kennungen der fehlenden und abweichenden Session-TOPs ausgeben."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        organisationen = Organization.objects.order_by("slug")
        if options["organisation"]:
            organisationen = organisationen.filter(slug=options["organisation"])
        heute = timezone.localdate()
        probleme = verglichen = 0
        for organisation in organisationen:
            bodies = selectors.bodies_for_organization(organisation)
            tenants = selectors.session_tenants(bodies)
            if not tenants.exists():
                continue
            verglichen += 1
            bisher_qs = selectors.decided_items(tenants)
            bisher = list(bisher_qs)
            beschluesse.anzeige_session(bisher)

            alle = ris.decided_agenda_items(bodies)
            extra = beschluesse.anreicherung(organisation, alle)
            jetzt = list(alle)
            angaben = beschluesse.angaben_der_verwaltung(
                organisation, jetzt, extra.bodies if extra is not None else frozenset()
            )
            beschluesse.anzeige_bestand(jetzt, angaben)
            je_session = {ris.session_agenda_item_id(punkt): punkt for punkt in jetzt}
            verknuepft = (
                {kennung for kennung, _ in ris.session_agenda_item_ids(alle, extra.bodies).values()} if extra else set()
            )

            fehlen = [item.pk for item in bisher if item.pk not in je_session]
            bisher_kennungen = {item.pk for item in bisher}
            zusaetzlich = sorted(kennung for kennung in verknuepft if kennung not in bisher_kennungen)
            abweichend = [
                item.pk for item in bisher if item.pk in je_session and _angaben(item) != _angaben(je_session[item.pk])
            ]
            zahlen_bisher = selectors.tracking_stats(bisher_qs, heute)
            zahlen_jetzt = ris.implementation_stats(alle, heute, intern=extra.intern if extra is not None else None)
            self.stdout.write(
                f"{organisation.slug}: bisher {len(bisher)}, Bestand {len(jetzt)} "
                f"(mit Angaben der Verwaltung {len(angaben)}), fehlen {len(fehlen)}, zusätzlich {len(zusaetzlich)}, "
                f"abweichend {len(abweichend)}, "
                f"Zahlen bisher {_zahlen(zahlen_bisher)}, Bestand {_zahlen(zahlen_jetzt)}"
            )
            if options["kennungen"]:
                for art, kennungen in (("fehlt", fehlen), ("zusätzlich", zusaetzlich), ("weicht ab", abweichend)):
                    for kennung in kennungen:
                        self.stdout.write(f"  {art}: {kennung}")
            probleme += len(fehlen) + len(zusaetzlich) + len(abweichend)
        if not verglichen:
            self.stdout.write("Keine Organisation mit verknüpfter Verwaltung in mandari Session.")
        if probleme:
            raise CommandError(
                f"{probleme} Beschlüsse fehlen im Bestand, stehen nur dort oder weichen ab (siehe oben)."
            )


def _zahlen(zahlen: dict[str, int]) -> str:
    """Zahlen im Kopf der Liste: offen, in Umsetzung, erledigt, zurückgestellt, überfällig, alle."""
    return "/".join(str(zahlen.get(schluessel, 0)) for schluessel in ZAHLEN)
