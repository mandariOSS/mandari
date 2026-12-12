# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Logo der Organisation (Teil von #1695).

Das Logo liegt verschlüsselt im Speicher wie die Anhänge (``VerschluesseltesBildfeld``). Diese Ansicht liefert es
entschlüsselt aus, nur an Mitglieder (auch Gäste und Mitgliedschaften im Auslauf: Ihre Seiten zeigen es ebenfalls).
Ausgeliefert wird nur, was an der Signatur ein Rasterbild ist (kein SVG, kein HTML unter eigener Adresse).
"""

from __future__ import annotations

from typing import Any

from django.http import Http404, HttpRequest, HttpResponse
from django.views import View

from apps.common.mixins import OrganizationMixin
from apps.work.pdf_bilder import MAX_FILE_BYTES
from apps.work.sanitize import bildart

#: Zwischenspeicher im Browser; die Adresse wechselt mit der Datei (``Organization.logo_url``, ``?v=``)
ZWISCHENSPEICHER_SEKUNDEN = 7 * 24 * 3600


class OrganizationLogoView(OrganizationMixin, View):
    guest_allowed = True
    expiry_allowed = True

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        assert self.organization is not None
        logo = self.organization.logo
        if not logo:
            raise Http404("Kein Logo")
        try:
            with logo.open("rb") as datei:
                daten = datei.read(MAX_FILE_BYTES + 1)
        except (OSError, ValueError):
            raise Http404("Logo nicht lesbar") from None
        art = bildart(daten) if len(daten) <= MAX_FILE_BYTES else ""
        if not art:
            raise Http404("Logo nicht lesbar")
        antwort = HttpResponse(daten, content_type=art)
        antwort["Cache-Control"] = f"private, max-age={ZWISCHENSPEICHER_SEKUNDEN}"
        antwort["X-Content-Type-Options"] = "nosniff"
        antwort["Content-Disposition"] = "inline"
        return antwort
