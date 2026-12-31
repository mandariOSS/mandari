# Geschäftsgang: Anträge und Anfragen bearbeiten

Stand: 2026-12-30 (Issue #1769). Vorbereitet für docs.mandari.de unter `session/geschaeftsgang/`. Code:
`mandari/apps/session/services/geschaeftsgang_service.py` (Regeln, Fristen, Mails), `befehle/geschaeftsgang.py`,
`services/application_feedback.py` (was Einreichende sehen), `services/antragskennzahlen.py` (Kennzahlen).

Zwischen Eingang und Antwort liegen oft Wochen. mandari hält fest, welches Amt einen Antrag bearbeitet, wo er gerade
liegt und wann die Antwort kommt, und sagt es denen, die ihn eingereicht haben.

## Ablauf

1. **Federführung festlegen.** Am Antrag wählt die Verwaltung unter *Bearbeitung › Federführendes Amt festlegen* das Amt
   und, wenn bekannt, das einreichende Gremium (etwa den Ortsrat). Das Amt bekommt eine E-Mail, die Antwortfrist rechnet
   mandari aus.
2. **Stellungnahmen anfordern.** Andere Ämter bekommen eine Frage, auf Wunsch mit Termin, gleichzeitig oder erst, wenn
   die offenen Stellungnahmen vorliegen. Jedes Amt gibt zweierlei ab: die Stellungnahme für die Verwaltung und einen
   Satz als Ergebnis für die Einreichenden.
3. **Zwischenstand melden.** Ein kurzer Text („Was wird gerade geklärt?“), ein Wartegrund aus fester Liste und der Tag,
   an dem die Antwort voraussichtlich kommt.
4. **Antwort erteilen,** als Text, als Dokument oder beides. Der Antrag steht danach auf „Beantwortet“, offene
   Anforderungen sind zurückgezogen. Eine erteilte Antwort lässt sich berichtigen. Wird aus dem Antrag stattdessen eine
   Vorlage, endet der Geschäftsgang mit der Umwandlung; danach zählt die Beratungsfolge.

Mit dem ersten Schritt geht ein eingereichter oder eingegangener Antrag auf „In Prüfung“.

## Wer was darf

| Person | Sehen | Handeln |
|---|---|---|
| Recht „Anträge bearbeiten“ | alle Anträge | alle Schritte |
| dem federführenden Amt zugeordnet | Anträge nach dem Recht „Anträge ansehen“ | anfordern, melden, antworten |
| einem beteiligten Amt zugeordnet | wie oben | die eigene Stellungnahme abgeben, Zwischenstand melden |

Wer welchem Amt angehört, steht unter *Einstellungen › Vorlagen › Mitzeichnung und Ämter*. Eine Vertretung im Umfang
„Arbeitsvorrat“ handelt für die Ämter der vertretenen Person; das Prüfprotokoll nennt beide. *Anträge › Meine Ämter*
zeigt, was bei den eigenen Ämtern liegt, die nächste Frist zuerst; die Startseite zeigt die Zahl.

## Antwortfristen

*Einstellungen › Vorlagen › Anträge und Anfragen.* Jede Kommune trägt ihre Fristen selbst ein, je Art und Gremium, mit
Rechtsgrundlage (etwa „§ 14 Abs. 2 Geschäftsordnung“). Ab Werk gibt es keine.

- Es gilt die genaueste Regel: Art und Gremium vor nur Art, vor nur Gremium, vor „alle“.
- Gezählt wird ab dem Tag nach dem Eingang (§§ 187, 188 BGB). Fällt das Ende auf ein Wochenende, bleibt es dabei.
- Einreichungen aus mandari Work gelten als solche einer Fraktion, bis die Verwaltung ein Gremium einträgt.
- Von Hand am Antrag gesetzte Fristen bleiben, auch wenn sich Art oder Gremium ändern.
- Laufende Anträge bekommen durch eine neue Regel keine Frist nachträglich.

Erinnert wird das zuständige Amt per E-Mail, ab Werk fünf Tage vor Ablauf und einmal danach, ebenso bei verstrichenem
voraussichtlichem Termin (*Einstellungen › Fristen-Erinnerungen*). Ist dem Amt niemand zugeordnet, gehen die E-Mails an
alle mit dem Recht „Anträge bearbeiten“.

## Was die Einreichenden sehen

Die Fraktion sieht den Stand in mandari Work am Dokument, andere Programme über die Session-API v1
(`GET …/applications/{id}/feedback/`, Feld `processing`). Auf derselben Einstellungsseite bestimmt die Kommune den Umfang:

| Einstellung | sichtbar |
|---|---|
| Beteiligte Ämter, Zwischenstand und Termine (Vorgabe) | Federführung, Stationen mit Ergebnis, Zwischenstand, Frist, Termin |
| Zwischenstand und Termine, ohne Ämter | alles außer den Namen der Ämter und den Stationen |
| Nur den Status | Status wie „In Prüfung“ |

Die Antwort sehen sie immer. Nie hinaus gehen Namen von Beschäftigten, die Fragen an die Ämter, interne Stellungnahmen und
Bearbeitungsnotizen. In freien Texten (Zwischenstand, Ergebnis, Antwort) achtet die Verwaltung selbst darauf; die
Formulare weisen darauf hin.

Work benachrichtigt Autorin oder Autor und Federführung der Fraktion bei einem Wechsel des Amts, einem neuen
Zwischenstand, einem geänderten Termin, einer verstrichenen Frist und der Antwort. Mehrere Schritte zugleich ergeben
eine Mitteilung.

## Kennzahlen

*Berichte › Anträge und Anfragen* zeigt je Jahr Eingänge, offene Vorgänge nach Alter, Bearbeitungsdauer, Fristquote und
Wartegründe, aufgeschlüsselt nach Amt, Dezernat, Gremium oder Art, dazu einen Export als CSV. Zugang hat, wer Anträge
sehen darf. In der Leitstelle stehen dieselben Werte je Mandant.

- Die Bearbeitungsdauer läuft vom Eingang bis zur Antwort, Umwandlung oder Ablehnung. Zurückgezogene Anträge zählen nicht.
- Dauer und Fristquote erscheinen ab fünf abgeschlossenen Vorgängen. Ämter und Gremien mit weniger Vorgängen stehen
  zusammen in einer Zeile.
- Anträge, die vor Version 0.16 abgeschlossen wurden, haben kein Abschlussdatum. Umgewandelte enden mit der Anlage ihrer
  Vorlage, die übrigen zählen nur als Eingang.

**Im Bürgerportal** erscheinen die Zahlen erst, wenn die Kommune sie unter *Einstellungen › Vorlagen › Anträge und
Anfragen* veröffentlicht; ab Werk ist das aus und setzt voraus, dass ihre Sitzungen dort stehen. Nichtöffentliche
Vorgänge zählen dann nicht mit, Betreffe und Personen stehen nie da, statt der Fraktionen steht „Fraktionen“. Nach
Ämtern gliedert das Portal nur, wenn auch Einreichende die beteiligten Ämter sehen
([Anfragen in Zahlen](../INSIGHT.md#11-anfragen-in-zahlen)).

## Personalrat

Geschäftsgang und Kennzahlen werten Vorgänge und Ämter aus, keine Personen. Das Prüfprotokoll hält trotzdem fest, wer wann gehandelt
hat. Vor der Einführung empfiehlt sich deshalb, den Personalrat zu beteiligen; ob die Mitbestimmung greift, richtet sich
nach dem Personalvertretungsrecht des Landes.

## Schnittstelle

Alle Schritte sind Befehle
(`POST /api/mandari/v1/session/<mandant>/befehle/<befehl>/v1`, [Schnittstelle](../SCHNITTSTELLE.md)):

| Befehl | Wirkung |
|---|---|
| `session.application.process` | Status, Federführung, einreichendes Gremium, Frist, Termin |
| `session.application_station.request`, `.complete`, `.cancel` | Stellungnahme anfordern, abgeben, zurückziehen |
| `session.application_progress.report`, `.delete` | Zwischenstand melden, zurücknehmen |
| `session.application.answer` | Antwort erteilen oder berichtigen |
| `session.response_period.save`, `.delete` | Antwortfrist festlegen, löschen |
| `session.processing_feedback.save` | Umfang der Rückmeldung |
| `session.processing_statistics.publish` | Zahlen im Bürgerportal zeigen oder zurücknehmen |

Jede Änderung meldet die Drehscheibe als `submission.progress_changed` (Anlass, Status, Amt, Termine, ohne Texte und ohne
Personen). Das Dokument der Antwort liefert `GET …/applications/{id}/answer/`, für das einreichende
Token und für Personen, die Anträge sehen dürfen. Anwendungen von Mandatstragenden bekommen denselben Stand über das
[Profil Einreichung](../schnittstelle/anmeldung.md#einreichen-profil-einreichung) (`mandari:processing`).
