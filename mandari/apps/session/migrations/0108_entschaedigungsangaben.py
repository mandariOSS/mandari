# SPDX-License-Identifier: AGPL-3.0-or-later
"""Angaben zur Entschädigung, die Mandatstragende selbst einreichen (Issue #152). Neue, leere Tabelle."""

import apps.common.dateiverschluesselung
import apps.common.feldverschluesselung
import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("session", "0107_ueberweisungen_mitloeschen"),
    ]

    operations = [
        migrations.CreateModel(
            name="SessionEntschaedigungsangabe",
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
                    "art",
                    models.CharField(
                        choices=[
                            ("fahrtkosten_km", "Fahrt mit dem Auto"),
                            ("fahrtkosten_beleg", "Fahrt mit Bus und Bahn"),
                            ("verdienstausfall", "Verdienstausfall"),
                            ("haushaltsfuehrung", "Haushaltsführung"),
                            ("betreuung", "Kinderbetreuung und Pflege"),
                            ("auslage", "Auslage"),
                        ],
                        max_length=40,
                        verbose_name="Art",
                    ),
                ),
                ("datum", models.DateField(verbose_name="Tag")),
                (
                    "menge",
                    models.DecimalField(
                        blank=True,
                        decimal_places=2,
                        help_text="Kilometer oder Stunden",
                        max_digits=8,
                        null=True,
                        verbose_name="Menge",
                    ),
                ),
                (
                    "betrag",
                    models.DecimalField(
                        blank=True,
                        decimal_places=2,
                        max_digits=8,
                        null=True,
                        verbose_name="Betrag",
                    ),
                ),
                (
                    "beschreibung",
                    apps.common.feldverschluesselung.VerschluesseltesTextfeld(
                        blank=True,
                        default="",
                        einzeilig=True,
                        max_length=200,
                        person="person",
                        verbose_name="Beschreibung",
                    ),
                ),
                (
                    "beleg",
                    apps.common.dateiverschluesselung.VerschluesseltesDateifeld(
                        blank=True,
                        upload_to=apps.common.dateiverschluesselung.Zufallsname("session/files/entschaedigung/%Y/%m/"),
                        verbose_name="Beleg",
                    ),
                ),
                (
                    "beleg_schluessel",
                    models.BinaryField(blank=True, null=True, verbose_name="Datenschlüssel (Beleg)"),
                ),
                (
                    "beleg_name",
                    apps.common.feldverschluesselung.VerschluesseltesTextfeld(
                        blank=True,
                        default="",
                        einzeilig=True,
                        max_length=255,
                        person="person",
                        verbose_name="Dateiname",
                    ),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("eingereicht", "Eingereicht"),
                            ("uebernommen", "Übernommen"),
                            ("abgelehnt", "Abgelehnt"),
                        ],
                        default="eingereicht",
                        max_length=20,
                        verbose_name="Status",
                    ),
                ),
                (
                    "begruendung",
                    apps.common.feldverschluesselung.VerschluesseltesTextfeld(
                        blank=True,
                        default="",
                        einzeilig=True,
                        max_length=500,
                        person="person",
                        verbose_name="Begründung",
                    ),
                ),
                (
                    "entschieden_am",
                    models.DateTimeField(blank=True, null=True, verbose_name="Entschieden am"),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "attendance",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="entschaedigungsangaben",
                        to="session.sessionattendance",
                        verbose_name="Anwesenheit",
                    ),
                ),
                (
                    "entschieden_von",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to="session.sessionuser",
                        verbose_name="Entschieden von",
                    ),
                ),
                (
                    "fraktionsteilnahme",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="entschaedigungsangaben",
                        to="session.sessionfraktionssitzungteilnahme",
                        verbose_name="Teilnahme an einer Fraktionssitzung",
                    ),
                ),
                (
                    "person",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="entschaedigungsangaben",
                        to="session.sessionperson",
                        verbose_name="Person",
                    ),
                ),
                (
                    "posten",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="angaben",
                        to="session.sessionallowance",
                        verbose_name="Posten",
                    ),
                ),
                (
                    "tenant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="entschaedigungsangaben",
                        to="session.sessiontenant",
                        verbose_name="Mandant",
                    ),
                ),
            ],
            options={
                "verbose_name": "Angabe zur Entschädigung",
                "verbose_name_plural": "Angaben zur Entschädigung",
                "db_table": "session_entschaedigungsangaben",
                "ordering": ["-created_at"],
                "indexes": [models.Index(fields=["tenant", "status"], name="session_angabe_status")],
                "constraints": [
                    models.UniqueConstraint(
                        condition=models.Q(("attendance__isnull", False), ("status", "eingereicht")),
                        fields=("attendance", "art"),
                        name="uniq_session_angabe_anwesenheit",
                    ),
                    models.UniqueConstraint(
                        condition=models.Q(
                            ("fraktionsteilnahme__isnull", False),
                            ("status", "eingereicht"),
                        ),
                        fields=("fraktionsteilnahme", "art"),
                        name="uniq_session_angabe_fraktion",
                    ),
                ],
            },
            bases=(apps.common.feldverschluesselung.Mandantenbezug, models.Model),
        ),
    ]
