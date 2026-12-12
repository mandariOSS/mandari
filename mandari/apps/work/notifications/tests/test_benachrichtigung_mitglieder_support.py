# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abonnement ``benachrichtigung`` für Beitritte und Support-Tickets (Issue #529): Freischalten, Selbstregistrierung,
Statuswechsel und Antwort des Supports entstehen als Ereignis; die Benachrichtigung und ihre Mail legt erst das
Abonnement im Worker an.

Aufbau wie ``test_benachrichtigung_dokumente.py``: echte Zustellung (``deliver_batch``), Folgenummer über
``_nummerieren``.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, cast

import pytest
from django.core import mail
from django.db.models import Max
from django.utils import timezone
from prometheus_client import REGISTRY

from apps.accounts.models import User
from apps.events import registry
from apps.events.dispatch import deliver_batch, ensure_subscription, rewind
from apps.events.models import Event
from apps.events.registry import Subscriber, get
from apps.tenants.models import Membership
from apps.work import subscribers
from apps.work.befehle import support
from apps.work.notifications import abonnement
from apps.work.notifications.models import Notification, NotificationType
from apps.work.organization import services
from apps.work.support import ereignisse as support_ereignisse
from apps.work.support.models import SupportTicket, SupportTicketMessage
from apps.work.tests.befehlshilfen import api

pytestmark = pytest.mark.django_db


@pytest.fixture
def leeres_register(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Subscriber]]:
    """Eigenes Register: Was ein Test registriert, bleibt nicht für andere stehen."""
    eintraege: dict[str, Subscriber] = {}
    monkeypatch.setattr(registry, "_REGISTRY", eintraege)
    yield eintraege


@pytest.fixture
def freigebende(org: Any, make_member: Any) -> Any:
    return make_member(org, ["members.invite"], email="freigabe@example.org")


@pytest.fixture
def weitere_freigebende(org: Any, make_member: Any) -> Any:
    return make_member(org, ["members.invite"], email="vorstand@example.org")


@pytest.fixture
def anfrage(org: Any) -> Membership:
    user = cast(Any, User.objects).create_user(email="neu@example.org", password="Pw-123456789!", first_name="Paula")
    return Membership.objects.create(
        user=user, organization=org, is_active=False, registration_requested_at=timezone.now()
    )


@pytest.fixture
def mitglied(org: Any, make_member: Any) -> Any:
    return make_member(org, ["support.view", "support.create"], email="mitglied@example.org")


@pytest.fixture
def ticket(org: Any, mitglied: Any) -> SupportTicket:
    neues = SupportTicket(organization=org, subject="Export bricht ab", created_by=mitglied, status="resolved")
    cast(Any, neues).set_description_encrypted("Beim Export erscheint ein Fehler.")
    neues.save()
    return neues


def _abonnement(settings: Any, modus: str = "aktiv") -> Subscriber:
    settings.WORK_NOTIFICATION_SUBSCRIPTION = modus
    assert subscribers.register()
    spec = get(abonnement.NAME)
    ensure_subscription(spec)
    return spec


def _nummerieren() -> None:
    hoechste = Event.objects.aggregate(hoechste=Max("seq"))["hoechste"] or 0
    for event in Event.objects.filter(seq__isnull=True).order_by("id"):
        hoechste += 1
        Event.objects.filter(pk=event.pk).update(seq=hoechste)


def _zustellen(spec: Subscriber) -> int:
    _nummerieren()
    return deliver_batch(spec).delivered


def _benachrichtigungen(empfaenger: Any, art: str) -> list[Notification]:
    return list(Notification.objects.filter(recipient=empfaenger, notification_type=art))


def _zaehler(typ: str, ergebnis: str) -> float:
    labels = {"type": typ, "result": ergebnis}
    return REGISTRY.get_sample_value("mandari_notification_subscription_total", labels) or 0.0


def _support_antwort(ticket: SupportTicket, text: str = "Ist behoben.", intern: bool = False) -> SupportTicketMessage:
    nachricht = SupportTicketMessage(ticket=ticket, is_internal=intern)
    cast(Any, nachricht).set_content_encrypted(text)
    nachricht.save()
    return nachricht


# -- Beitritt ------------------------------------------------------------------------------------


def test_ohne_schalter_benachrichtigt_das_freischalten_wie_bisher(
    settings: Any, freigebende: Any, weitere_freigebende: Any, anfrage: Membership
) -> None:
    settings.WORK_NOTIFICATION_SUBSCRIPTION = "aus"
    services.approve_registration(anfrage, actor=freigebende)

    assert not Event.objects.exists()
    assert len(_benachrichtigungen(weitere_freigebende, NotificationType.MEMBER_JOINED)) == 1
    assert not _benachrichtigungen(freigebende, NotificationType.MEMBER_JOINED), "nicht, wer freigeschaltet hat"


def test_freischalten_wird_ereignis_und_erst_das_abonnement_benachrichtigt(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    org: Any,
    freigebende: Any,
    weitere_freigebende: Any,
    anfrage: Membership,
) -> None:
    spec = _abonnement(settings)
    services.approve_registration(anfrage, actor=freigebende)

    [ereignis] = Event.objects.filter(type="work.membership.joined")
    assert (ereignis.aggregate_type, ereignis.aggregate_id) == ("Membership", anfrage.pk)
    assert ereignis.payload == {
        "membership": str(anfrage.pk),
        "organization": str(org.pk),
        "inviter": str(freigebende.pk),
    }
    assert ereignis.actor_ref == f"user:{freigebende.user_id}"
    assert not Notification.objects.exists(), "nicht mehr in der Anfrage"
    # Die Zugangs-Mail an die Person geht weiter aus der Anfrage (Ergebnis zeigt die Oberfläche an)
    assert [m.to for m in mail.outbox] == [["neu@example.org"]]

    assert _zustellen(spec) >= 1
    [benachrichtigung] = _benachrichtigungen(weitere_freigebende, NotificationType.MEMBER_JOINED)
    assert benachrichtigung.event_key == f"{ereignis.event_id}:{weitere_freigebende.pk}"
    assert benachrichtigung.actor == freigebende and "Paula" in benachrichtigung.message
    assert not _benachrichtigungen(freigebende, NotificationType.MEMBER_JOINED)
    assert not _benachrichtigungen(anfrage, NotificationType.MEMBER_JOINED)


def _registrierung_offen(org: Any) -> None:
    org.registration_enabled = True
    org.registration_auto_approve = True
    org.registration_email_domains = []
    org.save()


def _neues_konto(email: str = "selbst@example.org") -> User:
    return cast(User, cast(Any, User.objects).create_user(email=email, password="Pw-123456789!", first_name="Sina"))


def test_selbstregistrierung_mit_sofortigem_zugang(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, freigebende: Any
) -> None:
    spec = _abonnement(settings)
    _registrierung_offen(org)
    mitglied = services.join_by_self_registration(org, _neues_konto())

    [ereignis] = Event.objects.filter(type="work.membership.joined")
    assert ereignis.payload["membership"] == str(mitglied.pk)
    assert "inviter" not in ereignis.payload and ereignis.actor_ref in (None, "")
    assert not Notification.objects.exists()
    # Die Willkommens-Mail geht weiter aus der Anfrage, unabhängig vom Worker
    assert [m.to for m in mail.outbox] == [["selbst@example.org"]]

    _zustellen(spec)
    [benachrichtigung] = _benachrichtigungen(freigebende, NotificationType.MEMBER_JOINED)
    assert benachrichtigung.actor is None


def _ereignis_scheitert(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps.work.notifications import ereignisse as benachrichtigungs_ereignisse

    def scheitern(*args: Any, **kwargs: Any) -> bool:
        raise RuntimeError("Journal nicht erreichbar")

    monkeypatch.setattr(benachrichtigungs_ereignisse, "melden", scheitern)


@pytest.mark.parametrize("weg", ["freischalten", "reaktivieren"])
def test_ohne_ereignis_bleibt_die_anfrage_offen(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    org: Any,
    freigebende: Any,
    anfrage: Membership,
    weg: str,
) -> None:
    """Ereignis und Mitgliedschaft in einer Transaktion: Scheitert das Ereignis, ist niemand freigeschaltet und keine
    Zugangs-Mail unterwegs; ein neuer Versuch holt alles nach (CodeRabbit zu #1743)."""
    settings.WORK_NOTIFICATION_SUBSCRIPTION = "aktiv"
    _ereignis_scheitert(monkeypatch)
    with pytest.raises(RuntimeError):
        if weg == "freischalten":
            services.approve_registration(anfrage, actor=freigebende)
        else:
            services.reactivate_member(org, anfrage, freigebende)

    anfrage.refresh_from_db()
    assert not anfrage.is_active and anfrage.registration_requested_at is not None
    assert not mail.outbox and not Notification.objects.exists()


def test_ohne_ereignis_legt_die_selbstregistrierung_nichts_an(
    settings: Any, monkeypatch: pytest.MonkeyPatch, org: Any, freigebende: Any
) -> None:
    settings.WORK_NOTIFICATION_SUBSCRIPTION = "aktiv"
    _registrierung_offen(org)
    _ereignis_scheitert(monkeypatch)
    konto = _neues_konto()
    with pytest.raises(RuntimeError):
        services.join_by_self_registration(org, konto)

    assert not Membership.objects.filter(user=konto, organization=org).exists()
    assert not mail.outbox


def test_wieder_inaktive_mitgliedschaft_ergibt_nichts(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    freigebende: Any,
    weitere_freigebende: Any,
    anfrage: Membership,
) -> None:
    spec = _abonnement(settings)
    services.approve_registration(anfrage, actor=freigebende)
    Membership.objects.filter(pk=anfrage.pk).update(is_active=False)

    _zustellen(spec)
    assert not Notification.objects.filter(notification_type=NotificationType.MEMBER_JOINED).exists()


# -- Support-Tickets ------------------------------------------------------------------------------


def test_statuswechsel_aus_dem_befehl_wird_ereignis(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, mitglied: Any, ticket: SupportTicket
) -> None:
    spec = _abonnement(settings)
    antwort = api(mitglied.user, org, support.WIEDER_OEFFNEN, {"support_ticket": str(ticket.pk)})
    assert antwort.status_code < 300, antwort.content

    [ereignis] = Event.objects.filter(type="work.support_ticket.status_changed")
    assert (ereignis.aggregate_type, ereignis.aggregate_id) == ("SupportTicket", ticket.pk)
    assert ereignis.payload == {
        "ticket": str(ticket.pk),
        "organization": str(org.pk),
        "old_status": "resolved",
        "new_status": "open",
    }
    assert not Notification.objects.exists() and not mail.outbox

    _zustellen(spec)
    # Wie bisher erfährt die Person, die das Ticket angelegt hat, auch den eigenen Statuswechsel
    [benachrichtigung] = _benachrichtigungen(mitglied, NotificationType.SUPPORT_TICKET_STATUS)
    assert benachrichtigung.metadata == {"ticket_id": str(ticket.pk), "old_status": "resolved", "new_status": "open"}


def test_antwort_des_supports_wird_ereignis_aber_keine_interne_notiz(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, mitglied: Any, ticket: SupportTicket
) -> None:
    spec = _abonnement(settings)
    antwort = _support_antwort(ticket)
    notiz = _support_antwort(ticket, "Nur für uns", intern=True)
    assert support_ereignisse.beantwortet(ticket, antwort) is True
    assert support_ereignisse.beantwortet(ticket, notiz) is True

    assert Event.objects.filter(type="work.support_ticket.replied").count() == 2
    _zustellen(spec)
    [benachrichtigung] = _benachrichtigungen(mitglied, NotificationType.SUPPORT_TICKET_REPLY)
    assert benachrichtigung.metadata == {"ticket_id": str(ticket.pk), "message_id": str(antwort.pk)}


def test_geloeschtes_ticket_ergibt_nichts(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, mitglied: Any, ticket: SupportTicket
) -> None:
    spec = _abonnement(settings)
    api(mitglied.user, org, support.SCHLIESSEN, {"support_ticket": str(ticket.pk)})
    SupportTicket.objects.filter(pk=ticket.pk).delete()

    _zustellen(spec)
    assert not Notification.objects.exists()


def test_schatten_vergleicht_mit_dem_bisherigen_weg(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, mitglied: Any, ticket: SupportTicket
) -> None:
    spec = _abonnement(settings, "schatten")
    gleich = _zaehler("work.support_ticket.status_changed", "gleich")
    api(mitglied.user, org, support.SCHLIESSEN, {"support_ticket": str(ticket.pk)})

    assert Event.objects.filter(type="work.support_ticket.status_changed").count() == 1
    assert len(_benachrichtigungen(mitglied, NotificationType.SUPPORT_TICKET_STATUS)) == 1, "bisheriger Weg"

    _zustellen(spec)
    assert len(_benachrichtigungen(mitglied, NotificationType.SUPPORT_TICKET_STATUS)) == 1, "Schatten legt nichts an"
    assert _zaehler("work.support_ticket.status_changed", "gleich") == gleich + 1


def test_zweiter_gleicher_abschluss_im_uebergang_wird_benachrichtigt(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, mitglied: Any, ticket: SupportTicket
) -> None:
    """Geschlossen im Schatten, nach dem Umschalten wieder geöffnet und erneut geschlossen: Die Benachrichtigung des
    ersten Abschlusses (bisheriger Weg, gleiche Metadaten) unterdrückt die des zweiten nicht (CodeRabbit zu #1743)."""
    from datetime import timedelta

    SupportTicket.objects.filter(pk=ticket.pk).update(status="open")
    kennung = {"support_ticket": str(ticket.pk)}
    spec = _abonnement(settings, "schatten")
    api(mitglied.user, org, support.SCHLIESSEN, kennung)
    _zustellen(spec)
    [erster] = _benachrichtigungen(mitglied, NotificationType.SUPPORT_TICKET_STATUS)
    # Zwei Minuten später: innerhalb der früheren fünf Minuten, außerhalb der Anfrage des ersten Abschlusses
    Notification.objects.filter(pk=erster.pk).update(created_at=timezone.now() - timedelta(minutes=2))

    settings.WORK_NOTIFICATION_SUBSCRIPTION = "aktiv"
    api(mitglied.user, org, support.WIEDER_OEFFNEN, kennung)
    api(mitglied.user, org, support.SCHLIESSEN, kennung)
    _zustellen(spec)

    geschlossen = [
        n
        for n in _benachrichtigungen(mitglied, NotificationType.SUPPORT_TICKET_STATUS)
        if n.metadata.get("new_status") == "closed"
    ]
    assert len(geschlossen) == 2
    assert {n.metadata["old_status"] for n in geschlossen} == {"open"}


def test_umschalten_ohne_doppelte_ticketbenachrichtigung(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, mitglied: Any, ticket: SupportTicket
) -> None:
    """Abonnement schon aktiv, Anwendung noch im Schatten: Der bisherige Weg hat in derselben Anfrage benachrichtigt,
    das Abonnement legt nichts dazu (das enge Fenster reicht dafür)."""
    spec = _abonnement(settings, "aktiv")
    settings.WORK_NOTIFICATION_SUBSCRIPTION = "schatten"
    api(mitglied.user, org, support.SCHLIESSEN, {"support_ticket": str(ticket.pk)})
    assert len(_benachrichtigungen(mitglied, NotificationType.SUPPORT_TICKET_STATUS)) == 1

    _zustellen(spec)
    assert len(_benachrichtigungen(mitglied, NotificationType.SUPPORT_TICKET_STATUS)) == 1


def test_doppelte_zustellung_benachrichtigt_einmal(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    freigebende: Any,
    weitere_freigebende: Any,
    anfrage: Membership,
) -> None:
    """Zustellung mindestens einmal: Nachspielen legt weder Benachrichtigung noch Mail doppelt an."""
    spec = _abonnement(settings)
    services.approve_registration(anfrage, actor=freigebende)
    assert _zustellen(spec) >= 1
    vorher = sorted(Notification.objects.values_list("recipient_id", "notification_type", "event_key"))
    mails = len(mail.outbox)

    erstes = Event.objects.order_by("seq").first()
    assert erstes is not None and erstes.seq is not None
    rewind(abonnement.NAME, erstes.seq)
    deliver_batch(spec)

    assert sorted(Notification.objects.values_list("recipient_id", "notification_type", "event_key")) == vorher
    assert len(_benachrichtigungen(weitere_freigebende, NotificationType.MEMBER_JOINED)) == 1
    assert len(mail.outbox) == mails
