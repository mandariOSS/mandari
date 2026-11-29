# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Motion/Antrag views for the Work module.
"""

import logging

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic import TemplateView, View

logger = logging.getLogger("apps.work.motions")


import contextlib

from apps.common import schriften
from apps.common.mixins import WorkViewMixin
from apps.common.params import int_param, uuid_param
from apps.common.uploads import MB, PDF, validate_upload
from apps.work.files import attachment_response
from apps.work.rahmen import NeueVorlageMixin, neues_design
from apps.work.sanitize import safe_editor_html

from ..forms import (
    MotionTemplateForm,
)
from ..models import (
    Motion,
    MotionTemplate,
    MotionType,
    OrganizationLetterhead,
)

#: Briefköpfe sind einseitige PDFs; 10 MB lassen auch hochauflösende Logos zu (#260).
LETTERHEAD_MAX_BYTES = 10 * MB

#: Zahlenfelder des generierten Briefkopfs mit Vorgabe (ungültige Eingaben ergeben die Vorgabe)
_LETTERHEAD_NUMBERS = {
    "content_margin_top": 60,
    "content_margin_left": 25,
    "content_margin_right": 20,
    "content_margin_bottom": 30,
    "font_size": 11,
}


def _letterhead_numbers(post) -> dict[str, int]:
    return {
        feld: int_param(post.get(feld), vorgabe, minimum=0, maximum=1000)
        for feld, vorgabe in _LETTERHEAD_NUMBERS.items()
    }


# =============================================================================
# Settings Views for Motion Types, Templates, and Letterheads
# =============================================================================


class MotionSettingsView(WorkViewMixin, TemplateView):
    """
    Dokumenteinstellungen im bisherigen Erscheinungsbild. Im neuen gibt es seit Issue #1230 nur noch eine Übersicht
    (Einstellungen › Dokumente › Übersicht, ``organization_documents``); diese Adresse leitet dorthin weiter.
    """

    template_name = "work/motions/settings/index.html"
    permission_required = "organization.edit"

    def get(self, request, *args, **kwargs):
        if neues_design(self.organization) and request.GET.get("ansicht") != "bisher":
            return redirect("work:organization_documents", org_slug=self.organization.slug)
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        from apps.work.organization.selectors import letterhead_overview

        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["settings_tab"] = "documents"

        # Get counts
        from apps.tenants.models import Topic

        context["type_count"] = MotionType.objects.filter(organization=self.organization).count()
        context["template_count"] = MotionTemplate.objects.filter(organization=self.organization).count()
        context["letterhead_count"] = OrganizationLetterhead.objects.filter(organization=self.organization).count()
        context["topic_count"] = Topic.objects.filter(organization=self.organization).count()

        # Branding-Kachel: Logo/Farben aus tenants + Briefkopf-Status
        context.update(letterhead_overview(self.organization))
        return context


class MotionTypeListView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """List and manage document types."""

    template_name = "work/motions/settings/types.html"
    neue_vorlage = "work/motions/settings/neu/typen.html"
    permission_required = "organization.edit"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["settings_tab"] = "types"

        context["types"] = MotionType.objects.filter(organization=self.organization).order_by("sort_order", "name")

        return context


class MotionTypeCreateView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Create a new document type."""

    template_name = "work/motions/settings/type_form.html"
    neue_vorlage = "work/motions/settings/neu/typ.html"
    permission_required = "organization.edit"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["settings_tab"] = "types"
        context["is_new"] = True
        return context

    def post(self, request, *args, **kwargs):
        name = request.POST.get("name", "").strip()
        slug = request.POST.get("slug", "").strip()
        description = request.POST.get("description", "").strip()
        icon = request.POST.get("icon", "file-text").strip()
        color = request.POST.get("color", "blue").strip()
        requires_approval = request.POST.get("requires_approval") == "on"
        is_submittable = request.POST.get("is_submittable") == "on"
        is_default = request.POST.get("is_default") == "on"
        default_checklist = [
            line.strip() for line in request.POST.get("default_checklist", "").splitlines() if line.strip()
        ]

        if not name or not slug:
            messages.error(request, "Name und Kurzname sind erforderlich.")
            return self.render_to_response(self.get_context_data(**kwargs))

        # Check uniqueness
        if MotionType.objects.filter(organization=self.organization, slug=slug).exists():
            messages.error(request, "Ein Typ mit diesem Kurznamen existiert bereits.")
            return self.render_to_response(self.get_context_data(**kwargs))

        # If setting as default, unset others
        if is_default:
            MotionType.objects.filter(organization=self.organization, is_default=True).update(is_default=False)

        MotionType.objects.create(
            organization=self.organization,
            name=name,
            slug=slug,
            description=description,
            icon=icon,
            color=color,
            requires_approval=requires_approval,
            is_submittable=is_submittable,
            is_default=is_default,
            default_checklist=default_checklist,
        )

        messages.success(request, f"Dokumenttyp '{name}' erstellt.")
        return redirect("work:document_type_list", org_slug=self.organization.slug)


class MotionTypeEditView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Edit a document type."""

    template_name = "work/motions/settings/type_form.html"
    neue_vorlage = "work/motions/settings/neu/typ.html"
    permission_required = "organization.edit"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["settings_tab"] = "types"
        context["is_new"] = False

        motion_type = get_object_or_404(MotionType, id=kwargs.get("type_id"), organization=self.organization)
        context["motion_type"] = motion_type
        context["default_checklist_text"] = "\n".join(motion_type.default_checklist or [])
        return context

    def post(self, request, *args, **kwargs):
        motion_type = get_object_or_404(MotionType, id=kwargs.get("type_id"), organization=self.organization)

        motion_type.name = request.POST.get("name", "").strip()
        motion_type.slug = request.POST.get("slug", "").strip()
        motion_type.description = request.POST.get("description", "").strip()
        motion_type.icon = request.POST.get("icon", "file-text").strip()
        motion_type.color = request.POST.get("color", "blue").strip()
        motion_type.requires_approval = request.POST.get("requires_approval") == "on"
        motion_type.is_submittable = request.POST.get("is_submittable") == "on"
        motion_type.default_checklist = [
            line.strip() for line in request.POST.get("default_checklist", "").splitlines() if line.strip()
        ]
        is_default = request.POST.get("is_default") == "on"

        if is_default and not motion_type.is_default:
            MotionType.objects.filter(organization=self.organization, is_default=True).update(is_default=False)
        motion_type.is_default = is_default

        motion_type.save()

        messages.success(request, f"Dokumenttyp '{motion_type.name}' aktualisiert.")
        return redirect("work:document_type_list", org_slug=self.organization.slug)


class MotionTypeDeleteView(WorkViewMixin, View):
    """Delete a document type."""

    permission_required = "organization.edit"

    def post(self, request, *args, **kwargs):
        motion_type = get_object_or_404(MotionType, id=kwargs.get("type_id"), organization=self.organization)

        # Check if type is in use
        if Motion.objects.filter(document_type=motion_type).exists():
            messages.error(
                request,
                f"Dokumenttyp '{motion_type.name}' wird noch verwendet und kann nicht gelöscht werden.",
            )
        else:
            name = motion_type.name
            motion_type.delete()
            messages.success(request, f"Dokumenttyp '{name}' gelöscht.")

        return redirect("work:document_type_list", org_slug=self.organization.slug)


class TopicListView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """
    Einstellungen › Organisation › Themen und Labels (Issue #1230): der Themenkatalog (``organization.edit``), der
    Dokumente ordnet und die Fachgebiete der Mitglieder stellt, und im neuen Erscheinungsbild die Aufgaben-Labels
    (``tasks.manage``, Formular und Dienste der Aufgaben; im Aufgaben-Panel bleibt die Pflege erhalten). Die bisherige
    Vorlage zeigt nur die Themen und bleibt ``organization.edit`` vorbehalten. Jede Aktion prüft ihr eigenes Recht.
    """

    template_name = "work/motions/settings/topics.html"
    neue_vorlage = "work/motions/settings/neu/themen.html"
    permission_required = ["organization.edit", "tasks.manage"]
    permission_require_all = False

    def _darf(self, recht: str) -> bool:
        return bool(self.membership.has_permission(recht))

    def get_context_data(self, **kwargs):
        from apps.tenants.models import Topic
        from apps.work.tasks.models import TaskLabel
        from apps.work.tasks.selectors import labels_for_organization

        darf_themen = self._darf("organization.edit")
        if not darf_themen and not self.neue_ansicht():
            raise PermissionDenied("Fehlende Berechtigung")
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["settings_tab"] = "topics"
        context["darf_themen"] = darf_themen
        context["darf_labels"] = self._darf("tasks.manage")
        context["topics"] = Topic.objects.filter(organization=self.organization) if darf_themen else []
        context["color_choices"] = Topic.COLOR_CHOICES
        if context["darf_labels"]:
            context["labels"] = labels_for_organization(self.organization)
            context["label_farben"] = TaskLabel.COLOR_CHOICES
        return context

    def post(self, request, *args, **kwargs):
        """Neues Thema (Formular ohne ``action``, wie bisher) oder Aufgaben-Label anlegen bzw. löschen."""
        handler, recht = {
            "add_label": (self._add_label, "tasks.manage"),
            "delete_label": (self._delete_label, "tasks.manage"),
        }.get(request.POST.get("action", ""), (self._add_topic, "organization.edit"))
        if not self._darf(recht):
            raise PermissionDenied("Fehlende Berechtigung")
        handler(request)
        return redirect("work:document_topic_list", org_slug=self.organization.slug)

    def _add_topic(self, request):
        """Thema über den Befehl ``work.topic.create`` (``apps/work/befehle/themen.py``, Issue #1590)."""
        from apps.work.befehle import ausfuehren, themen

        name = request.POST.get("name", "").strip()
        inhalt = {"name": name, "color": _themenfarbe(request.POST.get("color"), themen.FARBE)}
        ergebnis = ausfuehren(request, themen.ANLEGEN, inhalt)
        if ergebnis.ok:
            messages.success(request, f"Thema '{name}' erstellt.")
        else:
            messages.error(request, ergebnis.meldung)

    def _add_label(self, request):
        from apps.work.tasks import selectors as task_selectors
        from apps.work.tasks import services as task_services
        from apps.work.tasks.forms import TaskLabelForm

        form = TaskLabelForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Bitte Name und Farbe des Labels angeben.")
            return
        label = form.save(commit=False)
        if label.name.lower() in task_selectors.labels_by_name(self.organization):
            messages.error(request, f"Das Label „{label.name}“ gibt es bereits.")
            return
        task_services.save_label(self.organization, label)
        messages.success(request, f"Label „{label.name}“ angelegt.")

    def _delete_label(self, request):
        from apps.work.tasks import services as task_services
        from apps.work.tasks.models import TaskLabel

        label = get_object_or_404(
            TaskLabel, id=uuid_param(request.POST.get("label_id")), organization=self.organization
        )
        name = label.name
        task_services.delete_label(label)
        messages.success(request, f"Label „{name}“ gelöscht. Aufgaben verlieren nur die Zuordnung.")


def _themenfarbe(farbe: str | None, ersatz: str | None) -> str | None:
    """Farbe aus dem Formular; eine unbekannte gilt wie bisher als ``ersatz`` (``None``: Farbe bleibt)."""
    from apps.tenants.models import Topic

    farbe = (farbe or "").strip()
    return farbe if farbe in dict(Topic.COLOR_CHOICES) else ersatz


class TopicUpdateView(WorkViewMixin, View):
    """Thema ändern (Name, Farbe, Sortierung) über den Befehl ``work.topic.update``."""

    permission_required = "organization.edit"

    def post(self, request, *args, **kwargs):
        from apps.tenants.models import Topic
        from apps.work.befehle import ausfuehren, themen

        topic = get_object_or_404(Topic, id=kwargs.get("topic_id"), organization=self.organization)
        name = request.POST.get("name", "").strip()
        inhalt: dict[str, object] = {"topic": str(topic.pk), "name": name}
        if (farbe := _themenfarbe(request.POST.get("color"), None)) is not None:
            inhalt["color"] = farbe
        # Eine ungültige Sortierung lässt die bisherige stehen
        with contextlib.suppress(TypeError, ValueError):
            inhalt["sort_order"] = int(request.POST.get("sort_order", topic.sort_order))
        ergebnis = ausfuehren(request, themen.AENDERN, inhalt)
        if ergebnis.ok:
            messages.success(request, f"Thema '{name}' aktualisiert.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("work:document_topic_list", org_slug=self.organization.slug)


class TopicDeleteView(WorkViewMixin, View):
    """Thema löschen über den Befehl ``work.topic.delete``."""

    permission_required = "organization.edit"

    def post(self, request, *args, **kwargs):
        from apps.tenants.models import Topic
        from apps.work.befehle import ausfuehren, themen

        topic = get_object_or_404(Topic, id=kwargs.get("topic_id"), organization=self.organization)
        name = topic.name
        ergebnis = ausfuehren(request, themen.LOESCHEN, {"topic": str(topic.pk)})
        if ergebnis.ok:
            messages.success(request, f"Thema '{name}' gelöscht.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("work:document_topic_list", org_slug=self.organization.slug)


class MotionTemplateListView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """List and manage document templates."""

    template_name = "work/motions/settings/templates.html"
    neue_vorlage = "work/motions/settings/neu/vorlagen.html"
    permission_required = "organization.edit"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["settings_tab"] = "templates"

        context["templates"] = (
            MotionTemplate.objects.filter(organization=self.organization)
            .select_related("motion_type", "letterhead")
            .order_by("-is_default", "name")
        )

        return context


class MotionTemplateCreateView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Create a new document template."""

    template_name = "work/motions/settings/template_form.html"
    neue_vorlage = "work/motions/settings/neu/vorlage.html"
    permission_required = "organization.edit"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["settings_tab"] = "templates"
        context["is_new"] = True
        context["form"] = MotionTemplateForm(organization=self.organization)

        context["types"] = MotionType.objects.filter(organization=self.organization, is_active=True)
        context["letterheads"] = OrganizationLetterhead.objects.filter(organization=self.organization, is_active=True)
        return context

    def post(self, request, *args, **kwargs):
        form = MotionTemplateForm(request.POST, organization=self.organization)

        if form.is_valid():
            template = form.save(commit=False)
            template.organization = self.organization

            # Ein Default je Typ: beim Setzen andere Vorlagen desselben Typs zurücksetzen
            if template.is_default:
                MotionTemplate.objects.filter(
                    organization=self.organization, is_default=True, motion_type=template.motion_type
                ).update(is_default=False)

            template.save()
            messages.success(request, f"Vorlage '{template.name}' erstellt.")
            return redirect("work:document_template_list", org_slug=self.organization.slug)

        context = self.get_context_data(**kwargs)
        context["form"] = form
        return self.render_to_response(context)


class MotionTemplateEditView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Edit a document template."""

    template_name = "work/motions/settings/template_form.html"
    neue_vorlage = "work/motions/settings/neu/vorlage.html"
    permission_required = "organization.edit"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["settings_tab"] = "templates"
        context["is_new"] = False

        template = get_object_or_404(MotionTemplate, id=kwargs.get("template_id"), organization=self.organization)
        context["template"] = template
        context["form"] = MotionTemplateForm(instance=template, organization=self.organization)

        context["types"] = MotionType.objects.filter(organization=self.organization, is_active=True)
        context["letterheads"] = OrganizationLetterhead.objects.filter(organization=self.organization, is_active=True)
        return context

    def post(self, request, *args, **kwargs):
        template = get_object_or_404(MotionTemplate, id=kwargs.get("template_id"), organization=self.organization)

        form = MotionTemplateForm(request.POST, instance=template, organization=self.organization)

        if form.is_valid():
            template = form.save(commit=False)

            # Ein Default je Typ: beim Setzen andere Vorlagen desselben Typs zurücksetzen
            if template.is_default:
                MotionTemplate.objects.filter(
                    organization=self.organization, is_default=True, motion_type=template.motion_type
                ).exclude(id=template.id).update(is_default=False)

            template.save()
            messages.success(request, f"Vorlage '{template.name}' aktualisiert.")
            return redirect("work:document_template_list", org_slug=self.organization.slug)

        context = self.get_context_data(**kwargs)
        context["form"] = form
        return self.render_to_response(context)


class MotionTemplateDeleteView(WorkViewMixin, View):
    """Delete a document template."""

    permission_required = "organization.edit"

    def post(self, request, *args, **kwargs):
        template = get_object_or_404(MotionTemplate, id=kwargs.get("template_id"), organization=self.organization)

        # Check if template is in use
        if Motion.objects.filter(template=template).exists():
            messages.error(
                request,
                f"Vorlage '{template.name}' wird noch verwendet und kann nicht gelöscht werden.",
            )
        else:
            name = template.name
            template.delete()
            messages.success(request, f"Vorlage '{name}' gelöscht.")

        return redirect("work:document_template_list", org_slug=self.organization.slug)


class LetterheadListView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """List and manage letterheads."""

    template_name = "work/motions/settings/letterheads.html"
    neue_vorlage = "work/motions/settings/neu/briefkoepfe.html"
    permission_required = "organization.edit"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["settings_tab"] = "letterheads"

        context["letterheads"] = OrganizationLetterhead.objects.filter(organization=self.organization).order_by(
            "-is_default", "name"
        )

        return context


def _generated_letterhead_defaults(organization) -> dict:
    """
    Sinnvolle Vorbelegung für einen generierten Briefkopf aus den Org-Daten
    (Name, Adresse, Kontakt — falls vorhanden).
    """
    address_lines = [line.strip() for line in (organization.address or "").splitlines() if line.strip()]

    contact_parts = []
    if organization.contact_email:
        contact_parts.append(organization.contact_email)
    if organization.contact_phone:
        contact_parts.append(f"Tel. {organization.contact_phone}")
    if organization.website:
        contact_parts.append(organization.website)

    return {
        "sender_line": " · ".join([organization.name] + address_lines),
        "address_block": "\n".join([organization.name] + address_lines),
        "footer_text": " · ".join(contact_parts),
    }


def _schrift_kontext(letterhead: OrganizationLetterhead | None) -> dict:
    """Schriftauswahl des Briefpapier-Formulars (Schriften des Satzes, Issue #1584)."""
    arten = (("serifenlos", "Ohne Serifen"), ("serif", "Mit Serifen"), ("dicktengleich", "Gleiche Zeichenbreite"))
    return {
        "schrift_gruppen": [(name, [s for s in schriften.SCHRIFTEN if s.art == art]) for art, name in arten],
        "schrift_gewaehlt": schriften.aufloesen(letterhead.font_family if letterhead else None).name,
    }


def _letterhead_form_state(letterhead, organization) -> dict:
    """Startwerte des Briefkopf-Formulars für die Alpine-Komponente (json_script, #172)."""
    if letterhead is None:
        defaults = _generated_letterhead_defaults(organization)
        return {
            "kind": "generated",
            "header_logo_enabled": True,
            "accent_color_enabled": True,
            **defaults,
        }
    return {
        "kind": letterhead.kind,
        "header_logo_enabled": letterhead.header_logo_enabled,
        "accent_color_enabled": letterhead.accent_color_enabled,
        "sender_line": letterhead.sender_line,
        "address_block": letterhead.address_block,
        "footer_text": letterhead.footer_text,
    }


class LetterheadCreateView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Create a new letterhead."""

    template_name = "work/motions/settings/letterhead_form.html"
    neue_vorlage = "work/motions/settings/neu/briefkopf.html"
    permission_required = "organization.edit"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["settings_tab"] = "letterheads"
        context["is_new"] = True
        context["letterhead_form"] = _letterhead_form_state(None, self.organization)
        context.update(_schrift_kontext(None))
        return context

    def post(self, request, *args, **kwargs):
        name = request.POST.get("name", "").strip()
        description = request.POST.get("description", "").strip()
        kind = request.POST.get("kind", "pdf")
        if kind not in dict(OrganizationLetterhead.KIND_CHOICES):
            kind = "pdf"
        pdf_file = request.FILES.get("pdf_file")

        if not name:
            messages.error(request, "Name ist erforderlich.")
            return self.render_to_response(self.get_context_data(**kwargs))

        if kind == "pdf":
            if not pdf_file:
                messages.error(request, "Für einen PDF-Briefkopf ist eine PDF-Datei erforderlich.")
                return self.render_to_response(self.get_context_data(**kwargs))
            try:
                validate_upload(pdf_file, allowed=PDF, max_bytes=LETTERHEAD_MAX_BYTES, bezeichnung="Briefkopf-Datei")
            except ValidationError as exc:
                messages.error(request, " ".join(exc.messages))
                return self.render_to_response(self.get_context_data(**kwargs))
        else:
            pdf_file = None

        is_default = request.POST.get("is_default") == "on"
        if is_default:
            OrganizationLetterhead.objects.filter(organization=self.organization, is_default=True).update(
                is_default=False
            )

        OrganizationLetterhead.objects.create(
            organization=self.organization,
            name=name,
            description=description,
            kind=kind,
            pdf_file=pdf_file,
            header_logo_enabled=request.POST.get("header_logo_enabled") == "on",
            sender_line=request.POST.get("sender_line", "").strip(),
            address_block=request.POST.get("address_block", "").strip(),
            footer_text=request.POST.get("footer_text", "").strip(),
            accent_color_enabled=request.POST.get("accent_color_enabled") == "on",
            **_letterhead_numbers(request.POST),
            font_family=schriften.aufloesen(request.POST.get("font_family", "")).name,
            is_default=is_default,
        )

        messages.success(request, f"Briefkopf '{name}' erstellt.")
        return redirect("work:document_letterhead_list", org_slug=self.organization.slug)


class LetterheadEditView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Edit a letterhead."""

    template_name = "work/motions/settings/letterhead_form.html"
    neue_vorlage = "work/motions/settings/neu/briefkopf.html"
    permission_required = "organization.edit"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["settings_tab"] = "letterheads"
        context["is_new"] = False

        context["letterhead"] = get_object_or_404(
            OrganizationLetterhead, id=kwargs.get("letterhead_id"), organization=self.organization
        )
        context["letterhead_form"] = _letterhead_form_state(context["letterhead"], self.organization)
        context.update(_schrift_kontext(context["letterhead"]))
        return context

    def post(self, request, *args, **kwargs):
        letterhead = get_object_or_404(
            OrganizationLetterhead, id=kwargs.get("letterhead_id"), organization=self.organization
        )

        letterhead.name = request.POST.get("name", "").strip()
        letterhead.description = request.POST.get("description", "").strip()

        kind = request.POST.get("kind", letterhead.kind)
        if kind in dict(OrganizationLetterhead.KIND_CHOICES):
            letterhead.kind = kind

        # Handle file upload (optional for edit)
        new_file = request.FILES.get("pdf_file")
        if new_file:
            try:
                validate_upload(new_file, allowed=PDF, max_bytes=LETTERHEAD_MAX_BYTES, bezeichnung="Briefkopf-Datei")
            except ValidationError as exc:
                messages.error(request, " ".join(exc.messages))
                return self.render_to_response(self.get_context_data(**kwargs))
            letterhead.pdf_file = new_file

        if letterhead.kind == "pdf" and not letterhead.pdf_file:
            messages.error(request, "Für einen PDF-Briefkopf ist eine PDF-Datei erforderlich.")
            return self.render_to_response(self.get_context_data(**kwargs))

        # Felder für generierten Briefkopf
        letterhead.header_logo_enabled = request.POST.get("header_logo_enabled") == "on"
        letterhead.sender_line = request.POST.get("sender_line", "").strip()
        letterhead.address_block = request.POST.get("address_block", "").strip()
        letterhead.footer_text = request.POST.get("footer_text", "").strip()
        letterhead.accent_color_enabled = request.POST.get("accent_color_enabled") == "on"

        for feld, wert in _letterhead_numbers(request.POST).items():
            setattr(letterhead, feld, wert)
        letterhead.font_family = schriften.aufloesen(request.POST.get("font_family", "")).name

        is_default = request.POST.get("is_default") == "on"
        if is_default and not letterhead.is_default:
            OrganizationLetterhead.objects.filter(organization=self.organization, is_default=True).update(
                is_default=False
            )
        letterhead.is_default = is_default

        letterhead.save()

        messages.success(request, f"Briefkopf '{letterhead.name}' aktualisiert.")
        return redirect("work:document_letterhead_list", org_slug=self.organization.slug)


class LetterheadDeleteView(WorkViewMixin, View):
    """Delete a letterhead."""

    permission_required = "organization.edit"

    def post(self, request, *args, **kwargs):
        letterhead = get_object_or_404(
            OrganizationLetterhead, id=kwargs.get("letterhead_id"), organization=self.organization
        )

        # Check if letterhead is in use
        in_use = (
            Motion.objects.filter(letterhead=letterhead).exists()
            or MotionTemplate.objects.filter(letterhead=letterhead).exists()
        )

        if in_use:
            messages.error(
                request,
                f"Briefkopf '{letterhead.name}' wird noch verwendet und kann nicht gelöscht werden.",
            )
        else:
            name = letterhead.name
            letterhead.delete()
            messages.success(request, f"Briefkopf '{name}' gelöscht.")

        return redirect("work:document_letterhead_list", org_slug=self.organization.slug)


class LetterheadPreviewView(WorkViewMixin, View):
    """
    Live-Vorschau des generierten Briefkopfs im Briefkopf-Formular.

    Rendert das gemeinsame Partial mit Beispieltext aus den (ungespeicherten)
    Formularwerten (per GET-Parametern).
    """

    permission_required = "organization.edit"

    def get(self, request, *args, **kwargs):
        org = self.organization
        params = request.GET

        logo_url = ""
        if params.get("header_logo_enabled") in ("on", "true", "1"):
            logo = org.effective_logo
            if logo:
                try:
                    logo_url = logo.url
                except ValueError:
                    logo_url = ""

        context = {
            "org_name": org.name,
            "primary_color": org.effective_primary_color,
            "accent_enabled": params.get("accent_color_enabled") in ("on", "true", "1"),
            "logo_url": logo_url,
            "sender_line": params.get("sender_line", "").strip(),
            "address_lines": [line for line in params.get("address_block", "").splitlines() if line.strip()],
            "footer_lines": [line for line in params.get("footer_text", "").splitlines() if line.strip()],
            "show_sample": True,
            "show_footer": True,
        }
        return render(request, "work/motions/_generated_letterhead.html", context)


class LetterheadEditorPreviewView(WorkViewMixin, View):
    """
    HTML-Briefkopf-Vorschau für den Dokument-Editor (kind=generated).

    Der Editor rendert dieses Partial über dem Inhalt statt des
    pdfjs-Overlays.
    """

    permission_required = "motions.view"

    def get(self, request, *args, **kwargs):
        from ..export_service import generated_letterhead_context

        letterhead = get_object_or_404(
            OrganizationLetterhead,
            id=kwargs.get("letterhead_id"),
            organization=self.organization,
            kind="generated",
        )
        context = generated_letterhead_context(letterhead)
        context.update({"show_sample": False, "show_footer": False})
        return render(request, "work/motions/_generated_letterhead.html", context)


class LetterheadFileView(WorkViewMixin, View):
    """
    PDF eines Briefkopfs (Hintergrund im Editor, „Anzeigen“ in den Einstellungen).

    Briefköpfe gehen nicht über ``/media/`` hinaus (apps/work/files.py), sondern nur hier:
    für Mitglieder der eigenen Organisation mit Dokumentrecht (wie die Editor-Vorschau).
    """

    permission_required = "motions.view"

    def get(self, request, *args, **kwargs):
        letterhead = get_object_or_404(
            OrganizationLetterhead.alle, id=kwargs["letterhead_id"], organization=self.organization
        )
        # Dokumenteigenes Briefpapier (#1600) zeigt Teile des Originals (Kopf, Kontaktdaten): nur mit Zugang zum
        # Dokument, nicht für alle mit Dokumentrecht
        if letterhead.dokument_id and not letterhead.dokument.can_access(self.membership):
            raise Http404
        return attachment_response(letterhead.pdf_file, f"{letterhead.name}.pdf", allow_pdf_inline=True)


class MotionTemplatePreviewView(WorkViewMixin, TemplateView):
    """
    Vorschau einer Dokumentvorlage: Inhaltsvorlage + gewählter Briefkopf
    als HTML-Seite (Platzhalter mit Beispielwerten ersetzt).
    """

    template_name = "work/motions/settings/template_preview.html"
    permission_required = "organization.edit"

    def get_context_data(self, **kwargs):
        from django.template.loader import render_to_string

        from ..export_service import apply_placeholders, build_placeholder_values, generated_letterhead_context

        context = super().get_context_data(**kwargs)
        template = get_object_or_404(MotionTemplate, id=kwargs.get("template_id"), organization=self.organization)
        context["template"] = template

        values = build_placeholder_values(self.organization, responsible_name="Erika Musterfrau")
        context["content_html"] = safe_editor_html(apply_placeholders(template.content_template or "", values))
        context["signature_text"] = apply_placeholders(template.signature_block or "", values)

        letterhead = template.letterhead
        context["letterhead_obj"] = letterhead
        context["letterhead_html"] = ""
        if letterhead and letterhead.is_generated:
            lh_context = generated_letterhead_context(letterhead)
            lh_context.update({"show_sample": False, "show_footer": True})
            context["letterhead_html"] = render_to_string("work/motions/_generated_letterhead.html", lh_context)

        return context
