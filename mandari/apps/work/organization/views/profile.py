# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Profil und Konto-Sicherheit im Organisationskontext.

Profil, Profilbild und Kalender-Feed ändern Befehle (``apps/work/befehle/profil.py``, Issue #1590). Die Sicherheit des
Kontos (Passwort, zweiter Faktor, Sitzungen) gehört dem Identitätsanbieter und ist kein Befehl (Abgrenzung in
``docs/adr/20261128-api-first-ohne-ausnahme.md``); sie schreibt über dessen Dienste.
"""

from typing import Any

from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import redirect
from django.views.generic import TemplateView

from apps.accounts import bestaetigung, security_notifications, webauthn_service
from apps.accounts.services import PasswordService, SessionService, TwoFactorService
from apps.accounts.two_factor_policy import two_factor_required
from apps.common.mixins import WorkViewMixin
from apps.common.tokens import new_token
from apps.work.befehle import _dienste, ausfuehren, formulare, profil

from .. import selectors, services
from ..mandate import eigene_mandate

# Neue Feed-URL bis zur nächsten Anzeige der Profilseite (Post/Redirect/Get), danach verworfen
SESSION_KEY_NEW_FEED_URL = "calendar_feed_url_once"


class ProfileView(WorkViewMixin, TemplateView):
    """User profile within organization context."""

    template_name = "work/profile/neu/profil.html"
    permission_required = "dashboard.view"
    guest_allowed = True  # Konto-Verwaltung auch für Gäste

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        user = self.request.user
        is_2fa = TwoFactorService().is_2fa_enabled(user)
        score = 1  # Basis: Konto vorhanden
        if is_2fa:
            score += 1
        if user.email_verified:
            score += 1
        context["security_score"] = score  # max 3
        context["security_max"] = 3
        context["is_2fa_enabled"] = is_2fa
        context["sessions_count"] = SessionService.get_user_sessions(user).count()

        # Persönlicher iCal-Feed (Issue #70): gespeichert ist nur der Hash des Tokens, die URL erscheint
        # deshalb genau einmal – auf der Seite direkt nach dem Erzeugen
        context["calendar_feed"] = selectors.calendar_feed(user)
        context["calendar_feed_url"] = self.request.session.pop(SESSION_KEY_NEW_FEED_URL, None)
        context["eigene_mandate"] = eigene_mandate(user)["mandates"]
        return context

    def post(self, request, *args, **kwargs):
        """Profil, Profilbild und Kalender-Feed: je ein Befehl (``apps/work/befehle/profil.py``)."""
        action = request.POST.get("action")
        if action == "update_profile":
            inhalt: dict[str, Any] = {
                feld: request.POST.get(feld, "").strip() for feld in ("first_name", "last_name", "phone")
            }
            anlagen: dict[str, Any] = {}
            if request.FILES.get("avatar") is not None:
                angaben, anlagen = formulare.anlagen([request.FILES["avatar"]])
                inhalt["avatar"] = angaben[0]
            ergebnis = ausfuehren(request, profil.PROFIL, inhalt, anlagen=anlagen)
            self._melden(request, ergebnis, "Profil aktualisiert.")
        elif action == "remove_avatar":
            ergebnis = ausfuehren(request, profil.BILD_ENTFERNEN, {})
            if _dienste.angabe(ergebnis, "removed", False):
                messages.success(request, "Profilbild entfernt.")
            elif not ergebnis.ok:
                messages.error(request, ergebnis.meldung)
        elif action == "regenerate_calendar_feed":
            token = new_token()
            ergebnis = ausfuehren(request, profil.KALENDER, {"token": token})
            if ergebnis.ok:
                request.session[SESSION_KEY_NEW_FEED_URL] = services.calendar_feed_url(token)
            if _dienste.angabe(ergebnis, "renewed", False):
                messages.success(
                    request,
                    "Neue Kalender-Feed-URL erzeugt. Die bisherige URL ist ab sofort ungültig — "
                    "bitte den Feed im Kalender neu abonnieren.",
                )
            else:
                self._melden(request, ergebnis, "Kalender-Feed-URL erzeugt.")
        return redirect("work:profile", org_slug=self.organization.slug)

    @staticmethod
    def _melden(request, ergebnis: Any, erfolg: str) -> None:
        if ergebnis.ok:
            messages.success(request, erfolg)
        else:
            messages.error(request, ergebnis.meldung)


class SecurityView(WorkViewMixin, TemplateView):
    """Security settings within organization context."""

    template_name = "work/profile/neu/sicherheit.html"
    permission_required = "dashboard.view"
    guest_allowed = True  # Konto-Sicherheit auch für Gäste

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        user = self.request.user
        context["is_2fa_enabled"] = TwoFactorService().is_2fa_enabled(user)
        # Passkey oder Sicherheitsschlüssel ohne Authenticator-App (#1923): Die Anmeldung verlangt ihn schon
        context["hat_schluessel"] = webauthn_service.has_credentials(user)
        context["two_factor_required"] = two_factor_required(user)

        sessions = SessionService.get_user_sessions(user)
        current_session_key = self.request.session.session_key
        for session in sessions:
            session.is_current = session.session_key == current_session_key
        context["sessions"] = sessions

        # Sicherheitshinweise: „Neu“ gilt für den Stand vor diesem Aufruf, danach gelesen
        hinweise = security_notifications.recent_for(user)
        context["security_notifications"] = hinweise
        security_notifications.mark_read(user, hinweise)

        # Passwortregeln (für den UI-Hinweis)
        context["password_requirements"] = {
            "min_length": PasswordService.MIN_LENGTH,
            "require_uppercase": PasswordService.REQUIRE_UPPERCASE,
            "require_lowercase": PasswordService.REQUIRE_LOWERCASE,
            "require_digit": PasswordService.REQUIRE_DIGIT,
            "require_special": PasswordService.REQUIRE_SPECIAL,
        }
        return context

    def post(self, request, *args, **kwargs):
        """Handle security actions."""
        handler = {
            "change_password": self._change_password,
            "setup_2fa": self._setup_2fa,
            "confirm_2fa": self._confirm_2fa,
            "disable_2fa": self._disable_2fa,
            "regenerate_backup_codes": self._regenerate_backup_codes,
            "revoke_session": self._revoke_session,
            "revoke_all_sessions": self._revoke_all_sessions,
        }.get(request.POST.get("action"))
        if handler is not None:
            return handler(request, request.user)
        return self._redirect()

    def _redirect(self):
        return redirect("work:security", org_slug=self.organization.slug)

    def _change_password(self, request, user):
        """Handle password change."""
        old_password = request.POST.get("old_password", "")
        new_password = request.POST.get("new_password", "")
        if new_password != request.POST.get("confirm_password", ""):
            messages.error(request, "Die Passwörter stimmen nicht überein.")
            return self._redirect()

        success, message = PasswordService.change_password(user, old_password, new_password, request=request)
        if success:
            # Angemeldet bleiben; die Geräteliste folgt dem neuen Sitzungsschlüssel
            SessionService.keep_session_after_password_change(request, user)
            messages.success(request, message)
        else:
            messages.error(request, message)
        return self._redirect()

    def _setup_2fa(self, request, user):
        """Start 2FA setup."""
        tfa_service = TwoFactorService()
        if tfa_service.is_2fa_enabled(user):
            messages.warning(request, "2FA ist bereits aktiviert.")
            return self._redirect()
        # Wer nur die offene Sitzung hat, soll keinen eigenen Faktor am Konto einrichten (#1885)
        bestaetigung.fuer_neuen_faktor(request)

        setup_data = tfa_service.setup_2fa(user)

        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse(
                {
                    "success": True,
                    "qr_code": setup_data["qr_code"],
                    "secret": setup_data["secret"],
                    "backup_codes": setup_data["backup_codes"],
                }
            )
        messages.info(request, "Scannen Sie den QR-Code mit Ihrer Authenticator-App.")
        return self._redirect()

    def _confirm_2fa(self, request, user):
        """Einrichtung bestätigen – gleiche Zählung und gleiches Protokoll wie unter /accounts/."""
        from apps.accounts import second_factor

        result = second_factor.confirm_setup(request, user, request.POST.get("code", ""))
        if result == second_factor.CONFIRMED:
            messages.success(request, "2FA wurde erfolgreich aktiviert.")
        elif result == second_factor.LOCKED:
            messages.error(request, "Zu viele fehlgeschlagene Versuche. Bitte warten Sie 15 Minuten.")
        else:
            messages.error(request, "Ungültiger Code. Bitte versuchen Sie es erneut.")
        return self._redirect()

    def _disable_2fa(self, request, user):
        """Disable 2FA."""
        if two_factor_required(user):
            messages.error(
                request, "Für Ihr Konto ist ein zweiter Faktor vorgeschrieben – er kann nicht deaktiviert werden."
            )
            return self._redirect()
        if not user.check_password(request.POST.get("password", "")):
            messages.error(request, "Passwort ist nicht korrekt.")
            return self._redirect()
        if TwoFactorService().disable_2fa(user, except_current=request.session.session_key, request=request):
            messages.success(request, "2FA wurde deaktiviert. Alle anderen Sitzungen wurden beendet.")
        else:
            messages.error(request, "Fehler beim Deaktivieren von 2FA.")
        return self._redirect()

    def _regenerate_backup_codes(self, request, user):
        """Regenerate backup codes."""
        if not user.check_password(request.POST.get("password", "")):
            messages.error(request, "Passwort ist nicht korrekt.")
            return self._redirect()

        codes = TwoFactorService().regenerate_backup_codes(user)
        if codes:
            if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                return JsonResponse({"success": True, "backup_codes": codes})
            messages.success(request, f"Neue Backup-Codes generiert: {', '.join(codes)}")
        else:
            messages.error(request, "Fehler beim Generieren der Backup-Codes.")
        return self._redirect()

    def _revoke_session(self, request, user):
        """Revoke a specific session."""
        session_key = request.POST.get("session_key", "")
        if session_key == request.session.session_key:
            messages.error(request, "Die aktuelle Sitzung kann hier nicht beendet werden.")
            return self._redirect()
        if SessionService.revoke_session(user, session_key):
            messages.success(request, "Sitzung wurde beendet.")
        else:
            messages.error(request, "Sitzung konnte nicht gefunden werden.")
        return self._redirect()

    def _revoke_all_sessions(self, request, user):
        """Revoke all other sessions."""
        count = SessionService.revoke_all_sessions(user, except_current=request.session.session_key, request=request)
        if count > 0:
            messages.success(request, f"{count} Sitzung(en) wurden beendet.")
        else:
            messages.info(request, "Keine anderen Sitzungen vorhanden.")
        return self._redirect()
