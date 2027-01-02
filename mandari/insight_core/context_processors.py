# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Context Processors für Mandari Insight.

Stellt globale Context-Variablen für alle Templates bereit.
"""

from typing import Any

from django.apps import apps
from django.conf import settings
from django.http import HttpRequest
from django.urls import reverse
from django.utils.functional import SimpleLazyObject

from apps.common import module
from hub.ris import selectors as ris_selectors

from .kommunenportal import assistent_an
from .models import OParlBody
from .navigation import KOMMUNEN_SEITEN, Eintrag, breadcrumb_area, menue, nav_area
from .publication import DETAIL_PAGES, PORTAL_NAMESPACE, body_id_of
from .services import mitreden, vorgangsauswahl
from .services.neuigkeiten import mandari_version


def _entdecken(body: OParlBody | None, beteiligung: str) -> list[Eintrag]:
    """Dieselben Ziele unter der Suche, in der Navigation und im mobilen Menü."""
    if not body or not body.slug:
        return []
    bereiche = vorgangsauswahl.bereiche(body)
    ziele = []
    if "themen" in bereiche:
        themen = reverse("insight_core:insight:portal_topic_list", args=[body.slug])
        ziele.append(Eintrag("themen", "Themen", "layout-grid", themen))
    if "stadtteile" in bereiche:
        stadtteile = reverse("insight_core:insight:portal_district_list", args=[body.slug])
        ziele.append(Eintrag("stadtteile", "Stadtteile", "map-pin", stadtteile))
    if beteiligung:
        ziele.append(Eintrag("mitreden", "Mitreden", "messages-square", beteiligung))
    return ziele


def _im_portal(match: Any) -> bool:
    """Seiten des Bürgerportals und Seiten anderer Bereiche in seiner Hülle (``im_buergerportal`` an der Ansicht)."""
    if match is None:
        return False
    if (match.namespace or "").startswith("insight_core"):
        return True
    ansicht = getattr(getattr(match, "func", None), "view_class", None)
    return bool(getattr(ansicht, "im_buergerportal", False))


def _ausgeblendet(portal: Any) -> set[str]:
    """Bereiche ohne Eintrag in der Navigation: von der Installation abgeschaltet oder von der Kommune ausgeblendet."""
    aus = set(portal.gestaltung.bereiche_aus) if portal is not None and portal.gestaltung is not None else set()
    if not getattr(settings, "INSIGHT_QUESTIONS_ENABLED", False):
        aus.add("ratsfragen")
    if not assistent_an(portal.gestaltung if portal is not None else None):
        aus.add("ki")
    return aus


def navigation_context(request: HttpRequest) -> dict[str, Any]:
    """
    Setzt den Navigationskontext.

    Mandari only serves portal pages now (under /insight/).
    Marketing pages are served by the separate Wagtail site.
    """
    marketing_url = getattr(settings, "MARKETING_URL", "")
    match = getattr(request, "resolver_match", None)
    url_name = match.url_name if match is not None and match.namespace == PORTAL_NAMESPACE else None
    return {
        "is_portal": True,
        "is_marketing": False,
        "nav_context": "portal",
        # Keine Einwilligung zum KI-Assistenten hier: Sie gilt nur für einen Anbieter (Issue #950); die Chatseite
        # prüft sie selbst (insight_core.views.chat._hat_einwilligung)
        "marketing_url": marketing_url,
        # Abos zu Themen und Orten (INSIGHT_SUBSCRIPTIONS_ENABLED): ausgeschaltet keine Links darauf
        "insight_subscriptions_enabled": bool(getattr(settings, "INSIGHT_SUBSCRIPTIONS_ENABLED", False)),
        # Ratsfragen (INSIGHT_QUESTIONS_ENABLED, Issue #734): pausiert lesbar, ohne Stellen und Antwortquoten
        "insight_questions_enabled": bool(getattr(settings, "INSIGHT_QUESTIONS_ENABLED", False)),
        # Bereich der Seite in der Navigation (Hervorhebung und aria-current, Issue #783)
        "insight_area": nav_area(url_name),
        # Bereich als Brotkrume der Kopfzeile (Stufe 2)
        "insight_breadcrumb": breadcrumb_area(url_name),
        # Namensnennung der Quellen im Kommunenwechsel; erst abgefragt, wenn ein Template sie zeigt
        "kommunenverzeichnis_quellen": SimpleLazyObject(_kommunenverzeichnis_quellen),
        # Versionsnummer im Fuß, verlinkt auf „Was ist neu?“ (Issue #1261); einmal je Prozess gelesen
        "mandari_version": mandari_version(),
        # Token des WebMCP-Origin-Trials (Issue #1309); leer meldet Chrome die Formular-Werkzeuge nicht an
        "webmcp_origin_trial": getattr(settings, "WEBMCP_ORIGIN_TRIAL_TOKEN", ""),
    }


def _kommunenverzeichnis_quellen() -> list[dict[str, str]]:
    from .services.kommunenverzeichnis import quellen

    try:
        return quellen()
    except Exception:  # noqa: BLE001 - die Namensnennung darf keine Seite brechen (Datenbank noch nicht migriert)
        return []


def _offene_daten_url(body: Any) -> str:
    """
    Seite „Offene Daten“, für eine Kommune der Schnittstelle gleich deren Eintrag: im Bürgerportal die Sprungmarke,
    mit ``INSIGHT_OFFENE_DATEN_URL`` die Seite der Kommune dort (nur mit Namen in der Adresse).
    """
    if settings.INSIGHT_OFFENE_DATEN_URL:
        from hub.api.aggregator import directory_url

        return directory_url(body.slug if body is not None and body.slug else "")
    seite = reverse("insight_core:insight:offene_daten")
    return f"{seite}#kommune-{body.slug or body.pk}" if body is not None else seite


def _oparl_body(body: Any) -> str:
    """
    Adresse des Body einer Kommune in der OParl-Schnittstelle, wenn das Verzeichnis sie nennt (gelistet, nicht
    gelöscht, nicht vorübergehend abgeschaltet; ``hub.api.verzeichnis``), sonst leer.
    """
    if body is None or not body.is_listed or body.deleted:
        return ""
    from .publication import body_state

    state = body_state(body.pk)
    if state is not None and state.paused:
        return ""
    from hub.ris.mapping.bestand import BestandUris

    return BestandUris(settings.OPARL_BASE_URL, settings.SITE_URL).obj("body", body.pk)


def _seiten_kommune(request: HttpRequest, gewaehlt: OParlBody | None, match: Any) -> OParlBody | None:
    """
    Kommune der angezeigten Seite: bei Detailseiten die des Eintrags, sonst die gewählte (Issue #783).

    Wer über eine Suchmaschine direkt auf einen Vorgang kommt oder bei gewählter Kommune A einen Vorgang von B
    öffnet, sieht in Brotkrumen, Fuß und Kopfzeile die Kommune des Vorgangs, nicht die der Sitzung. Die Middleware
    des Veröffentlichungsstands kennt die Kommune des Eintrags schon, wenn eine Quelle einen Stand hat
    (``request.insight_publication_body``); sonst genügt eine Abfrage über den Primärschlüssel.
    """
    if match is None or match.namespace != PORTAL_NAMESPACE:
        return gewaehlt
    detail = DETAIL_PAGES.get(match.url_name or "")
    if detail is None:
        return gewaehlt
    if hasattr(request, "insight_publication_body"):
        body_id = request.insight_publication_body
    else:
        model_name, key = detail
        body_id = body_id_of(apps.get_model("insight_core", model_name), match.kwargs.get(key))
    if body_id is None:
        return None
    if gewaehlt is not None and str(gewaehlt.pk) == str(body_id):
        return gewaehlt
    return ris_selectors.body_by_id(body_id)


def _bereich_ziel(url_name: str | None, portal: Any, page_body: OParlBody | None, fremd: bool) -> dict[str, Any]:
    """
    Ziel der Brotkrume des Bereichs („Vorgänge“) und des Wegs zurück am Handy: ``{"href": …, "nofollow": …}``.

    Im Bürgerportal einer Körperschaft und für Seiten einer anderen als der gewählten Kommune führen die Listen der
    Sitzungen, Vorgänge, Gremien und Personen auf ihre Adresse je Kommune (``/insight/k/<slug>/vorgaenge/``, Issue
    #939) – ohne Umweg, Suchmaschinen folgen ihr. Ohne solche Adresse wählt der Link bei einer fremden Kommune erst
    die Kommune (``nofollow``, Issue #914). Leer auf der Übersicht des Bereichs selbst und außerhalb der Bereiche.
    """
    from urllib.parse import quote

    from .services.indexierung import liste_der_kommune

    bereich = breadcrumb_area(url_name)
    if not bereich or bereich["current"]:
        return {}
    liste = str(bereich["list_name"])
    if portal is not None:
        return {"href": portal.url(liste), "nofollow": False}
    ziel = reverse(f"insight_core:insight:{liste}")
    if not fremd or page_body is None:
        return {"href": ziel, "nofollow": False}
    eigene = liste_der_kommune(page_body, liste)
    if eigene:
        return {"href": eigene, "nofollow": False}
    waehlen = reverse("insight_core:insight:set_body", args=[page_body.pk])
    return {"href": f"{waehlen}?weiter={quote(ziel)}", "nofollow": True}


def active_body(request: HttpRequest) -> dict[str, Any]:
    """
    Stellt die aktive Kommune (Body) im Template-Context bereit.

    Die Kommune wird aus der Session oder URL ermittelt.
    Wenn "all" in der Session steht, wird keine spezifische Kommune ausgewählt.

    ``active_body`` ist die gewählte Kommune (Seitenleiste, Navigation, Listen), ``page_body`` die Kommune der
    angezeigten Seite (Brotkrumen, Fuß, Datenstand, „Zuletzt besucht“); beide unterscheiden sich nur auf
    Detailseiten. Ohne Bürgerportal (Issue #1594) gibt es keine Auswahl und keine Verweise in dessen Seiten.
    """
    if not module.aktiv(module.PORTAL):
        return {}
    from .portal import get_portal

    # Versuche Body aus Session zu laden
    body_id = request.session.get("active_body_id") if hasattr(request, "session") else None
    body = None
    bodies: Any = []
    show_all_bodies = False
    portal = None

    try:
        # Bürgerportal einer Körperschaft (Issue #317): Auswahl auf diese Kommune festgelegt
        portal = get_portal(request)
        if portal is not None:
            body = portal.body
            bodies = [body]
        else:
            # Erst bei Bedarf geladen (alte Auswahl in base.html); der Kommunenwechsel des Bürgerportals fragt das
            # Verzeichnis selbst ab und braucht keine Liste aller Kommunen je Seitenaufruf (Issue #783)
            bodies = SimpleLazyObject(lambda: list(ris_selectors.listed_bodies()))

            # "all" bedeutet: Alle Kommunen anzeigen (keine spezifische ausgewählt)
            if body_id == "all":
                show_all_bodies = True
                body = None
            elif body_id:
                body = ris_selectors.body_by_id(body_id)

            # Ohne Auswahl gelten alle Kommunen. Nicht in die Sitzung schreiben (Issue #1091): Der Standardwert
            # legte für jeden anonymen Aufruf eine Sitzungszeile an, auch für jeden Abruf einer Suchmaschine, die
            # das Cookie nicht zurückschickt (1,4 Mio. Zeilen); ein fehlender Wert bedeutet ohnehin „alle“
            # (is_all_bodies_mode)
            if body_id is None and ris_selectors.listed_bodies().exists():
                show_all_bodies = True

    except Exception:
        # Datenbank noch nicht migriert oder andere Fehler
        pass

    # Archiv (Issue #618): Die Kommune veröffentlicht nicht mehr, der Bestand bleibt lesbar. Maßgeblich
    # ist die Kommune der Seite (Middleware), sonst die gewählte. Detailseiten haben eine eigene
    # Kommune: Ohne deren Stand gilt nicht der Stand der gewählten Kommune.
    from .publication import BODY_PAGES, body_state

    publication_state = getattr(request, "insight_publication_state", None)
    match = getattr(request, "resolver_match", None)
    # Nur Seiten des Bürgerportals zeigen den Hinweis; Work und Session fragen den Stand nicht ab
    portal_page = _im_portal(match)
    own_body = hasattr(request, "insight_publication_body")
    if publication_state is None and body is not None and portal_page and not own_body:
        try:
            publication_state = body_state(body.pk)
        except Exception:  # noqa: BLE001 - der Hinweis darf keine Seite brechen (wie oben)
            publication_state = None
    archive = publication_state if publication_state is not None and publication_state.archived else None

    # Hinweis der Kommune (Issue #734, im Admin gepflegt), z. B. „Die Stadt stellt ihre Daten nicht mehr
    # bereit“: auf Einstieg und Listen der gewählten Kommune (BODY_PAGES, dazu der eigene Einstieg
    # /insight/k/<slug>/). Detailseiten haben eine eigene Kommune und zeigen ihn nicht.
    notice = (body.portal_notice or "").strip() if body is not None else ""
    body_page = (
        match is not None
        and match.namespace == PORTAL_NAMESPACE
        and (
            match.url_name in BODY_PAGES
            or match.url_name == "portal_entry"
            or match.url_name in KOMMUNEN_SEITEN.values()
        )
    )

    # Kommune der Seite: auf Detailseiten die des Eintrags (Herkunft im Fuß, Brotkrumen, Datenstand)
    try:
        page_body = _seiten_kommune(request, body, match)
    except Exception:  # noqa: BLE001 - der Rahmen darf keine Seite brechen (wie oben)
        page_body = body

    # Datenstand-Hinweis: Quelle der Kommune der Seite seit der kritischen Schwelle nicht synchronisiert. Mit
    # eigenem Hinweis der Kommune entfällt er – der nennt den Grund, „nicht erreichbar“ träfe dann nicht zu.
    stale_days = None
    page_notice = (page_body.portal_notice or "").strip() if page_body is not None else ""
    if page_body is not None and page_body.last_sync and archive is None and not page_notice:
        from datetime import timedelta

        from django.utils import timezone

        critical_days = int(getattr(settings, "INSIGHT_SOURCE_STALE_CRITICAL_DAYS", 7))
        age = timezone.now() - page_body.last_sync
        if age > timedelta(days=critical_days):
            stale_days = age.days

    from .services.indexierung import stadtseite_url
    from .services.kommunenverzeichnis import ort_der_koerperschaft

    # Am Handy liegt der Bereich im Blatt „Mehr“: dann ist „Mehr“ in der Leiste unten hervorgehoben (Stufe 3) – aber
    # nur, wenn das Blatt den Bereich auch zeigt (Ratsfragen und Benachrichtigungen sind bedingt)
    area = nav_area(match.url_name if match is not None and match.namespace == PORTAL_NAMESPACE else None)
    beteiligung = mitreden.adresse(page_body)
    # Die Navigation gehört wie die übrigen Listen zur Auswahl, auch bei einem Vorgang einer anderen Kommune.
    entdecken = _entdecken(body, beteiligung if body == page_body else mitreden.adresse(body)) if portal_page else []
    navigation = menue(portal, entdecken, ausgeblendet=_ausgeblendet(portal))
    area_more = navigation.im_blatt(
        area, benachrichtigungen=bool(getattr(settings, "INSIGHT_SUBSCRIPTIONS_ENABLED", False))
    )

    page_body_foreign = page_body is not None and portal is None and (body is None or str(page_body.pk) != str(body.pk))
    try:
        bereich_ziel = _bereich_ziel(
            match.url_name if match is not None and match.namespace == PORTAL_NAMESPACE else None,
            portal,
            page_body,
            page_body_foreign,
        )
    except Exception:  # noqa: BLE001 - der Rahmen darf keine Seite brechen (wie oben)
        bereich_ziel = {}

    return {
        "active_body": body,
        "page_body": page_body,
        "insight_area_more": area_more,
        # Zweite Zeile in „Zuletzt besucht“: „Kreisfreie Stadt, Nordrhein-Westfalen“
        "page_body_ort": ort_der_koerperschaft(page_body) if page_body is not None else "",
        # Seite einer anderen als der gewählten Kommune: Brotkrumen wählen beim Klick erst diese Kommune
        "page_body_foreign": page_body_foreign,
        # Ziel der Brotkrume des Bereichs und des Wegs zurück am Handy (Listen je Kommune, Issue #939)
        "insight_bereich_ziel": bereich_ziel,
        # Stadtseite der Kommune der Seite (/insight/k/<slug>/): Ziel der Brotkrume ohne Umweg über die Wahl, so
        # finden Suchmaschinen ohne Sitzung die Stadtseiten (Issue #914); leer ohne Slug oder nicht gelistet
        "page_body_stadtseite": stadtseite_url(page_body) if portal is None else "",
        # OParl-Body der Kommune der Seite (Issue #1282): <link rel="alternate"> im Kopf und „Offene Daten“ im Fuß;
        # leer für nicht gelistete Kommunen, die das Verzeichnis nicht nennt
        "page_body_oparl": (oparl_body := _oparl_body(page_body)),
        # Ziel von „Offene Daten“ im Fuß: die Übersicht, auf Seiten einer Kommune gleich deren Eintrag (Issue #1309)
        # „Mitreden“ im Fuß (Issue #2034), nur wo die Kommune eine Seite hat; eine Cache-Abfrage, keine Datenbank
        "page_body_mitreden": beteiligung,
        # Einträge der Navigation, für alle ihre Formen dieselben (``navigation.Menue``)
        "insight_menue": navigation,
        "offene_daten_url": _offene_daten_url(page_body if oparl_body else None),
        "available_bodies": bodies,
        "show_all_bodies": show_all_bodies,
        "active_body_stale_days": stale_days,
        "active_body_archive": archive,
        "active_body_notice": notice if body_page else "",
        "insight_portal": portal,
    }
