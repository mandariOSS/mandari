# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einladungen in den Sitzungsdienst: Versand im gemeinsamen Mail-Layout und
erneutes Senden mit verlängerter Gültigkeit (Issue #239).

Session-Mandanten haben kein eigenes SMTP; die Mail geht über den
mandari-Standardversand (Konfiguration aus den Site-Einstellungen). Der
Absendername nennt den Mandanten, die Absenderadresse bleibt die der Plattform.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from email.utils import parseaddr

from django.conf import settings as django_settings
from django.urls import reverse
from django.utils import timezone

from apps.common import mail
from apps.common.email import get_from_email
from apps.session.models import SessionInvitation, SessionUser

logger = logging.getLogger(__name__)

INVITATION_VALID_DAYS = 7
TEMPLATE = "emails/session/user_invitation"


def accept_url(invitation: SessionInvitation) -> str:
    """Annahme-Link; ohne frisch erzeugtes Token (etwa beim erneuten Senden) mit neuem Token."""
    base_url = str(getattr(django_settings, "SITE_URL", "https://mandari.de")).rstrip("/")
    return f"{base_url}{reverse('session:invitation_accept', kwargs={'token': invitation.token_for_link()})}"


def sender_for(tenant_name: str) -> str:
    """Absender „<Mandant> über mandari <adresse>“; die Adresse bleibt die der Plattform."""
    name, address = parseaddr(get_from_email())
    anzeigename = f"{tenant_name} über mandari".replace('"', "").strip()
    return f'"{anzeigename}" <{address}>' if address else get_from_email()


def open_invitation(token: object, *, fresh: bool = False, lock: bool = False) -> SessionInvitation | None:
    """
    Gültige Einladung zum Token oder ``None`` (Annahme, Befehl ``session.invitation.accept``).

    Eine Einladung gilt nur, solange der Zugang der einladenden Person besteht: Mit deren Deaktivierung enden auch die
    Rollen, die sie weitergegeben hat. Einladungen der Mandanteneinrichtung haben keine einladende Person.

    - ``fresh``: Zugang der einladenden Person und Einladung frisch aus der Datenbank, die Einladung noch einmal über
      das Token gesucht. Ein inzwischen ersetzter Link (erneut gesendet) gilt dann nicht mehr. So prüft die Seite vor
      dem Anlegen eines Kontos, damit für eine ungültige Einladung kein Konto entsteht.
    - ``lock`` (nur in einer Transaktion, für die Annahme selbst): dasselbe unter Zeilensperre. Wird die einladende
      Person im selben Moment deaktiviert, wartet die eine Seite auf die andere. Die Deaktivierung ändert die Zeile
      der Person und löscht danach deren offene Einladungen; gesperrt wird hier in derselben Reihenfolge, erst die
      Person, dann die Einladung. Die Person bekommt die schwächere Sperre (``no_key``): Sie hält Änderungen an der
      Zeile auf, nicht aber Einträge, die auf die Person verweisen. Ihre eigenen protokollierten Aktionen laufen so
      weiter und verklemmen nicht mit der Annahme, die danach selbst ins Protokoll schreibt.
    """
    invitation = SessionInvitation.find_by_token(
        token, SessionInvitation.objects.select_related("tenant", "invited_by__user")
    )
    if invitation is None or not invitation.is_valid:
        return None
    if fresh or lock:
        if invitation.invited_by_id:
            people = SessionUser.objects.all()
            if lock:
                people = people.select_for_update(of=("self",), no_key=True)
            inviter = people.select_related("user").filter(pk=invitation.invited_by_id).first()
            if inviter is None:
                return None
            invitation.invited_by = inviter
        candidates = SessionInvitation.objects.all()
        if lock:
            candidates = candidates.select_for_update()
        current = SessionInvitation.find_by_token(token, candidates.filter(accepted_at__isnull=True))
        if current is None or current.pk != invitation.pk:
            # Inzwischen angenommen, mit der Deaktivierung zurückgezogen oder mit neuem Link erneut gesendet
            return None
    inviter = invitation.invited_by if invitation.invited_by_id else None
    if inviter is not None and not (inviter.is_active and inviter.user.is_active):
        return None
    return invitation


def send_user_invitation(invitation: SessionInvitation) -> bool:
    """Einladungsmail versenden; ``False`` bei Versandfehler (wird protokolliert)."""
    inviter = invitation.invited_by
    inviter_name = ""
    if inviter is not None:
        inviter_name = inviter.user.get_display_name() if getattr(inviter, "user", None) else str(inviter)
    context = {
        "tenant": invitation.tenant,
        "invitation": invitation,
        "inviter_name": inviter_name,
        "role_names": [role.name for role in invitation.roles.all()],
        "accept_url": accept_url(invitation),
    }
    try:
        return mail.send_template(
            kind="session.zugang",
            subject=f"Einladung zum Sitzungsdienst {invitation.tenant.name}",
            template_name=TEMPLATE,
            context=context,
            to=[invitation.email],
            from_email=sender_for(invitation.tenant.name),
            fail_silently=False,
        )
    except Exception:
        logger.exception("Einladungs-E-Mail an %s konnte nicht versendet werden.", invitation.email)
        return False


def resend_user_invitation(
    invitation: SessionInvitation,
    *,
    invited_by: SessionUser | None = None,
    valid_days: int = INVITATION_VALID_DAYS,
) -> bool:
    """
    Offene Einladung mit neuem Link erneut senden; die Gültigkeit läuft ab jetzt neu.

    Gespeichert ist nur der Hash des bisherigen Tokens; der Link der ersten Mail wird damit ungültig.
    ``invited_by`` ist die Person, die erneut sendet: Sie gilt danach als einladende Person. Eine Einladung gilt
    nur, solange der Zugang der einladenden Person besteht – ohne den Wechsel bliebe der neue Link einer
    Einladung, deren ursprünglich einladende Person inzwischen gesperrt ist, ungültig.
    """
    update_fields = ["expires_at", "token"]
    if invited_by is not None:
        invitation.invited_by = invited_by
        update_fields.append("invited_by")
    invitation.expires_at = timezone.now() + timedelta(days=valid_days)
    invitation.issue_token()
    invitation.save(update_fields=update_fields)
    return send_user_invitation(invitation)
