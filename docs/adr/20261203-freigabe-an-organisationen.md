# Freigabe an andere Organisationen: Autorisierung beim Eigentümer, Schlüssel bleibt bei der Eigentümerin

- Status: angenommen
- Datum: 2026-12-03
- Issue: #582 (Welle 0.15), Grundlage #1685 (Parteizugehörigkeit nur zentral)
- Bezug: [Kryptokonzept](../KRYPTOKONZEPT.md) (Mandantenschlüssel, Abschnitt 3), #1695 (alle Inhalte einer Organisation
  serverseitig verschlüsselt, Dateien mit Umschlag je Datei), #1696 (Schlüssel je Person),
  ADR „Ende-zu-Ende-Verschlüsselung in Organisationen“ (#1697, PR #1703),
  [API-first ohne Ausnahme](20261128-api-first-ohne-ausnahme.md)

## Kontext

Fraktionen arbeiten an einzelnen Anträgen gemeinsam, etwa in einer Koalition oder mit Gliederungen derselben Partei.
Bisher gab Work Dokumente nur innerhalb der eigenen Organisation frei: an Mitglieder, an Gäste (Konto mit
Gast-Mitgliedschaft in der eigenen Organisation) und Ordner an Gäste. `Motion.access_level` lieferte für jede fremde
Mitgliedschaft `none`. Die Freigabebereiche „Organisation“ und „Parteigruppe“ an `MotionShare` sind wirkungslos und
bleiben es (Bereinigung in #583).

Seit #1685 pflegt nur die Plattform, welcher Partei eine Organisation angehört (`Organization.party_group`, `parties`).
Damit lässt sich verlässlich sagen, welche Organisationen „dieselbe Partei“ sind. Die Projektleitung hat dazu
festgelegt: Fremde Organisationen sehen nie Listen aller Organisationen oder Parteien der Plattform.

Alle Inhalte einer Organisation sind mit ihrem Mandantenschlüssel verschlüsselt (AES-256-GCM, eingepackt mit dem
Hauptschlüssel); #1695 dehnt das auf alle Freitextfelder aus und verschlüsselt Dateien mit einem Umschlag je Datei
(Dateischlüssel, eingepackt mit dem Mandantenschlüssel). Eine Freigabe an Organisation B muss festlegen, wie
Mitglieder von B Inhalte von A lesen.

## Entscheidung

### 1. Eine Freigabe ist eine Berechtigung, kein Schlüssel

**Geteilte Inhalte bleiben unter dem Schlüssel der Eigentümerin A.** Der Server prüft bei jedem Zugriff über
`Motion.access_level`, ob eine wirksame Freigabe an die Organisation der lesenden Person besteht, und entschlüsselt
danach mit dem Mandantenschlüssel von A, wie für Mitglieder von A. Es gibt weder eine Schlüsselweitergabe an B noch
eine Kopie bei B.

Erwogen und verworfen:

| Option | Wirkung | Warum nicht |
|---|---|---|
| **A Berechtigung beim Eigentümer** (gewählt) | Eine Zeile je Freigabe, Widerruf durch Löschen der Zeile, wirkt beim nächsten Aufruf | – |
| B Umschlag je Freigabe: Dokument- bzw. Dateischlüssel zusätzlich mit dem Mandantenschlüssel von B einpacken | B könnte „mit eigenem Schlüssel“ lesen | Beide Mandantenschlüssel liegen beim selben Server, eingepackt mit demselben Hauptschlüssel. Ein zweiter Umschlag schützt gegen niemanden zusätzlich (nicht gegen den Betreiber, nicht gegen eine entwendete Datenbank), verlangt aber Dokumentschlüssel für jedes Feld (heute nur für Dateien) und ein Umschlüsseln bei jedem Widerruf, sonst bliebe der Umschlag nach dem Entzug lesbar. |
| C Freigabe-Kopie, verschlüsselt mit dem Schlüssel von B | B hat eine eigene Fassung | Zwei Fassungen laufen auseinander, ein Widerruf erreicht die Kopie nicht, und B wird für die Inhalte verantwortlich. Bleibt als bewusste, eigene Aktion „Kopie in eigene Organisation“ (Entscheidung 9 im Issue) einem späteren Schritt vorbehalten. |

Regel für den Code: Inhalte eines geteilten Dokuments werden nur über die Methoden des Modells ver- und entschlüsselt
(`Motion.get_encryption_organization()` liefert `motion.organization`), nie mit dem Schlüssel der Organisation aus
der Anfrage. Ein Test liest ein Dokument von A im Kontext von B und prüft, dass es nur mit dem Schlüssel von A lesbar
ist.

**Folgen für die anderen Verfahren:**

- *Dateien mit Umschlag (#1695):* Der Dateischlüssel bleibt mit dem Mandantenschlüssel von A eingepackt; der Server
  packt ihn nach der Rechteprüfung aus, wie für Mitglieder von A. Kein zweiter Umschlag.
- *Schlüssel je Person (#1696):* Personenbezogene Angaben im Dokument bleiben unter den Schlüsseln ihrer Personen.
  Löscht eine Person ihre Daten, sind sie auch für B nicht mehr lesbar; eine Freigabe hält nichts am Leben.
- *Ende-zu-Ende (#1697):* Ende-zu-Ende verschlüsselte Inhalte (zunächst Kommentare an Aufgaben) teilt eine Freigabe
  nicht: Der Server hat keinen Schlüssel dazu. Würden später Dokumentkommentare Ende-zu-Ende verschlüsselt, bräuchte
  eine Freigabe eine eigene Gruppe mit den Geräten von B; das ist eine eigene Entscheidung.
- *Löschung oder Kündigung von A:* Dokumente, Freigaben und Schlüssel gehen gemeinsam (Kaskade). B verliert den
  Zugriff; gewollt, das Eigentum liegt bei A.

### 2. Wen man erreicht, und wer was sieht

- **Empfänger** ist eine ganze Organisation (`OrganizationShare.recipient`). Gäste von B erreichen nichts; Mitglieder
  von B lesen nur mit „Anträge anzeigen“ in B. Die Rolle in B begrenzt also, was eine Freigabe gibt.
- **Auffindbar** sind im Teilen-Dialog nur Organisationen **derselben Partei**: Organisationen, deren Partei im
  selben Parteibaum liegt wie eine Partei von A. Die Suche verlangt mindestens drei Zeichen und zeigt höchstens acht
  Treffer, nie eine vollständige Liste.
- **Ausdrücklich benannt** werden andere Organisationen, etwa ein Koalitionspartner einer anderen Partei: über ihren
  genauen Kurznamen, wie er in deren Adresse `/work/<kurzname>/` steht. Er wird nicht vervollständigt.
- **B sieht** unter „Mit uns geteilt“ Titel, Eigentümerin, Art und Stand, den Inhalt zum Lesen und, wenn erlaubt,
  Export und Anhänge. Nicht: Versionen und Kommentare (später ab dem Tag der Freigabe), Freigabelisten,
  Federführung, Checkliste, Ordner außerhalb des freigegebenen Teilbaums.
- **A sieht** „Organisation B (alle Mitglieder mit Leserecht)“, nie die Mitgliederliste von B.

### 3. Was eine Freigabe erfasst

- Ein **Dokument**, solange es nicht privat ist. Ein privates Dokument wird nur nach ausdrücklicher Bestätigung auf
  „Geteilt“ gestellt, weil es dann auch über Ordner-Freigaben der Person lesbar wird; wird es wieder privat, enden
  seine Freigaben an Organisationen (Prüfprotokoll).
- Ein **Ordner** samt Unterordnern, auch künftigen: die organisationsweiten Dokumente darin und die geteilten
  Dokumente der freigebenden Person, nie private (Regel wie bei Ordner-Freigaben an Gäste). Entwürfe gehen über einen
  Ordner nur nach außen, wenn die freigebende Person sie selbst schreibt.
- Wer ein Dokument oder einen Ordner in einen geteilten Ordner verschiebt, gibt es frei; das darf nur, wer es auch
  teilen darf (wie bei Ordnern für Gäste).
- Nie „Nichtöffentliche Vorgänge“ (#873), nie Dokumente im Papierkorb.
- **Stufe:** zunächst nur Lesen. Kommentieren und Bearbeiten über Organisationsgrenzen brauchen den Editor und die
  Live-Bearbeitung im Kontext von B und folgen in einem eigenen Schritt.

### 4. Widerruf, Ablauf, Prüfprotokoll

- Widerruf löscht die Zeile (Befehl `work.organization_share.revoke`); jede Anfrage prüft neu, die Freigabe wirkt beim
  nächsten Aufruf nicht mehr. B kann eingehende Freigaben selbst entfernen (`work.organization_share.decline`).
- Ein Ablaufdatum (`expires_at`) wirkt sofort in jeder Abfrage.
- Anlegen, Ändern, Entziehen und Entfernen stehen im Prüfprotokoll von A (Hash-Kette) und als Spiegel ohne Titel im
  Prüfprotokoll von B. Einträge über die Mandantengrenze tragen keine IP-Adresse und keine Browserkennung der
  handelnden Person. Je Organisation entstehen höchstens 50 neue Freigaben in 24 Stunden (gegen Massenversand von
  Mitteilungen über Kurznamen). Die Mitglieder von B, die Freigaben verwalten (siehe 6), werden benachrichtigt; die
  Mitteilung nennt Titel, Organisation und Stufe, nie den Inhalt.

### 6. Rechte und Auffindbarkeit (Nachtrag 03.12.2026, Entscheidung Sven)

- **Kein eigenes Recht, kein Schalter:** Teilen nach außen ist ein Dokumentrecht. Teilen und eigene Freigaben
  entziehen braucht „Dokumente teilen“ (`motions.share`) und das Freigaberecht am Dokument oder Ordner. Alle Freigaben
  der Organisation verwalten (fremde entziehen, eingehende ablehnen, „Von uns geteilt“ sehen, benachrichtigt werden)
  braucht dazu „Gastzugänge und Freigaben verwalten“ (`guests.manage`). Dieses Recht allein reicht für nichts davon.
- **Austragen aus der Suche:** Eine Organisation kann sich in den Einstellungen (Organisation › Kommune und Partei) aus
  der Suche ihrer Partei austragen (Befehl `work.organization.update_discoverability`, Prüfprotokoll; gespeichert in
  `Organization.settings`, Standard: auffindbar). Über ihren genauen Kurznamen bleibt sie erreichbar, bestehende
  Freigaben bleiben.

### 5. Eine Zugriffsregel

`Motion.access_level` bleibt die einzige Regel. Für Mitgliedschaften anderer Organisationen hat sie einen eigenen
Weg (`_external_access_level`, höchstens `view`); Verwalten, Löschen und Teilen sind für sie immer ausgeschlossen.
`Motion.shared_with(membership)` ist das Gegenstück für Listen. Externe öffnen fremde Dokumente im eigenen
Arbeitsbereich (`/work/<b>/mit-uns-geteilt/…`), ohne Zugriff mit 404.

## Folgen

**Positiv:** Freigaben brauchen keine Schlüsselverwaltung, wirken sofort und lassen sich ohne Umschlüsseln entziehen.
Die Mandantentrennung der Daten bleibt: Alles von A liegt unter dem Schlüssel von A.

**Negativ:** Gegen den Betreiber schützt die Freigabe nicht stärker als die übrige serverseitige Verschlüsselung (das
ist Sache von #1697). B hat nach dem Entzug oder dem Ende von A nichts mehr; eine dauerhafte Fassung braucht die
spätere Kopie.

**Offen (eigene Schritte):** Kommentieren und Bearbeiten über Organisationsgrenzen, Freigaben an Koalitionen (#581) und
Parteigruppen, Kopie in die eigene Organisation, Zusammenführung mit `MotionShare` und `FolderGuestShare` (#583).
