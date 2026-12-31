# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anmeldungen, Abmeldungen und fehlgeschlagene Anmeldungen protokollieren (Issue #221).

Grundlage sind Djangos Signale ``user_logged_in``, ``user_logged_out`` und
``user_login_failed``; sie gelten für jede Anmeldung an der Plattform, egal über welches Portal.
Zusätzlich meldet der zweite Anmeldeschritt einen falschen Code über :func:`log_second_factor_failed`.
Anmeldeversuche, die die Drosselung abweist, meldet :func:`record_throttled` (Issue #366).

Wohin ein Ereignis geschrieben wird:

- Ist das Konto aktiver Nutzer eines oder mehrerer Session-Mandanten, steht das Ereignis im
  Protokoll jedes dieser Mandanten (``SessionAuditLog``, Objekt ist der Session-Nutzer). So sieht
  die Revision eines Mandanten die Anmeldungen ihrer Nutzer.
- Sonst – Work-Portal, Bürgerportal, Plattform-Administration, unbekannte Kennungen – steht es im
  mandantenübergreifenden Sicherheitsprotokoll (:class:`~apps.accounts.models.SecurityAuditLog`).

Datensparsamkeit:

- Das Passwort wird nie gelesen oder gespeichert. Django maskiert es im Signal ohnehin; dieses
  Modul greift nur auf den Anmeldenamen zu.
- Die eingegebene Kennung wird nur bei Fehlversuchen ohne passendes Konto festgehalten, und zwar
  als HMAC-SHA-256 mit einem aus ``SECRET_KEY`` abgeleiteten Schlüssel. Ein einfacher SHA-256
  ließe sich mit einer Liste üblicher Adressen zurückrechnen; der geheime Schlüssel verhindert das,
  gleiche Kennungen bleiben trotzdem erkennbar (z. B. Angriffe auf eine Adresse). Tippt jemand
  versehentlich sein Passwort in das Namensfeld, ist es so ebenfalls nicht lesbar.
- Fehler beim Protokollieren verhindern keine Anmeldung; sie landen im Betriebslog.

Von der Drosselung abgewiesene Versuche stehen immer im Sicherheitsprotokoll (auch bei Session-Nutzern),
zusammengefasst je Adresse und Zeitfenster: Der erste abgewiesene Versuch eines Fensters schreibt einen
Eintrag, alle weiteren derselben Adresse in diesem Fenster nicht. IPv6-Adressen zählen wie bei der
Drosselung je /64-Netz. So bleibt das Protokoll auch bei einem Angriff mit vielen Versuchen klein.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import logging
from typing import Any

from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.core.cache import cache
from django.utils import timezone
from django.utils.crypto import salted_hmac

from apps.accounts import anbindungen
from apps.common import audit_core

logger = logging.getLogger(__name__)

#: Salt der Schlüsselableitung für Kennungs-Hashes (nicht ändern: sonst passen alte Hashes nicht)
IDENTIFIER_SALT = "mandari.security_audit.identifier"

#: Gründe eines Fehlversuchs (Klartext im Protokoll)
REASON_CREDENTIALS = "Anmeldedaten ungültig"
REASON_SECOND_FACTOR = "Zweiter Faktor ungültig"
REASON_THROTTLED = "Zu viele Fehlversuche (Drosselung)"

#: Ereignis eines von der Drosselung abgewiesenen Anmeldeversuchs
EVENT_THROTTLED = "login_throttled"
#: Anmeldeschritt, in dem die Drosselung abgewiesen hat
STEP_PASSWORD = "Passwort"
STEP_SECOND_FACTOR = "Zweiter Faktor"
STEP_ENROLLMENT = "Einrichtung zweiter Faktor"
#: Welche Schwelle gegriffen hat
LIMIT_ADDRESS = "Adresse"
LIMIT_NETWORK = "Netz"
LIMIT_ACCOUNT = "Konto"


def normalize_identifier(identifier: str | None) -> str:
    """Eingegebene Kennung in einer Form: ohne Leerraum am Rand, klein (Zählung, Anmeldeversuch, HMAC)."""
    return (identifier or "").strip().lower()


def identifier_hash(identifier: str) -> str:
    """Schlüsselgebundener Hash einer eingegebenen Kennung (normalisiert, :func:`normalize_identifier`)."""
    return salted_hmac(IDENTIFIER_SALT, normalize_identifier(identifier), algorithm="sha256").hexdigest()


def _write_global(event: str, request: Any, *, user: Any = None, identifier: str = "", reason: str = "") -> None:
    from apps.accounts.models import SecurityAuditLog

    ip_address, user_agent = audit_core.get_client_meta(request)
    SecurityAuditLog.objects.create(
        event=event,
        user_ref=getattr(user, "pk", None),
        identifier_hash=identifier_hash(identifier) if identifier and user is None else "",
        ip_address=ip_address,
        user_agent=user_agent[:300],
        details={"grund": reason} if reason else {},
    )


def record(event: str, request: Any, *, user: Any = None, identifier: str = "", reason: str = "") -> None:
    """Ein Anmeldeereignis schreiben (Mandantenprotokoll oder Sicherheitsprotokoll), fehlertolerant."""
    try:
        # Protokolle der Fachmodule (Session-Mandanten) schreiben die Module selbst (``apps.accounts.anbindungen``)
        if user is not None and anbindungen.anmeldeereignis(event, request, user, reason):
            return
        _write_global(event, request, user=user, identifier=identifier, reason=reason)
    except Exception:
        # Anmeldung und Abmeldung dürfen am Protokoll nicht scheitern
        logger.exception("Anmeldeereignis %s konnte nicht protokolliert werden", event)


def record_operation(request: Any, action: str, **details: Any) -> None:
    """
    Eingriff der Plattform-Administration in den Betrieb im Sicherheitsprotokoll festhalten (Ereignis
    ``betrieb``): wer (Konto), von wo, welche Aktion, an welchen Kennungen.

    ``details`` enthält nur Kennungen und Codes, nie Inhalte. Anders als bei Anmeldungen scheitert der
    Eingriff, wenn das Protokoll nicht geschrieben werden kann: Der Aufrufer schreibt beides in einer
    Transaktion.
    """
    from apps.accounts.models import SecurityAuditLog

    ip_address, user_agent = audit_core.get_client_meta(request)
    user = getattr(request, "user", None)
    SecurityAuditLog.objects.create(
        event="betrieb",
        user_ref=getattr(user, "pk", None),
        ip_address=ip_address,
        user_agent=user_agent[:300],
        details={"aktion": action, **details},
    )


def record_terms(request: Any, user: Any, fassung: dt.date) -> None:
    """
    Zustimmung zu den Nutzungsbedingungen (Issue #1953) mit ihrer Fassung festhalten. Immer im Sicherheitsprotokoll,
    auch bei Session-Nutzern: Vertragspartner ist der Betreiber, nicht der Mandant. Fehlertolerant, der Nachweis am Konto
    (``User.terms_version``) steht unabhängig davon.
    """
    from apps.accounts.models import SecurityAuditLog

    try:
        ip_address, user_agent = audit_core.get_client_meta(request)
        SecurityAuditLog.objects.create(
            event="terms_accepted",
            user_ref=user.pk,
            ip_address=ip_address,
            user_agent=user_agent[:300],
            details={"fassung": fassung.isoformat()},
        )
    except Exception:
        logger.exception("Zustimmung zu den Nutzungsbedingungen konnte nicht protokolliert werden")


def _throttle_scope(ip_address: str | None) -> str:
    """Adresse für die Zusammenfassung: IPv6 je /64-Netz (wie die Drosselung), IPv4 je Adresse."""
    if not ip_address:
        return ""
    try:
        address = ipaddress.ip_address(ip_address)
    except ValueError:
        return ""
    if address.version == 6:
        return str(ipaddress.ip_network(f"{address}/64", strict=False))
    return str(address)


def _window_start(now: dt.datetime, window_seconds: int) -> dt.datetime:
    """Beginn des festen Zeitfensters, in das ``now`` fällt (ab Mitternacht UTC gezählt)."""
    seconds = int(now.timestamp())
    return dt.datetime.fromtimestamp(seconds - seconds % window_seconds, tz=dt.UTC)


def _first_in_window(scope: str, ip_address: str | None, start: dt.datetime, window_seconds: int) -> bool:
    """
    ``True`` nur für den ersten abgewiesenen Versuch der Adresse im Fenster.

    Der Cache entscheidet atomar (``add``); fällt er aus, prüft die Datenbank, ob es für diese Adresse
    (IPv6: für dieses /64-Netz) im Fenster schon einen Eintrag gibt.
    """
    marker = f"{scope or 'ohne-adresse'}|{start.isoformat()}"
    key = "security-throttled:" + hashlib.sha256(marker.encode()).hexdigest()
    try:
        return bool(cache.add(key, 1, window_seconds + 60))
    except Exception:
        logger.warning("Cache für die Zusammenfassung gedrosselter Anmeldungen nicht erreichbar")
    from apps.accounts.models import SecurityAuditLog

    earlier = SecurityAuditLog.objects.filter(event=EVENT_THROTTLED, created_at__gte=start)
    if scope and scope != ip_address:
        # IPv6: Einträge tragen das Netz in den Angaben (siehe record_throttled)
        return not earlier.filter(details__netz=scope).exists()
    return not earlier.filter(ip_address=ip_address).exists()


def record_throttled(
    request: Any,
    *,
    step: str,
    limit: str,
    window_minutes: int,
    user: Any = None,
    identifier: str = "",
) -> bool:
    """
    Von der Drosselung abgewiesenen Anmeldeversuch im Sicherheitsprotokoll festhalten (Issue #366).

    Höchstens ein Eintrag je Adresse (IPv6: je /64-Netz) und festem Zeitfenster von ``window_minutes``.
    Der Eintrag nennt Schritt, gegriffene Schwelle und Fenster; das Konto nur als Referenz (``user``)
    oder die eingegebene Kennung nur als HMAC (``identifier``), nie ein Passwort oder einen Code.
    Fehlertolerant: Die Abweisung selbst hängt nie am Protokoll.

    Returns: ``True``, wenn ein Eintrag entstanden ist.
    """
    try:
        from apps.accounts.models import SecurityAuditLog

        ip_address, user_agent = audit_core.get_client_meta(request)
        window_seconds = max(int(window_minutes), 1) * 60
        start = _window_start(timezone.now(), window_seconds)
        scope = _throttle_scope(ip_address)
        if not _first_in_window(scope, ip_address, start, window_seconds):
            return False
        details: dict[str, Any] = {
            "grund": REASON_THROTTLED,
            "schritt": step,
            "schwelle": limit,
            "fenster_ab": start.isoformat(),
            "fenster_minuten": window_seconds // 60,
        }
        if scope and scope != ip_address:
            details["netz"] = scope
        SecurityAuditLog.objects.create(
            event=EVENT_THROTTLED,
            user_ref=getattr(user, "pk", None),
            identifier_hash=identifier_hash(identifier) if identifier.strip() and user is None else "",
            ip_address=ip_address,
            user_agent=user_agent[:300],
            details=details,
        )
        return True
    except Exception:
        logger.exception("Gedrosselte Anmeldung konnte nicht protokolliert werden")
        return False


def log_second_factor_failed(request: Any, user: Any) -> None:
    """Falscher Code im zweiten Anmeldeschritt (Passwort war richtig)."""
    record("login_failed", request, user=user, reason=REASON_SECOND_FACTOR)


# =============================================================================
# Signal-Empfänger (in AccountsConfig.ready verbunden)
# =============================================================================


def on_user_logged_in(sender: Any, request: Any = None, user: Any = None, **kwargs: Any) -> None:
    if user is not None:
        # Anmeldung über einen Anmeldedienst (Issue #95): die Ansicht nennt ihn in ``request.anmeldegrund``, nach dem
        # zweiten Schritt steht er in der Sitzung
        from .anmeldeschritt import ANMELDEGRUND

        sitzung = getattr(request, "session", None)
        aus_sitzung = sitzung.pop(ANMELDEGRUND, "") if sitzung is not None else ""
        record("login", request, user=user, reason=str(getattr(request, "anmeldegrund", "") or aus_sitzung or ""))


def on_user_logged_out(sender: Any, request: Any = None, user: Any = None, **kwargs: Any) -> None:
    if user is not None and getattr(user, "is_authenticated", False):
        # Beendet mandari die Sitzung selbst (Leerlauf, Fehlversuche), nennt ``anmeldeschritt.beenden`` den Grund
        record("logout", request, user=user, reason=str(getattr(request, "abmeldegrund", "") or ""))


def on_user_login_failed(sender: Any, credentials: Any = None, request: Any = None, **kwargs: Any) -> None:
    """Fehlversuch: nur der Anmeldename wird gelesen, nie das (maskierte) Passwort."""
    from apps.accounts.models import User

    credentials = credentials if isinstance(credentials, dict) else {}
    identifier = str(credentials.get("username") or credentials.get("email") or "")[:320]
    user = User.objects.mit_email(identifier.strip()).first() if identifier.strip() else None
    record("login_failed", request, user=user, identifier=identifier, reason=REASON_CREDENTIALS)


def connect() -> None:
    """Signal-Empfänger verbinden (idempotent über dispatch_uid)."""
    user_logged_in.connect(on_user_logged_in, dispatch_uid="security_audit_logged_in")
    user_logged_out.connect(on_user_logged_out, dispatch_uid="security_audit_logged_out")
    user_login_failed.connect(on_user_login_failed, dispatch_uid="security_audit_login_failed")
