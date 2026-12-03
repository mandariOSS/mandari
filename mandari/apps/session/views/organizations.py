# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Session views.

Provides views for the Session RIS administration interface.
"""

from django.contrib import messages
from django.db.models import Count, Exists, F, OuterRef, Q
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import (
    CreateView,
    DetailView,
    ListView,
    UpdateView,
)

from apps.common.feldverschluesselung import sortiert
from apps.common.params import uuid_param

from ..befehle import ausfuehren
from ..befehle import gremien as gremien_befehle
from ..models import (
    SessionLegislativeTerm,
    SessionMeeting,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPaper,
    SessionPerson,
)
from ..permissions import SessionViewMixin
from ..rahmen import neues_design
from ..services import membership_service, state_law_service
from .bodies import BodyFilterMixin

# =============================================================================
# ORGANIZATIONS
# =============================================================================


class OrganizationListView(BodyFilterMixin, SessionViewMixin, ListView):
    """List of organizations/committees."""

    model = SessionOrganization
    template_name = "session/organizations/list.html"
    context_object_name = "organizations"
    paginate_by = 20
    permission_required = "view_meetings"  # Anyone who can view meetings can see orgs

    def get_template_names(self):
        # Neues Erscheinungsbild je Mandant (Issue #944); die bisherige Seite bleibt unverändert
        return ["session/neu/gremien.html"] if neues_design(self.session_tenant) else [self.template_name]

    def get_queryset(self):
        qs = super().get_queryset()
        # Aktive Mitglieder nach derselben Regel wie Ladung und Anwesenheit (laufend heute, Person aktiv)
        active = membership_service.active_q(timezone.localdate(), "memberships__")
        qs = qs.annotate(member_count=Count("memberships", filter=active, distinct=True))

        # Körperschaft (Issue #756): Filter und Anzeige erst ab der zweiten aktiven Körperschaft
        if self.body_choice.active:
            qs = self.filter_body(qs).select_related("body")

        # Filter by type
        org_type = self.request.GET.get("type")
        if org_type:
            qs = qs.filter(organization_type=org_type)

        # Filter by active status
        if self.request.GET.get("active") == "1":
            qs = qs.filter(is_active=True)

        # Perioden-Filter (Issue #39): Gremien mit Besetzungen in der Periode. Als Unterabfrage, nicht als
        # zweiter Join über die Besetzungen – der würde die Mitgliederzahl oben vervielfachen.
        term_id = self.request.GET.get("term")
        if term_id:
            # Ungültige Kennung: kein Treffer statt Serverfehler
            term_uuid = uuid_param(term_id)
            in_term = SessionOrganizationMembership.objects.filter(
                organization=OuterRef("pk"), legislative_term_id=term_uuid
            )
            qs = qs.filter(Exists(in_term)) if term_uuid else qs.none()

        # Name verschlüsselt (#1695): nach dem Laden sortiert; die Seiten teilt der Paginator aus der Liste
        return sortiert(qs, "name")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["organization_types"] = SessionOrganization._meta.get_field("organization_type").choices

        # Perioden-Filter (Issue #39)
        context["legislative_terms"] = SessionLegislativeTerm.objects.filter(tenant=self.session_tenant)
        context["selected_term"] = self.request.GET.get("term", "")
        return context


class OrganizationDetailView(SessionViewMixin, DetailView):
    """Organization detail view."""

    model = SessionOrganization
    template_name = "session/organizations/detail.html"
    context_object_name = "organization"
    pk_url_kwarg = "organization_id"
    permission_required = "view_meetings"

    def get_template_names(self):
        # Neues Erscheinungsbild je Mandant (Issue #944); die bisherige Seite bleibt unverändert
        return ["session/neu/gremium.html"] if neues_design(self.session_tenant) else [self.template_name]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        org = self.object
        # Gesetzlicher Name nach Körperschaftstyp (Issue #757), wenn er vom Namen abweicht
        designation = state_law_service.legal_designation(org)
        context["legal_designation"] = designation if designation and designation != org.name else ""

        # Besetzung je Wahlperiode (Issue #39): Standard ist die aktive
        # Besetzung; über ?term=<id> lassen sich vergangene Perioden einsehen
        context["legislative_terms"] = SessionLegislativeTerm.objects.filter(tenant=self.session_tenant)
        # Ungültige Kennung (?term=abc): aktuelle Besetzung statt Serverfehler
        selected_term_id = uuid_param(self.request.GET.get("term", ""))
        selected_term = None
        if selected_term_id:
            selected_term = SessionLegislativeTerm.objects.filter(
                tenant=self.session_tenant, pk=selected_term_id
            ).first()
        context["selected_term"] = selected_term

        # Laufend heute und Person aktiv – dieselbe Regel wie Ladung und Anwesenheit
        today = timezone.localdate()
        active = membership_service.active_q(today)
        memberships_qs = org.memberships.select_related("person", "substitute_for")
        if selected_term is not None:
            context["memberships"] = sortiert(
                memberships_qs.filter(legislative_term=selected_term), "person__family_name"
            )
        else:
            context["memberships"] = sortiert(memberships_qs.filter(active), "person__family_name")
        # Hauptausschuss (Issue #757): Vorsitz bei der bzw. dem HVB, stets nichtöffentlich
        context["main_committee_hint"] = state_law_service.main_committee_hint(org, list(context["memberships"]))

        # Künftige Besetzungen (z. B. nach einem Periodenwechsel mit künftigem Stichtag)
        context["upcoming_memberships"] = (
            org.memberships.select_related("person").filter(start_date__gt=today).order_by("start_date")
        )

        # Beendete Mitgliedschaften (Historie) und offene Besetzungen deaktivierter Personen; künftige
        # Besetzungen stehen nur oben unter „Künftige Besetzung“. Offene Einträge zuletzt, damit sie die
        # Historie nicht aus den zehn angezeigten Einträgen verdrängen.
        context["ended_memberships"] = (
            org.memberships.select_related("person")
            .filter(Q(end_date__lt=today) | Q(person__is_active=False, end_date__isnull=True))
            .exclude(start_date__gt=today)
            .order_by(F("end_date").desc(nulls_last=True), "pk")[:10]
        )

        # Recent meetings – nichtöffentliche nur mit NÖ-Sichtrecht
        # Auch gemeinsame Sitzungen, an denen das Gremium beteiligt ist (Issue #317)
        permissions = self.session_permissions
        context["recent_meetings"] = (
            SessionMeeting.objects.filter(SessionMeeting.organization_q(org))
            .visible_to(permissions)
            .distinct()
            .order_by("-start")[:5]
        )

        # Recent papers – nur mit dem Vorlagenrecht, nichtöffentliche nur mit NÖ-Sichtrecht
        context["recent_papers"] = (
            SessionPaper.objects.filter(Q(main_organization=org) | Q(originator_organization=org))
            .visible_to(permissions)
            .order_by("-date")[:5]
            if "view_papers" in permissions
            else []
        )

        # Besetzungs-Verwaltung
        context["can_manage"] = self.has_permission("manage_organizations")
        if context["can_manage"]:
            context["available_persons"] = sortiert(
                SessionPerson.objects.filter(tenant=self.session_tenant, is_active=True), "family_name", "given_name"
            )
            context["membership_roles"] = org.memberships.model._meta.get_field("role").choices
            # Nachrücken: Wer schon laufend Mitglied ist, kommt als Nachrücker/in nicht in Frage
            context["current_member_ids"] = set(org.memberships.filter(active).values_list("person_id", flat=True))

        return context


class OrganizationFormMixin:
    """Gemeinsame Logik für Gremien-Formulare."""

    model = SessionOrganization
    form_class = gremien_befehle.SessionOrganizationForm
    template_name = "session/organizations/form.html"
    permission_required = "manage_organizations"

    def get_template_names(self):
        # Neues Erscheinungsbild je Mandant (Issue #944); die bisherige Seite bleibt unverändert
        return ["session/neu/gremium_formular.html"] if neues_design(self.session_tenant) else [self.template_name]

    def get_form_kwargs(self):
        # Auswahl (übergeordnetes Gremium, Körperschaft) bestimmt das Formular aus dem Mandanten, wie im Befehl
        kwargs = super().get_form_kwargs()
        kwargs["tenant"] = self.session_tenant
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Hinweis nach dem Namen, solange keine Ausschussart gesetzt ist (Sitzungsformate, Issue #138)
        obj = getattr(self, "object", None)
        if obj is not None and not obj.committee_kind:
            from ..services import meeting_format_service

            suspected = meeting_format_service.suspected_committee_kinds(obj)
            if suspected:
                labels = meeting_format_service.committee_kind_labels(suspected)
                context["committee_kind_hint"] = meeting_format_service.join_labels(labels, "oder")
        return context

    def get_success_url(self):
        return reverse(
            "session:organization_detail",
            kwargs={
                "tenant_slug": self.session_tenant.slug,
                "organization_id": self.object.id,
            },
        )


class OrganizationCreateView(OrganizationFormMixin, SessionViewMixin, CreateView):
    """Gremium anlegen (Issue #27)."""

    def form_valid(self, form):
        # Befehl session.organization.create (Issue #1589); Drehscheibe: ris.organization.changed (added)
        ergebnis = ausfuehren(self.request, gremien_befehle.GREMIUM_ANLEGEN, gremien_befehle.gremium_inhalt(form))
        if ergebnis.quittung is None:
            ergebnis.in_formular(form, regeln_am_feld=True)
            return self.form_invalid(form)
        self.object = SessionOrganization.objects.get(pk=ergebnis.quittung.aggregate_id)
        messages.success(self.request, f"Gremium „{self.object.name}“ wurde angelegt.")
        return redirect(self.get_success_url())


class OrganizationUpdateView(OrganizationFormMixin, SessionViewMixin, UpdateView):
    """Gremium bearbeiten (inkl. Sitzungsturnus, Ladungsfrist, Mitgliederzahl)."""

    pk_url_kwarg = "organization_id"

    def form_valid(self, form):
        # Befehl session.organization.update (Issue #1589); Drehscheibe: ris.organization.changed mit den Feldern
        inhalt = {"organization": str(self.object.pk), **gremien_befehle.gremium_inhalt(form)}
        ergebnis = ausfuehren(self.request, gremien_befehle.GREMIUM_AENDERN, inhalt)
        if not ergebnis.ok:
            self.object.refresh_from_db()
            ergebnis.in_formular(form, regeln_am_feld=True)
            return self.form_invalid(form)
        self.object.refresh_from_db()
        messages.success(self.request, f"Gremium „{self.object.name}“ wurde aktualisiert.")
        return redirect(self.get_success_url())


class OrganizationDeactivateView(SessionViewMixin, View):
    """Gremium deaktivieren/reaktivieren (statt Löschen — Historie bleibt)."""

    permission_required = "manage_organizations"
    http_method_names = ["post"]

    def post(self, request, tenant_slug, organization_id):
        org = get_object_or_404(SessionOrganization, pk=organization_id, tenant=self.session_tenant)
        # Befehl session.organization.set_active (Issue #1589): umschalten heißt den Gegenwert setzen
        ergebnis = ausfuehren(
            request, gremien_befehle.AKTIV_SETZEN, {"organization": str(org.pk), "active": not org.is_active}
        )
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
        else:
            state = "reaktiviert" if ergebnis.quittung.data.get("aktiv") else "deaktiviert"
            messages.success(request, f"Gremium „{org.name}“ wurde {state}.")
        return redirect(
            "session:organization_detail",
            tenant_slug=tenant_slug,
            organization_id=org.id,
        )
