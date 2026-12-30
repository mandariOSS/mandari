# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einstellungen › Vorlagen › Hausvorlagen: Word-Vorlage je Dokumentart (Issue #1902).

Eine Seite je Art (Einladung, Niederschrift, Beschlussauszug) zum Hochladen, mit Muster, Vorschau und den Platzhaltern.
Geschrieben wird nur über die Befehle ``session.documenttemplate.save`` und ``.delete``
(``apps/session/befehle/dokumentvorlagen.py``). Mit mehreren Körperschaften gilt eine Vorlage für die gewählte
(``?koerperschaft=<kurzname>``).
"""

from __future__ import annotations

import io
from typing import Any, cast
from urllib.parse import urlencode

from django.contrib import messages
from django.http import FileResponse, Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.functional import cached_property
from django.views import View
from django.views.generic import TemplateView

from apps.common import pdf_chromium, pdf_word, wordvorlage

from ..befehle import ausfuehren
from ..befehle.dokumentvorlagen import LOESCHEN, SPEICHERN
from ..models import SessionBody, SessionDocumentTemplate, SessionTenant
from ..permissions import SessionViewMixin
from ..services import body_service, dokumentvorlagen
from ..services.dokumentvorlagen import DOCX, Art
from .files import _mit_datei

OHNE_DATEI = "Bitte wählen Sie eine Word-Datei (.docx) aus."
#: Nach dem Hochladen probiert: Der Dienst läuft, wandelt aber keine Word-Dateien um (Image ohne LibreOffice)
OHNE_PDF = (
    "Als PDF erscheint das Dokument weiter im Layout von mandari: Der PDF-Dienst konnte Ihre Vorlage nicht umwandeln."
)


def will_word(request: HttpRequest) -> bool:
    """``?format=word`` an der Adresse eines PDFs: dasselbe Dokument als Word-Datei."""
    return request.GET.get("format") == "word"


def dokument(daten: bytes, name: str, *, word: bool) -> HttpResponse:
    """Einladung, Niederschrift oder Beschlussauszug zum Herunterladen; ``name`` ohne Endung."""
    antwort = HttpResponse(daten, content_type=DOCX if word else "application/pdf")
    antwort["Content-Disposition"] = f'attachment; filename="{name}.{"docx" if word else "pdf"}"'
    return antwort


class _Basis(SessionViewMixin):
    permission_required = "manage_settings"
    kwargs: dict[str, Any]
    request: HttpRequest

    @property
    def mandant(self) -> SessionTenant:
        return cast(SessionTenant, self.session_tenant)

    @cached_property
    def art(self) -> Art:
        for art in dokumentvorlagen.ARTEN.values():
            if art.adresse == self.kwargs["art"]:
                return art
        raise Http404

    @cached_property
    def koerperschaften(self) -> list[SessionBody]:
        return list(body_service.rangfolge(body_service.bodies(self.mandant)))

    @cached_property
    def body(self) -> SessionBody:
        """Gewählte Körperschaft, sonst die Standardkörperschaft."""
        kurzname = self.request.GET.get("koerperschaft", "")
        treffer = next((body for body in self.koerperschaften if body.slug == kurzname), None)
        return treffer or body_service.default_body(self.mandant)

    @cached_property
    def vorlage(self) -> SessionDocumentTemplate | None:
        return dokumentvorlagen.eigene(self.mandant, self.art.schluessel, self.body.pk)

    def adresse(self, name: str = "settings_document_template", **angaben: str) -> str:
        """Adresse einer Seite zu dieser Art; die Körperschaft geht mit, wenn sie nicht die Standardkörperschaft ist."""
        if not self.body.is_default:
            angaben["koerperschaft"] = self.body.slug
        ziel = reverse(f"session:{name}", kwargs={"tenant_slug": self.mandant.slug, "art": self.art.adresse})
        return f"{ziel}?{urlencode(angaben)}" if angaben else ziel


class DocumentTemplateView(_Basis, TemplateView):
    """Word-Vorlage einer Dokumentart: Stand, Hochladen, Muster, Vorschau und Platzhalter."""

    template_name = "session/neu/einstellungen/dokumentvorlage.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        vorlage = self.vorlage
        context.update(
            {
                "art": self.art,
                "body": self.body,
                "koerperschaften": self.koerperschaften,
                "vorlage": vorlage,
                "hinweise": self._hinweise(vorlage),
                "pdf_dienst": pdf_chromium.verfuegbar(),
                "gruppen": self._gruppen(),
                "url_datei": self.adresse("settings_document_template_file"),
                "url_muster": self.adresse("settings_document_template_file", muster="1"),
                "url_pdf": self.adresse("settings_document_template_preview"),
                "url_word": self.adresse("settings_document_template_preview", format="word"),
                "url_entfernen": self.adresse("settings_document_template_delete"),
            }
        )
        return context

    def _hinweise(self, vorlage: SessionDocumentTemplate | None) -> list[str]:
        if vorlage is None:
            return []
        try:
            return wordvorlage.pruefen(dokumentvorlagen.lesen(vorlage), self.art.katalog).hinweise
        except OSError:
            return ["Die Datei fehlt im Speicher. Bitte laden Sie die Vorlage noch einmal hoch."]

    def _gruppen(self) -> list[tuple[str, str, list[wordvorlage.Platzhalter]]]:
        katalog = self.art.katalog
        gruppen = [("Angaben zum Dokument", "", [p for p in katalog if not p.je_punkt])]
        if je_punkt := [p for p in katalog if p.je_punkt]:
            text = (
                "Setzen Sie sie in eine Tabellenzeile, dann wiederholt sie sich für jeden Tagesordnungspunkt. Für "
                "Fließtext schreiben Sie davor einen Absatz mit {je_top} und danach einen mit {ende_top}."
            )
            gruppen.append(("Angaben je Tagesordnungspunkt", text, je_punkt))
        return gruppen

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        datei = request.FILES.get("datei")
        if datei is None:
            return self.render_to_response(self.get_context_data(fehler=[OHNE_DATEI]))
        inhalt = {"kind": self.art.schluessel, "body": str(self.body.pk)}
        ergebnis = _mit_datei(request, SPEICHERN, inhalt, datei)
        if not ergebnis.ok:
            fehler = ergebnis.feldfehler.get("upload") or [ergebnis.meldung]
            return self.render_to_response(self.get_context_data(fehler=fehler))
        messages.success(request, "Vorlage gespeichert. Ab jetzt entstehen neue Dokumente daraus.")
        self.__dict__.pop("vorlage", None)
        if pdf_chromium.verfuegbar() and self._als_pdf() is None:
            messages.warning(request, OHNE_PDF)
        return redirect(self.adresse())

    def _als_pdf(self) -> bytes | None:
        return _vorschau_pdf(self)


def _vorschau_word(view: _Basis) -> bytes:
    daten = dokumentvorlagen.lesen(view.vorlage) if view.vorlage is not None else None
    return dokumentvorlagen.vorschau(view.art.schluessel, view.mandant, view.body, daten)


def _vorschau_pdf(view: _Basis) -> bytes | None:
    try:
        return pdf_word.docx_zu_pdf(_vorschau_word(view))
    except (pdf_word.WordPdfNichtMoeglichError, OSError):
        return None


class DocumentTemplateFileView(_Basis, View):
    """Eigene Vorlage herunterladen, mit ``?muster=1`` oder ohne eigene das Muster von mandari."""

    http_method_names = ["get"]

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> FileResponse:
        if self.vorlage is not None and "muster" not in request.GET:
            daten, name = dokumentvorlagen.lesen(self.vorlage), self.vorlage.name
        else:
            daten, name = dokumentvorlagen.muster(self.art.schluessel), f"Muster {self.art.titel}.docx"
        return FileResponse(io.BytesIO(daten), as_attachment=True, filename=name, content_type=DOCX)


class DocumentTemplatePreviewView(_Basis, View):
    """Vorschau mit Beispielangaben und dem eigenen Briefkopf: PDF, mit ``?format=word`` als Word-Datei."""

    http_method_names = ["get"]

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> Any:
        name = f"Vorschau {self.art.titel}"
        if will_word(request):
            daten = _vorschau_word(self)
            return FileResponse(io.BytesIO(daten), as_attachment=True, filename=f"{name}.docx", content_type=DOCX)
        pdf = _vorschau_pdf(self)
        if pdf is None:
            messages.error(request, "Die Vorschau als PDF ist gerade nicht möglich. Die Vorschau in Word geht immer.")
            return redirect(self.adresse())
        return FileResponse(io.BytesIO(pdf), filename=f"{name}.pdf", content_type="application/pdf")


class DocumentTemplateDeleteView(_Basis, View):
    """Eigene Vorlage entfernen; danach gilt wieder das Layout von mandari."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ergebnis = ausfuehren(request, LOESCHEN, {"kind": self.art.schluessel, "body": str(self.body.pk)})
        if ergebnis.ok:
            messages.success(request, "Vorlage entfernt. Neue Dokumente erscheinen wieder im Layout von mandari.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect(self.adresse())
