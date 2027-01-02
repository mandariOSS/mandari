# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Geräte für Push-Mitteilungen (Issue #1987): eine neue Tabelle, Abonnement und Name mit dem Personenschlüssel verschlüsselt.

Rein additiv: Ein älteres Image kennt die Tabelle nicht und braucht sie nicht; die Löschregeln der Fremdschlüssel setzt
``work/0129``.
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

import apps.common.feldverschluesselung


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0018_rundmail"),
        ("work", "0127_benachrichtigung_zustellung_indizes"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="PushGeraet",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "abo",
                    apps.common.feldverschluesselung.VerschluesseltesJSONFeld(person="user", verbose_name="Abonnement"),
                ),
                (
                    "name",
                    apps.common.feldverschluesselung.VerschluesseltesTextfeld(
                        einzeilig=True, max_length=120, person="user", verbose_name="Gerät"
                    ),
                ),
                (
                    "inhalt_zeigen",
                    models.BooleanField(default=False, verbose_name="Titel und Text anzeigen"),
                ),
                (
                    "eingerichtet_am",
                    models.DateTimeField(auto_now_add=True, verbose_name="Eingerichtet am"),
                ),
                (
                    "zuletzt_am",
                    models.DateTimeField(blank=True, null=True, verbose_name="Letzte Mitteilung"),
                ),
                (
                    "sitzung",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="push_geraet",
                        to="accounts.usersession",
                        verbose_name="Anmeldung",
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="push_geraete",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="Person",
                    ),
                ),
            ],
            options={
                "verbose_name": "Gerät für Push-Mitteilungen",
                "verbose_name_plural": "Geräte für Push-Mitteilungen",
                "ordering": ["-eingerichtet_am"],
            },
        ),
    ]
