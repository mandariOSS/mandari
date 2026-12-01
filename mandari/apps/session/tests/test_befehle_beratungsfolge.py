# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Beratungsfolge als Befehle (Issue #1589, ``apps/session/befehle/beratungsfolge.py``).

Stationen anlegen, ändern, entfernen, verschieben, terminieren und weiterleiten über beide Wege: das Formular der
Vorlagenseite und die gemeinsame Schnittstelle. Dazu die Ablehnungen (Recht fehlt, fremder Mandant, Vertrag) und die
fachlichen Regeln (Zielsitzung des Gremiums, Ergebnis nur nach der Freigabe, Terminieren nur freigegebener Vorlagen,
optimistische Sperre auf den TOP der Station). Die Wettläufe zwischen Laden und Speichern prüfen
``test_stationsergebnis_freigabe.py`` und ``test_terminieren_freigabe.py`` über dieselben Befehle.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.db.models import QuerySet
from django.utils import timezone

from apps.session.befehle import beratungsfolge as bf
from apps.session.models import (
    SessionAgendaItem,
    SessionConsultation,
    SessionMeeting,
    SessionOrganization,
    SessionPaper,
    SessionTenant,
)

from .befehle_hilfen import api, formular, konto, pruefe_ablehnungen, pruefe_freigabe

pytestmark = pytest.mark.django_db

ALLE = [
    (bf.ANLEGEN, bf.anlegen),
    (bf.AENDERN, bf.aendern),
    (bf.LOESCHEN, bf.loeschen),
    (bf.VERSCHIEBEN, bf.verschieben),
    (bf.TERMINIEREN, bf.terminieren),
    (bf.WEITERLEITEN, bf.weiterleiten),
]


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@dataclass
class Welt:
    tenant: SessionTenant
    fremd: SessionTenant
    ausschuss: SessionOrganization
    rat: SessionOrganization
    sitzung: SessionMeeting
    ratssitzung: SessionMeeting
    paper: SessionPaper
    dienst: Any

    def url(self, pfad: str) -> str:
        return f"/session/{self.tenant.slug}{pfad}"

    def station(self, **felder: Any) -> SessionConsultation:
        werte = {"paper": self.paper, "organization": self.ausschuss, "order": 1, **felder}
        return SessionConsultation.objects.create(**werte)


@pytest.fixture
def welt() -> Welt:
    tenant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")
    fremd = SessionTenant.objects.create(name="Stadt Fremdstadt", slug="fremdstadt")
    ausschuss = SessionOrganization.objects.create(tenant=tenant, name="Bauausschuss", organization_type="committee")
    rat = SessionOrganization.objects.create(tenant=tenant, name="Rat", organization_type="council")
    start = timezone.now() + timedelta(days=14)
    sitzung = SessionMeeting.objects.create(tenant=tenant, name="Bauausschuss", organization=ausschuss, start=start)
    ratssitzung = SessionMeeting.objects.create(
        tenant=tenant, name="Rat", organization=rat, start=start + timedelta(days=7)
    )
    paper = SessionPaper.objects.create(tenant=tenant, name="Radweg Hauptstraße", status="approved")
    dienst = konto(tenant, can_edit_papers=True, can_edit_meetings=True, can_view_non_public_papers=True)
    return Welt(tenant, fremd, ausschuss, rat, sitzung, ratssitzung, paper, dienst)


@pytest.mark.parametrize(("name", "fachfunktion"), ALLE)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: Any) -> None:
    pruefe_freigabe(name, fachfunktion)


@pytest.mark.parametrize("name", [name for name, _ in ALLE])
def test_ablehnungen_jedes_befehls(welt: Welt, name: str) -> None:
    pruefe_ablehnungen(welt.tenant, welt.fremd, name, is_admin=True)


# =============================================================================
# Planen
# =============================================================================


def test_anlegen_ueber_beide_wege(welt: Welt) -> None:
    user = welt.dienst[0]
    antwort, meldungen = formular(
        user,
        welt.url(f"/papers/{welt.paper.pk}/consultations/add/"),
        {"organization": str(welt.ausschuss.pk), "role": "preliminary", "meeting": str(welt.sitzung.pk)},
    )
    assert antwort["Location"] == welt.url(f"/papers/{welt.paper.pk}/")
    assert meldungen == ["Beratungsstation 1 (Bauausschuss, Vorberatung) wurde angelegt."]

    antwort = api(
        user,
        welt.tenant,
        bf.ANLEGEN,
        {"paper": str(welt.paper.pk), "organization": str(welt.rat.pk), "role": "decision"},
    )
    assert antwort.status_code == 201, antwort.content
    station = SessionConsultation.objects.get(pk=antwort.json()["aggregate_id"])
    assert (station.order, station.authoritative, station.meeting_id) == (2, True, None)


def test_anlegen_regeln(welt: Welt) -> None:
    user = welt.dienst[0]
    fremdes = SessionOrganization.objects.create(tenant=welt.fremd, name="Rat", organization_type="council")
    _, meldungen = formular(user, welt.url(f"/papers/{welt.paper.pk}/consultations/add/"), {"organization": ""})
    assert meldungen == [bf.GREMIUM_FEHLT]
    antwort = api(user, welt.tenant, bf.ANLEGEN, {"paper": str(welt.paper.pk), "organization": str(fremdes.pk)})
    assert antwort.status_code == 422 and antwort.json()["detail"] == bf.GREMIUM_FEHLT

    # Die Zielsitzung gehört zu einem anderen Gremium
    inhalt = {"paper": str(welt.paper.pk), "organization": str(welt.ausschuss.pk), "meeting": str(welt.ratssitzung.pk)}
    antwort = api(user, welt.tenant, bf.ANLEGEN, inhalt)
    assert antwort.status_code == 422
    assert antwort.json()["errors"] == [{"pointer": "/meeting", "detail": bf.SITZUNG_FREMD}]
    assert not SessionConsultation.objects.exists()


def test_aendern_ueber_beide_wege(welt: Welt) -> None:
    user = welt.dienst[0]
    station = welt.station()
    _, meldungen = formular(
        user,
        welt.url(f"/consultations/{station.pk}/update/"),
        {"role": "decision", "meeting": str(welt.sitzung.pk), "authoritative": "1", "result": "pending"},
    )
    assert meldungen == ["Beratungsstation 1 wurde aktualisiert."]
    station.refresh_from_db()
    assert (station.role, station.meeting_id, station.authoritative) == ("decision", welt.sitzung.pk, True)

    antwort = api(user, welt.tenant, bf.AENDERN, {"consultation": str(station.pk), "result": "approved"})
    assert antwort.status_code == 201, antwort.content
    station.refresh_from_db()
    assert (station.result, station.role) == ("approved", "decision")


def test_aendern_regeln(welt: Welt) -> None:
    user = welt.dienst[0]
    SessionPaper.objects.filter(pk=welt.paper.pk).update(status="draft")
    station = welt.station()
    antwort = api(user, welt.tenant, bf.AENDERN, {"consultation": str(station.pk), "result": "approved"})
    assert antwort.status_code == 409 and antwort.json()["type"].endswith("/nicht-freigegeben")

    top = SessionAgendaItem.objects.create(meeting=welt.sitzung, number="1", name="Radweg", paper=welt.paper)
    SessionConsultation.objects.filter(pk=station.pk).update(agenda_item=top, meeting=welt.sitzung)
    # Gelesen ohne TOP, gespeichert mit: Zielsitzung und Ergebnis galten einem anderen Stand
    antwort = api(user, welt.tenant, bf.AENDERN, {"consultation": str(station.pk), "expected_agenda_item": None})
    assert antwort.status_code == 409 and antwort.json()["detail"] == bf.STATION_GEAENDERT
    antwort = api(user, welt.tenant, bf.AENDERN, {"consultation": str(station.pk), "meeting": None})
    assert antwort.status_code == 422 and antwort.json()["detail"] == bf.SITZUNG_FEST


def test_entfernen_und_verschieben_ueber_beide_wege(welt: Welt) -> None:
    user = welt.dienst[0]
    erste = welt.station()
    zweite = welt.station(organization=welt.rat, order=2)
    dritte = welt.station(organization=welt.rat, order=3, role="decision")

    antwort, meldungen = formular(user, welt.url(f"/consultations/{dritte.pk}/move/"), {"direction": "up"})
    assert antwort["Location"] == welt.url(f"/papers/{welt.paper.pk}/") and meldungen == []
    dritte.refresh_from_db()
    zweite.refresh_from_db()
    assert (dritte.order, zweite.order) == (2, 3)

    antwort = api(user, welt.tenant, bf.VERSCHIEBEN, {"consultation": str(erste.pk), "direction": "up"})
    assert antwort.status_code == 201 and antwort.json()["data"] == {"order": 1, "moved": False}

    _, meldungen = formular(user, welt.url(f"/consultations/{erste.pk}/delete/"))
    assert meldungen == ["Station 1 (Bauausschuss) wurde aus der Beratungsfolge entfernt."]
    assert list(welt.paper.consultations.order_by("order").values_list("pk", "order")) == [
        (dritte.pk, 1),
        (zweite.pk, 2),
    ]
    antwort = api(user, welt.tenant, bf.LOESCHEN, {"consultation": str(zweite.pk)})
    assert antwort.status_code == 201
    assert list(welt.paper.consultations.values_list("pk", flat=True)) == [dritte.pk]


# =============================================================================
# Terminieren und Weiterleiten
# =============================================================================


def test_terminieren_ueber_beide_wege(welt: Welt) -> None:
    user = welt.dienst[0]
    station = welt.station(meeting=welt.sitzung)
    antwort, meldungen = formular(user, welt.url(f"/consultations/{station.pk}/schedule/"))
    assert antwort["Location"] == welt.url(f"/papers/{welt.paper.pk}/")
    station.refresh_from_db()
    top = station.agenda_item
    assert top is not None and top.meeting_id == welt.sitzung.pk
    datum = timezone.localtime(welt.sitzung.start).strftime("%d.%m.%Y")
    assert meldungen == [f"TOP {top.number} für Bauausschuss ({datum}) wurde aus der Beratungsfolge angelegt."]
    welt.paper.refresh_from_db()
    assert welt.paper.status == "scheduled"

    _, meldungen = formular(user, welt.url(f"/consultations/{station.pk}/schedule/"))
    assert meldungen == [bf.SCHON_TERMINIERT]

    ohne_sitzung = welt.station(organization=welt.rat, order=2)
    inhalt = {"consultation": str(ohne_sitzung.pk), "meeting": str(welt.ratssitzung.pk)}
    antwort = api(user, welt.tenant, bf.TERMINIEREN, inhalt)
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"]["meeting"] == str(welt.ratssitzung.pk)
    assert SessionAgendaItem.objects.filter(meeting=welt.ratssitzung, paper=welt.paper).exists()


def test_terminieren_nur_freigegebener_vorlagen(welt: Welt) -> None:
    SessionPaper.objects.filter(pk=welt.paper.pk).update(status="draft")
    station = welt.station(meeting=welt.sitzung)
    antwort = api(welt.dienst[0], welt.tenant, bf.TERMINIEREN, {"consultation": str(station.pk)})
    assert antwort.status_code == 409 and "ist nicht freigegeben" in antwort.json()["detail"]
    ohne_sitzung = welt.station(organization=welt.rat, order=2)
    SessionPaper.objects.filter(pk=welt.paper.pk).update(status="approved")
    antwort = api(welt.dienst[0], welt.tenant, bf.TERMINIEREN, {"consultation": str(ohne_sitzung.pk)})
    assert antwort.status_code == 422 and antwort.json()["detail"] == bf.ZIELSITZUNG_FEHLT
    assert not SessionAgendaItem.objects.exists()


def test_weiterleiten_ueber_beide_wege(welt: Welt) -> None:
    user = welt.dienst[0]
    erste = welt.station(meeting=welt.sitzung, result="approved")
    zweite = welt.station(organization=welt.rat, order=2, meeting=welt.ratssitzung)

    antwort, meldungen = formular(user, welt.url(f"/consultations/{erste.pk}/forward/"))
    zweite.refresh_from_db()
    assert zweite.agenda_item is not None
    assert len(meldungen) == 1 and meldungen[0].endswith("wurde aus der Beratungsfolge angelegt.")

    _, meldungen = formular(user, welt.url(f"/consultations/{erste.pk}/forward/"))
    assert meldungen == ["Station 2 (Rat) ist bereits terminiert."]
    antwort = api(user, welt.tenant, bf.WEITERLEITEN, {"consultation": str(zweite.pk)})
    assert antwort.status_code == 409 and antwort.json()["type"].endswith("/ohne-ergebnis")
    SessionConsultation.objects.filter(pk=zweite.pk).update(result="approved")
    antwort = api(user, welt.tenant, bf.WEITERLEITEN, {"consultation": str(zweite.pk)})
    assert antwort.status_code == 409 and antwort.json()["detail"] == bf.LETZTE_STATION


def _vertagt(welt: Welt) -> tuple[SessionConsultation, SessionAgendaItem]:
    """Station mit TOP im Bauausschuss, dort vertagt (das Ergebnis schreibt der TOP an die Station zurück)."""
    station = welt.station(meeting=welt.sitzung)
    api(welt.dienst[0], welt.tenant, bf.TERMINIEREN, {"consultation": str(station.pk)})
    station.refresh_from_db()
    top = station.agenda_item
    assert top is not None
    top.vote_result = "deferred"
    top.save()
    station.refresh_from_db()
    assert station.result == "deferred"
    return station, top


def test_vertagte_station_bleibt_offen_und_wird_nicht_weitergeleitet(welt: Welt) -> None:
    """Issue #592: „Vertagt“ ist kein Ergebnis der Station; weiterleiten geht erst nach der erneuten Beratung."""
    station, _ = _vertagt(welt)
    welt.station(organization=welt.rat, order=2, meeting=welt.ratssitzung)
    assert station.is_deferred and not station.is_done

    antwort = api(welt.dienst[0], welt.tenant, bf.WEITERLEITEN, {"consultation": str(station.pk)})
    assert antwort.status_code == 409 and antwort.json()["type"].endswith("/ohne-ergebnis")
    assert not SessionAgendaItem.objects.filter(meeting=welt.ratssitzung).exists()


def test_vertagte_station_erneut_terminieren_ueber_beide_wege(welt: Welt) -> None:
    """Issue #592: neue Station desselben Gremiums direkt dahinter, die vertagte bleibt mit ihrem TOP stehen."""
    user = welt.dienst[0]
    station, vertagter_top = _vertagt(welt)
    rat = welt.station(organization=welt.rat, order=2, meeting=welt.ratssitzung)
    spaeter = SessionMeeting.objects.create(
        tenant=welt.tenant,
        name="Bauausschuss",
        organization=welt.ausschuss,
        start=welt.sitzung.start + timedelta(days=28),
    )

    # Ohne neue Sitzung und mit der Sitzung, in der vertagt wurde, entsteht nichts
    antwort = api(user, welt.tenant, bf.TERMINIEREN, {"consultation": str(station.pk)})
    assert antwort.status_code == 422 and antwort.json()["detail"] == bf.NEUE_SITZUNG_FEHLT
    antwort = api(user, welt.tenant, bf.TERMINIEREN, {"consultation": str(station.pk), "meeting": str(welt.sitzung.pk)})
    assert antwort.status_code == 422 and antwort.json()["detail"] == bf.GLEICHE_SITZUNG
    antwort = api(
        user, welt.tenant, bf.TERMINIEREN, {"consultation": str(station.pk), "meeting": str(welt.ratssitzung.pk)}
    )
    assert antwort.status_code == 422 and antwort.json()["detail"] == bf.SITZUNG_FREMD
    assert SessionAgendaItem.objects.filter(paper=welt.paper).count() == 1

    _, meldungen = formular(user, welt.url(f"/consultations/{station.pk}/schedule/"), {"meeting": str(spaeter.pk)})
    assert len(meldungen) == 1 and meldungen[0].endswith("wurde aus der Beratungsfolge angelegt.")

    # Die vertagte Station bleibt unverändert; dahinter die neue, der Rat rückt nach
    station.refresh_from_db()
    assert (station.agenda_item_id, station.result, station.order) == (vertagter_top.pk, "deferred", 1)
    neu = SessionConsultation.objects.get(paper=welt.paper, organization=welt.ausschuss, order=2)
    assert neu.agenda_item is not None and neu.agenda_item.meeting_id == spaeter.pk
    assert (neu.meeting_id, neu.result, neu.role) == (spaeter.pk, "pending", station.role)
    rat.refresh_from_db()
    assert rat.order == 3
    vertagter_top.refresh_from_db()
    assert (vertagter_top.meeting_id, vertagter_top.vote_result) == (welt.sitzung.pk, "deferred")
    assert station.hat_folgestation()

    # Ein zweites Mal entsteht nichts, die neue Station ist regulär terminiert
    antwort = api(user, welt.tenant, bf.TERMINIEREN, {"consultation": str(station.pk), "meeting": str(spaeter.pk)})
    assert antwort.status_code == 409 and antwort.json()["detail"] == bf.SCHON_ERNEUT
    _, meldungen = formular(user, welt.url(f"/consultations/{neu.pk}/schedule/"))
    assert meldungen == [bf.SCHON_TERMINIERT]
    assert SessionAgendaItem.objects.filter(paper=welt.paper).count() == 2


def test_vertagte_station_nach_genehmigter_niederschrift_erneut_terminieren(welt: Welt) -> None:
    """Issue #592: Die Niederschrift der vertagenden Sitzung ist genehmigt; ihr TOP und die Station bleiben, wie sie sind."""
    from apps.session.models import SessionProtocol
    from apps.session.services import protocol_lock

    station, vertagter_top = _vertagt(welt)
    SessionProtocol.objects.create(meeting=welt.sitzung, status="approved", approved_at=timezone.now())
    assert protocol_lock.is_locked(welt.sitzung.pk)
    spaeter = SessionMeeting.objects.create(
        tenant=welt.tenant,
        name="Bauausschuss",
        organization=welt.ausschuss,
        start=welt.sitzung.start + timedelta(days=28),
    )

    antwort = api(
        welt.dienst[0], welt.tenant, bf.TERMINIEREN, {"consultation": str(station.pk), "meeting": str(spaeter.pk)}
    )
    assert antwort.status_code == 201, antwort.content
    station.refresh_from_db()
    assert (station.agenda_item_id, station.result) == (vertagter_top.pk, "deferred")
    assert SessionAgendaItem.objects.filter(meeting=spaeter, paper=welt.paper).exists()


def _sperrfolge(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Vorlage und Station in der Reihenfolge, in der Befehle sie sperren (``select_for_update``; SQLite ohne Wirkung)."""
    folge: list[str] = []
    original = QuerySet.select_for_update

    def aufzeichnen(self: QuerySet[Any], *args: Any, **kwargs: Any) -> QuerySet[Any]:
        if self.model in (SessionPaper, SessionConsultation):
            folge.append(self.model.__name__)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(QuerySet, "select_for_update", aufzeichnen)
    return folge


def test_terminieren_sperrt_in_derselben_reihenfolge_wie_aendern(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Gleichzeitige Befehle an einer Vorlage dürfen nicht aufeinander warten (Deadlock): ``aendern`` sperrt erst die
    Vorlage, dann die Station. Terminieren sperrt nur die Vorlage und liest die Station danach frisch, auch bei einer
    vertagten Station; so kollidiert es weder mit ``aendern`` noch mit dem Ergebnisweg über den TOP (erst die Station).
    """
    user = welt.dienst[0]
    ohne_top = welt.station(meeting=welt.sitzung)
    folge = _sperrfolge(monkeypatch)
    api(user, welt.tenant, bf.AENDERN, {"consultation": str(ohne_top.pk), "authoritative": True})
    assert folge[:2] == ["SessionPaper", "SessionConsultation"]

    folge.clear()
    antwort = api(user, welt.tenant, bf.TERMINIEREN, {"consultation": str(ohne_top.pk)})
    assert antwort.status_code == 201, antwort.content
    assert folge[0] == "SessionPaper" and "SessionConsultation" not in folge

    top = SessionConsultation.objects.select_related("agenda_item").get(pk=ohne_top.pk).agenda_item
    assert top is not None
    top.vote_result = "deferred"
    top.save()
    spaeter = SessionMeeting.objects.create(
        tenant=welt.tenant,
        name="Bauausschuss",
        organization=welt.ausschuss,
        start=welt.sitzung.start + timedelta(days=28),
    )
    folge.clear()
    antwort = api(user, welt.tenant, bf.TERMINIEREN, {"consultation": str(ohne_top.pk), "meeting": str(spaeter.pk)})
    assert antwort.status_code == 201, antwort.content
    assert folge[0] == "SessionPaper" and "SessionConsultation" not in folge


def test_vertagt_ist_kein_beschluss(welt: Welt) -> None:
    """Issue #592: keine Beschlussnummer und kein Eintrag im Beschlussregister für vertagte TOPs."""
    from apps.session.services import resolution_service

    _, vertagter_top = _vertagt(welt)
    beschlossen = SessionAgendaItem.objects.create(
        meeting=welt.sitzung, number="2", name="Gehweg", vote_result="approved", paper=None
    )

    assert resolution_service.ensure_numbers_for_meeting(welt.sitzung) == 1
    vertagter_top.refresh_from_db()
    beschlossen.refresh_from_db()
    assert not vertagter_top.resolution_number and beschlossen.resolution_number
    register = list(resolution_service.decided_items(welt.tenant, include_non_public=True))
    assert register == [beschlossen]


def test_station_eines_anderen_mandanten_und_ohne_noe_recht(welt: Welt) -> None:
    fremde_vorlage = SessionPaper.objects.create(tenant=welt.fremd, name="Fremd", status="approved")
    fremd_gremium = SessionOrganization.objects.create(tenant=welt.fremd, name="Rat", organization_type="council")
    fremde = SessionConsultation.objects.create(paper=fremde_vorlage, organization=fremd_gremium, order=1)
    user = welt.dienst[0]
    for befehl, inhalt in ((bf.LOESCHEN, {}), (bf.VERSCHIEBEN, {"direction": "down"}), (bf.TERMINIEREN, {})):
        antwort = api(user, welt.tenant, befehl, {"consultation": str(fremde.pk), **inhalt})
        assert antwort.status_code == 404, befehl
        assert antwort.json()["detail"] == bf.UNBEKANNT

    SessionPaper.objects.filter(pk=welt.paper.pk).update(is_public=False)
    station = welt.station()
    ohne_noe, _ = konto(welt.tenant, can_edit_papers=True)
    antwort = api(ohne_noe, welt.tenant, bf.LOESCHEN, {"consultation": str(station.pk)})
    assert antwort.status_code == 404
    assert SessionConsultation.objects.filter(pk=station.pk).exists()
