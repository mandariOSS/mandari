# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Endpunkte des OpenID-Connect-Anbieters (Issue #1206).

Die Ansichten von django-oauth-toolkit, ergänzt um:

- Schalter ``OIDC_PROVIDER_ENABLED``: aus → jeder Endpunkt antwortet mit 404, auch die Discovery
- ``authorize``: läuft über die Anmeldung von mandari. Wer eine offene Pflicht zum zweiten Faktor oder zum
  Sicherheitsschlüssel hat, gilt nicht als angemeldet und muss sie erst erfüllen. ``prompt=login`` und ein
  überschrittenes ``max_age`` führen zur erneuten Anmeldung; bis dahin gibt es für die Anfrage keinen Code
  (:mod:`.reauth`). ``max_age`` und ``auth_time`` beziehen sich auf die Anmeldung in dieser Sitzung.
  ``prompt=none`` meldet nur Anwendungen ohne Zustimmungsseite still an, ein ``id_token_hint`` muss zur
  angemeldeten Person passen. Öffentliche Clients (ohne Secret, etwa eine App) bekommen einen Code nur nach einer
  Anmeldung für genau diese Anfrage, nie aus einer bestehenden Sitzung und nie mit ``prompt=none``: Ihre Client-ID
  und ihr Rückweg sind öffentlich (RFC 8252, Abschnitt 8.6).
  ``approval_prompt`` der Anfrage gilt nicht: Fremde Anwendungen fragen jedes Mal (``REQUEST_APPROVAL_PROMPT``).
  Verlangt die Anwendung einen geschützten Scope (``catalog.PROTECTED``, #565), braucht das Konto einen zweiten
  Faktor (sonst geht es zur Einrichtung), die Anmeldung in der Sitzung muss mit diesem Faktor gewesen sein
  (:func:`.reauth.login_with_second_factor`) und darf höchstens ``catalog.PROTECTED_MAX_LOGIN_AGE`` zurückliegen;
  sonst erneute Anmeldung wie bei ``max_age``.
- ``token``: Ratenbegrenzung je Adresse; Gerätefreigabe (RFC 8628) gibt es nicht
- ``revoke`` (RFC 7009): Ratenbegrenzung je Adresse wie am Token-Endpunkt (#1215)
- ``introspect`` (RFC 7662): nur für die Anwendung selbst, mit Client-Authentifizierung und nur über eigene Tokens,
  Ratenbegrenzung je Adresse
- Discovery: nennt nur, was mandari tatsächlich anbietet, auch ``private_key_jwt`` (RFC 7523, #565)
- „Verbundene Anwendungen“: Kontoseite mit Widerruf; Profilseiten widerrufen über dieselbe Seite und kehren mit
  ``zurueck`` direkt zu sich zurück (#1591)
- Zustimmungsseite: nennt den Bereich, der eine Anwendung registriert hat (Kommune oder Fraktion, #1591)
"""

from __future__ import annotations

import calendar
import json
from collections.abc import Callable
from functools import wraps
from typing import Any, cast
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseBase, JsonResponse, QueryDict
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from oauth2_provider import views as dot_views
from oauth2_provider.exceptions import OAuthToolkitError
from oauth2_provider.models import get_access_token_model, get_application_model, get_grant_model
from oauth2_provider.settings import oauth2_settings
from oauth2_provider.views.mixins import OAuthLibMixin
from oauthlib.common import Request as OAuthlibRequest

from apps.common.next_url import safe_next_url

from .. import security_audit
from ..middleware import REQUIREMENT_TARGETS, offene_pflicht
from ..services import TwoFactorService
from ..views import REAUTH_PARAM
from . import catalog, provider_enabled, reauth, selectors, services, throttle
from .access import effective_scopes, has_second_factor
from .client_assertion import ALGORITHMS
from .validator import signed_in_as

ViewFunction = Callable[..., HttpResponseBase]

DEVICE_CODE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"


def only_when_enabled(view: ViewFunction) -> ViewFunction:
    """Endpunkt nur bei eingeschaltetem Anbieter, sonst 404 (wie Provisioning v2: keine Auskunft, ob es ihn gibt).

    ``wraps`` übernimmt die Kennzeichen der Ansicht, etwa ``csrf_exempt`` der Token-Endpunkte.
    """

    @wraps(view)
    def wrapper(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        if not provider_enabled():
            raise Http404
        return view(request, *args, **kwargs)

    return wrapper


def _prompt(request: HttpRequest) -> set[str]:
    return set(request.GET.get("prompt", "").split())


def _requests_protected_scope(request: HttpRequest) -> bool:
    """Verlangt die Anfrage einen geschützten Scope (``catalog.PROTECTED``, #565)?"""
    data = request.POST if request.method == "POST" else request.GET
    return catalog.protected_in(str(data.get("scope", "")))


def _login_too_old(request: HttpRequest) -> bool:
    """
    Verlangt die Anwendung mit ``max_age`` eine jüngere Anmeldung, als die Person in dieser Sitzung hat?

    Maßgeblich ist die Anmeldung in dieser Sitzung (:func:`.reauth.login_time`), nicht ``User.last_login``: Eine
    Anmeldung auf einem anderen Gerät macht eine alte Sitzung nicht wieder jung. Ein geschützter Scope (#565) wirkt
    wie ``max_age`` mit ``catalog.PROTECTED_MAX_LOGIN_AGE`` und verlangt dazu, dass diese Anmeldung mit zweitem Faktor
    war: Ein Faktor, der erst nach einer Anmeldung nur mit Passwort eingerichtet wurde, genügt nicht.

    Ohne gemerkten Zeitpunkt (angemeldet vor dieser Regel) ist die Anmeldung immer zu alt, auch ohne ``max_age``:
    Die Kette aus dem Code hätte kein ``auth_time``, und ``validate_refresh_token`` lehnt jede Erneuerung ohne
    bekannten Zeitpunkt ab. Die Anwendung bekäme Tokens, die nach 15 Minuten enden (#1957).
    """
    logged_in = reauth.login_time(request)
    if logged_in is None:
        return True
    raw = request.GET.get("max_age", "").strip()
    limits = [int(raw)] if raw.isdigit() else []
    if _requests_protected_scope(request):
        if not reauth.login_with_second_factor(request):
            return True
        limits.append(int(catalog.PROTECTED_MAX_LOGIN_AGE.total_seconds()))
    if not limits:
        return False
    return bool((timezone.now() - logged_in).total_seconds() > min(limits))


def _passkey_alone(request: HttpRequest, user: Any) -> bool:
    """
    Hat sich die Person in dieser Sitzung mit Passkey allein angemeldet, und hat das Konto keine Authenticator-App?
    Der Passkey ersetzt das Passwort, nicht den zweiten Faktor (#1923): Eine weitere Anmeldung mit Passkey führte
    wieder hierher.
    """
    return reauth.login_with_passkey_only(request) and not TwoFactorService().is_2fa_enabled(user)


def _request_ids(request: HttpRequest) -> tuple[str, str]:
    """Client-ID und ``state`` der Anfrage; beim Formular der Zustimmungsseite die Werte, aus denen der Code entsteht."""
    data = request.POST if request.method == "POST" else request.GET
    return str(data.get("client_id", "")), str(data.get("state", ""))


def _reauth_pending(request: HttpRequest) -> bool:
    return reauth.pending(request, *_request_ids(request))


def _public_client(request: HttpRequest) -> bool:
    """Kommt die Anfrage von einem öffentlichen Client (ohne Secret, etwa einer App)?"""
    known = getattr(request, "_oidc_public_client", None)
    if known is None:
        client_id = _request_ids(request)[0]
        model = get_application_model()
        known = bool(client_id) and model.objects.filter(client_id=client_id, client_type=model.CLIENT_PUBLIC).exists()
        request._oidc_public_client = known  # type: ignore[attr-defined]  # je Anfrage nur einmal nachsehen
    return bool(known)


def _proof(request: HttpRequest) -> str:
    """Kennung der Anmeldung für die Anfrage aus dem Rückweg der Anmeldeseite (:data:`.reauth.PROOF_PARAM`)."""
    return str(request.GET.get(reauth.PROOF_PARAM, ""))


def _login_needed_for_request(request: HttpRequest) -> bool:
    """
    Braucht die Anfrage eine Anmeldung für sich selbst? Bei öffentlichen Clients immer, bis die Person sich für genau
    diese Anfrage angemeldet hat (:func:`.reauth.login_for`): Client-ID und Rückweg einer App sind öffentlich
    (RFC 8252, Abschnitt 8.6).
    """
    return _public_client(request) and not reauth.login_for(request, *_request_ids(request), _proof(request))


def _code_since_login(request: HttpRequest, token: str) -> bool:
    """
    Hat die Person seit ihrer Anmeldung für die Anfrage (:func:`.reauth.logged_in_at`) schon einen Code dieser
    Anwendung bekommen? Nachweis aus der Datenbank: ein offener Code oder ein Token aus einem eingelösten Code, nicht
    aus einer Erneuerung. Unbekannter Zeitpunkt zählt als ja.
    """
    since = reauth.logged_in_at(request, token)
    if since is None:
        return True
    issued = {"user": request.user, "application__client_id": _request_ids(request)[0], "created__gte": since}
    return bool(
        get_grant_model().objects.filter(**issued).exists()
        or get_access_token_model().objects.filter(source_refresh_token__isnull=True, **issued).exists()
    )


def _silent_public(request: HttpRequest) -> bool:
    """``prompt=none`` eines öffentlichen Clients: bekommt nie einen Code, auch nicht nach einer Anmeldung für sie."""
    return "none" in _prompt(request) and _public_client(request)


def _ignore_approval_prompt(request: HttpRequest) -> None:
    """``approval_prompt`` der Anfrage nicht beachten, sonst wählte die Anwendung selbst ``auto`` statt Zustimmung."""
    if "approval_prompt" in request.GET:
        query = request.GET.copy()
        del query["approval_prompt"]
        request.GET = QueryDict(query.urlencode())


class AuthorizeView(dot_views.AuthorizationView):  # type: ignore[misc]  # Bibliothek ohne Typen
    """Autorisierungs-Endpunkt mit der Anmeldung von mandari und einer schlichten Zustimmungsseite."""

    template_name = "accounts/oidc/zustimmung.html"

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        if not provider_enabled():
            raise Http404
        user = request.user
        signed_in = None
        if user.is_authenticated:
            requirement = offene_pflicht(user, request.session)
            if requirement:
                # Offene Zustimmung zu den Nutzungsbedingungen, offene Pflicht zum zweiten Faktor bzw.
                # Sicherheitsschlüssel: gilt nicht als angemeldet
                if "none" in _prompt(request):
                    return cast(HttpResponseBase, self.handle_no_permission())
                target = reverse(REQUIREMENT_TARGETS[requirement])
                return redirect(f"{target}?{urlencode({'next': request.get_full_path()})}")
            if _requests_protected_scope(request) and (not has_second_factor(user) or _passkey_alone(request, user)):
                # Geschützter Scope (#565): ohne zweiten Faktor gibt es keinen Code; erst einrichten. Ebenso nach
                # der Anmeldung mit Passkey allein: Statt im Kreis zur Anmeldeseite geht es zur Authenticator-App
                if "none" in _prompt(request):
                    return cast(HttpResponseBase, self.handle_no_permission())
                target = reverse(REQUIREMENT_TARGETS["totp"])
                return redirect(f"{target}?{urlencode({'next': request.get_full_path()})}")
            if not (
                _login_too_old(request)
                or _reauth_pending(request)
                or _login_needed_for_request(request)
                or _silent_public(request)
            ):
                signed_in = user
        elif "none" not in _prompt(request) and _public_client(request):
            # Ohne Sitzung: zur Anmeldung, deren Rückweg die Kennung für diese Anfrage trägt
            return self.handle_prompt_login()
        # Der Code trägt den Anmeldezeitpunkt dieser Sitzung (auth_time im ID-Token)
        with signed_in_as(signed_in, reauth.login_time(request)):
            return cast(HttpResponseBase, super().dispatch(request, *args, **kwargs))

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        _ignore_approval_prompt(request)
        prompt = _prompt(request)
        if (
            "none" not in prompt
            and "login" not in prompt
            and (_login_too_old(request) or _reauth_pending(request) or _login_needed_for_request(request))
        ):
            # Erst prüfen, ob die Anfrage zu einer bekannten Anwendung und Redirect-URI passt
            try:
                self.validate_authorization_request(request)
            except OAuthToolkitError as error:
                return cast(HttpResponseBase, self.error_response(error, application=None))
            return self.handle_prompt_login()
        return self._answer(
            request, lambda: cast(HttpResponseBase, super(AuthorizeView, self).get(request, *args, **kwargs))
        )

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        # Formular der Zustimmungsseite: Steht für die Anfrage noch eine erneute Anmeldung aus oder reicht die
        # Anmeldung nicht (zu alt, für einen geschützten Scope ohne zweiten Faktor), erst diese
        if _reauth_pending(request) or _login_too_old(request) or _login_needed_for_request(request):
            return self.handle_prompt_login()
        return self._answer(
            request, lambda: cast(HttpResponseBase, super(AuthorizeView, self).post(request, *args, **kwargs))
        )

    def _answer(self, request: HttpRequest, respond: Callable[[], HttpResponseBase]) -> HttpResponseBase:
        """
        Antwort auf eine Anfrage, für die die Person sich angemeldet hat (öffentliche Clients): Nur eine Antwort
        verbraucht die Anmeldung. Gab es seit der Anmeldung schon einen Code (:func:`_code_since_login`), geht es zur
        Anmeldung. Parallele Aufrufe derselben Person warten an der Sperre ihrer Zeile in der Datenbank, bis der erste
        seinen Code gespeichert hat, und sehen ihn dann; die Sperre im Cache (:func:`.reauth.reserve`) weist sie schon
        vorher ab. Endet die Antwort mit dem Rückweg zur Anwendung (Code oder Fehler), gilt die Anmeldung nicht
        weiter; die Zustimmungsseite gibt sie für ihr Formular wieder frei.
        """
        token = _proof(request)
        for_request = (
            _public_client(request)
            and not _silent_public(request)
            and reauth.login_for(request, *_request_ids(request), token)
        )
        if not for_request:
            return respond()
        with transaction.atomic():
            get_user_model().objects.select_for_update().only("pk").get(pk=request.user.pk)
            if _code_since_login(request, token) or not reauth.reserve(token):
                return self.handle_prompt_login()
            response = respond()
        if response.status_code == 200:
            reauth.release(token)
        else:
            reauth.consume(request, token)
        return response

    def handle_prompt_login(self) -> HttpResponseBase:
        """
        Erneut anmelden (auch mit zweitem Faktor), danach weiter ohne ``prompt`` und ``max_age``.

        Bis zur nächsten Anmeldung in dieser Sitzung gibt es für die Anfrage keinen Code (:mod:`.reauth`): Wer das
        Ziel der Weiterleitung ohne Anmeldung aufruft, landet wieder hier. Bei öffentlichen Clients trägt das Ziel die
        Kennung der Anmeldung für diese Anfrage (:func:`.reauth.request_login_for`).
        """
        if self.request.user.is_authenticated:
            reauth.require(self.request, *_request_ids(self.request))
        query = self.request.GET.copy()
        query.pop("prompt", None)
        query.pop("max_age", None)
        query.pop(reauth.PROOF_PARAM, None)
        if _public_client(self.request):
            query[reauth.PROOF_PARAM] = reauth.request_login_for(self.request, *_request_ids(self.request))
        next_url = f"{self.request.path}?{query.urlencode()}"
        return redirect(f"{settings.LOGIN_URL}?{urlencode({REAUTH_PARAM: '1', 'next': next_url})}")

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = cast(dict[str, Any], super().get_context_data(**kwargs))
        context["redirect_host"] = urlsplit(str(context.get("redirect_uri") or "")).netloc
        # Registriert von einer Kommune oder Fraktion (#1591): Die Person sieht, wer hinter der Anwendung steht
        application = context.get("application")
        context["registered_by"] = selectors.registered_by(str(getattr(application, "owner", "") or ""))
        return context


def _rate_limited(request: HttpRequest, endpoint: str) -> HttpResponse | None:
    """429-Antwort, wenn die Adresse ihr Kontingent an ``endpoint`` überschreitet (:mod:`.throttle`), sonst None."""
    if not throttle.exceeded(request, endpoint):
        return None
    security_audit.record_throttled(request, step=endpoint, limit=security_audit.LIMIT_ADDRESS, window_minutes=1)
    response = JsonResponse(
        {"error": "rate_limited", "error_description": "Zu viele Anfragen. Bitte später erneut versuchen."},
        status=429,
    )
    response["Retry-After"] = str(throttle.seconds_until_next_window())
    response["Cache-Control"] = "no-store"
    return response


class TokenView(dot_views.TokenView):  # type: ignore[misc]  # Bibliothek ohne Typen
    """Token-Endpunkt mit Ratenbegrenzung je Adresse."""

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        limited = _rate_limited(request, throttle.STEP_TOKEN_ENDPOINT)
        if limited is not None:
            return limited
        if request.POST.get("grant_type") == DEVICE_CODE_GRANT:
            return JsonResponse({"error": "unsupported_grant_type"}, status=400)
        return cast(HttpResponseBase, super().post(request, *args, **kwargs))


class RevokeView(dot_views.RevokeTokenView):  # type: ignore[misc]  # Bibliothek ohne Typen
    """Widerruf (RFC 7009) mit Ratenbegrenzung je Adresse wie am Token-Endpunkt."""

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        limited = _rate_limited(request, throttle.STEP_REVOKE_ENDPOINT)
        if limited is not None:
            return limited
        return cast(HttpResponseBase, super().post(request, *args, **kwargs))


@method_decorator(csrf_exempt, name="dispatch")
class IntrospectView(OAuthLibMixin, View):  # type: ignore[misc]  # Bibliothek ohne Typen
    """
    Introspektion (RFC 7662) für die Anwendung selbst.

    Die Anwendung weist sich mit Client-ID und Secret aus und erfährt nur etwas über ihre eigenen Access-Tokens;
    alles andere ist ``{"active": false}``. Die Person erscheint nur als ``sub`` (Kennung wie im ID-Token).
    """

    http_method_names = ["post"]

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        limited = _rate_limited(request, throttle.STEP_INTROSPECT_ENDPOINT)
        if limited is not None:
            return limited
        core = self.get_oauthlib_core()
        uri, http_method, body, headers = core._extract_params(request)
        oauth_request = OAuthlibRequest(uri, http_method, body, headers)
        validator = core.server.request_validator
        if not validator.authenticate_client(oauth_request) or oauth_request.client is None:
            response = JsonResponse({"error": "invalid_client"}, status=401)
            response["WWW-Authenticate"] = 'Basic realm="mandari"'
            return response
        client = oauth_request.client
        raw = request.POST.get("token", "")
        if not raw:
            return JsonResponse({"error": "invalid_request", "error_description": "token fehlt."}, status=400)
        token = selectors.own_access_token(client, raw)
        inactive = JsonResponse({"active": False})
        if token is None or not token.is_valid() or not client.is_usable(None):
            return inactive
        if token.user is not None and not token.user.is_active:
            return inactive
        data: dict[str, Any] = {
            "active": True,
            "token_type": "Bearer",
            "scope": " ".join(sorted(effective_scopes(str(token.scope), client, token.user))),
            "client_id": client.client_id,
            "exp": int(calendar.timegm(token.expires.utctimetuple())),
            "iat": int(calendar.timegm(token.created.utctimetuple())),
            "iss": str(oauth2_settings.OIDC_ISS_ENDPOINT),
        }
        if token.user is not None:
            data["sub"] = str(token.user.pk)
        response = JsonResponse(data)
        response["Cache-Control"] = "no-store"
        return response


class DiscoveryView(dot_views.ConnectDiscoveryInfoView):  # type: ignore[misc]  # Bibliothek ohne Typen
    """OpenID Provider Metadata: nur Abläufe, Verfahren und Endpunkte, die mandari anbietet."""

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        response = cast(HttpResponse, super().get(request, *args, **kwargs))
        data = json.loads(response.content)
        signing = list(ALGORITHMS)
        data.update(
            {
                "grant_types_supported": ["authorization_code", "refresh_token", "client_credentials"],
                "id_token_signing_alg_values_supported": ["RS256"],
                "code_challenge_methods_supported": ["S256"],
                # private_key_jwt (RFC 7523) für Anwendungen mit öffentlichen Schlüsseln (#565)
                "token_endpoint_auth_methods_supported": [
                    "client_secret_basic",
                    "client_secret_post",
                    "private_key_jwt",
                    "none",
                ],
                "token_endpoint_auth_signing_alg_values_supported": signing,
                "revocation_endpoint": self._get_endpoint_url(request, "revoke-token", required=True),
                "revocation_endpoint_auth_methods_supported": [
                    "client_secret_basic",
                    "client_secret_post",
                    "private_key_jwt",
                    "none",
                ],
                "revocation_endpoint_auth_signing_alg_values_supported": signing,
                "introspection_endpoint": self._get_endpoint_url(request, "introspect", required=True),
                "introspection_endpoint_auth_methods_supported": [
                    "client_secret_basic",
                    "client_secret_post",
                    "private_key_jwt",
                ],
                "introspection_endpoint_auth_signing_alg_values_supported": signing,
                "request_parameter_supported": False,
                "request_uri_parameter_supported": False,
            }
        )
        data.pop("client_id_metadata_document_supported", None)
        result = JsonResponse(data)
        result["Access-Control-Allow-Origin"] = "*"
        result["Cache-Control"] = "public, max-age=3600"
        return result


# ---------------------------------------------------------------------------
# Kontoseite „Verbundene Anwendungen“
# ---------------------------------------------------------------------------


class ConnectedApplicationsView(LoginRequiredMixin, View):
    """Anwendungen, die im Namen der Person handeln dürfen, mit Widerruf je Anwendung."""

    template_name = "accounts/oidc/verbundene_anwendungen.html"

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        if not provider_enabled():
            raise Http404
        return super().dispatch(request, *args, **kwargs)

    def get(self, request: HttpRequest) -> HttpResponse:
        context = {
            "applications": selectors.connected_applications(request.user, with_uses=True),
            # Rückweg zur Konto- oder Profilseite, von der die Person kam (wie bei den Sicherheitsschlüsseln)
            "next": safe_next_url(request, request.GET.get("next")),
        }
        return render(request, self.template_name, context)

    def post(self, request: HttpRequest) -> HttpResponse:
        application_id = request.POST.get("application_id", "")
        if application_id.isdigit() and services.revoke_for_user(request, request.user, int(application_id)):
            messages.success(request, "Der Zugang wurde widerrufen. Die Anwendung muss dich erneut fragen.")
        else:
            messages.error(request, "Für diese Anwendung gab es keinen Zugang zu widerrufen.")
        target = reverse("accounts:connected_applications")
        next_url = safe_next_url(request, request.POST.get("next"))
        if next_url and request.POST.get("zurueck"):
            # Widerruf direkt auf einer Profilseite (#1591): zurück dorthin
            return redirect(next_url)
        return redirect(f"{target}?{urlencode({'next': next_url})}" if next_url else target)


authorize = only_when_enabled(AuthorizeView.as_view())
token = only_when_enabled(TokenView.as_view())
revoke = only_when_enabled(RevokeView.as_view())
introspect = only_when_enabled(IntrospectView.as_view())


class UserInfoView(dot_views.UserInfoView):  # type: ignore[misc]  # Bibliothek ohne Typen
    """``userinfo`` nur mit dem Token im Header oder im Formular, nie in der Adresse (RFC 6750, 2.3)."""

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        if "access_token" in request.GET:
            return JsonResponse(
                {"error": "invalid_request", "error_description": "Access tokens are not accepted in the URL."},
                status=400,
            )
        return cast(HttpResponseBase, super().dispatch(request, *args, **kwargs))


userinfo = only_when_enabled(UserInfoView.as_view())
jwks = only_when_enabled(dot_views.JwksInfoView.as_view())
discovery = only_when_enabled(DiscoveryView.as_view())
