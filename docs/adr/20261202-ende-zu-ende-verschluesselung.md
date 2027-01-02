# Ende-zu-Ende-Verschlüsselung in Organisationen: Olm/Megolm aus der Matrix-Krypto, MLS als späterer Weg

- Status: angenommen
- Datum: 2026-12-02
- Issue: #1697 (Welle 0.15)
- Bezug: [Kryptokonzept](../KRYPTOKONZEPT.md) (serverseitige Verschlüsselung mit Mandantenschlüssel),
  #1695 (alle Inhalte einer Organisation serverseitig verschlüsselt), #1696 ([Schlüssel je Person in einem eigenen Tresor](20261202-personenschluessel-tresor.md): Schlüssel auf dem
  Server; dieses ADR betrifft die Schlüssel auf den Geräten),
  [API-first ohne Ausnahme](20261128-api-first-ohne-ausnahme.md),
  [Frontend: CSP in Stufen](20260909-frontend-komponenten-und-build.md)

## Kontext

mandari verschlüsselt Inhalte von Organisationen heute auf dem Server: AES-256-GCM mit einem Schlüssel je
Organisation, der mit dem Hauptschlüssel aus der Umgebung eingepackt ist (Kryptokonzept, Abschnitt 3). Das schützt
gegen eine entwendete Datenbank oder Sicherung, nicht gegen den Betreiber. Wer den Server betreibt, hat den
Hauptschlüssel und kann jeden Inhalt lesen, ebenso jemand, der den laufenden Server übernimmt.

Die Projektleitung möchte (02.12.2026), dass Nachrichten und Kommentare einer Organisation Ende-zu-Ende verschlüsselt
sind, „etwa mit dem Verfahren von Matrix oder Signal“: Lesen können nur die Mitglieder auf ihren Geräten, der Server
speichert und verteilt nur Chiffrat. Einen Chat hat Work nicht. Kommentare gibt es an Aufgaben (`TaskActivity` vom
Typ `comment`, im Klartext gespeichert), an Anträgen (`MotionComment`, mit Textstellen, Änderungsvorschlägen und
KI-Vorschlägen) und an Vorlagen (`PaperComment`, mit der Sichtbarkeit „beratende Gremien“ über die Organisation
hinaus).

Anforderungen aus dem Issue:

1. Gruppen: alle Mitglieder einer Organisation lesen mit, mehrere Geräte je Person.
2. Aufnahme und Austritt: Wer austritt, liest Künftiges nicht mehr; wer neu hinzukommt, liest nicht automatisch
   Früheres.
3. Geräte hinzufügen, prüfen (verifizieren) und entfernen.
4. Wiederherstellung bei verlorenem Gerät über eine Schlüsselsicherung mit Passphrase.
5. Gepflegte, geprüfte Bibliotheken; keine eigene Kryptografie.
6. Der Server speichert und verteilt nur Chiffrat, über die Befehle der Schnittstelle; das Prüfprotokoll enthält
   keinen Inhalt; schaltbar je Organisation.

## Bedrohungsmodell

**Schutzgut** ist der Inhalt der Ende-zu-Ende verschlüsselten Kommentare. Metadaten (wer, wann, an welcher Aufgabe,
Länge des Chiffrats, welche Geräte eine Person hat, wer Mitglied ist) bleiben für den Server sichtbar und sind nicht
Gegenstand dieser Entscheidung.

| Angreifer | Fähigkeit | Ergebnis |
|---|---|---|
| A1 Betreiber, Datenbank- oder Server-Administration (passiv) | liest Datenbank, Sicherungen, Protokolle, Arbeitsspeicher, kennt `ENCRYPTION_MASTER_KEY` | **geschützt**: Auf dem Server liegen nur Chiffrat und öffentliche Schlüssel. Die Schlüsselsicherung ist mit einem Schlüssel aus der Wiederherstellungs-Passphrase verschlüsselt, die der Server nie sieht. |
| A2 Dritte mit einer Kopie der Datenbank oder Sicherung | offline, beliebig viel Zeit | **geschützt** wie A1. Die Passphrase wird erzeugt, nicht gewählt (160 Bit), ein Durchprobieren ist aussichtslos. |
| A3 Betreiber, der aktiv eingreift (bösartiger Server) | ändert Antworten der Schnittstelle, legt Identitäten, Geräte oder Mitglieder an, hält Nachrichten zurück, verschiebt oder verdoppelt Chiffrat, **liefert anderen Code an den Browser aus** | **nur gegenüber bestätigten Identitäten geschützt.** Schlüssel gehen nur an Geräte, die ihre Eigentümerin mit ihrer Identität signiert hat (`identityBasedStrategy`). Eine Identität, die niemand bestätigt hat, übernimmt der Browser beim ersten Kontakt ungeprüft (Vertrauen beim ersten Kontakt); der Server kann für ein Mitglied ohne eingerichtete Identität eine eigene anlegen oder eine unbestätigte austauschen und dann mitlesen. Dagegen hilft nur die Bestätigung (Sicherheitsnummer vergleichen); deshalb gehört sie zur Einrichtung, und die Oberfläche zeigt je Mitglied, ob es bestätigt ist. Eine ausgetauschte Identität zeigt der Browser deutlich an und sendet erst weiter, wenn die Person das quittiert. Ein vom Server untergeschobenes *Mitglied* bekommt Schlüssel; der Browser merkt sich die Liste „Wer mitlesen kann“ und zeigt, wer neu hinzukam. Verschieben oder Verdoppeln fällt auf, weil der Klartext Aufgabe und Kennung des Kommentars enthält (Umhängen nach einer Neuveröffentlichung im RIS und Grenzen beim Verdoppeln: Nachtrag vom 05.12.2026). Nicht geschützt: Eine Web-Anwendung ist nur so vertrauenswürdig wie der Code, den der Server ausliefert; ein Betreiber, der Code ändert, kann Klartext im Browser abgreifen. Abhilfe schaffen nur außerhalb des Servers geprüfter Code (quelloffen, reproduzierbar gebaut) und auf Dauer ein eigener Client (Desktop, App, Browser-Erweiterung mit fester Prüfsumme). |
| A4 ausgetretenes Mitglied, entferntes Gerät | hatte früher Schlüssel | **geschützt für Künftiges:** Wer nicht mehr zur Gruppe gehört, bekommt keine Nachrichten und Schlüssel mehr, die übrigen Geräte wechseln vor der nächsten Nachricht den Gruppenschlüssel. Was das Gerät vorher empfangen hat, bleibt lesbar (unvermeidbar). |
| A5 neues Mitglied | | erhält Schlüssel ab seinem Beitritt, Früheres nicht (`historyVisibility = Joined`, keine Bündel früherer Raumschlüssel). |
| A6 gestohlenes oder verlorenes Gerät, gemeinsam genutzter Rechner | Zugriff auf den Browser-Speicher | **nicht geschützt** für Gespeichertes: Der Schlüssel des Speichers liegt auf derselben Herkunft und verschleiert nur. Gerät über ein anderes Gerät entfernen, danach geschützt wie A4. Wer beim Einrichten „gemeinsam genutztes Gerät“ wählt, dessen Schlüssel löscht der Browser beim Abmelden und entfernt das Gerät. Schutz des Geräts selbst (Anmeldung, Plattenverschlüsselung) liegt bei den Mitgliedern. |
| A7 andere Organisationen derselben Installation | | **geschützt:** Identitäten, Geräte und Nachrichten gelten je Mitgliedschaft und Organisation, Befehle prüfen den Mandanten. |
| A8 Mitglied mit präpariertem Kommentar, fremdes Skript auf derselben Herkunft (XSS) | schleust Markup oder Skript ein | **geschützt, soweit kein Skript läuft:** Entschlüsselter Text erscheint nur als Text (`textContent`, nie `innerHTML`), Größe und Form prüft der Browser. Der Server kann Chiffrat nicht mehr bereinigen, das übernimmt der Browser. Läuft dennoch fremdes Skript auf der Seite (eine XSS-Lücke), kann es über die Bibliothek Klartext und den Gerätespeicher lesen, solange das Gerät nicht entfernt ist. Die CSP erlaubt bis zum CSP-Build von Alpine (#172) noch `'unsafe-eval'`; das ist ein bekanntes Restrisiko. |

Außerhalb des Modells: ein kompromittiertes Endgerät oder eine bösartige Browser-Erweiterung, Verkehrsanalyse,
Zwang gegen Mitglieder.

Innerhalb der Organisation bleibt die Sichtbarkeit einer Aufgabe (privat, geteilt) eine Zugriffsregel des Servers:
Alle Geräte der Organisation besitzen denselben Gruppenschlüssel, der Server liefert den Kommentar einer privaten
Aufgabe aber nur an Beteiligte aus. Ein bösartiger Server (A3) könnte ihn anderen Mitgliedern zeigen, nicht
Außenstehenden. Eigene Gruppen je Sichtbarkeitskreis sind ein späterer Schritt.

## Optionen

### MLS (RFC 9420)

Messaging Layer Security ist der IETF-Standard für Gruppen-Ende-zu-Ende-Verschlüsselung (2023): Baum-Schlüsselaustausch
(TreeKEM) mit Aufwand O(log n) je Änderung, Vorwärtsgeheimnis und Heilung nach Kompromittierung (post-compromise
security) mit jeder Epoche, Aufnahme und Austritt als Commit. Mehrere Geräte sind mehrere Blätter im Baum.

Was mandari dafür bräuchte, und was es im Browser gibt:

- **Bibliothek:** OpenMLS (Rust) hat kein gepflegtes Paket für den Browser; `openmls-wasm` 0.1.0 (Oktober 2025) ist
  eine Beispielanbindung ohne stabile Schnittstelle. `ts-mls` (TypeScript, MIT, 2.0.0) ist jung und ohne
  veröffentlichte Prüfung. Wires `core-crypto` baut auf OpenMLS auf und ist gepflegt, steht aber unter GPL-3.0,
  wiegt rund 9 MB und ist auf Wires Abläufe zugeschnitten.
- **Zustellung:** Der Server muss Commits streng ordnen (genau ein Commit je Epoche); verzweigte Gruppen sind schwer
  zu reparieren.
- **Wiederherstellung und neue Geräte:** MLS sieht keinen Zugang zu früheren Nachrichten vor (ein neues Gerät ist
  ein neues Mitglied ab jetzt). Eine Schlüsselsicherung mit Passphrase gibt es im Standard nicht; sie wäre eine eigene
  Konstruktion.
- **Verifizierung:** MLS verlangt einen Authentifizierungsdienst für die Zugangsdaten (Credentials); Ablauf und
  Oberfläche wären eigene Arbeit.

### Olm/Megolm wie in Matrix (vodozemac)

Olm ist ein Double Ratchet nach Signal für Verbindungen zwischen zwei Geräten. Megolm ist ein Gruppen-Ratchet: Jedes
sendende Gerät hat eine Sitzung, deren Schlüssel es über Olm an alle Geräte der Gruppe verteilt. Aufwand O(Geräte)
je neuer Sitzung, schwächeres Vorwärtsgeheimnis (eine Sitzung lässt sich vorwärts, nicht rückwärts ableiten) und
Heilung nur durch Sitzungswechsel.

- **Bibliothek:** `@matrix-org/matrix-sdk-crypto-wasm` (Apache-2.0, 19.1.0 vom 02.12.2026), gepflegt von der
  Matrix.org Foundation und Element, im Einsatz in Element Web. Kern ist `matrix-sdk-crypto` aus `matrix-rust-sdk`
  mit vodozemac. Geprüft (Least Authority, 2022) ist nur vodozemac, also Olm und Megolm. Cross-Signing,
  Verteilstrategien, Sicherung und Absenderprüfung liegen in `matrix-sdk-crypto`, das nicht als Ganzes geprüft ist,
  aber öffentlich gepflegt wird und Sicherheitsmeldungen veröffentlicht (etwa CVE-2025-48937, Absenderfälschung
  durch Server-Administration, behoben in 0.11.1). WebAssembly mit 4,9 MB, gepackt 1,8 MB.
- **Was sie mitbringt:** Gerätelisten und Gerätekennungen, Cross-Signing (Hauptschlüssel, Selbst- und
  Nutzer-Signierschlüssel), Verifizierung (Vergleich von Emojis, QR-Code, manuell), Sitzungswechsel bei Austritt
  oder entferntem Gerät, Weitergabe nur an signierte Geräte, Schlüsselsicherung auf dem Server
  (`m.megolm_backup.v1.curve25519-aes-sha2`, eingepackt mit einem öffentlichen Schlüssel), Ex- und Import von
  Sitzungen und der Geheimnisse einer Identität (`exportSecretsBundle`), Schutzstatus je entschlüsselter Nachricht
  (`shieldState`). Einen Schutz gegen erneut eingespielte oder verschobene Nachrichten bringt sie nicht mit; den
  übernimmt mandari über den Inhalt (Abschnitt „Abbildung“).
- **Was mandari bauen muss:** einen kleinen Schlüsseldienst nach den Formaten der Matrix-Schnittstelle (Schlüssel
  hochladen, abfragen, Einmalschlüssel abholen, Nachrichten an Geräte, Sicherung). Inhalt und Prüfung der
  Kryptografie bleiben in der Bibliothek.

### Verworfen

- **Eigene Konstruktion mit WebCrypto** (etwa ein Gruppenschlüssel je Organisation, mit RSA/ECDH an Geräte
  verteilt): eigene Kryptografie, ohne Ratchet, Verifizierung und geprüfte Wiederherstellung. Verworfen.
- **Echter Matrix-Server** (Synapse) mit Matrix-Konten für jedes Mitglied: zweite Kontenwelt, Rechte und
  Mandantentrennung doppelt, Inhalte außerhalb der Befehle von mandari. Verworfen; der Schlüsseldienst übernimmt nur
  die Formate.
- **Signal-Protokoll (libsignal)**: für den Browser nicht vorgesehen (Lizenz AGPL, Anbindung nur für Node/Electron),
  Gruppen über paarweise Verteilung. Verworfen.

## Entscheidung

**mandari verschlüsselt Ende-zu-Ende mit Olm/Megolm aus `@matrix-org/matrix-sdk-crypto-wasm`.** Die
Kriterien „gepflegt, geprüft, keine eigene Kryptografie“ erfüllt heute nur diese Bibliothek: Sie bringt mehrere
Geräte, Verifizierung, Sitzungswechsel bei Austritt und eine standardisierte Schlüsselsicherung mit. Für MLS fehlen
im Browser eine gepflegte, geprüfte Bibliothek und genormte Wege für Wiederherstellung und neue Geräte; diese Wege
selbst zu bauen hieße eigene Kryptografie.

**Die Version ist fest gepinnt** (`package-lock.json`); Dependabot meldet neue Versionen, Sicherheitsmeldungen
(GitHub, RustSec) zur Bibliothek werden binnen einer Woche eingespielt.

**MLS bleibt der spätere Weg.** Jeder gespeicherte Inhalt nennt sein Verfahren (`algorithm`, heute
`m.megolm.v1.aes-sha2`), der Browser kapselt die Bibliothek hinter wenigen Funktionen (verschlüsseln, entschlüsseln,
Geräte). Neu bewertet wird, sobald (a) eine gepflegte, geprüfte MLS-Bibliothek für den Browser mit stabiler
Schnittstelle vorliegt und (b) Matrix oder MIMI genormte Wege für mehrere Geräte und Wiederherstellung unter MLS
haben. Ein Wechsel betrifft dann Browser-Modul und Schlüsseldienst; gespeicherte Megolm-Inhalte bleiben lesbar,
solange Megolm-Sicherung und Tresor für sie weiterlaufen.

### Abbildung auf mandari

- **Identität je Mitgliedschaft.** Eine Person hat in jeder Organisation eine eigene Krypto-Identität mit eigener
  Kennung `@<Mitgliedschaft>:e2e.mandari`. Das hält Mandanten getrennt (A7), macht Austritt zu einem Löschen aller
  Schlüssel der Mitgliedschaft und lässt jede Organisation selbst schalten. Wer in zwei Organisationen ist, richtet
  zwei Identitäten ein. Das ist eine bewusste Entscheidung (Projektleitung, 03.12.2026). Später möglich ist **eine
  Identität je Konto** für alle Organisationen der Person: eine Passphrase, ein Satz Geräte, eine Bestätigung je
  Person. Dafür bräuchte der Schlüsseldienst einen Bereich außerhalb der Organisationen (das Konto), und Abfragen
  von Geräten müssten trotzdem auf die gemeinsamen Gruppen beschränkt bleiben, damit eine Organisation nicht sieht, in
  welchen anderen eine Person ist. Neu bewertet wird, sobald Mehrfachmitgliedschaften häufig werden.
- **Gruppe = Organisation.** Ein Megolm-Raum je Organisation (`!kommentare-<Organisation>:e2e.mandari`) für alle
  Ende-zu-Ende verschlüsselten Inhaltsarten. Mitglieder des Raums sind die aktiven Mitgliedschaften (keine Gäste) mit
  einem der Rechte der Inhaltsarten (Aufgaben anzeigen, Anträge anzeigen, Sitzungen vorbereiten) und einer
  eingerichteten Identität; der Browser zeigt sie als „Wer mitlesen kann“. Gäste und Mitglieder anderer
  Organisationen, mit denen ein Dokument geteilt ist, gehören nicht dazu: Sie lesen verschlüsselte Kommentare nicht und
  kommentieren wie bisher, ihre Beiträge sind als „nicht Ende-zu-Ende verschlüsselt“ gekennzeichnet.
- **Geräte.** Jedes Gerät (Browser-Profil) erzeugt seine Schlüssel selbst und lädt nur öffentliche Schlüssel hoch.
  Das erste Gerät erzeugt die Cross-Signing-Schlüssel; jedes weitere Gerät signiert sich mit dem
  Selbst-Signierschlüssel aus dem Tresor. Schlüssel werden nur an Geräte verteilt, die ihre Eigentümerin signiert hat
  (`EncryptionSettings.sharingStrategy = CollectStrategy.identityBasedStrategy()`, ausdrücklich gesetzt, ebenso
  `historyVisibility = Joined`). Ein Gerät entfernen kann die Person selbst; der Server löscht dann seine Schlüssel
  und wartenden Nachrichten, die übrigen Geräte fragen neu ab und wechseln den Gruppenschlüssel.
- **Verifizierung.** Jede Identität hat eine Sicherheitsnummer (Fingerabdruck des Cross-Signing-Hauptschlüssels).
  Zwei Mitglieder vergleichen sie außerhalb von mandari (persönlich, Telefon) und bestätigen sie; der Browser
  signiert die fremde Identität dann mit dem eigenen Nutzer-Signierschlüssel. Die Einrichtung führt zur Bestätigung
  hin, die Liste der Mitglieder zeigt, wer bestätigt ist. Ändert sich eine *unbestätigte* Identität
  (`identityNeedsUserApproval`), sendet der Browser erst nach Quittung (`pinCurrentMasterKey`) weiter. Ändert sich eine
  *bestätigte* Identität, bricht das Verteilen der Schlüssel ab (`VerifiedUserChangedIdentity`): Wer sie bestätigt
  hatte, kann erst wieder kommentieren, wenn er die neue Identität bestätigt oder die Bestätigung zurückzieht
  (`withdrawVerification`); die Oberfläche bietet beides an. Der interaktive Abgleich per Emoji folgt später.
- **Inhalt gebunden an Aufgabe und Kommentar.** Der Browser erzeugt die Kennung des Kommentars selbst und
  verschlüsselt `{"aufgabe": …, "kommentar": …, "text": …}`. Beim Entschlüsseln prüft er beide Kennungen gegen die
  Stelle, an der der Kommentar steht; ein vom Server verschobener oder verdoppelter Kommentar wird nicht angezeigt.
  Autor und Echtheit zeigt der Browser aus dem Ergebnis der Entschlüsselung (`sender`, `shieldState`), nicht aus den
  Angaben des Servers. Kommentare aus wiederhergestellten Sitzungen kennzeichnet er als „Echtheit nicht gesichert“
  (die Sicherung ist nicht authentifiziert, `AuthenticityNotGuaranteed`).
- **Aufnahme und Austritt.** Neue Mitglieder erhalten die laufende Sitzung ab dem aktuellen Stand, also nur
  Künftiges. Wer aus der Gruppe fällt (Mitgliedschaft deaktiviert, im Auslauf oder entfernt, oder `tasks.view`
  entzogen), erscheint nicht mehr in der Gruppe; die übrigen Geräte stellen beim nächsten Senden fest, dass ein
  Empfänger fehlt, und beginnen eine neue Sitzung. Bei Deaktivierung und Auslauf löscht der Server zusätzlich die
  Geräte, Einmalschlüssel und wartenden Nachrichten; Identität, Sicherung und Tresor bleiben, damit eine
  Reaktivierung oder eine nur vorübergehend entzogene Berechtigung nicht alle früheren Inhalte zerstört. Endgültig
  entfallen sie mit dem Entfernen der Mitgliedschaft. Zusätzlich wechselt die Sitzung nach 100 Nachrichten oder
  einer Woche.
- **Schlüsselsicherung und Wiederherstellung.** Zwei Teile, beide ohne Klartext auf dem Server:
  1. *Sicherung der Sitzungen* nach `m.megolm_backup.v1.curve25519-aes-sha2`: Jedes Gerät lädt seine
     Megolm-Sitzungen mit dem öffentlichen Sicherungsschlüssel verschlüsselt hoch (Bibliothek). Lesen kann sie nur,
     wer den privaten Sicherungsschlüssel hat. Den öffentlichen Schlüssel leitet der Browser immer aus dem privaten
     im Tresor ab (`BackupDecryptionKey.megolmV1PublicKey`) und vergleicht ihn mit der Angabe des Servers; einen vom
     Server genannten Schlüssel allein übernimmt er nie (sonst setzte A3 einen eigenen ein und bekäme alle
     Sitzungen).
  2. *Tresor*: die Geheimnisse der Identität als `SecretsBundle` der Bibliothek (`exportSecretsBundle`: die drei
     privaten Cross-Signing-Schlüssel, privater Sicherungsschlüssel und dessen Version), im Browser verschlüsselt mit
     AES-256-GCM aus WebCrypto, mit zufälligem 96-Bit-IV bei jedem Schreiben und Organisation, Mitgliedschaft, Zweck
     und Formatversion als authentifizierte Zusatzdaten. Den Schlüssel leitet HKDF-SHA-256 (16 Byte Salz) aus der
     **Wiederherstellungs-Passphrase** ab. Die Passphrase erzeugt mandari beim Einrichten (32 Zeichen aus einem
     Alphabet von 32, 160 Bit Zufall, in Gruppen zu vier) und zeigt sie einmal an; die Person bewahrt sie auf
     (Passwortverwalter, Ausdruck). Bei 160 Bit Zufall bringt eine absichtlich langsame Ableitung (PBKDF2, Argon2)
     keinen Schutz, nur Wartezeit auf schwachen Geräten. Eine selbst gewählte Passphrase gibt es deshalb bewusst
     nicht: Der Tresor liegt beim Betreiber (A1), gegen den er schützen soll, und eine gewählte Passphrase bräuchte
     Argon2id. Die Bauweise (Schlüsselableitung, dann AEAD) ist genormt (NIST SP 800-56C, SP 800-38D), die
     Bausteine kommen aus WebCrypto des Browsers; anders als `m.secret_storage` von Matrix (PBKDF2-SHA-512, AES-CTR
     mit HMAC) bindet AES-GCM mit Zusatzdaten den Tresor an Mitgliedschaft und Zweck. Dass der Server nach einem
     Neuanlegen einen alten Tresor ausliefert, lässt sich nicht verhindern; der Browser erkennt es daran, dass der
     Hauptschlüssel im Tresor nicht zur veröffentlichten Identität passt.
  Ein neues Gerät stellt mit der Passphrase Cross-Signing und Sicherungsschlüssel wieder her, signiert sich selbst
  und lädt die gesicherten Sitzungen. **Sind alle Geräte und die Passphrase verloren, sind die verschlüsselten
  Inhalte verloren**; die Person kann eine neue Identität anlegen und liest ab dann mit.
- **Speicher im Browser.** Die Bibliothek legt Schlüssel und Sitzungen in IndexedDB ab, verschlüsselt mit einem
  Zufallswert des Geräts. Das schützt nicht gegen Zugriff auf das Browser-Profil (A6). Abmelden lässt die Schlüssel
  auf dem Gerät, außer bei einem „gemeinsam genutzten Gerät“; „Dieses Gerät entfernen“ löscht sie immer.
- **Sichtbar bleibt:** Nur der Text des Kommentars ist Ende-zu-Ende verschlüsselt. Titel und Beschreibung der
  Aufgabe, Autor, Zeit und die Tatsache, dass kommentiert wurde, sieht der Server weiterhin; die Oberfläche sagt
  das am Eingabefeld.

### Schnittstelle: Befehle transportieren Chiffrat

Jede Änderung ist ein Befehl beim Eigentümer `apps.work` (API-first), mit Vertrag unter `hub/contracts/schemas/`:

| Befehl | Zweck |
|---|---|
| `work.e2e_device.upload_keys` | Geräteschlüssel, Einmal- und Ersatzschlüssel hochladen (nur öffentliche Schlüssel) |
| `work.e2e_device.delete` | eigenes Gerät entfernen |
| `work.e2e_key.claim` | Einmalschlüssel anderer Geräte abholen (Quittung mit den öffentlichen Schlüsseln) |
| `work.e2e_identity.upload` | öffentliche Cross-Signing-Schlüssel und Signaturen |
| `work.e2e_to_device.send`, `.acknowledge` | Olm-verschlüsselte Nachrichten an Geräte (Schlüsselverteilung, Verifizierung) und deren Empfang |
| `work.e2e_backup.create`, `.store_keys` | Sicherungsversion und eingepackte Sitzungen |
| `work.e2e_vault.store` | verschlüsselter Tresor |
| `work.task.add_encrypted_comment` | Kommentar zur Aufgabe als Megolm-Chiffrat |
| `work.organization.configure_encryption` | Ende-zu-Ende-Verschlüsselung der Kommentare an- oder ausschalten (Verwaltung) |

Alle Befehle des Schlüsseldienstes nimmt mandari nur von der Person selbst an (`nur_person`), nie über das
Access-Token einer Anwendung: Eine Anwendung, die ein Gerät anmelden dürfte, könnte mitlesen.

Gelesen wird über Abfragen von Work unter `/work/<Organisation>/e2e/…` (Geräte und Schlüssel, wartende Nachrichten,
Mitglieder des Raums, Sicherung, Tresor), bis die Abfrage-Schicht der Schnittstelle (#1588) sie übernimmt. Das
Prüfprotokoll nennt nur Kennungen (Aufgabe, Kommentar, Gerät), nie Chiffrat oder Schlüssel.

Ist die Verschlüsselung an, lehnt `work.task.comment` Klartext ab (409); der Server kann einen verschlüsselten
Kommentar nicht lesen und prüft nur Form und Größe. Schon gespeicherte Kommentare im Klartext bleiben, wie sie sind.

### KI und Suche über verschlüsselte Inhalte

Vorgabe der Projektleitung (02.12.2026): Wo mandari KI anbietet, bekommt sie die Daten unverschlüsselt. Für
Ende-zu-Ende verschlüsselte Inhalte gilt deshalb:

- **KI nur auf ausdrückliche Aktion der Person.** Der Browser entschlüsselt die betroffenen Inhalte und schickt den
  Klartext mit genau **einer** Anfrage an die KI-Schnittstelle von mandari (dieselbe wie für andere KI-Funktionen,
  gleiche Anbieter-Regeln nach `KI_ERLAUBTE_HOSTS`). Der Server reicht ihn an den Anbieter weiter und gibt die
  Antwort zurück. Er **speichert ihn nicht**, schreibt ihn in kein Protokoll, keine Warteschlange und kein Journal,
  und hält ihn nur für die Dauer der Anfrage im Speicher. Das Ergebnis der KI landet wieder beim Browser; soll es
  gespeichert werden (etwa als Kommentar), verschlüsselt der Browser es vor dem Speichern wie jeden anderen Inhalt.
- **Hinweis in der Oberfläche** vor dem Absenden: Für diese Anfrage verlassen die Inhalte die
  Ende-zu-Ende-Verschlüsselung und gehen an Server und KI-Anbieter. Die Person bestätigt das mit der Aktion selbst
  („Mit KI …“); im Hintergrund oder automatisch geht nichts an die KI.
- **Bedrohungsmodell:** Für die Dauer der Anfrage sieht der Server den Klartext. Gegen einen passiven Betreiber
  (A1) bleibt der gespeicherte Bestand geschützt, ein aktiv eingreifender Betreiber (A3) könnte die Anfrage
  mitschneiden. Das ist der bewusste Preis der KI-Funktion und steht so im Hinweis.
- **Suche** über Ende-zu-Ende-Inhalte macht der Browser selbst über das, was er entschlüsselt hat (#1698, Spur
  „work-suche“); der Suchindex des Servers enthält sie nicht.

Für Aufgabenkommentare gibt es heute keine KI-Funktion. Der Weg ist im Browser-Modul vorgesehen
(`klartextFuerKi`: entschlüsselt die Kommentare einer Aufgabe und gibt sie nur an den Aufrufer zurück, der sie
unmittelbar mit der Anfrage sendet); die erste KI-Funktion für verschlüsselte Inhalte nutzt ihn.

### Was verschlüsselt wird

Schaltbar je Organisation, Standard aus. Reihenfolge nach Nutzen und Aufwand (Stand 03.12.2026):

1. **Kommentare an Aufgaben** (`TaskActivity`, Typ `comment`), umgesetzt in 0.15.
2. **Kommentare an Dokumenten (Anträgen)** (`MotionComment`) mit Antworten und der Notiz zu einem
   Änderungsvorschlag, 0.15. Der Vorschlag selbst bleibt lesbar: Er ändert den Dokumenttext, und der ist
   Sache der serverseitigen Verschlüsselung (#1695). Markierte Textstellen bleiben ebenso Dokumenttext.
3. **Diskussion der Sitzungsvorbereitung**: Kommentare an Vorlagen (`PaperComment`) und die Notizen der
   Organisation im selben Thread (`AgendaItemNote`), 0.15. „Alle beratenden Gremien“ verlässt die Organisation und
   bleibt für Ende-zu-Ende-Inhalte gesperrt, bis es eine Gruppe über Organisationen hinweg gibt.
4. **Private Notizen zu Tagesordnungspunkten** (`AgendaPrivateNote`): nur für die eigene Person, also nur die eigenen
   Geräte als Gruppe; hoher Nutzen, wenig Aufwand. Nächster Zug.
5. **Redebeiträge** (`AgendaSpeechNote`) und **Begründungen der Positionen** (`AgendaItemPosition`): Positionen
   fließen in Zusammenfassung, Fraktionssitzung und Exporte, die der Server erzeugt; verschlüsselt ginge das nur im
   Browser. Nach Abwägung je Ausgabe.
6. **Notizen der laufenden Fraktionssitzung** (`FactionNotesState`) und **Dokumente selbst**: gemeinsames Bearbeiten
   in Echtzeit (Yjs) braucht verschlüsselte Aktualisierungen statt eines Zustands auf dem Server, Protokoll und PDF
   entstehen heute auf dem Server. Größter Umbau, eigenes Epic.
7. Ein Nachrichtenbereich der Organisation, falls er kommt, von Anfang an Ende-zu-Ende.

## Folgen

**Für Ende-zu-Ende verschlüsselte Inhalte entfällt auf dem Server:**

- **Suche:** keine Volltextsuche im Index. Stattdessen sucht der Browser in dem, was er entschlüsselt hat (#1698).
- **KI-Funktionen im Hintergrund:** keine automatische Zusammenfassung, kein Vorschlag aus gespeicherten Inhalten.
  KI gibt es nur auf ausdrückliche Aktion, mit Klartext aus dem Browser für genau eine Anfrage (Abschnitt „KI und
  Suche“).
- **Mails und Benachrichtigungen:** ohne Inhalt („Neuer verschlüsselter Kommentar an Aufgabe …“), mit Link.
- **Datenauskunft und Export:** enthalten Kennung, Zeit und den Hinweis „Ende-zu-Ende verschlüsselt“, nicht den
  Text. Die Person kann ihn im Browser lesen.
- **Unterstützung:** Der Support kann Inhalte nicht einsehen und nicht wiederherstellen.

**Positiv**

- Der Betreiber (auch mandari selbst) und jede Kopie der Datenbank kann diese Inhalte nicht lesen (A1, A2).
- Bewährte, gepflegte Kryptografie statt eigener; Verifizierung, Sitzungswechsel und Sicherung kommen aus der
  Bibliothek.
- Der Weg zu MLS bleibt offen, ohne gespeicherte Inhalte umzuschreiben.

**Negativ**

- Gegen einen Betreiber, der den ausgelieferten Code ändert (A3), schützt eine Web-Anwendung nicht vollständig.
- Megolm hat schwächeres Vorwärtsgeheimnis und heilt erst mit dem nächsten Sitzungswechsel; MLS wäre hier besser.
- 1,8 MB WebAssembly beim ersten Öffnen einer Seite mit verschlüsselten Inhalten (danach aus dem Cache). Geladen
  wird es nur dort, nicht auf jeder Seite.
- Bedienung: Einrichten, Passphrase aufbewahren, neue Geräte wiederherstellen. Wer die Passphrase verliert und kein
  Gerät mehr hat, verliert den Zugang zu früheren Inhalten.
- Mitglieder ohne eingerichtete Identität lesen Kommentare nicht, die vor ihrer Einrichtung geschrieben wurden.

**CSP.** WebAssembly übersetzen verlangt `'wasm-unsafe-eval'` in `script-src` (oder `'unsafe-eval'`). Heute steht
dort ohnehin `'unsafe-eval'` für Alpine (#172). Die Richtlinie nennt zusätzlich `'wasm-unsafe-eval'`, damit
WebAssembly weiter läuft, wenn `'unsafe-eval'` mit dem CSP-Build von Alpine wegfällt. `'wasm-unsafe-eval'` erlaubt
nur das Übersetzen von WebAssembly-Modulen, kein `eval` von JavaScript; das Modul kommt wie alle Skripte nur von
der eigenen Herkunft (`'self'`, Dateiname mit Prüfsumme aus dem Vite-Build).

**Kryptokonzept.** Das Kryptokonzept beschreibt die serverseitige Verschlüsselung. Ende-zu-Ende-Chiffrat ist ein
eigener Fall: Der Server hat keinen Schlüssel dazu und verschlüsselt es nicht noch einmal. Beim Inventar aus #1695
steht es als „Ende-zu-Ende verschlüsselt im Browser“; Kennungen, Zeiten und öffentliche Schlüssel bleiben dort
begründet unverschlüsselt.

## Prüfung (Fitnessfunktion)

- Servertests: Bei eingeschalteter Verschlüsselung lehnt der Befehl Klartext ab; gespeichert wird nur Chiffrat;
  Befehle und Abfragen des Schlüsseldienstes erreichen nur Geräte der eigenen Organisation; Austritt löscht Geräte
  und Schlüssel der Mitgliedschaft; das Prüfprotokoll enthält weder Chiffrat noch Schlüssel.
- Browsertests (Playwright): zwei Mitglieder schreiben und lesen verschlüsselt, die Datenbank enthält den Text nicht;
  ein an eine andere Aufgabe verschobenes Chiffrat zeigt der Browser nicht an;
  ein neues Gerät liest frühere Kommentare nach der Wiederherstellung mit der Passphrase; nach dem Austritt eines
  Mitglieds beginnt eine neue Megolm-Sitzung.

## Nachtrag 05.12.2026: Umhängen nach einer Neuveröffentlichung im RIS

**Kontext.** Veröffentlicht ein RIS eine Sitzung, einen TOP oder eine Vorlage unter neuer Kennung neu, hängt der
Abgleich (`apps/work/ris/verknuepfungen.py`, `WORK_RIS_RELINK`, #547 und #868) die Arbeitsdaten der Organisation an
den eindeutigen Nachfolger, darunter die Beiträge am TOP (`AgendaItemNote`) und die Kommentare an der Vorlage
(`PaperComment`). Er ändert nur den Fremdschlüssel. Der Klartext eines verschlüsselten Beitrags nennt aber die Stelle,
an der er geschrieben wurde (`art`, `ort`). Der Browser vergleicht sie mit der Stelle, an der er den Beitrag zeigt, und
verwarf umgehängte Beiträge mit „gehört nicht an diese Stelle“. Genau diese Prüfung schützt gegen einen Server, der
Beiträge verschiebt (A3).

**Optionen.**

1. *Verschlüsselte Beiträge nicht umhängen.* Sie blieben am gelöschten TOP und wären für die Organisation praktisch
   verloren. Das widerspricht #547 (bei einer Neuveröffentlichung geht nichts verloren).
2. *Im Browser neu verschlüsseln*, sobald ein berechtigtes Mitglied den Nachfolger öffnet. Verschlüsselt ein anderes
   Mitglied neu, ist es danach der Absender. Die Prüfung des Absenders gegen den angezeigten Autor fiele weg, oder der
   Browser müsste diesem Mitglied glauben, wer den Beitrag ursprünglich geschrieben hat. Ohne diesen Verlust kann nur
   die Autorin selbst neu verschlüsseln. Beiträge ehemaliger Mitglieder blieben dann für immer unlesbar, alle anderen
   bis zum nächsten Besuch der Autorin. Vor allem weiß das Gerät beim Neuverschlüsseln auch nur, was der Server sagt,
   und es löscht den Beleg: Ein vom Server verschobener Beitrag sähe danach aus, als wäre er dort geschrieben worden.
   Der Server bekäme ein Werkzeug, Verschiebungen reinzuwaschen.
3. *Bindung mitführen, Umhängen sichtbar machen.* Das Chiffrat bleibt unverändert und nennt weiter die ursprüngliche
   Stelle. Der Server merkt sich beim Speichern, woran der Browser gebunden hat, und meldet nach dem Umhängen, von wo
   der Beitrag kam. Der Browser zeigt den Beitrag nur, wenn diese Meldung genau zur Stelle im Klartext passt, und
   schreibt dann dazu, wozu er geschrieben wurde. Die Bezeichnung dafür stammt aus dem Klartext.

**Entscheidung: Option 3.**

- Beim Verschlüsseln nimmt der Browser die Bezeichnung der Stelle in den Klartext auf (`ort_titel`, höchstens 300
  Zeichen). Beim TOP mit Gremium und Datum der Sitzung („Rat, 12.03.2026 – TOP 3: Haushalt“), denn Punkte wie
  „Mitteilungen der Verwaltung“ heißen in jeder Sitzung gleich; bei der Vorlage mit Aktenzeichen („V/2026/0001:
  Radweg“).
- Der Server speichert bei `AgendaItemNote` und `PaperComment` die Kennung von TOP bzw. Vorlage beim Verschlüsseln
  (`e2e_ort`, Migration `work.0117`). Der Abgleich ändert nur den Fremdschlüssel, nie `e2e_ort` und nie das Chiffrat.
  Der Rückweg (`work.risreassignment.revert`, `ris_neuzuordnung_zurueckdrehen`) setzt den Fremdschlüssel zurück, die
  Meldung entfällt.
- Weicht der Fremdschlüssel von `e2e_ort` ab, liefert der Thread `e2e.umgehaengt = {"von": <e2e_ort>}`.
- Der Browser nimmt eine andere Stelle als die angezeigte nur an, wenn (a) die Art `notiz` oder `vorgang` ist
  (Aufgaben und Dokumente ziehen nie um), (b) der Server ein Umhängen meldet und (c) dessen `von` gleich der Stelle im
  Klartext ist und (d) der Klartext eine Bezeichnung nennt. Alle übrigen Prüfungen bleiben: Art, Kennung des
  Beitrags, genaue Stelle (`bezug`), Absender. Am Beitrag steht dann „Geschrieben zu „<Bezeichnung>“. Laut mandari nach
  einer Neuveröffentlichung im RIS hierher umgehängt.“ Der erste Satz stammt aus dem Klartext, der zweite ist die
  Angabe des Servers und so formuliert. Ohne Bezeichnung (Beiträge aus Testinstallationen vor diesem Nachtrag; in
  Produktion kommt die verschlüsselte Vorbereitung erst mit ihm) nimmt der Browser einen umgehängten Beitrag nicht an.

**Was der Schutz gegen Verschieben jetzt leistet.** Unbemerkt verschieben kann der Server weiterhin nicht: Ohne
Meldung oder mit einer Meldung, die nicht zum Klartext passt, zeigt der Browser „gehört nicht an diese Stelle“. Mit
passender Meldung kann ein bösartiger Server (A3) einen Beitrag an einen anderen TOP bzw. eine andere Vorlage setzen,
aber nur sichtbar: Jede Leserin sieht, wozu der Beitrag geschrieben wurde, und diese Angabe stammt vom Gerät der
Autorin, nicht vom Server. Das ist schwächer als vorher, wo der Beitrag gar nicht erschien, und bewusst so gewählt:
Eine Verschiebung bleibt erkennbar und belegbar, und bei einer Neuveröffentlichung geht nichts verloren. Verdoppeln
verhindert der Klartext gegen einen bösartigen Server nicht: Er kann dasselbe Chiffrat schon bisher mehrfach
ausliefern, und jetzt kann derselbe Beitrag zusätzlich an einer anderen Stelle erscheinen, dort aber immer mit
Herkunftszeile.

**Nicht umgesetzt:** eine Bestätigung durch die Autorin („gehört hierher“), die die Herkunftszeile ersetzen würde.
Sie bräuchte einen eigenen Befehl und ersetzte den Beleg der ursprünglichen Stelle. Neu bewertet, falls die
Herkunftszeile im Betrieb stört.

**Prüfung.** Servertests: Die Stelle beim Verschlüsseln bleibt beim echten Abgleich und beim Rückweg stehen, der
Thread meldet das Umhängen (`apps/work/tests/test_e2e_vorbereitung.py`,
`apps/work/ris/tests/test_neuveroeffentlichung.py`). Browsertest (`tests_e2e/test_e2e_vorbereitung.py`): Der
umgehängte Beitrag erscheint mit Herkunft; verschweigt der Server die Herkunft oder nennt eine andere, erscheint er
nicht.

## Nachtrag 14.12.2026: Zusätzliche Hülle um die Schlüsselsicherung (Post-Quanten)

**Kontext.** Issue #1940, Stufe 2 im Fahrplan des [Kryptokonzepts](../KRYPTOKONZEPT.md) (Abschnitt 9.4, #1924). Die
Inhalte selbst sind mit Megolm symmetrisch verschlüsselt (AES-256, HMAC-SHA-256) und halten auch einem Quantenrechner
stand. Zwei Stellen der Schicht hängen an Curve25519 und damit nicht:

1. **Schlüsselsicherung** (`m.megolm_backup.v1.curve25519-aes-sha2`): Jede Megolm-Sitzung ist an den öffentlichen
   Sicherungsschlüssel eingepackt, und der steht daneben auf dem Server. Die Sicherung liegt dauerhaft dort, also in
   jeder Kopie der Datenbank und in jeder Sicherung des Betreibers. Wer eine Kopie hat (A1, A2), errechnet mit einem
   Quantenrechner aus dem öffentlichen Schlüssel den privaten und liest alle gesicherten Inhalte.
2. **Verteilung der Sitzungsschlüssel zwischen Geräten** (Olm): Diese Nachrichten liegen nur auf dem Server, bis das
   Gerät sie abgeholt hat, und in den Sicherungen des Betreibers aus dieser Zeit. Was nach 30 Tagen noch wartet,
   löscht der nächste Lauf des Zeitplans (Standard alle sechs Stunden; fällt er aus, entsprechend später).

Der Tresor ist nicht betroffen (AES-256-GCM, Schlüssel aus 160 Bit Zufall). Die Bibliothek kennt noch kein
Post-Quanten-Verfahren: Für Olm ist keines spezifiziert, und die Schlüsselsicherung der Matrix-Schnittstelle kennt nur
das Verfahren mit Curve25519.

**Optionen für die Schlüsselsicherung.**

1. *Auf die Bibliothek warten.* Bis dahin wächst der Bestand, der später lesbar wird. Verworfen.
2. *Eigenes Format statt des Pakets der Bibliothek:* Sitzungen exportieren und selbst verschlüsseln. Das ersetzt
   Code der Bibliothek (Auswahl, Export und Import der Sitzungen, Merker „gesichert“) durch eigenen. Verworfen.
3. *Zweite Hülle um das Paket der Bibliothek.* Die Bibliothek packt ein und aus wie bisher. Bevor ein Paket den
   Browser verlässt, legt der Browser eine symmetrische Hülle darum; nach dem Abruf nimmt er sie wieder ab.

**Entscheidung: Option 3.**

- **Hülle:** AES-256-GCM aus WebCrypto, zufälliger 96-Bit-IV je Paket, Zusatzdaten
  `mandari-e2e-sicherung|v1|<Organisation>|<Identität>|<Raum>|<Sitzung>`. Im Feld `session_data` steht dann
  `{"huelle": "A256GCM", "v": 1, "iv": …, "ciphertext": …}` statt `{"ephemeral", "mac", "ciphertext"}`
  (`frontend/e2e/huelle.ts`).
- **Schlüssel der Hülle:** HKDF-SHA-256 aus der Wiederherstellungs-Passphrase, ohne Salz, mit
  `info = mandari-e2e-sicherung-huelle|v1|<Organisation>|<Identität>`. Die Passphrase hat 160 Bit Zufall; der Zweck in
  `info` trennt den Schlüssel von dem des Tresors. Gegen einen Quantenrechner bleiben davon rund 80 Bit (Suche nach
  Grover), mehr als bei AES-128, das NIST als unterste Sicherheitsstufe gegen Quantenrechner führt.
  - *Nicht aus dem privaten Sicherungsschlüssel abgeleitet:* Dessen öffentlicher Teil liegt auf dem Server. Ein
    Quantenrechner errechnet daraus den privaten Schlüssel und damit alles, was aus ihm abgeleitet wäre.
  - *Kein eigenes Zufallsgeheimnis im Tresor:* Es wäre nicht stärker als die Passphrase, die den Tresor verschließt,
    bräuchte aber ein neues Format des Tresors und beim Umstellen zusätzlich das Passwort des Kontos.
- **Auf dem Gerät** liegt der Schlüssel der Hülle neben dem Zufallswert für den Speicher der Bibliothek
  (`localStorage`), also mit demselben Schutz wie die Sitzungsschlüssel selbst (A6).
- **Verfahren der Sicherung:** `de.mandari.megolm_backup.v1.a256gcm.curve25519-aes-sha2`. Der Browser legt
  Sicherungen nur noch so an, und eine solche Sicherung nimmt nur eingehüllte Sitzungen an. Das Verfahren ohne Hülle
  nimmt `work.e2e_backup.create` weiter an: Es kommt nur noch von einer Seite, die über das Update hinweg offen war,
  und die hat ihre Identität dann schon hochgeladen. Eine Ablehnung ließe die Einrichtung halb fertig zurück; so
  entsteht eine Sicherung wie aus der Zeit davor, die der Browser nach dem Neuladen umstellt.
- **Bestehende Sicherungen** stellt der Browser um, sobald er die Passphrase hat: bei der Wiederherstellung auf einem
  neuen Gerät von selbst, auf einem schon eingerichteten Gerät nach einmaliger Eingabe auf der Seite
  „Ende-zu-Ende-Verschlüsselung“. Er lädt die gesicherten Pakete, hüllt jedes ein (das Paket der Bibliothek bleibt,
  wie es ist) und sendet sie zurück; der letzte Aufruf trägt `require_envelope`. Bis dahin gilt die Regel der
  Matrix-Schnittstelle (der frühere erste Index gewinnt), bei gleichem Index ersetzt die eingehüllte Sitzung die ohne
  Hülle, nie umgekehrt. Liegt keine Sitzung ohne Hülle mehr vor, stellt der Schlüsseldienst das Verfahren um. Ein
  weiteres Gerät derselben Person, das den Schlüssel der Hülle noch nicht hat, sichert ab dann nichts mehr, bis die
  Person die Passphrase auch dort eingibt; die Seite sagt das. Was es in der Zwischenzeit erzeugt, sichert das Gerät
  mit dem Schlüssel, sobald es die Sitzung empfangen hat. Ohne Eingabe bleibt eine bestehende Sicherung nutzbar wie
  bisher.
- **Nur die eigene Sicherung:** Ein Gerät stellt nur die Sicherung um, deren Version seine Bibliothek nutzt. Nach
  einem Neueinrichten auf einem anderen Gerät gehört sein Schlüssel der Hülle noch zur früheren Passphrase; was er
  einhüllte, öffnete die neue nicht.
- **Lesen:** erst die Hülle, dann das Paket der Bibliothek. Sitzungen ohne Hülle liest der Browser weiter.

**Was der Schritt leistet.** Ab der Umstellung enthält keine Kopie der Datenbank mehr eine gesicherte Sitzung, die
allein mit gebrochenem Curve25519 zu öffnen wäre: Es braucht zusätzlich die Passphrase. Vertraulichkeit hält, solange
eine der beiden Schichten hält; an der Echtheit ändert sich nichts (die Sicherung bleibt nicht authentifiziert,
Kommentare daraus tragen weiter „Echtheit nicht gesichert“).

**Was er nicht leistet.**

- *Rückwirkend:* Kopien aus der Zeit vor der Umstellung (etwa Sicherungen des Betreibers bis zum Ende ihrer
  Aufbewahrung) enthalten die Pakete ohne Hülle.
- *Frühere Sicherung nach einem Neueinrichten:* Sie bleibt bis zu 30 Tage liegen, wie sie war. Stammt sie aus der
  Zeit vor der Hülle, lässt sie sich nicht mehr umstellen (Sitzungen nimmt nur die aktuelle Version an).
- *Verteilung zwischen Geräten (Punkt 2 oben)* bleibt klassisch. Bewertet wurde eine eigene hybride Hülle um die
  Nachrichten an Geräte: je Gerät ein Schlüsselpaar ML-KEM-768, vom Gerät signiert, und AES-256-GCM um das
  Olm-Chiffrat. Anders als die Hülle der Sicherung wäre das ein eigenes Protokoll mit asymmetrischem Teil
  (Veröffentlichen, Signieren und Wechseln der ML-KEM-Schlüssel), also die eigene Kryptografie, die dieses ADR
  ausschließt. ML-KEM gibt es in WebCrypto noch nicht in allen Browsern (Stand 12/2026: in Chrome in Erprobung), es
  käme also eine weitere Krypto-Bibliothek dazu. Die Angriffsfläche ist kleiner als bei der Sicherung: Nachrichten an
  Geräte entfallen nach dem Abholen, die Verbindung zum Server handelt den Schlüssel schon hybrid aus (X25519MLKEM768),
  es bleibt eine Kopie der Datenbank aus dem Zeitfenster der Zustellung. **Entschieden am 14.12.2026: kein
  Eigenbau.** mandari entwirft hier kein eigenes Protokoll und übernimmt das Post-Quanten-Verfahren für Olm mit der
  Bibliothek, sobald vodozemac oder die Matrix-Spezifikation eines bringt. Den Stand prüft der nächste Abgleich des
  Kryptokonzepts (#1924).
- *Signaturen* (Ed25519 der Geräte und Identitäten): erst mit einem Quantenrechner fälschbar und nicht rückwirkend
  (Kryptokonzept 9.4, Stufe 3).

**Rückschritt auf eine Version ohne Hülle.** Eingerichtete Geräte arbeiten weiter (ihre Sitzungen liegen lokal). Eine
Wiederherstellung mit dem älteren Stand liest eingehüllte Sitzungen nicht; nach dem erneuten Update liest eine neue
Wiederherstellung sie wieder. Sitzungen, die der ältere Stand ohne Hülle in eine umgestellte Sicherung schreibt, meldet
die Statusabfrage (`sicherung_ungehuellt`), und das nächste Gerät, das diese Sicherung nutzt und den Schlüssel der
Hülle hat, hüllt sie ein.

**Prüfung.** `frontend/e2e/test/huelle.test.mjs` (Ableitung und Hülle gegen eine unabhängige Rechnung, falscher
Schlüssel, andere Sitzung, verändertes Chiffrat), `apps/work/tests/test_befehle_e2e.py` (Annahmeregeln, Umstellung,
Status, Sitzungen ohne Hülle nach einem Rückschritt), `tests_e2e/test_e2e_kommentare.py` (neue Sicherung mit Hülle;
Umstellung einer früheren Sicherung auf beiden Wegen; ein neues Gerät liest den früheren Kommentar). Nicht durch einen
Browsertest gedeckt sind zwei Tabs oder Geräte gleichzeitig, das Nachholen einer unterbrochenen Umstellung und das
Einlesen der früheren Sicherung nach einem Neueinrichten.

## Nachtrag 23.12.2026: Abgebrochene Einrichtung und frühere Sicherung

**Kontext.** Issue #1943. Die Einrichtung legt auf dem Server nacheinander Gerät, Identität, Schlüsselsicherung und
Tresor an. Brach sie dazwischen ab (Netz weg, Tab geschlossen), blieb ein halber Stand mit drei Folgen:

1. Mit einer Identität ohne Tresor kam die Person nicht weiter: Ersetzen verlangt das Passwort des Kontos, die Seite
   fragte aber nur im Zweig mit Tresor danach.
2. Brach ein Neueinrichten nach dem Anlegen der neuen Sicherung ab, behielt der zweite Versuch als frühere Sicherung
   die leere aus dem ersten und verwarf die mit den Sitzungen.
3. Im selben Fall löschte der Zeitplan die bisherige Sicherung schon am Tag nach dem Abbruch: Er zählte die Frist ab
   ihrem eigenen Alter, und das liegt fast immer über 30 Tagen.

**Entscheidung.**

- **Neu beginnen statt fortsetzen.** Ein abgebrochener Versuch wird ersetzt. Nach einem Fehler hat der Browser das
  halbe Gerät samt seinen Schlüsseln schon verworfen; nach einem geschlossenen Tab liegt es noch im Browser, aber die
  Person hat die Passphrase nie gesehen. Die Statusabfrage nennt `identitaet`; die Seite fragt bei Identität oder
  Sicherung ohne Tresor nach dem Passwort. Die Regel „Ersetzen nur mit Passwort“ bleibt, wie sie ist.
- **Abgebrochenes Neueinrichten erkennt der Server am Alter.** Der bisherige Tresor liegt dann noch da, gehört aber
  zur ersetzten Identität. Die Einrichtung speichert den Tresor immer zuletzt; sind Identität oder aktuelle Sicherung
  jünger als er, nennt die Statusabfrage `tresor_veraltet`. Für die Identität zählen Selbst- und
  Nutzer-Signierschlüssel, weil sich der Hauptschlüssel auch mit jeder Signatur ändert. Damit das trägt, nimmt
  `work.e2e_identity.upload` einen anderen Hauptschlüssel nur zusammen mit diesen beiden an; der bisherige hat sie
  beglaubigt, sie gelten mit ihm ohnehin nicht mehr. Die Seite sagt dann, dass
  sich gerade nicht wiederherstellen lässt, und führt zum Neueinrichten; ein Versuch mit der bisherigen Passphrase
  bekommt dieselbe Auskunft statt „später erneut versuchen“. Ein eigenes Merkmal am Tresor wäre genauer, brauchte
  aber eine Migration für einen Fall, den der nächste Versuch ohnehin beendet.
- **Die Grenze ist der Tresor.** Bis er gespeichert ist, steht das neue Gerät im Browser an einem eigenen Platz („im
  Aufbau“) und gilt nicht als eingerichtet. Ein schon eingerichtetes Gerät dieses Browsers bleibt bis dahin, wie es
  ist, und weicht erst dem fertigen: Ein Versuch, der scheitert (falsches Passwort, Formular eines älteren Tabs),
  kostet es nicht. Ein zurückgebliebenes Gerät im Aufbau entfernt der nächste Versuch. Scheitert das Entfernen (keine
  Antwort, Dienst gestört, Anfrage abgelehnt), bleibt die Kennung gemerkt, und ein neuer Versuch beginnt erst, wenn
  das Gerät entfernt ist; nur ein Gerät, das der Server nicht kennt, gilt als entfernt. Ab dem gespeicherten Tresor
  gilt die Einrichtung, und die Seite zeigt die Passphrase auch dann, wenn danach noch ein Schritt scheitert oder nur
  die Antwort auf das Speichern verloren ging (der Browser fragt dann nach, ob genau sein Tresor dort liegt, mehrmals
  mit Pausen). Sonst läge ein Tresor auf dem Server, dessen Passphrase niemand kennt. Lässt es sich nicht klären,
  verwirft der Browser nichts: Gerät, Passphrase und Tresor bleiben in der offenen Seite, und „Erneut versuchen“
  fragt wieder nach und speichert nur, wenn der Tresor sicher fehlt.
- **Ein Tab richtet ein.** Einrichten und Wiederherstellen laufen je Browser nur in einem Tab (Web Locks); ein
  zweiter bekommt das gesagt. Er räumte sonst das Gerät weg, das der erste gerade aufbaut. Einträge im Browser
  löscht und überschreibt ein Tab nur, solange sie noch sein Gerät nennen. Ob das Passwort nötig ist, entscheidet
  der Stand zum Zeitpunkt des Versuchs, nicht der der Seite; nennt der Schlüsseldienst nach einem Fehlversuch
  keinen Stand, fragt die Seite vorsorglich danach.
- **Frühere Sicherung ist die neueste Version mit Sitzungen, früherer Tresor der, dessen Passphrase sie öffnet.**
  Prüfen kann der Server das nicht, er kennt keine Schlüssel. Er hält es über die Reihenfolge fest:
  `sicherung_anlegen` behält die neueste Version mit Sitzungen und vergisst einen früheren Tresor, dessen Sicherung
  dabei entfällt; `tresor_speichern` macht den bisherigen Tresor nur dann zum früheren, wenn es eine frühere
  Sicherung gibt und noch keiner gemerkt ist. Eine Einrichtung, die nichts gesichert hat, verdrängt so weder die
  Sicherung davor noch deren Tresor, und deren Frist läuft weiter.
- **Frist nach einem Abbruch:** 30 Tage ab dem abgebrochenen Versuch (Anlage der aktuellen Sicherung). Solange kann
  die Person das Neueinrichten wiederholen und die bisherige Sicherung danach mit der früheren Passphrase einlesen.
  War schon ein früherer Tresor gemerkt, gilt dessen Frist weiter: Sie ist der Person zugesagt und steht auf der
  Seite.
- **Eine Reihenfolge der Sperren.** Anlegen, Verwerfen und der Zeitplan sperren zuerst die Mitgliedschaft, dann
  Sicherungen und Tresor. Der Zeitplan sperrte bisher den Tresor zuerst; seit das Anlegen einer Sicherung auch den
  Tresor schreibt, hätten sich beide verklemmen können.
- **Hinweis beim Schreiben.** Ein Gerät, das nichts sichert, weil ein anderes die Sicherung auf die Hülle umgestellt
  hat, sagt das einmal je Tab nach dem Verschlüsseln eines Kommentars, mit der Seite als Ziel.

**Grenzen.**

- Wer sein Konto ohne Passwort führt, kann einen halben Stand so wenig ersetzen wie eine verlorene Passphrase.
- Schließt die Person den Tab, während der Tresor gespeichert wird oder solange der Abschluss offen ist, kann er auf
  dem Server liegen, ohne dass sie die Passphrase gesehen hat: Sie steht nur in der offenen Seite. Die Seite bietet
  dann „Passphrase verloren?“ an.
- Ohne Web Locks (sehr alte Browser) können zwei Tabs gleichzeitig einrichten; der spätere räumt dann das Gerät des
  früheren weg.
- Bleibt das bisherige Gerät des Browsers nach dem Abschluss auf dem Server stehen (keine Antwort beim Entfernen),
  steht es weiter unter „Ihre Geräte“ und lässt sich dort entfernen.
- Der neue Versuch nach einem Abbruch legt eine neue Identität an. Wer die Person schon bestätigt hatte, bestätigt
  sie neu.
- Ein schon eingerichtetes Gerät derselben Person erfährt von einem abgebrochenen Neueinrichten nichts. Es gehört
  danach zur früheren Einrichtung, wie nach jedem Neueinrichten auf einem anderen Gerät.
- Sitzungen, die nur das halbe Gerät eines abgebrochenen Versuchs erhalten hat, gehen mit ihm verloren (es hat nie
  gesichert). Die Geräte der anderen Mitglieder und die eigene Sicherung betrifft das nicht.
- Das Verfahren ohne Hülle nimmt `work.e2e_backup.create` weiter an. Ablehnen lässt es sich frühestens eine Version
  nach der Hülle, wenn keine Seite mit älterem Stand mehr offen sein kann.

**Prüfung.** `apps/work/tests/test_befehle_e2e.py` (jeder Abbruchpunkt der ersten Einrichtung, zweiter Versuch des
Neueinrichtens, früherer Tresor über mehrere Neueinrichtungen, Zeitplan nach einem Abbruch mit und ohne früheren
Tresor, `tresor_veraltet` nach Abbruch und nach einer bloßen Signatur, anderer Hauptschlüssel ohne die beiden
abgeleiteten Schlüssel),
`tests_e2e/test_e2e_kommentare.py` (Abbruch durch Fehler und durch geschlossenen Tab mit Neuladen, zweimal Enter im
Passwortfeld, Passphrase trotz Fehler nach dem Tresor und trotz verlorener Antwort, Umstellen mit zwei Tabs und zwei
Geräten gleichzeitig, Einlesen der früheren Sicherung nach abgebrochenem Neueinrichten samt Auskunft der Seite im
halben Stand, Hinweis beim Schreiben genau einmal und nur auf dem Gerät, das nicht sichert, halbes Gerät, das der
Server beim Verwerfen nicht entfernen konnte oder dessen Entfernen er ablehnt, älterer Tab mit falschem Passwort
neben einem eingerichteten Gerät, zwei Tabs gleichzeitig, ungeklärter Tresor mit verlorener Antwort und mit nie
angekommenem Speichern, Passwortfrage ohne Stand). Ohne Test bleibt die Reihenfolge der Sperren (die Testdatenbank
kennt keine Zeilensperren). Von den Lücken aus dem Nachtrag vom 14.12.2026 bleibt das Nachholen einer
unterbrochenen Umstellung ohne Browsertest.
