# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zweiter Anmeldeschritt: Die erste Prüfung ist bestanden (Passwort oder Anmeldedienst), angemeldet wird erst nach dem
Code bzw. Sicherheitsschlüssel (``accounts:login_2fa``).

Der Zustand liegt in der Sitzung (``PENDING_2FA_SESSION_KEY``) und ist an den Stand des Kontos gebunden (``auth``):
Ändert sich das Passwort, gilt er nicht mehr. Die Anmeldeseite (``apps.accounts.views``) und die Anmeldung über den
Anmeldedienst eines Session-Mandanten (``apps.session.sso``, Issue #95) legen ihn an.
"""

from __future__ import annotations

import time
from typing import Any, Final

PENDING_2FA_SESSION_KEY: Final = "auth_2fa_pending"
PENDING_2FA_MAX_AGE_SECONDS: Final = 300


def pending_state(user: Any, remember: bool, next_url: str, *, enroll: bool = False) -> dict[str, Any]:
    """Zustand zwischen erster Prüfung und zweitem Schritt (siehe Moduldokumentation)."""
    state: dict[str, Any] = {
        "user_id": str(user.pk),
        "remember": remember,
        "next": next_url or "",
        "started": int(time.time()),
        "auth": user.get_session_auth_hash(),
    }
    if enroll:
        state["enroll"] = True
    return state


def beginnen(request: Any, user: Any, next_url: str, *, remember: bool = False) -> None:
    """Zweiten Schritt für ``user`` beginnen; der Aufrufer leitet danach auf ``accounts:login_2fa`` um."""
    request.session[PENDING_2FA_SESSION_KEY] = pending_state(user, remember, next_url)
    request.session.cycle_key()
