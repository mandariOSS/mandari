# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Geräte für Push-Mitteilungen löscht PostgreSQL mit (Issue #1987): Die Fremdschlüssel auf Konto und Anmeldung bekommen
``ON DELETE CASCADE``.

Ein älteres Image kennt die Tabelle nicht. Ohne diese Regel schlügen dort das Abmelden und das Löschen eines Kontos fehl,
sobald ein Gerät eingerichtet ist. Das neue Image löscht wie gewohnt über Django mit. Djangos ``DB_CASCADE`` scheidet aus:
Konto und Anmeldung verweisen selbst mit Python-Löschregeln (``fields.E323``), wie in ``session/0062``. Eigene Migration,
weil Django die Fremdschlüssel einer neuen Tabelle erst am Ende ihrer Migration anlegt. Rückwärts ist nichts zu tun (die
Tabelle entfällt mit 0128). Nicht ``elidable``: Beim Zusammenfassen der Migrationen muss der Schritt erhalten bleiben.
"""

from django.db import migrations

TABELLE = "work_pushgeraet"
SPALTEN = ("user_id", "sitzung_id")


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
        ("work", "0128_push_geraet"),
    ]

    operations = [
        migrations.RunPython(mitloeschen, migrations.RunPython.noop),
    ]
