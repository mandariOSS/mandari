# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Demodaten von Work (Kennzahlen K1 und K5, Issue #1588).

Dokumente, Ordner, Sitzungsvorbereitung, Aufgaben und die Verbindung zur Verwaltung gehören ``apps.work``. Die
Befehle, die Demo-Umgebung, Präsentation und Lasttest-Daten aufbauen, schreiben sie nur über diese Funktionen. Die
Organisation, ihre Rollen und Mitgliedschaften legt die Mandantenverwaltung an (``apps.tenants.schreiben``), die
Konten die Kontenverwaltung (``apps.accounts.demokonten``); RIS-Objekte kommen als Objekte herein oder werden über die
Lese-Fassade ``hub.ris.selectors`` gelesen.

- ``basisdemo``: Inhalte der Musterfraktion (``setup_demo_environment``).
- ``drehbuch``: Antrag und Verbindung zur Verwaltung der Präsentation (``setup_demo_praesentation``).
- ``lastdaten``: Anträge der Lasttest-Fraktionen (``generate_load_data``).

Den Bestand der Musterfraktion legt ``setup_demo_work_bestand`` an, Fraktionssitzungen ``setup_demo_work``. Die
Funktionen laufen in der Transaktion des Aufrufers und prüfen keine Rechte.
"""
