"""
Namen der Stammdaten sind verschlüsselt (#1695, session.0083): Die Datenbank sortiert nicht mehr nach ihnen.
Auswahllisten sortiert der Template-Filter ``sortiert``, Standard-TOPs gleicher Ordnung ``in_reihenfolge``.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.template import Context, Template
from django.utils import timezone

from apps.common.feldverschluesselung import erster_mit
from apps.session.models import SessionMeeting, SessionOrganization, SessionStandardAgendaItem, SessionTenant
from apps.session.services import textblock_service

pytestmark = pytest.mark.django_db


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Sortiert", slug="sortiert")


def _namen(vorlage: str, **kontext: object) -> list[str]:
    ausgabe = Template("{% load verschluesselung %}" + vorlage).render(Context(kontext))
    return [name for name in ausgabe.split(";") if name]


def test_filter_sortiert_auswahl_nach_dem_entschluesselten_namen(tenant: SessionTenant) -> None:
    for name in ("Rat", "ausschuss", "Bauausschuss"):
        SessionOrganization.objects.create(tenant=tenant, name=name)
    gremien = SessionOrganization.objects.filter(tenant=tenant)

    assert _namen("{% for o in gremien|sortiert %}{{ o.name }};{% endfor %}", gremien=gremien) == [
        "ausschuss",
        "Bauausschuss",
        "Rat",
    ]


def test_filter_sortiert_nach_mehreren_feldern(tenant: SessionTenant) -> None:
    for kurz, name in (("B", "Zweiter"), ("A", "Dritter"), ("A", "Erster")):
        SessionOrganization.objects.create(tenant=tenant, name=name, short_name=kurz)
    gremien = SessionOrganization.objects.filter(tenant=tenant)

    vorlage = '{% for o in gremien|sortiert:"short_name, name" %}{{ o.name }};{% endfor %}'
    assert _namen(vorlage, gremien=gremien) == ["Dritter", "Erster", "Zweiter"]
    assert _namen("{% for o in nichts|sortiert %}{{ o.name }};{% endfor %}", nichts=None) == []


def test_standard_tops_gleicher_ordnung_nach_dem_betreff(tenant: SessionTenant) -> None:
    rat = SessionOrganization.objects.create(tenant=tenant, name="Rat")
    for name in ("Zuletzt", "anfangs", "Mitte"):
        SessionStandardAgendaItem.objects.create(tenant=tenant, name=name, placement="start", order=10)
    SessionStandardAgendaItem.objects.create(tenant=tenant, name="Aaa danach", placement="start", order=20)
    sitzung = SessionMeeting.objects.create(
        tenant=tenant, name="Ratssitzung", organization=rat, start=timezone.now() + timedelta(days=7)
    )

    assert textblock_service.apply_standard_items(sitzung) == 4
    assert [top.name for top in sitzung.agenda_items.order_by("order")] == ["anfangs", "Mitte", "Zuletzt", "Aaa danach"]


def test_erster_mit_nimmt_bei_gleichen_namen_immer_das_aelteste(tenant: SessionTenant) -> None:
    """``Meta.ordering`` nach Anlage: Die Einrichtung findet bei gleichem Namen wie bisher das älteste Gremium."""
    aeltestes = SessionOrganization.objects.create(tenant=tenant, name="Rat")
    SessionOrganization.objects.create(tenant=tenant, name="Rat")

    assert erster_mit(SessionOrganization.objects.filter(tenant=tenant), "name", "Rat") == aeltestes
    assert erster_mit(SessionOrganization.objects.filter(tenant=tenant), "name", "Kreistag") is None


def test_geltungsbereiche_der_zuweisungen_nach_dem_entschluesselten_namen(tenant: SessionTenant) -> None:
    """Auswahl der Geltungsbereiche (#775) je Art nach dem Namen, nicht nach dem Geheimtext."""
    from apps.session.models import SessionBody
    from apps.session.rechte import zuweisungen
    from apps.session.rechte.bereiche import AMT, GREMIUM, KOERPERSCHAFT

    for name in ("Rat", "ausschuss", "Bauausschuss"):
        SessionOrganization.objects.create(tenant=tenant, name=name)
    for name in ("Stadtkasse", "bauamt"):
        SessionOrganization.objects.create(tenant=tenant, name=name, organization_type="department")
    for name, slug in (("Stadt", "stadt"), ("Bezirk Nord", "nord")):
        SessionBody.objects.create(tenant=tenant, name=name, slug=slug)

    auswahl = zuweisungen.bereichsauswahl(tenant)

    assert [name for _kennung, name in auswahl[GREMIUM]] == ["ausschuss", "Bauausschuss", "Rat"]
    assert [name for _kennung, name in auswahl[AMT]] == ["bauamt", "Stadtkasse"]
    # Die Körperschaft des Mandanten selbst („Stadt Sortiert“) legt das Anlegen des Mandanten an
    assert [name for _kennung, name in auswahl[KOERPERSCHAFT]] == ["Bezirk Nord", "Stadt", "Stadt Sortiert"]


def test_zielgremien_der_einreichung_nach_dem_entschluesselten_namen(tenant: SessionTenant) -> None:
    """Auswahl „Zielgremium“ beim Einreichen aus Work: alphabetisch, nicht nach Anlage oder Geheimtext."""
    from apps.session.services.application_service import ApplicationService

    for name, art in (
        ("Zentrale", "committee"),
        ("Rat", "council"),
        ("ausschuss", "committee"),
        ("Beirat", "advisory"),
    ):
        SessionOrganization.objects.create(tenant=tenant, name=name, organization_type=art)
    SessionOrganization.objects.create(tenant=tenant, name="Amt", organization_type="department")
    SessionOrganization.objects.create(tenant=tenant, name="Alt", organization_type="committee", is_active=False)

    gremien = ApplicationService.get_target_organizations(tenant)

    assert [gremium.name for gremium in gremien] == ["ausschuss", "Beirat", "Rat", "Zentrale"]
