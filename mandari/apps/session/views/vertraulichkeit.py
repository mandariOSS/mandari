# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vertrauliche Unterlagen (Issue #774): Seite „Wer darf das sehen?“ je Vorlage, TOP und Anlage und die Übersicht für die
Administration, falls niemand mehr an eine Unterlage kommt.

Geschrieben wird nur über ``session.confidential_access.save`` und ``.recover``. Die Übersicht zeigt weder Titel noch
Inhalt: Nummer, Sitzung und wer im Kreis steht genügen, um den Zugang wiederherzustellen.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Prefetch
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.views.generic import TemplateView

from apps.common.params import uuid_param

from ..befehle import ausfuehren
from ..befehle import vertraulichkeit as befehle
from ..models import (
    SessionAgendaItem,
    SessionConfidentialAccess,
    SessionFile,
    SessionOrganization,
    SessionPaper,
    SessionRole,
    SessionUser,
)
from ..permissions import SessionViewMixin
from ..services import vertraulichkeit
from .files import _editable_file, _redirect_to_parent, _resolve_target

#: Feld der Seite und des Befehls je Empfängerart
FELDER: Final = {"personen": "users", "rollen": "roles", "gremien": "organizations"}
#: Kennung in der Adresse je Art der Unterlage
KENNUNGEN: Final = {"paper": "paper_id", "agenda_item": "item_id", "file": "file_id"}


def _personen(tenant: Any) -> list[tuple[str, str]]:
    """Aktive Konten des Mandanten nach Namen (Kennung, Name)."""
    konten = SessionUser.objects.filter(tenant=tenant, is_active=True, user__is_active=True).select_related("user")
    return sorted(((str(k.pk), k.user.get_display_name()) for k in konten), key=lambda k: k[1].casefold())


class ConfidentialAccessView(SessionViewMixin, TemplateView):
    """
    „Wer darf das sehen?“ (``art`` je Route): der Kreis mit „Entfernen“, Vorschläge aus dem Ablauf mit „Aufnehmen“ und
    eine Auswahl für alle anderen. Jeder Schritt sendet den vollständigen neuen Kreis.
    """

    template_name = "session/neu/kreis.html"
    #: ``paper``, ``agenda_item`` oder ``file``
    art = ""
    http_method_names = ["get", "post"]

    def _objekt(self) -> Any:
        """Unterlage mit Bearbeitungsrecht (sonst 403), soweit die Person sie sieht (sonst 404)."""
        kennung = self.kwargs[KENNUNGEN[self.art]]
        if self.art == "file":
            return _editable_file(self, kennung)
        return _resolve_target(self, self.art, str(kennung))

    def _zurueck(self, objekt: Any) -> str:
        slug = self.kwargs["tenant_slug"]
        if self.art == "file":
            return str(_redirect_to_parent(slug, objekt).url)
        if self.art == "paper":
            return reverse("session:paper_detail", kwargs={"tenant_slug": slug, "paper_id": objekt.pk})
        return reverse("session:meeting_detail", kwargs={"tenant_slug": slug, "meeting_id": objekt.meeting_id})

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        objekt = self._objekt()
        if not objekt.is_confidential:
            return redirect(self._zurueck(objekt))
        return self.render_to_response(self.get_context_data(objekt=objekt, **kwargs))

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = super().get_context_data(**kwargs)
        objekt = context["objekt"]
        kreis = vertraulichkeit.eintraege(vertraulichkeit.mit_namen(vertraulichkeit.kreis(objekt)))
        schon = {eintrag.kennung for eintrag in kreis}
        gremien = [
            (str(g.pk), g.name, g.organization_type == "department")
            for g in SessionOrganization.objects.filter(tenant=self.session_tenant, is_active=True)
            if str(g.pk) not in schon
        ]
        gremien.sort(key=lambda g: g[1].casefold())
        rollen = SessionRole.objects.filter(tenant=self.session_tenant, is_active=True).values_list("pk", "name")
        context.update(
            art=self.art,
            zurueck=self._zurueck(objekt),
            kreis=kreis,
            folgt=isinstance(objekt, SessionAgendaItem) and vertraulichkeit.abgeleitet(objekt),
            vorschlaege=vertraulichkeit.vorschlaege(objekt),
            freigabe_fehlt=vertraulichkeit.freigabe_fehlt(objekt),
            personen=[k for k in _personen(self.session_tenant) if k[0] not in schon],
            rollen=[(str(pk), name) for pk, name in rollen if str(pk) not in schon],
            aemter=[g for g in gremien if g[2]],
            gremien=[g for g in gremien if not g[2]],
        )
        return context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        objekt = self._objekt()
        hier = redirect(request.path)
        bisher = vertraulichkeit.benannt(objekt)
        kreis = {art: set(getattr(bisher, art)) for art in FELDER}
        art, _, roh = str(request.POST.get("aufnehmen") or request.POST.get("entfernen") or "").partition(":")
        kennung = uuid_param(roh)
        if art not in FELDER or kennung is None:
            messages.error(request, "Bitte eine Person, eine Rolle, ein Amt oder ein Gremium auswählen.")
            return hier
        if request.POST.get("aufnehmen"):
            kreis[art].add(str(kennung))
            erfolg = "Der Kreis ist ergänzt."
        else:
            kreis[art].discard(str(kennung))
            erfolg = "Der Eintrag ist entfernt."
        inhalt = {
            "target_type": self.art,
            "target": str(objekt.pk),
            **{feld: sorted(kreis[name]) for name, feld in FELDER.items()},
        }
        ergebnis = ausfuehren(request, befehle.KREIS_SPEICHERN, inhalt)
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
            return hier
        messages.success(request, erfolg)
        # Wer sich selbst entfernt, sieht die Unterlage nicht mehr: zurück zur Übersicht statt auf eine Seite mit 404
        if not type(objekt)._default_manager.filter(pk=objekt.pk).visible_to(self.session_permissions).exists():
            return redirect("session:dashboard", tenant_slug=self.kwargs["tenant_slug"])
        return hier


@dataclass(frozen=True)
class Unterlage:
    """Zeile der Übersicht: ohne Titel."""

    art: str
    kennung: str
    bezeichnung: str
    kreis: list[vertraulichkeit.Eintrag]
    #: Niemand im Kreis hat noch einen Zugang
    verwaist: bool


class ConfidentialOverviewView(SessionViewMixin, TemplateView):
    """Einstellungen › Datenschutz › Vertrauliches: alle vertraulichen Unterlagen ohne Titel, Verwaiste zuerst."""

    template_name = "session/neu/einstellungen/vertrauliches.html"
    permission_required = "manage_settings"
    JE_SEITE = 50

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = super().get_context_data(**kwargs)
        unterlagen = self._unterlagen()
        seite = Paginator(unterlagen, self.JE_SEITE).get_page(self.request.GET.get("page"))
        selbst = str(self.session_user.pk) if self.session_user is not None else ""
        context.update(
            page_obj=seite,
            is_paginated=seite.has_other_pages(),
            unterlagen=seite.object_list,
            verwaist=sum(1 for u in unterlagen if u.verwaist),
            personen=[k for k in _personen(self.session_tenant) if k[0] != selbst],
        )
        return context

    def _unterlagen(self) -> list[Unterlage]:
        """
        Alles, was einen eigenen Kreis braucht. TOPs, die nur ihrer Vorlage oder ihrem Oberpunkt folgen, fehlen: Ihr
        Zugang hängt an der Vorlage bzw. am Oberpunkt.
        """
        tenant: Any = self.session_tenant
        zeilen = Prefetch(
            "confidential_accesses",
            vertraulichkeit.mit_namen(SessionConfidentialAccess.objects.all()),
            to_attr="zeilen",
        )
        ergebnis = []
        for paper in SessionPaper.objects.filter(tenant=tenant, is_confidential=True).prefetch_related(zeilen):
            ergebnis.append(self._zeile("paper", paper, f"{tenant.reference_label} {paper.display_reference}"))
        punkte: Any = SessionAgendaItem.objects.filter(meeting__tenant=tenant, is_confidential=True)
        for punkt in punkte.select_related("meeting__organization", "paper", "parent").prefetch_related(zeilen):
            if punkt.zeilen or not vertraulichkeit.abgeleitet(punkt):
                ergebnis.append(self._zeile("agenda_item", punkt, _top_bezeichnung(punkt)))
        dateien = SessionFile.objects.filter(tenant=tenant, is_confidential=True)
        for datei in dateien.select_related(
            "paper", "meeting__organization", "agenda_item__meeting__organization"
        ).prefetch_related(zeilen):
            ergebnis.append(self._zeile("file", datei, _anlage_bezeichnung(datei, tenant.reference_label)))
        return sorted(ergebnis, key=lambda u: (not u.verwaist, u.bezeichnung.casefold()))

    @staticmethod
    def _zeile(art: str, objekt: Any, bezeichnung: str) -> Unterlage:
        kreis = vertraulichkeit.eintraege(objekt.zeilen)
        return Unterlage(art, str(objekt.pk), bezeichnung, kreis, all(eintrag.ruht for eintrag in kreis))

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        person = uuid_param(request.POST.get("user"))
        if person is None:
            messages.error(request, "Bitte eine Person auswählen.")
            return redirect(request.path)
        inhalt = {
            "target_type": str(request.POST.get("target_type", "")),
            "target": str(request.POST.get("target", "")),
            "user": str(person),
            "reason": str(request.POST.get("reason", "")).strip(),
        }
        if not inhalt["reason"]:
            messages.error(request, befehle.GRUND_FEHLT)
            return redirect(request.path)
        ergebnis = ausfuehren(request, befehle.WIEDERHERSTELLEN, inhalt)
        if ergebnis.ok:
            messages.success(request, "Die Person gehört jetzt zum Kreis. Der Grund steht im Prüfprotokoll.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect(request.path)


def _sitzung_bezeichnung(meeting: Any) -> str:
    gremium = meeting.organization.name if meeting.organization is not None else "Sitzung"
    return f"{gremium} am {meeting.start:%d.%m.%Y}" if meeting.start else gremium


def _top_bezeichnung(punkt: SessionAgendaItem) -> str:
    return f"TOP {punkt.number}, {_sitzung_bezeichnung(punkt.meeting)}"


def _anlage_bezeichnung(datei: SessionFile, nummer: str) -> str:
    """Wozu die Anlage gehört, ohne ihren Namen."""
    if datei.paper is not None:
        return f"Anlage zu {nummer} {datei.paper.display_reference}"
    if datei.agenda_item is not None:
        return f"Anlage zu {_top_bezeichnung(datei.agenda_item)}"
    if datei.meeting is not None:
        return f"Anlage zu {_sitzung_bezeichnung(datei.meeting)}"
    return "Anlage in der Ablage"
