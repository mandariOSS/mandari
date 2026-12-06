# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ende-zu-Ende verschlüsselte Beiträge der Sitzungsvorbereitung merken sich die Stelle beim Verschlüsseln (Issue #1697).

Nullbar und ohne Vorgabe: Alter Code läuft während der Migration weiter. Bestehende verschlüsselte Beiträge bekommen
die Stelle, an der sie heute hängen. Beides kommt mit 0.15; ein Beitrag, den eine Testinstallation schon vorher
umgehängt hat, bleibt dort wie bisher unlesbar.
"""

from django.db import migrations, models


def stelle_nachtragen(apps, schema_editor):
    for modell, feld in (("AgendaItemNote", "agenda_item_id"), ("PaperComment", "paper_id")):
        Model = apps.get_model("work", modell)
        Model.objects.filter(e2e_inhalt__isnull=False, e2e_ort__isnull=True).update(e2e_ort=models.F(feld))


class Migration(migrations.Migration):
    dependencies = [
        ("work", "0116_suchindex"),
    ]

    operations = [
        migrations.AddField(
            model_name="agendaitemnote",
            name="e2e_ort",
            field=models.UUIDField(blank=True, default=None, null=True, verbose_name="Stelle beim Verschlüsseln"),
        ),
        migrations.AddField(
            model_name="papercomment",
            name="e2e_ort",
            field=models.UUIDField(blank=True, default=None, null=True, verbose_name="Stelle beim Verschlüsseln"),
        ),
        migrations.RunPython(stelle_nachtragen, migrations.RunPython.noop, elidable=True),
    ]
