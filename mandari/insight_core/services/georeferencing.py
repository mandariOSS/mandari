# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Georeferenzierungs-Pipeline: Ortsextraktion + Geocoding für Papers.

2-Pass-Pipeline:
  Pass 1 (Regex + Gazetteer): Straßennamen/Hausnummern aus dem Volltext,
    validiert gegen das OSM-Straßenverzeichnis der Kommune (Street-Modell).
    Geometrie kommt lokal aus dem Gazetteer — kein API-Geocoding nötig.
  Pass 2 (KI): LLM-basierte Extraktion für schwierige Fälle (POIs, Gebäude);
    Geocoding via Photon (komoot.io) mit Nominatim-Fallback.

Ist kein Straßenverzeichnis importiert (import_streets), fällt Pass 1 auf
das alte Verhalten (Photon-Geocoding + Blocklist) zurück.

`locations`-Einträge tragen `source` (oparl|address_match|street_match|ai|manual|plan_boundary|ai_check),
`confidence` und `fundstelle` (titel|dokument|ki, Issue #1269). Einträge mit source oparl/manual/plan_boundary/
ai_check werden bei Re-Runs nie überschrieben (siehe update_paper_georef). Treffer mit Hausnummer werden auf den
OSM-Adresspunkt (Address-Modell) verfeinert, sofern importiert (Issue #54) – nie bei Eingaben aus der
Einwohnerschaft und Bauanträgen (``ortsschutz``, Issue #1269): Dort bleibt es beim Punkt der Straße, und Eingaben aus
der Einwohnerschaft werden nur aus dem Titel verortet. Gelesen wird der Hauptteil des Hauptdokuments (OParl
``mainFile`` bis zur Überschrift „Anlagen“); Orte, die nur in Anlagen stehen, werden nicht verortet, ebenso wenig
Sammellisten, Wirtschaftspläne und Jahresabschlüsse (``titel_ohne_ort``). Anschriften mit Postleitzahl (Briefkopf,
Absender, Empfänger) zählen nicht (``ohne_anschriften``), ebenso wenig Namen, die nur als Teil eines Einrichtungs- oder
Stadtteilnamens vorkommen („Schulzentrum Kinderhaus“, ``_nur_als_einrichtung``).
Jeder Lauf spiegelt das JSON zusätzlich in die Tabelle PaperLocation
(services/paper_locations.py) – Grundlage für Umkreissuche und Admin-Korrektur.
"""

import json
import logging
import math
import re
import time
from collections.abc import Iterable
from typing import TYPE_CHECKING

import httpx
from django.conf import settings
from django.utils import timezone

from insight_core.services import dienste

if TYPE_CHECKING:
    from insight_core.models import OParlBody

logger = logging.getLogger(__name__)

# =============================================================================
# Photon Geocoder
# =============================================================================

PHOTON_API_URL = getattr(settings, "PHOTON_API_URL", "https://photon.komoot.io/api/")
NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"
GEOCODING_RATE_LIMIT = getattr(settings, "GEOCODING_RATE_LIMIT", 5)
# Kappung gilt nur noch für den LLM-Pass (Kosten) und den Legacy-Photon-Pfad
# (externe API-Calls); der Gazetteer-Pass arbeitet auf dem Volltext.
GEOREF_TEXT_MAX_CHARS = getattr(settings, "GEOREF_TEXT_MAX_CHARS", 8000)

# Obergrenze externer Geocoding-Calls pro Paper im Legacy-Pfad (ohne Gazetteer)
MAX_LEGACY_GEOCODES = 40

# Quellen-Konfidenzwerte für locations-Einträge
CONFIDENCE = {
    "oparl": 1.0,
    "address_match": 0.9,
    "street_match": 0.8,
    "ai": 0.6,
}

#: Fundstelle eines Orts (Eintrag ``fundstelle``, Issue #1269): im Titel, im Hauptdokument, von der KI erkannt
FUNDSTELLE_TITEL = "titel"
FUNDSTELLE_DOKUMENT = "dokument"
FUNDSTELLE_KI = "ki"

#: Titel ohne gemeinsamen Ort: Sammellisten nichtöffentlicher Punkte und Vorlagen zu Gesellschaften und Haushalt,
#: deren Text Straßen nur als Anschrift oder Beispiel nennt (Issue #1269)
_SAMMELLISTE = r"\b(?:tagesordnungs)?punkte?\w*\b.*nicht\s?öffentlich|nicht\s?öffentlich\w*\s+(?:tagesordnungs)?punkte?"
TITEL_OHNE_ORT = re.compile(
    _SAMMELLISTE + r"|jahresabschluss|wirtschaftsplan|aufsichtsrat|gesellschafterversammlung|beteiligungsbericht|"
    r"lagebericht",
    re.IGNORECASE,
)
#: Straßennamen, die zugleich Gattungsnamen sind („auf dem Markt“, „Schulstraße“ als Verkehrsberuhigung vor Schulen):
#: im Volltext nur mit Hausnummer ein Ort (normalisiert wie das Straßenverzeichnis)
GATTUNGSNAMEN = frozenset({"markt", "marktplatz", "schulstrasse", "forstweg", "rheinufer", "kirchplatz", "dorfplatz"})
#: Wort vor einem Namen, das ihn als Einrichtung oder Stadtteil ausweist („Schulzentrum Kinderhaus“, „Stadtteil
#: Kinderhaus“, „in Kinderhaus“), normalisiert wie das Straßenverzeichnis
_EINRICHTUNG_DAVOR_RE = re.compile(
    r"(?:schule|zentrum|gymnasium|kolleg|kita|kindergarten|tagesstätte|bad|halle|bibliothek|bücherei|kirche|"
    r"gemeinde|friedhof|bahnhof|wache|stadtteil|ortsteil|bezirk|ortschaft|siedlung)$|^(?:in|aus|nach)$"
)
#: Überschrift des Anlagenteils in einem Hauptdokument („Anlagen:“ auf eigener Zeile)
_ANLAGEN_RE = re.compile(r"^[ \t]*Anlage(?:n|/n)?[ \t]*:?[ \t]*$", re.MULTILINE)


def titel_ohne_ort(name: str | None) -> bool:
    """Titel ohne eigenen Ortsbezug (Sammelliste, Wirtschaftsplan, Jahresabschluss, Aufsichtsrat …)?"""
    return bool(TITEL_OHNE_ORT.search(name or ""))


# Rate limiter state
_last_geocode_time = 0.0


def _rate_limit():
    """Simple rate limiter for geocoding API calls."""
    global _last_geocode_time
    if GEOCODING_RATE_LIMIT <= 0:
        return
    min_interval = 1.0 / GEOCODING_RATE_LIMIT
    elapsed = time.monotonic() - _last_geocode_time
    if elapsed < min_interval:
        time.sleep(min_interval - elapsed)
    _last_geocode_time = time.monotonic()


# =============================================================================
# Regex-Extraktor (Pass 1)
# =============================================================================

# Case-insensitive suffix patterns (Str./str./STR., Straße/straße, etc.)
_STRONG_SUFFIX = r"(?i:stra(?:ß|ss)e|str\.|gasse|allee|chaussee)"
_WEAK_SUFFIXES = (
    "weg",
    "platz",
    "ring",
    "damm",
    "ufer",
    "brücke",
    "pfad",
    "steig",
    "stieg",
    "kamp",
    "bogen",
    "graben",
    "deich",
    "horst",
)
_WEAK_SUFFIX = r"(?i:" + "|".join(_WEAK_SUFFIXES) + r")"

# Street name pattern: "Wolbecker Str. 12a", "Hauptstraße", "Schillerstraße 5"
# NOTE: bare "str" (without dot) is NOT matched — it produces too many
# false positives from compound words like "Infrastruktur".
STREET_RE = re.compile(
    r"(?<![a-zäöüß/])"  # not preceded by lowercase
    r"("
    r"(?:[A-ZÄÖÜ][a-zäöüß]{2,}(?:[-\s](?:und\s|von\s|der\s)?)?){1,4}"
    + _STRONG_SUFFIX
    + r"(?:\s+\d{1,4}\s*[a-zA-Z]?)?"  # optional house number
    r")"
    r"(?![a-zäöüß])",  # not followed by lowercase
    re.UNICODE,
)

# Weak suffix streets: "Domplatz", "Lublinring", "Johann-Krane-Weg 14"
STREET_WEAK_RE = re.compile(
    r"(?<![a-zäöüß/])"
    r"("
    # Option A: Multi-part name "Johann-Krane-Weg", "Von-Steuben-Ring"
    r"(?:[A-ZÄÖÜ][a-zäöüß]{2,}[-\s](?:und\s|von\s|der\s)?){1,3}"
    r"(?:[A-ZÄÖÜ]?[a-zäöüß]*" + _WEAK_SUFFIX + r")"
    r"(?:\s+\d{1,4}\s*[a-zA-Z]?)?"
    r"|"
    # Option B: Compound word, name part ≥ 4 chars: "Domplatz", "Hafenufer"
    r"[A-ZÄÖÜ][a-zäöüß]{3,}" + _WEAK_SUFFIX + r"(?:\s+\d{1,4}\s*[a-zA-Z]?)?"
    r")"
    r"(?![a-zäöüß])",
    re.UNICODE,
)

# Prepositional streets: "Am Markt 3", "An der Mühle 5", "Auf dem Berg"
PREP_STREET_RE = re.compile(
    r"(?<!\w)"
    r"("
    r"(?:Am|An\sder?|Auf\sde[mr]|Beim?|Zum?r?)\s"
    r"(?:[A-ZÄÖÜ][a-zäöüß]{2,}(?:[-\s])?){1,3}"
    r"(?:\s+\d{1,4}\s*[a-zA-Z]?)?"
    r")"
    r"(?![a-zäöüß])",
    re.UNICODE,
)


# --- Blocklist: words/phrases that are NOT locations ---
_BLOCKLIST = {
    # Generic nouns with street-like suffixes
    "hintergrund",
    "vordergrund",
    "untergrund",
    "themenfeld",
    "arbeitsfeld",
    "aufgabenfeld",
    "baufeld",
    "planungsfeld",
    "handlungsfeld",
    "berufsfeld",
    "sachgebiet",
    "grundlage",
    "grundlagen",
    "sachgrund",
    "antragsgrund",
    "einstieg",
    "ausstieg",
    "aufstieg",
    "umstieg",
    "abstieg",
    "fortgang",
    "zugang",
    "eingang",
    "ausgang",
    "übergang",
    "zustand",
    "gegenstand",
    "bestand",
    "widerstand",
    "abstand",
    "vorfeld",
    "umfeld",
    # Government/institutional
    "stadtrat",
    "stadtverwaltung",
    "stadtverordnete",
    "stadtplan",
    "stadtverband",
    "stadtteil",
    "stadtgebiet",
    "stadtbezirk",
    "bundesstraße",
    "bundesfernstraße",
    "landesstraße",
    "kreisstraße",
    "einbahnstraße",
    "fahrradstraße",
    "spielstraße",
    "sackgasse",
    "anliegerstraße",
    "sammelstraße",
    "erschließungsstraße",
    "haupteinfallstraße",
    "durchgangsstraße",
    "schnellstraße",
    "ortsumgehungsstraße",
    "umgehungsstraße",
    "verbindungsstraße",
    "rettungsgasse",
    "feuergasse",
    "notgasse",
    # Prepositional non-locations
    "zur umsetzung",
    "zur erreichung",
    "zur sicherung",
    "zur förderung",
    "zur verbesserung",
    "zur vermeidung",
    "zur unterstützung",
    "zur schriftführung",
    "zur verfügung",
    "zur kenntnis",
    "zur genehmigung",
    "zur abstimmung",
    "zur beratung",
    "zum schutz",
    "zum schuljahr",
    "zum sachverhalt",
    "zum thema",
    "zum verfahren",
    "zum zeitpunkt",
    "zum anlass",
    "bei auflösung",
    "bei anbietern",
    "bei umbenennungsvorhaben",
    "bei bedarf",
    "bei fragen",
    "bei rückfragen",
    "beim bau",
    "beim umbau",
    "beim neubau",
    "beim ausbau",
    "am standort",
    "am anfang",
    "am ende",
    "am beispiel",
    "an der stelle",
    "an der spitze",
    "auf der grundlage",
    "auf der basis",
    "auf dem markt",
}

# Generic road-type words (valid German but not specific street names)
_GENERIC_ROAD_TYPES = {
    "bundesstraße",
    "bundesfernstraße",
    "landesstraße",
    "kreisstraße",
    "einbahnstraße",
    "fahrradstraße",
    "spielstraße",
    "sackgasse",
    "anliegerstraße",
    "sammelstraße",
    "erschließungsstraße",
    "haupteinfallstraße",
    "durchgangsstraße",
    "schnellstraße",
    "ortsumgehungsstraße",
    "umgehungsstraße",
    "verbindungsstraße",
    "rettungsgasse",
    "feuergasse",
    "notgasse",
    "hauptstraße",  # often used generically
    # Compound nouns that look like streets but aren't
    "vorzugstraße",
    "vorzugstrasse",
    "vorschlagstraße",
    "vorschlagstrasse",
    "zufahrtsstraße",
    "zufahrtstraße",
    "nebenstraße",
    "querstraße",
    "parallelstraße",
    "gegenstraße",
    "rückstraße",
    "wohnstraße",
    "geschäftsstraße",
    "einkaufsstraße",
    "innerortsstraße",
    "außerortsstraße",
    "ringstraße",
    "dorfstraße",
    "bergstraße",
    "waldstraße",
    # Generic path/road type words
    "schotterweg",
    "fußweg",
    "fahrweg",
    "radweg",
    "feldweg",
    "waldweg",
    "gehweg",
    "wanderweg",
    "reitweg",
    "wirtschaftsweg",
    "gemeindeweg",
    "privatweg",
    "fahrgasse",
    "gemeindestraße",
    "landestraße",  # variant without 's'
    # Generic phrases captured by regex
    "die straße",
    "der straße",
    "eine straße",
    "dieser straße",
    "der weg",
    "die gasse",
    "die allee",
    "die brücke",
    "der brücke",
    "einer brücke",
    "umbenennung der straße",
    "sanierung der brücke",
    "umgestaltung der straße",
    "entwässerung der straße",
    "der name",
    "straßennamen",
    "zu beschlusspunkt",
    "zu beschlusspunkten",
    # Not locations
    "carsharing",
}

# Leading articles to strip before blocklist check
_ARTICLES = re.compile(r"^(?:die|der|das|den|dem|eine?|eines?|einem?|einen?)\s+", re.IGNORECASE)

# Normalization map
_NORMALIZE_MAP = {
    "str.": "straße",
    "strasse": "straße",
}


def _normalize_street(raw: str) -> str:
    """Normalize street name abbreviations."""
    result = raw.strip()
    for abbr, full in _NORMALIZE_MAP.items():
        result = re.sub(
            r"(?i)\b" + re.escape(abbr) + r"(?=\s|\d|$)",
            full,
            result,
        )
    return result


def _is_blocked(text: str) -> bool:
    """Check if text matches a known false-positive pattern."""
    lower = text.lower().strip()

    # Strip leading articles: "Die Bundesstraße" → "bundesstraße"
    core = _ARTICLES.sub("", lower).strip()

    # Check both the full text and the article-stripped version
    for check in (lower, core):
        if check in _BLOCKLIST or check in _GENERIC_ROAD_TYPES:
            return True
        for blocked in _BLOCKLIST:
            if check == blocked or check.startswith(blocked + " "):
                return True

    return False


def extract_with_regex(text: str) -> list[dict]:
    """
    Extract location references from text using regex patterns.

    Returns:
        List of dicts with keys: raw, type, normalized
    """
    results = []
    seen = set()

    def _add(raw: str, loc_type: str = "street"):
        raw = raw.strip()
        # Reject if contains newlines (OCR artifact / multi-line match)
        if "\n" in raw or "\r" in raw:
            return
        if len(raw) < 5 or _is_blocked(raw):
            return
        normalized = _normalize_street(raw)
        key = normalized.lower()
        if key not in seen:
            seen.add(key)
            results.append(
                {
                    "raw": raw,
                    "type": loc_type,
                    "normalized": normalized,
                }
            )

    for match in STREET_RE.finditer(text):
        _add(match.group(1))

    for match in STREET_WEAK_RE.finditer(text):
        _add(match.group(1))

    for match in PREP_STREET_RE.finditer(text):
        _add(match.group(1))

    return results


# =============================================================================
# KI-Extraktor (Pass 2)
# =============================================================================


def extract_locations_with_ai(text: str, body_name: str) -> list[dict]:
    """
    Ortsangaben per KI erkennen (KI-Endpunkt des Bürgerportals aus der zentralen KI-Konfiguration).

    Args:
        text: Document text content
        body_name: Name of the municipality for context

    Returns:
        List of dicts with keys: raw, type, normalized
    """
    try:
        from insight_ai.providers import get_insight_provider
        from insight_ai.providers.base import ChatMessage
        from insight_ai.services.prompts import (
            GEOREF_SYSTEM_PROMPT,
            build_georef_user_prompt,
        )
    except ImportError:
        logger.warning("insight_ai not available, skipping AI extraction")
        return []

    provider = get_insight_provider()
    if not provider.is_available():
        logger.info("KI-Verortung übersprungen: KI im Bürgerportal nicht eingerichtet")
        return []

    user_prompt = build_georef_user_prompt(text, body_name)
    messages = [
        ChatMessage(role="system", content=GEOREF_SYSTEM_PROMPT),
        ChatMessage(role="user", content=user_prompt),
    ]

    try:
        response = provider.chat_completion(messages, max_tokens=2000, temperature=0.1)
        return _parse_ai_locations(response.content)
    except Exception as e:
        logger.error(f"AI location extraction failed: {e}")
        return []


def _parse_ai_locations(content: str) -> list[dict]:
    """Parse JSON array from AI response content."""
    content = content.strip()

    if content.startswith("```"):
        lines = content.split("\n")
        lines = [line for line in lines if not line.strip().startswith("```")]
        content = "\n".join(lines).strip()

    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        match = re.search(r"\[.*\]", content, re.DOTALL)
        if match:
            try:
                data = json.loads(match.group())
            except json.JSONDecodeError:
                logger.warning(f"Could not parse AI response as JSON: {content[:200]}")
                return []
        else:
            return []

    if not isinstance(data, list):
        return []

    results = []
    for item in data:
        if not isinstance(item, dict):
            continue
        raw = item.get("raw", "").strip()
        if not raw:
            continue
        results.append(
            {
                "raw": raw,
                "type": item.get("type", "unknown"),
                "normalized": item.get("normalized", raw).strip(),
            }
        )

    return results


# =============================================================================
# Geocoder (Photon API → Nominatim Fallback)
# =============================================================================

# Photon osm_key values that indicate actual geographic locations
_VALID_OSM_KEYS = {
    "highway",  # streets, roads, paths
    "place",  # named places, districts
    "building",  # specific buildings (when name matches)
    "amenity",  # schools, town halls, etc. (validated)
    "leisure",  # parks, playgrounds
    "natural",  # lakes, rivers
    "waterway",  # canals, rivers
    "landuse",  # specific land areas
    "boundary",  # administrative boundaries
}

#: Ortsangaben der Art ``place``, die eine Fläche benennen (Ortsteil, Siedlung), kein einzelnes Haus oder Gehöft
_PLACE_AREAS = {
    "city",
    "town",
    "village",
    "hamlet",
    "suburb",
    "quarter",
    "neighbourhood",
    "borough",
    "district",
    "municipality",
    "locality",
}


#: Werte der Art ``highway``, die einen Weg benennen (eine Linie). Punkte an einem Weg gehören nicht dazu: Eine
#: Haltestelle, eine Ampel oder ein Übergang liegt an einer bestimmten Stelle und heißt oft wie der Hof oder das
#: Gebäude daneben. Unbekannte Werte gelten nicht als Weg.
_HIGHWAY_WAYS = {
    "motorway",
    "trunk",
    "primary",
    "secondary",
    "tertiary",
    "motorway_link",
    "trunk_link",
    "primary_link",
    "secondary_link",
    "tertiary_link",
    "unclassified",
    "residential",
    "living_street",
    "service",
    "pedestrian",
    "track",
    "road",
    "footway",
    "cycleway",
    "path",
    "bridleway",
    "steps",
}


def _street_level(kind: str, value: str) -> bool:
    """
    Treffer auf Straßen- oder Ortsebene (OSM-Schlüssel und -Wert)? Ein Gebäude, eine Einrichtung oder ein Grundstück
    liefert die Koordinaten des Objekts selbst und ist damit so genau wie ein Adresspunkt; ebenso ein Punkt an einer
    Straße (``highway=bus_stop``).
    """
    if kind == "highway":
        return value in _HIGHWAY_WAYS
    return kind == "boundary" or (kind == "place" and value in _PLACE_AREAS)


def geocode_address(address: str, body, *, nur_strassenebene: bool = False) -> dict | None:
    """
    Geocode an address using Photon API, biased towards the body's location.
    Validates that the result actually matches the search term.

    For map markers, street-level accuracy is sufficient, so house numbers
    are stripped if the full address doesn't return a valid result.

    Args:
        address: Address string to geocode
        body: OParlBody instance for location bias
        nur_strassenebene: nur Treffer auf Straßen- oder Ortsebene (``_street_level``). Für Vorgänge mit
            Privatanschriften (``ortsschutz``, Issue #1269): Dort gibt es nie einen Adresspunkt, also auch nicht
            den Punkt eines benannten Gebäudes oder Hofs.

    Returns:
        Dict with lat, lon, name or None if not found
    """
    _rate_limit()

    # Try full address first
    result = _geocode_photon(address, body, nur_strassenebene=nur_strassenebene)
    if result:
        return result

    # Strip house number and retry (Photon works better at street level)
    street_only = re.sub(r"\s+\d{1,4}\s*[a-zA-Z]?\s*$", "", address).strip()
    if street_only != address:
        _rate_limit()
        result = _geocode_photon(street_only, body, nur_strassenebene=nur_strassenebene)
        if result:
            return result

    # Fallback: Nominatim (höchstens eine Anfrage je Sekunde, Takt je Host in _geocode_nominatim)
    return _geocode_nominatim(address, body, nur_strassenebene=nur_strassenebene)


def geocode_fallback(address: str, body, *, adresspunkte: bool) -> dict | None:
    """
    Geocoder für Orte, die das Straßenverzeichnis nicht kennt. Ohne ``adresspunkte`` (Privatanschriften, #1269) nur
    Treffer auf Straßen- oder Ortsebene.
    """
    if adresspunkte:
        return geocode_address(address, body)
    return geocode_address(address, body, nur_strassenebene=True)


def _geocode_photon(address: str, body, *, nur_strassenebene: bool = False) -> dict | None:
    """Geocode via Photon API (komoot.io) with result validation."""
    params = {
        "q": f"{address}, {body.name}",
        "limit": "3",  # Get multiple results for validation
        "lang": "de",
    }

    if body.latitude and body.longitude:
        params["lat"] = str(body.latitude)
        params["lon"] = str(body.longitude)

    try:
        # Kennung und Takt je Host wie alle Abrufe bei Diensten (Issue #1036)
        dienste.warten(PHOTON_API_URL, dienste.PHOTON)
        response = httpx.get(
            PHOTON_API_URL,
            params=params,
            timeout=10.0,
            headers=dienste.headers(),
        )
        response.raise_for_status()
        features = response.json().get("features", [])
        if not features:
            return None

        # Try each result — pick the first one that passes validation
        for feature in features:
            coords = feature["geometry"]["coordinates"]  # [lon, lat]
            props = feature["properties"]
            osm_key = props.get("osm_key", "")
            result_name = props.get("name") or props.get("street") or ""
            result_street = props.get("street") or ""

            # Validation 1: Must be a geographic feature, not random POI
            if osm_key not in _VALID_OSM_KEYS:
                continue
            # Privatanschriften: kein Punkt eines einzelnen Objekts, der nächste Treffer kann die Straße sein
            if nur_strassenebene and not _street_level(osm_key, props.get("osm_value", "")):
                continue

            # Validation 2: Result must be related to the search query.
            # Check if either the result name/street contains part of the
            # search, or the search contains part of the result name.
            if not _result_matches_query(address, result_name, result_street, body_name=body.name):
                continue

            # Prefer the street name for display, fall back to name
            display_name = result_street or result_name or address
            if osm_key == "highway" and result_name:
                display_name = result_name

            return {"lat": coords[1], "lon": coords[0], "name": display_name}

        return None

    except Exception as e:
        logger.debug(f"Photon geocoding failed for '{address}': {e}")
        return None


def _result_matches_query(
    query: str,
    result_name: str,
    result_street: str,
    body_name: str = "",
) -> bool:
    """
    Check if a geocoding result is actually related to the search query.

    Prevents Photon from returning e.g. a courthouse when we searched
    for "Infrastr" or other garbage.
    """
    q_lower = query.lower().strip()
    name_lower = result_name.lower().strip()
    street_lower = result_street.lower().strip()

    # Normalize straße variants for comparison
    def _norm(s):
        return s.replace("str.", "straße").replace("strasse", "straße")

    q_norm = _norm(q_lower)
    name_norm = _norm(name_lower)
    street_norm = _norm(street_lower)

    # Extract the core street name (without house number)
    q_core = re.sub(r"\s+\d{1,4}\s*[a-zA-Z]?$", "", q_norm).strip()

    # Direct match: query is in result or result is in query
    if q_core and (q_core in name_norm or q_core in street_norm):
        return True
    if name_norm and name_norm in q_norm:
        return True
    if street_norm and street_norm in q_norm:
        return True

    # Word-based overlap: at least one significant word (≥4 chars) must match.
    # Exclude generic suffix words that match too broadly.
    _GENERIC_WORDS = {
        "straße",
        "strasse",
        "gasse",
        "allee",
        "chaussee",
        "weg",
        "platz",
        "ring",
        "damm",
        "ufer",
        "brücke",
        "pfad",
        "steig",
        "stieg",
        "stadt",
    }
    # Name der Kommune generisch ausschließen (statt Hardcoding einzelner Städte)
    generic_words = set(_GENERIC_WORDS)
    if body_name:
        generic_words.update(w for w in re.split(r"[-\s,]+", _norm(body_name.lower())) if w)

    q_words = {w for w in re.split(r"[-\s]+", q_core) if len(w) >= 4} - generic_words
    result_words = set()
    for s in (name_norm, street_norm):
        result_words.update(w for w in re.split(r"[-\s]+", s) if len(w) >= 4)
    result_words -= generic_words

    return bool(q_words and result_words and q_words & result_words)


def _geocode_nominatim(address: str, body, *, nur_strassenebene: bool = False) -> dict | None:
    """Geocode via Nominatim (OpenStreetMap) as fallback."""
    params = {
        "q": f"{address}, {body.name}",
        "format": "json",
        "limit": "1",
        "accept-language": "de",
    }

    if all([body.bbox_south, body.bbox_north, body.bbox_west, body.bbox_east]):
        params["viewbox"] = f"{body.bbox_west},{body.bbox_north},{body.bbox_east},{body.bbox_south}"
        params["bounded"] = "1"

    try:
        # Nutzungsregeln von Nominatim: höchstens eine Anfrage je Sekunde, Kennung mit Kontakt (Issue #1036)
        dienste.warten(NOMINATIM_SEARCH_URL, dienste.NOMINATIM)
        response = httpx.get(
            NOMINATIM_SEARCH_URL,
            params=params,
            timeout=10.0,
            headers=dienste.headers(),
        )
        response.raise_for_status()
        results = response.json()
        if not results:
            return None

        result = results[0]
        if nur_strassenebene and not _street_level(result.get("class", ""), result.get("type", "")):
            return None
        return {
            "lat": float(result["lat"]),
            "lon": float(result["lon"]),
            "name": result.get("display_name", address).split(",")[0],
        }

    except Exception as e:
        logger.debug(f"Nominatim geocoding failed for '{address}': {e}")
        return None


# =============================================================================
# BBox-Validierung
# =============================================================================


def is_within_body(lat: float, lon: float, body) -> bool:
    """
    Check if coordinates are within the body's bounding box (with 10% margin).

    Returns False if no bbox is configured — geocoding without bbox
    is unreliable and may return worldwide results.
    """
    if not all([body.bbox_south, body.bbox_north, body.bbox_west, body.bbox_east]):
        return False  # No bbox → reject (can't validate)

    margin_lat = float(body.bbox_north - body.bbox_south) * 0.1
    margin_lon = float(body.bbox_east - body.bbox_west) * 0.1

    return (
        float(body.bbox_south) - margin_lat <= lat <= float(body.bbox_north) + margin_lat
        and float(body.bbox_west) - margin_lon <= lon <= float(body.bbox_east) + margin_lon
    )


# =============================================================================
# Deduplizierung
# =============================================================================


def deduplicate_locations(locations: list[dict], threshold_meters: float = 50.0) -> list[dict]:
    """
    Deduplicate locations that are within threshold distance of each other.

    Keeps the first occurrence (assumed to be higher quality).
    """
    if not locations:
        return []

    result = []
    for loc in locations:
        is_dup = False
        for existing in result:
            dist = _haversine_distance(
                loc["lat"],
                loc["lon"],
                existing["lat"],
                existing["lon"],
            )
            if dist < threshold_meters:
                is_dup = True
                break
        if not is_dup:
            result.append(loc)

    return result


def _haversine_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate distance between two points in meters using Haversine formula."""
    R = 6371000  # Earth radius in meters
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)

    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


# =============================================================================
# Text-Sammlung
# =============================================================================

# Common boilerplate patterns in municipal PDFs (footers, headers, stamps)
_BOILERPLATE_RE = re.compile(
    r"(?:Sparkasse\s+\w+|"
    r"IBAN\s*[:\s]*DE\d{2}|"
    r"BIC\s*[:\s]*[A-Z]{8,11}|"
    r"(?:Tel|Fax|Telefon|Telefax)[.:\s]+[\d\s/\-+]+|"
    r"E-Mail[:\s]+\S+@\S+|"
    r"www\.\S+\.\w{2,4}|"
    r"Gezeichnet\s*:?\s*(?:gez\.|i\.\s*V\.|i\.\s*A\.)|"
    r"Drucksache\s*(?:Nr\.\s*)?\d+/\d+)"
)


def _hauptdokument_kennung(paper) -> str:
    """Kennung des Hauptdokuments laut Quelle (OParl ``mainFile``: Adresse oder Objekt mit ``id``), sonst leer."""
    roh = paper.raw_json if isinstance(paper.raw_json, dict) else {}
    haupt = roh.get("mainFile")
    if isinstance(haupt, dict):
        haupt = haupt.get("id")
    return haupt if isinstance(haupt, str) else ""


def hauptteil(text: str) -> str:
    """Text bis zur Überschrift „Anlagen“ (eigene Zeile); Orte im Anlagenteil werden nicht verortet (#1269)."""
    treffer = _ANLAGEN_RE.search(text or "")
    return text[: treffer.start()] if treffer else (text or "")


#: Postleitzahl und Ort einer Anschrift („48153 Münster“, „D-48153 Münster“)
_PLZ_ORT_RE = re.compile(
    r"(?<![\w-])(?:D-[ \t]?)?\d{5}[ \t]+"
    # Fünfstellige Zahl mit Einheit oder Zählwort ist keine Postleitzahl („15000 Euro“, „12000 Einwohner“)
    r"(?!(?:Euro|EUR|Einwohner|Menschen|Personen|Besucher|Fahrzeuge|Kfz|Pkw|Lkw|Quadratmeter|Stück|Tonnen|Haushalte|"
    r"Bürger|Kinder|Plätze|Exemplare|Unterschriften|Stimmen|Wohnungen|Mitglieder|Fälle|Beschäftigte|Teilnehmer|Nutzer|"
    r"Stunden|Meter|Kilometer|Liter)\b)"
    r"(?P<ort>[A-ZÄÖÜ][\w.-]*)"
)
#: Trennzeichen in Briefköpfen: Satzzeichen, Striche, Aufzählungszeichen, auch aus Symbolschriften (Unicode-Bereich
#: für private Nutzung, etwa U+F0D7) und deren Texterkennung („+“, „«“)
_TRENNZEICHEN = ",;·•|/–—+«»∙▪■●--"
#: Hausnummer vor Postleitzahl und Ort in derselben Zeile, getrennt durch Komma, Trennzeichen oder breiten Leerraum
#: („Hammer Straße 10, 48153 Münster“, „Mauritzstraße 4-6 • 48143 Münster“, „Mauritzstraße 7-8 . 48143 Münster“). Ein
#: einzelnes Leerzeichen genügt nicht: So stehen laufende Nummer und Kennziffer in Tabellen („Mitte 1 25405 Hafenweg“)
#: und die Anschriften in Listen von Bauvorhaben, um die es geht („Osterather Straße 13 50739 Köln“)
_NR_VOR_PLZ_RE = re.compile(
    r"(?<!\d)\d{1,4}(?:[ \t]?-?[ \t]?[a-zA-Z])?(?:[ \t]*[" + _TRENNZEICHEN + r".'’][ \t]*|[ \t]{2,}|\t)$"
)
#: Hausnummer am Ende der Zeile über Postleitzahl und Ort („Münsterstraße 7⏎48167 Münster“, „Leostr. 16-B“)
_NR_ZEILENENDE_RE = re.compile(r"(?<!\d)\d{1,4}(?:[ \t]?-?[ \t]?[a-zA-Z])?[ \t]*(?:[" + _TRENNZEICHEN + r"][ \t]*)?$")
#: Straße mit Straßen-Grundwort und Hausnummer irgendwo in einer Zeile („Hauptstraße 85 Hist. Rathaus“ im zweispaltigen
#: Briefkopf, „Venloer Str.419-421“, „Wiener Platz 2 a“); gesucht nur neben einer Zeile mit Postleitzahl und Ort
_STRASSE_MIT_NR_RE = re.compile(
    r"(?<![\w-])[\w.-]*?(?:straße|strasse|str\.|weg|platz|allee|ring|gasse|damm|ufer|wall|markt|pfad|steig|chaussee|"
    r"graben|kamp|deich|brücke)[ \t]*\d{1,4}(?:[ \t]?-?[ \t]?[a-zA-Z](?![\w]))?(?:[ \t]*[-–/][ \t]*\d{1,4}[a-zA-Z]?)?"
    r"(?![\w])",
    re.IGNORECASE,
)
#: Wörter vor dem Grundwort, die zum Straßennamen gehören („Venloer“ in „Venloer Str. 419“)
_NAMENSTEIL_RE = re.compile(r"[A-ZÄÖÜ][\w.-]*|von|vom|der|den|dem|des|am|an|auf|im|in|zum|zur")
_LETZTES_WORT_RE = re.compile(r"(\S+)[ \t]+$")
#: So viele Wörter vor dem Grundwort zählen höchstens zum Straßennamen
_NAMENSTEILE_MAX = 3
#: Leerzeilen zwischen Straße und Postleitzahl („Leostr. 16-B⏎⏎48153 Münster“)
_LEERZEILEN_MAX = 2
_ALNUM_RE = re.compile(r"[^\W_]")
#: Zeile, die mit einer fünfstelligen Zahl beginnt: Steht so eine Zeile ohne den eigenen Ort über oder unter der
#: Postleitzahl, ist es eine Tabelle mit Kennziffern („11016 Musikschule Josefstr. 57⏎21040 Köln-Kolleg; FS Sprache“),
#: kein Briefkopf
_KENNZIFFER_RE = re.compile(r"[ \t]*\d{5}[ \t]+")
#: Nur so kurze Zeilen werden nach Straßen mit Hausnummer abgesucht (Briefkopf, Empfängerfeld); ein Absatz in einer
#: Zeile über oder mit einer Postleitzahl behält seine Orte
_BRIEFKOPFZEILE_MAX = 120
#: Und nur über oder in einer so kurzen Zeile mit der Postleitzahl am Anfang („50996 Köln 50667 Köln“); eine
#: umbrochene Zeile Fließtext ist länger
_PLZ_ZEILE_MAX = 60
#: Was in einer Anschriftenzeile hinter Postleitzahl und Ort steht: nichts, ein Stadtteil in Klammern, eine zweite
#: Postleitzahl (zweispaltig) oder ein Trenner vor der Straße
_PLZ_ZEILE_REST_RE = re.compile(r"[ \t]*(?:\([^()\n]{1,40}\)[ \t]*)?(?:$|[" + _TRENNZEICHEN + r"]|\d{5}[ \t])")
#: Hinter einem Ort mit Bindestrich („48165 Münster-Hiltrup“) nur ein Stadtteil in Klammern: Geht die Zeile weiter, ist
#: es eher ein Name in einer Tabelle („21040 Köln-Kolleg; FS Sprache Judenkirchhofsweg 6“)
_PLZ_ZEILE_REST_NACH_STADTTEIL_RE = re.compile(r"[ \t]*(?:\([^()\n]{1,40}\)[ \t]*)?$")
#: Trenner vor dem Straßennamen einer Anschrift in derselben Zeile (Briefköpfe stehen oft zweispaltig in einer Zeile);
#: ohne Binde- und Schrägstrich, die auch in Namen stehen
_ANSCHRIFT_TRENNER_RE = re.compile(r"[,;\t|·•+«»∙▪■●-]| {2,}")
#: Merkmal einer Kontaktzeile: Telefonnummer, E-Mail- oder Internetadresse, „Mail:“, Postfach oder Zimmer mit Nummer.
#: Eine Anschrift in derselben Zeile ist die eines Absenders, auch ohne Postleitzahl („Hammer Straße 10 · Tel. 0251
#: 41842-0“, „Venloer Str. 419 Mail: fraktion@stadt-“ mit umbrochener Adresse)
_KONTAKT_RE = re.compile(
    r"\b(?:Tel|Telefon|Telefax|Fax|Fon|Mobil)\b\.?:?[ \t]*\(?\+?\d|[\w.+-]+@[\w-]+(?:\.[\w-]+)+|\bwww\.[\w-]+\.[a-z]|"
    r"\b(?:E-?)?Mail[ \t]*:|\bPostfach[ \t]+\d|\bZimmer[ \t]*(?:Nr\.?[ \t]*)?\d",
    re.IGNORECASE,
)
#: Nur so kurze Zeilen gelten als Kontaktzeile; ein Absatz in einer einzigen Zeile (Text ohne Umbrüche) bleibt stehen
_KONTAKTZEILE_MAX = 200
#: Mindestens ein Wort vor der Hausnummer (der Straßenname); fehlt es, ist die Zahl eine laufende Nummer in einer
#: Tabelle („2⏎25117 Mergelberg Nord“: Zeile 2, Spielplatz 25117), keine Anschrift
_WORT_RE = re.compile(r"[^\W\d_]{3}")
_NICHT_LEER_RE = re.compile(r"\S+")
#: So weit reicht eine Anschrift höchstens vor die Hausnummer zurück: Zeichen und Wörter („Straße des 17. Juni“)
_ANSCHRIFT_MAX = 80
_ANSCHRIFT_WOERTER = 4


def _ohne_kontaktzeilen(text: str) -> str:
    """Kurze Zeilen mit Telefonnummer, E-Mail- oder Internetadresse oder Postfach fallen ganz weg."""
    return "\n".join(
        zeile for zeile in text.split("\n") if len(zeile) > _KONTAKTZEILE_MAX or not _KONTAKT_RE.search(zeile)
    )


def _zeilenanfang(text: str, ende: int) -> tuple[int, bool]:
    """Anfang der Zeile vor ``ende``, höchstens zwei ``_ANSCHRIFT_MAX`` zurück; dazu, ob es der echte Zeilenanfang ist."""
    fenster = max(0, ende - 2 * _ANSCHRIFT_MAX)
    umbruch = text.rfind("\n", fenster, ende)
    return (umbruch + 1, True) if umbruch >= 0 else (fenster, fenster == 0)


def _anschrift_davor(text: str, zeile_anfang: int, ende: int, nummer_re: re.Pattern[str]) -> int | None:
    """
    Anfang einer Anschrift (Straße und Hausnummer), die in ``text[zeile_anfang:ende]`` direkt vor ``ende`` endet: nach
    dem letzten Trenner der Zeile, höchstens ``_ANSCHRIFT_WOERTER`` Wörter und ``_ANSCHRIFT_MAX`` Zeichen vor der
    Hausnummer; der Satz davor bleibt. ``None`` ohne Hausnummer (``nummer_re``) oder ohne Wort davor.
    """
    nummer = nummer_re.search(text, max(zeile_anfang, ende - _ANSCHRIFT_MAX), ende)
    if nummer is None:
        return None
    anfang = max(zeile_anfang, nummer.start() - _ANSCHRIFT_MAX)
    letzter = None
    for treffer in _ANSCHRIFT_TRENNER_RE.finditer(text, anfang, nummer.start()):
        letzter = treffer
    if letzter:
        anfang = letzter.end()
    woerter = [treffer.start() for treffer in _NICHT_LEER_RE.finditer(text, anfang, nummer.start())]
    if len(woerter) > _ANSCHRIFT_WOERTER:
        anfang = woerter[-_ANSCHRIFT_WOERTER]
    return anfang if _WORT_RE.search(text, anfang, nummer.start()) else None


def _vorige_zeile(text: str, zeile_anfang: int) -> tuple[int, int] | None:
    """
    Anfang und Ende der nächsten Zeile mit Buchstaben oder Ziffern über der Zeile ab ``zeile_anfang``; höchstens
    ``_LEERZEILEN_MAX`` leere oder nur aus Zeichen bestehende Zeilen dazwischen („Mauritzstraße 7-8⏎.⏎48143 Münster“).
    ``None`` ohne solche Zeile.
    """
    if zeile_anfang <= 0 or text[zeile_anfang - 1] != "\n":
        return None
    ende = zeile_anfang - 1
    for _ in range(_LEERZEILEN_MAX + 1):
        if ende < 0:
            return None
        anfang, echt = _zeilenanfang(text, ende)
        if _ALNUM_RE.search(text, anfang, ende):
            return anfang, ende
        if not echt or anfang == 0:
            return None
        ende = anfang - 1
    return None


def _naechste_zeile(text: str, zeile_ende: int) -> tuple[int, int] | None:
    """Wie ``_vorige_zeile``, nur unter der Zeile, die bei ``zeile_ende`` endet."""
    anfang = zeile_ende + 1
    for _ in range(_LEERZEILEN_MAX + 1):
        if anfang >= len(text):
            return None
        ende = _zeilenende(text, anfang)
        if _ALNUM_RE.search(text, anfang, ende):
            return anfang, ende
        anfang = ende + 1
    return None


def _in_tabelle(text: str, vorige: tuple[int, int] | None, zeile_ende: int, ort_re: re.Pattern[str] | None) -> bool:
    """
    Beginnt die Zeile darüber oder darunter mit einer fünfstelligen Zahl, aber nicht mit Postleitzahl und eigenem Ort
    (``ort_re``; ohne ihn zählt jede fünfstellige Zahl)? Der Ort mit Bindestrich dahinter zählt nicht als Ort
    („21040 Köln-Kolleg“ in einer Liste von Schulen).
    """
    for zeile in (vorige, _naechste_zeile(text, zeile_ende)):
        if zeile is None:
            continue
        kennziffer = _KENNZIFFER_RE.match(text, zeile[0], zeile[1])
        if kennziffer is None:
            continue
        ort = ort_re.match(text, kennziffer.end(), zeile[1]) if ort_re is not None else None
        if ort is None or text.startswith("-", ort.end()):
            return True
    return False


def _strassen_in_zeile(text: str, anfang: int, ende: int) -> list[tuple[int, int]]:
    """
    Straßen mit Grundwort und Hausnummer in einer kurzen Zeile ``text[anfang:ende]`` (``_STRASSE_MIT_NR_RE``), jeweils
    samt den Wörtern des Namens davor bis zum Spaltentrenner („Venloer Str. 419-421“, „Wiener Platz 2a“).
    """
    if ende - anfang > _BRIEFKOPFZEILE_MAX:
        return []
    bereiche: list[tuple[int, int]] = []
    for treffer in _STRASSE_MIT_NR_RE.finditer(text, anfang, ende):
        start = treffer.start()
        spalte = anfang
        for trenner in _ANSCHRIFT_TRENNER_RE.finditer(text, anfang, start):
            spalte = trenner.end()
        for _ in range(_NAMENSTEILE_MAX):
            wort = _LETZTES_WORT_RE.search(text, spalte, start)
            if wort is None or not _NAMENSTEIL_RE.fullmatch(wort.group(1)):
                break
            start = wort.start(1)
        bereiche.append((start, treffer.end()))
    return bereiche


def _ende_des_eigenen_orts(
    text: str, plz: re.Match[str], zeile_anfang: int, zeile_ende: int, ort_re: re.Pattern[str] | None
) -> int | None:
    """
    Ende von Postleitzahl und eigenem Ort, wenn die Zeile ab ``zeile_anfang`` eine kurze Anschriftenzeile ist, sonst
    ``None``. Der Ort darf aus mehreren Wörtern bestehen („53604 Bad Honnef - Rathausplatz 1“); hinter einem Ort mit
    Bindestrich („Köln-Mülheim“) darf nur ein Stadtteil in Klammern folgen.
    """
    if ort_re is None or len(text[zeile_anfang:zeile_ende].strip()) > _PLZ_ZEILE_MAX:
        return None
    ort = ort_re.match(text, plz.start("ort"), zeile_ende)
    if ort is None:
        return None
    ende = max(plz.end(), ort.end())
    rest_re = _PLZ_ZEILE_REST_NACH_STADTTEIL_RE if text.startswith("-", ort.end()) else _PLZ_ZEILE_REST_RE
    return ende if rest_re.match(text, ende, zeile_ende) is not None else None


def _zeilenende(text: str, position: int) -> int:
    ende = text.find("\n", position)
    return len(text) if ende < 0 else ende


def _ortsnamen_re(orte: Iterable[str]) -> re.Pattern[str] | None:
    """Muster für den Ort hinter der Postleitzahl: einer der Namen als ganzes Wort („Köln“ in „Köln-Mülheim“)."""
    namen = sorted({ort.strip() for ort in orte if ort and ort.strip()}, key=len, reverse=True)
    if not namen:
        return None
    return re.compile(r"(?:" + "|".join(re.escape(name) for name in namen) + r")(?![^\W\d_])", re.IGNORECASE)


def ortsnamen(body: "OParlBody | None") -> tuple[str, ...]:
    """Namen des Orts einer Kommune für Anschriften: „Stadt Köln, kreisfreie Stadt“ → „Köln“, dazu der Anzeigename."""
    from insight_core.services.body_geo_resolver import parse_body_name

    if body is None:
        return ()
    namen = {parse_body_name(body.name or "").base, (body.display_name or "").strip()}
    return tuple(sorted(name for name in namen if len(name) >= 3))


def ohne_anschriften(text: str, orte: Iterable[str] = ()) -> str:
    """
    Text ohne Anschriften von Absendern und Empfängern: Briefkopf, Kontaktblock, Empfängerfeld.

    „Hammer Straße 10, 48153 Münster“ oder „Münsterstraße 7⏎48167 Münster“ ist eine Postanschrift (Geschäftsstelle
    einer Fraktion, Wohnung der Unterzeichnenden, Bezirksverwaltung), nicht der Ort, um den es im Vorgang geht. Die
    Straße davor fällt samt Hausnummer, Postleitzahl und Ort weg, auch über Leerzeilen hinweg; nennt der Text dieselbe
    Straße an anderer Stelle ohne Postleitzahl, wird sie dort weiter gefunden. Kurze Zeilen mit Telefonnummer, E-Mail-
    oder Internetadresse, „Mail:“, Postfach oder Zimmer fallen ganz weg, auch ohne Postleitzahl. Der Titel läuft nicht
    hier durch.

    ``orte`` sind die Namen des eigenen Orts (``ortsnamen``). Beginnt eine kurze Zeile mit Postleitzahl und einem davon
    („50996 Köln“), ist sie sicher Teil einer Anschrift: Dann fallen Straßen mit Hausnummer auch mitten in der Zeile
    darüber weg (zweispaltiger Briefkopf „Hauptstraße 85 Hist. Rathaus⏎50996 Köln 50667 Köln“) und hinter dem Ort
    („51065 Köln - Wiener Platz 2a“). Bei anderen Orten nicht: Tabellen beginnen Zeilen oft mit fünfstelligen
    Kennziffern („21073 Marienschule (KGS); GGS Altonaer Str. 32“).
    """
    if not text:
        return ""
    text = _ohne_kontaktzeilen(text.replace("\r\n", "\n").replace("\r", "\n"))
    if not any(zeichen.isdigit() for zeichen in text):
        return text
    ort_re = _ortsnamen_re(orte)
    weg: list[tuple[int, int]] = []
    for plz in _PLZ_ORT_RE.finditer(text):
        zeile_anfang, umbruch_davor = _zeilenanfang(text, plz.start())
        if text[zeile_anfang : plz.start()].strip():
            # „Straße 10, 48153 Münster“ in einer Zeile
            anfang = _anschrift_davor(text, zeile_anfang, plz.start(), _NR_VOR_PLZ_RE)
            if anfang is not None:
                weg.append((anfang, plz.end()))
            continue
        if not umbruch_davor:
            continue
        # Postleitzahl am Zeilenanfang: Briefkopf, Empfängerfeld oder Kontaktblock, außer in einer Tabelle mit
        # fünfstelligen Kennziffern. In einer kurzen Anschriftenzeile mit dem eigenen Ort zählen auch Straßen dahinter
        # („51065 Köln - Wiener Platz 2a“) und überall in der Zeile darüber (zweispaltiger Briefkopf „Hauptstraße 85
        # Hist. Rathaus⏎50996 Köln 50667 Köln“)
        zeile_ende = _zeilenende(text, plz.end())
        vorige = _vorige_zeile(text, zeile_anfang)
        if _in_tabelle(text, vorige, zeile_ende, ort_re):
            continue
        ort_ende = _ende_des_eigenen_orts(text, plz, zeile_anfang, zeile_ende, ort_re)
        anschriftzeile = ort_ende is not None
        if ort_ende is not None:
            weg.extend(_strassen_in_zeile(text, ort_ende, zeile_ende))
        if vorige is None:
            continue
        # „Straße 10“ am Ende der (nicht leeren) Zeile über „48153 Münster“
        anfang = _anschrift_davor(text, vorige[0], vorige[1], _NR_ZEILENENDE_RE)
        if anfang is not None:
            weg.append((anfang, plz.end()))
        if anschriftzeile:
            weg.extend(_strassen_in_zeile(text, *vorige))
            # Eine Zeile höher, wenn sie kurz ist wie eine Anschriftenzeile („Industriestr. 161⏎Haus 1 Hist. Rathaus⏎
            # 50999 Köln 50667 Köln“)
            hoeher = _vorige_zeile(text, vorige[0])
            if hoeher is not None and len(text[hoeher[0] : hoeher[1]].strip()) <= _PLZ_ZEILE_MAX:
                weg.extend(_strassen_in_zeile(text, *hoeher))
    if not weg:
        return text
    weg.sort()
    teile: list[str] = []
    bisher = 0
    for anfang, ende in weg:
        if anfang < bisher:
            anfang = bisher
        teile.append(text[bisher:anfang])
        bisher = max(bisher, ende)
    teile.append(text[bisher:])
    return "\n".join(teile)


def collect_paper_text(paper) -> str:
    """
    Text für die Verortung: Titel und Hauptteil des Hauptdokuments.

    Nennt die Quelle ein Hauptdokument (OParl ``mainFile``), zählt nur dessen Text bis zur Überschrift „Anlagen“;
    Anlagen nennen oft Adressen anderer Stellen oder Listen (Issue #1269). Ohne Angabe zum Hauptdokument bleibt es bei
    allen Dokumenten mit erkanntem Text. Anschriften mit Postleitzahl (Briefkopf, Absender, Empfänger) fallen weg
    (``ohne_anschriften``, mit dem Ort der Kommune), der Titel bleibt vollständig.
    """
    texts = []
    orte = ortsnamen(paper.body)
    # Nur Anlagen, die weder zurückgenommen noch in der Quelle gesperrt sind: Ihr Text bleibt im Bestand, darf
    # aber keine öffentlichen Orte mehr liefern (dieselbe Auswahl wie die Zusammenfassung)
    files = paper.files.filter(
        text_extraction_status="completed",
        text_content__isnull=False,
        deleted=False,
        source_missing_since__isnull=True,
    ).exclude(text_content="")
    haupt = _hauptdokument_kennung(paper)
    if haupt:
        files = files.filter(external_id=haupt)

    for f in files:
        if f.text_content:
            texts.append(ohne_anschriften(hauptteil(f.text_content) if haupt else f.text_content, orte))

    combined = "\n\n".join(texts)

    # Also include paper name for context
    if paper.name:
        combined = f"{paper.name}\n\n{combined}"

    return combined.strip()


# =============================================================================
# Gazetteer-Matching (Pass 1, bevorzugt)
# =============================================================================


def _street_hit_to_location(hit: dict, *, adresspunkt: bool = True, fundstelle: str = "") -> dict:
    """
    Wandelt einen Gazetteer-Treffer in einen locations-Eintrag um. ``adresspunkt=False`` (Privatanschriften, #1269):
    Name ohne Hausnummer und Herkunft „Straße“, auch wenn der Text eine Hausnummer nennt.
    """
    mit_nummer = bool(hit.get("house_number")) and adresspunkt
    source = "address_match" if mit_nummer else "street_match"
    name = hit["name"]
    if mit_nummer:
        name = f"{name} {hit['house_number']}"
    entry = {
        "lat": round(float(hit["lat"]), 7),
        "lon": round(float(hit["lon"]), 7),
        "name": name,
        "source": source,
        "confidence": CONFIDENCE[source],
    }
    if fundstelle:
        entry["fundstelle"] = fundstelle
    return entry


def _im_titel(normalized: str, titel: str) -> bool:
    """Steht der (normalisierte) Straßenname als ganzes Wort im Titel?"""
    from insight_core.services.gazetteer import normalize_street_name

    if not normalized or not titel:
        return False
    muster = r"(?<![a-zäöü0-9])" + re.escape(normalized) + r"(?![a-zäöü])"
    return re.search(muster, normalize_street_name(titel)) is not None


def _collect_street_hit(street_hits: dict, hit: dict) -> None:
    """Sammelt Treffer pro Straße; Vorkommen mit Hausnummer haben Vorrang."""
    key = hit["normalized"]
    existing = street_hits.get(key)
    if existing is None or (hit.get("house_number") and not existing.get("house_number")):
        street_hits[key] = hit


def _is_person_false_positive(hit: dict, person_names: set[str]) -> bool:
    """
    MST-Trick: Ein Straßenname, der auch der Name einer Person des Bodys ist,
    zählt nur mit Hausnummer oder eindeutigem Straßen-Suffix (z.B. "-straße").
    """
    from insight_core.services.gazetteer import has_street_suffix

    if hit.get("house_number"):
        return False
    if has_street_suffix(hit["normalized"]):
        return False
    return hit["normalized"] in person_names


def _nur_als_einrichtung(normalized: str, normalisierter_text: str) -> bool:
    """
    Steht ein Straßenname aus einem Wort ohne Straßen-Grundwort („Kinderhaus“) im Text nur als Teil eines Einrichtungs-
    oder Stadtteilnamens („Schulzentrum Kinderhaus“, „Grundschule Kinderhaus-West“, „in Kinderhaus“)? Dann ist die
    Einrichtung oder der Stadtteil gemeint, nicht die Straße gleichen Namens. Eine Himmelsrichtung dahinter allein
    reicht nicht: „Spielplatz Mergelberg-Nord“ liegt meist an der Straße Mergelberg.
    """
    from insight_core.services.gazetteer import has_street_suffix

    if " " in normalized or has_street_suffix(normalized):
        return False
    muster = re.compile(r"(?<![a-zäöü0-9])" + re.escape(normalized) + r"(?![a-zäöü])")
    gefunden = False
    for treffer in muster.finditer(normalisierter_text):
        gefunden = True
        davor = normalisierter_text[max(0, treffer.start() - 40) : treffer.start()].split()
        wort = re.sub(r"[^a-zäöü]", "", davor[-1]) if davor else ""
        if not _EINRICHTUNG_DAVOR_RE.search(wort):
            return False
    return gefunden


def extract_with_gazetteer(
    text: str, gazetteer, person_names: set[str], *, adresspunkte: bool = True, titel: str = ""
) -> list[dict]:
    """
    Pass 1 mit Straßenverzeichnis: Regex-Kandidaten + direkte Volltextsuche,
    beides validiert gegen den Gazetteer. Geometrie kommt lokal aus OSM.

    ``adresspunkte=False`` (Privatanschriften, #1269) verfeinert nie auf den Adresspunkt. ``titel`` bestimmt die
    Fundstelle je Ort (im Titel oder im Dokument). Gattungsnamen („Markt“) zählen nur mit Hausnummer, ebenso Namen, die
    nur als Teil eines Einrichtungs- oder Stadtteilnamens vorkommen („Schulzentrum Kinderhaus“).

    Returns:
        Liste von locations-Einträgen (lat, lon, name, source, confidence, fundstelle).
    """
    from insight_core.services.gazetteer import normalize_street_name

    street_hits: dict[str, dict] = {}

    # a) Regex-Kandidaten gegen das Straßenverzeichnis validieren
    for candidate in extract_with_regex(text):
        raw = candidate.get("normalized") or candidate.get("raw", "")
        hit = gazetteer.lookup(raw)
        if hit:
            _collect_street_hit(street_hits, hit)

    # b) Direkte Gazetteer-Suche im Volltext (findet auch Schreibvarianten,
    #    die das Regex nicht abdeckt)
    for hit in gazetteer.find_in_text(text):
        _collect_street_hit(street_hits, hit)

    # c) Personen-False-Positives, Gattungsnamen und Einrichtungs- oder Stadtteilnamen ohne Hausnummer ausschließen,
    #    Hausnummern auf Adresspunkte verfeinern (nicht bei Privatanschriften)
    normalisierter_text = normalize_street_name(text)
    return [
        _street_hit_to_location(
            gazetteer.refine(hit) if adresspunkte else hit,
            adresspunkt=adresspunkte,
            fundstelle=FUNDSTELLE_TITEL if _im_titel(hit["normalized"], titel) else FUNDSTELLE_DOKUMENT,
        )
        for hit in street_hits.values()
        if not _is_person_false_positive(hit, person_names)
        and not (
            not hit.get("house_number")
            and (hit["normalized"] in GATTUNGSNAMEN or _nur_als_einrichtung(hit["normalized"], normalisierter_text))
        )
    ]


# =============================================================================
# Haupt-Pipeline
# =============================================================================


def process_paper_georef(paper, mode: str = "all") -> dict:
    """
    Extract and geocode location references from a paper.

    Args:
        paper: OParlPaper instance (with body relation)
        mode: "regex" | "ai" | "all"

    Returns:
        Dict with status, locations, method, error
    """
    from insight_core.services import ortsschutz
    from insight_core.services.gazetteer import StreetGazetteer, get_person_name_set

    # 0. Sammellisten, Wirtschaftspläne, Jahresabschlüsse: kein gemeinsamer Ort (Issue #1269)
    if titel_ohne_ort(paper.name):
        return {"status": "no_locations", "locations": [], "method": "none", "reason": "Titel ohne Ortsbezug"}

    # 1. Text: Titel und Hauptteil des Hauptdokuments. Eingaben aus der Einwohnerschaft nur aus dem Titel, denn im
    #    Volltext steht meist die Anschrift der Einreichenden; Privatanschriften nie als Adresspunkt (Issue #1269)
    schutz = ortsschutz.grund(paper)
    adresspunkte = not schutz
    text = (paper.name or "").strip() if schutz == ortsschutz.EINWOHNERSCHAFT else collect_paper_text(paper)
    if not text:
        return {"status": "skipped", "reason": "Kein Text verfügbar"}
    titel = paper.name or ""

    body = paper.body
    gazetteer = StreetGazetteer(body) if body else None

    geocoded: list[dict] = []
    method = "none"

    # 2. Pass 1: Regex + Gazetteer (Volltext, lokal) bzw. Legacy-Photon-Pfad
    if mode in ("regex", "all"):
        if gazetteer:
            person_names = get_person_name_set(body)
            geocoded = extract_with_gazetteer(text, gazetteer, person_names, adresspunkte=adresspunkte, titel=titel)
            if geocoded:
                method = "gazetteer"
        else:
            # Legacy-Fallback ohne Straßenverzeichnis: externes Geocoding,
            # gekappt (Text + Anzahl Calls), Ergebnis per BBox validiert.
            text_capped = text[:GEOREF_TEXT_MAX_CHARS]
            candidates = extract_with_regex(text_capped)
            for loc in candidates[:MAX_LEGACY_GEOCODES]:
                address = loc.get("normalized") or loc.get("raw", "")
                if not address:
                    continue
                _, house_number = _split_house_number(address)
                if not adresspunkte:
                    # Privatanschrift: nur die Straße geokodieren (#1269)
                    address, house_number = ortsschutz.ort_ohne_hausnummer(address), None
                result = geocode_fallback(address, body, adresspunkte=adresspunkte)
                if result and is_within_body(result["lat"], result["lon"], body):
                    source = "address_match" if house_number else "street_match"
                    result["source"] = source
                    result["confidence"] = CONFIDENCE[source]
                    im_titel = address.lower() in titel.lower()
                    result["fundstelle"] = FUNDSTELLE_TITEL if im_titel else FUNDSTELLE_DOKUMENT
                    geocoded.append(result)
            if geocoded:
                method = "regex"

    # 3. Pass 2 (KI) — nur wenn Pass 1 nichts gefunden hat (gekappter Text)
    if not geocoded and mode in ("ai", "all"):
        body_name = body.name if body else ""
        text_capped = text[:GEOREF_TEXT_MAX_CHARS]
        ai_candidates = extract_locations_with_ai(text_capped, body_name)
        for loc in ai_candidates:
            address = loc.get("normalized") or loc.get("raw", "")
            if not address:
                continue
            if not adresspunkte:
                # Privatanschrift: nur die Straße (#1269)
                address = ortsschutz.ort_ohne_hausnummer(address)

            # Straßen-Kandidaten zuerst lokal im Gazetteer auflösen
            if gazetteer:
                hit = gazetteer.lookup(address)
                if hit:
                    geocoded.append(
                        _street_hit_to_location(
                            gazetteer.refine(hit) if adresspunkte else hit,
                            adresspunkt=adresspunkte,
                            fundstelle=FUNDSTELLE_KI,
                        )
                    )
                    continue

            # POIs/sonstige Orte: Photon/Nominatim-Fallback mit BBox-Check; bei Privatanschriften nur die Straße
            result = geocode_fallback(address, body, adresspunkte=adresspunkte)
            if result and is_within_body(result["lat"], result["lon"], body):
                result["source"] = "ai"
                result["confidence"] = CONFIDENCE["ai"]
                result["fundstelle"] = FUNDSTELLE_KI
                geocoded.append(result)
        if geocoded:
            method = "ai" if method == "none" else f"{method}+ai"

    # 4. Deduplicate
    locations = deduplicate_locations(geocoded)

    if locations:
        return {
            "status": "completed",
            "locations": locations,
            "method": method,
        }
    if mode == "regex":
        return {"status": "ai_needed", "locations": [], "method": method}
    return {"status": "no_locations", "locations": [], "method": method}


def _split_house_number(address: str) -> tuple[str, str | None]:
    from insight_core.services.gazetteer import strip_house_number

    return strip_house_number(address)


# Verortungen, die ein neuer Georef-Lauf nicht ersetzt: offizielle OParl-Orte, manuelle Einträge, der Punkt im
# amtlichen Umring eines Bebauungsplans (sync_plan_boundaries, #598) und von der KI-Prüfung ergänzte Orte (#1222)
PRESERVED_SOURCES = ("oparl", "manual", "plan_boundary", "ai_check")


def update_paper_georef(paper, result: dict) -> None:
    """
    Update a paper's georef fields based on pipeline result.

    Einträge mit source "oparl" (offizielle OParl-Locations), "manual" oder
    "plan_boundary" (Punkt im amtlichen Umring eines Bebauungsplans, #598)
    bleiben bei Re-Runs erhalten und haben Vorrang bei der Deduplizierung.

    Args:
        paper: OParlPaper instance
        result: Dict from process_paper_georef()
    """
    paper.georef_status = result["status"]
    paper.georef_method = result.get("method")
    paper.georef_error = result.get("error") or result.get("reason")
    paper.georef_extracted_at = timezone.now()

    update_fields = [
        "georef_status",
        "georef_method",
        "georef_error",
        "georef_extracted_at",
        "updated_at",
    ]

    existing = paper.locations if isinstance(paper.locations, list) else []
    preserved = [
        loc
        for loc in existing
        if isinstance(loc, dict)
        and loc.get("source") in PRESERVED_SOURCES
        and loc.get("lat") is not None
        and loc.get("lon") is not None
    ]

    extracted = result.get("locations", [])
    # Höchste Priorität zuerst: oparl/manual/plan_boundary gewinnen bei Dedup (<50m)
    merged = deduplicate_locations(preserved + extracted)

    paper.locations = merged or None
    update_fields.append("locations")

    paper.save(update_fields=update_fields)

    # Tabelle PaperLocation nachziehen (Umkreissuche, Admin-Korrektur). Entfernte
    # Verortungen bleiben gesperrt und fallen dabei auch aus dem JSON heraus.
    from insight_core.services.paper_locations import sync_paper_locations

    sync_paper_locations(paper)
