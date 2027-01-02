# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Herkunft eines TOP-Vorschlags (Issue #1826): leer von einem Mitglied, ``ris`` aus dem Ratsinformationssystem.

Neue Spalte mit Standardwert in der Datenbank, damit der bisherige Stand während des Umschaltens weiter TOPs anlegt.
Bestehende Zeilen bleiben, wie sie sind.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("work", "0129_push_geraet_mitloeschen"),
    ]

    operations = [
        migrations.AddField(
            model_name="factionagendaitem",
            name="proposal_source",
            field=models.CharField(
                blank=True,
                choices=[("", "Mitglied"), ("ris", "Ratsinformationssystem")],
                db_default="",
                default="",
                max_length=10,
                verbose_name="Herkunft des Vorschlags",
            ),
        ),
    ]
