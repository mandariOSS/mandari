# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vorlageneditor (Issue #150): die Vorlage als ein Dokument wie in Word, im Hauslayout mit echten Seiten.

- ``papers/<id>/dokument/``: Editor mit Briefkopf, Infoblock, festen Abschnitten und Platzhaltern
  (``frontend/alpine/vorlagen-editor.ts``). Ohne Recht zum Bearbeiten oder ab der Vorlage zur Freigabe nur lesend.
- ``…/dokument/speichern/``: speichert über den Befehl ``session.paper.save_content`` (JSON).
- ``…/dokument/import/``: Word-Datei als bereinigtes HTML für den Editor; speichert nichts.
- ``…/dokument/<format>/``: PDF (Satz-Kette, sonst xhtml2pdf), Word, OpenDocument und die Druckansicht.

Sichtbar ist eine Vorlage wie auf ihrer Seite: nichtöffentliche nur mit dem Recht dazu (sonst 404).
"""

from __future__ import annotations

import json
import logging
from typing import Any, cast

from django.core.exceptions import RequestDataTooBig, ValidationError
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.template.response import TemplateResponse
from django.urls import reverse
from django.views import View
from django.views.generic import TemplateView

from ..befehle import ausfuehren
from ..befehle.vorlagen import DOKUMENT_SPEICHERN, pflicht_luecken
from ..models import SessionPaper, SessionTenant, SessionTextBlock
from ..permissions import AM_OBJEKT, LISTE, SessionViewMixin
from ..services import hausvorlage_service, paper_version_service, vorlage_ausgabe, vorlagen_inhalt

logger = logging.getLogger(__name__)

#: Größer, als Django eine Anfrage liest (``DATA_UPLOAD_MAX_MEMORY_SIZE``, wie die Befehlsschnittstelle)
ZU_GROSS = (
    "Das Dokument ist zu groß zum Speichern, meist wegen eingebetteter Bilder. Bitte große Bilder verkleinern "
    "oder als Anlage an die Vorlage hängen."
)

#: Textbausteine im Menü des Editors (Beschlusstexte und allgemeine, ohne Protokolltexte)
BAUSTEIN_KATEGORIEN = ("resolution", "general")


class _VorlageMixin(SessionViewMixin):
    permission_required = "view_papers"
    im_bereich = AM_OBJEKT

    @property
    def mandant(self) -> SessionTenant:
        """Mandant der Anfrage; ``SessionViewMixin.dispatch`` setzt ihn, bevor eine Methode der View läuft."""
        return cast(SessionTenant, self.session_tenant)

    def vorlage(self, paper_id: Any) -> SessionPaper:
        qs = SessionPaper.objects.filter(tenant=self.session_tenant).visible_to(self.session_permissions)
        paper: SessionPaper = get_object_or_404(
            qs.select_related("tenant", "kind", "main_organization", "lead_department", "originator_organization"),
            pk=paper_id,
        )
        self.bezug(paper)
        return paper


def _bausteine(tenant: Any, werte: dict[str, str]) -> list[dict[str, str]]:
    """Aktive Textbausteine mit ersetzten Platzhaltern ({gremium}, {datum}, {vorlage}; {sitzung} bleibt leer)."""
    ersatz = {
        "{gremium}": werte.get("gremium", ""),
        "{datum}": werte.get("datum", ""),
        "{vorlage}": werte.get("vorlagennummer", ""),
        "{sitzung}": "",
    }
    bausteine = []
    for baustein in SessionTextBlock.objects.filter(tenant=tenant, is_active=True, category__in=BAUSTEIN_KATEGORIEN):
        text = str(baustein.content)
        for alt, neu in ersatz.items():
            text = text.replace(alt, neu)
        bausteine.append({"titel": str(baustein.title), "html": vorlagen_inhalt.text_als_html(text)})
    return bausteine


class PaperEditorView(_VorlageMixin, TemplateView):
    """Vorlage als Dokument im Hauslayout bearbeiten (nur lesend ohne Recht oder nach der Vorlage zur Freigabe)."""

    template_name = "session/neu/vorlage_editor.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        # Zuerst die Vorlage: Der Seitenkontext nennt die Rechte, die an ihr gelten
        paper = self.vorlage(kwargs["paper_id"])
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        dok = vorlage_ausgabe.dokument(paper, self.session_permissions)
        darf = "edit_papers" in self.session_permissions
        gesperrt = paper_version_service.content_locked(paper)
        adresse = {"tenant_slug": self.mandant.slug, "paper_id": paper.pk}
        context.update(
            {
                "paper": paper,
                "dok": dok,
                "bearbeitbar": darf and not gesperrt,
                "gesperrt": gesperrt,
                "pflicht": [a.title for a in dok.gliederung if a.required],
                "editor_daten": {
                    "inhalt": dok.html,
                    "stand": vorlagen_inhalt.stand(paper),
                    "konfig": dok.konfig(),
                    "nurLesen": not (darf and not gesperrt),
                    "platzhalter": [
                        {"key": key, "label": label, "wert": dok.werte.get(key, "")}
                        for key, label in hausvorlage_service.PLATZHALTER.items()
                    ],
                    "bausteine": _bausteine(self.mandant, dok.werte) if darf else [],
                    "speichern": reverse("session:paper_editor_save", kwargs=adresse),
                    "import": reverse("session:paper_editor_import", kwargs=adresse),
                },
            }
        )
        return context


class PaperEditorSaveView(_VorlageMixin, View):
    """
    Dokument speichern (JSON ``{"content_html": …, "stand": …}``); Antwort mit neuem Stand und leeren
    Pflichtabschnitten. Hat inzwischen jemand anderes gespeichert, 409 mit Meldung.
    """

    permission_required = "edit_papers"
    http_method_names = ["post"]
    # Das Recht an der Vorlage prüft der Befehl, auch wenn er aus anderem Grund ablehnt (Issue #773)
    im_bereich = LISTE

    def post(self, request: Any, tenant_slug: str, paper_id: Any) -> JsonResponse:
        try:
            daten = json.loads(request.body or b"{}")
        except RequestDataTooBig:
            return JsonResponse({"ok": False, "meldung": ZU_GROSS}, status=413)
        except ValueError:
            return JsonResponse({"ok": False, "meldung": "Ungültige Anfrage."}, status=400)
        html = daten.get("content_html") if isinstance(daten, dict) else None
        if not isinstance(html, str):
            return JsonResponse({"ok": False, "meldung": "Ungültige Anfrage."}, status=400)
        inhalt: dict[str, Any] = {"paper": str(paper_id), "content_html": html}
        if isinstance(daten.get("stand"), str):
            inhalt["stand"] = daten["stand"]
        ergebnis = ausfuehren(request, DOKUMENT_SPEICHERN, inhalt)
        if not ergebnis.ok:
            status = ergebnis.problem.status if ergebnis.problem is not None else 400
            return JsonResponse({"ok": False, "meldung": ergebnis.meldung}, status=status)
        paper = self.vorlage(paper_id)
        stand = ergebnis.quittung.data.get("stand") if ergebnis.quittung is not None else None
        return JsonResponse({"ok": True, "fehlt": pflicht_luecken(paper), "stand": stand})


class PaperWordImportView(_VorlageMixin, View):
    """Word-Datei in den Editor übernehmen: bereinigtes HTML, nach Abschnittsüberschriften verteilt."""

    permission_required = "edit_papers"
    http_method_names = ["post"]

    def post(self, request: Any, tenant_slug: str, paper_id: Any) -> JsonResponse:
        paper = self.vorlage(paper_id)
        if paper_version_service.content_locked(paper):
            return JsonResponse({"ok": False, "meldung": paper_version_service.CONTENT_LOCKED_MESSAGE}, status=409)
        datei = request.FILES.get("datei")
        try:
            ergebnis = vorlage_ausgabe.word_import(datei, vorlage_ausgabe.dokument(paper).gliederung)
        except ValidationError as fehler:
            return JsonResponse({"ok": False, "meldung": " ".join(fehler.messages)}, status=400)
        except ValueError as fehler:
            logger.info("Word-Import in eine Vorlage nicht lesbar: %s", type(fehler.__cause__).__name__)
            return JsonResponse({"ok": False, "meldung": vorlage_ausgabe.WORD_UNLESBAR}, status=400)
        return JsonResponse({"ok": True, **ergebnis})


class PaperDocumentDownloadView(_VorlageMixin, View):
    """PDF, Word, OpenDocument oder Druckansicht der Vorlage im Hauslayout."""

    http_method_names = ["get"]

    def get(self, request: Any, tenant_slug: str, paper_id: Any, format_schluessel: str) -> HttpResponse:
        paper = self.vorlage(paper_id)
        dok = vorlage_ausgabe.dokument(paper, self.session_permissions)
        if format_schluessel == "druck":
            return TemplateResponse(request, "satz/druck.html", vorlage_ausgabe.druck_kontext(dok, paket=False))
        if format_schluessel == "pdf":
            inhalt, content_type, endung = vorlage_ausgabe.pdf(dok), "application/pdf", "pdf"
        elif format_schluessel in vorlage_ausgabe.FORMATE:
            content_type, endung = vorlage_ausgabe.FORMATE[format_schluessel]
            inhalt = vorlage_ausgabe.datei(dok, format_schluessel)
        else:
            raise Http404
        antwort = HttpResponse(inhalt, content_type=content_type)
        antwort["Content-Disposition"] = f'attachment; filename="{dok.dateiname}.{endung}"'
        return antwort
