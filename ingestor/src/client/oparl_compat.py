# SPDX-License-Identifier: AGPL-3.0-or-later
"""
OParl-1.0-Kompatibilität (Issue #122).

more! rubin liefert auf gremien.info standardmäßig OParl 1.0 mit einigen
Eigenheiten, die wir hier zentral kapseln, damit Client und Orchestrator
nur kleine, gut testbare Hooks brauchen:

- Namespace ``https://schema.oparl.org/1.0/`` (Typ-URLs und ``oparlVersion``)
- Fehlerobjekte mit HTTP 200 (``{"type": ".../1.0/Error", "message":
  "Requested class doesn't exist."}``) statt HTTP 404 bei 1.1-Pfaden
- ``modified_since`` wird stillschweigend ignoriert (die Listen-Links
  verlieren den Parameter, ``totalElements`` bleibt unverändert)
- ``created``/``modified`` sind synthetisch: alle Objekte tragen den
  Abrufdatum-Mitternachtsstempel; Organisationen haben gar keine Stempel.
  Eine Änderungserkennung über Zeitstempel ist damit unmöglich, wir
  vergleichen stattdessen den Inhalt (Content-Hash wie bei Scraper-Quellen).

Dazu kommen Eigenheiten der OParl-Schnittstelle von ALLRIS unter ``/oparl/``
(beobachtet in Bonn, Oktober 2026):

- Organisationen tragen in ``type`` ein Kürzel der Gremienart (``"gr"``,
  ``"at"``) und die Typ-URL in ``Type`` (:func:`oparl_type_url`)
- Beratungen nennen den Tagesordnungspunkt ``agendaitem`` statt
  ``agendaItem`` (:func:`consultation_agenda_item`)
- ``modified_since`` filtert, fehlt aber in ``links.next``; die Quelle
  bekommt dafür ``sync_config["carry_modified_since"]``
  (``src/client/source_options.py``)

SD.NET RIM (Sternberg; Stadt Hamm, Bezirksregierung Köln, Oktober 2026)
beantwortet eine gefilterte Liste ohne Treffer mit HTTP 404 und einem
Fehlerobjekt statt einer leeren Liste (:func:`sdnet_empty_list`, Issue #1034).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse

OPARL_NAMESPACE_1_0 = "https://schema.oparl.org/1.0/"
OPARL_NAMESPACE_1_1 = "https://schema.oparl.org/1.1/"
OPARL_NAMESPACES: tuple[str, ...] = (OPARL_NAMESPACE_1_0, OPARL_NAMESPACE_1_1)

# Versions-Segmente in Pfaden, z. B. /oparl/v1.1/system, /oparl/1.0/system.asp
_VERSION_SEGMENT = re.compile(r"/v?1\.[01](?=/|$)")
_NAMESPACE_VERSION = re.compile(r"^https?://schema\.oparl\.org/(1\.[01])/")


def detect_oparl_version(data: Any) -> str | None:
    """
    Liest die OParl-Version ("1.0"/"1.1") aus einem Objekt.

    Reihenfolge: ``oparlVersion`` (nur System), sonst Namespace der
    ``type``-URL. Listen mit ``data[]`` werden über das erste Element
    ausgewertet. None, wenn nichts erkennbar ist.
    """
    if isinstance(data, list):
        data = data[0] if data else None
    if not isinstance(data, dict):
        return None
    for key in ("oparlVersion", "type"):
        value = data.get(key)
        if isinstance(value, str):
            match = _NAMESPACE_VERSION.match(value)
            if match:
                return match.group(1)
    items = data.get("data")
    if isinstance(items, list) and items:
        return detect_oparl_version(items[0])
    return None


def oparl_type_url(data: Any) -> str:
    """
    Typ-URL eines OParl-Objekts.

    Maßgeblich ist ``type``. Steht dort keine OParl-Typ-URL, gilt ``Type``, sofern es eine ist: ALLRIS
    liefert bei Organisationen ``"type": "gr"`` (bzw. ``"at"``) und ``"Type":
    "https://schema.oparl.org/1.1/Organization"``. Ohne erkennbare Typ-URL bleibt der Wert von ``type``
    (oder leer), damit unbekannte Objekte wie bisher übersprungen werden.
    """
    if not isinstance(data, dict):
        return ""
    value = data.get("type")
    if isinstance(value, str) and value.startswith(OPARL_NAMESPACES):
        return value
    alternative = data.get("Type")
    if isinstance(alternative, str) and alternative.startswith(OPARL_NAMESPACES):
        return alternative
    return value if isinstance(value, str) else ""


#: Vorsatz, den more! rubin der Kennung einer Sitzung und ihrer Punkte nach dem Termin gibt
RENAMED_MEETING_PREFIX = "ni_"


def consultation_agenda_item(data: Any) -> str | None:
    """Tagesordnungspunkt einer Beratung: ``agendaItem`` laut Spezifikation, ``agendaitem`` bei ALLRIS."""
    if not isinstance(data, dict):
        return None
    for key in ("agendaItem", "agendaitem"):
        value = data.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def consultation_meeting(data: Any) -> str | None:
    """
    Sitzung einer Beratung: ``meeting``, bei more! rubin unter ihrer heutigen Kennung (Issue #2000).

    more! rubin (``*.gremien.info``, ``ruhrparlament.de``) führt eine Sitzung nach dem Termin unter neuer Kennung
    (``…/meeting/ni_2026-UKEA-6``, siehe ``src/sync/ersetzte_sitzungen.py``). Der Punkt der Beratung nennt sie, ihr
    ``meeting`` behält die alte (``…/meeting/2026-UKEA-6``), die in keiner Liste mehr steht. Gehört der Punkt zu
    derselben Sitzung in neuer Fassung, gilt deshalb deren Kennung; sonst bleibt der Verweis, wie ihn die Quelle nennt.
    """
    meeting = data.get("meeting") if isinstance(data, dict) else None
    if not isinstance(meeting, str):
        return None
    base, separator, key = meeting.rpartition("/meeting/")
    item = consultation_agenda_item(data)
    if not separator or not key or item is None:
        return meeting
    prefix = f"{base}/agendaItem/{RENAMED_MEETING_PREFIX}{key}"
    # Nach der Sitzung folgen Vorlage und laufende Nummer, getrennt mit „|“ (in der Adresse kodiert)
    if item.startswith(prefix) and item[len(prefix) :].lower().startswith(("%7c", "|")):
        return f"{base}/meeting/{RENAMED_MEETING_PREFIX}{key}"
    return meeting


def is_oparl_error(data: Any) -> bool:
    """
    Erkennt OParl-Fehlerobjekte, die mit HTTP 200 ausgeliefert werden.

    more! rubin antwortet auf unbekannte Pfade (z. B. ``/oparl/v1.1/system``)
    mit ``{"type": "https://schema.oparl.org/1.0/Error", "message":
    "Requested class doesn't exist.", "debug": "Error-Code 101"}``.
    """
    if not isinstance(data, dict):
        return False
    type_url = data.get("type")
    if isinstance(type_url, str) and type_url.rstrip("/").endswith("/Error"):
        return True
    # Manche Server liefern nur {"error": "..."} (z. B. deaktivierter Webservice).
    return "error" in data and "id" not in data and "type" not in data


def oparl_error_message(data: Any) -> str:
    """Lesbare Fehlermeldung eines OParl-Fehlerobjekts."""
    if not isinstance(data, dict):
        return "unbekannter Fehler"
    for key in ("message", "error", "debug"):
        value = data.get(key)
        if isinstance(value, str) and value:
            return value
    return "unbekannter Fehler"


def sdnet_empty_list(data: Any) -> bool:
    """
    Fehlerobjekt, mit dem SD.NET RIM eine gefilterte Liste ohne Treffer beantwortet (HTTP 404, Issue #1034).

    Beobachtet in Hamm: ``body/1/organization?modified_since=2026-10-08T00:00:00`` liefert ``{"error": "Die
    angeforderte Ressource wurde nicht gefunden.", "code": 802, "type": "SD.NET RIM Webservice"}``, mit einem
    früheren Zeitpunkt dieselbe Liste mit 315 Einträgen. Erkannt an Code 802, Herkunft „SD.NET …“ und dem Text
    „nicht gefunden“. Ob die Anfrage gefiltert war, prüft der Aufrufer: Ohne Filter heißt dieselbe Antwort „gibt es
    nicht“.
    """
    if not isinstance(data, dict):
        return False
    origin, message = data.get("type"), data.get("error")
    return (
        data.get("code") in (802, "802")
        and isinstance(origin, str)
        and origin.upper().split()[:1] == ["SD.NET"]  # erstes Wort von „SD.NET RIM Webservice“
        and isinstance(message, str)
        and "nicht gefunden" in message.lower()
    )


def problem_not_found(data: Any) -> bool:
    """
    Antwort im Format „Problem Details“ (RFC 9457) mit Titel „Not Found“, dem Körper zu HTTP 404 bei SessionNet-OParl.

    Beobachtet bei ITK Rheinland (Neuss, Düsseldorf und weitere): ``bodies/0013/meetings`` mit ``modified_since`` und
    ohne Treffer liefert ``{"type": "https://tools.ietf.org/html/rfc9110#section-15.5.5", "title": "Not Found",
    "status": 404, …}``, eine unbekannte Adresse nur Text. Beweisen kann der Körper eine leere Liste nicht, auch andere
    Server nutzen das Format: Der Aufrufer macht die Gegenprobe (``OParlClient._filter_accepted``).
    """
    return isinstance(data, dict) and data.get("title") == "Not Found" and data.get("status") in (404, "404")


def oparl_10_fallback_urls(url: str) -> list[str]:
    """
    Kandidaten-URLs für den Rückfall auf OParl 1.0, wenn ein 1.1-Pfad
    scheitert.

    Aus ``https://x.gremien.info/oparl/v1.1/system`` werden nacheinander
    ``.../oparl/system`` (Versionssegment entfernt) und ``.../oparl``
    (Wurzel, bei more! rubin ebenfalls das System-Objekt). Die Ausgangs-URL
    ist nie enthalten; Reihenfolge = Probierreihenfolge. Eine unzulässige
    Adresse hat keine Kandidaten.
    """
    try:
        parsed = urlparse(url)
    except ValueError:
        return []
    path = parsed.path or "/"
    candidates: list[str] = []

    stripped = _VERSION_SEGMENT.sub("", path, count=1)
    if stripped != path:
        candidates.append(parsed._replace(path=stripped or "/").geturl())
        # Wurzel des API-Pfads (z. B. /oparl) ohne das Objekt-Segment
        root = stripped.rsplit("/", 1)[0] if "/" in stripped.strip("/") else ""
        if root and root != "/":
            candidates.append(parsed._replace(path=root, query="").geturl())
    elif path.rstrip("/").endswith("/system"):
        # Bereits versionslos: als letzte Chance die Wurzel probieren
        root = path.rstrip("/").rsplit("/", 1)[0]
        if root:
            candidates.append(parsed._replace(path=root, query="").geturl())

    seen: set[str] = set()
    result: list[str] = []
    for candidate in candidates:
        if candidate != url and candidate not in seen:
            seen.add(candidate)
            result.append(candidate)
    return result


def modified_since_dropped(links: Any) -> bool:
    """
    True, wenn der Server den ``modified_since``-Filter aus seinen
    Paginierungs-Links entfernt hat — dann hat er ihn ignoriert (more!
    rubin) oder die Folgeseiten wären ohnehin ungefiltert. Ohne ``self``/
    ``next``-Link ist keine Aussage möglich (False).
    """
    if not isinstance(links, dict):
        return False
    checked = False
    for key in ("next", "self"):
        link = links.get(key)
        if not isinstance(link, str) or not link:
            continue
        checked = True
        if "modified_since" in parse_qs(urlparse(link).query):
            return False
    return checked


def _is_midnight_stamp(value: Any) -> bool:
    if not isinstance(value, str) or "T" not in value:
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.hour == 0 and parsed.minute == 0 and parsed.second == 0 and parsed.microsecond == 0


#: Abstand zur Uhrzeit des Abrufs, in dem gleiche ``created``/``modified`` als Stempel des Abrufs gelten (ALLRIS 4)
FETCH_STAMP_WINDOW = timedelta(minutes=30)


def _is_fetch_stamp(value: Any, now: datetime | None = None) -> bool:
    if not isinstance(value, str) or "T" not in value:
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    if parsed.tzinfo is None:
        return False
    return abs((now or datetime.now(UTC)) - parsed) <= FETCH_STAMP_WINDOW


def timestamps_unreliable(item: dict[str, Any], now: datetime | None = None) -> bool:
    """
    Erkennt Objekte, deren ``modified`` keine Änderungsinformation trägt.

    Zwei Muster aus OParl 1.0 (more! rubin): ``modified`` fehlt ganz
    (Organisationen) oder ``created`` und ``modified`` sind identisch und
    liegen exakt auf Mitternacht — der Server stempelt jedes Objekt mit dem
    Abrufdatum. Für solche Objekte vergleicht der Sync den Inhalt statt
    der Zeitstempel.

    Drittes Muster aus ALLRIS 4 (Herzogenrath, Issue #1431): Mitgliedschaften und ältere Tagesordnungspunkte
    tragen als ``created`` und ``modified`` die Uhrzeit des Abrufs, und die Liste der Mitgliedschaften ignoriert
    ``modified_since``. Gleiche Stempel im Abstand von höchstens ``FETCH_STAMP_WINDOW`` zur Uhrzeit des Abrufs
    gelten deshalb ebenfalls als unzuverlässig. Ein wirklich gerade angelegtes Objekt trifft das auch; für es
    entscheidet dann der Inhalt, was am Ergebnis nichts ändert.
    """
    modified = item.get("modified")
    if not modified:
        return True
    created = item.get("created")
    return created == modified and (_is_midnight_stamp(modified) or _is_fetch_stamp(modified, now))
