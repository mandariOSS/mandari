# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Signale der Dokumente.

Freigaben: Persönliche Freigaben (MotionShare scope=user) und Ordner-Freigaben
(FolderGuestShare) hängen am User, nicht an der Mitgliedschaft. Wird eine
Mitgliedschaft entfernt, müssen die Freigaben dieser Organisation mit
verschwinden – sonst wären sie sofort wieder wirksam, sobald derselbe
Account später erneut (z. B. als Gast) aufgenommen wird.

Rückmeldung der Verwaltung: Änderungen in Session an eingereichten Anträgen,
ihren Vorlagen, Stationen, TOPs und Sitzungen meldet Session als Hinweis
``session.application.feedback_changed`` (``apps/session/rueckmeldung_hinweise.py``); Work führt
daraufhin das Dokument nach (Issues #40, #316, #1590; siehe administration_feedback).
"""

from typing import Any

from django.db.models.signals import post_delete

from hub.hinweise import Hinweis


def membership_post_delete(sender: Any, instance: Any, **kwargs: Any) -> None:
    """post_delete(Membership): Freigaben des Users in dieser Organisation entfernen."""
    from .models import FolderGuestShare, MotionShare

    MotionShare.objects.filter(
        scope="user", user_id=instance.user_id, motion__organization_id=instance.organization_id
    ).delete()
    FolderGuestShare.objects.filter(user_id=instance.user_id, folder__organization_id=instance.organization_id).delete()


#: Hinweis von Session: Der Rückmeldestand eines eingereichten Antrags kann sich geändert haben (Issue #1590)
FEEDBACK_CHANGED = "session.application.feedback_changed"


def feedback_changed(hinweis: Hinweis) -> None:
    """Rückmeldung nach dem Commit der Session-Transaktion nachführen (``administration_feedback.schedule_sync``)."""
    from .administration_feedback import schedule_sync

    schedule_sync(hinweis.daten.get("application"))


def register() -> None:
    from apps.tenants.models import Membership
    from hub import hinweise

    post_delete.connect(membership_post_delete, sender=Membership, dispatch_uid="motions_membership_shares_cleanup")
    hinweise.empfangen(FEEDBACK_CHANGED, feedback_changed)
