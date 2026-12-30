# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Bisherige Zuordnung über ``SessionUser.oparl_person`` in die Verknüpfung von Person und Konto überführen (Issue #1899).

Übernommen wird nur, was eindeutig ist: Die Person des Mandanten trägt dieselbe OParl-Person, und weder sie noch das
Konto ist in diesem Mandanten schon verknüpft. Die alte Spalte bleibt für den vorherigen Stand stehen.
"""

from django.db import migrations
from django.utils import timezone


def uebernehmen(apps, schema_editor):
    SessionUser = apps.get_model("session", "SessionUser")
    SessionPerson = apps.get_model("session", "SessionPerson")
    jetzt = timezone.now()
    for zugang in SessionUser.objects.filter(oparl_person__isnull=False).order_by("joined_at").iterator():
        if SessionPerson.objects.filter(tenant_id=zugang.tenant_id, account_id=zugang.user_id).exists():
            continue
        SessionPerson.objects.filter(
            tenant_id=zugang.tenant_id, oparl_person_id=zugang.oparl_person_id, account__isnull=True
        ).update(account_id=zugang.user_id, account_linked_at=jetzt)


class Migration(migrations.Migration):
    dependencies = [("session", "0096_mandatskonten")]

    operations = [migrations.RunPython(uebernehmen, migrations.RunPython.noop, elidable=True)]
