# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ausgelieferte Schemas des Startumfangs (Issue #518): 27 Ereignistypen und vier Befehle mit
Eigentümer, Sichtbarkeit und Beispielen; keine Freitextfelder bei nichtöffentlichen und
personenbezogenen Daten. Seither ergänzt: Änderungen an Gremien und Personen (Issue #821), an
Mitgliedschaften, Orten, Wahlperioden und Kommunen (Issue #553), die Fraktionszuordnung ohne OParl-Fraktion
(Issue #916), die Befehle für Textbausteine als erstes Beispiel der Befehlsschicht (Issue #1588) und die Befehle
für Abstimmung, Beschluss und Niederschrift (Issue #1589).
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from typing import Any

import pytest

from hub.contracts import COMMAND, EVENT, Contract, Envelope, get_registry
from hub.contracts.envelope import RESTRICTED_VISIBILITIES
from hub.contracts.patterns import excludes_whitespace, max_length
from hub.contracts.registry import Registry
from hub.contracts.rules import IDENTIFIER_MAX_LENGTH, content_leaves, content_paths, free_text_paths

OE = "oeffentlich"
NOE = "nichtoeffentlich"
INTERN = "intern"
PB = "personenbezogen"

#: Startumfang laut Ereigniskatalog und ADR Befehle: Art, Eigentümer und Sichtbarkeit je Typ.
STARTUMFANG: dict[str, tuple[str, str, frozenset[str]]] = {
    "ris.meeting.scheduled": (EVENT, "hub.ris", frozenset({OE, NOE})),
    "ris.meeting.changed": (EVENT, "hub.ris", frozenset({OE, NOE})),
    "ris.meeting.invited": (EVENT, "hub.ris", frozenset({NOE})),
    "ris.agendaitem.changed": (EVENT, "hub.ris", frozenset({OE, NOE})),
    "ris.paper.created": (EVENT, "hub.ris", frozenset({NOE})),
    "ris.paper.released": (EVENT, "hub.ris", frozenset({OE, NOE})),
    "ris.paper.changed": (EVENT, "hub.ris", frozenset({OE, NOE})),
    # Orte einer Vorlage für den Suchindex (Ortsband über Flächen, Issue #940)
    "ris.paper.located": (EVENT, "hub.ris", frozenset({INTERN})),
    "ris.consultation.changed": (EVENT, "hub.ris", frozenset({OE, NOE})),
    "ris.file.changed": (EVENT, "hub.ris", frozenset({OE, NOE})),
    "ris.file.text_extracted": (EVENT, "hub.ris", frozenset({INTERN})),
    "ris.voting.recorded": (EVENT, "hub.ris", frozenset({OE, NOE})),
    "ris.resolution.adopted": (EVENT, "hub.ris", frozenset({OE, NOE})),
    "ris.resolution.implementation_changed": (EVENT, "hub.ris", frozenset({OE})),
    "ris.protocol.approved": (EVENT, "hub.ris", frozenset({NOE})),
    "ris.protocol.published": (EVENT, "hub.ris", frozenset({OE})),
    "ris.object.depublished": (EVENT, "hub.ris", frozenset({OE})),
    "ris.organization.changed": (EVENT, "hub.ris", frozenset({OE, NOE})),
    "ris.person.changed": (EVENT, "hub.ris", frozenset({OE, NOE})),
    "ris.person.faction_assigned": (EVENT, "hub.ris", frozenset({OE})),
    "ris.membership.changed": (EVENT, "hub.ris", frozenset({OE, NOE})),
    "ris.location.changed": (EVENT, "hub.ris", frozenset({OE})),
    "ris.legislativeterm.changed": (EVENT, "hub.ris", frozenset({OE, NOE})),
    "ris.body.changed": (EVENT, "hub.ris", frozenset({OE, NOE})),
    "ris.source.published": (EVENT, "hub.ris", frozenset({OE})),
    "ris.broadcast.started": (EVENT, "hub.live", frozenset({OE})),
    "ris.broadcast.agenda_item_started": (EVENT, "hub.live", frozenset({OE})),
    "ris.broadcast.speaker_changed": (EVENT, "hub.live", frozenset({INTERN})),
    "ris.broadcast.ended": (EVENT, "hub.live", frozenset({OE})),
    # Externe Sitzungsdienste (Issue #1592): Ablauf im Cockpit und Vorschläge des Protokolldienstes
    "ris.broadcast.paused": (EVENT, "hub.live", frozenset({OE})),
    "ris.broadcast.resumed": (EVENT, "hub.live", frozenset({OE})),
    "ris.protocol.draft_proposed": (EVENT, "hub.ris", frozenset({INTERN, NOE})),
    "ris.protocol.draft_accepted": (EVENT, "hub.ris", frozenset({INTERN, NOE})),
    "ris.protocol.draft_rejected": (EVENT, "hub.ris", frozenset({INTERN, NOE})),
    "submission.received": (EVENT, "apps.session", frozenset({NOE})),
    "submission.status_changed": (EVENT, "apps.session", frozenset({NOE})),
    "submission.progress_changed": (EVENT, "apps.session", frozenset({NOE})),
    "attendance.response_recorded": (EVENT, "apps.session", frozenset({PB})),
    "session.allowance.approved": (EVENT, "apps.session", frozenset({PB})),
    "session.payment.exported": (EVENT, "apps.session", frozenset({PB})),
    "session.payment.ordered": (EVENT, "apps.session", frozenset({PB})),
    "session.grant.changed": (EVENT, "apps.session", frozenset({PB})),
    "session.role.changed": (EVENT, "apps.session", frozenset({INTERN})),
    # Beginn und Ende der Rechte aus dem Mandat (Issue #761)
    "session.mandate.changed": (EVENT, "apps.session", frozenset({PB})),
    # Mails aus Ereignissen (Issue #529): nur Kennungen, Abonnements session.benachrichtigung bzw. insight.benachrichtigung
    "session.paper.submitted": (EVENT, "apps.session", frozenset({INTERN})),
    "session.paper.rejected": (EVENT, "apps.session", frozenset({INTERN})),
    "portal.question.submitted": (EVENT, "apps.portal", frozenset({INTERN})),
    "portal.question.verified": (EVENT, "apps.portal", frozenset({INTERN})),
    "portal.question.published": (EVENT, "apps.portal", frozenset({INTERN})),
    "portal.question.answered": (EVENT, "apps.portal", frozenset({INTERN})),
    "portal.question.answer_published": (EVENT, "apps.portal", frozenset({INTERN})),
    "portal.question.reminder_requested": (EVENT, "apps.portal", frozenset({INTERN})),
    "portal.subscriber.confirmation_requested": (EVENT, "apps.portal", frozenset({INTERN})),
    "portal.paper_subscription.confirmation_requested": (EVENT, "apps.portal", frozenset({INTERN})),
    "portal.decision_subscription.confirmation_requested": (EVENT, "apps.portal", frozenset({INTERN})),
    "portal.decision.implementation_changed": (EVENT, "apps.portal", frozenset({INTERN})),
    "work.document.status_changed": (EVENT, "apps.work", frozenset({INTERN})),
    "work.document.commented": (EVENT, "apps.work", frozenset({INTERN})),
    "work.document.assigned": (EVENT, "apps.work", frozenset({INTERN})),
    "work.document.approval_requested": (EVENT, "apps.work", frozenset({INTERN})),
    "work.document.approval_decided": (EVENT, "apps.work", frozenset({INTERN})),
    "work.document.shared": (EVENT, "apps.work", frozenset({INTERN})),
    "work.membership.joined": (EVENT, "apps.work", frozenset({INTERN})),
    "work.support_ticket.status_changed": (EVENT, "apps.work", frozenset({INTERN})),
    "work.support_ticket.replied": (EVENT, "apps.work", frozenset({INTERN})),
    "work.factionmeeting.invited": (EVENT, "apps.work", frozenset({INTERN})),
    "work.factionmeeting.rsvp_reminded": (EVENT, "apps.work", frozenset({INTERN})),
    "work.factionmeeting.rescheduled": (EVENT, "apps.work", frozenset({INTERN})),
    "work.factionmeeting.protocol_approved": (EVENT, "apps.work", frozenset({INTERN})),
    "work.factionagendaitem.proposed": (EVENT, "apps.work", frozenset({INTERN})),
    "work.factionagendaitem.proposal_decided": (EVENT, "apps.work", frozenset({INTERN})),
    "work.task.assigned": (EVENT, "apps.work", frozenset({INTERN})),
    "work.task.completed": (EVENT, "apps.work", frozenset({INTERN})),
    "work.task.commented": (EVENT, "apps.work", frozenset({INTERN})),
    # Suchindex der eigenen Inhalte (Issue #1698)
    "work.content.changed": (EVENT, "apps.work", frozenset({INTERN})),
    "core.membership.changed": (EVENT, "apps.tenants", frozenset({PB})),
    "core.user.registered": (EVENT, "apps.accounts", frozenset({PB})),
    "submission.submit": (COMMAND, "apps.session", frozenset({NOE})),
    "submission.withdraw": (COMMAND, "apps.session", frozenset({NOE})),
    "attendance.respond": (COMMAND, "apps.session", frozenset({PB})),
    "invitation.acknowledge": (COMMAND, "apps.session", frozenset({PB})),
    "session.minutes_draft.propose": (COMMAND, "apps.session", frozenset({NOE})),
    # Befehlsschicht (Issue #1588): Textbausteine als erstes Beispiel
    "session.textblock.create": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.textblock.update": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.textblock.delete": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.standard_agenda_item.create": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.standard_agenda_item.update": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.standard_agenda_item.delete": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.person.create": (COMMAND, "apps.session", frozenset({PB})),
    "session.person.update": (COMMAND, "apps.session", frozenset({PB})),
    "session.person.deactivate": (COMMAND, "apps.session", frozenset({PB})),
    "session.person.reactivate": (COMMAND, "apps.session", frozenset({PB})),
    # Protokolldienst über Befehle (Issue #1592)
    "session.protocol_service.configure": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.minutes_draft.accept": (COMMAND, "apps.session", frozenset({NOE})),
    "session.minutes_draft.reject": (COMMAND, "apps.session", frozenset({NOE})),
    # Anmeldedienst (Single Sign-on, Issue #95)
    "session.sso.configure": (COMMAND, "apps.session", frozenset({INTERN})),
    # Gremien, Besetzungen und Wahlperioden (Issue #1589)
    "session.membership.create": (COMMAND, "apps.session", frozenset({PB})),
    "session.membership.update": (COMMAND, "apps.session", frozenset({PB})),
    "session.membership.end": (COMMAND, "apps.session", frozenset({PB})),
    "session.membership.replace": (COMMAND, "apps.session", frozenset({PB})),
    "session.organization.set_active": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.organization.create": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.organization.update": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.legislativeterm.create": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.legislativeterm.update": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.legislativeterm.delete": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.legislativeterm.start": (COMMAND, "apps.session", frozenset({INTERN})),
    # Rollen (Issue #1589)
    "session.role.create": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.role.update": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.role.delete": (COMMAND, "apps.session", frozenset({INTERN})),
    # Sitzungsgeld, Stammdaten (Issue #1589)
    "session.allowance_rate.save": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.allowance_rate.delete": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.sepa_debtor.save": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.monthly_rate.create": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.monthly_rate.update": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.monthly_rate.delete": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.monthly_rate.assign": (COMMAND, "apps.session", frozenset({PB})),
    "session.monthly_rate.unassign": (COMMAND, "apps.session", frozenset({PB})),
    # Endgeräte (Issue #1589)
    "session.device.create": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.device.issue": (COMMAND, "apps.session", frozenset({PB})),
    "session.device.return": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.device.report_defect": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.device.repair": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.device.retire": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.device_grant.create": (COMMAND, "apps.session", frozenset({PB})),
    "session.device_grant.approve": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.device_grant.pay": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.device_grant.cancel": (COMMAND, "apps.session", frozenset({INTERN})),
    # Anwesenheit (Issue #1589)
    "session.attendance.generate": (COMMAND, "apps.session", frozenset({PB})),
    "session.attendance.add": (COMMAND, "apps.session", frozenset({PB})),
    "session.attendance.remove": (COMMAND, "apps.session", frozenset({PB})),
    "session.attendance_disruption.create": (COMMAND, "apps.session", frozenset({PB})),
    "session.attendance_disruption.update": (COMMAND, "apps.session", frozenset({PB})),
    "session.attendance_disruption.end": (COMMAND, "apps.session", frozenset({PB})),
    "session.attendance_disruption.delete": (COMMAND, "apps.session", frozenset({PB})),
    # Ladung (Issue #1589)
    "session.invitation.send": (COMMAND, "apps.session", frozenset({NOE})),
    "session.invitation.remind": (COMMAND, "apps.session", frozenset({PB})),
    "session.invitation.acknowledge": (COMMAND, "apps.session", frozenset({PB})),
    "session.invitation.record_response": (COMMAND, "apps.session", frozenset({PB})),
    "session.invitation.post_letters": (COMMAND, "apps.session", frozenset({PB})),
    # Anträge und Anfragen (Issue #1589)
    "session.application.process": (COMMAND, "apps.session", frozenset({NOE})),
    "session.application.convert": (COMMAND, "apps.session", frozenset({NOE})),
    # Geschäftsgang von Anträgen (Issue #1769)
    "session.application.answer": (COMMAND, "apps.session", frozenset({NOE})),
    "session.application_station.request": (COMMAND, "apps.session", frozenset({NOE})),
    "session.application_station.complete": (COMMAND, "apps.session", frozenset({NOE})),
    "session.application_station.cancel": (COMMAND, "apps.session", frozenset({NOE})),
    "session.application_progress.report": (COMMAND, "apps.session", frozenset({NOE})),
    "session.application_progress.delete": (COMMAND, "apps.session", frozenset({NOE})),
    "session.response_period.save": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.response_period.delete": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.processing_feedback.save": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.processing_statistics.publish": (COMMAND, "apps.session", frozenset({INTERN})),
    # Erste Befehle von Work (Issue #1590): Wasserzeichen „Entwurf“ und Vorlage aus einem Dokument (#1600)
    "work.document.set_draft_mark": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.template.create_from_document": (COMMAND, "apps.work", frozenset({INTERN})),
    # Organisation in Work (Issue #1590): Mitglieder, Einladungen, Registrierung, Rollen, Themen
    "work.membership.assign_committees": (COMMAND, "apps.work", frozenset({PB})),
    "work.membership.assign_topics": (COMMAND, "apps.work", frozenset({PB})),
    "work.membership.assign_roles": (COMMAND, "apps.work", frozenset({PB})),
    "work.membership.update_permissions": (COMMAND, "apps.work", frozenset({PB})),
    "work.membership.deactivate": (COMMAND, "apps.work", frozenset({PB})),
    "work.membership.reactivate": (COMMAND, "apps.work", frozenset({PB})),
    "work.membership.remove": (COMMAND, "apps.work", frozenset({PB})),
    "work.membership.schedule_deletion": (COMMAND, "apps.work", frozenset({PB})),
    "work.membership.cancel_deletion": (COMMAND, "apps.work", frozenset({PB})),
    "work.organization.transfer_ownership": (COMMAND, "apps.work", frozenset({PB})),
    "work.membership.link_person": (COMMAND, "apps.work", frozenset({PB})),
    "work.membership.unlink_person": (COMMAND, "apps.work", frozenset({PB})),
    "work.membership.apply_committee_suggestions": (COMMAND, "apps.work", frozenset({PB})),
    "work.membership.update_sworn_in": (COMMAND, "apps.work", frozenset({PB})),
    "work.invitation.create": (COMMAND, "apps.work", frozenset({PB})),
    "work.invitation.resend": (COMMAND, "apps.work", frozenset({PB})),
    "work.invitation.cancel": (COMMAND, "apps.work", frozenset({PB})),
    "work.invitation.accept": (COMMAND, "apps.work", frozenset({PB})),
    "work.guest.invite": (COMMAND, "apps.work", frozenset({PB})),
    "work.guest.resend_access": (COMMAND, "apps.work", frozenset({PB})),
    "work.membership.approve_registration": (COMMAND, "apps.work", frozenset({PB})),
    "work.membership.reject_registration": (COMMAND, "apps.work", frozenset({PB})),
    "work.organization.configure_registration": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.role.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.role.update": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.role.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.role.reset_to_default": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.role.restore_defaults": (COMMAND, "apps.work", frozenset({INTERN})),
    # Einstellungen der Fraktionssitzungen (Issue #1590)
    "work.organization.configure_faction_meetings": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionmeetingschedule.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionmeetingschedule.update": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionmeetingschedule.configure_automation": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionmeetingschedule.toggle": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionmeetingschedule.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionmeetingschedule.restore_date": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionmeetingexception.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionmeetingexception.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionsuspensionrule.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionsuspensionrule.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionstandardagendaitem.create": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionstandardagendaitem.apply_suggestion": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionstandardagendaitem.move": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionstandardagendaitem.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.topic.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.topic.update": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.topic.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    # Einstellungen, Datenschutz, Einreichungs-Zugänge, Benutzer und Einladungen (Issue #1589)
    "session.reminder_settings.save": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.two_factor_policy.save": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.implementation_tracking.save": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.portal_publication.save": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.oparl_access.save": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.oparl_license.save": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.privacy_settings.save": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.privacy_purge.run": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.api_token.create": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.api_token.renew": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.api_token.revoke": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.invitation.create": (COMMAND, "apps.session", frozenset({PB})),
    "session.invitation.resend": (COMMAND, "apps.session", frozenset({PB})),
    "session.invitation.withdraw": (COMMAND, "apps.session", frozenset({PB})),
    "session.invitation.accept": (COMMAND, "apps.session", frozenset({PB})),
    "session.confidential_access.save": (COMMAND, "apps.session", frozenset({PB})),
    "session.confidential_access.recover": (COMMAND, "apps.session", frozenset({PB})),
    "session.mandate_account.invite": (COMMAND, "apps.session", frozenset({PB})),
    "session.mandate_account.withdraw": (COMMAND, "apps.session", frozenset({PB})),
    "session.mandate_account.accept": (COMMAND, "apps.session", frozenset({PB})),
    "session.mandate_account.unlink": (COMMAND, "apps.session", frozenset({PB})),
    # Rechte aus dem Mandat (Issue #761)
    "session.mandate_rules.save": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.mandate_api.save": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.mandate_access.create": (COMMAND, "apps.session", frozenset({PB})),
    "session.mandate_access.revoke": (COMMAND, "apps.session", frozenset({PB})),
    "session.full_export.create": (COMMAND, "apps.session", frozenset({PB})),
    "session.full_export.delete": (COMMAND, "apps.session", frozenset({PB})),
    "session.user.assign_roles": (COMMAND, "apps.session", frozenset({PB})),
    "session.role_assignment.create": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.role_assignment.revoke": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.scoped_permissions.save": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.user.deactivate": (COMMAND, "apps.session", frozenset({PB})),
    "session.user.reactivate": (COMMAND, "apps.session", frozenset({PB})),
    # Sitzungen, Tagesordnung und Sitzungscockpit (Issue #1589)
    "session.meeting.create": (COMMAND, "apps.session", frozenset({NOE})),
    "session.meeting.update": (COMMAND, "apps.session", frozenset({NOE})),
    "session.meeting.create_series": (COMMAND, "apps.session", frozenset({NOE})),
    "session.meeting.apply_agenda_template": (COMMAND, "apps.session", frozenset({NOE})),
    "session.agendaitem.create": (COMMAND, "apps.session", frozenset({NOE})),
    "session.agendaitem.update": (COMMAND, "apps.session", frozenset({NOE})),
    "session.agendaitem.withdraw": (COMMAND, "apps.session", frozenset({NOE})),
    "session.agendaitem.restore": (COMMAND, "apps.session", frozenset({NOE})),
    "session.agendaitem.delete": (COMMAND, "apps.session", frozenset({NOE})),
    "session.agendaitem.move": (COMMAND, "apps.session", frozenset({NOE})),
    "session.agendaitem.reorder": (COMMAND, "apps.session", frozenset({NOE})),
    "session.attendance.update": (COMMAND, "apps.session", frozenset({PB})),
    "session.tenant.save_meeting_formats": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.body.save_local_rules": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.body.create": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.body.update": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.body.make_default": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.meeting.open": (COMMAND, "apps.session", frozenset({NOE})),
    "session.meeting.close": (COMMAND, "apps.session", frozenset({NOE})),
    "session.meeting.interrupt": (COMMAND, "apps.session", frozenset({NOE})),
    "session.meeting.resume": (COMMAND, "apps.session", frozenset({NOE})),
    "session.agendaitem.call": (COMMAND, "apps.session", frozenset({NOE})),
    "session.agendaitem.call_next": (COMMAND, "apps.session", frozenset({NOE})),
    "session.agendaitem.end": (COMMAND, "apps.session", frozenset({NOE})),
    "session.agendaitem.defer": (COMMAND, "apps.session", frozenset({NOE})),
    "session.agendaitem.open_vote": (COMMAND, "apps.session", frozenset({NOE})),
    "session.agendaitem.cancel_vote": (COMMAND, "apps.session", frozenset({NOE})),
    "session.agendaitem.close_vote": (COMMAND, "apps.session", frozenset({NOE})),
    "session.attendance.change": (COMMAND, "apps.session", frozenset({PB})),
    "session.attendance_disruption.report": (COMMAND, "apps.session", frozenset({PB})),
    "session.attendance_disruption.resolve": (COMMAND, "apps.session", frozenset({PB})),
    # Fraktionssitzungen (Issue #1590)
    "work.factionmeeting.start": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionmeeting.end": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionmeeting.undo_start": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionmeeting.cancel": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionmeeting.change_status": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionmeeting.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionmeeting.update": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionmeeting.invite": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionmeeting.acknowledge_agenda_change": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionmeeting.remind_open": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionmeeting.release_invitations": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionmeeting.approve_protocol": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionmeeting.confirm_attendance": (COMMAND, "apps.work", frozenset({PB})),
    "work.factionmeeting.import_ris_items": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionmeeting.accept_proposals": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionmeeting.reject_proposals": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionattendance.respond": (COMMAND, "apps.work", frozenset({PB})),
    "work.factionattendance.check_in": (COMMAND, "apps.work", frozenset({PB})),
    "work.factionattendance.check_out": (COMMAND, "apps.work", frozenset({PB})),
    "work.factionattendance.change_participation": (COMMAND, "apps.work", frozenset({PB})),
    "work.factionattendance.add": (COMMAND, "apps.work", frozenset({PB})),
    "work.factionagendaitem.create": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionagendaitem.update": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionagendaitem.delete": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionagendaitem.move": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionagendaitem.propose": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionagendaitem.accept": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionagendaitem.reject": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionagendaitem.link_motion": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionagendaitem.unlink_motion": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionagendaitem.link_paper": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionagendaitem.unlink_paper": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionagendaitem.add_link": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionagendaitem.remove_link": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionagendaitem.create_task": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionagendaitemattachment.create": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionagendaitemattachment.delete": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionagendaitem.record_decision": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionagendaitem.clear_decision": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionprotocolentry.create": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionprotocolentry.update": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionprotocolentry.delete": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionprotocolentry.create_task": (COMMAND, "apps.work", frozenset({NOE})),
    # Sitzungsgeld, Abrechnung (Issue #1589)
    "session.allowance.generate": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.allowance.approve": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.allowance.cancel": (COMMAND, "apps.session", frozenset({PB})),
    "session.allowance.transfer": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.finance_connection.configure": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.finance_connection.check": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.payment_order.confirm_transfer": (COMMAND, "apps.session", frozenset({PB})),
    "session.payment_order.confirm_payment": (COMMAND, "apps.session", frozenset({PB})),
    "session.payment_order.reject": (COMMAND, "apps.session", frozenset({PB})),
    "session.payment_order.report_return": (COMMAND, "apps.session", frozenset({PB})),
    "session.payment.import_statement": (COMMAND, "apps.session", frozenset({PB})),
    "session.payment.confirm": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.payment.report_return": (COMMAND, "apps.session", frozenset({PB})),
    "session.payment.reissue": (COMMAND, "apps.session", frozenset({PB})),
    "session.allowance.export_sepa": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.allowance.export_csv": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.allowance.export_year_csv": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.monthly_allowance.generate": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.monthly_allowance.approve": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.monthly_allowance.cancel": (COMMAND, "apps.session", frozenset({PB})),
    "session.monthly_allowance.export_sepa": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.monthly_allowance.export_csv": (COMMAND, "apps.session", frozenset({INTERN})),
    # Entschädigung 2.0: Regeln, Profile, Fraktionssitzungen, Posten von Hand (Issue #152)
    "session.allowance.add": (COMMAND, "apps.session", frozenset({PB})),
    "session.allowance.update": (COMMAND, "apps.session", frozenset({PB})),
    "session.allowance_claim.submit": (COMMAND, "apps.session", frozenset({PB})),
    "session.allowance_claim.withdraw": (COMMAND, "apps.session", frozenset({PB})),
    "session.allowance_claim.accept": (COMMAND, "apps.session", frozenset({PB})),
    "session.allowance_claim.reject": (COMMAND, "apps.session", frozenset({PB})),
    "session.allowance_profile.save": (COMMAND, "apps.session", frozenset({PB})),
    "session.allowance_rule.save": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.allowance_rule.delete": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.faction_meeting.report": (COMMAND, "apps.session", frozenset({PB})),
    "session.faction_meeting.submit": (COMMAND, "apps.session", frozenset({PB})),
    "session.faction_meeting.update": (COMMAND, "apps.session", frozenset({PB})),
    "session.faction_meeting.recognize": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.faction_meeting.reject": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.faction_meeting.delete": (COMMAND, "apps.session", frozenset({INTERN})),
    # Vorlagen, Fassungen und Freigabelauf (Issue #1589)
    "session.paper.create": (COMMAND, "apps.session", frozenset({NOE})),
    "session.paper.update": (COMMAND, "apps.session", frozenset({NOE})),
    "session.paper.derive": (COMMAND, "apps.session", frozenset({NOE})),
    "session.paper.submit": (COMMAND, "apps.session", frozenset({NOE})),
    "session.paper.approve": (COMMAND, "apps.session", frozenset({NOE})),
    "session.paper.reject": (COMMAND, "apps.session", frozenset({NOE})),
    "session.paperversion.create": (COMMAND, "apps.session", frozenset({NOE})),
    "session.paperversion.restore": (COMMAND, "apps.session", frozenset({NOE})),
    # Beratungsfolge (Issue #1589)
    "session.consultation.create": (COMMAND, "apps.session", frozenset({NOE})),
    "session.consultation.update": (COMMAND, "apps.session", frozenset({NOE})),
    "session.consultation.delete": (COMMAND, "apps.session", frozenset({NOE})),
    "session.consultation.move": (COMMAND, "apps.session", frozenset({NOE})),
    "session.consultation.schedule": (COMMAND, "apps.session", frozenset({NOE})),
    "session.consultation.forward": (COMMAND, "apps.session", frozenset({NOE})),
    # Mitzeichnung (Issue #1589)
    "session.cosignature.sign": (COMMAND, "apps.session", frozenset({NOE})),
    "session.cosignature.reject": (COMMAND, "apps.session", frozenset({NOE})),
    "session.cosignaturerule.create": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.cosignaturerule.delete": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.department.assign": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.department.unassign": (COMMAND, "apps.session", frozenset({INTERN})),
    # Vier-Augen-Prinzip, Genehmigungsweg und Vertretungen (Issue #1589)
    "session.four_eyes.configure": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.protocol_approval.configure": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.delegation.create": (COMMAND, "apps.session", frozenset({PB})),
    "session.delegation.revoke": (COMMAND, "apps.session", frozenset({PB})),
    # Anlagen (Issue #1589)
    "session.file.upload": (COMMAND, "apps.session", frozenset({NOE})),
    "session.file.update": (COMMAND, "apps.session", frozenset({NOE})),
    "session.file.replace": (COMMAND, "apps.session", frozenset({NOE})),
    "session.file.delete": (COMMAND, "apps.session", frozenset({NOE})),
    "session.fileblob.purge": (COMMAND, "apps.session", frozenset({NOE})),
    # Ablage, Aktenplan und DMS-Anbindung (Issue #154)
    "session.file_plan.create": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.file_plan.update": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.file_plan.delete": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.file_plan_rule.create": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.file_plan_rule.delete": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.record.create": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.record.update": (COMMAND, "apps.session", frozenset({NOE})),
    "session.record.delete": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.record.upload": (COMMAND, "apps.session", frozenset({NOE})),
    "session.file.classify": (COMMAND, "apps.session", frozenset({NOE})),
    "session.filing_settings.save": (COMMAND, "apps.session", frozenset({INTERN})),
    # Übergabe an das DMS über die Datendrehscheibe (Issue #154, Paket 5b)
    "session.dms_connection.configure": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.dms_connection.check": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.record.transfer": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.record.confirm_transfer": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.record.reject": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.record.transfer_requested": (EVENT, "apps.session", frozenset({INTERN})),
    # Sitzungsmappe (Issue #1589)
    "session.meetingpackage.request": (COMMAND, "apps.session", frozenset({NOE})),
    # Nummernkreise (Issue #1589)
    "session.reference_label.save": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.numberrange.create": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.numberrange.update": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.numbering_preset.apply": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.numberrange.advance": (COMMAND, "apps.session", frozenset({INTERN})),
    # Abstimmung, Beschluss und Niederschrift (Issue #1589)
    "session.voting.record": (COMMAND, "apps.session", frozenset({NOE})),
    "session.circular_resolution.create": (COMMAND, "apps.session", frozenset({NOE})),
    "session.circular_vote.record": (COMMAND, "apps.session", frozenset({NOE})),
    "session.circular_resolution.close": (COMMAND, "apps.session", frozenset({NOE})),
    "session.resolution_number.assign": (COMMAND, "apps.session", frozenset({NOE})),
    "session.resolution_forwarding.create": (COMMAND, "apps.session", frozenset({NOE})),
    "session.implementation.update": (COMMAND, "apps.session", frozenset({NOE})),
    "session.protocol.create": (COMMAND, "apps.session", frozenset({NOE})),
    "session.protocol.update": (COMMAND, "apps.session", frozenset({NOE})),
    "session.protocol.submit": (COMMAND, "apps.session", frozenset({NOE})),
    "session.protocol.reject": (COMMAND, "apps.session", frozenset({NOE})),
    "session.protocol.approve": (COMMAND, "apps.session", frozenset({NOE})),
    "session.protocol.publish": (COMMAND, "apps.session", frozenset({NOE})),
    "session.protocol.unpublish": (COMMAND, "apps.session", frozenset({NOE})),
    "session.protocol_correction.propose": (COMMAND, "apps.session", frozenset({NOE})),
    "session.protocol_correction.confirm": (COMMAND, "apps.session", frozenset({NOE})),
    "session.protocol_correction.reject": (COMMAND, "apps.session", frozenset({NOE})),
    # Aufgaben, Termine, Support und Eigenes der Person in Work (Issue #1590)
    "work.task.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.task.update": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.task.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.task.move": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.task.change_status": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.task.toggle_completion": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.task.share": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.task.comment": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.e2e_device.upload_keys": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.e2e_device.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.e2e_key.claim": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.e2e_identity.upload": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.e2e_to_device.send": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.e2e_to_device.acknowledge": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.e2e_backup.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.e2e_backup.store_keys": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.e2e_vault.store": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.e2e_backup.discard_previous": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.task.add_encrypted_comment": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.organization.configure_encryption": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.task.toggle_label": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.task.import_from_protocol": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.task.import": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.task_attachment.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.task_attachment.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.task_checklist_item.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.task_checklist_item.toggle": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.task_checklist_item.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.task_checklist_item.reorder": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.task_label.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.task_label.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.appointment.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.appointment.update": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.appointment.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.appointment.respond": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.appointment_poll.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.appointment_poll.respond": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.appointment_poll.add_proposal": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.appointment_poll.decide": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.appointment_poll.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.appointment_poll.share_link": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.appointment_poll.revoke_link": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.calendar_device.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.calendar_device.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.support_ticket.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.support_ticket.reply": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.support_ticket.close": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.support_ticket.reopen": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.notification.mark_seen": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.notification.mark_all_seen": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.hint.postpone": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.news.mark_seen": (COMMAND, "apps.work", frozenset({INTERN})),
    # Dokumente der Fraktion in Work (Issue #1590)
    "work.approval.decide": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.approval.request": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.checklistitem.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.checklistitem.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.checklistitem.toggle": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.comment.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.encrypted_comment.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.comment.resolve": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.document.assign": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.document.assign_contributors": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.document.assign_topics": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.document.change_due_date": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.document.change_status": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.document.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.document.link_meeting": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.document.link_parent": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.document.move": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.document.move_selection": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.document.purge": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.document.restore": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.document.save": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.document.save_live": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.document.share": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.document.trash": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.documenttype.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.documenttype.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.documenttype.update": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.folder.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.folder.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.folder.update": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.folder.set_ki_source": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.foldershare.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.foldershare.save": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.foldershare.update": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.letterhead.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.letterhead.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.letterhead.update": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.revision.restore": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.share.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    # Personenbezogen wegen ``person`` (E-Mail-Adresse): Hashes mit Schlüssel der Installation
    "work.organization_share.create": (COMMAND, "apps.work", frozenset({INTERN, PB})),
    "work.organization_share.revoke": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.organization_share.decline": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.coalition.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.coalition.invite": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.coalition.accept": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.coalition.leave": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.coalition.rename": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.share.update": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.template.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.template.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.template.update": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.trash.empty": (COMMAND, "apps.work", frozenset({INTERN})),
    # RIS-Ansichten in Work (Issue #1590): Antwortentwurf als Dokument, Übernahme aus dem RIS zurücknehmen (#868)
    "work.document.create_from_inquiry": (COMMAND, "apps.work", frozenset({PB})),
    "work.document.import": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.document_attachment.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.document_attachment.rename": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.document_attachment.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.document.record_submission": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.risreassignment.revert": (COMMAND, "apps.work", frozenset({INTERN})),
    # Eingang per Weiterleitung für „Anfrage beantworten“ (Issue #1488, Schritt 5)
    "work.inquiryinbox.update": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.inquiry.dismiss": (COMMAND, "apps.work", frozenset({INTERN})),
    # Laufende Fraktionssitzung, Anlegen und nichtöffentliche Unterlagen (Issue #1590)
    "work.factionmeeting.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionagendaitem.update_notes": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionagendaitem.assign_tasks": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionagendaitem.toggle_task": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.factionattendance.record": (COMMAND, "apps.work", frozenset({PB})),
    "work.factionmeeting.assign_roles": (COMMAND, "apps.work", frozenset({PB})),
    "work.factionagendaitem.add_in_session": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionagendaitem.move_in_session": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionmeeting.upload_internal_document": (COMMAND, "apps.work", frozenset({NOE})),
    "work.factionmeeting.import_internal_items": (COMMAND, "apps.work", frozenset({NOE})),
    # Sitzungsvorbereitung in Work (Issue #1590)
    "work.meeting_preparation.update_notes": (COMMAND, "apps.work", frozenset({NOE})),
    "work.meeting_preparation.complete": (COMMAND, "apps.work", frozenset({NOE})),
    "work.meeting_preparation.reopen": (COMMAND, "apps.work", frozenset({NOE})),
    "work.agenda_item_position.save": (COMMAND, "apps.work", frozenset({NOE})),
    "work.agenda_item_position.adopt_previous": (COMMAND, "apps.work", frozenset({NOE})),
    "work.agenda_item_position.dismiss_previous": (COMMAND, "apps.work", frozenset({NOE})),
    "work.agenda_item_position.acknowledge_outcome": (COMMAND, "apps.work", frozenset({NOE})),
    "work.agenda_private_note.save": (COMMAND, "apps.work", frozenset({NOE})),
    "work.agenda_speech_note.save": (COMMAND, "apps.work", frozenset({NOE})),
    "work.agenda_speech_note.delete": (COMMAND, "apps.work", frozenset({NOE})),
    "work.agenda_speech_note.create_document": (COMMAND, "apps.work", frozenset({NOE})),
    "work.agenda_item_note.create": (COMMAND, "apps.work", frozenset({NOE})),
    "work.encrypted_agenda_item_note.create": (COMMAND, "apps.work", frozenset({NOE})),
    "work.agenda_item_note.delete": (COMMAND, "apps.work", frozenset({NOE})),
    "work.paper_comment.create": (COMMAND, "apps.work", frozenset({NOE})),
    "work.paper_comment.delete": (COMMAND, "apps.work", frozenset({NOE})),
    "work.supplementary_document.add_link": (COMMAND, "apps.work", frozenset({NOE})),
    "work.supplementary_document.upload": (COMMAND, "apps.work", frozenset({NOE})),
    "work.supplementary_document.delete": (COMMAND, "apps.work", frozenset({NOE})),
    "work.file_annotation.create": (COMMAND, "apps.work", frozenset({NOE})),
    "work.file_annotation.delete": (COMMAND, "apps.work", frozenset({NOE})),
    "work.task.create_from_agenda_item": (COMMAND, "apps.work", frozenset({NOE})),
    # Übrige Seiten der Organisation und Profil (Issue #1590)
    "work.organization.update": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.organization.update_contact": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.organization.assign_parties": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.organization.update_discoverability": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.organization.update_trash_retention": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.organization.update_security": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.organization.rename_coalition": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.administration_contact.create": (COMMAND, "apps.work", frozenset({PB})),
    "work.administration_contact.delete": (COMMAND, "apps.work", frozenset({PB})),
    "work.council_party.create": (COMMAND, "apps.work", frozenset({PB})),
    "work.council_party.update": (COMMAND, "apps.work", frozenset({PB})),
    "work.council_party.delete": (COMMAND, "apps.work", frozenset({PB})),
    "work.organization.update_mail_delivery": (COMMAND, "apps.work", frozenset({PB})),
    "work.organization.send_test_mail": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.public_api_access.update": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.public_api_access.regenerate_token": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.submission_connection.connect": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.submission_connection.disconnect": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.website.check": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.website.connect": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.website.disconnect": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.application.create": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.application.lock": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.application.unlock": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.application.delete": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.application.renew_secret": (COMMAND, "apps.work", frozenset({INTERN})),
    "work.profile.update": (COMMAND, "apps.work", frozenset({PB})),
    "work.profile.remove_avatar": (COMMAND, "apps.work", frozenset({PB})),
    "work.calendar_feed.regenerate": (COMMAND, "apps.work", frozenset({PB})),
    "work.profile.update_visibility": (COMMAND, "apps.work", frozenset({PB})),
    "work.profile.follow_committees": (COMMAND, "apps.work", frozenset({PB})),
    "work.profile.update_expertise": (COMMAND, "apps.work", frozenset({PB})),
    "work.notification_preference.update": (COMMAND, "apps.work", frozenset({PB})),
    "work.push_device.register": (COMMAND, "apps.work", frozenset({PB})),
    "work.push_device.update": (COMMAND, "apps.work", frozenset({PB})),
    "work.push_device.remove": (COMMAND, "apps.work", frozenset({PB})),
    "work.push_device.test": (COMMAND, "apps.work", frozenset({PB})),
    "work.absence.create": (COMMAND, "apps.work", frozenset({PB})),
    "work.absence.cancel": (COMMAND, "apps.work", frozenset({PB})),
    "work.data_export.create": (COMMAND, "apps.work", frozenset({PB})),
    "work.data_export.delete": (COMMAND, "apps.work", frozenset({PB})),
    "work.full_export.create": (COMMAND, "apps.work", frozenset({PB})),
    "work.full_export.delete": (COMMAND, "apps.work", frozenset({PB})),
    "work.membership.leave": (COMMAND, "apps.work", frozenset({PB})),
    "work.change_request.submit": (COMMAND, "apps.work", frozenset({PB})),
    "work.change_request.withdraw": (COMMAND, "apps.work", frozenset({PB})),
    "work.change_request.approve": (COMMAND, "apps.work", frozenset({PB})),
    "work.change_request.reject": (COMMAND, "apps.work", frozenset({PB})),
    "session.documenttemplate.save": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.documenttemplate.delete": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.housetemplate.create": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.housetemplate.delete": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.housetemplate.update": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.paper.save_content": (COMMAND, "apps.session", frozenset({NOE})),
    "session.paperkind.create": (COMMAND, "apps.session", frozenset({INTERN})),
    "session.paperkind.update": (COMMAND, "apps.session", frozenset({INTERN})),
}

#: Die einzigen Inhaltsfelder (x-content). Ein neues Inhaltsfeld ist eine bewusste Entscheidung.
INHALTSFELDER: dict[str, list[str]] = {
    # Öffentlicher Schlüssel, für den der Gesamtexport zusätzlich verschlüsselt wird (Issue #1795)
    "session.full_export.create": ["#/properties/openpgp_key"],
    "work.full_export.create": ["#/properties/openpgp_key"],
    # Entschädigung 2.0 (Issue #152)
    "session.allowance_claim.submit": [
        "#/properties/menge",
        "#/properties/betrag",
        "#/properties/beschreibung",
        "#/properties/upload",
    ],
    "session.allowance_claim.accept": [
        "#/properties/menge",
        "#/properties/betrag",
        "#/properties/anmerkung",
    ],
    "session.allowance_claim.reject": ["#/properties/anmerkung"],
    "session.allowance.add": [
        "#/properties/betrag",
        "#/properties/menge",
        "#/properties/einzelsatz",
        "#/properties/beschreibung",
    ],
    "session.allowance.update": [
        "#/properties/betrag",
        "#/properties/menge",
        "#/properties/einzelsatz",
        "#/properties/beschreibung",
    ],
    "session.allowance_profile.save": [
        "#/properties/kreditornummer",
        "#/properties/stundensatz",
        "#/properties/arbeitgeber_name",
        "#/properties/arbeitgeber_iban",
        "#/properties/arbeitgeber_bic",
        "#/properties/entfernung_km",
    ],
    "session.faction_meeting.reject": ["#/properties/anmerkung"],
    "session.faction_meeting.report": ["#/properties/bezeichnung"],
    "session.faction_meeting.submit": ["#/properties/bezeichnung"],
    "session.faction_meeting.update": ["#/properties/bezeichnung"],
    "submission.submit": [
        "#/properties/title",
        "#/properties/resolution_proposal",
        "#/properties/justification",
        "#/properties/financial_impact",
        "#/properties/urgency_reason",
        "#/properties/submitter",
        "#/properties/co_signers",
        "#/properties/co_signers_text",
        "#/properties/attachments",
    ],
    "attendance.respond": ["#/properties/reason"],
    "session.application.convert": ["#/properties/name"],
    "session.application.process": ["#/properties/processing_notes"],
    "session.application.answer": ["#/properties/text", "#/properties/upload"],
    "session.application_station.request": ["#/properties/question"],
    "session.application_station.complete": ["#/properties/opinion", "#/properties/result"],
    "session.application_progress.report": ["#/properties/message"],
    "session.response_period.save": ["#/properties/source"],
    "session.attendance_disruption.create": ["#/properties/note"],
    "session.attendance_disruption.update": ["#/properties/note"],
    "session.device.issue": ["#/properties/note"],
    "session.device_grant.create": ["#/properties/note"],
    "session.invitation.send": ["#/properties/subject", "#/properties/message"],
    "session.invitation.record_response": ["#/properties/reason"],
    "session.minutes_draft.propose": [
        "#/properties/items/items/properties/draft_text",
        "#/properties/items/items/properties/resolution_text",
    ],
    "session.textblock.create": ["#/properties/title", "#/properties/content"],
    "session.textblock.update": ["#/properties/title", "#/properties/content"],
    "session.standard_agenda_item.create": ["#/properties/name"],
    "session.standard_agenda_item.update": ["#/properties/name"],
    "session.person.create": [
        "#/properties/title",
        "#/properties/form_of_address",
        "#/properties/given_name",
        "#/properties/family_name",
        "#/properties/email",
        "#/properties/contact_consent_evidence",
        "#/properties/phone",
        "#/properties/address",
        "#/properties/bank_account_holder",
        "#/properties/bank_iban",
        "#/properties/bank_bic",
    ],
    "session.person.update": [
        "#/properties/title",
        "#/properties/form_of_address",
        "#/properties/given_name",
        "#/properties/family_name",
        "#/properties/email",
        "#/properties/contact_consent_evidence",
        "#/properties/phone",
        "#/properties/address",
        "#/properties/bank_account_holder",
        "#/properties/bank_iban",
        "#/properties/bank_bic",
    ],
    "work.template.create_from_document": [
        "#/properties/name",
        "#/properties/letterhead_name",
        "#/properties/omit_letterhead_texts/items",
    ],
    "work.invitation.create": ["#/properties/email", "#/properties/message"],
    "work.guest.invite": ["#/properties/email", "#/properties/message"],
    "work.guest.resend_access": ["#/properties/message"],
    "work.membership.reject_registration": ["#/properties/reason"],
    "session.privacy_settings.save": ["#/properties/notice"],
    "session.invitation.create": ["#/properties/email"],
    "session.meeting.create": [
        "#/properties/name",
        "#/properties/location",
        "#/properties/room",
        "#/properties/format_reason",
        "#/properties/public_access_url",
        "#/properties/public_access_note",
        "#/properties/invitation_text",
        "#/properties/remote_access",
    ],
    "session.meeting.update": [
        "#/properties/name",
        "#/properties/location",
        "#/properties/room",
        "#/properties/format_reason",
        "#/properties/public_access_url",
        "#/properties/public_access_note",
        "#/properties/invitation_text",
        "#/properties/remote_access",
        "#/properties/cancellation_reason",
    ],
    "session.meeting.create_series": ["#/properties/name", "#/properties/location", "#/properties/room"],
    "session.agendaitem.create": ["#/properties/name"],
    "session.agendaitem.update": ["#/properties/name"],
    "session.agendaitem.withdraw": ["#/properties/reason"],
    "session.attendance.update": ["#/properties/notes"],
    "session.attendance_disruption.report": ["#/properties/note"],
    # Fraktionssitzungen (Issue #1590)
    "work.factionmeeting.delete": ["#/properties/confirmation", "#/properties/reason"],
    "work.factionmeeting.update": [
        "#/properties/title",
        "#/properties/description",
        "#/properties/location",
        "#/properties/video_link",
    ],
    "work.factionattendance.respond": ["#/properties/response_message"],
    "work.factionattendance.add": ["#/properties/guest_name"],
    "work.organization_share.create": ["#/properties/short_name", "#/properties/person"],
    "work.factionagendaitem.create": ["#/properties/title", "#/properties/description"],
    "work.factionagendaitem.update": ["#/properties/title", "#/properties/description"],
    "work.factionagendaitem.delete": ["#/properties/confirmation"],
    "work.factionagendaitem.propose": ["#/properties/title", "#/properties/description"],
    "work.factionagendaitem.accept": ["#/properties/number"],
    "work.factionagendaitem.reject": ["#/properties/reason"],
    "work.factionagendaitem.add_link": ["#/properties/label", "#/properties/url"],
    "work.factionagendaitem.create_task": ["#/properties/title"],
    "work.factionstandardagendaitem.create": ["#/properties/title"],
    "work.factionagendaitemattachment.create": ["#/properties/file/properties/name"],
    "work.factionagendaitem.record_decision": ["#/properties/decision_text", "#/properties/notes"],
    "work.factionprotocolentry.create": ["#/properties/content"],
    "work.factionprotocolentry.update": ["#/properties/content"],
    "session.paper.create": [
        "#/properties/reference",
        "#/properties/name",
        "#/properties/main_text",
        "#/properties/resolution_text",
        "#/properties/financial_impact_note",
    ],
    "session.paper.update": [
        "#/properties/reference",
        "#/properties/name",
        "#/properties/main_text",
        "#/properties/resolution_text",
        "#/properties/financial_impact_note",
    ],
    "session.paper.reject": ["#/properties/comment"],
    "session.paperversion.create": ["#/properties/note"],
    "session.cosignature.sign": ["#/properties/comment"],
    "session.cosignature.reject": ["#/properties/comment"],
    "session.file.upload": ["#/properties/upload"],
    "session.documenttemplate.save": ["#/properties/upload"],
    # Ablage (Issue #154)
    "session.file_plan.create": ["#/properties/kennzeichen", "#/properties/titel"],
    "session.file_plan.update": ["#/properties/kennzeichen", "#/properties/titel"],
    "session.record.create": ["#/properties/titel"],
    "session.record.update": ["#/properties/titel"],
    "session.record.upload": ["#/properties/upload"],
    "session.file.update": ["#/properties/name"],
    "session.file.replace": ["#/properties/upload"],
    "session.fileblob.purge": ["#/properties/reason"],
    # Vertraulich (Issue #774): Grund, wenn die Administration den Zugang wiederherstellt
    "session.confidential_access.recover": ["#/properties/reason"],
    "session.mandate_access.create": ["#/properties/obligation_evidence"],
    "session.circular_resolution.create": ["#/properties/title", "#/properties/resolution_text"],
    "session.circular_resolution.close": ["#/properties/result_note"],
    "session.resolution_forwarding.create": ["#/properties/recipient", "#/properties/note"],
    "session.implementation.update": ["#/properties/recipient", "#/properties/note", "#/properties/public_note"],
    "session.protocol.update": [
        "#/properties/content",
        "#/properties/content_np",
        "#/properties/chair_name",
        "#/properties/recorder_name",
        "#/properties/items/items/properties/protocol_note",
        "#/properties/items/items/properties/protocol_note_np",
        "#/properties/items/items/properties/resolution_text",
    ],
    "session.protocol.reject": ["#/properties/comment"],
    "session.protocol.approve": ["#/properties/approval_note"],
    "session.protocol_correction.propose": [
        "#/properties/reason",
        "#/properties/values/properties/resolution_text",
        "#/properties/values/properties/protocol_note",
        "#/properties/values/properties/resolution_text_np",
        "#/properties/values/properties/protocol_note_np",
        "#/properties/values/properties/content",
        "#/properties/values/properties/chair_name",
        "#/properties/values/properties/recorder_name",
        "#/properties/values/properties/content_np",
    ],
    "session.protocol_correction.reject": ["#/properties/note"],
    # Aufgaben, Termine, Support und Eigenes der Person in Work (Issue #1590)
    "work.task.create": [
        "#/properties/title",
        "#/properties/description",
        "#/properties/tags",
    ],
    "work.task.update": [
        "#/properties/title",
        "#/properties/description",
    ],
    "work.task.comment": ["#/properties/content"],
    "work.e2e_device.upload_keys": ["#/properties/keys"],
    "work.e2e_key.claim": ["#/properties/request"],
    "work.e2e_identity.upload": [
        "#/properties/signing_keys",
        "#/properties/signatures",
        "#/properties/password",
    ],
    "work.e2e_to_device.send": ["#/properties/messages"],
    "work.e2e_backup.create": ["#/properties/auth_data", "#/properties/password"],
    "work.e2e_backup.store_keys": ["#/properties/rooms"],
    "work.e2e_vault.store": ["#/properties/vault", "#/properties/password"],
    "work.task.add_encrypted_comment": ["#/properties/ciphertext"],
    "work.task.import": [
        "#/properties/filename",
        "#/properties/content",
    ],
    "work.task_attachment.create": ["#/properties/file"],
    "work.task_checklist_item.create": ["#/properties/title"],
    "work.task_label.create": ["#/properties/name"],
    "work.appointment.create": [
        "#/properties/title",
        "#/properties/location",
        "#/properties/video_url",
        "#/properties/description",
        "#/properties/calendar_uid",
        "#/properties/calendar_resource",
    ],
    "work.calendar_device.create": ["#/properties/name"],
    "work.appointment.update": [
        "#/properties/title",
        "#/properties/location",
        "#/properties/video_url",
        "#/properties/description",
    ],
    "work.appointment_poll.create": [
        "#/properties/title",
        "#/properties/location",
        "#/properties/description",
    ],
    "work.support_ticket.create": [
        "#/properties/subject",
        "#/properties/description",
        "#/properties/attachments",
    ],
    "work.support_ticket.reply": [
        "#/properties/content",
        "#/properties/attachments",
    ],
    "work.approval.decide": ["#/properties/comment"],
    "work.checklistitem.create": ["#/properties/title"],
    "work.comment.create": ["#/properties/content", "#/properties/selected_text", "#/properties/suggestion"],
    "work.encrypted_comment.create": [
        "#/properties/selected_text",
        "#/properties/suggestion",
        "#/properties/ciphertext",
    ],
    "work.document.create": ["#/properties/title", "#/properties/summary"],
    "work.document.save": [
        "#/properties/title",
        "#/properties/summary",
        "#/properties/content",
        "#/properties/change_summary",
    ],
    "work.document.save_live": [
        "#/properties/state",
        "#/properties/content",
    ],
    "work.template.create": [
        "#/properties/content_template",
        "#/properties/structure_hints",
        "#/properties/signature_block",
    ],
    "work.template.update": [
        "#/properties/content_template",
        "#/properties/structure_hints",
        "#/properties/signature_block",
    ],
    "work.document.create_from_inquiry": ["#/properties/seal"],
    "work.factionmeeting.create": [
        "#/properties/title",
        "#/properties/location",
        "#/properties/video_link",
        "#/properties/description",
    ],
    "work.factionagendaitem.update_notes": [
        "#/properties/html",
        "#/properties/state",
    ],
    "work.factionagendaitem.assign_tasks": [
        "#/properties/title",
    ],
    "work.factionagendaitem.add_in_session": [
        "#/properties/title",
        "#/properties/description",
    ],
    "work.factionmeeting.upload_internal_document": [
        "#/properties/file/properties/name",
    ],
    "work.factionmeeting.import_internal_items": [
        "#/properties/items/items/properties/number",
        "#/properties/items/items/properties/title",
    ],
    "work.document.import": ["#/properties/files"],
    "work.document_attachment.create": ["#/properties/files"],
    "work.document_attachment.rename": ["#/properties/filename"],
    # Sitzungsvorbereitung in Work (Issue #1590)
    "work.meeting_preparation.update_notes": ["#/properties/notes"],
    "work.agenda_item_position.save": ["#/properties/position_text", "#/properties/reasoning"],
    "work.agenda_private_note.save": ["#/properties/content"],
    "work.agenda_speech_note.save": [
        "#/properties/title",
        "#/properties/content",
    ],
    "work.agenda_item_note.create": ["#/properties/content"],
    "work.encrypted_agenda_item_note.create": ["#/properties/ciphertext"],
    "work.paper_comment.create": ["#/properties/content"],
    "work.supplementary_document.add_link": [
        "#/properties/title",
        "#/properties/url",
        "#/properties/description",
    ],
    "work.supplementary_document.upload": [
        "#/properties/file",
        "#/properties/title",
        "#/properties/description",
    ],
    "work.file_annotation.create": ["#/properties/content"],
    "work.task.create_from_agenda_item": ["#/properties/title"],
    # Übrige Seiten der Organisation und Profil (Issue #1590)
    "work.administration_contact.create": ["#/properties/label", "#/properties/email"],
    "work.council_party.create": [
        "#/properties/name",
        "#/properties/short_name",
        "#/properties/email",
        "#/properties/contact_name",
        "#/properties/contact_phone",
        "#/properties/color",
    ],
    "work.council_party.update": [
        "#/properties/name",
        "#/properties/short_name",
        "#/properties/email",
        "#/properties/contact_name",
        "#/properties/contact_phone",
        "#/properties/color",
    ],
    "work.organization.update_mail_delivery": [
        "#/properties/smtp_host",
        "#/properties/smtp_username",
        "#/properties/smtp_from_email",
        "#/properties/smtp_from_name",
        "#/properties/smtp_password",
    ],
    "work.profile.update": [
        "#/properties/first_name",
        "#/properties/last_name",
        "#/properties/phone",
        "#/properties/avatar",
    ],
    "work.profile.update_visibility": ["#/properties/bio", "#/properties/contact_signal"],
    "work.push_device.register": ["#/properties/endpoint", "#/properties/name"],
    "work.absence.create": ["#/properties/reason"],
    "work.membership.leave": ["#/properties/password"],
    "work.change_request.submit": ["#/properties/reason"],
    "work.change_request.reject": ["#/properties/comment"],
    "session.housetemplate.create": [
        "#/properties/name",
        "#/properties/sender_line",
        "#/properties/header_text",
        "#/properties/footer_text",
        "#/properties/sections/items/properties/title",
        "#/properties/sections/items/properties/template_text",
    ],
    "session.housetemplate.update": [
        "#/properties/name",
        "#/properties/sender_line",
        "#/properties/header_text",
        "#/properties/footer_text",
        "#/properties/sections/items/properties/title",
        "#/properties/sections/items/properties/template_text",
    ],
    "session.paper.save_content": ["#/properties/content_html"],
    "session.paperkind.create": ["#/properties/name", "#/properties/short_name"],
    "session.paperkind.update": ["#/properties/name", "#/properties/short_name"],
}

#: Genauer Zuschnitt der Inhaltsfelder: jedes Feld, das am Ende einen Wert trägt, mit ``maxLength``.
#: Ein neues Unterfeld (etwa unter ``submitter``) oder eine höhere Grenze ist eine bewusste Entscheidung.
INHALTSBLAETTER: dict[str, dict[str, int | None]] = {
    # Entschädigung 2.0 (Issue #152)
    "session.full_export.create": {"#/properties/openpgp_key": 65536},
    "work.full_export.create": {"#/properties/openpgp_key": 65536},
    "session.allowance_claim.submit": {
        "#/properties/menge": 20,
        "#/properties/betrag": 20,
        "#/properties/beschreibung": 200,
        "#/properties/upload/properties/name": 255,
        "#/properties/upload/properties/size": None,
        "#/properties/upload/properties/sha256": None,
    },
    "session.allowance_claim.accept": {
        "#/properties/menge": 20,
        "#/properties/betrag": 20,
        "#/properties/anmerkung": 500,
    },
    "session.allowance_claim.reject": {"#/properties/anmerkung": 500},
    "session.allowance.add": {
        "#/properties/betrag": 20,
        "#/properties/menge": 20,
        "#/properties/einzelsatz": 20,
        "#/properties/beschreibung": 200,
    },
    "session.allowance.update": {
        "#/properties/betrag": 20,
        "#/properties/menge": 20,
        "#/properties/einzelsatz": 20,
        "#/properties/beschreibung": 200,
    },
    "session.allowance_profile.save": {
        "#/properties/kreditornummer": 40,
        "#/properties/stundensatz": 20,
        "#/properties/arbeitgeber_name": 200,
        "#/properties/arbeitgeber_iban": 42,
        "#/properties/arbeitgeber_bic": 11,
        "#/properties/entfernung_km": 20,
    },
    "session.faction_meeting.reject": {"#/properties/anmerkung": 2000},
    "session.faction_meeting.report": {"#/properties/bezeichnung": 200},
    "session.faction_meeting.submit": {"#/properties/bezeichnung": 200},
    "session.faction_meeting.update": {"#/properties/bezeichnung": 200},
    "submission.submit": {
        "#/properties/title": 500,
        "#/properties/resolution_proposal": 50000,
        "#/properties/justification": 50000,
        "#/properties/financial_impact": 10000,
        "#/properties/urgency_reason": 5000,
        "#/properties/submitter/properties/name": 200,
        "#/properties/submitter/properties/email": 254,
        "#/properties/submitter/properties/phone": 50,
        "#/properties/co_signers/items": 200,
        "#/properties/co_signers_text": 5000,
        "#/properties/attachments/items/properties/name": 255,
        "#/properties/attachments/items/properties/size": None,
        "#/properties/attachments/items/properties/sha256": None,
    },
    "attendance.respond": {"#/properties/reason": 2000},
    "session.application.convert": {"#/properties/name": 500},
    "session.application.process": {"#/properties/processing_notes": 20000},
    "session.application.answer": {
        "#/properties/text": 50000,
        "#/properties/upload/properties/name": 255,
        "#/properties/upload/properties/size": None,
        "#/properties/upload/properties/sha256": None,
    },
    "session.application_station.request": {"#/properties/question": 5000},
    "session.application_station.complete": {"#/properties/opinion": 20000, "#/properties/result": 1000},
    "session.application_progress.report": {"#/properties/message": 2000},
    "session.response_period.save": {"#/properties/source": 200},
    "session.minutes_draft.propose": {
        "#/properties/items/items/properties/draft_text": 100000,
        "#/properties/items/items/properties/resolution_text": 20000,
    },
    "session.textblock.create": {"#/properties/title": 200, "#/properties/content": 20000},
    "session.textblock.update": {"#/properties/title": 200, "#/properties/content": 20000},
    "session.standard_agenda_item.create": {"#/properties/name": 500},
    "session.standard_agenda_item.update": {"#/properties/name": 500},
    "session.person.create": {
        "#/properties/title": 50,
        "#/properties/form_of_address": 50,
        "#/properties/given_name": 100,
        "#/properties/family_name": 100,
        "#/properties/email": 254,
        "#/properties/contact_consent_evidence": 255,
        "#/properties/phone": 100,
        "#/properties/address": 1000,
        "#/properties/bank_account_holder": 200,
        "#/properties/bank_iban": 42,
        "#/properties/bank_bic": 15,
    },
    "session.person.update": {
        "#/properties/title": 50,
        "#/properties/form_of_address": 50,
        "#/properties/given_name": 100,
        "#/properties/family_name": 100,
        "#/properties/email": 254,
        "#/properties/contact_consent_evidence": 255,
        "#/properties/phone": 100,
        "#/properties/address": 1000,
        "#/properties/bank_account_holder": 200,
        "#/properties/bank_iban": 42,
        "#/properties/bank_bic": 15,
    },
    "session.attendance_disruption.create": {"#/properties/note": 255},
    "session.attendance_disruption.update": {"#/properties/note": 255},
    "session.device.issue": {"#/properties/note": 500},
    "session.device_grant.create": {"#/properties/note": 500},
    "session.invitation.send": {"#/properties/subject": 500, "#/properties/message": 20000},
    "session.invitation.record_response": {"#/properties/reason": 2000},
    "work.template.create_from_document": {
        "#/properties/name": 200,
        "#/properties/letterhead_name": 200,
        "#/properties/omit_letterhead_texts/items": 500,
    },
    "work.invitation.create": {"#/properties/email": 254, "#/properties/message": 2000},
    "work.guest.invite": {"#/properties/email": 254, "#/properties/message": 2000},
    "work.guest.resend_access": {"#/properties/message": 500},
    "work.membership.reject_registration": {"#/properties/reason": 1000},
    "session.privacy_settings.save": {"#/properties/notice": 20000},
    "session.invitation.create": {"#/properties/email": 254},
    "session.meeting.create": {
        "#/properties/name": 500,
        "#/properties/location": 500,
        "#/properties/room": 100,
        "#/properties/format_reason": 5000,
        "#/properties/public_access_url": 500,
        "#/properties/public_access_note": 500,
        "#/properties/invitation_text": 20000,
        "#/properties/remote_access": 2000,
    },
    "session.meeting.update": {
        "#/properties/name": 500,
        "#/properties/location": 500,
        "#/properties/room": 100,
        "#/properties/format_reason": 5000,
        "#/properties/public_access_url": 500,
        "#/properties/public_access_note": 500,
        "#/properties/invitation_text": 20000,
        "#/properties/remote_access": 2000,
        "#/properties/cancellation_reason": 5000,
    },
    "session.meeting.create_series": {"#/properties/name": 500, "#/properties/location": 500, "#/properties/room": 100},
    "session.agendaitem.create": {"#/properties/name": 500},
    "session.agendaitem.update": {"#/properties/name": 500},
    "session.agendaitem.withdraw": {"#/properties/reason": 5000},
    "session.attendance.update": {"#/properties/notes": 5000},
    "session.attendance_disruption.report": {"#/properties/note": 255},
    # Fraktionssitzungen (Issue #1590)
    "work.factionmeeting.delete": {"#/properties/confirmation": 500, "#/properties/reason": 2000},
    "work.factionmeeting.update": {
        "#/properties/title": 200,
        "#/properties/description": 50000,
        "#/properties/location": 500,
        "#/properties/video_link": 2000,
    },
    "work.factionattendance.respond": {"#/properties/response_message": 2000},
    "work.factionattendance.add": {"#/properties/guest_name": 200},
    "work.organization_share.create": {"#/properties/short_name": 100, "#/properties/person": 254},
    "work.factionagendaitem.create": {"#/properties/title": 500, "#/properties/description": 100000},
    "work.factionagendaitem.update": {"#/properties/title": 500, "#/properties/description": 100000},
    "work.factionagendaitem.delete": {"#/properties/confirmation": 500},
    "work.factionagendaitem.propose": {"#/properties/title": 500, "#/properties/description": 100000},
    "work.factionagendaitem.accept": {"#/properties/number": 20},
    "work.factionagendaitem.reject": {"#/properties/reason": 2000},
    "work.factionagendaitem.add_link": {"#/properties/label": 200, "#/properties/url": 2000},
    "work.factionagendaitem.create_task": {"#/properties/title": 200},
    "work.factionstandardagendaitem.create": {"#/properties/title": 500},
    "work.factionagendaitemattachment.create": {"#/properties/file/properties/name": 255},
    "work.factionagendaitem.record_decision": {"#/properties/decision_text": 20000, "#/properties/notes": 20000},
    "work.factionprotocolentry.create": {"#/properties/content": 50000},
    "work.factionprotocolentry.update": {"#/properties/content": 50000},
    "session.paper.create": {
        "#/properties/reference": 100,
        "#/properties/name": 500,
        "#/properties/main_text": 1000000,
        "#/properties/resolution_text": 200000,
        "#/properties/financial_impact_note": 20000,
    },
    "session.paper.update": {
        "#/properties/reference": 100,
        "#/properties/name": 500,
        "#/properties/main_text": 1000000,
        "#/properties/resolution_text": 200000,
        "#/properties/financial_impact_note": 20000,
    },
    "session.paper.reject": {"#/properties/comment": 5000},
    "session.paperversion.create": {"#/properties/note": 300},
    "session.cosignature.sign": {"#/properties/comment": 5000},
    "session.cosignature.reject": {"#/properties/comment": 5000},
    "session.file.upload": {
        "#/properties/upload/properties/name": 255,
        "#/properties/upload/properties/size": None,
        "#/properties/upload/properties/sha256": None,
    },
    "session.documenttemplate.save": {
        "#/properties/upload/properties/name": 255,
        "#/properties/upload/properties/size": None,
        "#/properties/upload/properties/sha256": None,
    },
    "session.record.upload": {
        "#/properties/upload/properties/name": 255,
        "#/properties/upload/properties/size": None,
        "#/properties/upload/properties/sha256": None,
    },
    "session.file_plan.create": {"#/properties/kennzeichen": 40, "#/properties/titel": 200},
    "session.file_plan.update": {"#/properties/kennzeichen": 40, "#/properties/titel": 200},
    "session.record.create": {"#/properties/titel": 200},
    "session.record.update": {"#/properties/titel": 200},
    "session.file.update": {"#/properties/name": 500},
    "session.file.replace": {
        "#/properties/upload/properties/name": 255,
        "#/properties/upload/properties/size": None,
        "#/properties/upload/properties/sha256": None,
    },
    "session.fileblob.purge": {"#/properties/reason": 2000},
    "session.confidential_access.recover": {"#/properties/reason": 300},
    "session.mandate_access.create": {"#/properties/obligation_evidence": 255},
    "session.circular_resolution.create": {"#/properties/title": 500, "#/properties/resolution_text": 50000},
    "session.circular_resolution.close": {"#/properties/result_note": 5000},
    "session.resolution_forwarding.create": {"#/properties/recipient": 255, "#/properties/note": 5000},
    "session.implementation.update": {
        "#/properties/recipient": 255,
        "#/properties/note": 10000,
        "#/properties/public_note": 2000,
    },
    "session.protocol.update": {
        "#/properties/content": 500000,
        "#/properties/content_np": 500000,
        "#/properties/chair_name": 255,
        "#/properties/recorder_name": 255,
        "#/properties/items/items/properties/protocol_note": 200000,
        "#/properties/items/items/properties/protocol_note_np": 200000,
        "#/properties/items/items/properties/resolution_text": 100000,
    },
    "session.protocol.reject": {"#/properties/comment": 2000},
    "session.protocol.approve": {"#/properties/approval_note": 2000},
    "session.protocol_correction.propose": {
        "#/properties/reason": 2000,
        "#/properties/values/properties/resolution_text": 100000,
        "#/properties/values/properties/protocol_note": 200000,
        "#/properties/values/properties/resolution_text_np": 100000,
        "#/properties/values/properties/protocol_note_np": 200000,
        "#/properties/values/properties/content": 500000,
        "#/properties/values/properties/chair_name": 255,
        "#/properties/values/properties/recorder_name": 255,
        "#/properties/values/properties/content_np": 500000,
    },
    "session.protocol_correction.reject": {"#/properties/note": 2000},
    # Aufgaben, Termine, Support und Eigenes der Person in Work (Issue #1590)
    "work.task.create": {
        "#/properties/title": 200,
        "#/properties/description": 2000,
        "#/properties/tags/items": 100,
    },
    "work.task.update": {
        "#/properties/title": 200,
        "#/properties/description": 2000,
    },
    "work.task.comment": {
        "#/properties/content": 10000,
    },
    "work.e2e_device.upload_keys": {
        "#/properties/keys": 200000,
    },
    "work.e2e_key.claim": {
        "#/properties/request": 200000,
    },
    "work.e2e_identity.upload": {
        "#/properties/signing_keys": 20000,
        "#/properties/signatures": 200000,
        "#/properties/password": 1000,
    },
    "work.e2e_to_device.send": {
        "#/properties/messages": 1000000,
    },
    "work.e2e_backup.create": {
        "#/properties/auth_data": 4000,
        "#/properties/password": 1000,
    },
    "work.e2e_backup.store_keys": {
        "#/properties/rooms": 2000000,
    },
    "work.e2e_vault.store": {
        "#/properties/vault": 16384,
        "#/properties/password": 1000,
    },
    "work.task.add_encrypted_comment": {
        "#/properties/ciphertext": 65536,
    },
    "work.task.import": {
        "#/properties/filename": 255,
        "#/properties/content": 5242880,
    },
    "work.task_attachment.create": {
        "#/properties/file/properties/name": 255,
        "#/properties/file/properties/size": None,
        "#/properties/file/properties/sha256": None,
    },
    "work.task_checklist_item.create": {
        "#/properties/title": 300,
    },
    "work.task_label.create": {
        "#/properties/name": 50,
    },
    "work.appointment.create": {
        "#/properties/title": 200,
        "#/properties/location": 500,
        "#/properties/video_url": 500,
        "#/properties/description": 5000,
        "#/properties/calendar_uid": 255,
        "#/properties/calendar_resource": 255,
    },
    "work.calendar_device.create": {
        "#/properties/name": 100,
    },
    "work.appointment.update": {
        "#/properties/title": 200,
        "#/properties/location": 500,
        "#/properties/video_url": 500,
        "#/properties/description": 5000,
    },
    "work.appointment_poll.create": {
        "#/properties/title": 200,
        "#/properties/location": 500,
        "#/properties/description": 5000,
    },
    "work.support_ticket.create": {
        "#/properties/subject": 500,
        "#/properties/description": 20000,
        "#/properties/attachments/items/properties/name": 255,
        "#/properties/attachments/items/properties/size": None,
        "#/properties/attachments/items/properties/sha256": None,
    },
    "work.support_ticket.reply": {
        "#/properties/content": 20000,
        "#/properties/attachments/items/properties/name": 255,
        "#/properties/attachments/items/properties/size": None,
        "#/properties/attachments/items/properties/sha256": None,
    },
    "work.approval.decide": {"#/properties/comment": 10000},
    "work.checklistitem.create": {"#/properties/title": 300},
    "work.comment.create": {
        "#/properties/content": 20000,
        "#/properties/selected_text": 20000,
        "#/properties/suggestion": 10000,
    },
    "work.encrypted_comment.create": {
        "#/properties/selected_text": 20000,
        "#/properties/suggestion": 10000,
        "#/properties/ciphertext": 65536,
    },
    "work.document.create": {"#/properties/title": 500, "#/properties/summary": 20000},
    "work.document.save": {
        "#/properties/title": 500,
        "#/properties/summary": 20000,
        "#/properties/content": 5000000,
        "#/properties/change_summary": 500,
    },
    "work.document.save_live": {
        "#/properties/state": 16777216,
        "#/properties/content": 16777216,
    },
    "work.template.create": {
        "#/properties/content_template": 200000,
        "#/properties/structure_hints": 20000,
        "#/properties/signature_block": 20000,
    },
    "work.template.update": {
        "#/properties/content_template": 200000,
        "#/properties/structure_hints": 20000,
        "#/properties/signature_block": 20000,
    },
    "work.document.create_from_inquiry": {"#/properties/seal": 100000},
    "work.factionmeeting.create": {
        "#/properties/title": 200,
        "#/properties/location": 500,
        "#/properties/video_link": 2000,
        "#/properties/description": 50000,
    },
    "work.factionagendaitem.update_notes": {
        "#/properties/html": 200000,
        "#/properties/state": 4000000,
    },
    "work.factionagendaitem.assign_tasks": {
        "#/properties/title": 200,
    },
    "work.factionagendaitem.add_in_session": {
        "#/properties/title": 500,
        "#/properties/description": 100000,
    },
    "work.factionmeeting.upload_internal_document": {
        "#/properties/file/properties/name": 255,
    },
    "work.factionmeeting.import_internal_items": {
        "#/properties/items/items/properties/number": 20,
        "#/properties/items/items/properties/title": 500,
    },
    # Sitzungsvorbereitung in Work (Issue #1590)
    "work.meeting_preparation.update_notes": {
        "#/properties/notes": 200000,
    },
    "work.agenda_item_position.save": {
        "#/properties/position_text": 200,
        "#/properties/reasoning": 50000,
    },
    "work.agenda_private_note.save": {
        "#/properties/content": 200000,
    },
    "work.agenda_speech_note.save": {
        "#/properties/title": 200,
        "#/properties/content": 1000000,
    },
    "work.encrypted_agenda_item_note.create": {
        "#/properties/ciphertext": 65536,
    },
    "work.agenda_item_note.create": {
        "#/properties/content": 50000,
    },
    "work.paper_comment.create": {
        "#/properties/content": 50000,
    },
    "work.supplementary_document.add_link": {
        "#/properties/title": 255,
        "#/properties/url": 200,
        "#/properties/description": 10000,
    },
    "work.supplementary_document.upload": {
        "#/properties/file/properties/name": 255,
        "#/properties/file/properties/size": None,
        "#/properties/file/properties/sha256": None,
        "#/properties/title": 255,
        "#/properties/description": 10000,
    },
    "work.file_annotation.create": {
        "#/properties/content": 50000,
    },
    "work.task.create_from_agenda_item": {
        "#/properties/title": 200,
    },
    "work.document.import": {
        "#/properties/files/items/properties/name": 255,
        "#/properties/files/items/properties/size": None,
        "#/properties/files/items/properties/sha256": None,
    },
    "work.document_attachment.create": {
        "#/properties/files/items/properties/name": 255,
        "#/properties/files/items/properties/size": None,
        "#/properties/files/items/properties/sha256": None,
    },
    "work.document_attachment.rename": {"#/properties/filename": 255},
    # Übrige Seiten der Organisation und Profil (Issue #1590)
    "work.administration_contact.create": {"#/properties/label": 200, "#/properties/email": 254},
    "work.council_party.create": {
        "#/properties/name": 200,
        "#/properties/short_name": 20,
        "#/properties/email": 254,
        "#/properties/contact_name": 200,
        "#/properties/contact_phone": 50,
        "#/properties/color": 20,
    },
    "work.council_party.update": {
        "#/properties/name": 200,
        "#/properties/short_name": 20,
        "#/properties/email": 254,
        "#/properties/contact_name": 200,
        "#/properties/contact_phone": 50,
        "#/properties/color": 20,
    },
    "work.organization.update_mail_delivery": {
        "#/properties/smtp_host": 200,
        "#/properties/smtp_username": 200,
        "#/properties/smtp_from_email": 254,
        "#/properties/smtp_from_name": 200,
        "#/properties/smtp_password": 1000,
    },
    "work.profile.update": {
        "#/properties/first_name": 150,
        "#/properties/last_name": 150,
        "#/properties/phone": 50,
        "#/properties/avatar/properties/name": 255,
        "#/properties/avatar/properties/size": None,
        "#/properties/avatar/properties/sha256": None,
    },
    "work.profile.update_visibility": {"#/properties/bio": 500, "#/properties/contact_signal": 100},
    "work.push_device.register": {"#/properties/endpoint": 1000, "#/properties/name": 120},
    "work.absence.create": {"#/properties/reason": 500},
    "work.membership.leave": {"#/properties/password": 1000},
    "work.change_request.submit": {"#/properties/reason": 5000},
    "work.change_request.reject": {"#/properties/comment": 2000},
    "session.housetemplate.create": {
        "#/properties/name": 100,
        "#/properties/sender_line": 200,
        "#/properties/header_text": 1000,
        "#/properties/footer_text": 1000,
        "#/properties/sections/items/properties/title": 200,
        "#/properties/sections/items/properties/template_text": 5000,
    },
    "session.housetemplate.update": {
        "#/properties/name": 100,
        "#/properties/sender_line": 200,
        "#/properties/header_text": 1000,
        "#/properties/footer_text": 1000,
        "#/properties/sections/items/properties/title": 200,
        "#/properties/sections/items/properties/template_text": 5000,
    },
    "session.paper.save_content": {"#/properties/content_html": 5000000},
    "session.paperkind.create": {"#/properties/name": 100, "#/properties/short_name": 20},
    "session.paperkind.update": {"#/properties/name": 100, "#/properties/short_name": 20},
}

#: Die einzigen Muster in den ausgelieferten Schemas. „Verankert und ohne Leerraum“ schließt Sätze
#: aus, nicht jedes Wort (``patterns.py``); ein neues Muster ist deshalb eine bewusste Entscheidung.
MUSTER: dict[str, int] = {
    "^[a-z][A-Za-z0-9_]{0,63}$": 64,  # Feldname im kanonischen Modell bzw. im Fachmodul
    "^[a-z][a-z0-9_]{0,31}$": 32,  # Code
    # Fester Fehlercode eines Ausgangsadapters, so lang wie ``hub.adapters.ausgang.MAX_CODE`` (session.record.reject,
    # Issue #154); Session speichert einen unbekannten Code als sonstiges
    "^[a-z][a-z0-9_]{0,39}$": 40,
    "^[0-9a-f]{64}$": 64,  # SHA-256
    "^SG-[0-9]{4}-[0-9]{4,6}$": 14,  # Eingangsnummer
    "^SG-[0-9]{4}-[0-9]{4,8}$": 16,  # Referenz eines Zahlungsauftrags (session.payment.ordered, Issue #593)
    "^SG-[0-9]{4}-[0-9]{4,8}-[0-9]{4,8}$": 25,  # Kennung einer Überweisung im Kontoauszug (Issue #593)
    "^[0-9]{1,10}[.][0-9]{2}$": 13,  # Betrag einer Buchung aus dem Kontoauszug (Issue #593)
    "^[0-9A-Za-z][0-9A-Za-z/_.-]{0,39}$": 40,  # Belegnummer im Finanzverfahren (Issue #593)
    "^[0-9A-Za-z]{0,10}$": 10,  # Sachkonto oder Kostenstelle im Finanzverfahren (Issue #593)
    "^[0-9A-Za-z]{0,4}$": 4,  # Buchungskreis (Issue #593)
    "^[0-9A-Z]{0,2}$": 2,  # Belegart (Issue #593)
    "^[0-9]{1,3}(?:[.][0-9]{1,3}){0,3}$": 15,  # TOP-Nummer in Normalform (Live-Übertragung, Issue #915)
    "^[0-2][0-9]:[0-5][0-9]$": 5,  # Uhrzeit HH:MM (Störungsvermerke, Anwesenheit, Jahresplanung, Issue #1589)
    "^[0-9][0-9.,]{0,11}$": 12,  # Betrag wie auf der Seite, etwa 1.000,50 (Endgeräte-Zuschuss, Issue #1589)
    "^[a-z][a-z0-9_]{0,31}[.][a-z][a-z0-9_]{0,31}$": 65,  # Code eines Rechts in Work (#1590), Session (#775)
    "^[A-Za-z0-9_-]{8,255}$": 255,  # Token aus einem Link, etwa einer Einladung (Issue #1590)
    "^[A-Za-z0-9_-]{1,128}$": 128,  # Token eines Links (Annahme einer Einladung, Issue #1589)
    "^[A-Za-z0-9._:-]{1,255}$": 255,  # Token des Rückmeldelinks zur Ladung (Issue #541)
    "^[A-Za-z0-9-]{8,64}$": 64,  # Kennung eines Editorfensters (Work, Issue #1018)
    "^[0-9a-f]{16}$": 16,  # Stand der Notizen eines TOPs (Fingerabdruck, Sitzungsansicht, Issue #1590)
    # Gruppe für Aufgaben aus dem TOP: alle, rolle:<Kennung> oder thema:<Kennung> (Issue #1590)
    "^(?:alle|(?:rolle|thema):[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$": 42,
    # Kennung einer Vorlage oder leer: Bindung eines Ende-zu-Ende verschlüsselten Beitrags (Issue #1697)
    "^(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?$": 36,
    "^[a-z0-9_-]{0,60}$": 60,  # Schlüssel einer Schrift der Hausvorlage (Issue #150)
    "^[a-z][a-z_]{0,39}$": 40,  # Kennung eines Abschnitts der Vorlagenart bzw. Hausvorlage (Issue #150)
    "^[A-Za-z0-9_=-]{80,100}$": 100,  # Öffentlicher Schlüssel eines Browsers für Push-Mitteilungen (Issue #1987)
    "^[A-Za-z0-9_=-]{20,30}$": 30,  # Geheimnis des Abonnements für Push-Mitteilungen (Issue #1987)
}

_FELDNAME = re.compile(r"[a-z][a-z0-9_]{0,39}")
_ALLE = sorted(STARTUMFANG)


@pytest.fixture(scope="module")
def register() -> Registry:
    get_registry.cache_clear()
    return get_registry()


def _vertrag(register: Registry, name: str) -> Contract:
    return register.latest(name)


def test_register_enthaelt_genau_den_startumfang(register: Registry) -> None:
    # Die Art je Typ steht in STARTUMFANG; feste Zähler hier ließen jede PR mit neuen Verträgen mit jeder anderen
    # kollidieren.
    for art in (EVENT, COMMAND):
        assert set(register.names(art)) == {name for name, (typ, _, _) in STARTUMFANG.items() if typ == art}
    assert set(register.names()) == set(STARTUMFANG)
    assert all(register.versions(name) == (1,) for name in STARTUMFANG)


@pytest.mark.parametrize("name", _ALLE)
def test_art_eigentuemer_und_sichtbarkeit_je_typ(register: Registry, name: str) -> None:
    art, eigentuemer, sichtbarkeit = STARTUMFANG[name]
    vertrag = _vertrag(register, name)
    assert (vertrag.kind, vertrag.owner, vertrag.visibility) == (art, eigentuemer, sichtbarkeit)


@pytest.mark.parametrize("name", _ALLE)
def test_keine_freitextfelder_bei_nichtoeffentlich_und_personenbezogen(register: Registry, name: str) -> None:
    vertrag = _vertrag(register, name)
    if vertrag.visibility & RESTRICTED_VISIBILITIES:
        assert free_text_paths(vertrag.schema, skip_content=vertrag.kind == COMMAND) == []
    assert content_paths(vertrag.schema) == INHALTSFELDER.get(name, [])


@pytest.mark.parametrize("name", _ALLE)
def test_zuschnitt_der_inhaltsfelder_steht_fest(register: Registry, name: str) -> None:
    assert content_leaves(_vertrag(register, name).schema) == INHALTSBLAETTER.get(name, {})


def test_muster_der_ausgelieferten_schemas_stehen_fest(register: Registry) -> None:
    verwendet = {muster for vertrag in register for muster in _muster(vertrag.schema)}
    assert verwendet == set(MUSTER)
    assert {muster: max_length(muster) for muster in verwendet} == MUSTER
    assert all(excludes_whitespace(muster) for muster in verwendet)
    assert max(MUSTER.values()) <= IDENTIFIER_MAX_LENGTH


def _muster(knoten: object) -> Iterator[str]:
    """Alle Muster eines Schemas: ``pattern`` an Werten und Feldnamen, Schlüssel von ``patternProperties``."""
    if isinstance(knoten, list):
        for eintrag in knoten:
            yield from _muster(eintrag)
    if not isinstance(knoten, dict):
        return
    if isinstance(knoten.get("pattern"), str):
        yield knoten["pattern"]
    if isinstance(knoten.get("patternProperties"), dict):
        yield from knoten["patternProperties"]
    for schluessel, wert in knoten.items():
        if schluessel != "examples":
            yield from _muster(wert)


@pytest.mark.parametrize("name", [name for name in _ALLE if STARTUMFANG[name][0] == EVENT])
def test_ereignisse_enthalten_nur_kennungen_codes_und_feldnamen(register: Registry, name: str) -> None:
    """Auch öffentliche und interne Ereignisse tragen keine Inhalte (Nutzlast minimal)."""
    assert free_text_paths(_vertrag(register, name).schema) == []


@pytest.mark.parametrize("name", [name for name in _ALLE if OE in STARTUMFANG[name][2]])
def test_oeffentliche_ereignisse_nennen_keine_einreichung(register: Registry, name: str) -> None:
    """
    Die Kennung einer Einreichung ist nichtöffentlich. Ein Ereignis, das öffentlich sein darf, führt
    sie nicht; den Bezug zur Einreichung meldet ``ris.paper.created`` (nur nichtöffentlich).
    """
    assert "submission" not in _vertrag(register, name).schema["properties"]
    assert "submission" in _vertrag(register, "ris.paper.created").schema["properties"]


@pytest.mark.parametrize("name", _ALLE)
def test_aufbau_der_nutzlast(register: Registry, name: str) -> None:
    schema = _vertrag(register, name).schema
    felder = schema["properties"]
    assert set(schema["required"]) <= set(felder), "Pflichtfelder müssen beschrieben sein"
    # Feldnamen erscheinen so auch in Fehlermeldungen (validation._SAFE_KEY).
    assert all(_FELDNAME.fullmatch(feld) for feld in felder)
    assert all(isinstance(definition.get("description"), str) for definition in felder.values())


@pytest.mark.parametrize("name", _ALLE)
def test_beispiele_sind_gueltig(register: Registry, name: str) -> None:
    vertrag = _vertrag(register, name)
    assert vertrag.examples
    for beispiel in vertrag.examples:
        if vertrag.kind == COMMAND:
            register.validate_command(name, vertrag.version, beispiel)
        else:
            register.validate_payload(name, vertrag.version, beispiel)


@pytest.mark.parametrize("name", [name for name in _ALLE if STARTUMFANG[name][0] == EVENT])
def test_beispiele_ergeben_gueltige_ereignisse_in_jeder_sichtbarkeit(register: Registry, name: str) -> None:
    vertrag = _vertrag(register, name)
    for sichtbarkeit in sorted(vertrag.visibility):
        for beispiel in vertrag.examples:
            register.validate_event(_ereignis(vertrag, sichtbarkeit, beispiel))


def _ereignis(vertrag: Contract, sichtbarkeit: str, nutzlast: dict[str, Any]) -> Envelope:
    return Envelope(
        type=vertrag.name,
        version=vertrag.version,
        aggregate_type="Paper",
        aggregate_id=uuid.uuid4(),
        tenant_ref=f"session:{uuid.uuid4()}",
        visibility=sichtbarkeit,
        payload=nutzlast,
    )
