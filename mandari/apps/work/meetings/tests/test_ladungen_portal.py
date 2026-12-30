# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rückmeldung zur Ladung im Work-Portal (Issue #225), gelesen über die Abfragen von Session (Issue #1590).

Die Zuordnung Work-Konto ↔ Person im Sitzungsdienst gilt nur bei bestätigter, eindeutig
gleicher E-Mail-Adresse und aktiver Verbindung Fraktion ↔ Verwaltung. Alles andere ordnet
nichts zu; fremde Ladungen bleiben unsichtbar.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any, cast

import pytest
from django.core import mail
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from apps.common.tests.factories import MembershipFactory, OrganizationFactory, RoleFactory, UserFactory
from apps.session.models import (
    SessionAgendaItem,
    SessionAPIToken,
    SessionAttendance,
    SessionInvitationRecipient,
    SessionMeeting,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPerson,
    SessionTenant,
)
from apps.session.services import invitation_service, portal_link_service
from apps.work.meetings import ladungen
from apps.work.motions.ris_submission import connect_with_token
from apps.work.motions.verwaltung_lokal import verbundene_verwaltung
from hub import abfragen as hub_abfragen
from hub.commands import CommandError

pytestmark = pytest.mark.django_db

EMAIL = "ratsmitglied@example.org"


@dataclass
class Portal:
    tenant: SessionTenant
    meeting: SessionMeeting
    person: SessionPerson
    org: Any
    user: Any
    client: Client
    token: SessionAPIToken


@pytest.fixture(autouse=True)
def _leerer_cache() -> None:
    cache.clear()


@pytest.fixture
def portal() -> Portal:
    tenant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")
    committee = SessionOrganization.objects.create(tenant=tenant, name="Hauptausschuss")
    person = SessionPerson.objects.create(tenant=tenant, given_name="Rita", family_name="Rat", email=EMAIL)
    SessionOrganizationMembership.objects.create(organization=committee, person=person, role="member")
    meeting = SessionMeeting.objects.create(
        tenant=tenant,
        name="Sitzung des Hauptausschusses",
        organization=committee,
        start=timezone.now() + timedelta(days=10),
        meeting_state="scheduled",
    )

    org = cast(Any, OrganizationFactory)(name="Fraktion Test", slug="fraktion-test")
    user = cast(Any, UserFactory)(email=EMAIL.upper(), email_verified=True)
    role = cast(Any, RoleFactory)(organization=org, permissions=["meetings.view"])
    membership = cast(Any, MembershipFactory)(user=user, organization=org, roles=[role])
    token, raw = SessionAPIToken.create_token(tenant, "Fraktion Test", can_submit_applications=True)
    connect_with_token(org, raw, membership)

    client = Client()
    client.force_login(user)
    return Portal(tenant, meeting, person, org, user, client, token)


def _versenden(portal: Portal) -> SessionInvitationRecipient:
    mail.outbox = []
    dispatch = invitation_service.send_invitations(portal.meeting, sent_by=None)
    return SessionInvitationRecipient.objects.get(dispatch=dispatch, person=portal.person)


def _url(portal: Portal, suffix: str = "") -> str:
    return f"/work/{portal.org.slug}/meetings/ladungen/{suffix}"


def _zugeordnet(portal: Portal) -> str | None:
    """Kennung der Person, die Session dem Konto im Portal zuordnet (Abfrage ``session.invitation.portal_list``)."""
    verwaltung = verbundene_verwaltung(portal.org)
    assert verwaltung is not None
    person, _ladungen = ladungen.portal(verwaltung, portal.user)
    return person.pk if person is not None else None


def test_zuordnung_nur_bei_bestaetigter_eindeutiger_adresse(portal: Portal) -> None:
    assert _zugeordnet(portal) == str(portal.person.pk)

    portal.user.email_verified = False
    portal.user.save()
    assert _zugeordnet(portal) is None

    portal.user.email_verified = True
    portal.user.save()
    SessionPerson.objects.create(tenant=portal.tenant, given_name="Doppelt", family_name="Adresse", email=EMAIL)
    assert _zugeordnet(portal) is None, "mehrdeutige Adresse"


def test_ohne_gueltige_verbindung_keine_zuordnung(portal: Portal) -> None:
    portal.token.is_active = False
    portal.token.save()

    assert verbundene_verwaltung(portal.org) is None
    assert portal_link_service.person_for_user_in_tenant(portal.user, portal.tenant) is None
    assert "Keine Verbindung zur Verwaltung" in portal.client.get(_url(portal)).content.decode()


def test_mandatskonto_zaehlt_vor_der_adresse(portal: Portal) -> None:
    """Issue #1899: Das verknüpfte Konto ist die Person, auch mit anderer Adresse; ein anderes mit ihrer Adresse nicht."""
    zuordnung = portal_link_service.person_for_user_in_tenant
    assert zuordnung(portal.user, portal.tenant) == portal.person
    assert portal_link_service.portal_person_ids(portal.tenant) == {portal.person.pk}

    portal.person.account = portal.user
    portal.person.email = "privat@example.org"
    portal.person.save()
    assert zuordnung(portal.user, portal.tenant) == portal.person
    assert portal_link_service.portal_person_ids(portal.tenant) == {portal.person.pk}

    portal.person.account = cast(Any, UserFactory)(email="mandat@example.org")
    portal.person.email = EMAIL
    portal.person.save()
    assert zuordnung(portal.user, portal.tenant) is None
    assert portal_link_service.portal_person_ids(portal.tenant) == set()


def test_ohne_aktive_verwaltung_keine_verbindung(portal: Portal) -> None:
    SessionTenant.objects.filter(pk=portal.tenant.pk).update(is_active=False)

    assert verbundene_verwaltung(portal.org) is None
    assert "Keine Verbindung zur Verwaltung" in portal.client.get(_url(portal)).content.decode()


def test_ladungen_nur_ueber_die_abfragen_von_session(portal: Portal, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ist der Sitzungsdienst abgeschaltet (keine Abfragen angemeldet), gibt es im Portal weder Ladungen noch PDF."""
    recipient = _versenden(portal)
    monkeypatch.setattr(hub_abfragen, "_handler", {})

    assert "Keine Verbindung zur Verwaltung" in portal.client.get(_url(portal)).content.decode()
    assert portal.client.post(_url(portal, f"{recipient.id}/rueckmeldung/"), {"action": "confirm"}).status_code == 404
    assert portal.client.get(_url(portal, f"{recipient.id}/tagesordnung.pdf")).status_code == 404
    assert not SessionAttendance.objects.filter(person=portal.person).exists()


def test_liste_zeigt_versaende_rueckmeldung_und_vertretungsanfrage(portal: Portal) -> None:
    recipient = _versenden(portal)
    vertretene = SessionPerson.objects.create(tenant=portal.tenant, given_name="Vera", family_name="Vertreten")
    SessionInvitationRecipient.objects.filter(pk=recipient.pk).update(substitute_for=vertretene)
    SessionAttendance.objects.create(
        meeting=portal.meeting, person=portal.person, status="declined", substitute_requested=True
    )

    verwaltung = verbundene_verwaltung(portal.org)
    assert verwaltung is not None and verwaltung.name == "Stadt Musterstadt"
    person, eintraege = ladungen.portal(verwaltung, portal.user)

    assert person is not None and len(eintraege) == 1
    ladung = eintraege[0]
    assert ladung.meeting.name == "Sitzung des Hauptausschusses"
    assert ladung.meeting.organization.name == "Hauptausschuss"
    assert ladung.meeting.start == portal.meeting.start
    assert [row.id for row in ladung.rows] == [str(recipient.pk)]
    assert ladung.latest.dispatch.get_dispatch_type_display() == "Ladung"
    assert ladung.open_rows == list(ladung.rows), "zugestellt, Empfang noch nicht bestätigt"
    assert ladung.attendance is not None and ladung.attendance.status == "declined"
    assert ladung.attendance.substitute_requested
    assert ladung.substitute_for is not None and ladung.substitute_for.display_name == vertretene.display_name
    assert ladung.can_respond

    html = portal.client.get(_url(portal)).content.decode()
    assert "Vera Vertreten bittet Sie um Vertretung" in html


def test_ladung_im_portal_bestaetigen_und_absagen(portal: Portal) -> None:
    recipient = _versenden(portal)

    html = portal.client.get(_url(portal)).content.decode()
    assert "Sitzung des Hauptausschusses" in html
    recipient.refresh_from_db()
    assert recipient.acknowledged_at is None, "Anzeigen im Portal bestätigt nichts"

    response = portal.client.post(
        _url(portal, f"{recipient.id}/rueckmeldung/"), {"action": "decline", "reason": "Urlaub"}
    )

    assert response.status_code == 302
    attendance = SessionAttendance.objects.get(meeting=portal.meeting, person=portal.person)
    assert attendance.status == "declined" and attendance.response_source == "portal"
    recipient.refresh_from_db()
    assert recipient.acknowledged_via == "portal"

    pdf = portal.client.get(_url(portal, f"{recipient.id}/tagesordnung.pdf"))
    assert pdf.status_code == 200 and pdf["Content-Type"] == "application/pdf"


def test_gespeicherte_rueckmeldung_ohne_namen_der_vertretung(portal: Portal, monkeypatch: pytest.MonkeyPatch) -> None:
    """Scheitert nach dem Befehl die Abfrage der Namen (Verbindung beendet), bleibt es bei der Erfolgsmeldung."""
    recipient = _versenden(portal)

    def _beendet(*args: Any, **kwargs: Any) -> list[str]:
        raise CommandError.of(404, "nicht-gefunden", "Verwaltung nicht gefunden")

    monkeypatch.setattr(ladungen, "namen", _beendet)
    response = portal.client.post(_url(portal, f"{recipient.id}/rueckmeldung/"), {"action": "confirm"}, follow=True)

    assert response.status_code == 200
    assert "Ihre Rückmeldung ist gespeichert." in [str(m) for m in response.context["messages"]]
    assert SessionAttendance.objects.get(meeting=portal.meeting, person=portal.person).status == "confirmed"


def test_nach_sitzungsbeginn_keine_rueckmeldung_im_portal(portal: Portal) -> None:
    recipient = _versenden(portal)
    SessionMeeting.objects.filter(pk=portal.meeting.pk).update(start=timezone.now() - timedelta(minutes=1))

    response = portal.client.post(_url(portal, f"{recipient.id}/rueckmeldung/"), {"action": "confirm"}, follow=True)

    assert "bereits begonnen" in response.content.decode()
    assert not SessionAttendance.objects.filter(person=portal.person).exists()


def test_fremde_ladungen_bleiben_unsichtbar(portal: Portal) -> None:
    _versenden(portal)
    other = SessionPerson.objects.create(
        tenant=portal.tenant, given_name="Otto", family_name="Other", email="other@example.org"
    )
    SessionOrganizationMembership.objects.create(organization=portal.meeting.organization, person=other)
    # Nachladung nur mit Nachtrags-TOP
    SessionAgendaItem.objects.create(
        meeting=portal.meeting, number="9", order=9, name="Nachtrag", is_supplementary=True
    )
    dispatch = invitation_service.send_invitations(portal.meeting, sent_by=None, dispatch_type="supplementary")
    fremd = SessionInvitationRecipient.objects.get(dispatch=dispatch, person=other)

    assert portal.client.post(_url(portal, f"{fremd.id}/rueckmeldung/"), {"action": "confirm"}).status_code == 404
    assert portal.client.get(_url(portal, f"{fremd.id}/tagesordnung.pdf")).status_code == 404
    assert not SessionAttendance.objects.filter(person=other).exists()


def test_ohne_zuordnung_kein_zugriff(portal: Portal) -> None:
    recipient = _versenden(portal)
    portal.user.email_verified = False
    portal.user.save()

    assert "Keine Zuordnung zum Sitzungsdienst" in portal.client.get(_url(portal)).content.decode()
    assert portal.client.post(_url(portal, f"{recipient.id}/rueckmeldung/"), {"action": "confirm"}).status_code == 404


def test_zustellweg_portal_nur_mit_portalzugang(portal: Portal) -> None:
    portal.person.delivery_channel = "portal"
    portal.person.save()

    recipient = _versenden(portal)
    assert recipient.channel == "portal"
    assert mail.outbox[0].attachments == [], "Portal-Hinweis ohne Anhänge"
    assert "mandari Work" in mail.outbox[0].body

    portal.token.is_active = False
    portal.token.save()
    recipient = _versenden(portal)
    assert recipient.channel == "email", "ohne Portalzugang Rückfall auf E-Mail"
    assert len(mail.outbox[0].attachments) == 2


# --- Tagesordnung im Portal: Fassung nach dem heutigen Empfängerkreis --------------------------------------------

NOE_TOP = "Grundstücksverkauf Musterweg"


def _abruf(portal: Portal, recipient: SessionInvitationRecipient, monkeypatch: pytest.MonkeyPatch) -> tuple[bool, str]:
    """Tagesordnung im Portal abrufen: gewählte Fassung (mit NÖ-Teil?) und das HTML, aus dem das PDF entsteht."""
    fassungen: list[bool] = []
    seiten: list[str] = []
    original = invitation_service.build_agenda_pdf

    def _fassung(meeting: SessionMeeting, **kwargs: Any) -> bytes:
        fassungen.append(kwargs["include_non_public"])
        return original(meeting, **kwargs)

    def _seite(html: str, *args: Any, **kwargs: Any) -> bytes:
        seiten.append(html)
        return b"%PDF-1.4"

    monkeypatch.setattr(invitation_service, "build_agenda_pdf", _fassung)
    monkeypatch.setattr(invitation_service, "html_to_pdf", _seite)
    response = portal.client.get(_url(portal, f"{recipient.id}/tagesordnung.pdf"))
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    return fassungen[-1], seiten[-1]


def _geladen_mit_noe_top(portal: Portal) -> SessionInvitationRecipient:
    recipient = _versenden(portal)
    assert recipient.includes_non_public, "Mitglieder erhalten die vollständige Ladung"
    # Nach dem Versand ergänzt: Der Abruf im Portal zeigt den heutigen Stand der Tagesordnung
    SessionAgendaItem.objects.create(meeting=portal.meeting, number="N1", order=5, name=NOE_TOP, is_public=False)
    return recipient


def _mitgliedschaft(portal: Portal) -> SessionOrganizationMembership:
    return SessionOrganizationMembership.objects.get(organization=portal.meeting.organization, person=portal.person)


def test_tagesordnung_mit_noe_teil_fuer_mitglied_und_stellvertretung(
    portal: Portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    recipient = _geladen_mit_noe_top(portal)

    vollstaendig, html = _abruf(portal, recipient, monkeypatch)
    assert vollstaendig and NOE_TOP in html

    # Stellvertretung eines anderen Mitglieds: weiter ein Sitz mit vollständiger Tagesordnung
    anderes = SessionPerson.objects.create(tenant=portal.tenant, given_name="Vera", family_name="Vertreten")
    SessionOrganizationMembership.objects.create(organization=portal.meeting.organization, person=anderes)
    SessionOrganizationMembership.objects.filter(pk=_mitgliedschaft(portal).pk).update(
        role="deputy_chair", substitute_for=anderes
    )
    vollstaendig, html = _abruf(portal, recipient, monkeypatch)
    assert vollstaendig and NOE_TOP in html


def test_tagesordnung_ohne_noe_teil_nach_ausscheiden_vor_dem_sitzungstag(
    portal: Portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    recipient = _geladen_mit_noe_top(portal)
    sitzungstag = timezone.localtime(portal.meeting.start).date()
    SessionOrganizationMembership.objects.filter(pk=_mitgliedschaft(portal).pk).update(
        end_date=sitzungstag - timedelta(days=1)
    )

    vollstaendig, html = _abruf(portal, recipient, monkeypatch)

    assert not vollstaendig, "Wer zum Sitzungstag nicht mehr dem Gremium angehört, erhält die öffentliche Fassung"
    assert NOE_TOP not in html


def test_tagesordnung_ohne_noe_teil_nach_wechsel_zu_gast(portal: Portal, monkeypatch: pytest.MonkeyPatch) -> None:
    recipient = _geladen_mit_noe_top(portal)
    SessionOrganizationMembership.objects.filter(pk=_mitgliedschaft(portal).pk).update(role="guest")

    vollstaendig, html = _abruf(portal, recipient, monkeypatch)

    assert not vollstaendig and NOE_TOP not in html


def test_tagesordnung_bleibt_vollstaendig_bei_ende_nach_dem_sitzungstag(
    portal: Portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Endet die Mitgliedschaft erst nach dem Sitzungstag, gehört die Person zum Empfängerkreis dieser Sitzung."""
    recipient = _geladen_mit_noe_top(portal)
    sitzungstag = timezone.localtime(portal.meeting.start).date()
    SessionOrganizationMembership.objects.filter(pk=_mitgliedschaft(portal).pk).update(
        end_date=sitzungstag + timedelta(days=1)
    )

    vollstaendig, html = _abruf(portal, recipient, monkeypatch)

    assert vollstaendig and NOE_TOP in html
