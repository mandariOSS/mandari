# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Beispiel einer eigenen Anwendung auf der Schnittstelle von mandari (Issue #1591): eine kleine Fraktions-App.

Sie meldet Personen über mandari an (OpenID Connect, Code-Ablauf mit PKCE), zeigt ihre Organisationen in Work, ihre
offenen Aufgaben, die nächsten Fraktionssitzungen und Termine und hakt eine Aufgabe per Befehl ab. Sie nutzt nur die Schnittstelle, die jede Installation
beschreibt (``/api/openapi.json``), und nur die Standardbibliothek von Python (3.12 oder neuer).

Start::

    MANDARI_URL=https://mandari.example.org \\
    MANDARI_CLIENT_ID=… MANDARI_CLIENT_SECRET=… \\
    APP_URL=https://app.example.org \\
    python fraktions_app.py

Die Redirect-URI der Anwendung ist ``APP_URL`` + ``/rueckweg``. Mehr im README.

Was sie zeigt, wie es die Anleitung verlangt (``docs/schnittstelle/eigene-anwendungen.md``):

- PKCE mit S256, ``state`` und ``nonce``; ``iss`` in der Rückleitung (RFC 9207, Pflicht, wenn die Discovery
  ``authorization_response_iss_parameter_supported`` nennt) und im ID-Token wird geprüft. Nach der Anmeldung bekommt
  der Browser eine neue Sitzungskennung; Sitzungen entstehen erst mit dem Start der Anmeldung und verfallen.
- Access- und Refresh-Token nur im Speicher des Servers, nie im Browser; Erneuern nie parallel (eine Sperre je Sitzung).
- Schreiben nur über Befehle, jeder mit eigenem ``Idempotency-Key``; bei 401 einmal erneuern, bei 429 ``Retry-After``
  beachten, bei 403 nicht wiederholen.
- Abmelden widerruft das Refresh-Token (RFC 7009).

Das ID-Token kommt direkt vom Token-Endpunkt über TLS; die App prüft deshalb seine Angaben (``iss``, ``aud``,
``nonce``, ``exp``), nicht die Signatur (OpenID Connect Core 1.0, 3.1.3.7, Punkt 6). Wer das ID-Token weitergibt
oder aus dem Browser erhält, muss die Signatur mit den Schlüsseln unter ``jwks_uri`` prüfen.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Final

#: Operationen der Schnittstelle, die die App nutzt: (Methode, Pfad wie in /api/openapi.json, nötiger Scope).
#: ``test_fraktions_app.py`` prüft sie gegen die Beschreibung im Repository, damit das Beispiel nicht veraltet.
OPERATIONEN: Final = {
    "organisationen": ("get", "/api/mandari/v1/work/", "work:lesen"),
    "aufgaben": ("get", "/api/mandari/v1/work/{organisation}/aufgaben/", "work:lesen"),
    "fraktionssitzungen": ("get", "/api/mandari/v1/work/{organisation}/fraktionssitzungen/", "work:lesen"),
    "termine": ("get", "/api/mandari/v1/work/{organisation}/termine/", "work:lesen"),
    # change_status statt toggle_completion: Ein zweiter Klick öffnet die Aufgabe nicht wieder
    "erledigen": ("post", "/api/mandari/v1/work/{mandant}/befehle/work.task.change_status/v1", "work:schreiben"),
}
#: Scopes ohne Schreiben; mit ``MANDARI_SCOPES`` erweiterbar (etwa um ``work:schreiben``)
STANDARD_SCOPES: Final = "openid profile work:lesen"
#: So viele Sekunden vor dem Ablauf wird ein Access-Token erneuert
ERNEUERN_VOR: Final = 30
SITZUNGS_COOKIE: Final = "fraktions_app"
#: So lange lebt eine Sitzung der App höchstens (Sekunden)
SITZUNG_HOECHSTENS: Final = 12 * 3600


class Fehler(Exception):  # noqa: N818 – Name des Beispiels, deutsch wie die übrige App
    """Ein Aufruf bei mandari ist gescheitert; ``status`` ist der HTTP-Status, ``detail`` die Meldung (RFC 9457)."""

    def __init__(self, status: int, detail: str, retry_after: str = "") -> None:
        super().__init__(f"{status}: {detail}")
        self.status = status
        self.detail = detail
        self.retry_after = retry_after


@dataclass(frozen=True)
class Einstellungen:
    mandari_url: str
    client_id: str
    client_secret: str
    app_url: str
    scopes: str = STANDARD_SCOPES

    @classmethod
    def aus_umgebung(cls) -> Einstellungen:
        return cls(
            mandari_url=os.environ["MANDARI_URL"].rstrip("/"),
            client_id=os.environ["MANDARI_CLIENT_ID"],
            client_secret=os.environ.get("MANDARI_CLIENT_SECRET", ""),
            app_url=os.environ.get("APP_URL", "http://localhost:8765").rstrip("/"),
            scopes=os.environ.get("MANDARI_SCOPES", STANDARD_SCOPES),
        )

    @property
    def redirect_uri(self) -> str:
        return f"{self.app_url}/rueckweg"

    @property
    def darf_schreiben(self) -> bool:
        return "work:schreiben" in self.scopes.split()


@dataclass
class Sitzung:
    """Eine angemeldete (oder sich anmeldende) Person; liegt nur im Speicher des Servers."""

    csrf: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    state: str = ""
    nonce: str = ""
    verifier: str = ""
    access_token: str = ""
    refresh_token: str = ""
    laeuft_ab: float = 0.0
    name: str = ""
    angelegt: float = field(default_factory=time.time)
    sperre: threading.Lock = field(default_factory=threading.Lock)


def pkce() -> tuple[str, str]:
    """``code_verifier`` und ``code_challenge`` nach RFC 7636 (S256)."""
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode()
    return verifier, challenge


def angaben_des_id_tokens(id_token: str, *, issuer: str, client_id: str, nonce: str) -> dict[str, Any]:
    """Angaben des ID-Tokens prüfen (siehe Moduldokumentation, ohne Signatur); Fehler: ``ValueError``."""
    try:
        nutzlast = id_token.split(".")[1]
        angaben = json.loads(base64.urlsafe_b64decode(nutzlast + "=" * (-len(nutzlast) % 4)))
    except (IndexError, ValueError) as exc:
        raise ValueError("ID-Token unlesbar") from exc
    zielgruppe = angaben.get("aud")
    zielgruppen = zielgruppe if isinstance(zielgruppe, list) else [zielgruppe]
    if angaben.get("iss") != issuer:
        raise ValueError("ID-Token von einem anderen Aussteller")
    if client_id not in zielgruppen:
        raise ValueError("ID-Token für eine andere Anwendung")
    if not nonce or not secrets.compare_digest(str(angaben.get("nonce", "")), nonce):
        raise ValueError("ID-Token mit falscher nonce")
    if float(angaben.get("exp", 0)) < time.time():
        raise ValueError("ID-Token abgelaufen")
    return dict(angaben)


class Mandari:
    """Die Endpunkte einer Installation (aus der Discovery) und die Aufrufe der App."""

    def __init__(self, einstellungen: Einstellungen) -> None:
        self.e = einstellungen
        self._discovery: dict[str, Any] | None = None

    # --- HTTP ---------------------------------------------------------------------------------------------------

    def _anfrage(
        self, methode: str, url: str, *, daten: bytes | None = None, kopf: dict[str, str] | None = None
    ) -> tuple[int, dict[str, Any], dict[str, str]]:
        request = urllib.request.Request(url, data=daten, method=methode, headers=kopf or {})
        request.add_header("Accept", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=20) as antwort:  # noqa: S310 – Adresse aus der Einstellung
                inhalt = antwort.read()
                return antwort.status, (json.loads(inhalt) if inhalt else {}), dict(antwort.headers)
        except urllib.error.HTTPError as fehler:
            inhalt = fehler.read()
            try:
                problem = json.loads(inhalt) if inhalt else {}
            except ValueError:
                problem = {}
            return fehler.code, problem, dict(fehler.headers)
        except (urllib.error.URLError, TimeoutError, ValueError):
            raise Fehler(502, "mandari ist gerade nicht erreichbar.") from None

    def discovery(self) -> dict[str, Any]:
        if self._discovery is None:
            status, daten, _ = self._anfrage("GET", f"{self.e.mandari_url}/.well-known/openid-configuration")
            if status != 200:
                raise Fehler(status, "Die Anmeldung über mandari ist auf dieser Installation nicht eingeschaltet.")
            self._discovery = daten
        return self._discovery

    def _client_kopf(self) -> dict[str, str]:
        if not self.e.client_secret:
            return {}
        paar = f"{urllib.parse.quote(self.e.client_id, safe='')}:{urllib.parse.quote(self.e.client_secret, safe='')}"
        return {"Authorization": "Basic " + base64.b64encode(paar.encode()).decode()}

    def _formular(self, url: str, felder: dict[str, str]) -> tuple[int, dict[str, Any], dict[str, str]]:
        if not self.e.client_secret:
            felder = {**felder, "client_id": self.e.client_id}  # öffentliche Anwendung: ohne Secret
        kopf = {"Content-Type": "application/x-www-form-urlencoded", **self._client_kopf()}
        return self._anfrage("POST", url, daten=urllib.parse.urlencode(felder).encode(), kopf=kopf)

    # --- Anmeldung ----------------------------------------------------------------------------------------------

    def anmeldeadresse(self, sitzung: Sitzung) -> str:
        sitzung.state, sitzung.nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        sitzung.verifier, challenge = pkce()
        parameter = {
            "response_type": "code",
            "client_id": self.e.client_id,
            "redirect_uri": self.e.redirect_uri,
            "scope": self.e.scopes,
            "state": sitzung.state,
            "nonce": sitzung.nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        return f"{self.discovery()['authorization_endpoint']}?{urllib.parse.urlencode(parameter)}"

    def rueckweg(self, sitzung: Sitzung, parameter: dict[str, str]) -> None:
        """Rückleitung prüfen, Code einlösen, ID-Token prüfen, Namen holen."""
        erwartet, sitzung.state = sitzung.state, ""  # ein state gilt genau einmal
        if not erwartet or not secrets.compare_digest(parameter.get("state", ""), erwartet):
            raise Fehler(400, "Die Rückleitung passt nicht zu dieser Anmeldung (state).")
        issuer = str(self.discovery()["issuer"])
        iss_pflicht = bool(self.discovery().get("authorization_response_iss_parameter_supported"))
        if ("iss" in parameter or iss_pflicht) and parameter.get("iss") != issuer:
            raise Fehler(400, "Die Rückleitung kommt von einem anderen Aussteller (iss).")
        if "error" in parameter:
            raise Fehler(403, parameter.get("error_description") or parameter["error"])
        status, tokens, _ = self._formular(
            self.discovery()["token_endpoint"],
            {
                "grant_type": "authorization_code",
                "code": parameter.get("code", ""),
                "redirect_uri": self.e.redirect_uri,
                "code_verifier": sitzung.verifier,
            },
        )
        sitzung.verifier = ""
        if status != 200:
            raise Fehler(status, str(tokens.get("error_description") or tokens.get("error") or "Token-Endpunkt"))
        try:
            angaben_des_id_tokens(
                str(tokens.get("id_token", "")), issuer=issuer, client_id=self.e.client_id, nonce=sitzung.nonce
            )
        except ValueError as exc:
            raise Fehler(400, str(exc)) from None
        self._tokens_uebernehmen(sitzung, tokens)
        profil = self.aufruf(sitzung, "GET", self.discovery()["userinfo_endpoint"])
        sitzung.name = str(profil.get("name") or profil.get("sub") or "")

    def _tokens_uebernehmen(self, sitzung: Sitzung, tokens: dict[str, Any]) -> None:
        sitzung.access_token = str(tokens["access_token"])
        # Rotation: Jedes Erneuern liefert ein neues Refresh-Token; das alte gilt nicht mehr
        sitzung.refresh_token = str(tokens.get("refresh_token") or sitzung.refresh_token)
        sitzung.laeuft_ab = time.time() + float(tokens.get("expires_in", 0))

    def erneuern(self, sitzung: Sitzung, *, gescheitert: str = "") -> None:
        """Access-Token mit dem Refresh-Token erneuern; nie parallel (Sperre der Sitzung)."""
        with sitzung.sperre:
            if gescheitert and sitzung.access_token != gescheitert:
                return  # ein anderer Aufruf hat schon erneuert
            if not gescheitert and sitzung.laeuft_ab - ERNEUERN_VOR > time.time():
                return
            if not sitzung.refresh_token:
                raise Fehler(401, "Bitte neu anmelden.")
            status, tokens, _ = self._formular(
                self.discovery()["token_endpoint"],
                {"grant_type": "refresh_token", "refresh_token": sitzung.refresh_token},
            )
            if status != 200:
                sitzung.access_token = sitzung.refresh_token = ""
                raise Fehler(401, "Die Anmeldung ist abgelaufen oder widerrufen. Bitte neu anmelden.")
            self._tokens_uebernehmen(sitzung, tokens)

    def abmelden(self, sitzung: Sitzung) -> None:
        """Refresh-Token widerrufen (RFC 7009); damit verlieren auch die Access-Tokens ihre Gültigkeit."""
        if sitzung.refresh_token:
            ziel = self.discovery().get("revocation_endpoint") or f"{self.e.mandari_url}/oauth/revoke/"
            self._formular(ziel, {"token": sitzung.refresh_token, "token_type_hint": "refresh_token"})
        sitzung.access_token = sitzung.refresh_token = sitzung.name = ""

    # --- Schnittstelle ------------------------------------------------------------------------------------------

    def aufruf(
        self, sitzung: Sitzung, methode: str, url: str, *, inhalt: dict[str, Any] | None = None, schluessel: str = ""
    ) -> dict[str, Any]:
        """Aufruf mit dem Access-Token; bei 401 einmal erneuern und wiederholen (derselbe Idempotency-Key)."""
        self.erneuern(sitzung)
        for versuch in range(2):
            token = sitzung.access_token
            kopf = {"Authorization": f"Bearer {token}"}
            daten = None
            if inhalt is not None:
                kopf["Content-Type"] = "application/json"
                daten = json.dumps(inhalt).encode()
            if schluessel:
                kopf["Idempotency-Key"] = schluessel
            status, antwort, kopfzeilen = self._anfrage(methode, url, daten=daten, kopf=kopf)
            if status == 401 and versuch == 0:
                self.erneuern(sitzung, gescheitert=token)
                continue
            if status >= 400:
                detail = str(antwort.get("detail") or antwort.get("title") or "Fehler")
                raise Fehler(status, detail, retry_after=kopfzeilen.get("Retry-After", ""))
            return antwort
        raise Fehler(401, "Bitte neu anmelden.")

    def _adresse(self, operation: str, **teile: str) -> tuple[str, str]:
        methode, pfad, _scope = OPERATIONEN[operation]
        for name, wert in teile.items():
            pfad = pfad.replace("{" + name + "}", urllib.parse.quote(wert, safe=""))
        return methode.upper(), f"{self.e.mandari_url}{pfad}"

    def organisationen(self, sitzung: Sitzung) -> list[dict[str, Any]]:
        methode, url = self._adresse("organisationen")
        return list(self.aufruf(sitzung, methode, url)["data"])

    def aufgaben(self, sitzung: Sitzung, organisation: str) -> list[dict[str, Any]]:
        methode, url = self._adresse("aufgaben", organisation=organisation)
        return list(self.aufruf(sitzung, methode, f"{url}?meine=true")["data"])

    def fraktionssitzungen(self, sitzung: Sitzung, organisation: str, anzahl: int = 3) -> list[dict[str, Any]]:
        """Die nächsten Fraktionssitzungen (ab heute); die Tagesordnung steht unter ``adresse`` jeder Sitzung."""
        methode, url = self._adresse("fraktionssitzungen", organisation=organisation)
        return list(self.aufruf(sitzung, methode, f"{url}?zeitraum=kommende&limit={anzahl}")["data"])

    def termine(self, sitzung: Sitzung, organisation: str, anzahl: int = 5) -> list[dict[str, Any]]:
        """Die nächsten Termine (ab heute) mit der eigenen Antwort auf die Einladung."""
        methode, url = self._adresse("termine", organisation=organisation)
        return list(self.aufruf(sitzung, methode, f"{url}?limit={anzahl}")["data"])

    def erledigen(self, sitzung: Sitzung, organisation: str, aufgabe: str) -> dict[str, Any]:
        methode, url = self._adresse("erledigen", mandant=organisation)
        # Ein neuer Schlüssel je Absicht; eine Wiederholung nach einem Netzfehler nähme denselben
        inhalt = {"task": aufgabe, "status": "done"}
        return self.aufruf(sitzung, methode, url, inhalt=inhalt, schluessel=str(uuid.uuid4()))


# --- Oberfläche ---------------------------------------------------------------------------------------------------

SEITE: Final = """<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Fraktions-App</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:46rem;margin:2rem auto;padding:0 1rem;color:#1f2937}}
li{{margin:.4rem 0}}button{{font:inherit}}.hinweis{{color:#4b5563;font-size:.9rem}}.fehler{{color:#b91c1c}}</style>
</head><body><h1>Fraktions-App</h1>{inhalt}</body></html>"""


def _e(text: Any) -> str:
    return html.escape(str(text), quote=True)


def _zeit(wert: str, *, ganztaegig: bool = False) -> str:
    """
    Zeitpunkt der Schnittstelle als „14.12.2026 18:00“, ganztägige Termine als „14.12.2026 (ganztägig)“: Ihr Beginn
    ist nur die Tagesgrenze, keine Uhrzeit. Die Schnittstelle liefert Zeitpunkte in der Zeitzone der Installation
    (ISO 8601 mit Versatz, etwa ``+01:00``); die App zeigt sie so, ohne selbst umzurechnen.
    """
    try:
        zeitpunkt = datetime.fromisoformat(wert)
    except (TypeError, ValueError):
        return str(wert)
    return zeitpunkt.strftime("%d.%m.%Y (ganztägig)" if ganztaegig else "%d.%m.%Y %H:%M")


class App:
    """Die Seiten der App; Sitzungen liegen im Speicher (ein Neustart meldet alle ab)."""

    def __init__(self, einstellungen: Einstellungen, mandari: Mandari | None = None) -> None:
        self.e = einstellungen
        self.mandari = mandari or Mandari(einstellungen)
        self.sitzungen: dict[str, Sitzung] = {}
        self._sperre = threading.Lock()

    def sitzung(self, kennung: str, *, anlegen: bool = False) -> tuple[str, Sitzung]:
        """Sitzung zur Kennung; eine neue wird nur mit ``anlegen`` gespeichert (Start der Anmeldung)."""
        with self._sperre:
            jetzt = time.time()
            for alt in [k for k, s in self.sitzungen.items() if jetzt - s.angelegt > SITZUNG_HOECHSTENS]:
                del self.sitzungen[alt]
            if kennung and kennung in self.sitzungen:
                return kennung, self.sitzungen[kennung]
            if not anlegen:
                return "", Sitzung()
            neu = secrets.token_urlsafe(32)
            self.sitzungen[neu] = Sitzung()
            return neu, self.sitzungen[neu]

    def neue_kennung(self, kennung: str) -> str:
        """Nach der Anmeldung: dieselbe Sitzung unter neuer Kennung (gegen untergeschobene Sitzungskennungen)."""
        with self._sperre:
            sitzung = self.sitzungen.pop(kennung)
            neu = secrets.token_urlsafe(32)
            self.sitzungen[neu] = sitzung
            return neu

    def startseite(self, sitzung: Sitzung, meldung: str = "") -> str:
        hinweis = f'<p class="fehler" role="alert">{_e(meldung)}</p>' if meldung else ""
        if not sitzung.access_token:
            return SEITE.format(
                inhalt=f'{hinweis}<p><a href="/anmelden">Mit mandari anmelden</a></p>'
                '<p class="hinweis">Die App sieht nur, was Sie in Work selbst sehen dürfen.</p>'
            )
        teile = [hinweis, f"<p>Angemeldet als {_e(sitzung.name)}.</p>"]
        for organisation in self.mandari.organisationen(sitzung):
            teile.append(f"<h2>{_e(organisation['name'])}</h2>")
            # Jede Abfrage nur mit dem Recht, das auch die Seite in Work verlangt (sonst 403)
            if "tasks.view" in organisation["rechte"]:
                teile.append(self._aufgaben(sitzung, organisation))
            else:
                teile.append('<p class="hinweis">Keine Aufgaben sichtbar.</p>')
            if "faction.view_public" in organisation["rechte"]:
                teile.append(self._sitzungen(sitzung, organisation))
            if "meetings.view" in organisation["rechte"]:
                teile.append(self._termine(sitzung, organisation))
        teile.append(
            '<form method="post" action="/abmelden">'
            f'<input type="hidden" name="csrf" value="{_e(sitzung.csrf)}"><button type="submit">Abmelden</button></form>'
        )
        return SEITE.format(inhalt="".join(teile))

    def _aufgaben(self, sitzung: Sitzung, organisation: dict[str, Any]) -> str:
        teile = ["<h3>Offene Aufgaben</h3>"]
        aufgaben = self.mandari.aufgaben(sitzung, organisation["kurzname"])
        if not aufgaben:
            teile.append('<p class="hinweis">Keine offenen Aufgaben.</p>')
            return "".join(teile)
        teile.append("<ul>")
        for aufgabe in aufgaben:
            frist = f" (fällig {_e(aufgabe['faellig_am'])})" if aufgabe.get("faellig_am") else ""
            knopf = ""
            if self.e.darf_schreiben:
                knopf = (
                    '<form method="post" action="/erledigen" style="display:inline">'
                    f'<input type="hidden" name="csrf" value="{_e(sitzung.csrf)}">'
                    f'<input type="hidden" name="organisation" value="{_e(organisation["kurzname"])}">'
                    f'<input type="hidden" name="aufgabe" value="{_e(aufgabe["id"])}">'
                    f'<button type="submit">Erledigt<span hidden>: {_e(aufgabe["titel"])}</span></button></form>'
                )
            teile.append(f"<li>{_e(aufgabe['titel'])}{frist} {knopf}</li>")
        teile.append("</ul>")
        return "".join(teile)

    def _sitzungen(self, sitzung: Sitzung, organisation: dict[str, Any]) -> str:
        sitzungen = self.mandari.fraktionssitzungen(sitzung, organisation["kurzname"])
        if not sitzungen:
            return '<h3>Nächste Fraktionssitzungen</h3><p class="hinweis">Keine kommenden Sitzungen.</p>'
        zeilen = []
        for eintrag in sitzungen:
            entfaellt = " (entfällt)" if eintrag.get("abgesagt") else ""
            ort = f", {_e(eintrag['ort'])}" if eintrag.get("ort") else ""
            zeilen.append(f"<li>{_e(_zeit(eintrag['beginn']))}: {_e(eintrag['titel'])}{ort}{entfaellt}</li>")
        return f"<h3>Nächste Fraktionssitzungen</h3><ul>{''.join(zeilen)}</ul>"

    def _termine(self, sitzung: Sitzung, organisation: dict[str, Any]) -> str:
        termine = self.mandari.termine(sitzung, organisation["kurzname"])
        if not termine:
            return '<h3>Nächste Termine</h3><p class="hinweis">Keine kommenden Termine.</p>'
        zeilen = []
        for eintrag in termine:
            antwort = f" ({_e(eintrag['meine_antwort'])})" if eintrag.get("meine_antwort") else ""
            wann = _zeit(eintrag["beginn"], ganztaegig=bool(eintrag.get("ganztaegig")))
            zeilen.append(f"<li>{_e(wann)}: {_e(eintrag['titel'])}{antwort}</li>")
        return f"<h3>Nächste Termine</h3><ul>{''.join(zeilen)}</ul>"


class Anfrage(BaseHTTPRequestHandler):
    app: App  # gesetzt von ``server``

    def _sitzung(self, *, anlegen: bool = False) -> tuple[str, Sitzung]:
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        kennung = cookie[SITZUNGS_COOKIE].value if SITZUNGS_COOKIE in cookie else ""
        return self.app.sitzung(kennung, anlegen=anlegen)

    def _antwort(self, kennung: str, status: int, inhalt: str = "", ziel: str = "") -> None:
        self.send_response(status)
        sicher = "; Secure" if self.app.e.app_url.startswith("https://") else ""
        if kennung:
            self.send_header("Set-Cookie", f"{SITZUNGS_COOKIE}={kennung}; HttpOnly; SameSite=Lax; Path=/{sicher}")
        self.send_header("Cache-Control", "no-store")
        if ziel:
            self.send_header("Location", ziel)
        daten = inhalt.encode()
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(daten)))
        self.end_headers()
        self.wfile.write(daten)

    def do_GET(self) -> None:  # noqa: N802 – Name aus http.server
        teile = urllib.parse.urlsplit(self.path)
        kennung, sitzung = self._sitzung(anlegen=teile.path == "/anmelden")
        try:
            if teile.path == "/anmelden":
                return self._antwort(kennung, HTTPStatus.FOUND, ziel=self.app.mandari.anmeldeadresse(sitzung))
            if teile.path == "/rueckweg":
                parameter = dict(urllib.parse.parse_qsl(teile.query))
                self.app.mandari.rueckweg(sitzung, parameter)
                return self._antwort(self.app.neue_kennung(kennung), HTTPStatus.FOUND, ziel="/")
            if teile.path == "/":
                return self._antwort(kennung, HTTPStatus.OK, self.app.startseite(sitzung))
            return self._antwort(kennung, HTTPStatus.NOT_FOUND, SEITE.format(inhalt="<p>Nicht gefunden.</p>"))
        except Fehler as fehler:
            return self._antwort(kennung, HTTPStatus.OK, self._fehlerseite(sitzung, fehler))

    def do_POST(self) -> None:  # noqa: N802 – Name aus http.server
        kennung, sitzung = self._sitzung()
        laenge = min(int(self.headers.get("Content-Length", "0") or 0), 10_000)
        felder = dict(urllib.parse.parse_qsl(self.rfile.read(laenge).decode()))
        if not secrets.compare_digest(felder.get("csrf", ""), sitzung.csrf):
            return self._antwort(kennung, HTTPStatus.FORBIDDEN, SEITE.format(inhalt="<p>Ungültiges Formular.</p>"))
        try:
            if self.path == "/erledigen" and self.app.e.darf_schreiben:
                self.app.mandari.erledigen(sitzung, felder.get("organisation", ""), felder.get("aufgabe", ""))
            elif self.path == "/abmelden":
                self.app.mandari.abmelden(sitzung)
            return self._antwort(kennung, HTTPStatus.SEE_OTHER, ziel="/")
        except Fehler as fehler:
            return self._antwort(kennung, HTTPStatus.OK, self._fehlerseite(sitzung, fehler))

    def _fehlerseite(self, sitzung: Sitzung, fehler: Fehler) -> str:
        meldung = fehler.detail
        if fehler.status == 429 and fehler.retry_after:
            meldung += f" Bitte in {fehler.retry_after} Sekunden erneut versuchen."
        if fehler.status == 401:
            sitzung.access_token = sitzung.refresh_token = ""
        try:
            return self.app.startseite(sitzung, meldung)
        except Fehler:
            return SEITE.format(inhalt=f'<p class="fehler" role="alert">{_e(meldung)}</p><p><a href="/">Zurück</a></p>')

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 – Signatur aus http.server
        # Keine Adressen mit Code oder state im Protokoll
        return


def server(einstellungen: Einstellungen, adresse: tuple[str, int]) -> ThreadingHTTPServer:
    handler = type("AnfrageDerApp", (Anfrage,), {"app": App(einstellungen)})
    return ThreadingHTTPServer(adresse, handler)


def main() -> None:
    einstellungen = Einstellungen.aus_umgebung()
    teile = urllib.parse.urlsplit(einstellungen.app_url)
    port = int(os.environ.get("PORT", str(teile.port or 8765)))
    httpd = server(einstellungen, (os.environ.get("HOST", "127.0.0.1"), port))
    print(f"Fraktions-App unter {einstellungen.app_url} (Redirect-URI {einstellungen.redirect_uri})")
    httpd.serve_forever()


if __name__ == "__main__":
    main()
