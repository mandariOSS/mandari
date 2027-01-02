# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zugänge für Kalenderprogramme (CalDAV, Issue #1489, Schritt 3).

Jedes Gerät bekommt einen eigenen Zugang (``KalenderGeraet``): Benutzername ist die E-Mail-Adresse des Kontos, das
Passwort ist mit ``SECRET_KEY`` über die Kennung des Zugangs signiert und wird nicht gespeichert (keine Token-Spalte).
Die Seite zeigt es einmal nach dem Anlegen. Wird der Zugang entfernt, gilt das Passwort nicht mehr; ein Zugang gilt
nur, solange die Mitgliedschaft aktiv ist, das Konto aktiv, die Organisation aktiv und die Person „Öffentliche
Sitzungen anzeigen“ hat (wie der Kalender). Wie ein App-Passwort umgeht der Zugang die Anmeldung mit zweitem Faktor;
er erlaubt dafür nur den Kalender.

Fehlversuche je IP-Adresse sind begrenzt.
"""

from __future__ import annotations

import base64
import binascii
from typing import Any, Final

from django.core import signing
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.http import HttpRequest
from django.utils import timezone

from apps.common.cache_ausfall import lesen_streng

from .models import KalenderGeraet

SALZ: Final = "work.kalender.geraet"
#: Recht, das auch der Kalender verlangt
RECHT: Final = "meetings.view"
FEHLER: Final = 20
FEHLER_FENSTER: Final = 900


def passwort(geraet: KalenderGeraet) -> str:
    """Passwort des Zugangs (signierte Kennung)."""
    return signing.Signer(salt=SALZ).sign_object(str(geraet.pk))


def _ip(request: HttpRequest) -> str:
    from apps.accounts.two_factor_policy import client_ip

    return client_ip(request) or "unbekannt"


def gesperrt(request: HttpRequest) -> bool:
    return int(lesen_streng(f"work-caldav:fehler:{_ip(request)}", 0) or 0) >= FEHLER


def _fehler(request: HttpRequest) -> None:
    schluessel = f"work-caldav:fehler:{_ip(request)}"
    if not cache.add(schluessel, 1, timeout=FEHLER_FENSTER):
        try:
            cache.incr(schluessel)
        except ValueError:
            cache.add(schluessel, 1, timeout=FEHLER_FENSTER)


def anmelden(request: HttpRequest) -> KalenderGeraet | None:
    """
    Zugang aus der HTTP-Basic-Anmeldung (E-Mail und Passwort des Zugangs) oder ``None``. Fehlversuche zählen je
    IP-Adresse; die Mitgliedschaft muss aktiv sein und das Recht haben.
    """
    kopf = request.META.get("HTTP_AUTHORIZATION", "")
    art, _, wert = kopf.partition(" ")
    if art.lower() != "basic" or not wert:
        return None
    try:
        benutzer, _, geheim = base64.b64decode(wert.strip()).decode("utf-8").partition(":")
    except (binascii.Error, UnicodeDecodeError):
        _fehler(request)
        return None
    try:
        kennung = signing.Signer(salt=SALZ).unsign_object(geheim.strip())
    except signing.BadSignature:
        _fehler(request)
        return None
    try:
        geraet = (
            KalenderGeraet.objects.select_related("membership__user", "membership__organization")
            .filter(
                pk=str(kennung),
                membership__is_active=True,
                membership__is_guest=False,
                membership__user__is_active=True,
                membership__organization__is_active=True,
            )
            .first()
        )
    except (ValueError, ValidationError):
        geraet = None
    if (
        geraet is None
        or geraet.membership.user.email.casefold() != benutzer.strip().casefold()
        or not geraet.membership.has_permission(RECHT)
    ):
        _fehler(request)
        return None
    jetzt = timezone.now()
    # Höchstens einmal je Stunde schreiben: Kalenderprogramme fragen oft
    if geraet.zuletzt_genutzt is None or (jetzt - geraet.zuletzt_genutzt).total_seconds() > 3600:
        KalenderGeraet.objects.filter(pk=geraet.pk).update(zuletzt_genutzt=jetzt)
    return geraet


def eigene(membership: Any) -> list[KalenderGeraet]:
    """Zugänge der Mitgliedschaft, älteste zuerst."""
    return list(KalenderGeraet.objects.filter(membership=membership).order_by("created_at"))


def name(geraet: KalenderGeraet) -> str:
    ablage: Any = geraet
    return str(ablage.get_name_decrypted() or "Kalenderprogramm")
