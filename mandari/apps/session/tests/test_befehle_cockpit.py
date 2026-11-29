# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungscockpit als Befehle (Issue #1589, ``apps/session/befehle/cockpit.py``).

Jede Aktion des Cockpits ist ein Befehl. Geprüft werden beide Wege: die Seite (POST ``aktion`` an
``…/cockpit/aktion/``, Antwort mit dem neuen Stand und der Meldung als Hinweis) und die gemeinsame Schnittstelle, dazu
Ablehnungen: Steuerungsrecht fehlt (403), Sitzung eines anderen Mandanten oder nichtöffentlich ohne NÖ-Recht (404),
ungültiger Inhalt (422) und eine Aktion, die im Stand der Sitzung nicht möglich ist (409 mit dem Satz des Cockpits).
Die Regeln selbst prüfen ``test_sitzungscockpit.py``, ``test_hybridregel.py``, ``test_landesrecht.py``,
``test_zaehlregel_stimmen.py`` und ``test_stoerung_zum_abstimmungszeitpunkt.py``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import time
from typing import Any

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.session import befehle
from apps.session.befehle import cockpit as c
from apps.session.models import (
    SessionAgendaItem,
    SessionAttendance,
    SessionAttendanceDisruption,
    SessionAuditLog,
    SessionMeeting,
    SessionOrganization,
    SessionProtocol,
    SessionTenant,
    SessionUser,
)
from apps.session.services import cockpit_service
from apps.session.tests._niederschrift import client, nutzer, person
from hub.commands import get_dispatcher

pytestmark = pytest.mark.django_db

LEITUNG = ("view_meetings", "conduct_meetings", "view_non_public_meetings")
ALLE = [
    (c.EROEFFNEN, c.sitzung_eroeffnen),
    (c.SCHLIESSEN, c.sitzung_schliessen),
    (c.UNTERBRECHEN, c.sitzung_unterbrechen),
    (c.FORTSETZEN, c.unterbrechung_beenden),
    (c.AUFRUFEN, c.top_aufrufen),
    (c.NAECHSTER, c.naechster_top),
    (c.BEENDEN, c.top_beenden),
    (c.VERTAGEN, c.top_vertagen),
    (c.ABSTIMMUNG_OEFFNEN, c.abstimmung_oeffnen),
    (c.ABSTIMMUNG_ABBRECHEN, c.abstimmung_abbrechen),
    (c.ABSTIMMUNG_SCHLIESSEN, c.abstimmung_schliessen),
    (c.ANWESENHEIT, c.anwesenheit_wechseln),
    (c.STOERUNG_BEGINN, c.stoerung_vermerken),
    (c.STOERUNG_ENDE, c.stoerung_beenden),
]


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def uhr(monkeypatch: pytest.MonkeyPatch) -> list[time]:
    """Gestellte Uhr des Cockpits: ``uhr[0]`` ist „jetzt“."""
    jetzt = [time(18, 0)]
    monkeypatch.setattr(cockpit_service, "_now", lambda: jetzt[0])
    return jetzt


@dataclass
class Welt:
    tenant: SessionTenant
    sitzung: SessionMeeting
    eins: SessionAgendaItem
    zwei: SessionAgendaItem
    zeile: SessionAttendance
    leitung: SessionUser

    @property
    def aktion(self) -> str:
        return f"/session/{self.tenant.slug}/meetings/{self.sitzung.pk}/cockpit/aktion/"

    def api(self, befehl: str, inhalt: dict[str, Any], user: SessionUser | None = None) -> Any:
        return client(user or self.leitung).post(
            f"/api/mandari/v1/session/{self.tenant.slug}/befehle/{befehl}/v1",
            data=json.dumps({"meeting": str(self.sitzung.pk), **inhalt}),
            content_type="application/json",
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )

    def neu(self) -> SessionMeeting:
        return SessionMeeting.objects.get(pk=self.sitzung.pk)


@pytest.fixture
def welt() -> Welt:
    tenant = SessionTenant.objects.create(name="Stadt Cockpit", slug="cockpit")
    rat = SessionOrganization.objects.create(tenant=tenant, name="Rat")
    sitzung = SessionMeeting.objects.create(
        tenant=tenant, name="Ratssitzung", organization=rat, start=timezone.now(), format="hybrid"
    )
    eins = SessionAgendaItem.objects.create(meeting=sitzung, number="1", name="Eröffnung", order=1)
    zwei = SessionAgendaItem.objects.create(meeting=sitzung, number="2", name="Radweg", order=2)
    zeile = SessionAttendance.objects.create(
        meeting=sitzung, person=person(tenant, "Amsel"), status="invited", participation_mode="remote"
    )
    return Welt(tenant, sitzung, eins, zwei, zeile, nutzer(tenant, "leitung", *LEITUNG))


@pytest.mark.parametrize(("name", "fachfunktion"), ALLE)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: Any) -> None:
    assert get_dispatcher().handlers[(name, 1)].__wrapped__ is fachfunktion  # type: ignore[attr-defined]
    assert get_dispatcher().exposure(name, 1) == befehle.FREIGABE


def test_jede_aktion_der_seite_hat_ihren_befehl() -> None:
    assert set(c.AKTIONEN) == set(cockpit_service.ACTIONS)


# =============================================================================
# Oberfläche
# =============================================================================


def _seite(welt: Welt, aktion: str, *, htmx: bool = True, **daten: Any) -> Any:
    felder = {"aktion": aktion, **{name: str(wert) for name, wert in daten.items()}}
    kopf = {"HX-Request": "true"} if htmx else {}
    return client(welt.leitung).post(welt.aktion, felder, headers=kopf)


def _hinweis(antwort: Any) -> dict[str, str]:
    return dict(json.loads(antwort["HX-Trigger"])["showToast"])


class TestOberflaeche:
    def test_ablauf_einer_sitzung(self, welt: Welt, uhr: list[time]) -> None:
        assert _hinweis(_seite(welt, "top_aufrufen", item=welt.eins.pk)) == {
            "message": "Sitzung eröffnet. TOP 1 aufgerufen (18:00 Uhr).",
            "type": "success",
        }
        uhr[0] = time(18, 5)
        assert _hinweis(_seite(welt, "anwesenheit", attendance=welt.zeile.pk, wechsel="kommt"))["message"] == (
            "P Amsel ist ab 18:05 Uhr anwesend."
        )
        _seite(welt, "stoerung_beginn", attendance=welt.zeile.pk, cause="audio", note="telefonisch gemeldet")
        stoerung = SessionAttendanceDisruption.objects.get(attendance=welt.zeile)
        assert (stoerung.cause, stoerung.note, stoerung.started_at) == ("audio", "telefonisch gemeldet", time(18, 5))
        uhr[0] = time(18, 10)
        _seite(welt, "stoerung_ende", disruption=stoerung.pk)
        _seite(welt, "abstimmung_oeffnen", item=welt.eins.pk, voting_method="summary")
        geschlossen = _seite(
            welt, "abstimmung_schliessen", item=welt.eins.pk, vote_result="approved", votes_yes=1, votes_no=0
        )
        assert _hinweis(geschlossen)["message"].startswith("TOP 1: Angenommen (Ja 1 / Nein 0 / Enthaltung 0)")
        _seite(welt, "naechster_top")
        _seite(welt, "top_vertagen", item=welt.zwei.pk)
        uhr[0] = time(18, 30)
        _seite(welt, "sitzung_schliessen")

        sitzung = welt.neu()
        assert sitzung.meeting_state == "completed" and sitzung.actual_end is not None
        eins, zwei = (SessionAgendaItem.objects.get(pk=top.pk) for top in (welt.eins, welt.zwei))
        assert (eins.vote_result, eins.start_time, eins.end_time) == ("approved", time(18, 0), time(18, 10))
        assert (zwei.vote_result, zwei.end_time) == ("deferred", time(18, 10))
        assert SessionAuditLog.objects.filter(object_id=eins.pk, action="vote_result").exists()

    def test_abgewiesen_nur_die_meldung(self, welt: Welt) -> None:
        antwort = _seite(welt, "sitzung_schliessen")
        assert antwort["HX-Reswap"] == "none"
        assert _hinweis(antwort) == {"message": "Die Sitzung ist nicht eröffnet.", "type": "error"}
        unbekannt = _seite(welt, "zaubern")
        assert _hinweis(unbekannt) == {"message": "Unbekannte Aktion.", "type": "error"}

    def test_ohne_javascript_mit_weiterleitung(self, welt: Welt) -> None:
        antwort = _seite(welt, "sitzung_eroeffnen", htmx=False)
        assert antwort.status_code == 302 and antwort["Location"].endswith("/cockpit/")
        assert welt.neu().meeting_state == "in_progress"


# =============================================================================
# Schnittstelle
# =============================================================================


class TestSchnittstelle:
    def test_sitzung_und_tagesordnung(self, welt: Welt, uhr: list[time]) -> None:
        eroeffnet = welt.api(c.EROEFFNEN, {})
        assert eroeffnet.status_code == 201, eroeffnet.content
        # Der tatsächliche Beginn folgt der echten Uhr, nicht der gestellten des Cockpits
        beginn = timezone.localtime(welt.neu().actual_start)
        assert eroeffnet.json()["data"] == {"meldung": f"Sitzung um {beginn:%H:%M} Uhr eröffnet.", "stufe": "success"}
        assert welt.api(c.AUFRUFEN, {"agendaitem": str(welt.eins.pk)}).status_code == 201
        assert welt.api(c.UNTERBRECHEN, {}).json()["data"]["stufe"] == "info"
        assert welt.neu().interrupted_at is not None
        assert welt.api(c.FORTSETZEN, {}).status_code == 201
        uhr[0] = time(18, 20)
        assert welt.api(c.NAECHSTER, {}).status_code == 201
        assert SessionAgendaItem.objects.get(pk=welt.zwei.pk).start_time == time(18, 20)
        assert welt.api(c.BEENDEN, {"agendaitem": str(welt.zwei.pk)}).status_code == 201
        assert welt.api(c.SCHLIESSEN, {}).status_code == 201
        assert welt.neu().meeting_state == "completed"

    def test_abstimmung(self, welt: Welt) -> None:
        top = {"agendaitem": str(welt.eins.pk)}
        welt.api(c.AUFRUFEN, top)
        assert welt.api(c.ABSTIMMUNG_OEFFNEN, {**top, "voting_method": "summary"}).status_code == 201
        assert welt.api(c.ABSTIMMUNG_ABBRECHEN, top).status_code == 201
        welt.api(c.ABSTIMMUNG_OEFFNEN, {**top, "voting_method": "summary"})
        ohne_stimmen = welt.api(c.ABSTIMMUNG_SCHLIESSEN, {**top, "vote_result": "approved"})
        assert ohne_stimmen.status_code == 409
        assert ohne_stimmen.json()["detail"].startswith("Bitte die Stimmen eintragen")
        geschlossen = welt.api(
            c.ABSTIMMUNG_SCHLIESSEN, {**top, "vote_result": "rejected", "votes_yes": 0, "votes_no": 1}
        )
        assert geschlossen.status_code == 201, geschlossen.content
        assert SessionAgendaItem.objects.get(pk=welt.eins.pk).vote_result == "rejected"
        assert welt.api(c.VERTAGEN, {"agendaitem": str(welt.zwei.pk)}).status_code == 201
        assert SessionAgendaItem.objects.get(pk=welt.zwei.pk).vote_result == "deferred"

    def test_anwesenheit_und_stoerung(self, welt: Welt, uhr: list[time]) -> None:
        zeile = {"attendance": str(welt.zeile.pk)}
        assert welt.api(c.ANWESENHEIT, {**zeile, "change": "present"}).status_code == 201
        uhr[0] = time(18, 30)
        assert welt.api(c.ANWESENHEIT, {**zeile, "change": "leave"}).status_code == 201
        uhr[0] = time(18, 45)
        zurueck = welt.api(c.ANWESENHEIT, {**zeile, "change": "return"})
        assert zurueck.json()["data"]["meldung"] == "P Amsel ist ab 18:45 Uhr wieder anwesend."
        vermerkt = welt.api(c.STOERUNG_BEGINN, {**zeile, "cause": "video", "responsibility": "municipality"})
        assert vermerkt.status_code == 201 and vermerkt.json()["data"]["stufe"] == "warning"
        stoerung = SessionAttendanceDisruption.objects.get(attendance=welt.zeile)
        assert stoerung.responsibility == "municipality"
        uhr[0] = time(18, 50)
        assert welt.api(c.STOERUNG_ENDE, {"disruption": str(stoerung.pk)}).status_code == 201
        stoerung.refresh_from_db()
        assert stoerung.ended_at == time(18, 50)

    def test_nicht_moeglich_409(self, welt: Welt) -> None:
        SessionProtocol.objects.create(meeting=welt.sitzung, status="approved")
        antwort = welt.api(c.EROEFFNEN, {})
        assert antwort.status_code == 409 and antwort.json()["type"].endswith(f"/{c.NICHT_MOEGLICH}")
        assert "genehmigt" in antwort.json()["detail"]

    def test_ungueltiger_inhalt_422(self, welt: Welt) -> None:
        antwort = welt.api(c.ANWESENHEIT, {"attendance": str(welt.zeile.pk), "change": "zaubern"})
        assert antwort.status_code == 422 and antwort.json()["type"].endswith("/validierung")
        ohne_top = welt.api(c.AUFRUFEN, {})
        assert ohne_top.status_code == 422

    def test_ohne_steuerungsrecht_403(self, welt: Welt) -> None:
        leser = nutzer(welt.tenant, "leser", "view_meetings")
        antwort = welt.api(c.EROEFFNEN, {}, user=leser)
        assert antwort.status_code == 403 and antwort.json()["detail"] == befehle.KEIN_RECHT
        assert welt.neu().meeting_state == "draft"

    def test_fremde_und_nichtoeffentliche_404(self, welt: Welt) -> None:
        ohne_noe = nutzer(welt.tenant, "ohne-noe", "view_meetings", "conduct_meetings")
        SessionMeeting.objects.filter(pk=welt.sitzung.pk).update(is_public=False)
        antwort = welt.api(c.EROEFFNEN, {}, user=ohne_noe)
        assert antwort.status_code == 404 and antwort.json()["detail"] == c.SITZUNG_UNBEKANNT

        anderer = SessionTenant.objects.create(name="Stadt Fremd", slug="fremd")
        fremde_leitung = nutzer(anderer, "fremd", *LEITUNG)
        fremd = client(fremde_leitung).post(
            f"/api/mandari/v1/session/{anderer.slug}/befehle/{c.EROEFFNEN}/v1",
            data=json.dumps({"meeting": str(welt.sitzung.pk)}),
            content_type="application/json",
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        assert fremd.status_code == 404
        # Ein TOP einer anderen Sitzung gehört nicht zu dieser
        andere_sitzung = SessionMeeting.objects.create(
            tenant=welt.tenant, name="Andere", organization=welt.sitzung.organization, start=timezone.now()
        )
        fremder_top = SessionAgendaItem.objects.create(meeting=andere_sitzung, number="1", name="Anderes", order=1)
        top = welt.api(c.AUFRUFEN, {"agendaitem": str(fremder_top.pk)})
        assert top.status_code == 404 and top.json()["detail"] == c.TOP_UNBEKANNT
        assert welt.neu().meeting_state == "draft"
