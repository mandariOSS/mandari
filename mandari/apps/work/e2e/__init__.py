# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ende-zu-Ende-Verschlüsselung in Organisationen (Issue #1697, ``docs/adr/20261202-ende-zu-ende-verschluesselung.md``).

Der Server ist hier nur Schlüsseldienst und Briefkasten: Er speichert öffentliche Schlüssel der Geräte, verteilt
Olm-verschlüsselte Nachrichten zwischen Geräten (Schlüssel der Gruppe, Verifizierung), hält die eingepackte
Schlüsselsicherung und den verschlüsselten Tresor und speichert Kommentare als Megolm-Chiffrat. Schlüssel im Klartext
und Inhalte sieht er nie; Ver- und Entschlüsselung macht der Browser mit ``@matrix-org/matrix-sdk-crypto-wasm``
(``frontend/e2e/``).

Die Formate folgen der Matrix-Schnittstelle (Client-Server-API, Abschnitt „End-to-End Encryption“), weil die
Bibliothek sie erwartet. Kennungen:

- Person: ``@<Mitgliedschaft>:e2e.mandari`` (eine Identität je Mitgliedschaft, ``matrix_kennung``)
- Raum: ``!kommentare-<Organisation>:e2e.mandari`` (eine Gruppe je Organisation, ``raum_kennung``)
- Ereignis eines Kommentars: ``$<Aktivität>``
"""
