# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Seiten zum nachträglichen Bestätigen der E-Mail-Adresse (Issue #1923, Ablauf in ``adressbestaetigung.py``).

Zwei Seiten: „E-Mail-Adresse bestätigen“ zeigt den Stand und verschickt auf Knopfdruck die Mail; die Seite hinter dem
Link aus der Mail bestätigt die Adresse, ebenfalls erst auf Knopfdruck.
"""

from __future__ import annotations

from typing import Any, cast

from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.http import urlencode
from django.views import View
from django.views.decorators.cache import never_cache

from apps.common.cache_ausfall import lesen_streng
from apps.common.next_url import safe_next_url

from . import adressbestaetigung
from .models import User
from .oidc import reauth
from .views import REAUTH_PARAM, LoginView, _mail_allowed, _platz_belegen, mail_basis

#: Stand nach dem Knopf, als Kürzel in der Adresse (Post/Redirect/Get); die Texte stehen in der Vorlage
STAND_GESENDET = "gesendet"
STAND_GEDROSSELT = "gedrosselt"
STAND_FEHLGESCHLAGEN = "fehlgeschlagen"
STAENDE = (STAND_GESENDET, STAND_GEDROSSELT, STAND_FEHLGESCHLAGEN)
#: So lange nach der Anmeldung in dieser Sitzung lässt sich die Adresse bestätigen; danach erst erneut anmelden
FRISCH_SEKUNDEN = 15 * 60


def _seite(next_url: str, stand: str = "") -> str:
    angaben = {**({"stand": stand} if stand else {}), **({"next": next_url} if next_url else {})}
    return reverse("accounts:adresse_bestaetigen") + (f"?{urlencode(angaben)}" if angaben else "")


def _tageszaehler(user: User) -> str:
    return f"adresse-bestaetigen:konto:{user.pk}"


def _mail_erlaubt(request: HttpRequest, user: User) -> bool:
    """
    Grenzen für die Bestätigungsmail: je IP-Adresse und Adresse und Stunde, dazu je Konto und Tag.

    Die Tagesgrenze wird zuerst nur gelesen: Wer an ihr scheitert, belegt keine Plätze der Stunde. Sonst füllten
    abgewiesene Klicks die Stunde, und nach Ablauf des Tages bliebe der Versand gedrosselt.
    """
    tag = _tageszaehler(user)
    if int(lesen_streng(tag) or 0) >= adressbestaetigung.MAILS_PER_ACCOUNT_PER_DAY:
        return False
    if not _mail_allowed(
        request,
        user.email,
        scope="adresse-bestaetigen",
        per_ip=adressbestaetigung.MAILS_PER_IP_PER_HOUR,
        per_address=adressbestaetigung.MAILS_PER_ADDRESS_PER_HOUR,
    ):
        return False
    heute = _platz_belegen(tag, 24 * 60 * 60)
    return heute is not None and heute <= adressbestaetigung.MAILS_PER_ACCOUNT_PER_DAY


@method_decorator(never_cache, name="dispatch")
class AdresseBestaetigenView(LoginRequiredMixin, View):
    """Stand der eigenen Adresse; der Knopf verschickt die Mail mit dem Bestätigungslink an diese Adresse."""

    template_name = "accounts/adresse_bestaetigen.html"

    def get(self, request: HttpRequest) -> HttpResponse:
        user = cast(User, request.user)
        next_url = safe_next_url(request, request.GET.get("next"))
        stand = request.GET.get("stand", "")
        start: str = LoginView().get_success_url(request)  # type: ignore[no-untyped-call]
        context: dict[str, Any] = {
            "adresse": user.email,
            "bestaetigt": user.email_verified,
            "stand": stand if stand in STAENDE else "",
            "next": next_url,
            "weiter": next_url or start,
            "stunden": adressbestaetigung.GUELTIG_STUNDEN,
        }
        return render(request, self.template_name, context)

    def post(self, request: HttpRequest) -> HttpResponse:
        user = cast(User, request.user)
        next_url = safe_next_url(request, request.POST.get("next"))
        if not adressbestaetigung.offen(user):
            return redirect(_seite(next_url))
        if not _mail_erlaubt(request, user):
            return redirect(_seite(next_url, STAND_GEDROSSELT))
        gesendet = adressbestaetigung.anfordern(user, mail_basis(request))
        return redirect(_seite(next_url, STAND_GESENDET if gesendet else STAND_FEHLGESCHLAGEN))


@method_decorator(never_cache, name="dispatch")
class AdresseBestaetigenLinkView(View):
    """
    Seite hinter dem Bestätigungslink. Der Aufruf (GET) zeigt nur die Bestätigung: Link-Prüfer in Mailprogrammen rufen
    Links vorab auf. Erst der Knopf (POST) bestätigt, und nur für die Person, die mit dem Konto des Links angemeldet
    ist. Ohne Anmeldung führt die Seite zur Anmeldung und danach hierher zurück; der Link selbst meldet nie an.

    Die Anmeldung muss frisch sein (``FRISCH_SEKUNDEN``): Eine Sitzung, die jemand an einem gemeinsam genutzten Rechner
    offen gelassen hat, bestätigt so kein fremdes Postfach, wenn dessen Inhaberin dort den Link aus ihrer Mail öffnet.
    """

    template_name = "accounts/adresse_bestaetigen_link.html"

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        self.beleg = adressbestaetigung.finden(kwargs["token"])
        user = request.user
        eigenes = self.beleg is not None and user.is_authenticated and user.pk == self.beleg.user_id
        response: HttpResponse
        if user.is_authenticated and user.email_verified and (self.beleg is None or eigenes):
            # Schon bestätigt (zweiter Klick, Mail noch einmal geöffnet): der Stand statt „Link nicht mehr gültig“
            response = redirect("accounts:adresse_bestaetigen")
        elif self.beleg is None:
            kontext = {"ungueltig": True, "stunden": adressbestaetigung.GUELTIG_STUNDEN}
            response = render(request, self.template_name, kontext, status=410)
        else:
            response = cast(HttpResponse, super().dispatch(request, *args, **kwargs))
        # Der Link steht in der Adresse dieser Seite: Er wandert an keine fremde Seite. same-origin statt no-referrer,
        # sonst senden Browser beim Absenden des Formulars „Origin: null“, und die CSRF-Prüfung lehnt es ab (#1765).
        response["Referrer-Policy"] = "same-origin"
        return response

    def _anmelden(self, request: HttpRequest) -> str:
        """Anmeldung, die danach zu diesem Link zurückführt; wer schon angemeldet ist, meldet sich erneut an."""
        angaben = {**({REAUTH_PARAM: "1"} if request.user.is_authenticated else {}), "next": request.path}
        return f"{reverse('accounts:login')}?{urlencode(angaben)}"

    def _frisch(self, request: HttpRequest) -> bool:
        return reauth.login_within(request, FRISCH_SEKUNDEN)

    def _seite(self, request: HttpRequest, status: int = 200) -> HttpResponse:
        beleg = cast(Any, self.beleg)
        angemeldet = request.user.is_authenticated
        eigenes = angemeldet and request.user.pk == beleg.user_id
        context = {
            "adresse": beleg.email,
            "anmelden_url": self._anmelden(request),
            "anmeldung_fehlt": not angemeldet,
            "anderes_konto": angemeldet and not eigenes,
            "anmeldung_alt": eigenes and not self._frisch(request),
            "konto": cast(User, request.user).get_full_name() if eigenes else "",
        }
        return render(request, self.template_name, context, status=status)

    def get(self, request: HttpRequest, token: str) -> HttpResponse:
        return self._seite(request)

    def post(self, request: HttpRequest, token: str) -> HttpResponse:
        if not request.user.is_authenticated:
            return redirect(self._anmelden(request))
        beleg = cast(Any, self.beleg)
        if request.user.pk != beleg.user_id:
            return self._seite(request, status=403)
        if not self._frisch(request):
            return redirect(self._anmelden(request))
        if not adressbestaetigung.bestaetigen(beleg, request.user):
            kontext = {"ungueltig": True, "stunden": adressbestaetigung.GUELTIG_STUNDEN}
            return render(request, self.template_name, kontext, status=410)
        return redirect("accounts:adresse_bestaetigen")
