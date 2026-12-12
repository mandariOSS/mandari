# SPDX-License-Identifier: AGPL-3.0-or-later
"""Teilindizes für drei regelmäßige Abfragen auf ``oparl_files`` (Issue #1113, Teil 3).

Gemessen in Produktion mit ``teure_abfragen`` und ``EXPLAIN ANALYZE`` (12.12.2026, 1,9 Mio. Dateien, davon 1,6 Mio.
``pending``):

- ``oparl_files_extraktion_versucht``: die Prüfung ``texterkennung`` (``text_extraction_health``, alle fünf Minuten)
  zählte über den Index des Status alle ``pending``-Dateien, um sieben Zeilen zu finden (3,4 s, 390.000 Blöcke). Sie
  zählt nur Dateien mit Versuch oder in Bearbeitung; genau die nimmt der Index auf.
- ``oparl_files_gesperrt_vorgang``: ``orte_gesperrter_anlagen_entfernen`` (jeder Lauf der Verortung, alle 15 Minuten)
  ging alle 656.000 Vorgänge durch (30 s). Gesperrt sind 10.639 Dateien; die Abfrage geht jetzt von ihnen aus.
- ``oparl_files_text_vorgang``: die Kandidaten der Verortung (``has_text_q``) lasen 288.000 Dateien mit Text aus der
  Tabelle (12 s, 1,5 GB). Der Index enthält nur deren Vorgang; die Bedingung entspricht wörtlich der Abfrage, sonst
  nimmt PostgreSQL ihn nicht.

Angelegt mit ``CREATE INDEX CONCURRENTLY`` ohne umschließende Transaktion (``atomic = False``, wie
``0060_vorgang_nummer_index``): Das sperrt keine Schreibzugriffe des Ingestors. Ein abgebrochener Lauf hinterlässt einen
ungültigen Index gleichen Namens; der wird vorher entfernt. Nur PostgreSQL, nicht im Modellzustand (Teilindizes mit
diesen Bedingungen braucht SQLite nicht). Rückweg: ``DROP INDEX CONCURRENTLY``.
"""

from django.db import migrations

TABLE = "oparl_files"
#: Name -> (Spalte, Bedingung). Die Bedingungen sind die, die Django für die Abfragen erzeugt (``QuerySet.query``).
INDIZES = {
    "oparl_files_extraktion_versucht": (
        "text_extraction_status",
        "(text_extraction_attempts > 0 OR text_extraction_status = 'processing')",
    ),
    "oparl_files_gesperrt_vorgang": (
        "paper_id",
        "(deleted OR source_missing_since IS NOT NULL)",
    ),
    "oparl_files_text_vorgang": (
        "paper_id",
        "text_extraction_status = 'completed' AND text_content IS NOT NULL AND NOT deleted "
        "AND source_missing_since IS NULL AND (text_content <> '' OR text_content IS NULL)",
    ),
}


def _ungueltig(schema_editor, name):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT NOT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = %s AND pg_catalog.pg_table_is_visible(c.oid)",
            [name],
        )
        zeile = cursor.fetchone()
    return bool(zeile and zeile[0])


def indizes_anlegen(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    for name, (spalte, bedingung) in INDIZES.items():
        if _ungueltig(schema_editor, name):
            schema_editor.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "{name}"')
        schema_editor.execute(
            f'CREATE INDEX CONCURRENTLY IF NOT EXISTS "{name}" ON "{TABLE}" ("{spalte}") WHERE {bedingung}'
        )


def indizes_entfernen(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    for name in INDIZES:
        schema_editor.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "{name}"')


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("insight_core", "0083_lizenz_laut_erklaerung"),
    ]

    operations = [
        migrations.RunPython(indizes_anlegen, indizes_entfernen),
    ]
