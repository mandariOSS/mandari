# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anträge und Anfragen in der Verwaltung: Listen, Ansicht, Geschäftsgang, Bearbeitung und Umwandlung in eine Vorlage.

Bearbeiten, Umwandeln (``apps/session/befehle/antraege.py``, Issue #1589) und die Schritte im Geschäftsgang
(``geschaeftsgang.py``, Issue #1769) sind Befehle: Die Views lesen nur das Formular und rufen den Befehl auf, den auch
die gemeinsame Schnittstelle anbietet. Rechte, Statusregeln, Sperre und Prüfprotokoll liegen beim Befehl.
"""

from datetime import timedelta
from typing import Any

from django.contrib import messages
from django.db.models import F, Q
from django.http import Http404, QueryDict
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.generic import (
    DetailView,
    ListView,
    TemplateView,
    UpdateView,
)

from apps.common.feldverschluesselung import auswahl_sortieren, sortiert, treffer_im_speicher
from apps.common.params import uuid_param

from ..befehle import antraege as befehle
from ..befehle import ausfuehren
from ..befehle import geschaeftsgang as schritte
from ..models import (
    WARTEGRUENDE,
    SessionApplication,
    SessionOrganization,
    SessionPaper,
)
from ..permissions import AM_OBJEKT, LISTE, SessionViewMixin
from ..rechte.aemter import aemter_mit_namen
from ..rechte.bereiche import AMT, GREMIUM
from ..services import file_service, geschaeftsgang_service
from ..services.application_service import (
    conversion_blocker,
    default_paper_type,
    manual_statuses,
)
from .bereich import nur_im_bereich
from .files import _mit_datei

#: Zeitraum des Filters „Frist läuft ab“
BALD_FAELLIG = timedelta(days=14)

# =============================================================================
# APPLICATIONS
# =============================================================================


class ApplicationListView(SessionViewMixin, ListView):
    """List of applications from parties."""

    model = SessionApplication
    template_name = "session/neu/antraege.html"
    context_object_name = "applications"
    paginate_by = 20
    permission_required = "view_applications"
    im_bereich = LISTE

    def get_queryset(self):
        # Mit Geltungsbereich (Issue #773) nur die Anträge darin
        qs = super().get_queryset().filter(self.session_permissions.antrag_q())
        qs = qs.select_related(
            "submitting_organization", "target_organization", "origin_organization", "lead_department"
        ).order_by("-submitted_at")

        # Filter by status
        status = self.request.GET.get("status")
        if status:
            qs = qs.filter(status=status)

        # Filter by type
        app_type = self.request.GET.get("type")
        if app_type:
            qs = qs.filter(application_type=app_type)

        # Geschäftsgang (Issue #1769): federführendes Amt und Antwortfrist
        if amt := self.request.GET.get("department"):
            qs = qs.filter(lead_department=uuid_param(amt)) if uuid_param(amt) else qs.none()
        frist = self.request.GET.get("deadline")
        if frist in ("overdue", "soon"):
            heute = timezone.localdate()
            qs = qs.exclude(status__in=SessionApplication.FINAL_STATUSES).order_by("response_due", "-submitted_at")
            if frist == "overdue":
                qs = qs.filter(response_due__lt=heute)
            else:
                qs = qs.filter(response_due__range=(heute, heute + BALD_FAELLIG))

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
        context["departments"] = _aemter(self.session_tenant)
        context["gefiltert"] = any(
            self.request.GET.get(name) for name in ("q", "status", "type", "department", "deadline")
        )
        return context


class MyApplicationsView(ApplicationListView):
    """Arbeitsvorrat „Meine Ämter“ (Issue #1769): Anträge, die ein eigenes Amt führt oder zu denen es gefragt ist."""

    def get_queryset(self):
        eigene = geschaeftsgang_service.meine_antraege(self.session_user).order_by().values("pk")
        return (
            super()
            .get_queryset()
            .filter(pk__in=eigene)
            .order_by(F("response_due").asc(nulls_last=True), "submitted_at")
        )

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            nur_meine=True, my_departments=sortiert(aemter_mit_namen(self.session_user), "name"), **kwargs
        )


def _aemter(tenant: Any) -> list[SessionOrganization]:
    """Aktive Ämter des Mandanten nach Namen (verschlüsselt, deshalb im Speicher sortiert)."""
    return sortiert(
        SessionOrganization.objects.filter(tenant=tenant, organization_type="department", is_active=True), "name"
    )


class ApplicationDetailView(SessionViewMixin, DetailView):
    """Application detail view."""

    model = SessionApplication
    template_name = "session/neu/antrag.html"
    context_object_name = "application"
    pk_url_kwarg = "application_id"
    permission_required = "view_applications"
    im_bereich = AM_OBJEKT

    def get_queryset(self):
        # Was die Person nicht sehen darf, gibt es für sie nicht (404)
        qs = super().get_queryset().filter(self.session_permissions.antrag_q())
        return qs.select_related(
            "submitting_organization",
            "target_organization",
            "received_by__user",
            "origin_organization",
            "lead_department__parent",
            "response_period",
            "answer_file",
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Created papers from this application – nichtöffentliche nur mit NÖ-Sichtrecht
        context["created_papers"] = self.object.created_papers.visible_to(self.session_permissions)
        # Anhänge aus mandari Work (#584) nach der Anlagenregel; die Antwort der Verwaltung steht bei der Bearbeitung
        context["application_files"] = [
            f
            for f in self.object.files.select_related("paper").order_by("created_at")
            if f.pk != self.object.answer_file_id and file_service.file_visible(self.session_permissions, f)
        ]
        context["bearbeitung"] = self._bearbeitung()
        # Abgelehnte, zurückgezogene und umgewandelte Anträge werden nicht (erneut) umgewandelt
        # Ob die neue Vorlage im Geltungsbereich liegt, prüft der Befehl (Issue #773)
        context["can_convert"] = conversion_blocker(self.object) is None and self.session_permissions.moeglich(
            "vorlage.anlegen"
        )
        return context

    def _bearbeitung(self) -> dict[str, Any]:
        """Geschäftsgang (Issue #1769): Stationen, Zwischenstand und was die angemeldete Person tun darf."""
        antrag = self.object
        eigene = geschaeftsgang_service.aemter(self.session_user)
        steuert = geschaeftsgang_service.darf_steuern(antrag, self.session_permissions, eigene)
        stationen = list(antrag.stations.select_related("department", "completed_by__user"))
        beteiligt = False
        for station in stationen:
            zustaendig = station.is_active and station.department_id in eigene
            beteiligt = beteiligt or zustaendig
            station.kann_abgeben = zustaendig or (steuert and station.status == station.REQUESTED)
            station.schritt = f"complete-{station.pk}"
            station.vertritt = eigene.get(station.department_id) if zustaendig else None
        meldungen = list(antrag.progress.select_related("department"))
        geltend = meldungen[0] if meldungen and meldungen[0].ended_at is None else None
        belegt = {s.department_id for s in stationen if s.status == s.REQUESTED} | {antrag.lead_department_id}
        offen = antrag.is_open
        return {
            "steuert": steuert,
            "stationen": stationen,
            "liegt_bei": [station.department for station in stationen if station.is_active],
            "offene_stationen": any(station.status == station.REQUESTED for station in stationen),
            "zwischenstand": geltend,
            "fruehere": [meldung for meldung in meldungen if meldung != geltend],
            "kann_anfordern": steuert and offen,
            "kann_melden": offen and (steuert or beteiligt),
            "kann_antworten": steuert and (offen or antrag.status == antrag.ANSWERED),
            "aemter": [amt for amt in _aemter(self.session_tenant) if amt.pk not in belegt]
            if steuert and offen
            else [],
            "wartegruende": WARTEGRUENDE,
            "vertritt": eigene.get(antrag.lead_department_id),
        }


class ApplicationWorkflowView(ApplicationDetailView):
    """
    Schritt im Geschäftsgang (Issue #1769): Formular lesen, Befehl aufrufen, zurück zum Antrag.

    Eine Ablehnung zeigt die Seite mit den Eingaben und der Meldung am Formular, damit kein Text verloren geht.
    """

    http_method_names = ["post"]
    #: Schritt in der Adresse → Befehl und Bestätigung
    SCHRITTE = {
        "request": (schritte.ANFORDERN, "Stellungnahme angefordert."),
        "complete": (schritte.ABGEBEN, "Stellungnahme abgegeben."),
        "cancel": (schritte.ZURUECKZIEHEN, "Anforderung zurückgezogen."),
        "report": (schritte.ZWISCHENSTAND, "Zwischenstand gespeichert."),
        "retract": (schritte.ZWISCHENSTAND_LOESCHEN, "Zwischenstand zurückgenommen."),
        "answer": (schritte.ANTWORTEN, "Antwort gespeichert. Die Bearbeitung ist abgeschlossen."),
    }

    def post(self, request, *args, **kwargs):
        schritt = kwargs["action"]
        if schritt not in self.SCHRITTE:
            raise Http404
        self.object = self.get_object()
        name, bestaetigung = self.SCHRITTE[schritt]
        inhalt = _schritt(self.object, schritt, request.POST)
        datei = request.FILES.get("datei") if schritt == "answer" else None
        ergebnis = _mit_datei(request, name, inhalt, datei) if datei else ausfuehren(request, name, inhalt)
        if ergebnis.ok:
            messages.success(request, bestaetigung)
            return redirect(
                "session:application_detail", tenant_slug=self.session_tenant.slug, application_id=self.object.pk
            )
        offen = f"complete-{request.POST.get('station', '')}" if schritt == "complete" else schritt
        context = self.get_context_data(eingabe=request.POST, offen=offen, meldung=ergebnis.meldung)
        context["gewaehlte_aemter"] = request.POST.getlist("departments")
        return self.render_to_response(context, status=422)


def _schritt(antrag: SessionApplication, schritt: str, daten: QueryDict) -> dict[str, Any]:
    """Formular eines Schritts in der Form seines Vertrags; leere freiwillige Angaben bleiben weg."""
    texte = {
        name: daten[name].strip()
        for name in ("question", "opinion", "result", "message", "waiting_reason")
        if daten.get(name, "").strip()
    }
    if schritt in ("complete", "cancel"):
        return {"station": daten.get("station", ""), **texte}
    if schritt == "retract":
        return {"progress": daten.get("progress", "")}
    inhalt: dict[str, Any] = {"application": str(antrag.pk)}
    if schritt == "answer":
        inhalt["text"] = daten.get("text", "").strip()
        if daten.get("answered_on"):
            inhalt["answered_on"] = daten["answered_on"]
        return inhalt
    inhalt |= texte
    if schritt == "request":
        inhalt |= {
            "departments": daten.getlist("departments"),
            "after_open": daten.get("after_open") == "1",
            "due_on": daten.get("due_on") or None,
        }
    elif "expected_on" in daten:
        inhalt["expected_on"] = daten["expected_on"] or None
    return inhalt


class ApplicationProcessView(SessionViewMixin, UpdateView):
    """Antrag bearbeiten (Status, Zuständigkeiten, Fristen, Notizen): Formular lesen, Befehl aufrufen."""

    model = SessionApplication
    template_name = "session/neu/antrag_bearbeiten.html"
    fields = [
        "status",
        "lead_department",
        "origin_organization",
        "response_due",
        "expected_on",
        "target_organization",
        "processing_notes",
    ]
    pk_url_kwarg = "application_id"
    permission_required = "process_applications"
    im_bereich = AM_OBJEKT

    def get_queryset(self):
        return super().get_queryset().filter(self.session_permissions.antrag_q())

    def post(self, request, *args, **kwargs):
        # Prüfen, sperren und speichern tut der Befehl; bei einer Ablehnung zeigt die Seite das Formular mit Fehlern
        self.object = self.get_object()
        ergebnis = ausfuehren(
            request,
            befehle.BEARBEITEN,
            _bearbeitung(self.object, request.POST, zuweisen=self.has_permission("antrag.zuweisen")),
        )
        if ergebnis.ok:
            messages.success(request, "Antrag wurde aktualisiert.")
            return redirect(self.get_success_url())
        form = self.get_form()
        ergebnis.in_formular(form)
        return self.render_to_response(self.get_context_data(form=form, eingabe=request.POST))

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        form.fields["target_organization"].queryset = SessionOrganization.objects.filter(
            tenant=self.session_tenant, is_active=True
        )
        gremien = SessionOrganization.objects.filter(tenant=self.session_tenant, is_active=True)
        form.fields["lead_department"].queryset = gremien.filter(organization_type="department")
        form.fields["origin_organization"].queryset = gremien.exclude(organization_type="department")
        self._nur_eigene(form)
        form.fields["lead_department"].empty_label = "Noch nicht festgelegt"
        form.fields["origin_organization"].empty_label = "Keine Angabe"
        for name in ("target_organization", "lead_department", "origin_organization"):
            auswahl_sortieren(form.fields[name], "name")  # Name verschlüsselt (#1695)
        # „In Vorlage umgewandelt“ setzt nur die Umwandlung: Die Auswahl bietet nur, was der Befehl annimmt
        erlaubt = manual_statuses(form.instance)
        feld = form.fields["status"]
        feld.choices = [(wert, text) for wert, text in feld.choices if wert in erlaubt]
        return form

    def _nur_eigene(self, form):
        """
        Mit Geltungsbereich (Issue #773) nur Zuständigkeiten, mit denen der Antrag im eigenen Bereich bleibt: über das
        Amt oder über das Gremium. Hält ihn schon das eine, ist das andere frei wählbar.
        """
        recht, zugriff, antrag = "antrag.zuweisen", self.session_permissions, form.instance
        felder = {"lead_department": AMT, "target_organization": GREMIUM}
        haelt = [
            feld
            for feld, art in felder.items()
            if str(getattr(antrag, f"{feld}_id")) in zugriff.kontext.kennungen(recht, art)
        ]
        if len(haelt) == 1:
            bisher = [getattr(antrag, f"{haelt[0]}_id")]
            nur_im_bereich(form, haelt[0], zugriff, recht, felder[haelt[0]], bestand=bisher)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Status-Verlauf: alle Stufen, auch die nicht von Hand wählbaren
        context["status_steps"] = SessionApplication._meta.get_field("status").choices
        context["darf_zuweisen"] = self.has_permission("antrag.zuweisen")
        return context

    def get_success_url(self):
        return reverse(
            "session:application_detail",
            kwargs={
                "tenant_slug": self.session_tenant.slug,
                "application_id": self.object.id,
            },
        )


def _bearbeitung(application: SessionApplication, daten: QueryDict, *, zuweisen: bool) -> dict[str, Any]:
    """
    Formular der Bearbeitung in der Form des Vertrags ``session.application.process``; Amt und Gremien nur mit dem
    Recht zum Zuweisen (ohne es zeigt das Formular die Felder nicht).
    """
    zuweisung = ("target_organization", "lead_department", "origin_organization") if zuweisen else ()
    return {
        "application": str(application.pk),
        "status": daten.get("status", ""),
        **{name: daten.get(name) or None for name in zuweisung},
        "response_due": daten.get("response_due") or None,
        "expected_on": daten.get("expected_on") or None,
        "processing_notes": daten.get("processing_notes", "").strip(),
    }


class ApplicationConvertView(SessionViewMixin, TemplateView):
    """Antrag in eine Vorlage umwandeln: Formular lesen, Befehl aufrufen, zur Vorlage weiterleiten."""

    template_name = "session/neu/antrag_umwandeln.html"
    permission_required = ["process_applications", "create_papers"]
    permission_require_all = True
    im_bereich = AM_OBJEKT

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
        sichtbar = SessionApplication.objects.filter(self.session_permissions.antrag_q(), tenant=self.session_tenant)
        return self.bezug(get_object_or_404(sichtbar, pk=self.kwargs["application_id"]))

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
