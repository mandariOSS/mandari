# SPDX-License-Identifier: AGPL-3.0-or-later
"""``{% rechtstexte as texte %}``: geltende Fassung der Nutzungsbedingungen und die Adressen der Rechtstexte (#1953)."""

from __future__ import annotations

from typing import Any

from django import template
from django.conf import settings

from apps.accounts import nutzungsbedingungen

register = template.Library()


@register.simple_tag
def rechtstexte() -> dict[str, Any]:
    return {
        "fassung": nutzungsbedingungen.fassung(),
        "nutzungsbedingungen_url": settings.NUTZUNGSBEDINGUNGEN_URL,
        "datenschutz_url": settings.DATENSCHUTZ_URL,
    }
