# SPDX-License-Identifier: AGPL-3.0-or-later
"""Rückmeldung zur Bearbeitung in der Verwaltung als Art einer Meldung (Issue #1769); ändert keine Spalte."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("work", "0132_gesamtexport"),
    ]

    operations = [
        migrations.AlterField(
            model_name="motionadministrationevent",
            name="kind",
            field=models.CharField(
                choices=[
                    ("submitted", "Eingereicht"),
                    ("status", "Antragsstatus"),
                    ("processing", "Bearbeitung in der Verwaltung"),
                    ("paper", "Vorlagennummer"),
                    ("scheduled", "Beratung terminiert"),
                    ("result", "Beratungsergebnis"),
                    ("decision", "Beschluss"),
                ],
                max_length=20,
                verbose_name="Art",
            ),
        ),
    ]
