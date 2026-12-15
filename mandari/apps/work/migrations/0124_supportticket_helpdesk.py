# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Übergabe von Support-Tickets an das Ticketsystem des Betreibers (Issue #1952): Nummer dort und Zeitpunkt.

Nur neue Spalten; ``helpdesk_ref`` mit Vorgabe in der Datenbank, damit der Code des Vorgängers nach einem Rückfall
weiter Tickets anlegen kann. Er liest die Spalten nicht.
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
            field=models.CharField(
                blank=True, db_default="", default="", editable=False, max_length=64, verbose_name="Ticket im Helpdesk"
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
