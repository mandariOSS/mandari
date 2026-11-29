# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Wasserzeichen „Entwurf“ je Dokument (Issue #1600).

Eine Spalte ``draft_mark`` am Dokument, mit Vorgabe in der Datenbank: Das Image davor kennt sie nicht, legt Dokumente
ohne sie an und läuft unverändert weiter.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("work", "0095_briefpapier_dokument"),
    ]

    operations = [
        migrations.AddField(
            model_name="motion",
            name="draft_mark",
            field=models.BooleanField(
                db_default=False,
                default=False,
                help_text="Zeigt quer über jeder Seite das Wasserzeichen „Entwurf“, im Editor und im PDF.",
                verbose_name="Als Entwurf gekennzeichnet",
            ),
        ),
    ]
