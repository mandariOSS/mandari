# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Bereiche, Operationen und Felder einer Website aus ihrer Beschreibung (OpenAPI 3.1, Issue #1961).

Die Website-API v2 zeichnet jede Operation mit ``x-required-scope`` (Bereich und Stufe) und ``x-mcp-tool`` (Name des
Werkzeugs im MCP-Server) aus. Daraus entsteht hier, ohne dass mandari die Bereiche kennt:

- **Bereiche** (``posts``, ``events`` …) mit Titel (erster Tag der Operationen) und ihren Operationen: ``list``,
  ``get``, ``create``, ``update``, ``upload`` und Aktionen an einem Eintrag (``publish``, ``unpublish`` …). Ein
  ``GET`` ohne Kennung und ohne Liste (Einstellungen) heißt ``read``.
- **Felder** der Rümpfe mit Art (Text, HTML, Datum, Auswahl, Verweis auf einen anderen Bereich …), Beschriftung,
  Hilfetext und Grenzen; daraus baut ``formulare`` die Formulare.
- **Werkzeuge**: MCP-Name → Operation, damit der KI-Assistent jedes Werkzeug einer Stufe zuordnen kann.

Fehlen die Erweiterungen, leitet die Auswertung Bereich und Stufe aus Pfad und Methode ab (erster Pfadteil; ``GET``
lesen, sonst entwerfen, Aktionen ``publish``/``unpublish`` veröffentlichen). Verweise auf andere Bereiche erkennt sie
an Beschreibungen wie „``id`` aus ``POST /media``“ oder „Slugs aus ``GET /categories``“.

Die Beschreibung ist öffentlich; sie wird je Website eine Stunde zwischengespeichert (``laden``).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Final

from django.core.cache import cache
from django.utils import dateformat, timezone
from django.utils.dateparse import parse_date, parse_datetime
from django.utils.html import strip_tags

from .models import ENTWERFEN, LESEN, VEROEFFENTLICHEN, als_dict, stufe_rang

#: Zwischenspeicher der Beschreibung je Website (Sekunden)
CACHE_SEKUNDEN: Final = 3600
CACHE_SCHLUESSEL: Final = "work:website:beschreibung:{website}:{verbindung}"
#: Tiefe beim Auflösen von ``$ref``
MAX_TIEFE: Final = 8
#: Pfade, die keine Bereiche sind
OHNE: Final = frozenset({"/me", "/openapi.json", "/docs"})

#: Aktionen ohne eigenen Eintrag in ``x-required-scope``: Stufe nach Aktion
STUFE_NACH_AKTION: Final = {
    "list": LESEN,
    "get": LESEN,
    "read": LESEN,
    "create": ENTWERFEN,
    "update": ENTWERFEN,
    "upload": ENTWERFEN,
    "publish": VEROEFFENTLICHEN,
    "unpublish": VEROEFFENTLICHEN,
}

#: Beschriftungen gängiger Felder; sonst der Anfang der Beschreibung
BESCHRIFTUNG: Final[dict[str, str]] = {
    "title": "Titel",
    "name": "Name",
    "teaser": "Einleitung",
    "content": "Text",
    "description": "Beschreibung",
    "categories": "Kategorien",
    "image_id": "Titelbild",
    "photo_id": "Porträt",
    "profile_photo_id": "Porträt im Profil",
    "pdf_id": "PDF",
    "slug": "Adresse (Slug)",
    "kind": "Art",
    "start": "Beginn",
    "end": "Ende",
    "all_day": "Ganztägig",
    "location_name": "Ort",
    "location_address": "Anschrift",
    "online_url": "Übertragung",
    "agenda_url": "Tagesordnung",
    "accessibility": "Barrierefreiheit",
    "representatives": "Für die Fraktion",
    "rrule": "Wiederholung",
    "exdates": "Ausfallende Tage",
    "registration": "Anmeldung",
    "capacity": "Plätze",
    "registration_deadline": "Anmeldeschluss",
    "email": "E-Mail-Adresse",
    "phone": "Telefon",
    "file": "Datei",
    "alt": "Alternativtext",
    "credit": "Bildnachweis",
    "at": "Zeitpunkt",
    "function": "Funktion",
    "profession": "Beruf",
    "quote": "Zitat",
    "focus": "Schwerpunkte",
    "sort_order": "Sortierung",
    "persons": "Personen",
    "topics": "Themen",
    "district": "Bezirksvertretung",
    "languages": "Sprachen",
}

#: Felder, die eine Liste als Titel eines Eintrags zeigt (erstes vorhandenes)
TITELFELDER: Final = ("title", "name", "filename", "display_name", "slug")
#: Verweis auf einen anderen Bereich in einer Beschreibung: „``GET /categories``“, „aus ``POST /media``“
_VERWEIS: Final = re.compile(r"(?:GET|POST)\s+/([a-z][a-z0-9_]*)")
_DATUM: Final = re.compile(r"^\^?\\d\{4\}-\\d\{2\}-\\d\{2\}\$?$")
_CODE: Final = re.compile(r"``([^`]*)``")
# Technisches in Feldbeschreibungen, das in Formularen niemandem hilft: Pfade der Schnittstelle, Formate, Kopfzeilen
_TECHNIK: Final = re.compile(
    r"``|\b(?:GET|POST|PUT|PATCH|DELETE)\s+/|ISO 8601|RFC \d+|JJJJ-MM|If-Match|ETag|\bHTML\b|\bSlugs?\b|\bIDs?\b"
    r"|\bid\b|reiner Text|Apphook"
)
_KLAMMER: Final = re.compile(r"\s*\([^()]*\)")
_SATZ: Final = re.compile(r"(?<=[.!?])\s+")
_SOFORT: Final = re.compile(r"wirkt sofort", re.IGNORECASE)


@dataclass(frozen=True)
class Feld:
    """Ein Feld eines Rumpfs mit allem, was ein Formular braucht."""

    name: str
    art: str
    label: str
    hilfe: str
    pflicht: bool
    nullbar: bool = False
    max_laenge: int | None = None
    min_laenge: int | None = None
    muster: str = ""
    minimum: float | None = None
    maximum: float | None = None
    auswahl: tuple[str, ...] = ()
    #: Bereich, aus dem die Werte kommen (Kategorien, Medien …)
    verweis: str = ""
    #: Laut Beschreibung wirkt die Änderung sofort, auch bei Einträgen mit Versionen (etwa das Titelbild)
    sofort: bool = False
    schema: Mapping[str, Any] = field(default_factory=dict, compare=False, repr=False)


@dataclass(frozen=True)
class Operation:
    """Eine Operation der Schnittstelle."""

    methode: str
    pfad: str
    bereich: str
    aktion: str
    stufe: str
    werkzeug: str = ""
    titel: str = ""
    beschreibung: str = ""
    #: Felder des Rumpfs (JSON oder multipart)
    felder: tuple[Feld, ...] = ()
    multipart: bool = False
    #: Parameter der Abfrage (``language``, ``status`` …)
    abfrage: tuple[str, ...] = ()

    @property
    def am_eintrag(self) -> bool:
        return "{" in self.pfad

    def adresse(self, kennung: object = None) -> str:
        """Pfad mit eingesetzter Kennung (``{id}``)."""
        if kennung is None:
            return self.pfad
        return re.sub(r"\{[^}]+\}", str(kennung), self.pfad)


@dataclass(frozen=True)
class Bereich:
    """Ein Bereich der Website (Beiträge, Termine …) mit seinen Operationen."""

    kennung: str
    titel: str
    operationen: Mapping[str, Operation]

    def op(self, aktion: str) -> Operation | None:
        return self.operationen.get(aktion)

    @property
    def aktionen(self) -> list[Operation]:
        """Aktionen an einem Eintrag außer Lesen und Ändern (veröffentlichen, zurückziehen …), in fester Folge."""
        folge = {"publish": 0, "unpublish": 1}
        eigene = [
            op
            for op in self.operationen.values()
            if op.aktion not in ("list", "get", "update", "create", "upload", "read")
        ]
        return sorted(eigene, key=lambda op: (folge.get(op.aktion, 9), op.aktion))

    @property
    def schreibbar(self) -> bool:
        return any(a in self.operationen for a in ("create", "update", "upload"))

    @property
    def sprachen(self) -> bool:
        """Operationen mit Parameter ``language`` (Sprachfassungen)."""
        return any("language" in op.abfrage for op in self.operationen.values())

    @property
    def status_filter(self) -> bool:
        liste = self.op("list")
        return liste is not None and "status" in liste.abfrage


@dataclass(frozen=True)
class Beschreibung:
    """Ausgewertete Beschreibung: Bereiche in der Reihenfolge der Pfade und Werkzeuge nach Namen."""

    titel: str
    bereiche: Mapping[str, Bereich]
    werkzeuge: Mapping[str, Operation]


# -- Auswertung ----------------------------------------------------------------------------------------------------


def _aufloesen(dokument: Mapping[str, Any], schema: Any, tiefe: int = 0) -> dict[str, Any]:
    """``$ref`` (nur innerhalb des Dokuments) auflösen; Geschwister des Verweises ergänzen ihn."""
    if not isinstance(schema, Mapping) or tiefe > MAX_TIEFE:
        return {}
    ergebnis = dict(schema)
    verweis = ergebnis.pop("$ref", None)
    if isinstance(verweis, str) and verweis.startswith("#/"):
        ziel: Any = dokument
        for teil in verweis[2:].split("/"):
            ziel = ziel.get(teil.replace("~1", "/").replace("~0", "~")) if isinstance(ziel, Mapping) else None
        basis = _aufloesen(dokument, ziel, tiefe + 1)
        basis.update(ergebnis)
        ergebnis = basis
    return ergebnis


def _klartext(text: object) -> str:
    """Beschreibung ohne Code-Markierungen (````x````)."""
    return _CODE.sub(r"\1", str(text or "")).strip()


def _hilfe(beschreibung: str, label: str) -> str:
    """Hilfetext unter dem Feld: die Beschreibung ohne technische Sätze und Klammern, leer, wenn sie nur das Label wiederholt."""
    ohne_klammern = _KLAMMER.sub(lambda k: "" if _TECHNIK.search(k.group(0)) else k.group(0), beschreibung)
    saetze = [s for s in _SATZ.split(ohne_klammern.strip()) if s and not _TECHNIK.search(s)]
    text = _klartext(" ".join(saetze))
    kurz = text.rstrip(".").strip().casefold()
    if (
        not kurz
        or kurz == label.casefold()
        or (kurz.startswith(label.casefold()) and len(kurz) <= 40 and "." not in kurz)
    ):
        return ""
    return text


def _label(name: str, beschreibung: str) -> str:
    if name in BESCHRIFTUNG:
        return BESCHRIFTUNG[name]
    text = _klartext(beschreibung)
    for trenner in (". ", "; ", ": ", " – ", " (", ", z. B."):
        text = text.split(trenner, 1)[0]
    text = text.rstrip(".").strip()
    if text and len(text) <= 60:
        return text[0].upper() + text[1:]
    return name.replace("_", " ").capitalize()


def _typ(schema: Mapping[str, Any]) -> tuple[str, bool]:
    """Grundtyp und ob ``null`` erlaubt ist."""
    typ = schema.get("type")
    if isinstance(typ, list):
        nullbar = "null" in typ
        rest = [t for t in typ if t != "null"]
        return (str(rest[0]) if rest else "string"), nullbar
    if typ is None and "enum" in schema:
        return "string", None in schema["enum"]
    return str(typ or "string"), False


def _art(name: str, schema: Mapping[str, Any], typ: str, verweis: str) -> str:
    if typ == "boolean":
        return "wahr"
    if typ in ("integer", "number"):
        return "verweis" if verweis and name.endswith("_id") else ("ganzzahl" if typ == "integer" else "zahl")
    if typ == "array":
        einzeln = als_dict(schema.get("items"))
        if einzeln.get("enum"):
            return "mehrfach"
        if verweis:
            return "verweise"
        return "liste"
    if typ != "string":
        return ""
    if schema.get("contentMediaType") == "text/html":
        return "html"
    if schema.get("format") == "binary" or schema.get("contentMediaType") == "application/octet-stream":
        return "datei"
    if schema.get("enum"):
        return "auswahl"
    if schema.get("format") == "date-time":
        return "datumzeit"
    if schema.get("format") == "date" or _DATUM.match(str(schema.get("pattern") or "")):
        return "datum"
    if schema.get("format") == "uri":
        return "adresse"
    if schema.get("format") == "email":
        return "email"
    laenge = schema.get("maxLength")
    if isinstance(laenge, int) and laenge > 300:
        return "langtext"
    return "text"


def felder_aus(dokument: Mapping[str, Any], schema: Any) -> tuple[Feld, ...]:
    """Felder eines Objekt-Schemas; Felder ohne darstellbare Art (Objekte) fehlen."""
    objekt = _aufloesen(dokument, schema)
    pflicht = set(objekt.get("required") or [])
    ergebnis: list[Feld] = []
    for name, roh in (objekt.get("properties") or {}).items():
        if not isinstance(name, str):
            continue
        eigen = _aufloesen(dokument, roh)
        if isinstance(eigen.get("items"), Mapping):
            eigen["items"] = _aufloesen(dokument, eigen["items"])
        typ, nullbar = _typ(eigen)
        beschreibung = str(eigen.get("description") or "")
        treffer = _VERWEIS.search(beschreibung)
        verweis = treffer.group(1) if treffer else ""
        if not verweis and name.endswith("_id") and any(t in name for t in ("image", "photo", "pdf", "bild")):
            # Bild- und PDF-Kennungen ohne Hinweis in der Beschreibung (z. B. ``profile_photo_id``) zeigen auf Medien
            verweis = "media"
        art = _art(name, eigen, typ, verweis)
        if not art:
            continue
        einzeln = als_dict(eigen.get("items"))
        auswahl = eigen.get("enum") or einzeln.get("enum") or ()
        label = str(eigen.get("title") or _label(name, beschreibung))
        ergebnis.append(
            Feld(
                name=name,
                art=art,
                label=label,
                hilfe=_hilfe(beschreibung, label),
                pflicht=name in pflicht,
                nullbar=nullbar,
                max_laenge=eigen.get("maxLength") if isinstance(eigen.get("maxLength"), int) else None,
                min_laenge=eigen.get("minLength") if isinstance(eigen.get("minLength"), int) else None,
                muster=str(eigen.get("pattern") or ""),
                minimum=eigen.get("minimum") if isinstance(eigen.get("minimum"), int | float) else None,
                maximum=eigen.get("maximum") if isinstance(eigen.get("maximum"), int | float) else None,
                auswahl=tuple(str(w) for w in auswahl if w is not None),
                verweis=verweis if art in ("verweis", "verweise") else "",
                sofort=bool(_SOFORT.search(beschreibung)),
                schema=eigen,
            )
        )
    return tuple(ergebnis)


def _rumpf(dokument: Mapping[str, Any], operation: Mapping[str, Any]) -> tuple[Any, bool]:
    rumpf = _aufloesen(dokument, operation.get("requestBody"))
    inhalt = als_dict(rumpf.get("content"))
    if "application/json" in inhalt:
        return inhalt["application/json"].get("schema"), False
    if "multipart/form-data" in inhalt:
        return inhalt["multipart/form-data"].get("schema"), True
    return None, False


def _aktion(methode: str, pfad: str, multipart: bool, antwort_ist_liste: bool) -> str:
    teile = [t for t in pfad.strip("/").split("/") if t]
    mit_kennung = any(t.startswith("{") for t in teile)
    if methode == "get":
        if mit_kennung:
            return "get" if teile[-1].startswith("{") else teile[-1]
        return "list" if antwort_ist_liste else "read"
    if methode == "post" and not mit_kennung:
        return "upload" if multipart else "create"
    if methode in ("patch", "put") and mit_kennung and teile[-1].startswith("{"):
        return "update"
    if methode == "post" and mit_kennung and not teile[-1].startswith("{"):
        return teile[-1]
    return ""


def _ist_liste(dokument: Mapping[str, Any], operation: Mapping[str, Any]) -> bool:
    antworten = operation.get("responses") or {}
    ok = _aufloesen(dokument, antworten.get("200") or antworten.get("201"))
    inhalt = (ok.get("content") or {}).get("application/json") or {}
    schema = _aufloesen(dokument, inhalt.get("schema"))
    return "items" in (schema.get("properties") or {}) or schema.get("type") == "array"


def auswerten(dokument: Mapping[str, Any]) -> Beschreibung:
    """Beschreibung der Schnittstelle (OpenAPI) auswerten."""
    bereiche: dict[str, dict[str, Operation]] = {}
    titel: dict[str, str] = {}
    werkzeuge: dict[str, Operation] = {}
    for pfad, eintrag in (dokument.get("paths") or {}).items():
        if not isinstance(pfad, str) or not isinstance(eintrag, Mapping) or pfad in OHNE:
            continue
        for methode, operation in eintrag.items():
            if methode not in ("get", "post", "patch", "put") or not isinstance(operation, Mapping):
                continue
            schema, multipart = _rumpf(dokument, operation)
            aktion = _aktion(methode, pfad, multipart, _ist_liste(dokument, operation) if methode == "get" else False)
            if not aktion:
                continue
            umfang = als_dict(operation.get("x-required-scope"))
            bereich = str(umfang.get("area") or pfad.strip("/").split("/")[0])
            if not bereich:
                continue
            stufe = str(umfang.get("level") or STUFE_NACH_AKTION.get(aktion, VEROEFFENTLICHEN))
            abfrage = tuple(
                str(p.get("name"))
                for p in (_aufloesen(dokument, p) for p in operation.get("parameters") or [])
                if p.get("in") == "query" and p.get("name")
            )
            op = Operation(
                methode=methode.upper(),
                pfad=pfad,
                bereich=bereich,
                aktion=aktion,
                stufe=stufe,
                werkzeug=str(operation.get("x-mcp-tool") or ""),
                titel=str(operation.get("summary") or ""),
                beschreibung=_klartext(operation.get("description")),
                felder=felder_aus(dokument, schema) if schema is not None else (),
                multipart=multipart,
                abfrage=abfrage,
            )
            # Angeboten wird nur, was die Seiten ausführen: Ändern mit PATCH, Aktionen mit POST. Lesende Unterseiten
            # eines Eintrags (GET …/{id}/preview) und PUT bleiben nur für die Einstufung der Werkzeuge
            if not (aktion == "update" and methode != "patch") and not (
                methode == "get" and op.am_eintrag and aktion != "get"
            ):
                bereiche.setdefault(bereich, {}).setdefault(aktion, op)
            tags = operation.get("tags") or []
            if tags and isinstance(tags[0], str):
                titel.setdefault(bereich, tags[0])
            if op.werkzeug:
                werkzeuge[op.werkzeug] = op
    info = als_dict(dokument.get("info"))
    return Beschreibung(
        titel=str(info.get("title") or ""),
        bereiche={k: Bereich(kennung=k, titel=titel.get(k, k), operationen=v) for k, v in bereiche.items()},
        werkzeuge=werkzeuge,
    )


def laden(website: Any, client: Any = None, *, neu: bool = False) -> Beschreibung:
    """
    Beschreibung der Website, eine Stunde zwischengespeichert (``neu`` lädt sie frisch, etwa nach dem Verbinden).
    ``client`` ist ein ``WebsiteClient``; ohne ihn entsteht einer für die Website. Fehler als ``WebsiteError``.
    """
    from .verbindung import WebsiteClient

    schluessel = _cache_schluessel(website)
    dokument = None if neu else cache.get(schluessel)
    if not isinstance(dokument, dict):
        dokument = (client or WebsiteClient.fuer(website)).beschreibung()
        cache.set(schluessel, dokument, CACHE_SEKUNDEN)
    return auswerten(dokument)


def verbindung_von(website: Any) -> str:
    """Kennzeichen der Verbindung: ändert sich mit jedem Verbinden (neuer Schlüssel) und mit der Adresse."""
    zeit = website.connected_at.isoformat() if website.connected_at else ""
    return hashlib.sha256(f"{website.pk}|{website.api_url}|{website.mcp_url}|{zeit}".encode()).hexdigest()[:16]


def _cache_schluessel(website: Any) -> str:
    """
    Je Verbindung ein eigener Eintrag: Ein Abruf, der noch über die alte Verbindung läuft, füllt nach dem Wechsel nur
    deren Eintrag, und den liest niemand mehr.
    """
    return CACHE_SCHLUESSEL.format(website=website.pk, verbindung=verbindung_von(website))


def vergessen(website: Any) -> None:
    """Zwischengespeicherte Beschreibung verwerfen (Schlüssel ersetzt, Verbindung getrennt)."""
    cache.delete(_cache_schluessel(website))


def titel_von(eintrag: Mapping[str, Any]) -> str:
    """Anzeigename eines Eintrags aus einer Liste (Titel, Name, Dateiname …)."""
    for name in TITELFELDER:
        wert = eintrag.get(name)
        if isinstance(wert, str) and wert.strip():
            return wert.strip()
    kennung = eintrag.get("id")
    return f"Eintrag {kennung}" if kennung is not None else "Eintrag"


def sichtbare_bereiche(beschreibung: Beschreibung, stufen: Mapping[str, str]) -> list[Bereich]:
    """Bereiche mit Liste oder Einzelansicht, die der Schlüssel mindestens lesen darf, in der Folge der Beschreibung."""
    return [
        b
        for b in beschreibung.bereiche.values()
        if (b.op("list") or b.op("read")) and (not stufen or stufe_rang(stufen.get(b.kennung, "")) > 0)
    ]


def kurztext(wert: Any, laenge: int = 200) -> str:
    """Wert eines Felds als kurzer Text zum Lesen: Zeitpunkte in Ortszeit, HTML ohne Auszeichnung, Listen mit Komma."""
    if isinstance(wert, bool):
        return "ja" if wert else "nein"
    if isinstance(wert, list):
        text = ", ".join(str(w) for w in wert)
    elif isinstance(wert, Mapping):
        text = json.dumps(wert, ensure_ascii=False, default=str)
    else:
        text = zeitpunkt(wert) if isinstance(wert, str) else ""
        text = text or str(wert if wert is not None else "")
    text = " ".join(strip_tags(text).split())
    return text if len(text) <= laenge else text[: laenge - 1] + "…"


#: Längster Wert, den ein KI-Vorschlag zum Prüfen zeigt (der Vorschlag liegt bis zum Bestätigen im Cache)
MAX_VOLLTEXT: Final = 50_000


def volltext(wert: Any) -> str:
    """
    Wert vollständig und ungekürzt zum Prüfen: Text unverändert (HTML als Quelltext mit Linkzielen), sonst als JSON.
    Ungekürzt, weil eine Änderung sonst hinter dem gezeigten Teil verborgen bleiben könnte.
    """
    return wert if isinstance(wert, str) else json.dumps(wert, ensure_ascii=False, indent=1, default=str)


def zu_lang(wert: Any) -> bool:
    """Ist der Wert zu lang für einen KI-Vorschlag (mehr als ``MAX_VOLLTEXT`` Zeichen)?"""
    return len(volltext(wert)) > MAX_VOLLTEXT


def setzt_online(angaben: Mapping[str, Any]) -> bool:
    """Setzen die Angaben eines Aufrufs den Eintrag online (``status`` außer ``draft``, ``published: true``)?"""
    return str(angaben.get("status") or "draft") != "draft" or angaben.get("published") is True


def werte_fuer_formular(felder: Iterable[Feld], eintrag: Mapping[str, Any]) -> dict[str, Any]:
    """
    Anfangswerte eines Änderungsformulars aus einem gelesenen Eintrag. Verweise wie ``image_id`` stehen im Eintrag als
    Objekt (``image``) mit ``id``.
    """
    werte: dict[str, Any] = {}
    for feld in felder:
        if feld.name in eintrag:
            werte[feld.name] = eintrag[feld.name]
        elif feld.name.endswith("_id") and isinstance(eintrag.get(feld.name[:-3]), Mapping):
            werte[feld.name] = eintrag[feld.name[:-3]].get("id")
    return werte


def zeitpunkt(wert: Any) -> str:
    """Datum oder Zeitpunkt der Website (ISO 8601) als Text, Zeitpunkte in Ortszeit („17.12.2026, 18:00“)."""
    if not isinstance(wert, str) or not wert:
        return ""
    try:
        gelesen: datetime | date | None = parse_datetime(wert)
    except ValueError:
        gelesen = None
    if isinstance(gelesen, datetime):
        return dateformat.format(timezone.localtime(gelesen) if timezone.is_aware(gelesen) else gelesen, "d.m.Y, H:i")
    rest = wert[10:]
    if rest and not (rest[0] in "T " and rest[1:2].isdigit()):
        # Nach dem Datum folgt Text, kein Zeitanteil („2026-12-17: Ratssitzung“): kein Zeitpunkt
        return ""
    try:
        gelesen = parse_date(wert[:10])
    except ValueError:
        gelesen = None
    return dateformat.format(gelesen, "d.m.Y") if gelesen else ""
