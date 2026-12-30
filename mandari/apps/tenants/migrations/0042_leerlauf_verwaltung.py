# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Leerlauf-Grenze für Mitglieder mit Verwaltungsrechten je Organisation (Issue #1885): eine Spalte mit Standard 7 Tage in der
Datenbank, additiv und ohne Betriebsschritt.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("tenants", "0041_rechte_website"),
    ]

    operations = [
        migrations.AddField(
            model_name="organization",
            name="admin_idle_minutes",
            field=models.PositiveIntegerField(
                choices=[
                    (30, "30 Minuten"),
                    (60, "1 Stunde"),
                    (120, "2 Stunden"),
                    (240, "4 Stunden"),
                    (480, "8 Stunden"),
                    (1440, "24 Stunden"),
                    (10080, "7 Tage"),
                ],
                db_default=10080,
                default=10080,
                help_text="So lange ohne Eingabe bleiben Mitglieder mit Verwaltungsrechten angemeldet (Issue #1885)",
                verbose_name="Verwaltung abmelden nach",
            ),
        ),
    ]
