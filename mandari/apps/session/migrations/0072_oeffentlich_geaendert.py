# SPDX-License-Identifier: AGPL-3.0-or-later
"""
``modified`` der OParl-Schnittstelle von Session über Änderungen hinweg, die nicht öffentlich sind (Issue #1229).

Rein additiv: je Objekttyp der Schnittstelle zwei Spalten, die leer sein dürfen. Ein Rückfall auf das vorige Image liest
sie nicht. Leer gilt wie bisher ``updated_at``; gefüllt werden sie mit den Ereignissen von Session
(``apps.session.hub_events``).
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("session", "0071_protokolldienst"),
    ]

    operations = [
        migrations.AddField(
            model_name="sessionagendaitem",
            name="nonpublic_updated_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Zuletzt nichtöffentlich geändert am",
            ),
        ),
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
            name="nonpublic_updated_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Zuletzt nichtöffentlich geändert am",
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
            name="nonpublic_updated_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Zuletzt nichtöffentlich geändert am",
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
            name="nonpublic_updated_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Zuletzt nichtöffentlich geändert am",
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
            name="nonpublic_updated_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Zuletzt nichtöffentlich geändert am",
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
            name="nonpublic_updated_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Zuletzt nichtöffentlich geändert am",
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
            name="nonpublic_updated_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Zuletzt nichtöffentlich geändert am",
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
            name="nonpublic_updated_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Zuletzt nichtöffentlich geändert am",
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
            name="nonpublic_updated_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Zuletzt nichtöffentlich geändert am",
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
            name="nonpublic_updated_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="Zuletzt nichtöffentlich geändert am",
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
