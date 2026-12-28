# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Stadtteile über Flächen (Issue #940, Suche Stufe 2, „Ortsband über Flächen“).

Bisher kannte die Suche Stadtteile nur über Namen (Titel, Bezirksgremium; ``search_zusatz.orte_aus``). Mit den
Flächen aus OpenStreetMap (``Stadtteilflaeche``, ``import_stadtteile``) gehört ein Vorgang auch dann zu einem
Stadtteil, wenn einer seiner Orte (``PaperLocation``) in dessen Fläche liegt, der Titel den Stadtteil aber nicht nennt.

- ``flaechen_aus_overpass``: Flächen aus einer Overpass-Antwort (``out geom``); Wege einer Relation werden zu
  geschlossenen Ringen zusammengesetzt, innere Ringe den äußeren zugeordnet. Unvollständige Ringe entfallen.
- ``flaechen_der_kommune``: die Flächen einer Kommune, je Prozess ``CACHE_SEKUNDEN`` zwischengespeichert.
- ``stadtteile_der_vorgaenge``: Stadtteile je Vorgang aus seinen sichtbaren Orten, eine Abfrage für alle. Vorgänge mit
  ``SAMMEL_ORTE`` oder mehr Orten (stadtweite Berichte) bekommen keine: Sie stünden sonst in jedem Stadtteil.
- ``erkenne_stadtteil``: ein Stadtteil, dessen Name als ganze Wörter in der Anfrage steht, nur wenn eindeutig.

Wirksam nur mit der Abbildung 3 des Suchindex (Feld ``orte``) bzw. im Ortsband mit ``INSIGHT_SEARCH_ORTSBAND_FLAECHEN``.
Keine externen Dienste zur Laufzeit: Die Flächen lädt nur der Befehl.
"""

from __future__ import annotations

import time
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from insight_search.komposita import falte

from . import polygon_geometry as geo

#: Ab so vielen Orten gilt ein Vorgang als Sammelvorlage (wie ``search_places.SAMMEL_ORTE``)
SAMMEL_ORTE: Final = 20
#: Mindestlänge eines Namens für die Erkennung in der Anfrage (gefaltet)
MIN_NAME: Final = 4
#: Längste Folge von Wörtern, in der ein Stadtteil in der Anfrage stehen kann
_MAX_WOERTER: Final = 4
#: Namen, die allein keinen Stadtteil meinen („Radweg Nord“), auch wenn ein Bezirk so heißt (gefaltet)
_ALLGEMEIN: Final = frozenset({"mitte", "nord", "norden", "sud", "suden", "ost", "osten", "west", "westen", "zentrum"})
#: So lange gelten die Flächen einer Kommune im Prozess als bekannt (Sekunden)
CACHE_SEKUNDEN: Final = 600.0
#: Höchstens so viele Punkte je Ring gehen an die Karte im Ortsband
KARTE_PUNKTE: Final = 400

_cache: dict[str, tuple[float, list[Flaeche]]] = {}


@dataclass(frozen=True)
class Flaeche:
    """Eine Stadtteilfläche mit geprüfter Geometrie (``polygon_geometry``) und Box."""

    id: int
    name: str
    polygons: list[geo.Polygon]
    box: tuple[float, float, float, float]  # Süd, Nord, West, Ost
    mitte: tuple[float, float]  # Breite, Länge
    #: Verwaltungsebene in OpenStreetMap: 9 meist Stadtbezirk, 10 Stadtteil; ohne Angabe ein Wohnplatz
    ebene: int | None = None

    def enthaelt(self, lat: float, lon: float) -> bool:
        sued, nord, west, ost = self.box
        return sued <= lat <= nord and west <= lon <= ost and geo.contains(self.polygons, lon, lat)


# --- Overpass --------------------------------------------------------------------------------------------------------


def _punkte(geometrie: Any) -> list[geo.Point]:
    return [
        (float(p["lon"]), float(p["lat"])) for p in geometrie or [] if isinstance(p, dict) and "lat" in p and "lon" in p
    ]


def ringe_zusammensetzen(wege: list[list[geo.Point]]) -> list[geo.Ring]:
    """Wege (Punktlisten) zu geschlossenen Ringen verbinden; was sich nicht schließt, entfällt."""
    offen = [list(weg) for weg in wege if len(weg) >= 2]
    ringe: list[geo.Ring] = []
    while offen:
        ring = offen.pop(0)
        while ring[0] != ring[-1]:
            ende = ring[-1]
            for nummer, weg in enumerate(offen):
                if weg[0] == ende:
                    ring.extend(weg[1:])
                elif weg[-1] == ende:
                    ring.extend(reversed(weg[:-1]))
                else:
                    continue
                offen.pop(nummer)
                break
            else:
                break  # nicht geschlossen: unvollständige Relation (Teil außerhalb der Antwort)
        if ring[0] == ring[-1] and len(ring) >= 4:
            ringe.append(ring)
    return ringe


def _relation_geojson(element: Mapping[str, Any]) -> dict[str, Any] | None:
    aussen: list[list[geo.Point]] = []
    innen: list[list[geo.Point]] = []
    for mitglied in element.get("members") or []:
        if not isinstance(mitglied, dict) or mitglied.get("type") != "way":
            continue
        punkte = _punkte(mitglied.get("geometry"))
        (innen if mitglied.get("role") == "inner" else aussen).append(punkte)
    polygone: list[list[geo.Ring]] = [[ring] for ring in ringe_zusammensetzen(aussen)]
    if not polygone:
        return None
    for loch in ringe_zusammensetzen(innen):
        lon, lat = loch[0]
        for polygon in polygone:
            if geo.polygon_contains(polygon, lon, lat):
                polygon.append(loch)
                break
    if len(polygone) == 1:
        return {"type": "Polygon", "coordinates": [[list(p) for p in ring] for ring in polygone[0]]}
    return {"type": "MultiPolygon", "coordinates": [[[list(p) for p in ring] for ring in poly] for poly in polygone]}


def flaechen_aus_overpass(elemente: Iterable[Mapping[str, Any]], kommune: str = "") -> list[dict[str, Any]]:
    """
    Felder für ``Stadtteilflaeche`` aus einer Overpass-Antwort (Relationen und geschlossene Wege mit ``out geom``).
    Flächen ohne Namen, mit dem Namen der Kommune selbst oder mit ungültiger Geometrie entfallen.
    """
    eigen = falte(kommune) if kommune else ""
    ergebnis: list[dict[str, Any]] = []
    for element in elemente:
        tags = element.get("tags") or {}
        name = str(tags.get("name") or "").strip()
        if not name or (eigen and falte(name) == eigen):
            continue
        art = element.get("type")
        if art == "relation":
            geometrie = _relation_geojson(element)
        elif art == "way":
            ring = _punkte(element.get("geometry"))
            geometrie = {"type": "Polygon", "coordinates": [[list(p) for p in ring]]} if len(ring) >= 4 else None
        else:
            continue
        if geometrie is None:
            continue
        try:
            polygone = geo.polygons_from_geojson(geometrie)
        except geo.GeometryError:
            continue
        sued, nord, west, ost = geo.bounding_box(polygone)
        lon, lat = geo.representative_point(polygone)
        try:
            ebene: int | None = int(str(tags.get("admin_level") or ""))
        except ValueError:
            ebene = None
        ergebnis.append(
            {
                "osm_type": art,
                "osm_id": int(element["id"]),
                "name": name[:255],
                "admin_level": ebene,
                "art": str(tags.get("place") or "")[:32],
                "geometry": geo.to_geojson(polygone),
                "min_lat": sued,
                "max_lat": nord,
                "min_lon": west,
                "max_lon": ost,
                "center_lat": lat,
                "center_lon": lon,
            }
        )
    return ergebnis


# --- Flächen einer Kommune -------------------------------------------------------------------------------------------


def flaechen_der_kommune(body_id: Any) -> list[Flaeche]:
    """Flächen der Kommune mit geprüfter Geometrie; je Prozess ``CACHE_SEKUNDEN`` zwischengespeichert."""
    from insight_core.models import Stadtteilflaeche

    schluessel = str(body_id)
    jetzt = time.monotonic()
    gemerkt = _cache.get(schluessel)
    if gemerkt is not None and jetzt - gemerkt[0] < CACHE_SEKUNDEN:
        return gemerkt[1]
    flaechen: list[Flaeche] = []
    for zeile in Stadtteilflaeche.objects.filter(body_id=body_id).order_by("name", "pk"):
        try:
            polygone = geo.polygons_from_geojson(zeile.geometry)
        except geo.GeometryError:
            continue
        flaechen.append(
            Flaeche(
                id=zeile.pk,
                name=zeile.name,
                polygons=polygone,
                box=(zeile.min_lat, zeile.max_lat, zeile.min_lon, zeile.max_lon),
                mitte=(zeile.center_lat, zeile.center_lon),
                ebene=zeile.admin_level,
            )
        )
    _cache[schluessel] = (jetzt, flaechen)
    return flaechen


def hat_flaechen(body_id: Any) -> bool:
    """
    Hat die Kommune Stadtteilflächen? Ein leerer Zwischenspeicher gilt nicht: Nach einem Import in einem anderen
    Prozess fragt die Datenbank nach (eine Abfrage über den Index der Kommune), sonst fehlte bis zu zehn Minuten das
    Ereignis ``ris.paper.located``.
    """
    from insight_core.models import Stadtteilflaeche

    if flaechen_der_kommune(body_id):
        return True
    return Stadtteilflaeche.objects.filter(body_id=body_id).exists()


def cache_leeren() -> None:
    """Zwischenspeicher verwerfen (nach dem Import; in Tests)."""
    _cache.clear()


def stadtteile_der_vorgaenge(vorgaenge: Iterable[tuple[Any, Any]]) -> dict[uuid.UUID, list[str]]:
    """
    Stadtteile je Vorgang aus (Kennung, Kommune): Namen der Flächen, in denen ein sichtbarer Ort des Vorgangs liegt.
    Eine Abfrage für alle; Vorgänge ohne Flächen in ihrer Kommune und Sammelvorlagen (``SAMMEL_ORTE``) bleiben leer.
    """
    from insight_core.models import PaperLocation

    kommune_je_vorgang = {kennung: kommune for kennung, kommune in vorgaenge if kennung is not None and kommune}
    mit_flaechen = {kommune for kommune in set(kommune_je_vorgang.values()) if hat_flaechen(kommune)}
    gesucht = [kennung for kennung, kommune in kommune_je_vorgang.items() if kommune in mit_flaechen]
    ergebnis: dict[uuid.UUID, list[str]] = {kennung: [] for kennung in kommune_je_vorgang}
    if not gesucht:
        return ergebnis
    punkte: dict[Any, list[tuple[float, float]]] = defaultdict(list)
    for vorgang, lat, lon in (
        PaperLocation.objects.filter(paper_id__in=gesucht)
        .exclude(status__in=PaperLocation.STATUS_UNSICHTBAR)
        .values_list("paper_id", "latitude", "longitude")
    ):
        punkte[vorgang].append((float(lat), float(lon)))
    for vorgang, orte in punkte.items():
        if len(orte) >= SAMMEL_ORTE:
            continue
        flaechen = flaechen_der_kommune(kommune_je_vorgang[vorgang])
        namen = {f.name for f in flaechen if any(f.enthaelt(lat, lon) for lat, lon in orte)}
        ergebnis[vorgang] = sorted(namen)
    return ergebnis


# --- Anfrage ---------------------------------------------------------------------------------------------------------


def erkenne_stadtteil(body_id: Any, anfrage: str) -> list[Flaeche]:
    """
    Flächen des Stadtteils, dessen Name als ganze Wörter in der Anfrage steht (gefaltet, mindestens ``MIN_NAME``
    Zeichen, kein Allgemeinwort wie „Nord“). Mehrere Flächen gleichen Namens (Stadtteil und Ortsteil) gehören zusammen; nennt die Anfrage zwei
    verschiedene Stadtteile, ist sie nicht eindeutig: leer.
    """
    flaechen = flaechen_der_kommune(body_id)
    if not flaechen or not anfrage:
        return []
    woerter = [falte(w) for w in anfrage.replace("-", " ").replace("/", " ").split()]
    folgen = {
        "".join(woerter[anfang : anfang + laenge])
        for laenge in range(1, _MAX_WOERTER + 1)
        for anfang in range(len(woerter) - laenge + 1)
    }
    je_name: dict[str, list[Flaeche]] = defaultdict(list)
    for flaeche in flaechen:
        gefaltet = falte(flaeche.name)
        if len(gefaltet) >= MIN_NAME and gefaltet not in _ALLGEMEIN and gefaltet in folgen:
            je_name[gefaltet].append(flaeche)
    # Ein längerer Name schließt einen darin enthaltenen kürzeren aus („Hiltrup-Ost“ vor „Hiltrup“)
    namen = [n for n in je_name if not any(n != m and n in m for m in je_name)]
    return je_name[namen[0]] if len(namen) == 1 else []


def karte(flaechen: Iterable[Flaeche]) -> dict[str, Any]:
    """Außenringe als GeoJSON-``MultiPolygon`` für die Karte im Ortsband, je Ring höchstens rund ``KARTE_PUNKTE``
    Punkte (jeder n-te; für die Anzeige genügt das, die Zuordnung rechnet mit der vollen Fläche)."""
    polygone: list[list[list[list[float]]]] = []
    for flaeche in flaechen:
        for polygon in flaeche.polygons:
            ring = polygon[0]
            schritt = max(1, -(-len(ring) // KARTE_PUNKTE))
            auswahl = ring[::schritt]
            if auswahl[-1] != ring[-1]:
                auswahl.append(ring[-1])
            if len(auswahl) >= 4:
                polygone.append([[[round(lon, 5), round(lat, 5)] for lon, lat in auswahl]])
    return {"type": "MultiPolygon", "coordinates": polygone}
