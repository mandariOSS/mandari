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

#: Warum die Person sich neu anmelden muss: ein Kürzel in der Sitzung, die Anmeldeseite zeigt den Satz einmal
HINWEIS_KEY: Final = "anmeldehinweis"
HINWEIS_BESTAETIGUNG: Final = "bestaetigung"
HINWEIS_LEERLAUF: Final = "leerlauf"
HINWEISE: Final[dict[str, str]] = {
    HINWEIS_BESTAETIGUNG: "Zu viele falsche Eingaben. Zur Sicherheit wurde die Sitzung beendet, bitte melde dich neu an.",
    HINWEIS_LEERLAUF: "Du warst längere Zeit nicht aktiv und wurdest zur Sicherheit abgemeldet.",
}

#: Anmeldeseite auch für Angemeldete zeigen: erneute Anmeldung, etwa auf Wunsch einer Anwendung (OIDC, Issue #1206)
REAUTH_PARAM: Final = "erneut"

PENDING_2FA_SESSION_KEY: Final = "auth_2fa_pending"
PENDING_2FA_MAX_AGE_SECONDS: Final = 300
ANMELDUNG_BIS: Final = "anmeldung_bis"
ANMELDEGRUND: Final = "anmeldegrund"


def hinweis_merken(request: Any, kuerzel: str) -> None:
    """Nach dem Abmelden durch mandari: Die Anmeldeseite erklärt es einmal."""
    request.session[HINWEIS_KEY] = kuerzel


def beenden(request: Any, kuerzel: str) -> None:
    """Sitzung durch mandari beenden (Fehlversuche, Leerlauf); die Anmeldeseite nennt den Grund."""
    from django.contrib.auth import logout

    from .services import SessionService

    SessionService.forget(request.session.session_key)
    request.abmeldegrund = kuerzel
    logout(request)
    hinweis_merken(request, kuerzel)


def hinweis_abholen(request: Any) -> str:
    """
    Gemerkter Satz für die Anmeldeseite (danach vergessen); sonst leer. Abfragen im Hintergrund, die auf die
    Anmeldeseite umgeleitet werden, lassen ihn stehen: Sonst sähe ihn niemand.
    """
    if request.headers.get("Sec-Fetch-Mode", "navigate") != "navigate":
        return ""
    return HINWEISE.get(str(request.session.pop(HINWEIS_KEY, "")), "")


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
