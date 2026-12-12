# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Kanalschicht der Tests: im Prozess, aber jede Nachricht serialisiert wie im Betrieb (Issue #1113).

Im Betrieb trägt Redis die Nachrichten (``channels_redis``), und jede Nachricht geht vorher durch msgpack. Ein
``group_send`` mit einer UUID, einem Datum oder einer Dezimalzahl scheitert dort mit ``TypeError``. Die reine
``InMemoryChannelLayer`` von channels kopiert Nachrichten nur und ließe so etwas durch. Diese Schicht wandelt jede
Nachricht mit dem Serialisierer von ``channels_redis`` hin und zurück, bleibt aber im Prozess: Über ein gemeinsames
Redis erreichten Gruppen-Nachrichten Tests anderer xdist-Worker. Eingestellt in ``mandari/settings_test.py``.
"""

from __future__ import annotations

from typing import Any

from channels.layers import InMemoryChannelLayer
from channels_redis.serializers import registry


class SerialisierendeKanalschicht(InMemoryChannelLayer):  # type: ignore[misc]  # channels ohne Typangaben
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._serialisierer = registry.get_serializer("msgpack")

    async def send(self, channel: str, message: dict[str, Any]) -> None:
        # group_send ruft send je Kanal auf; damit geht jede Nachricht genau einmal durch msgpack
        assert isinstance(message, dict), "message is not a dict"
        await super().send(channel, self._serialisierer.deserialize(self._serialisierer.serialize(message)))
