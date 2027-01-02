# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Systemeinstellungen: Altspalte ``email_backend`` löschen (Issue #481).

Das Feld hat mit common/0008 den Modellstand verlassen und wirkt seitdem nicht mehr. Der Modellstand ist nach dieser
Migration derselbe wie davor: Images ab common/0008 laufen ohne die Spalte weiter, ältere nicht (``DEPLOYMENT.md``,
„Rollback“).
"""

from django.db import migrations, models

from apps.common.migration_rueckbau import RemoveFieldFallsVorhanden


class Migration(migrations.Migration):
    dependencies = [
        ("common", "0019_konto_personenschluessel"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddField(
                    model_name="sitesettings",
                    name="email_backend",
                    field=models.CharField(
                        blank=True,
                        db_default="",
                        default="",
                        help_text="Leer lassen für Standardwert aus Umgebungsvariablen",
                        max_length=200,
                        verbose_name="E-Mail Backend",
                    ),
                ),
            ],
            database_operations=[],
        ),
        RemoveFieldFallsVorhanden(model_name="sitesettings", name="email_backend"),
    ]
