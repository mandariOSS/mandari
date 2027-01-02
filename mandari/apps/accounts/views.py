# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Authentication views for Mandari.

Provides views for:
- Login / Logout
- Password reset flow
"""

import contextlib
import hashlib
import ipaddress
import logging
import time
from collections.abc import Callable
from datetime import timedelta
from urllib.parse import quote, urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import SESSION_KEY
from django.contrib.auth import login as auth_login
from django.contrib.auth import logout as auth_logout
from django.contrib.auth.hashers import make_password
from django.contrib.auth.views import (
    PasswordResetCompleteView as DjangoPasswordResetCompleteView,
)
from django.contrib.auth.views import (
    PasswordResetConfirmView as DjangoPasswordResetConfirmView,
)
from django.contrib.auth.views import (
    PasswordResetDoneView as DjangoPasswordResetDoneView,
)
from django.contrib.auth.views import (
    PasswordResetView as DjangoPasswordResetView,
)
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.http import Http404, HttpResponseRedirect
from django.http.request import split_domain_port
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.generic import TemplateView

from apps.common import module
from apps.common.cache_ausfall import lesen_streng
from apps.common.next_url import safe_next_url

from . import (
    adressbestaetigung,
    anmeldelink,
    anmeldeschritt,
    bestaetigung,
    known_device,
    neues_geraet,
    nutzungsbedingungen,
    security_audit,
    security_notifications,
    webauthn_service,
)
from .anmeldeschritt import PENDING_2FA_MAX_AGE_SECONDS
from .anmeldeschritt import PENDING_2FA_SESSION_KEY as PENDING_2FA_SESSION_KEY  # bisheriger Ort, weiter importierbar
from .anmeldeschritt import REAUTH_PARAM as REAUTH_PARAM
from .forms import LoginForm, PasswordResetForm, RegistrationForm, SetPasswordForm, anmeldehindernis
from .models import LoginAttempt
from .oidc import audit as oidc_audit
from .registration_notice import send_existing_account_notice
from .second_factor import (
    CONFIRMED,
    FAILURE_WINDOW_MINUTES,
    LOCKED,
    MAX_FAILURES,
    client_ip,
    confirm_setup,
    log_attempt,
    recent_failures,
)
from .services import (
    SessionService,
    TwoFactorService,
    confirm_email,
    create_invited_account,
    record_login_attempt,
)
from .signals import announce_sessions_ended
from .two_factor_policy import (
    POLICY_CACHE_SESSION_KEY,
    security_key_required,
    two_factor_reasons,
    two_factor_required,
)

logger = logging.getLogger(__name__)

# Zweiter Anmeldeschritt: Passwort ist geprüft, angemeldet wird erst nach gültigem Code (Zustand: anmeldeschritt)
MAX_2FA_FAILURES = MAX_FAILURES
# Pflicht-Einrichtung nach dem Passwort: etwas mehr Zeit für App-Installation und Scan
PENDING_ENROLL_MAX_AGE_SECONDS = 900
ENROLL_SETUP_SESSION_KEY = "auth_2fa_enroll"


def _pending_state(user, remember: bool, next_url: str, *, enroll: bool = False, passkey: bool = False) -> dict:
    """Zustand zwischen erster Prüfung und zweitem Schritt (``anmeldeschritt.pending_state``)."""
    return anmeldeschritt.pending_state(user, remember, next_url, enroll=enroll, passkey=passkey)


def _pending_user(request, data: dict):
    """Konto zum schwebenden Zustand; ``None`` (Zustand verworfen), wenn es fehlt oder sein Passwort sich änderte."""
    from .models import User

    user = User.objects.filter(pk=data.get("user_id"), is_active=True).first()
    if user is None or not constant_time_compare(str(data.get("auth", "")), user.get_session_auth_hash()):
        request.session.pop(PENDING_2FA_SESSION_KEY, None)
        request.session.pop(ENROLL_SETUP_SESSION_KEY, None)
        return None
    return user


# Ratenbegrenzung der Anmeldung: Fehlversuche je Adresse (IPv6 je /64-Netz) und je Konto
LOGIN_WINDOW_MINUTES = 15
LOGIN_FAILURES_PER_IP = 5
LOGIN_FAILURES_PER_ACCOUNT = 10
#: Hinweise auf der Anmeldeseite nach einer Umleitung: fester Text je Kürzel (``?hinweis=``). Die Seiten der Anmeldung
#: zeigen keine allgemeinen Meldungen (``base_auth.html``), und aus der Adresse selbst wird nichts angezeigt.
LOGIN_HINT_LINK_ADDRESS = "link-adresse"
LOGIN_HINTS = {
    LOGIN_HINT_LINK_ADDRESS: "Gib zuerst deine E-Mail-Adresse ein. Dorthin schicken wir den Anmeldelink.",
}
# „Passwort vergessen“: Mails je Stunde
PASSWORD_RESET_MAILS_PER_IP_PER_HOUR = 10
PASSWORD_RESET_MAILS_PER_ADDRESS_PER_HOUR = 3


def _ipv6_network(ip_address: str) -> str:
    """/64-Netz einer IPv6-Adresse (ein Anschluss verfügt meist über ein ganzes /64), sonst ``""``."""
    try:
        adresse = ipaddress.ip_address(ip_address)
    except ValueError:
        return ""
    if adresse.version != 6:
        return ""
    return str(ipaddress.ip_network(f"{adresse}/64", strict=False))


def _network_failure_key(network: str) -> str:
    return "login-failures:net:" + hashlib.sha256(network.encode()).hexdigest()


def normalize_code(code: str) -> str:
    """Eingegebenen Code ohne jeden Leerraum (auch Tabulator, Zeilenumbruch, geschütztes Leerzeichen)."""
    return "".join((code or "").split())


def complete_login(request, user, remember: bool, *, second_factor: bool = False) -> None:
    """
    Anmeldung abschließen: Session-Rotation, Laufzeit, Geräteliste. ``second_factor``: Die Anmeldung war mit zweitem
    Faktor (Code, Backup-Code oder Sicherheitsschlüssel); geschützte Scopes des OpenID-Connect-Anbieters verlangen das
    (#565). Das Einrichten eines Faktors bei der Anmeldung zählt nicht dazu.

    Ist die Adresse des Kontos noch nicht bestätigt, weist die nächste Seite einmal darauf hin (#1923). Kennt das Konto
    den Browser noch nicht, erfährt die Person es per E-Mail (``neues_geraet.py``, #1885).
    """
    from .oidc import reauth as oidc_reauth

    erste_anmeldung = user.last_login is None
    auth_login(request, user)
    if second_factor:
        oidc_reauth.mark_second_factor(request)
    # Ohne „Angemeldet bleiben" endet die Session mit dem Browser, sonst nach 30 Tagen
    request.session.set_expiry(60 * 60 * 24 * 30 if remember else 0)
    if request.session.session_key:
        SessionService.create_session(user, request, request.session.session_key)
    adressbestaetigung.hinweis_merken(request, user)
    if not erste_anmeldung:
        neues_geraet.melden(request, user)


def zweiter_schritt(request, user, remember: bool, next_url: str, *, grund: str = "", passkey: bool = False) -> str:
    """
    Die erste Prüfung ist bestanden. Steht noch ein Schritt aus, merkt ihn die Sitzung, und der Name seiner Seite
    kommt zurück (``accounts:login_2fa`` oder ``accounts:two_factor_enroll``); leer: Die Anmeldung kann abschließen.
    ``grund`` steht bei der Anmeldung im Sicherheitsprotokoll (``anmeldeschritt.ANMELDEGRUND``).

    ``passkey``: Die erste Prüfung war ein Passkey. Er ersetzt das Passwort, nicht den zweiten Faktor: Hat das Konto
    eine Authenticator-App, folgt ihr Code (oder ein Backup-Code). Ein Schlüssel gilt im zweiten Schritt dann nicht
    mehr, er war schon die erste Prüfung. Ohne App meldet der Passkey allein an, wie ein Passwort ohne zweiten Faktor.
    """
    if request.user.is_authenticated and request.user.pk != user.pk:
        # Kontowechsel bei erneuter Anmeldung: Das bisherige Konto ist damit abgemeldet. Sonst bearbeitete die
        # Pflicht-Einrichtung das noch angemeldete Konto statt dieses (``TwoFactorEnrollView._subject``). Anfragen von
        # Anwendungen, die auf diese Anmeldung warten, bleiben vorgemerkt (``oidc_reauth.carry_over``).
        from .oidc import reauth as oidc_reauth

        waiting = oidc_reauth.carried_over(request)
        auth_logout(request)
        oidc_reauth.carry_over(request, waiting)
    if grund:
        request.anmeldegrund = grund
        request.session[anmeldeschritt.ANMELDEGRUND] = grund
    else:
        # Ein abgebrochener Versuch auf anderem Weg benennt diese Anmeldung nicht
        request.session.pop(anmeldeschritt.ANMELDEGRUND, None)

    if TwoFactorService().is_2fa_enabled(user) or (not passkey and webauthn_service.has_credentials(user)):
        # Noch NICHT anmelden: erst nach gültigem Code oder Schlüssel (LoginTwoFactorView). Das gilt auch für Konten,
        # die nur Passkeys oder Sicherheitsschlüssel haben (#1923): Wer einen registriert hat, den schützt er auf jedem
        # Weg, ein abgefischtes Passwort oder ein fremder Blick ins Postfach reichen dann nicht mehr.
        request.session[PENDING_2FA_SESSION_KEY] = _pending_state(user, remember, next_url, passkey=passkey)
        request.session.cycle_key()
        return "accounts:login_2fa"

    if two_factor_required(user):
        # 2FA-Pflicht ohne eingerichteten Faktor: erst einrichten, dann anmelden
        # ``passkey`` bleibt am Zustand: Wird die App inzwischen anderswo eingerichtet, geht es von der Einrichtung in
        # den Code-Schritt (``TwoFactorEnrollView._to_code_step``), und dort gilt nach dem Passkey kein Schlüssel
        request.session[PENDING_2FA_SESSION_KEY] = _pending_state(
            user, remember, next_url, enroll=True, passkey=passkey
        )
        request.session.cycle_key()
        return "accounts:two_factor_enroll"

    # Ein angefangener zweiter Schritt auf anderem Weg ist mit dieser Anmeldung erledigt
    request.session.pop(PENDING_2FA_SESSION_KEY, None)
    return ""


def weiter_nach_erster_pruefung(request, user, remember: bool, next_url: str, *, kennung: str = "", grund: str = ""):
    """
    Die erste Prüfung ist bestanden (Passwort oder Anmeldelink): weiter zum zweiten Schritt, zur Pflicht-Einrichtung
    oder angemeldet. ``kennung`` ist die eingegebene Adresse fürs Versuchsprotokoll, ``grund`` steht bei der Anmeldung
    im Sicherheitsprotokoll (``anmeldeschritt.ANMELDEGRUND``).
    """
    schritt = zweiter_schritt(request, user, remember, next_url, grund=grund)
    if schritt:
        return redirect(schritt)

    anmeldung = LoginView()
    anmeldung.log_attempt(request, kennung or user.email, success=True)
    complete_login(request, user, remember)

    messages.success(request, "Erfolgreich angemeldet.")

    return known_device.remember(request, redirect(anmeldung.get_success_url(request, next_url)), user.email)


class LoginView(View):
    """
    Custom login view with rate limiting and audit logging.
    """

    template_name = "accounts/login.html"

    def get(self, request):
        # Angemeldet: weiter zum Ziel. Ausnahme: Eine Anwendung verlangt eine erneute Anmeldung
        # (OpenID Connect ``prompt=login`` bzw. ``max_age``, apps/accounts/oidc/views.py, Issue #1206).
        if request.user.is_authenticated and not request.GET.get(REAUTH_PARAM):
            return redirect(self.get_success_url(request))

        next_url = safe_next_url(request, request.GET.get("next"))
        return self._seite(request, LoginForm(), next_url, self._get_pending_invitation(request))

    def _seite(self, request, form, next_url, invitation):
        """Anmeldeseite; ``hinweis`` ist ein fester Text je Kürzel aus der Adresse (``LOGIN_HINTS``)."""
        return render(
            request,
            self.template_name,
            {
                "form": form,
                "next": next_url,
                "invitation": invitation,
                "anmeldelink": anmeldelink.aktiv(),
                "hinweis": LOGIN_HINTS.get(request.GET.get("hinweis", ""), ""),
                "abgemeldet": anmeldeschritt.hinweis_abholen(request),
            },
        )

    def post(self, request):
        form = LoginForm(request.POST, request=request)
        next_url = safe_next_url(request, request.POST.get("next"))

        # Rate limiting check
        ip_address = self.get_client_ip(request)
        # Eine Form der Kennung für Zählung, Anmeldeversuch und HMAC
        email = security_audit.normalize_identifier(request.POST.get("email"))

        # Check for pending invitation
        invitation = self._get_pending_invitation(request)

        # Browser, mit dem sich das Konto schon angemeldet hat: Für die bekannten Geräte zählt die Sperre je Konto
        # getrennt von den Versuchen aller anderen
        device = known_device.device_id(request, email)
        limit = self.rate_limit_reason(ip_address, email, device=device)
        if limit:
            if limit == security_audit.LIMIT_ACCOUNT and not device:
                # Die Sperre je Konto kann jeder auslösen, der die Adresse kennt: Die Person erfährt davon
                security_notifications.notify_login_blocked(email, request=request)
            # Sicherheitsprotokoll, höchstens ein Eintrag je Adresse und Zeitfenster (Issue #366)
            security_audit.record_throttled(
                request,
                step=security_audit.STEP_PASSWORD,
                limit=limit,
                window_minutes=LOGIN_WINDOW_MINUTES,
                identifier=email,
            )
            messages.error(request, "Zu viele fehlgeschlagene Anmeldeversuche. Bitte warte 15 Minuten.")
            # Bei der Abweisung ein leeres Formular, nur mit der eingegebenen Adresse
            return self._seite(request, LoginForm(initial={"email": email}, request=request), next_url, invitation)

        if form.is_valid():
            remember = bool(form.cleaned_data.get("remember_me"))
            return weiter_nach_erster_pruefung(request, form.get_user(), remember, next_url, kennung=email)
        # Log failed attempt
        self.log_attempt(request, email, success=False)
        if device:
            known_device.count_failure(email, LOGIN_WINDOW_MINUTES * 60)

        return self._seite(request, form, next_url, invitation)

    def get_success_url(self, request, next_url=None):
        """Determine where to redirect after login."""
        # Validate next_url against open redirect attacks
        if next_url:
            from django.utils.http import url_has_allowed_host_and_scheme

            if url_has_allowed_host_and_scheme(
                next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
            ):
                return next_url

        # Default: redirect to work portal if user has memberships (nur mit Work, Issue #1594)
        if module.aktiv(module.WORK) and hasattr(request.user, "memberships"):
            active_memberships = request.user.memberships.filter(is_active=True)
            if active_memberships.exists():
                first_org = active_memberships.first().organization
                return f"/work/{first_org.slug}/"

        # Ohne Session (Issue #1594) gibt es keinen Mandanten und keine Leitstelle
        if not module.aktiv(module.SESSION):
            return "/"

        # Verwaltungsnutzer ohne Fraktion: direkt in den (ersten) Session-Mandanten statt ins Bürgerportal
        session_membership = (
            request.user.session_memberships.filter(is_active=True, tenant__is_active=True)
            .select_related("tenant")
            .order_by("tenant__name")
            .first()
        )
        if session_membership:
            return f"/session/{session_membership.tenant.slug}/"

        # Nur Leitstelle einer Mandantengruppe (Issue #317): direkt in die Übersicht
        leitstelle = (
            request.user.session_group_memberships.filter(is_active=True, group__is_active=True)
            .select_related("group")
            .order_by("group__name")
            .first()
        )
        if leitstelle:
            return f"/session/leitstelle/{leitstelle.group.slug}/"

        # Nur ein Mandat, ohne Fraktion in Work (Issue #152): zur eigenen Entschädigung
        if request.user.session_persons.filter(tenant__is_active=True).exists():
            return "/session/mandat/"

        # Fallback to home
        return "/"

    def get_client_ip(self, request):
        """Get client IP address."""
        return client_ip(request)

    def is_rate_limited(self, ip_address, email):
        """Greift die Drosselung (siehe :meth:`rate_limit_reason`)?"""
        return bool(self.rate_limit_reason(ip_address, email))

    def rate_limit_reason(self, ip_address, email, device: str = "") -> str:
        """
        Fehlversuche der letzten 15 Minuten: je Adresse, je IPv6-/64-Netz und je Konto.

        Die Zählung je Konto greift auch dann, wenn die Versuche von vielen Adressen kommen;
        ihre Schwelle liegt höher, damit Tippfehler der Person selbst nicht sofort sperren.
        Für ein bekanntes Gerät (``device``, siehe ``known_device``) zählen statt der Versuche aller die der bekannten
        Geräte des Kontos zusammen: Fehlversuche Dritter sperren die Person dort nicht aus, und mehrere Cookies
        ergeben nicht mehr Versuche.

        Returns: die gegriffene Schwelle (``security_audit.LIMIT_*``) oder ``""``.
        """
        threshold = timezone.now() - timedelta(minutes=LOGIN_WINDOW_MINUTES)
        failures = LoginAttempt.objects.filter(was_successful=False, timestamp__gte=threshold)
        if failures.filter(ip_address=ip_address).count() >= LOGIN_FAILURES_PER_IP:
            return security_audit.LIMIT_ADDRESS
        netz = _ipv6_network(ip_address)
        if netz and lesen_streng(_network_failure_key(netz), 0) >= LOGIN_FAILURES_PER_IP:
            return security_audit.LIMIT_NETWORK
        email = security_audit.normalize_identifier(email)
        if email and device:
            if known_device.failures(email) >= LOGIN_FAILURES_PER_ACCOUNT:
                return security_audit.LIMIT_ACCOUNT
        elif email and failures.filter(email__iexact=email).count() >= LOGIN_FAILURES_PER_ACCOUNT:
            return security_audit.LIMIT_ACCOUNT
        return ""

    def log_attempt(self, request, email, success):
        """Log login attempt for security monitoring."""
        ip_address = self.get_client_ip(request)
        # Login darf nicht scheitern, wenn das Protokollieren fehlschlägt (fängt der Dienst ab)
        record_login_attempt(email, ip_address, request.META.get("HTTP_USER_AGENT", ""), success=success)
        netz = _ipv6_network(ip_address)
        if not success and netz:
            key = _network_failure_key(netz)
            cache.add(key, 0, LOGIN_WINDOW_MINUTES * 60)
            with contextlib.suppress(ValueError):
                cache.incr(key)

    def _get_pending_invitation(self, request):
        """Get pending invitation from session if any."""
        token = request.session.get("pending_invitation_token")
        if not token:
            return None

        from django.utils import timezone

        from apps.tenants.models import UserInvitation

        invitation = UserInvitation.find_by_token(
            token, UserInvitation.objects.filter(accepted_at__isnull=True, expires_at__gt=timezone.now())
        )
        if invitation is None:
            # Clear invalid token
            request.session.pop("pending_invitation_token", None)
        return invitation


class LoginTwoFactorView(View):
    """Zweiter Anmeldeschritt: TOTP-Code aus der Authenticator-App oder Backup-Code."""

    template_name = "accounts/login_2fa.html"

    def _pending(self, request):
        data = request.session.get(PENDING_2FA_SESSION_KEY)
        if not isinstance(data, dict) or data.get("enroll"):
            return None, None
        if int(time.time()) - int(data.get("started", 0)) > PENDING_2FA_MAX_AGE_SECONDS:
            request.session.pop(PENDING_2FA_SESSION_KEY, None)
            return None, None
        user = _pending_user(request, data)
        if user is None:
            return None, None
        return data, user

    def _expired(self, request):
        messages.error(request, "Die Anmeldung ist abgelaufen. Bitte melde dich erneut an.")
        return redirect("accounts:login")

    def _recent_failures(self, user) -> int:
        return recent_failures(user)

    def _log(self, request, user, success: bool) -> None:
        log_attempt(request, user, success=success)

    @staticmethod
    def log_throttled(request, user, step: str = security_audit.STEP_SECOND_FACTOR) -> None:
        """Abgewiesener Code (zu viele Fehlversuche des Kontos) im Sicherheitsprotokoll (Issue #366)."""
        security_audit.record_throttled(
            request,
            step=step,
            limit=security_audit.LIMIT_ACCOUNT,
            window_minutes=FAILURE_WINDOW_MINUTES,
            user=user,
        )

    def _seite(self, request, user, error: str | None = None):
        """
        Seite des zweiten Schritts; ohne Authenticator-App (Konto nur mit Schlüsseln, #1923) ohne Code-Feld. War die
        erste Prüfung ein Passkey, bietet sie keinen Schlüssel an: Er ersetzt das Passwort, nicht den zweiten Faktor.
        """
        nach_passkey = bool((request.session.get(PENDING_2FA_SESSION_KEY) or {}).get("passkey"))
        context = {
            "error": error,
            "nach_passkey": nach_passkey,
            "has_security_key": not nach_passkey and webauthn_service.has_credentials(user),
            "has_totp": TwoFactorService().is_2fa_enabled(user),
        }
        return render(request, self.template_name, context)

    def get(self, request):
        _data, user = self._pending(request)
        if user is None:
            return self._expired(request)
        return self._seite(request, user)

    def post(self, request):
        data, user = self._pending(request)
        if user is None:
            return self._expired(request)

        if self._recent_failures(user) >= MAX_2FA_FAILURES:
            request.session.pop(PENDING_2FA_SESSION_KEY, None)
            self.log_throttled(request, user)
            messages.error(
                request, "Zu viele fehlgeschlagene Versuche. Bitte warte 15 Minuten und melde dich erneut an."
            )
            return redirect("accounts:login")

        # Einmal normalisieren: Sperre und Prüfung sehen denselben Wert
        code = normalize_code(request.POST.get("code", ""))
        nach_passkey = bool(data.get("passkey"))
        if (
            not nach_passkey
            and security_key_required(user)
            and webauthn_service.has_credentials(user)
            and code.isdigit()
        ):
            # Pflicht zum Sicherheitsschlüssel: App-Codes gelten nicht, Backup-Codes bleiben der Rückfall. Nach der
            # Anmeldung mit Passkey ist der Schlüssel schon vorgelegt, dort gilt der Code.
            return self._seite(
                request,
                user,
                "Für dieses Konto ist die Anmeldung mit Sicherheitsschlüssel vorgeschrieben. "
                "Ohne Schlüssel hilft ein Backup-Code.",
            )

        if TwoFactorService().verify_2fa(user, code):
            request.session.pop(PENDING_2FA_SESSION_KEY, None)
            self._log(request, user, success=True)
            complete_login(request, user, bool(data.get("remember")), second_factor=True)
            messages.success(request, "Erfolgreich angemeldet.")
            return known_device.remember(
                request, redirect(LoginView().get_success_url(request, data.get("next") or None)), user.email
            )

        self._log(request, user, success=False)
        return self._seite(request, user, "Der Code ist ungültig oder abgelaufen.")


class TwoFactorEnrollView(View):
    """
    Pflicht-Einrichtung des zweiten Faktors (Authenticator-App).

    Zwei Wege führen hierher: direkt nach geprüftem Passwort – angemeldet wird
    erst nach der Einrichtung – oder über die Middleware für bereits angemeldete
    Konten, die die Pflicht noch nicht erfüllen. Freiwillige Einrichtung ist
    ebenfalls möglich.
    """

    template_name = "accounts/two_factor_enroll.html"

    def _subject(self, request):
        """
        Konto und ausstehende Anmeldung (``None``, wenn bereits angemeldet). Wer sich in einer offenen Sitzung noch einmal
        angemeldet hat, schließt diese Anmeldung ab: Sonst gälte weiter die alte, und die verlangt wieder eine Anmeldung.
        """
        angemeldet = (request.user, None) if request.user.is_authenticated else (None, None)
        data = request.session.get(PENDING_2FA_SESSION_KEY)
        if not isinstance(data, dict) or not data.get("enroll"):
            return angemeldet
        if int(time.time()) - int(data.get("started", 0)) > PENDING_ENROLL_MAX_AGE_SECONDS:
            request.session.pop(PENDING_2FA_SESSION_KEY, None)
            return angemeldet
        if request.user.is_authenticated and str(data.get("user_id")) != str(request.user.pk):
            return angemeldet
        user = _pending_user(request, data)
        return angemeldet if user is None else (user, data)

    @staticmethod
    def _own_setup(request, user, service) -> dict | None:
        """
        Einrichtungsdaten dieser Sitzung, wenn sie den aktiven Faktor des Kontos selbst bestätigt hat; sonst ``None``.

        Hat jemand anderes den Faktor eingerichtet (die Inhaberin in ihrer eigenen Sitzung), darf eine schwebende
        Anmeldung die Einrichtung hier nicht abschließen: Sie braucht dann den Code wie jede andere Anmeldung.
        """
        setup = request.session.get(ENROLL_SETUP_SESSION_KEY)
        if (
            isinstance(setup, dict)
            and setup.get("user_id") == str(user.pk)
            and setup.get("confirmed")
            and service.is_active_secret(user, str(setup.get("secret", "")))
        ):
            return setup
        return None

    @staticmethod
    def _to_code_step(request, pending):
        """Schwebende Anmeldung in den regulären Code-Schritt überführen."""
        request.session.pop(ENROLL_SETUP_SESSION_KEY, None)
        pending.pop("enroll", None)
        request.session[PENDING_2FA_SESSION_KEY] = pending
        return redirect("accounts:login_2fa")

    def _setup(self, request, user, pending) -> dict:
        """
        Secret und Backup-Codes dieser Einrichtung (bleiben beim Neuladen erhalten). In einer offenen Sitzung erst nach
        frischer Anmeldung oder Bestätigung (#1885); eine ausstehende Anmeldung ist frisch.
        """
        if pending is None:
            bestaetigung.fuer_neuen_faktor(request)
        setup = request.session.get(ENROLL_SETUP_SESSION_KEY)
        if isinstance(setup, dict) and setup.get("user_id") == str(user.pk):
            return setup
        data = TwoFactorService().setup_2fa(user)
        setup = {
            "user_id": str(user.pk),
            "secret": data["secret"],
            "backup_codes": data["backup_codes"],
            "confirmed": False,
        }
        request.session[ENROLL_SETUP_SESSION_KEY] = setup
        return setup

    def _next(self, request, pending) -> str:
        if pending is not None:
            return safe_next_url(request, pending.get("next"))
        return safe_next_url(request, request.POST.get("next") or request.GET.get("next"))

    def _expired(self, request):
        messages.error(request, "Die Anmeldung ist abgelaufen. Bitte melde dich erneut an.")
        return redirect("accounts:login")

    def _render_scan(self, request, user, pending, setup, error=None, status=200):
        service = TwoFactorService()
        context = {
            "step": "scan",
            "qr_code": service.generate_qr_code(service.get_totp_uri(user, setup["secret"])),
            "secret": setup["secret"],
            "reasons": two_factor_reasons(user),
            "pending": pending is not None,
            "next": self._next(request, pending),
            "error": error,
        }
        return render(request, self.template_name, context, status=status)

    def _render_codes(self, request, pending, setup):
        context = {
            "step": "codes",
            "backup_codes": setup.get("backup_codes", []),
            "pending": pending is not None,
            "next": self._next(request, pending),
        }
        return render(request, self.template_name, context)

    def get(self, request):
        user, pending = self._subject(request)
        if user is None:
            return self._expired(request)
        service = TwoFactorService()
        if service.is_2fa_enabled(user):
            setup = self._own_setup(request, user, service)
            if setup is not None:
                return self._render_codes(request, pending, setup)
            if pending is not None:
                # Inzwischen anderweitig eingerichtet: regulärer Code-Schritt
                return self._to_code_step(request, pending)
            return redirect(LoginView().get_success_url(request, self._next(request, pending) or None))
        return self._render_scan(request, user, pending, self._setup(request, user, pending))

    def post(self, request):
        user, pending = self._subject(request)
        if user is None:
            return self._expired(request)
        service = TwoFactorService()

        if request.POST.get("action") == "finish":
            if not service.is_2fa_enabled(user):
                return redirect("accounts:two_factor_enroll")
            if pending is not None and self._own_setup(request, user, service) is None:
                # Den Faktor hat nicht diese Anmeldung bestätigt: kein Abschluss ohne Code
                return self._to_code_step(request, pending)
            next_url = self._next(request, pending)
            request.session.pop(ENROLL_SETUP_SESSION_KEY, None)
            request.session.pop(POLICY_CACHE_SESSION_KEY, None)
            if pending is not None:
                request.session.pop(PENDING_2FA_SESSION_KEY, None)
                LoginTwoFactorView()._log(request, user, success=True)
                complete_login(request, user, bool(pending.get("remember")))
                messages.success(request, "Zweiter Faktor eingerichtet – du bist angemeldet.")
            else:
                messages.success(request, "Zweiter Faktor eingerichtet.")
            response = redirect(LoginView().get_success_url(request, next_url or None))
            return known_device.remember(request, response, user.email) if pending is not None else response

        if service.is_2fa_enabled(user):
            # Ein aktiver zweiter Faktor wird hier nie ersetzt (Gerät, Secret und Backup-Codes bleiben);
            # Deaktivieren geht nur mit Passwort im Profil. Die Seite zeigt dann Codes oder leitet weiter.
            return self.get(request)

        setup = self._setup(request, user, pending)
        result = confirm_setup(request, user, request.POST.get("code", ""))
        if result == LOCKED:
            if pending is not None:
                request.session.pop(PENDING_2FA_SESSION_KEY, None)
                LoginTwoFactorView.log_throttled(request, user, security_audit.STEP_ENROLLMENT)
                messages.error(
                    request, "Zu viele fehlgeschlagene Versuche. Bitte warte 15 Minuten und melde dich erneut an."
                )
                return redirect("accounts:login")
            return self._render_scan(
                request,
                user,
                pending,
                setup,
                error="Zu viele fehlgeschlagene Versuche. Bitte warte 15 Minuten.",
                status=429,
            )

        if result == CONFIRMED:
            setup["confirmed"] = True
            request.session[ENROLL_SETUP_SESSION_KEY] = setup
            request.session.pop(POLICY_CACHE_SESSION_KEY, None)
            return self._render_codes(request, pending, setup)

        return self._render_scan(
            request,
            user,
            pending,
            setup,
            error="Der Code ist ungültig. Prüfe die Uhrzeit deines Geräts und versuche es erneut.",
        )


def admin_login_redirect(request):
    """Admin-Anmeldung immer über die eigene Anmeldung (inkl. zweitem Faktor)."""
    next_url = safe_next_url(request, request.GET.get("next"), fallback="/admin/")
    return redirect(f"{reverse('accounts:login')}?{urlencode({'next': next_url})}")


class LogoutView(View):
    """
    Custom logout view with confirmation.
    """

    template_name = "accounts/logout.html"

    def get(self, request):
        if not request.user.is_authenticated:
            return redirect("accounts:login")
        return render(request, self.template_name)

    def post(self, request):
        # Clean up UserSession before logout destroys session_key
        if request.user.is_authenticated:
            SessionService.forget(request.session.session_key)

        user = request.user if request.user.is_authenticated else None
        auth_logout(request)
        if user is not None:
            # Offene WebSocket-Verbindungen dieser Sitzung enden mit ihr
            announce_sessions_ended(user)
        return redirect("accounts:logged_out")


class LoggedOutView(TemplateView):
    """View shown after successful logout."""

    template_name = "accounts/logged_out.html"


class DemoAbgelaufenView(View):
    """
    Hinweis „Demozeit abgelaufen“ (Issue #1406). Work leitet angemeldete Personen hierher, wenn sie nur noch über eine
    abgelaufene Demo-Organisation Zugang hätten; die Seite meldet sie ab, eine neue Anmeldung lehnt das Formular ab.
    Mit weiterem Zugang geht es zurück zu Work.
    """

    template_name = "accounts/demo_abgelaufen.html"

    def get(self, request):
        from apps.tenants import demo

        if not request.user.is_authenticated:
            return render(
                request, self.template_name, {"hinweis": demo.HINWEIS, "verlaengern_url": demo.verlaengern_url()}
            )
        organization = demo.abgelaufene_demo_fuer(request.user)
        if organization is None:
            return redirect(module.startseite())
        SessionService.forget(request.session.session_key)
        auth_logout(request)
        return render(
            request,
            self.template_name,
            {"hinweis": demo.hinweis(organization), "verlaengern_url": demo.verlaengern_url()},
        )


# =============================================================================
# Password Reset Views (using Django's built-in views with custom templates)
# =============================================================================


class _UmleitungMitNacharbeit(HttpResponseRedirect):
    """
    Umleitung, die nach dem Senden noch Arbeit erledigt: ``close`` ruft der Server erst, wenn die Antwort beim
    Browser ist (WSGI wie ASGI), der Test-Client am Ende jeder Anfrage.
    """

    def __init__(self, url: str, nacharbeit: list[Callable[[], None]]) -> None:
        super().__init__(url)
        self._nacharbeit = nacharbeit

    def close(self) -> None:
        aufgaben, self._nacharbeit = self._nacharbeit, []
        try:
            for aufgabe in aufgaben:
                try:
                    aufgabe()
                except Exception:
                    # Die Antwort ist schon draußen; Versandfehler selbst fängt der Mail-Dienst ab (fail_silently)
                    logger.exception("Nacharbeit nach dem Senden der Antwort gescheitert")
        finally:
            super().close()


class PasswordResetView(DjangoPasswordResetView):
    """Request password reset."""

    template_name = "accounts/password_reset.html"
    # Text- und HTML-Fassung; der Versand läuft über PasswordResetForm.send_mail
    # (Basis-Layout + Inliner, Issue #175)
    email_template_name = "accounts/emails/password_reset.txt"
    html_email_template_name = "accounts/emails/password_reset.html"
    subject_template_name = "accounts/emails/password_reset_subject.txt"
    success_url = reverse_lazy("accounts:password_reset_done")
    form_class = PasswordResetForm

    def form_valid(self, form):
        # Always show success message (don't reveal if email exists)
        # Mails je Adresse und IP drosseln – bei Überschreitung dieselbe Antwort, nur ohne Versand
        if not _mail_allowed(
            self.request,
            form.cleaned_data["email"],
            scope="password-reset",
            per_ip=PASSWORD_RESET_MAILS_PER_IP_PER_HOUR,
            per_address=PASSWORD_RESET_MAILS_PER_ADDRESS_PER_HOUR,
        ):
            return HttpResponseRedirect(self.get_success_url())
        # Konto suchen und Mail versenden erst nach dem Senden der Antwort: Ohne Postausgang (TASKS_BACKEND
        # immediate) liefe der Versand sonst nur für Adressen mit Konto in der Anfrage, die Antwortzeit verriete es
        form.nach_der_antwort = []
        antwort = super().form_valid(form)
        return _UmleitungMitNacharbeit(antwort["Location"], form.nach_der_antwort)


class PasswordResetDoneView(DjangoPasswordResetDoneView):
    """Password reset email sent confirmation."""

    template_name = "accounts/password_reset_done.html"


class PasswordResetConfirmView(DjangoPasswordResetConfirmView):
    """Set new password after reset."""

    template_name = "accounts/password_reset_confirm.html"
    success_url = reverse_lazy("accounts:password_reset_complete")
    form_class = SetPasswordForm

    def form_valid(self, form):
        response = super().form_valid(form)
        # Der Link kam per E-Mail – wer ihn einlöst, kontrolliert das Postfach
        user = form.user
        # Mit dem alten Passwort gilt keine Sitzung mehr: Sie enden samt Einträgen der Geräteliste, offenen
        # WebSocket-Verbindungen und Zugängen verbundener Anwendungen (Issues #1215, #1885)
        SessionService.end_sessions_after_security_event(user, by=oidc_audit.BY_PASSWORD_CHANGE, request=self.request)
        if str(self.request.session.get(SESSION_KEY, "")) == str(user.pk):
            # Der Browser war selbst mit diesem Konto angemeldet: Seine Sitzung ist eben mit geendet. Ohne Leeren
            # speicherte die Antwort sie erneut und scheiterte an der gelöschten Zeile (SessionInterrupted, 400).
            self.request.session.flush()
        confirm_email(user)
        security_notifications.notify(
            user,
            security_notifications.PASSWORD_CHANGED,
            "Passwort zurückgesetzt",
            "Das Passwort deines Kontos wurde über den Link aus der E-Mail „Passwort zurücksetzen“ neu gesetzt.",
            request=self.request,
        )
        # Wer den Link einlöst, hat das Konto nachgewiesen: Fehlversuche Dritter sperren diesen Browser nicht aus
        return known_device.remember(self.request, response, user.email)


class PasswordResetCompleteView(DjangoPasswordResetCompleteView):
    """Password reset complete confirmation."""

    template_name = "accounts/password_reset_complete.html"


# =============================================================================
# Anmeldelink per E-Mail (Issue #1923, siehe anmeldelink.py)
# =============================================================================

LOGIN_LINK_ADDRESS_SESSION_KEY = "anmeldelink_adresse"
#: Ziel nach der Anmeldung: bleibt im Browser, der den Link angefordert hat, und reist nicht in der Mail
LOGIN_LINK_NEXT_SESSION_KEY = "anmeldelink_ziel"
LOGIN_LINK_INVALID_MESSAGE = (
    "Dieser Anmeldelink gilt nicht mehr. Er ist 15 Minuten gültig und lässt sich einmal verwenden. "
    "Fordere einfach einen neuen an."
)


class LoginLinkRequestView(View):
    """Anmeldelink anfordern. Antwort und Antwortzeit verraten nicht, ob es zu der Adresse ein Konto gibt."""

    http_method_names = ["post"]

    def post(self, request):
        if not anmeldelink.aktiv():
            raise Http404
        next_url = safe_next_url(request, request.POST.get("next"))
        email = (request.POST.get("email") or "").strip()
        try:
            validate_email(email)
        except ValidationError:
            angaben = {"hinweis": LOGIN_HINT_LINK_ADDRESS, **({"next": next_url} if next_url else {})}
            return redirect(f"{reverse('accounts:login')}?{urlencode(angaben)}")

        request.session[LOGIN_LINK_ADDRESS_SESSION_KEY] = email[:255]
        request.session[LOGIN_LINK_NEXT_SESSION_KEY] = next_url
        ziel = reverse("accounts:login_link_sent")
        # Mails je Adresse und IP drosseln – bei Überschreitung dieselbe Antwort, nur ohne Versand
        if not _mail_allowed(
            request,
            email,
            scope="login-link",
            per_ip=anmeldelink.MAILS_PER_IP_PER_HOUR,
            per_address=anmeldelink.MAILS_PER_ADDRESS_PER_HOUR,
        ):
            return HttpResponseRedirect(ziel)
        basis = mail_basis(request)
        # Der Link gilt nur in diesem Browser: Seine Sitzung merkt sich die Kennung, die im Link steht
        bindung = anmeldelink.browser_merken(request)
        # Konto suchen und den Versand als Auftrag anlegen erst nach dem Senden der Antwort (wie „Passwort vergessen“)
        return _UmleitungMitNacharbeit(ziel, [lambda: anmeldelink.anfordern(basis, email, bindung)])


class LoginLinkSentView(View):
    """„Schau in dein Postfach“: dieselbe Seite, ob es das Konto gibt oder nicht."""

    template_name = "accounts/login_link_sent.html"

    def get(self, request):
        if not anmeldelink.aktiv():
            raise Http404
        return render(request, self.template_name, {"adresse": request.session.get(LOGIN_LINK_ADDRESS_SESSION_KEY, "")})


@method_decorator(never_cache, name="dispatch")
class LoginLinkConfirmView(View):
    """
    Seite hinter dem Anmeldelink. Der Aufruf (GET) zeigt nur „Als … anmelden“: Link-Prüfer in Mailprogrammen rufen
    Links vorab auf und dürfen ihn nicht verbrauchen. Erst der Knopf (POST) löst ihn ein.

    Der Link gilt nur in dem Browser, der ihn angefordert hat (``anmeldelink.browser_merken``). Ein anderer Browser
    bekommt die Seite „in diesem Browser nicht gültig“ mit dem Angebot, einen neuen Link an dieselbe Adresse zu
    schicken (``_neuer_link``); der Link bleibt dabei für den richtigen Browser bestehen.
    """

    template_name = "accounts/login_link_confirm.html"

    def dispatch(self, request, *args, **kwargs):
        if not anmeldelink.aktiv():
            raise Http404
        response = super().dispatch(request, *args, **kwargs)
        # Der Link steht in der Adresse dieser Seite: Er wandert an keine fremde Seite. same-origin statt no-referrer,
        # sonst senden Browser beim Absenden des Formulars „Origin: null“, und die CSRF-Prüfung lehnt es ab (#1765).
        response["Referrer-Policy"] = "same-origin"
        return response

    def _abgewiesen(self, request, fehler: str = LOGIN_LINK_INVALID_MESSAGE):
        return render(request, self.template_name, {"fehler": fehler}, status=410)

    def _anderer_browser(self, request, user):
        """Gültiger Link, aber nicht aus diesem Browser angefordert. Wer ihn hat, hat die Mail und kennt die Adresse."""
        return render(request, self.template_name, {"konto": user, "anderer_browser": True}, status=403)

    def _neuer_link(self, request, user, token):
        """
        „Neuen Link senden“ aus einem anderen Browser. Der vorgelegte Link belegt den Zugang zum Postfach: Die
        Anforderung zählt einmal je vorgelegtem Link (``anmeldelink.ersatz_vormerken``) statt ins Kontingent je
        Adresse, das ein Dritter mit Anforderungen für eine fremde Adresse aufbrauchen kann. Die Grenze je
        IP-Adresse gilt weiter. Die Antwort ist dieselbe, ob eine Mail hinausgeht oder nicht.
        """
        from .two_factor_policy import client_ip

        request.session[LOGIN_LINK_ADDRESS_SESSION_KEY] = user.email[:255]
        request.session[LOGIN_LINK_NEXT_SESSION_KEY] = ""
        ziel = reverse("accounts:login_link_sent")
        if not _plaetze_belegen({f"login-link:ip:{client_ip(request)}": anmeldelink.MAILS_PER_IP_PER_HOUR}):
            return HttpResponseRedirect(ziel)
        # Erst vormerken, dann die neue Kennung: Ein wiederholter Klick bekäme sonst eine weitere Kennung ohne Mail und
        # verdrängte die des schon verschickten Links aus der Sitzung (sie merkt sich nur die jüngsten)
        if not anmeldelink.ersatz_vormerken(user, token):
            return HttpResponseRedirect(ziel)
        basis = mail_basis(request)
        bindung = anmeldelink.browser_merken(request)
        return _UmleitungMitNacharbeit(ziel, [lambda: anmeldelink.erneut_anfordern(user, token, basis, bindung)])

    def get(self, request, uidb64, bindung, token):
        user = anmeldelink.pruefen(uidb64, bindung, token)
        if user is None:
            return self._abgewiesen(request)
        if not anmeldelink.vom_selben_browser(request, bindung):
            return self._anderer_browser(request, user)
        return render(request, self.template_name, {"konto": user})

    def _ziel(self, request, user) -> str:
        """Ziel aus der Sitzung des Browsers, der den Link für dieses Konto angefordert hat; sonst keins."""
        adresse = str(request.session.pop(LOGIN_LINK_ADDRESS_SESSION_KEY, ""))
        ziel = request.session.pop(LOGIN_LINK_NEXT_SESSION_KEY, "")
        if adresse.strip().lower() != user.email.lower():
            return ""
        return safe_next_url(request, ziel)

    def post(self, request, uidb64, bindung, token):
        user = anmeldelink.pruefen(uidb64, bindung, token)
        if user is None:
            return self._abgewiesen(request)
        if not anmeldelink.vom_selben_browser(request, bindung):
            if request.POST.get("neu"):
                return self._neuer_link(request, user, token)
            return self._anderer_browser(request, user)
        if not anmeldelink.einloesen(user, token):
            return self._abgewiesen(request)
        anmeldelink.browser_vergessen(request, bindung)
        hindernis = anmeldehindernis(user, weg="mit Anmeldelink")
        if hindernis is not None:
            return self._abgewiesen(request, " ".join(hindernis.messages))
        # Ein anderes, noch angemeldetes Konto meldet ``zweiter_schritt`` ab; das Ziel steht deshalb schon hier fest
        next_url = self._ziel(request, user)
        return weiter_nach_erster_pruefung(
            request, user, bool(request.POST.get("remember_me")), next_url, grund=anmeldelink.GRUND
        )


# =============================================================================
# Registration (for invited users)
# =============================================================================


class RegisterView(View):
    """
    Registration view for invited users.

    Only allows registration if there's a pending invitation token in session.
    """

    template_name = "accounts/register.html"

    def get(self, request):
        # Check for pending invitation
        invitation_token = request.session.get("pending_invitation_token")
        if not invitation_token:
            messages.error(request, "Registrierung ist nur mit einer Einladung möglich.")
            return redirect("accounts:login")

        # Get invitation
        invitation = self.get_invitation(invitation_token)
        if not invitation:
            messages.error(request, "Einladung nicht gefunden oder abgelaufen.")
            request.session.pop("pending_invitation_token", None)
            return redirect("accounts:login")

        if self.account_exists(invitation):
            messages.info(request, "Ein Konto mit dieser E-Mail existiert bereits. Bitte melden Sie sich an.")
            return redirect("accounts:login")

        form = RegistrationForm(email=invitation.email)

        return render(
            request,
            self.template_name,
            {
                "form": form,
                "invitation": invitation,
            },
        )

    def post(self, request):
        # Check for pending invitation
        invitation_token = request.session.get("pending_invitation_token")
        if not invitation_token:
            messages.error(request, "Registrierung ist nur mit einer Einladung möglich.")
            return redirect("accounts:login")

        # Get invitation
        invitation = self.get_invitation(invitation_token)
        if not invitation:
            messages.error(request, "Einladung nicht gefunden oder abgelaufen.")
            request.session.pop("pending_invitation_token", None)
            return redirect("accounts:login")

        # Ein vorhandenes Konto (in jeder Schreibweise der Adresse) nimmt die Einladung nach der Anmeldung an
        if self.account_exists(invitation):
            messages.info(request, "Ein Konto mit dieser E-Mail existiert bereits. Bitte melden Sie sich an.")
            return redirect("accounts:login")

        form = RegistrationForm(request.POST, email=invitation.email)

        if form.is_valid():
            # Konto anlegen; die Adresse ist mit dem Einladungslink bestätigt
            user = create_invited_account(form)
            nutzungsbedingungen.festhalten(user, request)

            # Log the user in
            auth_login(request, user)

            # Track session
            if request.session.session_key:
                SessionService.create_session(user, request, request.session.session_key)

            # Redirect to accept invitation
            messages.success(request, f"Willkommen, {user.first_name}! Ihr Konto wurde erstellt.")
            antwort = redirect("work:accept_invitation", token=invitation_token)
            return known_device.remember(request, antwort, user.email)

        return render(
            request,
            self.template_name,
            {
                "form": form,
                "invitation": invitation,
            },
        )

    @staticmethod
    def account_exists(invitation) -> bool:
        """Gibt es schon ein Konto zur eingeladenen Adresse, ohne Beachtung der Groß-/Kleinschreibung?"""
        from .models import User

        return User.objects.mit_email(invitation.email).exists()

    def get_invitation(self, token):
        """Get and validate the invitation."""
        from django.utils import timezone

        from apps.tenants.models import UserInvitation

        return UserInvitation.find_by_token(
            token, UserInvitation.objects.filter(accepted_at__isnull=True, expires_at__gt=timezone.now())
        )


SELF_REGISTER_MAILS_PER_IP_PER_HOUR = 10
SELF_REGISTER_MAILS_PER_ADDRESS_PER_HOUR = 3


def _platz_belegen(key: str, dauer: int) -> int | None:
    """
    Einen Platz im Zähler ``key`` belegen und den neuen Stand liefern. Anlegen und Erhöhen sind je für sich atomar:
    Läuft der Zähler zwischen beiden ab oder legt ihn eine andere Anfrage gerade neu an, beginnt der Versuch von vorn,
    damit keine Anfrage ungezählt bleibt. ``None``: nicht gelungen, die Anfrage gilt dann als abgewiesen.
    """
    for _ in range(3):
        if cache.add(key, 1, dauer):
            return 1
        try:
            return int(cache.incr(key))
        except ValueError:  # zwischen Anlegen und Erhöhen abgelaufen
            continue
    return None


def mail_basis(request) -> str:
    """
    Adresse der Installation für Links in Mails (``https://…``, ohne Pfad).

    Nie ungeprüft der Host der Anfrage: ``ALLOWED_HOSTS`` lässt jede Subdomain der Hauptdomain zu, und der Link in
    einer echten Mail zeigte sonst auf einen Namen, den die anfragende Person gewählt hat. Der Host der Anfrage gilt
    nur, wenn der Betrieb ihn eingetragen hat (eigener Host eines Bürgerportals, ``PORTAL_HOSTS``): Dort liegt die
    Sitzung der Person. Sonst ``SITE_URL``.
    """
    host = request.get_host()
    domain, _port = split_domain_port(host.lower())
    if domain and domain in getattr(settings, "PORTAL_HOSTS", {}):
        return f"{'https' if request.is_secure() else 'http'}://{host}"
    return str(settings.SITE_URL).rstrip("/")


def _plaetze_belegen(limits: dict[str, int], dauer: int = 60 * 60) -> bool:
    """
    Je einen Platz in mehreren Zählern belegen (Schlüssel → Grenze); ``False``: Eine Grenze ist überschritten.

    Jeder Zähler wird erst erhöht und dann verglichen: Gleichzeitige Anfragen bestehen so nicht gemeinsam eine Prüfung,
    die jede für sich noch unter der Grenze sieht. Ist eine Grenze überschritten, gibt die Anfrage ihre Plätze zurück.
    """
    reserviert: list[str] = []
    for key, limit in limits.items():
        stand = _platz_belegen(key, dauer)
        if stand is not None:
            reserviert.append(key)
        if stand is None or stand > limit:
            for belegt in reserviert:
                with contextlib.suppress(ValueError):
                    cache.decr(belegt)
            return False
    return True


def _mail_allowed(request, email: str, *, scope: str, per_ip: int, per_address: int) -> bool:
    """Mails an eine Adresse je IP und Adresse und Stunde drosseln (``scope`` trennt die Zähler)."""
    from .two_factor_policy import client_ip

    address_key = hashlib.sha256(email.strip().lower().encode()).hexdigest()
    return _plaetze_belegen(
        {
            f"{scope}:ip:{client_ip(request)}": per_ip,
            f"{scope}:address:{address_key}": per_address,
        }
    )


def _registration_mail_allowed(request, email: str) -> bool:
    """Bestätigungsmails je IP und Adresse drosseln – die Registrierung darf kein Werkzeug für Mail-Fluten sein."""
    return _mail_allowed(
        request,
        email,
        scope="self-register",
        per_ip=SELF_REGISTER_MAILS_PER_IP_PER_HOUR,
        per_address=SELF_REGISTER_MAILS_PER_ADDRESS_PER_HOUR,
    )


def registration_state_response(request, org, membership):
    """Antwort für eine bestehende Mitgliedschaft: aktiv, Anfrage offen oder deaktiviert."""
    if membership.is_active:
        messages.info(request, f"Du bist bereits Mitglied bei {org.name}.")
        if request.user.is_authenticated:
            return redirect("work:dashboard", org_slug=org.slug)
        dashboard = reverse("work:dashboard", kwargs={"org_slug": org.slug})
        return redirect(f"{reverse('accounts:login')}?next={quote(dashboard)}")
    if membership.registration_requested_at:
        return render(
            request,
            "accounts/registration_pending.html",
            {"org": org, "state": "pending", "email": membership.user.email},
        )
    messages.error(request, f"Dein Zugang zu {org.name} ist derzeit deaktiviert. Bitte wende dich an die Organisation.")
    return redirect("accounts:login")


class SelfRegisterView(View):
    """
    Selbstregistrierung für Organisationen mit aktivierter Registrierung.

    URL: /accounts/register/<org_slug>/
    Ablauf: Formular → Bestätigungslink per E-Mail → erst nach dem Klick, angemeldet mit dem neuen Konto,
    entsteht die Mitgliedschaft (sofort aktiv oder als offene Anfrage; ``SelfRegisterConfirmView``). Die
    Registrierung meldet nicht an; bereits angemeldete Konten mit bestätigter Adresse treten direkt bei.
    """

    template_name = "accounts/self_register.html"

    def dispatch(self, request, *args, **kwargs):
        from apps.tenants.models import Membership, Organization

        self.org = get_object_or_404(Organization, slug=kwargs["org_slug"], is_active=True)
        if not self.org.registration_enabled:
            messages.error(request, "Selbstregistrierung ist für diese Organisation nicht aktiviert.")
            return redirect("accounts:login")

        if request.user.is_authenticated:
            membership = Membership.objects.filter(user=request.user, organization=self.org).first()
            if membership is not None:
                return registration_state_response(request, self.org, membership)

        return super().dispatch(request, *args, **kwargs)

    def get(self, request, **kwargs):
        from .forms import SelfRegistrationForm

        form = SelfRegistrationForm(org=self.org, user=request.user if request.user.is_authenticated else None)
        return render(request, self.template_name, {"form": form, "org": self.org})

    def post(self, request, **kwargs):
        from apps.work.organization import services as organization_services

        from .forms import SelfRegistrationForm
        from .models import User

        form = SelfRegistrationForm(
            request.POST,
            org=self.org,
            user=request.user if request.user.is_authenticated else None,
        )
        if not form.is_valid():
            return render(request, self.template_name, {"form": form, "org": self.org})

        # Angemeldet liefert das Formular immer die Adresse des Kontos
        email = form.cleaned_data["email"]
        if not self.org.is_email_allowed_for_registration(email):
            domains = self.org.registration_email_domains
            form.add_error("email", f"Nur E-Mail-Adressen mit folgenden Domains sind erlaubt: {', '.join(domains)}")
            return render(request, self.template_name, {"form": form, "org": self.org})

        if request.user.is_authenticated and request.user.email_verified:
            membership = organization_services.join_by_self_registration(self.org, request.user)
            if membership.is_active:
                messages.success(request, f"Willkommen bei {self.org.name}!")
                return redirect("work:dashboard", org_slug=self.org.slug)
            return registration_state_response(request, self.org, membership)

        if not _registration_mail_allowed(request, email):
            form.add_error(None, "Gerade wurden zu viele Registrierungen angefordert. Bitte versuche es später erneut.")
            return render(request, self.template_name, {"form": form, "org": self.org})

        if request.user.is_authenticated:
            mail_sent = organization_services.start_self_registration(self.org, request.user)
        elif User.objects.mit_email(email).exists():
            # Ein bestehendes Konto wird nie ohne Anmeldung übernommen (sonst Kontoübernahme per E-Mail-Adresse).
            # Die Antwort ist dieselbe wie für eine neue Adresse, auch in der Rechenzeit für das Passwort: Dass es
            # das Konto gibt, steht nur in der Mail an die Adresse.
            make_password(form.cleaned_data["password1"])
            mail_sent = send_existing_account_notice(self.org, email)
        else:
            user = User.objects.create_user(
                email=email,
                password=form.cleaned_data["password1"],
                first_name=form.cleaned_data["first_name"],
                last_name=form.cleaned_data["last_name"],
                **nutzungsbedingungen.angaben(),
            )
            nutzungsbedingungen.festhalten(user, request)
            mail_sent = organization_services.start_self_registration(self.org, user)
        return render(
            request,
            "accounts/registration_pending.html",
            {"org": self.org, "state": "confirm", "email": email, "mail_failed": not mail_sent},
        )


class SelfRegisterConfirmView(View):
    """
    Bestätigungslink der Selbstregistrierung.

    GET zeigt nur die Bestätigung – Link-Scanner in Mailprogrammen rufen Links vorab auf. Erst POST
    bestätigt die Adresse und legt die Mitgliedschaft an, und nur für die Person, die mit dem Konto des
    Links angemeldet ist: Der Link beweist die Kontrolle über das Postfach, die Anmeldung (Passwort und
    gegebenenfalls zweiter Faktor) die über das Konto. Ohne Anmeldung führt der Link zur Anmeldung und
    danach hierher zurück; der Link selbst meldet nie an. Wem eine Adresse gehört, die jemand anderes
    registriert hat, übernimmt das Konto über „Passwort vergessen“ – das ersetzt das fremde Passwort und
    beendet dessen Sitzungen.
    """

    template_name = "accounts/self_register_confirm.html"

    def dispatch(self, request, *args, **kwargs):
        from apps.tenants.models import Organization
        from apps.work.organization import selectors as organization_selectors

        self.org = get_object_or_404(Organization, slug=kwargs["org_slug"], is_active=True)
        self.token = organization_selectors.find_registration_token(kwargs["token"])
        if self.token is None:
            return render(request, self.template_name, {"org": self.org, "invalid": True}, status=404)
        return super().dispatch(request, *args, **kwargs)

    def login_url(self, request) -> str:
        """Anmeldung, die danach zu diesem Link zurückführt."""
        return f"{reverse('accounts:login')}?next={quote(request.path)}"

    def page_context(self, request) -> dict:
        signed_in = request.user.is_authenticated
        return {
            "org": self.org,
            "email": self.token.email,
            "login_url": self.login_url(request),
            "needs_login": not signed_in,
            "other_account": signed_in and request.user.pk != self.token.user_id,
        }

    def get(self, request, **kwargs):
        return render(request, self.template_name, self.page_context(request))

    def post(self, request, **kwargs):
        from apps.work.organization import services as organization_services

        # Bestätigt wird nur das Konto, mit dem die Person angemeldet ist (siehe Klassendokumentation)
        if not request.user.is_authenticated:
            return redirect(self.login_url(request))
        if request.user.pk != self.token.user_id:
            return render(request, self.template_name, self.page_context(request), status=403)

        try:
            membership = organization_services.confirm_self_registration(self.org, self.token, request.user)
        except organization_services.ServiceError as exc:
            return render(request, self.template_name, {"org": self.org, "error": str(exc)}, status=400)

        # Die neue Mitgliedschaft kann einen zweiten Faktor verlangen: Richtlinie sofort neu prüfen
        request.session.pop(POLICY_CACHE_SESSION_KEY, None)
        if not membership.is_active:
            return registration_state_response(request, self.org, membership)
        messages.success(request, f"Deine E-Mail-Adresse ist bestätigt – willkommen bei {self.org.name}!")
        return redirect("work:dashboard", org_slug=self.org.slug)
