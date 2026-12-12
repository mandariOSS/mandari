# Beispiel: eine eigene Anwendung auf mandari

Eine kleine Fraktions-App, die nur die Schnittstelle von mandari nutzt (Issue #1591). Sie meldet Personen über mandari
an, zeigt ihre Organisationen in Work, ihre offenen Aufgaben, die nächsten Fraktionssitzungen und Termine und hakt eine
Aufgabe ab. Sie braucht nur Python 3.12 oder neuer, keine weiteren Pakete. Lizenz: AGPL-3.0-or-later wie mandari.

Die Anleitung dazu steht in [Eigene Anwendungen](../../docs/schnittstelle/eigene-anwendungen.md) und
[Anmeldung für Anwendungen](../../docs/schnittstelle/anmeldung.md).

## Was das Beispiel zeigt

| Schritt | Wie | Wo im Code |
|---|---|---|
| Anmeldung | Code-Ablauf mit PKCE (S256), `state`, `nonce`, `iss` (RFC 9207) | `Mandari.anmeldeadresse`, `Mandari.rueckweg` |
| ID-Token | `iss`, `aud`, `nonce`, `exp` prüfen | `angaben_des_id_tokens` |
| Lesen | `GET /api/mandari/v1/work/`, `…/<organisation>/aufgaben/`, `…/fraktionssitzungen/` und `…/termine/` mit `work:lesen`, jeweils nur mit dem Recht, das die Seite in Work verlangt | `Mandari.organisationen`, `Mandari.aufgaben`, `Mandari.fraktionssitzungen`, `Mandari.termine` |
| Schreiben | Befehl `work.task.toggle_completion` mit `work:schreiben` und `Idempotency-Key` | `Mandari.erledigen` |
| Erneuern | bei Ablauf und bei 401 genau einmal, nie parallel | `Mandari.erneuern`, `Mandari.aufruf` |
| Abmelden | Refresh-Token widerrufen (RFC 7009) | `Mandari.abmelden` |

Tokens liegen nur im Speicher des Servers, nie im Browser. Ein Neustart meldet alle ab.

## Einrichten

1. **Anwendung registrieren.** In Work unter Einstellungen › Mitglieder und Rechte › Anwendungen (Recht
   „Organisation bearbeiten“):
   - Art: *vertraulich*
   - Redirect-URI: die Adresse der App mit `/rueckweg`, etwa `https://app.example.org/rueckweg`
   - Scopes: `openid`, `profile`, `work:lesen`; zum Abhaken zusätzlich `work:schreiben`

   Client-ID und Client-Secret erscheinen genau einmal.

2. **Starten.**

   ```bash
   export MANDARI_URL=https://mandari.example.org
   export MANDARI_CLIENT_ID=…
   export MANDARI_CLIENT_SECRET=…
   export APP_URL=https://app.example.org      # ohne Angabe http://localhost:8765
   export MANDARI_SCOPES="openid profile work:lesen work:schreiben"   # ohne Angabe nur lesen
   python fraktions_app.py
   ```

   Die App hört auf `127.0.0.1` und dem Port aus `APP_URL` (oder `HOST` und `PORT`). Vor ihr steht ein Proxy mit TLS:
   mandari nimmt Redirect-URIs nur mit `https` an, `http` nur für `localhost` auf einer Installation im
   Entwicklungsmodus.

3. **Anmelden.** Die Startseite verlinkt auf mandari. Wer `work:schreiben` anfordert, braucht dort einen zweiten
   Faktor; ohne ihn wirkt der Scope nicht, und die Schnittstelle antwortet beim Abhaken mit 403.

## Prüfen

```bash
python -m unittest discover -s beispiele/eigene-anwendung -t beispiele/eigene-anwendung
```

Die Tests prüfen jede Operation des Beispiels gegen die Beschreibung der Schnittstelle im Repository
(`docs/schnittstelle/openapi.json`) und den Ablauf gegen eine nachgebildete Installation. Die CI führt sie im Job
„Schnittstelle“ bei jeder Änderung der Beschreibung aus; dazu läuft der Client im Job „Test“ unverändert gegen einen
Server mit mandari (`mandari/apps/accounts/tests/test_oidc_beispiel_client.py`).
