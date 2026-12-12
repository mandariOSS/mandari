# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Verwaltung von Textbausteinen und Standard-Tagesordnungspunkten (Issue #85).

Textbausteine und Standard-TOPs ändern sich nur über Befehle (``apps/session/befehle/textbausteine.py``, Issue
#1588): Die View liest das Formular und ruft den Befehl auf, den auch die Schnittstelle anbietet. Rechte, Prüfung und
Prüfprotokoll liegen beim Befehl.
"""

from django.contrib import messages
from django.shortcuts import redirect
from django.views import View
from django.views.generic import TemplateView

from apps.common.feldverschluesselung import sortiert

from ..befehle import ausfuehren
from ..befehle.textbausteine import AENDERN, ANLEGEN, LOESCHEN, TOP_AENDERN, TOP_ANLEGEN, TOP_LOESCHEN
from ..models import SessionOrganization, SessionStandardAgendaItem, SessionTextBlock
from ..permissions import SessionViewMixin
from ..rahmen import neues_design
from ..services import textblock_service


class TextblockSettingsView(SessionViewMixin, TemplateView):
    """Übersicht: Standard-TOPs und Textbausteine pflegen."""

    template_name = "session/settings/textblocks.html"
    permission_required = "manage_settings"

    def get_template_names(self):
        # Neues Erscheinungsbild je Mandant (Issue #944, Teil 2b); die bisherige Seite bleibt unverändert
        return (
            ["session/neu/einstellungen/textbausteine.html"]
            if neues_design(self.session_tenant)
            else [self.template_name]
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            {
                "standard_items": textblock_service.in_reihenfolge(
                    SessionStandardAgendaItem.objects.filter(tenant=self.session_tenant).select_related("organization")
                ),
                "text_blocks": SessionTextBlock.objects.filter(tenant=self.session_tenant),
                "organizations": sortiert(
                    SessionOrganization.objects.filter(tenant=self.session_tenant, is_active=True), "name"
                ),
                "placement_choices": SessionStandardAgendaItem.PLACEMENT_CHOICES,
                "category_choices": SessionTextBlock.CATEGORY_CHOICES,
            }
        )
        return context


class _ManageBase(SessionViewMixin, View):
    permission_required = "manage_settings"
    http_method_names = ["post"]

    def _redirect(self):
        return redirect("session:settings_textblocks", tenant_slug=self.session_tenant.slug)

    @staticmethod
    def _parse_order(raw):
        try:
            return max(0, min(9999, int(raw)))
        except (TypeError, ValueError):
            return 0


class StandardItemManageView(_ManageBase):
    """Standard-TOP anlegen, ändern oder löschen: Formular lesen, Befehl aufrufen, Ergebnis melden."""

    def post(self, request, tenant_slug):
        item_id = request.POST.get("item_id") or None

        if request.POST.get("action") == "delete":
            ergebnis = ausfuehren(request, TOP_LOESCHEN, {"standard_agenda_item": item_id})
            if ergebnis.ok:
                messages.success(request, "Standard-TOP gelöscht.")
            else:
                messages.error(request, ergebnis.meldung)
            return self._redirect()

        name = request.POST.get("name", "").strip()[:500]
        if not name:
            messages.error(request, "Bitte einen Betreff angeben.")
            return self._redirect()

        inhalt = {
            "name": name,
            "organization": request.POST.get("organization", "").strip() or None,
            "placement": request.POST.get("placement", "start"),
            "order": self._parse_order(request.POST.get("order")),
            "is_public": request.POST.get("is_public") == "1",
            "is_active": request.POST.get("is_active", "1") == "1",
        }
        if item_id:
            ergebnis = ausfuehren(request, TOP_AENDERN, {"standard_agenda_item": item_id, **inhalt})
            erfolg = f"Standard-TOP „{name}“ gespeichert."
        else:
            ergebnis = ausfuehren(request, TOP_ANLEGEN, inhalt)
            erfolg = f"Standard-TOP „{name}“ angelegt."
        if ergebnis.ok:
            messages.success(request, erfolg)
        else:
            messages.error(request, ergebnis.meldung)
        return self._redirect()


class TextblockManageView(_ManageBase):
    """Textbaustein anlegen, ändern oder löschen: Formular lesen, Befehl aufrufen, Ergebnis melden."""

    def post(self, request, tenant_slug):
        block_id = request.POST.get("block_id") or None

        if request.POST.get("action") == "delete":
            ergebnis = ausfuehren(request, LOESCHEN, {"textblock": block_id})
            if ergebnis.ok:
                messages.success(request, "Textbaustein gelöscht.")
            else:
                messages.error(request, ergebnis.meldung)
            return self._redirect()

        title = request.POST.get("title", "").strip()
        inhalt = {
            "title": title,
            "content": request.POST.get("content", "").strip(),
            "category": request.POST.get("category", "general"),
            "order": _zahl(request.POST.get("order")),
            "is_active": request.POST.get("is_active", "1") == "1",
        }
        if block_id:
            ergebnis = ausfuehren(request, AENDERN, {"textblock": block_id, **inhalt})
            erfolg = f"Textbaustein „{title}“ gespeichert."
        else:
            ergebnis = ausfuehren(request, ANLEGEN, inhalt)
            erfolg = f"Textbaustein „{title}“ angelegt."
        if ergebnis.ok:
            messages.success(request, erfolg)
        else:
            messages.error(request, ergebnis.meldung)
        return self._redirect()


def _zahl(raw):
    """Zahl aus dem Formular; anderes geht unverändert an den Befehl, dessen Vertrag es ablehnt."""
    try:
        return int(raw) if raw not in (None, "") else 0
    except (TypeError, ValueError):
        return raw
