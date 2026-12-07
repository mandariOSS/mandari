# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Echtzeit in der Fraktionssitzung und an der Glocke (Issue #1821, Stufe 1).

- Quellen: Teilnahme, TOP, Beschluss, Protokolleintrag und die Sitzung selbst melden ``fraktionssitzung.<sitzung>``
  nach dem Commit, die Sitzung auch die Liste ``fraktionssitzungen.<organisation>``; eine Aktion der Schriftführung
  meldet einmal, mit dem Tab, der sie geschickt hat.
- Abo: nur aktive Mitglieder ohne Gaststatus mit ``faction.view_public``, nicht fremde Organisationen.
- Teilansichten zum Nachladen: Anwesenheit (mit Kopf oob) und Tagesordnung; endet die Sitzung, 204 mit
  ``echtzeit-veraltet``.
- Seiten tragen ihre Themen (``data-echtzeit``); die Glocke meldet ``ich.benachrichtigungen`` der Person.
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from apps.common.echtzeit import hinweise, themen
from apps.common.tests import factories
from apps.tenants.models import Organization
from apps.work.echtzeit import fraktionssitzung, fraktionssitzungen
from apps.work.faction.models import (
    FactionAgendaItem,
    FactionAttendance,
    FactionDecision,
    FactionMeeting,
    FactionProtocolEntry,
)
from apps.work.motions.models import Motion
from apps.work.notifications.services import NotificationHub

VORSITZ = [
    "faction.view_public",
    "faction.view_non_public",
    "faction.manage",
    "faction.start",
    "protocols.create",
    "protocols.edit",
    "voting.participate",
    "meetings.prepare",
]
MITGLIED = ["faction.view_public", "voting.participate"]
TAB = "tab-schrift01"


@pytest.fixture
def gesendet(monkeypatch: pytest.MonkeyPatch) -> list[tuple[set[tuple[str, str]], str]]:
    aufrufe: list[tuple[set[tuple[str, str]], str]] = []
    monkeypatch.setattr(hinweise, "senden", lambda eintraege, tab="": aufrufe.append((set(eintraege), tab)))
    return aufrufe


def _themen(gesendet: list[tuple[set[tuple[str, str]], str]]) -> set[str]:
    return {thema for eintraege, _ in gesendet for _, thema in eintraege}


@pytest.fixture
def vorsitz(org: Organization, make_member: Any) -> Any:
    Organization.objects.filter(pk=org.pk).update(work_new_design=True)
    org.refresh_from_db()
    m = make_member(org, VORSITZ, email="vorsitz@example.org")
    m.is_sworn_in = True
    m.save(update_fields=["is_sworn_in"])
    return m


@pytest.fixture
def mitglied(org: Organization, make_member: Any) -> Any:
    return make_member(org, MITGLIED, email="mitglied@example.org")


@pytest.fixture
def meeting(org: Organization, vorsitz: Any, mitglied: Any) -> FactionMeeting:
    sitzung = FactionMeeting.objects.create(
        organization=org,
        title="Fraktionssitzung Nr. 24",
        start=timezone.now() - timedelta(minutes=10),
        status="ongoing",
        created_by=vorsitz,
    )
    for m in (vorsitz, mitglied):
        FactionAttendance.objects.create(meeting=sitzung, membership=m, status="invited")
    FactionAgendaItem.objects.create(meeting=sitzung, number="1", title="Haushalt", visibility="public", order=1)
    return sitzung


def _protokolleintrag(meeting: FactionMeeting, top: FactionAgendaItem) -> None:
    eintrag: Any = FactionProtocolEntry(meeting=meeting, agenda_item=top, entry_type="note")
    eintrag.set_content_encrypted("Notiz")
    eintrag.save()


def _teil(org: Organization, meeting: FactionMeeting, teil: str) -> str:
    return reverse("work:faction_session_part", kwargs={"org_slug": org.slug, "meeting_id": meeting.pk, "teil": teil})


# ---- Quellen ---------------------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_jede_aenderung_der_sitzung_meldet_ihr_thema(
    django_capture_on_commit_callbacks: Any, gesendet: list[Any], meeting: FactionMeeting, vorsitz: Any
) -> None:
    thema = fraktionssitzung(meeting.pk)
    liste = fraktionssitzungen(meeting.organization_id)
    top = meeting.agenda_items.get()
    antrag = Motion.objects.create(organization=meeting.organization, author=vorsitz, title="Radweg")
    schritte = [
        (lambda: FactionAttendance.objects.filter(meeting=meeting).first().save(), {thema}),  # type: ignore[union-attr]
        (lambda: FactionAgendaItem.objects.create(meeting=meeting, number="2", title="Verkehr", order=2), {thema}),
        (lambda: FactionDecision.objects.create(agenda_item=top, votes_yes=5, result="accepted"), {thema}),
        (lambda: _protokolleintrag(meeting, top), {thema}),
        (lambda: meeting.save(update_fields=["title"]), {thema, liste}),
        (lambda: FactionAgendaItem.objects.filter(number="2").first().delete(), {thema}),  # type: ignore[union-attr]
        # Unterlagen am TOP: ``related_motions`` ohne post_save, von beiden Seiten
        (lambda: top.related_motions.add(antrag), {thema}),
        (lambda: top.related_motions.remove(antrag), {thema}),
        (lambda: antrag.linked_agenda_items.add(top), {thema}),
    ]
    for schritt, erwartet in schritte:
        gesendet.clear()
        with django_capture_on_commit_callbacks(execute=True):
            cast(Any, schritt)()
        assert _themen(gesendet) == erwartet, schritt


@pytest.mark.django_db(transaction=True)
def test_aktion_der_schriftfuehrung_meldet_einmal_mit_ihrem_tab(
    gesendet: list[Any], org: Organization, meeting: FactionMeeting, vorsitz: Any, mitglied: Any, client_for: Any
) -> None:
    teilnahme = FactionAttendance.objects.get(meeting=meeting, membership=mitglied)
    url = reverse("work:faction_session_action", kwargs={"org_slug": org.slug, "meeting_id": meeting.pk})
    gesendet.clear()  # Anlegen der Testdaten (ohne Anfrage: sofort und ohne Tab)

    antwort = client_for(vorsitz.user).post(
        url,
        {"action": "anwesenheit", "attendance_id": teilnahme.pk, "status": "present"},
        HTTP_X_ECHTZEIT_TAB=TAB,
    )

    assert antwort.status_code == 200
    assert len(gesendet) == 1
    eintraege, tab = gesendet[0]
    assert tab == TAB
    assert fraktionssitzung(meeting.pk) in {thema for _, thema in eintraege}


# ---- Abo -------------------------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_abo_nur_fuer_mitglieder_der_fraktion(
    org: Organization, make_member: Any, meeting: FactionMeeting, mitglied: Any
) -> None:
    thema = fraktionssitzung(meeting.pk)
    andere = cast(Any, factories).OrganizationFactory(name="Andere Fraktion", slug="andere")
    fremd = make_member(andere, VORSITZ, email="fremd@example.org")
    gast = cast(Any, factories).MembershipFactory(
        user=cast(Any, factories).UserFactory(email="gast@example.org"), organization=org, is_guest=True
    )
    ohne_recht = make_member(org, ["voting.participate"], email="ohne@example.org")

    assert themen.erlaubte(mitglied.user, [thema]) == {thema}
    for konto in (fremd.user, gast.user, ohne_recht.user):
        assert themen.erlaubte(konto, [thema]) == set()
    mitglied.is_active = False
    mitglied.save(update_fields=["is_active"])
    assert themen.erlaubte(mitglied.user, [thema]) == set()


@pytest.mark.django_db
def test_anwesenheit_nur_im_kreis_der_organisation(
    org: Organization, make_member: Any, meeting: FactionMeeting, mitglied: Any, vorsitz: Any
) -> None:
    """Stufe 4: Mitglieder der Organisation sehen sich; Gäste und andere Organisationen haben keinen Kreis."""
    thema = fraktionssitzung(meeting.pk)
    andere = cast(Any, factories).OrganizationFactory(name="Andere Fraktion", slug="andere")
    fremd = make_member(andere, VORSITZ, email="fremd@example.org")
    gast = cast(Any, factories).MembershipFactory(
        user=cast(Any, factories).UserFactory(email="gast@example.org"), organization=org, is_guest=True
    )

    gruppe = themen.anwesenheitsgruppe(mitglied.user, thema)
    assert gruppe is not None
    assert themen.anwesenheitsgruppe(vorsitz.user, thema) == gruppe
    assert themen.anwesenheitsgruppe(gast.user, thema) is None, "Gast: weder sichtbar noch sieht er andere"
    assert themen.anwesenheitsgruppe(fremd.user, thema) is None, "andere Organisation"
    mitglied.is_active = False
    mitglied.save(update_fields=["is_active"])
    assert themen.anwesenheitsgruppe(mitglied.user, thema) is None


# ---- Teilansichten ---------------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_teilansichten_anwesenheit_und_tagesordnung(
    org: Organization, meeting: FactionMeeting, mitglied: Any, client_for: Any
) -> None:
    client = client_for(mitglied.user)

    anwesenheit = client.get(_teil(org, meeting, "anwesenheit"), HTTP_X_ECHTZEIT="1").content.decode()
    tagesordnung = client.get(_teil(org, meeting, "tagesordnung"), HTTP_X_ECHTZEIT="1").content.decode()

    assert 'id="fs-anwesenheit"' in anwesenheit
    assert 'hx-swap-oob="true"' in anwesenheit  # Kopf mit Beschlussfähigkeit
    assert "Haushalt" in tagesordnung
    assert client.get(_teil(org, meeting, "unbekannt")).status_code == 404


@pytest.mark.django_db
def test_teilansicht_beendeter_sitzung_meldet_veraltet(
    org: Organization, meeting: FactionMeeting, mitglied: Any, client_for: Any
) -> None:
    FactionMeeting.objects.filter(pk=meeting.pk).update(status="completed")

    antwort = client_for(mitglied.user).get(_teil(org, meeting, "anwesenheit"))

    assert antwort.status_code == 204
    assert antwort["HX-Trigger"] == "echtzeit-veraltet"


@pytest.mark.django_db
def test_teilansicht_nicht_fuer_fremde(
    org: Organization, make_member: Any, meeting: FactionMeeting, client_for: Any
) -> None:
    andere = cast(Any, factories).OrganizationFactory(name="Andere Fraktion", slug="andere")
    fremd = make_member(andere, VORSITZ, email="fremd@example.org")

    antwort = client_for(fremd.user).get(_teil(org, meeting, "anwesenheit"))

    assert antwort.status_code in (403, 404)


# ---- Seiten und Glocke -----------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_laufende_sitzung_traegt_ihre_themen(
    org: Organization, meeting: FactionMeeting, mitglied: Any, client_for: Any
) -> None:
    seite = reverse("work:faction_detail", kwargs={"org_slug": org.slug, "meeting_id": meeting.pk})

    html = client_for(mitglied.user).get(seite).content.decode()

    thema = f'data-echtzeit="{fraktionssitzung(meeting.pk)}"'
    assert html.count(thema) >= 2  # Anwesenheit und Tagesordnung
    assert html.count(f'data-echtzeit-da="{fraktionssitzung(meeting.pk)}"') == 1, "Gerade hier (Stufe 4)"
    assert _teil(org, meeting, "anwesenheit") in html
    assert _teil(org, meeting, "tagesordnung") in html
    assert 'data-echtzeit="ich.benachrichtigungen"' in html


@pytest.mark.django_db
def test_protokoll_und_liste_laden_nach(
    org: Organization, meeting: FactionMeeting, mitglied: Any, client_for: Any
) -> None:
    FactionMeeting.objects.filter(pk=meeting.pk).update(status="completed")
    sitzung = reverse("work:faction_detail", kwargs={"org_slug": org.slug, "meeting_id": meeting.pk})
    liste = reverse("work:faction", kwargs={"org_slug": org.slug})
    client = client_for(mitglied.user)

    protokoll = client.get(sitzung).content.decode()
    sitzungen = client.get(liste).content.decode()

    assert 'data-testid="fs-protokoll"' in protokoll
    for kennung in ("fs-kopf", "fs-pr-neben", "agenda-container"):
        assert f'id="{kennung}"' in protokoll
    assert protokoll.count(f'data-echtzeit="{fraktionssitzung(meeting.pk)}"') == 4  # drei Bereiche, „Gerade hier“
    assert protokoll.count(f'data-echtzeit-da="{fraktionssitzung(meeting.pk)}"') == 1
    assert sitzungen.count(f'data-echtzeit="{fraktionssitzungen(org.pk)}"') == 2  # Kopf und Liste
    assert 'id="fs-liste"' in sitzungen


@pytest.mark.django_db
def test_liste_nur_fuer_mitglieder_der_fraktion(org: Organization, make_member: Any, mitglied: Any) -> None:
    thema = fraktionssitzungen(org.pk)
    ohne_recht = make_member(org, ["voting.participate"], email="ohne-liste@example.org")

    assert themen.erlaubte(mitglied.user, [thema]) == {thema}
    assert themen.erlaubte(ohne_recht.user, [thema]) == set()


@pytest.mark.django_db
def test_vorbereitung_laedt_die_seite_nach(
    org: Organization, meeting: FactionMeeting, mitglied: Any, client_for: Any
) -> None:
    FactionMeeting.objects.filter(pk=meeting.pk).update(status="planned", start=timezone.now() + timedelta(days=3))
    seite = reverse("work:faction_detail", kwargs={"org_slug": org.slug, "meeting_id": meeting.pk})

    html = client_for(mitglied.user).get(seite).content.decode()

    for kennung in ("fs-kopf", "fs-vb-haupt", "fs-vb-neben"):
        assert f'id="{kennung}"' in html
    assert html.count('data-echtzeit-seite="1"') == 3
    assert html.count(f'data-echtzeit-da="{fraktionssitzung(meeting.pk)}"') == 1


@pytest.mark.django_db
def test_altes_design_zeigt_gerade_hier(
    org: Organization, meeting: FactionMeeting, mitglied: Any, client_for: Any
) -> None:
    Organization.objects.filter(pk=org.pk).update(work_new_design=False)
    FactionMeeting.objects.filter(pk=meeting.pk).update(status="planned", start=timezone.now() + timedelta(days=3))
    seite = reverse("work:faction_detail", kwargs={"org_slug": org.slug, "meeting_id": meeting.pk})

    html = client_for(mitglied.user).get(seite).content.decode()

    assert 'data-testid="sitzung-kopf"' in html, "altes Design"
    assert html.count(f'data-echtzeit-da="{fraktionssitzung(meeting.pk)}"') == 1


@pytest.mark.django_db
def test_neuer_top_hat_in_beiden_erscheinungsbildern_denselben_schluessel(
    org: Organization, meeting: FactionMeeting, vorsitz: Any, client_for: Any
) -> None:
    """„bearbeitet das gerade auch“ über die Erscheinungsbilder hinweg: TOP hinzufügen je Teil mit demselben Schlüssel."""
    FactionMeeting.objects.filter(pk=meeting.pk).update(status="planned", start=timezone.now() + timedelta(days=3))
    seite = reverse("work:faction_detail", kwargs={"org_slug": org.slug, "meeting_id": meeting.pk})
    schluessel = ("top-neu-oeffentlich", "top-neu-nichtoeffentlich")

    neu = client_for(vorsitz.user).get(seite).content.decode()
    Organization.objects.filter(pk=org.pk).update(work_new_design=False)
    bisher = client_for(vorsitz.user).get(seite).content.decode()

    for wert in schluessel:
        assert neu.count(f'data-echtzeit-formular="{wert}"') == 1, wert
    gebunden = re.findall(r'x-bind:data-echtzeit-formular="([^"]*)"', bisher)
    assert len(gebunden) == 1, "Dialog „TOP hinzufügen“ im bisherigen Erscheinungsbild"
    assert re.findall(r"'(top-neu-[a-z]+)'", gebunden[0]) == ["top-neu-nichtoeffentlich", "top-neu-oeffentlich"]
    assert "itemMode === 'add' && !parentId" in gebunden[0], "nur neue TOPs, keine Unterpunkte und Änderungen"


@pytest.mark.django_db
def test_glocke_meldet_die_person(django_capture_on_commit_callbacks: Any, gesendet: list[Any], mitglied: Any) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        cast(Any, NotificationHub).invalidate_count_cache(mitglied)
        NotificationHub.invalidate_count_caches([mitglied.pk])

    gruppen = {gruppe for eintraege, _ in gesendet for gruppe, _ in eintraege}
    assert gruppen == {f"echtzeit.ich.benachrichtigungen.{mitglied.user_id}"}


class _Veraltet:
    """Zählung eines Abrufs, der den alten Stand der Datenbank sieht; ``dazwischen`` läuft während des Zählens."""

    def __init__(self, dazwischen: Any = None) -> None:
        self.dazwischen = dazwischen

    def filter(self, **_: Any) -> _Veraltet:
        return self

    def count(self) -> int:
        if self.dazwischen is not None:
            self.dazwischen()
        return 7


def _verwerfen(mitglied: Any, mehrere: bool) -> None:
    if mehrere:
        NotificationHub.invalidate_count_caches([mitglied.pk])
    else:
        cast(Any, NotificationHub).invalidate_count_cache(mitglied)


@pytest.mark.django_db
@pytest.mark.parametrize("mehrere", [False, True])
def test_glocke_zaehlt_nach_dem_commit_neu(
    django_capture_on_commit_callbacks: Any,
    gesendet: list[Any],
    mitglied: Any,
    mehrere: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ein Abruf vor dem Commit zählt den alten Stand; nach dem Commit gilt seine Zahl nicht mehr."""
    cache.clear()
    with django_capture_on_commit_callbacks(execute=True):
        _verwerfen(mitglied, mehrere)
        with monkeypatch.context() as alt:
            alt.setattr(NotificationHub, "for_recipient", classmethod(lambda cls, membership: _Veraltet()))
            assert NotificationHub.get_unread_count(mitglied) == 7

    assert NotificationHub.get_unread_count(mitglied) == 0
    assert gesendet, "Hinweis nach dem Verwerfen"


@pytest.mark.django_db
@pytest.mark.parametrize("mehrere", [False, True])
def test_glocke_abruf_zwischen_zaehlen_und_speichern(
    django_capture_on_commit_callbacks: Any,
    gesendet: list[Any],
    mitglied: Any,
    mehrere: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Zählt ein Abruf, während eine andere Anfrage verwirft und committet, speichert er danach den alten Stand."""
    cache.clear()

    def andere_anfrage() -> None:
        with django_capture_on_commit_callbacks(execute=True):
            _verwerfen(mitglied, mehrere)

    with monkeypatch.context() as alt:
        alt.setattr(NotificationHub, "for_recipient", classmethod(lambda cls, membership: _Veraltet(andere_anfrage)))
        assert NotificationHub.get_unread_count(mitglied) == 7

    assert NotificationHub.get_unread_count(mitglied) == 0, "die Glocke bekommt nach dem Hinweis den neuen Stand"
