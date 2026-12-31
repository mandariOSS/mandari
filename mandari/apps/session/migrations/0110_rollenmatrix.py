# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rollen speichern Katalogrechte und lassen sich deaktivieren (Issue #775).

``rechte`` bleibt für bestehende Rollen leer: Ihre Rechte folgen weiter den Häkchen, bis jemand die Rolle über die
Matrix speichert. Beide Spalten sind leer erlaubt bzw. haben einen Vorgabewert in der Datenbank; das vorige Image läuft
weiter und liest die Häkchen, die beim Speichern der Matrix mitgeführt werden.

Rückweg: Die Einzelrechte entfallen, es gelten wieder allein die Häkchen. Eine Rolle, die nur einen Teil der Rechte
eines Häkchens hatte, hat danach alle (Leitrecht gespeichert) oder keines davon.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("session", "0109_entschaedigungsangaben_mitloeschen"),
    ]

    operations = [
        migrations.AddField(
            model_name="sessionrole",
            name="is_active",
            field=models.BooleanField(db_default=True, default=True, editable=False, verbose_name="Aktiv"),
        ),
        migrations.AddField(
            model_name="sessionrole",
            name="rechte",
            field=models.JSONField(blank=True, default=None, editable=False, null=True, verbose_name="Rechte"),
        ),
    ]
