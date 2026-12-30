# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Stufe „vertraulich“ für Vorlagen, TOPs und Anlagen mit benanntem Kreis (Issue #774).

Der Bestand bleibt öffentlich bzw. nichtöffentlich (Spalten mit Standardwert in der Datenbank). Ein älteres Image kennt
die Stufe nicht und zeigt Vertrauliches wie Nichtöffentliches.
"""

import apps.common.feldverschluesselung
import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("insight_core", "0096_kommunenportal_ki_suche"),
        ("session", "0098_gesamtexport"),
    ]

    operations = [
        migrations.CreateModel(
            name="SessionConfidentialAccess",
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
                    "created_at",
                    models.DateTimeField(auto_now_add=True, verbose_name="Benannt am"),
                ),
            ],
            options={
                "verbose_name": "Zugang zu Vertraulichem",
                "verbose_name_plural": "Zugänge zu Vertraulichem",
                "db_table": "session_confidential_accesses",
                "ordering": ["created_at"],
            },
            bases=(apps.common.feldverschluesselung.Mandantenbezug, models.Model),
        ),
        migrations.AddField(
            model_name="sessionagendaitem",
            name="is_confidential",
            field=models.BooleanField(db_default=False, default=False, verbose_name="Vertraulich"),
        ),
        migrations.AddField(
            model_name="sessionfile",
            name="is_confidential",
            field=models.BooleanField(db_default=False, default=False, verbose_name="Vertraulich"),
        ),
        migrations.AddField(
            model_name="sessionfileversion",
            name="vorgaenger_vertraulich",
            field=models.BooleanField(
                db_default=False,
                default=False,
                editable=False,
                verbose_name="Vorige Fassung vertraulich abgelöst",
            ),
        ),
        migrations.AddField(
            model_name="sessionpaper",
            name="is_confidential",
            field=models.BooleanField(db_default=False, default=False, verbose_name="Vertraulich"),
        ),
        migrations.AddField(
            model_name="sessionpaperversion",
            name="is_confidential",
            field=models.BooleanField(db_default=False, default=False, verbose_name="Vertraulich"),
        ),
        migrations.AddField(
            model_name="sessionpaperversionfile",
            name="is_confidential",
            field=models.BooleanField(db_default=False, default=False, verbose_name="Vertraulich"),
        ),
        migrations.AddIndex(
            model_name="sessionagendaitem",
            index=models.Index(
                condition=models.Q(("is_confidential", True)),
                fields=["meeting"],
                name="session_item_confidential_idx",
            ),
        ),
        migrations.AddConstraint(
            model_name="sessionagendaitem",
            constraint=models.CheckConstraint(
                condition=models.Q(("is_confidential", False), ("is_public", False), _connector="OR"),
                name="session_agendaitem_confidential_np",
            ),
        ),
        migrations.AddConstraint(
            model_name="sessionfile",
            constraint=models.CheckConstraint(
                condition=models.Q(("is_confidential", False), ("is_public", False), _connector="OR"),
                name="session_file_confidential_np",
            ),
        ),
        migrations.AddConstraint(
            model_name="sessionpaper",
            constraint=models.CheckConstraint(
                condition=models.Q(("is_confidential", False), ("is_public", False), _connector="OR"),
                name="session_paper_confidential_np",
            ),
        ),
        migrations.AddField(
            model_name="sessionconfidentialaccess",
            name="agenda_item",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="confidential_accesses",
                to="session.sessionagendaitem",
                verbose_name="Tagesordnungspunkt",
            ),
        ),
        migrations.AddField(
            model_name="sessionconfidentialaccess",
            name="created_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="session.sessionuser",
                verbose_name="Benannt von",
            ),
        ),
        migrations.AddField(
            model_name="sessionconfidentialaccess",
            name="file",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="confidential_accesses",
                to="session.sessionfile",
                verbose_name="Anlage",
            ),
        ),
        migrations.AddField(
            model_name="sessionconfidentialaccess",
            name="organization",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="confidential_accesses",
                to="session.sessionorganization",
                verbose_name="Amt oder Gremium",
            ),
        ),
        migrations.AddField(
            model_name="sessionconfidentialaccess",
            name="paper",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="confidential_accesses",
                to="session.sessionpaper",
                verbose_name="Vorlage",
            ),
        ),
        migrations.AddField(
            model_name="sessionconfidentialaccess",
            name="role",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="confidential_accesses",
                to="session.sessionrole",
                verbose_name="Rolle",
            ),
        ),
        migrations.AddField(
            model_name="sessionconfidentialaccess",
            name="session_user",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="confidential_accesses",
                to="session.sessionuser",
                verbose_name="Person",
            ),
        ),
        migrations.AddField(
            model_name="sessionconfidentialaccess",
            name="tenant",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="confidential_accesses",
                to="session.sessiontenant",
                verbose_name="Mandant",
            ),
        ),
        migrations.AddConstraint(
            model_name="sessionconfidentialaccess",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("agenda_item__isnull", True),
                        ("file__isnull", True),
                        ("paper__isnull", False),
                    ),
                    models.Q(
                        ("agenda_item__isnull", False),
                        ("file__isnull", True),
                        ("paper__isnull", True),
                    ),
                    models.Q(
                        ("agenda_item__isnull", True),
                        ("file__isnull", False),
                        ("paper__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="session_confidential_one_object",
            ),
        ),
        migrations.AddConstraint(
            model_name="sessionconfidentialaccess",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("organization__isnull", True),
                        ("role__isnull", True),
                        ("session_user__isnull", False),
                    ),
                    models.Q(
                        ("organization__isnull", True),
                        ("role__isnull", False),
                        ("session_user__isnull", True),
                    ),
                    models.Q(
                        ("organization__isnull", False),
                        ("role__isnull", True),
                        ("session_user__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="session_confidential_one_grantee",
            ),
        ),
    ]
