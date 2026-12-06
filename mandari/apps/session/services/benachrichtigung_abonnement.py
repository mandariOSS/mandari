# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abonnement ``session.benachrichtigung`` (Issue #529): Mails des Vorlagen-Freigabelaufs als Auftrag im Worker.

Die Regeln (``REGELN``) lesen den Stand beim Versand: Eine gelöschte Vorlage löst nichts mehr aus, ebenso eine
vorgelegte, die schon nicht mehr in der Prüfung ist. Empfänger, Titel und Anmerkung bestimmt ``paper_mail`` wie ohne
Abonnement, mit Zugang und Rechten zum Zeitpunkt des Versands; nichtöffentliche Vorlagen gehen also nur an Personen,
die sie dann noch sehen dürfen. Ablauf, Schatten und Idempotenz: ``apps.common.mail.ereignisse``; Schalter und
Ereignisse: ``benachrichtigung``.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Final

from django.tasks import task

from apps.common.mail import ereignisse
from apps.common.mail.ereignisse import Regel

from . import benachrichtigung

if TYPE_CHECKING:
    from apps.events.models import Event
    from apps.events.registry import Delivery

logger = logging.getLogger(__name__)

NAME: Final = benachrichtigung.NAME
BATCH: Final = 100
QUEUE: Final = "default"


def _vorlage(nutzlast: Mapping[str, Any]) -> Any:
    from apps.session.models import SessionPaper

    return (
        SessionPaper.objects.select_related("tenant", "created_by__user")
        .filter(pk=str(nutzlast.get("paper") or ""))
        .first()
    )


def _person(paper: Any, ausloeser: str) -> Any:
    """
    Zugang des Auslösers im Mandanten der Vorlage (``user:<uuid>``), sonst ``None`` (niemand ausgenommen). Bei
    ``session.paper.submitted`` ist das die vorlegende Person (``paper_mail.vorgelegt``).
    """
    from apps.session.models import SessionUser

    if not ausloeser.startswith("user:"):
        return None
    return (
        SessionUser.objects.select_related("user")
        .filter(user_id=ausloeser.removeprefix("user:"), tenant_id=paper.tenant_id)
        .first()
    )


def vorgelegt_laden(nutzlast: Mapping[str, Any], ausloeser: str) -> Any:
    """``session.paper.submitted``: nur solange die Vorlage in der Prüfung ist."""
    paper = _vorlage(nutzlast)
    if paper is None or paper.status != "review":
        return None
    return paper, _person(paper, ausloeser)


def vorgelegt_senden(bezug: Any, nutzlast: Mapping[str, Any], schluessel: str) -> None:
    from .paper_mail import notify_approvers

    paper, person = bezug
    notify_approvers(paper.tenant, paper, person, idempotency_key=f"{schluessel}:freigabe")


def zurueckgewiesen_laden(nutzlast: Mapping[str, Any], ausloeser: str) -> Any:
    """
    ``session.paper.rejected``: Anmerkung und Stelle von der Mitzeichnungsstation, sonst von der Vorlage. Ist die
    Station inzwischen gelöscht (erneut vorgelegt, die Kette neu aufgebaut), gilt die Anmerkung an der Vorlage und das
    Amt aus dem Ereignis; die Mail entfällt nicht. Ob die Anmerkung an der Vorlage noch zu dieser Zurückweisung gehört,
    prüft der Versand (:func:`zurueckgewiesen_senden`); das vierte Feld sagt, dass sie von der Vorlage kommt.
    """
    from apps.session.models import SessionCosignature, SessionOrganization

    paper = _vorlage(nutzlast)
    if paper is None:
        return None
    if creator := paper.created_by:
        ereignisse.lesbar(creator.user.email)
    if not nutzlast.get("cosignature"):
        return paper, str(paper.rejection_note or ""), "", True
    station = (
        SessionCosignature.objects.select_related("department")
        .filter(pk=str(nutzlast["cosignature"]), paper=paper)
        .first()
    )
    if station is not None:
        return paper, str(station.comment or ""), station.department.name, False
    amt = SessionOrganization.objects.filter(pk=str(nutzlast.get("department") or ""), tenant_id=paper.tenant_id)
    return paper, str(paper.rejection_note or ""), str(amt.values_list("name", flat=True).first() or ""), True


def spaeter_zurueckgewiesen(paper: Any, ereignis: str) -> bool:
    """
    Ist die Vorlage nach dem Ereignis ``ereignis`` (Kennung) erneut zurückgewiesen worden? Dann gehört die Anmerkung an
    der Vorlage (``rejection_note``) zur späteren Zurückweisung. Eine Zurückweisung setzt die vorige voraus (die
    Vorlage wird dazwischen erneut vorgelegt), ihr Ereignis steht deshalb weiter hinten im Journal.
    """
    from apps.events.models import Event

    try:
        kennung = uuid.UUID(str(ereignis))
    except ValueError:
        return False
    eigenes = Event.objects.filter(event_id=kennung).values_list("pk", flat=True).first()
    if eigenes is None:
        return False
    return Event.objects.filter(
        type=benachrichtigung.ZURUECKGEWIESEN, aggregate_type="Paper", aggregate_id=paper.pk, pk__gt=eigenes
    ).exists()


def zurueckgewiesen_senden(bezug: Any, nutzlast: Mapping[str, Any], schluessel: str) -> None:
    from .paper_mail import notify_creator_rejected

    paper, anmerkung, stelle, von_der_vorlage = bezug
    if von_der_vorlage and anmerkung and spaeter_zurueckgewiesen(paper, schluessel):
        # Nie die Anmerkung einer späteren Zurückweisung unter dieser Stelle: Die Mail geht ohne Anmerkung raus, die
        # spätere Zurückweisung hat ihre eigene Mail
        logger.info("%s: Anmerkung zu %s gehört zu einer späteren Zurückweisung, Mail ohne Anmerkung", NAME, paper.pk)
        anmerkung = ""
    notify_creator_rejected(paper.tenant, paper, anmerkung, stelle=stelle, idempotency_key=f"{schluessel}:ersteller")


#: Ereignistyp → Regel
REGELN: Final[Mapping[str, Regel]] = {
    "session.paper.submitted": Regel(vorgelegt_laden, vorgelegt_senden),
    "session.paper.rejected": Regel(zurueckgewiesen_laden, zurueckgewiesen_senden),
}
TYPES: Final = tuple(REGELN)


@task(queue_name="mail")
def benachrichtigung_versenden(typ: str, ereignis: str, nutzlast: dict[str, Any], ausloeser: str) -> bool:
    """Auftrag je Ereignis: Bezug frisch laden und die Mail versenden (``apps.common.mail.ereignisse.ausfuehren``)."""
    return ereignisse.ausfuehren(NAME, REGELN, typ, ereignis, nutzlast, ausloeser)


def benachrichtigung_handler(events: list[Event], delivery: Delivery) -> None:
    """Handler des Abonnements: je Ereignis ein Auftrag, im Schatten nur der Vergleich (idempotent)."""
    ereignisse.einreihen(NAME, events, REGELN, benachrichtigung_versenden)
