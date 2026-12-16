# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Nachgebaute Website mit Website-API v2 für Tests ohne Netz (Issue #1961).

``FakeWebsite`` beantwortet Anfragen über ``httpx.MockTransport``: REST unter ``https://fraktion.example/-/api/v2``
(``GET /me``, ``/openapi.json``, Beiträge mit Versionen, Termine ohne Versionen, Medien mit Hochladen, Kategorien,
Einstellungen) und den MCP-Server unter ``/-/mcp/`` (``initialize``, ``tools/list``, ``tools/call``). Regeln wie bei
der echten Schnittstelle: Bearer-Schlüssel, ``Idempotency-Key`` bei ``POST`` (Wiederholung liefert dieselbe Antwort),
``If-Match`` bei Änderungen und Aktionen (fehlt: 428, veraltet: 412), Fehler als ``application/problem+json``,
Inhalte mit Partei-Aufruf: 422 ``fraktionsbezug``.

Die Beschreibung (``beschreibung()``) folgt dem Aufbau der Website-API v2 (``x-required-scope``, ``x-mcp-tool``,
Tags, ``$ref`` auf Schemas und Parameter), ist aber auf das beschränkt, was die Tests brauchen.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Callable
from typing import Any, Final

import httpx

DOMAIN: Final = "fraktion.example"
API: Final = f"https://{DOMAIN}/-/api/v2"
MCP: Final = f"https://{DOMAIN}/-/mcp/"
SCHLUESSEL: Final = "vapi_TestSchluessel0123456789abcdef"
ALLE_STUFEN: Final = {
    "posts": "publish",
    "events": "publish",
    "media": "draft",
    "categories": "read",
    "settings": "read",
}
LABELS: Final = {
    "posts": "Beiträge",
    "events": "Termine",
    "media": "Medien",
    "categories": "Kategorien",
    "settings": "Einstellungen",
}


# -- Beschreibung (OpenAPI 3.1) ----------------------------------------------------------------------------------


def _parameter(name: str) -> dict[str, str]:
    return {"$ref": f"#/components/parameters/{name}"}


def _antwort(schema: str) -> dict[str, Any]:
    return {
        "200": {
            "description": "OK",
            "content": {"application/json": {"schema": {"$ref": f"#/components/schemas/{schema}"}}},
        }
    }


def _rumpf(schema: str, *, multipart: bool = False, pflicht: bool = True) -> dict[str, Any]:
    art = "multipart/form-data" if multipart else "application/json"
    return {"required": pflicht, "content": {art: {"schema": {"$ref": f"#/components/schemas/{schema}"}}}}


def _op(
    bereich: str,
    stufe: str,
    werkzeug: str,
    titel: str,
    *,
    parameter: tuple[str, ...] = (),
    rumpf: dict[str, Any] | None = None,
    antwort: str = "Eintrag",
) -> dict[str, Any]:
    operation: dict[str, Any] = {
        "tags": [LABELS[bereich]],
        "summary": titel,
        "x-required-scope": {"area": bereich, "level": stufe},
        "x-mcp-tool": werkzeug,
        "parameters": [_parameter(p) for p in parameter],
        "responses": _antwort(antwort),
    }
    if rumpf is not None:
        operation["requestBody"] = rumpf
    return operation


def _versionierter_bereich(bereich: str, erstellen: str, aendern: str, *, versionen: bool) -> dict[str, Any]:
    einzahl = bereich
    aendern_werkzeug = f"{einzahl}_update_draft" if versionen else f"{einzahl}_update"
    return {
        f"/{bereich}": {
            "get": _op(
                bereich,
                "read",
                f"{einzahl}_list",
                "Liste",
                parameter=("language", "status", "limit", "offset"),
                antwort="Liste",
            ),
            "post": _op(
                bereich,
                "draft",
                f"{einzahl}_create_draft",
                "Entwurf anlegen",
                parameter=("language", "idempotency"),
                rumpf=_rumpf(erstellen),
            ),
        },
        f"/{bereich}/{{id}}": {
            "get": _op(bereich, "read", f"{einzahl}_get", "Lesen", parameter=("id", "language")),
            "patch": _op(
                bereich,
                "draft",
                aendern_werkzeug,
                "Ändern",
                parameter=("id", "language", "if_match"),
                rumpf=_rumpf(aendern),
            ),
        },
        f"/{bereich}/{{id}}/publish": {
            "post": _op(
                bereich,
                "publish",
                f"{einzahl}_publish",
                "Veröffentlichen",
                parameter=("id", "language", "if_match", "idempotency"),
                rumpf=_rumpf("PublishRequest", pflicht=False),
            )
        },
        f"/{bereich}/{{id}}/unpublish": {
            "post": _op(
                bereich,
                "publish",
                f"{einzahl}_unpublish",
                "Zurückziehen",
                parameter=("id", "language", "if_match", "idempotency"),
            )
        },
    }


def beschreibung() -> dict[str, Any]:
    """Beschreibung der Schnittstelle wie ``GET /openapi.json``."""
    pfade: dict[str, Any] = {
        "/me": {"get": {"summary": "Schlüssel", "x-mcp-tool": "me", "responses": _antwort("Eintrag")}},
        **_versionierter_bereich("posts", "PostCreate", "PostUpdate", versionen=True),
        **_versionierter_bereich("events", "EventCreate", "EventUpdate", versionen=False),
        "/media": {
            "get": _op("media", "read", "media_list", "Medien", parameter=("limit", "offset"), antwort="Liste"),
            "post": _op(
                "media",
                "draft",
                "media_upload",
                "Hochladen",
                parameter=("idempotency",),
                rumpf=_rumpf("MediaUpload", multipart=True),
            ),
        },
        "/categories": {"get": _op("categories", "read", "categories_list", "Kategorien", antwort="Liste")},
        "/settings": {"get": _op("settings", "read", "settings_get", "Einstellungen", antwort="Einstellungen")},
    }
    langtext = {"type": "string", "maxLength": 500, "description": "Einleitung als reiner Text"}
    html = {"type": "string", "contentMediaType": "text/html", "description": "Text als HTML"}
    bild = {"type": ["integer", "null"], "description": "``id`` aus ``POST /media`` (Bild). Wirkt sofort."}
    kategorien = {"type": "array", "items": {"type": "string"}, "description": "Slugs aus ``GET /categories``"}
    zeit = {"type": "string", "format": "date-time"}
    post = {
        "title": {"type": "string", "maxLength": 200, "minLength": 1, "description": "Titel des Beitrags"},
        "teaser": langtext,
        "content": html,
        "categories": kategorien,
        "image_id": bild,
    }
    termin = {
        "title": {"type": "string", "maxLength": 200, "description": "Titel"},
        "kind": {"type": "string", "enum": ["ratssitzung", "sprechstunde", "veranstaltung"], "description": "Art"},
        "start": {**zeit, "description": "Beginn"},
        "end": {"type": ["string", "null"], "format": "date-time", "description": "Ende"},
        "all_day": {"type": "boolean", "description": "Ganztägig"},
        "location_name": {"type": "string", "maxLength": 200, "description": "Ort"},
        "description": html,
    }
    return {
        "openapi": "3.1.0",
        "info": {"title": "Website-API", "version": "2"},
        "paths": pfade,
        "components": {
            "parameters": {
                "language": {"name": "language", "in": "query", "schema": {"type": "string"}},
                "status": {
                    "name": "status",
                    "in": "query",
                    "schema": {"type": "string", "enum": ["draft", "published"]},
                },
                "limit": {"name": "limit", "in": "query", "schema": {"type": "integer"}},
                "offset": {"name": "offset", "in": "query", "schema": {"type": "integer"}},
                "id": {"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}},
                "if_match": {"name": "If-Match", "in": "header", "required": True, "schema": {"type": "string"}},
                "idempotency": {
                    "name": "Idempotency-Key",
                    "in": "header",
                    "required": True,
                    "schema": {"type": "string"},
                },
            },
            "schemas": {
                "Eintrag": {"type": "object"},
                "Einstellungen": {"type": "object", "properties": {"claim": {"type": "string"}}},
                "Liste": {"type": "object", "properties": {"items": {"type": "array"}, "count": {"type": "integer"}}},
                "PostCreate": {
                    "type": "object",
                    "required": ["title"],
                    "properties": post,
                    "additionalProperties": False,
                },
                "PostUpdate": {"type": "object", "properties": post, "additionalProperties": False},
                "EventCreate": {"type": "object", "required": ["title", "start"], "properties": termin},
                "EventUpdate": {"type": "object", "properties": termin},
                "PublishRequest": {
                    "type": "object",
                    "properties": {"at": {**zeit, "description": "Zeitpunkt der Veröffentlichung; fehlt er: sofort"}},
                },
                "MediaUpload": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {
                        "file": {"type": "string", "format": "binary", "description": "Bild oder PDF"},
                        "alt": {"type": "string", "maxLength": 300, "description": "Alternativtext (Bilder)"},
                        "credit": {"type": "string", "maxLength": 200, "description": "Bildnachweis"},
                    },
                },
            },
        },
    }


# -- Website -------------------------------------------------------------------------------------------------------


def _problem(
    status: int, titel: str, *, art: str = "fehler", felder: list[dict[str, str]] | None = None
) -> httpx.Response:
    daten: dict[str, Any] = {"type": f"https://{DOMAIN}/-/api/v2/problems#{art}", "title": titel, "status": status}
    if felder:
        daten["errors"] = felder
    else:
        daten["detail"] = titel
    return httpx.Response(status, json=daten, headers={"Content-Type": "application/problem+json"})


class FakeWebsite:
    """Website mit Beiträgen, Terminen, Medien, Kategorien und Einstellungen; merkt sich jede Anfrage."""

    def __init__(
        self, *, stufen: dict[str, str] | None = None, schluessel: str = SCHLUESSEL, domain: str = DOMAIN
    ) -> None:
        self.stufen = dict(ALLE_STUFEN if stufen is None else stufen)
        self.schluessel = schluessel
        self.domain = domain
        self.anfragen: list[httpx.Request] = []
        self.ausfall = False
        #: Methoden der Schnittstelle (``PATCH``, ``POST`` …), die mit 503 scheitern; MCP bleibt erreichbar
        self.ausfall_bei: set[str] = set()
        self.ohne_mcp = False
        self._wiederholung: dict[str, httpx.Response] = {}
        self._naechste = 1000
        self.eintraege: dict[str, dict[int, dict[str, Any]]] = {
            "posts": {
                1: self._neu(
                    "posts",
                    1,
                    title="Haushalt 2027: Unsere Anträge",
                    teaser="Was wir beantragen.",
                    content="<p>Text</p>",
                    categories=["haushalt"],
                    status="published",
                ),
                2: self._neu(
                    "posts",
                    2,
                    title="Radwege am Ring",
                    teaser="",
                    content="<p>Entwurf</p>",
                    categories=[],
                    status="draft",
                ),
            },
            "events": {
                10: self._neu(
                    "events",
                    10,
                    title="Ratssitzung",
                    kind="ratssitzung",
                    start="2026-12-17T17:00:00+01:00",
                    end=None,
                    all_day=False,
                    location_name="Rathaus",
                    description="",
                    status="published",
                ),
            },
            "media": {
                100: {
                    "id": 100,
                    "kind": "image",
                    "title": "Gruppenfoto",
                    "filename": "gruppe.jpg",
                    "alt": "Fraktion",
                    "credit": "",
                    "url": f"https://{DOMAIN}/media/gruppe.jpg",
                },
                101: {
                    "id": 101,
                    "kind": "pdf",
                    "title": "Antrag",
                    "filename": "antrag.pdf",
                    "alt": "",
                    "credit": "",
                    "url": f"https://{DOMAIN}/media/antrag.pdf",
                },
            },
        }
        self.kategorien = [
            {"id": 1, "slug": "haushalt", "name": "Haushalt"},
            {"id": 2, "slug": "verkehr", "name": "Verkehr"},
        ]

    # -- Einträge -------------------------------------------------------------------------------------------------

    def _neu(self, bereich: str, kennung: int, *, status: str = "draft", **felder: Any) -> dict[str, Any]:
        eintrag = {
            "id": kennung,
            "status": status,
            "scheduled": None,
            "language": "de",
            "languages": ["de"],
            "has_unpublished_changes": False,
            "created_at": "2026-12-01T10:00:00+01:00",
            "updated_at": "2026-12-01T10:00:00+01:00",
            "image": None,
            **felder,
        }
        return self._stempeln(bereich, eintrag)

    def _stempeln(self, bereich: str, eintrag: dict[str, Any]) -> dict[str, Any]:
        inhalt = {k: v for k, v in eintrag.items() if k not in ("etag", "links")}
        eintrag["etag"] = (
            '"' + hashlib.sha256(json.dumps(inhalt, sort_keys=True, default=str).encode()).hexdigest()[:16] + '"'
        )
        kennung = eintrag["id"]
        eintrag["links"] = {
            "public": f"https://{self.domain}/{bereich}/{kennung}/" if eintrag["status"] == "published" else None,
            "preview": f"https://{self.domain}/vorschau/{bereich}/{kennung}/",
            "edit": f"https://{self.domain}/verwaltung/{bereich}/{kennung}/",
        }
        return eintrag

    def eintrag(self, bereich: str, kennung: int) -> dict[str, Any]:
        return self.eintraege[bereich][kennung]

    # -- Transport ------------------------------------------------------------------------------------------------

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.behandeln)

    def fabrik(self) -> Callable[..., httpx.BaseTransport]:
        """Ersatz für ``verbindung.transport`` (nimmt ``gesamtfrist`` an)."""
        return lambda **_angaben: self.transport()

    def behandeln(self, anfrage: httpx.Request) -> httpx.Response:
        self.anfragen.append(anfrage)
        if anfrage.url.host != self.domain:
            raise httpx.ConnectError("unbekannter Host", request=anfrage)
        if self.ausfall:
            return _problem(503, "Wartung", art="unavailable")
        if anfrage.headers.get("Authorization") != f"Bearer {self.schluessel}":
            return _problem(401, "Schlüssel unbekannt", art="unauthorized")
        pfad = anfrage.url.path
        if pfad.startswith("/-/mcp"):
            return self._mcp(anfrage)
        if anfrage.method in self.ausfall_bei:
            return _problem(503, "Wartung", art="unavailable")
        if not pfad.startswith("/-/api/v2/"):
            return _problem(404, "Nicht gefunden", art="not_found")
        rest = pfad[len("/-/api/v2") :]
        daten = (
            json.loads(anfrage.content)
            if anfrage.content and "json" in anfrage.headers.get("Content-Type", "")
            else None
        )
        return self.rest(anfrage.method, rest, dict(anfrage.url.params), daten, anfrage.headers, anfrage)

    def rest(
        self,
        methode: str,
        pfad: str,
        abfrage: dict[str, str],
        daten: Any,
        kopf: Any,
        anfrage: httpx.Request | None = None,
    ) -> httpx.Response:
        if methode == "POST":
            schluessel = kopf.get("Idempotency-Key", "")
            if not schluessel:
                return _problem(400, "Idempotency-Key fehlt", art="idempotency")
            vorher = self._wiederholung.get(schluessel)
            if vorher is not None:
                return vorher
            antwort = self._rest(methode, pfad, abfrage, daten, kopf, anfrage)
            if antwort.status_code < 500:
                self._wiederholung[schluessel] = antwort
            return antwort
        return self._rest(methode, pfad, abfrage, daten, kopf, anfrage)

    def _stufe(self, bereich: str, noetig: str) -> bool:
        rang = {"read": 1, "draft": 2, "publish": 3}
        return rang.get(self.stufen.get(bereich, ""), 0) >= rang[noetig]

    def _rest(
        self, methode: str, pfad: str, abfrage: dict[str, str], daten: Any, kopf: Any, anfrage: httpx.Request | None
    ) -> httpx.Response:
        if pfad == "/me" and methode == "GET":
            return httpx.Response(200, json=self.me())
        if pfad == "/openapi.json" and methode == "GET":
            return httpx.Response(200, json=beschreibung())
        if pfad == "/categories" and methode == "GET":
            return self._liste(self.kategorien, abfrage)
        if pfad == "/settings" and methode == "GET":
            return httpx.Response(200, json={"claim": "Fraktion im Rat", "contact_email": f"info@{self.domain}"})
        if pfad == "/media" and methode == "GET":
            return self._liste(list(self.eintraege["media"].values()), abfrage)
        if pfad == "/media" and methode == "POST":
            if not self._stufe("media", "draft"):
                return _problem(403, "Keine Berechtigung", art="forbidden")
            return self._hochladen(anfrage)
        treffer = re.fullmatch(r"/(posts|events)(?:/(\d+)(?:/(publish|unpublish))?)?", pfad)
        if treffer is None:
            return _problem(404, "Nicht gefunden", art="not_found")
        bereich, kennung, aktion = treffer.group(1), treffer.group(2), treffer.group(3)
        if kennung is None:
            if methode == "GET":
                eintraege = list(self.eintraege[bereich].values())
                if abfrage.get("status"):
                    eintraege = [e for e in eintraege if e["status"] == abfrage["status"]]
                return self._liste(eintraege, abfrage)
            if methode == "POST":
                if not self._stufe(bereich, "draft"):
                    return _problem(403, "Keine Berechtigung", art="forbidden")
                return self._anlegen(bereich, daten or {})
            return _problem(405, "Methode", art="method")
        eintrag = self.eintraege[bereich].get(int(kennung))
        if eintrag is None:
            return _problem(404, "Nicht gefunden", art="not_found")
        if methode == "GET" and aktion is None:
            return httpx.Response(200, json=eintrag, headers={"ETag": eintrag["etag"]})
        noetig = "publish" if aktion else "draft"
        if not self._stufe(bereich, noetig):
            return _problem(403, "Keine Berechtigung", art="forbidden")
        if_match = kopf.get("If-Match", "")
        if not if_match:
            return _problem(428, "If-Match fehlt", art="precondition_required")
        if if_match != eintrag["etag"]:
            return _problem(412, "Veraltet", art="precondition_failed")
        if methode == "PATCH" and aktion is None:
            return self._aendern(bereich, eintrag, daten or {})
        if methode == "POST" and aktion == "publish":
            zeitpunkt = (daten or {}).get("at")
            if zeitpunkt:
                eintrag["scheduled"] = {"publish_at": zeitpunkt, "language": "de"}
            else:
                eintrag.update(status="published", has_unpublished_changes=False, scheduled=None)
            self._stempeln(bereich, eintrag)
            return httpx.Response(200, json=eintrag, headers={"ETag": eintrag["etag"]})
        if methode == "POST" and aktion == "unpublish":
            eintrag.update(status="draft", scheduled=None)
            self._stempeln(bereich, eintrag)
            return httpx.Response(200, json=eintrag, headers={"ETag": eintrag["etag"]})
        return _problem(405, "Methode", art="method")

    def _liste(self, eintraege: list[Any], abfrage: dict[str, str]) -> httpx.Response:
        limit = int(abfrage.get("limit") or 25)
        offset = int(abfrage.get("offset") or 0)
        return httpx.Response(
            200,
            json={
                "items": eintraege[offset : offset + limit],
                "count": len(eintraege),
                "limit": limit,
                "offset": offset,
            },
        )

    @staticmethod
    def _pruefen(daten: dict[str, Any]) -> httpx.Response | None:
        text = " ".join(str(v) for v in daten.values())
        if "Mitglied werden" in text:
            return _problem(
                422,
                "Inhalt passt nicht zur Fraktion",
                art="fraktionsbezug",
                felder=[
                    {"field": "content", "detail": "Aufrufe zum Beitritt sind nicht erlaubt.", "code": "fraktionsbezug"}
                ],
            )
        if "title" in daten and not str(daten["title"]).strip():
            return _problem(
                422,
                "Ungültig",
                art="validation",
                felder=[{"field": "title", "detail": "Titel fehlt.", "code": "required"}],
            )
        return None

    def _anlegen(self, bereich: str, daten: dict[str, Any]) -> httpx.Response:
        fehler = self._pruefen(daten) or (
            _problem(
                422,
                "Ungültig",
                art="validation",
                felder=[{"field": "title", "detail": "Titel fehlt.", "code": "required"}],
            )
            if not daten.get("title")
            else None
        )
        if fehler is not None:
            return fehler
        self._naechste += 1
        felder = {k: v for k, v in daten.items() if k != "image_id"}
        eintrag = self._neu(bereich, self._naechste, **felder)
        if daten.get("image_id"):
            eintrag["image"] = copy.deepcopy(self.eintraege["media"].get(int(daten["image_id"])))
            self._stempeln(bereich, eintrag)
        self.eintraege[bereich][self._naechste] = eintrag
        return httpx.Response(201, json=eintrag, headers={"ETag": eintrag["etag"]})

    def _aendern(self, bereich: str, eintrag: dict[str, Any], daten: dict[str, Any]) -> httpx.Response:
        fehler = self._pruefen(daten)
        if fehler is not None:
            return fehler
        for name, wert in daten.items():
            if name == "image_id":
                eintrag["image"] = copy.deepcopy(self.eintraege["media"].get(int(wert))) if wert else None
            else:
                eintrag[name] = wert
        if bereich == "posts" and eintrag["status"] == "published" and set(daten) - {"image_id"}:
            eintrag["has_unpublished_changes"] = True
        eintrag["updated_at"] = "2026-12-16T12:00:00+01:00"
        self._stempeln(bereich, eintrag)
        return httpx.Response(200, json=eintrag, headers={"ETag": eintrag["etag"]})

    def _hochladen(self, anfrage: httpx.Request | None) -> httpx.Response:
        inhalt = anfrage.read() if anfrage is not None else b""
        if b'name="file"' not in inhalt:
            return _problem(
                422,
                "Datei fehlt",
                art="validation",
                felder=[{"field": "file", "detail": "Datei fehlt.", "code": "required"}],
            )
        self._naechste += 1
        name = re.search(rb'filename="([^"]+)"', inhalt)
        eintrag = {
            "id": self._naechste,
            "kind": "pdf" if name and name.group(1).endswith(b".pdf") else "image",
            "title": "",
            "filename": name.group(1).decode() if name else "datei",
            "alt": "",
            "credit": "",
            "url": f"https://{self.domain}/media/{self._naechste}",
        }
        self.eintraege["media"][self._naechste] = eintrag
        return httpx.Response(201, json=eintrag)

    def me(self) -> dict[str, Any]:
        return {
            "key": {
                "name": "mandari",
                "prefix": "vapi_Test",
                "expires_at": "2027-12-31T00:00:00+01:00",
                "rate_limit_per_minute": 120,
            },
            "site": {"name": "Fraktion Beispiel", "domain": self.domain},
            "author": "Fraktion",
            "languages": ["de", "en"],
            "default_language": "de",
            "scopes": [{"area": a, "label": LABELS.get(a, a), "level": s} for a, s in self.stufen.items()],
            "links": {"mcp": f"https://{self.domain}/-/mcp/"},
        }

    # -- MCP --------------------------------------------------------------------------------------------------------

    WERKZEUGE: Final = {
        "posts_list": ("GET", "/posts", "read"),
        "posts_get": ("GET", "/posts/{id}", "read"),
        "posts_create_draft": ("POST", "/posts", "draft"),
        "posts_update_draft": ("PATCH", "/posts/{id}", "draft"),
        "posts_publish": ("POST", "/posts/{id}/publish", "publish"),
        "posts_unpublish": ("POST", "/posts/{id}/unpublish", "publish"),
        "events_list": ("GET", "/events", "read"),
        "events_get": ("GET", "/events/{id}", "read"),
        "events_create_draft": ("POST", "/events", "draft"),
        "events_update": ("PATCH", "/events/{id}", "draft"),
        "events_publish": ("POST", "/events/{id}/publish", "publish"),
        "events_unpublish": ("POST", "/events/{id}/unpublish", "publish"),
        "media_upload": ("POST", "/media", "draft"),
        "categories_list": ("GET", "/categories", "read"),
    }

    def _mcp(self, anfrage: httpx.Request) -> httpx.Response:
        if self.ohne_mcp:
            return _problem(404, "Nicht gefunden", art="not_found")
        nachricht = json.loads(anfrage.content)
        methode = nachricht.get("method")
        kennung = nachricht.get("id")
        if kennung is None:
            return httpx.Response(202)
        if methode == "initialize":
            ergebnis: dict[str, Any] = {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake"},
            }
        elif methode == "tools/list":
            ergebnis = {
                "tools": [
                    {
                        "name": name,
                        "description": f"{methode_} {pfad}",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "integer"},
                                "title": {"type": "string"},
                                "idempotency_key": {"type": "string"},
                            },
                        },
                    }
                    for name, (methode_, pfad, stufe) in self.WERKZEUGE.items()
                    if self._stufe(pfad.split("/")[1], stufe)
                ]
            }
        elif methode == "tools/call":
            ergebnis = self._aufruf(nachricht.get("params") or {})
        else:
            return httpx.Response(
                200, json={"jsonrpc": "2.0", "id": kennung, "error": {"code": -32601, "message": "unbekannt"}}
            )
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": kennung, "result": ergebnis})

    def _aufruf(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name", "")
        argumente = dict(params.get("arguments") or {})
        if name not in self.WERKZEUGE:
            return {"content": [{"type": "text", "text": "Unbekanntes Werkzeug"}], "isError": True}
        methode, pfad, _stufe = self.WERKZEUGE[name]
        kopf = {}
        if "idempotency_key" in argumente:
            kopf["Idempotency-Key"] = str(argumente.pop("idempotency_key"))
        if "if_match" in argumente:
            kopf["If-Match"] = str(argumente.pop("if_match"))
        if "{id}" in pfad:
            pfad = pfad.replace("{id}", str(argumente.pop("id", "")))
        abfrage = {k: str(argumente.pop(k)) for k in ("language", "status", "limit", "offset") if k in argumente}
        antwort = self.rest(methode, pfad, abfrage, argumente or None, kopf)
        daten = antwort.json() if antwort.content else None
        fehler = antwort.status_code >= 400
        return {
            "content": [{"type": "text", "text": json.dumps(daten, ensure_ascii=False)}],
            "structuredContent": daten if isinstance(daten, dict) else {"items": daten},
            "isError": fehler,
        }
