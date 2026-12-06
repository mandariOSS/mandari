# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Standardtexte je Kommune (Issue #1824): Tabelle ``suche_standardtext`` mit den gelernten Formularzeilen. Sie bleibt
leer, bis ``manage.py standardtexte lernen`` für eine Kommune läuft; rückwärts entfällt sie.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("insight_search", "0001_abschnitte")]

    operations = [
        migrations.CreateModel(
            name="Standardtext",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("body_id", models.UUIDField(verbose_name="Kommune")),
                ("zeile", models.CharField(max_length=300, verbose_name="Zeile (Vergleichsform)")),
                ("dokumente", models.PositiveIntegerField(default=0, verbose_name="Zahl der Dokumente")),
                ("anteil", models.FloatField(default=0, verbose_name="Anteil der Dokumente")),
                ("gelernt", models.DateTimeField(auto_now_add=True, verbose_name="Gelernt")),
            ],
            options={
                "verbose_name": "Standardtext einer Kommune",
                "verbose_name_plural": "Standardtexte der Kommunen",
                "db_table": "suche_standardtext",
                "constraints": [
                    models.UniqueConstraint(fields=("body_id", "zeile"), name="suche_standardtext_eindeutig")
                ],
            },
        ),
    ]
