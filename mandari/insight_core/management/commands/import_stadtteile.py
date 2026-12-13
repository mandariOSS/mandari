# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Management Command: Stadtteilflächen einer Kommune aus OpenStreetMap importieren (Issue #940, Ortsband über Flächen).

Lädt über die Overpass-API innerhalb der Kommunengrenze (``osm_relation_id``) die benannten Flächen der Stadtbezirke
und Stadtteile: Verwaltungsgrenzen der Ebenen 9 und 10 und Flächen mit ``place=suburb|quarter|borough``. Legt sie als
``Stadtteilflaeche`` ab (Upsert je OSM-Objekt) und entfernt Flächen, die OSM nicht mehr liefert. Eine Kommune ohne
Flächen in der Antwort bleibt unverändert (unvollständige Antwort statt „keine Stadtteile“).

Danach zählen die Flächen für das Feld ``orte`` der Abbildung 3 (``insight_core.services.stadtteile``): Bestehende
Dokumente bekommen sie mit dem nächsten Bau, alle auf einmal mit ``suchindex_umbau aufbauen`` (oder
``reindex_elasticsearch`` für die Kommune). Ab dem Import melden geänderte Orte ``ris.paper.located``.

Verwendung:
    python manage.py import_stadtteile --body muenster
    python manage.py import_stadtteile --body muenster --probelauf
    python manage.py import_stadtteile --all
"""

from __future__ import annotations

import time
from typing import Any

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction
from django.db.models import Q

from insight_core.models import OParlBody, Stadtteilflaeche
from insight_core.services import stadtteile
from insight_core.services.body_geo_resolver import OSM_AREA_OFFSET
from insight_core.services.overpass import run_overpass

#: Ebenen der Verwaltungsgrenzen für Stadtbezirke (9) und Stadtteile (10)
ADMIN_LEVELS = "9|10"
PLACES = "suburb|quarter|borough"


def overpass_abfrage(relation_id: int, timeout: int) -> str:
    """Overpass-Abfrage nach Stadtbezirken und Stadtteilen innerhalb der Kommune, mit Geometrie."""
    area_id = OSM_AREA_OFFSET + int(relation_id)
    return (
        f"[out:json][timeout:{timeout}];"
        f"area({area_id})->.kommune;"
        "("
        f'relation["boundary"="administrative"]["admin_level"~"^({ADMIN_LEVELS})$"]["name"](area.kommune);'
        f'relation["place"~"^({PLACES})$"]["name"](area.kommune);'
        f'way["place"~"^({PLACES})$"]["name"](area.kommune);'
        ");"
        # ``body``: Tags und Mitglieder der Relationen (``tags`` gäbe keine ``members`` aus), ``geom``: ihre Geometrie
        "out body geom;"
    )


class Command(BaseCommand):
    help = "Importiert Stadtbezirke und Stadtteile (Flächen) einer Kommune aus OpenStreetMap (Overpass)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--body", type=str, default=None, help="UUID oder Slug der Kommune")
        parser.add_argument("--all", action="store_true", help="Alle Kommunen mit osm_relation_id")
        parser.add_argument("--timeout", type=int, default=180, help="Overpass-Timeout in Sekunden (Standard: 180)")
        parser.add_argument("--probelauf", action="store_true", help="Nur zählen und anzeigen, nichts speichern")

    def handle(self, *args: Any, **options: Any) -> None:
        if not options["body"] and not options["all"]:
            raise CommandError("Bitte --body <uuid|slug> oder --all angeben.")
        if options["all"]:
            bodies = [b for b in OParlBody.objects.exclude(osm_relation_id__isnull=True) if not b.is_regional_level]
        else:
            bodies = [self._resolve_body(options["body"])]
        for nummer, body in enumerate(bodies):
            if nummer:
                time.sleep(5)  # Overpass-Rate-Limit zwischen Kommunen
            self._import_body(body, options["timeout"], options["probelauf"])
        stadtteile.cache_leeren()

    @staticmethod
    def _resolve_body(identifier: str) -> OParlBody:
        try:
            body: OParlBody = OParlBody.objects.get(Q(id=identifier) | Q(slug=identifier))
            return body
        except (OParlBody.DoesNotExist, ValueError, ValidationError):
            fallback: OParlBody | None = OParlBody.objects.filter(slug=identifier).first()
            if fallback is None:
                raise CommandError(f"Kommune mit ID/Slug '{identifier}' nicht gefunden.") from None
            return fallback

    def _import_body(self, body: OParlBody, timeout: int, probelauf: bool) -> None:
        name = body.get_display_name()
        if not body.osm_relation_id:
            self.stdout.write(self.style.WARNING(f"{name}: keine osm_relation_id gesetzt, übersprungen."))
            return
        self.stdout.write(f"{name} (OSM-Relation {body.osm_relation_id}): lade Stadtteile ...")
        elemente = run_overpass(
            overpass_abfrage(body.osm_relation_id, timeout),
            timeout,
            log=lambda meldung: self.stdout.write(self.style.WARNING(meldung)),
            nur_vollstaendig=True,  # eine Teilantwort entfernte sonst Flächen aus dem Bestand
        )
        if elemente is None:
            self.stdout.write(self.style.ERROR("  Overpass-Abfrage fehlgeschlagen."))
            return
        flaechen = stadtteile.flaechen_aus_overpass(elemente, kommune=name)
        if not flaechen:
            self.stdout.write(self.style.WARNING("  Keine Flächen in der Antwort, Bestand unverändert."))
            return
        for flaeche in sorted(flaechen, key=lambda f: (f["admin_level"] or 99, f["name"])):
            ebene = f"Ebene {flaeche['admin_level']}" if flaeche["admin_level"] else flaeche["art"] or "Fläche"
            self.stdout.write(f"  {flaeche['name']} ({ebene})")
        if probelauf:
            self.stdout.write(self.style.SUCCESS(f"  Probelauf: {len(flaechen)} Flächen, nichts gespeichert."))
            return
        neu, geaendert, entfernt = self._speichern(body, flaechen)
        self.stdout.write(self.style.SUCCESS(f"  {neu} Flächen neu, {geaendert} aktualisiert, {entfernt} entfernt."))

    @staticmethod
    @transaction.atomic
    def _speichern(body: OParlBody, flaechen: list[dict[str, Any]]) -> tuple[int, int, int]:
        bestand = {(f.osm_type, f.osm_id): f for f in Stadtteilflaeche.objects.filter(body=body)}
        neu = geaendert = 0
        gesehen: set[tuple[str, int]] = set()
        for felder in flaechen:
            schluessel = (felder["osm_type"], felder["osm_id"])
            if schluessel in gesehen:
                continue
            gesehen.add(schluessel)
            zeile = bestand.get(schluessel)
            if zeile is None:
                Stadtteilflaeche.objects.create(body=body, **felder)
                neu += 1
                continue
            werte = {k: v for k, v in felder.items() if getattr(zeile, k) != v}
            if werte:
                for feld, wert in werte.items():
                    setattr(zeile, feld, wert)
                zeile.save(update_fields=[*werte, "updated_at"])
                geaendert += 1
        veraltet = [f.pk for schluessel, f in bestand.items() if schluessel not in gesehen]
        entfernt = Stadtteilflaeche.objects.filter(pk__in=veraltet).delete()[0] if veraltet else 0
        return neu, geaendert, entfernt
