# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Suchindex der eigenen Inhalte verwalten (Issue #1698, ``docs/WORK.md``, Abschnitt „Suche“).

    python manage.py work_suchindex aufbauen [--organisation SLUG …] [--dateitext einreihen|sofort|aus] [--ohne-vektoren]
    python manage.py work_suchindex stand
    python manage.py work_suchindex leeren --organisation SLUG
    python manage.py work_suchindex aufraeumen

``aufbauen`` baut den Index je Organisation vollständig (ohne ``--organisation`` alle aktiven); Dateien bekommen
zuerst ihren Namen, ihr Text kommt über Aufträge in der Warteschlange ``ocr`` (``--dateitext sofort`` liest ihn
gleich hier, ``aus`` gar nicht). ``stand`` zeigt je Organisation Einträge, Grabsteine und den letzten Aufbau.
``aufraeumen`` löscht Grabsteine, die älter als zwei Tage sind. Ausgegeben werden nur Anzahlen, nie Inhalte.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db.models import Count, Q

from apps.tenants.models import Organization
from apps.work.suche import ablage
from apps.work.suche.models import SuchEintrag, SuchStand


class Command(BaseCommand):
    help = "Suchindex der eigenen Inhalte einer Organisation aufbauen, prüfen, leeren oder aufräumen (Issue #1698)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("aktion", choices=["aufbauen", "stand", "leeren", "aufraeumen"])
        parser.add_argument("--organisation", action="append", default=[], help="Kurzname (Slug), mehrfach möglich")
        parser.add_argument("--dateitext", choices=["einreihen", "sofort", "aus"], default="einreihen")
        parser.add_argument("--ohne-vektoren", action="store_true", help="keine Einbettung beim Aufbau")

    def handle(self, *args: Any, **options: Any) -> None:
        aktion = options["aktion"]
        slugs: list[str] = options["organisation"]
        if aktion == "aufraeumen":
            self.stdout.write(f"{ablage.grabsteine_aufraeumen()} Grabsteine gelöscht.")
            return
        organisationen = Organization.objects.filter(is_active=True).order_by("slug")
        if slugs:
            organisationen = organisationen.filter(slug__in=slugs)
            fehlend = set(slugs) - set(organisationen.values_list("slug", flat=True))
            if fehlend:
                raise CommandError(f"Unbekannte Organisation: {', '.join(sorted(fehlend))}")
        elif aktion == "leeren":
            raise CommandError("leeren braucht --organisation.")
        if aktion == "stand":
            self._stand(list(organisationen))
            return
        for organization in organisationen:
            if aktion == "leeren":
                self.stdout.write(f"{organization.slug}: {ablage.leeren(organization)} Einträge gelöscht.")
                continue
            zahlen = ablage.aufbauen(
                organization,
                vektoren=not options["ohne_vektoren"],
                dateitext=options["dateitext"],
                melden=lambda art, anzahl: self.stdout.write(f"  {art}: {anzahl}") if anzahl else None,
            )
            self.stdout.write(self.style.SUCCESS(f"{organization.slug}: {sum(zahlen.values())} Einträge aufgebaut."))

    def _stand(self, organisationen: list[Organization]) -> None:
        zahlen: dict[Any, dict[str, Any]] = {}
        for zeile in (
            SuchEintrag.objects.filter(organization__in=organisationen)
            .values("organization")
            .annotate(
                eintraege=Count("id", filter=~Q(such_encrypted=b"")),
                grabsteine=Count("id", filter=Q(such_encrypted=b"")),
            )
        ):
            zahlen[zeile["organization"]] = dict(zeile)
        staende = {s.organization_id: s for s in SuchStand.objects.filter(organization__in=organisationen)}
        for organization in organisationen:
            z = zahlen.get(organization.pk, {})
            s = staende.get(organization.pk)
            aufgebaut = s.aufgebaut.isoformat(timespec="minutes") if s and s.aufgebaut else "nie"
            self.stdout.write(
                f"{organization.slug}: {z.get('eintraege', 0)} Einträge, {z.get('grabsteine', 0)} Grabsteine, "
                f"aufgebaut {aufgebaut}, Generation {s.generation if s else 0}"
            )
