# SPDX-License-Identifier: AGPL-3.0-or-later
"""Eigene Domains der Kommunenportale (Epic #2040).

Rückweg: Ein älteres Image lässt die Tabelle ungenutzt; die Domains der Kommunen antworten dann mit 400.
"""

import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("insight_core", "0094_kommunenportal"),
    ]

    operations = [
        migrations.CreateModel(
            name="PortalDomain",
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
                (
                    "host",
                    models.CharField(
                        help_text="Nur der Name, z. B. ris.musterstadt.de. Umlaute sind erlaubt.",
                        max_length=253,
                        unique=True,
                        verbose_name="Domain",
                    ),
                ),
                (
                    "haupt",
                    models.BooleanField(
                        default=False,
                        help_text="Weitere Domains des Portals leiten auf diese weiter.",
                        verbose_name="Hauptadresse",
                    ),
                ),
                (
                    "bestaetigt_am",
                    models.DateTimeField(
                        blank=True,
                        editable=False,
                        null=True,
                        verbose_name="DNS bestätigt",
                    ),
                ),
                (
                    "erreichbar_am",
                    models.DateTimeField(
                        blank=True,
                        editable=False,
                        null=True,
                        verbose_name="Erreichbar seit",
                    ),
                ),
                (
                    "geprueft_am",
                    models.DateTimeField(
                        blank=True,
                        editable=False,
                        null=True,
                        verbose_name="Zuletzt geprüft",
                    ),
                ),
                (
                    "hinweis",
                    models.TextField(
                        blank=True,
                        default="",
                        editable=False,
                        verbose_name="Ergebnis der letzten Prüfung",
                    ),
                ),
                (
                    "angelegt",
                    models.DateTimeField(auto_now_add=True, verbose_name="Angelegt"),
                ),
                (
                    "portal",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="domains",
                        to="insight_core.kommunenportal",
                        verbose_name="Kommunenportal",
                    ),
                ),
            ],
            options={
                "verbose_name": "Eigene Domain",
                "verbose_name_plural": "Eigene Domains",
                "db_table": "insight_portaldomain",
                "ordering": ["-haupt", "angelegt"],
            },
        ),
    ]
