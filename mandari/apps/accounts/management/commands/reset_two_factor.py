# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zweiten Faktor eines Kontos zurücksetzen – für Geräteverlust ohne Backup-Codes,
ausschließlich nach Identitätsprüfung.

    python manage.py reset_two_factor person@example.org --reason "Ticket 123, Rückruf verifiziert"

Entfernt Authenticator-App samt Backup-Codes und Sicherheitsschlüssel und beendet alle
Sitzungen des Kontos samt Zugängen verbundener Anwendungen (Issue #1885): Wer das Gerät
gefunden oder den Faktor missbraucht hat, bleibt nicht angemeldet. Besteht eine
2FA-Pflicht, folgt beim nächsten Login die erneute Einrichtung. Der Vorgang wird mit
Anlass protokolliert.
"""

from __future__ import annotations

import logging
from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from apps.accounts import security_notifications
from apps.accounts.models import TwoFactorDevice, User, WebAuthnCredential
from apps.accounts.oidc import audit as oidc_audit
from apps.accounts.services import SessionService

logger = logging.getLogger(__name__)


def _deleted(queryset: Any) -> int:
    """Nur die Anzahl gelöschter Zeilen — ``delete()`` liefert ``(Gesamtzahl, Details je Modell)``.

    Bewusst als eigene Funktion mit ``int``: Ins Protokoll gehört die Anzahl, nie ein
    Datensatz. Die Modelle tragen TOTP-Geheimnisse und Schlüsselkennungen.
    """
    total, _per_model = queryset.delete()
    return int(total)


class Command(BaseCommand):
    help = "Setzt Authenticator-App, Backup-Codes und Sicherheitsschlüssel eines Kontos zurück."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("email", help="E-Mail-Adresse des Kontos")
        parser.add_argument(
            "--reason", required=True, help="Anlass und Nachweis der Identitätsprüfung (wird protokolliert)"
        )
        parser.add_argument("--yes", action="store_true", help="Ohne Rückfrage ausführen")

    def handle(self, *args: Any, **options: Any) -> None:
        user = User.objects.find_by_email(options["email"])
        if user is None:
            raise CommandError("Konto nicht gefunden.")
        reason = str(options["reason"]).strip()
        if not reason:
            raise CommandError("Bitte den Anlass angeben (--reason).")
        if not options["yes"]:
            answer = input(f"Zweiten Faktor für {user.email} zurücksetzen? [ja/NEIN] ")
            if answer.strip().lower() != "ja":
                raise CommandError("Abgebrochen.")

        totp = _deleted(TwoFactorDevice.objects.filter(user=user))
        keys = _deleted(WebAuthnCredential.objects.filter(user=user))
        sessions = SessionService.end_sessions_after_security_event(user, by=oidc_audit.BY_ADMINISTRATION)
        if totp or keys:
            security_notifications.notify(
                user,
                security_notifications.TWO_FACTOR_DISABLED,
                "Zweiter Faktor zurückgesetzt",
                "Die Administration hat Authenticator-App, Backup-Codes und Sicherheitsschlüssel deines Kontos "
                "zurückgesetzt und alle Sitzungen beendet. Richte den zweiten Faktor bei der nächsten Anmeldung "
                "neu ein.",
            )
        logger.warning(
            "Zweiter Faktor zurückgesetzt",
            extra={
                "user_id": str(user.pk),
                "reason": reason,
                "totp": totp,
                "security_keys": keys,
                "sessions": sessions,
            },
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"Zurückgesetzt für {user.email}: Authenticator-App {totp}, Sicherheitsschlüssel {keys}, "
                f"beendete Sitzungen {sessions}."
            )
        )
