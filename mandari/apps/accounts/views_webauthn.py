# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sicherheitsschlüssel und Passkeys: Verwaltung im eigenen Konto, Anmeldung mit Passkey als erstem Schritt (ohne
Passwort, Issue #1923) und Anmeldung im zweiten Schritt (siehe webauthn_service.py).
"""

from __future__ import annotations

import json
from typing import Any, cast

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.views import View

from apps.common.next_url import safe_next_url

from . import known_device, security_audit, security_notifications, webauthn_service
from .forms import anmeldehindernis
from .models import User, WebAuthnCredential
from .oidc import reauth
from .services import remove_security_key
from .two_factor_policy import POLICY_CACHE_SESSION_KEY
from .views import (
    LOGIN_WINDOW_MINUTES,
    MAX_2FA_FAILURES,
    PENDING_2FA_SESSION_KEY,
    REAUTH_PARAM,
    LoginTwoFactorView,
    LoginView,
    complete_login,
    zweiter_schritt,
)

EXPIRED_MESSAGE = "Die Anmeldung ist abgelaufen. Bitte melde dich erneut an."
#: Zweiter Schritt nach der Anmeldung mit Passkey: Der Schlüssel war schon die erste Prüfung
NACH_PASSKEY_MESSAGE = (
    "Nach der Anmeldung mit Passkey gilt hier der Code aus der Authenticator-App oder ein Backup-Code."
)
#: Schritt und Grund im Sicherheitsprotokoll für die Anmeldung mit Passkey als erstem Schritt
PASSKEY = "Passkey"
#: So lange nach der Anmeldung in dieser Sitzung lässt sich ein Schlüssel hinzufügen; danach erst erneut anmelden
REGISTRATION_FRESH_SECONDS = 15 * 60
#: Gründe, aus denen ein Konto gerade keinen Schlüssel hinzufügen darf (``registrierung_gesperrt``)
GESPERRT_ADRESSE = "adresse"
GESPERRT_ANMELDUNG = "anmeldung"
GESPERRT_HINWEISE = {
    GESPERRT_ADRESSE: "Bestätige zuerst deine E-Mail-Adresse. Danach kannst du einen Passkey hinzufügen.",
    GESPERRT_ANMELDUNG: "Bitte melde dich erneut an, bevor du einen Passkey hinzufügst.",
}


def _json_body(request: HttpRequest) -> dict[str, Any]:
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _credential(body: dict[str, Any]) -> dict[str, Any]:
    credential = body.get("credential")
    return credential if isinstance(credential, dict) else {}


def _error(message: str, status: int = 400) -> JsonResponse:
    return JsonResponse({"error": message}, status=status)


def _options_response(options_json: str) -> HttpResponse:
    return HttpResponse(options_json, content_type="application/json")


def registrierung_gesperrt(request: HttpRequest, user: User) -> str:
    """
    Grund, aus dem das Konto gerade keinen Schlüssel hinzufügen darf; leer: erlaubt.

    Ein Passkey meldet allein an und übersteht jeden Passwortwechsel. Deshalb reicht eine offene Sitzung dafür nicht
    (unbeaufsichtigter Browser, abgegriffenes Sitzungs-Cookie): Die Anmeldung in dieser Sitzung muss frisch sein.
    Und die Adresse des Kontos muss bestätigt sein: Wer ein Konto mit einer fremden Adresse anlegt, hinterlegt so
    keinen Schlüssel, der bleibt, wenn die Inhaberin des Postfachs das Passwort neu setzt.
    """
    if not user.email_verified:
        return GESPERRT_ADRESSE
    if not reauth.login_within(request, REGISTRATION_FRESH_SECONDS):
        return GESPERRT_ANMELDUNG
    return ""


class SecurityKeysView(LoginRequiredMixin, View):
    """Sicherheitsschlüssel und Passkeys des eigenen Kontos verwalten."""

    template_name = "accounts/security_keys.html"

    def get(self, request: HttpRequest) -> HttpResponse:
        user = cast(User, request.user)
        next_url = safe_next_url(request, request.GET.get("next"))
        # Nach der erneuten Anmeldung zurück auf diese Seite
        anmelden = f"{reverse('accounts:login')}?{urlencode({REAUTH_PARAM: '1', 'next': request.get_full_path()})}"
        context = {
            "credentials": WebAuthnCredential.objects.filter(user=user),
            "next": next_url,
            "gesperrt": registrierung_gesperrt(request, user),
            "anmelden_url": anmelden,
        }
        return render(request, self.template_name, context)

    def post(self, request: HttpRequest) -> HttpResponse:
        user = cast(User, request.user)
        if request.POST.get("action") == "remove":
            credential: WebAuthnCredential | None
            try:
                credential = WebAuthnCredential.objects.filter(
                    user=user, pk=request.POST.get("credential_id", "")
                ).first()
            except (ValueError, ValidationError):
                credential = None
            if credential is None:
                messages.error(request, "Sicherheitsschlüssel nicht gefunden.")
            elif not user.check_password(request.POST.get("password", "")):
                messages.error(request, "Das Passwort ist nicht korrekt.")
            else:
                remove_security_key(credential)
                request.session.pop(POLICY_CACHE_SESSION_KEY, None)
                security_notifications.notify(
                    user,
                    security_notifications.DEVICE_REMOVED,
                    "Sicherheitsschlüssel entfernt",
                    f"Der Sicherheitsschlüssel „{credential.name}“ wurde aus deinem Konto entfernt.",
                    request=request,
                )
                messages.success(request, f"„{credential.name}“ wurde entfernt.")
        return redirect("accounts:security_keys")


class RegistrationOptionsView(LoginRequiredMixin, View):
    """
    Optionen zum Registrieren eines Schlüssels: nur kurz nach einer Anmeldung und mit bestätigter Adresse
    (``registrierung_gesperrt``). Ohne diese Optionen gibt es keine Challenge, die Registrierung selbst prüft es
    deshalb nicht noch einmal.

    Die Authenticator-App ist keine Voraussetzung mehr (#1923). Passwort und Anmeldelink sind danach aber kein Rückweg:
    Ist ein Schlüssel registriert, verlangt mandari ihn auch dort. Rückweg bei Verlust ist ein zweiter Schlüssel oder
    die Authenticator-App mit ihren Backup-Codes, sonst setzt die Administration die Faktoren zurück.
    """

    http_method_names = ["post"]

    def post(self, request: HttpRequest) -> HttpResponse:
        user = cast(User, request.user)
        gesperrt = registrierung_gesperrt(request, user)
        if gesperrt:
            return _error(GESPERRT_HINWEISE[gesperrt], status=403)
        try:
            return _options_response(webauthn_service.registration_options(request, user))
        except webauthn_service.WebAuthnError as exc:
            return _error(str(exc))


class RegistrationVerifyView(LoginRequiredMixin, View):
    """Signierte Registrierung prüfen und speichern."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest) -> HttpResponse:
        user = cast(User, request.user)
        body = _json_body(request)
        try:
            credential = webauthn_service.register(request, user, _credential(body), str(body.get("name", "")))
        except webauthn_service.WebAuthnError as exc:
            return _error(str(exc))
        request.session.pop(POLICY_CACHE_SESSION_KEY, None)
        security_notifications.notify(
            user,
            security_notifications.DEVICE_ADDED,
            "Sicherheitsschlüssel hinzugefügt",
            f"Deinem Konto wurde der Sicherheitsschlüssel „{credential.name}“ hinzugefügt.",
            request=request,
        )
        messages.success(request, f"„{credential.name}“ wurde hinzugefügt.")
        return JsonResponse({"ok": True})


class LoginOptionsView(View):
    """Optionen für die Anmeldung mit Schlüssel – nur im zweiten Anmeldeschritt."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest) -> HttpResponse:
        data, user = LoginTwoFactorView()._pending(request)  # type: ignore[no-untyped-call]
        if user is None:
            return _error(EXPIRED_MESSAGE, status=401)
        if data.get("passkey"):
            return _error(NACH_PASSKEY_MESSAGE, status=403)
        try:
            return _options_response(webauthn_service.authentication_options(request, user))
        except webauthn_service.WebAuthnError as exc:
            return _error(str(exc))


class LoginVerifyView(View):
    """Anmeldung mit Schlüssel abschließen (gleiche Sperren und Protokollierung wie der Code-Schritt)."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest) -> HttpResponse:
        step = LoginTwoFactorView()
        data, user = step._pending(request)  # type: ignore[no-untyped-call]
        if user is None:
            return _error(EXPIRED_MESSAGE, status=401)
        if data.get("passkey"):
            return _error(NACH_PASSKEY_MESSAGE, status=403)
        if step._recent_failures(user) >= MAX_2FA_FAILURES:
            request.session.pop(PENDING_2FA_SESSION_KEY, None)
            step.log_throttled(request, user)
            return _error("Zu viele fehlgeschlagene Versuche. Bitte warte 15 Minuten.", status=429)
        try:
            webauthn_service.authenticate(request, user, _credential(_json_body(request)))
        except webauthn_service.WebAuthnError as exc:
            step._log(request, user, success=False)
            return _error(str(exc))
        request.session.pop(PENDING_2FA_SESSION_KEY, None)
        step._log(request, user, success=True)
        complete_login(request, user, bool(data.get("remember")), second_factor=True)
        success_url = LoginView().get_success_url(request, data.get("next") or None)  # type: ignore[no-untyped-call]
        response: HttpResponse = known_device.remember(request, JsonResponse({"redirect": success_url}), user.email)
        return response


class PasskeyOptionsView(View):
    """Optionen für die Anmeldung mit Passkey als erstem Schritt: ohne Konto, der Browser bietet die Passkeys an."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest) -> HttpResponse:
        options, beleg = webauthn_service.passkey_options()
        return JsonResponse({"options": json.loads(options), "beleg": beleg})


class PasskeyLoginView(View):
    """
    Anmeldung mit Passkey als erstem Schritt, ohne Adresse und ohne Passwort. Der Passkey ersetzt das Passwort, nicht
    den zweiten Faktor (Entscheidung vom 13.12.2026): Hat das Konto eine Authenticator-App, folgt ihr Code, bei
    Zwei-Faktor-Pflicht ohne App deren Einrichtung (``views.zweiter_schritt``). Als Anmeldung mit zweitem Faktor zählt
    erst der Code. Fehlversuche zählen in die Sperre je Adresse der Anmeldeseite.
    """

    http_method_names = ["post"]

    def post(self, request: HttpRequest) -> HttpResponse:
        body = _json_body(request)
        anmeldung = LoginView()
        limit = anmeldung.rate_limit_reason(anmeldung.get_client_ip(request), "")  # type: ignore[no-untyped-call]
        if limit:
            security_audit.record_throttled(request, step=PASSKEY, limit=limit, window_minutes=LOGIN_WINDOW_MINUTES)
            return _error("Zu viele fehlgeschlagene Anmeldeversuche. Bitte warte 15 Minuten.", status=429)
        try:
            credential = webauthn_service.passkey_authenticate(request, _credential(body), str(body.get("beleg", "")))
        except webauthn_service.WebAuthnError as exc:
            konto = exc.konto
            anmeldung.log_attempt(request, konto.email if konto else "", success=False)  # type: ignore[no-untyped-call]
            security_audit.record("login_failed", request, user=konto, reason=PASSKEY)
            return _error(str(exc))
        user = credential.user
        hindernis = anmeldehindernis(user, weg="mit Passkey")
        if hindernis is not None:
            return _error(" ".join(hindernis.messages), status=403)
        remember = bool(body.get("remember"))
        next_url = safe_next_url(request, str(body.get("next") or ""))
        schritt = zweiter_schritt(request, user, remember, next_url, grund=PASSKEY, passkey=True)
        if schritt:
            return JsonResponse({"redirect": reverse(schritt)})
        anmeldung.log_attempt(request, user.email, success=True)  # type: ignore[no-untyped-call]
        complete_login(request, user, remember)
        # Geschützte Freigaben (OpenID Connect) führen von hier zur Einrichtung der App statt im Kreis zur Anmeldung
        reauth.mark_passkey_only(request)
        messages.success(request, "Erfolgreich angemeldet.")
        success_url = anmeldung.get_success_url(request, next_url or None)  # type: ignore[no-untyped-call]
        response: HttpResponse = known_device.remember(request, JsonResponse({"redirect": success_url}), user.email)
        return response
