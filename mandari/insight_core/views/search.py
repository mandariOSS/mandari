# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Views für Mandari Insight Core.

Server-Side Rendering mit Django Templates + HTMX.
"""

from django.db.models import Q
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.cache import patch_vary_headers
from django.utils.http import urlencode
from django.views.decorators.http import require_GET
from django.views.generic import TemplateView

from hub.ris import selectors as ris_selectors

from ..models import OParlBody
from ..services import fraktionskuerzel, personen_sichtbarkeit
from ..services.search_filters import MAX_QUERY_LENGTH, SearchQuery
from ._helpers import get_active_body, is_all_bodies_mode, page_number

# =============================================================================
# Suche
# =============================================================================


def _searchable_body_ids() -> list[str]:
    """Kommunenübergreifende Suche: gelistete Kommunen, ohne vorübergehend abgeschaltete (Issue #618)."""
    from ..publication import paused_body_ids

    paused = paused_body_ids()
    return [str(pk) for pk in ris_selectors.listed_bodies().values_list("id", flat=True) if str(pk) not in paused]


class SearchView(TemplateView):
    """Suchseite (Konzept Insight-Suche, P0.8/P0.9): Ergebnisse serverseitig, ohne JavaScript nutzbar.

    Live-Suche, Filter und Reiter fragen dieselbe Adresse per HTMX ab (``hx-push-url``: Zurück, Teilen und Neuladen
    behalten die Suche). Dann kommt nur der Ergebnisbereich (Seite 1) bzw. die nächsten Einträge (ab Seite 2).
    """

    template_name = "pages/search.html"

    def get(self, request, *args, **kwargs):
        context = self.get_context_data(**kwargs)
        # Wiederherstellung aus dem Verlauf (htmx bei fehlendem Verlaufs-Cache) braucht die ganze Seite
        teil = (
            request.headers.get("HX-Request") == "true" and request.headers.get("HX-History-Restore-Request") != "true"
        )
        if not teil:
            response = self.render_to_response(context)
        elif len(context["params"].query) < 2:
            # Feld geleert oder zu kurz: Ergebnisbereich leeren statt die ganze Seite hineinzusetzen
            response = HttpResponse("")
        else:
            template = "partials/search_results_liste.html" if context["page"] > 1 else "partials/search_page.html"
            response = render(request, template, context)
        # Dieselbe Adresse liefert Seite oder Ausschnitt: Caches müssen beides auseinanderhalten
        patch_vary_headers(response, ("HX-Request", "HX-History-Restore-Request"))
        return response

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from django.conf import settings
        from django.utils import timezone

        from ..seo import get_page_seo
        from ..services.search_page import build_context

        # Gremium und Stand nur mit den Facetten der Suche Stufe 2 (Issue #940)
        params = SearchQuery.from_get(
            self.request.GET, portal=True, facetten=bool(getattr(settings, "INSIGHT_SEARCH_FACETTEN", False))
        )
        body = None if is_all_bodies_mode(self.request) else get_active_body(self.request)
        context["params"] = params
        context["query"] = params.query
        context["seo"] = get_page_seo(
            self.request,
            title=f"„{params.query}“ – Suche" if params.query else "Suche",
            description="Volltextsuche über Vorgänge, Sitzungen, Personen, Gremien und Dokumente der Ratsinformationen.",
            body=body,
        ).to_dict()
        if len(params.query) < 2:
            return context
        # Link zum Weitergeben (Issue #2022): mit der Kommune in der Adresse, sonst sucht der Empfänger überall
        context["suche_link"] = _link_zur_suche(self.request, params, body)
        # Feed dieser Suche (Issue #1274): Kopf der Seite und „Als RSS abonnieren“ unter den Treffern
        from .feeds import abo_suche

        context["abo_feed"] = abo_suche(params, body)
        context["ki_frage_ziel"] = _ki_frage_ziel(self.request, params.query)
        try:
            from ..services.search_service import get_search_service

            body_ids = None if body else _searchable_body_ids()
            absicht = bool(getattr(settings, "INSIGHT_SEARCH_ABSICHT", True))
            context.update(
                build_context(
                    get_search_service(),
                    params,
                    body,
                    body_ids,
                    timezone.localdate(),
                    absicht=absicht,
                    hybrid=_hybrid(self.request),
                )
            )
            # Kurzfassung „Worum es geht“ statt des Textausschnitts, nur im Bürgerportal (Issue #1271)
            context["mit_kurzfassung"] = _kurzfassungen(context.get("groups") or [])
        except Exception as e:  # Elasticsearch nicht erreichbar: Datenbanksuche über das Partial, Seite bleibt nutzbar
            import logging

            logging.getLogger(__name__).warning(f"Suche ohne Elasticsearch, Datenbanksuche: {e}")
            context.update(_fallback_context(params, body))
        # Titel ohne Absender und Fraktionskürzel (Issue #1272); nur im Bürgerportal, Work zeigt die Titel des RIS
        fraktionskuerzel.treffer_anreichern(context.get("groups") or [])
        context["page"] = context.get("page", 1)
        return context


def _hybrid(request: HttpRequest) -> bool | None:
    """
    In der Vorschau eines Portals, das die Suche nach Bedeutung gebucht hat, gilt sie schon vor der Freischaltung;
    sonst entscheiden die Schalter (``insight_search.vektor.suche.aktiv``).
    """
    from ..portal import get_portal

    portal = get_portal(request)
    if portal is None or portal.gestaltung is None or not portal.vorschau:
        return None
    return portal.gestaltung.suche_bedeutung or None


def _ki_frage_ziel(request: HttpRequest, query: str) -> str:
    """
    Seite des KI-Assistenten mit der Eingabe als vorausgefüllter Frage; leer, wenn es ihn hier nicht gibt oder die
    Eingabe eine Vorlagennummer ist.
    """
    from hub.ris.vorlagennummer import sieht_wie_nummer_aus

    from ..portal import get_portal
    from .chat import assistent_verfuegbar

    if sieht_wie_nummer_aus(query) or not assistent_verfuegbar(request):
        return ""
    portal = get_portal(request)
    ziel = portal.url("chat") if portal is not None else reverse("insight_core:insight:chat")
    return f"{ziel}?{urlencode({'frage': query})}"


def _link_zur_suche(request: HttpRequest, params: SearchQuery, body: OParlBody | None) -> str:
    """Volle Adresse dieser Suche samt Filtern zum Weitergeben, unter der Adresse der Kommune.

    Leer, wenn die Adresse den Bereich nicht festlegt (alle Kommunen, Kommune ohne Stadtseite): Dann entschiede die
    Auswahl des Empfängers, und er sähe andere Treffer.
    """
    from ..portal import get_portal
    from ..services.indexierung import stadtseite_url

    portal = get_portal(request)
    if portal is not None:  # auch Einstiege über den Slug eines Mandanten und eigene Hosts
        pfad = portal.url("search")
    elif body is not None and stadtseite_url(body):
        pfad = reverse("insight_core:insight:portal_search", kwargs={"slug": body.slug})
    else:
        return ""
    return request.build_absolute_uri(pfad + params.url())


def _fallback_context(params, body):
    """Ohne Elasticsearch: Der Ergebnisbereich lädt die Datenbanksuche des Partials nach (keine Abfragen hier)."""
    return {"groups": [], "page": 1, "has_more": False, "tabs": [], "fallback": True}


@require_GET
def search_results(request: HttpRequest) -> HttpResponse:
    """
    HTMX Endpoint für Suchergebnisse.

    Nutzt Elasticsearch für Volltextsuche.
    """
    # Dieselbe Grenze wie die Suchseite (SearchQuery.from_get): Die Rangfolge legt je Wort mit Gleichbedeutung eine
    # Kopie der Anfrage an, ohne Grenze wächst das quadratisch mit der Länge
    query = request.GET.get("q", "").strip()[:MAX_QUERY_LENGTH].strip()
    search_type = request.GET.get("type", "all")
    page = page_number(request)
    is_dropdown = request.GET.get("dropdown") == "1"
    # Im "Alle Kommunen"-Modus wird kommunenübergreifend gesucht (kein Body-Filter)
    body = None if is_all_bodies_mode(request) else get_active_body(request)

    if not query or len(query) < 2:
        return render(
            request,
            "partials/search_results.html",
            {
                "results": [],
                "query": query,
            },
        )

    # Elasticsearch verwenden
    try:
        from ..services.search_service import (
            INDEX_FILES,
            INDEX_MEETINGS,
            INDEX_ORGANIZATIONS,
            INDEX_PAPERS,
            INDEX_PERSONS,
            format_search_result,
            get_search_service,
        )

        search_service = get_search_service()

        # Body-ID für Filter; kommunenübergreifend nur gelistete Kommunen ohne vorübergehende Abschaltung
        body_id = str(body.id) if body else None
        body_ids = None if body else _searchable_body_ids()

        # Index-Auswahl basierend auf Typ
        index_map = {
            "all": None,  # Alle Indexe
            "paper": [INDEX_PAPERS],
            "meeting": [INDEX_MEETINGS],
            "person": [INDEX_PERSONS],
            "organization": [INDEX_ORGANIZATIONS],
            "file": [INDEX_FILES],
        }
        index_names = index_map.get(search_type)

        if not is_dropdown:
            return _grouped_results(
                request, search_service, query, body, body_id, body_ids, index_names, search_type, page
            )

        # Suche ausführen (Kopfzeilen-Vorschau: einzelne Treffer)
        page_size = 3
        search_result = search_service.search_all(
            query=query,
            body_id=body_id,
            body_ids=body_ids,
            page=page,
            page_size=page_size,
            index_names=index_names,
        )

        # Ergebnisse formatieren; Bürger- und Bauanträge ohne Hausnummer wie in der Trefferliste (Issue #1269)
        from ..services.search_presentation import vorschau_ohne_hausnummer

        results = [format_search_result(hit) for hit in search_result["results"]]
        vorschau_ohne_hausnummer(search_result["results"], results)

        return render(
            request,
            "partials/search_results.html",
            {
                "results": results,
                "query": query,
                "total": search_result["total"],
                "page": search_result["page"],
                "pages": search_result["pages"],
                "search_type": search_type,
                "is_dropdown": is_dropdown,
            },
        )

    except Exception as e:
        # Fallback auf Django-Suche bei Fehler. Die Titel sind hier reine Texte aus der Quelle;
        # das Template maskiert sie (nur Titel aus dem Suchdienst sind vorab maskierte SafeStrings).
        import logging

        logger = logging.getLogger(__name__)
        logger.warning(f"Elasticsearch-Suche fehlgeschlagen, Fallback auf Django: {e}")

        results = []

        # Optionaler Body-Filter: body=None bedeutet kommunenübergreifende Suche über gelistete Kommunen
        bodies = [body] if body else _searchable_body_ids()

        # Vorgänge; Vorlagennummern in jeder Schreibweise, passende Nummer vorn (Issue #1102)
        papers = ris_selectors.search_papers_in(ris_selectors.public_papers(bodies), query)[:10]
        for paper in papers:
            results.append(
                {
                    "type": "paper",
                    # Ohne Hausnummer bei Eingaben aus der Einwohnerschaft und Bauanträgen (Issue #1269)
                    "title": paper.titel_oeffentlich or paper.reference,
                    "subtitle": paper.paper_type,
                    "url": f"/insight/vorgaenge/{paper.id}/",
                }
            )

        # Personen
        # Nur Personen mit laufendem Amt (Issue #1560)
        persons = personen_sichtbarkeit.nur_oeffentliche(ris_selectors.persons(bodies)).filter(
            Q(name__icontains=query) | Q(family_name__icontains=query) | Q(given_name__icontains=query)
        )[:10]
        for person in persons:
            results.append(
                {
                    "type": "person",
                    "title": person.display_name,
                    "subtitle": "Person",
                    "url": f"/insight/personen/{person.id}/",
                }
            )

        # Gremien
        orgs = ris_selectors.public_organizations(bodies, query, include_ended=True)[:10]
        for org in orgs:
            results.append(
                {
                    "type": "organization",
                    "title": org.name,
                    "subtitle": org.organization_type,
                    "url": f"/insight/gremien/{org.id}/",
                }
            )

        # Sitzungen
        meetings = (
            ris_selectors.public_meetings(bodies)
            .filter(Q(name__icontains=query) | Q(location_name__icontains=query))
            .prefetch_related("organizations")[:10]
        )
        for meeting in meetings:
            results.append(
                {
                    "type": "meeting",
                    "title": meeting.bezeichnung(),
                    "subtitle": meeting.start.strftime("%d.%m.%Y") if meeting.start else None,
                    "url": f"/insight/termine/{meeting.id}/",
                }
            )

        if is_dropdown:
            results = results[:3]
            return render(
                request,
                "partials/search_results.html",
                {"results": results, "query": query, "total": len(results), "is_dropdown": True},
            )
        # Ganze Seite: dieselbe Liste wie mit Elasticsearch, nur ohne Kontext und Ausschnitt
        kinds = {"paper": "vorgang", "meeting": "sitzung", "person": "person", "organization": "gremium"}
        groups = [
            {
                "kind": kinds.get(r["type"], "dokument"),
                "url": r["url"],
                "title": r["title"],
                "context": [r["subtitle"]] if r.get("subtitle") else [],
            }
            for r in results
        ]
        return render(
            request,
            "partials/search_results.html",
            {"results": groups, "groups": groups, "query": query, "page": 1, "is_dropdown": False},
        )


def _kurzfassungen(groups: list[dict]) -> bool:
    """Hängt die Kurzfassung an die Vorgangstreffer (``kurzfassung.an_treffer``); Rückgabe: mindestens eine da?"""
    from ..services import kurzfassung

    kurzfassung.an_treffer(groups)
    return any(treffer.get("vorschau") for treffer in groups)


#: Typen, die in „Alle“ nicht in der Liste stehen, sondern als Link mit Zahl (Konzept Insight-Suche, 3.2)
_OTHER_TYPES = (("persons", "person", "Person", "Personen"), ("organizations", "organization", "Gremium", "Gremien"))


def _grouped_results(request, search_service, query, body, body_id, body_ids, index_names, search_type, page):
    """Ganze Suchseite: Treffer nach Vorgang gruppiert, mit Kontextzeile, Stand-Satz und ehrlicher Zahl."""
    from ..portal import get_portal
    from ..services.search_presentation import count_sentence, present_groups

    portal = get_portal(request)
    suchadresse = portal.url("search") if portal is not None else reverse("insight_core:insight:search")
    grouped = search_service.search_grouped(
        query, body_id=body_id, body_ids=body_ids, page=page, page_size=20, index_names=index_names
    )
    groups = present_groups(grouped["groups"], body.slug if body else "")
    fraktionskuerzel.treffer_anreichern(groups)
    mit_kurzfassung = _kurzfassungen(groups)
    totals = grouped["totals_by_index"]
    other_types = []
    if index_names is None:
        for index, type_key, one, many in _OTHER_TYPES:
            n = int(totals.get(index) or 0)
            if n:
                other_types.append({"type": type_key, "label": f"{n} {one if n == 1 else many}"})
    return render(
        request,
        "partials/search_results.html",
        {
            "results": groups,
            "groups": groups,
            "query": query,
            "page": grouped["page"],
            "pages": grouped["pages"],
            "has_more": grouped["has_more"],
            "next_url": f"{suchadresse}?{urlencode({'q': query, 'type': search_type, 'page': grouped['page'] + 1})}",
            "count_sentence": count_sentence(grouped["counts"]),
            "other_types": other_types,
            "similar_spelling": grouped["similar_spelling"],
            "search_type": search_type,
            "is_dropdown": False,
            "mit_kurzfassung": mit_kurzfassung,
        },
    )
