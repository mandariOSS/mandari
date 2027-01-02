# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Erneute Bestätigung vor heiklen Schritten (Issue #1885).

Eine Browser-Sitzung gilt lange. Wer sie übernimmt (unbeaufsichtigter Rechner, abgegriffenes Cookie), soll damit weder
Rechte vergeben noch sich einen Zugang anlegen, der die Sitzung übersteht. Solche Schritte verlangen deshalb das
Passwort oder den Code der Authenticator-App, wenn Anmeldung und letzte Bestätigung länger als :data:`MINUTEN` her sind.

Wo geprüft wird:

- **Befehle** mit ``befehl(…, bestaetigung=True)`` (``hub.commands.channel.BESTAETIGUNG``) prüft die Befehlsschicht
  selbst, auf beiden Wegen mit Browser-Sitzung: aus der Oberfläche (``hub.commands.oberflaeche``) und über die
  Schnittstelle (``hub.api.befehle``). Anwendungen mit Access-Token dürfen diese Befehle ohnehin nicht senden.
- **Ansichten ohne Befehl** (zweiter Faktor, Django-Admin) rufen :func:`verlangen` auf.

Fehlt die Bestätigung, zeigt ``BestaetigungMiddleware`` die Bestätigungsseite. Sie trägt die abgeschickten Angaben mit
und sendet sie zusammen mit dem Passwort oder Code erneut an dieselbe Adresse: Nichts geht verloren, und die Ansicht
merkt vom Zwischenschritt nichts. Wer weder Passwort noch App hat (Anmeldedienst, Passkey), meldet sich stattdessen
erneut an.

Nach :data:`MAX_FEHLVERSUCHE` falschen Eingaben endet die Sitzung. Fehlversuche und Bestätigungen stehen im
Sicherheitsprotokoll. Gemeinsam genutzte Demo-Zugänge sind ausgenommen, ihr Passwort kennen die Besucher nicht.
"""

from __future__ import annotations

import time
from typing import Any, Final

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import PermissionDenied

from apps.common.cache_ausfall import lesen_streng

#: So lange gelten Anmeldung und Bestätigung für heikle Schritte
MINUTEN: Final = 15
#: Falsche Eingaben je Sitzung, nach denen sie endet
MAX_FEHLVERSUCHE: Final = 5

#: Zeitpunkt der letzten Bestätigung in der Sitzung (Unix-Sekunden)
SESSION_KEY: Final = "bestaetigt_um"
#: Felder der Bestätigungsseite; die Middleware nimmt sie aus der Anfrage, bevor die Ansicht sie sieht
PASSWORT_FELD: Final = "bestaetigung_passwort"
CODE_FELD: Final = "bestaetigung_code"

#: Gründe im Sicherheitsprotokoll
GRUND_BESTAETIGT: Final = "Erneute Bestätigung"
GRUND_FEHLVERSUCH: Final = "Erneute Bestätigung fehlgeschlagen"

MELDUNG: Final = "Bitte bestätige zuerst, dass du es bist."


class BestaetigungFehltError(PermissionDenied):
    """Der Schritt braucht eine erneute Bestätigung; die Middleware zeigt dafür die Bestätigungsseite."""

    def __init__(self) -> None:
        super().__init__(MELDUNG)


class AnmeldungFehltError(BestaetigungFehltError):
    """Hier genügt die Bestätigungsseite nicht: Die Middleware führt zur erneuten Anmeldung."""


def eingeschaltet(user: Any) -> bool:
    """Gilt die Bestätigung für dieses Konto? Nicht für gemeinsam genutzte Demo-Zugänge."""
    from .two_factor_policy import demo_zugang

    return bool(getattr(settings, "HEIKLE_SCHRITTE_BESTAETIGEN", True)) and not demo_zugang(user)


def frisch(request: Any) -> bool:
    """Liegen Anmeldung oder Bestätigung in dieser Sitzung höchstens :data:`MINUTEN` zurück?"""
    from .oidc import reauth

    if reauth.login_within(request, MINUTEN * 60):
        return True
    um = request.session.get(SESSION_KEY)
    # Ein Zeitpunkt in der Zukunft (verstellte Uhr) zählt nicht
    return isinstance(um, int) and not isinstance(um, bool) and 0 <= time.time() - um <= MINUTEN * 60


def noetig(request: Any) -> bool:
    """
    Fehlt für einen heiklen Schritt dieser Anfrage die Bestätigung?

    Sie schützt offene Browser-Sitzungen. Ohne Sitzung (Aufruf im Prozess, Access-Token) gibt es nichts zu bestätigen;
    ob die Person den Schritt überhaupt darf, prüfen die Rechte.
    """
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated or getattr(request, "session", None) is None:
        return False
    return eingeschaltet(user) and not frisch(request)


def verlangen(request: Any) -> None:
    """Heiklen Schritt nur mit frischer Anmeldung oder Bestätigung zulassen, sonst :class:`BestaetigungFehltError`."""
    if noetig(request):
        raise BestaetigungFehltError


def fuer_neuen_faktor(request: Any) -> None:
    """
    Authenticator-App einrichten: wie :func:`verlangen`. Hat das Konto schon einen Sicherheitsschlüssel, zählt nur eine
    frische Anmeldung, die ihn verlangt. Sonst käme mit offener Sitzung und Passwort ein zweiter Faktor am
    Schlüssel vorbei ans Konto.
    """
    from .oidc import reauth
    from .webauthn_service import has_credentials

    user = request.user
    if user.is_authenticated and eingeschaltet(user) and has_credentials(user):
        if not reauth.login_within(request, MINUTEN * 60):
            raise AnmeldungFehltError
        return
    verlangen(request)


def merken(request: Any) -> None:
    """Die Person hat sich in dieser Sitzung gerade bestätigt."""
    request.session[SESSION_KEY] = int(time.time())


def wege(user: Any) -> dict[str, bool]:
    """Womit sich das Konto auf der Seite bestätigen kann: Passwort, Code der App."""
    from .services import TwoFactorService

    return {"passwort": user.has_usable_password(), "code": TwoFactorService().is_2fa_enabled(user)}


def pruefen(request: Any, passwort: str, code: str) -> str:
    """
    Eingabe der Bestätigungsseite prüfen; leer: bestätigt, sonst die Meldung für die Seite.

    Falsche Codes zählen zusätzlich in die gemeinsame Sperre des zweiten Faktors (``apps.accounts.second_factor``).
    Nach :data:`MAX_FEHLVERSUCHE` meldet der Aufrufer die Sitzung ab (:func:`erschoepft`). Gezählt wird vor der Prüfung:
    Gleichzeitige Anfragen prüfen so zusammen nicht öfter.
    """
    from . import second_factor, security_audit
    from .services import TwoFactorService

    user = request.user
    if code and second_factor.is_locked(user):
        return "Zu viele falsche Codes. Bitte warte 15 Minuten oder nimm das Passwort."
    if _zaehlen(request) > MAX_FEHLVERSUCHE:
        return "Zu viele falsche Eingaben."
    if code:
        gueltig = TwoFactorService().verify_2fa(user, code)
        if not gueltig:
            second_factor.log_attempt(request, user, success=False)
        fehler = "Der Code ist ungültig."
    else:
        gueltig = bool(passwort) and user.check_password(passwort)
        fehler = "Das Passwort ist nicht korrekt."
    if gueltig:
        cache.delete(_zaehler(request))
        merken(request)
        security_audit.record("login", request, user=user, reason=GRUND_BESTAETIGT)
        return ""
    if not code:
        security_audit.record("login_failed", request, user=user, reason=GRUND_FEHLVERSUCH)
    return fehler


def erschoepft(request: Any) -> bool:
    """Hat diese Sitzung ihre Fehlversuche verbraucht?"""
    return int(lesen_streng(_zaehler(request), 0)) >= MAX_FEHLVERSUCHE


def _zaehler(request: Any) -> str:
    # Je Sitzung, nicht je Konto: Wer eine fremde Sitzung hat, sperrt damit nicht die Person selbst aus
    return f"bestaetigung-fehlversuche:{request.session.session_key}"


def _zaehlen(request: Any) -> int:
    """Diese Eingabe zählen; liefert ihre Nummer."""
    schluessel = _zaehler(request)
    if cache.add(schluessel, 1, timeout=MINUTEN * 60):
        return 1
    try:
        return int(cache.incr(schluessel))
    except ValueError:  # zwischenzeitlich abgelaufen
        cache.add(schluessel, 1, timeout=MINUTEN * 60)
        return 1
