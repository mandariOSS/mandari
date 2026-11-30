# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Merkliste angemeldeter Bürgerinnen und Bürger (``views/bookmarks.py``).

Die Merkliste gehört dem Konto im Bürgerportal, nicht einem Mandanten von Session oder Work; sie läuft nicht über die
Befehlsschicht, wird aber nur hier geschrieben, nie in der View (Kennzahl K9).
"""

from __future__ import annotations

import uuid
from typing import Any

from ..models import Bookmark


def umschalten(user: Any, entity_type: str, entity_id: uuid.UUID) -> bool:
    """Eintrag merken oder, wenn er schon gemerkt ist, entfernen; ``True``, wenn er jetzt gemerkt ist."""
    bookmark, created = Bookmark.objects.get_or_create(user=user, entity_type=entity_type, entity_id=entity_id)
    if not created:
        bookmark.delete()
    return created
