# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gesamtexport der Organisation (Issue #1795): neue Tabelle, dazu die Aktionen im Prüfprotokoll (nur Auswahlwerte)."""

import apps.common.dateiverschluesselung
import apps.common.feldverschluesselung
import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("tenants", "0042_leerlauf_verwaltung"),
        ("work", "0131_durchlauf_der_vorlage"),
    ]

    operations = [
        migrations.AlterField(
            model_name="factionauditlog",
            name="action",
            field=models.CharField(
                choices=[
                    ("create", "Erstellt"),
                    ("update", "Geändert"),
                    ("delete", "Gelöscht"),
                    ("status", "Statuswechsel"),
                    ("invitation_sent", "Einladung versandt"),
                    ("invitation_updated", "Aktualisierte Einladung versandt"),
                    ("reminder_sent", "Erinnerung versandt"),
                    ("protocol_submitted", "Protokoll zur Genehmigung"),
                    ("protocol_approved", "Protokoll genehmigt"),
                    ("participation", "Teilnahme geändert"),
                    ("proposal", "TOP vorgeschlagen"),
                    ("proposal_accepted", "TOP-Vorschlag angenommen"),
                    ("proposal_rejected", "TOP-Vorschlag abgelehnt"),
                    ("decision", "Abstimmung erfasst"),
                    ("generated", "Automatisch erzeugt"),
                    ("auto_cancelled", "Automatisch entfallen"),
                    ("invitation_released", "Einladungsversand freigegeben"),
                    ("release_notice_sent", "Freigabe-Hinweis versandt"),
                    ("addendum", "Nachtrag erfasst"),
                    ("attendance_confirmed", "Teilnahmen bestätigt"),
                    ("certificate_issued", "Teilnahmenachweis ausgestellt"),
                    ("attendance_exported", "Teilnahmen-Sammel-Export erstellt"),
                    ("api_settings_changed", "Öffentliche API konfiguriert"),
                    ("internal_document_stored", "Nichtöffentliche Unterlage abgelegt"),
                    (
                        "internal_document_access",
                        "Nichtöffentliche Unterlage aufgerufen",
                    ),
                    (
                        "agenda_reminder_sent",
                        "Erinnerung zum Eintragen von TOPs versandt",
                    ),
                    ("protocol_sent", "Protokoll versandt"),
                    ("schedule_changed", "Sitzungsreihe geändert"),
                    ("guest_download", "Dokument von Gast heruntergeladen"),
                    (
                        "external_download",
                        "Dokument von anderer Organisation heruntergeladen",
                    ),
                    ("full_export", "Gesamtexport angestoßen"),
                    ("full_export_download", "Gesamtexport heruntergeladen"),
                    ("full_export_delete", "Gesamtexport gelöscht"),
                ],
                max_length=50,
                verbose_name="Aktion",
            ),
        ),
        migrations.CreateModel(
            name="Gesamtexport",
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
                    "status",
                    models.CharField(
                        choices=[
                            ("pending", "Wartet"),
                            ("processing", "Wird erstellt"),
                            ("completed", "Fertig"),
                            ("failed", "Fehlgeschlagen"),
                            ("expired", "Abgelaufen und gelöscht"),
                            ("deleted", "Gelöscht"),
                        ],
                        default="pending",
                        max_length=20,
                        verbose_name="Status",
                    ),
                ),
                (
                    "source",
                    models.CharField(
                        choices=[
                            ("person", "In mandari angestoßen"),
                            ("customer_account", "Über das Kundenkonto angestoßen"),
                        ],
                        default="person",
                        max_length=20,
                        verbose_name="Anlass",
                    ),
                ),
                (
                    "requested_by_name",
                    apps.common.feldverschluesselung.VerschluesseltesTextfeld(
                        blank=True,
                        einzeilig=True,
                        max_length=200,
                        verbose_name="Angestoßen von (Name)",
                    ),
                ),
                (
                    "includes_audit_log",
                    models.BooleanField(default=True, verbose_name="Mit Prüfprotokoll"),
                ),
                (
                    "progress",
                    models.PositiveSmallIntegerField(default=0, verbose_name="Fortschritt (Prozent)"),
                ),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True, verbose_name="Angestoßen am"),
                ),
                (
                    "started_at",
                    models.DateTimeField(blank=True, null=True, verbose_name="Begonnen am"),
                ),
                (
                    "completed_at",
                    models.DateTimeField(blank=True, null=True, verbose_name="Fertig am"),
                ),
                (
                    "expires_at",
                    models.DateTimeField(blank=True, null=True, verbose_name="Wird gelöscht am"),
                ),
                (
                    "downloaded_at",
                    models.DateTimeField(blank=True, null=True, verbose_name="Zuletzt heruntergeladen am"),
                ),
                (
                    "downloads",
                    models.PositiveIntegerField(default=0, verbose_name="Anzahl der Downloads"),
                ),
                (
                    "file",
                    apps.common.dateiverschluesselung.VerschluesseltesDateifeld(
                        blank=True,
                        upload_to=apps.common.dateiverschluesselung.Zufallsname("exports/gesamt/%Y/%m/"),
                        verbose_name="Paket",
                    ),
                ),
                (
                    "file_schluessel",
                    models.BinaryField(blank=True, null=True, verbose_name="Datenschlüssel (Paket)"),
                ),
                (
                    "size",
                    models.PositiveBigIntegerField(default=0, verbose_name="Größe (Bytes)"),
                ),
                (
                    "sha256",
                    apps.common.feldverschluesselung.VerschluesseltesTextfeld(
                        blank=True,
                        einzeilig=True,
                        max_length=64,
                        verbose_name="SHA-256 des Pakets",
                    ),
                ),
                (
                    "records",
                    models.PositiveIntegerField(default=0, verbose_name="Datensätze"),
                ),
                (
                    "files",
                    models.PositiveIntegerField(default=0, verbose_name="Dateien"),
                ),
                (
                    "errors",
                    models.PositiveIntegerField(default=0, verbose_name="Nicht lesbare Werte und Dateien"),
                ),
                (
                    "openpgp_key",
                    apps.common.feldverschluesselung.VerschluesseltesTextfeld(
                        blank=True, verbose_name="Öffentlicher OpenPGP-Schlüssel"
                    ),
                ),
                (
                    "openpgp_fingerprint",
                    apps.common.feldverschluesselung.VerschluesseltesTextfeld(
                        blank=True,
                        einzeilig=True,
                        max_length=64,
                        verbose_name="Fingerabdruck des OpenPGP-Schlüssels",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="full_exports",
                        to="tenants.organization",
                        verbose_name="Organisation",
                    ),
                ),
                (
                    "requested_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to="tenants.membership",
                        verbose_name="Angestoßen von",
                    ),
                ),
            ],
            options={
                "verbose_name": "Gesamtexport",
                "verbose_name_plural": "Gesamtexporte",
                "ordering": ["-created_at"],
                "constraints": [
                    models.UniqueConstraint(
                        condition=models.Q(("status__in", ("pending", "processing"))),
                        fields=("organization",),
                        name="work_gesamtexport_ein_laufender",
                    )
                ],
            },
            bases=(apps.common.feldverschluesselung.Mandantenbezug, models.Model),
        ),
    ]
