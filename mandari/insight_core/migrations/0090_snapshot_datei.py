# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fertige Snapshots der offenen Schnittstelle (Issue #2007). Rückweg: Ein älteres Image lässt die Tabelle ungenutzt."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("insight_core", "0089_teilindizes_teure_abfragen"),
    ]

    operations = [
        migrations.CreateModel(
            name="SnapshotDatei",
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
                ("body_id", models.UUIDField(verbose_name="Kommune")),
                ("form", models.CharField(max_length=20, verbose_name="Form")),
                (
                    "angefordert_at",
                    models.DateTimeField(blank=True, null=True, verbose_name="Angefordert am"),
                ),
                (
                    "erstellt_at",
                    models.DateTimeField(blank=True, null=True, verbose_name="Stand vom"),
                ),
                (
                    "cursor",
                    models.TextField(blank=True, default="", verbose_name="Cursor"),
                ),
                (
                    "folgenummer",
                    models.BigIntegerField(default=0, verbose_name="Folgenummer des Feeds"),
                ),
                (
                    "abschnitt",
                    models.TextField(blank=True, default="", verbose_name="Abschnitt"),
                ),
                (
                    "ruecknahmen",
                    models.CharField(blank=True, default="", max_length=64, verbose_name="Rücknahmen"),
                ),
                (
                    "objekte",
                    models.PositiveIntegerField(default=0, verbose_name="Objekte"),
                ),
                (
                    "groesse",
                    models.PositiveBigIntegerField(default=0, verbose_name="Größe gepackt (Byte)"),
                ),
                (
                    "datei",
                    models.CharField(blank=True, default="", max_length=120, verbose_name="Datei"),
                ),
            ],
            options={
                "verbose_name": "Snapshot-Datei",
                "verbose_name_plural": "Snapshot-Dateien",
                "db_table": "insight_snapshot_datei",
                "constraints": [models.UniqueConstraint(fields=("body_id", "form"), name="snapshot_datei_je_form")],
            },
        ),
    ]
