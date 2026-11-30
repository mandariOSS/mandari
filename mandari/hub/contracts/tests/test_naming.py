# SPDX-License-Identifier: AGPL-3.0-or-later
"""Namensregeln für Ereignisse und Befehle (Issue #517)."""

from __future__ import annotations

import pytest

from hub.contracts.naming import COMMAND, EVENT, check_name, last_word

# Startumfang laut Ereigniskatalog und ADR Befehle: alle Namen müssen die Regeln erfüllen.
EREIGNISSE = [
    "ris.meeting.scheduled",
    "ris.meeting.changed",
    "ris.meeting.invited",
    "ris.agendaitem.changed",
    "ris.paper.created",
    "ris.paper.released",
    "ris.paper.changed",
    "ris.consultation.changed",
    "ris.file.changed",
    "ris.file.text_extracted",
    "ris.voting.recorded",
    "ris.resolution.adopted",
    "ris.resolution.implementation_changed",
    "ris.protocol.approved",
    "ris.protocol.published",
    "ris.object.depublished",
    "ris.source.published",
    "ris.broadcast.started",
    "ris.broadcast.agenda_item_started",
    "ris.broadcast.speaker_changed",
    "ris.broadcast.ended",
    "ris.broadcast.paused",
    "ris.broadcast.resumed",
    "ris.protocol.draft_proposed",
    "ris.protocol.draft_accepted",
    "ris.protocol.draft_rejected",
    "submission.received",
    "submission.status_changed",
    "attendance.response_recorded",
    "session.allowance.approved",
    "session.payment.exported",
    "work.document.status_changed",
    "work.factionmeeting.invited",
    "work.task.assigned",
    "core.membership.changed",
    "core.user.registered",
]
BEFEHLE = [
    "submission.submit",
    "submission.withdraw",
    "attendance.respond",
    "invitation.acknowledge",
    "session.minutes_draft.propose",
    "session.textblock.create",
    "session.textblock.update",
    "session.textblock.delete",
    "session.protocol_service.configure",
    "session.minutes_draft.accept",
    "session.minutes_draft.reject",
    "session.membership.create",
    "session.membership.update",
    "session.membership.end",
    "session.membership.replace",
    "session.organization.set_active",
    "session.legislativeterm.create",
    "session.legislativeterm.update",
    "session.legislativeterm.delete",
    "session.legislativeterm.start",
    "session.role.create",
    "session.role.update",
    "session.role.delete",
    "session.allowance_rate.save",
    "session.allowance_rate.delete",
    "session.sepa_debtor.save",
    "session.monthly_rate.create",
    "session.monthly_rate.update",
    "session.monthly_rate.delete",
    "session.monthly_rate.assign",
    "session.monthly_rate.unassign",
    "session.device.create",
    "session.device.issue",
    "session.device.return",
    "session.device.report_defect",
    "session.device.repair",
    "session.device.retire",
    "session.device_grant.create",
    "session.device_grant.approve",
    "session.device_grant.pay",
    "session.device_grant.cancel",
    "session.attendance.generate",
    "session.attendance.add",
    "session.attendance.remove",
    "session.attendance_disruption.create",
    "session.attendance_disruption.update",
    "session.attendance_disruption.end",
    "session.attendance_disruption.delete",
    "session.invitation.send",
    "session.invitation.remind",
    "session.invitation.acknowledge",
    "session.invitation.record_response",
    "session.invitation.post_letters",
    "session.application.process",
    "session.application.convert",
    "work.document.set_draft_mark",
    "work.template.create_from_document",
    "work.membership.assign_committees",
    "work.membership.assign_topics",
    "work.membership.assign_roles",
    "work.membership.update_permissions",
    "work.membership.deactivate",
    "work.membership.reactivate",
    "work.membership.remove",
    "work.membership.schedule_deletion",
    "work.membership.cancel_deletion",
    "work.organization.transfer_ownership",
    "work.membership.link_person",
    "work.membership.unlink_person",
    "work.membership.apply_committee_suggestions",
    "work.membership.update_sworn_in",
    "work.invitation.create",
    "work.invitation.resend",
    "work.invitation.cancel",
    "work.invitation.accept",
    "work.guest.invite",
    "work.guest.resend_access",
    "work.membership.approve_registration",
    "work.membership.reject_registration",
    "work.organization.configure_registration",
    "work.role.create",
    "work.role.update",
    "work.role.delete",
    "work.role.reset_to_default",
    "work.role.restore_defaults",
    "work.topic.create",
    "work.topic.update",
    "work.topic.delete",
    "session.reminder_settings.save",
    "session.two_factor_policy.save",
    "session.implementation_tracking.save",
    "session.portal_publication.save",
    "session.oparl_access.save",
    "session.oparl_license.save",
    "session.privacy_settings.save",
    "session.privacy_purge.run",
    "session.api_token.create",
    "session.api_token.revoke",
    "session.invitation.create",
    "session.invitation.resend",
    "session.invitation.withdraw",
    "session.invitation.accept",
    "session.user.assign_roles",
    "session.user.deactivate",
    "session.user.reactivate",
    "session.meeting.create",
    "session.meeting.update",
    "session.meeting.create_series",
    "session.meeting.apply_agenda_template",
    "session.agendaitem.create",
    "session.agendaitem.update",
    "session.agendaitem.withdraw",
    "session.agendaitem.restore",
    "session.agendaitem.delete",
    "session.agendaitem.move",
    "session.agendaitem.reorder",
    "session.attendance.update",
    "session.tenant.save_meeting_formats",
    "session.body.save_local_rules",
    "session.meeting.open",
    "session.meeting.close",
    "session.meeting.interrupt",
    "session.meeting.resume",
    "session.agendaitem.call",
    "session.agendaitem.call_next",
    "session.agendaitem.end",
    "session.agendaitem.defer",
    "session.agendaitem.open_vote",
    "session.agendaitem.cancel_vote",
    "session.agendaitem.close_vote",
    "session.attendance.change",
    "session.attendance_disruption.report",
    "session.attendance_disruption.resolve",
    # Fraktionssitzungen (Issue #1590)
    "work.factionmeeting.start",
    "work.factionmeeting.end",
    "work.factionmeeting.undo_start",
    "work.factionmeeting.cancel",
    "work.factionmeeting.change_status",
    "work.factionmeeting.delete",
    "work.factionmeeting.update",
    "work.factionmeeting.invite",
    "work.factionmeeting.acknowledge_agenda_change",
    "work.factionmeeting.remind_open",
    "work.factionmeeting.release_invitations",
    "work.factionmeeting.approve_protocol",
    "work.factionmeeting.confirm_attendance",
    "work.factionmeeting.import_ris_items",
    "work.factionattendance.respond",
    "work.factionattendance.check_in",
    "work.factionattendance.check_out",
    "work.factionattendance.change_participation",
    "work.factionattendance.add",
    "work.factionagendaitem.create",
    "work.factionagendaitem.update",
    "work.factionagendaitem.delete",
    "work.factionagendaitem.move",
    "work.factionagendaitem.propose",
    "work.factionagendaitem.accept",
    "work.factionagendaitem.reject",
    "work.factionagendaitem.link_motion",
    "work.factionagendaitem.unlink_motion",
    "work.factionagendaitem.link_paper",
    "work.factionagendaitem.unlink_paper",
    "work.factionagendaitem.add_link",
    "work.factionagendaitem.remove_link",
    "work.factionagendaitem.create_task",
    "work.factionagendaitemattachment.create",
    "work.factionagendaitemattachment.delete",
    "work.factionagendaitem.record_decision",
    "work.factionagendaitem.clear_decision",
    "work.factionprotocolentry.create",
    "work.factionprotocolentry.update",
    "work.factionprotocolentry.delete",
    "work.factionprotocolentry.create_task",
    "session.allowance.generate",
    "session.allowance.approve",
    "session.allowance.cancel",
    "session.allowance.export_sepa",
    "session.allowance.export_csv",
    "session.allowance.export_year_csv",
    "session.monthly_allowance.generate",
    "session.monthly_allowance.approve",
    "session.monthly_allowance.cancel",
    "session.monthly_allowance.export_sepa",
    "session.monthly_allowance.export_csv",
    "session.paper.create",
    "session.paper.update",
    "session.paper.derive",
    "session.paper.submit",
    "session.paper.approve",
    "session.paper.reject",
    "session.paperversion.create",
    "session.paperversion.restore",
    "session.consultation.create",
    "session.consultation.update",
    "session.consultation.delete",
    "session.consultation.move",
    "session.consultation.schedule",
    "session.consultation.forward",
    "session.cosignature.sign",
    "session.cosignature.reject",
    "session.cosignaturerule.create",
    "session.cosignaturerule.delete",
    "session.department.assign",
    "session.department.unassign",
    "session.four_eyes.configure",
    "session.protocol_approval.configure",
    "session.delegation.create",
    "session.delegation.revoke",
    "session.file.upload",
    "session.file.update",
    "session.file.replace",
    "session.file.delete",
    "session.fileblob.purge",
    "session.meetingpackage.request",
    "session.reference_label.save",
    "session.numberrange.create",
    "session.numberrange.update",
    "session.numbering_preset.apply",
    "session.numberrange.advance",
    "session.voting.record",
    "session.circular_resolution.create",
    "session.circular_vote.record",
    "session.circular_resolution.close",
    "session.resolution_number.assign",
    "session.resolution_forwarding.create",
    "session.implementation.update",
    "session.protocol.create",
    "session.protocol.update",
    "session.protocol.submit",
    "session.protocol.reject",
    "session.protocol.approve",
    "session.protocol.publish",
    "session.protocol.unpublish",
    "session.protocol_correction.propose",
    "session.protocol_correction.confirm",
    "session.protocol_correction.reject",
    # Aufgaben, Termine, Support und Eigenes der Person in Work (Issue #1590)
    "work.task.create",
    "work.task.update",
    "work.task.delete",
    "work.task.move",
    "work.task.change_status",
    "work.task.toggle_completion",
    "work.task.share",
    "work.task.comment",
    "work.task.toggle_label",
    "work.task.import_from_protocol",
    "work.task.import",
    "work.task_attachment.create",
    "work.task_attachment.delete",
    "work.task_checklist_item.create",
    "work.task_checklist_item.toggle",
    "work.task_checklist_item.delete",
    "work.task_checklist_item.reorder",
    "work.task_label.create",
    "work.task_label.delete",
    "work.appointment.create",
    "work.appointment.update",
    "work.appointment.delete",
    "work.appointment.respond",
    "work.appointment_poll.create",
    "work.appointment_poll.respond",
    "work.appointment_poll.add_proposal",
    "work.appointment_poll.decide",
    "work.appointment_poll.delete",
    "work.support_ticket.create",
    "work.support_ticket.reply",
    "work.support_ticket.close",
    "work.support_ticket.reopen",
    "work.notification.mark_seen",
    "work.notification.mark_all_seen",
    "work.hint.postpone",
    "work.news.mark_seen",
]


@pytest.mark.parametrize("name", EREIGNISSE)
def test_ereignisse_des_startumfangs_sind_gueltig(name: str) -> None:
    assert check_name(name, EVENT) == []


@pytest.mark.parametrize("name", BEFEHLE)
def test_befehle_des_startumfangs_sind_gueltig(name: str) -> None:
    assert check_name(name, COMMAND) == []


@pytest.mark.parametrize(
    "name",
    [
        "ris",  # nur ein Teil
        "ris.paper.file.released",  # vier Teile
        "Ris.paper.released",  # Großbuchstaben
        "ris.Paper.released",
        "ris.paper-file.released",  # Bindestrich
        "ris.paper.status__changed",  # doppelter Unterstrich
        "ris.paper.changed_",  # Unterstrich am Ende
        "ris._paper.changed",
        "ris.paper.released.v2",  # Version im Namen
        "ris..released",
        "1ris.paper.released",
        " ris.paper.released",
        "ris.paper.released ",
        "ris.paper." + "x" * 100 + "ed",
    ],
)
def test_ungueltige_syntax_wird_abgelehnt(name: str) -> None:
    assert check_name(name, EVENT)


def test_name_muss_zeichenkette_sein() -> None:
    assert check_name(None, EVENT) == ["Name muss eine Zeichenkette sein"]


def test_unbekannter_bereich_wird_abgelehnt() -> None:
    problems = check_name("billing.invoice.paid", EVENT)
    assert len(problems) == 1
    assert "unbekannter Bereich „billing“" in problems[0]


@pytest.mark.parametrize("name", ["ris.paper.release", "ris.paper.status", "submission.submit", "work.task.assign"])
def test_ereignis_braucht_vergangenheitsform(name: str) -> None:
    problems = check_name(name, EVENT)
    assert len(problems) == 1
    assert "Vergangenheitsform" in problems[0]


@pytest.mark.parametrize("name", ["submission.submitted", "attendance.responded", "invitation.acknowledged"])
def test_befehl_braucht_imperativ(name: str) -> None:
    problems = check_name(name, COMMAND)
    assert len(problems) == 1
    assert "Imperativ" in problems[0]


@pytest.mark.parametrize("name", ["work.invitation.sent", "ris.meeting.held", "submission.withdrawn"])
def test_unregelmaessige_vergangenheit_gilt_fuer_ereignisse(name: str) -> None:
    assert check_name(name, EVENT) == []


def test_gleiche_form_ist_fuer_ereignis_und_befehl_zulaessig() -> None:
    assert check_name("core.password.reset", EVENT) == []
    assert check_name("core.password.reset", COMMAND) == []


def test_grundform_auf_ed_ist_keine_vergangenheit() -> None:
    assert check_name("work.task.feed", COMMAND) == []
    assert check_name("work.task.feed", EVENT)


def test_letztes_wort() -> None:
    assert last_word("submission.status_changed") == "changed"
    assert last_word("ris.paper.released") == "released"
