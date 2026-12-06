# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abfragen von Session für Einreichung und Rückmeldung (``apps/session/abfragen.py``, Issue #1590): Work liest den Stand
eines Tokens, eingereichte Anträge und den Rückmeldestand nur hierüber.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any, cast

import pytest
from django.utils import timezone

from apps.common.tests.factories import OrganizationFactory, UserFactory
from apps.session import abfragen as session_abfragen
from apps.session.models import (
    SessionAgendaItem,
    SessionAPIToken,
    SessionApplication,
    SessionConsultation,
    SessionMeeting,
    SessionOrganization,
    SessionPaper,
    SessionTenant,
)
from apps.session.services import application_feedback
from apps.session.services.application_service import convert_to_paper
from apps.work.motions.administration_feedback import feedback_from_dict
from hub.abfragen import abfragen
from hub.commands import CommandError

pytestmark = pytest.mark.django_db


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt-abfragen")


@pytest.fixture
def rat(tenant: SessionTenant) -> SessionOrganization:
    return SessionOrganization.objects.create(tenant=tenant, name="Rat der Stadt", organization_type="council")


@pytest.fixture
def fraktion() -> Any:
    return cast(Any, OrganizationFactory)()


def _antrag(tenant: SessionTenant, organization: Any = None, user: Any = None, **kwargs: Any) -> SessionApplication:
    return SessionApplication.objects.create(
        tenant=tenant,
        title="Bänke im Stadtpark",
        justification="Weil.",
        resolution_proposal="Aufstellen.",
        submitter_name="Fraktion",
        submitter_email="f@example.org",
        submitting_organization=organization,
        submitted_by_user=user,
        **kwargs,
    )


def _status(aufruf: Callable[[], Any]) -> int:
    with pytest.raises(CommandError) as fehler:
        aufruf()
    return fehler.value.problem.status


def _feedback(application: Any, organization: Any) -> Any:
    return abfragen(
        session_abfragen.APPLICATION_FEEDBACK,
        {"application": str(application.pk), "organization": str(organization.pk)},
    )


class TestToken:
    def test_status_nennt_die_verwaltung_auch_ohne_token(self, tenant: SessionTenant) -> None:
        token, _raw = SessionAPIToken.create_token(tenant, "Fraktion", can_submit_applications=True)
        mandant = f"session:{tenant.pk}"

        mit = abfragen(session_abfragen.TOKEN_STATUS, {"token_hash": token.token}, mandant=mandant)
        ohne = abfragen(session_abfragen.TOKEN_STATUS, {"token_hash": "0" * 64}, mandant=mandant)

        assert mit["tenant"]["name"] == "Stadt Musterstadt"
        assert mit["token"] == {"valid": True, "can_submit": True, "prefix": token.token_prefix}
        assert ohne == {"tenant": mit["tenant"], "token": None}
        unbekannt = f"session:{uuid.uuid4()}"
        assert (
            _status(lambda: abfragen(session_abfragen.TOKEN_STATUS, {"token_hash": "0" * 64}, mandant=unbekannt)) == 404
        )

    def test_lookup_findet_das_token_in_allen_mandanten(self, tenant: SessionTenant) -> None:
        token, raw = SessionAPIToken.create_token(tenant, "Fraktion", can_submit_applications=False)

        daten = abfragen(session_abfragen.TOKEN_LOOKUP, {"token_hash": SessionAPIToken.hash_token(raw)})

        assert daten["tenant"]["id"] == str(tenant.pk)
        assert daten["token"]["can_submit"] is False and daten["token"]["prefix"] == token.token_prefix
        assert _status(lambda: abfragen(session_abfragen.TOKEN_LOOKUP, {"token_hash": "1" * 64})) == 404
        assert _status(lambda: abfragen(session_abfragen.TOKEN_LOOKUP, {"token_hash": "kurz"})) == 422


class TestRueckmeldestand:
    def test_derselbe_stand_wie_im_sitzungsdienst(
        self, tenant: SessionTenant, rat: SessionOrganization, fraktion: Any
    ) -> None:
        application = _antrag(tenant, fraktion)
        paper, _created = convert_to_paper(application)
        paper.status, paper.reference = "approved", "V/2026/0042"
        paper.save()
        meeting = SessionMeeting.objects.create(
            tenant=tenant, organization=rat, name="Ratssitzung", start=timezone.now() + timedelta(days=5)
        )
        item = SessionAgendaItem.objects.create(meeting=meeting, number="7", name="Bänke", paper=paper)
        SessionConsultation.objects.create(
            paper=paper, organization=rat, meeting=meeting, agenda_item=item, role="decision"
        )
        item.vote_result, item.resolution_number = "approved", "B/2026/0003"
        item.save()
        application.refresh_from_db()

        daten = _feedback(application, fraktion)["feedback"]

        # Verlustfrei: Work liest daraus genau den Stand, den Session baut (öffentliche Stationen, Beschluss, Nummer)
        assert feedback_from_dict(daten) == application_feedback.build(application)
        assert daten["paper"]["reference"] == "V/2026/0042" and daten["decision"]["result"] == "approved"

    def test_nur_fuer_die_einreichende_organisation(self, tenant: SessionTenant, fraktion: Any) -> None:
        application = _antrag(tenant, fraktion)
        andere = cast(Any, OrganizationFactory)()

        # Fremd wie unbekannt: 404 mit demselben Text, verrät nicht, ob es den Antrag gibt
        with pytest.raises(CommandError) as fremd:
            _feedback(application, andere)
        with pytest.raises(CommandError) as unbekannt:
            _feedback(SessionApplication(pk=uuid.uuid4()), fraktion)
        assert fremd.value.problem.status == unbekannt.value.problem.status == 404
        assert fremd.value.problem.detail == unbekannt.value.problem.detail
        ungueltig = {"application": str(application.pk), "organization": "keine"}
        assert _status(lambda: abfragen(session_abfragen.APPLICATION_FEEDBACK, ungueltig)) == 422

    def test_drucksachennummer_nur_wenn_veroeffentlicht(self, tenant: SessionTenant, fraktion: Any) -> None:
        veroeffentlicht, entwurf, ohne_vorlage = (_antrag(tenant, fraktion) for _ in range(3))
        fremd = _antrag(tenant, cast(Any, OrganizationFactory)())
        for application, status in ((veroeffentlicht, "approved"), (entwurf, "draft"), (fremd, "approved")):
            paper, _created = convert_to_paper(application)
            SessionPaper.objects.filter(pk=paper.pk).update(status=status, reference=f"V-{application.pk.hex[:6]}")
        kennungen = [str(a.pk) for a in (veroeffentlicht, entwurf, ohne_vorlage, fremd)]

        daten = abfragen(
            session_abfragen.PAPER_REFERENCES, {"organization": str(fraktion.pk), "applications": kennungen}
        )

        assert daten["references"] == {str(veroeffentlicht.pk): f"V-{veroeffentlicht.pk.hex[:6]}", str(entwurf.pk): ""}


class TestEingereicht:
    def test_nur_der_eigene_antrag_mit_eingangsnummer(self, tenant: SessionTenant, fraktion: Any) -> None:
        person, andere = cast(Any, UserFactory)(), cast(Any, UserFactory)()
        application = _antrag(tenant, fraktion, person, reference="E/2026/0001")

        def aufruf(user: Any, mandant: Any = tenant.pk, **weiter: Any) -> Any:
            parameter = {"application": str(application.pk), "organization": str(fraktion.pk), **weiter}
            return abfragen(
                session_abfragen.SUBMITTED, parameter, mandant=f"session:{mandant}", akteur=f"user:{user.pk}"
            )

        assert aufruf(person) == {
            "id": str(application.pk),
            "reference": "E/2026/0001",
            "tenant_name": "Stadt Musterstadt",
        }
        assert aufruf(person, with_attachments=True)["attachments"] == 0
        assert _status(lambda: aufruf(andere)) == 404
        assert _status(lambda: aufruf(person, mandant=uuid.uuid4())) == 404

    def test_liste_der_einreichungen_der_organisation(self, tenant: SessionTenant, fraktion: Any) -> None:
        eigener = _antrag(tenant, fraktion, reference="E/1")
        _antrag(tenant, cast(Any, OrganizationFactory)(), reference="E/2")

        daten = abfragen(session_abfragen.SUBMITTED_LIST, {"organization": str(fraktion.pk)})

        assert [eintrag["id"] for eintrag in daten["applications"]] == [str(eigener.pk)]
        assert daten["applications"][0]["status_label"] == eigener.get_status_display()
        assert daten["applications"][0]["tenant_name"] == "Stadt Musterstadt"

    def test_zielgremien_und_anhangsregel(self, tenant: SessionTenant, rat: SessionOrganization) -> None:
        SessionOrganization.objects.create(tenant=tenant, name="Verwaltungsvorstand", organization_type="other")

        gremien = abfragen(session_abfragen.TARGET_ORGANIZATIONS, mandant=f"session:{tenant.pk}")
        dateien = [{"name": "antrag.pdf", "size": 1000}, {"name": "programm.exe", "size": 10}]
        gruende = abfragen(session_abfragen.ATTACHMENT_CHECK, {"files": dateien})

        assert gremien == {"organizations": [{"id": str(rat.pk), "name": "Rat der Stadt"}]}
        assert gruende["reasons"][0] is None and gruende["reasons"][1]
        kaputt = {"files": [{"name": "a.pdf", "size": "groß"}]}
        assert _status(lambda: abfragen(session_abfragen.ATTACHMENT_CHECK, kaputt)) == 422
