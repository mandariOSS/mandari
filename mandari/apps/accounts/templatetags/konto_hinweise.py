# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Hinweise zum eigenen Konto in den Meldungen der Anwendung (``templates/partials/toasts.html``).

``{% adresse_hinweis as ziel %}`` liefert einmal nach der Anmeldung die Adresse der Seite „E-Mail-Adresse bestätigen“,
wenn das Konto seine Adresse noch nicht bestätigt hat (``apps.accounts.adressbestaetigung``, Issue #1923); sonst leer.
Der Aufruf verbraucht den Hinweis: Er steht auf der ersten Seite nach der Anmeldung und danach nicht mehr. Eine
HTMX-Anfrage übernimmt nur einen Ausschnitt der Antwort (``hx-select``, ``hx-target``), die Meldungen gehören nicht
dazu: Sie verbraucht den Hinweis nicht, er steht dann auf der nächsten ganzen Seite.
"""

from __future__ import annotations

from typing import Any

from django import template
from django.urls import reverse
from django.utils.http import urlencode

from apps.accounts import adressbestaetigung

register = template.Library()


@register.simple_tag(takes_context=True)
def adresse_hinweis(context: Any) -> str:
    request = context.get("request")
    if request is None or getattr(request, "htmx", False) or not adressbestaetigung.hinweis_abholen(request):
        return ""
    return f"{reverse('accounts:adresse_bestaetigen')}?{urlencode({'next': request.get_full_path()})}"
