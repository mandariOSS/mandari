# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Durchlauf einer Vorlage durch die Gremien (Issue #1839): wer redet, die mitgewanderte Position mit ihrer Herkunft, die
Herkunft des Ergebnisses und der Hinweis auf eine Abweichung; an Aufgaben der Anlass, aus dem Work sie angelegt hat.

Neue Spalten mit Standardwert in der Datenbank bzw. leer, damit der bisherige Stand während des Umschaltens weiter
schreibt. Bestehende Zeilen bleiben, wie sie sind; die beiden Bedingungen gelten nur für Aufgaben mit Anlass.
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("insight_core", "0096_kommunenportal_ki_suche"),
        ("tenants", "0041_rechte_website"),
        ("work", "0130_vorschlag_aus_dem_ris"),
    ]

    operations = [
        migrations.AddField(
            model_name="agendaitemposition",
            name="carried_from",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="carried_to",
                to="work.agendaitemposition",
                verbose_name="Position aus einer früheren Beratung",
            ),
        ),
        migrations.AddField(
            model_name="agendaitemposition",
            name="carry_state",
            field=models.CharField(
                blank=True,
                choices=[
                    ("", "Kein Vorschlag"),
                    ("open", "Vorgeschlagen"),
                    ("adopted", "Übernommen"),
                    ("dismissed", "Verworfen"),
                ],
                db_default="",
                default="",
                max_length=20,
                verbose_name="Stand der mitgewanderten Position",
            ),
        ),
        migrations.AddField(
            model_name="agendaitemposition",
            name="deviation",
            field=models.CharField(
                blank=True,
                choices=[
                    ("", "Keine"),
                    ("open", "Hinweis offen"),
                    ("acknowledged", "Zur Kenntnis genommen"),
                ],
                db_default="",
                default="",
                max_length=20,
                verbose_name="Ergebnis weicht von der Position ab",
            ),
        ),
        migrations.AddField(
            model_name="agendaitemposition",
            name="outcome_source",
            field=models.CharField(
                blank=True,
                choices=[("", "Mitglied"), ("ris", "Ratsinformationssystem")],
                db_default="",
                default="",
                max_length=10,
                verbose_name="Herkunft des Ergebnisses",
            ),
        ),
        migrations.AddField(
            model_name="agendaitemposition",
            name="speaker",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="planned_speeches",
                to="tenants.membership",
                verbose_name="Es redet",
            ),
        ),
        migrations.AddField(
            model_name="task",
            name="anlass",
            field=models.CharField(
                blank=True,
                choices=[
                    ("", "Von einem Mitglied"),
                    ("position", "Position vorschlagen"),
                    ("rede", "Rede vorbereiten"),
                ],
                db_default="",
                default="",
                help_text="Leer: von einem Mitglied angelegt, sonst der Ablauf, aus dem Work die Aufgabe angelegt hat",
                max_length=20,
                verbose_name="Anlass",
            ),
        ),
        migrations.AlterField(
            model_name="agendaitemposition",
            name="outcome",
            field=models.CharField(
                blank=True,
                choices=[
                    ("", "— noch kein Ergebnis —"),
                    ("as_position", "Wie unsere Position"),
                    ("accepted", "Angenommen"),
                    ("rejected", "Abgelehnt"),
                    ("referred", "Verwiesen"),
                    ("deferred", "Vertagt"),
                    ("noted", "Kenntnisnahme"),
                    ("withdrawn", "Abgesetzt oder zurückgezogen"),
                ],
                default="",
                max_length=20,
                verbose_name="Ergebnis der Beratung",
            ),
        ),
        migrations.AddConstraint(
            model_name="task",
            constraint=models.UniqueConstraint(
                condition=models.Q(("anlass", "position")),
                fields=("related_faction_agenda_item",),
                name="task_position_je_fraktionstop",
            ),
        ),
        migrations.AddConstraint(
            model_name="task",
            constraint=models.UniqueConstraint(
                condition=models.Q(("anlass", "rede")),
                fields=("organization", "related_agenda_item"),
                name="task_rede_je_ratspunkt",
            ),
        ),
    ]
