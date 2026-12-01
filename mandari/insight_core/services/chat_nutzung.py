# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Nutzung des KI-Assistenten im Bürgerportal (``views/chat.py``): je Anfrage ein Eintrag für Kontingent und Auswertung.

Betriebsdaten wie Anmeldeversuche, keine Fachdaten; sie laufen nicht über die Befehlsschicht, werden aber nur hier
geschrieben, nie in der View (Kennzahl K9).
"""

from __future__ import annotations

from typing import Any

from ..models import ChatUsage


def erfassen(**felder: Any) -> ChatUsage:
    """Eintrag mit den Feldern von ``ChatUsage`` (Sitzung, Adresse, Person, Kürzung der Nachricht, Filter, Tokens)."""
    return ChatUsage.objects.create(**felder)
