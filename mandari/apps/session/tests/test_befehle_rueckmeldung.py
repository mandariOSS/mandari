# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zu- und Absage sowie Empfangsbestätigung der Ladung als Befehle auf allen Wegen (Issue #541).

``attendance.respond`` und ``invitation.acknowledge`` (``apps/session/commands.py``) nutzen der persönliche
Rückmeldelink (``source: link`` mit dem Token) und die Person selbst im Portal (``source: portal``), jeweils über die
Seite und über die gemeinsame Schnittstelle ``POST /api/mandari/v1/session/<mandant>/befehle/<befehl>/v1``. Der
Sitzungsdienst trägt über ``session.invitation.record_response`` und ``.acknowledge`` ein; ``source: staff`` verweist
darauf (422). Grund und Vertretung behandelt jeder Weg gleich. Ablehnungen: fremde Person (403), ungültiger
Rückmeldelink (403), Zusage mit Grund (422). Den Ablauf der Ladung im Einzelnen prüfen
``test_ladung_rueckmeldung.py``, ``apps/work/meetings/tests/test_ladungen_portal.py`` und
``test_profil_einreichung.py``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, cast

import pytest
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.common.api.idempotency import FORM_FIELD
from apps.common.tests.factories import MembershipFactory, OrganizationFactory, RoleFactory, UserFactory
from apps.session import befehle, commands
from apps.session.befehle import ladung
from apps.session.models import (
    SessionAPIToken,
    SessionAttendance,
    SessionInvitationDispatch,
    SessionInvitationRecipient,
    SessionMeeting,
    SessionOrganization,
    SessionPerson,
    SessionRole,
    SessionTenant,
    SessionUser,
)
from apps.session.services import invitation_response_service, invitation_token
from apps.work.motions.ris_submission import connect_with_token
from hub.commands import get_dispatcher
from hub.commands.oberflaeche import RESENT

pytestmark = pytest.mark.django_db

EMAIL = "ratsmitglied@example.org"


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def konto(tenant: SessionTenant, **rechte: bool) -> User:
    user = cast(User, UserFactory())  # type: ignore[no-untyped-call]
    session_user = SessionUser.objects.create(user=user, tenant=tenant, is_active=True)
    rolle = SessionRole.objects.create(tenant=tenant, name=f"Rolle {uuid.uuid4().hex[:8]}", **rechte)
    session_user.roles.add(rolle)
    return user


@dataclass
class Welt:
    tenant: SessionTenant
    sitzung: SessionMeeting
    mitglied: SessionPerson
    brief: SessionPerson
    empfaenger: SessionInvitationRecipient
    brief_empfaenger: SessionInvitationRecipient
    dienst: User

    @property
    def eintragen(self) -> str:
        return f"/session/{self.tenant.slug}/meetings/{self.sitzung.pk}/invitation/rueckmeldungen/"

    def zeile(self, person: SessionPerson | None = None) -> SessionAttendance:
        return SessionAttendance.objects.get(meeting=self.sitzung, person=person or self.mitglied)

    def api(self, user: User, befehl: str, inhalt: dict[str, Any]) -> Any:
        return angemeldet(user).post(
            f"/api/mandari/v1/session/{self.tenant.slug}/befehle/{befehl}/v1",
            data=json.dumps(inhalt),
            content_type="application/json",
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )

    def antwort(self, person: SessionPerson, antwort: str, **mehr: Any) -> dict[str, Any]:
        return {"meeting": str(self.sitzung.pk), "person": str(person.pk), "response": antwort, **mehr}


def angemeldet(user: User) -> Client:
    client = Client()
    client.force_login(user)
    return client


@pytest.fixture
def welt() -> Welt:
    tenant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")
    rat = SessionOrganization.objects.create(tenant=tenant, name="Rat", organization_type="council")
    sitzung = SessionMeeting.objects.create(
        tenant=tenant, name="Ratssitzung", organization=rat, start=timezone.now() + timedelta(days=10)
    )
    mitglied = SessionPerson.objects.create(tenant=tenant, given_name="Rita", family_name="Rat", email=EMAIL)
    brief = SessionPerson.objects.create(tenant=tenant, given_name="Bruno", family_name="Brief")
    versand = SessionInvitationDispatch.objects.create(meeting=sitzung, dispatch_type="invitation")
    empfaenger = SessionInvitationRecipient.objects.create(
        dispatch=versand, person=mitglied, name="Rita Rat", email=EMAIL, channel="email", status="sent"
    )
    brief_empfaenger = SessionInvitationRecipient.objects.create(
        dispatch=versand, person=brief, name="Bruno Brief", channel="letter", status="letter_pending"
    )
    dienst = konto(tenant, can_edit_meetings=True, can_manage_attendance=True)
    return Welt(tenant, sitzung, mitglied, brief, empfaenger, brief_empfaenger, dienst)


@pytest.mark.parametrize("name", [commands.RESPOND, commands.ACKNOWLEDGE])
def test_beide_befehle_sind_fuer_die_schnittstelle_freigegeben(name: str) -> None:
    assert get_dispatcher().exposure(name, 1) == befehle.FREIGABE


# =============================================================================
# Sitzungsdienst
# =============================================================================


class TestSitzungsdienst:
    """Der Sitzungsdienst trägt über eigene Befehle ein (``session.invitation.*``, ``test_befehle_ladung_versand.py``)."""

    def test_oberflaeche_traegt_absage_mit_grund_ein(self, welt: Welt) -> None:
        antwort = angemeldet(welt.dienst).post(
            f"{welt.eintragen}{welt.mitglied.pk}/", {"action": "decline", "reason": "telefonisch"}
        )

        assert antwort.status_code == 302
        assert [str(m) for m in get_messages(antwort.wsgi_request)] == ["Rückmeldung für Rita Rat gespeichert."]
        zeile = welt.zeile()
        assert (zeile.status, zeile.response_source) == ("declined", "staff")
        assert invitation_response_service.response_reason(zeile) == "telefonisch"

    @pytest.mark.parametrize("name", [commands.RESPOND, commands.ACKNOWLEDGE])
    def test_weg_staff_verweist_auf_die_befehle_des_sitzungsdienstes(self, welt: Welt, name: str) -> None:
        inhalt = (
            welt.antwort(welt.mitglied, "declined", source="staff")
            if name == commands.RESPOND
            else {"recipient": str(welt.empfaenger.pk), "source": "staff"}
        )
        antwort = welt.api(welt.dienst, name, inhalt)

        assert antwort.status_code == 422 and antwort.json()["detail"] == commands.STAFF_COMMAND
        assert antwort.json()["errors"][0]["pointer"] == "/source"
        assert not SessionAttendance.objects.exists()


# =============================================================================
# Rückmeldelink
# =============================================================================


class TestRueckmeldelink:
    def test_oberflaeche_ohne_anmeldung(self, welt: Welt) -> None:
        link = reverse("session_invitation_response", kwargs={"token": invitation_token.make_token(welt.empfaenger)})
        antwort = Client().post(link, {"action": "decline", "reason": "Urlaub"})

        assert antwort.status_code == 302 and antwort["Location"].endswith("?gespeichert=1")
        zeile = welt.zeile()
        assert (zeile.status, zeile.response_source) == ("declined", "link")
        welt.empfaenger.refresh_from_db()
        assert welt.empfaenger.acknowledged_via == "link"

    def test_doppelt_abgeschickt_wirkt_einmal(self, welt: Welt) -> None:
        # Die Seite trägt einen Idempotenzschlüssel; derselbe Schlüssel ergibt dieselbe Quittung, eine andere Antwort
        # mit ihm (zurück im Browser, anders entschieden) wirkt nicht still
        link = reverse("session_invitation_response", kwargs={"token": invitation_token.make_token(welt.empfaenger)})
        seite = Client().get(link).content.decode()
        assert f'name="{FORM_FIELD}"' in seite
        schluessel = str(uuid.uuid4())

        erste = Client().post(link, {"action": "decline", "reason": "Urlaub", FORM_FIELD: schluessel})
        beantwortet = welt.zeile().responded_at
        zweite = Client().post(link, {"action": "decline", "reason": "Urlaub", FORM_FIELD: schluessel})
        anders = Client().post(link, {"action": "confirm", FORM_FIELD: schluessel})

        assert erste.status_code == zweite.status_code == 302
        assert welt.zeile().responded_at == beantwortet
        assert anders.status_code == 200 and RESENT in anders.content.decode()
        assert welt.zeile().status == "declined"

    def test_schnittstelle_mit_token(self, welt: Welt) -> None:
        token = invitation_token.make_token(welt.empfaenger)
        antwort = welt.api(
            welt.dienst, commands.RESPOND, welt.antwort(welt.mitglied, "confirmed", source="link", token=token)
        )
        assert antwort.status_code == 201, antwort.content
        assert welt.zeile().response_source == "link"
        empfang = welt.api(
            welt.dienst,
            commands.ACKNOWLEDGE,
            {"recipient": str(welt.empfaenger.pk), "source": "link", "token": token},
        )
        # Die Rückmeldung über den Link hat den Empfang schon bestätigt
        assert empfang.status_code == 201 and empfang.json()["data"] == {"bestaetigt": 0}

    def test_token_ungueltig_oder_fremd(self, welt: Welt) -> None:
        ohne = welt.api(welt.dienst, commands.RESPOND, welt.antwort(welt.mitglied, "confirmed", source="link"))
        assert ohne.status_code == 403 and ohne.json()["detail"] == commands.LINK_INVALID
        falsch = welt.api(
            welt.dienst, commands.RESPOND, welt.antwort(welt.mitglied, "confirmed", source="link", token="kein-token")
        )
        assert falsch.status_code == 403
        fremdes = invitation_token.make_token(welt.brief_empfaenger)
        andere_person = welt.api(
            welt.dienst, commands.RESPOND, welt.antwort(welt.mitglied, "confirmed", source="link", token=fremdes)
        )
        assert andere_person.status_code == 403 and andere_person.json()["detail"] == commands.NOT_THIS_PERSON
        assert not SessionAttendance.objects.exists()


# =============================================================================
# Portal (die Person selbst)
# =============================================================================


@pytest.fixture
def portalkonto(welt: Welt) -> tuple[User, Any]:
    """Work-Konto der Person: bestätigte, gleiche Adresse und eine mit der Verwaltung verbundene Fraktion."""
    org = cast(Any, OrganizationFactory)(name="Fraktion Test", slug="fraktion-test")
    user = cast(Any, UserFactory)(email=EMAIL.upper(), email_verified=True)
    rolle = cast(Any, RoleFactory)(organization=org, permissions=["meetings.view"])
    mitgliedschaft = cast(Any, MembershipFactory)(user=user, organization=org, roles=[rolle])
    _token, raw = SessionAPIToken.create_token(welt.tenant, "Fraktion Test", can_submit_applications=True)
    connect_with_token(org, raw, mitgliedschaft)
    return cast(User, user), org


class TestPortal:
    def test_oberflaeche_in_work(self, welt: Welt, portalkonto: tuple[User, Any]) -> None:
        user, org = portalkonto
        antwort = angemeldet(user).post(
            f"/work/{org.slug}/meetings/ladungen/{welt.empfaenger.pk}/rueckmeldung/", {"action": "confirm"}
        )

        assert antwort.status_code == 302
        assert [str(m) for m in get_messages(antwort.wsgi_request)] == ["Ihre Rückmeldung ist gespeichert."]
        assert welt.zeile().response_source == "portal"
        welt.empfaenger.refresh_from_db()
        assert welt.empfaenger.acknowledged_via == "portal"

    def test_schnittstelle(self, welt: Welt, portalkonto: tuple[User, Any]) -> None:
        user, _org = portalkonto
        antwort = welt.api(user, commands.RESPOND, welt.antwort(welt.mitglied, "declined", reason="Urlaub"))
        assert antwort.status_code == 201, antwort.content
        assert welt.zeile().response_source == "portal"
        empfang = welt.api(user, commands.ACKNOWLEDGE, {"recipient": str(welt.empfaenger.pk)})
        assert empfang.status_code == 201

        # Nur für die eigene Person
        fremd = welt.api(user, commands.RESPOND, welt.antwort(welt.brief, "declined"))
        assert fremd.status_code == 403 and fremd.json()["detail"] == commands.NOT_THIS_PERSON

    def test_zusage_mit_grund_422(self, welt: Welt, portalkonto: tuple[User, Any]) -> None:
        user, _org = portalkonto
        antwort = welt.api(user, commands.RESPOND, welt.antwort(welt.mitglied, "confirmed", reason="egal"))
        assert antwort.status_code == 422 and antwort.json()["detail"] == commands.CONFIRM_WITH_SUBSTITUTE


# =============================================================================
# Grund und Vertretung auf allen Wegen gleich
# =============================================================================


def test_zusage_ueber_den_link_hebt_die_absage_des_sitzungsdienstes_auf(welt: Welt) -> None:
    eingetragen = welt.api(
        welt.dienst,
        ladung.RUECKMELDUNG_EINTRAGEN,
        welt.antwort(welt.mitglied, "declined", reason="Dienstreise", substitute_requested=True),
    )
    assert eingetragen.status_code == 201, eingetragen.content
    zeile = welt.zeile()
    assert (zeile.substitute_requested, invitation_response_service.response_reason(zeile)) == (True, "Dienstreise")

    link = reverse("session_invitation_response", kwargs={"token": invitation_token.make_token(welt.empfaenger)})
    Client().post(link, {"action": "confirm", "reason": "wird verworfen"})

    zeile = welt.zeile()
    assert (zeile.status, zeile.response_source, zeile.substitute_requested) == ("confirmed", "link", False)
    assert invitation_response_service.response_reason(zeile) == ""
