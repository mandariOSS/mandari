# Anmeldesicherheit: Zwei-Faktor-Pflicht, Bestätigung, Leerlauf, Sicherheitsschlüssel, Admin-Netze

Implementierungsnotiz. Code: `apps/accounts/two_factor_policy.py`,
`apps/accounts/middleware.py`, `apps/accounts/views.py` (`TwoFactorEnrollView`),
`apps/accounts/webauthn_service.py`, `apps/accounts/views_webauthn.py`,
`frontend/js/webauthn.ts`, `apps/accounts/bestaetigung.py`, `apps/accounts/leerlauf.py`,
`apps/accounts/neues_geraet.py`. Tests: `apps/accounts/tests/test_two_factor_policy.py`,
`apps/accounts/tests/test_webauthn.py`, `test_bestaetigung.py`, `test_leerlauf.py`,
`test_neues_geraet.py`.

## Wer einen zweiten Faktor verwenden muss

| Bereich | Pflicht für |
|---|---|
| Plattform | Superuser und Staff |
| Work | die Administration und alle Mitglieder mit einem Recht, Mitglieder, Rollen, Einstellungen oder API-Zugänge zu verwalten (`WORK_VERWALTUNGSRECHTE`: `members.invite`, `members.edit`, `members.remove`, `members.manage_roles`, `organization.edit`, `organization.manage_roles`, `organization.admin`, `organization.api_tokens`); Mitglieder mit einer Rolle mit „2FA erforderlich“; alle Mitglieder, wenn die Organisation „2FA für alle Mitglieder“ eingeschaltet hat |
| Session | Nutzer mit Administrator-, Benutzer- oder Einstellungsrechten, Nutzer mit einem Recht am Protokoll (Audit-Log anzeigen oder exportieren), Mitglieder einer Leitstelle (Mandantengruppe, Issue #317); Mandatskonten, also Konten, die mit einer aktiven Person eines Mandanten verknüpft sind ([Mandatskonten](session/mandatskonten.md), Issue #1899): Der Faktor steht dort schon vor der Verknüpfung; alle Nutzer, wenn der Mandant „2FA für alle Nutzer“ eingeschaltet hat |

Maßgeblich sind nur aktive Mitgliedschaften in aktiven Organisationen bzw.
Mandanten. In Work zählen die wirksamen Rechte wie bei jeder
Berechtigungsprüfung (`PermissionChecker`): Rechte der Rollen und Einzelrechte
der Mitgliedschaft, abzüglich verweigerter Rechte. Die Vorgaberollen
„Fraktionsvorsitz“, „Stellv. Vorsitz“ und „Geschäftsführung“ fallen damit
unter die Pflicht, ebenso jede eigene Rolle und jedes Einzelrecht aus der
Liste. Gastzugänge (`guests.*`) zählen nicht dazu. Die Schalter liegen in den
Organisationseinstellungen (Work, Karte „Anmeldesicherheit“) und in den
Session-Einstellungen (Karte „Anmeldesicherheit“, Recht „Einstellungen
verwalten“, mit Audit-Eintrag).

**Empfehlung für alle übrigen (Work):** Konten ohne zweiten Faktor sehen auf
Start im Hinweisband „Schützen Sie Ihr Konto mit einem zweiten Faktor“ mit
„Einrichten“ (Profil › Sicherheit) und „Später“. „Später“ stellt den Hinweis
30 Tage zurück (`User.settings["zwei_faktor_hinweis_spaeter_bis"]`, gilt in
allen Organisationen der Person). Ausgenommene Demo-Zugänge sehen ihn nicht,
ebenso Installationen ohne `TWO_FACTOR_ENFORCEMENT`.

**Übersicht für die Administration:** Die Mitgliederliste zeigt „Zweiter
Faktor: ja/nein“ nur der Administration und Mitgliedern mit
`organization.edit`, nicht schon mit `members.view_details`.

## Durchsetzung

- **Beim Login:** Nach geprüftem Passwort führt ein Konto mit Pflicht, aber
  ohne eingerichteten Faktor, direkt in die Einrichtung
  (`/accounts/zwei-faktor/einrichten/`): QR-Code scannen, Code bestätigen,
  Backup-Codes sichern. Angemeldet wird erst danach. Der Zwischenstand gilt
  15 Minuten; fünf Fehlversuche in 15 Minuten sperren. Zählung und Protokoll
  teilen sich alle Wege, auf denen ein Code geprüft wird – zweiter Anmeldeschritt,
  diese Einrichtung und die Einrichtung im Work-Profil (`apps/accounts/second_factor.py`).
- **Bestehende Sitzungen:** `TwoFactorEnforcementMiddleware` leitet angemeldete
  Konten mit offener Pflicht auf die Einrichtung um (HTMX: `HX-Redirect`,
  JSON/XHR: 403). Ausgenommen sind `/accounts/`, statische Dateien und der
  Health-Check. Das Ergebnis wird je Sitzung fünf Minuten zwischengespeichert;
  Änderungen an Rollen oder Schaltern wirken spätestens nach fünf Minuten.
- **Profil:** Wer verpflichtet ist, kann den zweiten Faktor nicht deaktivieren.
- **Einrichtungsseite:** Ein aktiver zweiter Faktor wird dort nie ersetzt (Secret und
  Backup-Codes bleiben); Deaktivieren geht nur mit Passwort im Profil.

## Anmeldung und Konto

- **Ratenbegrenzung:** Fehlversuche der letzten 15 Minuten zählen je Adresse (5),
  bei IPv6 je /64-Netz (5), und je Konto (10) – auch wenn die Versuche von vielen
  Adressen kommen.
- **Passwortrichtlinie:** Registrierung, Einladung, Passwortwechsel und Zurücksetzen
  prüfen gegen `AUTH_PASSWORD_VALIDATORS` (mindestens 12 Zeichen, keine gängigen
  oder rein numerischen Passwörter).
- **Passwort-Speicherung:** Argon2id mit den OWASP-Parametern 19 MiB, zwei Durchläufe,
  ein Faden (`apps/accounts/hashers.py`, `PASSWORD_HASHERS`). Ein Hash dauert rund
  30 ms und belegt 19 MiB nur für diese Zeit. Ältere Hashes (PBKDF2, Argon2 mit
  anderen Parametern) bleiben prüfbar und werden bei der nächsten erfolgreichen
  Anmeldung ersetzt, ohne Migration und ohne Zurücksetzen.
- **„Passwort vergessen“:** höchstens 3 Mails je Adresse und 10 je IP-Adresse und
  Stunde; darüber dieselbe Antwort ohne Versand.
- **„Sitzung beenden“** löscht die Sitzung über den eingestellten Sitzungsspeicher
  (bei `cached_db` auch aus dem Cache).
- **Sitzungen enden bei Sicherheitsereignissen** (Issue #1885,
  `SessionService.end_sessions_after_security_event`). Mit ihnen enden ihre Einträge
  in der Geräteliste, offene WebSocket-Verbindungen (Signal `sessions_ended`) und die
  Zugänge verbundener Anwendungen (OpenID Connect, mit Auslöser im Prüfprotokoll):

  | Ereignis | Welche Sitzungen enden |
  |---|---|
  | Passwort im Profil geändert | alle außer der, in der gewechselt wurde |
  | Passwort über den Link aus der Mail neu gesetzt | alle |
  | Zweiter Faktor (Authenticator-App) im Profil abgeschaltet; Passkeys und Schlüssel bleiben | alle außer der, in der abgeschaltet wurde |
  | Zweiter Faktor per `reset_two_factor` zurückgesetzt | alle |
  | Konto im Admin gesperrt (`is_active` aus) | alle |

  Eine eigene Meldung „Sitzungen beendet“ gibt es dabei nicht. Die Hinweise zum
  Abschalten und Zurücksetzen des zweiten Faktors nennen das Ende, die Hinweise zum
  Passwort nennen es nicht, und eine Sperre legt keinen Hinweis an.

  Die Live-Verbindung `ws/echtzeit/` tritt der Gruppe ihres Kontos bei
  (`apps/common/echtzeit/sitzung.py`). Bei jedem Sitzungsende des Kontos prüft sie
  ihre Sitzung sofort und schließt mit 4440, wenn sie nicht mehr gilt; die übrigen
  Verbindungen (Bearbeiten, Vorbereitung, Protokollnotizen) tun das über ihre
  Gruppe je Person.

## Erneute Bestätigung vor heiklen Schritten (Issue #1885)

Eine offene Sitzung allein reicht für Schritte nicht, die anderen Zugang geben oder
Daten herausgeben. Liegen Anmeldung und letzte Bestätigung länger als 15 Minuten zurück,
fragt mandari nach dem Passwort oder dem Code der Authenticator-App. Danach läuft der
Schritt mit den abgeschickten Angaben weiter, nichts muss neu eingegeben werden.

| Bereich | Schritte |
|---|---|
| Rollen und Rechte | Rollen anlegen, ändern, löschen, zurücksetzen; Rollen und Einzelrechte vergeben; Eigentümerschaft übertragen; Einladungen mit einer Rolle, die verwalten darf; deaktivierte Personen mit solchen Rechten zurückholen (in Session jeden Zugang) |
| Zugänge | API-Token, eigene Anwendungen und ihre Geheimnisse, Token der öffentlichen API, Kalendergeräte |
| Sicherheit | Zwei-Faktor-Pflicht und Leerlauf-Grenze, Anmeldedienst, Ende-zu-Ende-Verschlüsselung |
| Daten | Export der eigenen Daten (Art. 15 und 20 DSGVO) und Gesamtexport ([EXPORTFORMAT.md](EXPORTFORMAT.md)) anlegen und herunterladen |
| Eigenes Konto | zweiten Faktor einrichten (hat das Konto schon einen Sicherheitsschlüssel: neu anmelden) |
| Django-Admin | Organisationen, Mandanten, Konten, Passwörter, Rollen, Mitgliedschaften und Anwendungen speichern oder löschen, API-Token erzeugen |

- **Wo es steht:** am Befehl (`befehl(…, bestaetigung=True)` oder eine Funktion, die den
  Inhalt prüft), in Ansichten `bestaetigung.verlangen(request)`, im Admin
  `BestaetigungAdminMixin`. Die vollständige Liste prüft `test_bestaetigung.py`.
- **Schnittstelle:** Gilt für Befehle mit Browser-Sitzung (403 `bestaetigung-noetig`).
  Zugriffe mit Token brauchen keine Bestätigung; das Token hat die Person ausgestellt.
- **Fünf falsche Eingaben** beenden die Sitzung. Die Versuche stehen im
  Sicherheitsprotokoll. Falsche Codes zählen zusätzlich in die Sperre des zweiten
  Faktors für das Konto, falsche Passwörter nur für die Sitzung: Wer eine fremde
  Sitzung hat, soll damit nicht die Person selbst aussperren.
- Konten ohne Passwort und ohne App (Anmeldedienst, nur Passkey) melden sich neu an.
- Einen Passkey hinzufügen verlangt weiter eine frische Anmeldung (siehe unten).

## Abmelden ohne Eingabe (Issue #1885)

Eine Sitzung gilt 30 Tage. Für Personen mit Zwei-Faktor-Pflicht über ihre Verwaltungsrechte
endet sie früher, wenn niemand damit arbeitet:

| Bereich | Grenze ab Werk | Einstellbar |
|---|---|---|
| Plattform-Administration | 2 Stunden | `PLATTFORM_LEERLAUF_MINUTEN` |
| Session | 8 Stunden | Einstellungen › Anmeldesicherheit, 30 Minuten bis 7 Tage |
| Work | 7 Tage | Mitglieder und Rechte › Anmeldesicherheit, 30 Minuten bis 7 Tage |

Verwaltet jemand mehreres, gilt die kürzeste Grenze. Alle anderen Konten und gemeinsam
genutzte Demo-Zugänge haben keine.

- **Als Arbeit zählt** eine Seite aufrufen, ein Formular absenden sowie Tippen, Klicken und
  Blättern auf einer offenen Seite. Abfragen im Hintergrund (Live-Stand, Meldungen) zählen
  nicht.
- **Zwei Minuten vorher** fragt die Seite „Noch da?“. Danach verdeckt ein Dialog den
  Inhalt. Nach der Anmeldung in einem neuen Tab geht es auf der Seite weiter, Eingaben
  bleiben erhalten.
- Offene WebSocket-Verbindungen enden mit. Das Sicherheitsprotokoll nennt beim Abmelden den
  Grund „leerlauf“.
- Eine geänderte Grenze wirkt spätestens nach fünf Minuten.

## Nutzungsbedingungen für das Konto (Issue #1953)

Code: `apps/accounts/nutzungsbedingungen.py`, `views_nutzungsbedingungen.py`, `NutzungsbedingungenMiddleware`; Tests:
`test_nutzungsbedingungen.py`.

Nutzungsbedingungen regeln das Konto selbst (Nutzung, Missbrauch, Sperre, Löschung) zwischen der Person und dem Betreiber
der Installation. Die AGB richten sich an die buchende Organisation und werden hier nicht abgefragt. Auch in die
Verarbeitung ihrer Daten willigt die Person damit nicht ein: Auf die Datenschutzerklärung verweist die Kontoanlage mit
einem Satz ohne Häkchen.

- **Einschalten:** Text veröffentlichen, Adresse in `NUTZUNGSBEDINGUNGEN_URL` eintragen (falls er nicht unter
  `MARKETING_URL/nutzungsbedingungen/` steht), dann `NUTZUNGSBEDINGUNGEN_FASSUNG` auf den Tag setzen, ab dem er gilt.
  Der Tag darf in der Zukunft liegen. Ohne Angabe fragt mandari niemanden.
- **Kontoanlage:** Einladung in Work, Selbstregistrierung, Einladung zum Sitzungsdienst und zum Mandatskonto legen ein
  Konto nur mit Häkchen an.
- **Alle anderen Konten** (Bestand, Anmeldedienst, Bereitstellung, Anlage im Admin) kommen beim nächsten Seitenaufruf
  auf die Seite `/accounts/nutzungsbedingungen/` und danach dorthin, wo sie hinwollten. Abgeschickte Formulare,
  automatisches Sichern und nachgeladene Teile einer Seite laufen durch, damit keine Eingabe verloren geht.
  Kontoseiten und Abmelden bleiben ohne Zustimmung erreichbar.
- **Neue Fassung:** ein späteres Datum. Alle Konten werden erneut gefragt, die Seite nennt den Grund.
- **Anwendungen:** Die Anmeldung einer Anwendung (OpenID Connect) fragt ebenfalls zuerst. Laufende Zugänge bleiben gültig;
  eine neue Fassung meldet keine App ab.
- **Nachweis:** `User.terms_version` (Fassung) und `User.terms_accepted_at` (Zeitpunkt), sichtbar im Profil in Work, im
  Datenexport der Person und im Admin (nur lesen), dazu je Zustimmung ein Eintrag im Sicherheitsprotokoll
  (`terms_accepted`).
- Gemeinsam genutzte Demo-Zugänge (`TWO_FACTOR_EXEMPT_EMAIL_DOMAINS`) werden nicht gefragt.

## Anmeldung ohne Passwort (Issue #1923)

Passwörter lassen sich erraten, wiederverwenden und auf gefälschten Seiten abfragen.
Die Anmeldeseite bietet deshalb die Anmeldung mit Passkey. Der Anmeldelink per E-Mail
ist gebaut, aber ausgeschaltet (`LOGIN_LINK_ENABLED`, Standard `false`): Er soll das
Passwort ablösen, nicht neben ihm stehen, und geht deshalb erst zusammen mit dem Ende
der Anmeldung per Passwort an (Entscheidung vom 13.12.2026, Stufe 2 in #1923). Bis
dahin bleibt das Passwort nutzbar.

| Weg | Ablauf | Schutz vor gefälschten Seiten | Ersetzt |
|---|---|---|---|
| **Passkey** | „Mit Passkey anmelden“ oder Auswahl im Vorschlag des Adressfelds → Gerät prüft Fingerabdruck, Gesicht oder PIN → mit Authenticator-App folgt ihr Code → angemeldet | ja: Der Passkey ist an die Adresse der Installation gebunden und antwortet einer anderen Seite nicht | nur das Passwort |
| **Anmeldelink** | Adresse eingeben, „Anmeldelink per E-Mail“ → Link in der Mail öffnen → „Anmelden“ bestätigen → weiter wie nach dem Passwort | teilweise: Es gibt nichts abzutippen, der Link führt immer zur echten Adresse und gilt nur in dem Browser, der ihn angefordert hat | nur das Passwort |

- **Passkey als erster Schritt** (`passkey_options`, `passkey_authenticate`): Der
  Server verlangt die Prüfung der Person am Gerät (`userVerification: required`). Ein
  Schlüssel, der nur berührt wird, meldet so nicht an; er bleibt zweiter Schritt. Der
  Passkey ersetzt das Passwort, nicht den zweiten Faktor (Entscheidung vom
  13.12.2026): Hat das Konto eine Authenticator-App, folgt ihr Code oder ein
  Backup-Code. Ein Schlüssel gilt in diesem zweiten Schritt nicht mehr, er war schon
  die erste Prüfung. Bei Zwei-Faktor-Pflicht ohne App folgt deren Einrichtung: Der
  Passkey erfüllt die Pflicht nicht. Ohne App und ohne Pflicht meldet der Passkey
  allein an, wie ein Passwort ohne zweiten Faktor. Als Anmeldung mit zweitem Faktor
  (geschützte Scopes des OpenID-Connect-Anbieters) zählt erst der Code. Die
  Challenge liegt nicht in der Sitzung, sondern reist signiert mit (15 Minuten gültig,
  einmalig über den Cache): Besucher der Anmeldeseite bekommen so keine Sitzung.
  Fehlversuche zählen in die Sperre je Adresse. Ohne Passwort meldet nur ein Schlüssel
  an, den das Konto schon einmal mit Prüfung der Person benutzt hat: bei der
  Registrierung oder im zweiten Schritt nach Passwort oder Anmeldelink. Die Prüfung
  allein in der Anmeldung reicht nicht, denn ein Schlüssel ohne PIN lässt sich nach
  einem Diebstahl mit einer neuen PIN versehen.
- **Anmeldelink** (`apps/accounts/anmeldelink.py`): 15 Minuten gültig, einmal
  verwendbar, höchstens 3 Mails je Adresse und 10 je IP-Adresse und Stunde. Der Aufruf
  des Links zeigt nur die Seite „Du meldest dich an als …“; erst der Knopf löst ihn
  ein. Link-Prüfer in Mailprogrammen, die Links vorab aufrufen, verbrauchen ihn so
  nicht. Jede abgeschlossene Anmeldung und jeder Passwortwechsel macht ältere Links
  ungültig. Die 15 Minuten zählen ab der Übergabe der Mail an den Postausgang; scheitert
  sie, wiederholt der Worker den Auftrag mit einem neuen Link. Antwort und Antwortzeit
  verraten nicht, ob es zu einer Adresse ein Konto gibt: Das Konto wird erst nach dem
  Senden der Antwort gesucht, die Mail baut und
  versendet der Auftrag `apps.accounts.anmeldelink.link_senden` (Warteschlange `mail`,
  Mailart `konto.anmeldelink`). Mit dem Backend `journal` läuft er im Worker; im Journal
  stehen nur die Kennung des Kontos und die des Browsers, weder Adresse noch Link.
- **Nur im anfordernden Browser:** Die Sitzung des Browsers, der den Link anfordert,
  merkt sich eine zufällige Kennung. Der Link nennt sie, und seine Signatur schließt
  sie ein. Ein Link, der abfließt (weitergeleitete Mail, Protokoll eines Proxys,
  Vorschau eines fremden Dienstes), meldet auf einem anderen Gerät niemanden an.
  Dort zeigt die Seite „Link gilt in diesem Browser nicht“ und schickt auf
  Knopfdruck einen neuen Link an dieselbe Adresse (am Rechner angefordert, die
  Mail am Handy geöffnet); der erste Link bleibt für seinen Browser gültig. Der
  vorgelegte Link belegt dabei den Zugang zum Postfach: Die Anforderung zählt
  einmal je vorgelegtem Link und nicht ins Kontingent je Adresse. Wer für eine
  fremde Adresse Links anfordert, sperrt deren Inhaberin so nicht aus. Eine
  Sitzung merkt sich die drei jüngsten Kennungen. Ans Netz (IP-Adresse) ist der
  Link nicht gebunden: Die wechselt zwischen WLAN und Mobilfunk, und hinter einer
  Adresse sitzt oft ein ganzes Büro. Grenzen: Wer das Postfach selbst mitliest,
  fordert im eigenen Browser einen Link an; davor schützt nicht die Bindung,
  sondern der zweite Faktor. Und der Link gilt nur unter der Adresse, unter der
  die Mail ihn nennt (`SITE_URL` oder ein eingetragener Portal-Host): Wer ihn
  unter einem anderen Namen der Installation anfordert, braucht den Knopf
  „Neuen Link senden“.
- **Nur für bestätigte Adressen:** Einen Anmeldelink bekommt nur ein Konto, dessen
  Adresse bestätigt ist, und der Link bestätigt selbst keine Adresse. Ein Konto, das
  jemand mit einer fremden Adresse und eigenem Passwort angelegt hat, öffnet er der
  Inhaberin des Postfachs nicht: Sie arbeitete sonst in einem Konto, in das sich die
  andere Person weiter mit ihrem Passwort anmeldet. Der Weg dorthin bleibt „Passwort
  vergessen“, das das fremde Passwort ersetzt.
- **Adresse nachträglich bestätigen** (`apps/accounts/adressbestaetigung.py`): Wer
  angemeldet ist und eine unbestätigte Adresse hat, fordert unter
  `/accounts/adresse-bestaetigen/` eine Mail mit Bestätigungslink an (48 Stunden
  gültig, einmal verwendbar; höchstens 3 Mails je Adresse und 30 je IP-Adresse und
  Stunde, 5 je Konto und Tag; Mailart `konto.adresse`). Nach jeder Anmeldung mit
  Passwort, Passkey oder Anmeldelink weisen Work und Session einmal darauf hin
  (nicht nach einer Anmeldung über den Anmeldedienst einer Verwaltung: Dort pflegt
  der Dienst die Adresse). Den Einstieg zeigen außerdem „Mein Profil › Sicherheit“ in Work,
  das Personenmenü in Session und im Bürgerportal und die Seite „Passkeys und
  Sicherheitsschlüssel“, jeweils nur solange die Bestätigung fehlt. Der Link bestätigt
  nur das Konto, mit dem die Person angemeldet ist: Er beweist die Kontrolle über das
  Postfach, die Anmeldung die über das Konto. Ohne Anmeldung führt er zur Anmeldung
  und zurück, mit einem anderen Konto wird er abgewiesen. Ein fremd angelegtes Konto
  bestätigt die Inhaberin des Postfachs so nie. Erst der Knopf auf der Seite hinter
  dem Link bestätigt; Link-Prüfer in Mailprogrammen lösen nichts aus. Die Anmeldung
  muss dabei frisch sein (15 Minuten, sonst kurz erneut anmelden): Eine Sitzung, die
  an einem gemeinsam genutzten Rechner offen geblieben ist, bestätigt so kein fremdes
  Postfach. Der Beleg ist an seinen Zweck gebunden: Die Seite der Selbstregistrierung
  löst ihn nicht ein, und deren Links gelten hier nicht. Der eingelöste Beleg wird
  gelöscht, abgelaufene räumt die nächste Anforderung weg. Scheitert der Versand,
  sagt die Seite das.
- **Links in Mails zeigen auf die Installation:** Anmeldelink und Bestätigungslink
  beginnen mit `SITE_URL`, nicht mit dem Host der Anfrage (`views.mail_basis`). Nur
  ein eigener Host aus `PORTAL_HOSTS` bleibt erhalten, weil dort die Sitzung der
  Person liegt.
- **Das Ziel reist nicht in der Mail:** Wohin es nach der Anmeldung geht (`next`),
  merkt sich die Sitzung des Browsers, der den Link angefordert hat. Wer für eine
  fremde Adresse einen Link anfordert, bestimmt nicht, wo deren Inhaberin landet.
- **Warum ein Link und kein Code:** Einen Code tippt die Person ab, auch auf einer
  gefälschten Seite, die ihn sofort an die echte weiterreicht. Das BSI bewertet solche
  Codes deshalb als nicht phishing-resistent. Ein Link lässt sich nicht abtippen.
- **Der Link ersetzt nie den zweiten Faktor.** Wer eine Authenticator-App, einen
  Passkey oder einen Sicherheitsschlüssel eingerichtet hat, bestätigt danach wie nach
  dem Passwort. Ein fremder Blick ins Postfach reicht dann nicht für die Anmeldung.
  Für Konten ohne zweiten Faktor ist das Postfach schon heute der Generalschlüssel
  („Passwort vergessen“); der Anmeldelink ändert daran nichts.
- **Ein registrierter Passkey schützt jeden Weg:** Sobald ein Konto einen Passkey oder
  Sicherheitsschlüssel hat, verlangt mandari ihn (oder, falls eingerichtet, den Code
  der Authenticator-App) auch nach dem Passwort und nach dem Anmeldelink. Deshalb zwei
  registrieren, einen als Reserve. Geht der einzige verloren und gibt es keine App,
  hilft die Administration mit `reset_two_factor`.
- **Nicht für jedes Konto:** Konten eines Anmeldedienstes (Single Sign-on) melden sich
  weiter nur über ihn an, gesperrte Konten gar nicht. In der Demo-Umgebung fehlen
  beide Wege.
- **Schalter:** `LOGIN_LINK_ENABLED=true` schaltet den Anmeldelink ein (Standard aus,
  siehe oben). Die Anmeldung mit Passkey hängt nicht daran.

## Sicherheitsschlüssel und Passkeys (WebAuthn/FIDO2)

- **Verwaltung** unter `/accounts/sicherheitsschluessel/` (verlinkt aus der
  Profil-Sicherheit): Passkeys und Schlüssel mit Bezeichnung registrieren, auflisten,
  mit Passwort entfernen. Eine Authenticator-App ist dafür keine Voraussetzung mehr
  (#1923). Schaltet jemand die App ab, bleiben Passkeys und Schlüssel bestehen.
- **Hinzufügen nur kurz nach einer Anmeldung:** Ein Passkey meldet allein an und
  übersteht jeden Passwortwechsel. Eine offene Sitzung reicht deshalb nicht
  (unbeaufsichtigter Browser, abgegriffenes Sitzungs-Cookie): Liegt die Anmeldung in
  dieser Sitzung mehr als 15 Minuten zurück, zeigt die Seite statt des Formulars
  „Erneut anmelden“ und führt danach zurück. Außerdem muss die Adresse des Kontos
  bestätigt sein. Wer ein Konto mit einer fremden Adresse anlegt, hinterlegt so keinen
  Schlüssel, der bleibt, wenn die Inhaberin des Postfachs das Passwort neu setzt.
  Konten aus `createsuperuser` gelten als bestätigt; ältere bestätigen ihre Adresse
  nachträglich („Adresse nachträglich bestätigen“ oben).
- **Ohne Passwort oder nur zweiter Schritt:** Ein Passkey meldet ohne Passwort an,
  wenn er auffindbar auf dem Gerät liegt und das Gerät die Person bei der Registrierung
  geprüft hat. Der Browser meldet das (`credProps`); die Liste nennt Schlüssel, die das
  nicht können, „nur als zweiter Schritt“. Schlüssel, bei denen es offen ist (vor
  #1923 registriert, oder der Browser meldete nichts), stehen als „bisher nur als
  zweiter Schritt“ in der Liste: Die erste Anmeldung mit Passwort oder Anmeldelink
  und diesem Schlüssel, bei der das Gerät die Person prüft, schaltet sie frei.
- **Anmeldung im zweiten Schritt:** Nach Passwort oder Anmeldelink erscheint „Mit
  Sicherheitsschlüssel anmelden“, sobald ein Schlüssel registriert ist. Es gelten
  dieselben Sperren und Protokolleinträge wie beim Code. Hat das Konto keine
  Authenticator-App, zeigt die Seite kein Code-Feld.
- **Prüfung:** Challenges sind einmalig und fünf Minuten gültig (Passkey als erster
  Schritt: 15 Minuten, siehe oben). Die
  Relying-Party-ID ist die Hauptdomain, damit Schlüssel auch auf
  Organisations-Subdomains funktionieren. Anfragen von fremden Domains werden
  abgewiesen. Der Signaturzähler erkennt geklonte Schlüssel. Gespeichert werden
  nur öffentliche Schlüsseldaten.
- **Pflicht für die Plattform-Administration:** Mit
  `TWO_FACTOR_REQUIRE_SECURITY_KEY_FOR_SUPERUSERS` müssen Superuser einen
  Schlüssel registrieren (Umleitung auf die Verwaltungsseite) und sich damit
  anmelden. App-Codes gelten dann nicht mehr, Backup-Codes bleiben der
  Notfallweg. Nach der Anmeldung mit Passkey ist der Schlüssel schon vorgelegt; dort
  gilt der Code der App. Erst einschalten, wenn Schlüssel ausgegeben sind – je Person
  mindestens zwei, einer davon als Reserve.

## Konfiguration

| Variable | Standard | Bedeutung |
|---|---|---|
| `TWO_FACTOR_ENFORCEMENT` | `true` in Produktion, `false` bei `DEBUG` | Pflicht durchsetzen |
| `TWO_FACTOR_EXEMPT_EMAIL_DOMAINS` | `demo.mandari.de` | Ausgenommene Domains für gemeinsam genutzte Demo-Zugänge ohne echte Daten; gilt nie für Plattform-Administration (Staff, Superuser). In Installationen ohne Demo-Zugänge leer setzen. |
| `TWO_FACTOR_REQUIRE_SECURITY_KEY_FOR_SUPERUSERS` | `false` | Superuser nur mit Sicherheitsschlüssel |
| `HEIKLE_SCHRITTE_BESTAETIGEN` | `true` in Produktion, `false` bei `DEBUG` | Vor heiklen Schritten Passwort oder Code verlangen |
| `LEERLAUF_ABMELDEN` | `true` in Produktion, `false` bei `DEBUG` | Personen mit Verwaltungsrechten ohne Eingabe abmelden |
| `PLATTFORM_LEERLAUF_MINUTEN` | `120` | Grenze für die Plattform-Administration (Staff, Superuser) |
| `NUTZUNGSBEDINGUNGEN_FASSUNG` | leer (keine Zustimmung) | Datum (JJJJ-MM-TT), ab dem die Fassung der Nutzungsbedingungen gilt |
| `NUTZUNGSBEDINGUNGEN_URL` | `MARKETING_URL/nutzungsbedingungen/` | Text der Nutzungsbedingungen |
| `DATENSCHUTZ_URL` | `MARKETING_URL/datenschutz/` | Datenschutzerklärung, verlinkt bei der Kontoanlage und in der Fußzeile der Kontoseiten |
| `WEBAUTHN_RP_ID` | `MAIN_DOMAIN` | Relying-Party-ID (Hauptdomain ohne Port) |
| `WEBAUTHN_RP_NAME` | `mandari` | Anzeigename im Browser-Dialog |
| `LOGIN_LINK_ENABLED` | `false` | Anmeldelink per E-Mail anbieten (ersetzt das Passwort, nie den zweiten Faktor). Aus, bis er das Passwort ablöst |
| `ADMIN_ALLOWED_NETWORKS` | leer (keine Beschränkung) | Kommagetrennte CIDR-Netze, aus denen `/admin/` erreichbar ist, z. B. VPN-Netz und feste Büroadressen |

`ADMIN_ALLOWED_NETWORKS` setzt voraus, dass der vorgelagerte Reverse-Proxy
`X-Forwarded-For` durch die echte Client-Adresse ersetzt (Caddy tut das für
nicht vertrauenswürdige Clients). Ohne Proxy wird `REMOTE_ADDR` verwendet.

## Einführung und Notfall

- Beim Einschalten werden betroffene Konten bei der nächsten Anfrage in die
  Einrichtung geführt. Vorher informieren: Authenticator-App bereithalten,
  Backup-Codes im Passwort-Manager ablegen.
- Verlust des Geräts: Anmeldung mit einem Backup-Code. Sind auch diese
  verloren, setzt die Plattform-Administration nach Identitätsprüfung den
  zweiten Faktor zurück – bewusst nicht im Django-Admin, sondern protokolliert
  per Befehl:

  ```bash
  python manage.py reset_two_factor person@example.org --reason "Ticket 123, Identität per Rückruf geprüft"
  ```

  Entfernt werden Authenticator-App, Backup-Codes und Sicherheitsschlüssel, und
  alle Sitzungen des Kontos enden; beim nächsten Login folgt die erneute Einrichtung.
  Die Person erhält darüber einen Sicherheitshinweis per E-Mail.

## Sicherheitshinweise

Sicherheitsrelevante Änderungen am eigenen Konto legen einen Hinweis an
(`apps/accounts/security_notifications.py`, Modell `SecurityNotification`). Die
Sicherheitsseite im Profil (`/work/<org>/profile/security/`) zeigt die letzten zehn;
neue sind markiert und gelten mit dem Anzeigen als gelesen.

| Ereignis | Hinweis | E-Mail |
|---|---|---|
| Passwort im Profil geändert oder über den Link zurückgesetzt | ja | ja |
| Zweiter Faktor eingerichtet, abgeschaltet oder per `reset_two_factor` zurückgesetzt | ja | ja |
| Sicherheitsschlüssel/Passkey hinzugefügt oder entfernt | ja | ja |
| Anmeldung an einem neuen Gerät | ja | ja, abstellbar |
| Sitzung(en) im Profil beendet | ja | nein |

Die Mail geht nach dem Commit über die SMTP-Konfiguration der Plattform an die Adresse des
Kontos und nennt Zeitpunkt, Gerät und IP-Adresse der auslösenden Anfrage sowie den Weg zum
Zurücksetzen des Passworts. Scheitert der Versand, bleibt die Änderung wirksam; der Hinweis
bleibt mit „nicht per E-Mail gemeldet“ stehen (`email_sent`).

**Neues Gerät** (`apps/accounts/neues_geraet.py`, Issue #1885) ist ein Browser ohne das Cookie
`mandari_geraet`, das mandari nach jeder abgeschlossenen Anmeldung setzt (180 Tage, bis zu fünf
Konten je Browser). Die erste Anmeldung eines Kontos, gemeinsam genutzte Demo-Zugänge und die
Anmeldung über den Anmeldedienst einer Verwaltung melden nichts; dasselbe Gerät ohne Cookie
(privates Fenster) meldet sich höchstens einmal am Tag. Abstellen lässt sich die Mail unter
Profil › Sicherheit in Work und unter `/accounts/sicherheitsschluessel/`.

Der Knopf „Das war ich nicht“ in der Mail führt auf eine Seite, die erst auf Knopfdruck etwas
tut. Dann enden alle Sitzungen und verbundenen Anwendungen, das bisherige Passwort gilt nicht
mehr, und die Person legt ein neues fest. Passkeys, die seit der gemeldeten Anmeldung
dazukamen, melden nicht mehr allein an. Zweite Faktoren bleiben: Wer nur das Postfach hat,
soll darüber keinen loswerden. Einen fremden Faktor entfernt `reset_two_factor`. Der Link gilt
sieben Tage und nur bis zum nächsten Passwortwechsel.
