# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Live-Stand öffentlicher Sitzungen im Bürgerportal (Issue #1821, Stufe 4; ``insight_core/sitzung_stand.py``).

- Die Version ändert sich mit jeder öffentlichen Änderung, die die Seite zeigt, und nie mit Nichtöffentlichem
  (nichtöffentliche, gelöschte und zurückgenommene Punkte, Zeitstempel).
- Versionsadresse mit ``ETag`` und 304, nur für öffentliche Sitzungen; aus dem Cache ohne Datenbank, ohne Sitzung und
  ohne Cookie; auch in der Prozessrolle ``web-public``.
- Teile der Seite mit dem gerade beratenen Punkt; die Sitzungsseite fragt nur heute bzw. während der Übertragung.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.db.models import F
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.common import prozessrolle
from hub.live.models import Broadcast, BroadcastStatus
from hub.live.tests.conftest import (  # noqa: F401 - Fixtures der Live-Übertragung (mit eingeschaltetem Schalter)
    Welt,
    _live_an,
    jetzt,
    kennung,
    laufend,
    welt,
)
from insight_core import publication, sitzung_stand
from insight_core.models import OParlAgendaItem, OParlFile, OParlMeeting, OParlPaper

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _leerer_cache() -> None:
    cache.clear()


def _version(meeting: OParlMeeting) -> str:
    stand = sitzung_stand.berechnen(meeting.pk)
    assert stand is not None
    return stand.version


def _stand_url(meeting: OParlMeeting) -> str:
    return reverse("insight_core:insight:meeting_stand", args=[meeting.pk])


def _teile_url(meeting: OParlMeeting) -> str:
    return reverse("insight_core:insight:meeting_stand_teile", args=[meeting.pk])


# ---------------------------------------------------------------------------
# Version: öffentlich ja, nichtöffentlich nie
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("objekt", "feld", "wert"),
    [
        ("sitzung", "meeting_state", "Laufend"),
        ("sitzung", "cancelled", True),
        ("sitzung", "location_name", "Ratssaal"),
        ("punkt", "result", "beschlossen"),
        ("punkt", "vote_result", "approved"),
        ("punkt", "votes_yes", 31),
        ("punkt", "resolution_text", "Der Rat beschließt den Neubau."),
        ("punkt", "name", "Neubau einer Grundschule am Markt"),
    ],
)
def test_version_aendert_sich_mit_oeffentlicher_aenderung(welt: Welt, objekt: str, feld: str, wert: Any) -> None:  # noqa: F811 – Fixtures aus hub.live
    vorher = _version(welt.sitzung)
    ziel = welt.sitzung if objekt == "sitzung" else welt.top5
    setattr(ziel, feld, wert)
    ziel.save()
    assert _version(welt.sitzung) != vorher


def test_version_aendert_sich_mit_neuem_punkt_und_niederschrift(welt: Welt) -> None:  # noqa: F811 – Fixtures aus hub.live
    vorher = _version(welt.sitzung)
    OParlAgendaItem.objects.create(external_id=kennung("agendaitems"), meeting=welt.sitzung, number="9", name="Neu")
    mit_punkt = _version(welt.sitzung)
    assert mit_punkt != vorher

    datei = OParlFile.objects.create(external_id=kennung("files"), body=welt.body, name="Niederschrift")
    welt.sitzung.raw_json = {"resultsProtocol": datei.external_id}
    welt.sitzung.save(update_fields=["raw_json"])
    assert _version(welt.sitzung) != mit_punkt


def test_version_verraet_nichts_nichtoeffentliches(welt: Welt) -> None:  # noqa: F811 – Fixtures aus hub.live
    vorher = _version(welt.sitzung)
    # Neuer nichtöffentlicher Punkt (Spalte bzw. Rohdaten der Quelle) und seine Änderungen
    geheim = OParlAgendaItem.objects.create(
        external_id=kennung("agendaitems"), meeting=welt.sitzung, number="N 1", name="Grundstück", public=False
    )
    roh = OParlAgendaItem.objects.create(
        external_id=kennung("agendaitems"),
        meeting=welt.sitzung,
        number="N 2",
        name="Personal",
        raw_json={"public": False},
    )
    assert _version(welt.sitzung) == vorher
    geheim.name = "Verkauf des Grundstücks Am Markt"
    geheim.result = "beschlossen"
    geheim.votes_yes = 12
    geheim.save()
    roh.resolution_text = "Vertraulich"
    roh.save()
    assert _version(welt.sitzung) == vorher

    # Zurückgenommen (in Session nichtöffentlich gestellt): Weitere Änderungen daran zählen nicht
    welt.top51.mark_deleted(reason="nichtoeffentlich")
    ohne = _version(welt.sitzung)
    assert ohne != vorher, "der Punkt verschwindet von der öffentlichen Seite"
    welt.top51.name = "Haushaltssatzung 2027, nichtöffentlicher Teil"
    welt.top51.result = "vertagt"
    welt.top51.save()
    assert _version(welt.sitzung) == ohne

    # Zeitstempel ändern sich auch mit Nichtöffentlichem: Sie gehören nicht zur Version
    OParlMeeting.objects.filter(pk=welt.sitzung.pk).update(
        oparl_modified=timezone.now(), public_modified_at=timezone.now()
    )
    OParlAgendaItem.objects.filter(pk=welt.top5.pk).update(oparl_modified=timezone.now())
    assert _version(welt.sitzung) == ohne


def test_reihenfolge_der_quelle_verraet_keinen_nichtoeffentlichen_punkt(welt: Welt) -> None:  # noqa: F811 – Fixtures aus hub.live
    """Session zählt ``order`` über alle Punkte; ein eingeschobener nichtöffentlicher Punkt verschiebt die übrigen."""
    vorher = _version(welt.sitzung)
    OParlAgendaItem.objects.create(
        external_id=kennung("agendaitems"), meeting=welt.sitzung, number="N 1", order=2, name="Grundstück", public=False
    )
    OParlAgendaItem.objects.filter(pk__in=[welt.top5.pk, welt.top51.pk]).update(order=F("order") + 1)
    assert _version(welt.sitzung) == vorher


def test_vorlagen_und_dateien_an_oeffentlichen_punkten(welt: Welt) -> None:  # noqa: F811 – Fixtures aus hub.live
    vorher = _version(welt.sitzung)
    OParlFile.objects.create(
        external_id=kennung("files"), body=welt.body, name="Tischvorlage", agenda_item=welt.top5, size=1200
    )
    mit_datei = _version(welt.sitzung)
    assert mit_datei != vorher
    OParlPaper.objects.filter(reference="V/1/2026").update(name="Neubau einer Grundschule am Markt")
    mit_vorlage = _version(welt.sitzung)
    assert mit_vorlage != mit_datei
    # Datei an einem nichtöffentlichen Punkt: keine Änderung
    geheim = OParlAgendaItem.objects.create(
        external_id=kennung("agendaitems"), meeting=welt.sitzung, number="N 1", name="Grundstück", public=False
    )
    OParlFile.objects.create(external_id=kennung("files"), body=welt.body, name="Kaufvertrag", agenda_item=geheim)
    assert _version(welt.sitzung) == mit_vorlage


def test_gerade_beraten_nur_oeffentlich(welt: Welt, laufend: Broadcast) -> None:  # noqa: F811 – Fixtures aus hub.live
    stand = sitzung_stand.berechnen(welt.sitzung.pk)
    assert stand is not None and stand.top_id == str(welt.top5.pk)
    # Wird der Punkt nichtöffentlich, nennt der Stand ihn nicht mehr
    welt.top5.public = False
    welt.top5.save(update_fields=["public"])
    stand = sitzung_stand.berechnen(welt.sitzung.pk)
    assert stand is not None and stand.top_id == ""


# ---------------------------------------------------------------------------
# Versionsadresse
# ---------------------------------------------------------------------------


def test_versionsadresse_mit_etag_und_304(client: Client, welt: Welt) -> None:  # noqa: F811 – Fixtures aus hub.live
    antwort = client.get(_stand_url(welt.sitzung))
    assert antwort.status_code == 200
    daten = json.loads(antwort.content)
    assert set(daten) == {"version", "nachfragen"}, "keine Inhalte, keine Zähler"
    assert daten["nachfragen"] is True
    etag = antwort["ETag"]
    assert etag == f'"{daten["version"]}-1"'
    assert antwort["Cache-Control"] == f"public, max-age={sitzung_stand.STAND_SEKUNDEN}"

    unveraendert = client.get(_stand_url(welt.sitzung), headers={"If-None-Match": etag})
    assert unveraendert.status_code == 304
    assert unveraendert.content == b""
    assert unveraendert["ETag"] == etag
    assert client.get(_stand_url(welt.sitzung), headers={"If-None-Match": f"W/{etag}"}).status_code == 304
    gzip = etag[:-1] + '-gzip"'
    assert client.get(_stand_url(welt.sitzung), headers={"If-None-Match": gzip}).status_code == 304
    assert client.get(_stand_url(welt.sitzung), headers={"If-None-Match": '"anders-1"'}).status_code == 200

    # Nach einer öffentlichen Änderung (spätestens nach STAND_SEKUNDEN) wieder 200 mit neuer Version
    welt.top5.result = "beschlossen"
    welt.top5.save(update_fields=["result"])
    sitzung_stand.vergessen(welt.sitzung.pk)
    neu = client.get(_stand_url(welt.sitzung), headers={"If-None-Match": etag})
    assert neu.status_code == 200
    assert json.loads(neu.content)["version"] != daten["version"]


def test_aus_dem_cache_ohne_datenbank_sitzung_und_cookie(
    client: Client,
    welt: Welt,  # noqa: F811 – Fixtures aus hub.live
    django_assert_num_queries: Any,
    settings: Any,
) -> None:
    client.get(_stand_url(welt.sitzung))
    client.get(_teile_url(welt.sitzung))
    # Mit Sitzungs-Cookie: Die Sitzung wird weder gelesen noch zurückgeschrieben
    client.cookies[settings.SESSION_COOKIE_NAME] = "irgendeine-sitzung"
    with django_assert_num_queries(0):
        stand = client.get(_stand_url(welt.sitzung))
        teile = client.get(_teile_url(welt.sitzung))
    for antwort in (stand, teile):
        assert antwort.status_code == 200
        assert not antwort.cookies, "kein Cookie, auch nicht das der Sitzung"
        assert "Cookie" not in antwort.get("Vary", "")
        assert antwort["X-Robots-Tag"] == "noindex, nofollow"


@pytest.mark.parametrize("art", ["geloescht", "zurueckgenommen", "nur_termin", "unbekannt"])
def test_nur_fuer_oeffentliche_sitzungen(client: Client, welt: Welt, art: str) -> None:  # noqa: F811 – Fixtures aus hub.live
    meeting = welt.sitzung
    stand_url, teile_url = _stand_url(meeting), _teile_url(meeting)
    if art == "geloescht":
        meeting.mark_deleted()
    elif art == "zurueckgenommen":
        meeting.mark_deleted(reason="nichtoeffentlich")
    elif art == "nur_termin":
        # Termin einer nichtöffentlichen Sitzung aus Session (Issue #757): keine Inhalte, also auch kein Stand
        meeting.raw_json = {"mandari:nonPublic": True}
        meeting.save(update_fields=["raw_json"])
    else:
        meeting.delete()
    assert client.get(stand_url).status_code == 404
    assert client.get(teile_url).status_code == 404


def test_abgeschaltete_kommune(client: Client, welt: Welt) -> None:  # noqa: F811 – Fixtures aus hub.live
    publication.set_source_state(welt.body.source, publication.PAUSED)
    antwort = client.get(_stand_url(welt.sitzung))
    assert antwort.status_code == 503 and antwort["Retry-After"]
    publication.set_source_state(welt.body.source, publication.WITHDRAWN)
    assert client.get(_stand_url(welt.sitzung)).status_code == 410
    assert client.get(_teile_url(welt.sitzung)).status_code == 410


def test_prozessrolle_web_public_beantwortet_die_adressen(client: Client, welt: Welt, settings: Any) -> None:  # noqa: F811 – Fixtures aus hub.live
    settings.PROZESSROLLE = prozessrolle.WEB_PUBLIC
    settings.MIDDLEWARE = prozessrolle.middleware(list(settings.MIDDLEWARE), prozessrolle.WEB_PUBLIC)
    assert prozessrolle.erlaubt(_stand_url(welt.sitzung))
    assert client.get(_stand_url(welt.sitzung)).status_code == 200
    assert client.get(_teile_url(welt.sitzung)).status_code == 200
    assert client.get("/work/").status_code == 404


def test_regulaerer_weg_ohne_middleware(client: Client, welt: Welt, settings: Any) -> None:  # noqa: F811 – Fixtures aus hub.live
    """Auch ohne den kurzen Weg (etwa auf einem eigenen Host eines Portals) antworten die Adressen gleich."""
    settings.MIDDLEWARE = [m for m in settings.MIDDLEWARE if m != "insight_core.sitzung_stand.SitzungsStandMiddleware"]
    antwort = client.get(_stand_url(welt.sitzung))
    assert antwort.status_code == 200
    assert client.get(_stand_url(welt.sitzung), headers={"If-None-Match": antwort["ETag"]}).status_code == 304


def test_middleware_vor_der_sitzung(settings: Any) -> None:
    liste = list(settings.MIDDLEWARE)
    assert liste.index("insight_core.sitzung_stand.SitzungsStandMiddleware") < liste.index(
        "django.contrib.sessions.middleware.SessionMiddleware"
    )


# ---------------------------------------------------------------------------
# Teile und Sitzungsseite
# ---------------------------------------------------------------------------


def test_teile_mit_gerade_beratenem_punkt(client: Client, welt: Welt, laufend: Broadcast) -> None:  # noqa: F811 – Fixtures aus hub.live
    antwort = client.get(_teile_url(welt.sitzung))
    assert antwort.status_code == 200
    html = antwort.content.decode()
    for kennung_ in sitzung_stand_bereiche():
        assert f'id="{kennung_}"' in html
    assert antwort["X-Sitzung-Version"] == _version(welt.sitzung)
    assert f'href="#top-{welt.top5.pk}"' in html and "Gerade beraten: TOP Ö 5" in html
    punkt = html[html.index(f'id="top-{welt.top5.pk}"') :]
    assert 'aria-current="true"' in punkt[: punkt.index(">")]
    assert "Wird gerade beraten" in punkt[: punkt.index("</li>")]
    assert "Live-Übertragung, läuft jetzt" in html

    # Endet die Übertragung, ändern sich Version und Teile
    vorher = _version(welt.sitzung)
    laufend.status = BroadcastStatus.BEENDET
    laufend.save(update_fields=["status"])
    sitzung_stand.vergessen(welt.sitzung.pk)
    html = client.get(_teile_url(welt.sitzung)).content.decode()
    assert _version(welt.sitzung) != vorher
    assert "Gerade beraten" not in html and "Wird gerade beraten" not in html


def test_teile_unter_der_frisch_berechneten_version(client: Client, welt: Welt) -> None:  # noqa: F811 – Fixtures aus hub.live
    """Die gemerkte Version kann Sekunden alt sein: Frisch gerenderte Teile gehören nie unter sie."""
    alt = client.get(_stand_url(welt.sitzung)).json()["version"]
    welt.top5.result = "beschlossen"
    welt.top5.save(update_fields=["result"])
    antwort = client.get(_teile_url(welt.sitzung))
    assert antwort.status_code == 200
    neu = _version(welt.sitzung)
    assert neu != alt
    assert antwort["X-Sitzung-Version"] == neu
    assert cache.get(sitzung_stand.teile_schluessel(welt.sitzung.pk, alt)) is None
    assert cache.get(sitzung_stand.teile_schluessel(welt.sitzung.pk, neu)) == antwort.content.decode()
    assert client.get(_stand_url(welt.sitzung)).json()["version"] == neu, "die Version im Cache ist aufgefrischt"


def test_teile_rendert_nur_ein_abruf_zugleich(client: Client, welt: Welt) -> None:  # noqa: F811 – Fixtures aus hub.live
    cache.add(sitzung_stand.sperre_schluessel(welt.sitzung.pk), 1, sitzung_stand.SPERRE_SEKUNDEN)
    antwort = client.get(_teile_url(welt.sitzung))
    assert antwort.status_code == 503
    assert antwort["Retry-After"] and antwort["Cache-Control"] == "no-store"
    assert client.get(_stand_url(welt.sitzung)).status_code == 200
    cache.delete(sitzung_stand.sperre_schluessel(welt.sitzung.pk))
    assert client.get(_teile_url(welt.sitzung)).status_code == 200
    assert cache.get(sitzung_stand.sperre_schluessel(welt.sitzung.pk)) is None, "Sperre wieder frei"


def sitzung_stand_bereiche() -> list[str]:
    return ["sitzung-kopfzeile", "sitzung-tagesordnung", "sitzung-hinweise"]


def test_sitzungsseite_fragt_nur_heute(client: Client, welt: Welt) -> None:  # noqa: F811 – Fixtures aus hub.live
    seite = client.get(reverse("insight_core:insight:meeting_detail", args=[welt.sitzung.pk])).content.decode()
    assert f'data-sitzung-stand="{_stand_url(welt.sitzung)}"' in seite
    assert f'data-sitzung-teile="{_teile_url(welt.sitzung)}"' in seite
    for kennung_ in sitzung_stand_bereiche():
        assert f'id="{kennung_}"' in seite

    welt.sitzung.start = timezone.now() - timedelta(days=30)
    welt.sitzung.save(update_fields=["start"])
    cache.clear()
    seite = client.get(reverse("insight_core:insight:meeting_detail", args=[welt.sitzung.pk])).content.decode()
    assert "data-sitzung-stand" not in seite, "vergangene Sitzung: kein Abruf"
    assert 'id="sitzung-tagesordnung"' in seite


def test_nachfragen() -> None:
    jetzt_ = timezone.make_aware(datetime(2026, 12, 7, 18, 0))

    def sitzung(start: Any, ende: Any = None, abgesagt: bool = False) -> OParlMeeting:
        return OParlMeeting(start=start, end=ende, cancelled=abgesagt)

    stunde = timedelta(hours=1)
    assert sitzung_stand.nachfragen(sitzung(jetzt_ + 2 * stunde), jetzt_, None), "heute, noch nicht begonnen"
    assert sitzung_stand.nachfragen(sitzung(jetzt_ - 3 * stunde), jetzt_, None)
    assert not sitzung_stand.nachfragen(sitzung(jetzt_ + 30 * stunde), jetzt_, None), "morgen"
    assert not sitzung_stand.nachfragen(sitzung(jetzt_ - 3 * stunde, abgesagt=True), jetzt_, None)
    assert not sitzung_stand.nachfragen(sitzung(None), jetzt_, None)
    # Über Mitternacht: bis zwei Stunden nach dem Ende bzw. acht Stunden nach Beginn ohne Ende
    nachts = jetzt_ + 7 * stunde  # 01:00 Uhr am Folgetag
    assert sitzung_stand.nachfragen(sitzung(jetzt_ - stunde, jetzt_ + 6 * stunde), nachts, None)
    assert not sitzung_stand.nachfragen(sitzung(jetzt_ - stunde, jetzt_ + 4 * stunde), nachts, None)
    assert sitzung_stand.nachfragen(sitzung(jetzt_), nachts, None)
    # Während der Übertragung immer
    assert sitzung_stand.nachfragen(sitzung(jetzt_ - 30 * stunde), jetzt_, BroadcastStatus.LIVE)
