# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Unerwartete Felder einer Quelle lassen kein Objekt ausfallen (Issue #2076).

Gefunden mit dem Fuzzing in ``tests_fuzz/test_oparl.py``: Jedes dieser Felder ließ bisher die ganze Sitzung, Vorlage
oder Person im Bestand fehlen.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from mandari_oparl import ProcessedAgendaItem, ProcessedEntity, ProcessedMeeting, entities, parse_date, parse_datetime
from mandari_oparl.base import speicherbar

from src.client.oparl_client import OParlClient, invalid_url
from src.client.oparl_compat import oparl_10_fallback_urls
from src.storage import models
from src.sync.processor import OParlProcessor

BASIS = "https://ris.example.org"


def _lesen(typ: str, **felder: Any) -> ProcessedEntity:
    daten = {"id": f"{BASIS}/{typ}/1", "type": f"https://schema.oparl.org/1.1/{typ}", **felder}
    ergebnis = OParlProcessor().process(daten, f"{BASIS}/body/1")
    assert ergebnis is not None
    return ergebnis


@pytest.mark.parametrize(
    ("typ", "feld"),
    [
        ("Meeting", "agendaItem"),
        ("Meeting", "organization"),
        ("Paper", "consultation"),
        ("Person", "membership"),
        ("Body", "legislativeTerm"),
        ("Consultation", "organization"),
    ],
)
@pytest.mark.parametrize("wert", [None, False, 5, "kein Verweis", {}, [None, 1]])
def test_liste_mit_anderem_wert(typ: str, feld: str, wert: Any) -> None:
    assert _lesen(typ, name="Rat", **{feld: wert}).external_id == f"{BASIS}/{typ}/1"


def test_text_als_anderer_wert() -> None:
    sitzung = _lesen("Meeting", name="Rat", meetingState={"a": 1}, created=False, start=20270112)
    assert isinstance(sitzung, ProcessedMeeting)
    assert (sitzung.name, sitzung.meeting_state, sitzung.start, sitzung.oparl_created) == ("Rat", None, None, None)


def test_postleitzahl_als_zahl() -> None:
    sitzung = _lesen(
        "Meeting",
        id=f"{BASIS}/session/stadt/api/oparl/meeting/7/",
        location={
            "id": f"{BASIS}/session/stadt/api/oparl/location/7/",
            "streetAddress": "Markt 1",
            "postalCode": 48143,
            "locality": "Münster",
        },
    )
    assert isinstance(sitzung, ProcessedMeeting)
    assert sitzung.location_address == "Markt 1, 48143 Münster"


def test_unlesbare_oeffentlichkeit_gilt_als_nicht_oeffentlich() -> None:
    def oeffentlich(**felder: Any) -> bool:
        punkt = _lesen("AgendaItem", **felder)
        assert isinstance(punkt, ProcessedAgendaItem)
        return punkt.public

    assert oeffentlich() is True
    assert oeffentlich(public=None) is True
    assert oeffentlich(public=False) is False
    assert oeffentlich(public="vielleicht") is False
    assert oeffentlich(public=[]) is False


def test_nullzeichen_und_unendliche_zahlen_sind_speicherbar() -> None:
    datei = _lesen("File", name="Nieder\x00schrift", text="a\x00b", werte=[float("nan"), "\ud800x"])
    assert datei.name == "Niederschrift"  # type: ignore[attr-defined]
    assert datei.raw_json["text"] == "ab"
    assert datei.raw_json["werte"] == [None, "x"]
    unveraendert = {"a": ["ö", 1.5]}
    assert speicherbar(unveraendert) is unveraendert


def test_zeitpunkt_vor_dem_kalender() -> None:
    """.NET schreibt für „kein Datum“ den kleinsten Zeitpunkt; in UTC liegt er vor dem Jahr 1."""
    assert parse_datetime("0001-01-01T00:00:00+01:00") is None
    assert parse_datetime("2027-01-12T18:00:00+01:00") is not None
    assert parse_date(5) is None  # type: ignore[arg-type]


def test_laengen_passen_zu_den_spalten() -> None:
    """``LAENGEN`` nennt jede begrenzte Spalte; sonst scheitert das Speichern an einem langen Text."""
    for name in dir(entities):
        klasse = getattr(entities, name)
        if not name.startswith("Processed") or klasse is ProcessedEntity:
            continue
        spalten = getattr(models, f"OParl{name.removeprefix('Processed')}").__table__.columns
        begrenzt = {
            feld: spalten[feld].type.length
            for feld in klasse.model_fields
            if feld in spalten and getattr(spalten[feld].type, "length", None)
        }
        assert dict(klasse.LAENGEN) == begrenzt, name


def test_zu_langer_text_wird_gekuerzt_adresse_entfaellt() -> None:
    datei = _lesen("File", name="x" * 600, accessUrl=f"{BASIS}/{'y' * 1000}", downloadUrl=f"{BASIS}/1.pdf")
    assert datei.name == "x" * 497 + "..."  # type: ignore[attr-defined]
    assert datei.access_url is None  # type: ignore[attr-defined]
    assert datei.download_url == f"{BASIS}/1.pdf"  # type: ignore[attr-defined]


@pytest.mark.parametrize("adresse", ["https://[ris.example.org/oparl", "https://ris.example.org:x/", "http://[::1"])
async def test_unzulaessige_adresse_ist_ein_fehler_des_abrufs(adresse: str) -> None:
    assert invalid_url(adresse)
    assert oparl_10_fallback_urls("http://[::1") == []

    def nie(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Abruf von {request.url}")

    async with OParlClient() as client:
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(nie))
        for ergebnis in (await client.fetch(adresse), await client.fetch_optional(adresse)):
            assert (ergebnis.data, ergebnis.error) == (None, "Unzulässige Adresse")


def test_hersteller_mit_unzulaessiger_adresse() -> None:
    """Unvollständige IPv6-Adressen (Fuzzing, Issue #2076): kein Abbruch, die Seite selbst entscheidet."""
    from src.probe.ris_probe import allris3_base_url, fingerprint

    assert fingerprint("<title>ALLRIS</title>", "http://[2001:db8::1") == "allris3"
    assert allris3_base_url("http://[2001:db8::1") == ""
