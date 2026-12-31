# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Session views.

Provides views for the Session RIS administration interface.

Anlegen und Ändern einer Sitzung (auch Verschieben und Absagen) sind Befehle aus ``apps.session.befehle.sitzungen``
(Issue #1589), dieselben wie über die gemeinsame Schnittstelle. Das Formular liest nur die Eingaben (Uhrzeiten am Tag der
Zeitumstellung, Auswahl der Gremien); Öffentlichkeit nach Landesrecht, Sitzungsformat und gemeinsame Sitzung prüft der
Befehl, seine Sätze stehen am Feld.
"""

import contextlib
from typing import Any

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Q
from django.shortcuts import redirect
from django.urls import reverse
from django.views.generic import (
    CreateView,
    DetailView,
    ListView,
    UpdateView,
)

from apps.common import local_time
from apps.common.feldverschluesselung import auswahl_sortieren, sortiert, treffer_im_speicher
from apps.common.params import date_param, uuid_param

from .. import echtzeit
from ..ablage import akten
from ..befehle import ausfuehren
from ..befehle import sitzungen as befehle
from ..models import (
    SessionAttendance,
    SessionAttendanceDisruption,
    SessionMeeting,
    SessionOrganization,
    SessionPerson,
    SessionProtocol,
)
from ..permissions import AM_OBJEKT, LISTE, SessionViewMixin
from ..rechte.bereiche import GREMIUM
from ..services import (
    agenda_template_service,
    body_service,
    joint_meeting_service,
    meeting_format_service,
    state_law_service,
)
from ..visibility import consultation_hidden, paper_visible
from .bereich import nur_im_bereich
from .bodies import BodyFilterMixin

# =============================================================================
# MEETINGS
# =============================================================================


def _joint_selected(form) -> set[str]:
    """Gewählte weitere Gremien als Zeichenketten (Formular-Vorbelegung, Issue #317)."""
    return {str(value) for value in (form["joint_organizations"].value() or [])}


MEETING_FORM_FIELDS = [
    "name",
    "organization",
    "joint_organizations",
    "start",
    "end",
    "location",
    "room",
    "is_public",
    # Termin einer nichtöffentlichen Sitzung veröffentlichen (Issue #757)
    "date_public",
    # Sitzungsformat (Issue #138)
    "format",
    "format_reason",
    "public_access_url",
    "public_access_note",
    "invitation_text",
]


def _format_warnings(request, form, ergebnis) -> None:
    """
    Hinweise nach dem Speichern anzeigen: Formatprüfung des Befehls (z. B. nicht eingeordneter Ausschuss) und
    Uhrzeiten, die es am Tag der Zeitumstellung zweimal gibt (Issue #974).
    """
    for warning in [*ergebnis.quittung.data.get("hinweise", []), *local_time.ambiguous_notices(form)]:
        messages.warning(request, warning)


def _inhalt(form) -> dict[str, Any]:
    """Formular in der Form des Vertrags (``session.meeting.create`` bzw. ``.update``)."""
    daten = form.cleaned_data
    inhalt: dict[str, Any] = {
        "organization": str(daten["organization"].pk),
        "joint_organizations": [str(org.pk) for org in daten.get("joint_organizations") or []],
        "start": daten["start"].isoformat(),
        "end": daten["end"].isoformat() if daten.get("end") else None,
        "is_public": bool(daten.get("is_public")),
        "date_public": bool(daten.get("date_public")),
        "format": daten.get("format") or SessionMeeting.FORMAT_PRESENCE,
        "remote_access": str(daten.get("remote_access") or "").strip(),
    }
    for name in befehle.TEXTE:
        if name in daten:
            inhalt[name] = str(daten.get(name) or "").strip()
    if "meeting_state" in daten:
        inhalt["meeting_state"] = daten["meeting_state"]
    if "cancelled" in daten:
        inhalt["cancelled"] = bool(daten["cancelled"])
    return inhalt


class MeetingForm(forms.ModelForm):
    """
    Sitzungsformular mit Sitzungsformat (Issue #138).

    Liest die Eingaben; gespeichert wird über die Befehle ``session.meeting.create`` und ``.update``. Dort wird das
    Format gegen das Landesprofil des Mandanten geprüft (meeting_format_service.check), bei gemeinsamen Sitzungen für
    alle beteiligten Gremien, beim Bearbeiten nur, wenn sich Format, Begründung, Gremien oder der Sitzungstag ändern.
    Der Zugangsweg für Zugeschaltete wird nur verschlüsselt gespeichert und bei Präsenzsitzungen verworfen.
    """

    remote_access = forms.CharField(
        label="Zugangsweg für zugeschaltete Mitglieder",
        required=False,
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    class Meta:
        model = SessionMeeting
        fields = MEETING_FORM_FIELDS
        # Beginn und Ende am Tag der Zeitumstellung (Issue #974): doppelte Stunde mit Hinweis speichern, fehlende
        # Stunde verständlich ablehnen
        field_classes = {"start": local_time.LocalDateTimeField, "end": local_time.LocalDateTimeField}

    def __init__(self, *args, tenant, **kwargs):
        super().__init__(*args, **kwargs)
        self.tenant = tenant
        self.fields["organization"].queryset = SessionOrganization.objects.filter(
            tenant=tenant, is_active=True
        ).exclude(organization_type="department")
        # Mit Körperschaft (Issue #756): Ab der zweiten steht sie neben dem Gremium – ohne Abfrage je Zeile
        self.fields["joint_organizations"].queryset = joint_meeting_service.selectable_organizations(
            tenant
        ).select_related("body")
        # Namen verschlüsselt (#1695): Auswahl nach dem Laden sortiert
        auswahl_sortieren(self.fields["organization"], "name")
        auswahl_sortieren(self.fields["joint_organizations"], "name")
        # Ohne Angabe bleibt es bei der Präsenzsitzung (Importe, ältere Formulare)
        self.fields["format"].required = False
        if self.instance.pk:
            self.fields["remote_access"].initial = self.instance.get_remote_access_decrypted()

    def clean_format(self) -> str:
        return str(self.cleaned_data.get("format") or SessionMeeting.FORMAT_PRESENCE)


class MeetingUpdateForm(MeetingForm):
    """
    Bearbeiten: zusätzlich Status und Absage.

    Status „Abgesagt“ und das Häkchen „Sitzung absagen“ beschreiben dasselbe: Wer nur eines von beiden ändert,
    ändert das andere mit (``SessionMeeting.align_cancellation_input`` im Befehl, wie im Admin).
    """

    class Meta(MeetingForm.Meta):
        fields = [*MEETING_FORM_FIELDS, "meeting_state", "cancelled", "cancellation_reason"]


class MeetingFormMixin:
    """Formular mit Mandant und Kontext für Sitzungsformat und gemeinsame Sitzung."""

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["tenant"] = self.session_tenant
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["joint_selected"] = _joint_selected(context["form"])
        # Körperschaft (Issue #756): Gremien ab der zweiten Körperschaft nach Körperschaft gruppiert – die
        # Sitzung gehört über ihr Gremium zur Körperschaft
        context["body_choice"] = body_service.choice(self.session_tenant)
        context["organization_groups"] = body_service.group_organizations(
            sortiert(context["form"].fields["organization"].queryset, "name"), context["body_choice"]
        )
        context["state_profile"] = self.session_tenant.state_profile
        context["can_manage_settings"] = self.has_permission("manage_settings")
        # Öffentlichkeit je Gremium (Issue #757): Vorgabe und Sperre an den Optionen, das Formular folgt der Auswahl
        tenant = self.session_tenant
        law = state_law_service.effective(tenant.state_profile) if tenant.state_profile is not None else None
        bodies = {body.pk: body for body in body_service.bodies(tenant, include_inactive=True)}
        default_body = next((body for body in bodies.values() if body.is_default), None)
        organizations = sortiert(context["form"].fields["organization"].queryset, "name")
        for org in [*organizations, *(org for _label, orgs in context["organization_groups"] or [] for org in orgs)]:
            publicity = state_law_service.publicity(org, law=law, body=bodies.get(org.body_id) or default_body)
            org.public_code, org.public_locked = ("1" if publicity.public else "0"), publicity.locked
            org.dates_public = "1" if org.publish_dates else "0"
        context["organization_choices"] = organizations
        lead = context["form"].instance.organization if context["form"].instance.organization_id else None
        context["publicity_locked"] = bool(lead is not None and state_law_service.publicity(lead).locked)
        return context


class MeetingListView(BodyFilterMixin, SessionViewMixin, ListView):
    """List of meetings."""

    model = SessionMeeting
    template_name = "session/neu/sitzungen.html"
    context_object_name = "meetings"
    paginate_by = 20
    permission_required = "view_meetings"
    im_bereich = LISTE

    def get_queryset(self):
        qs = super().get_queryset()
        # Gemeinsame Sitzungen (Issue #317) vorab markieren – weitere Gremien nur für diese nachladen
        qs = SessionMeeting.with_joint_flag(qs.select_related("organization")).order_by("-start")

        # Ö/NÖ: Nichtöffentliche Sitzungen nur für Berechtigte
        qs = qs.visible_to(self.session_permissions)

        # Körperschaft (Issue #756) über das federführende Gremium; Filter und Anzeige erst ab der zweiten
        if self.body_choice.active:
            qs = self.filter_body(qs, "organization__").select_related("organization__body")

        # Filter nach Gremium: federführend oder als weiteres Gremium beteiligt (Issue #317)
        org_id = self.request.GET.get("organization")
        if org_id:
            organization = None
            with contextlib.suppress(ValueError, DjangoValidationError):
                organization = SessionOrganization.objects.filter(tenant=self.session_tenant, pk=org_id).first()
            qs = qs.filter(SessionMeeting.organization_q(organization)).distinct() if organization else qs.none()

        # Filter by state
        state = self.request.GET.get("state")
        if state:
            qs = qs.filter(meeting_state=state)

        # Perioden-Filter (Issue #39)
        term_id = self.request.GET.get("term")
        if term_id:
            from ..models import SessionLegislativeTerm
            from .terms import meeting_term_filter

            # Ungültige oder fremde Kennung: kein Treffer statt Serverfehler
            term_uuid = uuid_param(term_id)
            term = (
                SessionLegislativeTerm.objects.filter(tenant=self.session_tenant, pk=term_uuid).first()
                if term_uuid
                else None
            )
            # Sitzungen ohne zugeordnete Wahlperiode zählen über ihr Datum (wie im Archiv)
            qs = qs.filter(meeting_term_filter(term)) if term else qs.none()

        # Filter by date range (ungültige Datumsangaben werden ignoriert)
        date_from = date_param(self.request.GET.get("from"))
        date_to = date_param(self.request.GET.get("to"))
        if date_from:
            qs = qs.filter(start__date__gte=date_from)
        if date_to:
            qs = qs.filter(start__date__lte=date_to)

        # Search
        search = self.request.GET.get("q")
        if search:
            # Name verschlüsselt (#1695): im Speicher gesucht, unter den schon gefilterten Sitzungen
            # Gremiennamen ebenso: Treffer unter den Gremien des Mandanten
            gremien = treffer_im_speicher(
                SessionOrganization.objects.filter(tenant=self.session_tenant), search, "name", "short_name"
            )
            qs = qs.filter(
                Q(pk__in=treffer_im_speicher(qs, search, "name"))
                | Q(organization__in=gremien)
                | Q(joint_organizations__in=gremien)
            ).distinct()

        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        joint_meeting_service.prefetch_joint(context["meetings"])
        context["organizations"] = sortiert(
            SessionOrganization.objects.filter(tenant=self.session_tenant, is_active=True), "name"
        )
        context["organization_groups"] = body_service.group_organizations(context["organizations"], self.body_choice)
        context["meeting_states"] = SessionMeeting._meta.get_field("meeting_state").choices
        # Echtzeit (Issue #1821): Themen der Liste (nichtöffentliche nur mit mandantenweitem NÖ-Recht)
        context["echtzeit_liste"] = echtzeit.themen_der_liste(self.session_tenant.pk, self.session_permissions)

        # Perioden-Filter (Issue #39)
        from ..models import SessionLegislativeTerm

        context["legislative_terms"] = SessionLegislativeTerm.objects.filter(tenant=self.session_tenant)
        context["selected_term"] = self.request.GET.get("term", "")
        return context


class MeetingDetailView(SessionViewMixin, DetailView):
    """Meeting detail view."""

    model = SessionMeeting
    template_name = "session/neu/sitzung.html"
    context_object_name = "meeting"
    pk_url_kwarg = "meeting_id"
    permission_required = "view_meetings"
    im_bereich = AM_OBJEKT

    def get_queryset(self):
        qs = super().get_queryset()
        # Ö/NÖ: Nichtöffentliche Sitzungen nur für Berechtigte
        qs = qs.visible_to(self.session_permissions)
        # Gemeinsame Sitzung (Issue #317): weitere Gremien nur laden, wenn es welche gibt. Mandant und Niederschrift
        # gleich mit: Teilnahmeart und Landesprofil lesen den Mandanten, Sperre und Seitenleiste die Niederschrift
        return SessionMeeting.with_joint_flag(
            qs.select_related("organization", "tenant", "protocol", "created_by__user")
        )

    def get_context_data(self, **kwargs):
        from ..services import agenda_service

        context = super().get_context_data(**kwargs)
        meeting = self.object

        # Agenda items — Ö/NÖ-gruppiert, NÖ-Teil nur für Berechtigte
        can_view_np = self.session_permissions.sieht_noe_sitzung(meeting)
        agenda = agenda_service.grouped_agenda(
            meeting, include_non_public=can_view_np, kreis=self.session_permissions.kreis
        )
        context["agenda_public"] = agenda["public"]
        context["agenda_non_public"] = agenda["non_public"]
        # Genehmigte Niederschrift: Tagesordnung und Anwesenheit sind gesperrt – keine Bearbeitungsknöpfe
        protocol = getattr(meeting, "protocol", None)
        context["protocol_locked"] = protocol is not None and protocol.is_locked
        context["agenda_can_edit"] = self.has_permission("tagesordnung.bearbeiten") and not context["protocol_locked"]
        # Tagesordnungsvorlagen des Landesprofils, z. B. konstituierende Sitzung (Issue #757) – bis zur Ladung
        planning = self.object.meeting_state in ("draft", "scheduled") and not self.object.invitation_sent_at
        context["agenda_templates"] = (
            agenda_template_service.available(self.session_tenant) if context["agenda_can_edit"] and planning else []
        )
        context["agenda_can_retract"] = self.has_permission("tagesordnung.bearbeiten") and context["protocol_locked"]

        # Lesezugriff auf Nichtöffentliches protokollieren (Issue #221): nur Objekt, nie Inhalt
        if not meeting.is_public or agenda["non_public"]:
            from .. import audit

            audit.log_read(
                self.request,
                meeting,
                tenant=self.session_tenant,
                user=self.session_user,
                changes={"umfang": "nichtöffentliche Sitzung" if not meeting.is_public else "nichtöffentlicher Teil"},
            )

        # Beratungsfolge (Issue #34): Kette je Vorlagen-TOP anzeigen, damit
        # z. B. das Vorberatungsergebnis in der Ratssitzung sichtbar ist.
        from ..models import SessionConsultation

        all_items = []
        for top in context["agenda_public"] + context["agenda_non_public"]:
            all_items.append(top)
            all_items.extend(getattr(top, "children_list", []))
        # Vorlage eines TOPs nur, wenn die Person sie sehen darf – das Sitzungs-NÖ-Recht allein nennt
        # keine nichtöffentliche Vorlage (Nummer, Link, Beratungsfolge)
        permissions = self.session_permissions
        for item in all_items:
            item.paper_visible = item.paper is not None and paper_visible(permissions, item.paper)
        paper_ids = {item.paper_id for item in all_items if item.paper_id and item.paper_visible}
        if paper_ids:
            chains = {}
            stations = (
                SessionConsultation.objects.filter(paper_id__in=paper_ids)
                .select_related("organization", "meeting", "agenda_item__meeting")
                .order_by("paper_id", "order", "created_at")
            )
            for station in stations:
                # Stationen anderer, nichtöffentlicher Beratungen derselben Vorlage: ohne NÖ-Sichtrecht weder
                # Gremium noch Rolle oder Ergebnis (wie auf der Vorlagenseite)
                station.noe_hidden = consultation_hidden(permissions, station)
                chains.setdefault(station.paper_id, []).append(station)
            for item in all_items:
                if item.paper_id and item.paper_visible:
                    item.consultation_chain = chains.get(item.paper_id, [])

        # Attendances (Issue #30): Schnellerfassung, Quorum, Gäste-Ergänzung
        from ..services import attendance_service

        # Teilnahmeart, Störungen und Hinweise des Landesprofils (Issue #139)
        context.update(attendance_service.attendance_panel(meeting))
        context["attendance_can_manage"] = self.has_permission("manage_attendance") and not context["protocol_locked"]
        context["disruption_causes"] = SessionAttendanceDisruption.CAUSE_CHOICES
        if context["attendance_can_manage"]:
            present_ids = meeting.attendances.values_list("person_id", flat=True)
            context["addable_persons"] = sortiert(
                SessionPerson.objects.filter(tenant=self.session_tenant, is_active=True).exclude(pk__in=present_ids),
                "family_name",
                "given_name",
            )
            context["attendance_roles"] = SessionAttendance._meta.get_field("role").choices

        # Files — NÖ-Anlagen nur für Berechtigte sichtbar
        # Ohne erkannten Text: Die Liste zeigt Name, Art und Größe
        files = meeting.files.mit_textstand().defer("text_content").order_by("created_at")
        files = files.visible_to(self.session_permissions)
        context["files"] = list(files)
        # Die öffentliche Fassung der Niederschrift ändert nur der Ablauf der Niederschrift (file_service)
        protocol_file_id = (
            SessionProtocol.objects.filter(meeting=meeting).values_list("public_file_id", flat=True).first()
        )
        for session_file in context["files"]:
            session_file.from_protocol = session_file.pk == protocol_file_id
        context["file_can_edit"] = self.has_permission("edit_meetings")
        # Sitzungsakte in der Ablage (Issue #154): Link „Akte“, nur wenn diese Rechte die Akte zeigen
        context["akte_id"] = (
            akten.sichtbare_akten(self.session_tenant, self.session_permissions)
            .filter(meeting=meeting)
            .values_list("pk", flat=True)
            .first()
        )

        # Sitzungsformat (Issue #138): nur für hybride und digitale Sitzungen oder mit Übertragung
        if meeting.format != SessionMeeting.FORMAT_PRESENCE or meeting.public_access_url or meeting.public_access_note:
            context["format_info"] = meeting_format_service.describe(
                meeting, for_members=self.has_permission("edit_meetings")
            )

        # Protocol
        context["protocol"] = protocol

        # Sitzungsmappe (Issue #218): abrufbare Fassungen – reine Rechteprüfung, Stand lädt per HTMX nach
        from ..services.meeting_package_plan import variants_for

        context["package_variants"] = variants_for(context["permission_checker"].permissions, meeting)

        return context


class MeetingCreateView(MeetingFormMixin, SessionViewMixin, CreateView):
    """Create a new meeting."""

    model = SessionMeeting
    template_name = "session/neu/sitzung_formular.html"
    form_class = MeetingForm
    permission_required = "create_meetings"
    # Das Recht am neuen Objekt prüft der Befehl (Issue #773)
    im_bereich = LISTE

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        for feld in ("organization", "joint_organizations"):
            nur_im_bereich(form, feld, self.session_permissions, "sitzung.anlegen", GREMIUM)
        return form

    def get_initial(self):
        """Aus einem Gremium heraus angelegt (``?organization=``): Gremium und dessen Öffentlichkeit vorbelegen."""
        initial = super().get_initial()
        from apps.common.params import uuid_param

        org_id = uuid_param(self.request.GET.get("organization", ""))
        org = (
            SessionOrganization.objects.filter(tenant=self.session_tenant, is_active=True, pk=org_id).first()
            if org_id
            else None
        )
        if org is not None:
            publicity = state_law_service.publicity(org)
            initial.update(
                organization=org.pk, is_public=publicity.public, date_public=not publicity.public and org.publish_dates
            )
        return initial

    def form_valid(self, form):
        # Die Wahlperiode leitet SessionMeeting.save() aus dem Sitzungsdatum ab (Issue #39) – für jeden Anlageweg
        ergebnis = ausfuehren(self.request, befehle.ANLEGEN, _inhalt(form))
        if ergebnis.quittung is None:
            ergebnis.in_formular(form, regeln_am_feld=True)
            return self.form_invalid(form)
        self.object = SessionMeeting.objects.get(pk=ergebnis.quittung.reference)
        messages.success(self.request, "Sitzung wurde erstellt.")
        _format_warnings(self.request, form, ergebnis)
        # Standard-TOPs des Gremiums, übernommen vom Befehl (Issue #85)
        applied = ergebnis.quittung.data.get("standard_tops", 0)
        if applied:
            messages.info(
                self.request,
                f"{applied} Standard-Tagesordnungspunkt(e) wurden übernommen.",
            )
        return redirect(self.get_success_url())

    def get_success_url(self):
        return reverse(
            "session:meeting_detail",
            kwargs={
                "tenant_slug": self.session_tenant.slug,
                "meeting_id": self.object.id,
            },
        )


class MeetingUpdateView(MeetingFormMixin, SessionViewMixin, UpdateView):
    """Update a meeting."""

    model = SessionMeeting
    template_name = "session/neu/sitzung_formular.html"
    form_class = MeetingUpdateForm
    pk_url_kwarg = "meeting_id"
    permission_required = "edit_meetings"
    im_bereich = AM_OBJEKT

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        # Mit Geltungsbereich (Issue #773) nur eigene Gremien dazu; die bisherigen bleiben wählbar
        bisher = {
            "organization": [form.instance.organization_id],
            "joint_organizations": list(form.instance.joint_organizations.values_list("pk", flat=True))
            if self.session_permissions.nur_im_bereich("sitzung.bearbeiten")
            else [],
        }
        for feld, bestand in bisher.items():
            nur_im_bereich(form, feld, self.session_permissions, "sitzung.bearbeiten", GREMIUM, bestand=bestand)
        return form

    def get_queryset(self):
        qs = super().get_queryset()
        # Ö/NÖ: Nichtöffentliche Sitzungen nur für Berechtigte bearbeitbar
        return qs.visible_to(self.session_permissions)

    def form_valid(self, form):
        # Verschoben: Wahlperiode, Absage und Formatprüfung führt der Befehl nach (Issue #39, #757)
        ergebnis = ausfuehren(self.request, befehle.AENDERN, {"meeting": str(self.object.pk), **_inhalt(form)})
        if not ergebnis.ok:
            ergebnis.in_formular(form, regeln_am_feld=True)
            return self.form_invalid(form)
        messages.success(self.request, "Sitzung wurde aktualisiert.")
        _format_warnings(self.request, form, ergebnis)
        return redirect(self.get_success_url())

    def get_success_url(self):
        return reverse(
            "session:meeting_detail",
            kwargs={
                "tenant_slug": self.session_tenant.slug,
                "meeting_id": self.object.id,
            },
        )
