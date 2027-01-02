# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Session views.

Provides views for the Session RIS administration interface.

Enthält auch den Vorlagen-Freigabelauf (Issue #33): Entwurf ->
Mitzeichnung/Prüfung -> Freigabe bzw. Zurückweisung mit Kommentar,
Arbeitsvorrat „Meine zu prüfenden Vorlagen" und E-Mail-Benachrichtigungen.
Jede/r mit der Berechtigung approve_papers kann freigeben; seit Issue #222
gelten zusätzlich das Vier-Augen-Prinzip (je Mandant schaltbar) und
nutzerbezogene Vertretungen (services/four_eyes_service.py,
services/delegation_service.py).

Vorlagen ändern sich nur über Befehle (``apps/session/befehle/vorlagen.py``, Issue #1589): Die Views lesen das
Formular und rufen den Befehl auf, den auch die Schnittstelle anbietet. Rechte, Prüfung, Ereignisse und E-Mails liegen
beim Befehl.
"""

import logging
from typing import Any

from django.contrib import messages
from django.db.models import Q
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

from apps.common.feldverschluesselung import auswahl_sortieren, sortiert, treffer_im_speicher
from apps.common.params import uuid_param
from hub.commands.problems import RULE_KIND

from .. import echtzeit
from ..ablage import akten
from ..befehle import ausfuehren, vorlagen
from ..models import (
    SessionConsultation,
    SessionMeeting,
    SessionOrganization,
    SessionPaper,
    SessionPerson,
    SessionUser,
)
from ..permissions import AM_OBJEKT, LISTE, SessionViewMixin
from ..rechte.bereiche import AMT
from ..rechte.pruefung import eigener_zugriff
from ..services import (
    agenda_service,
    body_service,
    delegation_service,
    four_eyes_service,
    hausvorlage_service,
    paper_version_service,
    vorlage_ausgabe,
    vorlagen_inhalt,
    vorlagenart_service,
)
from ..visibility import consultation_hidden, paper_visible
from .bereich import nur_im_bereich
from .bodies import BodyFilterMixin
from .nexturl import safe_next_url
from .stufe import StufeFormMixin, neu_vertraulich

logger = logging.getLogger(__name__)


# =============================================================================
# PAPERS
# =============================================================================


class PaperNumberingFormMixin:
    """
    Vorlagennummer im Formular (Issue #150): Die Nummer vergibt der Nummernkreis. Nach der
    Vergabe ist sie unveränderlich; vorher dürfen nur Einstellungsberechtigte eine Nummer
    von Hand setzen (Altbestand aus einem Vorsystem). Der Status wechselt über den Freigabelauf,
    nicht über das Bearbeiten-Formular: Vor der Freigabe bietet und nimmt das Formular keinen
    anderen Status an, danach nur Abschluss und Rücknahme.
    """

    @classmethod
    def allowed_statuses(cls, paper: Any) -> set[str]:
        """Status, die das Formular für diese Vorlage anbietet; der Befehl nimmt dieselben an."""
        return vorlagen.erlaubte_status(paper)

    def _prepare_numbering(self, form: Any) -> Any:
        instance = form.instance
        if "reference" in form.fields:
            if instance.reference or not self.has_permission("manage_settings"):
                del form.fields["reference"]
            else:
                feld = form.fields["reference"]
                feld.required = False
                feld.label = self.session_tenant.reference_label
                feld.help_text = "Leer lassen für die automatische Vergabe – nur für Altbestände ausfüllen."
        if "status" in form.fields:
            # Die Auswahl begrenzt zugleich, was das Formular annimmt (ChoiceField prüft gegen choices)
            erlaubt = self.allowed_statuses(instance)
            feld = form.fields["status"]
            feld.choices = [(wert, text) for wert, text in feld.choices if wert in erlaubt]
        return form

    def _numbering_context(self, context: dict[str, Any]) -> dict[str, Any]:
        from ..services import numbering_service

        paper = getattr(self, "object", None)
        typ = paper.paper_type if paper else "proposal"
        context["reference_label"] = self.session_tenant.reference_label
        body_choice = getattr(self, "body_choice", None)
        if paper is None and body_choice is not None and body_choice.active:
            # Beim Anlegen steht die Körperschaft noch nicht fest: Hinweis je Körperschaft (Issue #756), sofern
            # sich Kreis oder nächste Nummer unterscheiden
            hints = []
            for body in body_choice.bodies:
                probe = SessionPaper(tenant=self.session_tenant, paper_type=typ, body=body)
                rng = numbering_service.range_for(self.session_tenant, typ, body)
                hints.append((body, rng, numbering_service.preview(rng, probe) if rng is not None else ""))
            if len({(rng.pk if rng else None, nummer) for _, rng, nummer in hints}) > 1:
                context["numbering_hint"] = (
                    "Die Nummer kommt aus dem Nummernkreis der Körperschaft – "
                    + "; ".join(f"{body.name}: {self._range_hint(rng, nummer)}" for body, rng, nummer in hints)
                    + "."
                )
                return context
            _, rng, nummer = hints[0]
        else:
            # Vorlage ohne Körperschaft (älteres Image): die, die das Speichern ergänzt
            body = None if paper is None else paper.body if paper.body_id else body_service.body_for_paper(paper)
            rng = numbering_service.range_for(self.session_tenant, typ, body)
            nummer = numbering_service.preview(rng, paper) if rng is not None else ""
        if rng is None:
            context["numbering_hint"] = "Für diese Vorlagenart ist kein Nummernkreis eingerichtet."
        else:
            context["numbering_hint"] = f"Die Nummer wird {self._range_hint(rng, nummer)}."
        return context

    @staticmethod
    def _range_hint(rng: Any, nummer: str) -> str:
        """„beim Speichern vergeben (Nummernkreis „…“, nächste …)“ bzw. „kein Nummernkreis eingerichtet“."""
        if rng is None:
            return "kein Nummernkreis eingerichtet"
        wann = "bei der Freigabe" if rng.assign_on == "release" else "beim Speichern"
        return f"{wann} vergeben (Nummernkreis „{rng.name}“, nächste {nummer})"

    def _save_with_command(self, form: Any, name: str, inhalt: dict[str, Any], erfolg: str) -> Any:
        """Formular an den Befehl geben; Fehler am Feld des Vertrags bzw. am Formular, sonst zur Vorlage."""
        ergebnis = ausfuehren(self.request, name, inhalt)
        if ergebnis.quittung is None:
            ins_formular(ergebnis, form)
            return self.form_invalid(form)
        self.object = SessionPaper.objects.get(pk=ergebnis.quittung.reference)
        messages.success(
            self.request, f"{erfolg} {self.session_tenant.reference_label}: {self.object.display_reference}."
        )
        if neu_vertraulich(form):
            # Vertraulich (Issue #774): zuerst die Frage, wer die Vorlage außer dieser Person sehen darf
            return redirect("session:paper_confidential", tenant_slug=self.session_tenant.slug, paper_id=self.object.pk)
        return redirect(self.get_success_url())


def ins_formular(ergebnis: Any, form: Any) -> None:
    """
    Fehler eines Befehls in das Formular: fachliche Regel mit ganzem Satz an ihr Feld (wie bisher die Prüfung im
    Formular), Verstöße gegen den Vertrag je Feld, alles andere als Fehler des Formulars.
    """
    problem = ergebnis.problem
    if problem is not None and problem.kind == RULE_KIND:
        pointer = str(problem.errors[0].get("pointer", "")) if problem.errors else ""
        feld = pointer.lstrip("/").split("/", 1)[0]
        form.add_error(feld if feld in form.fields else None, problem.detail)
        return
    ergebnis.in_formular(form)


class PaperBodyFormMixin:
    """
    Körperschaft der Vorlage (Issue #756): Auswahl erst ab der zweiten aktiven Körperschaft. Ohne Auswahl folgt
    die Vorlage ihrem federführenden Gremium (SessionPaper.save); nach der Nummernvergabe bleibt sie fest,
    weil der Nummernkreis von ihr abhängt. Ob Körperschaft und Gremium zusammenpassen, prüft der Befehl.
    """

    body_choice = body_service.BodyChoice()

    def _prepare_body(self, form: Any) -> Any:
        self.body_choice = body_service.choice(self.session_tenant)
        if not self.body_choice.active:
            form.fields.pop("body", None)
            return form
        paper = form.instance
        field = form.fields["body"]
        field.queryset = body_service.selectable(self.session_tenant, paper.body_id)
        field.required = False
        field.empty_label = "Wie das federführende Gremium"
        body_service.auswahl_sortieren(field)
        if paper.pk and paper.reference:
            field.disabled = True
            field.help_text = "Fest, seit die Vorlage ihre Nummer hat."
        return form

    def _body_context(self, context: dict[str, Any]) -> dict[str, Any]:
        context["body_choice"] = self.body_choice
        form = context.get("form")
        if self.body_choice.active and form is not None:
            context["main_organization_groups"] = body_service.group_organizations(
                sortiert(form.fields["main_organization"].queryset, "name"), self.body_choice
            )
        return context


def _active_text_blocks(tenant, categories=("resolution", "general")):
    """Aktive Textbausteine für die Editor-Auswahl (Issue #85)."""
    from ..models import SessionTextBlock

    return SessionTextBlock.objects.filter(tenant=tenant, is_active=True, category__in=categories)


class PaperListView(BodyFilterMixin, SessionViewMixin, ListView):
    """List of papers."""

    im_bereich = LISTE

    model = SessionPaper
    template_name = "session/neu/vorlagen.html"
    context_object_name = "papers"
    paginate_by = 20
    permission_required = "view_papers"

    def get_queryset(self):
        qs = super().get_queryset()
        qs = qs.select_related("main_organization", "originator_organization", "originator_person").order_by(
            "-date", "-created_at"
        )

        # Ö/NÖ: Nichtöffentliche Vorlagen nur für Berechtigte
        qs = qs.visible_to(self.session_permissions)

        # Körperschaft (Issue #756): Filter und Anzeige erst ab der zweiten aktiven Körperschaft
        if self.body_choice.active:
            qs = self.filter_body(qs).select_related("body")

        # Filter by type
        paper_type = self.request.GET.get("type")
        if paper_type:
            qs = qs.filter(paper_type=paper_type)

        # Filter by status
        status = self.request.GET.get("status")
        if status:
            qs = qs.filter(status=status)

        # Filter by organization
        org_id = self.request.GET.get("organization")
        if org_id:
            # Ungültige Kennung: kein Treffer statt Serverfehler
            org_uuid = uuid_param(org_id)
            qs = (
                qs.filter(Q(main_organization_id=org_uuid) | Q(originator_organization_id=org_uuid))
                if org_uuid
                else qs.none()
            )

        # Perioden-Filter (Issue #39): Vorlagen über den Zeitraum der Periode
        term_id = uuid_param(self.request.GET.get("term"))
        if term_id:
            from ..models import SessionLegislativeTerm
            from .terms import term_date_filter

            term = SessionLegislativeTerm.objects.filter(tenant=self.session_tenant, pk=term_id).first()
            if term is not None:
                qs = qs.filter(term_date_filter(term))

        # Search
        search = self.request.GET.get("q")
        if search:
            # Betreff und Sachverhalt verschlüsselt (#1695): im Speicher gesucht, unter den schon gefilterten Vorlagen
            qs = qs.filter(
                Q(reference__icontains=search) | Q(pk__in=treffer_im_speicher(qs, search, "name", "main_text"))
            )

        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["organizations"] = sortiert(
            SessionOrganization.objects.filter(tenant=self.session_tenant, is_active=True), "name"
        )
        context["paper_types"] = SessionPaper._meta.get_field("paper_type").choices
        context["paper_statuses"] = SessionPaper._meta.get_field("status").choices
        # Echtzeit (Issue #1821): Themen der Liste (nichtöffentliche nur mit mandantenweitem NÖ-Recht)
        context["echtzeit_liste"] = echtzeit.themen_der_liste(
            self.session_tenant.pk, self.session_permissions, vorlagen=True
        )

        # Perioden-Filter (Issue #39)
        from ..models import SessionLegislativeTerm

        context["legislative_terms"] = SessionLegislativeTerm.objects.filter(tenant=self.session_tenant)
        context["selected_term"] = self.request.GET.get("term", "")
        return context


class PaperDetailView(SessionViewMixin, DetailView):
    """Paper detail view."""

    im_bereich = AM_OBJEKT

    model = SessionPaper
    template_name = "session/neu/vorlage.html"
    context_object_name = "paper"
    pk_url_kwarg = "paper_id"
    permission_required = "view_papers"

    def get_queryset(self):
        qs = super().get_queryset()
        # Ö/NÖ: Nichtöffentliche Vorlagen nur für Berechtigte
        qs = qs.visible_to(self.session_permissions)
        return qs.select_related(
            "main_organization",
            "originator_organization",
            "originator_person",
            "created_by__user",
            "approved_by__user",
            "approved_on_behalf_of__user",
            "content_edited_by__user",
            "source_application",
            "parent_paper",
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        paper = self.object

        # Lesezugriff auf eine nichtöffentliche Vorlage protokollieren (Issue #221): nur Objekt, nie Inhalt
        if not paper.is_public:
            from .. import audit

            audit.log_read(
                self.request,
                paper,
                tenant=self.session_tenant,
                user=self.session_user,
                changes={"umfang": "nichtöffentliche Vorlage"},
            )

        # Files — NÖ-Anlagen nur für Berechtigte sichtbar (zentrale Prüfung, #773)
        permissions = self.session_permissions
        # Ohne erkannten Text: Die Liste zeigt Name, Art und Größe
        dateien = paper.files.visible_to(permissions).mit_textstand().defer("text_content")
        context["files"] = list(dateien.order_by("created_at"))
        context["file_can_edit"] = self.has_permission("edit_papers")
        # Festgeschriebener Inhalt: nur noch Ö/NÖ umstellbar – Hochladen, Ersetzen und Löschen lehnen die
        # Datei-Views ab und werden deshalb gar nicht erst angeboten
        context["file_content_locked"] = paper_version_service.content_locked(paper)
        context["file_content_locked_message"] = paper_version_service.CONTENT_LOCKED_MESSAGE
        # Vorgangsakte in der Ablage (Issue #154): Link „Akte“, nur wenn diese Rechte die Akte zeigen
        context["akte_id"] = (
            akten.sichtbare_akten(self.session_tenant, permissions)
            .filter(paper=paper)
            .values_list("pk", flat=True)
            .first()
        )

        # Beratungshistorie: TOPs, auf denen die Vorlage stand – NÖ-TOPs und TOPs in NÖ-Sitzungen
        # nur mit NÖ-Sichtrecht (sonst erschienen Betreff, Sitzung und Ergebnis)
        context["agenda_items"] = (
            paper.agenda_items.visible_to(permissions)
            .select_related("meeting__organization")
            .order_by("-meeting__start")
        )

        # Beratungsfolge (Issue #34): Stationen + Formulardaten; eine Station auf einem TOP oder in einer Sitzung
        # ohne NÖ-Sichtrecht nur als „nichtöffentliche Beratung“ (ohne Gremium, Rolle und Ergebnis)
        context["consultations"] = list(
            paper.consultations.select_related("organization", "meeting", "agenda_item__meeting").order_by(
                "order", "created_at"
            )
        )
        stationen = context["consultations"]
        for station in stationen:
            station.noe_hidden = consultation_hidden(permissions, station)
            # Vertagt und noch nicht erneut terminiert (Issue #592): keine spätere Station desselben Gremiums
            station.erneut_offen = station.is_deferred and not any(
                s.organization_id == station.organization_id and s.order > station.order for s in stationen
            )
        context["consultation_can_edit"] = self.has_permission("edit_papers")
        context["consultation_can_schedule"] = self.has_permission("vorlage.terminieren")
        # Terminieren erst nach der Freigabe (Issue #721); Stationen planen geht schon im Entwurf
        context["consultation_schedule_blocker"] = agenda_service.scheduling_error(paper)
        # Auch ein Ergebnis von Hand (Station ohne TOP) erst nach der Freigabe: Das Formular sperrt die Auswahl
        context["consultation_result_blocker"] = agenda_service.manual_result_error(paper)

        # Mitzeichnungslauf (Issue #81)
        from ..services import cosign_service

        cosignatures = list(paper.cosignatures.select_related("department", "decided_by__user"))
        for cosignature in cosignatures:
            cosignature.actionable = (
                paper.status == "review"
                and cosign_service.is_actionable(cosignature)
                and cosign_service.can_decide(self.session_user, cosignature)
            )
        context["cosignatures"] = cosignatures
        context["consultation_roles"] = SessionConsultation.ROLE_CHOICES
        context["consultation_results"] = SessionConsultation.RESULT_CHOICES
        if context["consultation_can_edit"] or context["consultation_can_schedule"]:
            context["consultation_organizations"] = sortiert(
                SessionOrganization.objects.filter(tenant=self.session_tenant, is_active=True), "name"
            )
            # Zielsitzungen: kommende (und kürzlich vergangene) Sitzungen;
            # Ö/NÖ: NÖ-Sitzungen nur für Berechtigte wählbar/sichtbar
            from datetime import timedelta

            meetings = SessionMeeting.objects.filter(
                tenant=self.session_tenant,
                cancelled=False,
                start__gte=timezone.now() - timedelta(days=14),
            )
            meetings = meetings.visible_to(self.session_permissions)
            # Gemeinsame Sitzungen (Issue #317): auch Stationen weiterer beteiligter Gremien
            context["consultation_meetings"] = (
                meetings.select_related("organization").prefetch_related("joint_organizations").order_by("start")[:200]
            )

        # Bezüge (Issue #150): Unternummern wie Ergänzung, Neufassung, Antwort – die Bezugsvorlage und
        # Unternummern nur, soweit sie selbst sichtbar sind
        context["child_papers"] = list(paper.child_papers.visible_to(permissions).order_by("sub_number", "created_at"))
        parent = paper.parent_paper
        context["parent_paper"] = parent if parent is not None and paper_visible(permissions, parent) else None
        context["relation_choices"] = SessionPaper.RELATION_CHOICES
        context["can_create_papers"] = self.has_permission("create_papers")
        # Vier-Augen-Prinzip und Vertretung (Issue #222): Hinweis statt wirkungslosem Knopf
        context["darf_freigeben"] = self.has_permission("vorlage.freigeben")
        context["darf_zurueckweisen"] = self.has_permission("vorlage.zurueckweisen")
        if paper.status == "review" and context["darf_freigeben"]:
            context["freigabe"] = four_eyes_service.evaluate(four_eyes_service.PROCESS_PAPER, paper, self.session_user)

        # Fassungen (Issue #226): neueste und beschlossene Fassung für die Seitenleiste
        context.update(paper_version_service.detail_context(paper, permissions))
        # Dokument im Hauslayout (Issue #150): Abschnitte statt Sachverhalt und Beschlussvorschlag, sobald es eines gibt
        context["dokument_abschnitte"] = (
            vorlage_ausgabe.mappe_abschnitte(vorlage_ausgabe.dokument(paper)) if paper.content_html else []
        )
        return context


class PaperChildCreateView(SessionViewMixin, View):
    """
    Unternummer anlegen (Issue #150): Ergänzung, Neufassung, Änderungsantrag, Antwort oder
    Beschlussempfehlung zu einer Vorlage. Die neue Vorlage bekommt sofort die Unternummer der
    Bezugsvorlage (z. B. 22-0593.1) und öffnet sich zur Bearbeitung.
    """

    http_method_names = ["post"]
    permission_required = "create_papers"
    im_bereich = AM_OBJEKT

    def post(self, request, tenant_slug, paper_id):
        qs = SessionPaper.objects.filter(tenant=self.session_tenant)
        qs = qs.visible_to(self.session_permissions)
        parent = self.bezug(get_object_or_404(qs, pk=paper_id))
        relation = request.POST.get("relation_type", "")
        ergebnis = ausfuehren(request, vorlagen.UNTERNUMMER, {"paper": str(parent.pk), "relation_type": relation})
        if ergebnis.quittung is None:
            # Ohne gültige Auswahl lehnt der Vertrag ab; die Seite nennt dann die fehlende Auswahl
            meldung = "Bitte die Art des Bezugs wählen." if "relation_type" in ergebnis.feldfehler else ergebnis.meldung
            messages.error(request, meldung)
            return redirect("session:paper_detail", tenant_slug=tenant_slug, paper_id=parent.id)
        child = SessionPaper.objects.get(pk=ergebnis.quittung.reference)
        label = dict(SessionPaper.RELATION_CHOICES)[relation]
        messages.success(
            request, f"{label} angelegt – {self.session_tenant.reference_label} {child.display_reference}."
        )
        return redirect("session:paper_edit", tenant_slug=tenant_slug, paper_id=child.id)


#: Text der Vorlage, solange sie kein Dokument im Hauslayout hat (danach leitet der Editor sie ab, Issue #150)
TEXTFELDER_OHNE_DOKUMENT = ("main_text", "resolution_text")


def _ohne_dokumentfelder(form: Any) -> Any:
    """
    Vorlage mit Dokument (Editor, Issue #150): Sachverhalt und Beschlussvorschlag nur noch im Editor, der Hinweis zu
    den finanziellen Auswirkungen auch, wenn das Dokument einen Abschnitt dafür hat.
    """
    html = form.instance.content_html
    if html:
        for feld in TEXTFELDER_OHNE_DOKUMENT:
            form.fields.pop(feld, None)
        if vorlagen_inhalt.hat_abschnitt(html, hausvorlage_service.FINANZEN):
            form.fields.pop("financial_impact_note", None)
    return form


def _vorlagenart_kontext(context: dict[str, Any], tenant: Any, paper: Any) -> dict[str, Any]:
    """
    Auswahl der Vorlagenart (Issue #150) nur, wenn es zu einer Grundart mehrere aktive Arten gibt; sonst folgt die Art
    dem Typ.
    """
    arten = vorlagenart_service.arten(tenant)
    mehrere = len(arten) > len({art.paper_type for art in arten})
    aktuelle = paper.kind if paper is not None and paper.kind_id else None
    context["vorlagenarten"] = vorlagenart_service.auswahl(tenant, aktuelle=aktuelle) if mehrere or aktuelle else []
    context["vorlagenart_wert"] = str(aktuelle.pk) if aktuelle is not None else ""
    return context


def _vorlagenart_aus_formular(request: Any, paper: Any, inhalt: dict[str, Any]) -> dict[str, Any]:
    """Gewählte Vorlagenart an den Befehl (nur, wenn das Formular die Auswahl zeigt und sie sich ändert)."""
    if "kind" not in request.POST:
        return inhalt
    wert = request.POST.get("kind", "")
    bisher = str(paper.kind_id) if paper is not None and paper.kind_id else ""
    if wert != bisher:
        inhalt["kind"] = wert or None
    return inhalt


def _auswahl_des_mandanten(form: Any, tenant: Any) -> None:
    """Gremien, Urheber und federführendes Amt der Vorlage: nur aktive Einträge des Mandanten (Anlegen, Bearbeiten)."""
    gremien = SessionOrganization.objects.filter(tenant=tenant, is_active=True)
    form.fields["main_organization"].queryset = gremien
    form.fields["originator_organization"].queryset = gremien
    form.fields["originator_person"].queryset = SessionPerson.objects.filter(tenant=tenant, is_active=True)
    auswahl_sortieren(form.fields["originator_person"], "family_name", "given_name")  # Namen verschlüsselt
    form.fields["lead_department"].queryset = gremien.filter(organization_type="department")
    # „Betrifft Ortschaft“ (Issue #761) nur, wenn der Mandant Ortsräte führt; eine schon gewählte bleibt wählbar
    ortschaft = Q(is_active=True)
    if form.instance.pk and not form.instance._state.adding:
        ortschaft |= Q(pk__in=form.instance.local_councils.values("pk"))
    ortsraete = SessionOrganization.objects.filter(ortschaft, tenant=tenant, organization_type="local_council")
    if ortsraete:
        form.fields["local_councils"].queryset = ortsraete
        form.fields["local_councils"].required = False
        auswahl_sortieren(form.fields["local_councils"], "name")
    else:
        del form.fields["local_councils"]
    # Namen verschlüsselt (#1695): Auswahl nach dem Laden sortiert
    for feld in ("main_organization", "originator_organization", "lead_department"):
        auswahl_sortieren(form.fields[feld], "name")


class PaperCreateView(StufeFormMixin, PaperBodyFormMixin, PaperNumberingFormMixin, SessionViewMixin, CreateView):
    """Create a new paper."""

    # Das Recht am neuen Objekt prüft der Befehl (Issue #773)
    im_bereich = LISTE

    model = SessionPaper
    template_name = "session/neu/vorlage_formular.html"
    fields = [
        "body",
        "reference",
        "name",
        "paper_type",
        "main_text",
        "resolution_text",
        "is_public",
        "is_confidential",
        "date",
        "deadline",
        "main_organization",
        "local_councils",
        "lead_department",
        "has_financial_impact",
        "financial_impact_note",
        "originator_organization",
        "originator_person",
    ]
    permission_required = "create_papers"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["text_blocks"] = _active_text_blocks(self.session_tenant)
        _vorlagenart_kontext(context, self.session_tenant, None)
        return self._body_context(self._numbering_context(context))

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        _auswahl_des_mandanten(form, self.session_tenant)
        nur_im_bereich(form, "lead_department", self.session_permissions, "vorlage.anlegen", AMT)
        return self._prepare_body(self._prepare_numbering(form))

    def form_valid(self, form):
        inhalt = vorlagen.inhalt_aus_formular(form, _gesendete_felder(form))
        _vorlagenart_aus_formular(self.request, None, inhalt)
        return self._save_with_command(form, vorlagen.ANLEGEN, inhalt, "Vorlage wurde erstellt.")

    def get_success_url(self):
        return reverse(
            "session:paper_detail",
            kwargs={
                "tenant_slug": self.session_tenant.slug,
                "paper_id": self.object.id,
            },
        )


class PaperReviewListView(BodyFilterMixin, SessionViewMixin, ListView):
    """Arbeitsvorrat „Meine zu prüfenden Vorlagen" (Status: In Prüfung)."""

    model = SessionPaper
    template_name = "session/neu/zu_pruefen.html"
    context_object_name = "papers"
    paginate_by = 50
    permission_required = "approve_papers"
    im_bereich = LISTE

    def get_queryset(self):
        qs = super().get_queryset().filter(status="review")
        qs = qs.visible_to(self.session_permissions).filter(self.session_permissions.recht_q("vorlage.freigeben"))
        # Körperschaft (Issue #756): Filter und Anzeige erst ab der zweiten aktiven Körperschaft
        if self.body_choice.active:
            qs = self.filter_body(qs).select_related("body")
        return qs.select_related("main_organization", "created_by__user").order_by("created_at")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Vier-Augen-Prinzip und Vertretung (Issue #222) je Vorlage
        eigene = eigener_zugriff(self.session_user)
        for paper in context["papers"]:
            paper.freigabe = four_eyes_service.evaluate(
                four_eyes_service.PROCESS_PAPER, paper, self.session_user, eigene=eigene
            )
        context["my_delegations"] = delegation_service.incoming(self.session_user)
        # Freigeben (auch in Vertretung) geht ohne „Vorlagen sehen“; die Vorlage selbst öffnet sich dann nicht
        context["can_view_papers"] = "view_papers" in self.session_permissions.irgendwo_menge
        return context


class PaperWorkflowView(SessionViewMixin, View):
    """
    Freigabelauf-Aktionen (Issue #33):

    - submit:  Entwurf -> In Prüfung (Vorlage zur Freigabe vorlegen),
               benachrichtigt alle Freigabeberechtigten per E-Mail
    - approve: In Prüfung -> Freigegeben (setzt approved_by/approved_at)
    - reject:  In Prüfung -> Entwurf (Zurückweisung mit Kommentar),
               benachrichtigt die/den Erstellenden

    Jede Aktion ist ein Befehl (``session.paper.submit``, ``approve``, ``reject``) und wird im Audit-Log
    nachvollziehbar protokolliert.
    """

    http_method_names = ["post"]
    im_bereich = AM_OBJEKT

    ACTION_PERMS = {
        "submit": "vorlage.einreichen",
        "approve": "vorlage.freigeben",
        "reject": "vorlage.zurueckweisen",
    }

    def check_view_permissions(self):
        from django.core.exceptions import PermissionDenied

        action = self.kwargs.get("action")
        permission = self.ACTION_PERMS.get(action)
        if permission is None:
            raise PermissionDenied("Unbekannte Aktion")
        self.permission_required = permission
        self.check_permissions()

    BEFEHLE = {"submit": vorlagen.VORLEGEN, "approve": vorlagen.FREIGEBEN, "reject": vorlagen.ZURUECKWEISEN}

    def post(self, request, tenant_slug, paper_id, action):
        # Prüfen, Statuswechsel samt Mitzeichnungskette und E-Mails nach dem Festschreiben übernimmt der Befehl
        qs = SessionPaper.objects.filter(tenant=self.session_tenant)
        qs = qs.visible_to(self.session_permissions)
        paper = self.bezug(get_object_or_404(qs, pk=paper_id))
        inhalt = {"paper": str(paper.pk)}
        if action == "reject":
            inhalt["comment"] = request.POST.get("comment", "").strip()
        ergebnis = ausfuehren(request, self.BEFEHLE[action], inhalt)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return self._redirect(paper)
        daten = ergebnis.quittung.data
        paper.refresh_from_db()
        vermerk = _vermerk(daten.get("on_behalf_of"))
        if action == "submit":
            if daten.get("mitzeichnungen"):
                messages.success(
                    request,
                    f"Vorlage {paper.display_reference} wurde zur Freigabe vorgelegt "
                    f"({daten['mitzeichnungen']} Mitzeichnung(en) erforderlich).",
                )
            else:
                messages.success(request, f"Vorlage {paper.display_reference} wurde zur Freigabe vorgelegt.")
        elif action == "approve":
            messages.success(
                request,
                f"Vorlage wurde freigegeben{vermerk} – {self.session_tenant.reference_label} {paper.display_reference}.",
            )
        else:
            messages.success(
                request, f"Vorlage {paper.display_reference} wurde mit Anmerkungen zurückgewiesen{vermerk}."
            )
        return self._redirect(paper)

    def _redirect(self, paper):
        next_url = safe_next_url(self.request, self.session_tenant.slug)
        if next_url:
            return redirect(next_url)
        return redirect(
            "session:paper_detail",
            tenant_slug=self.session_tenant.slug,
            paper_id=paper.id,
        )


def _vermerk(kennung: Any) -> str:
    """„ (in Vertretung für …)“ aus der Kennung der vertretenen Person in der Quittung."""
    if not kennung:
        return ""
    # mandant: Kennung aus der Quittung des Befehls
    vertreten = SessionUser.objects.select_related("user").filter(pk=kennung).first()
    return f" (in Vertretung für {vertreten.user.email})" if vertreten is not None else ""


def _gesendete_felder(form: Any) -> list[str]:
    """Felder, die das Formular dem Befehl gibt: ohne gesperrte (Körperschaft nach der Nummer)."""
    return [name for name, feld in form.fields.items() if not feld.disabled]


class PaperUpdateView(StufeFormMixin, PaperBodyFormMixin, PaperNumberingFormMixin, SessionViewMixin, UpdateView):
    """Update a paper."""

    model = SessionPaper
    template_name = "session/neu/vorlage_formular.html"
    fields = [
        "body",
        "reference",
        "name",
        "paper_type",
        "main_text",
        "resolution_text",
        "is_public",
        "is_confidential",
        "status",
        "date",
        "deadline",
        "main_organization",
        "local_councils",
        "lead_department",
        "has_financial_impact",
        "financial_impact_note",
        "originator_organization",
        "originator_person",
    ]
    pk_url_kwarg = "paper_id"
    permission_required = "edit_papers"
    im_bereich = AM_OBJEKT

    #: Inhaltliche Felder – ab der Vorlage zur Freigabe festgeschrieben (paper_version_service.CONTENT_LOCKED_STATUSES)
    CONTENT_FIELDS = (
        "name",
        "paper_type",
        "main_text",
        "resolution_text",
        "has_financial_impact",
        "financial_impact_note",
    )
    content_locked = False

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["text_blocks"] = _active_text_blocks(self.session_tenant)
        context["content_locked"] = self.content_locked
        context["content_locked_message"] = paper_version_service.CONTENT_LOCKED_MESSAGE
        _vorlagenart_kontext(context, self.session_tenant, self.object)
        return self._body_context(self._numbering_context(context))

    def get_queryset(self):
        qs = super().get_queryset()
        # Ö/NÖ: Nichtöffentliche Vorlagen nur für Berechtigte bearbeitbar
        return qs.visible_to(self.session_permissions)

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        # Stand vor dem Binden: Das Formular schreibt beim Prüfen in form.instance
        self.content_locked = paper_version_service.content_locked(form.instance)
        _auswahl_des_mandanten(form, self.session_tenant)
        # Mit Geltungsbereich (Issue #773) nur die Ämter, unter denen die Vorlage im eigenen Bereich bleibt
        zugriff, bisher = self.session_permissions, [form.instance.lead_department_id]
        nur_im_bereich(form, "lead_department", zugriff, "vorlage.bearbeiten", AMT, bestand=bisher)
        return _ohne_dokumentfelder(self._prepare_body(self._prepare_numbering(form)))

    def form_valid(self, form):
        # Nur geänderte Felder: Festschreibung des Inhalts, Ö/NÖ und Status prüft der Befehl am gespeicherten Stand
        felder = [name for name in _gesendete_felder(form) if name in form.changed_data]
        inhalt = {"paper": str(self.object.pk), **vorlagen.inhalt_aus_formular(form, felder)}
        _vorlagenart_aus_formular(self.request, self.object, inhalt)
        return self._save_with_command(form, vorlagen.AENDERN, inhalt, "Vorlage wurde aktualisiert.")

    def get_success_url(self):
        return reverse(
            "session:paper_detail",
            kwargs={
                "tenant_slug": self.session_tenant.slug,
                "paper_id": self.object.id,
            },
        )
