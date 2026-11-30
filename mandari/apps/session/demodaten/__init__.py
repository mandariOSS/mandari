# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Demodaten des Sitzungsdienstes (Kennzahlen K1 und K5, Issue #1588).

Mandanten, Gremien, Personen, Vorlagen, Sitzungen und alles Weitere des Sitzungsdienstes gehören ``apps.session``. Die
Befehle der Plattform, die Demo-Umgebung und Präsentation aufbauen, schreiben sie nur über diese Funktionen; sie rufen
sie in der richtigen Reihenfolge auf und geben Konten (``apps.accounts.demokonten``), RIS-Bestand
(``insight_core.demodaten``) und Work-Organisation als Objekte herein.

- ``basisdemo``: Mandant „Stadtverwaltung Musterstadt (Demo)“ der Basisdemo (``setup_demo_environment``).
- ``drehbuch``: Präsentation „Demo-Drehbuch“ (``setup_demo_praesentation``): Profile, Mandant B, Leitstelle,
  Mandantengruppe, Einreichungs-Token und die Drehbuch-Sitzungen in Mandant A.

Den Bestand der Musterstadt legt ``setup_demo_session`` an, die Lasttest-Daten ``generate_load_data``. Die Funktionen
laufen in der Transaktion des Aufrufers und prüfen keine Rechte.
"""
