# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Erneute Anmeldung auf Wunsch einer Anwendung durchsetzen (``prompt=login`` und ``max_age``, Issue #1206).

Verlangt eine Anwendung eine erneute Anmeldung, leitet der Autorisierungs-Endpunkt zur Anmeldeseite weiter. Ziel
danach ist dieselbe Anfrage ohne ``prompt`` und ``max_age``. Damit dieses Ziel nicht ohne Anmeldung zum Code
führt (etwa an einem unbeaufsichtigten, noch angemeldeten Browser), merkt sich die Sitzung den Wunsch, gebunden
an Client-ID und ``state``. Erfüllt ist er erst mit der nächsten Anmeldung in dieser Sitzung (Signal
``user_logged_in``); bis dahin führt die Anfrage wieder zur Anmeldung, mit ``prompt=none`` zu ``login_required``.

Gemerkt werden höchstens :data:`MAX_PENDING` Wünsche. Kommen mehr zusammen, verdrängt keiner einen anderen:
Dann gilt bis zur nächsten Anmeldung jede Anfrage als offen.

Öffentliche Clients wie eine App bekommen einen Code nur nach einer Anmeldung für genau ihre Anfrage, nie aus einer
bestehenden Sitzung (:func:`request_login_for`, :func:`login_for`). Der Rückweg von der Anmeldeseite trägt dafür eine
zufällige Kennung (:data:`PROOF_PARAM`), die nur der Browser kennt. Sie gilt, wenn eine Anmeldung in dieser Sitzung
nach der Anforderung stattfand (vermerkt beim Signal ``user_logged_in``), höchstens :data:`LOGIN_FOR_SECONDS` danach,
und nicht länger zurückliegt. Eine
Anmeldung für etwas anderes in derselben Browsersitzung gibt eine offene Anfrage also nicht frei: Wer die Anfrage
erneut stellt, kennt die Kennung nicht. Jede Anmeldung gilt für einen Code: Dauerhaft belegt das die Datenbank
(``AuthorizeView``: seit der Anmeldung, :func:`logged_in_at`, kein Code und kein daraus eingelöstes Token derselben
Anwendung). Das gilt auch, wenn ein paralleler Aufruf die Kennung mit einem älteren Sitzungsstand zurückschreibt.
Parallele Aufrufe warten dort an einer Zeilensperre in der Datenbank, bis der erste Code gespeichert ist; eine Sperre
im Cache (:func:`reserve`) weist sie meist schon vorher ab. Danach verbraucht :func:`consume` die Kennung.

Ob eine Anmeldung jung genug ist (``max_age``) und welcher Zeitpunkt als ``auth_time`` ins ID-Token kommt, richtet
sich nach der Anmeldung in dieser Sitzung (:func:`login_time`), nicht nach ``User.last_login``: Den setzt jede
Anmeldung auf irgendeinem Gerät neu, eine alte, unbeaufsichtigte Sitzung würde damit wieder „frisch“ (#1215).
Eine Sitzung ohne gemerkten Zeitpunkt (angemeldet vor dieser Regel) gilt immer als zu alt: Ihre Kette ließe sich
nie erneuern (#1957).

Ebenso merkt sich die Sitzung, ob die letzte Anmeldung mit zweitem Faktor war (:func:`mark_second_factor`, aus
``apps.accounts.views.complete_login``). Geschützte Scopes (#565) verlangen das von der Anmeldung selbst: Ein Konto,
das den Faktor erst nach einer Anmeldung nur mit Passwort einrichtet, meldet sich dafür erneut an.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime
from typing import Any

from django.contrib.auth.signals import user_logged_in
from django.core.cache import cache
from django.utils import timezone

SESSION_KEY = "oidc_erneute_anmeldung"
#: Zeitpunkt der letzten Anmeldung in dieser Sitzung (Unix-Sekunden)
LOGIN_TIME_KEY = "oidc_anmeldezeit"
#: Die letzte Anmeldung in dieser Sitzung war mit zweitem Faktor (Code, Backup-Code oder Sicherheitsschlüssel)
SECOND_FACTOR_KEY = "oidc_anmeldung_zweiter_faktor"
#: Die letzte Anmeldung in dieser Sitzung war ein Passkey allein, ohne Code: Er ersetzt das Passwort (#1923)
PASSKEY_ONLY_KEY = "oidc_anmeldung_nur_passkey"
#: Höchstzahl gemerkter Wünsche je Sitzung
MAX_PENDING = 20
#: Steht für „jede Anfrage“, sobald mehr als :data:`MAX_PENDING` Wünsche offen sind
ALL = "*"
#: Anfragen öffentlicher Clients, die auf eine Anmeldung für sich warten: Kennung → Anfrage und Zeitpunkt
REQUESTED_KEY = "oidc_anmeldung_angefordert"
#: Parameter mit der Kennung im Rückweg von der Anmeldeseite
PROOF_PARAM = "anmeldung"
#: Frist für die Anmeldung nach der Anforderung und ihre Geltung danach (Sekunden)
LOGIN_FOR_SECONDS = 10 * 60


def _key(client_id: str, state: str) -> str:
    """Kurzer, eindeutiger Schlüssel; ``state`` kann lang sein und gehört nicht im Klartext in die Sitzung."""
    return hashlib.sha256(json.dumps([client_id, state]).encode()).hexdigest()[:32]


def _pending(request: Any) -> list[str]:
    session = getattr(request, "session", None)
    value = session.get(SESSION_KEY) if session is not None else None
    return [str(item) for item in value] if isinstance(value, list) else []


def require(request: Any, client_id: str, state: str) -> None:
    """Für diese Anfrage gibt es erst nach der nächsten Anmeldung in der Sitzung einen Code."""
    pending = _pending(request)
    key = _key(client_id, state)
    if ALL in pending or key in pending:
        return
    request.session[SESSION_KEY] = [ALL] if len(pending) >= MAX_PENDING else [*pending, key]


def pending(request: Any, client_id: str, state: str) -> bool:
    """Wartet diese Anfrage noch auf die erneute Anmeldung?"""
    waiting = _pending(request)
    return ALL in waiting or _key(client_id, state) in waiting


def _requested(request: Any) -> dict[str, dict[str, Any]]:
    session = getattr(request, "session", None)
    value = session.get(REQUESTED_KEY) if session is not None else None
    if not isinstance(value, dict):
        return {}
    return {str(k): v for k, v in value.items() if isinstance(v, dict) and isinstance(v.get("t"), int)}


def request_login_for(request: Any, client_id: str, state: str) -> str:
    """
    Anmeldung für diese Anfrage anfordern; Ergebnis: die Kennung für den Rückweg (:data:`PROOF_PARAM`). Abgelaufene
    Anforderungen fallen weg, von den übrigen bleiben die :data:`MAX_PENDING` jüngsten.
    """
    now = int(timezone.now().timestamp())
    kept = {k: v for k, v in _requested(request).items() if now - v["t"] <= 2 * LOGIN_FOR_SECONDS}
    token = secrets.token_urlsafe(24)
    kept[token] = {"k": _key(client_id, state), "t": now}
    newest = sorted(kept.items(), key=lambda item: item[1]["t"])[-MAX_PENDING:]
    request.session[REQUESTED_KEY] = dict(newest)
    return token


def login_for(request: Any, client_id: str, state: str, token: str) -> bool:
    """
    Hat sich die Person für diese Anfrage angemeldet? Die Kennung gehört zu ihr, eine Anmeldung in dieser Sitzung fand
    nach der Anforderung statt (:func:`on_user_logged_in`), höchstens :data:`LOGIN_FOR_SECONDS` danach, und liegt
    nicht länger zurück.
    """
    entry = _requested(request).get(token) if token else None
    if entry is None or entry.get("k") != _key(client_id, state) or entry.get("a") is not True:
        return False
    session = getattr(request, "session", None)
    logged_in = session.get(LOGIN_TIME_KEY) if session is not None else None
    if not isinstance(logged_in, int) or isinstance(logged_in, bool):
        return False
    requested = int(entry["t"])
    now = int(timezone.now().timestamp())
    return requested <= logged_in <= requested + LOGIN_FOR_SECONDS and now - logged_in <= LOGIN_FOR_SECONDS


def logged_in_at(request: Any, token: str) -> datetime | None:
    """
    Wann genau fand die Anmeldung für die Anfrage mit dieser Kennung statt (vermerkt von :func:`on_user_logged_in`)?
    ``None``: keine oder unbekannt. Genauer als :data:`LOGIN_TIME_KEY`, für den Abgleich mit ausgegebenen Codes.
    """
    entry = _requested(request).get(token) if token else None
    value = entry.get("s") if entry is not None else None
    if not isinstance(value, int | float) or isinstance(value, bool):
        return None
    return datetime.fromtimestamp(value, tz=UTC)


def _reservation(token: str) -> str:
    return "oidc:anmeldung-fuer-anfrage:" + hashlib.sha256(token.encode()).hexdigest()[:40]


def reserve(token: str) -> bool:
    """Atomar: Darf diese Antwort die Anmeldung verbrauchen? Von parallelen Aufrufen bekommt nur der erste die Sperre."""
    return bool(cache.add(_reservation(token), 1, timeout=2 * LOGIN_FOR_SECONDS))


def release(token: str) -> None:
    """Die Antwort hat die Anmeldung nicht verbraucht (Zustimmungsseite): die Sperre wieder freigeben."""
    cache.delete(_reservation(token))


def consume(request: Any, token: str) -> None:
    """Die Anfrage ist beantwortet: Ihre Kennung gilt nicht mehr."""
    requested = _requested(request)
    if token in requested:
        del requested[token]
        request.session[REQUESTED_KEY] = requested


def carried_over(request: Any) -> dict[str, Any]:
    """
    Was über einen Kontowechsel hinweg bleibt (:func:`carry_over`): offene Wünsche und Anforderungen, die noch auf ihre
    Anmeldung warten. Anforderungen, die eine Anmeldung des bisherigen Kontos schon erfüllt hat, gehen nicht mit.
    """
    session = getattr(request, "session", None)
    if session is None:
        return {}
    values: dict[str, Any] = {key: session[key] for key in (SESSION_KEY,) if key in session}
    waiting = {k: v for k, v in _requested(request).items() if v.get("a") is not True}
    if waiting:
        values[REQUESTED_KEY] = waiting
    return values


def carry_over(request: Any, values: dict[str, Any]) -> None:
    """
    Nach einem Kontowechsel an der Anmeldeseite wieder vormerken: Die Anmeldung mit dem anderen Konto gilt für die
    Anfragen, für die sie angefordert war; sie findet erst nach der Anforderung statt (:func:`login_for`).
    """
    session = getattr(request, "session", None)
    if session is not None:
        for key, value in values.items():
            session[key] = value


def login_time(request: Any) -> datetime | None:
    """Wann hat sich die Person in dieser Sitzung zuletzt angemeldet? ``None``: unbekannt."""
    session = getattr(request, "session", None)
    value = session.get(LOGIN_TIME_KEY) if session is not None else None
    if not isinstance(value, int) or isinstance(value, bool):
        return None
    return datetime.fromtimestamp(value, tz=UTC)


def login_within(request: Any, seconds: int) -> bool:
    """Liegt die letzte Anmeldung in dieser Sitzung höchstens ``seconds`` zurück? Unbekannt zählt als zu lange her."""
    logged_in = login_time(request)
    return logged_in is not None and (timezone.now() - logged_in).total_seconds() <= seconds


def login_with_second_factor(request: Any) -> bool:
    """War die letzte Anmeldung in dieser Sitzung mit zweitem Faktor?"""
    session = getattr(request, "session", None)
    return bool(session is not None and session.get(SECOND_FACTOR_KEY) is True)


def mark_second_factor(request: Any) -> None:
    """Die eben abgeschlossene Anmeldung war mit zweitem Faktor (nach ``login``, das den Vermerk zurücksetzt)."""
    session = getattr(request, "session", None)
    if session is not None:
        session[SECOND_FACTOR_KEY] = True


def login_with_passkey_only(request: Any) -> bool:
    """War die letzte Anmeldung in dieser Sitzung ein Passkey allein, ohne zweiten Schritt?"""
    session = getattr(request, "session", None)
    return bool(session is not None and session.get(PASSKEY_ONLY_KEY) is True)


def mark_passkey_only(request: Any) -> None:
    """Die eben abgeschlossene Anmeldung war ein Passkey allein (nach ``login``, das den Vermerk zurücksetzt)."""
    session = getattr(request, "session", None)
    if session is not None:
        session[PASSKEY_ONLY_KEY] = True


def on_user_logged_in(sender: Any, request: Any = None, user: Any = None, **kwargs: Any) -> None:
    """
    Signal ``user_logged_in``: Die Anmeldung erfüllt alle offenen Wünsche dieser Sitzung und gilt ab jetzt; für die
    angeforderten Anmeldungen öffentlicher Clients ist sie damit erfolgt (:func:`login_for`, nur mit ihrer Kennung).
    Ob sie mit zweitem Faktor war, vermerkt erst der Anmeldeschritt selbst (:func:`mark_second_factor`).
    """
    session = getattr(request, "session", None)
    if session is not None:
        session.pop(SESSION_KEY, None)
        requested = _requested(request)
        if requested:
            now = timezone.now().timestamp()
            session[REQUESTED_KEY] = {k: {**v, "a": True, "s": now} for k, v in requested.items()}
        session.pop(SECOND_FACTOR_KEY, None)
        session.pop(PASSKEY_ONLY_KEY, None)
        session[LOGIN_TIME_KEY] = int(timezone.now().timestamp())


def connect() -> None:
    """Signal-Empfänger verbinden (idempotent über ``dispatch_uid``)."""
    user_logged_in.connect(on_user_logged_in, dispatch_uid="oidc_reauth_logged_in")
