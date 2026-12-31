# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Tabellen von „Gerät merken“ (``TrustedDevice``) und ``PasswordResetToken`` löschen (Issue #481).

Beide Modelle haben mit accounts/0006 den Code verlassen und wurden nie beschrieben; die Tabellen blieben für den
Rückfall. Die Modelle kommen hier nur im Modellstand zurück und werden dann regulär gelöscht. Images ab accounts/0006
laufen ohne die Tabellen weiter, ältere nicht (``DEPLOYMENT.md``, „Rollback“).
"""

import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

import apps.common.tokens


def _konto(related_name: str) -> models.ForeignKey:
    # Den Fremdschlüssel in der Datenbank hat accounts/0006 gelöst
    return models.ForeignKey(
        db_constraint=False,
        on_delete=django.db.models.deletion.CASCADE,
        related_name=related_name,
        to=settings.AUTH_USER_MODEL,
    )


def _kennung() -> models.UUIDField:
    return models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0019_nutzungsbedingungen"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.CreateModel(
                    name="TrustedDevice",
                    fields=[
                        ("id", _kennung()),
                        (
                            "device_token",
                            models.CharField(
                                default=apps.common.tokens.unusable_token_hash,
                                editable=False,
                                max_length=64,
                                unique=True,
                                verbose_name="Geräte-Token (SHA-256)",
                            ),
                        ),
                        ("device_name", models.CharField(blank=True, max_length=200)),
                        ("user_agent", models.CharField(blank=True, max_length=500)),
                        ("ip_address", models.GenericIPAddressField(blank=True, null=True)),
                        ("created_at", models.DateTimeField(auto_now_add=True)),
                        ("last_used_at", models.DateTimeField(auto_now=True)),
                        ("expires_at", models.DateTimeField()),
                        ("user", _konto("trusted_devices")),
                    ],
                ),
                migrations.CreateModel(
                    name="PasswordResetToken",
                    fields=[
                        ("id", _kennung()),
                        ("token", models.CharField(max_length=64, unique=True)),
                        ("created_at", models.DateTimeField(auto_now_add=True)),
                        ("expires_at", models.DateTimeField()),
                        ("used_at", models.DateTimeField(blank=True, null=True)),
                        ("user", _konto("password_reset_tokens")),
                    ],
                ),
            ],
            database_operations=[],
        ),
        migrations.DeleteModel(name="TrustedDevice"),
        migrations.DeleteModel(name="PasswordResetToken"),
    ]
