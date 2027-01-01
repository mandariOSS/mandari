# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Template-Tag der Dokumentenablage (Issue #1820).

``{% dokument_menue motion %}`` zeigt das Aktionsmenü eines Dokuments. Die Seite enthält Tabelle und Kacheln zugleich
(der Browser schaltet um) und braucht das Menü deshalb je Dokument zweimal, beide Male gleich. Es wird einmal erzeugt
und am geladenen Objekt gemerkt; das spart auf einer Seite mit 20 Dokumenten 140 Bausteine.
"""

from __future__ import annotations

from typing import Any

from django import template
from django.utils.safestring import SafeString

register = template.Library()

VORLAGE = "work/motions/neu/_dokument_menue.html"
_SPEICHER = "_aktionsmenue"


@register.simple_tag(takes_context=True)
def dokument_menue(context: Any, motion: Any) -> SafeString:
    """Aktionsmenü des Dokuments, je geladenem Objekt einmal gerendert."""
    gemerkt: dict[str, SafeString] = motion.__dict__
    if _SPEICHER not in gemerkt:
        vorlage = context.template.engine.get_template(VORLAGE)
        with context.push(motion=motion):
            gemerkt[_SPEICHER] = vorlage.render(context)
    return gemerkt[_SPEICHER]
