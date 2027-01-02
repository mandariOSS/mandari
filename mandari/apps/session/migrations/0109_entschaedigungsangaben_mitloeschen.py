# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Angaben zur Entschädigung löscht PostgreSQL mit ihrer Person und ihrem Mandanten (Issue #152); Verweise auf Anwesenheit,
Teilnahme, Posten und entscheidende Person werden leer.

Ein älteres Image kennt die Tabelle nicht und könnte sonst keine Person mit eingereichten Angaben und keine Anwesenheit
mehr löschen. Vorgehen und Gründe wie in ``session/0107``. Rückwärts ist nichts zu tun (die Tabelle entfällt mit 0108).
Nicht ``elidable``: Beim Zusammenfassen der Migrationen muss der Schritt erhalten bleiben.
"""

from django.db import migrations

TABELLE = "session_entschaedigungsangaben"
REGELN = {
    "tenant_id": "CASCADE",
    "person_id": "CASCADE",
    "attendance_id": "SET NULL",
    "fraktionsteilnahme_id": "SET NULL",
    "posten_id": "SET NULL",
    "entschieden_von_id": "SET NULL",
}


def mitloeschen(apps, schema_editor):
    verbindung = schema_editor.connection
    if verbindung.vendor != "postgresql":
        return
    with verbindung.cursor() as cursor:
        vorhanden = verbindung.introspection.get_constraints(cursor, TABELLE)
    qn = schema_editor.quote_name
    for name, info in sorted(vorhanden.items()):
        ziel = info.get("foreign_key")
        if not ziel or len(info["columns"]) != 1 or info["columns"][0] not in REGELN:
            continue
        spalte = info["columns"][0]
        schema_editor.execute(
            f"ALTER TABLE {qn(TABELLE)} DROP CONSTRAINT {qn(name)}, "
            f"ADD CONSTRAINT {qn(name)} FOREIGN KEY ({qn(spalte)}) REFERENCES {qn(ziel[0])} ({qn(ziel[1])}) "
            f"ON DELETE {REGELN[spalte]} DEFERRABLE INITIALLY DEFERRED"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("session", "0108_entschaedigungsangaben"),
    ]

    operations = [
        migrations.RunPython(mitloeschen, migrations.RunPython.noop),
    ]
