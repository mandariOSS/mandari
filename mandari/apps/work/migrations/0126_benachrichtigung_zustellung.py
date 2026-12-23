# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zustellung von Benachrichtigungen per E-Mail (Issue #1987): ``email_ab`` (ab wann) und ``email_buendel`` (welche Mail).

Zwei neue, leere Spalten ohne Vorgabewert (auf PostgreSQL ohne Umschreiben der Tabelle), in einer Transaktion. Die Indizes
dazu baut ``work/0127`` ohne Transaktion: In einer gemeinsamen Migration ließe ein gescheiterter Indexbau die Spalten stehen,
und jeder weitere Lauf bräche an ihnen ab.

Rein additiv: Ein älteres Image kennt die Spalten nicht und verschickt Mails wie bisher sofort. Bestehende
Benachrichtigungen bleiben ohne Planung, zu ihnen geht keine Mail nachträglich hinaus.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("work", "0125_website"),
    ]

    operations = [
        migrations.AddField(
            model_name="notification",
            name="email_ab",
            field=models.DateTimeField(blank=True, editable=False, null=True, verbose_name="E-Mail geplant ab"),
        ),
        migrations.AddField(
            model_name="notification",
            name="email_buendel",
            field=models.UUIDField(blank=True, editable=False, null=True, verbose_name="Kennung der E-Mail"),
        ),
    ]
