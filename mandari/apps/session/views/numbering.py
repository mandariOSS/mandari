# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einstellungen → Nummernkreise (Issue #150).

Die Verwaltung legt fest, wie Vorlagen- bzw. Drucksachennummern aussehen: Muster, Zählerbereich
(Jahr, Wahlperiode, fortlaufend), Zeitpunkt der Vergabe, Vorlagenarten je Kreis und das Muster
der Unternummern. Presets übernehmen verbreitete Praxis (Bezirksversammlungen, NRW-Kommunen). Der
Startwert ist nur aufwärts verstellbar – so lässt sich beim Umstieg aus einem Altsystem nahtlos
weiterzählen, ohne dass je eine Nummer doppelt entsteht.

Jede Änderung ist ein Befehl (``apps/session/befehle/nummernkreise.py``, Issue #1589): Die View liest das Formular und
ruft den Befehl auf, den auch die Schnittstelle anbietet.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.views import View
from django.views.generic import TemplateView

from apps.common.params import uuid_param

from ..befehle import ausfuehren
from ..befehle import nummernkreise as befehle
from ..models import SessionNumberRange, SessionPaper, SessionTenant
from ..permissions import SessionViewMixin
from ..rahmen import neues_design
from ..services import body_service, numbering_service


def _paper_types() -> dict[str, str]:
    return dict(cast(Any, SessionPaper._meta.get_field("paper_type")).choices)


class NumberingSettingsView(SessionViewMixin, TemplateView):
    template_name = "session/settings/numbering.html"
    permission_required = "manage_settings"

    def get_template_names(self) -> list[str]:
        # Neues Erscheinungsbild je Mandant (Issue #944, Teil 2b); die bisherige Seite bleibt unverändert
        return (
            ["session/neu/einstellungen/nummernkreise.html"]
            if neues_design(self.session_tenant)
            else [self.template_name]
        )

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        ranges: list[Any] = list(
            SessionNumberRange.objects.filter(tenant=self.session_tenant)
            .select_related("body")
            .order_by("-is_active", "order")
        )
        typen = _paper_types()
        for rng in ranges:
            rng.vorschau = numbering_service.preview(rng)
            rng.typ_namen = [typen.get(t, t) for t in rng.paper_types or []]
        context["ranges"] = ranges
        context["paper_types"] = list(typen.items())
        context["reset_choices"] = SessionNumberRange.RESET_CHOICES
        context["assign_choices"] = SessionNumberRange.ASSIGN_CHOICES
        context["presets"] = numbering_service.PRESETS
        # Körperschaft je Kreis (Issue #756): Auswahl erst ab der zweiten aktiven Körperschaft
        context["body_choice"] = body_service.choice(cast(SessionTenant, self.session_tenant))
        return context


class NumberingSaveView(SessionViewMixin, View):
    """POST-Aktionen: Bezeichnung, Kreis speichern, Preset übernehmen, nächste Nummer setzen."""

    http_method_names = ["post"]
    permission_required = "manage_settings"

    @property
    def tenant(self) -> SessionTenant:
        return cast(SessionTenant, self.session_tenant)

    def post(self, request: HttpRequest, tenant_slug: str) -> HttpResponse:
        aktion = request.POST.get("action", "")
        handler: Callable[[HttpRequest], None] | None = {
            "label": self._label,
            "range": self._range,
            "preset": self._preset,
            "next": self._next,
        }.get(aktion)
        if handler is None:
            messages.error(request, "Unbekannte Aktion.")
        else:
            handler(request)
        return redirect("session:settings_numbering", tenant_slug=tenant_slug)

    def _label(self, request: HttpRequest) -> None:
        label = (request.POST.get("reference_label") or "").strip()[:40]
        ergebnis = ausfuehren(request, befehle.BEZEICHNUNG, {"reference_label": label})
        if ergebnis.ok:
            messages.success(request, f"Bezeichnung gespeichert: {label}.")
        else:
            leer = "reference_label" in ergebnis.feldfehler
            messages.error(request, befehle.BEZEICHNUNG_FEHLT if leer else ergebnis.meldung)

    def _get_range(self, raw_id: str | None) -> SessionNumberRange:
        """Kreis des eigenen Mandanten; ungültige Kennung wie unbekannte: 404 statt Serverfehler."""
        return get_object_or_404(SessionNumberRange, pk=uuid_param(raw_id), tenant=self.session_tenant)

    def _range(self, request: HttpRequest) -> None:
        rng_id = request.POST.get("range_id")
        rng = self._get_range(rng_id) if rng_id else None
        typen = set(_paper_types())
        inhalt: dict[str, Any] = {
            "name": (request.POST.get("name") or "").strip()[:100] or "Vorlagen",
            "prefix": (request.POST.get("prefix") or "").strip()[:20],
            "pattern": (request.POST.get("pattern") or "").strip(),
            "reset": request.POST.get("reset", "yearly"),
            "sub_pattern": (request.POST.get("sub_pattern") or "{parent}.{sub}").strip(),
            "assign_on": "release" if request.POST.get("assign_on") == "release" else "create",
            "paper_types": [t for t in request.POST.getlist("paper_types") if t in typen],
            "is_active": request.POST.get("is_active") == "on",
        }
        # Körperschaft (Issue #756): ohne Auswahl im Formular (eine Körperschaft) bleibt sie, wie sie ist
        if "body" in request.POST:
            inhalt["body"] = request.POST.get("body") or None
        if rng is None:
            ergebnis = ausfuehren(request, befehle.KREIS_ANLEGEN, inhalt)
        else:
            ergebnis = ausfuehren(request, befehle.KREIS_AENDERN, {"range": str(rng.pk), **inhalt})
        if ergebnis.quittung is None:
            felder = set(ergebnis.feldfehler)
            if "reset" in felder:
                messages.error(request, befehle.ZAEHLER_UNGUELTIG)
            elif "body" in felder:
                messages.error(request, befehle.KOERPERSCHAFT_UNBEKANNT)
            else:
                messages.error(request, ergebnis.meldung)
            return
        gespeichert = SessionNumberRange.objects.get(pk=ergebnis.quittung.reference)
        messages.success(
            request,
            f"Nummernkreis „{gespeichert.name}“ gespeichert – nächste Nummer {numbering_service.preview(gespeichert)}.",
        )

    def _preset(self, request: HttpRequest) -> None:
        key = request.POST.get("preset", "")
        ergebnis = ausfuehren(request, befehle.VORLAGE_UEBERNEHMEN, {"preset": key})
        if ergebnis.ok:
            messages.success(request, f"Preset „{numbering_service.PRESETS[key].label}“ übernommen.")
        else:
            unbekannt = "preset" in ergebnis.feldfehler
            messages.error(request, befehle.PRESET_UNBEKANNT if unbekannt else ergebnis.meldung)

    def _next(self, request: HttpRequest) -> None:
        rng = self._get_range(request.POST.get("range_id"))
        raw = request.POST.get("next_number") or 0
        try:
            naechste: Any = int(raw)
        except (TypeError, ValueError):
            messages.error(request, befehle.GANZE_ZAHL)
            return
        ergebnis = ausfuehren(request, befehle.WEITERZAEHLEN, {"range": str(rng.pk), "next_number": naechste})
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return
        rng.refresh_from_db()
        messages.success(request, f"Nächste Nummer im Kreis „{rng.name}“: {numbering_service.preview(rng)}.")
