# Anmeldedienst: Single Sign-on für Session

Stand: 2026-12-03 (Issue #95). Vorbereitet für docs.mandari.de unter `session/anmeldedienst/`. Code:
`mandari/apps/session/sso/`.

Beschäftigte einer Kommune melden sich bei Session mit dem Konto der Verwaltung an: über Microsoft Entra ID, Keycloak,
ADFS oder den Identitätsdienst des kommunalen Rechenzentrums. Die Kommune schaltet das selbst ein, ohne Änderung an
mandari, wahlweise über **OpenID Connect** oder **SAML 2.0**.

## Was passiert bei der Anmeldung

1. Die Person öffnet Session oder die Anmeldeseite mit einem Ziel in Session. Dort steht der Knopf
   „Mit *Name des Anmeldedienstes* anmelden“. Direkt geht es über `https://<installation>/session/<kurzname>/anmelden/`.
2. Der Identitätsdienst meldet die Person an, gegebenenfalls mit mehreren Faktoren, und schickt sie zurück.
3. mandari findet ihr Konto über die Kennung beim Identitätsdienst (`sub` bzw. NameID). Beim ersten Login entsteht das
   Konto (nur mit erlaubter E-Mail-Domain), und Rollen kommen aus den Gruppen.

Wer sich so angemeldet hat, meldet sich **nur noch über den Identitätsdienst** an: Das Konto hat kein Passwort bei
mandari. Wird die Person dort gesperrt, kommt sie nicht mehr hinein. Eine Anmeldung gilt höchstens so lange, wie
eingestellt (Standard 10 Stunden); danach fragt mandari erneut den Identitätsdienst.

## Einrichten

Session › Einstellungen › Datenschutz und Zugänge › **Anmeldedienst (SSO)**, Recht „Einstellungen verwalten“. Rechts auf
der Seite stehen die Adressen, die der Identitätsdienst braucht.

| Angabe | Bedeutung |
|---|---|
| Verfahren | OpenID Connect oder SAML 2.0 |
| Name auf dem Anmeldeknopf | etwa „Anmeldung der Stadtverwaltung“ |
| Erlaubte E-Mail-Domains | nur Adressen dieser Domains bekommen beim ersten Login ein Konto, eine je Zeile |
| Konten beim ersten Login anlegen | aus: Nur wer schon ein passendes Konto hat, kommt hinein |
| Rollen aus Gruppen | je Zeile `Gruppe = Rolle`, Gruppen genau wie beim Identitätsdienst geschrieben |
| Rolle ohne passende Gruppe | leer: Wer keiner zugeordneten Gruppe angehört, kommt nicht hinein |
| Höchstdauer einer Anmeldung | 1 bis 24 Stunden |

Eingeschaltet wird nur vollständig: mit Zugangsdaten, mindestens einer erlaubten Domain und einer Rolle.

### OpenID Connect (Entra ID, Keycloak)

Beim Identitätsdienst einen **vertraulichen Client** mit Code-Ablauf anlegen, Redirect-URI:
`https://<installation>/session/<kurzname>/anmeldedienst/rueckweg/`. In mandari Aussteller (Issuer), Client-ID und
Client-Secret eintragen. mandari nutzt PKCE (S256), `state` und `nonce` und prüft die Signatur des ID-Tokens mit den
Schlüsseln des Ausstellers.

**Keycloak:** Realm-URL als Aussteller, etwa `https://login.example.org/realms/verwaltung`. Am Client einen Mapper
„Group Membership“ mit Claim-Name `groups` anlegen, „Full group path“ aus.

**Entra ID:** App-Registrierung, Aussteller `https://login.microsoftonline.com/<Mandanten-ID>/v2.0`. Unter
„Tokenkonfiguration“ den Gruppenanspruch hinzufügen; Entra ID nennt Gruppen als Objekt-IDs, die dann links in der
Zuordnung stehen. Ab 200 Gruppen schickt Entra ID keine Liste mehr; dann die Gruppen auf die der Anwendung zugewiesenen
beschränken. Entra ID nennt `email_verified` nicht; die erlaubten Domains begrenzen, wer ein Konto bekommt.

### SAML 2.0 (ADFS, Entra ID, Keycloak)

Die Metadaten von mandari stehen unter `https://<installation>/session/<kurzname>/anmeldedienst/saml/metadaten/`
(Entity-ID ist dieselbe Adresse, Assertion Consumer Service `…/anmeldedienst/saml/acs/`, HTTP-POST). In mandari die
Adresse der Metadaten des Identitätsdienstes eintragen oder die Metadaten einfügen.

Der Identitätsdienst muss

- die **Assertion signieren** (Keycloak: „Sign assertions“ an),
- eine **dauerhafte NameID** schicken (`persistent` oder eine feste Kennung; `transient` lehnt mandari ab),
- die Attribute `email` (oder wie eingestellt) und `groups` mitgeben.

Verschlüsselte Assertions und eine Abmeldung über den Identitätsdienst (Single Logout) bietet mandari nicht an.

## Zweiter Faktor

Gilt im Mandanten die Pflicht zum zweiten Faktor (für alle oder für Verwaltungsrollen), bleibt sie auch bei der
Anmeldung über den Identitätsdienst: Die Person richtet dann zusätzlich einen zweiten Faktor bei mandari ein.

Sie entfällt nur, wenn die Kommune „Mehr-Faktor-Anmeldung des Anmeldedienstes anerkennen“ einschaltet **und** der
Identitätsdienst die Anmeldung mit mehreren Faktoren belegt:

- OpenID Connect: `amr` enthält `mfa`, oder `acr` ist einer der eingetragenen Werte. Sind Werte eingetragen, fordert
  mandari sie als `acr_values` an.
- SAML: Der Authentifizierungskontext (`AuthnContextClassRef`) ist einer der eingetragenen Werte, etwa
  `http://schemas.microsoft.com/claims/multipleauthn` bei Entra ID und ADFS.

Fehlt der Beleg, bleibt die Pflicht. Das gilt nur für diesen Mandanten; andere Gründe (Work, Leitstelle, andere
Mandanten) bleiben bestehen.

## Vorhandene Konten

Gibt es zur E-Mail-Adresse schon ein Konto, verbindet mandari es beim ersten Login nur, wenn es **keinen Zugang außerhalb
dieses Mandanten** hat (kein anderer Mandant, keine Organisation in Work, keine Leitstelle, keine Plattform-Administration)
und hier **keine Verwaltungsrolle** hat. Dann verliert es sein Passwort, und seine übrigen Sitzungen enden. Alle anderen
Konten melden sich weiter mit Passwort und zweitem Faktor an. So bleibt die Verwaltung des Mandanten als **Notzugang**
erreichbar, auch wenn der Identitätsdienst ausfällt.

Schaltet die Kommune den Anmeldedienst ab, setzen verbundene Konten über „Passwort vergessen“ ein Passwort.

## Rollen

Bei jeder Anmeldung gleicht mandari die Rollen mit den Gruppen ab: Rollen aus Gruppen kommen dazu, Rollen, die der
Anmeldedienst beim letzten Mal vergeben hat und die nicht mehr passen, fallen weg. Von Hand in mandari vergebene Rollen
bleiben. Ohne Rolle gibt es keinen Zugang. Einen Zugang, den die Verwaltung in mandari deaktiviert hat, öffnet der
Anmeldedienst nicht wieder.

## Sicherheit

- Abrufe beim Identitätsdienst nur über https an öffentliche Adressen. Einen Identitätsdienst im eigenen Netz gibt der
  Betrieb frei (`SSO_ERLAUBTE_HOSTS`).
- Kein Replay: `state`, `nonce` und PKCE gelten genau einmal (OIDC); bei SAML nur die Antwort auf die eigene Anfrage,
  gebunden an den Browser, jede Assertion genau einmal.
- Prüfprotokoll des Mandanten: Anmeldungen über den Anmeldedienst (mit Grund), gescheiterte Versuche mit kurzem Grund,
  neue Zugänge und Änderungen an Rollen, Änderungen an der Einrichtung (ohne Client-Secret).
- Das Client-Secret ist mit dem Schlüssel des Mandanten verschlüsselt und erscheint nie wieder.

## Betrieb

| Einstellung | Bedeutung |
|---|---|
| `SSO_ERLAUBTE_HOSTS` | Hosts im eigenen Netz, die Mandanten als Identitätsdienst eintragen dürfen (kommagetrennt) |
| `SSO_HTTP_ERLAUBT` | `http` zu diesen Hosts, nur für Entwicklung und Tests |
| `SAML_XMLSEC1` | Pfad zu `xmlsec1`, wenn es nicht im Suchpfad liegt (im Image enthalten) |

Die Einrichtung ist auch ein Befehl der Schnittstelle (`session.sso.configure`), den nur die Person selbst sendet, nie
eine Anwendung.

## Prüfung

- `apps/session/tests/test_anmeldedienst.py`: OpenID Connect gegen einen nachgebildeten Identitätsdienst.
- `apps/session/tests/test_anmeldedienst_saml.py`: SAML mit signierten Assertions (braucht `xmlsec1`).
- `apps/session/tests/test_anmeldedienst_keycloak.py`: Rauchtest gegen Keycloak im CI-Job „SSO-Rauchtest“ (OIDC, SAML,
  Sperre im Identitätsdienst).
