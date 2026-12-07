"""
Anwesenheit in Session (Issue #1821, Stufe 4): Sitzung und Vorlage zeigen „Gerade hier: …“ nur innerhalb des Mandanten.

- Kreis: aktive Konten des Mandanten der Sitzung bzw. Vorlage; ein anderer Mandant, ein deaktiviertes Konto oder ein
  abgeschalteter Mandant haben keinen Kreis (weder sichtbar noch sehen sie andere).
- Die Seiten (altes und neues Design) tragen die Zeile ``data-echtzeit-da`` mit ihrem Thema.
"""

from __future__ import annotations

import pytest
from django.utils import timezone

from apps.common.echtzeit import themen
from apps.session import echtzeit as session_echtzeit
from apps.session import rahmen
from apps.session.models import SessionMeeting, SessionOrganization, SessionPaper, SessionTenant
from apps.session.tests._niederschrift import client, nutzer

pytestmark = pytest.mark.django_db


def _mandant(slug: str) -> tuple[SessionTenant, SessionMeeting, SessionPaper]:
    tenant = SessionTenant.objects.create(name=f"Stadt {slug}", slug=slug)
    rat = SessionOrganization.objects.create(tenant=tenant, name="Rat")
    sitzung = SessionMeeting.objects.create(tenant=tenant, name="Ratssitzung", organization=rat, start=timezone.now())
    vorlage = SessionPaper.objects.create(tenant=tenant, name="Radweg", reference="V/2026/001", main_organization=rat)
    return tenant, sitzung, vorlage


def test_kreis_ist_der_mandant() -> None:
    tenant, sitzung, vorlage = _mandant("nord")
    anna = nutzer(tenant, "anna", "view_meetings", "view_papers")
    bert = nutzer(tenant, "bert", "view_meetings", "view_papers")
    fremd = nutzer(_mandant("sued")[0], "fremd", "view_meetings", "view_papers")

    for thema in (session_echtzeit.gremiensitzung(sitzung.pk), session_echtzeit.vorlage(vorlage.pk)):
        gruppe = themen.anwesenheitsgruppe(anna.user, thema)
        assert gruppe is not None
        assert themen.anwesenheitsgruppe(bert.user, thema) == gruppe, "derselbe Mandant, derselbe Raum"
        assert themen.anwesenheitsgruppe(fremd.user, thema) is None, "anderer Mandant"
    assert themen.anwesenheitsgruppe(anna.user, session_echtzeit.gremiensitzung(vorlage.pk)) is None, "unbekannt"
    assert {session_echtzeit.GREMIENSITZUNG, session_echtzeit.VORLAGE} <= themen.mit_anwesenheit()


def test_kein_kreis_fuer_deaktivierte_konten_und_mandanten() -> None:
    tenant, sitzung, _ = _mandant("nord")
    anna = nutzer(tenant, "anna", "view_meetings")
    thema = session_echtzeit.gremiensitzung(sitzung.pk)

    anna.is_active = False
    anna.save(update_fields=["is_active"])
    assert themen.anwesenheitsgruppe(anna.user, thema) is None
    anna.is_active = True
    anna.save(update_fields=["is_active"])
    SessionTenant.objects.filter(pk=tenant.pk).update(is_active=False)
    assert themen.anwesenheitsgruppe(anna.user, thema) is None


@pytest.mark.parametrize("neu", [False, True])
def test_sitzung_und_vorlage_tragen_die_zeile(neu: bool) -> None:
    tenant, sitzung, vorlage = _mandant("nord")
    rahmen.setzen(tenant, neu)
    leser = client(nutzer(tenant, "leser", "view_meetings", "view_papers"))

    seiten = {
        session_echtzeit.gremiensitzung(sitzung.pk): f"/session/{tenant.slug}/meetings/{sitzung.pk}/",
        session_echtzeit.vorlage(vorlage.pk): f"/session/{tenant.slug}/papers/{vorlage.pk}/",
    }
    for thema, adresse in seiten.items():
        antwort = leser.get(adresse)
        assert antwort.status_code == 200, adresse
        html = antwort.content.decode()
        assert html.count(f'data-echtzeit-da="{thema}"') == 1, adresse
        assert f'data-echtzeit="{thema}" data-echtzeit-da="{thema}"' in html, "abonniert ihr Thema selbst"
