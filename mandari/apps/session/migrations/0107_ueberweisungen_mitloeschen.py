# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Überweisungen löscht PostgreSQL mit (Issue #593): Die Fremdschlüssel auf Mandant und Person bekommen
``ON DELETE CASCADE``.

Ein älteres Image kennt die Tabelle nicht. Ohne diese Regel schlüge dort das Löschen einer Person oder eines Mandanten
fehl, sobald eine SEPA-Datei erstellt ist. Das neue Image löscht wie gewohnt über Django mit. Djangos ``DB_CASCADE``
scheidet aus: Mandant und Person verweisen selbst mit Python-Löschregeln (``fields.E323``), wie in ``session/0062``.
Eigene Migration, weil Django die Fremdschlüssel einer neuen Tabelle erst am Ende ihrer Migration anlegt. Rückwärts ist
nichts zu tun (die Tabelle entfällt mit 0106). Nicht ``elidable``: Beim Zusammenfassen der Migrationen muss der Schritt
erhalten bleiben.
"""

from django.db import migrations

TABELLE = "session_ueberweisungen"
SPALTEN = ("tenant_id", "person_id")


def mitloeschen(apps, schema_editor):
    verbindung = schema_editor.connection
    if verbindung.vendor != "postgresql":
        return
    with verbindung.cursor() as cursor:
        regeln = verbindung.introspection.get_constraints(cursor, TABELLE)
    qn = schema_editor.quote_name
    for name, info in sorted(regeln.items()):
        ziel = info.get("foreign_key")
        if not ziel or len(info["columns"]) != 1 or info["columns"][0] not in SPALTEN:
            continue
        spalte = info["columns"][0]
        schema_editor.execute(
            f"ALTER TABLE {qn(TABELLE)} DROP CONSTRAINT {qn(name)}, "
            f"ADD CONSTRAINT {qn(name)} FOREIGN KEY ({qn(spalte)}) REFERENCES {qn(ziel[0])} ({qn(ziel[1])}) "
            "ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("session", "0106_ueberweisungen"),
    ]

    operations = [
        migrations.RunPython(mitloeschen, migrations.RunPython.noop),
    ]
