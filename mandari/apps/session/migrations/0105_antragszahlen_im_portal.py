# SPDX-License-Identifier: AGPL-3.0-or-later
"""Schalter: Kennzahlen zu Anträgen und Anfragen im Bürgerportal (Issue #1769), ab Werk aus."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("session", "0104_geschaeftsgang"),
    ]

    operations = [
        migrations.AddField(
            model_name="sessiontenant",
            name="processing_statistics_publish",
            field=models.BooleanField(
                db_default=False,
                default=False,
                help_text="Eingänge, offene Vorgänge und Bearbeitungsdauer in Insight, ohne nichtöffentliche Vorgänge",
                verbose_name="Zahlen zu Anträgen im Bürgerportal veröffentlichen",
            ),
        ),
    ]
