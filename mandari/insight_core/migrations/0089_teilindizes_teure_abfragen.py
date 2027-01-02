# SPDX-License-Identifier: AGPL-3.0-or-later
"""Vier Teilindizes für Abfragen, die viel lesen und fast nichts finden (Issue #1934).

Gemessen in Produktion (``pg_stat_statements`` vom 12.12. bis 26.12.2026):

- ``oparl_consultations_abgeleitet``: Nach jedem Abgleich einer Kommune prüft der Ingestor die über den Titel
  zugeordneten Beratungen (``DatabaseStorage.release_inferred_consultation_links``, Issue #1578). Markiert sind 189 von
  1.015.576 Zeilen; gelesen wurden jedes Mal alle Beratungen der Kommune. 45.211 Aufrufe, 1,4 Stunden, 7,5 GB WAL durch
  das Aufräumen der gelesenen Seiten, 14 geänderte Zeilen.
- ``oparl_files_text_wartend``: Beanspruchen der nächsten wartenden Datei einer Kommune für die Texterkennung
  (``DatabaseStorage``, älteste zuerst). Gelesen und sortiert wurden dafür alle Dateien der Kommune: 107.451 Aufrufe zu je
  112 ms und 2.477 Blöcken, zusammen 3,4 Stunden.
- ``oparl_files_alte_ablage``: Größe der Kopien im alten Layout (``file_cache_limit.usage_bytes``,
  ``file_cache.stored_bytes``). Es gibt keine mehr; gelesen wurden trotzdem alle abgelegten Dateien, 105.592 Blöcke und
  7 bis 20 s je Aufruf.

- ``oparl_papers_sichtbar``: Zahl der Vorgänge einer Kommune für das Blättern (``BegrenzterPaginator``). Der Index
  enthält alles, was die Zählung braucht; ohne ihn liest sie bis zu 5.000 Zeilen der Tabelle (380 ms im Mittel).

Die Bedingungen stehen wörtlich wie in den Abfragen: Mit ``WHERE agenda_item_inferred`` statt ``IS TRUE`` nimmt
PostgreSQL 16 den Index nicht. Ihre Spalten stehen schon in anderen Indizes, sparsame Änderungen (HOT) bleiben möglich.

Angelegt wie ``0085`` mit ``CREATE INDEX CONCURRENTLY`` ohne umschließende Transaktion: Das sperrt keine Schreibzugriffe
des Ingestors. Ein ungültiger Rest eines abgebrochenen Laufs wird vorher entfernt. Nur PostgreSQL, nicht im
Modellzustand. Rückweg: ``DROP INDEX CONCURRENTLY``.
"""

from django.db import migrations

#: Name, Tabelle, Spalten, Bedingung
INDIZES = (
    ("oparl_consultations_abgeleitet", "oparl_consultations", '"body_id"', "agenda_item_inferred IS TRUE"),
    (
        "oparl_files_text_wartend",
        "oparl_files",
        '"body_id", "created_at"',
        "text_extraction_status = 'pending' AND NOT deleted AND source_missing_since IS NULL",
    ),
    ("oparl_files_alte_ablage", "oparl_files", '"id"', "local_status = 'ok' AND blob_id IS NULL"),
    ("oparl_papers_sichtbar", "oparl_papers", '"body_id", "id"', "NOT deleted"),
)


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
    for name, tabelle, spalten, bedingung in INDIZES:
        if _ungueltig(schema_editor, name):
            schema_editor.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "{name}"')
        schema_editor.execute(
            f'CREATE INDEX CONCURRENTLY IF NOT EXISTS "{name}" ON "{tabelle}" ({spalten}) WHERE {bedingung}'
        )


def indizes_entfernen(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    for name, *_ in INDIZES:
        schema_editor.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "{name}"')


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("insight_core", "0088_sitemap_dateien"),
    ]

    operations = [
        migrations.RunPython(indizes_anlegen, indizes_entfernen),
    ]
