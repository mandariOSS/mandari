# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Seiten für Rollen mit nur einem Einzelrecht (Issue #775).

- Sitzungsgelder: Jedes Einzelrecht öffnet die Seiten, auf denen es gebraucht wird. Kein Knopf und kein Link führt auf
  eine Seite, die diese Person nicht öffnen darf; mit den Sätzen allein sieht niemand Namen und Beträge.
- Gremium und Besetzung, Antwortfristen und Zahlen im Bürgerportal, Mitzeichnung, Beschlüsse ohne „Sitzungen sehen“.
- Rollenereignis nennt die Vollmacht nach der Änderung; eine Vertretung zeichnet nur mit, was die vertretene Person
  selbst mitzeichnen dürfte.
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

import pytest
from django.urls import Resolver404, resolve, reverse
from django.utils import timezone

from apps.session import rahmen
from apps.session.befehle import anlagen, tagesordnung
from apps.session.befehle import rollen as r
from apps.session.models import (
    SessionAgendaItem,
    SessionCosignature,
    SessionDelegation,
    SessionFile,
    SessionMeeting,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPaper,
    SessionPerson,
    SessionTenant,
    SessionUser,
)
from apps.session.permissions import role_permissions
from apps.session.rechte.katalog import SITZUNGSGELD, SITZUNGSGELD_POSTEN
from apps.session.services import cosign_service
from apps.session.tests.test_rechte_rollenmatrix import _befehl, _client, _ereignisse, _konto, _rolle
from apps.session.tests.test_seiten_auswertung import _bestand

SAETZE = "sitzungsgeld.saetze_verwalten"
GRUND = ("uebersicht.sehen",)

#: Seite der Sitzungsgelder → Rechte, von denen eines genügt
SEITEN = {
    "allowances/": SITZUNGSGELD,
    "allowances/monthly/": SITZUNGSGELD,
    "allowances/year/": SITZUNGSGELD_POSTEN,
    "allowances/faction-meetings/": SITZUNGSGELD_POSTEN,
    "allowances/transfers/": SITZUNGSGELD_POSTEN,
}


@pytest.fixture
def tenant(db: Any) -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Einzelrecht", slug="stadt-einzelrecht", hub_events="aktiv")


@pytest.fixture
def gremium(tenant: SessionTenant) -> SessionOrganization:
    return SessionOrganization.objects.create(tenant=tenant, name="Umweltausschuss", organization_type="committee")


@pytest.fixture
def sitzung(tenant: SessionTenant, gremium: SessionOrganization) -> SessionMeeting:
    return SessionMeeting.objects.create(
        tenant=tenant,
        organization=gremium,
        name="Sitzung im Herbst",
        start=timezone.now() + timedelta(days=30),
        is_public=True,
        meeting_state="scheduled",
    )


def _verbotene_ziele(html: str, rechte: set[str]) -> list[str]:
    """Links und Formulare der Seite, deren Ansicht ein Recht verlangt, das diese Person nicht hat."""
    verboten = []
    for ziel in sorted(set(re.findall(r'\s(?:href|action)="(/session/[^"#?]*)', html))):
        try:
            ansicht = getattr(resolve(ziel).func, "view_class", None)
        except Resolver404:
            verboten.append(f"{ziel} (unbekannt)")
            continue
        verlangt = getattr(ansicht, "permission_required", None) or []
        verlangt = [verlangt] if isinstance(verlangt, str) else list(verlangt)
        alle = getattr(ansicht, "permission_require_all", True)
        if verlangt and not (all if alle else any)(recht in rechte for recht in verlangt):
            verboten.append(f"{ziel} ({', '.join(verlangt)})")
    return verboten


# =============================================================================
# Sitzungsgelder
# =============================================================================


@pytest.mark.parametrize("recht", SITZUNGSGELD)
def test_sitzungsgeld_mit_einem_einzelrecht(tenant: SessionTenant, recht: str) -> None:
    _bestand(tenant)
    konto = _konto(tenant, _rolle(tenant, *GRUND, recht))
    client, rechte = _client(konto), role_permissions(konto)
    basis = f"/session/{tenant.slug}"
    assert f'href="{basis}/allowances/"' in client.get(f"{basis}/").content.decode(), "Navigation"
    for pfad, offen_mit in SEITEN.items():
        seite = client.get(f"{basis}/{pfad}")
        assert seite.status_code == (200 if recht in offen_mit else 403), pfad
        if seite.status_code == 200:
            html = seite.content.decode()
            assert _verbotene_ziele(html, rechte) == [], pfad
            # Namen und Empfänger nur mit einem Recht an den Positionen
            if recht == SAETZE:
                assert "Anna Amsel" not in html, pfad
            elif pfad in {"allowances/", "allowances/monthly/", "allowances/year/"}:
                assert "Anna Amsel" in html, pfad


def test_sitzungsgeld_knoepfe_je_recht(tenant: SessionTenant) -> None:
    """Jede Handlung des Abrechnungslaufs steht bei dem Recht, mit dem sie gelingt."""
    _bestand(tenant)
    basis = f"/session/{tenant.slug}/allowances"
    erwartet = {
        "sitzungsgeld.erfassen": {f"{basis}/generate/", f"{basis}/items/add/"},
        "sitzungsgeld.pruefen": set(),
        "sitzungsgeld.anordnen": {f"{basis}/approve/"},
        "sitzungsgeld.exportieren": {f"{basis}/export/sepa/"},
        SAETZE: {f"{basis}/rates/save/", f"{basis}/debtor/save/", f"{basis}/rules/save/"},
    }
    alle = set().union(*erwartet.values())
    for recht, eigene in erwartet.items():
        client = _client(_konto(tenant, _rolle(tenant, *GRUND, recht)))
        html = client.get(f"{basis}/").content.decode()
        assert set(re.findall(r'action="([^"?]+)"', html)) & alle == eigene, recht


def test_einzelrecht_landet_nach_der_aktion_auf_einer_offenen_seite(tenant: SessionTenant) -> None:
    daten = _bestand(tenant)
    client = _client(_konto(tenant, _rolle(tenant, *GRUND, "sitzungsgeld.pruefen")))
    pfad = f"/session/{tenant.slug}/allowances/faction-meetings/{daten['faction_meeting_id']}/recognize/"
    assert client.post(pfad, {}, follow=True).status_code == 200
    client = _client(_konto(tenant, _rolle(tenant, *GRUND, SAETZE)))
    antwort = client.post(f"/session/{tenant.slug}/allowances/debtor/save/", {"debtor_name": "Kasse"}, follow=True)
    assert antwort.status_code == 200


# =============================================================================
# Gremium, Einstellungen, Vorlagen, Beschlüsse
# =============================================================================


@pytest.mark.parametrize("recht", ["gremium.verwalten", "person.bearbeiten"])
def test_gremium_und_besetzung_sind_zwei_rechte(
    tenant: SessionTenant, gremium: SessionOrganization, sitzung: SessionMeeting, recht: str
) -> None:
    person = SessionPerson.objects.create(tenant=tenant, given_name="Anna", family_name="Amsel")
    SessionOrganizationMembership.objects.create(organization=gremium, person=person, role="member")
    konto = _konto(tenant, _rolle(tenant, *GRUND, "gremium.sehen", recht))
    html = _client(konto).get(f"/session/{tenant.slug}/organizations/{gremium.pk}/").content.decode()
    basis = f"/session/{tenant.slug}/organizations/{gremium.pk}"
    assert (f'"{basis}/edit/"' in html) is (recht == "gremium.verwalten")
    assert ('data-testid="mitglied-aufnehmen"' in html) is (recht == "person.bearbeiten")
    assert ("Mitgliedschaft beenden" in html) is (recht == "person.bearbeiten")
    # Sitzungen des Gremiums nur mit „Sitzungen sehen“
    assert sitzung.name not in html


def test_zahlen_im_buergerportal_ohne_die_uebrigen_einstellungen(tenant: SessionTenant) -> None:
    SessionTenant.objects.filter(pk=tenant.pk).update(insight_publish=True)
    pfad = f"/session/{tenant.slug}/settings/antwortfristen/"
    client = _client(_konto(tenant, _rolle(tenant, *GRUND, "einstellung.veroeffentlichung_verwalten")))
    html = client.get(pfad).content.decode()
    assert 'data-testid="antragszahlen-portal"' in html and 'name="publish"' in html
    assert 'data-testid="antwortfristen"' not in html and 'data-testid="rueckmeldung-bearbeitung"' not in html
    assert f'href="{pfad}"' in client.get(f"/session/{tenant.slug}/settings/").content.decode(), "Navigation"
    client.post(pfad, {"publish": "1"})
    client.post(pfad, {"scope": "full"})
    tenant.refresh_from_db()
    assert tenant.processing_statistics_publish is True
    assert tenant.processing_feedback == SessionTenant._meta.get_field("processing_feedback").default

    html = _client(_konto(tenant, _rolle(tenant, *GRUND, "einstellung.verwalten"))).get(pfad).content.decode()
    assert 'data-testid="antwortfristen"' in html and 'name="publish"' not in html


@pytest.mark.parametrize(
    ("rechte", "ziel"),
    [
        (("vorlage.sehen", "vorlage.mitzeichnen"), "session:papers"),
        (("vorlage.freigeben", "vorlage.mitzeichnen"), "session:papers_review"),
        (("vorlage.mitzeichnen",), "session:my_cosignatures"),
        (("antrag.sehen",), None),
    ],
)
def test_vorlagen_fuehrt_auf_die_erste_erlaubte_seite(
    tenant: SessionTenant, rechte: tuple[str, ...], ziel: str | None
) -> None:
    zugriff = role_permissions(_konto(tenant, _rolle(tenant, *rechte)))
    bereiche = {b["key"]: b["url"] for b in rahmen.navigation(tenant, zugriff, "dashboard")["bereiche"]}
    if ziel is None:
        assert "vorlagen" not in bereiche
    else:
        assert bereiche["vorlagen"] == rahmen._url(rahmen.Ziel("", "", ziel), tenant.slug)


def test_beschluss_ohne_sitzungen_sehen(tenant: SessionTenant, sitzung: SessionMeeting) -> None:
    """Treffer und Register führen dann nicht auf die Sitzung, sondern auf den Auszug oder nirgendwohin."""
    gefasst = SessionAgendaItem.objects.create(
        meeting=sitzung, number="1", order=1, name="Radweg Nord", is_public=True, vote_result="approved"
    )
    SessionAgendaItem.objects.create(meeting=sitzung, number="2", order=2, name="Radweg Süd", is_public=True)
    konto = _konto(tenant, _rolle(tenant, *GRUND, "beschluss.sehen"))
    client, rechte = _client(konto), role_permissions(konto)
    suche = client.get(f"/session/{tenant.slug}/search/", {"q": "Radweg"}).content.decode()
    assert "Radweg Nord" in suche and "Radweg Süd" in suche
    auszug = reverse("session:resolution_extract_pdf", kwargs={"tenant_slug": tenant.slug, "item_id": gefasst.pk})
    assert f'href="{auszug}"' in suche
    register = client.get(f"/session/{tenant.slug}/resolutions/").content.decode()
    assert "Radweg Nord" in register
    for html in (suche, register):
        assert _verbotene_ziele(html, rechte) == []
        assert f"/meetings/{sitzung.pk}/" not in html
    client = _client(_konto(tenant, _rolle(tenant, *GRUND, "beschluss.sehen", "sitzung.sehen")))
    suche = client.get(f"/session/{tenant.slug}/search/", {"q": "Radweg"}).content.decode()
    assert f'href="/session/{tenant.slug}/meetings/{sitzung.pk}/"' in suche


# =============================================================================
# Befehle
# =============================================================================


def test_anlage_an_einem_punkt_mit_dem_recht_an_der_tagesordnung(
    tenant: SessionTenant, sitzung: SessionMeeting
) -> None:
    punkt = SessionAgendaItem.objects.create(meeting=sitzung, number="1", order=1, name="Radweg", is_public=True)
    am_punkt = SessionFile.objects.create(tenant=tenant, agenda_item=punkt, name="Plan", is_public=True)
    an_sitzung = SessionFile.objects.create(tenant=tenant, meeting=sitzung, name="Einladung", is_public=True)
    for recht, erlaubt in (("tagesordnung.bearbeiten", am_punkt), ("sitzung.bearbeiten", an_sitzung)):
        konto = _konto(tenant, _rolle(tenant, "sitzung.sehen", recht))
        for datei in (am_punkt, an_sitzung):
            antwort = _befehl(konto, anlagen.AENDERN, {"file": str(datei.pk), "name": f"Neu {recht}"})
            assert antwort.status_code == (201 if datei is erlaubt else 403), (recht, antwort.content)


def test_tagesordnungsvorlage_aendert_das_format_nur_mit_dem_recht_an_der_sitzung(
    tenant: SessionTenant, sitzung: SessionMeeting
) -> None:
    from apps.session.services import agenda_template_service

    vorlage = next(v for v in agenda_template_service.load().values() if v.presence)
    for recht, format_danach in ((), "hybrid"), (("sitzung.bearbeiten",), SessionMeeting.FORMAT_PRESENCE):
        SessionMeeting.objects.filter(pk=sitzung.pk).update(format="hybrid")
        sitzung.refresh_from_db()
        ergebnis = agenda_template_service.apply(sitzung, vorlage, format_aendern=bool(recht))
        sitzung.refresh_from_db()
        assert sitzung.format == format_danach
        assert bool(ergebnis.warning) is not ergebnis.format_changed
    assert tagesordnung.RECHT == "tagesordnung.bearbeiten"


def test_rollenereignis_nennt_die_vollmacht_nach_der_aenderung(tenant: SessionTenant) -> None:
    admin = _konto(tenant, _rolle(tenant, admin=True))
    rolle = _rolle(tenant, "vorlage.sehen", admin=True)
    frueher = _konto(tenant, rolle)
    frueher.roles.clear()
    assert _befehl(admin, r.LOESCHEN, {"role": str(rolle.pk)}).status_code == 201
    zuletzt = _ereignisse(rolle.pk)[-1]
    assert zuletzt["change"] in {"deactivated", "deleted"} and zuletzt["admin"] is False
    # Eine deaktivierte Rolle bekommt Rechte, wirkt aber nicht
    ruhend = _rolle(tenant, "vorlage.sehen", admin=True, is_active=False)
    inhalt = {"role": str(ruhend.pk), "rights": ["vorlage.sehen", "sitzung.sehen"]}
    assert _befehl(admin, r.AENDERN, inhalt).status_code == 201
    assert _ereignisse(ruhend.pk)[-1]["admin"] is False


@pytest.mark.parametrize("darf", [True, False])
def test_vertretung_zeichnet_nur_mit_was_die_vertretene_person_duerfte(tenant: SessionTenant, darf: bool) -> None:
    amt = SessionOrganization.objects.create(tenant=tenant, name="Kämmerei", organization_type="department")
    eigene = ("vorlage.sehen", "vorlage.mitzeichnen") if darf else ("vorlage.sehen",)
    amtsperson = _konto(tenant, _rolle(tenant, *eigene))
    amtsperson.departments.add(amt)
    vertretung = _konto(tenant, _rolle(tenant, "vorlage.sehen", "vorlage.mitzeichnen"))
    heute = timezone.localdate()
    SessionDelegation.objects.create(
        tenant=tenant,
        principal=amtsperson,
        deputy=vertretung,
        start_date=heute,
        end_date=heute + timedelta(days=7),
        scope_worklist=True,
    )
    vorlage = SessionPaper.objects.create(tenant=tenant, name="Radweg", status="review", is_public=True)
    station = SessionCosignature.objects.create(paper=vorlage, department=amt, order=1)
    frisch = SessionUser.objects.get(pk=vertretung.pk)
    assert cosign_service.can_decide(frisch, station) is darf
    assert list(cosign_service.my_pending_cosignatures(frisch)) == ([station] if darf else [])
