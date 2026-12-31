# SPDX-License-Identifier: AGPL-3.0-or-later
"""Speicherkontingent je Organisation (Issue #2076): eine leere Spalte (leer = Vorgabe), additiv, ohne Betriebsschritt."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("tenants", "0042_leerlauf_verwaltung"),
    ]

    operations = [
        migrations.AddField(
            model_name="organization",
            name="speicher_gb",
            field=models.PositiveIntegerField(
                blank=True,
                default=None,
                help_text="Obergrenze für die Dateien der Organisation. Leer = Vorgabe der Installation, 0 = ohne Grenze.",
                null=True,
                verbose_name="Speicher in GB",
            ),
        ),
    ]
