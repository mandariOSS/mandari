# SPDX-License-Identifier: AGPL-3.0-or-later
"""Früherer VACUUM für ``oparl_files`` (Issue #1113, Teil 3).

Die Kandidaten der Verortung (``georef_runner``, alle 15 Minuten) lesen ``oparl_files`` über den reinen Index-Scan auf
``oparl_files_text_vorgang`` (``0084``). Er spart den Zugriff auf die Tabelle nur, solange deren Sichtbarkeitskarte
aktuell ist. ``oparl_files`` wird laufend geändert (Abruf, Texterkennung, rund 20.000 Zeilen je Stunde). Mit der
Vorgabe von PostgreSQL (VACUUM ab 20 % toter Zeilen, bei 1,9 Mio. Zeilen also erst ab rund 390.000) veraltete die
Karte binnen eines Tages. Gemessen am 13.12.2026 in Produktion: 271.000 Zugriffe auf die Tabelle, 104,6 s, nach einem
VACUUM 74 Zugriffe, 0,3 s.

Mit 2 % läuft der automatische VACUUM (und ANALYZE) etwa alle zwei Stunden. Er sperrt keine Schreibzugriffe. Nur
PostgreSQL, nicht im Modellzustand. Rückweg: ``ALTER TABLE oparl_files RESET (...)``.
"""

from django.db import migrations

TABLE = "oparl_files"
OPTIONEN = ("autovacuum_vacuum_scale_factor", "autovacuum_analyze_scale_factor")
WERT = "0.02"


def setzen(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    werte = ", ".join(f"{name} = {WERT}" for name in OPTIONEN)
    schema_editor.execute(f'ALTER TABLE "{TABLE}" SET ({werte})')


def zuruecksetzen(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    schema_editor.execute(f'ALTER TABLE "{TABLE}" RESET ({", ".join(OPTIONEN)})')


class Migration(migrations.Migration):
    dependencies = [
        ("insight_core", "0086_textpruefung_stadtteilflaechen"),
    ]

    operations = [
        migrations.RunPython(setzen, zuruecksetzen),
    ]
