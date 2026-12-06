# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rückmeldung an die einreichende Fraktion anstoßen (Issues #40, #316; aus Work hierher seit #1590).

Änderungen in Session an eingereichten Anträgen, ihren Vorlagen, Stationen, TOPs und Sitzungen melden die Antrags-ID
als Hinweis ``session.application.feedback_changed`` (``hub.hinweise``), synchron im selben Request wie bisher die
Signale in Work. mandari Work empfängt den Hinweis und holt den Stand nach dem Commit über die Abfrage
``session.application.feedback``. Session kennt dafür Work nicht; welche Felder den Stand ändern können, weiß nur
Session.
"""

from collections.abc import Iterable
from typing import Any

from django.db.models.signals import post_delete, post_save, pre_delete, pre_save

from hub import hinweise

from .visibility import SICHTBARKEITSFELD

#: Hinweis an Work: Der Rückmeldestand des Antrags ``application`` kann sich geändert haben
FEEDBACK_CHANGED = "session.application.feedback_changed"


def schedule_sync(application_id: Any) -> None:
    """Hinweis für einen Antrag melden (Work führt seinen Stand nach dem Commit nach)."""
    if application_id is None:
        return
    hinweise.melden(FEEDBACK_CHANGED, application=str(application_id))


def application_pre_save(sender: Any, instance: Any, **kwargs: Any) -> None:
    """Alten Antragsstatus merken, damit post_save nur echte Wechsel meldet (Issue #40)."""
    if instance.pk:
        instance._previous_status = sender.objects.filter(pk=instance.pk).values_list("status", flat=True).first()
    else:
        instance._previous_status = None


# =============================================================================
# Rückmeldung der Verwaltung (Issues #40, #316)
# =============================================================================
#
# Jede Änderung in Session, die den Rückmeldestand eines eingereichten Antrags betreffen kann, meldet
# die Antrags-ID als Hinweis ``session.application.feedback_changed``. Work führt den Stand nach dem Commit nach
# (``apps.work.motions.administration_feedback.schedule_sync``), idempotent.

MEETING_FIELDS = (SICHTBARKEITSFELD, "start", "cancelled", "organization_id", "name")
AGENDA_ITEM_FIELDS = (SICHTBARKEITSFELD, "vote_result", "resolution_number", "is_withdrawn", "meeting_id", "paper_id")
CONSULTATION_FIELDS = ("meeting_id", "agenda_item_id", "result", "role", "authoritative", "organization_id", "paper_id")
PAPER_FIELDS = (SICHTBARKEITSFELD, "status", "reference", "source_application_id")


def _changed(instance: Any, fields: tuple[str, ...], created: bool = False) -> bool:
    """Wurde eines der Felder geändert? Ohne bekannten Altzustand (Audit-Receiver) gilt: ja."""
    if created:
        return True
    old = getattr(instance, "_audit_old", None)
    if old is None:
        return True
    return any(getattr(old, field) != getattr(instance, field) for field in fields)


def _schedule_for_papers(paper_ids: Iterable[Any]) -> None:
    from .models import SessionApplication

    ids = {paper_id for paper_id in paper_ids if paper_id}
    if not ids:
        return
    # Nur Anträge, die mit einem Dokument in Work verknüpft sind, lösen überhaupt etwas aus
    applications = SessionApplication.objects.filter(created_papers__in=ids, work_motion__isnull=False).values_list(
        "pk", flat=True
    )
    for application_id in set(applications):
        schedule_sync(application_id)


def application_post_save(sender: Any, instance: Any, created: bool, **kwargs: Any) -> None:
    """Statuswechsel der Verwaltung ins verknüpfte Work-Dokument spiegeln."""
    if created or kwargs.get("raw"):
        return
    previous = getattr(instance, "_previous_status", None)
    if previous == instance.status:
        return
    schedule_sync(instance.pk)


def paper_post_save(sender: Any, instance: Any, created: bool, **kwargs: Any) -> None:
    """Vorlage aus einem Antrag: Nummer, Veröffentlichung oder Status geändert."""
    if kwargs.get("raw") or not instance.source_application_id:
        return
    if _changed(instance, PAPER_FIELDS, created):
        schedule_sync(instance.source_application_id)


def paper_post_delete(sender: Any, instance: Any, **kwargs: Any) -> None:
    if instance.source_application_id:
        schedule_sync(instance.source_application_id)


def consultation_post_save(sender: Any, instance: Any, created: bool, **kwargs: Any) -> None:
    """Station der Beratungsfolge angelegt, terminiert, verschoben oder mit Ergebnis."""
    if kwargs.get("raw"):
        return
    if _changed(instance, CONSULTATION_FIELDS, created):
        _schedule_for_papers([instance.paper_id])


def consultation_post_delete(sender: Any, instance: Any, **kwargs: Any) -> None:
    _schedule_for_papers([instance.paper_id])


def agenda_item_post_save(sender: Any, instance: Any, created: bool, **kwargs: Any) -> None:
    """TOP mit Vorlage: Ergebnis, Beschlussnummer, Ö/NÖ oder Absetzung geändert."""
    if kwargs.get("raw") or not _changed(instance, AGENDA_ITEM_FIELDS, created):
        return
    from .models import SessionConsultation

    paper_ids = {instance.paper_id}
    paper_ids.update(SessionConsultation.objects.filter(agenda_item=instance).values_list("paper_id", flat=True))
    _schedule_for_papers(paper_ids)


def agenda_item_post_delete(sender: Any, instance: Any, **kwargs: Any) -> None:
    _schedule_for_papers([instance.paper_id])


def meeting_post_save(sender: Any, instance: Any, created: bool, **kwargs: Any) -> None:
    """Sitzung verlegt, abgesagt oder Ö/NÖ geändert: alle Stationen und TOPs dieser Sitzung."""
    if created or kwargs.get("raw") or not _changed(instance, MEETING_FIELDS):
        return
    _schedule_for_papers(_meeting_paper_ids(instance))


def meeting_pre_delete(sender: Any, instance: Any, **kwargs: Any) -> None:
    _schedule_for_papers(_meeting_paper_ids(instance))


def _meeting_paper_ids(meeting: Any) -> set[Any]:
    from .models import SessionAgendaItem, SessionConsultation

    paper_ids = set(SessionConsultation.objects.filter(meeting=meeting).values_list("paper_id", flat=True))
    paper_ids.update(
        SessionAgendaItem.objects.filter(meeting=meeting, paper__isnull=False).values_list("paper_id", flat=True)
    )
    return paper_ids


def register() -> None:
    from .models import (
        SessionAgendaItem,
        SessionApplication,
        SessionConsultation,
        SessionMeeting,
        SessionPaper,
    )

    # dispatch_uid wie bisher in Work
    pre_save.connect(application_pre_save, sender=SessionApplication, dispatch_uid="motions_ris_application_pre")
    post_save.connect(application_post_save, sender=SessionApplication, dispatch_uid="motions_ris_application_post")
    post_save.connect(paper_post_save, sender=SessionPaper, dispatch_uid="motions_ris_paper_post")
    post_delete.connect(paper_post_delete, sender=SessionPaper, dispatch_uid="motions_ris_paper_delete")
    post_save.connect(consultation_post_save, sender=SessionConsultation, dispatch_uid="motions_ris_consultation_post")
    post_delete.connect(
        consultation_post_delete, sender=SessionConsultation, dispatch_uid="motions_ris_consultation_delete"
    )
    post_save.connect(agenda_item_post_save, sender=SessionAgendaItem, dispatch_uid="motions_ris_agenda_item_post")
    post_delete.connect(
        agenda_item_post_delete, sender=SessionAgendaItem, dispatch_uid="motions_ris_agenda_item_delete"
    )
    post_save.connect(meeting_post_save, sender=SessionMeeting, dispatch_uid="motions_ris_meeting_post")
    pre_delete.connect(meeting_pre_delete, sender=SessionMeeting, dispatch_uid="motions_ris_meeting_delete")
