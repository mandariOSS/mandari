# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Befehle nur für die Person selbst (Sicherheitsprüfung des OpenID-Connect-Anbieters, Issue #1206).

Zugänge und Token, Rollen und Rechte, Einladungen, Sicherheits- und Löscheinstellungen, Datenexporte und
Bankverbindungen sendet nur die Person selbst, über die Oberfläche oder die Schnittstelle mit ihrer Browser-Sitzung.
Eine Anwendung mit Access-Token bekommt 403, auch wenn die Person das Recht hat. Sonst könnte sich eine Anwendung,
der eine Verwaltungsperson zugestimmt hat, einen Zugang anlegen, der ihren Widerruf übersteht.
"""

from __future__ import annotations

from typing import Any

import pytest

from apps.common.feldverschluesselung import filtern
from apps.tenants.models import UserInvitation
from hub.commands import channel, get_dispatcher

from .befehlshilfen import api, mit_token

#: Die vollständige Liste. Ein neuer Befehl dieser Art gehört hierher und an ``befehl(…, nur_person=True)``.
ERWARTET = {
    # Session
    "session.allowance_profile.save",
    "session.api_token.create",
    "session.api_token.renew",
    "session.api_token.revoke",
    # Kreis einer vertraulichen Unterlage (Issue #774)
    "session.confidential_access.recover",
    "session.confidential_access.save",
    "session.delegation.create",
    "session.delegation.revoke",
    # Zugang zum DMS (Benutzer und Kennwort der Anbindung, #154)
    "session.dms_connection.configure",
    "session.fileblob.purge",
    "session.filing_settings.save",
    # Zugang zum Finanzverfahren (Benutzer und Kennwort der Kommunikationsvereinbarung, #593)
    "session.finance_connection.configure",
    "session.four_eyes.configure",
    # Gesamtexport (Issue #1795): alle Daten des Mandanten bzw. der Organisation in einem Paket
    "session.full_export.create",
    "session.full_export.delete",
    # Mandatskonten (Issue #1899): Einladung, Annahme und Verknüpfung von Person und Konto
    "session.mandate_access.create",
    "session.mandate_access.revoke",
    "session.mandate_account.accept",
    "session.mandate_account.invite",
    "session.mandate_account.unlink",
    "session.mandate_account.withdraw",
    "session.mandate_api.save",
    "session.mandate_rules.save",
    "session.oparl_access.save",
    "session.privacy_purge.run",
    "session.privacy_settings.save",
    "session.protocol_approval.configure",
    "session.protocol_service.configure",
    "session.role.create",
    "session.role.delete",
    "session.role.update",
    "session.role_assignment.create",
    "session.role_assignment.revoke",
    "session.scoped_permissions.save",
    "session.sepa_debtor.save",
    "session.sso.configure",
    "session.two_factor_policy.save",
    "session.user.assign_roles",
    "session.user.deactivate",
    "session.user.reactivate",
    # Work
    "work.application.create",
    "work.application.delete",
    "work.application.lock",
    "work.application.renew_secret",
    "work.application.unlock",
    "work.appointment_poll.share_link",
    "work.calendar_device.create",
    "work.calendar_device.delete",
    "work.calendar_feed.regenerate",
    "work.coalition.accept",
    "work.coalition.create",
    "work.coalition.invite",
    "work.coalition.leave",
    "work.coalition.rename",
    "work.data_export.create",
    "work.data_export.delete",
    # Live-Bearbeitung im Editor: ohne Konfliktprüfung, Anwendungen speichern mit work.document.save (Issue #1590)
    "work.document.save_live",
    "work.e2e_backup.create",
    "work.e2e_backup.discard_previous",
    "work.e2e_backup.store_keys",
    "work.e2e_device.delete",
    "work.e2e_device.upload_keys",
    "work.e2e_identity.upload",
    "work.e2e_key.claim",
    "work.e2e_to_device.acknowledge",
    "work.e2e_to_device.send",
    "work.e2e_vault.store",
    "work.encrypted_agenda_item_note.create",
    "work.encrypted_comment.create",
    "work.full_export.create",
    "work.full_export.delete",
    "work.guest.invite",
    "work.guest.resend_access",
    "work.invitation.cancel",
    "work.invitation.create",
    "work.invitation.resend",
    "work.membership.approve_registration",
    "work.membership.assign_roles",
    "work.membership.cancel_deletion",
    "work.membership.deactivate",
    "work.membership.reactivate",
    "work.membership.reject_registration",
    "work.membership.remove",
    "work.membership.schedule_deletion",
    "work.membership.update_permissions",
    "work.organization.configure_encryption",
    "work.organization.configure_registration",
    "work.organization.transfer_ownership",
    "work.organization.update_mail_delivery",
    "work.organization.update_discoverability",
    "work.organization.update_trash_retention",
    "work.organization.update_security",
    "work.public_api_access.regenerate_token",
    "work.public_api_access.update",
    # Push auf dem Gerät dieser Anmeldung (Issue #1987): das Ziel der Mitteilungen bestimmt nur die Person selbst
    "work.push_device.register",
    "work.push_device.remove",
    "work.push_device.test",
    "work.push_device.update",
    "work.role.create",
    "work.role.delete",
    "work.role.reset_to_default",
    "work.role.restore_defaults",
    "work.role.update",
    "work.submission_connection.connect",
    "work.submission_connection.disconnect",
    "work.task.add_encrypted_comment",
    # Website der Organisation: Domain und Schnittstellenschlüssel (Issue #1961)
    "work.website.connect",
    "work.website.disconnect",
}


def test_liste_ist_vollstaendig_und_registriert() -> None:
    registriert = {name for name, _version in get_dispatcher().handlers}
    assert channel.NUR_PERSON == ERWARTET
    assert registriert >= ERWARTET


@pytest.mark.django_db
class TestEinladung:
    def test_nicht_ueber_ein_access_token(self, org: Any, make_member: Any) -> None:
        admin = make_member(org, permissions=["members.invite"])
        antwort, _client_id = mit_token(admin.user, org, "work.invitation.create", {"email": "neu@example.org"})

        assert antwort.status_code == 403, antwort.content
        assert antwort.json()["detail"] == channel.NUR_PERSON_MELDUNG
        assert not filtern(UserInvitation.objects, organization=org, email="neu@example.org").exists()

    def test_mit_der_browser_sitzung_der_person(self, org: Any, make_member: Any) -> None:
        admin = make_member(org, permissions=["members.invite"])
        antwort = api(admin.user, org, "work.invitation.create", {"email": "neu@example.org"})

        assert antwort.status_code == 201, antwort.content
        assert filtern(UserInvitation.objects, organization=org, email="neu@example.org").exists()
