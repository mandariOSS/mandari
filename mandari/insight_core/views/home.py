# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Views für Mandari Insight Core.

Server-Side Rendering mit Django Templates + HTMX.
"""

from datetime import timedelta

from django.db.models import Q
from django.http import HttpResponse, HttpResponsePermanentRedirect
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
from django.views.generic import TemplateView

from hub.ris import selectors as ris_selectors

from ..models import OParlAgendaItem, OParlBody, OParlPaper
from ..portal import get_portal
from ..services import fraktionskuerzel, indexierung, kommunenverzeichnis, stadtteilseiten, themenseiten
from ..services.paper_status import ENTSCHEIDUNG, OHNE_BESCHLUSS, ist_beschluss
from ._helpers import get_active_body, is_all_bodies_mode

# =============================================================================
# Portal Homepage (RIS)
# =============================================================================

#: Dritte Liste der Übersicht: so viele Ergebnisse, aus Sitzungen höchstens so viele Tage zurück
BESCHLUESSE_ANZAHL = 5
BESCHLUESSE_TAGE = 180


def zuletzt_beschlossen(body: OParlBody, anzahl: int = BESCHLUESSE_ANZAHL) -> list[OParlAgendaItem]:
    """
    Jüngste Beschlüsse öffentlicher Tagesordnungspunkte vergangener Sitzungen (Issue #841).

    Nur Punkte mit einem Ergebnis, das eine Entscheidung ist – „vertagt“, „zur Kenntnis genommen“ und ähnliche
    (``paper_status.ist_beschluss``) bleiben außen vor –, aus nicht abgesagten, nicht zurückgenommenen Sitzungen der
    letzten Monate. Zwei Abfragen: die Punkte (Gremium als Unterabfrage über die indizierte Zuordnung Sitzung–Gremium)
    und danach die Beratungen dieser Punkte (``agenda_item_external_id__in``, wie die Sitzungsseite) für den Vorgang.
    Jeder Punkt trägt ``vorgang`` (beratener Vorgang oder ``None``) und ``gremium``.
    """
    jetzt = timezone.now()
    # Kenntnisnahmen, Antworten und Vertagungen ohne Entscheidungswort schon in der Abfrage aussortieren: Auch nach
    # vielen Kenntnisnahmen erscheinen so bis zu ``anzahl`` Beschlüsse (Feinprüfung danach mit ist_beschluss)
    keine = Q()
    for wort in OHNE_BESCHLUSS:
        keine |= Q(result__icontains=wort)
    entscheidung = Q()
    for wort in ENTSCHEIDUNG:
        entscheidung |= Q(result__icontains=wort)
    ohne_entscheidung = keine & ~entscheidung
    kandidaten = ris_selectors.recent_public_results(
        [body], since=jetzt - timedelta(days=BESCHLUESSE_TAGE), until=jetzt, exclude=ohne_entscheidung
    )
    # Etwas mehr laden, als gezeigt wird: seltene Schreibweisen fallen erst bei der Feinprüfung heraus
    punkte = [punkt for punkt in kandidaten[: anzahl * 8] if ist_beschluss(punkt.result)][:anzahl]
    vorgaenge: dict[str, OParlPaper] = ris_selectors.first_public_paper_of_agenda_items(p.external_id for p in punkte)
    for punkt in punkte:
        punkt.vorgang = vorgaenge.get(punkt.external_id)
    return punkte


class PortalHomeView(TemplateView):
    """Portal-Startseite: Kommunenauswahl bzw. Übersicht der Kommune mit Sitzungen, Vorgängen und Beschlüssen."""

    template_name = "pages/portal/home.html"
    select_template_name = "pages/portal/select_body.html"

    def get(self, request, *args, **kwargs):
        # Self-Hosting-Fall: Existiert genau eine Kommune, wird sie automatisch
        # gewählt — kein Auswahlzwang beim ersten Aufruf. Ohne Weiterleitung wie ActiveBodyRequiredMixin: Für
        # Crawler verwirft KeineSitzungFuerCrawlerMiddleware die neue Sitzung, eine Weiterleitung auf diese Seite
        # liefe dann im Kreis (Issue #1110)
        if is_all_bodies_mode(request):
            bodies = list(ris_selectors.listed_bodies()[:2])
            if len(bodies) == 1:
                request.session["active_body_id"] = str(bodies[0].id)
                request.session.modified = True
        return super().get(request, *args, **kwargs)

    def get_template_names(self):
        if is_all_bodies_mode(self.request):
            return [self.select_template_name]
        return [self.template_name]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Wichtig: all_bodies_mode VOR get_active_body prüfen — der Fallback in
        # get_active_body würde sonst beim Erstbesuch still die erste Kommune
        # in die Session schreiben und die Auswahlseite überspringen.
        all_bodies_mode = is_all_bodies_mode(self.request)
        body = None if all_bodies_mode else get_active_body(self.request)

        context["all_bodies_mode"] = all_bodies_mode

        if all_bodies_mode:
            # Kommunenauswahl (Issue #783): keine Liste aller Kommunen, sondern Suche, Nähe und Stöbern über das
            # Kommunenverzeichnis (services/kommunenverzeichnis.py); hier nur, ob es überhaupt Kommunen gibt
            context["hat_kommunen"] = ris_selectors.listed_bodies().exists()
            if context["hat_kommunen"]:
                # Erste Stufe des Stöberns (Länder) gleich im Markup: Sie hält ihren Platz, statt nach dem Laden
                # alles darunter zu verschieben (CLS), und spart die erste Anfrage
                context["stoebern_start"] = kommunenverzeichnis.stoebern()
                # Direkte Links auf die Stadtseiten (Issue #914): ohne JavaScript und ohne Sitzung erreichbar,
                # so finden auch Suchmaschinen die Kommunen; höchstens zwölf, keine lange Liste
                context["stadtseiten"] = indexierung.stadtseiten()
            context["upcoming_meetings"] = None
            context["recent_papers"] = None

        elif body:
            # Nächste Sitzungen (5 für einheitliche Listen)
            context["upcoming_meetings"] = ris_selectors.public_upcoming_meetings([body]).prefetch_related(
                "organizations"
            )[:5]

            # Neueste Vorgänge
            context["recent_papers"] = list(ris_selectors.recent_public_papers([body], limit=5))

            # Zuletzt beschlossen: dritte Spalte auf breiten Bildschirmen (Issue #841)
            context["recent_decisions"] = zuletzt_beschlossen(body)
            # Titel ohne Absender und Fraktionskürzel für beide Listen in einer Abfrage (Issue #1272)
            fraktionskuerzel.anhaengen(
                [*context["recent_papers"], *(punkt.vorgang for punkt in context["recent_decisions"])]
            )

            # Einstieg in die Seiten je Stadtteil (Issue #2030) und je Thema (Issue #2032)
            context["stadtteile"] = stadtteilseiten.einstiege(body)
            context["themen"] = themenseiten.einstiege(body)
            # Abschnitte, die eine Kommune in ihrem gebuchten Portal nicht zeigen will (Epic #2040)
            kontext = get_portal(self.request)
            gestaltung = kontext.gestaltung if kontext is not None else None
            context["startseite_aus"] = gestaltung.startseite_aus if gestaltung is not None else frozenset()

        # SEO-Kontext
        from ..seo import get_portal_home_seo

        context["seo"] = get_portal_home_seo(self.request, body if not all_bodies_mode else None).to_dict()

        return context


def set_body(request, body_id):
    """Setzt die aktive Kommune und leitet zur Portal-Homepage weiter."""
    from django.utils.http import url_has_allowed_host_and_scheme

    from .. import portal as portal_context

    aktuell = portal_context.get_portal(request)
    if aktuell is not None and not aktuell.can_leave:
        # Eigener Host einer Körperschaft (Issue #317): Die Kommune ist fest
        return redirect("insight_core:insight:portal_home")
    body = ris_selectors.body_by_id(body_id)
    if body is not None:
        if aktuell is not None and aktuell.body.pk != body.pk:
            # Andere Kommune gewählt: Einstieg der Körperschaft verlassen
            portal_context.leave(request)
        request.session["active_body_id"] = str(body.id)
        # Explicitly mark session as modified and save to ensure persistence
        request.session.modified = True
        request.session.save()

    # SECURITY: Use Django's built-in URL validation to prevent Open Redirect
    default_redirect = "/insight/"
    stadtseite = ""
    referer = request.META.get("HTTP_REFERER", "")
    # Brotkrumen einer Seite aus einer anderen Kommune (Issue #783): erst diese Kommune wählen, dann auf ihre
    # Übersicht bzw. Liste. Nur relative Pfade des Bürgerportals.
    weiter = request.GET.get("weiter", "")

    if (
        weiter.startswith("/insight/")
        and not weiter.startswith("/insight/kommune/")
        and url_has_allowed_host_and_scheme(
            weiter,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        )
    ):
        redirect_url = weiter
    elif referer and url_has_allowed_host_and_scheme(
        referer,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        redirect_url = referer
    else:
        # Link von außen, etwa aus der App-Liste eines Open-Data-Portals (Issue #939): auf die Stadtseite der
        # Kommune statt auf „Kommune wählen“. Suchmaschinen kommen ohne Sitzung an und ordnen den Link nur so der
        # Kommune zu; ohne Stadtseite (kein Slug, nicht gelistet) bleibt es bei der Portal-Startseite. HTMX kommt nur
        # aus dem Portal selbst und bleibt dabei.
        stadtseite = "" if request.htmx else indexierung.stadtseite_url(body)
        redirect_url = stadtseite or default_redirect

    # For HTMX requests, use HX-Redirect header for reliable navigation
    if request.htmx:
        response = HttpResponse(status=200)
        response["HX-Redirect"] = redirect_url
        return response

    if stadtseite:
        # Dauerhaft, damit Suchmaschinen den Link der Stadtseite zurechnen. Nicht zwischenspeichern: Aus dem Portal
        # heraus führt dieselbe Adresse mit Herkunft zurück auf die Seite, von der aus gewählt wurde.
        response = HttpResponsePermanentRedirect(stadtseite)
        add_never_cache_headers(response)
        return response

    return redirect(redirect_url)


def clear_body(request):
    """Setzt auf 'Alle Kommunen' Modus und leitet zur Portal-Homepage weiter."""
    from .. import portal as portal_context

    aktuell = portal_context.get_portal(request)
    if aktuell is not None and not aktuell.can_leave:
        # Eigener Host einer Körperschaft (Issue #317): keine gemeinsame Auswahl
        return redirect("insight_core:insight:portal_home")
    # Verlässt auch den Einstieg einer Körperschaft (/insight/k/<slug>/)
    portal_context.leave(request)
    request.session["active_body_id"] = "all"
    # Explicitly mark session as modified and save to ensure persistence
    request.session.modified = True
    request.session.save()

    # For HTMX requests, use HX-Redirect header
    redirect_url = "/insight/"

    if request.htmx:
        response = HttpResponse(status=200)
        response["HX-Redirect"] = redirect_url
        return response

    return redirect(redirect_url)
