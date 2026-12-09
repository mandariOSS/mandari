# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anbindung je Mandant: Adresse und API-Schlüssel des Protokolldienstes, OParl-Kennungen.

**Adresse:** nur ``https`` und ein öffentlicher Name (kein ``localhost``, keine Adresse aus dem eigenen Netz, kein
Dienstname im Container-Netz). Wer den Dienst im eigenen Netz betreibt, nennt dessen Host in
``PROTOKOLLDIENST_ERLAUBTE_HOSTS``; ist die Liste gesetzt, sind nur diese Hosts zulässig. ``http`` (der API-Schlüssel
ginge im Klartext über das Netz) nur für diese Hosts und nur mit der ausdrücklichen Freigabe
``PROTOKOLLDIENST_HTTP_ERLAUBT``. Die Prüfung beim Speichern ersetzt nicht die beim Abruf (``client``): Dort wird der
Name aufgelöst und nur mit einer geprüften Adresse verbunden.

**Schlüssel:** Den API-Schlüssel des Dienstes verschlüsselt der Mandantenschlüssel (``api_key_encrypted``). Für den
Rückweg meldet sich der Dienst mit einem an den Mandanten gebundenen Dienstkonto an (``protokolldienst.api``).

**Zuordnung:** Der Dienst übernimmt Sitzungen über die OParl-Schnittstelle des Mandanten und kennt sie unter deren
Kennung (``id``). Dieselbe Kennung bildet ``sitzung_kennung``.
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Final, cast

from django.core.exceptions import ValidationError

from apps.common.zieladresse import EIGENES_NETZ as EIGENES_NETZ
from apps.common.zieladresse import Zielregeln
from apps.session.models import SessionAgendaItem, SessionMeeting, SessionProtokolldienst, SessionTenant

UNGUELTIG: Final = "Bitte eine vollständige Adresse angeben, z. B. https://protokoll.example.org."
NUR_HTTPS: Final = "Der Protokolldienst muss über https erreichbar sein."
NICHT_FREIGEGEBEN: Final = "Diese Installation lässt nur freigegebene Protokolldienste zu."
EINSCHALTEN_UNVOLLSTAENDIG: Final = "Zum Einschalten braucht es Adresse und API-Schlüssel des Protokolldienstes."


#: Freigaben über ``PROTOKOLLDIENST_ERLAUBTE_HOSTS`` und ``PROTOKOLLDIENST_HTTP_ERLAUBT`` (``apps.common.zieladresse``)
REGELN: Final = Zielregeln(
    hosts_einstellung="PROTOKOLLDIENST_ERLAUBTE_HOSTS",
    http_einstellung="PROTOKOLLDIENST_HTTP_ERLAUBT",
    ungueltig=UNGUELTIG,
    nur_https=NUR_HTTPS,
    nicht_freigegeben=NICHT_FREIGEGEBEN,
)


def erlaubte_hosts() -> frozenset[str]:
    """Hosts aus ``PROTOKOLLDIENST_ERLAUBTE_HOSTS`` (klein geschrieben); leer heißt: jeder öffentliche Host."""
    return REGELN.erlaubte_hosts()


def freigegebener_host(adresse: str) -> bool:
    """Steht der Host der Adresse in ``PROTOKOLLDIENST_ERLAUBTE_HOSTS``?"""
    return REGELN.freigegebener_host(adresse)


def http_erlaubt(adresse: str) -> bool:
    """Darf der Client ohne TLS verbinden? Nur zu freigegebenen Hosts und nur mit ``PROTOKOLLDIENST_HTTP_ERLAUBT``."""
    return REGELN.http_erlaubt(adresse)


def adresse_pruefen(roh: str) -> str:
    """Adresse des Protokolldienstes ohne abschließenden Schrägstrich; wirft ``ValidationError`` mit fester Meldung."""
    return REGELN.adresse_pruefen(roh)


def fuer_mandant(tenant: SessionTenant) -> SessionProtokolldienst | None:
    """Anbindung des Mandanten, falls angelegt (eingeschaltet oder nicht)."""
    return SessionProtokolldienst.objects.filter(tenant=tenant).first()


def aktiv(tenant: SessionTenant) -> SessionProtokolldienst | None:
    """Anbindung, wenn sie eingeschaltet und vollständig ist; sonst ``None`` (dann geht nichts hinaus)."""
    konfiguration = fuer_mandant(tenant)
    return konfiguration if konfiguration is not None and konfiguration.configured else None


def speichern(
    tenant: SessionTenant, *, enabled: bool, base_url: str, api_key: str | None
) -> tuple[SessionProtokolldienst, dict[str, Any]]:
    """
    Anbindung anlegen oder ändern. ``api_key=None`` (leeres Feld) lässt den gespeicherten Schlüssel stehen.

    Eingeschaltet werden kann nur mit Adresse und Schlüssel. Liefert die Anbindung und die Änderungen für das
    Prüfprotokoll (ohne Schlüssel). Gespeichert werden nur diese Felder, damit ein gleichzeitiger Stand der Zustellung
    (``last_delivery_at``, ``last_error``) nicht aus einem älteren Stand zurückkommt.
    """
    konfiguration = fuer_mandant(tenant) or SessionProtokolldienst(tenant=tenant)
    adresse = adresse_pruefen(base_url) if (base_url or "").strip() else ""
    aenderungen: dict[str, Any] = {}
    if adresse != konfiguration.base_url:
        aenderungen["adresse"] = adresse or None
        konfiguration.base_url = adresse
    if api_key:
        cast(Any, konfiguration).set_api_key_encrypted(api_key.strip())
        aenderungen["api_schluessel"] = "neu hinterlegt"
    if enabled and not (konfiguration.base_url and konfiguration.api_key_encrypted):
        raise ValidationError(EINSCHALTEN_UNVOLLSTAENDIG)
    if enabled != konfiguration.enabled:
        aenderungen["eingeschaltet"] = enabled
        konfiguration.enabled = enabled
    if konfiguration._state.adding:
        konfiguration.save()
    else:
        konfiguration.save(update_fields=["base_url", "api_key_encrypted", "enabled", "updated_at"])
    return konfiguration, aenderungen


def api_schluessel(konfiguration: SessionProtokolldienst) -> str:
    """API-Schlüssel des Dienstes im Klartext (nur für den Aufruf, nie in Logs)."""
    return str(cast(Any, konfiguration).get_api_key_decrypted() or "")


# --- Kennungen ------------------------------------------------------------------------------------------------------


def _uris(tenant: SessionTenant) -> Any:
    from apps.session.services.insight_service import oparl_system_url
    from hub.ris.mapping.session import SessionUris

    return SessionUris(oparl_system_url(tenant))


def sitzung_kennung(meeting: SessionMeeting) -> str:
    """OParl-Kennung der Sitzung, unter der der Protokolldienst sie übernommen hat."""
    return str(_uris(meeting.tenant).obj("meeting", meeting.pk))


def top_kennung(item: SessionAgendaItem) -> str:
    """OParl-Kennung eines TOP (nur öffentliche TOPs öffentlicher Sitzungen erscheinen in der OParl-Ausgabe)."""
    return str(_uris(item.meeting.tenant).obj("agendaitem", item.pk))


_KENNUNG = re.compile(r"/(?P<art>meeting|agendaitem)/(?P<pk>[0-9a-fA-F-]{36})/?$")


def kennung_aufloesen(kennung: str, art: str) -> uuid.UUID | None:
    """
    Kennung (UUID) aus einer OParl-Kennung des Mandanten (``…/meeting/<uuid>/``) oder aus einer bloßen UUID; sonst
    ``None``. Ob das Objekt zum Mandanten gehört, prüft der Aufrufer.
    """
    wert = (kennung or "").strip()
    try:
        return uuid.UUID(wert)
    except ValueError:
        pass
    treffer = _KENNUNG.search(wert)
    if treffer is None or treffer.group("art") != art:
        return None
    try:
        return uuid.UUID(treffer.group("pk"))
    except ValueError:
        return None


def gleiche_kennung(a: str, b: str) -> bool:
    """Gleiche OParl-Kennung, unabhängig vom abschließenden Schrägstrich."""
    return bool(a) and bool(b) and a.rstrip("/") == b.rstrip("/")
