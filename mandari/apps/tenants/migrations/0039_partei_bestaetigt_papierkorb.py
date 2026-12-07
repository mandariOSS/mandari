# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Partei bestätigt und Frist des Papierkorbs (Issue #1820).

``papierkorb_tage`` kommt erst ohne Standardwert hinzu: Bestehende Organisationen behalten „nie“ (leer), ihr
Papierkorb wird nicht ohne Zutun ihrer Verwaltung geleert. Erst danach bekommt das Feld den Standard 30 Tage für neue
Organisationen; das ändert nur den Wert in Python, keine Zeile in der Datenbank.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("tenants", "0038_verschluesseltes_logo"),
    ]

    operations = [
        migrations.AddField(
            model_name="organization",
            name="partei_bestaetigt_am",
            field=models.DateTimeField(
                blank=True,
                help_text="Gesetzt nur im mandari-Admin nach Prüfung; Voraussetzung für Freigaben an die ganze Partei.",
                null=True,
                verbose_name="Partei bestätigt am",
            ),
        ),
        migrations.AddField(
            model_name="organization",
            name="papierkorb_tage",
            field=models.PositiveSmallIntegerField(
                blank=True,
                choices=[(30, "30 Tage"), (90, "3 Monate")],
                help_text="Leer: nie automatisch löschen.",
                null=True,
                verbose_name="Papierkorb automatisch leeren nach",
            ),
        ),
        migrations.AlterField(
            model_name="organization",
            name="papierkorb_tage",
            field=models.PositiveSmallIntegerField(
                blank=True,
                choices=[(30, "30 Tage"), (90, "3 Monate")],
                default=30,
                help_text="Leer: nie automatisch löschen.",
                null=True,
                verbose_name="Papierkorb automatisch leeren nach",
            ),
        ),
        migrations.AddField(
            model_name="organization",
            name="papierkorb_frist_seit",
            field=models.DateTimeField(blank=True, null=True, verbose_name="Frist des Papierkorbs gilt seit"),
        ),
    ]
