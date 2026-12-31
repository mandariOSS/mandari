# SPDX-License-Identifier: AGPL-3.0-or-later
"""
PDF-Fassung von Office-Anlagen (Issue #1774): vier Spalten am Inhalt einer Anlage, mit Vorgabewert in der Datenbank.

Das vorige Image kennt sie nicht und läuft unverändert weiter.
"""

import apps.common.dateiverschluesselung
from django.db import migrations, models

from apps.common.migration_rueckweg import rueckweg_sperre


class Migration(migrations.Migration):

    dependencies = [
        ("session", "0102_dokumentvorlagen"),
    ]

    operations = [
        migrations.AddField(
            model_name="sessionfileblob",
            name="pdf",
            field=apps.common.dateiverschluesselung.VerschluesseltesDateifeld(
                blank=True,
                db_default="",
                default="",
                upload_to=apps.common.dateiverschluesselung.Zufallsname(
                    "session/files/%Y/%m/"
                ),
                verbose_name="PDF-Fassung",
            ),
        ),
        migrations.AddField(
            model_name="sessionfileblob",
            name="pdf_failed_at",
            field=models.DateTimeField(
                blank=True, null=True, verbose_name="Als PDF nicht möglich seit"
            ),
        ),
        migrations.AddField(
            model_name="sessionfileblob",
            name="pdf_schluessel",
            field=models.BinaryField(
                blank=True, null=True, verbose_name="Datenschlüssel (PDF-Fassung)"
            ),
        ),
        migrations.AddField(
            model_name="sessionfileblob",
            name="pdf_size",
            field=models.PositiveBigIntegerField(
                db_default=0, default=0, verbose_name="Größe der PDF-Fassung (Bytes)"
            ),
        ),
    ]

    operations += [rueckweg_sperre("session", __name__, operations)]
