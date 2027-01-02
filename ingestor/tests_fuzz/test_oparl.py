# SPDX-License-Identifier: AGPL-3.0-or-later
"""
OParl-Antworten mit Zufallsdaten (Issue #2076).

Felder kommen oft anders als in der Spezifikation: ``null`` statt Liste, eine einzelne Adresse statt mehrerer, eine Zahl
statt Text. Ein Objekt mit einem unerwarteten Feld muss trotzdem gelesen werden, sonst fehlt die ganze Sitzung oder
Vorlage im Bestand.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st
from mandari_oparl.base import ProcessedEntity, speicherbar
from mandari_oparl.beschlussdatei import ergebnistext
from mandari_oparl.ids import canonical_id
from mandari_oparl.robots import RobotsTxt, host_key, robots_url
from zufallsdaten import adressen, json_werte, texte, veraenderter_text

from src.client.list_tally import ListTally
from src.client.oparl_client import OParlClient, encode_filter_offset, invalid_url, unique_page_ids
from src.client.oparl_compat import (
    detect_oparl_version,
    is_oparl_error,
    oparl_10_fallback_urls,
    oparl_error_message,
    problem_not_found,
    sdnet_empty_list,
    timestamps_unreliable,
)
from src.client.source_options import SourceFetchOptions
from src.redaction import mask_credentials
from src.storage import models
from src.sync.processor import OParlProcessor

VORLAGEN = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "oparl10"
SEITEN = [json.loads(datei.read_text(encoding="utf-8")) for datei in sorted(VORLAGEN.glob("*.json"))]

#: Alle Felder, die ``OParlProcessor`` liest, je Typ
FELDER: dict[str, tuple[str, ...]] = {
    "Body": ("name", "shortName", "organization", "legislativeTerm", "consultations", "files"),
    "Meeting": (
        "name",
        "meetingState",
        "cancelled",
        "start",
        "end",
        "location",
        "organization",
        "agendaItem",
        "invitation",
        "resultsProtocol",
        "auxiliaryFile",
        "mandari:locationName",
        "mandari:locationAddress",
    ),
    "Paper": (
        "name",
        "reference",
        "date",
        "location",
        "consultation",
        "mainFile",
        "auxiliaryFile",
        "originatorPerson",
        "originatorOrganization",
        "underDirectionOf",
    ),
    "Person": ("name", "title", "email", "phone", "membership"),
    "Organization": ("name", "startDate", "endDate", "location"),
    "AgendaItem": (
        "number",
        "order",
        "name",
        "public",
        "result",
        "resolutionText",
        "resolutionFile",
        "auxiliaryFile",
        "consultation",
        "meeting",
        "start",
        "end",
    ),
    "File": ("name", "fileName", "mimeType", "size", "date", "text", "paper", "meeting", "agendaItem"),
    "Location": ("description", "geojson", "streetAddress", "room"),
    "Consultation": ("paper", "meeting", "agendaItem", "organization", "role", "authoritative"),
    "Membership": ("person", "organization", "role", "votingRight", "startDate", "endDate"),
    "LegislativeTerm": ("name", "startDate", "endDate"),
}

zeitangaben = st.one_of(
    st.datetimes().map(lambda zeit: zeit.isoformat()),
    st.dates().map(lambda tag: tag.isoformat()),
    st.sampled_from(("2026-02-30", "0000-00-00", "2026-12-31T25:00:00Z", "2026-12-31T10:00:00+99:99", "31.12.2026")),
)


@st.composite
def objekte(draw: st.DrawFn, typ: str, tiefe: int = 1) -> dict[str, Any]:
    """Objekt eines Typs mit Kennung; jedes gelesene Feld fehlt oder trägt einen beliebigen Wert."""
    wert = st.one_of(json_werte(4), zeitangaben, adressen())
    if tiefe:
        eingebettet = st.sampled_from(sorted(FELDER)).flatmap(lambda art: objekte(art, tiefe - 1))
        wert = st.one_of(wert, eingebettet, st.lists(eingebettet, max_size=3))
    felder = draw(st.dictionaries(st.sampled_from((*FELDER[typ], "created", "modified", "body")), wert, max_size=8))
    kennung = draw(st.one_of(st.integers(1, 9).map(lambda nr: f"https://ris.example.org/{typ}/{nr}"), texte(20)))
    return {**felder, "id": kennung, "type": f"https://schema.oparl.org/1.1/{typ}"}


def _in_die_datenbank(eintrag: ProcessedEntity) -> None:
    """Jeder Wert passt in seine Spalte: Länge, Zeichen, Zahlenbereich, Zeitpunkt in UTC."""
    json.dumps(eintrag.raw_json, allow_nan=False, ensure_ascii=False).encode("utf-8")
    spalten = getattr(models, f"OParl{type(eintrag).__name__.removeprefix('Processed')}").__table__.columns
    for name in type(eintrag).model_fields:
        wert = getattr(eintrag, name)
        if isinstance(wert, str):
            assert "\x00" not in wert
            laenge = getattr(spalten[name].type, "length", None) if name in spalten else None
            assert laenge is None or len(wert) <= laenge, name
        elif isinstance(wert, datetime) and wert.tzinfo is not None:
            wert.astimezone(UTC)
        elif isinstance(wert, int) and not isinstance(wert, bool):
            assert -(2**31) <= wert < 2**31, name


@pytest.mark.parametrize("typ", sorted(FELDER))
@given(daten=st.data())
def test_objekt_wird_gelesen(typ: str, daten: st.DataObject) -> None:
    objekt = daten.draw(objekte(typ))
    ergebnis = OParlProcessor().process(objekt, "https://ris.example.org/body/1")
    assert ergebnis is not None
    assert ergebnis.external_id == speicherbar(objekt["id"])
    for eintrag in (ergebnis, *ergebnis.nested_entities):
        _in_die_datenbank(eintrag)


@given(objekt=st.one_of(objekte("Meeting"), objekte("AgendaItem"), objekte("File")))
def test_hilfsfunktionen_fuer_objekte(objekt: dict[str, Any]) -> None:
    ergebnistext(objekt)
    timestamps_unreliable(objekt)


@given(antwort=st.one_of(json_werte(20), st.sampled_from(SEITEN)))
def test_antwort_der_quelle(antwort: Any) -> None:
    detect_oparl_version(antwort)
    problem_not_found(antwort)
    sdnet_empty_list(antwort)
    if is_oparl_error(antwort):
        assert isinstance(oparl_error_message(antwort), str)
    eintraege = OParlClient._extract_items(antwort)
    unique_page_ids(eintraege)
    zaehler = ListTally()
    zaehler.add(eintraege, antwort.get("pagination") if isinstance(antwort, dict) else None)
    zaehler.count()


@given(adresse=adressen())
def test_adressen(adresse: str) -> None:
    oparl_10_fallback_urls(adresse)
    canonical_id(speicherbar(adresse))
    host_key(adresse)
    # Alles Weitere bekommt nur Adressen, die der Abruf vorher zugelassen hat (``OParlClient._fetch_with_retry``)
    if not invalid_url(adresse):
        encode_filter_offset(adresse)
        robots_url(adresse)


ROBOTS = (
    "User-agent: *\nDisallow: /bi/\nAllow: /bi/oparl/\nCrawl-delay: 5\n\n"
    "User-agent: mandari-ingestor\nDisallow: /*.pdf$\n",
    "# Kommentar\r\nUser-Agent: Googlebot\r\nUser-agent: *\r\nDisallow:\r\nSitemap: https://ris.example.org/sitemap.xml\r\n",
)


@given(
    inhalt=veraenderter_text(ROBOTS, ("*" * 60, "$", "Disallow: " + "*a" * 200 + "$", "\r", "User-agent:", ":")),
    adresse=adressen(),
)
def test_robots(inhalt: str, adresse: str) -> None:
    assume(not invalid_url(adresse))
    for fassung in (inhalt, inhalt.encode("utf-8", "replace")):
        entscheidung = RobotsTxt.parse(fassung).decide(adresse)
        assert isinstance(entscheidung.reason, str)


@given(einstellung=json_werte(20))
def test_abrufoptionen(einstellung: Any) -> None:
    SourceFetchOptions.from_sync_config(einstellung)


@given(davor=texte(), geheim=st.from_regex(r"[A-Za-z0-9@:_.-]{12,40}", fullmatch=True), danach=texte())
def test_zugangsdaten_erscheinen_nie(davor: str, geheim: str, danach: str) -> None:
    ausgabe = mask_credentials(f"{davor} redis://nutzer:{geheim}@redis:6379/0 {danach}")
    assert geheim not in ausgabe
