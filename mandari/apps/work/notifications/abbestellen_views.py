# SPDX-License-Identifier: AGPL-3.0-or-later
"""
E-Mails zu Benachrichtigungen ohne Anmeldung abbestellen oder zusammenfassen (Issue #1987).

``/work/benachrichtigungen/abbestellen/<token>/`` steht in jeder Benachrichtigungsmail, im Text und in der Kopfzeile
``List-Unsubscribe``:

- **Aufruf (GET)** ändert nichts, er zeigt die Auswahl. Programme, die Links in Mails vorab prüfen, stellen so nichts um.
- **Ein Klick im Mailprogramm (RFC 8058)** schickt ``List-Unsubscribe=One-Click`` per POST, ohne Cookies: keine E-Mails
  mehr aus dieser Organisation.
- **Absenden der Seite (POST mit ``wahl``)** stellt auf eine Zusammenfassung um oder beendet die Mails.

Das signierte Token ist das einzige Recht und nennt eine Mitgliedschaft; mehr als deren E-Mail-Einstellung lässt sich
damit weder sehen noch ändern. Deshalb ohne CSRF-Prüfung: Es gibt keine Sitzung, die eine fremde Seite ausnutzen könnte.
Kein Befehl der Schnittstelle, wie bei Terminumfragen für Gäste (``docs/adr/20261128-api-first-ohne-ausnahme.md``,
Abgrenzung): Angemeldet dient ``work.notification_preference.update``. Geschrieben wird nur über ``zustellung.umstellen``.
"""

from __future__ import annotations

from typing import Any, Final

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from . import zustellung
from .models import NotificationPreference

VORLAGE: Final = "work/notifications/abbestellen.html"


@method_decorator(csrf_exempt, name="dispatch")
class BenachrichtigungAbbestellenView(View):
    """Auswahl zeigen, umstellen oder mit einem Klick abbestellen."""

    http_method_names = ["get", "post"]

    def _render(self, request: HttpRequest, kontext: dict[str, Any], status: int = 200) -> HttpResponse:
        antwort = render(request, VORLAGE, kontext, status=status)
        antwort["Cache-Control"] = "no-store"
        antwort["Referrer-Policy"] = "same-origin"
        antwort["X-Robots-Tag"] = "noindex, nofollow"
        return antwort

    def _auswahl(self, membership: Any, **mehr: Any) -> dict[str, Any]:
        prefs = NotificationPreference.objects.filter(membership=membership).first()
        abgestellt = prefs is not None and (not prefs.email_enabled or prefs.email_digest == "never")
        return {
            "organisation": membership.organization.name,
            "wahlen": zustellung.UMSTELLUNGEN,
            "aktuell": "aus" if abgestellt else (prefs.email_digest if prefs is not None else "instant"),
            "einstellungen_url": reverse(
                "work:notification_preferences", kwargs={"org_slug": membership.organization.slug}
            ),
            **mehr,
        }

    def get(self, request: HttpRequest, token: str) -> HttpResponse:
        membership = zustellung.mitgliedschaft_aus(token)
        if membership is None:
            return self._render(request, {"ungueltig": True}, status=404)
        return self._render(request, self._auswahl(membership))

    def post(self, request: HttpRequest, token: str) -> HttpResponse:
        membership = zustellung.mitgliedschaft_aus(token)
        if membership is None:
            return self._render(request, {"ungueltig": True}, status=404)
        ein_klick = request.POST.get("List-Unsubscribe") == "One-Click"
        wahl = "aus" if ein_klick else request.POST.get("wahl", "")
        if wahl not in zustellung.UMSTELLUNGEN:
            return self._render(request, self._auswahl(membership, fehler="Bitte wählen Sie eine Möglichkeit."), 422)
        zustellung.umstellen(membership, wahl)
        return self._render(request, self._auswahl(membership, gespeichert=True))
