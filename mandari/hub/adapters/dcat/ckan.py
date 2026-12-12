# SPDX-License-Identifier: AGPL-3.0-or-later
"""
CKAN-kompatible Lese-Endpunkte über den Katalog des Aggregators (Issue #104, ``docs/DCAT_KATALOG.md``).

Viele Werkzeuge im Open-Data-Umfeld sprechen die Action-API von CKAN statt DCAT. Diese Endpunkte sind eine zweite
Darstellung desselben Katalogs (``aggregator.angebote``), keine eigene Schnittstelle: dieselben Datensätze, dieselben
Kennungen, dieselben Regeln (Lizenz, Veröffentlichungsstand, keine Personendaten, ``DCAT_ENABLED``).

Adressen unter ``/data/ckan/``: ``api/3/action/<aktion>`` und ``api/action/<aktion>``, ``GET`` mit Parametern in der
Abfrage oder ``POST`` mit JSON (wie ``ckanapi``). Nur lesende Aktionen:

- ``package_list``, ``package_show``, ``package_search`` (``q``, ``fq``, ``rows``, ``start``, ``sort``,
  ``facet.field``, ``facet.limit``)
- ``organization_list``, ``organization_show``
- ``resource_show``
- ``status_show``, ``help_show``

**Abbildung:** Ein Datensatz (``dcat:Dataset``) ist ein Paket, eine Distribution eine Ressource, die Kommune
(Urheber der Daten) die Organisation. Herausgeber ist wie im Katalog der Betreiber (``maintainer`` und ``extras``).
Paket- und Ressourcenkennung sind ``uuid5`` aus der Kennung im Katalog (``NAMESPACE_URL``); der Name eines Pakets ist
``<Organisation>-<Datensatz>`` (etwa ``muenster-sitzungen``), der Name der Organisation der Kurzname der Kommune im
Bürgerportal, ohne ihn ihre Kennung. ``license_id`` ist die Adresse aus der Lizenzliste von DCAT-AP.de (wie bei
GovData).

Antworten haben die Hülle von CKAN (``help``, ``success``, ``result`` bzw. ``error`` mit ``__type``); Fehler mit
``404`` (nicht gefunden, ausgeschaltet), ``400`` (unbekannte Aktion, ungültige Angabe) und ``429``. Der fertige
Bestand liegt ``DCAT_CACHE_SECONDS`` lang im Cache, der Schlüssel enthält den Veröffentlichungsstand.
"""

from __future__ import annotations

import json
import re
import uuid
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

from django.core.cache import cache
from django.http import HttpRequest, HttpResponse, HttpResponseBase
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from apps.common.api.conditional import conditional
from hub.adapters.dcat import adressen, aggregator, http, katalog, vokabular
from hub.adapters.dcat.katalog import Angebot, Datensatz, Distribution
from hub.api.http import is_rate_limited, json_response

#: Version des Cache-Schlüssels; steigt, wenn sich die Ausgabe für dieselben Daten ändert
CACHE_VERSION: Final = 1
#: Fassung der Action-API, der die Antworten folgen
CKAN_VERSION: Final = "2.10.0"
#: Vorgabe und Höchstwert von ``rows`` (``package_search``) bzw. ``limit`` (Listen)
ROWS_VORGABE: Final = 10
ROWS_HOECHSTENS: Final = 1000
#: Felder, nach denen ``package_search`` filtern (``fq``) und Facetten bilden kann
FACETTEN: Final = ("organization", "tags", "res_format", "license_id")
_FILTERFELDER: Final = (*FACETTEN, "owner_org", "name", "id", "metadata_modified", "metadata_created")
#: Grenzen der Angaben (Schutz vor teuren Anfragen): Zeichen je Text, Teile je ``q``/``fq``/Liste, Rumpf in Bytes
_TEXT_LAENGE: Final = 2000
_TEILE_HOECHSTENS: Final = 20
_RUMPF_HOECHSTENS: Final = 64 * 1024
_ZAHL_STELLEN: Final = 12
#: Sortierfelder von ``package_search`` (``score`` hat keine Wirkung: Treffer sind ungewichtet); ``id`` braucht der
#: Harvester von CKAN (``sort=id asc``)
_SORTIERUNG: Final = {
    "id": "id",
    "name": "name",
    "title_string": "title",
    "title": "title",
    "metadata_modified": "metadata_modified",
    "metadata_created": "metadata_created",
}

_IANA: Final = "https://www.iana.org/assignments/media-types/"
#: Zeichen, die CKAN in Schlagworten nicht annimmt (``tag_name_validator``)
_NICHT_IM_SCHLAGWORT: Final = re.compile(r"[^\w \-.]")
_HILFE: Final = {
    "package_list": "Namen aller Pakete (Datensätze); limit, offset.",
    "package_show": "Ein Paket mit Ressourcen; id: Kennung oder Name.",
    "package_search": (
        "Pakete suchen; q (Wörter, alle müssen vorkommen, auch feld:wert), fq (feld:wert, mit - verneint, A OR B, "
        "auch metadata_modified:[von TO bis]), rows, start, sort, facet.field, facet.limit."
    ),
    "organization_list": "Organisationen (Kommunen); all_fields, sort, limit, offset.",
    "organization_show": "Eine Organisation; id: Kennung oder Name; include_datasets.",
    "resource_show": "Eine Ressource (Distribution); id: Kennung.",
    "status_show": "Fassung der Action-API und Angaben zur Installation.",
    "help_show": "Kurzbeschreibung einer Aktion; name: Aktion.",
}


class AbsageError(Exception):
    """Fehler einer Aktion als Antwort von CKAN: Status, ``__type`` und Inhalt des Fehlerobjekts."""

    def __init__(self, status: int, art: str, **inhalt: Any) -> None:
        super().__init__(art)
        self.status = status
        self.art = art
        self.inhalt = inhalt


def _nicht_gefunden(was: str) -> AbsageError:
    return AbsageError(404, "Not Found Error", message=f"{was} nicht gefunden.")


def _ungueltig(feld: str, text: str) -> AbsageError:
    return AbsageError(400, "Validation Error", **{feld: [text]})


# =============================================================================
# Bestand: Pakete, Ressourcen und Organisationen aus dem Katalog
# =============================================================================


@dataclass(frozen=True)
class Bestand:
    """Alles, was die Aktionen ausgeben, in fester Reihenfolge (Kommune, dann Datensatz)."""

    pakete: tuple[dict[str, Any], ...]
    organisationen: tuple[dict[str, Any], ...]


def _zeit(wert: datetime | None) -> str | None:
    """Zeitpunkt wie in CKAN: UTC ohne Zeitzone, mit Mikrosekunden."""
    if wert is None:
        return None
    if timezone.is_naive(wert):
        wert = wert.replace(tzinfo=UTC)
    return wert.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")


def _kennung(uri: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, uri))


def _organisation(body: Any) -> dict[str, Any]:
    name = body.slug or str(body.pk)
    return {
        "id": str(body.pk),
        "name": name,
        "title": body.name,
        "display_name": body.name,
        "description": (
            f"Offene Ratsinformationen von {body.name}: Sitzungen und Tagesordnungen, Vorlagen und Beschlüsse, "
            "Gremien und Mandate."
        ),
        "image_url": "",
        "type": "organization",
        "is_organization": True,
        "state": "active",
        "approval_status": "approved",
        "created": _zeit(body.created_at),
    }


def _format(distribution: Distribution) -> str:
    """Kurzname des Dateiformats (``JSON``, ``ICS``) aus dem Vokabular der EU."""
    return distribution.format.rstrip("/").rsplit("/", 1)[-1]


def _medientyp(distribution: Distribution) -> str | None:
    if not distribution.medientyp:
        return None
    return distribution.medientyp.removeprefix(_IANA)


def _ressource(paket_id: str, position: int, datensatz: Datensatz, distribution: Distribution) -> dict[str, Any]:
    return {
        "id": _kennung(distribution.uri),
        "package_id": paket_id,
        "name": distribution.titel,
        "description": distribution.beschreibung,
        "url": distribution.download or distribution.zugriff,
        "access_url": distribution.zugriff,
        "download_url": distribution.download,
        "format": _format(distribution),
        "mimetype": _medientyp(distribution),
        "license": datensatz.lizenz.uri,
        "conforms_to": distribution.standard,
        "uri": distribution.uri,
        "position": position,
        "state": "active",
        "created": _zeit(datensatz.veroeffentlicht),
        "last_modified": _zeit(datensatz.geaendert),
        "resource_type": None,
        "url_type": None,
    }


def _extras(datensatz: Datensatz) -> list[dict[str, str]]:
    werte: dict[str, str | None] = {
        "uri": datensatz.uri,
        "identifier": datensatz.uri,
        "publisher_name": datensatz.herausgeber.name,
        "publisher_url": datensatz.herausgeber.homepage,
        "contributorID": datensatz.bereitsteller,
        "frequency": datensatz.frequenz,
        "language": vokabular.SPRACHE_DEUTSCH,
        "theme": vokabular.THEMA_REGIERUNG,
        "access_rights": vokabular.ZUGANG_OEFFENTLICH,
        "licenseAttributionByText": datensatz.namensnennung,
        "spatial_uri": datensatz.raum.uri if datensatz.raum else None,
        "politicalGeocodingLevelURI": datensatz.raum.ebene if datensatz.raum else None,
        "temporal_start": (
            datensatz.zeitraum.beginn.isoformat() if datensatz.zeitraum and datensatz.zeitraum.beginn else None
        ),
        "temporal_end": datensatz.zeitraum.ende.isoformat() if datensatz.zeitraum and datensatz.zeitraum.ende else None,
    }
    return [{"key": schluessel, "value": wert} for schluessel, wert in sorted(werte.items()) if wert]


def _schlagwort(wort: str) -> str:
    """
    Schlagwort, wie CKAN es annimmt (Buchstaben, Ziffern, Leerzeichen, ``-``, ``_``, ``.``; 2 bis 100 Zeichen): Ein
    harvestendes CKAN lehnte das Paket sonst ab, etwa wegen der Klammern in „Stadt Halle (Saale)“. Leer, wenn nichts
    bleibt.
    """
    bereinigt = " ".join(_NICHT_IM_SCHLAGWORT.sub(" ", wort).split())[:100].strip()
    return bereinigt if len(bereinigt) >= 2 else ""


def _paket(organisation: dict[str, Any], schluessel: str, datensatz: Datensatz) -> dict[str, Any]:
    paket_id = _kennung(datensatz.uri)
    ressourcen = [
        _ressource(paket_id, position, datensatz, distribution)
        for position, distribution in enumerate(datensatz.distributionen)
    ]
    schlagworte = list(dict.fromkeys(filter(None, (_schlagwort(wort) for wort in datensatz.schlagworte))))
    kontakt = datensatz.kontakt
    return {
        "id": paket_id,
        "name": f"{organisation['name']}-{schluessel}",
        "title": datensatz.titel,
        "notes": datensatz.beschreibung,
        "type": "dataset",
        "state": "active",
        "private": False,
        "isopen": True,
        "url": datensatz.webseite or "",
        "version": None,
        "license_id": datensatz.lizenz.uri,
        "license_title": datensatz.lizenz.name,
        "license_url": datensatz.lizenz.uri,
        "author": datensatz.urheber.name if datensatz.urheber else None,
        "author_email": None,
        "maintainer": kontakt.name if kontakt else datensatz.herausgeber.name,
        "maintainer_email": kontakt.email if kontakt else None,
        "metadata_created": _zeit(datensatz.veroeffentlicht),
        "metadata_modified": _zeit(datensatz.geaendert or datensatz.veroeffentlicht),
        "organization": organisation,
        "owner_org": organisation["id"],
        "tags": [
            {"name": wort, "display_name": wort, "state": "active", "vocabulary_id": None} for wort in schlagworte
        ],
        "num_tags": len(schlagworte),
        "groups": [],
        "resources": ressourcen,
        "num_resources": len(ressourcen),
        "extras": _extras(datensatz),
        "relationships_as_object": [],
        "relationships_as_subject": [],
    }


def _pakete_einer_kommune(organisation: dict[str, Any], eintrag: Angebot) -> list[dict[str, Any]]:
    """Die Pakete einer Kommune, je Datensatz eines; der Schlüssel des Datensatzes steht in seiner Kennung."""
    return [
        _paket(organisation, datensatz.uri.rsplit("#", 1)[-1], datensatz) for datensatz in katalog.datensaetze(eintrag)
    ]


def bestand() -> Bestand:
    """Pakete und Organisationen des Gesamtkatalogs (zwischengespeichert wie der Katalog)."""
    schluessel = f"ckan:v{CACHE_VERSION}:{aggregator.staende_kennung()}"
    vorrat = cache.get(schluessel) if http.cache_seconds() else None
    if isinstance(vorrat, Bestand):
        return vorrat
    pakete: list[dict[str, Any]] = []
    organisationen: list[dict[str, Any]] = []
    for body, eintrag in aggregator.angebote():
        organisation = _organisation(body)
        organisationen.append(organisation)
        pakete.extend(_pakete_einer_kommune(organisation, eintrag))
    ergebnis = Bestand(pakete=tuple(pakete), organisationen=tuple(organisationen))
    if http.cache_seconds():
        cache.set(schluessel, ergebnis, http.cache_seconds())
    return ergebnis


# =============================================================================
# Angaben der Anfrage
# =============================================================================


def _zahl(
    angaben: Mapping[str, Any], feld: str, vorgabe: int, hoechstens: int | None = None, *, mindestens: int = 0
) -> int:
    """Ganze Zahl aus einer Angabe (Zahl im JSON oder Text); Kommazahlen, Wahrheitswerte und Unendliches nicht."""
    wert = angaben.get(feld)
    if wert in (None, ""):
        return vorgabe
    if isinstance(wert, bool) or not isinstance(wert, int | str) or len(str(wert)) > _ZAHL_STELLEN:
        raise _ungueltig(feld, "Ganze Zahl erwartet.")
    try:
        zahl = int(wert)
    except ValueError:
        raise _ungueltig(feld, "Ganze Zahl erwartet.") from None
    if zahl < mindestens:
        raise _ungueltig(feld, f"Zahl ab {mindestens} erwartet.")
    return min(zahl, hoechstens) if hoechstens is not None else zahl


def _wahr(angaben: Mapping[str, Any], feld: str) -> bool:
    wert = angaben.get(feld)
    if isinstance(wert, bool):
        return wert
    return str(wert or "").strip().lower() in ("1", "true", "yes", "on")


def _text(angaben: Mapping[str, Any], feld: str, *, laenge: int = _TEXT_LAENGE) -> str:
    """Text einer Angabe, höchstens ``laenge`` Zeichen (länger: ``400``)."""
    wert = angaben.get(feld)
    text = wert.strip() if isinstance(wert, str) else ("" if wert is None else str(wert))
    if len(text) > laenge:
        raise _ungueltig(feld, f"Höchstens {laenge} Zeichen.")
    return text


def _liste(angaben: Mapping[str, Any], feld: str) -> list[str]:
    """Liste als JSON (``["a","b"]``) oder einzelner Wert, ohne Doppelte, höchstens ``_TEILE_HOECHSTENS``."""
    wert = angaben.get(feld)
    if wert in (None, ""):
        return []
    if isinstance(wert, list):
        werte = [str(element) for element in wert]
    else:
        text = _text(angaben, feld)
        try:
            gelesen = json.loads(text)
        except (ValueError, RecursionError):
            gelesen = text
        werte = [str(element) for element in gelesen] if isinstance(gelesen, list) else [str(gelesen)]
    werte = list(dict.fromkeys(werte))
    if len(werte) > _TEILE_HOECHSTENS:
        raise _ungueltig(feld, f"Höchstens {_TEILE_HOECHSTENS} Einträge.")
    return werte


# =============================================================================
# Suche
# =============================================================================

#: Ein Filter: ``[+|-]feld:wert``, der Wert ohne Leerzeichen, in Anführungszeichen oder als Bereich ``[… TO …]``
_FILTER: Final = re.compile(r'(?P<zeichen>[+-]?)(?P<feld>[A-Za-z_]+):(?P<wert>\[[^\]]*\]|"[^"]*"|[^\s"\[\]]+)')
#: Filter, die für jedes Paket hier gelten (alle sind öffentliche, aktive Datensätze): Feld → Wert
_IMMER: Final = {
    "dataset_type": "dataset",
    "type": "dataset",
    "state": "active",
    "capacity": "public",
    "private": "false",
}
type _Pruefung = Callable[[Mapping[str, Any]], bool]


def _werte_im_feld(paket: Mapping[str, Any], feld: str) -> list[str]:
    if feld == "organization":
        return [paket["organization"]["name"]]
    if feld == "tags":
        return [tag["name"] for tag in paket["tags"]]
    if feld == "res_format":
        return [ressource["format"] for ressource in paket["resources"]]
    if feld == "license_id":
        return [paket["license_id"]]
    return [str(paket.get(feld) or "")]


def _bereich(text: str, feld: str) -> tuple[str | None, str | None]:
    """``[von TO bis]`` mit ``*`` für offen; Zeitpunkte wie in Solr (``2026-01-01T00:00:00Z``) oder wie in CKAN."""
    teile = text[1:-1].split(" TO ")
    if len(teile) != 2:
        raise _ungueltig("fq", f"Bereich für {feld} als [von TO bis] angeben.")
    grenzen: list[str | None] = []
    for teil in teile:
        teil = teil.strip()
        if teil in ("*", ""):
            grenzen.append(None)
            continue
        try:
            zeitpunkt = datetime.fromisoformat(teil.replace("Z", "+00:00"))
        except ValueError:
            raise _ungueltig("fq", f"Zeitpunkt {teil!r} nicht lesbar.") from None
        grenzen.append(_zeit(zeitpunkt))
    return grenzen[0], grenzen[1]


def _zerlegen(text: str, feld: str) -> list[str]:
    """
    Text in Teile an Leerzeichen, wobei Anführungszeichen und ``[…]`` zusammenhalten; Klammern um Gruppen fallen weg
    (``(organization:a OR organization:b)``). Ein Durchgang über den Text, ohne Rückverfolgung.
    """
    teile: list[str] = []
    aktuell: list[str] = []
    schluss = ""
    for zeichen in text:
        if schluss:
            aktuell.append(zeichen)
            if zeichen == schluss:
                schluss = ""
        elif zeichen == '"':
            aktuell.append(zeichen)
            schluss = '"'
        elif zeichen == "[":
            aktuell.append(zeichen)
            schluss = "]"
        elif zeichen.isspace() or zeichen in "()":
            if aktuell:
                teile.append("".join(aktuell))
                aktuell = []
        else:
            aktuell.append(zeichen)
    if schluss:
        raise _ungueltig(feld, "Anführungszeichen bzw. Klammer [ nicht geschlossen.")
    if aktuell:
        teile.append("".join(aktuell))
    if len(teile) > _TEILE_HOECHSTENS:
        raise _ungueltig(feld, f"Höchstens {_TEILE_HOECHSTENS} Teile.")
    return teile


def _einzelfilter(teil: str, feld_der_angabe: str) -> _Pruefung:
    treffer = _FILTER.fullmatch(teil)
    if treffer is None:
        raise _ungueltig(
            feld_der_angabe, f"Nicht verstanden: {teil!r}. Erlaubt: feld:wert für {', '.join(_FILTERFELDER)}."
        )
    feld, wert, ausschliessen = treffer["feld"], treffer["wert"], treffer["zeichen"] == "-"
    if feld in _IMMER:
        pruefung = _immer(wert.strip('"').casefold() == _IMMER[feld])
    elif feld not in _FILTERFELDER:
        raise _ungueltig(feld_der_angabe, f"Unbekanntes Feld {feld!r}. Erlaubt: {', '.join(_FILTERFELDER)}.")
    elif wert.startswith("["):
        if feld not in ("metadata_modified", "metadata_created"):
            raise _ungueltig(
                feld_der_angabe, f"Bereiche nur für metadata_modified und metadata_created, nicht für {feld}."
            )
        pruefung = _im_bereich(feld, *_bereich(wert, feld))
    else:
        pruefung = _gleich(feld, wert.strip('"').casefold())
    return _verneint(pruefung) if ausschliessen else pruefung


def _filter(fq: str) -> list[_Pruefung]:
    """
    ``fq`` als Liste von Prüfungen, die alle gelten müssen. ``AND`` und ``+`` sind ohne Wirkung, ``A OR B`` verbindet
    die Filter links und rechts (wie der Harvester von CKAN für mehrere Organisationen).
    """
    gruppen: list[list[_Pruefung]] = []
    oder = False
    for teil in _zerlegen(fq, "fq"):
        if teil == "AND":
            continue
        if teil == "OR":
            if not gruppen:
                raise _ungueltig("fq", "OR braucht links einen Filter.")
            oder = True
            continue
        pruefung = _einzelfilter(teil, "fq")
        if oder:
            gruppen[-1].append(pruefung)
            oder = False
        else:
            gruppen.append([pruefung])
    if oder:
        raise _ungueltig("fq", "OR braucht rechts einen Filter.")
    return [gruppe[0] if len(gruppe) == 1 else _eines_von(gruppe) for gruppe in gruppen]


def _immer(ergebnis: bool) -> _Pruefung:
    def pruefung(_paket: Mapping[str, Any]) -> bool:
        return ergebnis

    return pruefung


def _im_bereich(feld: str, von: str | None, bis: str | None) -> _Pruefung:
    def pruefung(paket: Mapping[str, Any]) -> bool:
        zeit = str(paket.get(feld) or "")
        return bool(zeit) and (von is None or zeit >= von) and (bis is None or zeit <= bis)

    return pruefung


def _gleich(feld: str, gesucht: str) -> _Pruefung:
    def pruefung(paket: Mapping[str, Any]) -> bool:
        return any(wert.casefold() == gesucht for wert in _werte_im_feld(paket, feld))

    return pruefung


def _verneint(pruefung: _Pruefung) -> _Pruefung:
    def nicht(paket: Mapping[str, Any]) -> bool:
        return not pruefung(paket)

    return nicht


def _eines_von(pruefungen: list[_Pruefung]) -> _Pruefung:
    def oder(paket: Mapping[str, Any]) -> bool:
        return any(pruefung(paket) for pruefung in pruefungen)

    return oder


def _suche(q: str) -> tuple[list[str], list[_Pruefung]]:
    """``q`` in Wörter (alle müssen vorkommen) und Filter in Feldschreibweise (``tags:Vorlage``, wie in ``fq``)."""
    if q in ("", "*:*", "*"):
        return [], []
    woerter: list[str] = []
    filter_: list[_Pruefung] = []
    for teil in _zerlegen(q, "q"):
        if teil in ("AND", "OR"):
            continue
        treffer = _FILTER.fullmatch(teil) if ":" in teil else None
        if treffer is not None and (treffer["feld"] in _FILTERFELDER or treffer["feld"] in _IMMER):
            filter_.append(_einzelfilter(teil, "q"))
        else:
            woerter.append(teil.strip('"').casefold())
    return woerter, filter_


def _suchtext(paket: Mapping[str, Any]) -> str:
    teile = [paket["name"], paket["title"], paket["notes"], paket["organization"]["title"]]
    teile += [tag["name"] for tag in paket["tags"]]
    return " ".join(teile).casefold()


def _sortieren(pakete: list[dict[str, Any]], sort: str) -> list[dict[str, Any]]:
    schluessel: list[tuple[str, bool]] = []
    teile = [s.strip() for s in sort.split(",") if s.strip()]
    if len(teile) > len(_SORTIERUNG) + 1:
        raise _ungueltig("sort", "Zu viele Sortierfelder.")
    for teil in teile:
        feld, _, richtung = teil.partition(" ")
        richtung = richtung.strip().lower() or "asc"
        if feld == "score" and richtung in ("asc", "desc"):
            continue
        if feld not in _SORTIERUNG or richtung not in ("asc", "desc"):
            raise _ungueltig("sort", f"Sortierung {teil!r} nicht möglich. Erlaubt: {', '.join(_SORTIERUNG)} asc|desc.")
        schluessel.append((_SORTIERUNG[feld], richtung == "desc"))
    for feld, absteigend in reversed(schluessel):
        pakete = sorted(pakete, key=_sortierwert(feld), reverse=absteigend)
    return pakete


def _sortierwert(feld: str) -> Callable[[Mapping[str, Any]], str]:
    def wert(paket: Mapping[str, Any]) -> str:
        return str(paket.get(feld) or "").casefold()

    return wert


def _facetten(treffer: list[dict[str, Any]], felder: list[str], grenze: int) -> tuple[dict[str, Any], dict[str, Any]]:
    """Facetten je Feld, die häufigsten zuerst; ``grenze`` ``-1``: alle (wie in CKAN)."""
    facets: dict[str, Any] = {}
    search_facets: dict[str, Any] = {}
    for feld in felder:
        if feld not in FACETTEN:
            raise _ungueltig("facet.field", f"Unbekanntes Feld {feld!r}. Erlaubt: {', '.join(FACETTEN)}.")
        zaehler: Counter[str] = Counter()
        titel: dict[str, str] = {}
        for paket in treffer:
            for wert in dict.fromkeys(_werte_im_feld(paket, feld)):
                zaehler[wert] += 1
                if feld == "organization":
                    titel[wert] = paket["organization"]["title"]
        haeufigste = sorted(zaehler.items(), key=lambda eintrag: (-eintrag[1], eintrag[0]))
        if grenze >= 0:
            haeufigste = haeufigste[:grenze]
        facets[feld] = dict(haeufigste)
        search_facets[feld] = {
            "title": feld,
            "items": [
                {"name": wert, "display_name": titel.get(wert, wert), "count": anzahl} for wert, anzahl in haeufigste
            ],
        }
    return facets, search_facets


# =============================================================================
# Aktionen
# =============================================================================


def _paket_finden(kennung: str) -> dict[str, Any]:
    if not kennung:
        raise _ungueltig("id", "Fehlende Angabe.")
    for paket in bestand().pakete:
        if kennung in (paket["id"], paket["name"]):
            return paket
    raise _nicht_gefunden("Paket")


def package_list(angaben: Mapping[str, Any]) -> Any:
    namen = [paket["name"] for paket in bestand().pakete]
    start = _zahl(angaben, "offset", 0)
    grenze = _zahl(angaben, "limit", len(namen))
    return namen[start : start + grenze]


def package_show(angaben: Mapping[str, Any]) -> Any:
    return _paket_finden(_text(angaben, "id"))


def package_search(angaben: Mapping[str, Any]) -> Any:
    # Erst alle Angaben prüfen, dann den Bestand laden
    woerter, filter_aus_q = _suche(_text(angaben, "q"))
    pruefungen = [*filter_aus_q, *_filter(_text(angaben, "fq"))]
    sort = _text(angaben, "sort") or "score desc, metadata_modified desc"
    start = _zahl(angaben, "start", 0)
    zeilen = _zahl(angaben, "rows", ROWS_VORGABE, ROWS_HOECHSTENS)
    facettenfelder = _liste(angaben, "facet.field")
    facettengrenze = _zahl(angaben, "facet.limit", 50, mindestens=-1)
    pakete = list(bestand().pakete)
    if woerter:
        texte = {paket["id"]: _suchtext(paket) for paket in pakete}
        pakete = [paket for paket in pakete if all(wort in texte[paket["id"]] for wort in woerter)]
    for pruefung in pruefungen:
        pakete = [paket for paket in pakete if pruefung(paket)]
    pakete = _sortieren(pakete, sort)
    facets, search_facets = _facetten(pakete, facettenfelder, facettengrenze)
    return {
        "count": len(pakete),
        "sort": sort,
        "results": pakete[start : start + zeilen],
        "facets": facets,
        "search_facets": search_facets,
    }


def _organisation_finden(kennung: str) -> dict[str, Any]:
    if not kennung:
        raise _ungueltig("id", "Fehlende Angabe.")
    for organisation in bestand().organisationen:
        if kennung in (organisation["id"], organisation["name"]):
            return organisation
    raise _nicht_gefunden("Organisation")


def _mit_anzahl(organisation: dict[str, Any], pakete: tuple[dict[str, Any], ...]) -> dict[str, Any]:
    anzahl = sum(1 for paket in pakete if paket["owner_org"] == organisation["id"])
    return {**organisation, "package_count": anzahl}


def organization_list(angaben: Mapping[str, Any]) -> Any:
    vorrat = bestand()
    organisationen = [_mit_anzahl(organisation, vorrat.pakete) for organisation in vorrat.organisationen]
    sort = _text(angaben, "sort") or "name asc"
    feld, _, richtung = sort.partition(" ")
    if feld not in ("name", "title", "package_count") or richtung.strip().lower() not in ("", "asc", "desc"):
        raise _ungueltig("sort", "Erlaubt: name, title oder package_count, jeweils asc|desc.")
    organisationen.sort(
        key=lambda organisation: organisation[feld] if feld == "package_count" else str(organisation[feld]).casefold(),
        reverse=richtung.strip().lower() == "desc",
    )
    start = _zahl(angaben, "offset", 0)
    grenze = _zahl(angaben, "limit", len(organisationen))
    auswahl = organisationen[start : start + grenze]
    if _wahr(angaben, "all_fields"):
        return auswahl
    return [organisation["name"] for organisation in auswahl]


def organization_show(angaben: Mapping[str, Any]) -> Any:
    vorrat = bestand()
    organisation = _mit_anzahl(_organisation_finden(_text(angaben, "id")), vorrat.pakete)
    if _wahr(angaben, "include_datasets"):
        organisation["packages"] = [paket for paket in vorrat.pakete if paket["owner_org"] == organisation["id"]]
    return organisation


def resource_show(angaben: Mapping[str, Any]) -> Any:
    kennung = _text(angaben, "id")
    if not kennung:
        raise _ungueltig("id", "Fehlende Angabe.")
    for paket in bestand().pakete:
        for ressource in paket["resources"]:
            if ressource["id"] == kennung:
                return ressource
    raise _nicht_gefunden("Ressource")


def status_show(_angaben: Mapping[str, Any]) -> Any:
    stelle = aggregator.betreiber()
    return {
        "ckan_version": CKAN_VERSION,
        "site_title": f"Offene Ratsinformationen ({stelle.name})",
        "site_description": "CKAN-kompatible Lese-Endpunkte über den Datenkatalog nach DCAT-AP.de.",
        "site_url": adressen.site(),
        "locale_default": "de",
        "extensions": [],
    }


def help_show(angaben: Mapping[str, Any]) -> Any:
    name = _text(angaben, "name")
    if name not in _HILFE:
        raise _nicht_gefunden("Aktion")
    return _HILFE[name]


AKTIONEN: Final[dict[str, Callable[[Mapping[str, Any]], Any]]] = {
    "package_list": package_list,
    "package_show": package_show,
    "package_search": package_search,
    "organization_list": organization_list,
    "organization_show": organization_show,
    "resource_show": resource_show,
    "status_show": status_show,
    "help_show": help_show,
}


# =============================================================================
# Endpunkt
# =============================================================================


def _hilfe(aktion: str) -> str:
    return f"{adressen.site()}{reverse('ckan:action', kwargs={'aktion': 'help_show'})}?name={aktion}"


def _antwort(aktion: str, *, ergebnis: Any = None, absage: AbsageError | None = None) -> HttpResponse:
    if absage is None:
        return json_response({"help": _hilfe(aktion), "success": True, "result": ergebnis})
    fehler = {"__type": absage.art, **absage.inhalt}
    return json_response({"help": _hilfe(aktion), "success": False, "error": fehler}, status=absage.status)


def _angaben(request: HttpRequest) -> dict[str, Any]:
    """Parameter aus der Abfrage, bei ``POST`` dazu aus dem JSON-Rumpf (der Rumpf gewinnt, höchstens 64 KB)."""
    angaben: dict[str, Any] = {schluessel: request.GET.get(schluessel) for schluessel in request.GET}
    if request.method != "POST":
        return angaben
    try:
        laenge = int(request.META.get("CONTENT_LENGTH") or 0)
    except ValueError:
        laenge = 0
    if laenge > _RUMPF_HOECHSTENS:
        raise AbsageError(413, "Bad Request", message=f"Rumpf größer als {_RUMPF_HOECHSTENS // 1024} KB.")
    rumpf_bytes = request.read(_RUMPF_HOECHSTENS + 1)
    if len(rumpf_bytes) > _RUMPF_HOECHSTENS:
        raise AbsageError(413, "Bad Request", message=f"Rumpf größer als {_RUMPF_HOECHSTENS // 1024} KB.")
    if not rumpf_bytes:
        return angaben
    try:
        rumpf = json.loads(rumpf_bytes)
    except (ValueError, RecursionError):
        raise AbsageError(400, "Bad Request", message="Rumpf ist kein JSON.") from None
    if not isinstance(rumpf, dict):
        raise AbsageError(400, "Bad Request", message="Rumpf muss ein JSON-Objekt sein.")
    angaben.update(rumpf)
    return angaben


@csrf_exempt
def action_view(request: HttpRequest, aktion: str) -> HttpResponseBase:
    """Eine Aktion der Action-API (nur lesend, anonym, CORS offen)."""
    if request.method == "OPTIONS":
        response = HttpResponse(status=204)
        response["Access-Control-Allow-Origin"] = "*"
        response["Access-Control-Allow-Methods"] = "GET, HEAD, POST, OPTIONS"
        response["Access-Control-Allow-Headers"] = "*"
        return response
    if request.method not in ("GET", "HEAD", "POST"):
        response = _antwort(
            aktion, absage=AbsageError(405, "Bad Request", message="Nur lesende Aktionen (GET oder POST).")
        )
        response["Allow"] = "GET, HEAD, POST, OPTIONS"
        return response
    if not http.enabled():
        return _antwort(
            aktion, absage=AbsageError(404, "Not Found Error", message="Der Datenkatalog ist nicht eingeschaltet.")
        )
    if is_rate_limited(request):
        response = _antwort(
            aktion, absage=AbsageError(429, "Rate Limit", message="Zu viele Anfragen; bitte in einer Minute erneut.")
        )
        response["Retry-After"] = "60"
        return response
    funktion = AKTIONEN.get(aktion)
    if funktion is None:
        absage = AbsageError(
            400, "Bad Request", message=f"Aktion {aktion!r} gibt es hier nicht. Verfügbar: {', '.join(AKTIONEN)}."
        )
        return _antwort(aktion, absage=absage)
    try:
        antwort = _antwort(aktion, ergebnis=funktion(_angaben(request)))
    except AbsageError as absage:
        return _antwort(aktion, absage=absage)
    # Bedingt (ETag, 304) nur für lesende Methoden; ein POST mit If-None-Match ergäbe sonst 412
    return conditional(request, antwort) if request.method in ("GET", "HEAD") else antwort
