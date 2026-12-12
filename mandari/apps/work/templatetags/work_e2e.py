# SPDX-License-Identifier: AGPL-3.0-or-later
"""Vorlagenfilter der Ende-zu-Ende-Verschlüsselung (Issue #1697)."""

from __future__ import annotations

import json
from typing import Any

from django import template

from apps.work.e2e.dienste import ereignis_fuer
from apps.work.e2e.models import matrix_kennung

register = template.Library()


@register.filter
def e2e_ereignis(aktivitaet: Any, organization_id: Any) -> str:
    """Verschlüsselter Kommentar als Ereignis im Matrix-Format (JSON) für den Browser; leer ohne Chiffrat."""
    ereignis = ereignis_fuer(aktivitaet, organization_id)
    return json.dumps(ereignis, separators=(",", ":")) if ereignis else ""


@register.filter
def e2e_autor(aktivitaet: Any) -> str:
    """
    Kennung der Mitgliedschaft, die als Autor angezeigt wird (aus ``actor``, nicht aus dem Chiffrat). Der Browser
    vergleicht sie mit dem Absender, den die Bibliothek beim Entschlüsseln bestätigt; leer bei ehemaligen Mitgliedern.
    """
    autor_id = getattr(aktivitaet, "actor_id", None) or getattr(aktivitaet, "author_id", None)
    return matrix_kennung(autor_id) if autor_id else ""
