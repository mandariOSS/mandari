# SPDX-License-Identifier: AGPL-3.0-or-later
"""KI-Assistent und Suche nach Bedeutung je Kommunenportal (Epic #2040).

Rückweg: Ein älteres Image kennt die Spalten nicht; sie haben Vorgaben in der Datenbank. Der KI-Assistent folgt dann
wieder überall ``INSIGHT_KI_ASSISTENT``, die Suche ``SUCHE_HYBRID``.
"""

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("insight_core", "0095_portaldomain"),
    ]

    operations = [
        migrations.AddField(
            model_name="chatusage",
            name="kommunenportal",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="insight_core.kommunenportal",
                verbose_name="Kommunenportal",
            ),
        ),
        migrations.AddField(
            model_name="kommunenportal",
            name="ki_antworten_am_tag",
            field=models.PositiveIntegerField(
                db_default=200,
                default=200,
                help_text="Für alle Besucher:innen dieses Portals zusammen, getrennt vom gemeinsamen Bürgerportal.",
                validators=[django.core.validators.MinValueValidator(1)],
                verbose_name="Antworten am Tag",
            ),
        ),
        migrations.AddField(
            model_name="kommunenportal",
            name="ki_recherche",
            field=models.BooleanField(
                db_default=False,
                default=False,
                help_text="Besucher:innen stellen Fragen an die Ratsunterlagen der Kommune und bekommen Antworten mit Quellen. Der Anbieter steht in den KI-Einstellungen; die Kommune nennt ihn in ihrer Datenschutzerklärung.",
                verbose_name="KI-Assistent",
            ),
        ),
        migrations.AddField(
            model_name="kommunenportal",
            name="suche_bedeutung",
            field=models.BooleanField(
                db_default=True,
                default=True,
                help_text="Findet auch Vorgänge, die das Thema mit anderen Worten nennen, und zeigt ähnliche Vorgänge. Wirkt ab der Freischaltung, vorher in der Vorschau.",
                verbose_name="Suche nach Bedeutung",
            ),
        ),
    ]
