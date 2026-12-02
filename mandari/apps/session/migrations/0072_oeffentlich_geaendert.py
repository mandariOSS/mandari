# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zeitpunkt der letzten öffentlich gemeldeten Änderung (Issue #1229): ``modified`` der OParl-Schnittstelle von Session.

Rein additiv: je Objekttyp der Schnittstelle eine Spalte, die leer sein darf. Ein Rückfall auf das vorige Image liest
sie nicht. Gefüllt wird sie mit den Ereignissen von Session (``apps.session.hub_events``) und einmal mit
``manage.py session_modified_festschreiben``.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("session", "0071_protokolldienst"),
    ]

    operations = [
        migrations.AddField(
            model_name="sessionagendaitem",
            name="public_modified_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Öffentlich geändert am",
            ),
        ),
        migrations.AddField(
            model_name="sessionconsultation",
            name="public_modified_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Öffentlich geändert am",
            ),
        ),
        migrations.AddField(
            model_name="sessionfile",
            name="public_modified_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Öffentlich geändert am",
            ),
        ),
        migrations.AddField(
            model_name="sessionlegislativeterm",
            name="public_modified_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Öffentlich geändert am",
            ),
        ),
        migrations.AddField(
            model_name="sessionmeeting",
            name="public_modified_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Öffentlich geändert am",
            ),
        ),
        migrations.AddField(
            model_name="sessionorganization",
            name="public_modified_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Öffentlich geändert am",
            ),
        ),
        migrations.AddField(
            model_name="sessionorganizationmembership",
            name="public_modified_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Öffentlich geändert am",
            ),
        ),
        migrations.AddField(
            model_name="sessionpaper",
            name="public_modified_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Öffentlich geändert am",
            ),
        ),
        migrations.AddField(
            model_name="sessionperson",
            name="public_modified_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Öffentlich geändert am",
            ),
        ),
        migrations.AddField(
            model_name="sessiontenant",
            name="public_modified_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Öffentlich geändert am",
            ),
        ),
    ]
