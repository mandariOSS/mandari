# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Views für Mandari Insight Core.

Server-Side Rendering mit Django Templates + HTMX.
"""

from django.db.models import Q
from django.http import Http404
from django.utils import timezone
from django.views.generic import DetailView, ListView

from hub.ris import selectors as ris_selectors

from ..models import (
    PublicQuestion,
    withdrawn_q,
)
from ..services import fraktionen, personen_liste, personen_sichtbarkeit
from ..services.testkonten import systemrolle_q
from ._helpers import ActiveBodyRequiredMixin, BegrenzteSeitenMixin, FilterInAdresseMixin, get_active_body
from ._withdrawn import withdrawn_response

# =============================================================================
# Personen
# =============================================================================


COUNCIL_ROLES = [
    "Ratsmitglied",
    "Oberbürgermeister",
    "Bürgermeister/in",
    "Fraktionsvorsitzende/r Rat",
]


class PersonListView(FilterInAdresseMixin, ActiveBodyRequiredMixin, BegrenzteSeitenMixin, ListView):
    """Liste aller Personen mit Ratsrolle-Annotation."""

    template_name = "pages/persons/list.html"
    context_object_name = "persons"
    paginate_by = 50
    teil_vorlage = "partials/person_list_items.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from ..seo import get_list_seo

        body = get_active_body(self.request)
        # Kanonisch ist die Adresse je Kommune (Issue #939)
        context["seo"] = get_list_seo(
            self.request,
            "person_list",
            title="Personen & Ratsmitglieder",
            description=(
                f"Ratsmitglieder und Beteiligte der Kommunalpolitik in {body.get_display_name()}: Wer sitzt in "
                "welchem Gremium und trifft Entscheidungen?"
                if body
                else "Ratsmitglieder und Beteiligte der Kommunalpolitik: Wer sitzt in welchem Gremium und trifft "
                "Entscheidungen?"
            ),
            body=body,
        ).to_dict()
        # Fraktion, Funktion und Gremien aus den laufenden Mitgliedschaften (Issue #841), eine Abfrage je Seite
        persons = list(context["persons"])
        angaben = personen_liste.angaben_fuer(persons)
        for person in persons:
            person.angaben = angaben.get(person.pk) or personen_liste.PersonAngaben()
        context["persons"] = persons
        return context

    def get_queryset(self):
        body = get_active_body(self.request)
        if not body:
            return ris_selectors.persons([]).none()

        # Nur Personen mit laufendem Amt (Issue #1560), ohne Test- und Platzhalterkonten des RIS (Issue #1258);
        # die übrigen bleiben im Bestand
        qs = personen_sichtbarkeit.nur_oeffentliche(ris_selectors.persons([body])).select_related("body")

        # Suche (Name + Funktion/Gremium über Mitgliedschaften)
        q = self.request.GET.get("q", "").strip()
        if q:
            qs = qs.filter(
                Q(name__icontains=q)
                | Q(family_name__icontains=q)
                | Q(given_name__icontains=q)
                | Q(
                    personen_liste.bestehende_mitgliedschaft(
                        "pk", Q(role__icontains=q) | Q(organization__name__icontains=q)
                    )
                )
            ).distinct()

        return qs.order_by("family_name", "given_name")


class PersonDetailView(DetailView):
    """Detailseite einer Person."""

    template_name = "pages/persons/detail.html"
    context_object_name = "person"

    def get_object(self, queryset=None):
        # In jedem Zustand: Zurückgenommenes zeigt ``get`` als solches an
        person = ris_selectors.person_by_id(self.kwargs.get(self.pk_url_kwarg))
        if person is None:
            raise Http404("Person nicht gefunden")
        return person

    def get(self, request, *args, **kwargs):
        # Von mandari Session zurückgenommen (auf Antrag gelöscht, Mandant deaktiviert): kein Inhalt
        self.object = self.get_object()
        if self.object.withdrawn_by_publisher:
            return withdrawn_response(request, self.object)
        # Ohne laufendes Amt gibt es die Seite nicht (Issue #1560); die Person bleibt im Bestand
        if not personen_sichtbarkeit.ist_oeffentlich(self.object):
            raise Http404("Person nicht öffentlich")
        return self.render_to_response(self.get_context_data(object=self.object))

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        person = self.object
        # Ortszeit wie die Sitemap (sitemaps.py) – timezone.now().date() wäre das UTC-Datum und läge
        # zwischen 0 und 2 Uhr einen Tag zurück (ausgeschiedene Personen galten dann noch als laufend)
        today = timezone.localdate()

        # Nur bestehende Mitgliedschaften in bestehenden, nicht zurückgenommenen Gremien (gelöschte Fraktionen
        # erschienen sonst als laufende Mitgliedschaft, Prüfung #848), ohne Zugänge zum RIS wie „Informationssystem“
        # (Issue #1258: sonst stand die Systemrolle als Funktion im Kopf)
        all_memberships = (
            person.memberships.filter(deleted=False, organization__deleted=False)
            .exclude(withdrawn_q("organization"))
            .exclude(systemrolle_q())
            .select_related("organization")
        )
        context["active_memberships"] = all_memberships.filter(
            Q(end_date__isnull=True) | Q(end_date__gte=today)
        ).order_by("organization__name")
        context["past_memberships"] = all_memberships.filter(end_date__lt=today).order_by("organization__name")

        # Ratsrolle ermitteln (für Hero-Anzeige)
        council_membership = (
            all_memberships.filter(
                organization__name="Rat",
                role__in=COUNCIL_ROLES,
            )
            .filter(Q(end_date__isnull=True) | Q(end_date__gte=today))
            .first()
        )
        context["council_role"] = council_membership.role if council_membership else None
        # Wichtigste laufende Rolle für den Kopf (wie die Personenliste, Issue #841)
        context["funktion"] = personen_liste.funktion_aus(context["active_memberships"])
        # Randspalte: nächste Sitzungen der Gremien der Person – nichts, was Kopf oder Liste schon zeigen
        context["naechste_sitzungen"] = list(
            ris_selectors.public_meetings_of_organizations(
                [m.organization_id for m in context["active_memberships"]],
                starts_from=timezone.now(),
                include_cancelled=False,
            ).prefetch_related("organizations")[:3]
        )
        context["hat_randspalte"] = bool(person.title or context["naechste_sitzungen"])

        # Öffentliche Fragen (bei allen Mandatsträger:innen: Rat/Hauptorgan oder Fraktion). Pausiert
        # (Issue #734): Reiter nur mit bisherigen Fragen, ohne Antwortquote und ohne „Frage stellen“.
        from ..services import question_service

        enabled = question_service.questions_enabled()
        context["can_ask"] = enabled and (bool(council_membership) or question_service.is_mandate_holder(person))
        context["faction"] = question_service.get_faction(person)
        # Ohne Fraktion aus OParl: bestätigte Zuordnung aus Insight (Issue #916), sonst bei einem Mandat im Hauptorgan
        # die gepflegte Liste (Issue #1258), jeweils mit Hinweis auf die Quelle
        context["fraktion_lokal"] = None
        if not context["faction"]:
            lokal = fraktionen.aktuelle_fraktion(person, person.body)
            context["fraktion_lokal"] = lokal or personen_liste.gepflegte_fraktion(
                person, context["active_memberships"]
            )
        if context["can_ask"] or not enabled:
            context["published_questions"] = PublicQuestion.objects.filter(
                recipient=person,
                status="published",
            ).order_by("-published_at", "-created_at")[:50]
        if context["can_ask"]:
            context["answer_stats"] = question_service.get_answer_stats(person)
        context["questions_tab"] = context["can_ask"] or bool(context.get("published_questions"))

        # SEO-Kontext
        from ..seo import get_person_seo
        from ..services.indexierung import robots_fuer_person

        # Ohne laufende Mitgliedschaft noindex (Issue #914); die Mitgliedschaften sind oben schon geladen
        context["seo"] = robots_fuer_person(
            get_person_seo(
                person,
                self.request,
                funktion=context["funktion"] or context["council_role"] or "",
                fraktion=context["faction"],
                mitgliedschaften=context["active_memberships"],
            ).to_dict(),
            context["active_memberships"],
        )

        return context
