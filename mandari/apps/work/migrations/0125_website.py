# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Verbindung einer Organisation mit ihrer Website (Issue #1961).

Nur eine neue Tabelle; alle Inhaltsfelder verschlüsselt (Issue #1695), der Schnittstellenschlüssel als Binärfeld mit
dem Mandantenschlüssel. Der Code des Vorgängers kennt die Tabelle nicht und braucht sie nicht.
"""

import uuid

import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models

import apps.common.feldverschluesselung


class Migration(migrations.Migration):
    dependencies = [
        ("tenants", "0041_rechte_website"),
        ("work", "0124_supportticket_helpdesk"),
    ]

    operations = [
        migrations.CreateModel(
            name="Website",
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
                    "domain",
                    apps.common.feldverschluesselung.VerschluesseltesTextfeld(
                        einzeilig=True, max_length=253, verbose_name="Domain"
                    ),
                ),
                (
                    "api_url",
                    apps.common.feldverschluesselung.VerschluesseltesTextfeld(
                        einzeilig=True,
                        max_length=300,
                        verbose_name="Adresse der Schnittstelle",
                    ),
                ),
                (
                    "mcp_url",
                    apps.common.feldverschluesselung.VerschluesseltesTextfeld(
                        blank=True,
                        einzeilig=True,
                        max_length=300,
                        verbose_name="Adresse des MCP-Servers",
                    ),
                ),
                (
                    "name",
                    apps.common.feldverschluesselung.VerschluesseltesTextfeld(
                        blank=True,
                        einzeilig=True,
                        max_length=200,
                        verbose_name="Name der Website",
                    ),
                ),
                (
                    "angaben",
                    apps.common.feldverschluesselung.VerschluesseltesJSONFeld(
                        blank=True, default=dict, verbose_name="Angaben der Website"
                    ),
                ),
                (
                    "key_encrypted",
                    models.BinaryField(
                        blank=True,
                        null=True,
                        verbose_name="Schnittstellenschlüssel (verschlüsselt)",
                    ),
                ),
                (
                    "connected_at",
                    models.DateTimeField(default=django.utils.timezone.now, verbose_name="Verbunden am"),
                ),
                (
                    "checked_at",
                    models.DateTimeField(blank=True, null=True, verbose_name="Zuletzt erreicht"),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "connected_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to="tenants.membership",
                        verbose_name="Verbunden von",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="websites",
                        to="tenants.organization",
                        verbose_name="Organisation",
                    ),
                ),
            ],
            options={
                "verbose_name": "Website",
                "verbose_name_plural": "Websites",
                "ordering": ["created_at"],
            },
            bases=(
                apps.common.feldverschluesselung.EindeutigVerschluesselt,
                apps.common.feldverschluesselung.Mandantenbezug,
                models.Model,
            ),
        ),
    ]
