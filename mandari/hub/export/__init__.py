# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gesamtexport einer Organisation oder eines Mandanten im Format „mandari-Export 1“ (Issue #1795, ``docs/EXPORTFORMAT.md``).

Der Export nimmt **alles** mit, was eine Organisation (Work) oder eine Kommune (Session) in mandari angelegt hat: jeden
Datensatz als JSON, jede Datei im Original, die wichtigsten Tabellen zusätzlich als CSV, Niederschriften und
Beschlüsse als PDF/A. Das Paket ist ein ZIP nach BagIt (RFC 8493); ob es vollständig ist, lässt sich ohne mandari
prüfen.

- ``regeln``: was in den Export gehört, was begründet fehlt und was persönlich bleibt. Vollständigkeit ist die Vorgabe,
  nicht die Ausnahme: Jedes Modell mit Bezug zu einem Mandanten wird exportiert, solange es dort nicht mit Grund
  ausgenommen ist.
- ``verzeichnis``: alle Modelle eines Mandanten mit dem Weg zu ihm.
- ``abbildung``: Datensatz → JSON, entschlüsselt mit dem Mandantenschlüssel, nur im Arbeitsspeicher.
- ``zipstrom`` und ``paket``: ZIP und BagIt als Datenstrom, ohne Zwischenablage im Klartext.
- ``lauf``: ein Export als Folge von Bytes; ``auftrag``: anlegen, im Hintergrund erzeugen, ablegen, löschen.
- ``openpgp``: Paket für einen öffentlichen Schlüssel des Kunden verschlüsseln.

Die Fachmodule tragen über ``lauf.beitrag`` bei, was über die Datensätze hinausgeht (Tabellen, PDF/A, kommParl-Stand).
"""
