# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Konten für Mandatstragende (Issue #1899): Verknüpfung von Person und Konto und die Einladung dazu.

Additiv: zwei leere Spalten an der Person und eine neue Tabelle. Ein älterer Stand legt Personen weiter an.
"""

import apps.common.feldverschluesselung
import apps.common.tokens
import django.core.validators
import django.db.models.deletion
import uuid
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("session", "0095_leerlauf_verwaltung"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="SessionMandateInvitation",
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
                        validators=[django.core.validators.EmailValidator()],
                        verbose_name="E-Mail",
                    ),
                ),
                (
                    "token",
                    models.CharField(
                        default=apps.common.tokens.unusable_token_hash,
                        editable=False,
                        max_length=64,
                        unique=True,
                        verbose_name="Token (SHA-256)",
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("sent_at", models.DateTimeField(verbose_name="Zuletzt gesendet am")),
                ("expires_at", models.DateTimeField(verbose_name="Gültig bis")),
                (
                    "accepted_at",
                    models.DateTimeField(
                        blank=True, null=True, verbose_name="Angenommen am"
                    ),
                ),
            ],
            options={
                "verbose_name": "Einladung zum Mandatskonto",
                "verbose_name_plural": "Einladungen zum Mandatskonto",
                "db_table": "session_mandate_invitations",
                "ordering": ["-created_at"],
            },
            bases=(
                apps.common.feldverschluesselung.Mandantenbezug,
                apps.common.tokens.HashedTokenMixin,
                models.Model,
            ),
        ),
        migrations.AddField(
            model_name="sessionperson",
            name="account",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="session_persons",
                to=settings.AUTH_USER_MODEL,
                verbose_name="Verknüpftes Konto",
            ),
        ),
        migrations.AddField(
            model_name="sessionperson",
            name="account_linked_at",
            field=models.DateTimeField(
                blank=True, null=True, verbose_name="Konto verknüpft am"
            ),
        ),
        migrations.AddConstraint(
            model_name="sessionperson",
            constraint=models.UniqueConstraint(
                condition=models.Q(("account__isnull", False)),
                fields=("tenant", "account"),
                name="session_person_konto_je_mandant",
            ),
        ),
        migrations.AddField(
            model_name="sessionmandateinvitation",
            name="accepted_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="accepted_mandate_invitations",
                to=settings.AUTH_USER_MODEL,
                verbose_name="Angenommen von",
            ),
        ),
        migrations.AddField(
            model_name="sessionmandateinvitation",
            name="invited_by",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="sent_mandate_invitations",
                to="session.sessionuser",
                verbose_name="Eingeladen von",
            ),
        ),
        migrations.AddField(
            model_name="sessionmandateinvitation",
            name="person",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="mandate_invitations",
                to="session.sessionperson",
                verbose_name="Person",
            ),
        ),
        migrations.AddField(
            model_name="sessionmandateinvitation",
            name="tenant",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="mandate_invitations",
                to="session.sessiontenant",
                verbose_name="Mandant",
            ),
        ),
        migrations.AddConstraint(
            model_name="sessionmandateinvitation",
            constraint=models.UniqueConstraint(
                condition=models.Q(("accepted_at__isnull", True)),
                fields=("person",),
                name="session_mandatseinladung_je_person",
            ),
        ),
    ]
