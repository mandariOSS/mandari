# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Letzter bekannter Rückmeldestand eines Antrags bei der Verwaltung in derselben Installation (Issue #1590): Work zeigt
ihn, wenn der Sitzungsdienst ausgeschaltet ist (``MODUL_SESSION=aus``). Neue Tabelle, bestehende bleiben unverändert;
der Code des Vorgängers kennt sie nicht und läuft während der Migration weiter.
"""

import uuid

import django.db.models.deletion
from django.db import migrations, models

import apps.common.feldverschluesselung


class Migration(migrations.Migration):
    dependencies = [
        ("work", "0121_freigabe_an_die_partei"),
    ]

    operations = [
        migrations.CreateModel(
            name="LetzterRueckmeldestand",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("application_id", models.UUIDField(verbose_name="Antrag bei der Verwaltung")),
                (
                    "feedback",
                    apps.common.feldverschluesselung.VerschluesseltesJSONFeld(
                        blank=True, default=dict, verbose_name="Rückmeldestand"
                    ),
                ),
                ("erhalten_am", models.DateTimeField(verbose_name="Stand erhalten am")),
                (
                    "motion",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="letzter_rueckmeldestand",
                        to="work.motion",
                        verbose_name="Dokument",
                    ),
                ),
            ],
            options={
                "verbose_name": "Letzter Rückmeldestand",
                "verbose_name_plural": "Letzte Rückmeldestände",
            },
            bases=(apps.common.feldverschluesselung.Mandantenbezug, models.Model),
        ),
    ]
