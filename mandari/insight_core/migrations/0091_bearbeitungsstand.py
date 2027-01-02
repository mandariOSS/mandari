# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stand eines Antrags nach dem Bericht der Verwaltung (Issue #2024). Rückweg: Ein älteres Image lässt die Tabelle ungenutzt."""

import uuid

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("insight_core", "0090_snapshot_datei"),
    ]

    operations = [
        migrations.CreateModel(
            name="Bearbeitungsstand",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("paper_id", models.UUIDField(db_index=True, verbose_name="Antrag")),
                ("body_id", models.UUIDField(verbose_name="Kommune")),
                (
                    "bericht_id",
                    models.UUIDField(db_index=True, verbose_name="Bericht (Vorgang)"),
                ),
                ("datei_id", models.UUIDField(verbose_name="Bericht (Datei)")),
                ("berichtet_am", models.DateField(verbose_name="Datum des Berichts")),
                ("seite", models.PositiveSmallIntegerField(verbose_name="Seite")),
                (
                    "stand",
                    models.CharField(
                        choices=[
                            ("offen", "Nicht erledigt"),
                            ("erledigt", "Erledigt"),
                            (
                                "erledigt_verwaltung",
                                "Aus Sicht der Verwaltung erledigt",
                            ),
                        ],
                        max_length=20,
                        verbose_name="Stand",
                    ),
                ),
                (
                    "begruendung",
                    models.TextField(blank=True, default="", verbose_name="Begründung"),
                ),
                (
                    "zeitpunkt",
                    models.TextField(
                        blank=True,
                        default="",
                        verbose_name="Voraussichtlich abgearbeitet",
                    ),
                ),
                (
                    "vorlage",
                    models.CharField(
                        blank=True,
                        default="",
                        max_length=40,
                        verbose_name="Erledigt mit Vorlage",
                    ),
                ),
                (
                    "gremium",
                    models.CharField(blank=True, default="", max_length=80, verbose_name="Gremium"),
                ),
                (
                    "sitzung",
                    models.DateField(blank=True, null=True, verbose_name="Sitzung"),
                ),
                (
                    "ergebnis",
                    models.CharField(blank=True, default="", max_length=200, verbose_name="Ergebnis"),
                ),
                (
                    "angelegt",
                    models.DateTimeField(auto_now_add=True, verbose_name="Eingelesen"),
                ),
            ],
            options={
                "verbose_name": "Bearbeitungsstand",
                "verbose_name_plural": "Bearbeitungsstände",
                "db_table": "insight_bearbeitungsstand",
                "ordering": ["berichtet_am"],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("paper_id", "bericht_id"),
                        name="bearbeitungsstand_je_bericht",
                    )
                ],
            },
        ),
    ]
