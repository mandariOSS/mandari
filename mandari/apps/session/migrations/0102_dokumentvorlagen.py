# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Word-Hausvorlagen für Einladung, Niederschrift und Beschlussauszug (Issue #1902): eine neue Tabelle.

Das vorige Image kennt sie nicht und läuft unverändert weiter.
"""

import apps.common.dateiverschluesselung
import apps.common.feldverschluesselung
import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("session", "0101_mandatsrechte"),
    ]

    operations = [
        migrations.CreateModel(
            name="SessionDocumentTemplate",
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
                    "kind",
                    models.CharField(
                        choices=[
                            ("invitation", "Einladung"),
                            ("protocol", "Niederschrift"),
                            ("resolution_extract", "Beschlussauszug"),
                        ],
                        max_length=30,
                        verbose_name="Dokument",
                    ),
                ),
                (
                    "name",
                    apps.common.feldverschluesselung.VerschluesseltesTextfeld(
                        einzeilig=True, max_length=255, verbose_name="Dateiname"
                    ),
                ),
                (
                    "file",
                    apps.common.dateiverschluesselung.VerschluesseltesDateifeld(
                        upload_to=apps.common.dateiverschluesselung.Zufallsname(
                            "session/files/hausvorlagen/%Y/%m/"
                        ),
                        verbose_name="Datei",
                    ),
                ),
                (
                    "file_schluessel",
                    models.BinaryField(
                        blank=True, null=True, verbose_name="Datenschlüssel (Datei)"
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "body",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="document_templates",
                        to="session.sessionbody",
                        verbose_name="Körperschaft",
                    ),
                ),
                (
                    "tenant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="document_templates",
                        to="session.sessiontenant",
                        verbose_name="Mandant",
                    ),
                ),
                (
                    "uploaded_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to="session.sessionuser",
                        verbose_name="Hochgeladen von",
                    ),
                ),
            ],
            options={
                "verbose_name": "Word-Hausvorlage",
                "verbose_name_plural": "Word-Hausvorlagen",
                "db_table": "session_document_templates",
                "ordering": ["kind", "created_at"],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("body", "kind"), name="uniq_session_document_template"
                    )
                ],
            },
            bases=(apps.common.feldverschluesselung.Mandantenbezug, models.Model),
        ),
    ]
