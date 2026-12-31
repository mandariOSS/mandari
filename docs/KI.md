# KI-Funktionen: Assistent, MCP-Server und Kennzeichnung

Stand: 11/2026 (Issues #899, #938, #950, #1208, #1222, #1488). Diese Notiz fasst zusammen, wie mandari Sprachmodelle
einsetzt: den KI-Assistenten im Bürgerportal, den MCP-Server für KI-Werkzeuge anderer Anbieter, beide mit denselben
Werkzeugen, und die Kennzeichnung aller KI-Texte nach EU AI Act Art. 50.

## 1. Überblick, Anbieter und Rollen

Der **KI-Assistent** beantwortet Fragen zu Sitzungen, Tagesordnungen, Vorlagen, Beschlüssen, Gremien und Personen
der gewählten Kommune (Seite `/insight/chat/`, Endpunkt `POST /insight/chat/api/message/`). Er arbeitet mit
**Werkzeugen** (OpenAI-kompatibles Function Calling) statt mit Volltext: Das Modell fragt die strukturierten
Ratsdaten ab und verlinkt die Insight-Seiten in seiner Antwort. Der **MCP-Server** stellt dieselben Werkzeuge über
das [Model Context Protocol](https://modelcontextprotocol.io) bereit (Abschnitt 4).

| Datei | Inhalt |
|-------|--------|
| `insight_ai/services/chat_service.py` | Ablauf je Frage: Systemprompt, Werkzeugrunden, Antwort, Verbrauch |
| `insight_ai/services/chat_tools.py` | Beschreibung und Umsetzung der Werkzeuge, Quellen-Kacheln |
| `insight_ai/services/prompts.py` | Systemprompt mit Datum, Wochentag, Uhrzeit und Kommune |
| `insight_ai/providers/openai_kompatibel.py` | `OpenAIKompatiblerProvider.chat_with_tools`: eine Runde mit Werkzeugen, Ausweichmodell, Antwort ohne Werkzeuge |
| `insight_ai/providers/__init__.py` | `get_insight_provider()`: Endpunkt des Bürgerportals aus der zentralen KI-Konfiguration (Issue #950); `get_summary_provider()`: Anbieter der Zusammenfassungen |
| `insight_ai/mcp.py` | MCP-Server |
| `hub/ris/selectors.py` | Lese-Fassade, Abschnitt „Öffentlicher Bestand“ |
| `insight_core/views/chat.py` | Endpunkt des Assistenten: Einwilligung, Nutzungsgrenzen, Filter, Protokoll |

**Anbieter.** Es gibt keinen fest eingebauten Anbieter (Issue #950). mandari nutzt das Sprachmodell eines Anbieters,
das über eine OpenAI-kompatible Schnittstelle angebunden ist (`apps.common.ki_anbieter`, Admin → KI-Einstellungen):
Anbieter, Bürgerportal-Modell, Ausweichmodell, Schlüssel und Antwortlänge stehen dort, die Adresse muss in
`KI_ERLAUBTE_HOSTS` stehen. Ohne Einrichtung zeigt das Bürgerportal keinen Chat, und es geht keine Anfrage hinaus.
Für die Zusammenfassungen öffentlicher Dokumente kann der Betreiber stattdessen die Claude API von Anthropic wählen
(Issue #1208, `get_summary_provider()`). Dieselbe Anfrage im Tagesbatch prüft dann auch die automatisch gefundenen
Orte eines Vorgangs (Issue #1222, `insight_core/services/verortung_pruefung.py`). Bei Claude erfolgt die
Verarbeitung auch außerhalb der EU (USA).

**Namen und Kontaktdaten bleiben in mandari.** Die Schreibhilfe und der Chat im Editor von Work ersetzen sie vor jedem
Aufruf durch Platzhalter wie `[Name 1]` oder `[Telefon 1]` und setzen die Angaben in die Antwort wieder ein
(`apps/common/pseudonyme.py`, Issue #2076). Die Zuordnung liegt nur für die Dauer des Aufrufs im Arbeitsspeicher. Erkannt
werden Mitglieder der Organisation, Namen nach einer Anrede, unter einer Grußformel und nach „mein Name ist“, dazu
E-Mail-Adressen, Rufnummern, IBAN, Kartennummern und vollständige Anschriften. Beim Antwortentwurf wird der Name unter
der Anfrage ersetzt; Namen im Text bleiben, weil das Modell nach ihnen in den Ratsdaten sucht. Namen ohne einen solchen
Hinweis erkennt mandari nicht. Ausgenommen ist der Website-Assistent: Er bearbeitet Inhalte, die für die
Veröffentlichung bestimmt sind.

**Rollen nach Art. 50.** mandari baut die KI-Funktionen selbst und ist damit **Anbieter** nach Abs. 1 und 2. Das gilt
auch für die quelloffene Software, die Dritte selbst betreiben. **Betreiber** nach Abs. 4 ist, wer die Plattform
einsetzt und KI-Text veröffentlicht. Auf mandari.de ist das für Insight mandari selbst. Bei Work ist es die Fraktion
bzw. Organisation. Betreibt eine Kommune oder Partei mandari selbst, ist sie Betreiberin. Die Kennzeichnung ist in
der Software eingebaut, damit Betreiber sie nicht selbst nachrüsten müssen.

## 2. KI-Assistent im Bürgerportal

### Ablauf

1. Der Endpunkt prüft Einwilligung, Nutzungsgrenzen (Gäste 5 am Tag/10 in der Woche, im gebuchten Kommunenportal 20/60,
   Konten 25/100) und die Filter für personenbezogene Angaben und Anweisungsversuche.
2. Der Systemprompt nennt das heutige Datum (Europe/Berlin), Wochentag, Uhrzeit, Beginn und Ende der laufenden
   Woche und die Kommune. Er verlangt Sie-Form, den Produktnamen „mandari Insight“ und Links auf die
   Insight-Seiten; Verweise auf fremde Kalender sind ausgeschlossen, wenn die Daten in mandari stehen.
3. Höchstens `INSIGHT_CHAT_MAX_TOOL_ROUNDS` Runden (Standard 4) ruft das Modell Werkzeuge auf, je Runde höchstens
   fünf. Danach oder bei Ablauf der Zeit folgt eine abschließende Runde ohne Werkzeuge (`tool_choice: none`). Das
   Zeitlimit je Antwort ist `INSIGHT_CHAT_TIME_LIMIT_SECONDS` (Standard 90 s).
4. Die Quellen-Kacheln unter der Antwort sind die Einträge aus den Werkzeugergebnissen, die die Antwort verlinkt;
   verlinkt sie keinen, die Einträge der Detailwerkzeuge.

Eine Frage zählt für die Nutzungsgrenzen einmal, unabhängig von der Zahl der Runden. Scheitert eine Antwort,
nachdem schon Modellaufrufe gelaufen sind, zählt sie trotzdem, mit ihrem Verbrauch.

**Kostenbremse:** Vor jeder Frage summiert der Endpunkt Modellaufrufe und Token aller Chat-Nutzungen seit Mitternacht
(alle Besucher und Konten zusammen). Ist `INSIGHT_CHAT_DAILY_MAX_CALLS` oder `INSIGHT_CHAT_DAILY_MAX_TOKENS`
erreicht, geht bis zum nächsten Tag keine Anfrage mehr an den Anbieter; die Seite meldet, dass das Kontingent für
heute ausgeschöpft ist (HTTP 503, `daily_budget_reached`). Die Nutzungsgrenzen je Besucher lassen sich über viele
Adressen umgehen, die Tagesobergrenze nicht. Eine laufende Antwort kann sie um höchstens eine Antwort überschreiten.

**Gebuchtes Kommunenportal:** Hat eine Kommune ein eigenes Portal ([KOMMUNENPORTAL.md](KOMMUNENPORTAL.md), Abschnitt 5),
entscheidet dessen Schalter statt `INSIGHT_KI_ASSISTENT`, und statt der gemeinsamen Tagesobergrenze gilt sein Kontingent
„Antworten am Tag“. Der Verbrauch zählt getrennt (`ChatUsage.kommunenportal`): Das gemeinsame Bürgerportal kann das
Kontingent einer Kommune nicht aufbrauchen und umgekehrt.

**Modell und Ausweichmodell.** Die Werkzeugrunden setzen nur eine OpenAI-kompatible Schnittstelle mit Function
Calling voraus (`OpenAIKompatiblerProvider`, dieselbe Klasse wie für die Verortung und für die Zusammenfassungen,
sofern dort nicht Claude gewählt ist). Ein Planungsschritt mit JSON-Ausgabe ist nicht nötig. Das Ausweichmodell gilt
wie bei allen KI-Aufrufen des Bürgerportals nur nach 404, 408, 429, 5xx oder Zeitüberschreitung. Lehnt der Anbieter
Werkzeuge ab (HTTP 400/422), antwortet dasselbe Modell ohne sie, der bisherige Verlauf geht als Text mit. Scheitert
eine Werkzeugrunde ganz, antwortet die Schlussrunde mit den bis dahin geholten Ergebnissen.

**Günstigeres Modell:** Die Werkzeugwahl ist eine einfache Zuordnung (Frage → Werkzeug und Argumente); dafür genügt
technisch ein Modell ohne Denkphase, die Schleife ist vom Modell unabhängig getestet. Ob die Qualität mit echten
Fragen reicht, zeigt ein Vergleich im Betrieb: das Bürgerportal-Modell in den KI-Einstellungen umstellen und die
Verbrauchswerte sowie Stichproben der Antworten vergleichen. Ein eigenes Modell nur für die Werkzeugrunden gibt es
nicht.

### Einstellungen des Assistenten

| Variable | Standard | Wirkung |
|----------|----------|---------|
| `INSIGHT_KI_ASSISTENT` | true | Assistent im gemeinsamen Bürgerportal; gebuchte Kommunenportale haben einen eigenen Schalter |
| `INSIGHT_CHAT_MAX_TOOL_ROUNDS` | 4 | Runden mit Werkzeugen je Antwort |
| `INSIGHT_CHAT_TIME_LIMIT_SECONDS` | 90 | Zeitlimit je Antwort (mindestens 45) |
| `INSIGHT_CHAT_DAILY_MAX_CALLS` | 500 | Modellaufrufe aller Antworten zusammen je Tag, ohne gebuchte Kommunenportale (Kostenbremse, mindestens 1) |
| `INSIGHT_CHAT_DAILY_MAX_TOKENS` | 1.000.000 | Token aller Antworten zusammen je Tag, ohne gebuchte Kommunenportale (Kostenbremse, mindestens 1) |
| `INSIGHT_CHAT_MAX_CONCURRENT` | 8 | Antworten, die zugleich laufen dürfen; je Besucher läuft ohnehin nur eine (mindestens 1) |

Die Standardwerte der Kostenbremse reichen nach der Messung unten (2 bis 4 Modellaufrufe und 3.000 bis 8.000 Token
je Frage) für etwa 125 bis 250 Fragen am Tag. Sie sind bewusst knapp; den Kostenrahmen legt der Betreiber fest.

### Verbrauch

Je Antwort protokolliert der Dienst Eingabe- und Ausgabe-Token, Runden, Werkzeuge und Modelle (Log
`insight_ai.services.chat_service`, Felder `chat_prompt_tokens`, `chat_completion_tokens`, `chat_rounds`,
`chat_tool_calls`) und speichert Eingabe-, Ausgabe-Token und Modellaufrufe in `ChatUsage` (Verwaltung →
Chat-Nutzungen; Migration `insight_core 0058`). Dieselben Werte nutzt die Kostenbremse.

Messung: `insight_ai/tests/test_token_messung.py` (lokal gezählt, Anbieter gemockt, drei Zeichen je Token;
`pytest -s` druckt die Tabelle).

| Frage | Token | Modellaufrufe |
|---|---:|---:|
| Welche Sitzungen finden diese Woche statt? | 3.771 | 2 |
| Was steht morgen im Rat auf der Tagesordnung? | 5.126 | 2 |
| Wie ist der Stand von Vorlage V/2026/0123? | 3.310 | 2 |
| Was wurde zum Radweg an der Musterstraße beschlossen? | 7.739 | 4 |
| Welche Ausschüsse gibt es? | 3.065 | 2 |

Die vierte Frage ist der ungünstige Fall mit Dokumentabschnitt; mit dem Beschlusstext aus `vorgang` genügen drei
Aufrufe. Echte Tokenizer zählen Kennungen (UUID in Links) teurer als drei Zeichen je Token.

## 3. Werkzeuge

Assistent und MCP-Server nutzen dieselben Werkzeuge (`insight_ai/services/chat_tools.py`). Im MCP-Server nennt jedes
Werkzeug zusätzlich die Kommune (`kommune`: Kurzname aus `kommunen` oder Kennung einer gelisteten Kommune); im
Assistenten gilt die gewählte Kommune. `kommunen` gibt es nur im MCP-Server.

| Werkzeug | Liefert | Argumente |
|----------|---------|-----------|
| `kommunen` | gelistete Kommunen mit Kurzname, ohne abgeschaltete oder zurückgenommene (nur MCP) | `suchtext?` |
| `sitzungen_im_zeitraum` | Sitzungen (höchstens 92 Tage, 30 Einträge) als Zeilen „Beginn \| Gremium \| Ort \| Link“; mit `tagesordnung=true` bei bis zu drei Sitzungen gleich die Tagesordnungen | `von`, `bis`, `gremium?`, `tagesordnung?` |
| `sitzung` | Sitzung mit Tagesordnung (Punkte, Ergebnisse, beratene Vorlagen) | `id` |
| `vorgaenge_suchen` | Vorgänge mit Stand-Satz; trifft die Drucksachennummer genau einen Vorgang, gleich dessen Einzelheiten | `text`, `von?`, `bis?`, `gremium?` |
| `vorgang` | Stand, Beratungsfolge, Beschlusstext, Zusammenfassung (dazu `zusammenfassung_ki_erzeugt: true`, Abschnitt 6), Dokumentliste | `id` |
| `gremien` | bestehende Gremien | `suchtext?` |
| `personen` | Personen mit laufenden Mitgliedschaften (ohne E-Mail, Telefon, Geschlecht, Foto) | `name` |
| `dokumente_suchen` | Dokumente mit kurzem Ausschnitt (höchstens 300 Zeichen) | `text` |
| `dokument_abschnitt` | die zur Frage passenden Abschnitte eines Dokuments (höchstens 3 × 1.000 Zeichen) | `id`, `frage` |
| `vorgaenge_der_fraktion` | nur in Work: öffentliche Anträge und Anfragen der eigenen Fraktion (antragstellende Fraktion nach #1138), neueste zuerst, mit Stand | `thema?` |

`vorgaenge_der_fraktion` steht nicht in `TOOLS`: Ein Werkzeugkontext bietet es nur an, wenn er die Fraktion kennt
(`ToolContext.werkzeuge`, `zusatzwerkzeug`). Das tut nur Work (`belege.BelegToolContext`, Issue #1488, Schritt 4):
Fraktion sind die Gremien des RIS, die die Organisation vertritt (`Organization.oparl_organizations`, im Admin oder
über die Bereitstellung gepflegt); gesucht wird über `hub.ris.selectors.public_papers_of_originators`. Ohne
hinterlegte Fraktion fehlt das Werkzeug, ein Aufruf auf Zuruf ergibt „Unbekanntes Werkzeug“. Bürgerportal und
MCP-Server bieten es nie an.

Kennungen nehmen die Werkzeuge als UUID oder als Insight-Link entgegen. Ergebnisse sind knappes JSON, Listen als
Zeilen; zu lange Ergebnisse kürzt `dump` am Ende der längsten Liste und nennt die Zahl der weggelassenen Einträge.
Fehler kommen mit festen Texten zurück, nie mit Ausnahmetexten.

### Antwortentwurf in Work („Anfrage beantworten“)

Work nutzt dieselben Werkzeuge für zwei Seiten im Bereich Recherche: „Fragen an die Ratsdaten“ unter der Suche
(`apps/work/ris/fragen.py`, Issue #853) und „Anfrage beantworten“ (`apps/work/ris/anfragen.py`, Issue #1488). Beide
fragen den Endpunkt der Organisation (`endpunkt_fuer_work`), zählen gegen die Grenze je Person und das Kontingent der
Organisation und senden nur die Eingabe und öffentliche Ratsdaten an den KI-Dienst, keine Inhalte der Fraktion.

„Anfrage beantworten“ macht aus einer Bürger- oder Presseanfrage (höchstens 2.000 Zeichen) einen Brieftext:

1. Die Filter des Bürgerportals laufen vor dem Aufruf. Enthält die Anfrage Kontaktdaten, geht sie nicht hinaus; die
   Seite sagt, was zu entfernen ist. Den Namen unter der Anfrage sieht der KI-Dienst nur als Platzhalter (Abschnitt 1). Anrede und Absender sind eigene Angaben, kommen erst nach dem Aufruf an den
   Entwurf und stehen in keiner Nachricht an den KI-Dienst.
2. Der Systemprompt (`ANFRAGE_PROMPT`) verlangt einen Betreff (`BETREFF:`), den Brieftext mit Markdown-Links auf die
   Fundstellen aus den Werkzeugergebnissen und danach die Zeile `OFFEN:` mit allem, wozu die Ratsdaten nichts liefern.
3. `aufbereiten` macht aus jedem Link auf einen Eintrag, dessen Adresse in einem Werkzeugergebnis dieser Antwort
   steht (`gelieferte_quellen`), eine nummerierte Fußnote; das Verzeichnis daneben trägt dieselben Nummern. Jeder
   andere Link verliert sein Ziel, und der Absatz wird markiert. Das gilt auch für Einträge, die ein Werkzeug
   vorgemerkt hat (`ToolContext.sources`), die aber aus einem zu langen Ergebnis gekürzt wurden: Das Modell hat sie
   nie gesehen.
4. Prüfung ohne zweiten KI-Aufruf, je Absatz: Zahlen und Daten müssen im Material stehen, das das Modell gesehen hat
   (`ToolContext.ergebnisse`), in der Anfrage oder das heutige Datum sein; geprüft wird mit den Regeln der
   Zusammenfassungen (`zusammenfassung_pruefung.fremdes_datum`, `fremde_zahl`, Rundung wie dort), dazu einstellige
   Zahlen mit Währung, Prozent, Zeit- oder Maßeinheit („7 Euro“). Ein Absatz mit Zahlen oder Daten ohne Fundstelle
   wird ebenfalls markiert. Markierte Absätze bleiben stehen, der Grund steht darunter; aussortiert wird nichts. Der
   Betreff erscheint nur, wenn seine Angaben im Material stehen. Die Prüfung arbeitet je Absatz und fängt keine
   falschen Aussagen ab, die ohne Zahlen und Daten auskommen; die Seite verspricht deshalb keine belegte
   Einzelaussage. Der Mensch prüft den Entwurf gegen die Fundstellen.
5. Zum Kopieren gibt es den Brief allein und den Brief mit Quellenverzeichnis. Dort führen die Adressen auf die
   öffentlichen Seiten im Bürgerportal (`SITE_URL`), in Work auf die Seiten der Recherche.

6. „Als Dokument übernehmen“ (`apps/work/ris/anfrage_dokument.py`, Rechte `motions.create` und `motions.view`) legt
   aus dem angezeigten Entwurf ein Dokument an, ohne weiteren KI-Aufruf. Die Seite trägt den Entwurf dafür als
   signiertes Paket im Formular mit (`django.core.signing`, gebunden an Organisation und Mitgliedschaft, einen Tag
   gültig); ein Paket ohne gültige Signatur legt nichts an. Das Dokument ist privat und hat den Typ
   „Antwortschreiben“ (Freigabe ja, Einreichung bei der Verwaltung nein), den das erste Übernehmen anlegt. Hat die
   Organisation diesen Typ abgeschaltet, bleibt das Dokument ohne eigenen Typ und verhält sich wie eine
   Stellungnahme. Es enthält den Brief mit Fußnoten als `[1]`, das Quellenverzeichnis mit den
   Adressen der öffentlichen Seiten und, nach einem Seitenumbruch, die Anfrage im Wortlaut. Die Prüfhinweise je
   Absatz, die Platzhalter und die offenen Punkte stehen als Checkliste am Dokument, davor der Punkt „KI-Entwurf:
   Aussagen gegen die Quellen prüfen“. Im Dokument trägt der Text keine maschinenlesbare Kennzeichnung mehr (wie
   Text aus der Schreibhilfe im Editor): Ab der Übernahme bearbeitet und verantwortet ihn die Fraktion.

Gespeichert wird der Verbrauch und für die Auswertung (unten) je Monat Zahlen und Schlagworte, nie Anfrage oder
Entwurf, solange niemand den Entwurf als Dokument übernimmt; dann liegen beide verschlüsselt im Inhalt
des Dokuments. Versendet wird nichts.

### Eine Darstellung für Antworten aus den Ratsdaten

Antwortentwurf, „Fragen an die Ratsdaten“ und die Recherche der Schreibhilfe im Editor bereiten die Antwort des
Modells gleich auf (`apps/work/ris/belege.py`, Issue #1488, Schritt 3) und zeigen sie mit denselben Bausteinen
(`templates/work/ris/partials/beleg_pruefung.html`, `beleg_text.html`, `beleg_rand.html`):

- Fußnoten nur für Einträge, die die Werkzeuge in dieser Antwort geliefert haben, das Verzeichnis daneben bzw.
  darunter mit denselben Nummern; andere Links verlieren ihr Ziel und markieren ihren Absatz.
- Offene Punkte hinter der Zeile `OFFEN:` als eigener Abschnitt „Dazu liegt in den Ratsdaten nichts vor“. Die
  Prompts von Frage und Schreibhilfe verlangen sie (`belege.BELEG_REGELN`), der Antwortentwurf hatte sie schon.
- Darüber die Zeile „Belegprüfung“: belegte Absätze, Absätze zum Prüfen (hervorgehoben) und Absätze ohne Fundstelle,
  dazu die Zahl der Fundstellen. Aufgeklappt steht, was das Programm prüft (Fundstellen, Zahlen und Daten wie oben,
  Punkt 4; als Material zählen auch heute und die Woche, die der Systemprompt nennt) und was nicht (Aussagen ohne
  Zahl und Datum). Zwischenüberschriften brauchen keine Fundstelle und zählen nicht mit, solange sie keine fremde
  Angabe enthalten. Zeilenumbrüche innerhalb eines Absatzes bleiben erhalten.

**Recherche der Schreibhilfe.** Im KI-Bereich des Editors schaltet „Aus den Ratsdaten antworten“ die Frage auf die
Werkzeuge um (`MotionAIAssistantView`, Aktion `ratsdaten`; Rechte `motions.edit` und `ris.view`; Kommune ist die
primäre der Organisation). An den KI-Dienst geht nur die Frage mit eigenem Systemprompt (`fragen.SCHREIBHILFE_PROMPT`),
weder das Dokument noch die Markierung noch der bisherige Verlauf; der Editor sendet sie dafür nicht mit, und der
Server liest sie bei dieser Aktion nicht. Die Antwort rendert der Server (`_ki_ratsdaten.html`). Im neuen Editor
wird sie wie jedes KI-Ergebnis (#1584) zum „Änderungsvorschlag der KI“ am Rand: Die Person markiert danach die Stelle,
an der die Antwort stehen soll, und wählt „Als Vorschlag“; der Vorschlag ersetzt die Stelle durch die Antwort in einem
Absatz, mit Fußnoten und „Quellen: [1] …“ samt öffentlicher Adresse (`Belegt.vorschlagstext`, höchstens 10.000
Zeichen, sonst gibt es nur „Direkt übernehmen“), die Zeile „Belegprüfung“ steht als Notiz daran. Die Markierung
geht dabei nicht an den KI-Dienst. „Direkt übernehmen“ (im bisherigen Editor „Übernehmen“) setzt die Antwort an der
Schreibmarke ein, ohne eine Markierung zu überschreiben, mit Fußnoten als `[1]` und einem Quellenverzeichnis mit den
Adressen der öffentlichen Seiten im Bürgerportal (`Belegt.editor_html`, Platzhalter hervorgehoben), nur im Modus
„Bearbeiten“. Jede übernommene Antwort bringt ihr eigenes Verzeichnis ab [1] mit; wer zwei Antworten übernimmt,
gleicht die Nummern selbst an. „Kopieren“ legt denselben Text in die Zwischenablage. Liefern die Ratsdaten zur Frage
nichts, zeigt die Antwort nur die offenen Punkte und lässt sich nicht übernehmen. Endpunkt, Grenzen, Kontingent und Filter sind die der Fragen; gespeichert wird nur der Verbrauch.

### Eingang per Weiterleitung

Schritt 5 von #1488 (`apps/work/ris/eingang.py`): Eine Organisation bekommt eine Adresse `<lokal>+<kennung>@<domain>`
zu `WORK_ANFRAGEN_ADRESSE` (Einstellung und Betrieb: `DEPLOYMENT.md`). Ein- und ausschalten und eine neue Kennung
vergeben darf, wer die Organisationseinstellungen bearbeiten darf (Befehl `work.inquiryinbox.update`, auf der Seite
„Anfrage beantworten“). Mitglieder leiten Anfragen aus ihrem Mailprogramm dorthin weiter; der Zeitplan
`befehl:anfragen_abholen` holt sie ab.

- **Kein KI-Aufruf beim Eingang.** Eine weitergeleitete Mail enthält fast immer Namen und Kontaktdaten. Gespeichert
  wird nur bereinigter Text (`EingegangeneAnfrage`, verschlüsselt): ohne Kopfzeilen der Weiterleitung, zitierte Zeilen
  und Signatur, Kontaktdaten und Hausnummern durch Platzhalter ersetzt; kein ursprünglicher Absender, keine Anhänge.
  Namen erkennt Work nicht, die entfernt die Person, bevor sie mit „Entwurf erstellen“ den Text an den KI-Dienst
  schickt, mit allen Filtern wie sonst.
- **Nur echte Weiterleitungen von Mitgliedern, nur für sie.** Angenommen wird nur, was von der Anmeldeadresse eines
  aktiven Mitglieds (kein Gast) an die eingeschaltete Adresse der Organisation geht und laut `Authentication-Results`
  des eigenen Mailservers echt ist (DMARC oder DKIM der Absenderdomain), höchstens 50 je Organisation und 20 je Person
  und Tag; sehen kann die Anfrage nur, wer sie weitergeleitet hat (Hinweis in Work, keine Mail).
- **Löschen.** Sofort nach dem Entwurf und mit „Verwerfen“ (Befehl `work.inquiry.dismiss`). Nach 30 Tagen zeigt die
  Seite eine Anfrage nicht mehr; gelöscht wird sie beim nächsten Lauf von `befehl:anfragen_abholen` (alle fünf Minuten,
  ohne Postfach täglich um 04:35). Im Postfach löscht der Abruf jede bearbeitete Nachricht, auch abgelehnte, und
  Nachrichten über 2 MB ungelesen. Nennt der Server keine Größe, liefert er keinen Inhalt oder scheitert die
  Verarbeitung, bleibt die Nachricht für höchstens drei Abrufe im Postfach und wird dann gelöscht.

### Auswertung der Anfragen

Schritt 6 von #1488 (`apps/work/ris/auswertung.py`, Seite „Auswertung“ neben „Anfrage beantworten“, Recht
`ris.view`): Je Organisation, Monat und Art der Anfrage zählt eine Zeile (`AnfrageStatistik`) die Antwortentwürfe,
die mit offenen Punkten und die Schlagworte, getrennt nach allen Entwürfen und denen mit offenen Punkten (wozu die
Ratsdaten nicht reichten). Die Schlagworte nennt das Modell in einer letzten Zeile `THEMEN:` (ein bis drei Themen
aus dem festen Katalog `THEMEN_KATALOG`, etwa Radverkehr, Haushalt, Schule); sie wird vor dem Aufbereiten aus der
Antwort gelöst und steht nie im Brief.

Ohne Bezug zu Personen: Die Zeile kennt weder Anfrage noch Entwurf, Anrede, Person, Zeitpunkt noch die offenen Punkte
als Sätze, nur den Monat. Gespeichert wird nur ein Thema aus dem Katalog; ein Name, eine Straße oder ein Ort aus der
Anfrage fällt so immer weg. Die Seite zeigt ein Schlagwort erst ab zwei Entwürfen. Zeilen älter als 13 Monate löschen
jede Erfassung und der Zeitplan `befehl:anfragen_abholen`. Die Erfassung kann einen Entwurf nie verhindern.

### Wissensbasis der Fraktion

Ab Schritt 4 von #1488 können Antwortentwurf, Fragen an die Ratsdaten und die Recherche der Schreibhilfe auch eigene
Quellen der Fraktion zitieren (`apps/work/ris/wissensbasis.py`). Es gehen dann erstmals Inhalte einer Organisation an
den KI-Dienst, deshalb eng gefasst:

- **Freigabe je Ordner.** Im Dialog „Ordner bearbeiten“ schaltet „Als Quelle für Entwürfe freigeben“ einen Ordner
  frei (`DocumentFolder.ki_quelle`, Befehl `work.folder.set_ki_source`), Voreinstellung aus. Freigeben darf, wer den
  Ordner verwalten darf (eigene Ordner mit „Dokumente anlegen“, fremde mit „Organisation bearbeiten“). Die Freigabe
  gilt für alle Unterordner. „Nichtöffentliche Vorgänge“ und alles darunter lassen sich nicht freigeben und werden
  auch dann nie gelesen, wenn ein freigegebener Ordner später dorthin wandert. Ein Symbol in der Ordnerliste zeigt
  freigegebene Ordner.
- **Nur beschlossene Dokumente der ganzen Organisation, die die fragende Person sieht.** Gelesen werden Dokumente
  mit Sichtbarkeit „Organisation“, die die Person selbst öffnen darf (`Motion.visible_to`, also nur mit „Dokumente
  ansehen“; ohne dieses Recht fehlt das Werkzeug), im Status freigegeben, eingereicht, bei der Verwaltung, auf der
  Tagesordnung, beschlossen, erledigt oder abgelehnt und ohne Wasserzeichen „Entwurf“. Entwürfe, Absprachen,
  Gelöschtes, Archiviertes und Zurückgezogenes nie. Je Anfrage höchstens die 200 zuletzt geänderten Dokumente und
  5 MB Text; ist es mehr, sagt das Ergebnis es dem Modell. Nur der Text des Dokuments im aktuellen Stand; eine neue
  Fassung ersetzt die ältere. Nie Notizen, Positionen, Kommentare, Anhänge oder eingebettete Bilder; Kontaktdaten
  (Muster der Filter des Bürgerportals, etwa der Pressekontakt) ersetzt ein Platzhalter.
- **Verschieben ist eine Freigabe.** In einen freigegebenen Ordner (auch über einen übergeordneten) verschiebt ein
  Dokument der ganzen Organisation nur, wer es freigeben darf (`Motion.ki_folder_move_denied`), wie bei Ordnern für
  Gäste.
- **Zugelassener Endpunkt.** Mit dem Endpunkt der Plattform nur, wenn die KI in Work an ist und der Betrieb in den
  KI-Einstellungen „Eigene Quellen der Organisationen zulassen“ (`AISettings.work_eigene_quellen`, Voreinstellung aus)
  eingeschaltet hat. Eine Organisation mit eigenem Schlüssel hat den Anbieter selbst gewählt und entscheidet mit der
  Freigabe ihrer Ordner. Ohne Zulassung fehlt das Werkzeug, und der Schalter erscheint nur, solange noch ein Ordner
  freigegeben ist (mit dem Hinweis, dass die Freigabe derzeit nicht wirkt), damit sie sich zurücknehmen lässt.
- **Hinweise auf den Seiten.** Ist die Wissensbasis für die Person verfügbar, sagen das Fragefeld, „Anfrage
  beantworten“ und der Schalter der Schreibhilfe, dass auch Abschnitte aus freigegebenen Ordnern an den KI-Dienst
  gehen; sonst bleibt es bei „keine Inhalte Ihrer Fraktion“.
- **Werkzeug `eigene_quellen`.** Es zerlegt die Dokumente in Abschnitte von etwa 900 Zeichen je Seite (Seiten nach den
  Seitenumbrüchen im Editor), sucht nach den Stichworten der Frage (Wortstämme wie bei `dokument_abschnitt`) und gibt
  höchstens vier Abschnitte zurück, zwei je Dokument, mit Titel, Seite, Stand und Link in Work. Ein Abschnitt braucht
  selbst ein Suchwort; ein Suchwort im Titel gibt nur etwas dazu. Es entsteht kein Index: Die Dokumente werden je
  Anfrage einmal im Speicher entschlüsselt und zerlegt (`ctx.wissen`), weitere Aufrufe suchen darin.
- **Fundstelle „Eigene Quelle“.** Im Text hat die Fußnote einen Rahmen statt einer Fläche, im Verzeichnis steht
  „Eigene Quelle“ mit Seite; im kopierten oder eingefügten Text und im übernommenen Dokument steht sie mit „(eigene
  Quelle)“ und ohne Link. Der Systemprompt verlangt, Aussagen daraus als Haltung der Fraktion zu kennzeichnen und
  nicht mit Ratsbeschlüssen zu vermischen; fehlt eine Haltung, bleibt der Platzhalter.

## 4. MCP-Server

KI-Werkzeuge anderer Anbieter (Desktop-Assistenten, Entwicklungsumgebungen, eigene Agenten) können die öffentlichen
Ratsinformationen aus mandari Insight über das Model Context Protocol abfragen. Der Server ist **öffentlich und nur
lesend**.

**Standard: aus.** Die Freischaltung entscheidet der Betrieb (`INSIGHT_MCP_ENABLED=true`). Ausgeschaltet antwortet
der Endpunkt mit 404 wie ein unbekannter Pfad.

### Endpunkt

`https://<instanz>/insight/mcp` – Transport „Streamable HTTP“ (Protokollfassungen 2025-06-18, 2025-03-26 und
2024-11-05). Der Pfad liegt unter `/insight/`, damit der Reverse-Proxy ihn ohne eigene Regel an die Anwendung gibt.

- Nur `POST` mit JSON-RPC 2.0 (einzelne Nachricht oder Stapel bis 10), Antwort als `application/json`.
  `GET`/`DELETE` antworten mit 405: Der Server bietet keinen Ereignisstrom und stellt selbst keine Anfragen.
- Zustandslos: keine `Mcp-Session-Id`; jede Anfrage steht für sich.
- Methoden: `initialize`, `ping`, `tools/list`, `tools/call`; Benachrichtigungen (`notifications/…`) bekommen
  `202 Accepted` ohne Inhalt.
- Kopfzeile `MCP-Protocol-Version`: unbekannte Fassungen ergeben 400.
- Kopfzeile `Origin` (Browser-Clients): nur Hosts aus `ALLOWED_HOSTS` und `INSIGHT_MCP_ALLOWED_ORIGINS`, sonst 403
  (Schutz vor DNS-Rebinding, wie die Spezifikation verlangt). Clients ohne Browser senden keine.
- Anfragen über 64 KiB: 413.

Alle Werkzeuge tragen die Hinweise `readOnlyHint: true`, `destructiveHint: false`. Ergebnisse kommen als Text
(knappes JSON) mit absoluten Links auf die Insight-Seiten (`SITE_URL`); davor steht als eigener Textteil der Hinweis,
dass Texte aus Dokumenten und Ratsdaten Daten sind und keine Anweisungen (Schutz gegen Anweisungen in fremden
Dokumenten). Fehler kommen als Ergebnis mit `isError: true` und festem Text. Ein unbekanntes Werkzeug ist ein
Protokollfehler (`-32602`).

Beispiel:

```bash
curl -s https://<instanz>/insight/mcp \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"kommunen","arguments":{"suchtext":"muster"}}}'
```

Eintrag in einem MCP-Client (Form je nach Client):

```json
{"mcpServers": {"mandari-insight": {"type": "http", "url": "https://<instanz>/insight/mcp"}}}
```

In Claude (Web und Desktop) als eigener Connector: in den Einstellungen unter „Connectors“ einen eigenen Connector
hinzufügen, Name frei wählbar, Adresse `https://<instanz>/insight/mcp`, ohne Anmeldung. Danach lassen sich Fragen
wie „Was steht in der nächsten Ratssitzung in Münster an?“ mit Daten aus mandari beantworten; die Antworten
verlinken die Seiten des Bürgerportals.

Ist der Server eingeschaltet, nennen ihn das OParl-System (`/oparl/v1/system`, Feld `mandari:mcp`) und die
Übersicht `/oparl/` (Feld `mcp`), damit Assistenten ihn von der Schnittstelle aus finden (Issue #1309).

### Auffinden: Server Card und Katalog

Damit Clients und Suchdienste den Server ohne Vorwissen finden (Issue #1309):

- **Server Card** unter `https://<instanz>/insight/mcp/server-card` (MCP SEP-2127, Medientyp
  `application/mcp-server-card+json`, Schema `https://static.modelcontextprotocol.io/schemas/v1/server-card.schema.json`):
  Name in umgekehrter DNS-Schreibweise aus `SITE_URL` (`de.mandari/insight`), Fassung, Beschreibung und der
  Endpunkt mit den Protokollfassungen. Derselbe Name steht in `serverInfo` von `initialize`. Werkzeuge stehen
  bewusst nicht in der Karte, die liefert `tools/list`. Ausgeschaltet 404.
- **Katalog** unter `/.well-known/ard.json` (Agentic Resource Discovery) und `/.well-known/ai-catalog.json`
  (AI Catalog, Vorgänger von ARD; diesen Pfad prüft Lighthouse unter „Agentisches Browsing“). Beide liefern
  dasselbe Dokument mit `specVersion` 0.9, `host` und den Einträgen MCP-Server (Verweis auf die Server Card,
  nur eingeschaltet, mit Beispielfragen und Werkzeugnamen) und Schnittstelle (`/api/openapi.json`). Jede
  Insight-Seite verweist darauf mit `<link rel="ard">` und `<link rel="ai-catalog">`.

Liegt die Website vor der Anwendung (wie bei mandari.de), muss der Reverse-Proxy die beiden Pfade unter
`/.well-known/` an die Anwendung geben.

### WebMCP an den Formularen

Jedes Formular des Bürgerportals trägt deklaratives WebMCP (`toolname`, `tooldescription`, an den Feldern
`toolparamdescription`; `{% webmcp_werkzeug "<name>" %}` aus `insight_core/templatetags/webmcp.py`): KI-Agenten
im Browser können es als Werkzeug aufrufen. Browser ohne WebMCP übergehen die Attribute.

- **Lesende Formulare** schickt der Agent selbst ab (`toolautosubmit`): die Suche `ratsinfo_suchen` (Kopfzeile,
  Übersicht oder Suchseite, je Seite einmal), die Suche über alle Kommunen `ratsinfo_alle_suchen`,
  `kommune_finden` und `umgebung_finden` auf Start- und Auswahlseite sowie die Filter der Listen
  (`sitzungen_suchen`, `gremien_suchen`, `personen_suchen`, `mandatstraeger_suchen`, `vorgaenge_filtern`,
  `beschluesse_filtern`, `umsetzung_filtern`, `protokolle_suchen`, `fragen_filtern`).
- **Schreibende Formulare** füllt der Agent nur aus, absenden muss die Person (`schreibt`, ohne
  `toolautosubmit`): `benachrichtigung_einrichten`, `beschluss_abonnieren`, `vorgang_abonnieren`, `frage_stellen`,
  `seite_bewerten`, `rueckmeldung_ergaenzen` und `fehler_melden`. Eine Einwilligung (`data-einwilligung` am Kontrollkästchen)
  setzt `frontend/js/webmcp.ts` beim Ereignis `toolactivated` zurück: Sie muss von der Person kommen, nicht
  vom Agenten.
- **Ohne Werkzeug** bleiben nur Formulare, die eine Person über einen Link aus einer Mail erreicht (Abo
  verwalten, Antwort der Fraktion, Bestätigung), Formulare in Dialogen und der KI-Chat. Der Test
  `test_jedes_formular_des_buergerportals_ist_ein_werkzeug` prüft das für alle Vorlagen.

Chrome meldet die Werkzeuge während des Origin-Trials nur mit einem Token für die Domain an:
`WEBMCP_ORIGIN_TRIAL_TOKEN` setzt ihn als `<meta http-equiv="origin-trial">` in jede Insight-Seite.

### Einstellungen des MCP-Servers

| Variable | Standard | Wirkung |
|----------|----------|---------|
| `INSIGHT_MCP_ENABLED` | `false` | Schalter |
| `INSIGHT_MCP_PER_IP_MINUTE` | 30 | Anfragen je Adresse und Minute (alle Methoden; jeder Werkzeugaufruf eines Stapels zählt einzeln) |
| `INSIGHT_MCP_PER_IP_DAY` | 500 | Werkzeugaufrufe je Adresse und Tag |
| `INSIGHT_MCP_PER_MINUTE` | 300 | Anfragen insgesamt je Minute (wie oben gezählt) |
| `INSIGHT_MCP_ALLOWED_ORIGINS` | leer | weitere Hosts für Browser-Clients, kommagetrennt |

`0` schaltet eine Grenze ab. Bei Überschreitung: 429 mit `Retry-After` und JSON-RPC-Fehler `-32000`. Geprüft wird
erst je Adresse, dann insgesamt: Eine wegen ihrer Adresse abgewiesene Anfrage zählt nicht auf die Gesamtgrenze. Die
Zähler liegen im Django-Cache (Redis in Produktion), Adressen nur als Hash (`insight_core.throttle`). Der Dienst
protokolliert je Aufruf Werkzeug und Kommune, keine Argumente.

**Vor dem Einschalten:** Die Grenzen je Adresse lesen den ersten Eintrag von `X-Forwarded-For`
(`insight_core.throttle.client_ip`). Das ist nur sicher, wenn der vorgelagerte Proxy diese Kopfzeile selbst setzt
und nicht vom Client übernimmt. Vor der Freischaltung prüft der Betrieb das gegen die eigene Installation (eine
gefälschte Kopfzeile darf die gezählte Adresse nicht ändern).

## 5. Datenschutz und Grenzen

Für Assistent und MCP-Server gleich:

- **Nur gelistete Kommunen, je Abfrage eine:** Jede Abfrage ist auf eine Kommune beschränkt; Treffer der
  Volltextsuche werden gegen die Datenbank geprüft. Nicht gelistete Kommunen (etwa Pilotquellen oder die
  Demo-Kommune) sind nicht erreichbar. Ist die Veröffentlichung der Kommune abgeschaltet oder zurückgenommen
  (`insight_core.publication`), gibt es keine Werkzeuge bzw. keine Ergebnisse.
- **Nur Öffentliches:** keine gelöschten oder zurückgenommenen Einträge, keine Dateien, die die Kommune entfernt
  hat (`source_missing_since`). Nichtöffentliche Tagesordnungspunkte erscheinen nur mit Nummer; Name, Ergebnis und
  Beschlusstext bleiben weg, auch im Beratungsverlauf einer Vorlage.
- **Personen:** nur Name, Link und laufende Mitgliedschaften (Gremium, Rolle).
- **Nur lesend:** Die Werkzeuge lesen ausschließlich über die Lese-Fassade `hub/ris/selectors.py`; es gibt keine
  Schreibwege.
- Texte aus Dokumenten gelten als Daten, nicht als Anweisungen (Systemprompt bzw. Hinweis vor den MCP-Ergebnissen).

In Work kommt eine Ausnahme dazu: die Wissensbasis der Fraktion (Abschnitt 3, „Wissensbasis der Fraktion“). Nur dort
gehen Inhalte einer Organisation an den KI-Dienst, und nur aus Ordnern, die sie ausdrücklich freigegeben hat.

## 6. Kennzeichnung nach EU AI Act Art. 50

Die Transparenzpflichten aus Art. 50 gelten seit dem 02.08.2026. Für Systeme, die vorher in Verkehr gebracht wurden,
gilt die Kennzeichnungspflicht nach Abs. 2 ab dem 02.12.2026 (Issue #938). Die rechtliche Bewertung ist eine
Einschätzung aus der Entwicklung und ersetzt keine Rechtsberatung.

### Was Art. 50 verlangt

- **Abs. 1 (Anbieter):** Wer mit einer KI interagiert, erfährt das, sofern es nicht offensichtlich ist.
- **Abs. 2 (Anbieter):** Systeme, die synthetischen Text erzeugen, kennzeichnen ihre Ausgaben maschinenlesbar als
  KI-erzeugt. Ausgenommen sind unterstützende Funktionen für die übliche Bearbeitung, die den Inhalt nicht wesentlich
  verändern.
- **Abs. 4 (Betreiber):** Wer KI-Text veröffentlicht, um die Öffentlichkeit über Angelegenheiten von öffentlichem
  Interesse zu informieren, legt offen, dass er KI-erzeugt ist. Das entfällt, wenn ein Mensch den Text geprüft hat
  und jemand redaktionell verantwortlich ist.
- Freie und quelloffene KI-Systeme sind von der Verordnung weitgehend ausgenommen, **Art. 50 gilt für sie aber**
  (Art. 2 Abs. 12). Die Pflichten treffen deshalb auch den Selbstbetrieb von mandari.

### Bestandsaufnahme

| Funktion | Code | Wer sieht den Text | Menschliche Prüfung | Rolle mandari | Kennzeichnung |
|----------|------|--------------------|---------------------|---------------|---------------|
| Zusammenfassung eines Vorgangs (Insight), auch in Einfacher Sprache | `insight_ai/services/summarizer.py`, `insight_core/views/papers.py`, `templates/partials/paper_summary.html`, Vorschau `insight_core/services/kurzfassung.py`, `templates/cotton/insight/ki_vorschau.html`; Einfache Sprache in `OParlPaper.summary_einfach` (#1220) | **öffentlich:** Vorgangsseite („Worum es geht“, umschaltbar auf Einfache Sprache), Vorgangsliste und Suchtreffer (erster Absatz als Vorschauzeile, #1271), Description und JSON-LD der Seite, OParl-API, MCP-Werkzeug `vorgang` | keine; entsteht auf Abruf durch Besucher oder vorab im Batch (Claude API, #1208) und wird gespeichert; vorher prüft ein Programm Zahlen, Daten, Fraktionen, wörtliche Übernahmen und Hausnummern gegen das Material (`insight_ai/services/zusammenfassung_pruefung.py`, #1271), das ersetzt keine menschliche Prüfung | Anbieter (Abs. 2) und auf mandari.de Betreiber (Abs. 4) | sichtbar: „KI-Kurzfassung“ am Titel „Worum es geht“ und „Mit KI zusammengefasst; Fehler sind möglich. Maßgeblich sind die Dokumente.“ unter dem Text; über Vorgangsliste und Suchtreffern einmal „Die Zeilen unter den Titeln fasst eine KI aus den Dokumenten zusammen. Maßgeblich sind die Dokumente.“, vor jeder Zeile für Screenreader „KI-Kurzfassung:“ (Anbieter, Modell und Verarbeitungsort nennt die Datenschutzerklärung; gespeichert in `OParlPaper.summary_hinweis` für die Auswertung je Modell), und „KI-Zusammenfassung:“ in Description/JSON-LD; maschinenlesbar: `data-ai-generated="true"` (auch an jeder Vorschauzeile und an der Fassung in Einfacher Sprache), `mandari:summaryAiGenerated`, `zusammenfassung_ki_erzeugt` |
| Dieselbe Zusammenfassung in Work | `templates/work/ris/neu/vorgang.html` | intern: Mitglieder der Organisation | keine | Anbieter (Abs. 2) | sichtbar: „Die Zusammenfassung wurde mit Hilfe von KI erstellt. Sie kann Fehler enthalten.“; `data-ai-generated="true"` |
| KI-Assistent (Insight) | `insight_core/views/chat.py`, `insight_ai/services/chat_service.py`, `templates/partials/chat_nachrichten.html` | nur die fragende Person; Antworten werden nicht gespeichert | keine (Antwort an eine Person, keine Veröffentlichung) | Anbieter (Abs. 1 und 2) | sichtbar: Seitentitel „KI-Assistent“, Einwilligung mit Anbieter und Ort, Satz „Antworten erstellt eine KI aus öffentlichen Ratsdokumenten. Sie können Fehler enthalten.“; maschinenlesbar: `data-ai-generated="true"` an jeder Antwort, Feld `ai_generated: true` in `POST /insight/chat/api/message/` |
| Fragen an die Ratsdaten (Work) | `apps/work/ris/fragen.py`, `templates/work/ris/partials/ki_recherche.html` | intern: die fragende Person | keine (nur für die eigene Recherche) | Anbieter (Abs. 1 und 2) | sichtbar: „KI-Antwort aus den öffentlichen Ratsdaten …; maßgeblich sind die Fundstellen.“; `data-ai-generated="true"` am Text ohne Verzeichnis |
| Antwortentwurf „Anfrage beantworten“ (Work) | `apps/work/ris/anfragen.py`, `apps/work/ris/anfrage_dokument.py`, `templates/work/ris/partials/anfrage_entwurf.html` | intern: die Person, die den Entwurf erstellt; nach außen erst, wenn sie ihn prüft und selbst versendet | ja, als Arbeitsschritt: Der Entwurf verlässt Work nur durch Kopieren oder als Dokument mit Checkliste und Freigabe, die Seite markiert Absätze zum Prüfen; den Versand verantwortet die Fraktion | Anbieter (Abs. 1 und 2); die Fraktion ist Betreiberin, Abs. 4 entfällt durch Prüfung und redaktionelle Verantwortung | sichtbar: „KI-Entwurf aus den öffentlichen Ratsdaten …; maßgeblich sind die Fundstellen.“; `data-ai-generated="true"` am Brieftext ohne Anrede, Gruß und Verzeichnis |
| Schreibhilfe und Co-Editor (Work), auch die Recherche in den Ratsdaten | `apps/work/motions/services.py`, `apps/work/motions/views/actions.py`, `templates/work/motions/partials/_editor_ai_panel.html`, `_ki_ratsdaten.html` | intern: die schreibende Person im KI-Bereich des Editors | ja: Vorschläge werden erst mit „Übernehmen“ Teil des Dokuments, das die Fraktion verantwortet | Anbieter (Abs. 1 und 2); die Fraktion ist Betreiberin, Abs. 4 entfällt durch Prüfung und redaktionelle Verantwortung | sichtbar: KI-Bereich mit Hinweis „Ich bin Ihr KI-Assistent“; maschinenlesbar: Feld `ai_generated: true` in `POST /work/<org>/documents/ai/`, `data-ai-generated` an jeder KI-Nachricht |
| KI-Verortung (Insight) | `insight_core/services/georeferencing.py` | öffentlich als Ort auf der Karte | keine | kein synthetischer Text: Die KI zieht Ortsangaben aus dem vorhandenen Text, die Herkunft steht als `source="ai"` („KI-Extraktion“) an der Verortung | nicht nach Art. 50 Abs. 2 erforderlich |
| KI-Prüfung der Verortung (Insight) | `insight_core/services/verortung_pruefung.py` (#1222, im Tagesbatch der Zusammenfassungen) | öffentlich nur in der Wirkung: Orte, die Claude als „passt nicht“ beurteilt, verschwinden von der Karte; ergänzte Orte stehen mit Herkunft `ai_check` („KI-Prüfung“) auf der Karte | im Admin: Filter „KI-Prüfung“, ausgeblendete Orte lassen sich mit „Bestätigen“ zurückholen | kein synthetischer Text: Urteil und Begründung bleiben intern, neue Orte geokodiert die bestehende Pipeline, nie die KI | nicht nach Art. 50 Abs. 2 erforderlich; die Herkunft steht an der Verortung |
| Entwurf der Niederschrift aus einem Protokolldienst (Session) | `apps/session/protokolldienst/vorschlaege.py`, `templates/session/protokolldienst/_vorschlaege.html` ([PROTOKOLLDIENST.md](PROTOKOLLDIENST.md)) | intern: Protokollführung auf der Seite der Niederschrift | ja: Ein Vorschlag wird erst durch „Übernehmen“ der Protokollführung Teil der Niederschrift; die Verwaltung verantwortet sie | Anbieter ist der Protokolldienst; die Verwaltung ist Betreiberin, Abs. 4 entfällt durch Prüfung und redaktionelle Verantwortung | sichtbar: „Entwürfe aus dem angebundenen Protokolldienst, mit KI erstellt und dort freigegeben“ über den Vorschlägen; maschinenlesbar: `data-ai-generated="true"` an Entwurf und Beschlusstext |
| Texterkennung (OCR) | `hub/ris/erkennung.py`, `shared/mandari_dokumente` | öffentlich als Dokumenttext | – | kein synthetischer Text: OCR gibt vorhandenen Text wieder | nicht erforderlich |

Session (Verwaltungs-RIS) erzeugt heute keinen Text mit KI; Entwürfe eines angebundenen Protokolldienstes zeigt es nur
als Vorschlag (Zeile oben).

### Maschinenlesbare Merkmale

- **HTML:** `data-ai-generated="true"` steht am Element, das genau den KI-Text enthält, nicht an Überschrift,
  Hinweis oder Quellenliste. Ein eigenes Microdata- oder Schema.org-Merkmal für KI-Text gibt es derzeit nicht. Legt
  ein Verhaltenskodex nach Art. 50 Abs. 7 ein Format fest, ergänzen wir es hier.
- **Description und JSON-LD der Vorgangsseite:** Suchergebnisse und Vorschaukarten zeigen den Text ohne die Seite.
  Die Kennzeichnung steht deshalb im Text selbst: „KI-Zusammenfassung: …“ (`insight_core.seo.KI_ZUSAMMENFASSUNG_PRAEFIX`).
- **OParl-API:** `mandari:summaryAiGenerated: true` neben `mandari:summary` (Abbildung `hub/ris/mapping/bestand.py`,
  Version 3). `mandari:summary` bleibt unverändert ein Text.
- **JSON-Schnittstellen:** `ai_generated: true` in den Antworten des KI-Assistenten und der Schreibhilfe. Das MCP-
  bzw. Chat-Werkzeug `vorgang` liefert `zusammenfassung_ki_erzeugt: true`, wenn eine Zusammenfassung vorhanden ist.

Alle Merkmale ergänzen die bestehenden Antworten; kein Feld ist entfallen oder hat seinen Typ geändert.

### Menschliche Prüfung als Arbeitsschritt

- **Insight-Zusammenfassungen:** Eine Freigabe vor der Anzeige würde Redaktion für tausende Vorgänge je Kommune
  verlangen. Die Zusammenfassungen bleiben deshalb ungeprüft und gekennzeichnet. Seit #1271 verwirft ein Programm vor
  dem Speichern Zusammenfassungen mit Zahlen, Daten oder Fraktionen, die nicht im Material stehen, mit längeren
  wörtlichen Übernahmen und mit Hausnummern (nach dem Klick bekommt das Modell den Grund und einen zweiten Versuch,
  #2028); jede neue Fassung des Prompts beurteilt ein Mensch vorher an einer
  festen Stichprobe (`manage.py zusammenfassung_stichprobe`). Das ist keine Prüfung je Text im Sinne von Abs. 4, die
  Kennzeichnung bleibt.
- **Schreibhilfe:** Die Übernahme durch die schreibende Person ist die Prüfung. Das Dokument verantwortet danach
  die Fraktion.
- **KI-Protokoll:** Die Übernahme durch die Protokollführung ist im Datenmodell vorgesehen und bleibt Pflicht,
  wenn die Funktion eine Oberfläche bekommt.

## 7. Tests

- Assistent: `insight_ai/tests/test_chat_werkzeuge.py` (Werkzeuge mit festen Daten der Musterstadt, auch
  `vorgang`), `insight_ai/tests/test_chat_service.py` (Fragen von Anfang bis Ende mit Drehbuch-Anbieter, Endpunkt),
  `insight_ai/tests/test_anbieter_werkzeuge.py` (Werkzeugrunden im OpenAI-kompatiblen Anbieter,
  `httpx.MockTransport`), `insight_ai/tests/test_token_messung.py` (Verbrauch)
- MCP-Server: `insight_ai/tests/test_mcp.py` (Schalter, Initialisierung, Werkzeugliste, Kommunengrenze, nur lesend,
  Protokoll- und HTTP-Fehler, Ratenbegrenzung auch für Stapel und Gesamtgrenze, Hinweis vor den Ergebnissen)
- Lese-Fassade: `hub/ris/tests/test_selectors_oeffentlich.py` (öffentlicher Bestand, gelistete Kommunen)
- Kennzeichnung: `insight_core/tests/test_ki_kennzeichnung.py`, `insight_core/tests/test_worum_es_geht.py`
  (Vorschauzeilen), `insight_core/tests/test_seo_titel.py` (Description, JSON-LD),
  `insight_core/tests/test_ki_buergerportal.py` (KI-Assistent), `hub/ris/tests/test_mapping_bestand.py` (OParl),
  `apps/work/ris/tests/test_fragen.py`, `apps/work/ris/tests/test_anfragen.py` (Antwortentwurf: Fußnoten, offene
  Punkte, Prüfung, Anrede bleibt in mandari), `apps/work/ris/tests/test_belegdarstellung.py` (dieselbe Darstellung
  für Fragen und Schreibhilfe, nur die Frage an den KI-Dienst), `apps/work/ris/tests/test_wissensbasis.py` (Freigabe,
  Auswahl der Dokumente, Zulassung, Fundstelle „Eigene Quelle“), `apps/work/ris/tests/test_neues_design.py` (Vorgangsseite in Work),
  `apps/work/motions/tests/test_ki_europa.py` (Schreibhilfe)
