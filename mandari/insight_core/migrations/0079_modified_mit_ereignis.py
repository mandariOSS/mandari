# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zeitpunkt der letzten Änderung mit Ereignis im RIS-Bestand (Issue #1229): ``modified`` der Schnittstelle, wenn die
Quelle keinen Zeitstempel nennt.

Rein additiv: je Tabelle eine Spalte ohne Vorgabe, die leer sein darf (in PostgreSQL ohne Umschreiben der Tabelle).
Ein älterer Ingestor schreibt sie nicht; dann gilt wie bisher ``updated_at``. Gefüllt wird sie vom Abgleich und einmal
mit ``manage.py modified_festschreiben``.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("insight_core", "0078_verweise_auf_den_bestand_ohne_kaskade"),
    ]

    operations = [
        migrations.AddField(
            model_name="oparlagendaitem",
            name="public_modified_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Mit Ereignis geändert am",
            ),
        ),
        migrations.AddField(
            model_name="oparlbody",
            name="public_modified_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Mit Ereignis geändert am",
            ),
        ),
        migrations.AddField(
            model_name="oparlconsultation",
            name="public_modified_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Mit Ereignis geändert am",
            ),
        ),
        migrations.AddField(
            model_name="oparlfile",
            name="public_modified_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Mit Ereignis geändert am",
            ),
        ),
        migrations.AddField(
            model_name="oparllegislativeterm",
            name="public_modified_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Mit Ereignis geändert am",
            ),
        ),
        migrations.AddField(
            model_name="oparllocation",
            name="public_modified_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Mit Ereignis geändert am",
            ),
        ),
        migrations.AddField(
            model_name="oparlmeeting",
            name="public_modified_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Mit Ereignis geändert am",
            ),
        ),
        migrations.AddField(
            model_name="oparlmembership",
            name="public_modified_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Mit Ereignis geändert am",
            ),
        ),
        migrations.AddField(
            model_name="oparlorganization",
            name="public_modified_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Mit Ereignis geändert am",
            ),
        ),
        migrations.AddField(
            model_name="oparlpaper",
            name="public_modified_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Mit Ereignis geändert am",
            ),
        ),
        migrations.AddField(
            model_name="oparlperson",
            name="public_modified_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Mit Ereignis geändert am",
            ),
        ),
    ]
