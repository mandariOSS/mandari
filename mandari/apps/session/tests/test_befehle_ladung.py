# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Endgeräte und Anwesenheit als Befehle (Issue #1589, ``apps/session/befehle/ladung.py``).

Die Oberfläche prüfen die bisherigen Tests (``test_stammdaten_fehler.py``, ``test_auszahlung_vertretung_sicht.py``,
``test_teilnahmeart.py``, ``test_stoerung_zum_abstimmungszeitpunkt.py`` u. a.); sie rufen jetzt dieselben Befehle auf.
Hier steht der Weg über die gemeinsame Schnittstelle: Geräte und ihre Übergänge, Zuschüsse mit Vier-Augen-Prinzip
und bedingtem Statuswechsel, Anwesenheit mit Sperre nach genehmigter Niederschrift und Störungsvermerke.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from apps.accounts.models import User
from apps.common.tests.factories import UserFactory
from apps.session import befehle
from apps.session.befehle import Kontext
from apps.session.befehle import ladung as la
from apps.session.models import (
    SessionAttendance,
    SessionAttendanceDisruption,
    SessionDevice,
    SessionDeviceGrant,
    SessionMeeting,
    SessionOrganization,
    SessionPerson,
    SessionRole,
    SessionTenant,
    SessionUser,
)
from hub.commands import get_dispatcher

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


def konto(tenant: SessionTenant, **rechte: bool) -> User:
    user = cast(User, UserFactory())  # type: ignore[no-untyped-call]
    session_user = SessionUser.objects.create(user=user, tenant=tenant, is_active=True)
    rolle = SessionRole.objects.create(tenant=tenant, name=f"Rolle {uuid.uuid4().hex[:8]}", **rechte)
    session_user.roles.add(rolle)
    return user


def api(user: User, tenant: SessionTenant, befehl: str, inhalt: dict[str, Any]) -> Any:
    client = Client()
    client.force_login(user)
    return client.post(
        f"/api/mandari/v1/session/{tenant.slug}/befehle/{befehl}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )


def person(tenant: SessionTenant, name: str = "Muster") -> SessionPerson:
    return SessionPerson.objects.create(tenant=tenant, given_name="Erika", family_name=name)


ALLE = [
    (la.GERAET_ANLEGEN, la.geraet_anlegen),
    (la.AUSGEBEN, la.ausgeben),
    (la.ZURUECKNEHMEN, la.zuruecknehmen),
    (la.DEFEKT, la.defekt_melden),
    (la.INSTANDSETZEN, la.instandsetzen),
    (la.AUSMUSTERN, la.ausmustern),
    (la.ZUSCHUSS_ERFASSEN, la.zuschuss_erfassen),
    (la.ZUSCHUSS_GENEHMIGEN, la.zuschuss_genehmigen),
    (la.ZUSCHUSS_AUSZAHLEN, la.zuschuss_auszahlen),
    (la.ZUSCHUSS_STORNIEREN, la.zuschuss_stornieren),
    (la.LISTE_ERZEUGEN, la.liste_erzeugen),
    (la.ERGAENZEN, la.ergaenzen),
    (la.ENTFERNEN, la.entfernen),
    (la.STOERUNG_VERMERKEN, la.stoerung_vermerken),
    (la.STOERUNG_AENDERN, la.stoerung_aendern),
    (la.STOERUNG_BEENDEN, la.stoerung_beenden),
    (la.STOERUNG_LOESCHEN, la.stoerung_loeschen),
]


@pytest.mark.parametrize(("name", "fachfunktion"), ALLE)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: Any) -> None:
    assert get_dispatcher().handlers[(name, 1)].__wrapped__ is fachfunktion  # type: ignore[attr-defined]
    assert get_dispatcher().exposure(name, 1) == befehle.FREIGABE


# =============================================================================
# Endgeräte
# =============================================================================


def test_geraet_durch_alle_uebergaenge(tenant: SessionTenant) -> None:
    verwaltung = konto(tenant, can_manage_devices=True)
    erika = person(tenant)
    antwort = api(verwaltung, tenant, la.GERAET_ANLEGEN, {"label": "iPad", "inventory_number": "IT-1"})
    assert antwort.status_code == 201, antwort.content
    geraet = SessionDevice.objects.get(pk=antwort.json()["reference"])

    schritte = [
        (la.AUSGEBEN, {"person": str(erika.pk)}, "issued"),
        (la.ZURUECKNEHMEN, {}, "in_stock"),
        (la.DEFEKT, {"note": "Display gebrochen"}, "defect"),
        (la.INSTANDSETZEN, {}, "in_stock"),
        (la.AUSMUSTERN, {}, "retired"),
    ]
    for befehl, inhalt, status in schritte:
        antwort = api(verwaltung, tenant, befehl, {"device": str(geraet.pk), **inhalt})
        assert antwort.status_code == 201, (befehl, antwort.content)
        assert antwort.json()["data"] == {"status": status}
    assert geraet.logs.count() == 6

    nochmal = api(verwaltung, tenant, la.AUSMUSTERN, {"device": str(geraet.pk)})
    assert nochmal.status_code == 409 and nochmal.json()["type"].endswith("/uebergang-nicht-moeglich")


def test_zuschuss_vier_augen_und_bedingter_wechsel(tenant: SessionTenant, monkeypatch: pytest.MonkeyPatch) -> None:
    SessionTenant.objects.filter(pk=tenant.pk).update(four_eyes_allowances=True)
    erfassung, pruefung = konto(tenant, can_manage_devices=True), konto(tenant, can_manage_devices=True)
    erika = person(tenant)

    antwort = api(erfassung, tenant, la.ZUSCHUSS_ERFASSEN, {"person": str(erika.pk), "amount": "450,00"})
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"] == {"bereits_zuschuss": False}
    zuschuss = SessionDeviceGrant.objects.get(pk=antwort.json()["reference"])
    assert zuschuss.amount == Decimal("450.00")

    selbst = api(erfassung, tenant, la.ZUSCHUSS_GENEHMIGEN, {"device_grant": str(zuschuss.pk)})
    assert selbst.status_code == 403 and selbst.json()["detail"] == la.VIER_AUGEN
    assert api(pruefung, tenant, la.ZUSCHUSS_GENEHMIGEN, {"device_grant": str(zuschuss.pk)}).status_code == 201

    # Zwischen Lesen und Schreiben storniert jemand anderes: die Entscheidung bleibt stehen
    original = Kontext.hole

    def hole(self: Kontext, *args: Any, **kwargs: Any) -> Any:
        objekt = original(self, *args, **kwargs)
        SessionDeviceGrant.objects.filter(pk=objekt.pk).update(status="cancelled")
        return objekt

    monkeypatch.setattr(Kontext, "hole", hole)
    auszahlen = api(pruefung, tenant, la.ZUSCHUSS_AUSZAHLEN, {"device_grant": str(zuschuss.pk)})
    assert auszahlen.status_code == 409 and auszahlen.json()["detail"] == la.INZWISCHEN_GEAENDERT
    zuschuss.refresh_from_db()
    # Nicht ausgezahlt; die nachgestellte Stornierung lief in der Transaktion des Befehls und rollt mit ihm zurück
    assert zuschuss.status != "paid"


def test_geraete_nur_mit_recht_und_im_eigenen_mandanten(tenant: SessionTenant) -> None:
    geraet = SessionDevice.objects.create(tenant=tenant, label="iPad")
    leser = konto(tenant, can_view_meetings=True)
    assert api(leser, tenant, la.AUSMUSTERN, {"device": str(geraet.pk)}).status_code == 403
    fremd = SessionTenant.objects.create(name="Fremd", slug="fremd")
    assert (
        api(konto(fremd, can_manage_devices=True), fremd, la.AUSMUSTERN, {"device": str(geraet.pk)}).status_code == 404
    )
    geraet.refresh_from_db()
    assert geraet.status == "in_stock"


# =============================================================================
# Anwesenheit
# =============================================================================


@pytest.fixture
def sitzung(tenant: SessionTenant) -> SessionMeeting:
    rat = SessionOrganization.objects.create(tenant=tenant, name="Rat")
    return SessionMeeting.objects.create(
        tenant=tenant, name="Ratssitzung", organization=rat, start=timezone.now(), is_public=True
    )


def test_anwesenheit_ergaenzen_und_entfernen(tenant: SessionTenant, sitzung: SessionMeeting) -> None:
    sitzungsdienst = konto(tenant, can_manage_attendance=True, can_view_meetings=True)
    gast = person(tenant, "Gast")
    inhalt = {"meeting": str(sitzung.pk), "person": str(gast.pk), "role": "guest"}

    antwort = api(sitzungsdienst, tenant, la.ERGAENZEN, inhalt)
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"] == {"neu": True}
    zeile = SessionAttendance.objects.get(meeting=sitzung, person=gast)
    assert (zeile.status, zeile.has_voting_rights) == ("present", False)
    assert api(sitzungsdienst, tenant, la.ERGAENZEN, inhalt).json()["data"] == {"neu": False}

    assert api(sitzungsdienst, tenant, la.ENTFERNEN, {"attendance": str(zeile.pk)}).status_code == 201
    assert not SessionAttendance.objects.filter(pk=zeile.pk).exists()


def test_stoerung_vermerken_beenden_loeschen(tenant: SessionTenant, sitzung: SessionMeeting) -> None:
    sitzungsdienst = konto(tenant, can_manage_attendance=True, can_view_meetings=True)
    zugeschaltet = SessionAttendance.objects.create(
        meeting=sitzung, person=person(tenant), status="present", participation_mode="remote"
    )
    vor_ort = SessionAttendance.objects.create(meeting=sitzung, person=person(tenant, "Ort"), status="present")

    abgelehnt = api(sitzungsdienst, tenant, la.STOERUNG_VERMERKEN, {"attendance": str(vor_ort.pk)})
    assert abgelehnt.status_code == 422 and abgelehnt.json()["detail"] == la.NUR_ZUGESCHALTETE

    antwort = api(
        sitzungsdienst, tenant, la.STOERUNG_VERMERKEN, {"attendance": str(zugeschaltet.pk), "started_at": "18:10"}
    )
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"] == {"beginn": "18:10", "andauernd": True}
    stoerung = SessionAttendanceDisruption.objects.get(pk=antwort.json()["reference"])

    beendet = api(sitzungsdienst, tenant, la.STOERUNG_BEENDEN, {"disruption": str(stoerung.pk), "ended_at": "18:25"})
    assert beendet.status_code == 201 and beendet.json()["data"] == {"ende": "18:25"}
    unlesbar = api(sitzungsdienst, tenant, la.STOERUNG_AENDERN, {"disruption": str(stoerung.pk), "ended_at": "25:99"})
    assert unlesbar.status_code == 422
    stoerung.refresh_from_db()
    assert stoerung.ended_at is not None and stoerung.ended_at.strftime("%H:%M") == "18:25"

    assert api(sitzungsdienst, tenant, la.STOERUNG_LOESCHEN, {"disruption": str(stoerung.pk)}).status_code == 201
    assert not SessionAttendanceDisruption.objects.exists()


def test_anwesenheit_nichtoeffentlich_und_gesperrt(
    tenant: SessionTenant, sitzung: SessionMeeting, monkeypatch: pytest.MonkeyPatch
) -> None:
    ohne_noe = konto(tenant, can_manage_attendance=True, can_view_meetings=True)
    inhalt = {"meeting": str(sitzung.pk), "person": str(person(tenant).pk)}
    SessionMeeting.objects.filter(pk=sitzung.pk).update(is_public=False)
    assert api(ohne_noe, tenant, la.ERGAENZEN, inhalt).status_code == 404

    SessionMeeting.objects.filter(pk=sitzung.pk).update(is_public=True)
    from apps.session.services import protocol_lock

    monkeypatch.setattr(protocol_lock, "is_locked", lambda meeting_id: True)
    gesperrt = api(ohne_noe, tenant, la.ERGAENZEN, inhalt)
    assert gesperrt.status_code == 409 and gesperrt.json()["detail"] == protocol_lock.MESSAGE_ATTENDANCE
    assert not SessionAttendance.objects.exists()


def test_seitenrundgang_rollt_befehle_zurueck(tenant: SessionTenant, sitzung: SessionMeeting) -> None:
    """Seitenrundgänge verwerfen die Wirkung jedes Formulars (``zuruecksetzen``), auch wenn es einen Befehl ausführt."""
    from apps.common.tests.zuruecksetzen import zuruecksetzen

    sitzungsdienst = konto(tenant, can_manage_attendance=True, can_view_meetings=True)
    with zuruecksetzen():
        antwort = api(
            sitzungsdienst, tenant, la.ERGAENZEN, {"meeting": str(sitzung.pk), "person": str(person(tenant).pk)}
        )
        assert antwort.status_code == 201, antwort.content
        assert SessionAttendance.objects.exists()
    assert not SessionAttendance.objects.exists()
