# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anker auch für Sitzungen und Dateien (Issue #868): nur die Auswahl der Art, keine Änderung an der Tabelle.

Ein älteres Image läuft ohne Rückbau weiter; es kennt die neuen Arten nur nicht und lässt ihre Anker liegen.
"""

from django.db import migrations, models

ARTEN = [("top", "Tagesordnungspunkt"), ("vorlage", "Vorlage"), ("sitzung", "Sitzung"), ("datei", "Datei")]


class Migration(migrations.Migration):
    dependencies = [
        ("work", "0096_dokument_entwurf_wasserzeichen"),
    ]

    operations = [
        migrations.AlterField(
            model_name="risanker",
            name="art",
            field=models.CharField(choices=ARTEN, max_length=10, verbose_name="Art"),
        ),
        migrations.AlterField(
            model_name="risneuzuordnung",
            name="art",
            field=models.CharField(choices=ARTEN, max_length=10, verbose_name="Art"),
        ),
    ]
