# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ergebnis der Beschlussfassung, abgeleitet aus dem Ergebnistext (Issue #538): ``vote_result_derived``.

Rein additiv: eine Spalte ohne Vorgabe, die leer sein darf (in PostgreSQL ohne Umschreiben der Tabelle). Ein älterer
Ingestor schreibt sie nicht; dann bleibt sie leer und die Beschlusskontrolle wie bisher. Gefüllt wird sie vom Abgleich
und einmal mit ``manage.py beschlussergebnisse_ableiten``.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("insight_core", "0081_kontaktanfrage_ticket_als_kennung"),
    ]

    operations = [
        migrations.AddField(
            model_name="oparlagendaitem",
            name="vote_result_derived",
            field=models.CharField(
                blank=True,
                choices=[
                    ("approved", "Angenommen"),
                    ("rejected", "Abgelehnt"),
                    ("deferred", "Vertagt"),
                    ("withdrawn", "Zurückgezogen"),
                    ("noted", "Zur Kenntnis genommen"),
                ],
                max_length=20,
                null=True,
                verbose_name="Ergebnis, abgeleitet aus dem Ergebnistext",
            ),
        ),
    ]
