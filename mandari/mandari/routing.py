# SPDX-License-Identifier: AGPL-3.0-or-later
"""
WebSocket-Routen der eingeschalteten Module (``mandari/asgi.py``).

Ein abgeschaltetes Modul (``apps.common.module``, Issue #1594) hat keine Routen; seine Consumer werden dann nicht
einmal geladen. Reihenfolge wie bisher: Dokumente, Sitzungsvorbereitung und Fraktionssitzungen in Work, danach das
Sitzungscockpit von Session. Für alle Module gilt die gemeinsame Verbindung der Echtzeit-Aktualisierung
``ws/echtzeit/`` (Issue #1821, ``apps.common.echtzeit``). Die Prozessrolle ``web-public`` (``apps.common.prozessrolle``)
beantwortet nur das Bürgerportal und hat keine WebSocket-Routen.
"""

from __future__ import annotations

from django.urls import URLPattern, URLResolver, re_path

from apps.common import module, prozessrolle


def websocket_urlpatterns() -> list[URLPattern | URLResolver]:
    """Routen aller eingeschalteten Module; keine in der Prozessrolle ``web-public`` (das Portal hat keine)."""
    muster: list[URLPattern | URLResolver] = []
    if prozessrolle.aktuelle() == prozessrolle.WEB_PUBLIC:
        return muster
    if module.aktiv(module.WORK):
        from apps.work.faction.routing import websocket_urlpatterns as fraktion
        from apps.work.meetings.routing import websocket_urlpatterns as sitzungen
        from apps.work.motions.routing import websocket_urlpatterns as dokumente

        muster += [*dokumente, *sitzungen, *fraktion]
    if module.aktiv(module.SESSION):
        from apps.session.routing import websocket_urlpatterns as cockpit

        muster += cockpit
    from apps.common.echtzeit.consumer import EchtzeitConsumer

    muster.append(re_path(r"ws/echtzeit/$", EchtzeitConsumer.as_asgi()))
    return muster
