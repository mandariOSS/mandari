# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Bürgerportal je Körperschaft (Issue #317, Teil A).

Jede gelistete Kommune hat einen eigenen Einstieg unter ``/insight/k/<slug>/`` – mit eigenem
Namen, Logo und optional einer Akzentfarbe. Die Kommunenauswahl ist dort auf diese Körperschaft
festgelegt; alle Links innerhalb des Portals bleiben in diesem Kontext, weil der Einstieg ihn in
der Sitzung des Browsers festhält (``PORTAL_SESSION_KEY``). „Alle Kommunen“ bzw. die Auswahl einer
anderen Kommune verlassen den Kontext wieder.

Die Listen je Kommune (``/insight/k/<slug>/vorgaenge/`` usw., Issue #939) zeigen denselben Kontext, halten ihn aber
nicht in der Sitzung fest (``betrachten``): Suchmaschinen schicken kein Cookie zurück, jeder Aufruf legte sonst eine
Sitzung an. Links aus einem solchen Kontext führen über den Einstieg (``PortalContext.url``), der ihn beim Klick
festhält.

Eigene Domains gebuchter Portale stehen im Admin (Epic #2040, ``insight_core/portaldomains.py``). Daneben ordnet
``settings.PORTAL_HOSTS`` einem Hostnamen fest eine Körperschaft zu. Die
Middleware wertet den Host-Header nur über ``request.get_host()`` aus (Prüfung gegen
``ALLOWED_HOSTS``) und nur für Hosts, die zusätzlich ausdrücklich in ``ALLOWED_HOSTS`` stehen – ein
beliebiger Host-Header wählt nie ein Portal. Auf einem solchen Host lässt sich der Kontext nicht
verlassen.

Hat die Kommune ein eigenes Portal gebucht (Epic #2040), trägt der Kontext dessen Erscheinungsbild und Links
(``PortalContext.gestaltung``, ``insight_core/kommunenportal.py``).

Der Slug ist der Slug der Kommune im Bürgerportal; für Session-Mandanten funktioniert auch ihr
Mandanten-Slug (die Kommune ihrer eigenen OParl-Quelle).

Sicherheit: Einstiege zeigen nur gelistete, nicht gelöschte Kommunen und damit dieselben
öffentlichen Daten wie das gemeinsame Portal. Weiterleitungen gehen nur auf geprüfte, relative
Pfade des Portals, nie auf Parameter.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from django.conf import settings
from django.core import checks
from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseNotFound, HttpResponseRedirect
from django.http.request import split_domain_port, validate_host
from django.urls import Resolver404, resolve, reverse
from django.utils.html import format_html

from insight_core import kommunenportal, portaldomains
from insight_core.farbskala import skala
from insight_core.navigation import KOMMUNEN_SEITEN

if TYPE_CHECKING:
    from collections.abc import Callable

    from insight_core.kommunenportal import Portalgestaltung
    from insight_core.models import OParlBody
    from insight_core.publication import BodyState

#: Session-Schlüssel des Portal-Kontexts: {"body": <uuid>, "slug": <einstiegs-slug>}
PORTAL_SESSION_KEY = "insight_portal"
#: Branding aus dem Session-Mandanten (Logo, Primärfarbe) wird so lange zwischengespeichert
BRANDING_CACHE_SECONDS = 300
#: Zahlen zu Anträgen aus mandari Session (Issue #1769)
ANTRAGSZAHLEN_CACHE_SECONDS = 900
COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}")
DEEP_LINK_RE = re.compile(r"[a-z0-9][a-z0-9/-]*")
#: Seiten, auf die ein Einstieg mit Pfad (``/insight/k/<slug>/termine/``) weiterleiten darf
DEEP_LINK_NAMES = frozenset(
    {
        "portal_home",
        "meeting_list",
        "meeting_calendar",
        "meeting_year_plan",
        "meeting_detail",
        "paper_list",
        "paper_detail",
        "organization_list",
        "organization_detail",
        "person_list",
        "person_detail",
        "decision_list",
        "decision_tracking",
        "decision_detail",
        "question_portal",
        "question_detail",
        "file_list",
        "search",
        "map",
        "neighborhood",
        "saved",
        "notifications",
        "chat",
    }
)
_UNSET = object()


@dataclass(frozen=True)
class PortalContext:
    """Aktiver Portal-Kontext einer Anfrage (Template-Variable ``insight_portal``)."""

    body: OParlBody
    via_host: bool
    slug: str
    name: str
    logo_url: str | None
    accent_color: str | None
    #: ``src`` (und bei einem Kommunen-Logo ``srcset``/``width``/``height``) für ``<img {{ … }}>``
    logo_attrs: str = ""
    #: Nur für diese Anfrage, nicht in der Sitzung (Listen je Kommune ohne Einstieg, ``betrachten``)
    nur_anfrage: bool = False
    #: Erscheinungsbild des gebuchten Portals (Epic #2040); ``None`` für Kommunen ohne eigenes Portal
    gestaltung: Portalgestaltung | None = None
    #: Anfrage an die eigene Domain der Kommune? Dort gibt es keine Anmeldung, Konten gelten bei der Installation
    eigene_domain: bool = False

    @property
    def titel(self) -> str:
        """Name des Portals im Kopf und als Name der Website; ohne eigenen Namen der der Kommune."""
        return self.gestaltung.titel if self.gestaltung is not None else self.name

    @property
    def zeile(self) -> str:
        """Zeile unter dem Namen des Portals; neben einem Logo mit dem Namen der Kommune entfällt sie."""
        return self.gestaltung.kopf_zeile if self.gestaltung is not None else "Bürgerportal"

    @property
    def kopf_titel(self) -> str:
        """Name des Portals neben dem Logo."""
        return self.gestaltung.kopf_titel if self.gestaltung is not None else self.name

    @property
    def kopf_oben(self) -> bool:
        """Kopfleiste oben statt Seitenleiste (Aufbau des gebuchten Portals)."""
        return self.gestaltung is not None and self.gestaltung.kopf_oben

    @property
    def immer_hell(self) -> bool:
        """Hat die Kommune den dunklen Modus abgeschaltet?"""
        return self.gestaltung is not None and not self.gestaltung.dunkler_modus

    @property
    def vorschau(self) -> bool:
        """Zeigt die Anfrage ein noch nicht freigeschaltetes Portal?"""
        return self.gestaltung is not None and not self.gestaltung.aktiv

    @property
    def home_url(self) -> str:
        if self.via_host:
            return reverse("insight_core:insight:portal_home")
        return reverse("insight_core:insight:portal_entry", kwargs={"slug": self.slug})

    def url(self, name: str) -> str:
        """
        Ziel der Portalseite ``name`` (URL-Name ohne Namensraum) in diesem Kontext.

        Listen und Suche mit eigener Adresse je Kommune führen dorthin (``/insight/k/<slug>/vorgaenge/``, Issue #939). Hält
        die Sitzung den Kontext nicht (``nur_anfrage``), führen die übrigen Seiten über den Einstieg mit Pfad
        (``/insight/k/<slug>/karte/``), der ihn beim Klick festhält – sonst landete der Klick ohne Sitzung bei der
        Kommunenauswahl. Auf einem Portal-Host bleibt alles bei den gewohnten Adressen.
        """
        ziel = reverse(f"insight_core:insight:{name}")
        if self.via_host or not self.slug:
            return ziel
        seite = KOMMUNEN_SEITEN.get(name)
        if seite is not None:
            return reverse(f"insight_core:insight:{seite}", kwargs={"slug": self.slug})
        if self.ueber_einstieg(name):
            rest = ziel.removeprefix(reverse("insight_core:insight:portal_home"))
            return reverse("insight_core:insight:portal_entry_path", kwargs={"slug": self.slug, "rest": rest})
        return ziel

    def ueber_einstieg(self, name: str) -> bool:
        """
        Führt ``url(name)`` über den Einstieg mit Pfad (``/insight/k/<slug>/karte/``)?

        Der Einstieg hält den Kontext in der Sitzung fest (``enter``): Links dorthin tragen ``rel="nofollow"``, damit
        Suchmaschinen sie nicht aufrufen und dabei Sitzungen anlegen (``rel``). Die Listen je Kommune bleiben ``follow``.
        """
        return (
            self.nur_anfrage
            and not self.via_host
            and bool(self.slug)
            and name not in KOMMUNEN_SEITEN
            and name in DEEP_LINK_NAMES
            and name != "portal_home"
        )

    def rel(self, name: str) -> str:
        """``rel`` des Links auf ``url(name)``: ``nofollow`` über den Einstieg, sonst leer."""
        return "nofollow" if self.ueber_einstieg(name) else ""

    @property
    def can_leave(self) -> bool:
        """Den Kontext verlassen (zur gemeinsamen Auswahl) geht nur beim Einstieg über den Pfad."""
        return not self.via_host

    @property
    def accent_scale(self) -> tuple[tuple[int, str], ...]:
        """Kennfarbe als Skala 50–950 für die CSS-Variablen ``--primary-*`` (Issue #783); leer ohne Akzentfarbe."""
        return skala(self.accent_color) if self.accent_color else ()


# ---------------------------------------------------------------------------
# Auflösung
# ---------------------------------------------------------------------------


def resolve_body(slug: str) -> OParlBody | None:
    """
    Gelistete Kommune zum Einstiegs-Slug: Slug der Kommune, sonst Mandanten-Slug in Session.

    Die Zuordnung Slug → Kommune wird kurz zwischengespeichert; ob die Kommune gelistet ist, prüft
    jeder Aufruf neu (eine Abfrage).
    """
    from hub.ris import selectors as ris_selectors

    schluessel = _slug_cache_key(slug)
    bekannt = cache.get(schluessel)
    if bekannt:
        body = ris_selectors.listed_body_by_id(bekannt)
        if body is not None:
            return body
    body = _find_body(slug)
    if body is not None:
        cache.set(schluessel, str(body.pk), BRANDING_CACHE_SECONDS)
    return body


def _slug_cache_key(slug: str) -> str:
    return f"insight_portal_slug:{slug}"


def forget_slugs(*slugs: str | None) -> None:
    """
    Zwischengespeicherte Zuordnung Slug → Kommune nach dem Commit verwerfen (Issue #373).

    Aufrufen, wenn sich der Slug einer Kommune ändert – mit altem und neuem Slug. Sonst führt der alte
    Slug bis zu ``BRANDING_CACHE_SECONDS`` weiter auf die Kommune.
    """
    keys = sorted({_slug_cache_key(slug) for slug in slugs if slug})
    if keys:
        transaction.on_commit(lambda: cache.delete_many(keys))


def _find_body(slug: str) -> OParlBody | None:
    from hub.ris import selectors as ris_selectors

    body = ris_selectors.listed_body_by_slug(slug)
    if body is not None:
        return body
    from apps.session.models import SessionTenant

    # Vorübergehend abgeschaltet oder Archiv (Issue #618): Einstieg bleibt, die Seiten zeigen den Hinweis
    tenant = (
        SessionTenant.objects.filter(slug=slug, is_active=True)
        .filter(Q(insight_publish=True) | Q(insight_end_mode__in=SessionTenant.PORTAL_END_KEEPS_ENTRY))
        .first()
    )
    if tenant is None:
        return None
    return tenant_body(tenant)


def tenant_body(tenant: Any) -> OParlBody | None:
    """Gelistete Kommune hinter einem Session-Mandanten: eigene OParl-Quelle, sonst die verknüpfte Kommune."""
    from apps.session.services.insight_service import session_sources
    from hub.ris import selectors as ris_selectors

    body = ris_selectors.bodies_of_sources(session_sources(tenant)).listed().order_by("created_at").first()
    if body is None and tenant.oparl_body_id:
        body = ris_selectors.listed_body_by_id(tenant.oparl_body_id)
    return body


def tenant_slug_conflict(slug: str, body_pk: Any) -> Any | None:
    """
    Session-Mandant, dessen Einstieg ``/insight/k/<slug>/`` verdeckt würde, trüge die Kommune ``body_pk``
    diesen Slug – ``_find_body`` sucht zuerst die Kommune. Kein Konflikt, wenn der Mandant ohnehin auf
    diese Kommune führt. Gemeinsame Prüfung für Admin und ``set_body_slugs`` (Issue #373).
    """
    from apps.session.models import SessionTenant

    tenant = SessionTenant.objects.filter(slug=slug).first()
    if tenant is None:
        return None
    body = tenant_body(tenant)
    if body is not None and body.pk == body_pk:
        return None
    return tenant


def withdrawn_state(slug: str) -> BodyState | None:
    """
    Stand „dauerhaft zurückgenommen“ zum Einstiegs-Slug (Issue #618), sonst ``None``.

    Zurückgenommene Kommunen sind nicht mehr gelistet; ihr Einstieg antwortet mit 410 statt 404.
    """
    from hub.ris import selectors as ris_selectors

    from .publication import body_state, states

    if not states():
        return None
    body_ids: list[Any] = list(ris_selectors.body_ids_by_slug([slug]).values())
    from apps.session.models import SessionTenant
    from apps.session.services.insight_service import session_sources

    tenant = SessionTenant.objects.filter(slug=slug).first()
    if tenant is not None:
        body_ids += list(ris_selectors.bodies_of_sources(session_sources(tenant)).values_list("id", flat=True))
    for body_id in body_ids:
        state = body_state(body_id)
        if state is not None and state.withdrawn:
            return state
    return None


def host_slug(request: HttpRequest) -> str | None:
    """
    Portal-Slug zum Host der Anfrage: Domain eines Kommunenportals (``portaldomains``) oder ein ausdrücklich zugelassener
    Host aus ``PORTAL_HOSTS`` (ALLOWED_HOSTS).
    """
    domain = getattr(request, "insight_portal_domain", None)
    if domain is not None:
        return str(domain.slug)
    hosts: dict[str, str] = getattr(settings, "PORTAL_HOSTS", {}) or {}
    if not hosts:
        return None
    domain, _port = split_domain_port(request.get_host())  # get_host() prüft gegen ALLOWED_HOSTS
    slug = hosts.get(domain)
    if not slug or not validate_host(domain, settings.ALLOWED_HOSTS):
        return None
    return slug


def get_portal(request: HttpRequest) -> PortalContext | None:
    """Portal-Kontext der Anfrage (einmal je Anfrage ermittelt); ``None`` im gemeinsamen Portal."""
    cached = getattr(request, "_insight_portal", _UNSET)
    if cached is not _UNSET:
        return cast("PortalContext | None", cached)
    portal = _resolve(request)
    request._insight_portal = portal  # type: ignore[attr-defined]
    return portal


def bedeutung_der_vorschau(request: HttpRequest, body_id: Any) -> bool | None:
    """
    Schalter „Suche nach Bedeutung“ eines noch nicht freigeschalteten Portals, das die Anfrage in der Vorschau zeigt,
    für seine Kommune ``body_id``; sonst ``None``: Es entscheiden die Schalter (``insight_search.vektor.suche.aktiv``).
    """
    portal = get_portal(request)
    if portal is None or portal.gestaltung is None or not portal.vorschau or str(portal.body.pk) != str(body_id):
        return None
    return portal.gestaltung.suche_bedeutung


def _resolve(request: HttpRequest) -> PortalContext | None:
    from hub.ris import selectors as ris_selectors

    slug = getattr(request, "insight_portal_host_slug", None)
    if slug:
        body = getattr(request, "insight_portal_host_body", None) or resolve_body(slug)
        return build_context(body, via_host=True, slug=slug, request=request) if body is not None else None
    session = getattr(request, "session", None)
    state = session.get(PORTAL_SESSION_KEY) if session is not None else None
    if not isinstance(state, dict) or not state.get("body"):
        return None
    body = ris_selectors.listed_body_by_id(state["body"])
    if body is None:
        # Kommune nicht mehr gelistet (z. B. Mandant deaktiviert): zurück ins gemeinsame Portal
        leave(request)
        return None
    return build_context(body, via_host=False, slug=str(state.get("slug") or body.slug or ""), request=request)


def build_context(
    body: OParlBody, *, via_host: bool, slug: str, nur_anfrage: bool = False, request: HttpRequest | None = None
) -> PortalContext:
    fallback = tenant_branding(body)
    vorschau = request is not None and kommunenportal.in_vorschau(request, body)
    gestaltung = kommunenportal.fuer_anfrage(body, vorschau=vorschau)
    logo_url = body.logo.url if body.logo else fallback.get("logo_url")
    logo_attrs = body.logo_img_attrs if body.logo else (format_html('src="{}"', logo_url) if logo_url else "")
    accent = body.accent_color if body.accent_color and COLOR_RE.fullmatch(body.accent_color) else None
    if gestaltung is not None:
        accent = gestaltung.farbe or accent
        if gestaltung.logo_url:
            logo_url = gestaltung.logo_url
            logo_attrs = format_html('src="{}"', logo_url)
    return PortalContext(
        body=body,
        via_host=via_host,
        slug=slug or str(body.slug or ""),
        name=str(cast(Any, body).get_display_name()),
        logo_url=logo_url,
        accent_color=accent or fallback.get("accent_color"),
        logo_attrs=logo_attrs,
        nur_anfrage=nur_anfrage,
        gestaltung=gestaltung,
        eigene_domain=getattr(request, "insight_portal_domain", None) is not None,
    )


def tenant_branding(body: OParlBody) -> dict[str, str | None]:
    """Logo und Primärfarbe des Session-Mandanten hinter der Kommune (zwischengespeichert)."""

    def laden() -> dict[str, str | None]:
        tenant = _tenant_for_body(body)
        if tenant is None:
            return {"logo_url": None, "accent_color": None}
        farbe = tenant.primary_color if COLOR_RE.fullmatch(tenant.primary_color or "") else None
        return {"logo_url": tenant.logo.url if tenant.logo else None, "accent_color": farbe}

    wert = cache.get_or_set(f"insight_portal_branding:{body.pk}", laden, BRANDING_CACHE_SECONDS)
    return cast("dict[str, str | None]", wert or {})


def _tenant_for_body(body: OParlBody) -> Any:
    from apps.session.models import SessionTenant

    tenant = SessionTenant.objects.filter(oparl_body=body, is_active=True).first()
    if tenant is not None:
        return tenant
    config = body.source.sync_config if isinstance(body.source.sync_config, dict) else {}
    slug = config.get("session_tenant")
    if not slug:
        return None
    return SessionTenant.objects.filter(slug=slug, is_active=True).first()


def antragszahlen_quelle(body: OParlBody) -> str:
    """
    Woher „Anfragen in Zahlen“ dieser Kommune kommt (Issue #1769): ``verwaltung`` (mandari Session), ``ris`` (aus dem
    Ratsinformationssystem abgeleitet) oder leer: keine Seite. Veröffentlicht die Verwaltung ihre Sitzungen mit mandari
    Session, entscheidet allein ihr Schalter; er gilt sofort, deshalb ohne Zwischenspeicher.
    """
    from .services.anfragenzahlen import RIS, VERWALTUNG

    tenant = _tenant_for_body(body)
    if tenant is None:
        return RIS
    if tenant.insight_publish:
        return VERWALTUNG if tenant.processing_statistics_publish else ""
    # Daten aus der eigenen Schnittstelle des Mandanten, deren Veröffentlichung er beendet hat (auch als Archiv)
    config = body.source.sync_config if isinstance(body.source.sync_config, dict) else {}
    return "" if config.get("session_tenant") else RIS


def antragszahlen(body: OParlBody, jahr: int) -> dict[str, Any]:
    """Zahlen der Verwaltung für ein Jahr (``insight_service.antragszahlen_fuer_portal``), kurz zwischengespeichert."""
    from apps.session.services.insight_service import antragszahlen_fuer_portal

    tenant = _tenant_for_body(body)
    schluessel = f"insight_antragszahlen:1:{tenant.pk}:{tenant.processing_feedback}:{jahr}"
    werte = cache.get_or_set(schluessel, lambda: antragszahlen_fuer_portal(tenant, jahr), ANTRAGSZAHLEN_CACHE_SECONDS)
    return cast("dict[str, Any]", werte)


# ---------------------------------------------------------------------------
# Kontext betreten und verlassen, Weiterleitung
# ---------------------------------------------------------------------------


def enter(request: HttpRequest, body: OParlBody, slug: str) -> PortalContext:
    """Einstieg über den Pfad: Kontext in der Sitzung festhalten und die Kommune wählen."""
    zustand = {"body": str(body.pk), "slug": slug}
    # Nur bei Änderung schreiben: Ein wiederholter Aufruf des Einstiegs speichert die Sitzung nicht neu
    if request.session.get(PORTAL_SESSION_KEY) != zustand:
        request.session[PORTAL_SESSION_KEY] = zustand
    if request.session.get("active_body_id") != str(body.pk):
        request.session["active_body_id"] = str(body.pk)
    portal = build_context(body, via_host=False, slug=slug, request=request)
    request._insight_portal = portal  # type: ignore[attr-defined]
    return portal


def betrachten(request: HttpRequest, body: OParlBody, slug: str) -> PortalContext:
    """
    Kontext einer Liste je Kommune (``/insight/k/<slug>/vorgaenge/``, Issue #939) – ohne in die Sitzung zu schreiben.

    Suchmaschinen schicken kein Cookie zurück: Schriebe die Liste den Kontext fest wie ``enter``, entstünde bei jedem
    ihrer Aufrufe eine neue Sitzung in der Datenbank. Hält die Sitzung schon den Kontext dieser Kommune (Klick von
    der Stadtseite), gilt er weiter; sonst gilt er nur für diese Anfrage (``nur_anfrage``). Auf einem Portal-Host
    bleibt dessen Kontext (der View prüft vorher, dass die Kommune dazu passt).
    """
    vorhanden = get_portal(request)
    if vorhanden is not None and (vorhanden.via_host or vorhanden.body.pk == body.pk):
        return vorhanden
    portal = build_context(body, via_host=False, slug=slug, nur_anfrage=True, request=request)
    request._insight_portal = portal  # type: ignore[attr-defined]
    return portal


def leave(request: HttpRequest) -> None:
    """Pfad-Kontext verlassen (gemeinsames Portal); auf einem Portal-Host wirkungslos."""
    session = getattr(request, "session", None)
    if session is not None and PORTAL_SESSION_KEY in session:
        del session[PORTAL_SESSION_KEY]
    request._insight_portal = None  # type: ignore[attr-defined]


def deep_link_target(rest: str) -> str | None:
    """
    Relativer Portalpfad für ``/insight/k/<slug>/<rest>`` – nur, wenn er auf eine erlaubte Seite
    des Portals führt. Nie ein Host, nie ein Parameter: Keine offene Weiterleitung.
    """
    if not DEEP_LINK_RE.fullmatch(rest or "") or "//" in rest:
        return None
    path = f"/insight/{rest}"
    try:
        match = resolve(path)
    except Resolver404:
        return None
    if match.namespace != "insight_core:insight" or match.url_name not in DEEP_LINK_NAMES:
        return None
    # Ziel aus der aufgelösten Route neu bauen statt den Eingabepfad weiterzureichen
    return reverse(f"{match.namespace}:{match.url_name}", args=match.args, kwargs=match.kwargs)


# ---------------------------------------------------------------------------
# Middleware und Systemprüfung
# ---------------------------------------------------------------------------


class PortalHostMiddleware:
    """
    Eigener Hostname je Körperschaft (``settings.PORTAL_HOSTS`` oder Domain eines Kommunenportals).

    Ohne Einträge tut die Middleware nichts (kein Zugriff auf den Host-Header). Sonst markiert sie
    Anfragen eines zugeordneten Hosts, leitet ``/`` auf das Portal und antwortet für Portalseiten mit 404,
    solange die Kommune nicht gelistet ist – ein Portal-Host fällt nie auf das gemeinsame Portal zurück. Die
    Domain eines Kommunenportals beantwortet nur das Bürgerportal (``portaldomains.erlaubt``).
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        slug = host_slug(request)
        request.insight_portal_host_slug = slug  # type: ignore[attr-defined]
        if slug is not None:
            if request.path_info in ("", "/"):
                return HttpResponseRedirect(reverse("insight_core:insight:portal_home"))
            if getattr(request, "insight_portal_domain", None) and not portaldomains.erlaubt(request.path_info):
                raise Http404("Auf der Domain einer Kommune gibt es nur das Bürgerportal")
            if request.path_info.startswith("/insight/"):
                body = resolve_body(slug)
                if body is None:
                    return HttpResponseNotFound("Dieses Bürgerportal ist derzeit nicht verfügbar.")
                request.insight_portal_host_body = body  # type: ignore[attr-defined]
        return self.get_response(request)


@checks.register(checks.Tags.security)
def check_portal_hosts(app_configs: Any = None, **kwargs: Any) -> list[checks.CheckMessage]:
    """Jeder Host in PORTAL_HOSTS muss auch in ALLOWED_HOSTS stehen, sonst bleibt er wirkungslos."""
    meldungen: list[checks.CheckMessage] = []
    for host in getattr(settings, "PORTAL_HOSTS", {}) or {}:
        if not validate_host(host, settings.ALLOWED_HOSTS):
            meldungen.append(
                checks.Warning(
                    f"PORTAL_HOSTS enthält „{host}“, der nicht in ALLOWED_HOSTS steht; der Eintrag wirkt nicht.",
                    id="insight_core.W001",
                )
            )
    return meldungen
