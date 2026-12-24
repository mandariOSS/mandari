# SPDX-License-Identifier: AGPL-3.0-or-later
"""Grobe Gerätebezeichnung aus dem User-Agent (Sitzungsliste, Sicherheitshinweise, Push-Mitteilungen)."""

from __future__ import annotations

from typing import Any, Final

_GERAETE: Final = (
    ("iPhone", "iPhone"),
    ("iPad", "iPad"),
    ("Android", "Android"),
    ("Windows", "Windows PC"),
    ("Mac", "Mac"),
    ("Linux", "Linux PC"),
)
#: Reihenfolge zählt: Fast jeder Browser nennt auch „Chrome“ oder „Safari“
_BROWSER: Final = (
    ("Edg", "Edge"),
    ("OPR/", "Opera"),
    ("SamsungBrowser/", "Samsung Internet"),
    ("Firefox/", "Firefox"),
    ("FxiOS/", "Firefox"),
    ("CriOS/", "Chrome"),
    ("Chrome/", "Chrome"),
    ("Safari/", "Safari"),
)


def device_name(request: Any) -> str:
    """„Windows PC“, „Mac“, „iPhone“ … aus dem User-Agent der Anfrage; sonst „Unbekanntes Gerät“."""
    ua = str(request.META.get("HTTP_USER_AGENT", ""))
    # Telefone und Tablets zuerst: Ihr User-Agent nennt auch „like Mac OS X“ (iPhone) bzw. „Linux“ (Android)
    for kennzeichen, name in _GERAETE:
        if kennzeichen in ua:
            return name
    return "Unbekanntes Gerät"


def browser_name(request: Any) -> str:
    """„Firefox“, „Chrome“, „Safari“ … aus dem User-Agent der Anfrage; leer, wenn unbekannt."""
    ua = str(request.META.get("HTTP_USER_AGENT", ""))
    return next((name for kennzeichen, name in _BROWSER if kennzeichen in ua), "")
