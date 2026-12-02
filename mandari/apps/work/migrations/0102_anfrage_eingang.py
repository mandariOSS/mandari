# Eingang per Weiterleitung für „Anfrage beantworten“ (Issue #1488, Schritt 5)

import uuid

import django.db.models.deletion
from django.db import migrations, models

import apps.common.encryption


class Migration(migrations.Migration):
    dependencies = [
        ("tenants", "0034_ki_credits_monat"),
        ("work", "0101_anfragestatistik"),
    ]

    operations = [
        migrations.CreateModel(
            name="AnfrageEingang",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("kennung", models.CharField(max_length=32, unique=True, verbose_name="Kennung")),
                ("aktiv", models.BooleanField(default=True, verbose_name="Aktiv")),
                ("angelegt_am", models.DateTimeField(auto_now_add=True, verbose_name="Angelegt am")),
                (
                    "organization",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="anfrage_eingang",
                        to="tenants.organization",
                        verbose_name="Organisation",
                    ),
                ),
            ],
            options={"verbose_name": "Eingang für Anfragen", "verbose_name_plural": "Eingänge für Anfragen"},
        ),
        migrations.CreateModel(
            name="EingegangeneAnfrage",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("betreff_encrypted", apps.common.encryption.EncryptedTextField(verbose_name="Betreff")),
                ("text_encrypted", apps.common.encryption.EncryptedTextField(verbose_name="Text")),
                ("nachricht", models.CharField(max_length=64, verbose_name="Nachricht")),
                ("eingegangen_am", models.DateTimeField(auto_now_add=True, verbose_name="Eingegangen am")),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="eingegangene_anfragen",
                        to="tenants.organization",
                        verbose_name="Organisation",
                    ),
                ),
                (
                    "weitergeleitet_von",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="weitergeleitete_anfragen",
                        to="tenants.membership",
                        verbose_name="Weitergeleitet von",
                    ),
                ),
            ],
            options={
                "verbose_name": "Eingegangene Anfrage",
                "verbose_name_plural": "Eingegangene Anfragen",
                "ordering": ["-eingegangen_am"],
                "constraints": [
                    models.UniqueConstraint(fields=("organization", "nachricht"), name="work_eingeganganfrage_einmal")
                ],
            },
        ),
    ]
