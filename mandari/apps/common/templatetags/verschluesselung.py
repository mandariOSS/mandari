# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Template-Filter für verschlüsselte Felder (#1695).

``{% for org in form.parent.field.queryset|sortiert %}`` sortiert nach dem entschlüsselten Namen,
``|sortiert:"family_name,given_name"`` nach mehreren Feldern. Nach Geheimtext sortiert die Datenbank nicht sinnvoll;
gedacht für Auswahllisten und andere kleine, schon eingegrenzte Mengen.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from django import template

from apps.common import feldverschluesselung

register = template.Library()


@register.filter
def sortiert(objekte: Iterable[Any] | None, felder: str = "name") -> list[Any]:
    """Nach entschlüsselten Feldern sortiert, ohne Groß- und Kleinschreibung (``feldverschluesselung.sortiert``)."""
    if objekte is None:
        return []
    return feldverschluesselung.sortiert(objekte, *(feld.strip() for feld in felder.split(",")))
