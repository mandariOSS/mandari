# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Knöpfe zur Anmeldung über einen Anmeldedienst (Single Sign-on, Issue #95) auf der Anmeldeseite.

``{% anmeldedienste next as knoepfe %}`` liefert ``[(Beschriftung, Adresse), …]`` der Fachmodule für das Ziel ``next``
(``apps.accounts.anbindungen.anmeldedienste``), etwa den Anmeldedienst des Session-Mandanten, in den die Person will.
"""

from __future__ import annotations

from django import template

from apps.accounts import anbindungen

register = template.Library()


@register.simple_tag
def anmeldedienste(next_url: str = "") -> list[tuple[str, str]]:
    return anbindungen.anmeldedienste(str(next_url or ""))
