# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Lizenz laut Erklärung der Kommune mit Nachweis (Issue #104): ``license_declared``, ``license_declared_source``.

Rein additiv: zwei Spalten ohne Vorgabe, die leer sein dürfen (in PostgreSQL ohne Umschreiben der Tabelle). Der
Ingestor kennt sie nicht und legt Kommunen weiter ohne sie an; gepflegt werden sie im Admin.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("insight_core", "0082_ergebnis_aus_ergebnistext"),
    ]

    operations = [
        migrations.AddField(
            model_name="oparlbody",
            name="license_declared",
            field=models.CharField(
                blank=True,
                help_text="Nur, wenn die Kommune selbst eine Lizenz für ihre Ratsinformationen erklärt hat und ihre OParl-Schnittstelle keine nennt. Adresse aus der Lizenzliste von DCAT-AP.de (etwa http://dcat-ap.de/def/licenses/dl-zero-de/2.0) oder des Lizenztexts; eine geschlossene Erklärung (http://dcat-ap.de/def/licenses/other-closed) hält die Kommune aus dem Katalog.",
                max_length=500,
                null=True,
                verbose_name="Lizenz laut Erklärung der Kommune",
            ),
        ),
        migrations.AddField(
            model_name="oparlbody",
            name="license_declared_source",
            field=models.URLField(
                blank=True,
                help_text="Seite, auf der die Kommune die Lizenz erklärt, etwa ihr Datensatz bei Open.NRW oder GovData.",
                max_length=1000,
                null=True,
                verbose_name="Nachweis der Lizenzerklärung",
            ),
        ),
    ]
