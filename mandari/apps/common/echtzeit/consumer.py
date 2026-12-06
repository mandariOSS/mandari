# SPDX-License-Identifier: AGPL-3.0-or-later
"""
WebSocket ``ws/echtzeit/``: eine Verbindung je Tab für alle Live-Bereiche der Seite (Issue #1821).

Protokoll (JSON):

Client → Server
    ``{"type": "abonnieren", "themen": [...], "tab": "<kennung>", "seit": <ms>}`` – die vollständige Liste der Themen
    der Seite; jede Nachricht ersetzt die vorige. ``tab``: Kennung des Tabs, damit er Hinweise auf seine eigenen Anfragen
    nicht bekommt. ``seit`` (freiwillig, Serverzeit in Millisekunden): Seit dann gilt der Stand der neuen Bereiche. Für
    neu abonnierte Themen, die sich seitdem geändert haben, kommt sofort ein Hinweis (die Lücke zwischen dem Ausliefern
    der Seite und dem Abo). Die Seite schickt die Liste nach jeder Änderung ihrer Bereiche und alle 30 Minuten.
Server → Client
    ``{"type": "verbunden", "zeit": <ms>}`` nach dem Aufbau (Serverzeit, für ``seit``);
    ``{"type": "abonniert", "themen": [...], "abgelehnt": [...]}`` nach jeder Prüfung; ``{"type": "geaendert",
    "thema": "..."}`` bei jeder Änderung.

Über den Socket geht nie Inhalt. Jede Seite holt nach dem Hinweis ihren Stand per HTTP mit den eigenen Rechten.

Rechte: jedes Thema beim Abonnieren (``themen.erlaubte``) und erneut, sobald nach ``NEU_PRUEFEN`` Sekunden ein Hinweis
ankommt; dabei auch die Sitzung der Verbindung und die Pflicht zum zweiten Faktor wie in den übrigen Consumern
(``apps.accounts.websocket``). Endet die Sitzung, schließt der Server mit 4440, ohne Anmeldung mit 4401.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Final

from asgiref.sync import sync_to_async
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer

from apps.accounts.websocket import CLOSE_SESSION_ENDED, requirement_open, session_valid

from . import themen as _themen
from .hinweise import TAB_MUSTER, geaendert_seit

logger = logging.getLogger(__name__)

#: Schließcode ohne Anmeldung (wie die übrigen Consumer)
CLOSE_UNAUTHENTICATED: Final = 4401
#: Rechte spätestens nach so vielen Sekunden neu prüfen (beim nächsten Hinweis)
NEU_PRUEFEN: Final = 60.0
#: Höchstens so viele Nachrichten der Seite je Zeitfenster; darüber schließt der Server (Missbrauch, Endlosschleife)
MAX_NACHRICHTEN: Final = 30
ZEITFENSTER: Final = 60.0
CLOSE_ZU_VIELE: Final = 4429


class EchtzeitConsumer(AsyncJsonWebsocketConsumer):  # type: ignore[misc]  # channels ohne Typangaben
    """Abos prüfen, Gruppen der Kanalschicht pflegen, Hinweise ohne Inhalt weitergeben."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.konto: Any = None
        self.tab = ""
        #: Thema → Gruppe der abonnierten, erlaubten Themen
        self.abos: dict[str, str] = {}
        self._geprueft_um = 0.0
        self._nachrichten: list[float] = []

    async def connect(self) -> None:
        konto = self.scope.get("user")
        if konto is None or not getattr(konto, "is_authenticated", False):
            await self.close(code=CLOSE_UNAUTHENTICATED)
            return
        self.konto = konto
        await self.accept()
        await self.send_json({"type": "verbunden", "zeit": int(time.time() * 1000)})

    async def disconnect(self, code: int) -> None:
        for gruppe in set(self.abos.values()):
            await self.channel_layer.group_discard(gruppe, self.channel_name)
        self.abos = {}

    async def receive_json(self, content: Any, **kwargs: Any) -> None:
        if self.konto is None or not isinstance(content, dict):
            return
        jetzt = time.monotonic()
        self._nachrichten = [t for t in self._nachrichten if jetzt - t < ZEITFENSTER] + [jetzt]
        if len(self._nachrichten) > MAX_NACHRICHTEN:
            await self.close(code=CLOSE_ZU_VIELE)
            return
        if content.get("type") != "abonnieren":
            return
        liste = content.get("themen")
        if not isinstance(liste, list):
            return
        tab = content.get("tab")
        self.tab = tab if isinstance(tab, str) and TAB_MUSTER.match(tab) else ""
        # Erst Texte auswählen: Listen und Objekte in der Liste ließen sich nicht als Schlüssel entdoppeln
        gewuenscht = list(dict.fromkeys(text for text in liste if isinstance(text, str)))[: _themen.MAX_THEMEN]
        seit = content.get("seit")
        await self._abonnieren(gewuenscht, seit=seit if isinstance(seit, int) and not isinstance(seit, bool) else None)

    # -- Prüfen und Gruppen ----------------------------------------------------------------------------------

    def _pruefen(self, gewuenscht: list[str]) -> set[str] | None:
        """Erlaubte Themen; ``None``, wenn die Sitzung der Verbindung nicht mehr gilt (synchron, Datenbank)."""
        if not session_valid(self, self.konto) or requirement_open(self.konto):
            return None
        return _themen.erlaubte(self.konto, gewuenscht)

    async def _abonnieren(self, gewuenscht: list[str], *, seit: int | None = None) -> bool:
        """Abos auf die erlaubten Themen setzen; ``False``, wenn die Sitzung endete (Verbindung geschlossen)."""
        erlaubt = await database_sync_to_async(self._pruefen)(gewuenscht)
        if erlaubt is None:
            # Erst austragen, dann vergessen: ``disconnect`` kennt die Gruppen danach nicht mehr
            for gruppe in set(self.abos.values()):
                await self.channel_layer.group_discard(gruppe, self.channel_name)
            self.abos = {}
            await self.close(code=CLOSE_SESSION_ENDED)
            return False
        self._geprueft_um = time.monotonic()
        neu = {text: _themen.gruppe(text, self.konto.pk) for text in erlaubt}
        weg = set(self.abos.values()) - set(neu.values())
        for gruppe in weg:
            await self.channel_layer.group_discard(gruppe, self.channel_name)
        # Auch bestehende Gruppen erneut eintragen: Die Kanalschicht vergisst Mitglieder nach einem Tag
        for gruppe in set(neu.values()):
            await self.channel_layer.group_add(gruppe, self.channel_name)
        hinzu = {text: gruppe for text, gruppe in neu.items() if text not in self.abos}
        self.abos = neu
        abgelehnt = sorted(set(gewuenscht) - erlaubt)
        await self.send_json({"type": "abonniert", "themen": sorted(erlaubt), "abgelehnt": abgelehnt})
        # Nach dem Eintragen nachsehen: Was sich danach ändert, kommt über die Gruppe, was davor, steht im Stand
        if seit is not None and hinzu:
            for thema in await sync_to_async(geaendert_seit)(hinzu, seit):
                await self.send_json({"type": "geaendert", "thema": thema})
        return True

    # -- Hinweise aus der Kanalschicht -----------------------------------------------------------------------

    async def echtzeit_hinweis(self, event: dict[str, Any]) -> None:
        thema = event.get("thema")
        if not isinstance(thema, str) or thema not in self.abos:
            return
        # Der Tab, der die Änderung selbst geschickt hat, hat ihre Antwort schon
        if self.tab and event.get("tab") == self.tab:
            return
        faellig = time.monotonic() - self._geprueft_um > NEU_PRUEFEN
        if faellig and (not await self._abonnieren(list(self.abos)) or thema not in self.abos):
            return
        await self.send_json({"type": "geaendert", "thema": thema})
