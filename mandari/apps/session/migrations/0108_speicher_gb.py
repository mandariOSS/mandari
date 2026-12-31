# SPDX-License-Identifier: AGPL-3.0-or-later
"""Speicherkontingent je Mandant (Issue #2076): eine leere Spalte (leer = Vorgabe), additiv, ohne Betriebsschritt."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("session", "0107_ueberweisungen_mitloeschen"),
    ]

    operations = [
        migrations.AddField(
            model_name="sessiontenant",
            name="speicher_gb",
            field=models.PositiveIntegerField(
                blank=True,
                default=None,
                help_text="Obergrenze für die Dateien des Mandanten. Leer = Vorgabe der Installation, 0 = ohne Grenze.",
                null=True,
                verbose_name="Speicher in GB",
            ),
        ),
    ]
