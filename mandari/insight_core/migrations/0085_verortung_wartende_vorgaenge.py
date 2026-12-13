# SPDX-License-Identifier: AGPL-3.0-or-later
"""Teilindex auf den Vorgängen, die auf die Verortung warten (Issue #1113, Teil 3).

Die Kandidaten der Verortung (``georef_runner``, alle 15 Minuten) verbinden die Vorgänge mit ``georef_status =
'pending'`` mit den Vorgängen, die eine Anlage mit Text haben (``has_text_q``, Index ``oparl_files_text_vorgang`` aus
``0084``). In Produktion warten 270.000 Vorgänge in Kommunen mit Straßenverzeichnis, ohne schon eine Anlage mit Text zu
haben. PostgreSQL holte deshalb für jeden Vorgang mit Text einzeln die Zeile aus ``oparl_papers`` (114.000
Einzelzugriffe, 7,4 s), um am Ende keinen Kandidaten zu finden.

Mit dem Teilindex verbindet PostgreSQL beide Mengen per Hash. Gemessen am 12.12.2026 in Produktion, in einer
zurückgerollten Transaktion: Lesezugriffe auf ``oparl_papers`` 68.928 → 6.664 Blöcke. Die Bedingung entspricht
wörtlich der Abfrage (``georef_status='pending', deleted=False``), sonst nimmt PostgreSQL den Index nicht.

Angelegt wie ``0084`` mit ``CREATE INDEX CONCURRENTLY`` ohne umschließende Transaktion: Das sperrt keine Schreibzugriffe
des Ingestors. Ein ungültiger Rest eines abgebrochenen Laufs wird vorher entfernt. Nur PostgreSQL, nicht im
Modellzustand. Rückweg: ``DROP INDEX CONCURRENTLY``.
"""

from django.db import migrations

TABLE = "oparl_papers"
NAME = "oparl_papers_verortung_wartend"
SPALTE = "id"
BEDINGUNG = "georef_status = 'pending' AND NOT deleted"


def _ungueltig(schema_editor, name):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT NOT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = %s AND pg_catalog.pg_table_is_visible(c.oid)",
            [name],
        )
        zeile = cursor.fetchone()
    return bool(zeile and zeile[0])


def index_anlegen(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    if _ungueltig(schema_editor, NAME):
        schema_editor.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "{NAME}"')
    schema_editor.execute(
        f'CREATE INDEX CONCURRENTLY IF NOT EXISTS "{NAME}" ON "{TABLE}" ("{SPALTE}") WHERE {BEDINGUNG}'
    )


def index_entfernen(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    schema_editor.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "{NAME}"')


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("insight_core", "0084_teure_abfragen_indizes"),
    ]

    operations = [
        migrations.RunPython(index_anlegen, index_entfernen),
    ]
