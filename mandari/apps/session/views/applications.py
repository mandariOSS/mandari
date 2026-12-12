# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anträge und Anfragen in der Verwaltung: Liste, Ansicht, Bearbeitung und Umwandlung in eine Vorlage.

Bearbeiten und Umwandeln sind Befehle (``apps/session/befehle/antraege.py``, Issue #1589): Die Views lesen nur das
Formular und rufen den Befehl auf, den auch die gemeinsame Schnittstelle anbietet. Rechte, Statusregeln, Sperre und
Prüfprotokoll liegen beim Befehl.
"""

from typing import Any

from django.contrib import messages
from django.db.models import Q
from django.http import QueryDict
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.generic import (
    DetailView,
    ListView,
    TemplateView,
    UpdateView,
)

from apps.common.feldverschluesselung import auswahl_sortieren, treffer_im_speicher

from ..befehle import antraege as befehle
from ..befehle import ausfuehren
from ..models import (
    SessionApplication,
    SessionOrganization,
    SessionPaper,
)
from ..permissions import SessionViewMixin
from ..rahmen import neues_design
from ..services.application_service import (
    conversion_blocker,
    default_paper_type,
    manual_statuses,
)

# =============================================================================
# APPLICATIONS
# =============================================================================


class ApplicationListView(SessionViewMixin, ListView):
    """List of applications from parties."""

    model = SessionApplication
    template_name = "session/applications/list.html"
    context_object_name = "applications"
    paginate_by = 20
    permission_required = "view_applications"

    def get_template_names(self):
        # Neues Erscheinungsbild je Mandant (Issue #944); die bisherige Seite bleibt unverändert
        return ["session/neu/antraege.html"] if neues_design(self.session_tenant) else [self.template_name]

    def get_queryset(self):
        qs = super().get_queryset()
        qs = qs.select_related("submitting_organization", "target_organization", "received_by__user").order_by(
            "-submitted_at"
        )

        # Filter by status
        status = self.request.GET.get("status")
        if status:
            qs = qs.filter(status=status)

        # Filter by type
        app_type = self.request.GET.get("type")
        if app_type:
            qs = qs.filter(application_type=app_type)

        # Search
        search = self.request.GET.get("q")
        if search:
            # Titel und Einreicher sind verschlüsselt (#1695): im Speicher suchen, das Aktenzeichen in der Datenbank
            qs = qs.filter(
                Q(pk__in=treffer_im_speicher(qs, search, "title", "submitter_name")) | Q(reference__icontains=search)
            )

        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["application_statuses"] = SessionApplication._meta.get_field("status").choices
        context["application_types"] = SessionApplication._meta.get_field("application_type").choices
        return context


class ApplicationDetailView(SessionViewMixin, DetailView):
    """Application detail view."""

    model = SessionApplication
    template_name = "session/applications/detail.html"
    context_object_name = "application"
    pk_url_kwarg = "application_id"
    permission_required = "view_applications"

    def get_template_names(self):
        # Neues Erscheinungsbild je Mandant (Issue #944); die bisherige Seite bleibt unverändert
        return ["session/neu/antrag.html"] if neues_design(self.session_tenant) else [self.template_name]

    def get_queryset(self):
        qs = super().get_queryset()
        return qs.select_related(
            "submitting_organization",
            "target_organization",
            "received_by__user",
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Created papers from this application – nichtöffentliche nur mit NÖ-Sichtrecht
        context["created_papers"] = self.object.created_papers.visible_to(self.session_permissions)
        # Anhänge aus mandari Work (#584) nach der Anlagenregel
        from ..services import file_service

        context["application_files"] = [
            f
            for f in self.object.files.select_related("paper").order_by("created_at")
            if file_service.file_visible(self.session_permissions, f)
        ]
        # Abgelehnte, zurückgezogene und umgewandelte Anträge werden nicht (erneut) umgewandelt
        context["can_convert"] = conversion_blocker(self.object) is None
        return context


class ApplicationProcessView(SessionViewMixin, UpdateView):
    """Antrag bearbeiten (Status, zuständiges Gremium, Notizen): Formular lesen, Befehl aufrufen, Ergebnis zeigen."""

    model = SessionApplication
    template_name = "session/applications/process.html"
    fields = [
        "status",
        "target_organization",
        "processing_notes",
    ]
    pk_url_kwarg = "application_id"
    permission_required = "process_applications"

    def get_template_names(self):
        # Neues Erscheinungsbild je Mandant (Issue #944), auch für die Fehleransicht nach POST
        return ["session/neu/antrag_bearbeiten.html"] if neues_design(self.session_tenant) else [self.template_name]

    def post(self, request, *args, **kwargs):
        # Prüfen, sperren und speichern tut der Befehl; bei einer Ablehnung zeigt die Seite das Formular mit Fehlern
        self.object = self.get_object()
        ergebnis = ausfuehren(request, befehle.BEARBEITEN, _bearbeitung(self.object, request.POST))
        if ergebnis.ok:
            messages.success(request, "Antrag wurde aktualisiert.")
            return redirect(self.get_success_url())
        form = self.get_form()
        ergebnis.in_formular(form)
        return self.form_invalid(form)

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        form.fields["target_organization"].queryset = SessionOrganization.objects.filter(
            tenant=self.session_tenant, is_active=True
        )
        auswahl_sortieren(form.fields["target_organization"], "name")  # Name verschlüsselt (#1695)
        # „In Vorlage umgewandelt“ setzt nur die Umwandlung: Die Auswahl bietet nur, was der Befehl annimmt
        erlaubt = manual_statuses(form.instance)
        feld = form.fields["status"]
        feld.choices = [(wert, text) for wert, text in feld.choices if wert in erlaubt]
        return form

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Status-Verlauf: alle Stufen, auch die nicht von Hand wählbaren
        context["status_steps"] = SessionApplication._meta.get_field("status").choices
        return context

    def get_success_url(self):
        return reverse(
            "session:application_detail",
            kwargs={
                "tenant_slug": self.session_tenant.slug,
                "application_id": self.object.id,
            },
        )


def _bearbeitung(application: SessionApplication, daten: QueryDict) -> dict[str, Any]:
    """Formular der Bearbeitung in der Form des Vertrags ``session.application.process``."""
    return {
        "application": str(application.pk),
        "status": daten.get("status", ""),
        "target_organization": daten.get("target_organization") or None,
        "processing_notes": daten.get("processing_notes", "").strip(),
    }


class ApplicationConvertView(SessionViewMixin, TemplateView):
    """Antrag in eine Vorlage umwandeln: Formular lesen, Befehl aufrufen, zur Vorlage weiterleiten."""

    template_name = "session/applications/convert.html"
    permission_required = ["process_applications", "create_papers"]
    permission_require_all = True

    def get_template_names(self):
        # Neues Erscheinungsbild je Mandant (Issue #944); die bisherige Seite bleibt unverändert
        return ["session/neu/antrag_umwandeln.html"] if neues_design(self.session_tenant) else [self.template_name]

    def get(self, request, *args, **kwargs):
        application = self._application()
        blocker = conversion_blocker(application)
        if blocker:
            # Umgewandelt: zur Vorlage; abgelehnt oder zurückgezogen: zurück mit Hinweis
            paper = SessionPaper.objects.filter(tenant=self.session_tenant, source_application=application).first()
            if paper is not None:
                return redirect("session:paper_detail", tenant_slug=self.session_tenant.slug, paper_id=paper.id)
            messages.error(request, f"Umwandlung nicht möglich: {blocker}")
            return redirect(
                "session:application_detail", tenant_slug=self.session_tenant.slug, application_id=application.id
            )
        return super().get(request, *args, **kwargs)

    def _application(self):
        return get_object_or_404(
            SessionApplication,
            pk=self.kwargs["application_id"],
            tenant=self.session_tenant,
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        application = self._application()
        context["application"] = application
        context["organizations"] = SessionOrganization.objects.filter(tenant=self.session_tenant, is_active=True)
        context["paper_types"] = SessionPaper._meta.get_field("paper_type").choices
        context["paper_type"] = default_paper_type(application)
        return context

    def post(self, request, *args, **kwargs):
        application = self._application()
        # Ein Weg für Portal, Admin und Schnittstelle (Issue #316): der Befehl mit Nummer aus dem Nummernkreis
        # (Issue #150) und Statuswechsel per Einzel-Speichern, damit die Rückmeldung an die Fraktion läuft
        ergebnis = ausfuehren(request, befehle.UMWANDELN, _umwandlung(application, request.POST))
        if ergebnis.quittung is None:
            messages.error(request, f"Umwandlung nicht möglich: {ergebnis.meldung}")
            return redirect(
                "session:application_detail", tenant_slug=self.session_tenant.slug, application_id=application.id
            )

        paper = SessionPaper.objects.get(pk=ergebnis.quittung.aggregate_id, tenant=self.session_tenant)
        if ergebnis.quittung.data.get("angelegt"):
            messages.success(
                request,
                f"Antrag wurde in eine Vorlage umgewandelt – {self.session_tenant.reference_label} "
                f"{paper.display_reference}. Die Vorlage ist im Entwurf und durchläuft den Freigabelauf.",
            )
        else:
            messages.info(request, f'Der Antrag wurde bereits in die Vorlage "{paper.display_reference}" umgewandelt.')

        return redirect(
            "session:paper_detail",
            tenant_slug=self.session_tenant.slug,
            paper_id=paper.id,
        )


def _umwandlung(application: SessionApplication, daten: QueryDict) -> dict[str, Any]:
    """Formular der Umwandlung in der Form des Vertrags ``session.application.convert``; leere Angaben bleiben weg."""
    inhalt: dict[str, Any] = {"application": str(application.pk)}
    if name := daten.get("name", "").strip():
        inhalt["name"] = name
    if paper_type := daten.get("paper_type", ""):
        inhalt["paper_type"] = paper_type
    if main_organization := daten.get("main_organization", ""):
        inhalt["main_organization"] = main_organization
    return inhalt
