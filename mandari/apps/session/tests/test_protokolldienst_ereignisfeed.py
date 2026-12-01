# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Externe Sitzungsdienste über die Drehscheibe (Issue #1592, ``docs/PROTOKOLLDIENST.md``, Abschnitt „Ereignisfeed“).

- **Cockpit → Journal:** TOP-Aufruf als ``ris.broadcast.agenda_item_started`` (Herkunft ``sitzungsleitung``), Pause und
  ihr Ende als ``ris.broadcast.paused`` und ``ris.broadcast.resumed``. Der nichtöffentliche Teil erscheint nur als
  Pause, ohne TOP; nichts ohne freigeschaltete Schnittstelle oder ohne eingeschaltete Anbindung.
- **Vorschläge → Journal:** ``ris.protocol.draft_proposed``, ``draft_accepted`` und ``draft_rejected``, nur Kennungen,
  ``intern`` bzw. beim nichtöffentlichen TOP ``nichtoeffentlich``; Übernehmen und Verwerfen über die Oberfläche und
  über die Schnittstelle.
- **Ereignisfeed** ``GET /api/mandari/v1/protokolldienst/<mandant>/ereignisse/``: Ablauf, Ergebnisse und Rückmeldung zu
  öffentlichen TOPs, nie Nichtöffentliches; OParl-Kennungen von Sitzung und TOP; Seiten und Cursor; nur für ein
  gebundenes Dienstkonto mit dem Scope ``sitzungsereignisse:lesen`` (401, 403); ohne Session-Ereignisse 404, ein
  abgelaufener Cursor 410.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest
from django.core.cache import cache
from django.db.models import Max
from django.test import Client
from django.utils import timezone
from mandari_oparl.ids import canonical_id

from apps.accounts.oidc import catalog
from apps.accounts.tests import oidc_hilfen as h
from apps.common.models import IdentifierBase
from apps.events.models import Event
from apps.session.befehle import protokolldienst as pd
from apps.session.models import (
    SessionAgendaItem,
    SessionNiederschriftVorschlag,
    SessionProtokolldienst,
    SessionProtokolldienstMeldung,
    SessionTenant,
)
from apps.session.protokolldienst import einstellungen
from apps.session.services import cockpit_service
from apps.session.tests._niederschrift import client, nutzer
from apps.session.tests.test_protokolldienst_rueckweg import ENTWURF, NOE_ENTWURF, Welt, dienstkonto
from hub.api import changes, ereignisfeed

pytestmark = pytest.mark.django_db

Vorschlag = SessionNiederschriftVorschlag
SITE = "https://mandari.example"
FEED = catalog.SITZUNGSEREIGNISSE_LESEN
ABLAUF = "ris.broadcast."
ENTWUERFE = ("ris.protocol.draft_proposed", "ris.protocol.draft_accepted", "ris.protocol.draft_rejected")
PROTOKOLLFUEHRUNG = ("view_meetings", "view_protocols", "edit_protocols", "view_non_public_meetings")
COCKPIT = {"view_meetings", "conduct_meetings", "view_non_public_meetings"}


@pytest.fixture(autouse=True)
def _umgebung(settings: Any) -> Iterator[None]:
    cache.clear()
    settings.SITE_URL = SITE
    settings.SESSION_EVENTS = "aktiv"
    IdentifierBase.objects.update_or_create(pk=1, defaults={"url": SITE})
    with h.eingeschaltet():
        yield
    cache.clear()


class Feld(Welt):
    """Welt des Rückwegs mit freigeschalteter Schnittstelle, Einwohnerfragestunde und Token für den Feed."""

    def __init__(self, slug: str = "feed", *, freigeschaltet: bool = True, angebunden: bool = True) -> None:
        super().__init__(slug, angebunden=angebunden)
        if freigeschaltet:
            SessionTenant.objects.filter(pk=self.tenant.pk).update(oparl_public_since=timezone.now())
            self.tenant.refresh_from_db()
        self.top_efs = SessionAgendaItem.objects.create(
            meeting=self.meeting,
            number="6",
            name="Einwohnerfragestunde",
            order=3,
            kind=SessionAgendaItem.KIND_RESIDENTS_QUESTIONS,
        )
        self.feed_token = h.access_token(dienstkonto(self.tenant, scopes=[FEED]), None, scope=FEED)

    def kennung(self, kind: str, pk: Any, zusatz: str = "") -> str:
        return str(canonical_id(f"{SITE}/session/{self.tenant.slug}/api/oparl/{kind}/{pk}/{zusatz}"))

    def cockpit(self, aktion: str, item: SessionAgendaItem | None = None) -> None:
        self.meeting.refresh_from_db()
        daten = {"item": str(item.pk)} if item is not None else {}
        cockpit_service.perform(self.meeting, aktion, daten, permissions=COCKPIT, session_user=None)

    def feed(self, token: str | None = None, **parameter: str) -> Any:
        _nummerieren()
        kopf = {"Authorization": f"Bearer {self.feed_token if token is None else token}"}
        return Client().get(f"/api/mandari/v1/protokolldienst/{self.tenant.slug}/ereignisse/", parameter, headers=kopf)


def _nummerieren() -> None:
    """Folgenummern wie der Sequenzierer nach dem Commit (in Schreibreihenfolge)."""
    hoechste = int(Event.objects.aggregate(hoechste=Max("seq"))["hoechste"] or 0)
    for pk in Event.objects.filter(seq__isnull=True).order_by("id").values_list("pk", flat=True):
        hoechste += 1
        Event.objects.filter(pk=pk).update(seq=hoechste)


def _start() -> int:
    return int(Event.objects.aggregate(hoechste=Max("id"))["hoechste"] or 0)


def _neu(seit: int, praefix: str = "") -> list[Event]:
    return list(Event.objects.filter(id__gt=seit, type__startswith=praefix).order_by("id"))


@pytest.fixture
def w() -> Feld:
    return Feld()


# =============================================================================
# Ablauf im Cockpit
# =============================================================================


def test_cockpit_meldet_den_ablauf_ohne_den_nichtoeffentlichen_teil(w: Feld) -> None:
    seit = _start()
    w.cockpit("top_aufrufen", w.top)
    w.cockpit("top_aufrufen", w.top_noe)
    w.cockpit("top_aufrufen", w.top)
    w.cockpit("sitzung_unterbrechen")
    w.cockpit("unterbrechung_beenden")
    w.cockpit("top_aufrufen", w.top_efs)

    ablauf = _neu(seit, ABLAUF)
    assert [(e.type, e.payload.get("number") or e.payload.get("reason")) for e in ablauf] == [
        ("ris.broadcast.agenda_item_started", "5"),
        ("ris.broadcast.paused", "nichtoeffentlich"),
        ("ris.broadcast.resumed", "nichtoeffentlich"),
        ("ris.broadcast.agenda_item_started", "5"),
        ("ris.broadcast.paused", "unterbrechung"),
        ("ris.broadcast.resumed", "unterbrechung"),
        ("ris.broadcast.agenda_item_started", "6"),
        ("ris.broadcast.paused", "einwohnerfragestunde"),
    ]
    uebertragung = w.kennung("meeting", w.meeting.pk, "broadcast")
    aufrufe = list(
        SessionProtokolldienstMeldung.objects.filter(
            meeting=w.meeting, kind=SessionProtokolldienstMeldung.TOP_AUFGERUFEN
        )
        .order_by("occurred_at")
        .values_list("pk", flat=True)
    )
    for event in ablauf:
        assert (event.visibility, event.tenant_ref, event.aggregate_type) == (
            "oeffentlich",
            f"session:{w.tenant.pk}",
            "Broadcast",
        )
        assert str(event.aggregate_id) == event.payload["broadcast"] == uebertragung
        assert event.payload["meeting"] == w.kennung("meeting", w.meeting.pk)
    gestartet = [e.payload for e in ablauf if e.type == "ris.broadcast.agenda_item_started"]
    assert [p["section"] for p in gestartet] == [str(pk) for pk in aufrufe]
    assert {p["origin"] for p in gestartet} == {"sitzungsleitung"}
    assert gestartet[0]["agenda_item"] == w.kennung("agendaitem", w.top.pk)
    # Kein öffentliches Ereignis nennt den nichtöffentlichen TOP
    oeffentlich = json.dumps([e.payload for e in _neu(seit) if e.visibility == "oeffentlich"])
    assert w.kennung("agendaitem", w.top_noe.pk) not in oeffentlich and str(w.top_noe.pk) not in oeffentlich


def test_ohne_freischaltung_oder_anbindung_kein_ablauf() -> None:
    gesperrt = Feld("ohne-freischaltung", freigeschaltet=False)
    seit = _start()
    gesperrt.cockpit("top_aufrufen", gesperrt.top)
    # Der Postausgang meldet weiter; öffentlich ist ohne freigeschaltete Schnittstelle nichts
    assert SessionProtokolldienstMeldung.objects.filter(meeting=gesperrt.meeting).exists()
    assert _neu(seit, ABLAUF) == []

    ohne = Feld("ohne-anbindung", angebunden=False)
    seit = _start()
    ohne.cockpit("top_aufrufen", ohne.top)
    assert _neu(seit, ABLAUF) == []


def test_ohne_session_ereignisse_kein_ablauf(w: Feld, settings: Any) -> None:
    settings.SESSION_EVENTS = "aus"
    seit = _start()
    w.cockpit("top_aufrufen", w.top)
    assert _neu(seit) == []
    assert SessionProtokolldienstMeldung.objects.filter(meeting=w.meeting).exists()


# =============================================================================
# Vorschläge
# =============================================================================


def test_vorschlaege_melden_nur_kennungen(w: Feld) -> None:
    seit = _start()
    assert w.senden().status_code == 201

    events = _neu(seit, "ris.protocol.")
    vorschlaege = {v.agenda_item_id: v for v in Vorschlag.objects.filter(meeting=w.meeting)}
    assert [(e.type, e.visibility, e.payload["agenda_item"]) for e in events] == [
        ("ris.protocol.draft_proposed", "intern", w.kennung("agendaitem", w.top.pk)),
        ("ris.protocol.draft_proposed", "nichtoeffentlich", w.kennung("agendaitem", w.top_noe.pk)),
    ]
    oeffentlicher = events[0]
    assert (oeffentlicher.aggregate_type, str(oeffentlicher.aggregate_id)) == (
        "Protocol",
        w.kennung("meeting", w.meeting.pk, "protocol"),
    )
    assert oeffentlicher.payload == {
        "proposal": str(vorschlaege[w.top.pk].pk),
        "meeting": w.kennung("meeting", w.meeting.pk),
        "agenda_item": w.kennung("agendaitem", w.top.pk),
        "source_document": "0b8f4c1e-2d3a-4e5f-9a6b-7c8d9e0f1a2b",
        "revision": 1,
    }
    texte = json.dumps([e.payload for e in events])
    assert ENTWURF not in texte and NOE_ENTWURF not in texte


def test_uebernehmen_ueber_die_oberflaeche_und_verwerfen_ueber_die_schnittstelle(w: Feld) -> None:
    w.senden()
    oeffentlich = Vorschlag.objects.get(agenda_item=w.top)
    geschuetzt = Vorschlag.objects.get(agenda_item=w.top_noe)
    c = client(nutzer(w.tenant, "protokoll", *PROTOKOLLFUEHRUNG))
    seit = _start()

    # Oberfläche
    adresse = f"/session/{w.tenant.slug}/meetings/{w.meeting.pk}/protocol/vorschlaege/{oeffentlich.pk}/uebernehmen/"
    assert c.post(adresse).status_code == 302
    # Schnittstelle
    antwort = c.post(
        f"/api/mandari/v1/session/{w.tenant.slug}/befehle/{pd.VERWERFEN}/v1",
        data=json.dumps({"meeting": str(w.meeting.pk), "proposal": str(geschuetzt.pk)}),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert antwort.status_code == 201, antwort.content

    events = [e for e in _neu(seit, "ris.protocol.") if e.type in ENTWUERFE]
    assert [(e.type, e.visibility, e.payload["proposal"]) for e in events] == [
        ("ris.protocol.draft_accepted", "intern", str(oeffentlich.pk)),
        ("ris.protocol.draft_rejected", "nichtoeffentlich", str(geschuetzt.pk)),
    ]
    # Nur Kennungen: dieselben Felder wie beim Übergeben
    assert {frozenset(e.payload) for e in events} == {
        frozenset({"proposal", "meeting", "agenda_item", "source_document", "revision"})
    }


def test_abgelehnte_entscheidung_meldet_nichts(w: Feld) -> None:
    w.senden()
    vorschlag = Vorschlag.objects.get(agenda_item=w.top)
    seit = _start()
    leser = client(nutzer(w.tenant, "leser", "view_meetings", "view_protocols"))
    leser.post(f"/session/{w.tenant.slug}/meetings/{w.meeting.pk}/protocol/vorschlaege/{vorschlag.pk}/verwerfen/")
    assert _neu(seit, "ris.protocol.") == []


# =============================================================================
# Ereignisfeed
# =============================================================================


def test_dienst_erfaehrt_ablauf_und_rueckmeldung_aus_dem_feed(w: Feld) -> None:
    w.cockpit("top_aufrufen", w.top)
    w.cockpit("top_aufrufen", w.top_noe)
    w.cockpit("top_aufrufen", w.top)
    w.senden()
    oeffentlich = Vorschlag.objects.get(agenda_item=w.top)
    c = client(nutzer(w.tenant, "protokoll", *PROTOKOLLFUEHRUNG))
    c.post(f"/session/{w.tenant.slug}/meetings/{w.meeting.pk}/protocol/vorschlaege/{oeffentlich.pk}/uebernehmen/")

    antwort = w.feed()

    assert antwort.status_code == 200, antwort.content
    assert antwort["Cache-Control"] == "private, no-store"
    daten = antwort.json()
    eintraege = daten["data"]
    typen = [e["type"] for e in eintraege]
    assert [t for t in typen if t.startswith(ABLAUF) or t in ENTWUERFE] == [
        "ris.broadcast.agenda_item_started",
        "ris.broadcast.paused",
        "ris.broadcast.resumed",
        "ris.broadcast.agenda_item_started",
        "ris.protocol.draft_proposed",
        "ris.protocol.draft_accepted",
    ]
    assert "ris.meeting.changed" in typen, "Beginn der Sitzung (meetingState) aus dem Feed"
    assert set(typen) <= {*ENTWUERFE, *changes_typen()}
    sitzung, top = einstellungen.sitzung_kennung(w.meeting), einstellungen.top_kennung(w.top)
    for eintrag in eintraege:
        assert set(eintrag) == {"cursor", "id", "type", "version", "occurred_at", "meeting", "agenda_item", "data"}
        assert eintrag["meeting"] in (sitzung, None), eintrag
        if eintrag["type"].startswith(ABLAUF) or eintrag["type"] in ENTWUERFE:
            assert eintrag["meeting"] == sitzung, eintrag
    gestartet = next(e for e in eintraege if e["type"] == "ris.broadcast.agenda_item_started")
    assert gestartet["agenda_item"] == top and gestartet["data"]["number"] == "5"
    vorgeschlagen = next(e for e in eintraege if e["type"] == "ris.protocol.draft_proposed")
    assert vorgeschlagen["agenda_item"] == top and vorgeschlagen["data"]["proposal"] == str(oeffentlich.pk)
    # Nichts aus dem nichtöffentlichen Teil, keine Texte
    inhalt = antwort.content.decode()
    assert str(w.top_noe.pk) not in inhalt and w.kennung("agendaitem", w.top_noe.pk) not in inhalt
    assert ENTWURF not in inhalt and NOE_ENTWURF not in inhalt
    assert daten["next"] is None and daten["cursor"] == eintraege[-1]["cursor"]


def changes_typen() -> set[str]:
    """Öffentliche Typen, die der Feed des Protokolldienstes ausgibt."""
    from apps.session.protokolldienst import ereignisse

    return {*ereignisse.AUSWAHL.oeffentlich, "ris.object.depublished"}


def test_seiten_und_cursor(w: Feld) -> None:
    w.cockpit("top_aufrufen", w.top)
    w.cockpit("top_aufrufen", w.top_noe)
    w.cockpit("top_aufrufen", w.top)
    alle = [e["id"] for e in w.feed().json()["data"]]
    assert len(alle) >= 4

    gelesen: list[str] = []
    seite = w.feed(limit="2").json()
    while True:
        gelesen += [e["id"] for e in seite["data"]]
        if seite["next"] is None:
            break
        assert "limit=2" in seite["next"]
        seite = w.feed(after=seite["cursor"], limit="2").json()
    assert gelesen == alle

    # Nichts Neues: leere Seite, derselbe Stand
    leer = w.feed(after=seite["cursor"]).json()
    assert leer["data"] == [] and leer["cursor"] == seite["cursor"] and leer["next"] is None
    # Danach Neues: genau das
    w.cockpit("sitzung_unterbrechen")
    neu = w.feed(after=seite["cursor"]).json()
    assert [e["type"] for e in neu["data"]] == ["ris.broadcast.paused"]


def test_ungueltiger_und_abgelaufener_cursor(w: Feld) -> None:
    w.cockpit("top_aufrufen", w.top)
    assert w.feed(after="kein-cursor").status_code == 400
    body_id = uuid.UUID(str(Event.objects.filter(type__startswith=ABLAUF).values_list("body_id", flat=True).first()))
    alt = changes.encode_cursor(body_id, 0, date(2020, 1, 1), f"{ereignisfeed.EPOCH}:session:{w.tenant.pk}")
    antwort = w.feed(after=alt)
    assert antwort.status_code == 410 and antwort.json()["type"].endswith("/cursor-abgelaufen")
    # Ein Cursor des Änderungsfeeds gilt hier nicht
    assert w.feed(after=changes.encode_cursor(body_id, 0, changes.today())).status_code == 410


def test_anmeldung_am_feed(w: Feld) -> None:
    w.cockpit("top_aufrufen", w.top)
    adresse = f"/api/mandari/v1/protokolldienst/{w.tenant.slug}/ereignisse/"
    assert Client().get(adresse).status_code == 401

    # Token nur für die Vorschläge, Person, anderer Mandant: 403
    person_app, _ = h.anwendung(name="Person", scopes=[catalog.RATSDATEN_LESEN])
    person = h.access_token(person_app, nutzer(w.tenant, "person", "view_meetings").user)
    fremd = Feld("fremd-feed")
    for token in (w.schluessel, person, fremd.feed_token):
        antwort = w.feed(token)
        assert antwort.status_code == 403, antwort.content
        assert "insufficient_scope" in antwort["WWW-Authenticate"]
    assert f'scope="{FEED}"' in w.feed(w.schluessel)["WWW-Authenticate"]

    # Ausgeschaltete Anbindung: 403
    SessionProtokolldienst.objects.filter(tenant=w.tenant).update(enabled=False)
    assert w.feed().status_code == 403


def test_ohne_session_ereignisse_kein_feed(w: Feld, settings: Any) -> None:
    settings.SESSION_EVENTS = "aus"
    antwort = w.feed()
    assert antwort.status_code == 404
    assert "SESSION_EVENTS" in antwort.json()["detail"]


def test_nur_die_eigenen_ereignisse(w: Feld) -> None:
    fremd = Feld("fremd-mandant")
    fremd.cockpit("top_aufrufen", fremd.top)
    fremd.senden()
    w.cockpit("top_aufrufen", w.top)

    eintraege = w.feed().json()["data"]

    assert eintraege and {e["meeting"] for e in eintraege} == {einstellungen.sitzung_kennung(w.meeting)}
    assert str(fremd.meeting.pk) not in json.dumps(eintraege)


def test_einstieg_nennt_den_feed(w: Feld) -> None:
    antwort = Client().get(
        f"/api/mandari/v1/protokolldienst/{w.tenant.slug}/", headers={"Authorization": f"Bearer {w.feed_token}"}
    )
    assert antwort.status_code == 200
    assert antwort.json()["ereignisse"].endswith(f"/api/mandari/v1/protokolldienst/{w.tenant.slug}/ereignisse/")
    # Mit dem Token für den Feed keine Vorschläge
    antwort = w.senden(schluessel=w.feed_token)
    assert antwort.status_code == 403 and "niederschrift:vorschlagen" in antwort["WWW-Authenticate"]
