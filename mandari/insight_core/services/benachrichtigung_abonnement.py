# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abonnement ``insight.benachrichtigung`` (Issue #529): Mails des Bürgerportals als Auftrag im Worker.

Die Regeln (``REGELN``) lesen den Stand beim Versand: Eine Ratsfrage, die inzwischen in einem anderen Stand ist (etwa
schon freigeschaltet, als die Bitte um Bestätigung rausgehen soll), ein bestätigtes Abo oder ein Beschluss, der nicht
mehr öffentlich ist, lösen nichts mehr aus; pausierte Ratsfragen (``INSIGHT_QUESTIONS_ENABLED``) auch nicht. Was die
Mails enthalten, bestimmen dieselben Funktionen wie ohne Abonnement (``question_service``, ``abos``, ``vorgang_abo``,
``decision_tracking``). Ablauf, Schatten und Idempotenz: ``apps.common.mail.ereignisse``; Schalter und Ereignisse:
``benachrichtigung``.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Final

from django.tasks import task

from apps.common.mail import ereignisse
from apps.common.mail.ereignisse import Regel

from . import abos, benachrichtigung, decision_tracking, question_service, vorgang_abo

if TYPE_CHECKING:
    from apps.events.models import Event
    from apps.events.registry import Delivery

logger = logging.getLogger(__name__)

NAME: Final = benachrichtigung.NAME
BATCH: Final = 100
QUEUE: Final = "default"


def _frage(nutzlast: Mapping[str, Any], **stand: str) -> Any:
    """Ratsfrage im erwarteten Stand; ``None``, wenn es sie nicht (mehr) gibt oder Ratsfragen pausiert sind."""
    from ..models import PublicQuestion

    if not question_service.questions_enabled():
        return None
    return (
        PublicQuestion.objects.select_related("body", "recipient")
        .filter(pk=str(nutzlast.get("question") or ""), **stand)
        .first()
    )


# --- Ratsfragen ----------------------------------------------------------------------------------------------------


def eingereicht_laden(nutzlast: Mapping[str, Any], ausloeser: str) -> Any:
    return _frage(nutzlast, status="unverified")


def eingereicht_senden(question: Any, nutzlast: Mapping[str, Any], schluessel: str) -> None:
    # Gespeichert ist nur der Hash des Tokens: Der Link wird neu ausgestellt, bei jeder Wiederholung derselbe
    question_service.bestaetigungslink_ausstellen(question, schluessel)
    question_service.send_verification_email(question, idempotency_key=schluessel)


def bestaetigt_laden(nutzlast: Mapping[str, Any], ausloeser: str) -> Any:
    return _frage(nutzlast, status="pending")


def bestaetigt_senden(question: Any, nutzlast: Mapping[str, Any], schluessel: str) -> None:
    question_service.send_moderation_notification(question, kind="question", idempotency_key=schluessel)


def beantwortet_laden(nutzlast: Mapping[str, Any], ausloeser: str) -> Any:
    return _frage(nutzlast, answer_status="pending")


def beantwortet_senden(question: Any, nutzlast: Mapping[str, Any], schluessel: str) -> None:
    question_service.send_moderation_notification(question, kind="answer", idempotency_key=schluessel)


def freigeschaltet_laden(nutzlast: Mapping[str, Any], ausloeser: str) -> Any:
    return _frage(nutzlast, status="published")


def freigeschaltet_senden(question: Any, nutzlast: Mapping[str, Any], schluessel: str) -> None:
    question_service.send_question_notification_to_recipient(question, idempotency_key=schluessel)
    question_service.send_question_published_to_questioner(question, idempotency_key=schluessel)


def antwort_freigeschaltet_laden(nutzlast: Mapping[str, Any], ausloeser: str) -> Any:
    return _frage(nutzlast, status="published", answer_status="published")


def antwort_freigeschaltet_senden(question: Any, nutzlast: Mapping[str, Any], schluessel: str) -> None:
    question_service.send_answer_notification_to_questioner(question, idempotency_key=schluessel)


def erinnerung_laden(nutzlast: Mapping[str, Any], ausloeser: str) -> Any:
    return _frage(nutzlast, status="published", answer_status="none")


def erinnerung_senden(question: Any, nutzlast: Mapping[str, Any], schluessel: str) -> None:
    # Hier statt beim Laden: Im Schatten setzt die Anfrage den Zeitpunkt selbst, der Vergleich fände sonst nie etwas
    letzte = nutzlast.get("reminder_sent_at")
    if question_service.schon_erinnert(question, str(letzte) if letzte else None):
        logger.info("%s: Erinnerung zu %s entfällt, seit der Anforderung ging schon eine raus", NAME, question.pk)
        return
    question_service.erinnerung_senden(question, idempotency_key=schluessel)


# --- Insight-Abo ---------------------------------------------------------------------------------------------------


def abo_laden(nutzlast: Mapping[str, Any], ausloeser: str) -> Any:
    """Das Abo, solange es auf die Bestätigung wartet."""
    from ..models import InsightSubscriber

    return (
        InsightSubscriber.objects.select_related("body")
        .filter(pk=str(nutzlast.get("subscriber") or ""), confirmed=False, unsubscribed_at__isnull=True)
        .first()
    )


def abo_senden(subscriber: Any, nutzlast: Mapping[str, Any], schluessel: str) -> None:
    abos.bestaetigung_senden(subscriber, idempotency_key=schluessel)


# --- E-Mail bei Neuem zu einem Vorgang -----------------------------------------------------------------------------


def vorgang_abo_senden(bezug: Any, nutzlast: Mapping[str, Any], schluessel: str) -> None:
    abo, paper = bezug
    vorgang_abo.bestaetigung_senden(abo, paper, idempotency_key=schluessel)


# --- Beschluss-Tracking (Laden und Versenden in ``decision_tracking``: nur dort sind Session-Beschlüsse lesbar) -----


def beschluss_abo_senden(subscription: Any, nutzlast: Mapping[str, Any], schluessel: str) -> None:
    decision_tracking.bestaetigung_senden(subscription, idempotency_key=schluessel)


def beschluss_stand_senden(item: Any, nutzlast: Mapping[str, Any], schluessel: str) -> None:
    decision_tracking.abonnenten_benachrichtigen(
        item, status_changed=nutzlast.get("status_changed") is True, idempotency_key=schluessel
    )


#: Ereignistyp → Regel
REGELN: Final[Mapping[str, Regel]] = {
    "portal.question.submitted": Regel(eingereicht_laden, eingereicht_senden),
    "portal.question.verified": Regel(bestaetigt_laden, bestaetigt_senden),
    "portal.question.answered": Regel(beantwortet_laden, beantwortet_senden),
    "portal.question.published": Regel(freigeschaltet_laden, freigeschaltet_senden),
    "portal.question.answer_published": Regel(antwort_freigeschaltet_laden, antwort_freigeschaltet_senden),
    "portal.question.reminder_requested": Regel(erinnerung_laden, erinnerung_senden),
    "portal.subscriber.confirmation_requested": Regel(abo_laden, abo_senden),
    "portal.paper_subscription.confirmation_requested": Regel(vorgang_abo.bestaetigung_laden, vorgang_abo_senden),
    "portal.decision_subscription.confirmation_requested": Regel(
        decision_tracking.bestaetigung_laden, beschluss_abo_senden
    ),
    "portal.decision.implementation_changed": Regel(decision_tracking.beschluss_laden, beschluss_stand_senden),
}
TYPES: Final = tuple(REGELN)


@task(queue_name="mail")
def benachrichtigung_versenden(typ: str, ereignis: str, nutzlast: dict[str, Any], ausloeser: str) -> bool:
    """Auftrag je Ereignis: Bezug frisch laden und die Mails versenden (``apps.common.mail.ereignisse.ausfuehren``)."""
    return ereignisse.ausfuehren(NAME, REGELN, typ, ereignis, nutzlast, ausloeser)


def benachrichtigung_handler(events: list[Event], delivery: Delivery) -> None:
    """Handler des Abonnements: je Ereignis ein Auftrag, im Schatten nur der Vergleich (idempotent)."""
    ereignisse.einreihen(NAME, events, REGELN, benachrichtigung_versenden)
