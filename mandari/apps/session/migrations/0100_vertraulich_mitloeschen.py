# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Benannter Kreis (Issue #774): Die Fremdschlüssel löschen in PostgreSQL selbst mit.

So kann ein älteres Image, das die Tabelle nicht kennt, Vorlagen, Konten und Rollen weiter löschen (wie in 0062). Das
neue Image löscht wie gewohnt über Django mit. Eigene Migration, weil es die Fremdschlüssel erst nach 0099 gibt.
"""

from django.db import migrations

TABELLE = "session_confidential_accesses"

#: Spalte → Regel beim Löschen des Ziels
MITLOESCHEN = {
    "tenant_id": "CASCADE",
    "paper_id": "CASCADE",
    "agenda_item_id": "CASCADE",
    "file_id": "CASCADE",
    "session_user_id": "CASCADE",
    "role_id": "CASCADE",
    "organization_id": "CASCADE",
    "created_by_id": "SET NULL",
}


def mitloeschen(apps, schema_editor):
    verbindung = schema_editor.connection
    if verbindung.vendor != "postgresql":
        return
    with verbindung.cursor() as cursor:
        regeln = verbindung.introspection.get_constraints(cursor, TABELLE)
    qn = schema_editor.quote_name
    for name, info in sorted(regeln.items()):
        ziel = info.get("foreign_key")
        if not ziel or len(info["columns"]) != 1 or info["columns"][0] not in MITLOESCHEN:
            continue
        spalte = info["columns"][0]
        schema_editor.execute(
            f"ALTER TABLE {qn(TABELLE)} DROP CONSTRAINT {qn(name)}, "
            f"ADD CONSTRAINT {qn(name)} FOREIGN KEY ({qn(spalte)}) REFERENCES {qn(ziel[0])} ({qn(ziel[1])}) "
            f"ON DELETE {MITLOESCHEN[spalte]} DEFERRABLE INITIALLY DEFERRED"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("session", "0099_vertraulich"),
    ]

    operations = [
        migrations.RunPython(mitloeschen, migrations.RunPython.noop),
    ]
