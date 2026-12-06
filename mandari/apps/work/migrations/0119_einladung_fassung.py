# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einladung als Auftrag des Abonnements ``benachrichtigung`` (Issue #529):

- Fassung der Einladung je Teilnahme: Welche Fassung (ICS-SEQUENCE der Sitzung) zuletzt an den Mailversand ging. Ein
  Auftrag unterdrückt damit Wiederholungen derselben Fassung, aber nie eine neuere, noch nicht zugestellte.
- Merker an der Sitzung, dass die Anmeldung im Opt-out-Modus nach dem Erstversand noch aussteht. Scheitert der Auftrag
  des Erstversands, holt das erneute Einladen sie nach.

Beide Felder sind abwärtskompatibel: die Fassung nullbar ohne Vorgabe (bestehende Teilnahmen bleiben leer, für sie
gilt wie bisher der Zeitpunkt des Versands), der Merker mit ``db_default=False``. Alter Code läuft während der
Migration weiter.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("work", "0118_freigabe_stufen"),
    ]

    operations = [
        migrations.AddField(
            model_name="factionattendance",
            name="invitation_mailed_sequence",
            field=models.PositiveIntegerField(blank=True, null=True, verbose_name="Einladung verschickt in Fassung"),
        ),
        migrations.AddField(
            model_name="factionmeeting",
            name="invitation_registration_pending",
            field=models.BooleanField(
                db_default=False, default=False, verbose_name="Anmeldung nach dem Erstversand steht aus"
            ),
        ),
    ]
