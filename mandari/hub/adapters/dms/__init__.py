# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ausgangsadapter für DMS und E-Akte der Kommunen (Issue #154, Paket 5b; ADR 20261209, Teil C).

- ``cmis``: CMIS 1.1 Browser Binding. Je Akte ein Ordner unter dem Zielordner, je Dokumentfassung ein Dokument; das DMS
  nennt die Kennungen.
- ``xdomea``: xdomea 4.0.0, Abgabe (``Abgabe.Abgabe.0401``) als ZIP-Paket in einem WebDAV-Ordner, den das DMS einliest.
- ``datei``: Dateien mit einer Metadaten-XML je Dokument in einem WebDAV-Ordner, je Akte ein Unterordner.

Die Adapter übersetzen nur: Wann ein Dokument abgeschlossen ist und übergeben wird, entscheidet Session, bevor es das
Ereignis ``session.record.transfer_requested`` schreibt. Angaben und Inhalte lesen sie über die Abfragen
``session.record_transfer.*``, das Ergebnis melden sie über ``session.record.confirm_transfer`` bzw.
``session.record.reject`` zurück (``docs/adr/20260929-adapter-rahmen.md``). Die Nachrichten von xdomea baut
``xdomea_paket`` ohne Netz und Datenbank, auch für das Aussonderungspaket an das Archiv (``Aussonderung.0503``).
"""
