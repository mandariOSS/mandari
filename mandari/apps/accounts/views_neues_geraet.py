# SPDX-License-Identifier: AGPL-3.0-or-later
"""Seiten zur Mail bei neuem Gerät (Issue #1885); Regeln in ``neues_geraet.py``."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth import SESSION_KEY
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.tokens import default_token_generator
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from django.views import View
from django.views.decorators.cache import never_cache

from apps.common.next_url import safe_next_url

from . import neues_geraet


@method_decorator(never_cache, name="dispatch")
class NichtIchView(View):
    """Seite hinter „Das war ich nicht“: Der Aufruf zeigt nur, worum es geht, erst der Knopf sperrt den Zugang."""

    template_name = "accounts/nicht_ich.html"
    http_method_names = ["get", "post"]

    def get(self, request: HttpRequest, token: str) -> HttpResponse:
        hinweis = neues_geraet.einloesen(token)
        if hinweis is None:
            return render(request, self.template_name, {"ungueltig": True}, status=410)
        return render(
            request, self.template_name, {"hinweis": hinweis, "neue_faktoren": neues_geraet.neue_faktoren(hinweis)}
        )

    def post(self, request: HttpRequest, token: str) -> HttpResponse:
        hinweis = neues_geraet.einloesen(token)
        if hinweis is None:
            return render(request, self.template_name, {"ungueltig": True}, status=410)
        user = neues_geraet.sperren(request, hinweis)
        if str(request.session.get(SESSION_KEY, "")) == str(user.pk):
            # Die eigene Sitzung ist eben mit geendet; ohne Leeren scheiterte das Speichern an der gelöschten Zeile
            request.session.flush()
        if not user.has_usable_password():
            return render(request, self.template_name, {"gesperrt": True, "hinweis": hinweis})
        # Weiter wie hinter „Passwort vergessen“: Der Link kam an dasselbe Postfach
        return redirect(
            "accounts:password_reset_confirm",
            uidb64=urlsafe_base64_encode(force_bytes(user.pk)),
            token=default_token_generator.make_token(user),
        )


class MailNeuesGeraetView(LoginRequiredMixin, View):
    """Mail bei neuem Gerät ein- oder ausschalten (Checkbox ``an``), danach zurück auf die Seite."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest) -> HttpResponse:
        an = "an" in request.POST
        neues_geraet.mail_einstellen(request.user, an)
        messages.success(
            request,
            "Bei neuen Geräten kommt eine E-Mail."
            if an
            else "Bei neuen Geräten kommt keine E-Mail mehr, nur ein Hinweis auf der Sicherheitsseite.",
        )
        return redirect(safe_next_url(request, request.POST.get("next")) or reverse("accounts:security_keys"))
