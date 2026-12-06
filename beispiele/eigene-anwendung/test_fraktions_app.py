# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Prüfungen des Beispiels (läuft in der CI im Job „Schnittstelle“, nur Standardbibliothek)::

    python -m unittest discover -s beispiele/eigene-anwendung -t beispiele/eigene-anwendung

1. **Gegen die Beschreibung:** Jede Operation, die die App nutzt (``OPERATIONEN``), steht mit Methode und Pfad in
   ``docs/schnittstelle/openapi.json`` und nimmt den Scope an, den die App dafür anfordert; der Befehl nimmt die
   Felder an, die die App schickt. Ändert sich die Schnittstelle, fällt das Beispiel hier auf.
2. **Ablauf gegen eine nachgebildete Installation:** Anmeldung mit PKCE, ``state``, ``nonce`` und ``iss``, Erneuern
   bei 401, Befehl mit ``Idempotency-Key``, Abmelden mit Widerruf.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

import fraktions_app as app

REPO = Path(__file__).resolve().parents[2]
BESCHREIBUNG = REPO / "docs" / "schnittstelle" / "openapi.json"
VERTRAEGE = REPO / "mandari" / "hub" / "contracts" / "schemas"


class GegenDieBeschreibung(unittest.TestCase):
    beschreibung: ClassVar[dict[str, Any]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.beschreibung = json.loads(BESCHREIBUNG.read_text(encoding="utf-8"))

    def test_jede_operation_steht_in_der_beschreibung(self) -> None:
        for name, (methode, pfad, scope) in app.OPERATIONEN.items():
            with self.subTest(name):
                operation = self.beschreibung["paths"].get(pfad, {}).get(methode)
                self.assertIsNotNone(operation, f"{methode.upper()} {pfad} fehlt in der Beschreibung")
                scopes = {
                    wert
                    for anforderung in operation.get("security", [])
                    for werte in anforderung.values()
                    for wert in werte
                }
                self.assertIn(scope, scopes, f"{pfad} nimmt {scope} nicht an")

    def test_scopes_der_app_decken_ihre_operationen(self) -> None:
        mit_schreiben = set(app.STANDARD_SCOPES.split()) | {"work:schreiben"}
        for name, (_methode, _pfad, scope) in app.OPERATIONEN.items():
            with self.subTest(name):
                self.assertIn(scope, mit_schreiben)
        self.assertNotIn("work:schreiben", app.STANDARD_SCOPES.split(), "Schreiben nur auf Wunsch")

    def test_felder_des_befehls(self) -> None:
        vertrag = json.loads((VERTRAEGE / "work.task.change_status" / "v1.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(vertrag["required"]), ["status", "task"])
        self.assertIn("done", vertrag["properties"]["status"]["enum"])

    def test_felder_der_antworten(self) -> None:
        schemas = self.beschreibung["components"]["schemas"]
        self.assertTrue({"kurzname", "name", "rechte"} <= set(schemas["WorkOrganisation"]["properties"]))
        self.assertTrue({"id", "titel", "faellig_am"} <= set(schemas["WorkAufgabe"]["properties"]))
        self.assertTrue({"titel", "beginn", "ort", "abgesagt"} <= set(schemas["WorkFraktionssitzung"]["properties"]))
        self.assertTrue({"titel", "beginn", "ganztaegig", "meine_antwort"} <= set(schemas["WorkTermin"]["properties"]))

    def test_parameter_der_abfragen(self) -> None:
        pfade = self.beschreibung["paths"]
        for pfad, namen in (
            ("/api/mandari/v1/work/{organisation}/aufgaben/", {"meine"}),
            ("/api/mandari/v1/work/{organisation}/fraktionssitzungen/", {"zeitraum", "limit"}),
            ("/api/mandari/v1/work/{organisation}/termine/", {"limit"}),
        ):
            with self.subTest(pfad):
                vorhanden = {parameter["name"] for parameter in pfade[pfad]["get"]["parameters"]}
                self.assertTrue(namen <= vorhanden, vorhanden)


# --- nachgebildete Installation -------------------------------------------------------------------------------

AUSSTELLER = "http://127.0.0.1:{port}"


def _jwt(angaben: dict[str, Any]) -> str:
    def teil(daten: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(daten).encode()).rstrip(b"=").decode()

    return f"{teil({'alg': 'RS256'})}.{teil(angaben)}.signatur"


class Installation(BaseHTTPRequestHandler):
    """Nur, was die App braucht; prüft PKCE und Client-Anmeldung wie der Anbieter."""

    zustand: ClassVar[dict[str, Any]] = {}

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _json(self, status: int, daten: dict[str, Any], **kopf: str) -> None:
        inhalt = json.dumps(daten).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for name, wert in kopf.items():
            self.send_header(name.replace("_", "-"), wert)
        self.send_header("Content-Length", str(len(inhalt)))
        self.end_headers()
        self.wfile.write(inhalt)

    def _token(self) -> str:
        kopf = self.headers.get("Authorization", "")
        return kopf[7:] if kopf.startswith("Bearer ") else ""

    def do_GET(self) -> None:  # noqa: N802
        z = self.zustand
        pfad = urllib.parse.urlsplit(self.path).path
        if pfad == "/.well-known/openid-configuration":
            basis = z["aussteller"]
            return self._json(
                200,
                {
                    "issuer": basis,
                    "authorization_endpoint": f"{basis}/oauth/authorize/",
                    "token_endpoint": f"{basis}/oauth/token/",
                    "userinfo_endpoint": f"{basis}/oauth/userinfo/",
                },
            )
        if self._token() != z["access_token"]:
            return self._json(401, {"detail": "Token ungültig"}, WWW_Authenticate='Bearer error="invalid_token"')
        z["abrufe"].append(pfad)
        if pfad == "/oauth/userinfo/":
            return self._json(200, {"sub": "42", "name": "Paula Probe"})
        if pfad == "/api/mandari/v1/work/":
            rechte = ["tasks.view", "faction.view_public", "meetings.view"]
            return self._json(200, {"data": [{"kurzname": "fraktion", "name": "Fraktion Probe", "rechte": rechte}]})
        if pfad == "/api/mandari/v1/work/fraktion/aufgaben/":
            return self._json(200, {"data": [{"id": "a1", "titel": "Antrag <lesen>", "faellig_am": None}]})
        if pfad == "/api/mandari/v1/work/fraktion/fraktionssitzungen/":
            sitzung = {"titel": "Sitzung <Dezember>", "beginn": "2026-12-14T18:00:00+01:00", "ort": "Rathaus"}
            return self._json(200, {"data": [{**sitzung, "abgesagt": False}], "meta": {"total": 1}})
        if pfad == "/api/mandari/v1/work/fraktion/termine/":
            termin = {"titel": "Vorgespräch", "beginn": "2026-12-14T17:00:00+01:00", "meine_antwort": "zugesagt"}
            return self._json(200, {"data": [termin], "meta": {"total": 1}})
        return self._json(404, {"detail": "Nicht gefunden"})

    def do_POST(self) -> None:  # noqa: N802
        z = self.zustand
        pfad = urllib.parse.urlsplit(self.path).path
        inhalt = self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode()
        if pfad == "/oauth/token/":
            felder = dict(urllib.parse.parse_qsl(inhalt))
            if self.headers.get("Authorization") != z["basic"]:
                return self._json(401, {"error": "invalid_client"})
            if felder["grant_type"] == "authorization_code":
                erwartet = base64.urlsafe_b64encode(hashlib.sha256(felder["code_verifier"].encode()).digest())
                if felder["code"] != "code-1" or erwartet.rstrip(b"=").decode() != z["challenge"]:
                    return self._json(400, {"error": "invalid_grant"})
                id_token = _jwt(
                    {"iss": z["aussteller"], "aud": "app-1", "nonce": z["nonce"], "exp": time.time() + 60, "sub": "42"}
                )
                return self._json(
                    200,
                    {
                        "access_token": z["access_token"],
                        "refresh_token": "rt-1",
                        "expires_in": 900,
                        "id_token": id_token,
                    },
                )
            if felder["grant_type"] == "refresh_token" and felder["refresh_token"] == z["refresh_token"]:
                z["access_token"], z["refresh_token"] = "at-2", "rt-2"
                z["erneuert"] += 1
                return self._json(200, {"access_token": "at-2", "refresh_token": "rt-2", "expires_in": 900})
            return self._json(400, {"error": "invalid_grant"})
        if pfad == "/oauth/revoke/":
            z["widerrufen"].append(dict(urllib.parse.parse_qsl(inhalt))["token"])
            return self._json(200, {})
        if self._token() != z["access_token"]:
            return self._json(401, {"detail": "Token ungültig"})
        z["befehle"].append((pfad, self.headers.get("Idempotency-Key"), json.loads(inhalt)))
        return self._json(201, {"status": "done", "reference": "a1"})


class Ablauf(unittest.TestCase):
    def setUp(self) -> None:
        self.installation = ThreadingHTTPServer(("127.0.0.1", 0), Installation)
        threading.Thread(target=self.installation.serve_forever, daemon=True).start()
        aussteller = AUSSTELLER.format(port=self.installation.server_address[1])
        Installation.zustand = {
            "aussteller": aussteller,
            "access_token": "at-1",
            "refresh_token": "rt-1",
            "basic": "Basic " + base64.b64encode(b"app-1:geheim").decode(),
            "abrufe": [],
            "befehle": [],
            "widerrufen": [],
            "erneuert": 0,
        }
        self.einstellungen = app.Einstellungen(
            mandari_url=aussteller,
            client_id="app-1",
            client_secret="geheim",
            app_url="https://app.example.org",
            scopes=f"{app.STANDARD_SCOPES} work:schreiben",
        )
        self.mandari = app.Mandari(self.einstellungen)

    def tearDown(self) -> None:
        self.installation.shutdown()
        self.installation.server_close()

    def _anmelden(self) -> app.Sitzung:
        sitzung = app.Sitzung()
        adresse = urllib.parse.urlsplit(self.mandari.anmeldeadresse(sitzung))
        parameter = dict(urllib.parse.parse_qsl(adresse.query))
        self.assertEqual(parameter["code_challenge_method"], "S256")
        self.assertEqual(parameter["redirect_uri"], "https://app.example.org/rueckweg")
        Installation.zustand.update(challenge=parameter["code_challenge"], nonce=parameter["nonce"])
        rueckweg = {"code": "code-1", "state": parameter["state"], "iss": Installation.zustand["aussteller"]}
        self.mandari.rueckweg(sitzung, rueckweg)
        return sitzung

    def test_anmelden_lesen_erledigen_abmelden(self) -> None:
        sitzung = self._anmelden()
        self.assertEqual(sitzung.name, "Paula Probe")
        seite = app.App(self.einstellungen, self.mandari).startseite(sitzung)
        self.assertIn("Fraktion Probe", seite)
        self.assertIn("Antrag &lt;lesen&gt;", seite)
        self.assertIn("14.12.2026 18:00: Sitzung &lt;Dezember&gt;, Rathaus", seite)
        self.assertIn("14.12.2026 17:00: Vorgespräch (zugesagt)", seite)
        self.assertIn('action="/erledigen"', seite)

        self.mandari.erledigen(sitzung, "fraktion", "a1")
        pfad, schluessel, inhalt = Installation.zustand["befehle"][0]
        self.assertEqual(pfad, "/api/mandari/v1/work/fraktion/befehle/work.task.change_status/v1")
        self.assertEqual(inhalt, {"task": "a1", "status": "done"})
        self.assertEqual(len(str(schluessel)), 36)

        self.mandari.abmelden(sitzung)
        self.assertEqual(Installation.zustand["widerrufen"], ["rt-1"])
        self.assertEqual(sitzung.access_token, "")

    def test_erneuern_bei_401(self) -> None:
        sitzung = self._anmelden()
        Installation.zustand["access_token"] = "at-neu-woanders"  # das bisherige Token gilt nicht mehr
        Installation.zustand["refresh_token"] = "rt-1"
        self.assertEqual(self.mandari.organisationen(sitzung)[0]["kurzname"], "fraktion")
        self.assertEqual((Installation.zustand["erneuert"], sitzung.refresh_token), (1, "rt-2"))

    def test_falscher_state_oder_aussteller(self) -> None:
        sitzung = app.Sitzung()
        self.mandari.anmeldeadresse(sitzung)
        with self.assertRaises(app.Fehler):
            self.mandari.rueckweg(sitzung, {"code": "code-1", "state": "anderer"})
        sitzung = app.Sitzung()
        parameter = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.mandari.anmeldeadresse(sitzung)).query))
        with self.assertRaises(app.Fehler):
            self.mandari.rueckweg(sitzung, {"code": "code-1", "state": parameter["state"], "iss": "https://fremd"})

    def test_ohne_schreiben_kein_knopf(self) -> None:
        sitzung = self._anmelden()
        lesend = app.Einstellungen(**{**self.einstellungen.__dict__, "scopes": app.STANDARD_SCOPES})
        self.assertNotIn('action="/erledigen"', app.App(lesend, self.mandari).startseite(sitzung))


class Oberflaeche(Ablauf):
    """Die Seiten der App: Sitzung erst mit dem Start, neue Kennung nach der Anmeldung, Formulare nur mit CSRF-Token."""

    def setUp(self) -> None:
        super().setUp()
        self.app_server = app.server(self.einstellungen, ("127.0.0.1", 0))
        threading.Thread(target=self.app_server.serve_forever, daemon=True).start()
        self.basis = f"http://127.0.0.1:{self.app_server.server_address[1]}"

    def tearDown(self) -> None:
        self.app_server.shutdown()
        self.app_server.server_close()
        super().tearDown()

    def _abruf(self, pfad: str, *, cookie: str = "", daten: bytes | None = None) -> tuple[int, dict[str, str], str]:
        verbindung = http.client.HTTPConnection("127.0.0.1", self.app_server.server_address[1], timeout=10)
        kopf = {"Cookie": f"{app.SITZUNGS_COOKIE}={cookie}"} if cookie else {}
        if daten is not None:
            kopf["Content-Type"] = "application/x-www-form-urlencoded"
        verbindung.request("POST" if daten is not None else "GET", pfad, body=daten, headers=kopf)
        antwort = verbindung.getresponse()
        inhalt = antwort.read().decode()
        verbindung.close()
        return antwort.status, dict(antwort.getheaders()), inhalt

    @staticmethod
    def _kennung(kopf: dict[str, str]) -> str:
        wert = kopf.get("Set-Cookie", "")
        return wert.split(";", 1)[0].split("=", 1)[1] if wert else ""

    def test_sitzung_csrf_und_neue_kennung(self) -> None:
        status, kopf, seite = self._abruf("/")
        self.assertEqual((status, self._kennung(kopf)), (200, ""))
        self.assertIn("Mit mandari anmelden", seite)
        self.assertEqual(self.app_server.RequestHandlerClass.app.sitzungen, {})  # type: ignore[attr-defined]

        status, kopf, _ = self._abruf("/anmelden")
        vorher = self._kennung(kopf)
        parameter = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(kopf["Location"]).query))
        Installation.zustand.update(challenge=parameter["code_challenge"], nonce=parameter["nonce"])
        ziel = f"/rueckweg?code=code-1&state={parameter['state']}"
        status, kopf, _ = self._abruf(ziel, cookie=vorher)
        nachher = self._kennung(kopf)
        self.assertEqual(status, 302)
        self.assertTrue(nachher and nachher != vorher)
        self.assertIn("Mit mandari anmelden", self._abruf("/", cookie=vorher)[2])
        self.assertIn("Paula Probe", self._abruf("/", cookie=nachher)[2])

        status, _, _ = self._abruf("/erledigen", cookie=nachher, daten=b"organisation=fraktion&aufgabe=a1")
        self.assertEqual(status, 403)
        self.assertEqual(Installation.zustand["befehle"], [])


class IdToken(unittest.TestCase):
    def _angaben(self, **abweichend: Any) -> str:
        return _jwt({"iss": "https://m", "aud": "app-1", "nonce": "n", "exp": time.time() + 60, **abweichend})

    def test_gueltig(self) -> None:
        angaben = app.angaben_des_id_tokens(self._angaben(), issuer="https://m", client_id="app-1", nonce="n")
        self.assertEqual(angaben["aud"], "app-1")

    def test_abgelehnt(self) -> None:
        for abweichend in ({"iss": "https://x"}, {"aud": "andere"}, {"nonce": "x"}, {"exp": time.time() - 1}):
            with self.subTest(abweichend), self.assertRaises(ValueError):
                app.angaben_des_id_tokens(self._angaben(**abweichend), issuer="https://m", client_id="app-1", nonce="n")

    def test_pkce(self) -> None:
        verifier, challenge = app.pkce()
        erwartet = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        self.assertEqual(challenge, erwartet)
        self.assertGreaterEqual(len(verifier), 43)


class Zeiten(unittest.TestCase):
    def test_ortszeit_wie_geliefert(self) -> None:
        self.assertEqual(app._zeit("2026-12-14T18:00:00+01:00"), "14.12.2026 18:00")

    def test_ganztaegig_ohne_uhrzeit(self) -> None:
        self.assertEqual(app._zeit("2026-12-14T00:00:00+01:00", ganztaegig=True), "14.12.2026 (ganztägig)")

    def test_unlesbar_bleibt_wie_geliefert(self) -> None:
        self.assertEqual(app._zeit("morgen"), "morgen")


if __name__ == "__main__":
    unittest.main()
