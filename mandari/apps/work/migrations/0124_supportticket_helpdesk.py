# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Übergabe von Support-Tickets an das Ticketsystem des Betreibers (Issue #1952): Nummer dort und Zeitpunkt.

Nur neue Spalten, beide leer erlaubt: Der Code des Vorgängers legt nach einem Rückfall weiter Tickets an und liest die
Spalten nicht. Die Nummer ist eine Zahl (Tickets im Helpdesk sind fortlaufend nummeriert), kein Inhaltsfeld.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("work", "0123_anlagen_an_der_vorlage_teilen"),
    ]

    operations = [
        migrations.AddField(
            model_name="supportticket",
            name="helpdesk_ref",
            field=models.PositiveIntegerField(
                blank=True, editable=False, null=True, verbose_name="Ticketnummer im Helpdesk"
            ),
        ),
        migrations.AddField(
            model_name="supportticket",
            name="helpdesk_uebergeben_am",
            field=models.DateTimeField(
                blank=True, editable=False, null=True, verbose_name="An den Helpdesk übergeben am"
            ),
        ),
    ]
