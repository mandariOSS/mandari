# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abonnement ``benachrichtigung`` (Issue #529): Benachrichtigungen als Konsument der Datendrehscheibe.

Statt die Benachrichtigung in der Anfrage anzulegen, meldet die Fachfunktion ein Ereignis
(``apps.work.tasks.ereignisse``, ``apps.work.motions.ereignisse``; Schalter in
``apps.work.notifications.ereignisse``); dieses Abonnement legt daraus die Benachrichtigungen an und reiht die
Mail als Auftrag ein. Regeln je Modul stehen in ``REGELN`` (Ereignistyp → Regel): für Aufgaben (zugewiesen,
erledigt, kommentiert) und Dokumente (kommentiert, Federführung, Freigabe angefragt bzw. entschieden, für eine
Person freigegeben), die häufigsten Quellen von Benachrichtigungen, dazu Beitritte (Hinweis an die Freigebenden) und
Support-Tickets (Statuswechsel, Antwort des Supports).

- **Eine Benachrichtigung je Ereignis und Empfänger:** Der Schlüssel ``<event_id>:<mitgliedschaft>``
  steht eindeutig an der Benachrichtigung (``event_key``) und ist der Idempotenzschlüssel des
  Mailauftrags. Eine erneute Zustellung (Wiederholung, Nachspielen) legt nichts doppelt an.
- **Datenbank-Sicht:** Das Abonnement läuft transaktional; Benachrichtigungen, Mailauftrag und
  Cursor werden zusammen festgeschrieben.
- **Inhalte beim Eigentümer:** Das Ereignis nennt nur Kennungen; Titel und Empfänger liest die Regel aus
  der Aufgabe bzw. dem Dokument. Ist es inzwischen gelöscht (Dokumente auch im Papierkorb), entsteht nichts;
  ebenso nichts zu einer Freigabe, die nicht mehr offen ist, und nichts für eine aktive Person, die das Dokument
  nicht mehr öffnen darf (Federführung, Freigabeanfrage, Freigabe für eine Person).
- **Schattenbetrieb:** Die Regel läuft in einem Sicherungspunkt ohne Mail, der wieder zurückgerollt
  wird; verglichen wird mit dem, was der bisherige Weg in der Anfrage angelegt hat
  (``mandari_notification_subscription_total{result="gleich"|"fehlt"}``).
- **Umschalten ohne Doppel und ohne Lücke:** Auch im Live-Betrieb legt die Regel keine Benachrichtigung an,
  die der bisherige Weg kurz zuvor schon angelegt hat (gleicher Empfänger, Typ und Bezug). Steht das
  Abonnement in der Datenbank noch auf ``schatten``, liest der Worker aber schon ``aktiv``, arbeitet der
  Handler wie aktiv (der bisherige Weg ist dann aus). Maßgeblich ist der Schalter des Workers: Er muss
  spätestens mit der Anwendung auf ``aktiv`` gehen, sonst vergleicht er nur, während die Anwendung schon
  nicht mehr benachrichtigt (siehe DEPLOYMENT.md, „Benachrichtigungen als Abonnement“).

Schalter ``WORK_NOTIFICATION_SUBSCRIPTION`` (``aus``, ``schatten``, ``aktiv``), siehe
``apps/work/subscribers.py``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Final

from django.conf import settings
from django.db import transaction
from prometheus_client import Counter

if TYPE_CHECKING:
    from apps.events.models import Event
    from apps.events.registry import Delivery
    from apps.tenants.models import Membership

logger = logging.getLogger(__name__)

NAME: Final = "benachrichtigung"
BATCH: Final = 100
QUEUE: Final = "default"
#: Im Schatten zählt eine Benachrichtigung des bisherigen Weges, die so kurz vor dem Ereignis entstand
SCHATTEN_FENSTER: Final = timedelta(minutes=5)
#: Beitritte und Support-Tickets: Der bisherige Weg legt seine Benachrichtigungen in derselben Anfrage nach dem Ereignis
#: an, auch bei mehreren Empfängern mit Mail nacheinander binnen Sekunden. Nur so kurz davor zählt eine Benachrichtigung
#: als die des bisherigen Weges; mit fünf Minuten unterdrückte im Übergang die Benachrichtigung eines früheren,
#: gleichartigen Vorgangs (Ticket geschlossen, wieder geöffnet, wieder geschlossen) die spätere.
NUR_DIESE_ANFRAGE: Final = timedelta(seconds=60)

ERGEBNIS = Counter(
    "mandari_notification_subscription_total",
    "Benachrichtigungen des Abonnements benachrichtigung je Ereignistyp und Ergebnis",
    ["type", "result"],
)

#: Regel: legt für ein Ereignis die Benachrichtigungen an und liefert sie; Optionen gehen an den
#: ``NotificationHub`` (``send_email``, ``direct_since``)
Regel = Callable[..., list[Any]]


def _uuid(wert: object) -> str:
    return str(wert or "")


def _actor(event: Event, organization_id: Any) -> Membership | None:
    """Mitgliedschaft des Auslösers in der Organisation (``actor_ref = user:<uuid>``)."""
    from apps.tenants.models import Membership

    ref = event.actor_ref or ""
    if not ref.startswith("user:"):
        return None
    return (
        Membership.objects.select_related("user")
        .filter(user_id=ref.removeprefix("user:"), organization_id=organization_id)
        .first()
    )


def _aufgabe(event: Event) -> Any:
    from apps.work.tasks.models import Task

    return (
        Task.objects.select_related("organization", "assigned_to__user", "created_by__user")
        .filter(pk=_uuid(event.payload.get("task")), organization_id=_uuid(event.payload.get("organization")))
        .first()
    )


def _schalter_aktiv() -> bool:
    return str(getattr(settings, "WORK_NOTIFICATION_SUBSCRIPTION", "aus")) == "aktiv"


def _hub() -> Any:
    from apps.work.notifications.services import NotificationHub

    return NotificationHub


def aufgabe_zugewiesen(event: Event, **optionen: Any) -> list[Any]:
    """``work.task.assigned``: die zugewiesene Mitgliedschaft (nicht, wer selbst zugewiesen hat)."""
    from apps.tenants.models import Membership

    task = _aufgabe(event)
    if task is None:
        return []
    # Auch eine inzwischen deaktivierte Mitgliedschaft geht an den NotificationHub: Er stellt ihr nichts zu, leitet
    # aber an eine eingetragene Vertretung weiter
    assignee = (
        Membership.objects.select_related("user")
        .filter(pk=_uuid(event.payload.get("assignee")), organization_id=task.organization_id)
        .first()
    )
    if assignee is None:
        return []
    actor = _actor(event, task.organization_id)
    benachrichtigung = _hub().notify_task_assigned(task, assignee, actor, event_key=str(event.event_id), **optionen)
    return [benachrichtigung] if benachrichtigung else []


def aufgabe_erledigt(event: Event, **optionen: Any) -> list[Any]:
    """``work.task.completed``: Ersteller:in und Zuständige, außer wer erledigt hat.

    Ist der Auslöser nicht mehr als Mitgliedschaft zuzuordnen, gehen beide Benachrichtigungen raus (wie bisher).
    """
    task = _aufgabe(event)
    if task is None:
        return []
    actor = _actor(event, task.organization_id)
    return list(_hub().notify_task_completed(task, actor, event_key=str(event.event_id), **optionen))


def aufgabe_kommentiert(event: Event, **optionen: Any) -> list[Any]:
    """``work.task.commented``: Zuständige und Ersteller:in, außer wer kommentiert hat."""
    from apps.work.tasks.models import TaskActivity

    task = _aufgabe(event)
    if task is None:
        return []
    kommentar = (
        TaskActivity.objects.select_related("actor__user")
        .filter(pk=_uuid(event.payload.get("comment")), task=task, activity_type="comment")
        .first()
    )
    if kommentar is None:
        return []
    return list(_hub().notify_task_comment(task, kommentar, kommentar.actor, event_key=str(event.event_id), **optionen))


def _dokument(event: Event) -> Any:
    """Das Dokument des Ereignisses; ``None``, wenn es inzwischen gelöscht ist (auch im Papierkorb)."""
    from apps.work.motions.models import Motion

    return (
        Motion.objects.select_related("organization", "author__user", "responsible__user")
        .filter(pk=_uuid(event.payload.get("document")), organization_id=_uuid(event.payload.get("organization")))
        .exclude(status="deleted")
        .first()
    )


def _zugang_entzogen(motion: Any, person: Any) -> bool:
    """
    Darf eine aktive Person das Dokument inzwischen nicht mehr öffnen? Dann erfährt sie auch den Titel nicht.

    Deaktivierte Mitgliedschaften gehen weiter an den NotificationHub: Er stellt ihnen nichts zu, leitet aber an eine
    eingetragene Vertretung weiter und prüft dort deren Zugang.
    """
    return person.is_active and person.user.is_active and not motion.can_access(person)


def _mitgliedschaft(kennung: object, organization_id: Any) -> Membership | None:
    from apps.tenants.models import Membership

    return Membership.objects.select_related("user").filter(pk=_uuid(kennung), organization_id=organization_id).first()


def _freigabe(event: Event, motion: Any) -> Any:
    from apps.work.motions.models import MotionApproval

    approval = (
        MotionApproval.objects.select_related("approver__user")
        .filter(pk=_uuid(event.payload.get("approval")), motion=motion)
        .first()
    )
    if approval is not None:
        approval.motion = motion
    return approval


def dokument_kommentiert(event: Event, **optionen: Any) -> list[Any]:
    """``work.document.commented``: Autor:in und bisherige Kommentierende, außer wer kommentiert hat."""
    from apps.work.motions.models import MotionComment

    motion = _dokument(event)
    if motion is None:
        return []
    kommentar = (
        MotionComment.objects.select_related("author__user")
        .filter(pk=_uuid(event.payload.get("comment")), motion=motion)
        .first()
    )
    if kommentar is None:
        return []
    kommentar.motion = motion
    return list(_hub().notify_motion_comment(kommentar, kommentar.author, event_key=str(event.event_id), **optionen))


def dokument_zugewiesen(event: Event, **optionen: Any) -> list[Any]:
    """``work.document.assigned``: die Mitgliedschaft mit der Federführung (nicht, wer sie selbst übernommen hat)."""
    motion = _dokument(event)
    if motion is None:
        return []
    # Auch eine inzwischen deaktivierte Mitgliedschaft geht an den NotificationHub (Weiterleitung an die Vertretung)
    zustaendig = _mitgliedschaft(event.payload.get("responsible"), motion.organization_id)
    if zustaendig is None or _zugang_entzogen(motion, zustaendig):
        return []
    actor = _actor(event, motion.organization_id)
    benachrichtigung = _hub().notify_motion_assigned(
        motion, zustaendig, actor, event_key=str(event.event_id), **optionen
    )
    return [benachrichtigung] if benachrichtigung else []


def freigabe_angefragt(event: Event, **optionen: Any) -> list[Any]:
    """``work.document.approval_requested``: die angefragte Mitgliedschaft, solange die Freigabe offen ist."""
    motion = _dokument(event)
    if motion is None:
        return []
    approval = _freigabe(event, motion)
    if approval is None or approval.approved is not None or approval.approver is None:
        return []
    if _zugang_entzogen(motion, approval.approver):
        return []
    actor = _actor(event, motion.organization_id)
    benachrichtigung = _hub().notify_motion_approval_requested(
        approval, actor, event_key=str(event.event_id), **optionen
    )
    return [benachrichtigung] if benachrichtigung else []


def freigabe_entschieden(event: Event, **optionen: Any) -> list[Any]:
    """``work.document.approval_decided``: Autor:in und Federführung, außer wer entschieden hat."""
    motion = _dokument(event)
    if motion is None:
        return []
    approval = _freigabe(event, motion)
    if approval is None or approval.approved is None:
        return []
    actor = _actor(event, motion.organization_id)
    return list(_hub().notify_motion_approval_decision(approval, actor, event_key=str(event.event_id), **optionen))


def dokument_freigegeben(event: Event, **optionen: Any) -> list[Any]:
    """``work.document.shared``: die Person, für die das Dokument freigegeben wurde, wenn sie es noch öffnen darf."""
    motion = _dokument(event)
    if motion is None:
        return []
    person = _mitgliedschaft(event.payload.get("member"), motion.organization_id)
    if person is None or not motion.can_access(person):
        return []
    actor = _actor(event, motion.organization_id)
    benachrichtigung = _hub().notify_document_shared(
        motion, person, str(event.payload.get("level", "")), actor, event_key=str(event.event_id), **optionen
    )
    return [benachrichtigung] if benachrichtigung else []


def mitglied_beigetreten(event: Event, **optionen: Any) -> list[Any]:
    """``work.membership.joined``: wer Zugänge freigibt (``members.invite``), außer der neuen Person und wer freigeschaltet
    hat. Ist die Mitgliedschaft inzwischen wieder inaktiv oder entfernt, entsteht nichts."""
    from apps.tenants.models import Membership

    mitglied = (
        Membership.objects.select_related("user", "organization")
        .filter(pk=_uuid(event.payload.get("membership")), organization_id=_uuid(event.payload.get("organization")))
        .first()
    )
    if mitglied is None or not mitglied.is_active:
        return []
    inviter = (
        _mitgliedschaft(event.payload["inviter"], mitglied.organization_id) if event.payload.get("inviter") else None
    )
    return list(
        _hub().notify_member_joined(
            mitglied.organization, mitglied, inviter=inviter, event_key=str(event.event_id), **optionen
        )
    )


def _ticket(event: Event) -> Any:
    from apps.work.support.models import SupportTicket

    return (
        SupportTicket.objects.select_related("organization", "created_by__user")
        .filter(pk=_uuid(event.payload.get("ticket")), organization_id=_uuid(event.payload.get("organization")))
        .first()
    )


def ticket_status_geaendert(event: Event, **optionen: Any) -> list[Any]:
    """``work.support_ticket.status_changed``: die Person, die das Ticket angelegt hat (wie bisher auch bei eigenem
    Schließen oder Wiederöffnen)."""
    ticket = _ticket(event)
    if ticket is None:
        return []
    benachrichtigung = _hub().notify_support_ticket_status_change(
        ticket,
        str(event.payload.get("old_status", "")),
        str(event.payload.get("new_status", "")),
        event_key=str(event.event_id),
        **optionen,
    )
    return [benachrichtigung] if benachrichtigung else []


def ticket_beantwortet(event: Event, **optionen: Any) -> list[Any]:
    """``work.support_ticket.replied``: die Person, die das Ticket angelegt hat; nie zu einer internen Notiz."""
    from apps.work.support.models import SupportTicketMessage

    ticket = _ticket(event)
    if ticket is None:
        return []
    nachricht = SupportTicketMessage.objects.filter(
        pk=_uuid(event.payload.get("message")), ticket=ticket, is_internal=False
    ).first()
    if nachricht is None:
        return []
    benachrichtigung = _hub().notify_support_ticket_reply(
        ticket, nachricht, is_staff_reply=True, event_key=str(event.event_id), **optionen
    )
    return [benachrichtigung] if benachrichtigung else []


#: Regeln je Modul: Ereignistyp → Regel
REGELN: Final[Mapping[str, Regel]] = {
    "work.task.assigned": aufgabe_zugewiesen,
    "work.task.completed": aufgabe_erledigt,
    "work.task.commented": aufgabe_kommentiert,
    "work.document.commented": dokument_kommentiert,
    "work.document.assigned": dokument_zugewiesen,
    "work.document.approval_requested": freigabe_angefragt,
    "work.document.approval_decided": freigabe_entschieden,
    "work.document.shared": dokument_freigegeben,
    "work.membership.joined": mitglied_beigetreten,
    "work.support_ticket.status_changed": ticket_status_geaendert,
    "work.support_ticket.replied": ticket_beantwortet,
}
TYPES: Final = tuple(REGELN)

#: Ereignistypen mit dem engen Fenster ``NUR_DIESE_ANFRAGE`` statt ``SCHATTEN_FENSTER``
ENGES_FENSTER: Final = frozenset(
    {"work.membership.joined", "work.support_ticket.status_changed", "work.support_ticket.replied"}
)


def _seit(event: Event) -> Any:
    """Ab wann eine Benachrichtigung ohne Ereignis als die des bisherigen Weges zu diesem Ereignis zählt."""
    return event.occurred_at - (NUR_DIESE_ANFRAGE if event.type in ENGES_FENSTER else SCHATTEN_FENSTER)


def _vergleichen(event: Event, regel: Regel) -> None:
    """Schatten: Regel ohne Mail im Sicherungspunkt, zurückrollen, mit dem bisherigen Weg vergleichen."""
    punkt = transaction.savepoint()
    try:
        geplant = [(n.recipient_id, n.notification_type, n.metadata) for n in regel(event, send_email=False)]
    finally:
        transaction.savepoint_rollback(punkt)
    seit = _seit(event)
    for empfaenger, art, metadata in geplant:
        vorhanden = _hub().already_direct(empfaenger, art, metadata, seit)
        ERGEBNIS.labels(type=event.type, result="gleich" if vorhanden else "fehlt").inc()
        if not vorhanden:
            logger.info("Schatten %s: Ereignis %s ergäbe eine Benachrichtigung, die fehlt", NAME, event.event_id)


def benachrichtigung(events: list[Event], delivery: Delivery) -> None:
    """Handler des Abonnements (idempotent je Ereignis und Empfänger)."""
    for event in events:
        regel = REGELN.get(event.type)
        if regel is None:
            continue
        # Schalter schon "aktiv", Abonnement in der Datenbank noch im Schatten: Der bisherige Weg ist aus,
        # vergleichen hieße benachrichtigen fällt aus; direct_since verhindert Doppel aus der Übergangszeit
        if delivery.shadow and not _schalter_aktiv():
            _vergleichen(event, regel)
            continue
        angelegt = regel(event, direct_since=_seit(event))
        ERGEBNIS.labels(type=event.type, result="angelegt" if angelegt else "keine").inc()
