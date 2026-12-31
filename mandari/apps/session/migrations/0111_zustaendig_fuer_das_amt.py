# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zuweisung mit Geltungsbereich Amt: „zuständig“ (Issue #775).

Neue Spalte mit Vorgabewert in der Datenbank; das vorige Image legt weiter Zuweisungen ohne sie an. Bestehende Zuweisungen
bleiben ohne Zuständigkeit: Niemand zeichnet nach dem Update ungefragt für ein Amt mit.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("session", "0110_rollenmatrix"),
    ]

    operations = [
        migrations.AddField(
            model_name="sessionroleassignment",
            name="responsible",
            field=models.BooleanField(db_default=False, default=False, verbose_name="Zuständig für das Amt"),
        ),
        migrations.AddConstraint(
            model_name="sessionroleassignment",
            constraint=models.CheckConstraint(
                condition=models.Q(("responsible", False), ("scope_type", "amt"), _connector="OR"),
                name="session_rz_zustaendig",
            ),
        ),
    ]
