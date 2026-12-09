# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Verbindung der Ausgangsadapter zu Fremdsystemen (Finanzverfahren, DMS), gleiche Regeln wie beim Protokolldienst.

**Ziele:** Finanzverfahren und DMS stehen meist im Netz der Kommune. Solche Hosts gibt nur der Betrieb frei
(``ADAPTER_ERLAUBTE_HOSTS``, kommagetrennt); ist die Liste gesetzt, sind nur diese Hosts zulässig, auch im eigenen
Netz. Ohne Liste verbindet der Client nur mit öffentlichen Adressen, geprüft beim Verbindungsaufbau
(``insight_core.services.safe_fetch``, streng). Keine Weiterleitungen.

**Transport:** Zugangsdaten gehen nur über ``https``; ``http`` nur zu freigegebenen Hosts und nur mit der
ausdrücklichen Freigabe ``ADAPTER_HTTP_ERLAUBT``. Antworten werden höchstens ``MAX_ANTWORT`` Bytes weit gelesen.

**Fehler** werden zu ``ZustellError`` mit festem Code, nie mit Antwortinhalten: ``anmeldung`` (401, 403),
``abgelehnt`` (übrige 4xx, zu große Antwort) und ``nur_https`` sind dauerhaft; ``ueberlastet`` (429),
``dienstfehler`` (5xx), ``zeitgrenze`` und ``verbindung`` werden wiederholt.
"""

from __future__ import annotations

import ipaddress
from typing import Any, Final
from urllib.parse import urlsplit

import httpx
from django.conf import settings
from django.core.exceptions import ValidationError

from .ausgang import ZustellError

#: Höchstlänge einer Adresse
MAX_ADRESSE: Final = 300
#: Größte Antwort, die gelesen wird
MAX_ANTWORT: Final = 5 * 1024 * 1024
TIMEOUT: Final = httpx.Timeout(30.0, connect=5.0)

UNGUELTIG: Final = "Bitte eine vollständige Adresse angeben, z. B. https://sap.example.org."
NUR_HTTPS: Final = "Das System muss über https erreichbar sein."
EIGENES_NETZ: Final = "Die Adresse zeigt ins eigene Netz. Solche Hosts gibt nur der Betrieb frei."
NICHT_FREIGEGEBEN: Final = "Diese Installation lässt nur freigegebene Systeme zu."


def erlaubte_hosts() -> frozenset[str]:
    """Hosts aus ``ADAPTER_ERLAUBTE_HOSTS`` (klein geschrieben); leer heißt: jeder öffentliche Host."""
    eintraege = getattr(settings, "ADAPTER_ERLAUBTE_HOSTS", ()) or ()
    return frozenset(str(host).strip().lower().rstrip(".") for host in eintraege if str(host).strip())


def host_von(adresse: str) -> str:
    return (urlsplit(adresse).hostname or "").lower().rstrip(".")


def freigegebener_host(adresse: str) -> bool:
    """Steht der Host der Adresse in ``ADAPTER_ERLAUBTE_HOSTS``?"""
    return host_von(adresse) in erlaubte_hosts()


def http_erlaubt(adresse: str) -> bool:
    """Darf der Client ohne TLS verbinden? Nur zu freigegebenen Hosts und nur mit ``ADAPTER_HTTP_ERLAUBT``."""
    return bool(getattr(settings, "ADAPTER_HTTP_ERLAUBT", False)) and freigegebener_host(adresse)


def adresse_pruefen(roh: str) -> str:
    """Adresse ohne abschließenden Schrägstrich; wirft ``ValidationError`` mit fester Meldung (für Formulare)."""
    adresse = (roh or "").strip().rstrip("/")
    try:
        teile = urlsplit(adresse)
    except ValueError:
        raise ValidationError(UNGUELTIG) from None
    host = (teile.hostname or "").lower().rstrip(".")
    if not host or teile.scheme not in ("http", "https") or len(adresse) > MAX_ADRESSE or teile.query or teile.fragment:
        raise ValidationError(UNGUELTIG)
    if teile.username or teile.password:
        raise ValidationError(UNGUELTIG)
    freigegeben = erlaubte_hosts()
    if freigegeben and host not in freigegeben:
        raise ValidationError(NICHT_FREIGEGEBEN)
    if teile.scheme != "https" and not http_erlaubt(adresse):
        raise ValidationError(NUR_HTTPS)
    if freigegeben:
        return adresse
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        ip = None
    if ip is not None:
        if not ip.is_global:
            raise ValidationError(EIGENES_NETZ)
        return adresse
    endung = host.rsplit(".", 1)[-1]
    if "." not in host or host.endswith(".localhost") or not (endung.isalpha() or endung.startswith("xn--")):
        raise ValidationError(EIGENES_NETZ)
    return adresse


def client(adresse: str, *, headers: dict[str, str] | None = None, **kwargs: Any) -> httpx.Client:
    """
    Client für die Adresse eines Fremdsystems; Aufrufer schließt ihn (``with``). Prüft Schema und Ziel wie oben.
    ``kwargs`` gehen an ``httpx.Client`` (etwa ``auth``, ``timeout``, in Tests ``transport``).
    """
    if urlsplit(adresse).scheme != "https" and not http_erlaubt(adresse):
        raise ZustellError("nur_https", dauerhaft=True)
    kwargs.setdefault("timeout", TIMEOUT)
    kwargs["follow_redirects"] = False
    if freigegebener_host(adresse):
        return httpx.Client(headers=headers, **kwargs)
    from insight_core.services import safe_fetch

    return safe_fetch.guarded_client(strict=True, headers=headers, **kwargs)


def fehler_aus_status(status: int) -> ZustellError:
    """Fester Fehler zu einem HTTP-Status ab 300."""
    if status in (401, 403):
        return ZustellError("anmeldung", dauerhaft=True, antwortcode=status)
    if status == 429:
        return ZustellError("ueberlastet", antwortcode=status)
    if status >= 500:
        return ZustellError("dienstfehler", antwortcode=status)
    return ZustellError("abgelehnt", dauerhaft=True, antwortcode=status)


def aufrufen(http: httpx.Client, methode: str, adresse: str, **kwargs: Any) -> tuple[httpx.Response, bytes]:
    """
    Aufruf mit begrenztem Lesen. Gibt Antwort (Kopfzeilen, Status) und Inhalt zurück; wirft ``ZustellError`` für
    Status ab 300, Zeitüberschreitung, Verbindungsfehler (auch ein gesperrtes Ziel) und zu große Antworten.
    """
    try:
        with http.stream(methode, adresse, **kwargs) as antwort:
            if antwort.status_code >= 300:
                raise fehler_aus_status(antwort.status_code)
            return antwort, _lesen(antwort)
    except httpx.TimeoutException:
        raise ZustellError("zeitgrenze") from None
    except httpx.HTTPError:
        raise ZustellError("verbindung") from None


def _lesen(antwort: httpx.Response) -> bytes:
    teile, gelesen = [], 0
    for teil in antwort.iter_bytes():
        gelesen += len(teil)
        if gelesen > MAX_ANTWORT:
            raise ZustellError("abgelehnt", dauerhaft=True, antwortcode=antwort.status_code)
        teile.append(teil)
    return b"".join(teile)
