# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Views für Mandari Insight Core.

Server-Side Rendering mit Django Templates + HTMX.
"""

from typing import Any

from django.core.paginator import Paginator
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse
from django.utils.functional import cached_property

from hub.ris import selectors as ris_selectors

from ..models import (
    OParlBody,
)
from ..portal import get_portal

# =============================================================================
# Helper Functions
# =============================================================================


def get_active_body(request: HttpRequest) -> OParlBody | None:
    """
    Holt die aktive Kommune aus der Session oder setzt einen Standard.

    Hat die gewählte Kommune die Veröffentlichung abgeschaltet bzw. zurückgenommen, endet die Seite
    mit dem Hinweis (``publication.enforce_selected_body``, Issue #618) – auch wenn erst dieser
    Rückfall sie gewählt hat.
    """
    body = _resolve_active_body(request)
    if body is not None:
        from ..publication import enforce_selected_body

        enforce_selected_body(request, body.pk)
    return body


def _resolve_active_body(request: HttpRequest) -> OParlBody | None:
    # Bürgerportal einer Körperschaft (Issue #317): Die Kommune ist festgelegt
    portal = get_portal(request)
    if portal is not None:
        return portal.body
    body_id = request.session.get("active_body_id")
    if body_id == "all":
        # "Alle Kommunen"-Modus: Auswahl NICHT überschreiben. Views, die zwingend
        # eine einzelne Kommune brauchen, erhalten die erste Kommune als Fallback,
        # is_all_bodies_mode() bleibt dabei True.
        return ris_selectors.listed_bodies().first()
    if body_id:
        gewaehlt = ris_selectors.body_by_id(body_id)
        if gewaehlt is not None:
            return gewaehlt
    # Fallback: Erste Kommune als Standard
    default_body = ris_selectors.listed_bodies().first()
    if default_body:
        request.session["active_body_id"] = str(default_body.id)
        return default_body
    return None


def link_confirmation(
    request: HttpRequest, *, title: str, message: str, button: str, icon: str = "mail-check"
) -> HttpResponse:
    """
    Bestätigungsseite für Links aus E-Mails: Der Aufruf per GET ändert nichts.

    Mail-Scanner und Vorschauen öffnen Links vorab. Bestätigen und Abmelden wirken deshalb erst
    mit dem Klick auf der Seite (POST, CSRF-geschützt). Links in bereits versandten Mails bleiben
    gültig und führen auf diese Seite.
    """
    from django.shortcuts import render

    response = render(
        request, "pages/link_confirm.html", {"title": title, "message": message, "button": button, "icon": icon}
    )
    response["X-Robots-Tag"] = "noindex"
    response["Cache-Control"] = "no-store"
    return response


def page_number(request: HttpRequest, maximum: int = 500) -> int:
    """``?page=`` als Zahl zwischen 1 und ``maximum``; Ungültiges ergibt Seite 1 statt eines Fehlers."""
    try:
        page = int(str(request.GET.get("page", "1")).strip())
    except ValueError:
        return 1
    return min(max(page, 1), maximum)


#: So weit blättern die Listen der Sitzungen, Vorgänge, Gremien und Personen höchstens (Issue #939). Suchmaschinen
#: folgen den Seitenlinks der Listen je Kommune; tiefere Seiten kosten wachsende OFFSET-Abfragen. Ältere Einträge
#: erreichen Suchmaschinen über die Sitemaps, Menschen über Suche und Filter.
LISTEN_SEITEN_HOECHSTENS = 200


class BegrenzterPaginator(Paginator):
    """
    Zählt nur bis zur Grenze (``COUNT`` über die begrenzte Abfrage), nicht den ganzen Bestand, und ohne Reihenfolge:
    Sie ändert die Zahl nicht, zwänge die Datenbank aber, jede Zeile bis zur Grenze zu lesen (Issue #1934).
    """

    object_list: QuerySet[Any]

    @cached_property
    def count(self) -> int:
        return self.object_list.order_by()[: LISTEN_SEITEN_HOECHSTENS * self.per_page].count()


class BegrenzteSeitenMixin:
    """Liste mit höchstens ``LISTEN_SEITEN_HOECHSTENS`` Seiten; dahinter 404 wie hinter der letzten Seite."""

    paginator_class = BegrenzterPaginator


class FilterInAdresseMixin:
    """
    Liste mit Filtern in der Adresse (Issue #1260, ``insight_core.listenadresse``).

    Suche, Filter und Reiter fragen dieselbe Adresse per htmx ab und schreiben sie fort (``hx-push-url``); htmx bekommt
    dann nur die Liste (``teil_vorlage``), samt bereinigter Adresse im Kopf ``HX-Push-Url``. Die Filterformulare tragen
    ``hx-history="false"``: Ein Schnappschuss der Seite hielte eingetippte Werte und gewählte Optionen nicht fest. „Zurück“
    lädt deshalb die Seite der Adresse (``HX-History-Restore-Request``), und dafür braucht es die ganze Seite.
    Dieselbe Adresse liefert also Seite oder Ausschnitt; ``Vary`` hält Caches auseinander. Ohne JavaScript bleibt es ein
    gewöhnliches GET-Formular.
    """

    teil_vorlage = ""

    @property
    def nur_liste(self) -> bool:
        htmx = getattr(self.request, "htmx", None)
        return bool(htmx) and not htmx.history_restore_request

    def get_template_names(self):
        return [self.teil_vorlage] if self.nur_liste else [self.template_name]

    def render_to_response(self, context, **response_kwargs):
        from django.utils.cache import patch_vary_headers

        from ..listenadresse import saubere_adresse

        response = super().render_to_response(context, **response_kwargs)
        if self.nur_liste:
            response["HX-Push-Url"] = saubere_adresse(self.request)
        patch_vary_headers(response, ("HX-Request", "HX-History-Restore-Request"))
        return response


def is_all_bodies_mode(request):
    """Prüft ob der 'Alle Kommunen' Modus aktiv ist."""
    if get_portal(request) is not None:
        return False
    body_id = request.session.get("active_body_id")
    return body_id is None or body_id == "all"


class ActiveBodyRequiredMixin:
    """Leitet Seiten mit Kommune-Bezug ohne gewählte Kommune zur Auswahl um.

    Vorher zeigten diese Seiten im "Alle Kommunen"-Modus stillschweigend die
    Daten der ersten Kommune. Jetzt gilt konsistent: erst Kommune wählen
    (Auswahlseite auf /insight/), kommunenübergreifend bleibt die Suche.
    Existiert genau eine Kommune (Self-Hosting), wird sie automatisch gewählt.
    """

    def dispatch(self, request, *args, **kwargs):
        if is_all_bodies_mode(request):
            bodies = list(ris_selectors.listed_bodies()[:2])
            if len(bodies) == 1:
                request.session["active_body_id"] = str(bodies[0].id)
                request.session.modified = True
            else:
                from django.shortcuts import redirect

                return redirect("insight_core:insight:portal_home")
        return super().dispatch(request, *args, **kwargs)
