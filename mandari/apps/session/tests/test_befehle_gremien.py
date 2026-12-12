# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gremien als Befehle (Issue #1589, ``apps/session/befehle/gremien.py``).

Die Oberfläche prüfen die bisherigen Tests der Views (``test_stammdaten_fehler.py``, ``test_drehscheibe_stammdaten.py``,
``test_neues_design_teil2a.py``); sie rufen jetzt dieselben Befehle auf. Hier steht der Weg über die gemeinsame
Schnittstelle ``POST /api/mandari/v1/session/<mandant>/befehle/<befehl>/v1``: Besetzen, Ändern, Beenden, Nachrücken,
Gremium anlegen, ändern und deaktivieren, Wahlperioden anlegen, ändern, löschen und wechseln, dazu Rechte, Mandantentrennung,
Regelverstöße (422 ``unzulaessig`` mit dem Satz der Oberfläche). Die Ereignisse prüft ``test_drehscheibe_stammdaten.py``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import date, time
from decimal import Decimal
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts.models import User
from apps.common.api.idempotency import FORM_FIELD
from apps.common.feldverschluesselung import filtern
from apps.common.tests.factories import UserFactory
from apps.session import befehle
from apps.session.befehle import gremien as g
from apps.session.models import (
    SessionLegislativeTerm,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPerson,
    SessionRole,
    SessionTenant,
    SessionUser,
)
from apps.session.services import body_service, membership_service
from hub.commands import get_dispatcher

from .befehle_hilfen import formular, pruefe_ablehnungen

pytestmark = pytest.mark.django_db

Besetzung = SessionOrganizationMembership


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


@pytest.fixture
def gremium(tenant: SessionTenant) -> SessionOrganization:
    return SessionOrganization.objects.create(tenant=tenant, name="Rat", organization_type="council")


def person(tenant: SessionTenant, name: str) -> SessionPerson:
    return SessionPerson.objects.create(tenant=tenant, given_name="P", family_name=name)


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


@pytest.fixture
def verwaltung(tenant: SessionTenant) -> User:
    return konto(tenant, can_manage_organizations=True, can_manage_settings=True)


def regelverstoss(antwort: Any, satz: str) -> None:
    assert antwort.status_code == 422, antwort.content
    assert antwort.json()["type"].endswith("/unzulaessig")
    assert antwort.json()["detail"] == satz


ALLE = [
    (g.BESETZEN, g.besetzen),
    (g.BESETZUNG_AENDERN, g.besetzung_aendern),
    (g.BEENDEN, g.beenden),
    (g.NACHRUECKEN, g.nachruecken),
    (g.GREMIUM_ANLEGEN, g.gremium_anlegen),
    (g.GREMIUM_AENDERN, g.gremium_aendern),
    (g.AKTIV_SETZEN, g.aktiv_setzen),
    (g.PERIODE_ANLEGEN, g.periode_anlegen),
    (g.PERIODE_AENDERN, g.periode_aendern),
    (g.PERIODE_LOESCHEN, g.periode_loeschen),
    (g.PERIODE_WECHSELN, g.periode_wechseln),
]


@pytest.mark.parametrize(("name", "fachfunktion"), ALLE)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: Any) -> None:
    assert get_dispatcher().handlers[(name, 1)].__wrapped__ is fachfunktion  # type: ignore[attr-defined]
    assert get_dispatcher().exposure(name, 1) == befehle.FREIGABE


# =============================================================================
# Besetzungen
# =============================================================================


def test_besetzen_mit_wahlperiode(tenant: SessionTenant, gremium: SessionOrganization, verwaltung: User) -> None:
    periode = SessionLegislativeTerm.objects.create(tenant=tenant, name="WP", start_date=date(2026, 1, 1))
    erika = person(tenant, "Musterfrau")

    antwort = api(
        verwaltung,
        tenant,
        g.BESETZEN,
        {"organization": str(gremium.pk), "person": str(erika.pk), "role": "chair", "start_date": "2026-11-01"},
    )

    assert antwort.status_code == 201, antwort.content
    besetzung = Besetzung.objects.get(pk=antwort.json()["reference"])
    assert (besetzung.person, besetzung.role, besetzung.start_date) == (erika, "chair", date(2026, 11, 1))
    assert besetzung.legislative_term == periode


def test_besetzen_regeln_wie_in_der_oberflaeche(
    tenant: SessionTenant, gremium: SessionOrganization, verwaltung: User
) -> None:
    erika = person(tenant, "Musterfrau")
    fremd = person(SessionTenant.objects.create(name="Fremd", slug="fremd"), "Fremd")
    basis = {"organization": str(gremium.pk), "person": str(erika.pk)}

    regelverstoss(api(verwaltung, tenant, g.BESETZEN, {**basis, "person": str(fremd.pk)}), g.PERSON_FEHLT)
    ende_vor_beginn = {**basis, "start_date": "2026-11-10", "end_date": "2026-11-01"}
    regelverstoss(
        api(verwaltung, tenant, g.BESETZEN, ende_vor_beginn),
        membership_service.period_error(date(2026, 11, 10), date(2026, 11, 1)),
    )
    regelverstoss(api(verwaltung, tenant, g.BESETZEN, {**basis, "role": "kaiser"}), g.FUNKTION_UNBEKANNT)
    # Zweite Besetzung derselben Person im selben Zeitraum
    assert api(verwaltung, tenant, g.BESETZEN, {**basis, "start_date": "2026-11-01"}).status_code == 201
    doppelt = api(verwaltung, tenant, g.BESETZEN, {**basis, "start_date": "2026-11-05"})
    assert doppelt.status_code == 422 and doppelt.json()["type"].endswith("/unzulaessig")
    assert Besetzung.objects.filter(person=erika).count() == 1


def test_aendern_beenden_und_abberufung(tenant: SessionTenant, verwaltung: User) -> None:
    ausschuss = SessionOrganization.objects.create(tenant=tenant, name="Bauausschuss", organization_type="committee")
    erika = person(tenant, "Musterfrau")
    besetzung = Besetzung.objects.create(
        organization=ausschuss, person=erika, role="chair", start_date=date(2026, 1, 1)
    )

    # Abberufung ohne Ende: abgelehnt
    regelverstoss(
        api(verwaltung, tenant, g.BESETZUNG_AENDERN, {"membership": str(besetzung.pk), "recalled": True}),
        g.ABBERUFUNG_OHNE_ENDE,
    )
    antwort = api(
        verwaltung, tenant, g.BEENDEN, {"membership": str(besetzung.pk), "end_date": "2026-11-30", "recalled": True}
    )
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"] == {"abberufen": True}
    besetzung.refresh_from_db()
    assert besetzung.end_date == date(2026, 11, 30) and besetzung.end_reason == Besetzung.END_RECALLED

    # Ende aufheben (null) und Vermerk zurücknehmen; nur genannte Felder ändern sich
    antwort = api(
        verwaltung,
        tenant,
        g.BESETZUNG_AENDERN,
        {"membership": str(besetzung.pk), "end_date": None, "recalled": False},
    )
    assert antwort.status_code == 201, antwort.content
    besetzung.refresh_from_db()
    assert besetzung.end_date is None and besetzung.end_reason == "" and besetzung.role == "chair"


def test_nachruecken_ohne_doppelten_sitz(tenant: SessionTenant, gremium: SessionOrganization, verwaltung: User) -> None:
    alt, neu = person(tenant, "Alt"), person(tenant, "Neu")
    besetzung = Besetzung.objects.create(
        organization=gremium, person=alt, role="member", has_voting_rights=True, start_date=date(2026, 1, 1)
    )

    gleich = {"membership": str(besetzung.pk), "successor": str(alt.pk), "change_date": "2026-12-01"}
    regelverstoss(api(verwaltung, tenant, g.NACHRUECKEN, gleich), g.NACHRUECKER_GLEICH)
    antwort = api(verwaltung, tenant, g.NACHRUECKEN, {**gleich, "successor": str(neu.pk)})

    assert antwort.status_code == 201, antwort.content
    besetzung.refresh_from_db()
    nachfolge = Besetzung.objects.get(pk=antwort.json()["reference"])
    assert besetzung.end_date == date(2026, 11, 30)
    assert (nachfolge.person, nachfolge.start_date, nachfolge.role, nachfolge.has_voting_rights) == (
        neu,
        date(2026, 12, 1),
        "member",
        True,
    )
    assert antwort.json()["data"] == {"bisherige": str(besetzung.pk), "letzter_tag": "2026-11-30"}


def test_besetzungen_nur_mit_recht_und_im_eigenen_mandanten(
    tenant: SessionTenant, gremium: SessionOrganization
) -> None:
    erika = person(tenant, "Musterfrau")
    inhalt = {"organization": str(gremium.pk), "person": str(erika.pk)}
    leser = konto(tenant, can_view_meetings=True)
    assert api(leser, tenant, g.BESETZEN, inhalt).status_code == 403

    fremd = SessionTenant.objects.create(name="Fremd", slug="fremd")
    fremde_verwaltung = konto(fremd, can_manage_organizations=True)
    # Gremium von tenant im fremden Mandanten: unbekannt
    assert api(fremde_verwaltung, fremd, g.BESETZEN, inhalt).status_code == 404
    besetzung = Besetzung.objects.create(organization=gremium, person=erika, start_date=date(2026, 1, 1))
    assert api(fremde_verwaltung, fremd, g.BEENDEN, {"membership": str(besetzung.pk)}).status_code == 404
    assert not Besetzung.objects.exclude(pk=besetzung.pk).exists()


# =============================================================================
# Gremium und Wahlperioden
# =============================================================================


def test_gremium_deaktivieren_und_wieder_aktivieren(
    tenant: SessionTenant, gremium: SessionOrganization, verwaltung: User
) -> None:
    antwort = api(verwaltung, tenant, g.AKTIV_SETZEN, {"organization": str(gremium.pk), "active": False})
    assert antwort.status_code == 201, antwort.content
    gremium.refresh_from_db()
    assert not gremium.is_active and antwort.json()["data"] == {"aktiv": False}
    assert api(verwaltung, tenant, g.AKTIV_SETZEN, {"organization": str(gremium.pk), "active": True}).status_code == 201
    gremium.refresh_from_db()
    assert gremium.is_active


def test_wahlperioden_anlegen_aendern_loeschen(tenant: SessionTenant, verwaltung: User) -> None:
    antwort = api(
        verwaltung,
        tenant,
        g.PERIODE_ANLEGEN,
        {"name": " 2021–2026 ", "number": 18, "start_date": "2021-11-01", "end_date": "2026-10-31"},
    )
    assert antwort.status_code == 201, antwort.content
    periode = SessionLegislativeTerm.objects.get(pk=antwort.json()["reference"])
    assert (periode.name, periode.number) == ("2021–2026", 18)

    ueberschneidend = {"name": "Doppelt", "start_date": "2026-01-01", "end_date": "2027-01-01"}
    regelverstoss(
        api(verwaltung, tenant, g.PERIODE_ANLEGEN, ueberschneidend),
        "Der Zeitraum überschneidet sich mit der Wahlperiode „2021–2026“.",
    )
    verkehrt = {"legislativeterm": str(periode.pk), "end_date": "2020-01-01"}
    regelverstoss(api(verwaltung, tenant, g.PERIODE_AENDERN, verkehrt), g.PERIODE_VERKEHRT)
    assert (
        api(verwaltung, tenant, g.PERIODE_AENDERN, {"legislativeterm": str(periode.pk), "number": None}).status_code
        == 201
    )
    periode.refresh_from_db()
    assert periode.number is None and periode.name == "2021–2026"

    gremium = SessionOrganization.objects.create(tenant=tenant, name="Rat")
    besetzung = Besetzung.objects.create(
        organization=gremium, person=person(tenant, "M"), start_date=date(2022, 1, 1), legislative_term=periode
    )
    belegt = api(verwaltung, tenant, g.PERIODE_LOESCHEN, {"legislativeterm": str(periode.pk)})
    assert belegt.status_code == 409 and belegt.json()["type"].endswith("/wahlperiode-in-gebrauch")
    besetzung.delete()
    assert api(verwaltung, tenant, g.PERIODE_LOESCHEN, {"legislativeterm": str(periode.pk)}).status_code == 201
    assert not SessionLegislativeTerm.objects.filter(pk=periode.pk).exists()


def test_wahlperiode_wechseln_uebernimmt_besetzungen(
    tenant: SessionTenant, gremium: SessionOrganization, verwaltung: User
) -> None:
    alt = SessionLegislativeTerm.objects.create(tenant=tenant, name="Alt", start_date=date(2021, 11, 1))
    Besetzung.objects.create(
        organization=gremium, person=person(tenant, "M"), start_date=date(2022, 1, 1), legislative_term=alt
    )

    antwort = api(verwaltung, tenant, g.PERIODE_WECHSELN, {"name": "Neu", "start_date": "2026-11-01", "mode": "carry"})

    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"] == {"beendet": 1, "uebernommen": 1, "modus": "carry"}
    neu = SessionLegislativeTerm.objects.get(pk=antwort.json()["reference"])
    assert Besetzung.objects.filter(legislative_term=neu, start_date=date(2026, 11, 1)).count() == 1


def test_wahlperioden_nur_mit_einstellungsrecht(tenant: SessionTenant) -> None:
    gremienverwaltung = konto(tenant, can_manage_organizations=True)
    assert api(gremienverwaltung, tenant, g.PERIODE_ANLEGEN, {"name": "WP"}).status_code == 403
    assert not SessionLegislativeTerm.objects.exists()


# =============================================================================
# Gremium anlegen und ändern
# =============================================================================


def test_gremium_ablehnungen(tenant: SessionTenant) -> None:
    fremd = SessionTenant.objects.create(name="Stadt Fremdstadt", slug="fremdstadt")
    for name in (g.GREMIUM_ANLEGEN, g.GREMIUM_AENDERN):
        pruefe_ablehnungen(tenant, fremd, name, can_manage_organizations=True)


def test_gremium_anlegen_mit_den_vorgaben(tenant: SessionTenant, verwaltung: User) -> None:
    antwort = api(
        verwaltung, tenant, g.GREMIUM_ANLEGEN, {"name": "Bauausschuss", "default_meeting_start_time": "17:30"}
    )

    assert antwort.status_code == 201, antwort.content
    neu = SessionOrganization.objects.get(pk=antwort.json()["reference"])
    assert (neu.tenant, neu.organization_type, neu.invitation_period_days, neu.is_active) == (
        tenant,
        "committee",
        7,
        True,
    )
    assert neu.body == body_service.default_body(tenant)
    assert neu.default_meeting_start_time == time(17, 30)
    assert neu.allowance_amount == Decimal("0.00")


def test_gremium_ueber_die_seite_einmal_angelegt_und_geaendert(tenant: SessionTenant, verwaltung: User) -> None:
    daten = {
        "name": "Ausschuss für Stadtentwicklung",
        "organization_type": "committee",
        "invitation_period_days": "7",
        "allowance_amount": "25.00",
        FORM_FIELD: str(uuid.uuid4()),
    }
    erste, _ = formular(verwaltung, f"/session/{tenant.slug}/organizations/create/", daten)
    zweite, meldungen = formular(verwaltung, f"/session/{tenant.slug}/organizations/create/", daten)

    assert (erste.status_code, zweite.status_code) == (302, 302)
    neu = filtern(SessionOrganization.objects, tenant=tenant, name="Ausschuss für Stadtentwicklung").get()
    assert neu.allowance_amount == Decimal("25.00")
    assert meldungen == ["Gremium „Ausschuss für Stadtentwicklung“ wurde angelegt."]

    antwort, meldungen = formular(
        verwaltung,
        f"/session/{tenant.slug}/organizations/{neu.pk}/edit/",
        {**daten, "invitation_period_days": "14", FORM_FIELD: str(uuid.uuid4())},
    )
    assert antwort.status_code == 302
    neu.refresh_from_db()
    assert neu.invitation_period_days == 14
    assert meldungen == ["Gremium „Ausschuss für Stadtentwicklung“ wurde aktualisiert."]


def test_gremium_aendern_nur_die_genannten_felder(tenant: SessionTenant, verwaltung: User) -> None:
    ausschuss = SessionOrganization.objects.create(
        tenant=tenant,
        name="Finanzausschuss",
        short_name="FA",
        committee_kind="finance",
        allowance_amount=Decimal("30.00"),
        default_meeting_start_time=time(18, 0),
        start_date=date(2021, 11, 1),
    )

    antwort = api(
        verwaltung,
        tenant,
        g.GREMIUM_AENDERN,
        {"organization": str(ausschuss.pk), "invitation_period_days": 14, "target_member_count": 15},
    )

    assert antwort.status_code == 201, antwort.content
    ausschuss.refresh_from_db()
    assert (ausschuss.invitation_period_days, ausschuss.target_member_count) == (14, 15)
    assert (ausschuss.name, ausschuss.short_name, ausschuss.committee_kind) == ("Finanzausschuss", "FA", "finance")
    assert (ausschuss.allowance_amount, ausschuss.default_meeting_start_time) == (Decimal("30.00"), time(18, 0))
    assert ausschuss.start_date == date(2021, 11, 1)


def test_gremium_regeln_wie_auf_der_seite(
    tenant: SessionTenant, gremium: SessionOrganization, verwaltung: User
) -> None:
    unter = SessionOrganization.objects.create(tenant=tenant, name="Unterausschuss", parent=gremium)
    basis = {"organization": str(gremium.pk)}

    regelverstoss(
        api(verwaltung, tenant, g.GREMIUM_AENDERN, {**basis, "allowance_amount": "-5.00"}),
        "Das Sitzungsgeld darf nicht negativ sein.",
    )
    regelverstoss(
        api(verwaltung, tenant, g.GREMIUM_AENDERN, {**basis, "start_date": "2026-11-10", "end_date": "2026-11-01"}),
        membership_service.period_error(date(2026, 11, 10), date(2026, 11, 1)),
    )
    # Kein Kreis: weder sich selbst noch ein eigenes Untergremium als übergeordnetes Gremium
    for parent in (gremium, unter):
        antwort = api(verwaltung, tenant, g.GREMIUM_AENDERN, {**basis, "parent": str(parent.pk)})
        assert antwort.status_code == 422, antwort.content
        assert antwort.json()["errors"][0]["pointer"] == "/parent"
    gremium.refresh_from_db()
    assert gremium.parent is None and gremium.allowance_amount == Decimal("0.00")


def test_fremdes_gremium_bleibt_unberuehrt(tenant: SessionTenant, verwaltung: User) -> None:
    fremd = SessionTenant.objects.create(name="Fremd", slug="fremd")
    fremdes = SessionOrganization.objects.create(tenant=fremd, name="Fremder Rat")

    antwort = api(verwaltung, tenant, g.GREMIUM_AENDERN, {"organization": str(fremdes.pk), "name": "Gekapert"})
    assert antwort.status_code == 404, antwort.content
    assert antwort.json()["detail"] == g.GREMIUM_UNBEKANNT

    untergeschoben = api(verwaltung, tenant, g.GREMIUM_ANLEGEN, {"name": "Untergeschoben", "parent": str(fremdes.pk)})
    assert untergeschoben.status_code == 422, untergeschoben.content
    assert not filtern(SessionOrganization.objects, name="Untergeschoben").exists()
    fremdes.refresh_from_db()
    assert fremdes.name == "Fremder Rat"


def test_gremium_nur_mit_gremienrecht(tenant: SessionTenant, gremium: SessionOrganization) -> None:
    einstellungen = konto(tenant, can_manage_settings=True)
    assert api(einstellungen, tenant, g.GREMIUM_ANLEGEN, {"name": "Ohne Recht"}).status_code == 403
    antwort = api(einstellungen, tenant, g.GREMIUM_AENDERN, {"organization": str(gremium.pk), "name": "Ohne Recht"})
    assert antwort.status_code == 403
    assert not filtern(SessionOrganization.objects, name="Ohne Recht").exists()
