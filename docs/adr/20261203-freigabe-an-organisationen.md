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
  Export und Anhänge. Nicht: Versionen, Freigabelisten, Federführung, Checkliste, Ordner außerhalb des freigegebenen
  Teilbaums. Kommentare sieht B ab der Stufe „Kommentieren“ ab dem Beginn der Freigabe (Abschnitt 7).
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
- **Stufe:** Lesen, Kommentieren oder Bearbeiten (Abschnitt 7, Nachtrag 05.12.2026; zuerst nur Lesen).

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
Weg (`_external_access_level`, seit Abschnitt 7 bis `edit`, danach die Status-Sperre); Verwalten, Löschen und Teilen
sind für sie immer ausgeschlossen.
`Motion.shared_with(membership)` ist das Gegenstück für Listen. Externe öffnen fremde Dokumente im eigenen
Arbeitsbereich (`/work/<b>/mit-uns-geteilt/…`), ohne Zugriff mit 404.

### 7. Kommentieren und Bearbeiten über Organisationsgrenzen (Nachtrag 05.12.2026)

- **Stufen:** Lesen, Kommentieren, Bearbeiten (`OrganizationShare.level`, Migration `work/0118`). Gewählt im
  Teilen-Dialog, an jeder bestehenden Freigabe änderbar; Befehl `work.organization_share.create` mit `level` (ohne
  Angabe beim Anlegen Lesen, bei einer bestehenden Freigabe bleibt die Stufe). Verwalten gibt es über
  Organisationsgrenzen nicht. Gelten Dokument- und Ordnerfreigabe zugleich, zählt die höhere Stufe.
- **Die Rolle in B deckelt** (`external_role_cap`): Bearbeiten nur mit „Anträge bearbeiten“, Kommentieren nur mit
  „Anträge kommentieren“, sonst Lesen. Jede Organisation bestimmt selbst, wer bei ihr was darf; eine Freigabe von
  außen gibt niemandem mehr Rechte, als die eigene Organisation ihm gibt.
- **Ordner deckeln wie bei Gästen:** Eine Ordner-Freigabe gibt an einem Dokument höchstens, was die freigebende Person
  daran selbst darf (`_folder_share_level`); ist sie kein aktives Mitglied mehr, Lesen. Sonst gäbe „Bearbeiten“ am
  eigenen Ordner Schreibrechte an organisationsweiten Dokumenten anderer, die die Person selbst nur kommentieren darf.
- **Bearbeiten heißt Titel und Text**, im Editor und gemeinsam live. Status, Angaben (Zusammenfassung, Dokumenttyp,
  Briefpapier), Anhänge, Checkliste, Versionen, Papierkorb und Freigaben bleiben bei A: `can_edit`, `can_manage`,
  `can_delete` und `can_share` sind für Mitglieder anderer Organisationen immer falsch. Nur vier Befehle holen
  Dokumente auch aus anderen Organisationen (`zugaengliches_dokument`): `work.document.save`,
  `work.document.save_live`, `work.comment.create`, `work.comment.resolve`. Alle übrigen finden ein fremdes Dokument
  nicht (404).
- **Status-Sperre gilt**, ohne Ausnahme: „Alle Anträge bearbeiten“ in B hebt sie an Dokumenten von A nicht auf.
- **Editor im eigenen Arbeitsbereich:** B öffnet das Dokument ab „Kommentieren“ unter `/work/<b>/documents/<id>/`, mit
  Text und Kommentaren, ohne Angaben, Aufgaben, Verlauf, KI, Briefpapier und Freigaben (wie Gäste). Mit „Lesen“
  bleibt die Leseansicht unter „Mit uns geteilt“; beide Seiten leiten je nach Stufe aufeinander um. Die
  Live-Bearbeitung wählt serverseitig die Mitgliedschaft mit der höchsten Stufe (bei Gleichstand die in A) und
  sichert im Namen dieser Organisation.
- **Welche Kommentare B sieht** (`Motion.comments_for`): ab dem Beginn der frühesten wirksamen Freigabe, nur die von
  Mitgliedern (und Gästen) von A und von B, nie Ende-zu-Ende verschlüsselte. Was eine dritte Organisation C am
  selben Dokument schreibt, sehen nur A und C; Antworten nur unter Kommentaren, die B selbst sieht. Nach einer
  Herabstufung auf Lesen sieht B keine Kommentare mehr, auch nicht in Benachrichtigungen. Antworten gehen nur auf
  sichtbare Kommentare. Erledigen darf B nur eigene Kommentare; Änderungsvorschläge entscheidet, wer den Text
  bearbeiten darf („Alle Anträge bearbeiten“ in B zählt dafür nicht). In A tragen Kommentare von B den
  Vermerk „Extern · <Organisation>“. Benachrichtigungen über Kommentare erreichen Mitglieder von B nur zu Kommentaren,
  die sie sehen, mit einem Link in ihren eigenen Arbeitsbereich.
- **Ende-zu-Ende-Verschlüsselung der Kommentare bei A** (#1697, #1741): Mitglieder von B gehören nicht zur Gruppe von
  A und kommentieren im Klartext, wie es das ADR
  [Ende-zu-Ende-Verschlüsselung](20261202-ende-zu-ende-verschluesselung.md) für Gäste und andere Organisationen
  festlegt. Ihre Kommentare sind in A als „nicht Ende-zu-Ende verschlüsselt“ gekennzeichnet; B erfährt es im Editor
  und A im Teilen-Dialog. Die verschlüsselten Kommentare von A sieht B nicht. Die Gruppe von A schreibt weiter nur
  verschlüsselt, auch Antworten auf Kommentare von B (409 für Klartext), und zwar auch, wenn jemand aus der Gruppe von
  A zugleich Mitglied von B ist und über B kommentiert. Begründung: Die Zusage betrifft die
  Kommentare der Gruppe von A, und die bleiben unverändert verschlüsselt. Verworfen: (a) Kommentieren für B
  sperren, weil dann die Stufe „Kommentieren“ samt Änderungsvorschlägen bei A wertlos würde, obwohl Vorschläge
  ohnehin Dokumenttext sind; (b) Mitglieder von B in die Gruppe von A aufnehmen, weil sie dann alle Kommentare von A
  lesen könnten; (c) A antwortet im Klartext, weil das die Zusage aufweicht. Ein gemeinsamer Gesprächsschlüssel je
  Dokument über Organisationsgrenzen wäre ein eigener Schritt.
- **Widerruf, Herabstufen und Ablauf wirken sofort, auch live:** Jede Anfrage und jeder Befehl prüft neu. Offene
  Editor-Verbindungen bekommen beim Entziehen oder Ändern einer Freigabe (Signal an `OrganizationShare`) die Aufforderung
  zur Neuprüfung: entzogen trennt (Code 4403), herabgestuft lädt neu. Den Ablauf kennt die Verbindung und prüft danach
  bei der nächsten Nachricht sofort; `work.document.save_live` lehnt unabhängig davon ab.
- **Prüfprotokoll:** Anlegen, Ändern (auch der Stufe) und Entziehen stehen wie bisher bei A und als Spiegel bei B, der
  Spiegel nennt die Stufe. Kommentare und Erledigen von Mitgliedern von B stehen bei B wie eigene und bei A ohne
  Inhalt, ohne Titel, ohne IP-Adresse und Browserkennung, mit dem Namen der Organisation. Speichern steht wie bei
  eigenen Mitgliedern in den Fassungen (`changed_by`).

### 8. Einzelne Personen und Koalitionen (Nachtrag 06.12.2026)

Teil 3 von #582. Beides bleibt eine Berechtigung beim Eigentümer (Abschnitt 1): kein Schlüssel, keine Kopie, eine Regel
(`Motion.access_level` über `OrganizationShare.objects.active().fuer(membership)`).

- **Person:** Eine Freigabe kann statt der ganzen Organisation B nur eine Person dort erreichen
  (`OrganizationShare.person`, dazu `recipient` = B). Gefunden wird sie nur über die ganze E-Mail-Adresse innerhalb der
  genannten Organisation (Blind-Index), nie über Namen; die Suche ist gedrosselt (30 je Konto und Stunde) und kommt
  nach allen anderen Prüfungen des Befehls, weil sie verrät, ob die Adresse dort Mitglied ist. Bestehende Freigaben
  ändert man über ihre Kennung (`share`), ohne erneute Suche. Es gelten dieselben Deckel wie für B (Rolle der Person in B, kein Gast,
  Ordnerdeckel, Statussperre). **Nur die Person sieht die Freigabe**, auch die Verwaltung von B nicht. Im
  Prüfprotokoll von B steht deshalb nur, dass eine persönliche Freigabe an ein Mitglied eingegangen, geändert oder
  beendet ist, mit Stufe: ohne Kennung der Person, ohne Titel, ohne Eigentümerin und ohne handelnde Person, auch wenn
  die Person sie selbst entfernt (Nachtrag 06.12.2026, Prüfung von #1807); die Eigentümerin protokolliert die Kennung
  der Person. Die Mitteilung samt Titel erhält die Person nur, wenn sie Dokument bzw. Ordner auch öffnen darf (ihre
  Rolle deckelt die Freigabe), ihre Vertretung ebenso nur, wenn diese es selbst öffnen darf. Ein leeres `person` (auch
  nur Leerzeichen) ist ein Fehler, nie eine Freigabe an die ganze Organisation; Koalition und Organisation bzw. Person
  zugleich ebenso (Nachtrag 06.12.2026, zweite Prüfung von #1807). Hat A dasselbe Dokument schon persönlich mit der Adresse geteilt, ändert ein erneutes Teilen diese
  Freigabe ohne Tageslimit; die Anfrage zählt aber wie jede mit Adresse zur Drossel der Suche, damit sich nicht
  ungedrosselt raten lässt, ob eine Adresse zu einer bekannten Person gehört. Entfernen kann sie nur die Person
  selbst. Verlässt die
  Person B (deaktiviert), endet der Zugriff, mit dem Löschen der Mitgliedschaft die Freigabe. Gründe: Der Zweck ist
  gerade, nicht die ganze Organisation einzubeziehen (etwa eine Fachsprecherin); die Verwaltung von B erführe sonst
  Titel, die A nur dieser Person zeigen will.
- **Koalition:** Eine eigene Gruppe von Organisationen (`Koalition`, `KoalitionMitglied`), gepflegt von den beteiligten
  Organisationen selbst, gleichberechtigt und ohne Leitung: Jedes Mitglied lädt ein, benennt um und tritt aus; wer
  eingeladen ist, gehört erst nach dem eigenen Beitritt dazu. Eine Freigabe an die Koalition (eine Zeile mit
  `koalition`, ohne `recipient`) erreicht jede Organisation, die ihr gerade angehört, außer der Eigentümerin, mit
  denselben Deckeln wie eine Freigabe an die Organisation. Teilen mit einer Koalition kann nur ein Mitglied, und die
  Freigabe gilt nur, solange die Eigentümerin selbst Mitglied ist (auch bei gleichzeitigem Teilen und Austreten).
  Gründungen und Einladungen sind auf 20 je Organisation und Tag begrenzt (eigener Zähler, den ein Austritt nicht
  zurücksetzt).
- **Austritt:** Wer austritt, verliert sofort den Zugriff auf die Freigaben der anderen, auch in offenen Bearbeitungen
  (Signal an `KoalitionMitglied`), und die eigenen Freigaben an die Koalition enden (je mit Protokoll). Pflegte die
  austretende Organisation die Koalition, übernimmt das Mitglied, das am längsten dabei ist; der Name wird dabei mit
  dessen Schlüssel neu verschlüsselt: unter den aktiven (nicht gesperrten) Mitgliedern das dienstälteste, ohne aktives
  das dienstälteste gesperrte. Ohne Mitglieder endet die Koalition samt
  offenen Einladungen. Wird die pflegende Organisation gelöscht, gilt dasselbe vor dem Löschen (`pre_delete`;
  `Koalition.organization` kaskadiert deshalb nicht), unter derselben Sperre wie beim Austritt und nie an eine
  Organisation derselben Löschung; auch hier wird eine aktive Organisation bevorzugt. Wer in derselben Löschung schon
  geht, erkennt das Signal an der Datenbank (die Mitgliedschaften der gehenden Organisation enden dort sofort und rollen
  bei einem Abbruch mit zurück). Auch die Markierung „Löschung läuft“ des Prüfprotokolls
  (`audit.is_organization_deleting`) hängt an der Transaktion der Löschung: Nach einem Abbruch gilt sie nicht weiter und
  schaltet keine Einträge (auch keine Pflichteinträge) für diese Organisation still ab. „Ablehnen“ und „Austreten“
  prüfen unter der Sperre, ob die Organisation noch eingeladen bzw. Mitglied ist (`action`), und ändern sonst nichts.
  Wird eine Organisation gesperrt, verlieren auch offene Bearbeitungen anderer Organisationen an ihren Dokumenten sofort
  den Zugriff.
- **Vertrauen in der Koalition:** Wer mit einer Koalition teilt, vertraut ihren Mitgliedern auch bei der Aufnahme
  weiterer Organisationen; eine Freigabe erreicht auch später Beitretende. Dafür informiert mandari die verwaltenden
  Mitglieder aller Organisationen der Koalition über jede Einladung und jeden Beitritt (auch die übrigen der handelnden
  Organisation, nur die handelnde Person nicht; eine Vertretung nur, wenn sie selbst alle Freigaben verwaltet), und die
  Freigabe lässt sich
  jederzeit entziehen. Verworfen: (a) Beitritt nur mit Zustimmung aller Mitglieder, weil das kleine Koalitionen lähmt
  und Austritt und Entzug sofort wirken; (b) Freigaben nur an die Mitglieder zum Zeitpunkt des Teilens, weil das bei
  jedem Beitritt neues Teilen verlangt und dem Zweck „Koalition“ widerspricht.
- **Rechte:** Koalitionen pflegt, wer alle Freigaben der Organisation verwaltet („Dokumente teilen“ und „Gastzugänge und
  Freigaben verwalten“), nur als Person selbst, nicht über eine Anwendung, denn ein Beitritt öffnet Dokumente. Teilen
  mit einer Koalition braucht wie jedes Teilen „Dokumente teilen“. Befehle: `work.coalition.create`, `.invite`,
  `.accept`, `.leave`, `.rename`; `work.organization_share.create` kennt `person` und `coalition`. Eingehende
  Freigaben entfernt (`work.organization_share.decline`) wie bisher, wer alle Freigaben verwaltet, auch ohne „Anträge
  sehen“, eine persönliche nur die Person selbst.
- **Datenschutz und Protokoll:** Der Name der Koalition ist verschlüsselt (Schlüssel der pflegenden Organisation).
  Prüfprotokolle nennen Personen und Koalitionen nur mit Kennung, nie mit Namen, weil die Hash-Kette sich nicht
  bereinigen lässt. Jede Änderung an einer Koalition steht im Protokoll aller ihrer Organisationen, Einladungen auch bei
  der Eingeladenen. Diese Spiegel (wie die von Freigaben und von Kommentaren bei der Eigentümerin) sind Pflichteinträge:
  Fehlt einer, schreibt der Befehl nichts fest und meldet 409 (`audit.spiegeln`, `audit.log_event(..., pflicht=True)`).
  Ausgenommen sind Rückzüge (Entziehen, Privatstellen, Austreten bzw. Einladung ablehnen, eingehende Freigabe
  entfernen): Sie dürfen nicht am Protokoll einer anderen Organisation hängen, sonst bliebe Zugriff gegen den Willen der
  handelnden bestehen. Fehlt ihr Spiegel, gehen sie trotzdem durch, und im Protokoll der handelnden Organisation (bei
  einer persönlichen Freigabe der Eigentümerin) steht ein Vermerk „Eintrag im Prüfprotokoll einer anderen Organisation
  fehlt“ mit deren Kennung, selbst ein Pflichteintrag. Wer in die Protokolle mehrerer Organisationen schreibt, sperrt
  deren Kettenköpfe vorab nach Kennung (`audit.kettenkoepfe_sperren`), betroffene Freigaben und Koalitionen davor; sonst
  verklemmten sich zwei Befehle, die dieselben Köpfe in entgegengesetzter Reihenfolge sperren (etwa zwei
  Umbenennungen), und der Spiegel des abgebrochenen fehlte still.

## Folgen

**Positiv:** Freigaben brauchen keine Schlüsselverwaltung, wirken sofort und lassen sich ohne Umschlüsseln entziehen.
Die Mandantentrennung der Daten bleibt: Alles von A liegt unter dem Schlüssel von A.

**Negativ:** Gegen den Betreiber schützt die Freigabe nicht stärker als die übrige serverseitige Verschlüsselung (das
ist Sache von #1697). B hat nach dem Entzug oder dem Ende von A nichts mehr; eine dauerhafte Fassung braucht die
spätere Kopie.

**Offen (eigene Schritte):** Parteigruppen, Kopie in die eigene Organisation, Zusammenführung mit `MotionShare` und
`FolderGuestShare` (#583). Kommentieren und Bearbeiten: Abschnitt 7; Personen und Koalitionen: Abschnitt 8.
