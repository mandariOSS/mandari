# SPDX-License-Identifier: AGPL-3.0-or-later
"""Vorlagenfilter der Ende-zu-Ende-Verschlüsselung (Issue #1697)."""

from __future__ import annotations

import json
from typing import Any

from django import template

from apps.work.e2e.dienste import ereignis_fuer

register = template.Library()


@register.filter
def e2e_ereignis(aktivitaet: Any, organization_id: Any) -> str:
    """Verschlüsselter Kommentar als Ereignis im Matrix-Format (JSON) für den Browser; leer ohne Chiffrat."""
    ereignis = ereignis_fuer(aktivitaet, organization_id)
    return json.dumps(ereignis, separators=(",", ":")) if ereignis else ""


@register.filter
def e2e_absender(aktivitaet: Any) -> str:
    """Kennung des Absenders, den der Browser mit dem Ergebnis der Entschlüsselung vergleicht."""
    return str((getattr(aktivitaet, "e2e_inhalt", None) or {}).get("absender", ""))
