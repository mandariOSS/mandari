# SPDX-License-Identifier: AGPL-3.0-or-later
"""Überweisungen der SEPA-Dateien; Monatspauschalen mit „übergeben“ und „Rückläufer“ (Issue #593)."""

import django.db.models.deletion
import django.utils.timezone
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("session", "0105_antragszahlen_im_portal"),
    ]

    operations = [
        migrations.AlterField(
            model_name="sessionmonthlyallowance",
            name="status",
            field=models.CharField(
                choices=[
                    ("pending", "Ausstehend"),
                    ("approved", "Genehmigt"),
                    ("transferred", "Übergeben"),
                    ("paid", "Ausgezahlt"),
                    ("returned", "Rückläufer"),
                    ("cancelled", "Storniert"),
                ],
                default="pending",
                max_length=20,
                verbose_name="Status",
            ),
        ),
        migrations.CreateModel(
            name="SessionUeberweisung",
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
                    "jahr",
                    models.PositiveSmallIntegerField(verbose_name="Jahr der Referenz"),
                ),
                (
                    "nummer",
                    models.PositiveIntegerField(verbose_name="Nummer der Referenz"),
                ),
                (
                    "position",
                    models.PositiveIntegerField(verbose_name="Nummer in der Datei"),
                ),
                (
                    "art",
                    models.CharField(
                        choices=[
                            ("sitzungsgeld", "Sitzungsgeld"),
                            ("pauschale", "Monatspauschale"),
                        ],
                        max_length=20,
                        verbose_name="Art",
                    ),
                ),
                (
                    "zahlungsempfaenger",
                    models.CharField(
                        choices=[("person", "Person"), ("arbeitgeber", "Arbeitgeber")],
                        default="person",
                        max_length=20,
                        verbose_name="Zahlungsempfänger",
                    ),
                ),
                (
                    "betrag",
                    models.DecimalField(
                        decimal_places=2, max_digits=10, verbose_name="Betrag"
                    ),
                ),
                (
                    "anzahl",
                    models.PositiveIntegerField(default=0, verbose_name="Posten"),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("uebergeben", "Übergeben"),
                            ("ausgezahlt", "Ausgezahlt"),
                            ("zurueck", "Rückläufer"),
                        ],
                        default="uebergeben",
                        max_length=20,
                        verbose_name="Stand",
                    ),
                ),
                (
                    "fehlercode",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("konto_aufgeloest", "Konto aufgelöst"),
                            ("konto_ungueltig", "Konto ungültig"),
                            ("konto_gesperrt", "Konto gesperrt"),
                            ("empfaenger_verstorben", "Empfänger verstorben"),
                            ("sonstiger_grund", "Sonstiger Grund"),
                        ],
                        default="",
                        max_length=40,
                        verbose_name="Grund des Rückläufers",
                    ),
                ),
                (
                    "erstellt_am",
                    models.DateTimeField(
                        default=django.utils.timezone.now,
                        verbose_name="Datei erstellt am",
                    ),
                ),
                (
                    "ausgezahlt_am",
                    models.DateField(
                        blank=True, null=True, verbose_name="Ausgezahlt am"
                    ),
                ),
                (
                    "zurueck_am",
                    models.DateField(
                        blank=True, null=True, verbose_name="Zurückgekommen am"
                    ),
                ),
                ("geaendert_am", models.DateTimeField(auto_now=True)),
                (
                    "person",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="ueberweisungen",
                        to="session.sessionperson",
                        verbose_name="Person",
                    ),
                ),
                (
                    "tenant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="ueberweisungen",
                        to="session.sessiontenant",
                        verbose_name="Mandant",
                    ),
                ),
            ],
            options={
                "verbose_name": "Überweisung",
                "verbose_name_plural": "Überweisungen",
                "db_table": "session_ueberweisungen",
                "ordering": ["-jahr", "-nummer", "position"],
                "indexes": [
                    models.Index(
                        fields=["tenant", "status"], name="session_ueberweisung_stand"
                    )
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("tenant", "jahr", "nummer", "position"),
                        name="uniq_session_ueberweisung_position",
                    )
                ],
            },
        ),
    ]
