# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Adressen von Fremdsystemen, die eine Installation anbindet (Protokolldienst, Ausgangsadapter für Finanzverfahren
und DMS): eine Regel, je Anwendung eigene Einstellungen und Meldungen.

- Nur ``http`` oder ``https``, mit Host, ohne Anmeldedaten, Abfrage oder Anker, höchstens ``MAX_ADRESSE`` Zeichen.
- Ist eine Liste freigegebener Hosts gesetzt (Einstellung ``hosts_einstellung``), sind nur diese zulässig, auch im
  eigenen Netz. Ohne Liste nur öffentliche Namen und Adressen (kein ``localhost``, kein Dienstname ohne Punkt, keine
  private Adresse).
- ``http`` nur zu freigegebenen Hosts und nur mit der ausdrücklichen Freigabe (Einstellung ``http_einstellung``).

Die Prüfung beim Speichern ersetzt nicht die beim Verbinden: Dort lösen die Clients den Namen auf und verbinden nur
mit einer geprüften Adresse (``insight_core.services.safe_fetch``).
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError

#: Höchstlänge einer Adresse
MAX_ADRESSE: Final = 300

EIGENES_NETZ: Final = "Die Adresse zeigt ins eigene Netz. Solche Hosts gibt nur der Betrieb frei."


def host_von(adresse: str) -> str:
    return (urlsplit(adresse).hostname or "").lower().rstrip(".")


@dataclass(frozen=True)
class Zielregeln:
    """Freigaben (Namen der Einstellungen) und Meldungen einer Anwendung."""

    hosts_einstellung: str
    http_einstellung: str
    ungueltig: str
    nur_https: str
    nicht_freigegeben: str
    eigenes_netz: str = EIGENES_NETZ

    def erlaubte_hosts(self) -> frozenset[str]:
        """Freigegebene Hosts (klein geschrieben); leer heißt: jeder öffentliche Host."""
        eintraege = getattr(settings, self.hosts_einstellung, ()) or ()
        return frozenset(str(host).strip().lower().rstrip(".") for host in eintraege if str(host).strip())

    def freigegebener_host(self, adresse: str) -> bool:
        return host_von(adresse) in self.erlaubte_hosts()

    def http_erlaubt(self, adresse: str) -> bool:
        """Darf ein Client ohne TLS verbinden? Nur zu freigegebenen Hosts und nur mit der ausdrücklichen Freigabe."""
        return bool(getattr(settings, self.http_einstellung, False)) and self.freigegebener_host(adresse)

    def adresse_pruefen(self, roh: str) -> str:
        """Adresse ohne abschließenden Schrägstrich; wirft ``ValidationError`` mit fester Meldung (für Formulare)."""
        adresse = (roh or "").strip().rstrip("/")
        try:
            teile = urlsplit(adresse)
        except ValueError:
            raise ValidationError(self.ungueltig) from None
        host = (teile.hostname or "").lower().rstrip(".")
        if (
            not host
            or teile.scheme not in ("http", "https")
            or len(adresse) > MAX_ADRESSE
            or teile.query
            or teile.fragment
            or teile.username
            or teile.password
        ):
            raise ValidationError(self.ungueltig)
        freigegeben = self.erlaubte_hosts()
        if freigegeben and host not in freigegeben:
            raise ValidationError(self.nicht_freigegeben)
        if teile.scheme != "https" and not self.http_erlaubt(adresse):
            raise ValidationError(self.nur_https)
        if freigegeben or _oeffentlich(host):
            return adresse
        raise ValidationError(self.eigenes_netz)


def _oeffentlich(host: str) -> bool:
    """Öffentliche IP-Adresse oder Name mit Punkt und echter Endung (kein ``localhost``, kein Dienstname)."""
    try:
        return ipaddress.ip_address(host.strip("[]")).is_global
    except ValueError:
        pass
    endung = host.rsplit(".", 1)[-1]
    return "." in host and not host.endswith(".localhost") and (endung.isalpha() or endung.startswith("xn--"))
