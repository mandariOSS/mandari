# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einstellungen › Vorlagen › Vorlagenarten und Hausvorlagen (Issues #150 und #1774).

Änderungen laufen nur über Befehle (``apps/session/befehle/vorlagenarten.py``): Die Views lesen das Formular und rufen
den Befehl auf, den auch die Schnittstelle anbietet. Die Vorschau einer Hausvorlage zeigt eine Beschlussvorlage mit
Beispielwerten in der Druckansicht der Satz-Kette, mit denselben Seiten wie im Editor und im PDF.
"""

from __future__ import annotations

import uuid
from typing import Any, cast

from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.views import View
from django.views.generic import TemplateView

from apps.common import schriften
from apps.common.feldverschluesselung import sortiert

from ..befehle import ausfuehren
from ..befehle.vorlagenarten import ART_AENDERN, ART_ANLEGEN, HAUS_AENDERN, HAUS_ANLEGEN, HAUS_LOESCHEN
from ..models import (
    VORLAGENARTEN,
    SessionConsultation,
    SessionHouseTemplate,
    SessionNumberRange,
    SessionOrganization,
    SessionPaperKind,
    SessionTenant,
)
from ..permissions import SessionViewMixin
from ..services import dokumentvorlagen, hausvorlage_service, vorlage_ausgabe, vorlagenart_service

#: Stationen der Standard-Beratungsfolge im Formular
STATIONEN_IM_FORMULAR = 6


def _zahl(roh: Any, standard: int, unten: int, oben: int) -> int:
    try:
        return max(unten, min(oben, int(roh)))
    except (TypeError, ValueError):
        return standard


class _Basis(SessionViewMixin):
    permission_required = "manage_settings"

    @property
    def mandant(self) -> SessionTenant:
        """Mandant der Anfrage; ``SessionViewMixin.dispatch`` setzt ihn, bevor eine Methode der View läuft."""
        return cast(SessionTenant, self.session_tenant)


# =============================================================================
# Vorlagenarten
# =============================================================================


class PaperKindListView(_Basis, TemplateView):
    """Vorlagenarten des Mandanten mit Kürzel, Grundart, Hausvorlage und Nummernkreis."""

    template_name = "session/neu/einstellungen/vorlagenarten.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        arten = vorlagenart_service.arten(self.mandant, nur_aktive=False)
        context.update(
            {
                "arten": [{"art": art, "kuerzel": vorlagenart_service.kuerzel(art)} for art in arten],
                "grundarten": VORLAGENARTEN,
            }
        )
        return context


class PaperKindCreateView(_Basis, View):
    """Neue Art zu einer Grundart; danach ihr Formular."""

    http_method_names = ["post"]

    def post(self, request: Any, tenant_slug: str) -> HttpResponse:
        inhalt = {"paper_type": request.POST.get("paper_type", ""), "name": request.POST.get("name", "").strip()}
        ergebnis = ausfuehren(request, ART_ANLEGEN, inhalt)
        if not ergebnis.ok or ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return redirect("session:settings_paper_kinds", tenant_slug=tenant_slug)
        messages.success(request, "Vorlagenart angelegt.")
        return redirect("session:settings_paper_kind", tenant_slug=tenant_slug, kind_id=ergebnis.quittung.reference)


class PaperKindEditView(_Basis, TemplateView):
    """Formular einer Vorlagenart: Angaben, Abschnitte mit Pflicht, Pflichtangaben und Standard-Beratungsfolge."""

    template_name = "session/neu/einstellungen/vorlagenart.html"

    def art(self) -> SessionPaperKind:
        art: SessionPaperKind = get_object_or_404(
            SessionPaperKind.objects.filter(tenant=self.session_tenant), pk=self.kwargs["kind_id"]
        )
        return art

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        art = self.art()
        regeln = vorlagenart_service.regeln(art, art.paper_type)
        hausvorlage = hausvorlage_service.fuer_art(art, self.mandant)
        katalog = list(hausvorlage.abschnitte) + [
            a for a in hausvorlage_service.STANDARD_ABSCHNITTE if hausvorlage.abschnitt(a.key) is None
        ]
        gewaehlt = list(regeln.abschnitte)
        abschnitte = [
            {
                "abschnitt": a,
                "aktiv": a.key in gewaehlt,
                "position": gewaehlt.index(a.key) + 1 if a.key in gewaehlt else "",
                "pflicht": a.key in regeln.pflichtabschnitte,
            }
            for a in sorted(katalog, key=lambda a: gewaehlt.index(a.key) if a.key in gewaehlt else 99)
        ]
        stationen = [{"gremium": s.gremium, "rolle": s.rolle} for s in regeln.beratungsfolge]
        stationen += [{"gremium": "", "rolle": "preliminary"}] * max(0, STATIONEN_IM_FORMULAR - len(stationen))
        context.update(
            {
                "art": art,
                "kuerzel_vorgabe": vorlagenart_service.VORGABEN.get(
                    art.paper_type, vorlagenart_service.VORGABEN["other"]
                ).kuerzel,
                "abschnitte": abschnitte,
                "pflichtangaben": [
                    (feld, label, feld in regeln.pflichtangaben)
                    for feld, label in vorlagenart_service.PFLICHTANGABEN.items()
                ],
                "stationen": stationen,
                "rollen": SessionConsultation.ROLE_CHOICES,
                "gremien": sortiert(
                    SessionOrganization.objects.filter(tenant=self.session_tenant, is_active=True), "name"
                ),
                "nummernkreise": sortiert(
                    SessionNumberRange.objects.filter(tenant=self.session_tenant, is_active=True), "name"
                ),
                "hausvorlagen": SessionHouseTemplate.objects.filter(tenant=self.session_tenant),
            }
        )
        return context

    def post(self, request: Any, tenant_slug: str, kind_id: Any) -> HttpResponse:
        art = self.art()
        post = request.POST
        gewaehlt = []
        for key in post.getlist("abschnitt"):
            gewaehlt.append((_zahl(post.get(f"position_{key}"), 99, 1, 99), key))
        abschnitte = [key for _, key in sorted(gewaehlt)]
        stationen = []
        for gremium, rolle in zip(post.getlist("station_gremium"), post.getlist("station_rolle"), strict=False):
            if gremium:
                stationen.append({"organization": gremium, "role": rolle or "preliminary"})
        inhalt = {
            "paperkind": str(art.pk),
            "name": post.get("name", "").strip(),
            "short_name": post.get("short_name", "").strip(),
            "number_range": post.get("number_range") or None,
            "house_template": post.get("house_template") or None,
            "sections": abschnitte or None,
            "required_sections": [k for k in post.getlist("pflicht") if k in abschnitte] or None,
            "required_fields": post.getlist("pflichtangabe") or None,
            "consultations": stationen or None,
            "order": _zahl(post.get("order"), art.order, 0, 999),
            "is_active": post.get("is_active") == "1",
        }
        ergebnis = ausfuehren(request, ART_AENDERN, inhalt)
        if ergebnis.ok:
            messages.success(request, "Vorlagenart gespeichert.")
            return redirect("session:settings_paper_kinds", tenant_slug=tenant_slug)
        messages.error(request, ergebnis.meldung)
        return redirect("session:settings_paper_kind", tenant_slug=tenant_slug, kind_id=art.pk)


# =============================================================================
# Hausvorlagen
# =============================================================================


class HouseTemplateListView(_Basis, TemplateView):
    """Hausvorlagen des Mandanten (ohne eigene die eingebaute) und die Word-Vorlagen je Dokumentart."""

    template_name = "session/neu/einstellungen/hausvorlagen.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        hausvorlagen = list(SessionHouseTemplate.objects.filter(tenant=self.session_tenant))
        context.update(
            {
                "hausvorlagen": hausvorlagen,
                "eingebaut": not any(h.is_default for h in hausvorlagen),
                "dokumente": dokumentvorlagen.uebersicht(self.mandant),
            }
        )
        return context


class HouseTemplateCreateView(_Basis, View):
    """Hausvorlage anlegen (aus der eingebauten Standard-Hausvorlage); danach ihr Formular."""

    http_method_names = ["post"]

    def post(self, request: Any, tenant_slug: str) -> HttpResponse:
        standard = hausvorlage_service.standard(self.session_tenant)
        name = request.POST.get("name", "").strip() or "Hausvorlage"
        inhalt = {
            "name": name[:100],
            "is_default": not SessionHouseTemplate.objects.filter(tenant=self.session_tenant, is_default=True).exists(),
            "sender_line": standard.sender_line[:200],
            "sections": [a.als_dict() for a in hausvorlage_service.STANDARD_ABSCHNITTE],
            "info_fields": list(hausvorlage_service.STANDARD_INFOFELDER),
        }
        ergebnis = ausfuehren(request, HAUS_ANLEGEN, inhalt)
        if not ergebnis.ok or ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return redirect("session:settings_house_templates", tenant_slug=tenant_slug)
        messages.success(request, f"Hausvorlage „{name}“ angelegt.")
        return redirect(
            "session:settings_house_template", tenant_slug=tenant_slug, template_id=ergebnis.quittung.reference
        )


class HouseTemplateEditView(_Basis, TemplateView):
    """Formular einer Hausvorlage: Briefkopf, Seite, Infoblock und Gliederung; daneben der Weg zur Vorschau."""

    template_name = "session/neu/einstellungen/hausvorlage.html"

    def hausvorlage(self) -> SessionHouseTemplate:
        modell: SessionHouseTemplate = get_object_or_404(
            SessionHouseTemplate.objects.filter(tenant=self.session_tenant), pk=self.kwargs["template_id"]
        )
        return modell

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        modell = self.hausvorlage()
        hv = hausvorlage_service.aus_modell(modell)
        context.update(
            {
                "modell": modell,
                "hv": hv,
                "schriften": schriften.SCHRIFTEN,
                "infofelder": [(k, label, k in hv.info_fields) for k, label in hausvorlage_service.INFOFELDER.items()],
                "abschnitte": [*hv.abschnitte, hausvorlage_service.Abschnitt("", "")],
                "platzhalter": hausvorlage_service.PLATZHALTER,
            }
        )
        return context

    def post(self, request: Any, tenant_slug: str, template_id: Any) -> HttpResponse:
        modell = self.hausvorlage()
        post = request.POST
        abschnitte = []
        keys, titel, muster = post.getlist("a_key"), post.getlist("a_titel"), post.getlist("a_muster")
        pflicht, weg = set(post.getlist("a_pflicht")), set(post.getlist("a_weg"))
        for key, ueberschrift, text in zip(keys, titel, muster, strict=False):
            key = key.strip().lower()
            if not key or key in weg:
                continue
            abschnitte.append(
                {"key": key, "title": ueberschrift.strip(), "required": key in pflicht, "template_text": text}
            )
        inhalt = {
            "housetemplate": str(modell.pk),
            "name": post.get("name", "").strip(),
            "is_default": post.get("is_default") == "1",
            "show_logo": post.get("show_logo") == "1",
            "sender_line": post.get("sender_line", "").strip(),
            "header_text": post.get("header_text", "").strip(),
            "footer_text": post.get("footer_text", "").strip(),
            "font": post.get("font", ""),
            "font_size": _zahl(post.get("font_size"), modell.font_size, 8, 16),
            "margin_top": _zahl(post.get("margin_top"), modell.margin_top, 5, 60),
            "margin_right": _zahl(post.get("margin_right"), modell.margin_right, 5, 60),
            "margin_bottom": _zahl(post.get("margin_bottom"), modell.margin_bottom, 5, 60),
            "margin_left": _zahl(post.get("margin_left"), modell.margin_left, 5, 60),
            "info_fields": post.getlist("infofeld"),
            "sections": abschnitte or None,
        }
        ergebnis = ausfuehren(request, HAUS_AENDERN, inhalt)
        if ergebnis.ok:
            messages.success(request, "Hausvorlage gespeichert.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("session:settings_house_template", tenant_slug=tenant_slug, template_id=modell.pk)


class HouseTemplateDeleteView(_Basis, View):
    http_method_names = ["post"]

    def post(self, request: Any, tenant_slug: str, template_id: Any) -> HttpResponse:
        ergebnis = ausfuehren(request, HAUS_LOESCHEN, {"housetemplate": str(template_id)})
        if ergebnis.ok:
            messages.success(request, "Hausvorlage gelöscht.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("session:settings_house_templates", tenant_slug=tenant_slug)


class HouseTemplatePreviewView(_Basis, View):
    """Vorschau: Beschlussvorlage mit Beispielwerten in der Druckansicht (eingebaute Standard-Hausvorlage: ``standard``)."""

    http_method_names = ["get"]

    def get(self, request: Any, tenant_slug: str, template_id: str) -> HttpResponse:
        if template_id == "standard":
            hv = hausvorlage_service.standard(self.session_tenant)
        else:
            try:
                kennung = uuid.UUID(template_id)
            except ValueError as fehler:
                raise Http404 from fehler
            hv = hausvorlage_service.aus_modell(
                get_object_or_404(SessionHouseTemplate.objects.filter(tenant=self.session_tenant), pk=kennung)
            )
        vorschau = vorlage_ausgabe.vorschau(hv, self.mandant)
        kontext = {
            "title": f"Vorschau {hv.name}",
            "konfig": vorschau["konfig"],
            "inhalt": vorschau["inhalt"],
            "paket": False,
            "zusatz_css": [vorlage_ausgabe.STIL],
        }
        return TemplateResponse(request, "satz/druck.html", kontext)
