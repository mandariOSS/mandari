# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Template-Tag für Knöpfe und Links ohne Recht (Issue #951, :mod:`apps.work.wege`).

``{% weg_frei href as frei %}`` legt ``frei`` ab: False nur im neuen Erscheinungsbild von Work, wenn die Ziel-View die
Person sicher abweist. Die Bausteine mit Ziel (``c-ui.button``, ``c-ui.symbolknopf``, ``c-ui.textlink``,
``c-rahmen.menue-eintrag``, ``c-rahmen.reiter-link``, ``c-rahmen.blatt-link``) zeichnen dann nichts. Mehrere Angaben
gelten zusammen, etwa ``{% weg_frei href hx_get hx_post as frei %}``: Jede gesetzte muss erlaubt sein. ``immer``
(``{% weg_frei href immer as frei %}`` mit wahrem Wert) zeigt den Baustein trotzdem.
"""

from __future__ import annotations

from typing import Any

from django import template

from apps.work.wege import neue_gestaltung, ziel_erlaubt

register = template.Library()


@register.simple_tag(takes_context=True)
def weg_frei(context: Any, *adressen: Any, immer: Any = "") -> bool:
    """True, wenn der Baustein erscheinen soll (bisheriges Erscheinungsbild, ``immer`` oder alle Ziele erlaubt)."""
    if immer or not neue_gestaltung(context):
        return True
    request = context.get("request")
    return all(ziel_erlaubt(request, adresse) for adresse in adressen if adresse)
