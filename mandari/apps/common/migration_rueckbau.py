# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Hilfen für Migrationen, die Altspalten löschen (Issue #481).

Muster: Im ersten Release verlässt ein Feld nur den Modellstand (``SeparateDatabaseAndState``), die Spalte bleibt für
den Rückfall auf das vorherige Image. Im folgenden Release kommt das Feld nur im Modellstand zurück und wird direkt
danach mit :class:`RemoveFieldFallsVorhanden` gelöscht. Der Modellstand ist danach derselbe wie vorher.
"""

from __future__ import annotations

from typing import Any

from django.db import migrations


def spalte_vorhanden(schema_editor: Any, modell: Any, feldname: str) -> bool:
    """Gibt es die Spalte des Feldes in der Tabelle des Modells?"""
    verbindung = schema_editor.connection
    with verbindung.cursor() as cursor:
        spalten = verbindung.introspection.get_table_description(cursor, modell._meta.db_table)
    return any(spalte.name == modell._meta.get_field(feldname).column for spalte in spalten)


class RemoveFieldFallsVorhanden(migrations.RemoveField):
    """
    ``RemoveField``, das eine fehlende Spalte übergeht.

    PostgreSQL führt die Spalte, solange keine Migration sie löscht. SQLite baut die Tabelle bei manchen Änderungen aus
    dem Modellstand neu auf und verliert dabei Spalten, die er nicht mehr kennt. Datenbanken, auf die der Router die
    App nicht migrieren lässt (Schlüsseltresor, Issue #1696), fragt die Operation nicht ab: Dort gibt es keine Tabelle.
    """

    def database_forwards(self, app_label: str, schema_editor: Any, from_state: Any, to_state: Any) -> None:
        modell = from_state.apps.get_model(app_label, self.model_name)
        if not self.allow_migrate_model(schema_editor.connection.alias, modell):
            return
        if spalte_vorhanden(schema_editor, modell, self.name):
            super().database_forwards(app_label, schema_editor, from_state, to_state)

    def database_backwards(self, app_label: str, schema_editor: Any, from_state: Any, to_state: Any) -> None:
        modell = to_state.apps.get_model(app_label, self.model_name)
        if not self.allow_migrate_model(schema_editor.connection.alias, modell):
            return
        if not spalte_vorhanden(schema_editor, modell, self.name):
            super().database_backwards(app_label, schema_editor, from_state, to_state)
