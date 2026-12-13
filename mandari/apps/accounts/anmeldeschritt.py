# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zweiter Anmeldeschritt: Die erste Prüfung ist bestanden (Passwort oder Anmeldedienst), angemeldet wird erst nach dem
Code bzw. Sicherheitsschlüssel (``accounts:login_2fa``).

Der Zustand liegt in der Sitzung (``PENDING_2FA_SESSION_KEY``) und ist an den Stand des Kontos gebunden (``auth``):
Ändert sich das Passwort, gilt er nicht mehr. Die Anmeldeseite (``apps.accounts.views``) und die Anmeldung über den
Anmeldedienst eines Session-Mandanten (``apps.session.sso``, Issue #95) legen ihn an.

Dazu zwei Werte jeder Anmeldung, die nicht von der Art der Anmeldung abhängen:

- ``ANMELDUNG_BIS``: Unix-Zeit, zu der die Anmeldung spätestens endet (Anmeldedienst mit Höchstdauer). Die Middleware
  des Moduls meldet danach ab, WebSockets schließen (``websocket.session_valid``).
- ``ANMELDEGRUND``: Grund fürs Sicherheitsprotokoll, wenn die Anmeldung erst im zweiten Schritt abschließt
  (``security_audit.on_user_logged_in`` liest und entfernt ihn).
"""

from __future__ import annotations

import time
from typing import Any, Final

PENDING_2FA_SESSION_KEY: Final = "auth_2fa_pending"
PENDING_2FA_MAX_AGE_SECONDS: Final = 300
ANMELDUNG_BIS: Final = "anmeldung_bis"
ANMELDEGRUND: Final = "anmeldegrund"


def abgelaufen(sitzung: Any) -> bool:
    """Hat die Anmeldung in ``sitzung`` ihr Ende (``ANMELDUNG_BIS``) überschritten?"""
    try:
        bis = sitzung.get(ANMELDUNG_BIS)
    except Exception:
        return False
    return isinstance(bis, int | float) and time.time() > float(bis)


def pending_state(
    user: Any, remember: bool, next_url: str, *, enroll: bool = False, passkey: bool = False
) -> dict[str, Any]:
    """
    Zustand zwischen erster Prüfung und zweitem Schritt (siehe Moduldokumentation). ``passkey``: Die erste Prüfung
    war ein Passkey; im zweiten Schritt gilt dann kein Schlüssel mehr, nur der Code der App oder ein Backup-Code.
    """
    state: dict[str, Any] = {
        "user_id": str(user.pk),
        "remember": remember,
        "next": next_url or "",
        "started": int(time.time()),
        "auth": user.get_session_auth_hash(),
    }
    if enroll:
        state["enroll"] = True
    if passkey:
        state["passkey"] = True
    return state


def beginnen(request: Any, user: Any, next_url: str, *, remember: bool = False) -> None:
    """Zweiten Schritt für ``user`` beginnen; der Aufrufer leitet danach auf ``accounts:login_2fa`` um."""
    request.session[PENDING_2FA_SESSION_KEY] = pending_state(user, remember, next_url)
    request.session.cycle_key()
