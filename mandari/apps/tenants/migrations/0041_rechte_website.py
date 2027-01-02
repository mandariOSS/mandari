# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Neue Rechte für die Website der Organisation (Issue #1961).

- ``website.view``, ``website.edit``, ``website.publish`` und ``website.manage`` bekommen Administrator-Rollen und
  Rollen mit ``organization.admin``.
- ``website.view``, ``website.edit`` und ``website.publish`` bekommt die Standardrolle „Fraktionspersonal“
  (Systemrolle mit diesem Namen; der Name ist verschlüsselt und wird beim Lesen entschlüsselt). Die Verbindung
  (``website.manage``) richtet die Administration ein. Andere Rollen erhalten die Rechte über die Rollenverwaltung.

Rein additiv und wiederholbar (M2M-``add`` legt keine Doppelten an); der Rückweg ändert nichts.
"""

from django.db import migrations
from django.db.models import Q

from apps.common.encryption import DecryptionError

RECHTE = {
    "website.view": "Website ansehen",
    "website.edit": "Website-Entwürfe anlegen und bearbeiten (auch mit dem KI-Assistenten)",
    "website.publish": "Auf der Website veröffentlichen und zurückziehen",
    "website.manage": "Website-Verbindung verwalten (Domain, Schlüssel)",
}
#: Rechte der Standardrolle Fraktionspersonal
PERSONAL = ("website.view", "website.edit", "website.publish")
PERSONAL_NAME = "Fraktionspersonal"


def rechte_vergeben(apps, schema_editor):
    Permission = apps.get_model("tenants", "Permission")
    Role = apps.get_model("tenants", "Role")

    # Katalogeinträge immer anlegen: Neue Organisationen erhalten ihre Standardrollen nur mit vorhandenen Rechten
    rechte = {
        codename: Permission.objects.get_or_create(codename=codename, defaults={"name": name, "category": "website"})[0]
        for codename, name in RECHTE.items()
    }
    # Rollen nur mit Kennung laden (``only``): Verschlüsselte Felder werden dabei nicht gelesen
    admin = Role.objects.filter(Q(is_admin=True) | Q(permissions__codename="organization.admin")).distinct()
    for rolle in Role.objects.filter(pk__in=admin.values("pk")).only("pk"):
        rolle.permissions.add(*rechte.values())
    personal = [rechte[codename] for codename in PERSONAL]
    # Erst nur die Kennungen, dann der Name je Rolle: Ein unlesbarer Name (Schlüssel fehlt) ist kein „Fraktionspersonal“,
    # die Rolle bleibt dann unverändert, und die übrigen Rollen bekommen ihre Rechte trotzdem
    for pk in Role.objects.filter(is_system_role=True, is_admin=False).values_list("pk", flat=True):
        try:
            name = Role.objects.values_list("name", flat=True).get(pk=pk)
        except DecryptionError:
            continue
        if str(name or "") == PERSONAL_NAME:
            Role.objects.only("pk").get(pk=pk).permissions.add(*personal)


class Migration(migrations.Migration):
    dependencies = [
        ("tenants", "0040_freigaberecht_fuer_leitungsrollen"),
    ]

    operations = [
        migrations.RunPython(rechte_vergeben, migrations.RunPython.noop),
    ]
