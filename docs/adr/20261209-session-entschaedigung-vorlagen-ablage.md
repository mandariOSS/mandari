# Session-Ausbau: Entschädigung mit Finanzverfahren, Vorlageneditor mit Hausvorlagen, Ablage mit DMS-Schnittstelle

- Status: angenommen
- Datum: 2026-12-09
- Issues: #152 (Sitzungsgeld 2.0), #593 (Rückmeldung aus dem Finanzverfahren), #150 (Vorlagenarten, Editor),
  #1774 (Hausvorlagen), #154 (E-Akte und DMS), #748 (Mitteilungsverordnung, später)
- Bezug: [Adapter-Rahmen](20260929-adapter-rahmen.md), [API-first ohne Ausnahme](20261128-api-first-ohne-ausnahme.md),
  [Körperschaften im Mandanten](20261002-koerperschaften-im-mandanten.md), Epic #1796 (KERN), Epic #753 (Landesprofil NI)

## Kontext

Session rechnet heute Sitzungsgeld aus der Anwesenheit ab: Sätze je Gremium und Funktion, Monatspauschalen nach
EntschVO NRW, Abrechnungslauf mit Vier-Augen-Prinzip, SEPA-Datei (pain.001), CSV fürs Finanzverfahren,
Abrechnungsmitteilung als PDF und Jahresübersicht (`apps/session/services/allowance_service.py`). Es fehlen:

- Fahrtkosten, Wegepauschalen, Verdienstausfall, Haushaltsführung, Kinderbetreuung und Pflege, Auslagen mit Beleg
- Personengruppen: sachkundige Bürger:innen und Einwohner:innen erhalten Sitzungsgeld für Ausschuss- **und**
  Fraktionssitzungen. Fraktionssitzungen kennt Session gar nicht.
- eine direkte Übergabe an das Finanzverfahren der Kommune (meist SAP) und die Rückmeldung „ausgezahlt“
- eine Selbstauskunft für Mandatsträger:innen

Vorlagen schreibt die Verwaltung heute in Klartextfeldern (`SessionPaper.main_text`, `resolution_text`). Es gibt
keine Hausvorlage, keinen Briefkopf und kein PDF einer einzelnen Vorlage. Work hat seit 0.14 einen Editor mit echten
Seiten, Briefkopf, Schriften, PDF über Gotenberg und DOCX/ODT (`frontend/editor/`, `frontend/satz/`,
`apps/work/motions/formate/`). Seine Bausteine sind wiederverwendbar, die fertige Komponente hängt an `Motion`.

Dateien liegen in Session verschlüsselt und dedupliziert mit Fassungen (`SessionFile`, `SessionFileBlob`). Es gibt
keine Akten, keinen Aktenplan und keine Übergabe an ein DMS. Der Adapter-Rahmen (A9) sieht DMS über xdomea und das
Finanzverfahren für Sitzungsgeld als erste Ausgangsadapter vor; `OutboundAdapter` und das Zustellprotokoll sind
noch nicht gebaut. Das Ereignis `session.payment.exported` hat keinen Abonnenten.

## Entscheidung

Festgelegt am 09.12.2026:

- **Finanzverfahren:** SAP S/4HANA über die Programmierschnittstelle (A5). SAP ECC über IDoc-Datei bleibt möglich,
  wird aber erst gebaut, wenn eine Kommune es braucht.
- **Editor:** ein Dokument wie in Word mit echten Seiten im Hauslayout (Teil B), keine getrennten Textfelder.
- **DMS:** Phasenmodell (Abwägung in #154). Bis zum Abschluss eines Vorgangs führt mandari, danach liegt das
  Original in der E-Akte des DMS und mandari behält eine schreibgeschützte, verknüpfte Kopie (Teil C).
- **Zeitplan:** alle Pakete in 0.16, in drei parallelen Spuren (Entschädigung und Finanzverfahren, Editor, Ablage).

### Teil A: Entschädigung 2.0

**Begriffe**

- **Entschädigungsregeln:** was Hauptsatzung und Landesrecht festlegen (Sätze, Höchstbeträge, Nachweise), je
  Mandant und optional je Körperschaft, mit „gültig ab“. Eine Änderung zum 1. Januar ist eine neue Fassung; jede
  Sitzung wird nach der Fassung abgerechnet, die an ihrem Tag galt.
- **Personengruppe:** Ratsmitglied, sachkundige:r Bürger:in, sachkundige:r Einwohner:in, Bezirksvertreter:in,
  hinzugewähltes Mitglied, Mitglied eines Beirats. Session leitet sie aus den Mitgliedschaften ab (Rolle
  `expert_citizen` usw.); die Verwaltung kann sie je Person festlegen.
- **Anlass:** Gremiensitzung (aus Session), Fraktionssitzung (gemeldet), sonstiger Termin.
- **Posten:** eine Zeile der Abrechnung, zum Beispiel „Fahrtkosten 12 km zur Sitzung des Bauausschusses am 14.01.“.
- **Anordnung:** Freigabe zur Zahlung. Wie im kommunalen Kassenrecht in zwei Schritten durch zwei Menschen:
  „sachlich und rechnerisch richtig“ und „angeordnet“.

**Abläufe** (Ereignis → automatischer Vorschlag → Mensch entscheidet)

1. *Nach der Sitzung.* Wird eine Sitzung geschlossen, legt Session für jede anrechenbare Anwesenheit Vorschläge an:
   Sitzungsgeld nach Personengruppe, Gremium und Funktion, Fahrtkosten oder Wegepauschale aus dem Personenstamm,
   Verdienstausfall aus dem hinterlegten Profil (Sitzungsdauer plus Wegezeit, gerundet, nur im Zeitfenster der
   Satzung). Die Person bekommt einen Hinweis und kann Kilometer, Stunden und Belege ergänzen. Ohne Rückmeldung
   bleibt es beim Vorschlag; nachweispflichtige Posten ohne Nachweis entfallen nach Ablauf der Frist.
2. *Fraktionssitzung.* Eine Fraktion meldet Datum, Dauer, Art (Gesamtfraktion, Vorstand, Arbeitskreis) und
   Teilnehmende. Mit mandari Work geschieht das nach dem Ende der Fraktionssitzung als Vorschlag, den die
   Geschäftsführung freigibt (Befehl über die Drehscheibe wie bei der Einreichung). Ohne Work erfasst die Fraktion
   oder der Sitzungsdienst die Meldung in Session, mit Anwesenheitsliste als Datei. Session prüft das Kontingent
   („Sitzung 14 von 20 ersatzfähigen in 2027“), der Sitzungsdienst erkennt an, danach wie Ablauf 1.
3. *Prüfen und anordnen.* Die Prüfansicht zeigt je Person und Zeitraum alle Posten mit Regelprüfung: Höchstbetrag
   überschritten, Nachweis fehlt, Kontingent erschöpft, zweites Sitzungsgeld am selben Tag. Feststellung und
   Anordnung durch zwei verschiedene Menschen (bestehendes Vier-Augen-Prinzip).
4. *Zahlung und Rückmeldung.* Angeordnete Posten gehen als Zahlungsauftrag an das Finanzverfahren (Teil A5).
   Status „übergeben“ mit Belegnummer, „ausgezahlt“ erst nach Rückmeldung, Rückläufer werden sichtbar. Ohne
   Anbindung: SEPA-Datei und CSV wie heute, Rückmeldung über einen Kontoauszug (camt.053).
5. *Selbstauskunft.* Mandatsträger:innen sehen unter „Meine Entschädigung“ offene und gezahlte Posten, ergänzen
   Angaben, laden Belege hoch und laden Abrechnungsmitteilung und Jahresbescheinigung herunter.
6. *Monatspauschalen* bleiben wie heute und laufen ab der Anordnung durch denselben Weg.

**Postenarten** (Vorbelegung je Landesprofil, Beträge pflegt die Verwaltung)

| Art | Menge | Regeln | Nachweis | Steuer |
|---|---|---|---|---|
| Sitzungsgeld | je Sitzung | Satz je Personengruppe, Gremiumsart, Funktion; höchstens n je Tag; Fraktionssitzungen mit Kontingent je Jahr | keiner | Aufwandsentschädigung (§ 3 Nr. 12 EStG) |
| Wegepauschale | je Sitzung | fester Betrag, optional nach Entfernungsstufen | keiner | steuerfrei |
| Fahrtkosten Kfz | km hin und zurück | Satz je km nach Reisekostenrecht, Höchstbetrag je Fahrt | keiner, optional Angabe | steuerfrei |
| Fahrtkosten Bus/Bahn | Betrag | tatsächliche Kosten | Beleg | steuerfrei |
| Verdienstausfall Regelsatz | Stunden | Regelstundensatz ohne Nachweis | keiner | steuerpflichtig |
| Verdienstausfall nachgewiesen | Stunden | tatsächlicher Ausfall bis Höchstbetrag je Stunde und Tag | Bescheinigung | steuerpflichtig |
| Verdienstausfall Selbstständige | Stunden | Pauschale je Stunde auf Glaubhaftmachung, Höchstbetrag | Erklärung | steuerpflichtig |
| Erstattung an Arbeitgeber | Stunden | Lohnfortzahlung, Zahlung an den Arbeitgeber | Rechnung des Arbeitgebers | Sache des Arbeitgebers |
| Haushaltsführung | Stunden | Regelstundensatz, Voraussetzungen laut Satzung | Erklärung | steuerpflichtig |
| Kinderbetreuung, Pflege Angehöriger | Stunden oder Betrag | Kosten bis Höchstbetrag, Altersgrenze Kind | Beleg | steuerfrei |
| Auslage | Betrag | frei, mit Begründung | Beleg | je Art |
| Monatspauschale, Funktionszulage | Monat | wie heute (`SessionMonthlyRate`) | keiner | Aufwandsentschädigung |

Stunden: Sitzungsdauer (bei der Person Ankunft bis Abgang) plus Wegezeit-Pauschale, gerundet auf die halbe Stunde,
höchstens Stunden je Tag, nur im Zeitfenster der Satzung (etwa werktags 8 bis 19 Uhr). Landesprofile zu Beginn:
NRW (EntschVO, sachkundige Bürger:innen nach § 58 Abs. 3 GO NRW) und Niedersachsen (§ 44 NKomVG, für #753).

**Datenmodell**

- `SessionEntschaedigungsregel` (neu): Art, Personengruppen, Anlassarten (Gremiumsarten, Fraktionssitzung),
  optional Gremium und Körperschaft, Betrag bzw. Satz, Einheit, Höchstwerte je Einheit, Tag und Jahr, Nachweis,
  Steuerkennzeichen, Kontierung (Sachkonto, Kostenstelle, Finanzposition, Produkt), gültig ab und bis.
  `SessionAllowanceRate` bleibt als genauerer Satz für das Sitzungsgeld je Gremium und Funktion.
- `SessionEntschaedigungsprofil` (neu, je Person, alle Angaben verschlüsselt): Personengruppe (abgeleitet oder
  festgelegt), Kreditornummer im Finanzverfahren, Art des Verdienstausfalls, nachgewiesener Stundensatz mit
  Nachweis und Ablaufdatum, Arbeitgeber als Zahlungsempfänger, Entfernung zum Sitzungsort, übliches Verkehrsmittel.
- `SessionFraktionssitzung` und `SessionFraktionssitzungTeilnahme` (neu): gemeldete Sitzung einer Fraktion
  (`SessionOrganization` mit Art `faction`) mit Quelle (Work, Erfassung), Status (gemeldet, anerkannt, abgelehnt)
  und Anwesenheitsliste.
- `SessionAllowance` wird zum allgemeinen Posten erweitert, **ohne Daten zu verschieben**: neue Spalten `kind`
  (Bestand: `sitzungsgeld`), `tenant`, `person`, Menge, Einzelsatz, Steuerkennzeichen, Kontierung, Zahlungsempfänger,
  Belege, optionaler Bezug auf eine Fraktionssitzungs-Teilnahme. Die Anwesenheit wird von 1:1 zu 1:n mit
  Eindeutigkeit je Art. Neue Status: `confirmed` (von der Person bestätigt), `checked` (sachlich und rechnerisch
  richtig), `transferred` (übergeben), `returned` (Rückläufer). Bestehende Abläufe, Exporte und Tests laufen für
  `kind = sitzungsgeld` unverändert.

**A5 Finanzverfahren: direkte SAP-Anbindung**

- Ein Ausgangsadapter nach dem Adapter-Rahmen (`hub.adapters.OutboundAdapter`, Warteschlange `adapter`,
  Zustellprotokoll). Geschäftsregeln (Anordnung, Vier-Augen) bleiben in Session; der Adapter übersetzt nur.
- Je Mandant eine Verbindung wie beim Protokolldienst: Verfahren, Adresse (nur https, freigegebene Hosts),
  Zugangsdaten verschlüsselt, Buchungskreis, Belegart, Kontierung je Postenart, „Verbindung prüfen“.
- **SAP S/4HANA (Empfehlung):** Buchung eines Kreditorenbelegs je Person und Lauf über die SAP-Schnittstelle
  „Journal Entry – Post“ (Kommunikationsszenario SAP_COM_0002), Prüfung der Kreditornummer über die
  Business-Partner-API, Zahlstatus über eine tägliche Abfrage der Belegposten (Ausgleich = ausgezahlt). Unsere
  Laufreferenz steht im Referenzfeld des Belegs; vor jeder Buchung prüft der Adapter, ob es sie schon gibt
  (keine Doppelbuchung bei Wiederholung).
- **SAP ECC:** IDoc `ACC_DOCUMENT` als XML-Datei in ein Austauschverzeichnis (SFTP), Rückmeldung als Datei.
- Keine RFC-Anbindung: Das dafür nötige SAP-SDK ist proprietär und nicht mit unserer Lizenz und den Installationen
  bei Kommunen vereinbar.
- SEPA-Datei, CSV und neu der Kontoauszug-Import (camt.053) bleiben der Weg ohne SAP.

### Teil B: Vorlageneditor mit Hausvorlagen

- **Vorlagenarten je Mandant** (Rest von #150): Kürzel, Name, Nummernkreis, Pflichtfelder, Standard-Beratungsfolge,
  Hausvorlage. Die acht heutigen Arten werden je Mandant als Datensätze angelegt; Bestand bleibt unverändert.
- **Hausvorlage:** Briefkopf (Logo, Absender wie „Die Oberbürgermeisterin · Amt für Mobilität“, Kopf- und Fußzeile,
  Ränder, Schrift), Infoblock (Vorlagennummer, Datum, Federführung, Beratungsfolge als Tabelle, automatisch) und
  Gliederung: Abschnitte wie Beschlussvorschlag, Sachverhalt, Begründung, Finanzielle Auswirkungen, Klimarelevanz,
  je mit Pflicht-Kennzeichen und Mustertext mit Platzhaltern.
- **Editor:** dieselben Bausteine wie in Work (TipTap, Satz-Kette mit echten Seiten, Schriften), als eigene
  Session-Komponente. Abschnitte sind feste Blöcke mit gesperrter Überschrift; Platzhalter erscheinen als Felder
  mit dem aktuellen Wert; Textbausteine (`SessionTextBlock`) über ein Menü; Einfügen aus Word wird bereinigt;
  DOCX-Import; Ausgabe als PDF (Gotenberg) sowie DOCX und ODT im Hauslayout.
- **Speicherung:** Der Inhalt liegt als bereinigtes HTML mit gekennzeichneten Abschnitten. `main_text` und
  `resolution_text` bleiben als Klartext-Auszug erhalten und werden beim Speichern abgeleitet, damit Niederschrift,
  Beschlussauszug, OParl, Insight und Sitzungsmappe unverändert weiterlaufen. Fassungen (`SessionPaperVersion`)
  speichern zusätzlich das HTML; der Vergleich zeigt Änderungen je Abschnitt.
- Gemeinsames Bearbeiten in Echtzeit (#50) folgt später auf derselben Grundlage.

### Teil C: Ablage und DMS-Schnittstelle (Phasenmodell)

- **Führung wechselt beim Abschluss.** Solange ein Vorgang bearbeitet, beraten und veröffentlicht wird, führt
  mandari. Abschluss heißt je Dokumentart: Vorlage freigegeben, Niederschrift genehmigt, Beschluss gefasst
  (Beschlussauszug). Dann geht das Original an die E-Akte im DMS; in mandari bleibt eine schreibgeschützte,
  verknüpfte Kopie für Ratsarbeit und Veröffentlichung. Änderungen danach nur als neue Fassung mit erneuter
  Übergabe. Ohne DMS bleibt die Ablage in mandari führend.
- **Je Mandant einstellbar:** Übergabezeitpunkt je Dokumentart, Zielsystem (CMIS, xdomea, Ablage als Datei),
  Löschfrist der Kopie in mandari (Standard: keine).
- **Ablage in Session:** Akten entstehen automatisch: Vorgangsakte je Vorlage, Sitzungsakte je Sitzung, Gremienakte;
  dazu freie Ordner (Satzungen, Geschäftsordnung, Schriftverkehr). Metadaten je Dokument: Aktenzeichen nach dem
  Aktenplan des Mandanten, Dokumentart, Vertraulichkeit, Status (Entwurf, endgültig), Aufbewahrungsfrist. Ein
  Aktenplan je Mandant mit Zuordnungsregeln (Vorlagenart oder Gremium → Aktenzeichen).
- **Übergabe an das DMS** (Ausgangsadapter, ausgelöst durch das Abschluss-Ereignis): endgültige Dokumente samt
  Metadaten, nämlich freigegebene Vorlage mit Anlagen, Einladung, Sitzungsmappe, genehmigte Niederschrift und
  Beschlussauszüge.
  - CMIS 1.1 (Browser Binding) für DMS mit CMIS-Schnittstelle
  - xdomea (XÖV-Standard) als ZIP-Nachricht über SFTP oder WebDAV für DMS mit xdomea-Import und für die
    Aussonderung ans Archiv
  - Ablage als Datei plus Metadaten-XML als Rückfall
  - Die DMS-Kennung kommt zurück an das Dokument („Im DMS öffnen“); jede Übergabe steht im Übergabeprotokoll.
  - Ohne DMS: Aussonderung ans Archiv als xdomea-Nachricht nach Ablauf der Aufbewahrungsfrist.
- **Übernahme aus dem DMS:** Ein Dokument aus der E-Akte wird über CMIS gesucht und als Anlage übernommen (Kopie
  mit Verweis).
- **Abholen statt Liefern:** Akten und Dokumente stehen auch in der gemeinsamen Schnittstelle (`/api/mandari/v1/…`,
  OpenAPI) mit Änderungsfeed bereit, damit DMS-Hersteller selbst abholen können.

### Teil D: Oberfläche nach KERN

- Alle neuen Seiten im neuen Rahmen (`session/neu/`), mit den Cotton-Bausteinen und den KERN-Tokens aus #1796.
- Mehrschrittige Abläufe (Abrechnungslauf, Meldung einer Fraktionssitzung, Übergabe) als KERN-Aufgabenliste,
  Prüfansichten als Zusammenfassung, Hinweise und Fehler am Feld, Tabellen nach dem KERN-Tabellenbaustein.
- Abrechnung, Editor und Ablage am Handy bedienbar (#944); Prüfung bei 390 und 320 px.

### Teil E: Datenschutz und Sicherheit

- Bankdaten, Kreditornummer, Verdienstausfall-Angaben und Belege sind personenbezogen und verschlüsselt
  (Personenschlüssel, ADR 20261202). Sehen dürfen sie nur Rollen mit `manage_allowances` und die Person selbst.
- Zugangsdaten zu SAP und DMS nur verschlüsselt, nie in Logs; Adressen nur https auf freigegebene Hosts.
- Jede Übergabe, Anordnung und Änderung steht im Mandantenprotokoll (Hash-Kette).

## Lieferpakete

1. Entschädigung: Regeln, Personengruppen, Profile, neue Postenarten, Fraktionssitzungen, Prüfansicht (#152)
2. Finanzverfahren: Adapter-Grundlage, SAP S/4HANA, Rückmeldung, camt.053 (#593, #152)
3. Selbstauskunft „Meine Entschädigung“ (#152)
4. Vorlagenarten, Hausvorlage, Editor, PDF und DOCX (#150, #1774)
5. Ablage, Aktenplan, DMS-Adapter CMIS und xdomea (#154)

## Alternativen

- **Neues Postenmodell neben `SessionAllowance`.** Zwei Bestände mit gleicher Freigabe und gleichem Export. Verworfen;
  die Erweiterung ist additiv und behält jeden Datensatz.
- **SAP über RFC/BAPI.** Proprietäres SDK, Netzzugang ins Rechenzentrum. Verworfen.
- **Abschnitte als getrennte Textfelder statt eines Dokuments.** Einfacher, aber kein Seitenbild wie in Word und
  kein Hauslayout beim Schreiben. Verworfen am 09.12.2026.
- **mandari führt dauerhaft, das DMS bekommt nur die Endfassung.** Dauerhaft doppelte Datenhaltung und kein klares
  Original. Verworfen am 09.12.2026 zugunsten des Phasenmodells.
- **DMS führt, mandari verweist nur.** Sitzungsmappe, Offline-Nutzung, Veröffentlichung und Suche hingen an
  Verfügbarkeit und Tempo des DMS, zwei Rechtemodelle, Kommunen ohne DMS ausgeschlossen, Entwürfe entstehen ohnehin
  im Editor von mandari. Verworfen am 09.12.2026 (#154).

## Folgen

- `SessionAllowance` bekommt neue Spalten; Migration additiv, Test „Bestand vorher gleich nachher“.
- Der Adapter-Rahmen aus A9 wird mit dem ersten echten Ausgangsadapter gebaut.
- Der Work-Editor wird so geteilt, dass Work und Session dieselben Bausteine nutzen; Work verliert keine Funktion.

## Umsetzung Paket 1 (Stand 09.12.2026)

Gebaut wie oben beschrieben, mit diesen Abweichungen:

- **Vorschläge entstehen im Abrechnungslauf**, nicht schon beim Schließen der Sitzung. Der Lauf legt neben dem
  Sitzungsgeld die Posten aus Regeln und Profil an (Wegepauschale oder Fahrtkosten, Verdienstausfall,
  Haushaltsführung) und rechnet anerkannte Fraktionssitzungen mit ab. Die Rückfrage an die Person folgt mit der
  Selbstauskunft (Paket 3).
- **Kontingent für Fraktionssitzungen** ist eine Regel mit „höchstens im Jahr“ je Person, ohne eigene Anzeige.
- **Neue Status** (`confirmed`, `checked`, `transferred`, `returned`) und die **Kontierung** kommen mit dem
  Finanzverfahren (Paket 2). Bis dahin gilt der bisherige Ablauf: ausstehend, genehmigt (Vier-Augen-Prinzip),
  ausgezahlt; Posten mit verlangtem, aber fehlendem Nachweis werden nicht genehmigt.
- **Körperschaft** an der Regel fehlt noch; eine Regel gilt für den Mandanten, eine Gremiumsart oder ein Gremium.
- **Belege am Posten:** Der Posten speichert nur den Stand des Nachweises (nicht nötig, fehlt, liegt vor). Die Datei
  liegt an der Angabe, mit der die Person sie eingereicht hat (Paket 3, unten); Belege auf Papier bleiben außerhalb von
  mandari. Zu einer Bescheinigung oder Erklärung hält das Profil nur fest,
  bis wann sie gilt, nicht das Dokument selbst. Bis zu diesem Datum gilt der Nachweis für Verdienstausfall und
  Haushaltsführung als erbracht, im Lauf wie bei Posten von Hand. Einen Beleg, den eine Regel je Posten verlangt,
  ersetzt sie nicht. Ist das Profil gerade nicht lesbar (Tresor nicht erreichbar), legt der Lauf für die Person
  nichts an und meldet das; „Posten hinzufügen“ antwortet mit 503.
- **Rückfall auf ein älteres Image:** Ein Trigger füllt Mandant und Person aus der Anwesenheit, wenn ein älteres
  Image Posten ohne sie anlegt (Migration `session.0088`). Gibt es Posten einer neuen Art oder ohne Anwesenheit,
  sperrt `rueckfall_pruefen` den Rückfall (`apps/session/rueckfall.py`): Ältere Images zeigten sie als Sitzungsgeld.
- Befehle: `session.allowance_rule.save|delete`, `session.allowance_profile.save`,
  `session.faction_meeting.report|update|recognize|reject|delete`, `session.allowance.add|update`.
  Oberfläche nur im neuen Rahmen: Regeln und „Posten hinzufügen“ auf der Seite Sitzungsgelder, eigene Seite
  Fraktionssitzungen, Entschädigungsprofil auf der Personenseite.

## Umsetzung Paket 2a (Stand 09.12.2026)

Finanzverfahren mit SAP S/4HANA über die Datendrehscheibe (#593). Gebaut wie in A5 beschrieben, mit diesen
Abweichungen und Grenzen:

- **Weg über die Drehscheibe:** Session bündelt beim Übergeben die genehmigten Posten eines Zeitraums je Person zu
  einem Zahlungsauftrag (`SessionZahlungsauftrag`, Migration `session.0092`) und schreibt je Auftrag das Ereignis
  `session.payment.ordered`, auch wenn die Session-Ereignisse sonst ausgeschaltet sind. Der Ausgangsadapter
  `finanzverfahren.sap_s4` (`hub/adapters/finanzverfahren/sap_s4.py`) liest den Auftrag über die Abfrage
  `session.payment_order.export` (Referenz, Kreditornummer, Beträge je Postenart und Steuerart, keine Namen und keine
  Bankdaten) und meldet das Ergebnis über die Befehle `session.payment_order.confirm_transfer`, `.confirm_payment`,
  `.reject` und `.report_return` zurück. Diese Befehle sendet der Adapter als `system:adapter.finanzverfahren.sap_s4`, nur im Prozess;
  über die Schnittstelle kann sie auch eine Integrationsplattform der Kommune mit dem Recht „Sitzungsgeld verwalten“
  senden. Die Anbindung (Adresse, Buchungskreis, Belegart, Kontierung, Kommunikationsbenutzer und Kennwort) liegt
  verschlüsselt bei der Drehscheibe (`hub_adapter_anbindung`); Session nimmt nur das Formular entgegen
  (`session.finance_connection.configure|check`).
- **Referenz** ist die bisherige Export-Referenz (`SG-2026-0004`, höchstens 16 Zeichen für das Referenzfeld des
  Belegs). Die Posten tragen sie wie beim SEPA-Export; damit greifen alle Sperren gegen Storno und doppelten Export.
- **Status:** Statt `confirmed` und `checked` kommen in Paket 2a nur `transferred` (übergeben, SAP hat gebucht) und
  `returned` (Rückläufer). Bestätigung durch die Person und sachliche Prüfung folgen mit der Selbstauskunft
  (Paket 3). Lehnt SAP ab (Kreditor unbekannt oder gesperrt, Kontierung fehlt, Beleg abgelehnt), sind die Posten
  wieder genehmigt und offen; ein Rückläufer geht nach einer Kontoänderung zurück in die Genehmigung. Gibt es Posten
  in den neuen Ständen oder überhaupt Zahlungsaufträge, sperrt `rueckfall_pruefen` den Rückfall auf ein älteres Image
  (dessen Modell kennt die Aufträge nicht, ihr Fremdschlüssel verhinderte das Löschen eines Mandanten); gezählt wird in
  einer Anweisung. Die Codes der Ablehnung und des Rückläufers sind feste Listen (Enum in den Verträgen); abgelehnt
  wird nur mit endgültigem Grund, ein unklarer Ausgang (nicht lesbar, nicht erreichbar) ist keine Ablehnung.
- **Kreditornummer:** Eine neue Kreditornummer setzt die Genehmigung offener Posten an die Person zurück (wie eine
  Kontoänderung); während ein Auftrag der Person übergeben wird, ist sie gesperrt. Ausstehende Posten sperrt die
  Änderung vorher, damit eine gleichzeitige Genehmigung entweder zurückgesetzt wird oder erst nach der Änderung
  festgeschrieben wird.
- **Keine Doppelbuchung:** Der Adapter sucht vor jeder Buchung einen Kreditorposten mit der Referenz; das
  Zustellprotokoll verhindert eine zweite Zustellung desselben Auftrags. Als eigener Beleg zählt nur ein Kreditorposten
  mit Referenz, Kreditor und Betrag des Auftrags. Eine Antwort ohne Beleg gilt nur mit Fehler im Protokoll von SAP als
  Ablehnung; unlesbare oder unvollständige Antworten sind ein unklarer Ausgang und werden wiederholt, die Posten bleiben
  gebunden. Die Suche nach dem Beleg liest alle Seiten der Treffer, auch wenn fremde Belege dieselbe Referenz tragen.
  Eine Änderung der Anbindung macht aus einem unklaren Ausgang keine Ablehnung: Ausgeschaltet nach einem ersten
  Versuch wartet der Auftrag, und System und Buchungskreis (`OutboundAdapter.ziel`) lassen sich weder ändern noch
  leeren, solange etwas offen ist (`OutboundAdapter.ungeklaert`; bei SAP: Zustellung eines Auftrags läuft oder wird
  wiederholt, oder ein gebuchter Beleg ist noch nicht ausgezahlt, weil der Abgleich nur das aktuelle Ziel liest).
  Ausschalten mit stehenden Angaben und ein neues Kennwort gehen immer. Der Adapter liest die Anbindung erst nach dem Vermerk des Versuchs im Protokoll und unter derselben
  Zeilensperre wie das Speichern; ein gleichzeitiger Wechsel sieht den Versuch also immer. Ein Buchungskreis eines Systems gehört genau einem Mandanten, auch wenn dessen Anbindung
  ausgeschaltet ist oder er gewechselt hat, nachdem dort schon gebucht wurde (frühere Ziele verschlüsselt in der
  Anbindung), weil jeder Mandant seine Referenzen selbst zählt. Erfasser des Belegs (`CreatedByUser`) ist der
  Kommunikationsbenutzer.
- **Abgleich:** Der tägliche Abgleich (`manage.py finanzverfahren_abgleich`, 06:20 Uhr) geht seitenweise durch alle
  offenen Aufträge (`session.payment_order.open` mit `after`), meldet ausgeglichene Kreditorposten als ausgezahlt und
  holt Rückmeldungen nach, die nach der Zustellung nicht ankamen (aus dem Zustellprotokoll oder über den Beleg in
  SAP). Scheitert er bei einer Anbindung oder nimmt Session eine Rückmeldung nicht an, endet der Lauf mit Fehler.
- **Nicht über SAP:** Posten an den Arbeitgeber gehen weiter über die SEPA-Datei, ebenso Personen ohne
  Kreditornummer. Posten in einer anderen Währung als Euro bleiben offen (Aufträge und Belege sind in Euro). Monatspauschalen, SAP ECC (IDoc), SEPA-Zahlungsaufträge und der Kontoauszug-Import (camt.053)
  folgen in Paket 2c.
- **Grenzen:** Die Pfade der Dienste sind die Vorgaben von SAP S/4HANA Cloud und lassen sich je Anbindung ändern.
  Getestet ist gegen eine Nachbildung der Dienste. Ein Test gegen ein echtes SAP-System einer Kommune steht noch aus.

## Umsetzung Paket 2c, Kontoauszug (Stand 31.12.2026)

Der Weg ohne Finanzverfahren schließt sich: SEPA-Datei erzeugen, Kontoauszug einlesen, Auszahlung und Rückläufer
sehen (#593).

- **„Ausgezahlt“ heißt ausgezahlt.** Bisher setzte schon der SEPA-Export die Posten auf `paid`, obwohl die Bank noch
  nichts überwiesen hatte. Jetzt stehen sie danach auf `transferred` (übergeben), wie bei SAP; `paid` folgt erst aus
  dem Kontoauszug oder einer Bestätigung von Hand. Der CSV-Export ändert weiter keinen Status. Posten aus Exporten
  vor 0.16 bleiben ausgezahlt.
- **Überweisung als eigener Datensatz:** `SessionUeberweisung` (Migrationen `session.0106` und `.0107`), eine je
  Empfänger einer SEPA-Datei, für Sitzungsgeld und Monatspauschalen. Ihre Kennung (`SG-2026-0004-0001`) steht als
  EndToEndId in der Datei und kommt im Kontoauszug zurück. Name und IBAN braucht der Abgleich nicht.
- **Kontoauszug:** camt.053 und camt.054 in jeder Fassung, als XML oder ZIP. camt.052 ist abgelehnt, weil
  vorgemerkte Umsätze keine Auszahlung belegen. Das Konto des Auszugs muss das Auftraggeberkonto sein. Die Datei wird
  im Arbeitsspeicher gelesen; an den Befehl gehen nur Buchungen mit einer eigenen Kennung, alles andere wird weder
  gespeichert noch protokolliert.
- **Sammelbuchung:** Bucht die Bank eine Datei in einer Summe, gilt sie als ausgezahlt, wenn Referenz und Summe
  stimmen. Weicht die Summe ab, ändert sich nichts und die Seite nennt die Abweichung.
- **Rückläufer:** Eine Gutschrift mit Rückgabegrund setzt die Überweisung auf „zurückgekommen“ und die Posten auf
  `returned`. Ein neues Konto der Person bringt sie zurück in die Genehmigung; „Noch einmal auszahlen“ tut das ohne
  neues Konto. Den Rückgabegrund der Bank (ISO 20022) bildet mandari auf
  fünf eigene Gründe ab; Text der Bank wird nicht übernommen.
- **Mehrfach einlesen** ändert nichts: Eine Überweisung geht nur von übergeben auf ausgezahlt und von dort oder direkt
  auf zurückgekommen, nie zurück.
- **Ohne elektronischen Kontoauszug** bestätigt die Kasse eine Datei mit Datum und erfasst Rückläufer einzeln.
- Befehle `session.payment.import_statement|confirm|report_return|reissue`, damit auch das Buchungsprogramm der Kommune
  den Stand melden kann. Seite „Überweisungen“ unter Sitzungsgelder.
- **Offen aus Paket 2c:** Monatspauschalen über SAP und SAP ECC (IDoc), wenn eine Kommune sie braucht.

## Umsetzung Paket 3, Selbstauskunft (Stand 31.12.2026)

„Meine Entschädigung“ (`/session/mandat/<mandant>/entschaedigung/`, #152): eigene Posten je Jahr, Abrechnungsmitteilung
und Jahresbescheinigung als PDF.

- **Zugang ist die Verknüpfung.** Es zählt allein `SessionPerson.account`, nie eine gleiche E-Mail-Adresse und nie eine
  Rolle; auch die Verwaltung erhält dort 404 und nutzt ihre eigenen Seiten. Nach dem Mandatsende bleibt die Seite,
  solange die Verknüpfung besteht: Die Bescheinigung für das letzte Jahr entsteht erst danach.
- **Zwei Zählweisen, beide benannt.** Übersicht und Mitteilung zählen nach dem Tag des Anlasses wie die Jahresübersicht,
  die Bescheinigung nach dem Tag der Auszahlung. Erstattungen an den Arbeitgeber stehen getrennt und nicht in der Summe.
- **Keine steuerliche Bewertung.** Die Bescheinigung nennt die Einordnung, die die Verwaltung je Posten hinterlegt hat.
- **Work fragt, Session antwortet:** Die Abfrage `session.mandate.own` nennt Verwaltung und Adresse der Seite, keine
  Beträge.

## Umsetzung Paket 3, Angaben selbst einreichen (Stand 31.12.2026)

Unter „Meine Entschädigung“ reicht die Person Kilometer, Stunden oder einen Beleg ein (#152, Story 8). Die Verwaltung
prüft sie unter Sitzungsgelder › Eingereichte Angaben.

- **Angabe und Posten sind getrennt.** Eine Angabe (`SessionEntschaedigungsangabe`) ist, was die Person meldet; einen
  Posten gibt es erst, wenn die Verwaltung sie übernimmt. So zählt nichts Ungeprüftes in Summen, Übergaben und
  Bescheinigungen.
- **Nur, wofür es eine Regel gibt:** Zur Wahl stehen die Arten, für die eine Entschädigungsregel gilt oder im letzten
  Jahr galt; am Tag des Anlasses muss eine gelten. Ohne solche Regel fehlt der Weg ganz.
- **Anlass** ist eine eigene anrechenbare Anwesenheit, die eigene Teilnahme an einer Fraktionssitzung oder ein anderer
  Tag mit Beschreibung, höchstens ein Jahr zurück. Je Anlass und Art ist höchstens eine Angabe offen.
- **Dieselbe Rechnung wie im Lauf:** Übernehmen legt den ausstehenden Posten über `session.allowance.add` an oder ändert
  den offenen Posten desselben Anlasses über `session.allowance.update`. Regel, Höchstbetrag und Nachweis gelten
  unverändert, bei einem vorhandenen Posten die Regel, die an ihm steht; wer übernimmt, setzt fest und genehmigt nicht
  selbst. Genehmigte und übergebene Posten bleiben unberührt.
- **Mehrere Belege zu einem Anlass:** Je Anlass und Art gibt es einen Posten. Ein weiterer Beleg kommt zu dessen Betrag
  dazu, zusammen höchstens bis zum Höchstbetrag der Regel. Ist der Posten schon genehmigt, reicht die Person den Beleg
  unter „Anderer Tag“ mit demselben Datum ein; das sagt ihr das Formular.
- **Hinweise statt Sperren:** andere Entfernung im Profil, mehr Stunden als Anwesenheit und Regel ergeben, erreichte
  Höchstzahl, Wegepauschale zum selben Anlass. Entscheiden soll die Verwaltung, nicht die Software.
- **Ablehnen** braucht eine Begründung, die die Person liest. Auch einen Hinweis zur Übernahme liest sie. Offene Angaben
  zieht sie selbst zurück; dabei verschwindet auch der Beleg.
- **Datenschutz:** Beschreibung, Dateiname und Begründung tragen den Schlüssel der Person, der Beleg einen eigenen. Er
  steht in der Auskunft und wird mit den übrigen Daten der Person gelöscht (`privacy_service`), spätestens mit ihr.
- Befehle `session.allowance_claim.submit|withdraw|accept|reject`.

## Umsetzung Paket 3, Fraktionssitzungen aus Work melden (Stand 31.12.2026)

Hat der Vorstand die Teilnahme an einer Fraktionssitzung bestätigt, meldet er sie auf der Seite der Sitzung in einem
Schritt an die verbundene Verwaltung (#152). Sie erscheint dort unter „Fraktionssitzungen“ zum Anerkennen oder Ablehnen.

- **Weg:** Befehl `session.faction_meeting.submit` (Work → Session, wie beim Einreichen eines Antrags). Session liest
  Tag und Anwesende selbst über die Abfrage `work.factionmeeting.confirmed_attendance` und verwirft jedes Konto, das
  dort nicht als bestätigt anwesend steht. Work kann also niemanden melden, der nicht da war.
- **Wer meldet:** wer in Work die Teilnahme bestätigen darf (Vorsitz und Vorstand), in einer Organisation mit gültiger
  Verbindung zur Verwaltung. Work zeigt den Schritt nur, wenn die Verwaltung Fraktionssitzungen vergütet (Regel für den Anlass
  „Fraktion“ oder Sitzungsgeld an der Fraktion).
- **Zuordnung wie bei den Ladungen:** über das verknüpfte Mandatskonto, sonst über die bestätigte E-Mail-Adresse, wenn
  sie bei der Verwaltung nur eine Person ohne eigenes Konto trägt. Nie über den Namen. Wen die Verwaltung nicht kennt,
  nennt der Dialog; sie trägt die Person bei Bedarf selbst nach.
- **Datensparsam:** Übertragen werden Tag, Uhrzeiten, Art und die Konten der Anwesenden. Titel, Tagesordnung, Gäste und
  Abwesende bleiben in Work; eine Bezeichnung geht nur mit, wenn der Vorstand sie einträgt.
- **Eine Meldung je Sitzung:** Ihre Kennung folgt aus Mandant und Sitzung. Erneutes Melden ändert die vorhandene, bis
  die Verwaltung entschieden hat; danach steht sie fest. Eine Ablehnung liest der Vorstand mit Begründung in Work.

## Umsetzung Paket 5b (Stand 09.12.2026)

Übergabe an das DMS über die Datendrehscheibe (#154), aufbauend auf der Ablage aus Paket 5a und dem Rahmen für
Ausgangsadapter aus Paket 2a. Gebaut wie in Teil C beschrieben, mit diesen Entscheidungen und Grenzen:

- **Weg über die Drehscheibe:** Ein Abschluss (Freigabe der Vorlage, Beschluss, Genehmigung der Niederschrift,
  Versand der Ladung, je nach Fachregel) legt je Akte eine Übergabe an (`SessionAblageUebergabe`, Migration
  `session.0093`): welche Dokumente in welcher Fassung, Anlass, Stand. Ab da sind die Dokumente schreibgeschützt.
  Schreibschutz, Übergabe und Ereignis entstehen in einer Transaktion. Liefert mandari selbst, entsteht das Ereignis
  `session.record.transfer_requested`. Die Ausgangsadapter `dms.cmis`, `dms.xdomea` und `dms.datei`
  (`hub/adapters/dms/`) lesen Angaben und Inhalte über die Abfragen `session.record_transfer.export` und
  `session.record_transfer.file`; beide stehen nur den Adaptern offen. Zurück melden sie über
  `session.record.confirm_transfer` (Kennungen im DMS, Adresse „Im DMS öffnen“) oder `session.record.reject` (fester
  Code). Holt das DMS selbst ab, entsteht kein Ereignis: Die Schnittstelle der Ablage nennt die laufende Übergabe je
  Akte (`uebergabe`), und das DMS meldet über dieselben Befehle mit dem Recht „Einstellungen verwalten“. Die
  Anbindung je Zielsystem (Adresse, Zielordner, Benutzer, Kennwort; bei CMIS Repository und Adressmuster, bei xdomea
  die empfangende Stelle) liegt verschlüsselt bei der Drehscheibe. Session nimmt nur das Formular entgegen
  (`session.dms_connection.configure|check`). Wie der SAP-Adapter lesen die DMS-Adapter die Anbindung erst beim
  Zustellen, nach dem Vermerk des Versuchs und unter der Sperre der Anbindung (`anbindungen.lesen_zum_zustellen`);
  Zugangsdaten stehen so nie in der Nachricht.
- **Ablehnung und neuer Versuch:** Lehnt das DMS ab, führt wieder mandari, und der Grund steht im Übergabeprotokoll.
  „An das DMS übergeben“ auf der Akte (`session.record.transfer`) legt eine neue Übergabe an. Eine neue Übergabe
  statt einer Wiederholung, weil das Zustellprotokoll einen abgeschlossenen Schlüssel nie erneut zustellt.
  Vorübergehende Fehler (Ausfall, Überlast) wiederholt die Warteschlange; die Übergabe läuft so lange weiter.
- **Übergabeprotokoll ohne Klartext:** Je Übergabe stehen Zielsystem, Anlass, Stand und ein fester Fehlercode im
  Klartext; einen unbekannten Code speichert Session als `sonstiges`. Die Liste der Dokumente mit Fassung und die
  Kennung im DMS sind wie jeder Text des Mandanten verschlüsselt. Ein eingefrorenes Dokument nennt nur die Kennung
  seiner Sitzung oder seines TOPs (`SessionFile.erzeugt_aus`), eindeutig zusammen mit der Dokumentart.
- **Keine Doppelablage:** Je Übergabe genau eine Zustellung. CMIS markiert jedes Dokument mit
  `mandari:<Kennung>:<Fassung>` in `cmis:description`. Nach einem Ausfall zwischen Ablage und Rückmeldung meldet der
  Adapter deshalb die vorhandene Kennung, statt erneut anzulegen. xdomea und Datei legen unter festen Namen ab; eine
  erneute Zustellung überschreibt dieselben Dateien, das xdomea-Paket ist Byte für Byte gleich.
- **Eingefrorene Dokumente:** Niederschrift (interne Fassung), Einladung (ohne Einwahldaten) und Beschlussauszug
  entstehen beim Abschluss mit den vorhandenen PDF-Erzeugern. Sie werden nichtöffentliche Dokumente der Akte, der
  Beschlussauszug in der Vorgangsakte seiner Vorlage. Ändert sich der Inhalt später (Nachladung), entsteht eine neue
  Fassung. Scheitert das Erzeugen, bleibt der fachliche Schritt gültig, und „An das DMS übergeben“ holt fehlende
  Dokumente nach. Nicht dabei: die Sitzungsmappe (sie entsteht im Hintergrund, beim Abschluss gibt es keinen
  verlässlichen Erzeuger) und der Vorlagentext als PDF (kommt mit dem Editor, #1863).
- **xdomea 4.0.0, Abgabe 0401:** Für die Übergabe an das DMS dient `Abgabe.Abgabe.0401`. Sie überträgt Schriftgut
  mit Akte, Dokumenten und Fassungen an eine andere Stelle, so wie Session der E-Akte zuliefert, und die
  xdomea-Importe der DMS lesen sie. Näher am laufenden Betrieb wäre `FVDaten.SGOAblegen.0605` (Fachverfahrensdaten
  austauschen: ein Fachverfahren legt Dokumente in einer vorhandenen E-Akte ab, Antwort 0630 mit der Kennung im
  DMS). 0605 braucht aber die Antwortnachricht und die Zuordnung der Kennungen. Sie kommt deshalb später als eigene
  Funktion je Anbindung dazu, ebenso xdomea 5.0.0. Dafür sind Kopf, Akte, Dokument und Metadaten in `xdomea_paket`
  gemeinsame Bausteine, und jede Nachricht hat ihre eigene Funktion. Mit der Abgabe gilt die Akte als übernommen,
  sobald das Paket im Austauschordner liegt; als Kennung im DMS dient die `xdomeaUUID`. Die Importbestätigung 0402
  wertet mandari noch nicht aus.
- **Aussonderung 0503:** Auf der Akte lädt „Aussonderungspaket herunterladen“ die Nachricht
  `Aussonderung.Aussonderung.0503` mit allen Dokumenten für das Archiv herunter. Das geht nur mit „Einstellungen
  verwalten“ und nur für Personen, die jedes Dokument der Akte sehen; der Abruf steht immer im Prüfprotokoll. Das gilt
  auch ohne DMS. Anbieten und Bewerten (0501, 0502), die Rückmeldung des Archivs (0506) und das Löschen nach der
  Übernahme sind Folgepunkte.
- **Nur WebDAV:** xdomea und Datei gehen über WebDAV (PROPFIND, MKCOL, PUT), ohne neue Abhängigkeit. SFTP ist ein
  Folgepunkt.
- **Feed:** Das Änderungsprotokoll hält zwölf Monate. Ein älterer Cursor ergibt 410, und das DMS liest dann den
  Bestand neu. `manage.py ablage_feed_aufraeumen` löscht ältere Einträge täglich.
- **Oberfläche:** Einstellungen › Ablage und DMS › DMS-Anbindung mit Anbindung, „Verbindung prüfen“ (liest nur,
  legt nichts an) und den letzten Übergaben; das Kennwort erscheint nie wieder. Die Akte zeigt ihre Übergaben und
  „An das DMS übergeben“. Die Anlagenliste an Vorlage und Sitzung zeigt den Führungsstatus und „Im DMS öffnen“ und
  bietet bei schreibgeschützten Kopien kein Löschen und während der Übergabe kein Ersetzen an. Vorlage und Sitzung
  verweisen auf ihre Akte.
- **Grenzen:** Getestet gegen eine Nachbildung von CMIS-Repository und WebDAV-Server. Ein Test gegen ein echtes DMS
  einer Kommune steht noch aus. Die Übernahme aus dem DMS (Teil C) ist noch nicht gebaut.
