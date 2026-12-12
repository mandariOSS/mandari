# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Echtzeit im Alltag (Issue #1821, Stufe 2): Support-Tickets, Datenexporte und Aufgaben.

- Support: Nachrichten und Status melden ``support.<ticket>``; abonnieren darf, wer das Ticket sieht (Ersteller:in
  oder ``support.manage``), nicht andere Mitglieder und keine fremde Organisation. Die Seite lädt per Hinweis statt
  alle fünf Sekunden.
- Datenexport: Anlegen und Statuswechsel melden ``ich.datenexport`` der Person, auch die per ``QuerySet.update``.
- Aufgaben: Panel ``aufgabe.<aufgabe>`` für alle, die sie sehen; das Board der Organisation nur bei organisationsweiten
  Aufgaben; Beteiligte (erstellt, zuständig, geteilt) persönlich, auch bei privaten. Kommentare und Freigaben melden
  ihre Aufgabe; wem eine Freigabe entzogen wird, erfährt es.
- Termine und Terminumfragen: Seite ``termin.<termin>`` bzw. ``terminumfrage.<umfrage>`` für alle, die sie sehen;
  Antworten (auch die per ``QuerySet.update`` und die von Gästen) melden ihre Seite.
- Dokumente: ``dokument.<dokument>`` für alle mit Zugriff; Kommentare und Statuswechsel melden, Speichern beim Tippen
  nicht.
- Dokumentenliste (Stufe 3): ``dokumente.<organisation>`` für Mitglieder mit ``motions.view`` bei Dokumenten, die alle
  sehen können, bei Ordnern und beim Wechsel der Sichtbarkeit; Beteiligte persönlich (``ich.dokumente``), auch bei
  privaten Dokumenten und wenn sie aus Mitarbeit oder Freigabe gelöst werden. Tippen meldet nichts.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, cast

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.common.echtzeit import hinweise, themen
from apps.common.tests import factories
from apps.tenants.models import Organization
from apps.work import echtzeit
from apps.work.motions.models import DocumentFolder, FolderGuestShare, Motion, MotionComment, MotionShare
from apps.work.organization.models import DataExport
from apps.work.support.models import SupportTicket, SupportTicketMessage
from apps.work.tasks.models import Task, TaskComment, TaskShare
from apps.work.termine import termine
from apps.work.termine.models import (
    Termin,
    TerminTeilnahme,
    Terminumfrage,
    Terminvorschlag,
    UmfrageGast,
    UmfrageGastAntwort,
    UmfrageTeilnahme,
    VorschlagAntwort,
)

pytestmark = pytest.mark.django_db

Gesendet = list[tuple[set[tuple[str, str]], str]]


@pytest.fixture
def gesendet(monkeypatch: pytest.MonkeyPatch) -> Gesendet:
    aufrufe: Gesendet = []
    monkeypatch.setattr(hinweise, "senden", lambda eintraege, tab="": aufrufe.append((set(eintraege), tab)))
    return aufrufe


def _gruppen(gesendet: Gesendet) -> set[str]:
    return {gruppe for eintraege, _ in gesendet for gruppe, _ in eintraege}


def _ich(bereich: str, konto: Any) -> str:
    return f"echtzeit.ich.{bereich}.{konto.pk}"


def _gruppe(thema: str) -> str:
    return f"echtzeit.{thema}"


@pytest.fixture
def neu(org: Organization) -> Organization:
    Organization.objects.filter(pk=org.pk).update(work_new_design=True)
    org.refresh_from_db()
    return org


# ---- Support ---------------------------------------------------------------------------------------------------


@pytest.fixture
def ticket(org: Organization, make_member: Any) -> SupportTicket:
    erstellerin = make_member(org, ["support.view", "support.create"], email="anna@example.org")
    neues = SupportTicket(organization=org, subject="Export bricht ab", created_by=erstellerin, status="open")
    cast(Any, neues).set_description_encrypted("Beim Export erscheint ein Fehler.")
    neues.save()
    return neues


def test_support_nur_wer_das_ticket_sieht(org: Organization, make_member: Any, ticket: SupportTicket) -> None:
    thema = echtzeit.support(ticket.pk)
    anderes_mitglied = make_member(org, ["support.view"], email="bert@example.org")
    support_team = make_member(org, ["support.view", "support.manage"], email="team@example.org")
    andere = cast(Any, factories).OrganizationFactory(name="Andere", slug="andere")
    fremd = make_member(andere, ["support.view", "support.manage"], email="fremd@example.org")

    assert themen.erlaubte(cast(Any, ticket.created_by).user, [thema]) == {thema}
    assert themen.erlaubte(support_team.user, [thema]) == {thema}
    assert themen.erlaubte(anderes_mitglied.user, [thema]) == set()
    assert themen.erlaubte(fremd.user, [thema]) == set()


def test_support_nachricht_meldet_das_ticket(
    django_capture_on_commit_callbacks: Any, gesendet: Gesendet, ticket: SupportTicket
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        nachricht: Any = SupportTicketMessage(ticket=ticket, author_membership=ticket.created_by)
        nachricht.set_content_encrypted("Tritt nur bei langen Dokumenten auf.")
        nachricht.save()

    assert _gruppen(gesendet) == {_gruppe(echtzeit.support(ticket.pk))}


def test_ticketseite_laedt_per_hinweis(neu: Organization, ticket: SupportTicket, client_for: Any) -> None:
    seite = reverse("work:support_detail", kwargs={"org_slug": neu.slug, "ticket_id": ticket.pk})

    html = client_for(cast(Any, ticket.created_by).user).get(seite).content.decode()

    assert f'data-echtzeit="support.{ticket.pk}"' in html
    assert 'hx-trigger="echtzeit"' in html
    assert "every 5s" not in html


# ---- Datenexport -----------------------------------------------------------------------------------------------


def test_datenexport_meldet_die_person(
    django_capture_on_commit_callbacks: Any, gesendet: Gesendet, org: Organization, make_member: Any
) -> None:
    mitglied = make_member(org, [], email="export@example.org")
    with django_capture_on_commit_callbacks(execute=True):
        export = DataExport.objects.create(organization=org, membership=mitglied)
    assert _gruppen(gesendet) == {_ich("datenexport", mitglied.user)}

    gesendet.clear()
    with django_capture_on_commit_callbacks(execute=True):
        DataExport.objects.filter(pk=export.pk).update(status="completed")
        echtzeit.datenexport_melden(export.membership_id)
    assert _gruppen(gesendet) == {_ich("datenexport", mitglied.user)}


# ---- Aufgaben --------------------------------------------------------------------------------------------------


@pytest.fixture
def leute(org: Organization, make_member: Any) -> dict[str, Any]:
    rechte = ["tasks.view", "tasks.create"]
    return {
        "anna": make_member(org, rechte, email="anna@example.org"),
        "bert": make_member(org, rechte, email="bert@example.org"),
        "carla": make_member(org, rechte, email="carla@example.org"),
        "ohne": make_member(org, [], email="ohne@example.org"),
    }


def test_aufgaben_abo_nach_sichtbarkeit(org: Organization, leute: dict[str, Any]) -> None:
    privat = Task.objects.create(organization=org, title="Privat", created_by=leute["anna"], visibility="private")
    offen = Task.objects.create(organization=org, title="Für alle", created_by=leute["anna"], visibility="organization")
    board = echtzeit.aufgaben(org.pk)

    assert themen.erlaubte(leute["bert"].user, [board]) == {board}
    assert themen.erlaubte(leute["ohne"].user, [board]) == set()
    panels = [echtzeit.aufgabe(privat.pk), echtzeit.aufgabe(offen.pk)]
    assert themen.erlaubte(leute["anna"].user, panels) == set(panels)
    assert themen.erlaubte(leute["bert"].user, panels) == {echtzeit.aufgabe(offen.pk)}


def test_organisationsweite_aufgabe_meldet_board_panel_und_beteiligte(
    django_capture_on_commit_callbacks: Any, gesendet: Gesendet, org: Organization, leute: dict[str, Any]
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        aufgabe = Task.objects.create(
            organization=org,
            title="Haushaltsrede",
            created_by=leute["anna"],
            assigned_to=leute["bert"],
            visibility="organization",
        )

    assert _gruppen(gesendet) == {
        _gruppe(echtzeit.aufgabe(aufgabe.pk)),
        _gruppe(echtzeit.aufgaben(org.pk)),
        _ich("aufgaben", leute["anna"].user),
        _ich("aufgaben", leute["bert"].user),
    }


def test_private_aufgabe_nur_an_beteiligte(
    django_capture_on_commit_callbacks: Any, gesendet: Gesendet, org: Organization, leute: dict[str, Any]
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        aufgabe = Task.objects.create(organization=org, title="Notiz", created_by=leute["anna"], visibility="private")
    assert _gruppen(gesendet) == {_gruppe(echtzeit.aufgabe(aufgabe.pk)), _ich("aufgaben", leute["anna"].user)}

    gesendet.clear()
    with django_capture_on_commit_callbacks(execute=True):
        TaskComment.objects.create(task=aufgabe, author=leute["anna"], content="Erledigt bis Freitag")
    assert _gruppe(echtzeit.aufgaben(org.pk)) not in _gruppen(gesendet)
    assert _gruppe(echtzeit.aufgabe(aufgabe.pk)) in _gruppen(gesendet)


def test_freigabe_meldet_auch_beim_entzug(
    django_capture_on_commit_callbacks: Any, gesendet: Gesendet, org: Organization, leute: dict[str, Any]
) -> None:
    aufgabe = Task.objects.create(organization=org, title="Geteilt", created_by=leute["anna"], visibility="shared")
    with django_capture_on_commit_callbacks(execute=True):
        freigabe = TaskShare.objects.create(task=aufgabe, membership=leute["carla"], shared_by=leute["anna"])
    assert _ich("aufgaben", leute["carla"].user) in _gruppen(gesendet)

    gesendet.clear()
    with django_capture_on_commit_callbacks(execute=True):
        freigabe.delete()
    assert _ich("aufgaben", leute["carla"].user) in _gruppen(gesendet)


def test_weitere_zustaendige_erfahren_zuweisen_und_loesen(
    django_capture_on_commit_callbacks: Any, gesendet: Gesendet, org: Organization, leute: dict[str, Any]
) -> None:
    aufgabe = Task.objects.create(organization=org, title="Antrag schreiben", created_by=leute["anna"])
    panel, carla = _gruppe(echtzeit.aufgabe(aufgabe.pk)), _ich("aufgaben", leute["carla"].user)

    with django_capture_on_commit_callbacks(execute=True):
        aufgabe.weitere_zustaendige.add(leute["carla"])
    assert {panel, carla} <= _gruppen(gesendet)

    gesendet.clear()
    with django_capture_on_commit_callbacks(execute=True):
        aufgabe.weitere_zustaendige.remove(leute["carla"])
    assert {panel, carla} <= _gruppen(gesendet), "Gelöste erfahren es, obwohl sie nicht mehr beteiligt sind"

    gesendet.clear()
    with django_capture_on_commit_callbacks(execute=True):
        leute["bert"].mitzustaendige_aufgaben.add(aufgabe)
    assert {panel, _ich("aufgaben", leute["bert"].user)} <= _gruppen(gesendet)


def test_board_und_panel_tragen_ihre_themen(neu: Organization, leute: dict[str, Any], client_for: Any) -> None:
    aufgabe = Task.objects.create(organization=neu, title="Rede", created_by=leute["anna"], visibility="organization")
    client = client_for(leute["anna"].user)

    board = client.get(reverse("work:tasks", kwargs={"org_slug": neu.slug})).content.decode()
    panel = client.get(
        reverse("work:task_panel", kwargs={"org_slug": neu.slug, "task_id": aufgabe.pk}), HTTP_HX_REQUEST="true"
    ).content.decode()

    thema = f'data-echtzeit="aufgaben.{neu.pk} ich.aufgaben"'
    assert board.count(thema) == 2  # Kopfband und Board
    assert 'id="aufgaben-board"' in board and 'id="aufgaben-kopf"' in board
    assert f'data-echtzeit="aufgabe.{aufgabe.pk}"' in panel


# ---- Termine und Terminumfragen --------------------------------------------------------------------------------

LESEN = ["dashboard.view", "meetings.view"]


@pytest.fixture
def kalender(org: Organization, make_member: Any) -> dict[str, Any]:
    return {
        "vera": make_member(org, [*LESEN, "calendar.create"], email="vera@example.org"),
        "karim": make_member(org, LESEN, email="karim@example.org"),
        "lea": make_member(org, LESEN, email="lea@example.org"),
        "ohne": make_member(org, ["dashboard.view"], email="ohne-kalender@example.org"),
    }


def _termin(org: Organization, wer: Any, **felder: Any) -> Termin:
    return Termin.objects.create(
        organization=org, title="Ortstermin", start=timezone.now() + timedelta(days=2), created_by=wer, **felder
    )


def _umfrage(org: Organization, wer: Any, gefragt: list[Any]) -> tuple[Terminumfrage, Terminvorschlag]:
    neue = Terminumfrage.objects.create(organization=org, title="Klausur", created_by=wer)
    vorschlag = Terminvorschlag.objects.create(umfrage=neue, start=timezone.now() + timedelta(days=9))
    for mitglied in gefragt:
        UmfrageTeilnahme.objects.create(umfrage=neue, membership=mitglied)
    return neue, vorschlag


def test_termin_abo_nach_sichtbarkeit(org: Organization, kalender: dict[str, Any]) -> None:
    offen = echtzeit.termin(_termin(org, kalender["vera"]).pk)
    privat_termin = _termin(org, kalender["vera"], visibility=Termin.PRIVAT)
    TerminTeilnahme.objects.create(termin=privat_termin, membership=kalender["karim"])
    privat = echtzeit.termin(privat_termin.pk)

    assert themen.erlaubte(kalender["lea"].user, [offen, privat]) == {offen}
    assert themen.erlaubte(kalender["karim"].user, [offen, privat]) == {offen, privat}
    assert themen.erlaubte(kalender["ohne"].user, [offen]) == set(), "ohne meetings.view"


def test_antwort_auf_einladung_meldet_den_termin(
    django_capture_on_commit_callbacks: Any, gesendet: Gesendet, org: Organization, kalender: dict[str, Any]
) -> None:
    termin = _termin(org, kalender["vera"])
    TerminTeilnahme.objects.create(termin=termin, membership=kalender["karim"])
    gesendet.clear()

    with django_capture_on_commit_callbacks(execute=True):
        assert termine.antworten(termin, kalender["karim"], TerminTeilnahme.ZUGESAGT)

    # Seite des Termins und „Für Sie“ auf der Startseite der Person (die Einladung ist beantwortet)
    assert _gruppen(gesendet) == {_gruppe(echtzeit.termin(termin.pk)), _ich("start", kalender["karim"].user)}


def test_umfrage_abo_nur_fuer_gefragte(org: Organization, kalender: dict[str, Any]) -> None:
    neue, _ = _umfrage(org, kalender["vera"], [kalender["karim"]])
    thema = echtzeit.terminumfrage(neue.pk)

    assert themen.erlaubte(kalender["vera"].user, [thema]) == {thema}
    assert themen.erlaubte(kalender["karim"].user, [thema]) == {thema}
    assert themen.erlaubte(kalender["lea"].user, [thema]) == set()


def test_antworten_und_gaeste_melden_die_umfrage(
    django_capture_on_commit_callbacks: Any, gesendet: Gesendet, org: Organization, kalender: dict[str, Any]
) -> None:
    neue, vorschlag = _umfrage(org, kalender["vera"], [kalender["karim"]])
    thema = _gruppe(echtzeit.terminumfrage(neue.pk))

    with django_capture_on_commit_callbacks(execute=True):
        VorschlagAntwort.objects.create(vorschlag=vorschlag, membership=kalender["karim"], wahl=VorschlagAntwort.JA)
    assert _gruppen(gesendet) == {thema, _ich("start", kalender["karim"].user)}, "„Für Sie“: Antwort steht"

    gesendet.clear()
    with django_capture_on_commit_callbacks(execute=True):
        gast: Any = UmfrageGast(umfrage=neue)
        gast.set_name_encrypted("Gast")
        gast.save()
        UmfrageGastAntwort.objects.create(gast=gast, vorschlag=vorschlag, wahl=VorschlagAntwort.NEIN)
    assert _gruppen(gesendet) == {thema}


def test_termin_und_umfrage_tragen_ihre_themen(neu: Organization, kalender: dict[str, Any], client_for: Any) -> None:
    termin = _termin(neu, kalender["vera"])
    neue, _ = _umfrage(neu, kalender["vera"], [kalender["karim"]])
    client = client_for(kalender["karim"].user)

    termin_html = client.get(reverse("work:termin", kwargs={"org_slug": neu.slug, "termin_id": termin.pk})).content
    umfrage_html = client.get(
        reverse("work:terminumfrage", kwargs={"org_slug": neu.slug, "umfrage_id": neue.pk})
    ).content

    # Angaben, Eingeladene und „Gerade hier“ (Stufe 4)
    assert termin_html.decode().count(f'data-echtzeit="termin.{termin.pk}"') == 3
    assert termin_html.decode().count(f'data-echtzeit-da="termin.{termin.pk}"') == 1
    assert umfrage_html.decode().count(f'data-echtzeit="terminumfrage.{neue.pk}"') == 2  # Antworten und Stand
    for kennung in ('id="tu-haupt"', 'id="tu-neben"'):
        assert kennung in umfrage_html.decode()


def test_termin_bearbeiten_hat_einen_festen_formularschluessel(
    neu: Organization, kalender: dict[str, Any], client_for: Any
) -> None:
    """Das Formular ohne Ziel und Kennung bekommt einen Schlüssel; die Termine unterscheidet das Thema des Raums."""
    termin = _termin(neu, kalender["vera"])

    html = (
        client_for(kalender["vera"].user)
        .get(reverse("work:termin", kwargs={"org_slug": neu.slug, "termin_id": termin.pk}))
        .content.decode()
    )

    assert html.count('data-echtzeit-formular="termin-bearbeiten"') == 1
    assert f'data-echtzeit-da="termin.{termin.pk}"' in html


def test_neuer_termin_ohne_thema(neu: Organization, kalender: dict[str, Any], client_for: Any) -> None:
    html = client_for(kalender["vera"].user).get(reverse("work:termin_neu", kwargs={"org_slug": neu.slug})).content

    assert b'data-echtzeit="termin.' not in html
    assert b"data-echtzeit-da" not in html
    assert b"data-echtzeit-formular" not in html, "ohne Raum keine Anwesenheit"


def test_termin_anwesenheit_nur_in_der_organisation(
    org: Organization, kalender: dict[str, Any], make_member: Any
) -> None:
    thema = echtzeit.termin(_termin(org, kalender["vera"]).pk)
    andere = cast(Any, factories).OrganizationFactory(name="Andere", slug="andere-kalender")
    fremd = make_member(andere, LESEN, email="fremd-kalender@example.org")

    gruppe = themen.anwesenheitsgruppe(kalender["lea"].user, thema)
    assert gruppe is not None
    assert themen.anwesenheitsgruppe(kalender["karim"].user, thema) == gruppe
    assert themen.anwesenheitsgruppe(fremd.user, thema) is None
    kalender["lea"].is_guest = True
    kalender["lea"].save(update_fields=["is_guest"])
    assert themen.anwesenheitsgruppe(kalender["lea"].user, thema) is None, "Gäste haben keinen Kreis"


# ---- Dokumente -------------------------------------------------------------------------------------------------

DOKUMENTRECHTE = ["motions.view", "motions.edit", "motions.comment"]


@pytest.fixture
def dokument_org(neu: Organization, make_member: Any) -> dict[str, Any]:
    autorin = make_member(neu, DOKUMENTRECHTE, email="autorin@example.org")
    motion = Motion.objects.create(organization=neu, author=autorin, title="Antrag Radweg", visibility="organization")
    return {"autorin": autorin, "motion": motion}


def test_dokument_abo_nach_zugriff(neu: Organization, make_member: Any, dokument_org: dict[str, Any]) -> None:
    thema = echtzeit.dokument(dokument_org["motion"].pk)
    kollege = make_member(neu, ["motions.view", "motions.view_drafts"], email="kollege@example.org")
    ohne_entwuerfe = make_member(neu, ["motions.view"], email="ohne-entwuerfe@example.org")
    ohne = make_member(neu, [], email="ohne-dokumente@example.org")
    andere = cast(Any, factories).OrganizationFactory(name="Andere", slug="andere")
    fremd = make_member(andere, DOKUMENTRECHTE, email="fremd-dokumente@example.org")

    assert themen.erlaubte(dokument_org["autorin"].user, [thema]) == {thema}
    assert themen.erlaubte(kollege.user, [thema]) == {thema}
    assert themen.erlaubte(ohne_entwuerfe.user, [thema]) == set(), "Entwurf einer anderen Person"
    assert themen.erlaubte(ohne.user, [thema]) == set()
    assert themen.erlaubte(fremd.user, [thema]) == set()


def test_dokument_meldet_kommentare_und_status_aber_nicht_das_tippen(
    django_capture_on_commit_callbacks: Any, gesendet: Gesendet, dokument_org: dict[str, Any]
) -> None:
    motion = dokument_org["motion"]
    thema = {_gruppe(echtzeit.dokument(motion.pk))}

    with django_capture_on_commit_callbacks(execute=True):
        cast(Any, motion).set_content_encrypted("<p>Getippt</p>")
        motion.save(update_fields=["content_encrypted", "updated_at"])
    assert gesendet == [], "Speichern beim Tippen meldet nichts"

    with django_capture_on_commit_callbacks(execute=True):
        motion.save()
    assert not thema & _gruppen(gesendet), "Speichern ohne Statuswechsel meldet nur der Liste"

    gesendet.clear()
    with django_capture_on_commit_callbacks(execute=True):
        MotionComment.objects.create(motion=motion, author=dokument_org["autorin"], content="Bitte kürzen")
    assert _gruppen(gesendet) == thema

    gesendet.clear()
    with django_capture_on_commit_callbacks(execute=True):
        motion.transition_to(motion.VALID_TRANSITIONS[motion.status][0])
    assert thema <= _gruppen(gesendet)


def test_editor_traegt_das_thema(neu: Organization, dokument_org: dict[str, Any], client_for: Any) -> None:
    motion = dokument_org["motion"]
    url = reverse("work:document_editor", kwargs={"org_slug": neu.slug, "motion_id": motion.pk})

    html = client_for(dokument_org["autorin"].user).get(url).content.decode()

    assert f'data-echtzeit="dokument.{motion.pk}"' in html
    assert '@echtzeit="dokumentGeaendert"' in html


# ---- Dokumentenliste -------------------------------------------------------------------------------------------


@pytest.fixture
def ablage(neu: Organization, make_member: Any, dokument_org: dict[str, Any]) -> dict[str, Any]:
    kollege = make_member(neu, DOKUMENTRECHTE, email="kollege-liste@example.org")
    mitarbeit = make_member(neu, DOKUMENTRECHTE, email="mitarbeit@example.org")
    return {**dokument_org, "kollege": kollege, "mitarbeit": mitarbeit}


def test_dokumentenliste_abo_fuer_mitglieder_mit_dokumentenrecht(neu: Organization, ablage: dict[str, Any]) -> None:
    thema = echtzeit.dokumente(neu.pk)
    ohne = cast(Any, factories).MembershipFactory(organization=neu)
    gast = cast(Any, factories).MembershipFactory(organization=neu, is_guest=True)
    andere = cast(Any, factories).OrganizationFactory(name="Andere", slug="andere")

    assert themen.erlaubte(ablage["kollege"].user, [thema]) == {thema}
    assert themen.erlaubte(ohne.user, [thema]) == set()
    assert themen.erlaubte(gast.user, [thema]) == set(), "Gäste sehen nur Freigegebenes: nur ich.dokumente"
    assert themen.erlaubte(ablage["kollege"].user, [echtzeit.dokumente(andere.pk)]) == set()
    assert themen.erlaubte(gast.user, ["ich.dokumente"]) == {"ich.dokumente"}


def test_dokumentenliste_organisationsweit_an_alle_und_beteiligte(
    django_capture_on_commit_callbacks: Any, gesendet: Gesendet, neu: Organization, ablage: dict[str, Any]
) -> None:
    motion = ablage["motion"]
    motion.responsible = ablage["kollege"]
    with django_capture_on_commit_callbacks(execute=True):
        motion.save(update_fields=["responsible", "updated_at"])

    assert _gruppen(gesendet) == {
        _gruppe(echtzeit.dokumente(neu.pk)),
        _ich("dokumente", ablage["autorin"].user),
        _ich("dokumente", ablage["kollege"].user),
    }


def test_dokumentenliste_tippen_meldet_nichts(
    django_capture_on_commit_callbacks: Any, gesendet: Gesendet, ablage: dict[str, Any]
) -> None:
    motion = ablage["motion"]
    with django_capture_on_commit_callbacks(execute=True):
        cast(Any, motion).set_content_encrypted("<p>Getippt</p>")
        motion.set_yjs_state(b"stand")
        motion.save(update_fields=["content_encrypted", *Motion.YJS_FIELDS, "updated_at"])

    assert gesendet == []


def test_privates_dokument_nur_an_beteiligte(
    django_capture_on_commit_callbacks: Any,
    gesendet: Gesendet,
    neu: Organization,
    make_member: Any,
    ablage: dict[str, Any],
) -> None:
    motion = Motion.objects.create(
        organization=neu, author=ablage["autorin"], title="Notizen zur Haushaltsrede", visibility="shared"
    )
    motion.contributors.add(ablage["mitarbeit"])
    freigegeben = make_member(neu, DOKUMENTRECHTE, email="freigegeben@example.org")
    MotionShare.objects.create(
        motion=motion, scope="user", user=freigegeben.user, level="view", created_by=ablage["autorin"].user
    )

    with django_capture_on_commit_callbacks(execute=True):
        motion.save(update_fields=["title", "updated_at"])

    assert _gruppen(gesendet) == {
        _ich("dokumente", ablage["autorin"].user),
        _ich("dokumente", ablage["mitarbeit"].user),
        _ich("dokumente", freigegeben.user),
    }, "kein Hinweis an die Liste der Organisation"


def test_wechsel_der_sichtbarkeit_meldet_die_organisation(
    django_capture_on_commit_callbacks: Any, gesendet: Gesendet, neu: Organization, ablage: dict[str, Any]
) -> None:
    motion = ablage["motion"]
    motion.visibility = "private"
    with django_capture_on_commit_callbacks(execute=True):
        motion.save(update_fields=["visibility", "updated_at"])

    assert _gruppe(echtzeit.dokumente(neu.pk)) in _gruppen(gesendet), "die übrigen Listen nehmen es heraus"


def test_geloeste_mitarbeit_und_entzogene_freigabe_erfahren_es(
    django_capture_on_commit_callbacks: Any, gesendet: Gesendet, neu: Organization, ablage: dict[str, Any]
) -> None:
    motion = Motion.objects.create(organization=neu, author=ablage["autorin"], title="Entwurf", visibility="shared")
    mitarbeit = ablage["mitarbeit"]
    with django_capture_on_commit_callbacks(execute=True):
        motion.contributors.add(mitarbeit)
    assert _ich("dokumente", mitarbeit.user) in _gruppen(gesendet)

    gesendet.clear()
    with django_capture_on_commit_callbacks(execute=True):
        motion.contributors.remove(mitarbeit)
    assert _ich("dokumente", mitarbeit.user) in _gruppen(gesendet)

    freigabe = MotionShare.objects.create(
        motion=motion, scope="user", user=ablage["kollege"].user, level="view", created_by=ablage["autorin"].user
    )
    gesendet.clear()
    with django_capture_on_commit_callbacks(execute=True):
        freigabe.delete()
    assert _ich("dokumente", ablage["kollege"].user) in _gruppen(gesendet)


def test_ordner_nichtoeffentliches_und_gastfreigaben(
    django_capture_on_commit_callbacks: Any, gesendet: Gesendet, neu: Organization, ablage: dict[str, Any]
) -> None:
    liste = _gruppe(echtzeit.dokumente(neu.pk))
    with django_capture_on_commit_callbacks(execute=True):
        ordner = DocumentFolder.objects.create(organization=neu, name="Haushalt")
    assert _gruppen(gesendet) == {liste}

    # Private Dokumente in „Nichtöffentliche Vorgänge“ sehen alle Vereidigten: auch ein Unterordner meldet der Liste
    geschuetzt = DocumentFolder.objects.create(organization=neu, name="Nichtöffentlich", sworn_in_only=True)
    darin = DocumentFolder.objects.create(organization=neu, name="Personal", parent=geschuetzt)
    gesendet.clear()
    with django_capture_on_commit_callbacks(execute=True):
        Motion.objects.create(
            organization=neu, author=ablage["autorin"], title="Personalsache", visibility="private", folder=darin
        )
    assert liste in _gruppen(gesendet)

    gast = cast(Any, factories).MembershipFactory(organization=neu, is_guest=True)
    gesendet.clear()
    with django_capture_on_commit_callbacks(execute=True):
        FolderGuestShare.objects.create(folder=ordner, user=gast.user, level="view", created_by=ablage["autorin"].user)
    # Die Gästeliste der Mitgliederverwaltung zeigt die Zahl der Freigaben
    assert _gruppen(gesendet) == {_ich("dokumente", gast.user), _gruppe(echtzeit.mitglieder(neu.pk))}

    # Gäste mit Freigabe des Ordners erfahren von nicht privaten Dokumenten darin, nie von privaten
    gesendet.clear()
    with django_capture_on_commit_callbacks(execute=True):
        Motion.objects.create(
            organization=neu, author=ablage["autorin"], title="Für den Ortsverband", visibility="shared", folder=ordner
        )
        Motion.objects.create(
            organization=neu, author=ablage["autorin"], title="Nur für mich", visibility="private", folder=ordner
        )
    assert _ich("dokumente", gast.user) in _gruppen(gesendet)
    gesendet.clear()
    with django_capture_on_commit_callbacks(execute=True):
        Motion.objects.create(
            organization=neu, author=ablage["autorin"], title="Noch einmal privat", visibility="private", folder=ordner
        )
    assert _ich("dokumente", gast.user) not in _gruppen(gesendet)


def test_liste_traegt_ihre_themen(neu: Organization, ablage: dict[str, Any], client_for: Any) -> None:
    url = reverse("work:documents", kwargs={"org_slug": neu.slug})

    html = client_for(ablage["autorin"].user).get(url).content.decode()

    themen_der_liste = f'data-echtzeit="dokumente.{neu.pk} ich.dokumente" data-echtzeit-seite="1"'
    assert html.count(themen_der_liste) == 2, "Kopfband und Ablage"
    assert 'id="dokumente-kopf"' in html and 'id="dokumente-ablage"' in html
    assert ':data-echtzeit-halt="echtzeitHalt"' in html
    # Die Konfiguration liegt in der Ablage: Nach dem Austausch liest documentManager die neue
    ablage_beginn = html.index('id="dokumente-ablage"')
    assert html.index('id="document-manager-config"') > ablage_beginn
