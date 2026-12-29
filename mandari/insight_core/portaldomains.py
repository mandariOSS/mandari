# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Eigene Domains der Kommunenportale zur Laufzeit (Epic #2040), z. B. ``ris.musterstadt.de``.

``karte`` ordnet jeder bestätigten Domain ihr Portal zu. Sie liegt im Speicher des Prozesses und wird höchstens alle
``KARTE_SEKUNDEN`` neu gelesen; ist die Datenbank gerade nicht erreichbar, gilt der letzte Stand weiter.

``PortalDomainMiddleware`` nimmt Anfragen an diese Domains an, ohne dass sie in ``ALLOWED_HOSTS`` stehen: Eingetragen
hat sie der Betrieb im Admin, und ihr DNS zeigt nachweislich hierher (``services/portaldomain_pruefung.py``). Danach
gilt dasselbe wie für ``PORTAL_HOSTS`` (``portal.PortalHostMiddleware``). Auf der Domain einer Kommune gibt es nur das
Bürgerportal: Work, Session, Admin, Anmeldung und Schnittstellen bleiben bei der Adresse der Installation.

``eigene``, ``basis`` und ``absolut`` bilden die öffentlichen Adressen der Seiten: auf der Domain der Kommune mit deren
Namen und ohne ``/k/<slug>/``, sonst mit ``SITE_URL``. ``gehoert_dazu`` begrenzt eine Domain auf ihre Kommune, auch
solange sie noch kein Zertifikat hat.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import urljoin, urlsplit

from django.conf import settings
from django.db import Error as DatabaseError
from django.db import transaction
from django.http import HttpRequest, HttpResponse, HttpResponseNotFound, HttpResponseRedirect
from django.http.request import split_domain_port
from django.shortcuts import redirect
from django.urls import reverse

from apps.common import prozessrolle

from .navigation import KOMMUNEN_SEITEN

logger = logging.getLogger(__name__)

KARTE_SEKUNDEN: Final = 30.0
#: Hier fragt der Webserver vor dem Ausstellen eines Zertifikats, ob die Domain dazugehört (``Caddyfile``,
#: ``on_demand_tls``). Nur im internen Netz erreichbar: Kein Weg im Caddyfile führt von außen hierher.
ZERTIFIKAT_PFAD: Final = "/_intern/portal-domain/"
#: Antwortet auf jeder eigenen Domain mit der Kennung ihres Eintrags; daran erkennt die Prüfung diese Installation
KENNUNG_PFAD: Final = "/.well-known/mandari-portal"
#: Außer dem Bürgerportal selbst (``prozessrolle.erlaubt``) nötig: Rückmeldungen, CSP-Meldungen, Angaben für Maschinen
_WEITERE_PFADE: Final = (
    "/feedback/",
    "/csp-report/",
    "/robots.txt",
    "/.well-known/ard.json",
    "/.well-known/ai-catalog",
)
_GESPERRTE_PFADE: Final = ("/metrics/",)


@dataclass(frozen=True)
class Domain:
    """Bestätigte Domain eines Kommunenportals."""

    kennung: str
    host: str
    body_id: str
    slug: str
    kommune: str
    #: Portal freigeschaltet? Sonst führt die Domain in das gemeinsame Bürgerportal
    aktiv: bool
    #: Erreichbare Hauptadresse des Portals; leer, solange keine Domain mit gültigem Zertifikat antwortet
    haupt: str

    @property
    def basis(self) -> str:
        return f"https://{self.haupt}" if self.haupt else ""


# ---------------------------------------------------------------------------
# Karte Host → Portal
# ---------------------------------------------------------------------------

#: (gelesen um, Karte); als Ganzes ersetzt, damit gleichzeitige Threads nie einen halben Stand sehen
_stand: tuple[float, dict[str, Domain]] | None = None


def _lesen() -> dict[str, Domain]:
    from .models_portal import PortalDomain

    zeilen = list(
        PortalDomain.objects.filter(bestaetigt_am__isnull=False, portal__body__slug__isnull=False)
        .exclude(portal__body__slug="")
        .select_related("portal__body")
    )
    haupt: dict[Any, str] = {}
    for zeile in zeilen:  # Hauptadresse zuerst (Meta.ordering); solange sie nicht antwortet, gilt die nächste
        if zeile.erreichbar_am is not None:
            haupt.setdefault(zeile.portal_id, zeile.host)
    return {
        zeile.host: Domain(
            kennung=str(zeile.pk),
            host=zeile.host,
            body_id=str(zeile.portal.body_id),
            slug=str(zeile.portal.body.slug),
            kommune=str(zeile.portal.body.get_display_name()),
            aktiv=zeile.portal.aktiv,
            haupt=haupt.get(zeile.portal_id, ""),
        )
        for zeile in zeilen
    }


def karte() -> dict[str, Domain]:
    global _stand
    stand = _stand
    if stand is not None and time.monotonic() - stand[0] < KARTE_SEKUNDEN:
        return stand[1]
    try:
        gelesen = _lesen()
    except DatabaseError:
        logger.warning("Eigene Domains nicht lesbar, der letzte Stand gilt weiter", exc_info=True)
        gelesen = stand[1] if stand is not None else {}
    _stand = (time.monotonic(), gelesen)
    return gelesen


def vergessen() -> None:
    """Karte nach dem Commit neu lesen: dieser Prozess sofort, die übrigen nach höchstens ``KARTE_SEKUNDEN``."""

    def verwerfen() -> None:
        global _stand
        _stand = None

    transaction.on_commit(verwerfen)


def domain_der_kommune(body_id: Any) -> Domain | None:
    """Erreichbare Hauptadresse des freigeschalteten Portals einer Kommune."""
    kennung = str(body_id)
    return next((d for d in karte().values() if d.body_id == kennung and d.aktiv and d.host == d.haupt), None)


# ---------------------------------------------------------------------------
# Öffentliche Adressen
# ---------------------------------------------------------------------------

_anfrage: ContextVar[Domain | None] = ContextVar("insight_portal_domain", default=None)


def eigene() -> Domain | None:
    """Domain der laufenden Anfrage, sofern das Portal unter ihr öffentlich erreichbar ist; sonst ``None``."""
    domain = _anfrage.get()
    return domain if domain is not None and domain.haupt else None


def auf_einer_domain() -> bool:
    """Geht die laufende Anfrage an die Domain einer Kommune, mit oder noch ohne Zertifikat?"""
    return _anfrage.get() is not None


def gehoert_dazu(body_id: Any) -> bool:
    """Zeigt der Host der laufenden Anfrage Seiten dieser Kommune? Die Domain einer Kommune nur deren eigene."""
    domain = _anfrage.get()
    return domain is None or str(body_id) == domain.body_id


@contextmanager
def anfrage_an(domain: Domain) -> Iterator[None]:
    marke = _anfrage.set(domain)
    try:
        yield
    finally:
        _anfrage.reset(marke)


def domain_der_seite(body_id: Any = None) -> Domain | None:
    """Domain, unter der eine Seite öffentlich liegt: die der Anfrage, sonst die ihrer Kommune ``body_id``."""
    return eigene() or (domain_der_kommune(body_id) if body_id else None)


def _installation() -> str:
    return str(getattr(settings, "SITE_URL", "") or "https://mandari.de").rstrip("/")


def basis() -> str:
    """Öffentliche Adresse ohne Schrägstrich am Ende: Domain der Kommune in deren Anfragen, sonst ``SITE_URL``."""
    domain = eigene()
    return domain.basis if domain is not None else _installation()


def basis_der_kommune(body_id: Any) -> str:
    """Wie ``basis``, aber außerhalb einer Anfrage (Mails, Meldungen an Suchmaschinen): nach der Kommune der Seite."""
    domain = domain_der_kommune(body_id) if body_id else None
    return domain.basis if domain is not None else _installation()


def _pfad(domain: Domain, pfad: str) -> str:
    """
    Pfad auf der Domain der Kommune: ``/insight/k/<slug>/`` und die Listen darunter fallen auf die kurzen Adressen
    zurück (``/insight/termine/``), denn dort gibt es nur diese eine Kommune.
    """
    einstieg = reverse("insight_core:insight:portal_entry", kwargs={"slug": domain.slug})
    if not pfad.startswith(einstieg):
        return pfad
    if pfad == einstieg:
        return reverse("insight_core:insight:portal_home")
    for kurz, lang in KOMMUNEN_SEITEN.items():
        if pfad == reverse(f"insight_core:insight:{lang}", kwargs={"slug": domain.slug}):
            return reverse(f"insight_core:insight:{kurz}")
    return pfad


def absolut(pfad: str, body_id: Any = None) -> str:
    """
    Öffentliche Adresse zu einem Pfad der Anwendung; eine schon vollständige Adresse bleibt, wie sie ist. Mit der
    Kommune der Seite (``body_id``) gilt deren Domain auch im gemeinsamen Bürgerportal.
    """
    domain = domain_der_seite(body_id)
    if domain is None:
        return urljoin(f"{_installation()}/", pfad)
    return urljoin(f"{domain.basis}/", _pfad(domain, pfad) if pfad.startswith("/") else pfad)


def kanonisch(adresse: str, body: Any) -> str:
    """
    Kanonische Adresse einer Seite im gemeinsamen Bürgerportal: Hat ihre Kommune eine eigene Domain, liegt das Original
    dort. Sonst bleibt ``adresse``.
    """
    domain = domain_der_kommune(body.pk) if body is not None and eigene() is None else None
    if domain is None or not adresse.startswith(f"{_installation()}/insight/"):
        return adresse
    teile = urlsplit(adresse)
    abfrage = f"?{teile.query}" if teile.query else ""
    return f"{domain.basis}{_pfad(domain, teile.path)}{abfrage}"


# ---------------------------------------------------------------------------
# Anfragen
# ---------------------------------------------------------------------------


def erlaubt(pfad: str) -> bool:
    """Beantwortet die Domain einer Kommune diese Adresse? Nur das Bürgerportal und was seine Seiten brauchen."""
    if pfad.startswith(_GESPERRTE_PFADE):
        return False
    return prozessrolle.erlaubt(pfad) or pfad.startswith(_WEITERE_PFADE)


def _zertifikat_erlaubt(request: HttpRequest) -> HttpResponse:
    """Antwort an den Webserver: 200, wenn mandari die Domain beantwortet, sonst 404 (kein Zertifikat)."""
    host = request.GET.get("domain", "").strip().lower().rstrip(".")
    if host in karte():
        return HttpResponse("ja", content_type="text/plain; charset=utf-8")
    return HttpResponseNotFound("unbekannt", content_type="text/plain; charset=utf-8")


def _domain_der_anfrage(request: HttpRequest) -> Domain | None:
    # Vor get_host(): Das lehnte die Domain ab, weil sie nicht in ALLOWED_HOSTS steht
    host, _port = split_domain_port(request._get_raw_host().lower())  # type: ignore[attr-defined]
    if not host or host in settings.ALLOWED_HOSTS:
        return None
    return karte().get(host.rstrip("."))


class PortalDomainMiddleware:
    """
    Anfragen an eigene Domains von Kommunenportalen annehmen und der Kommune zuordnen.

    Steht vor ``SecurityMiddleware``, der ersten, die ``request.get_host()`` aufruft. Weitere Domains eines Portals
    leiten auf seine Hauptadresse, ein nicht freigeschaltetes Portal auf den Einstieg im gemeinsamen Bürgerportal.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        domain = _domain_der_anfrage(request)
        if domain is None:
            if request.path_info == ZERTIFIKAT_PFAD:
                return _zertifikat_erlaubt(request)
            return self.get_response(request)
        if request.path_info == KENNUNG_PFAD:
            return HttpResponse(domain.kennung, content_type="text/plain; charset=utf-8")
        ziel = _weiterleitung(request, domain)
        if ziel is not None:
            return ziel
        roh = request._get_raw_host()  # type: ignore[attr-defined]
        request.get_host = lambda: roh  # type: ignore[method-assign]
        request.insight_portal_domain = domain  # type: ignore[attr-defined]
        with anfrage_an(domain):
            antwort = self.get_response(request)
        if "Strict-Transport-Security" in antwort:
            # Nur für diesen Namen: Über weitere Namen darunter entscheidet die Kommune
            antwort["Strict-Transport-Security"] = f"max-age={settings.SECURE_HSTS_SECONDS}"
        return antwort


def _im_gemeinsamen_portal(request: HttpRequest, domain: Domain) -> str:
    """
    Pfad derselben Seite im gemeinsamen Bürgerportal, etwa für die Links schon verschickter Mails. Startseite und Listen
    heißen dort ``/insight/k/<slug>/…`` (Gegenstück zu ``_pfad``); was es dort nicht gibt, führt zum Einstieg der Kommune.
    """
    pfad = request.path_info
    if pfad in ("/", reverse("insight_core:insight:portal_home")) or not erlaubt(pfad):
        return reverse("insight_core:insight:portal_entry", kwargs={"slug": domain.slug})
    ziel, trenner, abfrage = request.get_full_path().partition("?")
    for kurz, lang in KOMMUNEN_SEITEN.items():
        if pfad == reverse(f"insight_core:insight:{kurz}"):
            ziel = reverse(f"insight_core:insight:{lang}", kwargs={"slug": domain.slug})
    return ziel + trenner + abfrage


def _weiterleitung(request: HttpRequest, domain: Domain) -> HttpResponse | None:
    if request.method not in ("GET", "HEAD"):
        return None
    if not domain.aktiv:
        return redirect(_installation() + _im_gemeinsamen_portal(request, domain))
    if domain.haupt and domain.haupt != domain.host:
        # Nicht merken: Wechselt die Kommune ihre Hauptadresse, liefe eine gemerkte Weiterleitung sonst im Kreis
        antwort = HttpResponseRedirect(domain.basis + request.get_full_path())
        antwort["Cache-Control"] = "no-store"
        return antwort
    if request.path_info.startswith("/accounts/"):
        # Konten gelten je Adresse (Cookies, Passkeys); angemeldet wird nur bei der Installation
        return redirect(_installation() + request.get_full_path())
    return None
