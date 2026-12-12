# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rollen mit „Alle Anträge bearbeiten“ erhalten „Anträge freigeben“.

Den Status „Freigegeben“ (und den Sprung nach „Eingereicht“) setzt jetzt nur, wer ``motions.approve`` hat; bisher
genügte das Bearbeiten. Leitungsrollen geben laut Antragslauf (docs/prozesse/ANTRAGSLAUF.md) frei: Vorsitz und
Stellv. Vorsitz hatten das Recht schon, die Geschäftsführung und angepasste Rollen mit ``motions.edit_all`` bekommen
es hier, damit sie wie bisher freigeben können. Rollen, die nur eigene Anträge bearbeiten, bekommen es nicht.

Rein additiv und wiederholbar (M2M-``add`` legt keine Doppelten an); der Rückweg ändert nichts, weil sich nicht
unterscheiden lässt, welche Rollen das Recht vorher schon hatten (wie 0024).
"""

from django.db import migrations


def freigaberecht_ergaenzen(apps, schema_editor):
    Permission = apps.get_model("tenants", "Permission")
    Role = apps.get_model("tenants", "Role")

    rollen = Role.objects.filter(permissions__codename="motions.edit_all").distinct()
    if not rollen.exists():
        return
    freigeben, _ = Permission.objects.get_or_create(
        codename="motions.approve", defaults={"name": "Anträge freigeben", "category": "motions"}
    )
    for rolle in rollen:
        rolle.permissions.add(freigeben)


class Migration(migrations.Migration):
    dependencies = [
        ("tenants", "0039_partei_bestaetigt_papierkorb"),
    ]

    operations = [
        migrations.RunPython(freigaberecht_ergaenzen, migrations.RunPython.noop),
    ]
