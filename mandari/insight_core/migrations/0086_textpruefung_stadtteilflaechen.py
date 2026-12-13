# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Suche Stufe 2 (Issue #940): Protokoll und Stand der Neuerkennung kaputter Texte (``TextNeuerkennung``,
``Textpruefstand``) und Flächen der Stadtteile aus OpenStreetMap (``Stadtteilflaeche``).

Rein additiv: drei neue Tabellen, keine Änderung an bestehenden. Ein älteres Image liest sie nicht.
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("insight_core", "0085_verortung_wartende_vorgaenge"),
    ]

    operations = [
        migrations.CreateModel(
            name="Textpruefstand",
            fields=[
                (
                    "name",
                    models.CharField(
                        max_length=64,
                        primary_key=True,
                        serialize=False,
                        verbose_name="Bereich",
                    ),
                ),
                (
                    "bis",
                    models.UUIDField(blank=True, null=True, verbose_name="Geprüft bis (Kennung)"),
                ),
                (
                    "durchlaeufe",
                    models.PositiveIntegerField(default=0, verbose_name="Abgeschlossene Durchläufe"),
                ),
                (
                    "aktualisiert_am",
                    models.DateTimeField(auto_now=True, verbose_name="Aktualisiert am"),
                ),
            ],
            options={
                "verbose_name": "Stand der Textprüfung",
                "verbose_name_plural": "Stände der Textprüfung",
                "db_table": "insight_textpruefstand",
            },
        ),
        migrations.CreateModel(
            name="Stadtteilflaeche",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "osm_type",
                    models.CharField(default="relation", max_length=8, verbose_name="OSM-Typ"),
                ),
                ("osm_id", models.BigIntegerField(verbose_name="OSM-ID")),
                ("name", models.CharField(max_length=255, verbose_name="Name")),
                (
                    "admin_level",
                    models.PositiveSmallIntegerField(blank=True, null=True, verbose_name="Verwaltungsebene"),
                ),
                (
                    "art",
                    models.CharField(
                        blank=True,
                        default="",
                        max_length=32,
                        verbose_name="Art (OSM place)",
                    ),
                ),
                ("geometry", models.JSONField(verbose_name="Fläche (GeoJSON, WGS84)")),
                ("min_lat", models.FloatField()),
                ("max_lat", models.FloatField()),
                ("min_lon", models.FloatField()),
                ("max_lon", models.FloatField()),
                ("center_lat", models.FloatField()),
                ("center_lon", models.FloatField()),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "body",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="stadtteilflaechen",
                        to="insight_core.oparlbody",
                        verbose_name="Kommune",
                    ),
                ),
            ],
            options={
                "verbose_name": "Stadtteilfläche",
                "verbose_name_plural": "Stadtteilflächen",
                "db_table": "insight_stadtteilflaechen",
                "ordering": ["body", "name"],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("body", "osm_type", "osm_id"),
                        name="uniq_stadtteilflaeche_osm",
                    )
                ],
            },
        ),
        migrations.CreateModel(
            name="TextNeuerkennung",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                (
                    "sha256",
                    models.CharField(
                        blank=True,
                        default="",
                        max_length=64,
                        verbose_name="SHA-256 des Inhalts",
                    ),
                ),
                (
                    "grund",
                    models.CharField(
                        choices=[
                            ("zeichensalat", "Zeichensalat"),
                            ("kodierung", "Falsche Kodierung"),
                            ("fast_leer", "Fast leer"),
                        ],
                        max_length=16,
                        verbose_name="Grund",
                    ),
                ),
                (
                    "wert",
                    models.FloatField(blank=True, null=True, verbose_name="Kennzahl"),
                ),
                (
                    "angefordert_am",
                    models.DateTimeField(auto_now_add=True, verbose_name="Angefordert am"),
                ),
                (
                    "file",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="neuerkennungen",
                        to="insight_core.oparlfile",
                        verbose_name="Datei",
                    ),
                ),
            ],
            options={
                "verbose_name": "Neuerkennung eines Texts",
                "verbose_name_plural": "Neuerkennungen von Texten",
                "db_table": "insight_text_neuerkennung",
                "constraints": [
                    models.UniqueConstraint(fields=("file", "sha256"), name="uniq_text_neuerkennung_inhalt")
                ],
            },
        ),
    ]
