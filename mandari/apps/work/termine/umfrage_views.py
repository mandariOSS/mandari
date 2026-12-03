# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Terminumfrage anlegen, beantworten, um Vorschläge ergänzen, festlegen und löschen (Issue #1489, Schritt 4).

Zwei Seiten ohne Dialog: das Formular für eine neue Umfrage und die Umfrage selbst, auf der die Gefragten antworten
und die anlegende Person einen Vorschlag festlegt. Sichtbarkeit und Rechte: ``apps.work.termine.umfrage``. Geschrieben
wird nur über die Befehle ``work.appointment_poll.*`` (``apps.work.befehle.termine``).
"""

from __future__ import annotations

from typing import Any

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.views.generic import TemplateView, View

from apps.common.mixins import WorkViewMixin
from apps.common.params import uuid_param
from apps.work.befehle import ausfuehren, formulare
from apps.work.befehle import termine as befehle
from apps.work.rahmen import neues_design

from . import termine, umfrage


#: Sitzungsschlüssel: Link für Gäste, den die Seite genau einmal nach dem Erzeugen zeigt
SITZUNG_NEUER_GASTLINK = "work_terminumfrage_neuer_gastlink"


def _kalender(ansicht: Any) -> HttpResponse:
    return redirect("work:meetings_calendar", org_slug=ansicht.organization.slug)


def _gefunden(ansicht: Any, umfrage_id: Any) -> Any:
    gefunden = umfrage.finden(ansicht.membership, umfrage_id)
    if gefunden is None:
        raise Http404("Terminumfrage nicht gefunden.")
    return gefunden


def vorschlag_inhalt(tag: Any, beginn: Any, ende: Any) -> dict[str, str]:
    """Tag, Beginn und Ende eines Vorschlags; Leeres fällt weg (das Formular sagt, was fehlt)."""
    teile = {"day": tag, "start_time": beginn, "end_time": ende}
    return {name: str(wert).strip() for name, wert in teile.items() if wert and str(wert).strip()}


def umfrage_inhalt(post: Any) -> dict[str, Any]:
    """Formular einer neuen Umfrage als Inhalt von ``work.appointment_poll.create``; leere Vorschlagszeilen fallen weg."""
    inhalt: dict[str, Any] = {}
    for vertrag, formular in befehle.UMFRAGE_ZUM_FORMULAR.items():
        if vertrag == "asked":
            inhalt[vertrag] = post.getlist(formular)
        elif vertrag in ("answer_by", "meeting_type"):
            inhalt[vertrag] = str(post.get(formular, "")).strip() or None
        elif vertrag in ("ask", "results_visibility"):
            if post.get(formular):
                inhalt[vertrag] = str(post[formular])
        else:
            inhalt[vertrag] = str(post.get(formular, "")).strip()
    tage, beginne, enden = (post.getlist(f"vorschlag_{name}") for name in ("tag", "beginn", "ende"))
    zeilen = []
    for nummer, tag in enumerate(tage[: umfrage.MAX_VORSCHLAEGE]):
        beginn = beginne[nummer] if nummer < len(beginne) else ""
        ende = enden[nummer] if nummer < len(enden) else ""
        zeile = vorschlag_inhalt(tag, beginn, ende)
        if zeile:
            zeilen.append(zeile)
    inhalt["proposals"] = zeilen
    return inhalt


class UmfrageNeuView(WorkViewMixin, TemplateView):
    """Neue Terminumfrage mit ihren Vorschlägen anlegen."""

    template_name = "work/termine/umfrage_neu.html"
    permission_required = ["meetings.view", termine.ANLEGEN]

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        ansicht: Any = super()
        context: dict[str, Any] = ansicht.get_context_data(**kwargs)
        eigene: Any = self
        context["active_nav"] = "meetings"
        context["form"] = kwargs.get("form") or umfrage.UmfrageForm(membership=eigene.membership)
        return context

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        if not neues_design(ansicht.organization):
            return _kalender(ansicht)
        return self.render_to_response(self.get_context_data(**kwargs))

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        ergebnis = ausfuehren(request, befehle.UMFRAGE_ANLEGEN, umfrage_inhalt(request.POST))
        if not ergebnis.ok or ergebnis.quittung is None:
            form = umfrage.UmfrageForm(request.POST, membership=ansicht.membership)
            formulare.ins_formular(form, ergebnis, befehle.UMFRAGE_ZUM_FORMULAR)
            return self.render_to_response(self.get_context_data(form=form, **kwargs), status=422)
        messages.success(request, "Terminumfrage angelegt. Die Gefragten sind benachrichtigt.")
        neue = ergebnis.quittung.reference
        return redirect("work:terminumfrage", org_slug=ansicht.organization.slug, umfrage_id=neue)


class UmfrageView(WorkViewMixin, TemplateView):
    """Umfrage ansehen; die Gefragten speichern hier ihre Antworten."""

    template_name = "work/termine/umfrage.html"
    permission_required = "meetings.view"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        ansicht: Any = super()
        context: dict[str, Any] = ansicht.get_context_data(**kwargs)
        eigene: Any = self
        gefunden = _gefunden(eigene, self.kwargs["umfrage_id"])
        context["active_nav"] = "meetings"
        context["umfrage"] = gefunden
        context["beschreibung"] = gefunden.get_description_decrypted() or ""
        context["uebersicht"] = umfrage.uebersicht(gefunden, eigene.membership)
        context["darf_antworten"] = gefunden.abgeschlossen_am is None and umfrage.ist_gefragt(
            gefunden, eigene.membership
        )
        context["darf_aendern"] = umfrage.darf_aendern(eigene.membership, gefunden)
        # Der Weg zum festgelegten Termin nur für die, die ihn sehen (er gehört den Gefragten)
        context["termin_sichtbar"] = bool(
            gefunden.termin_id and termine.finden(eigene.membership, gefunden.termin_id) is not None
        )
        context.update(umfrage.sitzung_kontext(gefunden, eigene.membership))
        # Link für Gäste (Issue #1489): einmal nach dem Erzeugen sichtbar, danach nur noch der Stand
        neuer_link = self.request.session.pop(SITZUNG_NEUER_GASTLINK, None)
        context["neuer_gast_link"] = neuer_link.get("url") if isinstance(neuer_link, dict) and neuer_link.get(
            "umfrage"
        ) == str(gefunden.pk) else ""
        return context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        gefunden = _gefunden(ansicht, kwargs["umfrage_id"])
        # Je Vorschlag eine Wahl (``wahl-<Vorschlag>``); eine unbekannte Wahl zählt wie bisher nicht
        antworten = []
        for name in request.POST:
            vorschlag = uuid_param(name.removeprefix("wahl-")) if name.startswith("wahl-") else None
            wahl = str(request.POST[name])
            if vorschlag is not None and wahl in umfrage.WAHLEN:
                antworten.append({"proposal": str(vorschlag), "choice": wahl})
        inhalt = {"appointment_poll": str(gefunden.pk), "answers": antworten}
        if ausfuehren(request, befehle.UMFRAGE_ANTWORTEN, inhalt).ok:
            messages.success(request, "Ihre Antwort ist gespeichert.")
        else:
            messages.error(request, "Die Antwort ließ sich nicht speichern.")
        return redirect("work:terminumfrage", org_slug=ansicht.organization.slug, umfrage_id=gefunden.pk)


class UmfrageFestlegenView(WorkViewMixin, View):
    """Einen Vorschlag festlegen: Daraus wird der Termin, die Umfrage ist abgeschlossen."""

    permission_required = "meetings.view"

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        gefunden = _gefunden(ansicht, kwargs["umfrage_id"])
        if not umfrage.darf_aendern(ansicht.membership, gefunden):
            raise PermissionDenied("Keine Berechtigung, diese Terminumfrage abzuschließen.")
        als_sitzung = str(request.POST.get("als", "")) == "sitzung"
        if als_sitzung and not umfrage.darf_sitzung_anlegen(ansicht.membership):
            raise PermissionDenied("Keine Berechtigung, interne Sitzungen anzulegen.")
        inhalt: dict[str, Any] = {
            "appointment_poll": str(gefunden.pk),
            "proposal": str(request.POST.get("vorschlag", "")),
            "outcome": befehle.ALS_SITZUNG if als_sitzung else befehle.ALS_TERMIN,
        }
        if als_sitzung and request.POST.get("meeting_type"):
            inhalt["meeting_type"] = str(request.POST["meeting_type"])
        ergebnis = ausfuehren(request, befehle.UMFRAGE_FESTLEGEN, inhalt)
        if not ergebnis.ok or ergebnis.quittung is None:
            messages.error(request, "Der Vorschlag ließ sich nicht festlegen.")
            return redirect("work:terminumfrage", org_slug=ansicht.organization.slug, umfrage_id=gefunden.pk)
        daten = ergebnis.quittung.data
        if daten["outcome"] == befehle.ALS_SITZUNG:
            from apps.work.faction.models import FactionMeeting
            from apps.work.faction.sitzungsarten import darf_sehen

            messages.success(
                request, "Sitzung angelegt. Die Einladung mit Tagesordnung verschicken Sie aus der Sitzung."
            )
            sitzung = FactionMeeting.objects.get(pk=daten["meeting"], organization=ansicht.organization)
            if darf_sehen(ansicht.membership, sitzung):
                return redirect("work:faction_detail", org_slug=ansicht.organization.slug, meeting_id=sitzung.pk)
            return redirect("work:terminumfrage", org_slug=ansicht.organization.slug, umfrage_id=gefunden.pk)
        messages.success(request, "Termin festgelegt. Die Gefragten sind benachrichtigt.")
        if termine.finden(ansicht.membership, daten["appointment"]) is None:
            # Der Termin gehört den Gefragten: Wer die Umfrage nur verwaltet, sieht ihn nicht und bleibt auf ihrer Seite
            return redirect("work:terminumfrage", org_slug=ansicht.organization.slug, umfrage_id=gefunden.pk)
        return redirect("work:termin", org_slug=ansicht.organization.slug, termin_id=daten["appointment"])


class UmfrageVorschlagView(WorkViewMixin, View):
    """Einen weiteren Zeitpunkt in die offene Umfrage aufnehmen; die Gefragten ergänzen danach ihre Antwort."""

    permission_required = "meetings.view"

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        gefunden = _gefunden(ansicht, kwargs["umfrage_id"])
        if not umfrage.darf_aendern(ansicht.membership, gefunden):
            raise PermissionDenied("Keine Berechtigung, diese Terminumfrage zu ändern.")
        post = request.POST
        inhalt = {
            "appointment_poll": str(gefunden.pk),
            **vorschlag_inhalt(post.get("tag"), post.get("beginn"), post.get("ende")),
        }
        ergebnis = ausfuehren(request, befehle.UMFRAGE_ERGAENZEN, inhalt)
        if ergebnis.ok:
            messages.success(request, "Vorschlag ergänzt. Die Gefragten sind benachrichtigt.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("work:terminumfrage", org_slug=ansicht.organization.slug, umfrage_id=gefunden.pk)


class UmfrageLoeschenView(WorkViewMixin, View):
    """Umfrage löschen (nach Rückfrage auf der Seite); ein daraus entstandener Termin bleibt."""

    permission_required = "meetings.view"

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        gefunden = _gefunden(ansicht, kwargs["umfrage_id"])
        if not umfrage.darf_aendern(ansicht.membership, gefunden):
            raise PermissionDenied("Keine Berechtigung, diese Terminumfrage zu löschen.")
        ergebnis = ausfuehren(request, befehle.UMFRAGE_LOESCHEN, {"appointment_poll": str(gefunden.pk)})
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
            return redirect("work:terminumfrage", org_slug=ansicht.organization.slug, umfrage_id=gefunden.pk)
        messages.success(request, "Terminumfrage gelöscht.")
        return _kalender(ansicht)


class UmfrageGaesteView(WorkViewMixin, View):
    """
    Link für Gäste ohne Konto erzeugen oder widerrufen (Issue #1489, Befehle ``work.appointment_poll.share_link`` und
    ``.revoke_link``). Das Token erzeugt diese Seite; den Link zeigt die Umfrage einmal danach.
    """

    permission_required = "meetings.view"

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        from apps.common.tokens import new_token

        from . import gaeste

        ansicht: Any = self
        gefunden = _gefunden(ansicht, kwargs["umfrage_id"])
        if not umfrage.darf_aendern(ansicht.membership, gefunden):
            raise PermissionDenied("Keine Berechtigung, Gäste zu dieser Terminumfrage einzuladen.")
        if request.POST.get("aktion") == "widerrufen":
            ergebnis = ausfuehren(request, befehle.UMFRAGE_LINK_WIDERRUFEN, {"appointment_poll": str(gefunden.pk)})
            if ergebnis.ok:
                messages.success(request, "Link für Gäste widerrufen. Antworten von Gästen bleiben in der Umfrage.")
            else:
                messages.error(request, ergebnis.meldung)
        else:
            token = new_token()
            ergebnis = ausfuehren(
                request, befehle.UMFRAGE_LINK, {"appointment_poll": str(gefunden.pk), "token": token}
            )
            if ergebnis.ok:
                request.session[SITZUNG_NEUER_GASTLINK] = {"umfrage": str(gefunden.pk), "url": gaeste.link(token)}
            else:
                messages.error(request, ergebnis.meldung)
        return redirect("work:terminumfrage", org_slug=ansicht.organization.slug, umfrage_id=gefunden.pk)
