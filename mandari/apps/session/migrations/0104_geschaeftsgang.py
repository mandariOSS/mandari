# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Geschäftsgang von Anträgen und Anfragen (Issue #1769): Antwortfristen, Stationen der Ämter, Zwischenstände und die
Angaben dazu am Antrag.

Alle neuen Spalten sind leer erlaubt oder haben einen Vorgabewert in der Datenbank; das vorige Image läuft weiter.
Laufende Anträge bekommen keine Frist nachträglich.
"""

import apps.common.feldverschluesselung
import django.db.models.deletion
import uuid
from django.db import migrations, models

from apps.common.migration_rueckweg import rueckweg_sperre


class Migration(migrations.Migration):

    dependencies = [
        ("session", "0103_office_pdf"),
    ]

    operations = [
        migrations.AddField(
            model_name="sessiontenant",
            name="processing_feedback",
            field=models.CharField(
                choices=[
                    ("full", "Beteiligte Ämter, Zwischenstand und Termine"),
                    ("progress", "Zwischenstand und Termine, ohne Ämter"),
                    ("status", "Nur den Status"),
                ],
                db_default="full",
                default="full",
                help_text="Was Einreichende vor der Antwort sehen; Personen und interne Stellungnahmen nie",
                max_length=20,
                verbose_name="Rückmeldung zur Bearbeitung von Anträgen",
            ),
        ),
        migrations.AddField(
            model_name="sessionapplication",
            name="answer_file",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="answered_applications",
                to="session.sessionfile",
                verbose_name="Antwort als Dokument",
            ),
        ),
        migrations.AddField(
            model_name="sessionapplication",
            name="answer_text",
            field=apps.common.feldverschluesselung.VerschluesseltesTextfeld(
                blank=True, db_default="", default="", verbose_name="Antwort"
            ),
        ),
        migrations.AddField(
            model_name="sessionapplication",
            name="completed_on",
            field=models.DateField(
                blank=True,
                help_text="Tag der Antwort, der Umwandlung, der Ablehnung oder der Rücknahme",
                null=True,
                verbose_name="Abgeschlossen am",
            ),
        ),
        migrations.AddField(
            model_name="sessionapplication",
            name="expected_on",
            field=models.DateField(
                blank=True, null=True, verbose_name="Voraussichtliche Antwort"
            ),
        ),
        migrations.AddField(
            model_name="sessionapplication",
            name="lead_assigned_at",
            field=models.DateTimeField(
                blank=True, null=True, verbose_name="Federführung seit"
            ),
        ),
        migrations.AddField(
            model_name="sessionapplication",
            name="lead_department",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="led_applications",
                to="session.sessionorganization",
                verbose_name="Federführendes Amt",
            ),
        ),
        migrations.AddField(
            model_name="sessionapplication",
            name="origin_organization",
            field=models.ForeignKey(
                blank=True,
                help_text="z. B. der Ortsrat, von dem der Antrag kommt; bestimmt die Antwortfrist",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="originated_applications",
                to="session.sessionorganization",
                verbose_name="Einreichendes Gremium",
            ),
        ),
        migrations.AddField(
            model_name="sessionapplication",
            name="response_due",
            field=models.DateField(blank=True, null=True, verbose_name="Antwortfrist"),
        ),
        migrations.AlterField(
            model_name="sessionapplication",
            name="status",
            field=models.CharField(
                choices=[
                    ("submitted", "Eingereicht"),
                    ("received", "Eingegangen"),
                    ("in_review", "In Prüfung"),
                    ("accepted", "Angenommen"),
                    ("rejected", "Abgelehnt"),
                    ("converted", "In Vorlage umgewandelt"),
                    ("answered", "Beantwortet"),
                    ("withdrawn", "Zurückgezogen"),
                ],
                default="submitted",
                max_length=50,
                verbose_name="Status",
            ),
        ),
        migrations.AlterField(
            model_name="sessionreminderlog",
            name="kind",
            field=models.CharField(
                choices=[
                    ("invitation_upcoming", "Ladungsfrist läuft ab"),
                    ("invitation_overdue", "Ladungsfrist verstrichen"),
                    ("paper_deadline", "Vorlagenfrist läuft ab"),
                    ("attendance_rsvp", "Rückmeldung zur Sitzung fehlt"),
                    ("resolution_followup", "Wiedervorlage Beschlusskontrolle"),
                    ("application_response", "Antwortfrist eines Antrags"),
                    ("application_station", "Stellungnahme eines Amts"),
                ],
                max_length=40,
                verbose_name="Erinnerungstyp",
            ),
        ),
        migrations.CreateModel(
            name="SessionApplicationProgress",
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
                    "message",
                    apps.common.feldverschluesselung.VerschluesseltesTextfeld(
                        blank=True, default="", verbose_name="Zwischenstand"
                    ),
                ),
                (
                    "waiting_reason",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("department", "Beteiligung eines weiteren Amts"),
                            ("external", "Antwort einer externen Stelle"),
                            ("site_visit", "Prüfung vor Ort"),
                            ("budget", "Haushalt und Finanzierung"),
                            ("legal", "Rechtsprüfung"),
                            ("coordination", "Abstimmung im Dezernat"),
                            ("other", "Sonstiges"),
                        ],
                        default="",
                        max_length=30,
                        verbose_name="Wartegrund",
                    ),
                ),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True, verbose_name="Gemeldet am"),
                ),
                (
                    "ended_at",
                    models.DateTimeField(
                        blank=True, null=True, verbose_name="Galt bis"
                    ),
                ),
                (
                    "application",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="progress",
                        to="session.sessionapplication",
                        verbose_name="Antrag",
                    ),
                ),
                (
                    "created_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to="session.sessionuser",
                        verbose_name="Gemeldet von",
                    ),
                ),
                (
                    "department",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to="session.sessionorganization",
                        verbose_name="Amt/Fachbereich",
                    ),
                ),
            ],
            options={
                "verbose_name": "Zwischenstand",
                "verbose_name_plural": "Zwischenstände",
                "db_table": "session_application_progress",
                "ordering": ["-created_at"],
            },
            bases=(apps.common.feldverschluesselung.Mandantenbezug, models.Model),
        ),
        migrations.CreateModel(
            name="SessionApplicationStation",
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
                    "order",
                    models.PositiveIntegerField(default=1, verbose_name="Reihenfolge"),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("requested", "Stellungnahme angefordert"),
                            ("given", "Stellungnahme abgegeben"),
                            ("cancelled", "Anforderung zurückgezogen"),
                        ],
                        default="requested",
                        max_length=20,
                        verbose_name="Stand",
                    ),
                ),
                (
                    "question",
                    apps.common.feldverschluesselung.VerschluesseltesTextfeld(
                        blank=True, default="", verbose_name="Frage an das Amt"
                    ),
                ),
                (
                    "due_on",
                    models.DateField(
                        blank=True, null=True, verbose_name="Stellungnahme bis"
                    ),
                ),
                (
                    "opinion",
                    apps.common.feldverschluesselung.VerschluesseltesTextfeld(
                        blank=True, default="", verbose_name="Stellungnahme (intern)"
                    ),
                ),
                (
                    "result",
                    apps.common.feldverschluesselung.VerschluesseltesTextfeld(
                        blank=True,
                        default="",
                        verbose_name="Ergebnis für die Einreichenden",
                    ),
                ),
                (
                    "requested_at",
                    models.DateTimeField(
                        auto_now_add=True, verbose_name="Angefordert am"
                    ),
                ),
                (
                    "started_at",
                    models.DateTimeField(
                        blank=True, null=True, verbose_name="An der Reihe seit"
                    ),
                ),
                (
                    "completed_at",
                    models.DateTimeField(
                        blank=True, null=True, verbose_name="Erledigt am"
                    ),
                ),
                (
                    "application",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="stations",
                        to="session.sessionapplication",
                        verbose_name="Antrag",
                    ),
                ),
                (
                    "completed_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to="session.sessionuser",
                        verbose_name="Erledigt von",
                    ),
                ),
                (
                    "department",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="application_stations",
                        to="session.sessionorganization",
                        verbose_name="Amt/Fachbereich",
                    ),
                ),
                (
                    "requested_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to="session.sessionuser",
                        verbose_name="Angefordert von",
                    ),
                ),
            ],
            options={
                "verbose_name": "Station im Geschäftsgang",
                "verbose_name_plural": "Stationen im Geschäftsgang",
                "db_table": "session_application_stations",
                "ordering": ["order", "requested_at"],
            },
            bases=(apps.common.feldverschluesselung.Mandantenbezug, models.Model),
        ),
        migrations.CreateModel(
            name="SessionResponsePeriod",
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
                    "application_type",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("motion", "Antrag"),
                            ("inquiry", "Anfrage"),
                            ("resolution", "Resolution"),
                            ("urgent", "Dringlichkeitsantrag"),
                            ("amendment", "Änderungsantrag"),
                            ("other", "Sonstiges"),
                        ],
                        default="",
                        max_length=100,
                        verbose_name="Art des Antrags",
                    ),
                ),
                (
                    "organization_type",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("committee", "Ausschuss"),
                            ("council", "Rat"),
                            ("local_council", "Ortsrat bzw. Stadtbezirksrat"),
                            ("faction", "Fraktion"),
                            ("group", "Gruppe"),
                            ("advisory", "Beirat"),
                            ("youth_council", "Jugendbeteiligungsgremium"),
                            ("commission", "Kommission"),
                            ("other", "Sonstiges"),
                        ],
                        default="",
                        max_length=100,
                        verbose_name="Einreichendes Gremium",
                    ),
                ),
                ("amount", models.PositiveSmallIntegerField(verbose_name="Frist")),
                (
                    "unit",
                    models.CharField(
                        choices=[
                            ("days", "Tage"),
                            ("weeks", "Wochen"),
                            ("months", "Monate"),
                        ],
                        default="weeks",
                        max_length=10,
                        verbose_name="Einheit",
                    ),
                ),
                (
                    "source",
                    apps.common.feldverschluesselung.VerschluesseltesTextfeld(
                        blank=True,
                        einzeilig=True,
                        max_length=200,
                        verbose_name="Rechtsgrundlage",
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "tenant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="response_periods",
                        to="session.sessiontenant",
                        verbose_name="Mandant",
                    ),
                ),
            ],
            options={
                "verbose_name": "Antwortfrist",
                "verbose_name_plural": "Antwortfristen",
                "db_table": "session_response_periods",
                "ordering": ["application_type", "organization_type"],
            },
            bases=(apps.common.feldverschluesselung.Mandantenbezug, models.Model),
        ),
        migrations.AddField(
            model_name="sessionapplication",
            name="response_period",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="applications",
                to="session.sessionresponseperiod",
                verbose_name="Regel der Antwortfrist",
            ),
        ),
        migrations.AddConstraint(
            model_name="sessionresponseperiod",
            constraint=models.UniqueConstraint(
                fields=("tenant", "application_type", "organization_type"),
                name="uniq_session_response_period",
            ),
        ),
    ]

    operations += [rueckweg_sperre("session", __name__, operations)]
