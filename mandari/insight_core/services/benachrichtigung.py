# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mails des Bürgerportals aus Ereignissen melden (Issue #529, Ablauf in ``apps.common.mail.ereignisse``).

Ereignisse (Nutzlast nur Kennungen, nie Name, Adresse oder Text der Bürgerinnen und Bürger):

- Ratsfragen (``question_service``): ``portal.question.submitted`` (Bitte um Bestätigung an die fragende Person),
  ``.verified`` und ``.answered`` (Hinweis an die Moderation), ``.published`` (an Ratsmitglied und fragende Person),
  ``.answer_published`` (an die fragende Person), ``.reminder_requested`` (Erinnerung aus dem Admin an das
  Ratsmitglied).
- Insight-Abo (``abos``): ``portal.subscriber.confirmation_requested`` (Bitte um Bestätigung).
- E-Mail bei Neuem zu einem Vorgang (``vorgang_abo``): ``portal.paper_subscription.confirmation_requested`` (Bitte um
  Bestätigung). Die Neuigkeiten selbst versendet ein Zeitplan.
- Beschluss-Tracking (``decision_tracking``): ``portal.decision_subscription.confirmation_requested`` (Bitte um
  Bestätigung) und ``portal.decision.implementation_changed`` (neuer Umsetzungsstand an alle bestätigten Abos).

Die Mails versendet das Abonnement ``insight.benachrichtigung`` (``benachrichtigung_abonnement``); Adressen liest
erst der Auftrag aus dem (bei Abos verschlüsselten) Speicher. Schalter ``INSIGHT_NOTIFICATION_SUBSCRIPTION``
(``aus``, ``schatten``, ``aktiv``; Standard ``aus``).

Ratsfragen, Insight-Abos und Vorgangs-Abos gehören zur Kommune (``source:<Quelle>``, ``body_id``), Beschlüsse zum Session-Mandanten,
der sie veröffentlicht (``session:<Mandant>``). Das Kontaktformular hat keinen Mandanten: Seine Mails gehen mit dem
Schalter als Auftrag ohne Ereignis aus der Anfrage (``kontakt``).
"""

from __future__ import annotations

from typing import Any, Final

from django.conf import settings

from apps.common.mail import ereignisse
from apps.events import tenant_ref

NAME: Final = "insight.benachrichtigung"

FRAGE_EINGEREICHT: Final = "portal.question.submitted"
FRAGE_BESTAETIGT: Final = "portal.question.verified"
FRAGE_FREIGESCHALTET: Final = "portal.question.published"
ANTWORT_EINGEREICHT: Final = "portal.question.answered"
ANTWORT_FREIGESCHALTET: Final = "portal.question.answer_published"
ERINNERUNG: Final = "portal.question.reminder_requested"
ABO_BESTAETIGUNG: Final = "portal.subscriber.confirmation_requested"
VORGANG_ABO_BESTAETIGUNG: Final = "portal.paper_subscription.confirmation_requested"
BESCHLUSS_ABO_BESTAETIGUNG: Final = "portal.decision_subscription.confirmation_requested"
BESCHLUSS_STAND: Final = "portal.decision.implementation_changed"


def schalter() -> str:
    return ereignisse.modus(getattr(settings, "INSIGHT_NOTIFICATION_SUBSCRIPTION", "aus"))


def _quelle(body_id: Any) -> Any:
    """Quelle der Kommune (``tenant_ref`` ``source:``); ``None``, wenn sie fehlt."""
    from ..models import OParlBody

    if body_id is None:
        return None
    return OParlBody.objects.filter(pk=body_id).values_list("source_id", flat=True).first()


def _zur_kommune(typ: str, aggregate: tuple[str, Any], body_id: Any, payload: dict[str, Any]) -> bool:
    stand = schalter()
    if stand == "aus":
        return False
    source_id = _quelle(body_id)
    if source_id is None:  # ohne Quelle kein gültiger Mandant: wie bisher aus der Anfrage
        return False
    return ereignisse.melden(
        NAME, stand, typ, aggregate=aggregate, tenant=tenant_ref("source", source_id), payload=payload, body_id=body_id
    )


def frage(typ: str, question: Any, **payload: Any) -> bool:
    """Ereignis zu einer Ratsfrage; ``True``, wenn das Abonnement die Mails versendet."""
    return _zur_kommune(typ, ("PublicQuestion", question.pk), question.body_id, {"question": question.pk, **payload})


def abonnent(typ: str, subscriber: Any) -> bool:
    """Ereignis zu einem Insight-Abo; ``True``, wenn das Abonnement die Mail versendet."""
    return _zur_kommune(typ, ("InsightSubscriber", subscriber.pk), subscriber.body_id, {"subscriber": subscriber.pk})


def vorgang_abo(typ: str, abo: Any, body_id: Any) -> bool:
    """Ereignis zu einem Vorgangs-Abo; ``True``, wenn das Abonnement die Mail versendet."""
    return _zur_kommune(typ, ("VorgangAbo", abo.pk), body_id, {"paper_subscription": abo.pk})


def beschluss_abo(typ: str, subscription: Any) -> bool:
    """Ereignis zu einem Beschluss-Abo (Mandant des Beschlusses); ``True``, wenn das Abonnement versendet."""
    stand = schalter()
    if stand == "aus":
        return False
    return ereignisse.melden(
        NAME,
        stand,
        typ,
        aggregate=("DecisionSubscription", subscription.pk),
        tenant=tenant_ref("session", subscription.agenda_item.meeting.tenant_id),
        payload={"decision_subscription": subscription.pk},
    )


def beschluss(typ: str, item: Any, **payload: Any) -> bool:
    """Ereignis zu einem Beschluss (Tagesordnungspunkt in Session); ``True``, wenn das Abonnement versendet."""
    stand = schalter()
    if stand == "aus":
        return False
    return ereignisse.melden(
        NAME,
        stand,
        typ,
        aggregate=("AgendaItem", item.pk),
        tenant=tenant_ref("session", item.meeting.tenant_id),
        payload={"agenda_item": item.pk, **payload},
    )
