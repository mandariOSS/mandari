# Ende-zu-Ende-Verschlüsselung

Was im Code steht. Entscheidung, Bedrohungsmodell und Abwägung MLS gegen Olm/Megolm:
[ADR Ende-zu-Ende-Verschlüsselung](adr/20261202-ende-zu-ende-verschluesselung.md) (Issue #1697).

## Umfang

- **Inhaltsarten:**
  - Kommentare an Aufgaben (`TaskActivity` vom Typ `comment`): Ist die Verschlüsselung an, nimmt
    `work.task.comment` keinen Klartext an (409), der Browser sendet `work.task.add_encrypted_comment` mit
    Megolm-Chiffrat; `content` bleibt leer, das Chiffrat steht in `TaskActivity.e2e_inhalt`.
  - Kommentare an Dokumenten (`MotionComment`) mit Antworten und der Notiz zu einem Änderungsvorschlag: Mitglieder
    der Gruppe schreiben nur über `work.encrypted_comment.create` (der Editor sendet `e2e=1` an
    `/documents/<id>/comment/`); `work.comment.create` lehnt ihren Klartext ab (409). Vorschlag und markierte Stelle
    bleiben Dokumenttext. Gäste und Mitglieder anderer Organisationen gehören nicht zur Gruppe und kommentieren wie
    bisher. Mitglieder anderer Organisationen (Freigabe ab „Kommentieren“, #582) sehen keine verschlüsselten
    Kommentare (`Motion.comments_for`); ihre Kommentare tragen in der Eigentümerin den Vermerk „Extern · …, nicht
    Ende-zu-Ende verschlüsselt“. Der Editor bekommt je Kommentar `e2e` (Ereignis, Art, Stelle, Autor) und entschlüsselt im Browser
    (`frontend/e2e/kommentare.ts`); die Randspalte zeichnet der Server mit `work/e2e/_kommentar.html`.
  - Diskussion der Sitzungsvorbereitung: Beiträge am TOP (`AgendaItemNote`) und Kommentare an der Vorlage
    (`PaperComment`). Mitglieder der Gruppe schreiben nur über `work.encrypted_agenda_item_note.create` (die Seite
    sendet `e2e: true` an `/meetings/<Sitzung>/notes/<TOP>/`); `work.agenda_item_note.create` und
    `work.paper_comment.create` lehnen ihren Klartext ab (409). Sichtbar ist ein verschlüsselter Beitrag immer für die
    Organisation; „Beratende Gremien“ bietet die Seite dann nicht an. Thread und Live-Verbindung liefern je Beitrag
    `e2e`, der Browser prüft gegen den gewählten TOP bzw. dessen Vorlage. Der Server merkt sich die Stelle beim
    Verschlüsseln (`e2e_ort`); nach dem Umhängen durch eine Neuveröffentlichung im RIS meldet der Thread
    `e2e.umgehaengt` (Abschnitt „Folgen für andere Funktionen“).
- **Schalter je Organisation:** `E2ERaum.aktiv`, gesetzt mit `work.organization.configure_encryption`
  (Organisationseinstellungen bearbeiten). Seite für alle Mitglieder mit „Aufgaben anzeigen“: `/work/<org>/e2e/`.
- **Gruppe:** aktive Mitgliedschaften (keine Gäste) mit einem der Rechte `tasks.view`, `motions.view` oder
  `meetings.prepare` (`dienste.RECHTE_GRUPPE`); Identität je Mitgliedschaft (`@<Mitgliedschaft>:e2e.mandari`), ein
  Raum je Organisation (`!kommentare-<Organisation>:e2e.mandari`). Der Klartext jedes Kommentars nennt Art und
  Stelle (`{"art", "ort", "kommentar", "text"}`), der Browser prüft beides.

## Bausteine

| Ort | Aufgabe |
|---|---|
| `mandari/apps/work/e2e/models.py` | Schlüsseldienst: Geräte, Einmal- und Ersatzschlüssel, Cross-Signing-Schlüssel, Nachrichten an Geräte, Schlüsseländerungen, Sicherung, Tresor, Schalter |
| `mandari/apps/work/e2e/dienste.py` | Prüfung von Form und Grenzen, Gruppe, Abfragen; Signaturen prüft der Server nicht (das tun die Geräte) |
| `mandari/apps/work/befehle/e2e.py` | Befehle `work.e2e_*` (nur von der Person selbst, `nur_person`) |
| `mandari/apps/work/e2e/views.py` | Abfragen unter `/work/<org>/e2e/` (`status/`, `sync/`, `schluessel/`, `mitglieder/`, `sicherung/`, `sicherung/sitzungen/`, `tresor/`) und die Seite |
| `mandari/apps/work/e2e/signale.py` | Deaktivierung oder Auslauf: Geräte, Einmalschlüssel und wartende Nachrichten entfallen |
| `mandari/frontend/e2e/maschine.ts` | `@matrix-org/matrix-sdk-crypto-wasm`: einrichten, wiederherstellen, verschlüsseln, entschlüsseln, Bestätigung |
| `mandari/frontend/e2e/vergleich.ts` | Emoji-Vergleich (SAS, `m.sas.v1`) zweier Mitglieder über Nachrichten an Geräte |
| `mandari/frontend/e2e/tresor.ts` | Tresor: `SecretsBundle` mit AES-256-GCM, Schlüssel per HKDF-SHA-256 aus der erzeugten Passphrase (160 Bit) |
| `mandari/frontend/e2e/huelle.ts` | Zusätzliche Hülle um jede gesicherte Sitzung: AES-256-GCM, Schlüssel per HKDF-SHA-256 aus derselben Passphrase mit eigenem Zweck (#1940, ADR-Nachtrag vom 14.12.2026) |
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
| `work.e2e_backup.create`, `.store_keys` | Aufgaben anzeigen | Schlüsselsicherung (`de.mandari.megolm_backup.v1.a256gcm.curve25519-aes-sha2`: Paket der Bibliothek in einer Hülle aus AES-256-GCM); `.store_keys` mit `require_envelope` stellt eine Sicherung aus der Zeit davor um |
| `work.e2e_vault.store` | Aufgaben anzeigen | verschlüsselter Tresor |
| `work.task.add_encrypted_comment` | Aufgaben anzeigen, Zugriff auf die Aufgabe | verschlüsselter Kommentar, Kennung vom Browser |
| `work.organization.configure_encryption` | Organisationseinstellungen bearbeiten | Schalter |

Neu einrichten und neu kommentieren geht nur bei eingeschalteter Verschlüsselung (sonst 409). Wer schon eine
Identität hat, tauscht auch danach Schlüssel aus und stellt wieder her, damit frühere Kommentare lesbar bleiben.
Prüfprotokoll und Quittungen nennen nur Kennungen und Anzahlen; die Quittung von `work.e2e_key.claim` enthält die
abgeholten öffentlichen Einmalschlüssel, damit eine Wiederholung dieselben erhält.

## Schutzregeln des Servers

- **Frühere Sicherung:** Beim Neueinrichten bleibt als frühere Sicherung die neueste Version mit Sitzungen und dazu
  der Tresor, dessen Passphrase sie öffnet, 30 Tage (`E2ETresor.vorher`, `vorher_bis`) oder bis
  `work.e2e_backup.discard_previous`. Mit der früheren Passphrase liest ein eingerichtetes Gerät die Sitzungen daraus
  ein (Seite „Ende-zu-Ende-Verschlüsselung“), die frühere Identität nicht. Eine Version ohne Sitzungen entfällt beim
  Anlegen der nächsten (sie stammt aus einer Einrichtung, die abbrach oder nie etwas gesichert hat); ohne frühere
  Sicherung bleibt auch kein früherer Tresor. Bricht das Neueinrichten nach dem Anlegen der neuen Sicherung ab,
  bleibt die bisherige 30 Tage ab dem Abbruch, und der nächste Versuch macht ihren Tresor zum früheren (#1943). War
  schon ein früherer Tresor gemerkt, gilt stattdessen dessen Frist weiter (die Seite nennt sie).
- **Abgebrochene Einrichtung (#1943):** Die Statusabfrage nennt `identitaet` und `tresor_veraltet`. Eine Identität
  oder Sicherung ohne Tresor heißt, dass die Einrichtung nicht abgeschlossen wurde. Die Seite fragt dann nach dem
  Passwort des Kontos und beginnt von vorn; der neue Versuch ersetzt, was der abgebrochene hinterlassen hat. Bricht
  ein Neueinrichten ab, liegt der bisherige Tresor noch da: `tresor_veraltet` ist wahr, solange Identität oder
  Sicherung jünger sind als er (die Einrichtung speichert ihn zuletzt). Wiederherstellen lässt sich dann nicht; die
  Seite sagt das und führt zum Neueinrichten.
- **Sicherung mit Hülle (#1940):** Der Browser legt Sicherungen mit dem Verfahren
  `de.mandari.megolm_backup.v1.a256gcm.curve25519-aes-sha2` an; eine solche Sicherung nimmt nur eingehüllte Sitzungen
  an (sonst 409 `huelle-noetig`). Der Server prüft die Form der Hülle (`huelle`, `v`, `iv`, `ciphertext`), öffnen kann
  er sie nicht. Eine eingehüllte Sitzung darf 24 kB groß sein statt 16 kB (Base64 vergrößert das Paket um ein
  Drittel). Eine Sicherung aus der Zeit davor nimmt beides an: Der frühere erste Index gewinnt wie in der
  Matrix-Schnittstelle, bei gleichem Index ersetzt die eingehüllte Sitzung die ohne Hülle, nie umgekehrt. Mit
  `require_envelope` stellt `work.e2e_backup.store_keys` sie um, sobald keine Sitzung ohne Hülle mehr vorliegt (sonst
  409 `huelle-offen`, und aus dem Aufruf bleibt nichts). Die Statusabfrage nennt `sicherung_huelle` und
  `sicherung_ungehuellt`. Das frühere Verfahren nimmt `work.e2e_backup.create` weiter an: Eine Seite, die über das
  Update hinweg offen war, hat die Identität schon hochgeladen, eine Ablehnung ließe die Einrichtung halb fertig
  zurück. Eine solche Sicherung stellt der Browser um wie jede aus der Zeit davor. Ablehnen lässt sich das frühere
  Verfahren frühestens eine Version nach der Hülle.
- **Ersetzen nur mit Passwort:** Eine bestehende Identität, Sicherung oder einen bestehenden Tresor ersetzt nur, wer
  das Passwort des Kontos mitschickt (`password`, sonst 403). Ein neues Gerät und eine neue Identität meldet der
  Server als Sicherheitshinweis auf der Kontoseite und per Mail.
- **Grenzen:** höchstens 20 Geräte je Identität, 1.000 wartende Nachrichten je Gerät (409 `postfach-voll`), 4 Mio.
  Zeichen je Aufruf nach dem Verteilen auf die Geräte, 50.000 gesicherte Sitzungen, 32.000 Zeichen je Schlüssel samt
  Signaturen (höchstens 8 Schlüssel je Unterzeichner). Nicht abgeholte Nachrichten verfallen nach 30 Tagen, Einträge der
  Schlüsseländerungen nach 90.
- **Reihenfolge:** Schlüsseländerungen sperren die Zeile des Schalters bis zum Commit, damit kein Gerät eine Änderung
  überspringt; Geräte und Sicherungen entstehen unter Sperre der Mitgliedschaft.
- **Sichtbarkeit:** Die Bestätigung einer fremden Identität sieht nur, wer bestätigt hat. Wer nicht
  zur Gruppe gehört, hat in Abfragen keine Geräte; Deaktivierte meldet der Abruf als ausgeschieden.

## Browser

- Der Klartext ist `{"text", "art", "ort", "ort_titel", "kommentar", "bezug"}`: Art des Inhalts (`aufgabe`,
  `dokument`, `vorgang`, `notiz`), Kennung des Objekts, in der Sitzungsvorbereitung dessen Bezeichnung (`ort_titel`,
  etwa „Rat, 12.03.2026 – TOP 3: Haushalt“ oder „V/2026/0001: Radweg“), Kennung des Kommentars und die genaue Stelle darin (`bezugFuer` in
  `kommentare.ts`): `antwort_auf` (Kommentar, unter dem eine Antwort steht), `stelle` (Marke im Dokument, vergibt bei
  Verschlüsselung der Browser), `markiert` und `vorschlag` (SHA-256 des markierten Texts bzw. des Vorschlags, Leerraum
  zusammengefasst), `entscheidung` (Position der Fraktion). Der Browser vergleicht alles mit dem, was die Oberfläche
  zeigt; ein Kommentar an fremder Stelle oder mit einem Absender, den die Bibliothek nicht bestätigt
  (`MismatchedSender`, oder anders als das angezeigte Mitglied), wird nicht angezeigt. Ohne angezeigtes Mitglied
  (ehemaliges Mitglied) steht der Vermerk „Absender nicht geprüft“. Das erste Format der Aufgaben
  (`{"aufgabe", "kommentar", "text"}`) liest der Browser weiter.
- Diskussion der Sitzungsvorbereitung: Der Browser schickt die Vorlage mit, an die er den Beitrag bindet (`paper`);
  ordnet der Server den TOP einer anderen Vorlage zu, lehnt er mit 409 ab, statt einen unlesbaren Beitrag zu speichern.
  Entschlüsselte Beiträge hält die Seite im Speicher (die Ersatzabfrage lädt den Thread alle paar Sekunden neu).
- Wer seit dem letzten Senden von diesem Gerät neu mitlesen kann, bestätigt die Person vor dem Senden
  („Trotzdem senden“); bis dahin gehen keine Schlüssel an Neue.
- Abläufe laufen nacheinander, auch über Tabs hinweg (Web Locks); der Abruf holt, bis das Postfach leer ist.
- Schlüsselsicherung mit Hülle (`huelle.ts`): Beim Einrichten und beim Wiederherstellen leitet der Browser den
  Schlüssel der Hülle aus der Passphrase ab und merkt ihn sich auf dem Gerät (`localStorage`, neben dem Zufallswert für
  den Speicher der Bibliothek). Vor dem Hochladen hüllt er jedes Paket der Bibliothek ein, nach dem Abruf nimmt er die
  Hülle ab und übergibt das Paket der Bibliothek. Ein Gerät, das vor der Hülle eingerichtet wurde, zeigt auf der Seite
  „Schlüsselsicherung zusätzlich absichern“: Nach Eingabe der Passphrase (sie gilt als richtig, wenn sie den Tresor
  öffnet) liest es eingehüllte Sitzungen anderer Geräte ein, hüllt alle übrigen gesicherten Sitzungen ein und stellt
  die Sicherung um. Hat ein anderes Gerät der Person schon umgestellt, sichert dieses bis zur Eingabe nichts mehr;
  Lesen und Schreiben von Kommentaren gehen weiter. Darauf weist es nach dem Verschlüsseln eines Kommentars einmal je
  Tab hin, mit der Seite als Ziel der Meldung (`sicherungHinweisen` in `kommentare.ts`, #1943). Ein Gerät stellt nur
  die Sicherung um, die es selbst nutzt (Version
  aus der Bibliothek): Nach einem Neueinrichten auf einem anderen Gerät gehört sein Schlüssel der Hülle noch zur
  früheren Passphrase. Den Schlüssel der Hülle überschreibt ein zweiter offener Tab mit älterem Stand nicht
  (`lokalSchreiben`).
- Einrichten und Wiederherstellen (#1943): Ein neues Gerät steht im Browser „im Aufbau“, an einem eigenen Platz
  (`lokal.ts`), bis der Tresor gespeichert bzw. die Wiederherstellung durch ist. Ein schon eingerichtetes Gerät
  dieses Browsers bleibt bis dahin, wie es ist, und weicht erst dem fertigen. Scheitert vorher ein Schritt (auch:
  falsches Passwort), verwirft der Browser das neue Gerät. Bleibt es zurück (Tab geschlossen), entfernt der nächste
  Versuch es auf dem Server und im Browser. Einrichten und Wiederherstellen laufen je Browser nur in einem Tab (Web
  Locks). Mit dem gespeicherten Tresor steht die Einrichtung: Scheitert danach noch ein Schritt, zeigt die Seite die
  Passphrase trotzdem, und das nächste Öffnen oder Senden holt ihn nach. Bleibt offen, ob der Tresor gespeichert ist
  (keine Antwort, Nachfrage ohne Ergebnis), verwirft der Browser nichts: Die Seite hält den Abschluss, und „Erneut
  versuchen“ führt ihn zu Ende.
- Neue Identität: `work.e2e_identity.upload` nimmt einen anderen Hauptschlüssel nur zusammen mit Selbst- und
  Nutzer-Signierschlüssel an. Die bisherigen hat der alte Hauptschlüssel beglaubigt; an den neuen Zeilen erkennt der
  Server ein Neueinrichten, das vor dem Tresor abbrach (`tresor_veraltet`).
- Bestätigen: per Emoji-Vergleich (`vergleich.ts`) oder nach dem Vergleich der Sicherheitsnummer. Beim
  Emoji-Vergleich öffnen beide die Seite; wer anfragt, schickt `m.key.verification.request` an jedes Gerät der anderen
  Person, das erste Gerät, das annimmt, zählt (die übrigen Anfragen zieht der Browser zurück). Die Anfragende startet
  SAS, die andere Seite nimmt an; nach dem Schlüsseltausch zeigen beide sieben Symbole (deutsche Namen nach dem Index
  der Spezifikation). „Stimmen überein“ sendet den MAC; mit ihm bestätigt die Bibliothek Gerät und Hauptschlüssel der
  anderen Person und lädt die Signatur mit dem eigenen Nutzer-Signierschlüssel hoch. „Stimmen nicht überein“ bricht
  mit `m.mismatched_sas` ab. Der Server sieht nur die Nachrichten des Protokolls (öffentliche Schlüssel, Commitment,
  MAC), nie die Symbole. Die Seite fragt alle sechs Sekunden nach Anfragen, während eines Vergleichs alle 1,5
  Sekunden, und nur, solange sie sichtbar ist.

## Folgen für andere Funktionen

- Benachrichtigungen und Mails zu verschlüsselten Kommentaren nennen keinen Text.
- Der Datenexport der Person enthält statt des Texts den Hinweis „Ende-zu-Ende verschlüsselt“ (Aufgaben und
  Dokumente) und unter `e2e_geraete` die eingerichteten Geräte ohne Schlüssel, auch in der HTML-Fassung.
- Server-Suche und KI erreichen diese Inhalte nicht; KI nur mit Klartext aus dem Browser für eine Anfrage
  (`E2EMaschine.klartextFuerKi`, noch ohne Aufrufer).
- Umhängen nach einer Neuveröffentlichung im RIS (`WORK_RIS_RELINK`): Verschlüsselte Beiträge am TOP bzw. an der
  Vorlage ziehen mit, Chiffrat und `e2e_ort` bleiben. Der Thread meldet `e2e.umgehaengt = {"von": <e2e_ort>}`; der
  Browser zeigt den Beitrag nur, wenn `von` der Stelle im Klartext entspricht und der Klartext eine Bezeichnung
  nennt, und schreibt dazu „Geschrieben zu „<ort_titel>“. Laut mandari nach einer Neuveröffentlichung im RIS hierher
  umgehängt.“ Ohne Meldung, mit einer anderen Stelle oder ohne Bezeichnung bleibt es bei „gehört nicht an diese
  Stelle“. Der Rückweg (`work.risreassignment.revert`) nimmt die Meldung wieder
  weg. Begründung: ADR, Nachtrag vom 05.12.2026.

## Betrieb

- CSP: `script-src` braucht `'wasm-unsafe-eval'` oder `'unsafe-eval'` (ersteres steht in `CSP_RICHTLINIE`,
  der Policy der Anwendung; letzteres erlaubt die des Reverse Proxy, die nur mit `CSP_ERZWINGEN=false` gilt).
- Das WebAssembly (`static/dist/assets/matrix_sdk_crypto_wasm_bg-*.wasm`, 4,9 MB, gepackt 1,8 MB) liefert
  WhiteNoise mit `application/wasm` aus; geladen wird es nur auf Seiten mit verschlüsselten Inhalten.
- Zeitplan `apps.work.schedules.e2e_fruehere_sicherungen_loeschen` (alle `WORK_E2E_CLEANUP_INTERVAL_MINUTES`,
  Standard 360 Minuten): frühere Schlüsselsicherung und früheren Tresor nach dem Neueinrichten nach 30 Tagen löschen,
  auch wenn die Person die Seite nicht mehr öffnet (eine frühere Sicherung ohne früheren Tresor 30 Tage nach dem
  abgebrochenen Neueinrichten); ebenso Nachrichten an Geräte, die seit 30 Tagen niemand abgeholt
  hat (sonst blieben die Olm-Chiffrate eines Geräts, das nie wieder abruft, liegen).
- Tests: `frontend/e2e/test/huelle.test.mjs` (`npm run test:e2e-huelle`, Hülle der Schlüsselsicherung ohne Browser),
  `apps/work/tests/test_befehle_e2e.py`, `test_e2e_antraege.py`, `test_e2e_vorbereitung.py` (Server),
  `tests_e2e/test_e2e_kommentare.py`, `test_e2e_antraege.py`, `test_e2e_vorbereitung.py`, `test_e2e_vergleich.py`
  (Browser, echte Kryptografie in mehreren Browserkontexten).
