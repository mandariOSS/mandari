# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Entschädigungsposten (Issue #152): Mandant und Person aus der Anwesenheit übernehmen.

Bis Issue #152 hing jeder Posten an genau einer Anwesenheit und erreichte Mandant und Person nur über sie. Seitdem
stehen beide am Posten selbst, weil Posten auch an einer Fraktionssitzung oder nur an einem Tag hängen können. Die
Migration füllt die neuen Spalten für den Bestand; Betrag, Status, Referenzen und Notizen bleiben unverändert.
"""

from django.db import migrations
from django.db.models import OuterRef, Subquery


def mandant_und_person_setzen(apps, schema_editor):
    SessionAllowance = apps.get_model("session", "SessionAllowance")
    SessionAttendance = apps.get_model("session", "SessionAttendance")
    anwesenheit = SessionAttendance.objects.filter(pk=OuterRef("attendance_id"))
    SessionAllowance.objects.filter(tenant__isnull=True, attendance__isnull=False).update(
        tenant_id=Subquery(anwesenheit.values("meeting__tenant_id")[:1]),
        person_id=Subquery(anwesenheit.values("person_id")[:1]),
    )


class Migration(migrations.Migration):
    dependencies = [
        ("session", "0086_entschaedigung_regeln_profile_fraktionssitzungen"),
    ]

    operations = [
        migrations.RunPython(mandant_und_person_setzen, migrations.RunPython.noop, elidable=False),
    ]
