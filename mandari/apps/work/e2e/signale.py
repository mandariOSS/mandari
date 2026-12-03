# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mitgliedschaft deaktiviert oder im Auslauf (Issue #1697): Geräte der Ende-zu-Ende-Verschlüsselung entfallen sofort,
damit keine Nachricht und kein Schlüssel mehr ankommt (``dienste.mitgliedschaft_deaktiviert``). Das Entfernen einer
Mitgliedschaft löscht alles über ``CASCADE``.
"""

from __future__ import annotations

from typing import Any

from django.db.models.signals import post_save

UID = "work.e2e.mitgliedschaft_deaktiviert"


def _gespeichert(sender: Any, instance: Any, created: bool = False, **kwargs: Any) -> None:
    if created or instance.is_active:
        return
    from . import dienste

    dienste.mitgliedschaft_deaktiviert(instance)


def register() -> None:
    from apps.tenants.models import Membership

    post_save.connect(_gespeichert, sender=Membership, dispatch_uid=UID)
