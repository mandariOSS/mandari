# SPDX-License-Identifier: AGPL-3.0-or-later
"""E-Mail bei Neuem zu einem Vorgang (Issue #2025). Rückweg: Ein älteres Image lässt die Tabelle ungenutzt."""

import apps.common.feldverschluesselung
import django.core.validators
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("insight_core", "0091_bearbeitungsstand"),
    ]

    operations = [
        migrations.CreateModel(
            name="VorgangAbo",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "email",
                    apps.common.feldverschluesselung.VerschluesseltesTextfeld(
                        einzeilig=True,
                        max_length=254,
                        person="self",
                        validators=[django.core.validators.EmailValidator()],
                    ),
                ),
                (
                    "email_index",
                    models.CharField(blank=True, editable=False, max_length=64, null=True),
                ),
                ("token", models.UUIDField(default=uuid.uuid4, unique=True)),
                ("confirmed", models.BooleanField(default=False)),
                ("confirmed_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "personenschluessel",
                    apps.common.feldverschluesselung.PersonenschluesselFeld(
                        blank=True,
                        editable=False,
                        null=True,
                        unique=True,
                        verbose_name="Personenschlüssel (Kennung)",
                    ),
                ),
                ("paper_id", models.UUIDField(db_index=True, verbose_name="Vorgang")),
                (
                    "gemeldet",
                    models.JSONField(blank=True, default=list, verbose_name="Schon gemeldet"),
                ),
                ("zuletzt_am", models.DateField(blank=True, null=True, verbose_name="Letzte Mail am")),
            ],
            options={
                "verbose_name": "Vorgangs-Abo",
                "verbose_name_plural": "Vorgangs-Abos",
                "db_table": "insight_vorgang_abo",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("paper_id", "email_index"),
                        name="uniq_vorgang_abo_index",
                    )
                ],
            },
        ),
    ]
