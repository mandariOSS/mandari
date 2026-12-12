# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Echtzeit in der Mitgliederverwaltung und auf der Startseite (Issue #1821, Stufe 3).

- ``mitglieder.<organisation>``: Liste, Seite eines Mitglieds und Rollen, für Mitglieder mit ``members.view`` oder
  ``organization.manage_roles`` (keine Gäste, keine fremde Organisation). Mitgliedschaft, Rollen eines Mitglieds,
  Einladung, Rolle und ihre Rechte, Name eines Kontos und Freigaben an Gäste melden; Anmeldung und Einstellungen nicht.
- ``ich.start`` („Für Sie“): Freigabeanfragen, Einladungen zu Terminen (auch die Antwort per ``QuerySet.update``) und
  Terminumfragen melden die gefragte Person.
- Die Seiten tragen ihre Themen; aufgeklappte Berechtigungen halten den Austausch an.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any, cast

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.common.echtzeit import hinweise, themen
from apps.common.tests import factories
from apps.tenants.models import Organization, UserInvitation
from apps.work import echtzeit
from apps.work.motions.models import DocumentFolder, FolderGuestShare, Motion, MotionApproval
from apps.work.termine import termine
from apps.work.termine.models import Termin, TerminTeilnahme, Terminumfrage, UmfrageTeilnahme

pytestmark = pytest.mark.django_db

Gemeldet = Callable[[Callable[[], Any]], set[str]]
fabrik = cast(Any, factories)


@pytest.fixture
def gemeldet(monkeypatch: pytest.MonkeyPatch, django_capture_on_commit_callbacks: Any) -> Gemeldet:
    """Gruppen, an die ``aktion`` nach dem Commit Hinweise schickt."""

    def erfassen(aktion: Callable[[], Any]) -> set[str]:
        gruppen: list[str] = []
        monkeypatch.setattr(hinweise, "senden", lambda eintraege, tab="": gruppen.extend(g for g, _ in eintraege))
        with django_capture_on_commit_callbacks(execute=True):
            aktion()
        return set(gruppen)

    return erfassen


def _gruppe(thema: str) -> str:
    return f"echtzeit.{thema}"


def _ich(bereich: str, konto: Any) -> str:
    return f"echtzeit.ich.{bereich}.{konto.pk}"


@pytest.fixture
def neu(org: Organization) -> Organization:
    Organization.objects.filter(pk=org.pk).update(work_new_design=True)
    org.refresh_from_db()
    return org


# ---- Mitgliederverwaltung -----------------------------------------------------------------------------------------


def test_mitgliederverwaltung_nur_mit_verwaltungsrecht(org: Organization, make_member: Any) -> None:
    thema = echtzeit.mitglieder(org.pk)
    verwaltung = make_member(org, ["members.view"], email="verwaltung@example.org")
    rollen = make_member(org, ["organization.manage_roles"], email="rollen@example.org")
    mitglied = make_member(org, ["motions.view"], email="mitglied@example.org")
    gast = make_member(org, ["members.view"], email="gast@example.org")
    gast.is_guest = True
    gast.save(update_fields=["is_guest"])
    fremd = make_member(
        fabrik.OrganizationFactory(name="Andere", slug="andere"), ["members.view"], email="f@example.org"
    )

    assert themen.erlaubte(verwaltung.user, [thema]) == {thema}
    assert themen.erlaubte(rollen.user, [thema]) == {thema}
    assert themen.erlaubte(mitglied.user, [thema]) == set()
    assert themen.erlaubte(gast.user, [thema]) == set()
    assert themen.erlaubte(fremd.user, [thema]) == set()


def test_mitglieder_einladungen_rollen_und_konten_melden(
    org: Organization, make_member: Any, gemeldet: Gemeldet
) -> None:
    gruppe = _gruppe(echtzeit.mitglieder(org.pk))
    mitglied = make_member(org, ["motions.view"], email="mitglied@example.org")

    def deaktivieren() -> None:
        mitglied.is_active = False
        mitglied.save(update_fields=["is_active"])

    assert gemeldet(deaktivieren) == {gruppe}
    rolle: list[Any] = []
    assert gruppe in gemeldet(lambda: rolle.append(fabrik.RoleFactory(organization=org, permissions=[])))
    assert gemeldet(lambda: mitglied.roles.add(rolle[0])) == {gruppe}, "Rolle zugewiesen (ohne post_save)"
    recht = fabrik.PermissionFactory(codename="tasks.view")
    assert gemeldet(lambda: rolle[0].permissions.add(recht)) == {gruppe}, "Rechte einer Rolle"
    assert gemeldet(
        lambda: UserInvitation.objects.create(
            organization=org,
            email="neu@example.org",
            expires_at=timezone.now() + timedelta(days=7),
            invited_by=mitglied.user,
        )
    ) == {gruppe}

    def umbenennen() -> None:
        mitglied.user.last_name = "Neuname"
        mitglied.user.save()

    assert gruppe in gemeldet(umbenennen)

    def anmelden() -> None:
        mitglied.user.last_login = timezone.now()
        mitglied.user.save(update_fields=["last_login"])

    assert gemeldet(anmelden) == set(), "Anmeldung ändert keine Liste"


def test_ordnerfreigabe_an_gaeste_meldet_die_gaesteliste(
    org: Organization, make_member: Any, gemeldet: Gemeldet
) -> None:
    gast = make_member(org, [], email="gast@example.org")
    ordner = DocumentFolder.objects.create(organization=org, name="Haushalt")

    gruppen = gemeldet(
        lambda: FolderGuestShare.objects.create(folder=ordner, user=gast.user, level="view", created_by=gast.user)
    )

    assert _gruppe(echtzeit.mitglieder(org.pk)) in gruppen


def test_mitgliederseiten_tragen_das_thema(neu: Organization, make_member: Any, client_for: Any) -> None:
    verwaltung = make_member(neu, [], email="admin@example.org", is_admin=True)
    mitglied = make_member(neu, ["motions.view"], email="mitglied@example.org")
    themen_der_seite = f'data-echtzeit="mitglieder.{neu.pk}" data-echtzeit-seite="1"'
    client = client_for(verwaltung.user)

    liste = client.get(reverse("work:members", kwargs={"org_slug": neu.slug})).content.decode()
    seite = client.get(
        reverse("work:member_detail", kwargs={"org_slug": neu.slug, "member_id": mitglied.pk})
    ).content.decode()
    rollen = client.get(reverse("work:roles", kwargs={"org_slug": neu.slug})).content.decode()

    assert liste.count(themen_der_seite) == 2 and 'id="mitglieder-inhalt"' in liste
    assert seite.count(themen_der_seite) == 2 and 'id="mitglied-inhalt"' in seite
    assert ':data-echtzeit-halt="open"' in seite, "aufgeklappte Berechtigungen halten an"
    assert rollen.count(themen_der_seite) == 2 and 'id="rollen-inhalt"' in rollen


# ---- Startseite: „Für Sie“ ----------------------------------------------------------------------------------------


def test_fuer_sie_meldet_die_gefragte_person(org: Organization, make_member: Any, gemeldet: Gemeldet) -> None:
    autorin = make_member(org, ["motions.view"], email="autorin@example.org")
    vorstand = make_member(org, ["motions.view", "meetings.view"], email="vorstand@example.org")
    dokument = Motion.objects.create(organization=org, author=autorin, title="Antrag", visibility="organization")
    start = _ich("start", vorstand.user)

    assert start in gemeldet(
        lambda: MotionApproval.objects.create(motion=dokument, approver=vorstand, approval_type="chair")
    )
    termin = Termin.objects.create(
        organization=org, title="Ortstermin", start=timezone.now() + timedelta(days=2), created_by=autorin
    )
    assert start in gemeldet(lambda: TerminTeilnahme.objects.create(termin=termin, membership=vorstand))
    assert start in gemeldet(lambda: termine.antworten(termin, vorstand, TerminTeilnahme.ZUGESAGT)), "per update"
    umfrage = Terminumfrage.objects.create(organization=org, title="Klausur", created_by=autorin)
    assert start in gemeldet(lambda: UmfrageTeilnahme.objects.create(umfrage=umfrage, membership=vorstand))

    def abschliessen() -> None:
        umfrage.abgeschlossen_am = timezone.now()
        umfrage.save()

    assert start in gemeldet(abschliessen), "abgeschlossene Umfrage fällt aus „Für Sie“"


def test_startseite_traegt_ihre_themen(neu: Organization, make_member: Any, client_for: Any) -> None:
    mitglied = make_member(neu, ["dashboard.view", "faction.view_public"], email="m@example.org")

    html = client_for(mitglied.user).get(reverse("work:dashboard", kwargs={"org_slug": neu.slug})).content.decode()

    sitzungen = f'data-echtzeit="fraktionssitzungen.{neu.pk} vorbereitung.{neu.pk}" data-echtzeit-seite="1"'
    assert html.count(sitzungen) == 2, "Kopf und nächste Sitzungen"
    assert 'id="start-fuer-sie-liste" data-echtzeit="ich.start ich.aufgaben ich.dokumente"' in html
