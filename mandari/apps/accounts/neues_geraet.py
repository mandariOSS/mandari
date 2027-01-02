# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mail bei der Anmeldung an einem neuen Gerät, mit „Das war ich nicht“ (Issue #1885).

**Neues Gerät:** ein Browser ohne das Cookie aus ``known_device``. Das setzt mandari nach jeder abgeschlossenen Anmeldung,
für bis zu fünf Konten je Browser. Keine Meldung gibt es bei der ersten Anmeldung eines Kontos, bei gemeinsam genutzten
Demo-Zugängen und bei der Anmeldung über einen Anmeldedienst (dort meldet der Dienst). Meldet sich dasselbe Gerät von
derselben Adresse mehrmals am Tag ohne Cookie an (privates Fenster), geht nur eine Mail hinaus.

Der Hinweis steht immer auf der Sicherheitsseite des Kontos, die Mail lässt sich abstellen
(``User.settings["mail_neues_geraet"]``).

**„Das war ich nicht“** führt über einen signierten Link zu einer Seite, die erst auf Knopfdruck etwas tut (Link-Prüfer
rufen Links vorab auf). Dann enden alle Sitzungen samt verbundener Anwendungen, das bisherige Passwort gilt nicht mehr,
und die Person setzt ein neues: Der Link kam an ihr Postfach, wie bei „Passwort vergessen“. Passkeys, die seit der
gemeldeten Anmeldung dazukamen, melden nicht mehr allein an. Gelöscht wird kein zweiter Faktor: Wer nur das Postfach
hat, soll darüber keinen loswerden. Der Link gilt sieben Tage und nur, bis sich Passwort oder Adresse ändern.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
from typing import Any, Final

from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.db import transaction
from django.urls import reverse
from django.utils.crypto import constant_time_compare, salted_hmac

from . import device_names, einstellungen, known_device, security_notifications
from .models import SecurityNotification, TwoFactorDevice, User, WebAuthnCredential

logger = logging.getLogger(__name__)

EINSTELLUNG: Final = "mail_neues_geraet"
SALT: Final = "accounts.das-war-ich-nicht"
GUELTIG_TAGE: Final = 7
#: Dasselbe Gerät ohne Cookie meldet sich höchstens einmal in dieser Zeit (Sekunden)
ABSTAND: Final = 24 * 60 * 60


def mail_eingeschaltet(user: Any) -> bool:
    """Will die Person bei neuen Geräten eine Mail? Ohne Angabe ja."""
    angaben = user.settings if isinstance(user.settings, dict) else {}
    return angaben.get(EINSTELLUNG) is not False


def mail_einstellen(user: Any, an: bool) -> None:
    einstellungen.einstellung_setzen(user, EINSTELLUNG, an)


def melden(request: Any, user: Any) -> None:
    """
    Nach einer Anmeldung: Ist der Browser für das Konto neu, die Person darauf hinweisen. Vor dem Setzen des Cookies
    aufrufen. Ein Fehler hält die Anmeldung nicht auf.
    """
    from .two_factor_policy import demo_zugang

    try:
        if known_device.device_id(request, user.email) or demo_zugang(user):
            return
        ip_address, geraet = security_notifications.herkunft(request)
        browser = device_names.browser_name(request)
        merkmal = hashlib.sha256(f"{user.pk}|{ip_address}|{geraet}|{browser}".encode()).hexdigest()
        if not cache.add(f"neues-geraet:{merkmal}", 1, ABSTAND):
            return
        security_notifications.notify(
            user,
            security_notifications.NEW_LOGIN,
            "Anmeldung an einem neuen Gerät",
            "Mit deinem Konto hat sich jemand in einem Browser angemeldet, den wir noch nicht kennen.",
            request=request,
            mail=mail_eingeschaltet(user),
        )
    except Exception:
        logger.exception("Anmeldung an einem neuen Gerät konnte nicht gemeldet werden")


def _stand(user: Any) -> str:
    """Passwort und Adresse: Ändert sich eines davon, gilt der Link nicht mehr (er kam an die alte Adresse)."""
    return salted_hmac(SALT, f"{user.password}|{user.email}").hexdigest()[:32]


def link(notification: SecurityNotification) -> str:
    """Adresse von „Das war ich nicht“ zu einem Hinweis (für die Mail)."""
    token = signing.dumps({"hinweis": str(notification.pk), "stand": _stand(notification.user)}, salt=SALT)
    basis = str(getattr(settings, "SITE_URL", "")).rstrip("/")
    return f"{basis}{reverse('accounts:nicht_ich', args=[token])}"


def einloesen(token: str, *, sperren: bool = False) -> SecurityNotification | None:
    """
    Hinweis zu einem Link; ``None``, wenn er abgelaufen, verändert oder durch ein neues Passwort bzw. eine neue Adresse
    erledigt ist. ``sperren`` hält das Konto bis zum Ende der Transaktion fest.
    """
    try:
        angaben = signing.loads(token, salt=SALT, max_age=GUELTIG_TAGE * 24 * 60 * 60)
        hinweis = SecurityNotification.objects.select_related("user").filter(pk=angaben["hinweis"]).first()
        stand = str(angaben["stand"])
    except (signing.BadSignature, KeyError, TypeError, ValueError):
        return None
    if hinweis is None:
        return None
    if sperren:
        hinweis.user = User.objects.select_for_update().get(pk=hinweis.user_id)
    if not hinweis.user.is_active or not constant_time_compare(stand, _stand(hinweis.user)):
        return None
    return hinweis


def neue_faktoren(hinweis: SecurityNotification) -> bool:
    """Kam seit der gemeldeten Anmeldung ein Passkey, Sicherheitsschlüssel oder eine Authenticator-App dazu?"""
    seit = hinweis.created_at
    return (
        WebAuthnCredential.objects.filter(user=hinweis.user, created_at__gte=seit).exists()
        or TwoFactorDevice.objects.filter(user=hinweis.user, confirmed_at__gte=seit, is_active=True).exists()
    )


def sperren(request: Any, token: str) -> SecurityNotification | None:
    """
    „Das war ich nicht“: bisheriges Passwort ungültig, neue Passkeys nur noch als zweiter Schritt, alle Sitzungen und
    verbundenen Anwendungen beendet. ``None``, wenn der Link nicht mehr gilt. Alles zusammen oder gar nicht: Scheitert
    ein Teil, gilt der Link weiter.
    """
    from .oidc import audit as oidc_audit
    from .services import SessionService

    with transaction.atomic():
        hinweis = einloesen(token, sperren=True)
        if hinweis is None:
            return None
        user: User = hinweis.user
        if user.has_usable_password():
            # Zufällig statt „kein Passwort“: Konten ohne Passwort bekommen keinen Link „Passwort vergessen“
            user.set_password(secrets.token_urlsafe(32))
            user.save(update_fields=["password"])
        WebAuthnCredential.objects.filter(user=user, created_at__gte=hinweis.created_at).update(standalone_login=False)
        SessionService.end_sessions_after_security_event(user, by=oidc_audit.BY_PASSWORD_CHANGE, request=request)
    security_notifications.notify(
        user,
        security_notifications.SESSION_REVOKED,
        "Zugang gesperrt über „Das war ich nicht“",
        "Alle Sitzungen wurden beendet, das bisherige Passwort gilt nicht mehr.",
        request=request,
    )
    return hinweis
