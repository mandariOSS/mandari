# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Inventar der Inhaltsfelder einer Organisation: verschlüsselt, bewusst Klartext, noch offen (Issue #1695).

    python manage.py krypto_inventar             # Zähler je Bereich
    python manage.py krypto_inventar --markdown  # Tabelle je Modell wie in docs/KRYPTOKONZEPT.md, Abschnitt 1.1

Liest nur das Programm, nicht die Datenbank. Maßgeblich sind ``apps/common/crypto_registry.py``,
``apps/common/crypto_inventar.py`` und ``apps/common/klartext_offen.json``.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand

from apps.common.crypto_inventar import BEREICHE, Modellstand, bereich, uebersicht


def _liste(namen: list[str]) -> str:
    return ", ".join(f"`{name}`" for name in namen) or "–"


class Command(BaseCommand):
    help = "Inventar der Inhaltsfelder einer Organisation: verschlüsselt, bewusst Klartext, noch offen"

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--markdown", action="store_true", help="Tabelle je Modell als Markdown ausgeben")

    def handle(self, *args: Any, **options: Any) -> None:
        stand = uebersicht()
        reihenfolge = [*BEREICHE.values(), "Gemeinsam"]
        if options["markdown"]:
            self._markdown(stand, reihenfolge)
            return
        self.stdout.write(f"{'Bereich':<14}{'verschlüsselt':>15}{'begründet':>11}{'offen':>7}")
        summe = [0, 0, 0]
        for name in reihenfolge:
            teile = [s for model, s in stand.items() if bereich(model) == name]
            werte = [sum(len(getattr(s, art)) for s in teile) for art in ("verschluesselt", "begruendet", "offen")]
            summe = [a + b for a, b in zip(summe, werte, strict=True)]
            self.stdout.write(f"{name:<14}{werte[0]:>15}{werte[1]:>11}{werte[2]:>7}")
        self.stdout.write(f"{'Summe':<14}{summe[0]:>15}{summe[1]:>11}{summe[2]:>7}")

    def _markdown(self, stand: dict[str, Modellstand], reihenfolge: list[str]) -> None:
        for name in reihenfolge:
            zeilen = [(model, s) for model, s in stand.items() if bereich(model) == name]
            if not zeilen:
                continue
            self.stdout.write(f"\n**{name}**\n")
            self.stdout.write("| Modell | verschlüsselt | Klartext mit Grund | noch offen |")
            self.stdout.write("|---|---|---|---|")
            for model, s in zeilen:
                begruendet = ", ".join(f"`{feld}` ({grund})" for feld, grund in s.begruendet) or "–"
                kurz = model.split(".", 1)[1]
                self.stdout.write(f"| `{kurz}` | {_liste(s.verschluesselt)} | {begruendet} | {_liste(s.offen)} |")
