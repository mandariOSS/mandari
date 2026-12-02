# Ende-zu-Ende-Verschlüsselung in Organisationen: Olm/Megolm aus der Matrix-Krypto, MLS als späterer Weg

- Status: angenommen
- Datum: 2026-12-02
- Issue: #1697 (Welle 0.15)
- Bezug: [Kryptokonzept](../KRYPTOKONZEPT.md) (serverseitige Verschlüsselung mit Mandantenschlüssel),
  #1695 (alle Inhalte einer Organisation serverseitig verschlüsselt), #1696 (Schlüssel je Person),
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
| A3 Betreiber, der aktiv eingreift (bösartiger Server) | ändert Antworten der Schnittstelle, fügt Geräte oder Mitglieder hinzu, hält Nachrichten zurück, **liefert anderen Code an den Browser aus** | **teilweise geschützt.** Fremde Geräte erhalten keine Schlüssel, weil nur Geräte bedacht werden, die ihre Eigentümerin selbst signiert hat (Cross-Signing); eine ausgetauschte Identität fällt beim Vergleich der Sicherheitsnummer auf. Ein vom Server untergeschobenes *Mitglied* bekommt Schlüssel, ist aber in der Liste „Wer mitlesen kann“ sichtbar. Nicht geschützt: Eine Web-Anwendung ist nur so vertrauenswürdig wie der Code, den der Server ausliefert. Ein Betreiber, der Code ändert, kann Klartext im Browser abgreifen. Abhilfe schaffen nur außerhalb des Servers geprüfter Code (quelloffen, reproduzierbar gebaut) und auf Dauer ein eigener Client (Desktop, App, Browser-Erweiterung mit fester Prüfsumme). |
| A4 ausgetretenes Mitglied, entferntes Gerät | hatte früher Schlüssel | **geschützt für Künftiges:** Der Server löscht Geräte und Schlüssel der Mitgliedschaft, die übrigen Geräte wechseln vor der nächsten Nachricht den Gruppenschlüssel. Was das Gerät vorher empfangen hat, bleibt lesbar (unvermeidbar). |
| A5 neues Mitglied | | erhält Schlüssel ab seinem Beitritt, Früheres nicht (Megolm teilt Sitzungen erst ab dem aktuellen Stand). |
| A6 gestohlenes oder verlorenes Gerät | Zugriff auf den Browser-Speicher | **nicht geschützt** für Gespeichertes; Gerät über ein anderes Gerät entfernen, danach geschützt wie A4. Schutz des Geräts selbst (Anmeldung, Plattenverschlüsselung) liegt bei den Mitgliedern. |
| A7 andere Organisationen derselben Installation | | **geschützt:** Identitäten, Geräte und Nachrichten gelten je Mitgliedschaft und Organisation, Befehle prüfen den Mandanten. |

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
  Matrix.org Foundation und Element, im Einsatz in Element Web. Kern ist die Krypto von `matrix-rust-sdk` mit
  vodozemac (Rust; Prüfung durch Least Authority 2022). WebAssembly mit 4,9 MB, gepackt 1,8 MB.
- **Was sie mitbringt:** Gerätelisten und Gerätekennungen, Cross-Signing (Hauptschlüssel, Selbst- und
  Nutzer-Signierschlüssel), Verifizierung (Vergleich von Emojis, QR-Code, manuell), Sitzungswechsel bei Austritt
  oder entferntem Gerät, Weitergabe nur an signierte Geräte, Schlüsselsicherung auf dem Server
  (`m.megolm_backup.v1.curve25519-aes-sha2`, eingepackt mit einem öffentlichen Schlüssel), Ex- und Import von
  Sitzungen, Schutz gegen das erneute Einspielen von Nachrichten (Index je Sitzung).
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

**MLS bleibt der spätere Weg.** Jeder gespeicherte Inhalt nennt sein Verfahren (`algorithm`, heute
`m.megolm.v1.aes-sha2`), der Browser kapselt die Bibliothek hinter wenigen Funktionen (verschlüsseln, entschlüsseln,
Geräte). Neu bewertet wird, sobald (a) eine gepflegte, geprüfte MLS-Bibliothek für den Browser mit stabiler
Schnittstelle vorliegt und (b) Matrix oder MIMI genormte Wege für mehrere Geräte und Wiederherstellung unter MLS
haben. Ein Wechsel betrifft dann Browser-Modul und Schlüsseldienst, nicht die gespeicherten Inhalte.

### Abbildung auf mandari

- **Identität je Mitgliedschaft.** Eine Person hat in jeder Organisation eine eigene Krypto-Identität mit eigener
  Kennung `@<Mitgliedschaft>:e2e.mandari`. Das hält Mandanten getrennt (A7), macht Austritt zu einem Löschen aller
  Schlüssel der Mitgliedschaft und lässt jede Organisation selbst schalten. Wer in zwei Organisationen ist, richtet
  zwei Identitäten ein.
- **Gruppe = Organisation.** Ein Megolm-Raum je Organisation (`!kommentare-<Organisation>:e2e.mandari`). Mitglieder
  des Raums sind die aktiven Mitgliedschaften, die Aufgaben sehen dürfen (`tasks.view`) und eine eingerichtete
  Identität haben; der Browser zeigt sie als „Wer mitlesen kann“.
- **Geräte.** Jedes Gerät (Browser-Profil) erzeugt seine Schlüssel selbst und lädt nur öffentliche Schlüssel hoch.
  Das erste Gerät erzeugt die Cross-Signing-Schlüssel; jedes weitere Gerät signiert sich mit dem Selbst-Signierschlüssel
  aus der Schlüsselsicherung. Schlüssel werden nur an Geräte verteilt, die ihre Eigentümerin signiert hat
  (`CollectStrategy.identityBasedStrategy`). Ein Gerät entfernen kann die Person selbst; der Server löscht dann seine
  Schlüssel und wartende Nachrichten, die übrigen Geräte wechseln den Gruppenschlüssel.
- **Verifizierung.** Jede Identität hat eine Sicherheitsnummer (Fingerabdruck des Cross-Signing-Hauptschlüssels).
  Zwei Mitglieder vergleichen sie außerhalb von mandari (persönlich, Telefon) und bestätigen sie; der Browser
  signiert die fremde Identität dann mit dem eigenen Nutzer-Signierschlüssel. Ändert sich eine bestätigte Identität,
  bekommt sie keine Schlüssel mehr, bis sie erneut bestätigt ist. Der interaktive Abgleich per Emoji folgt später.
- **Aufnahme und Austritt.** Neue Mitglieder erhalten die laufende Sitzung ab dem aktuellen Stand, also nur
  Künftiges. Endet eine Mitgliedschaft (Austritt, Entfernen, Auslauf) oder fällt `tasks.view` weg, löscht der Server
  alle Geräte, Schlüssel, wartenden Nachrichten, die Sicherung und den Tresor der Mitgliedschaft; die übrigen Geräte
  stellen beim nächsten Senden fest, dass ein Empfänger fehlt, und beginnen eine neue Sitzung. Zusätzlich wechselt
  die Sitzung nach 100 Nachrichten oder einer Woche.
- **Schlüsselsicherung und Wiederherstellung.** Zwei Teile, beide ohne Klartext auf dem Server:
  1. *Sicherung der Sitzungen* nach `m.megolm_backup.v1.curve25519-aes-sha2`: Jedes Gerät lädt seine
     Megolm-Sitzungen mit dem öffentlichen Sicherungsschlüssel verschlüsselt hoch (Bibliothek). Lesen kann sie nur,
     wer den privaten Sicherungsschlüssel hat.
  2. *Tresor*: privater Sicherungsschlüssel und die drei privaten Cross-Signing-Schlüssel, im Browser verschlüsselt
     mit AES-256-GCM; der Schlüssel entsteht mit PBKDF2-HMAC-SHA-256 (1.200.000 Runden wie bei den Passwörtern,
     Kryptokonzept 2.3, 16 Byte Salz) aus der **Wiederherstellungs-Passphrase**. Beide Verfahren kommen aus
     WebCrypto des Browsers; die Bauweise (Passphrase → Schlüssel → AEAD) ist die genormte nach NIST SP 800-132 und
     entspricht dem Schlüsselspeicher von Matrix (`m.secret_storage`), nur mit AES-GCM statt AES-CTR mit HMAC. Die
     Passphrase erzeugt mandari beim Einrichten (32 Zeichen aus 32 Zeichen, 160 Bit, in Gruppen zu vier) und zeigt
     sie einmal an; die Person bewahrt sie auf (Passwortverwalter, Ausdruck). Eine selbst gewählte Passphrase gibt
     es bewusst nicht: Der Tresor liegt beim Betreiber (A1), gegen den er schützen soll.
  Ein neues Gerät stellt mit der Passphrase Cross-Signing und Sicherungsschlüssel wieder her, signiert sich selbst
  und lädt die gesicherten Sitzungen. **Sind alle Geräte und die Passphrase verloren, sind die verschlüsselten
  Inhalte verloren**; die Person kann eine neue Identität anlegen und liest ab dann mit.
- **Speicher im Browser.** Die Bibliothek legt Schlüssel und Sitzungen in IndexedDB ab, verschlüsselt mit einem
  Zufallswert des Geräts. Das schützt nicht gegen Zugriff auf das Browser-Profil (A6). Abmelden lässt die Schlüssel
  auf dem Gerät; „Dieses Gerät entfernen“ löscht sie.

### Schnittstelle: Befehle transportieren Chiffrat

Jede Änderung ist ein Befehl beim Eigentümer `apps.work` (API-first), mit Vertrag unter `hub/contracts/schemas/`:

| Befehl | Zweck |
|---|---|
| `work.e2e_device.upload_keys` | Geräteschlüssel, Einmal- und Ersatzschlüssel hochladen (nur öffentliche Schlüssel) |
| `work.e2e_device.delete` | eigenes Gerät entfernen |
| `work.e2e_key.claim` | Einmalschlüssel anderer Geräte abholen (Quittung mit den öffentlichen Schlüsseln) |
| `work.e2e_identity.upload` | öffentliche Cross-Signing-Schlüssel und Signaturen |
| `work.e2e_to_device.send` / `.ack` | Olm-verschlüsselte Nachrichten an Geräte (Schlüsselverteilung, Verifizierung) und deren Empfang |
| `work.e2e_backup.store` | Sicherungsversion und eingepackte Sitzungen |
| `work.e2e_vault.store` | verschlüsselter Tresor |
| `work.task.comment_encrypted` | Kommentar zur Aufgabe als Megolm-Chiffrat |
| `work.organization.set_e2e` | Ende-zu-Ende-Verschlüsselung der Kommentare an- oder ausschalten (Verwaltung) |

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

1. **Jetzt:** Kommentare an Aufgaben (`TaskActivity`, Typ `comment`), schaltbar je Organisation, Standard aus.
2. **Danach nach Abwägung**, jeweils eigenes Issue: Kommentare an Anträgen (ohne KI-Vorschläge, Textstellen bleiben
   Kennungen), Notizen der Sitzungsvorbereitung, ein Nachrichtenbereich der Organisation, falls er kommt. Kommentare
   an Vorlagen mit der Sichtbarkeit „beratende Gremien“ verlassen die Organisation und brauchen eine eigene Gruppe.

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
  ein neues Gerät liest frühere Kommentare nach der Wiederherstellung mit der Passphrase; nach dem Austritt eines
  Mitglieds beginnt eine neue Megolm-Sitzung.
