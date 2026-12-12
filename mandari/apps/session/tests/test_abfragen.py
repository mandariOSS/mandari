# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abfragen, die Session für andere Module beantwortet (``apps/session/abfragen.py``, Issue #1590).

Work liest Ladungen und den Stand seiner Verbindung nur hierüber. Geprüft wird beim Eigentümer: die Zuordnung der
Person wie bei den Rückmeldebefehlen, fremde Versände unsichtbar, Ergebnisse nur als JSON-Werte.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, cast

import pytest
from django.utils import timezone

from apps.common.tests.factories import MembershipFactory, OrganizationFactory, RoleFactory, UserFactory
from apps.session import abfragen as session_abfragen
from apps.session.models import (
    SessionAPIToken,
    SessionInvitationRecipient,
    SessionMeeting,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPerson,
    SessionTenant,
)
from apps.session.services import invitation_service
from apps.work.motions.ris_submission import connect_with_token
from hub.abfragen import Datei, abfragen, angemeldet
from hub.commands import CommandError

pytestmark = pytest.mark.django_db

EMAIL = "ratsmitglied@example.org"


@dataclass
class Welt:
    tenant: SessionTenant
    meeting: SessionMeeting
    person: SessionPerson
    user: Any
    token: SessionAPIToken

    @property
    def mandant(self) -> str:
        return f"session:{self.tenant.pk}"

    @property
    def akteur(self) -> str:
        return f"user:{self.user.pk}"


@pytest.fixture(autouse=True)
def _pdf(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ladungen ohne echte PDF-Erzeugung (hier geht es um die Abfragen, nicht um das Dokument)."""
    monkeypatch.setattr(invitation_service, "html_to_pdf", lambda html, *args, **kwargs: b"%PDF-1.4")


@pytest.fixture
def welt() -> Welt:
    tenant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")
    gremium = SessionOrganization.objects.create(tenant=tenant, name="Hauptausschuss")
    person = SessionPerson.objects.create(tenant=tenant, given_name="Rita", family_name="Rat", email=EMAIL)
    SessionOrganizationMembership.objects.create(organization=gremium, person=person, role="member")
    meeting = SessionMeeting.objects.create(
        tenant=tenant,
        name="Sitzung des Hauptausschusses",
        organization=gremium,
        start=timezone.now() + timedelta(days=10),
        meeting_state="scheduled",
    )
    org = cast(Any, OrganizationFactory)(name="Fraktion Test", slug="fraktion-test")
    user = cast(Any, UserFactory)(email=EMAIL, email_verified=True)
    role = cast(Any, RoleFactory)(organization=org, permissions=["meetings.view"])
    membership = cast(Any, MembershipFactory)(user=user, organization=org, roles=[role])
    token, raw = SessionAPIToken.create_token(tenant, "Fraktion Test", can_submit_applications=True)
    connect_with_token(org, raw, membership)
    return Welt(tenant, meeting, person, user, token)


def _versenden(welt: Welt) -> SessionInvitationRecipient:
    dispatch = invitation_service.send_invitations(welt.meeting, sent_by=None)
    return SessionInvitationRecipient.objects.get(dispatch=dispatch, person=welt.person)


def _status(aufruf: Any) -> int:
    with pytest.raises(CommandError) as fehler:
        aufruf()
    return fehler.value.problem.status


@pytest.mark.parametrize(
    "name",
    [
        session_abfragen.TOKEN_STATUS,
        session_abfragen.PORTAL_LIST,
        session_abfragen.PORTAL_RECIPIENT,
        session_abfragen.PORTAL_AGENDA,
        session_abfragen.PERSON_NAMES,
    ],
)
def test_abfragen_sind_angemeldet(name: str) -> None:
    assert angemeldet(name)


class TestTokenStatus:
    def test_stand_zum_hash(self, welt: Welt) -> None:
        daten = abfragen(session_abfragen.TOKEN_STATUS, {"token_hash": welt.token.token}, mandant=welt.mandant)

        assert daten == {
            "tenant": {"id": str(welt.tenant.pk), "name": "Stadt Musterstadt", "active": True},
            "token": {"valid": True, "can_submit": True, "prefix": welt.token.token_prefix},
        }

    def test_zurueckgezogen_und_verwaltung_deaktiviert(self, welt: Welt) -> None:
        SessionAPIToken.objects.filter(pk=welt.token.pk).update(is_active=False)
        SessionTenant.objects.filter(pk=welt.tenant.pk).update(is_active=False)

        daten = abfragen(session_abfragen.TOKEN_STATUS, {"token_hash": welt.token.token}, mandant=welt.mandant)

        assert daten["token"]["valid"] is False and daten["tenant"]["active"] is False

    def test_unbekannt_fremd_oder_ungueltig(self, welt: Welt) -> None:
        fremd = SessionTenant.objects.create(name="Andere Stadt", slug="andere")

        def frage(token_hash: Any, mandant: str) -> Any:
            return lambda: abfragen(session_abfragen.TOKEN_STATUS, {"token_hash": token_hash}, mandant=mandant)

        assert frage("0" * 64, welt.mandant)()["token"] is None
        bei_fremd = frage(welt.token.token, f"session:{fremd.pk}")()
        assert bei_fremd == {"tenant": {"id": str(fremd.pk), "name": "Andere Stadt", "active": True}, "token": None}, (
            "Token eines anderen Mandanten"
        )
        assert _status(frage(welt.token.token, f"session:{uuid.uuid4()}")) == 404
        assert _status(frage(welt.token.token, f"org:{welt.tenant.pk}")) == 404
        assert _status(frage("kurz", welt.mandant)) == 422
        assert _status(frage(None, welt.mandant)) == 422


class TestLadungenImPortal:
    def test_liste_nur_mit_zuordnung(self, welt: Welt) -> None:
        _versenden(welt)

        daten = abfragen(session_abfragen.PORTAL_LIST, mandant=welt.mandant, akteur=welt.akteur)
        assert daten["person"] == {"id": str(welt.person.pk), "name": welt.person.display_name}
        assert [eintrag["meeting"]["id"] for eintrag in daten["invitations"]] == [str(welt.meeting.pk)]

        ohne = abfragen(session_abfragen.PORTAL_LIST, mandant=welt.mandant, akteur=f"user:{uuid.uuid4()}")
        assert ohne == {"person": None, "invitations": []}
        assert abfragen(session_abfragen.PORTAL_LIST, mandant=welt.mandant)["person"] is None

    def test_versand_der_person(self, welt: Welt) -> None:
        recipient = _versenden(welt)

        daten = abfragen(
            session_abfragen.PORTAL_RECIPIENT,
            {"recipient": str(recipient.pk)},
            mandant=welt.mandant,
            akteur=welt.akteur,
        )

        assert daten == {
            "recipient": str(recipient.pk),
            "meeting": str(welt.meeting.pk),
            "person": str(welt.person.pk),
            "open_for_responses": True,
        }
        SessionMeeting.objects.filter(pk=welt.meeting.pk).update(start=timezone.now() - timedelta(minutes=1))
        daten = abfragen(
            session_abfragen.PORTAL_RECIPIENT,
            {"recipient": str(recipient.pk)},
            mandant=welt.mandant,
            akteur=welt.akteur,
        )
        assert daten["open_for_responses"] is False, "Sitzung hat begonnen"

    def test_fremder_versand_und_fehlende_zuordnung(self, welt: Welt) -> None:
        andere = SessionPerson.objects.create(
            tenant=welt.tenant, given_name="Otto", family_name="Other", email="otto.other@example.org"
        )
        SessionOrganizationMembership.objects.create(
            organization=welt.meeting.organization, person=andere, role="member"
        )
        recipient = _versenden(welt)
        fremd = SessionInvitationRecipient.objects.get(dispatch=recipient.dispatch, person=andere)

        for name in (session_abfragen.PORTAL_RECIPIENT, session_abfragen.PORTAL_AGENDA):
            for kennung, erwartet in ((fremd.pk, 404), (uuid.uuid4(), 404), ("kein-uuid", 404)):
                aufruf = lambda n=name, k=kennung: abfragen(  # noqa: E731
                    n, {"recipient": str(k)}, mandant=welt.mandant, akteur=welt.akteur
                )
                assert _status(aufruf) == erwartet
            ohne_person = lambda n=name: abfragen(  # noqa: E731
                n, {"recipient": str(recipient.pk)}, mandant=welt.mandant, akteur=f"user:{uuid.uuid4()}"
            )
            assert _status(ohne_person) == 403

    def test_tagesordnung_als_pdf(self, welt: Welt) -> None:
        recipient = _versenden(welt)

        datei = abfragen(
            session_abfragen.PORTAL_AGENDA, {"recipient": str(recipient.pk)}, mandant=welt.mandant, akteur=welt.akteur
        )

        assert datei == Datei(name="einladung-tagesordnung.pdf", inhalt=b"%PDF-1.4", typ="application/pdf")

    def test_namen_in_reihenfolge_nur_im_mandanten(self, welt: Welt) -> None:
        erste = SessionPerson.objects.create(tenant=welt.tenant, given_name="Erika", family_name="Erste")
        zweite = SessionPerson.objects.create(tenant=welt.tenant, given_name="Zora", family_name="Zweite")
        fremd_tenant = SessionTenant.objects.create(name="Andere Stadt", slug="andere")
        fremd = SessionPerson.objects.create(tenant=fremd_tenant, given_name="Fritz", family_name="Fremd")
        ids = [str(zweite.pk), str(fremd.pk), str(erste.pk)]

        daten = abfragen(session_abfragen.PERSON_NAMES, {"ids": ids}, mandant=welt.mandant, akteur=welt.akteur)

        assert daten == {"names": [zweite.display_name, erste.display_name]}
        ohne_person = lambda: abfragen(  # noqa: E731
            session_abfragen.PERSON_NAMES, {"ids": ids}, mandant=welt.mandant, akteur=f"user:{uuid.uuid4()}"
        )
        assert _status(ohne_person) == 403
        zu_viele = lambda: abfragen(  # noqa: E731
            session_abfragen.PERSON_NAMES,
            {"ids": [str(uuid.uuid4()) for _ in range(session_abfragen.MAX_NAMES + 1)]},
            mandant=welt.mandant,
            akteur=welt.akteur,
        )
        assert _status(zu_viele) == 422

    def test_deaktivierte_verwaltung_ist_unbekannt(self, welt: Welt) -> None:
        SessionTenant.objects.filter(pk=welt.tenant.pk).update(is_active=False)

        assert _status(lambda: abfragen(session_abfragen.PORTAL_LIST, mandant=welt.mandant, akteur=welt.akteur)) == 404
