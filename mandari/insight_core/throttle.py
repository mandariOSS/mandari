# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Drosselung öffentlicher Insight-Endpunkte (Zähler mit festem Zeitfenster im Django-Cache).

Die Grenzen stehen als Einstellungen mit Vorgabewerten bereit (``setting``); ein Wert ``0``
schaltet die jeweilige Grenze ab. Schlüssel mit personenbezogenen Teilen (E-Mail-Adressen)
landen nur als Hash im Cache.
"""

from __future__ import annotations

import hashlib
import time

from django.conf import settings
from django.core.cache import cache
from django.http import HttpRequest

from apps.common.cache_ausfall import NICHT_ERREICHBAR

#: Vorgaben, überschreibbar in den Einstellungen
DEFAULTS: dict[str, int] = {
    # KI-Zusammenfassung
    "INSIGHT_SUMMARY_PER_IP_HOUR": 6,
    "INSIGHT_SUMMARY_PER_IP_DAY": 20,
    "INSIGHT_SUMMARY_DAILY_LIMIT": 300,
    # KI-Assistent: so viele Antworten laufen höchstens zugleich (Belegung vor dem Anbieteraufruf)
    "INSIGHT_CHAT_MAX_CONCURRENT": 8,
    # Suche über verschlüsselte Inhalte (Beschlüsse, Protokolle, #1695): entschlüsselt im Speicher, gemessen rund
    # 0,1 ms je Zeile, bei 10.000 Beschlüssen also rund 1 s je Suche
    "INSIGHT_SEARCH_PER_IP_MINUTE": 20,
    # Formulare, die E-Mails auslösen (Kontakt, Abos, Beschluss-Abos, Ratsfragen)
    "INSIGHT_MAILS_PER_IP_HOUR": 10,
    "INSIGHT_MAILS_PER_ADDRESS_DAY": 3,
    # Rückmeldung am Seitenende („War diese Seite hilfreich?“), Antworten und Ergänzungen
    "INSIGHT_FEEDBACK_PER_IP_HOUR": 30,
    # Kachel-Proxy (nur Abrufe bei OpenStreetMap, Kacheln aus dem Cache sind frei)
    "INSIGHT_TILE_FETCHES_PER_IP_MINUTE": 300,
    "INSIGHT_TILE_FETCHES_PER_MINUTE": 1200,
    "INSIGHT_TILE_CACHE_MAX_TILES": 500_000,
    # Adresssuche der Nachbarschaftsseite (nur Abrufe bei Photon, Treffer aus dem Cache sind frei). Insgesamt
    # unter dem Takt von 60 je Minute, damit die Verortung Zeitpunkte behält. Je Aufrufer so viele, dass eine
    # langsam getippte Adresse (ein Abruf je Tipp-Pause) ihre Vorschläge bis zum letzten Zeichen bekommt
    "INSIGHT_PHOTON_PER_IP_MINUTE": 25,
    "INSIGHT_PHOTON_PER_MINUTE": 40,
    # Feeds (Issue #1274): nur Neubauten zählen, Feeds aus dem Cache sind frei
    "INSIGHT_FEEDS_PER_IP_MINUTE": 30,
    # Dateivorschau (nur Abrufe beim Quell-RIS, Dateien aus dem Cache sind frei)
    "FILE_PROXY_FETCHES_PER_IP_MINUTE": 20,
    "FILE_PROXY_MAX_CONCURRENT": 4,
    "FILE_PROXY_TOTAL_SECONDS": 60,
}

MINUTE = 60
HOUR = 60 * MINUTE
DAY = 24 * HOUR


def setting(name: str) -> int:
    return int(getattr(settings, name, DEFAULTS[name]))


def client_ip(request: HttpRequest) -> str:
    """Client-Adresse; der vorgelagerte Reverse-Proxy setzt ``X-Forwarded-For``."""
    forwarded = str(request.META.get("HTTP_X_FORWARDED_FOR", ""))
    if forwarded:
        return forwarded.split(",")[0].strip()
    return str(request.META.get("REMOTE_ADDR", "") or "unbekannt")


def _key(scope: str, key: str, window: int) -> str:
    digest = hashlib.sha256(key.strip().lower().encode()).hexdigest()[:32]
    return f"insight:rl:{scope}:{digest}:{int(time.time() // window)}"


def hit(scope: str, key: str, *, limit: int, window: int) -> bool:
    """Einen Aufruf zählen. True, wenn damit die Grenze überschritten ist (``limit <= 0``: nie)."""
    if limit <= 0:
        return False
    cache_key = _key(scope, key, window)
    if cache.add(cache_key, 1, timeout=window + 5):
        return False  # erster Aufruf im Zeitfenster, limit ist mindestens 1
    try:
        count = int(cache.incr(cache_key))
    except ValueError:  # zwischen add und incr abgelaufen
        cache.set(cache_key, 1, timeout=window + 5)
        count = 1
    return count > limit


def mail_ip_exceeded(request: HttpRequest) -> bool:
    """Formulare, die E-Mails auslösen: Grenze je IP-Adresse und Stunde überschritten? (zählt mit)"""
    return hit("mail-ip", client_ip(request), limit=setting("INSIGHT_MAILS_PER_IP_HOUR"), window=HOUR)


def suche_ip_exceeded(request: HttpRequest) -> bool:
    """Suche, die verschlüsselte Inhalte im Speicher durchsucht: Grenze je IP-Adresse und Minute überschritten?
    (zählt mit)

    Ohne Cache nie: Die Suche gehört zum Kern des Bürgerportals und soll einen Ausfall überstehen (#2076)."""
    try:
        return hit("suche-ip", client_ip(request), limit=setting("INSIGHT_SEARCH_PER_IP_MINUTE"), window=MINUTE)
    except NICHT_ERREICHBAR:
        return False


def mail_address_exceeded(address: str) -> bool:
    """
    Grenze je Empfängeradresse und Tag überschritten? (zählt mit)

    Bestätigungsmails gehen an Adressen, die jemand in ein Formular eingetragen hat. Ohne diese
    Grenze ließe sich das Portal als Mailbombe gegen fremde Postfächer nutzen.
    """
    return hit("mail-an", address, limit=setting("INSIGHT_MAILS_PER_ADDRESS_DAY"), window=DAY)
