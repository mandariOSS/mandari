# SPDX-License-Identifier: AGPL-3.0-or-later
"""Entschädigungsposten (Issue #152): Mandant und Person sind nach der Übernahme (0087) Pflicht."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("session", "0087_entschaedigungsposten_mandant_person"),
    ]

    operations = [
        migrations.AlterField(
            model_name="sessionallowance",
            name="tenant",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="allowances",
                to="session.sessiontenant",
                verbose_name="Mandant",
            ),
        ),
        migrations.AlterField(
            model_name="sessionallowance",
            name="person",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="allowances",
                to="session.sessionperson",
                verbose_name="Person",
            ),
        ),
    ]
