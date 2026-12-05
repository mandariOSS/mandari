# Schlüssel je Person in einem eigenen Tresor: Löschen wirkt auch in den Sicherungen

- Status: angenommen (02.12.2026, Crypto-Shredding von der Projektleitung bestätigt). Umsetzung in Schritten,
  siehe „Umsetzung“.
- Datum: 2026-12-02
- Issue: #1696 (Bezug: #1695 Vollverschlüsselung, #1697 Ende-zu-Ende, #1303 Zeitpunkt-Wiederherstellung)
- Hängt ab von: [Kryptokonzept](../KRYPTOKONZEPT.md) (Schlüsselhierarchie, Abschnitt 3; Fahrplan, Abschnitt 1.2),
  [Backups](../BACKUP.md)
- Verwandt: ADR „Ende-zu-Ende-Verschlüsselung in Organisationen“ (`20261202-ende-zu-ende-verschluesselung.md`,
  Issue #1697: Schlüssel auf den Geräten; dieses ADR betrifft die Schlüssel auf dem Server)

## Kontext

Wer die Löschung seiner Daten verlangt (Art. 17 DSGVO) oder ein Konto schließt, ist heute aus der laufenden
Datenbank verschwunden, aber nicht aus den Sicherungen:

| Sicherung | Inhalt | Aufbewahrung |
|---|---|---|
| restic, täglich (`docs/BACKUP.md`) | `pg_dump` **aller** Datenbanken des PostgreSQL-Servers, Dateien, `.env` mit dem Hauptschlüssel | 30 Tage, zwei Standorte |
| Zeitpunkt-Wiederherstellung (#1303; WAL heute per restic in dieselben Repositorys, im eigenen Betrieb künftig Hetzner Object Storage) | Basissicherung und WAL-Archiv des **ganzen** PostgreSQL-Servers | 7 Tage |
| Sicherungen der VM (Proxmox: Snapshots, gegebenenfalls `vzdump`) | alle Datenträger der VM | bis zum Löschen des Snapshots |

Sicherungen lassen sich nicht nachträglich bearbeiten; eine zurückgespielte Sicherung brächte gelöschte Personen
zurück. Die Antwort ist **Crypto-Shredding:** Personenbezogene Angaben werden mit einem Schlüssel je Person
verschlüsselt. Wird die Person gelöscht, wird ihr Schlüssel vernichtet; ihre Daten in allen Sicherungen sind
damit unlesbar.

Das trägt nur, wenn der Schlüssel **nicht selbst in einer dieser Sicherungen weiterlebt.** Daraus folgt:

- Er darf nicht in der Hauptdatenbank liegen, auch nicht in einer weiteren Datenbank desselben PostgreSQL-Servers:
  Das WAL-Archiv umfasst den ganzen Server, `pg_dump` läuft über alle Datenbanken.
- Er darf nicht unverschlüsselt in Dateien liegen, die restic sichert.
- Er darf nicht auf einem Datenträger liegen, den eine Sicherung der VM länger als die Frist des Tresors festhält.
- Die eigene Sicherung der Schlüssel braucht eine kurze, feste Frist; danach ist ein gelöschter Schlüssel überall
  weg.
- Die Schlüssel dürfen trotzdem nicht verloren gehen: Ein verlorener Schlüssel einer **nicht** gelöschten Person
  ist Datenverlust.

## Optionen

1. **Personenschlüssel in der Hauptdatenbank** (eingepackt mit dem Hauptschlüssel). Einfach, aber der Schlüssel lebt
   30 Tage im Dump und 7 Tage im WAL-Archiv weiter. Die Löschung wirkt erst nach 30 Tagen, so wie heute ohne
   Personenschlüssel. Verworfen.
2. **Eigene Datenbank im selben PostgreSQL-Server, vom Dump ausgenommen.** Das WAL-Archiv und jede physische
   Basissicherung enthalten sie trotzdem. Verworfen.
3. **Externer Schlüsseldienst** (OpenBao/Vault Transit, Cloud-KMS). Schlüssel verlassen den Dienst nie, aber dessen
   eigene Speicher- und Sicherungsfrage bleibt dieselbe; dazu ein weiterer schwerer Dienst für jeden Selbstbetrieb,
   Cloud-KMS widerspricht dem Ziel „EU, ohne US-Anbieter“. Für später offen, nicht als Grundlage.
4. **Eigener kleiner Tresor: getrennter PostgreSQL-Server** nur für Personenschlüssel, mit eigener, kurzer Sicherung
   und ohne WAL-Archiv. Klein (eine Zeile je Person), mit denselben Werkzeugen betrieben wie die Hauptdatenbank,
   in Compose und Kubernetes einfach abzubilden. **Gewählt.**
5. **Schlüssel aus dem Passwort der Person ableiten.** Dann kann die Organisation die Daten ihrer Mitglieder ohne
   deren Anmeldung nicht lesen (Einladungen, Sitzungsgeld, Listen). Verworfen.

## Entscheidung

### 1. Schlüsselhierarchie

```
ENCRYPTION_MASTER_KEY (Umgebung)
   ├── Mandantenschlüssel (Hauptdatenbank)          → Inhalte der Organisation (Issue #1695)
   └── Personenschlüssel (nur im Tresor)            → personenbezogene Angaben einer Person
          eingepackt mit dem Hauptschlüssel, Bindung an die Kennung des Schlüssels (AAD)
```

- Ein Personenschlüssel ist ein zufälliger 256-Bit-Schlüssel (AES-256-GCM), erzeugt im Tresor, nie aus etwas
  abgeleitet, das anderswo liegt.
- Verschlüsselte Werte nennen die Kennung ihres Schlüssels (Format der transparenten Felder aus #1695, Schritt 2,
  mit der Schlüsselart „Person“). Die Hauptdatenbank enthält damit nur Kennungen von Schlüsseln, nie Schlüssel.
- Zusätzliche Daten der Verschlüsselung (AAD) binden den Wert an Feld und Schlüssel; ein Geheimtext lässt sich nicht
  in ein anderes Feld oder zu einer anderen Person kopieren.
- Personenschlüssel liegen nie im Zwischenspeicher (Redis/Valkey), nie in Protokollen. Ein Prozess hält einen
  entpackten Schlüssel höchstens 60 Sekunden; danach liest er ihn neu, damit eine Vernichtung schnell überall wirkt.

### 2. Der Tresor

- **Eigener PostgreSQL-Server** (Compose-Dienst `tresor-db`, Helm `tresor.enabled`), eigenes Volume, eigene
  Zugangsdaten, Django-Datenbank `tresor` (`TRESOR_DATABASE_URL`) mit einem Router: Nur die App des Tresors liegt
  dort, nichts sonst. Kein WAL-Archiv.
- **Nicht in der allgemeinen Sicherung:** Der Backup-Stack hängt das Volume des Tresors nicht ein und sein Dump
  umfasst nur den Haupt-Server. Die Zeitpunkt-Wiederherstellung (#1303) erfasst den Tresor nicht, weil er ein
  eigener Server ist.
- **Nicht in Sicherungen der VM:** Das Volume des Tresors liegt auf einem eigenen Datenträger, der von
  VM-Sicherungen ausgenommen ist (Proxmox: `backup=0`). Snapshots der VM erfassen alle Datenträger; sie werden
  spätestens nach 7 Tagen gelöscht (heute ohnehin vor jedem neuen Bau). Storage-Box-Snapshots der Tresor-Ziele
  bleiben aus.
- **Eigene, kurze Sicherung an zwei Standorten:** alle 15 Minuten ein `pg_dump` (wenige Kilobyte) in zwei eigene
  restic-Repositorys an getrennten Standorten (wie die Hauptsicherung), mit eigenem Passwort, das wie das
  restic-Passwort der Hauptsicherung außerhalb des Servers verwahrt wird (Passwortverwalter, Notfallumschlag);
  `forget --keep-within 7d --prune`. Die Ziele dürfen keine Versionierung oder Papierkorb-Frist über 7 Tage hinaus
  haben (S3: Versionierung aus bzw. nicht aktuelle Versionen nach einem Tag löschen). Nach 7 Tagen ist ein
  vernichteter Schlüssel damit in keiner Sicherung mehr.
- **Vorrat gesicherter Schlüssel** gegen Datenverlust: Der Tresor erzeugt Schlüssel im Voraus. Nach jeder
  erfolgreichen Sicherung markiert der Sicherungslauf die darin enthaltenen als `gesichert`. Neue Personen bekommen
  einen gesicherten Schlüssel aus dem Vorrat. Geht der Tresor verloren, ist jeder vergebene Schlüssel in der letzten
  Sicherung, auch der einer Person, die erst nach dieser Sicherung angelegt wurde. Ist der Vorrat leer (Sicherung
  gestört), wird sofort ein neuer Schlüssel erzeugt und die Störung gemeldet (`doctor`, Überwachung); Verfügbarkeit
  geht vor.
- **Ohne Tresor** (Entwicklung, Tests, Selbstbetrieb ohne eigenen Server) zeigt die Datenbank `tresor` auf die
  Hauptdatenbank. Alles funktioniert, aber eine Löschung wirkt in den Sicherungen erst nach deren Frist; die Doku
  für den Selbstbetrieb nennt den Unterschied, `doctor` meldet ihn als Hinweis. **Im eigenen Betrieb ist der
  Tresor Pflicht:** Mit `TRESOR_PFLICHT=an` ist ein Tresor auf der Hauptdatenbank ein Fehler (`doctor`, Prüfung
  beim Start), kein Hinweis.

### 3. Löschen heißt Schlüssel vernichten

- Eine Löschung (Konto schließen, Person in Session löschen, Löschfrist abgelaufen) löscht die Zeile des Schlüssels
  im Tresor und trägt die Kennung in das **Vernichtungsprotokoll des Tresors** ein (Kennung, Zeitpunkt, Anlass als
  Code; keine personenbezogenen Daten). In der Hauptdatenbank entsteht ein Eintrag im Sicherheitsprotokoll mit
  derselben Kennung.
- **Erst sperren, dann vernichten:** Solange eine aufbewahrungspflichtige Zeile auf die Person zeigt (Belege des
  Sitzungsgelds, Anwesenheit und Abstimmungen, Niederschriften), wird der Schlüssel nicht vernichtet, sondern die
  Person gesperrt (Art. 18 DSGVO): Ihre Angaben erscheinen nur noch, wo die Aufbewahrung sie verlangt. Vernichtet
  wird mit dem Ende der letzten Frist; die Löschfristen führt das Löschkonzept.
- Danach liefern die Felder der Person einen Platzhalter; Namen erscheinen als „gelöschte Person“. Blind-Indizes der
  Person (Suche nach Namen, Anmeldung per E-Mail) werden in der laufenden Datenbank geleert.
- **Nach einer Wiederherstellung** gleicht `manage.py tresor_abgleich` beide Seiten ab: Kennungen aus dem
  Vernichtungsprotokoll des Tresors werden in der Hauptdatenbank als gelöscht behandelt und ihre Zeilen bereinigt;
  Kennungen aus dem Sicherheitsprotokoll der Hauptdatenbank werden im Tresor vernichtet, falls eine ältere
  Tresor-Sicherung sie zurückgebracht hat. So bleibt eine Löschung bestehen, egal welche Seite älter ist.
- Ein Blind-Index (HMAC) einer gelöschten Person bleibt in älteren Sicherungen der Hauptdatenbank bis zu deren Frist
  erhalten. Wer Hauptschlüssel und Sicherung hat, könnte damit einen vermuteten Namen bestätigen, ihn aber nicht
  lesen. Das ist das verbleibende Risiko für höchstens 30 Tage.

### 4. Was einen Personenschlüssel bekommt

| Daten | Schlüssel | Grund |
|---|---|---|
| Konto: Vor- und Nachname, Telefon, E-Mail (mit Blind-Index für die Anmeldung), Profilbild (Datei mit Umschlag unter dem Personenschlüssel, #1695 Schritt 3) | Person | Stammdaten der Person |
| Work: Abwesenheiten mit Grund, Änderungsanträge zu den eigenen Daten, private Notizen | Person | betreffen nur die Person |
| Session: erfasste Personen (Name, Anrede, Kontakt, Anschrift, Bankverbindung, Einwilligungsnachweis) | Person | Stammdaten der Person |
| Inhalte der Organisation, an denen die Person mitgewirkt hat (Dokumente, Kommentare, Aufgaben) | Mandant | gehören der Organisation; die Verknüpfung zur Person zeigt nach der Löschung „gelöschte Person“ |
| Namenskopien in Inhalten der Organisation (`member_name_snapshot`, `speaker_name_snapshot`, `actor_label`, Namen in Einladungen) | Person der genannten Person | sonst bliebe der Name nach der Löschung lesbar; nach der Vernichtung „gelöschte Person“ |
| Niederschriften, Beschlüsse, Anwesenheit und Abstimmungen in Session, Belege des Sitzungsgelds (auch die Namen darin, etwa Vorsitz und Protokollführung) | Person; Vernichtung erst nach Ablauf der Aufbewahrungsfrist, bis dahin Sperre | Aufbewahrungspflichten (Kommunalrecht, Abgabenordnung) |
| Öffentliche Angaben aus dem Ratsinformationssystem (Mandatsträger in OParl) | keiner | öffentlich bestimmt; eigene Regeln der Veröffentlichung |

Was rechtlich bleiben muss, bleibt bis zum Fristende lesbar und gesperrt (Art. 17 Abs. 3 lit. b, Art. 18 DSGVO);
erst danach wird der Schlüssel vernichtet. Die Löschfristen führt das Löschkonzept.

## Folgen

- Eine Löschung wirkt in allen Sicherungen nach höchstens **7 Tagen** (Frist der Tresor-Sicherung) statt 30.
- Ein weiterer kleiner Dienst im Betrieb: `tresor-db` auf eigenem Datenträger, mit eigener Sicherung an zwei
  Standorten und Überwachung (Alter der letzten Sicherung, Vorrat gesicherter Schlüssel). Wiederherstellung: erst
  Tresor, dann Hauptdatenbank, dann `tresor_abgleich`.
- **Verlust von Tresor und Tresor-Sicherungen bedeutet Verlust aller personenbezogenen Angaben**, wie der Verlust
  des Hauptschlüssels den aller verschlüsselten Inhalte. Die Wiederherstellung des Tresors wird mit der monatlichen
  Wiederherstellungsprobe geübt.
- Suche nach Namen nur über Gleichheit (Blind-Index) oder nach dem Entschlüsseln je Organisation im Speicher.
- Schlüsselwechsel: Ein Wechsel des Hauptschlüssels packt die Personenschlüssel neu ein (`rotate_encryption`
  bekommt den Tresor als weitere Ebene); die Personenschlüssel selbst wechseln nicht.
- Die Zeitpunkt-Wiederherstellung (#1303) braucht keine Ausnahme: Der Tresor ist ein eigener Server.

## Ergänzungen aus der Umsetzung (03.12.2026)

- **Vernichtung vormerken, dann ausführen:** Die Löschung schreibt den Auftrag in derselben Transaktion ins
  Sicherheitsprotokoll; nach dem Commit vernichtet der Tresor den Schlüssel. Scheitert das, holt
  `tresor_abgleich --nur-vernichten --apply` (stündlich als Zeitplan im Worker) es nach.
- **Kennung nur einmal schreibbar:** `save()` schreibt die Kennung am Inhaber nur beim Anlegen; eine veraltete Instanz
  kann sie weder leeren noch eine vernichtete zurückschreiben.
- **Keine Doppelvergabe:** Vor der Vergabe prüft der Tresor, dass kein Inhaber die Kennung schon trägt (nach dem
  Zurückspielen einer älteren Tresor-Sicherung stehen vergebene Schlüssel wieder im Vorrat); der Abgleich trägt sie
  als vergeben nach.
- **Ausfall des Tresors:** Felder mit Personenschlüssel liefern einen leeren Platzhalter statt eines Fehlers; Speichern
  behält den gespeicherten Geheimtext. Anmeldung und Listen laufen weiter.
- **Mandantenschlüssel wechseln:** Verweigert, solange Felder mit Personenschlüssel noch Werte unter dem
  Mandantenschlüssel enthalten (vor `inhalte_verschluesseln`).
- **Hauptschlüssel wechseln:** Der Tresor wird als letzte Datenbank in einer eigenen Transaktion umgestellt.
- **Später eigener Tresor:** `tresor_umzug` zieht die Schlüssel aus der Hauptdatenbank um; `doctor` meldet
  zurückgebliebene.

## Umsetzung

1. Dieses ADR, Inventar und Fahrplan im Kryptokonzept (Abschnitt 1).
2. Transparente verschlüsselte Felder mit Schlüsselart Mandant (#1695, Schritt 2) – Grundlage auch für Person.
3. Tresor-App, Router, Vorrat, Vernichtung mit Protokoll, `tresor_abgleich`; Schlüsselart Person für die Felder
   aus der Tabelle in Abschnitt 4; Test „Sicherung von vor der Löschung zurückgespielt → Daten der Person
   unlesbar“.
4. Betrieb: `tresor-db` mit Sicherung alle 15 Minuten und 7 Tagen Frist (Betriebskalender), Doku für Datenschutz
   (VVT, TOM, Löschkonzept) und Selbstbetrieb.
