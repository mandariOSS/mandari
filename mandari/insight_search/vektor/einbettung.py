# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einbettungen über eine OpenAI-kompatible Schnittstelle (``POST …/v1/embeddings``), Issue #1694.

Zwei Dienste, ein Modell (``VEKTOR_MODELL``, Standard bge-m3):

* **lokal** (``VEKTOR_LOKAL_URL``): ein Dienst im eigenen Betrieb, etwa text-embeddings-inference im Profil ``vektor``
  von ``docker-compose.yml``. Nur er bettet **Anfragen** ein (``anfrage_vektor``): In einer Anfrage ruft mandari keinen
  externen Dienst auf, und was jemand sucht, verlässt den Betrieb nicht. Er bettet auch alles ein, was nicht
  öffentlich ist (Spur „Suche in Work“, #1698).
* **anbieter** (``VEKTOR_DOKUMENTE=anbieter``): der KI-Anbieter der Plattform aus den KI-Einstellungen
  (``apps.common.ki_anbieter.endpunkt_der_einstellungen``: Schlüssel gespeichert, Host in ``KI_ERLAUBTE_HOSTS``, mit
  denselben Prüfungen wie jeder Aufruf), mit ``VEKTOR_ANBIETER_MODELL``. Der Schalter ist die Einstellung selbst: Die
  Schalter „KI in Work“ und „KI im Bürgerportal“ gelten den Funktionen für Menschen (Assistent, Zusammenfassungen) und
  bleiben davon unberührt. Nur für **öffentliche** Dokumente des RIS, etwa für die Erstbefüllung: Bei rund
  einer Milliarde Token ist ein Anbieter mit Grafikkarten Stunden statt Wochen schneller als ein Prozessor.

Beide liefern Vektoren desselben Modells; jeder Vektor wird auf Länge 1 normiert. Wer andere Dienste oder Modelle
braucht (Spur #1698), nutzt ``Einbettungsdienst`` mit eigener Adresse.
"""

from __future__ import annotations

import hashlib
import logging
import math
import random
import struct
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Final

import httpx
from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

#: Texte je Anfrage an den Dienst
STAPEL: Final = 32
#: Wartezeit einer Suchanfrage auf ihren Vektor; danach sucht die Seite nur nach Wörtern
ANFRAGE_TIMEOUT: Final = 1.5
#: Vektoren von Suchanfragen im Cache (Sekunden), als float16 (2 KB bei 1024 Dimensionen)
ANFRAGE_CACHE: Final = 24 * 3600
#: Nach einem Fehler des lokalen Dienstes so lange (Sekunden) gar nicht erst fragen: Jede Suche wartete sonst
ANFRAGE_PAUSE: Final = 60
#: Erste und längste Wartezeit (Sekunden) vor dem nächsten Versuch eines Stapels (``versuche`` > 1)
WARTE_ANFANG: Final = 2.0
WARTE_HOECHSTENS: Final = 60.0
_GESTOERT: Final = "vektor-anfrage:gestoert"


class EinbettungNichtVerfuegbarError(Exception):
    """Dienst nicht erreichbar, überlastet oder nicht eingerichtet: später erneut versuchen."""

    def __init__(self, meldung: str, *, nach: float | None = None) -> None:
        super().__init__(meldung)
        #: Wartezeit in Sekunden, die der Dienst selbst nennt (``Retry-After``), sonst ``None``
        self.nach = nach


class EinbettungAbgelehntError(Exception):
    """Der Dienst lehnt die Anfrage ab (Modell, Schlüssel, Eingabe): ohne Änderung bringt eine Wiederholung nichts."""


@dataclass(frozen=True)
class Einbettungsdienst:
    """Ein OpenAI-kompatibler Endpunkt für Einbettungen. ``repr`` nennt den Schlüssel nie."""

    name: str
    base_url: str
    modell: str
    api_key: str = field(default="", repr=False)
    timeout: float = 120.0
    #: Versuche je Stapel, wenn der Dienst überlastet oder nicht erreichbar ist (HTTP 429, 5xx, Netz). 1 = sofort
    #: aufgeben: Anfragen warten nicht, das Abonnement stellt später erneut zu. Mehr nur für Läufe über den Bestand,
    #: die sonst am ersten 429 eines Anbieters mit Ratengrenze abbrächen.
    versuche: int = 1

    @property
    def url(self) -> str:
        return self.base_url.rstrip("/") + "/embeddings"

    def einbetten(self, texte: Sequence[str], *, timeout: float | None = None) -> list[list[float]]:
        """Vektoren zu ``texte`` in derselben Reihenfolge, normiert; in Stapeln zu ``STAPEL``."""
        ergebnis: list[list[float]] = []
        for start in range(0, len(texte), STAPEL):
            ergebnis.extend(self._mit_wiederholung(list(texte[start : start + STAPEL]), timeout or self.timeout))
        return ergebnis

    def _mit_wiederholung(self, texte: list[str], timeout: float) -> list[list[float]]:
        """Ein Stapel; bei Überlastung bis zu ``versuche`` Mal, nach ``Retry-After`` oder mit wachsender Wartezeit.

        Abgelehnte Anfragen werden nie wiederholt.
        """
        warte = WARTE_ANFANG
        versuch = 1
        while True:
            try:
                return self._stapel(texte, timeout)
            except EinbettungNichtVerfuegbarError as fehler:
                if versuch >= self.versuche:
                    raise
                pause = fehler.nach if fehler.nach is not None else warte
                logger.info("Vektorsuche: %s, Versuch %d von %d in %.0f s", fehler, versuch + 1, self.versuche, pause)
                # Zufall verteilt die Stränge eines Laufs, damit sie nicht im selben Takt wiederkommen
                time.sleep(min(pause * (1 + random.random()), WARTE_HOECHSTENS))  # noqa: S311 – Wartezeit, kein Geheimnis
                warte = min(warte * 2, WARTE_HOECHSTENS)
                versuch += 1

    def _stapel(self, texte: list[str], timeout: float) -> list[list[float]]:
        kopf = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        try:
            antwort = httpx.post(
                self.url,
                json={"model": self.modell, "input": texte, "encoding_format": "float"},
                headers=kopf,
                timeout=timeout,
            )
        except httpx.HTTPError as fehler:
            raise EinbettungNichtVerfuegbarError(f"{self.name}: {type(fehler).__name__}") from fehler
        if antwort.status_code == 429 or antwort.status_code >= 500:
            raise EinbettungNichtVerfuegbarError(f"{self.name}: HTTP {antwort.status_code}", nach=_retry_after(antwort))
        if antwort.status_code >= 400:
            # Nur der Status: Die Meldung kann Teile der Eingabe wiederholen
            raise EinbettungAbgelehntError(f"{self.name}: HTTP {antwort.status_code}")
        try:
            daten = sorted(antwort.json()["data"], key=lambda eintrag: int(eintrag.get("index", 0)))
            vektoren = [[float(wert) for wert in eintrag["embedding"]] for eintrag in daten]
        except (ValueError, KeyError, TypeError) as fehler:
            raise EinbettungAbgelehntError(f"{self.name}: Antwort ohne Vektoren") from fehler
        if len(vektoren) != len(texte):
            raise EinbettungAbgelehntError(f"{self.name}: {len(vektoren)} Vektoren für {len(texte)} Texte")
        erwartet = int(settings.VEKTOR_DIMENSIONEN)
        if any(len(vektor) != erwartet for vektor in vektoren):
            raise EinbettungAbgelehntError(f"{self.name}: Vektoren ohne {erwartet} Dimensionen (VEKTOR_DIMENSIONEN)")
        return [normiert(vektor) for vektor in vektoren]


def _retry_after(antwort: Any) -> float | None:
    """Sekunden aus ``Retry-After`` (Hetzner nennt bei 429 meist 1), begrenzt; ein Datum oder nichts: ``None``."""
    wert = str(getattr(antwort, "headers", {}).get("retry-after", "")).strip()
    try:
        sekunden = float(wert)
    except ValueError:
        return None
    return min(max(sekunden, 0.0), WARTE_HOECHSTENS) if math.isfinite(sekunden) else None


def normiert(vektor: Sequence[float]) -> list[float]:
    laenge = math.sqrt(sum(wert * wert for wert in vektor))
    return [wert / laenge for wert in vektor] if laenge else list(vektor)


def lokaler_dienst() -> Einbettungsdienst | None:
    """Der Dienst im eigenen Betrieb (``VEKTOR_LOKAL_URL``), sonst ``None``."""
    url = str(settings.VEKTOR_LOKAL_URL or "").strip()
    if not url:
        return None
    return Einbettungsdienst(name="lokal", base_url=url, modell=str(settings.VEKTOR_LOKAL_MODELL))


def anbieter_dienst() -> Einbettungsdienst | None:
    """Der KI-Anbieter der KI-Einstellungen mit dem Einbettungsmodell, sonst ``None`` (nur öffentliche Daten)."""
    from apps.common.ki_anbieter import endpunkt_der_einstellungen

    endpunkt = endpunkt_der_einstellungen()
    if isinstance(endpunkt, str):
        logger.warning("Vektorsuche: KI-Anbieter für Dokumente nicht nutzbar: %s", endpunkt)
        return None
    return Einbettungsdienst(
        name=f"anbieter ({endpunkt.host})",
        base_url=endpunkt.base_url,
        modell=str(settings.VEKTOR_ANBIETER_MODELL),
        api_key=endpunkt.api_key,
    )


def dienst_fuer_dokumente() -> Einbettungsdienst | None:
    """Dienst für öffentliche Dokumente des RIS nach ``VEKTOR_DOKUMENTE``."""
    return anbieter_dienst() if settings.VEKTOR_DOKUMENTE == "anbieter" else lokaler_dienst()


def anfrage_vektor(text: str) -> list[float] | None:
    """
    Vektor einer Suchanfrage über den lokalen Dienst, eine Woche im Cache; ``None``, wenn das nicht geht.

    Der Cache-Schlüssel ist eine Prüfsumme aus Modell und Anfrage, nicht die Anfrage selbst.
    """
    text = " ".join(str(text or "").split())[:2000]
    dienst = lokaler_dienst()
    if not text or dienst is None:
        return None
    schluessel = "vektor-anfrage:" + hashlib.sha256(f"{settings.VEKTOR_MODELL}\x00{text}".encode()).hexdigest()
    gemerkt: Any = cache.get(schluessel)
    dimensionen = int(settings.VEKTOR_DIMENSIONEN)
    if isinstance(gemerkt, bytes) and len(gemerkt) == 2 * dimensionen:
        return [float(wert) for wert in struct.unpack(f"<{dimensionen}e", gemerkt)]
    if cache.get(_GESTOERT):
        return None
    try:
        vektor = dienst.einbetten([text], timeout=ANFRAGE_TIMEOUT)[0]
    except (EinbettungNichtVerfuegbarError, EinbettungAbgelehntError) as fehler:
        logger.warning("Suche nach Bedeutung ohne Anfragevektor, %s s Pause: %s", ANFRAGE_PAUSE, fehler)
        cache.set(_GESTOERT, True, ANFRAGE_PAUSE)
        return None
    cache.set(schluessel, struct.pack(f"<{len(vektor)}e", *vektor), ANFRAGE_CACHE)
    return vektor
