# SPDX-License-Identifier: AGPL-3.0-or-later
"""Vorberechnete Einträge der Sitemap-Dateien (Issue #1934). Rückweg: Ein älteres Image lässt die Tabelle ungenutzt."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("insight_core", "0087_oparl_files_autovacuum"),
    ]

    operations = [
        migrations.CreateModel(
            name="SitemapDatei",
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
                ("art", models.CharField(max_length=20, verbose_name="Art")),
                ("seite", models.PositiveIntegerField(verbose_name="Seite")),
                ("eintraege", models.BinaryField(verbose_name="Einträge")),
                ("berechnet_am", models.DateTimeField(verbose_name="Berechnet am")),
            ],
            options={
                "verbose_name": "Sitemap-Datei",
                "verbose_name_plural": "Sitemap-Dateien",
                "db_table": "insight_sitemap_datei",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("body_id", "art", "seite"),
                        name="sitemap_datei_je_seite",
                    )
                ],
            },
        ),
    ]
