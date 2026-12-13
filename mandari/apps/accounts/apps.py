# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Accounts app configuration.

Provides user management, authentication, and 2FA support.
"""

from django.apps import AppConfig


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.accounts"
    label = "accounts"
    verbose_name = "Benutzerverwaltung"

    def ready(self) -> None:
        # Anmeldungen, Abmeldungen und Fehlversuche protokollieren (Issue #221)
        from .security_audit import connect

        connect()
        # Ausgabe von Tokens des OpenID-Connect-Anbieters protokollieren (Issue #1206)
        from .oidc import audit as oidc_audit
        from .oidc import reauth as oidc_reauth

        oidc_audit.connect()
        # Erneute Anmeldung auf Wunsch einer Anwendung: erst die Anmeldung erfüllt ihn
        oidc_reauth.connect()
        # Rundmail an alle Konten (Issue #1935): vor jedem Versand prüfen, ob das Konto sie noch bekommt
        from apps.common import mail

        from . import rundmail

        mail.vor_dem_versand(rundmail.MAILART, rundmail.noch_zustellen)
