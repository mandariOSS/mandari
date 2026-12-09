# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vorlagenarten je Mandant (Issue #150): Jeder Mandant bekommt die heutigen festen Arten als eigene Zeilen.

Bezeichnung, Kürzel und Regeln bleiben leer: Dann gelten die Vorgaben der Grundart aus
``apps/session/services/vorlagenart_service.py``. So schreibt die Migration nur Klartextfelder (Grundart, Reihenfolge,
Schalter) und braucht keinen Mandantenschlüssel. Bestehende Vorlagen bleiben unverändert: ``paper_type`` bleibt der
Schlüssel, ``kind`` leer heißt „erste aktive Art zur Grundart“.
"""

from django.db import migrations

#: Grundarten in der Reihenfolge von ``VORLAGENARTEN`` (Stand dieser Migration)
GRUNDARTEN = (
    "proposal",
    "report",
    "motion",
    "inquiry",
    "major_inquiry",
    "answer",
    "recommendation",
    "amendment",
    "resolution",
    "bylaw",
    "budget",
    "other",
)


def anlegen(apps, schema_editor):
    Mandant = apps.get_model("session", "SessionTenant")
    Art = apps.get_model("session", "SessionPaperKind")
    vorhanden = set(Art.objects.values_list("tenant_id", "paper_type"))
    neu = [
        Art(tenant_id=mandant_id, paper_type=grundart, order=nummer, is_active=True)
        for mandant_id in Mandant.objects.values_list("id", flat=True)
        for nummer, grundart in enumerate(GRUNDARTEN)
        if (mandant_id, grundart) not in vorhanden
    ]
    Art.objects.bulk_create(neu, batch_size=500)


class Migration(migrations.Migration):
    dependencies = [
        ("session", "0086_vorlagenarten_hausvorlagen"),
    ]

    # Rückweg: Die Arten verschwinden mit dem Rückweg von 0086 samt Tabelle
    operations = [migrations.RunPython(anlegen, migrations.RunPython.noop)]
