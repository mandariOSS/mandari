# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Herkunft des Ergebnistexts: aus der Beschlussdatei statt aus der Angabe der Quelle (Issue #2041).

more! rubin (etwa Darmstadt) nennt das Ergebnis eines Tagesordnungspunkts nur im Text der Beschlussdatei; der Ingestor
liest es daraus und markiert das. Eine neue Spalte mit festem Standardwert (``db_default``): PostgreSQL legt sie ohne
Umschreiben der Tabelle an, Bestandszeilen gelten als Angabe der Quelle. Den Bestand trägt
``manage.py ergebnisse_aus_beschlussdateien`` nach. Rückweg: Spalte entfernen.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("insight_core", "0092_vorgang_abo"),
    ]

    operations = [
        migrations.AddField(
            model_name="oparlagendaitem",
            name="result_from_file",
            field=models.BooleanField(
                db_default=False,
                default=False,
                help_text="Der Ergebnistext stammt aus dem Text der Beschlussdatei, nicht aus der Angabe der Quelle.",
                verbose_name="Ergebnis aus der Beschlussdatei",
            ),
        ),
    ]
