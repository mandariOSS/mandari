# SPDX-License-Identifier: AGPL-3.0-or-later
"""
E-Mails des Vorlagen-Freigabelaufs (Issue #33, #81, #222).

- Vorlage zur Freigabe vorgelegt: an alle Freigabeberechtigten des Mandanten und ihre Vertretungen mit Umfang
  „Benachrichtigungen“ (außer der vorlegenden Person).
- Zurückgewiesen (im Freigabelauf oder an einer Mitzeichnungsstation): an die erstellende Person und ihre Vertretung.

Nichtöffentliche Vorlagen gehen nur an Personen, die sie selbst sehen dürfen: Betreff und Titel stehen in der Mail.
Geprüft wird beim Versand, aus dem Abonnement also mit Zugang und Rechten zu diesem Zeitpunkt.
Die Befehle (``apps/session/befehle/vorlagen.py``, ``mitzeichnung.py``) rufen :func:`vorgelegt` bzw.
:func:`zurueckgewiesen`. Ohne Abonnement senden diese erst nach dem Festschreiben (``transaction.on_commit``), nie für
einen zurückgerollten Stand und nie unter der Sperre der Vorlage. Mit ``SESSION_NOTIFICATION_SUBSCRIPTION=aktiv``
melden sie nur ein Ereignis (``session.paper.submitted``, ``session.paper.rejected``); die Mail versendet dann das
Abonnement ``session.benachrichtigung`` im Worker (``benachrichtigung_abonnement``) mit denselben Funktionen. Dort
übergibt es einen Idempotenzschlüssel; ein Fehler beim Versand geht dann an den Auftrag, der wiederholt wird.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from django.conf import settings
from django.db import transaction
from django.urls import reverse

from apps.common.mail import ereignisse

from ..models import SessionPaper, SessionTenant, SessionUser
from ..permissions import role_permissions
from ..rechte.pruefung import Zugriff, zugriff_fuer
from ..rechte.rollen import rolle_mit_recht_q
from ..visibility import paper_visible
from . import benachrichtigung, delegation_service

logger = logging.getLogger(__name__)

KIND = "session.vorlage"


def _eigene_rechte(person: SessionUser) -> Zugriff:
    """Rechte aus den eigenen Rollen (ohne Vertretungen) samt Benennungen für Vertrauliches (Issue #774)."""
    return Zugriff(role_permissions(person), session_user=person)


def _deputy_emails(people: Iterable[SessionUser], paper: SessionPaper, *, streng: bool = False) -> set[str]:
    """
    Vertretungen mit Umfang „Benachrichtigungen“ erhalten Mails in Kopie (Issue #222).

    Nichtöffentliche Vorlagen nur an Vertretungen, die sie selbst sehen dürfen, vertrauliche nur an selbst benannte
    (Issue #774). ``streng`` (aus dem Abonnement): Eine
    gerade nicht lesbare Adresse (Tresor) wiederholt den Auftrag, statt die Person still auszulassen.
    """
    emails = set()
    for deputy, _principal in delegation_service.notification_deputies(list(people)):
        if paper_visible(_eigene_rechte(deputy), paper):
            if streng:
                ereignisse.lesbar(deputy.user.email)
            if deputy.user.email:
                emails.add(deputy.user.email)
    return emails


def _darf_lesen(person: SessionUser, paper: SessionPaper) -> bool:
    """
    Aktiver Zugang (in Session und als Konto), und die Person darf die Vorlage sehen: mit ihrem vollen Zugriff wie in
    der Anwendung, also auch über Vertretungen und Zuweisungen mit Geltungsbereich (``zugriff_fuer``).
    """
    return bool(person.is_active and person.user.is_active) and paper_visible(zugriff_fuer(person), paper)


def _absolute_url(path: str) -> str:
    base_url = str(getattr(settings, "SITE_URL", "https://mandari.de")).rstrip("/")
    return f"{base_url}{path}"


def _detail_url(tenant: SessionTenant, paper: SessionPaper) -> str:
    return _absolute_url(reverse("session:paper_detail", kwargs={"tenant_slug": tenant.slug, "paper_id": paper.id}))


def _send(
    subject: str, body: str, recipients: list[str], paper: SessionPaper, was: str, idempotency_key: str | None
) -> None:
    from apps.common import mail

    try:
        mail.send(
            kind=KIND,
            subject=subject,
            body=body,
            to=recipients,
            idempotency_key=idempotency_key,
            fail_silently=False,
        )
    except Exception:
        if idempotency_key is not None:  # aus dem Abonnement: Der Auftrag wird wiederholt, statt die Mail zu verlieren
            raise
        logger.exception("%s für %s konnte nicht versendet werden.", was, paper.pk)


def vorgelegt(tenant: SessionTenant, paper: SessionPaper, actor: SessionUser | None) -> None:
    """
    Vorlage zur Freigabe vorgelegt: Ereignis melden, ohne Abonnement nach dem Festschreiben selbst benachrichtigen. Die
    vorlegende Person (``actor``) steht als Auslöser in der Hülle (``actor_ref``), auch ohne Anfrage: Sie erhält keine
    eigene Bitte um Freigabe. Die Nutzlast nennt keine Person.
    """
    ausloeser = f"user:{actor.user_id}" if actor is not None else None
    if benachrichtigung.melden(benachrichtigung.VORGELEGT, paper, actor_ref=ausloeser):
        return
    transaction.on_commit(lambda: notify_approvers(tenant, paper, actor), robust=True)


def zurueckgewiesen(tenant: SessionTenant, paper: SessionPaper, comment: str, *, station: Any = None) -> None:
    """
    Vorlage zurückgewiesen (Freigabelauf oder Mitzeichnungsstation ``station``): Ereignis melden, ohne Abonnement nach
    dem Festschreiben selbst benachrichtigen. Die Anmerkung liest das Abonnement an der Station, sonst an der Vorlage
    (``rejection_note``, auch bei einer Station gesetzt), nie aus dem Ereignis.
    """
    stelle_ids = {"cosignature": station.pk, "department": station.department_id} if station is not None else {}
    if benachrichtigung.melden(benachrichtigung.ZURUECKGEWIESEN, paper, **stelle_ids):
        return
    stelle = station.department.name if station is not None else ""
    transaction.on_commit(lambda: notify_creator_rejected(tenant, paper, comment, stelle=stelle), robust=True)


def notify_creator_rejected(
    tenant: SessionTenant, paper: SessionPaper, comment: str, *, stelle: str = "", idempotency_key: str | None = None
) -> None:
    """
    Zurückweisung an die erstellende Person melden, ihre Vertretung in Kopie (Issue #33, #222).

    Gilt für die Zurückweisung im Freigabelauf und für die einer Mitzeichnungsstation (``stelle``:
    zurückweisendes Amt) – in beiden Fällen ist die Vorlage danach wieder im Entwurf. Die erstellende Person nur mit
    aktivem Zugang und solange sie die Vorlage sehen darf (Titel und Anmerkung stehen in der Mail).
    """
    creator = paper.created_by
    streng = idempotency_key is not None
    selbst = creator is not None and _darf_lesen(creator, paper)
    if creator and selbst and streng:
        ereignisse.lesbar(creator.user.email)
    recipients = sorted(
        ({creator.user.email} if creator and selbst and creator.user.email else set())
        | (_deputy_emails([creator], paper, streng=streng) if creator else set())
    )
    if not recipients:
        return
    wo = f"in der Mitzeichnung ({stelle})" if stelle else "in der Prüfung"
    body = (
        f"Guten Tag,\n\n"
        f"die Vorlage {paper.display_reference} „{paper.name}“ wurde {wo} zurückgewiesen.\n\n"
        + (f"Anmerkung: {comment}\n\n" if comment else "")
        + f"Zur Vorlage: {_detail_url(tenant, paper)}\n\n"
        f"Mit freundlichen Grüßen\n{tenant.name}"
    )
    _send(
        f"Vorlage zurückgewiesen: {paper.display_reference}",
        body,
        recipients,
        paper,
        "Zurückweisungs-Benachrichtigung",
        idempotency_key,
    )


def approver_emails(
    tenant: SessionTenant, paper: SessionPaper, actor: SessionUser | None, *, streng: bool = False
) -> list[str]:
    """
    E-Mails aller Freigabeberechtigten des Mandanten und ihrer Vertretungen (Issue #222), ohne die handelnde Person.

    Nichtöffentliche Vorlagen nur an Freigabeberechtigte, die sie selbst sehen dürfen – Betreff und Titel stehen in
    der Mail. ``streng`` wie bei ``_deputy_emails``.
    """
    approvers = [
        su
        for su in SessionUser.objects.filter(tenant=tenant, is_active=True, user__is_active=True)
        .filter(rolle_mit_recht_q("vorlage.freigeben"))
        .select_related("user")
        .prefetch_related("roles")
        .distinct()
        if paper_visible(_eigene_rechte(su), paper)
    ]
    if streng:
        ereignisse.lesbar(*(su.user.email for su in approvers))
    emails = {su.user.email for su in approvers if su.user.email} | _deputy_emails(approvers, paper, streng=streng)
    own: Any = actor.user.email if actor is not None else None
    return sorted(emails - {own})


def notify_approvers(
    tenant: SessionTenant, paper: SessionPaper, actor: SessionUser | None, *, idempotency_key: str | None = None
) -> None:
    """Vorlage zur Freigabe vorgelegt: Freigabeberechtigte und ihre Vertretungen benachrichtigen."""
    recipients = approver_emails(tenant, paper, actor, streng=idempotency_key is not None)
    if not recipients:
        return
    body = (
        f"Guten Tag,\n\n"
        f"die Vorlage {paper.display_reference} „{paper.name}“ wurde zur Freigabe vorgelegt.\n\n"
        f"Zur Vorlage: {_detail_url(tenant, paper)}\n\n"
        f"Mit freundlichen Grüßen\n{tenant.name}"
    )
    _send(
        f"Vorlage zur Freigabe: {paper.display_reference}",
        body,
        recipients,
        paper,
        "Freigabe-Benachrichtigung",
        idempotency_key,
    )
