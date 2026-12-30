# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mandatsrechte (Issue #761): Regeln je Körperschaft und Gremium, „Betrifft Ortschaft“, zugewiesene Einsicht, Nachweise.

Nur Ergänzungen; das vorige Image läuft mit diesem Schema weiter (Vorgaben in der Datenbank, neue Felder leer).
"""

import apps.common.feldverschluesselung
import django.core.validators
import django.db.models.deletion
import uuid
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("session", "0100_vertraulich_mitloeschen"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="sessionbody",
            name="mandate_advisory_non_public",
            field=models.BooleanField(
                blank=True,
                null=True,
                verbose_name="Beratende Mitglieder und Grundmandat sehen Nichtöffentliches",
            ),
        ),
        migrations.AddField(
            model_name="sessionbody",
            name="mandate_committees",
            field=models.CharField(
                blank=True,
                choices=[
                    ("", "Vorgabe"),
                    ("documents", "Tagesordnung und Unterlagen"),
                    ("agenda", "Nur Ladung und Tagesordnung"),
                    ("none", "Nichts Nichtöffentliches"),
                ],
                db_default="",
                default="",
                max_length=10,
                verbose_name="Mitglieder der Vertretung: Ausschüsse und Hauptausschuss",
            ),
        ),
        migrations.AddField(
            model_name="sessionbody",
            name="mandate_faction_chair",
            field=models.BooleanField(
                blank=True,
                null=True,
                verbose_name="Fraktionsvorsitz sieht Gremien, in denen die Fraktion vertreten ist",
            ),
        ),
        migrations.AddField(
            model_name="sessionbody",
            name="mandate_grace_days",
            field=models.PositiveSmallIntegerField(
                blank=True,
                null=True,
                validators=[django.core.validators.MaxValueValidator(365)],
                verbose_name="Nachlauf nach Mandatsende (Tage)",
            ),
        ),
        migrations.AddField(
            model_name="sessionbody",
            name="mandate_local_councils",
            field=models.CharField(
                blank=True,
                choices=[
                    ("", "Vorgabe"),
                    ("documents", "Tagesordnung und Unterlagen"),
                    ("agenda", "Nur Ladung und Tagesordnung"),
                    ("none", "Nichts Nichtöffentliches"),
                ],
                db_default="",
                default="",
                max_length=10,
                verbose_name="Mitglieder der Vertretung: Ortsräte und Stadtbezirksräte",
            ),
        ),
        migrations.AddField(
            model_name="sessionbody",
            name="mandate_special_committees",
            field=models.CharField(
                blank=True,
                choices=[
                    ("", "Vorgabe"),
                    ("documents", "Tagesordnung und Unterlagen"),
                    ("agenda", "Nur Ladung und Tagesordnung"),
                    ("none", "Nichts Nichtöffentliches"),
                ],
                db_default="",
                default="",
                max_length=10,
                verbose_name="Mitglieder der Vertretung: Ausschüsse nach besonderen Rechtsvorschriften",
            ),
        ),
        migrations.AddField(
            model_name="sessionbody",
            name="mandate_substitute_days",
            field=models.PositiveSmallIntegerField(
                blank=True,
                null=True,
                validators=[django.core.validators.MaxValueValidator(365)],
                verbose_name="Vertretungsfall: Tage nach der Sitzung",
            ),
        ),
        migrations.AddField(
            model_name="sessionorganization",
            name="mandate_access",
            field=models.CharField(
                blank=True,
                choices=[
                    ("", "Vorgabe"),
                    ("documents", "Tagesordnung und Unterlagen"),
                    ("agenda", "Nur Ladung und Tagesordnung"),
                    ("none", "Nichts Nichtöffentliches"),
                ],
                db_default="",
                default="",
                help_text="Was Mitglieder der Vertretung und der Fraktionsvorsitz sehen, wenn sie dem Gremium nicht angehören",
                max_length=10,
                verbose_name="Einsicht für Mandatstragende anderer Gremien",
            ),
        ),
        migrations.AddField(
            model_name="sessionpaper",
            name="local_councils",
            field=models.ManyToManyField(
                blank=True,
                help_text="Ortsrat bzw. Ortsvorsteherin oder Ortsvorsteher sehen die Unterlage, sobald sie beraten wird",
                limit_choices_to={"organization_type": "local_council"},
                related_name="local_papers",
                to="session.sessionorganization",
                verbose_name="Betrifft Ortschaft",
            ),
        ),
        migrations.AddField(
            model_name="sessiontenant",
            name="mandate_api_access",
            field=models.BooleanField(
                db_default=False,
                default=False,
                help_text="Mandatskonten rufen ihre Unterlagen auch über freigegebene Anwendungen ab",
                verbose_name="Mandatstragende dürfen Anwendungen nutzen",
            ),
        ),
        migrations.CreateModel(
            name="SessionMandateAccess",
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
                ("valid_from", models.DateField(verbose_name="Von")),
                ("valid_until", models.DateField(verbose_name="Bis (einschließlich)")),
                (
                    "obligation_date",
                    models.DateField(
                        verbose_name="Zur Verschwiegenheit verpflichtet am"
                    ),
                ),
                (
                    "obligation_evidence",
                    apps.common.feldverschluesselung.VerschluesseltesTextfeld(
                        einzeilig=True,
                        help_text="z. B. „Niederschrift der Verpflichtung, abgelegt in der Fraktionsakte“",
                        max_length=255,
                        verbose_name="Nachweis der Verpflichtung",
                    ),
                ),
                (
                    "revoked_at",
                    models.DateTimeField(
                        blank=True, null=True, verbose_name="Aufgehoben am"
                    ),
                ),
                (
                    "created_at",
                    models.DateTimeField(
                        auto_now_add=True, verbose_name="Zugewiesen am"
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
                        verbose_name="Zugewiesen von",
                    ),
                ),
                (
                    "organizations",
                    models.ManyToManyField(
                        related_name="mandate_accesses",
                        to="session.sessionorganization",
                        verbose_name="Gremien",
                    ),
                ),
                (
                    "person",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="mandate_accesses",
                        to="session.sessionperson",
                        verbose_name="Person",
                    ),
                ),
                (
                    "tenant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="mandate_accesses",
                        to="session.sessiontenant",
                        verbose_name="Mandant",
                    ),
                ),
            ],
            options={
                "verbose_name": "Zugewiesene Einsicht",
                "verbose_name_plural": "Zugewiesene Einsichten",
                "db_table": "session_mandate_accesses",
                "ordering": ["-created_at"],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            ("valid_until__gte", models.F("valid_from"))
                        ),
                        name="session_mandate_access_period",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("obligation_date__lte", models.F("valid_from"))
                        ),
                        name="session_mandate_access_obligation_first",
                    ),
                ],
            },
            bases=(apps.common.feldverschluesselung.Mandantenbezug, models.Model),
        ),
        migrations.CreateModel(
            name="SessionMandateGrant",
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
                    "source",
                    models.CharField(
                        choices=[
                            ("mandat", "Besetzung"),
                            ("zuweisung", "Ausdrückliche Zuweisung"),
                        ],
                        max_length=10,
                        verbose_name="Quelle",
                    ),
                ),
                ("source_id", models.UUIDField(verbose_name="Kennung der Quelle")),
                (
                    "role",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("member", "Mitglied"),
                            ("chair", "Vorsitzende/r"),
                            ("deputy_chair", "Stellv. Vorsitzende/r"),
                            ("expert_citizen", "Sachkundige/r Bürger/in"),
                            ("advisor", "Beratendes Mitglied"),
                            ("hvb", "Hauptverwaltungsbeamtin/-beamter (kraft Amtes)"),
                            ("hvb_deputy", "Ehrenamtliche Stellvertretung des HVB"),
                            ("basic_mandate", "Grundmandat (beratend)"),
                            ("co_opted", "Hinzugewählt (ohne Stimmrecht)"),
                            ("local_mayor", "Ortsvorsteher/in"),
                            ("municipal_director", "Gemeindedirektor/in"),
                            ("guest", "Gast"),
                        ],
                        default="",
                        max_length=100,
                        verbose_name="Funktion",
                    ),
                ),
                (
                    "valid_until",
                    models.DateField(
                        blank=True, null=True, verbose_name="Gilt bis (einschließlich)"
                    ),
                ),
                (
                    "started_at",
                    models.DateTimeField(auto_now_add=True, verbose_name="Begonnen am"),
                ),
                (
                    "ended_at",
                    models.DateTimeField(
                        blank=True, null=True, verbose_name="Beendet am"
                    ),
                ),
                (
                    "account",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="session_mandate_grants",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="Konto",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="mandate_grants",
                        to="session.sessionorganization",
                        verbose_name="Gremium",
                    ),
                ),
                (
                    "person",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="mandate_grants",
                        to="session.sessionperson",
                        verbose_name="Person",
                    ),
                ),
                (
                    "tenant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="mandate_grants",
                        to="session.sessiontenant",
                        verbose_name="Mandant",
                    ),
                ),
            ],
            options={
                "verbose_name": "Recht aus dem Mandat",
                "verbose_name_plural": "Rechte aus dem Mandat",
                "db_table": "session_mandate_grants",
                "ordering": ["-started_at"],
                "constraints": [
                    models.UniqueConstraint(
                        condition=models.Q(("ended_at__isnull", True)),
                        fields=("source", "source_id", "organization", "account"),
                        name="session_mandate_grant_running",
                    )
                ],
            },
        ),
    ]
