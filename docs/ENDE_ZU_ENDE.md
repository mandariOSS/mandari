# Ende-zu-Ende-Verschlüsselung

Was im Code steht. Entscheidung, Bedrohungsmodell und Abwägung MLS gegen Olm/Megolm:
[ADR Ende-zu-Ende-Verschlüsselung](adr/20261202-ende-zu-ende-verschluesselung.md) (Issue #1697).

## Umfang

- **Inhaltsart:** Kommentare an Aufgaben (`TaskActivity` vom Typ `comment`). Ist die Verschlüsselung an, nimmt
  `work.task.comment` keinen Klartext an (409), der Browser sendet `work.task.add_encrypted_comment` mit
  Megolm-Chiffrat; das Feld `content` bleibt leer, das Chiffrat steht in `TaskActivity.e2e_inhalt`.
- **Schalter je Organisation:** `E2ERaum.aktiv`, gesetzt mit `work.organization.configure_encryption`
  (Organisationseinstellungen bearbeiten). Seite für alle Mitglieder mit „Aufgaben anzeigen“: `/work/<org>/e2e/`.
- **Gruppe:** aktive Mitgliedschaften mit `tasks.view`; Identität je Mitgliedschaft (`@<Mitgliedschaft>:e2e.mandari`),
  ein Raum je Organisation (`!kommentare-<Organisation>:e2e.mandari`).

## Bausteine

| Ort | Aufgabe |
|---|---|
| `mandari/apps/work/e2e/models.py` | Schlüsseldienst: Geräte, Einmal- und Ersatzschlüssel, Cross-Signing-Schlüssel, Nachrichten an Geräte, Schlüsseländerungen, Sicherung, Tresor, Schalter |
| `mandari/apps/work/e2e/dienste.py` | Prüfung von Form und Grenzen, Gruppe, Abfragen; Signaturen prüft der Server nicht (das tun die Geräte) |
| `mandari/apps/work/befehle/e2e.py` | Befehle `work.e2e_*` (nur von der Person selbst, `nur_person`) |
| `mandari/apps/work/e2e/views.py` | Abfragen unter `/work/<org>/e2e/` (`status/`, `sync/`, `schluessel/`, `mitglieder/`, `sicherung/`, `sicherung/sitzungen/`, `tresor/`) und die Seite |
| `mandari/apps/work/e2e/signale.py` | Deaktivierung oder Auslauf: Geräte, Einmalschlüssel und wartende Nachrichten entfallen |
| `mandari/frontend/e2e/maschine.ts` | `@matrix-org/matrix-sdk-crypto-wasm`: einrichten, wiederherstellen, verschlüsseln, entschlüsseln, Bestätigung |
| `mandari/frontend/e2e/tresor.ts` | Tresor: `SecretsBundle` mit AES-256-GCM, Schlüssel per HKDF-SHA-256 aus der erzeugten Passphrase (160 Bit) |
| `mandari/frontend/e2e/lokal.ts` | Gerätedaten in `localStorage`, Löschen des Speichers, „gemeinsam genutztes Gerät“ beim Abmelden |
| `mandari/frontend/alpine/e2e.ts` | Komponenten `e2eKommentar`, `e2eKommentarFormular`, `e2eEinrichtung` |

## Befehle

| Befehl | Recht | Zweck |
|---|---|---|
| `work.e2e_device.upload_keys` | Aufgaben anzeigen | Geräteschlüssel, Einmal- und Ersatzschlüssel (`keys/upload`) |
| `work.e2e_device.delete` | Eigenes | eigenes Gerät entfernen |
| `work.e2e_key.claim` | Aufgaben anzeigen | Einmalschlüssel abholen (`keys/claim`), Quittung mit öffentlichen Schlüsseln |
| `work.e2e_identity.upload` | Aufgaben anzeigen | Cross-Signing-Schlüssel und Signaturen |
| `work.e2e_to_device.send` | Aufgaben anzeigen | Olm-Chiffrat und Verifizierungsschritte an Geräte der Gruppe |
| `work.e2e_to_device.acknowledge` | Eigenes | Empfang bestätigen, Nachrichten entfallen |
| `work.e2e_backup.create`, `.store_keys` | Aufgaben anzeigen | Schlüsselsicherung (`m.megolm_backup.v1.curve25519-aes-sha2`) |
| `work.e2e_vault.store` | Aufgaben anzeigen | verschlüsselter Tresor |
| `work.task.add_encrypted_comment` | Aufgaben anzeigen, Zugriff auf die Aufgabe | verschlüsselter Kommentar, Kennung vom Browser |
| `work.organization.configure_encryption` | Organisationseinstellungen bearbeiten | Schalter |

Außer Gerät entfernen und Empfang bestätigen verlangen alle die eingeschaltete Verschlüsselung (sonst 409).
Prüfprotokoll und Quittungen nennen nur Kennungen und Anzahlen; die Quittung von `work.e2e_key.claim` enthält die
abgeholten öffentlichen Einmalschlüssel, damit eine Wiederholung dieselben erhält.

## Folgen für andere Funktionen

- Benachrichtigungen und Mails zu verschlüsselten Kommentaren nennen keinen Text.
- Der Datenexport der Person enthält statt des Texts den Hinweis „Ende-zu-Ende verschlüsselt“.
- Server-Suche und KI erreichen diese Inhalte nicht; KI nur mit Klartext aus dem Browser für eine Anfrage
  (`E2EMaschine.klartextFuerKi`, noch ohne Aufrufer).

## Betrieb

- CSP: `script-src` braucht `'wasm-unsafe-eval'` oder `'unsafe-eval'` (beide stehen in `SECURE_CSP_REPORT_ONLY`;
  die erzwungene Richtlinie des Reverse Proxy erlaubt heute `'unsafe-eval'`).
- Das WebAssembly (`static/dist/assets/matrix_sdk_crypto_wasm_bg-*.wasm`, 4,9 MB, gepackt 1,8 MB) liefert
  WhiteNoise mit `application/wasm` aus; geladen wird es nur auf Seiten mit verschlüsselten Inhalten.
- Tests: `apps/work/tests/test_befehle_e2e.py` (Server), `tests_e2e/test_e2e_kommentare.py` (Browser, echte
  Kryptografie in mehreren Browserkontexten).
