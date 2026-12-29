# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Prüfung der eigenen Domains von Kommunenportalen (Epic #2040), im Worker alle fünf Minuten (``faellige_pruefen``).

1. **DNS:** Zeigt die Domain auf diese Installation? Verglichen werden ihre Adressen mit denen des Ziels
   (``PORTAL_DOMAIN_ZIEL``, sonst der Host aus ``SITE_URL``). Eine Adresse, die nicht dazugehört, zählt als Fehler: Ein
   vergessener AAAA-Eintrag schickt einen Teil der Besucher woandershin und verhindert das Zertifikat. Ab hier
   beantwortet mandari die Domain, und der Webserver darf ein Zertifikat holen.
2. **HTTPS:** Antwortet die Domain mit gültigem Zertifikat und der Kennung dieser Installation? Der erste Abruf löst das
   Ausstellen aus. Ab hier ist sie die öffentliche Adresse des Portals.

Eine Domain, die einmal erreichbar war, wird täglich geprüft. Schlägt das fehl, steht der Grund im Admin und im Log;
abgeschaltet wird sie nicht, denn ein kurzer Ausfall im DNS der Kommune nähme sonst ihr Portal vom Netz.
"""

from __future__ import annotations

import logging
import socket
import time
from datetime import timedelta
from typing import Any, Final
from urllib.parse import urlsplit

import httpx
from django.conf import settings
from django.db.models import F, Q
from django.utils import timezone

from ..models_portal import PortalDomain
from ..portaldomains import KARTE_SEKUNDEN, KENNUNG_PFAD, vergessen
from .robots import USER_AGENT
from .safe_fetch import guarded_client

logger = logging.getLogger(__name__)

#: Erreichbare Domains: einmal am Tag
ERREICHBAR_JE: Final = timedelta(days=1)
#: Nach der Bestätigung kennen alle Webprozesse die Domain erst nach dieser Zeit; vorher bekäme sie kein Zertifikat
_BEKANNT_NACH: Final = timedelta(seconds=2 * KARTE_SEKUNDEN)
#: Das Ausstellen eines Zertifikats dauert einige Sekunden, solange wartet die erste Verbindung
_TIMEOUT: Final = httpx.Timeout(45.0, connect=45.0)
#: Danach beginnt ein Lauf keine weitere Prüfung; er bleibt so unter der Laufzeitgrenze des Workers
_LAUF_SEKUNDEN: Final = 150.0


def ziele() -> list[str]:
    """Namen und Adressen, auf die das DNS einer Domain zeigen muss; der erste ist das CNAME-Ziel für die Kommune."""
    eigene = urlsplit(str(settings.SITE_URL)).hostname or ""
    return list(getattr(settings, "PORTAL_DOMAIN_ZIEL", None) or ([eigene] if eigene else []))


def _adressen(host: str) -> set[str]:
    try:
        treffer = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return set()
    return {str(eintrag[4][0]) for eintrag in treffer}


def _dns_fehler(host: str) -> str:
    """Leer, wenn das DNS der Domain vollständig hierher zeigt; sonst der Grund für den Admin."""
    erwartet = set().union(*(_adressen(ziel) for ziel in ziele()))
    if not erwartet:
        return f"Das Ziel {', '.join(ziele())} hat selbst keine Adresse. Bitte PORTAL_DOMAIN_ZIEL prüfen."
    gefunden = _adressen(host)
    if not gefunden:
        return "Im DNS gibt es noch keinen Eintrag für diesen Namen."
    fremd = sorted(gefunden - erwartet)
    if fremd:
        return f"Das DNS zeigt auf {', '.join(fremd)}, nicht nur auf {', '.join(sorted(erwartet))}."
    return ""


def _https_fehler(domain: PortalDomain) -> str:
    """Leer, wenn die Domain mit gültigem Zertifikat aus dieser Installation antwortet; sonst der Grund."""
    try:
        with guarded_client(timeout=_TIMEOUT, follow_redirects=False, headers={"User-Agent": USER_AGENT}) as client:
            antwort = client.get(f"https://{domain.host}{KENNUNG_PFAD}")
    except httpx.HTTPError as fehler:
        text = str(fehler)
        if "certificate" in text.lower() or "ssl" in text.lower():
            return f"Noch kein gültiges Zertifikat ({text[:200]})."
        return f"Über HTTPS nicht erreichbar ({text[:200] or type(fehler).__name__})."
    if antwort.status_code != 200 or antwort.text.strip() != str(domain.pk):
        return (
            f"Unter https://{domain.host} antwortet etwas anderes als diese Installation (HTTP {antwort.status_code})."
        )
    return ""


def pruefen(domain: PortalDomain) -> PortalDomain:
    """
    Domain prüfen und den Stand festhalten. Hat der Betrieb den Namen während der Prüfung geändert oder den Eintrag
    gelöscht, verfällt das Ergebnis: Es gilt nur für den geprüften Namen.
    """
    jetzt = timezone.now()
    hinweis = _dns_fehler(domain.host)
    neu: dict[str, Any] = {}
    if not hinweis and domain.bestaetigt_am is None:
        neu["bestaetigt_am"] = jetzt
        hinweis = "Das DNS stimmt. Zertifikat und Erreichbarkeit prüft mandari in wenigen Minuten."
    elif not hinweis and domain.bestaetigt_am is not None and jetzt - domain.bestaetigt_am >= _BEKANNT_NACH:
        hinweis = _https_fehler(domain)
        if not hinweis and domain.erreichbar_am is None:
            neu["erreichbar_am"] = jetzt
    neu |= {"geprueft_am": jetzt, "hinweis": hinweis}
    if not PortalDomain.objects.filter(pk=domain.pk, host=domain.host).update(**neu):
        logger.info("Eigene Domain während der Prüfung geändert, Ergebnis verworfen", extra={"host": domain.host})
        return domain
    vergessen()
    for feld, wert in neu.items():
        setattr(domain, feld, wert)
    if "bestaetigt_am" in neu:
        logger.info("Eigene Domain bestätigt", extra={"host": domain.host})
    if "erreichbar_am" in neu:
        logger.info("Eigene Domain erreichbar", extra={"host": domain.host})
    if hinweis and domain.erreichbar_am is not None:
        logger.warning("Eigene Domain gestört: %s", hinweis, extra={"host": domain.host})
    return domain


def faellige_pruefen() -> int:
    """
    Alle noch nicht erreichbaren Domains und die, deren letzte Prüfung einen Tag her ist oder fehlschlug. Am längsten
    nicht geprüfte zuerst: Reicht die Zeit eines Laufs nicht für alle, kommen die übrigen im nächsten an die Reihe.
    """
    grenze = timezone.now() - ERREICHBAR_JE
    faellig = PortalDomain.objects.filter(
        Q(erreichbar_am__isnull=True) | ~Q(hinweis="") | Q(geprueft_am__isnull=True) | Q(geprueft_am__lt=grenze)
    ).order_by(F("geprueft_am").asc(nulls_first=True), "angelegt")
    ende = time.monotonic() + _LAUF_SEKUNDEN
    geprueft = 0
    for domain in faellig:
        if time.monotonic() >= ende:
            break
        pruefen(domain)
        geprueft += 1
    return geprueft
