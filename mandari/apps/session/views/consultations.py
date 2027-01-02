# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Beratungsfolge für Vorlagen (Issue #34).

Eine Vorlage durchläuft mehrere Gremien (Vorberatung im Fachausschuss ->
Entscheidung im Rat). Die Views verwalten die Kette der Beratungsstationen
(SessionConsultation) aus der Vorlagen-Detailansicht heraus:

- Station anlegen/bearbeiten/löschen/umsortieren (Berechtigung: edit_papers);
  ein Ergebnis von Hand (Station ohne TOP) nur an einer freigegebenen Vorlage
- Station terminieren = TOP auf der Zielsitzung anlegen (edit_meetings),
  mit Ö/NÖ- und Nachtrags-Logik der Tagesordnungsverwaltung (Issue #26);
  nur für freigegebene Vorlagen (Issue #721) – Stationen planen lässt sich schon im Entwurf
- Weiterleitung an die nächste Station nach vorliegendem Ergebnis

Jede Änderung ist ein Befehl (``apps/session/befehle/beratungsfolge.py``, Issue #1589): Die Views lesen das Formular
und rufen den Befehl auf, den auch die Schnittstelle anbietet. Das Beschlussergebnis je Station schreibt
signals.sync_consultation_result automatisch vom TOP zurück (Issues #31/#32).
"""

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views import View

from ..befehle import ausfuehren
from ..befehle import beratungsfolge as befehle
from ..models import SessionAgendaItem, SessionConsultation, SessionPaper
from ..permissions import AM_OBJEKT, SessionViewMixin
from ..visibility import agenda_item_q, meeting_q, optional, paper_q

ROLE_VALUES = {value for value, _ in SessionConsultation.ROLE_CHOICES}
RESULT_VALUES = {value for value, _ in SessionConsultation.RESULT_CHOICES}

#: Die Station wurde zwischen Laden und Speichern terminiert, von ihrem TOP gelöst oder entfernt
STATION_CHANGED = befehle.STATION_GEAENDERT


class ConsultationBaseView(SessionViewMixin, View):
    """Basisklasse: POST-only, Tenant- und Ö/NÖ-gefilterte Objektzugriffe."""

    http_method_names = ["post"]
    im_bereich = AM_OBJEKT

    def get_paper(self, paper_id):
        qs = SessionPaper.objects.filter(tenant=self.session_tenant)
        qs = qs.visible_to(self.session_permissions)
        return self.bezug(get_object_or_404(qs, pk=paper_id))

    def get_consultation(self, consultation_id):
        """Station laden: Vorlage, Zielsitzung und TOP nach der Ö/NÖ-Regel (sonst 404)."""
        permissions = self.session_permissions
        qs = (
            SessionConsultation.objects.select_related("paper", "organization", "meeting", "agenda_item")
            .filter(paper__tenant=self.session_tenant)
            .filter(paper_q(permissions, "paper__"))
            .filter(optional(meeting_q(permissions, "meeting__"), "meeting"))
            .filter(optional(agenda_item_q(permissions, "agenda_item__"), "agenda_item"))
        )
        return self.bezug(get_object_or_404(qs, pk=consultation_id))

    def redirect_to_paper(self, paper):
        return redirect(
            "session:paper_detail",
            tenant_slug=self.session_tenant.slug,
            paper_id=paper.id,
        )

    def melden(self, request, ergebnis, *, weg=""):
        """
        Absage des Befehls als Meldung: Hinweise (schon terminiert, letzte Station) als Hinweis bzw. Warnung, sonst als
        Fehler. ``weg``: Meldung, wenn die eben geladene Station oder Vorlage nicht mehr da bzw. sichtbar ist.
        """
        problem = ergebnis.problem
        if problem.kind in befehle.HINWEIS:
            messages.info(request, ergebnis.meldung)
        elif problem.kind in befehle.WARNUNG:
            messages.warning(request, ergebnis.meldung)
        elif weg and problem.status == 404:
            messages.error(request, weg)
        else:
            messages.error(request, _feld_meldung(ergebnis))


def _feld_meldung(ergebnis):
    """Ungültige Auswahl im Formular (Kennung, die es nicht gibt) wie eine unbekannte: dieselbe Meldung wie bisher."""
    if "organization" in ergebnis.feldfehler:
        return befehle.GREMIUM_FEHLT
    if "meeting" in ergebnis.feldfehler:
        return befehle.SITZUNG_UNBEKANNT
    return ergebnis.meldung


def _kennung(raw):
    """Kennung aus dem Formular: leer als None, sonst unverändert (eine ungültige lehnt der Vertrag ab)."""
    return raw or None


class ConsultationCreateView(ConsultationBaseView):
    """Beratungsstation an einer Vorlage anlegen."""

    permission_required = "edit_papers"

    def post(self, request, tenant_slug, paper_id):
        paper = self.get_paper(paper_id)
        role = request.POST.get("role", "preliminary")
        inhalt = {
            "paper": str(paper.pk),
            "organization": request.POST.get("organization", ""),
            "role": role if role in ROLE_VALUES else "preliminary",
            "meeting": _kennung(request.POST.get("meeting")),
            "authoritative": bool(request.POST.get("authoritative")),
        }
        ergebnis = ausfuehren(request, befehle.ANLEGEN, inhalt)
        if ergebnis.quittung is None:
            self.melden(request, ergebnis)
            return self.redirect_to_paper(paper)
        station = SessionConsultation.objects.select_related("organization").get(pk=ergebnis.quittung.reference)
        messages.success(
            request,
            f"Beratungsstation {station.order} ({station.organization.name}, "
            f"{station.get_role_display()}) wurde angelegt.",
        )
        return self.redirect_to_paper(paper)


class ConsultationUpdateView(ConsultationBaseView):
    """Beratungsstation bearbeiten (Rolle, Zielsitzung, authoritative, Ergebnis)."""

    permission_required = "edit_papers"

    def post(self, request, tenant_slug, consultation_id):
        consultation = self.get_consultation(consultation_id)
        paper = consultation.paper
        inhalt = {
            "consultation": str(consultation.pk),
            # Zielsitzung und Ergebnis gelten dem hier geladenen Stand der Station
            "expected_agenda_item": str(consultation.agenda_item_id) if consultation.agenda_item_id else None,
            "meeting": _kennung(request.POST.get("meeting", "")),
            "authoritative": bool(request.POST.get("authoritative")),
        }
        role = request.POST.get("role", consultation.role)
        if role in ROLE_VALUES:
            inhalt["role"] = role
        # Manuelles Ergebnis nur für Stationen ohne TOP (sonst schreibt der TOP das Ergebnis über das Signal zurück)
        result = request.POST.get("result", "")
        if result in RESULT_VALUES:
            inhalt["result"] = result
        ergebnis = ausfuehren(request, befehle.AENDERN, inhalt)
        if ergebnis.quittung is None:
            self.melden(request, ergebnis, weg=STATION_CHANGED)
            return self.redirect_to_paper(paper)
        messages.success(request, f"Beratungsstation {consultation.order} wurde aktualisiert.")
        return self.redirect_to_paper(paper)


class ConsultationDeleteView(ConsultationBaseView):
    """Beratungsstation entfernen (ein bereits angelegter TOP bleibt bestehen)."""

    permission_required = "edit_papers"

    def post(self, request, tenant_slug, consultation_id):
        consultation = self.get_consultation(consultation_id)
        paper = consultation.paper
        label = f"Station {consultation.order} ({consultation.organization.name})"
        ergebnis = ausfuehren(request, befehle.LOESCHEN, {"consultation": str(consultation.pk)})
        if ergebnis.quittung is None:
            self.melden(request, ergebnis)
        else:
            messages.success(request, f"{label} wurde aus der Beratungsfolge entfernt.")
        return self.redirect_to_paper(paper)


class ConsultationMoveView(ConsultationBaseView):
    """Beratungsstation in der Kette nach oben/unten verschieben."""

    permission_required = "edit_papers"

    def post(self, request, tenant_slug, consultation_id):
        consultation = self.get_consultation(consultation_id)
        direction = request.POST.get("direction")
        if direction in ("up", "down"):
            # Am Anfang bzw. Ende bleibt alles, wie es ist – ohne Meldung, wie bisher
            ergebnis = ausfuehren(
                request, befehle.VERSCHIEBEN, {"consultation": str(consultation.pk), "direction": direction}
            )
            if ergebnis.quittung is None:
                self.melden(request, ergebnis)
        return self.redirect_to_paper(consultation.paper)


def _terminiert(request, ergebnis):
    """Erfolgsmeldung zum neuen TOP aus der Quittung."""
    item = SessionAgendaItem.objects.select_related("meeting").get(pk=ergebnis.quittung.data["agenda_item"])
    station = SessionConsultation.objects.select_related("organization").get(pk=ergebnis.quittung.reference)
    messages.success(
        request,
        f"TOP {item.number} für {station.organization.name} "
        f"({timezone.localtime(item.meeting.start):%d.%m.%Y}) wurde aus der Beratungsfolge angelegt.",
    )


class ConsultationScheduleView(ConsultationBaseView):
    """Station terminieren (TOP anlegen) — Tagesordnungs-Mutation."""

    permission_required = "vorlage.terminieren"

    def post(self, request, tenant_slug, consultation_id):
        consultation = self.get_consultation(consultation_id)
        inhalt = {"consultation": str(consultation.pk)}
        # Ohne Zielsitzung und bei vertagter Beratung (Issue #592) wählt das Formular die Sitzung
        if consultation.meeting_id is None or consultation.is_deferred:
            inhalt["meeting"] = _kennung(request.POST.get("meeting"))
        ergebnis = ausfuehren(request, befehle.TERMINIEREN, inhalt)
        if ergebnis.quittung is None:
            self.melden(request, ergebnis, weg=befehle.VORLAGE_GEAENDERT)
        else:
            _terminiert(request, ergebnis)
        return self.redirect_to_paper(consultation.paper)


class ConsultationForwardView(ConsultationBaseView):
    """
    Vorlage an die nächste Station weiterleiten.

    Voraussetzung: Die aktuelle Station hat ein Ergebnis. Die nächste
    Station wird terminiert (TOP angelegt), sofern eine Zielsitzung
    hinterlegt ist — sonst Hinweis, die Zielsitzung zu wählen.
    """

    permission_required = "vorlage.terminieren"

    def post(self, request, tenant_slug, consultation_id):
        consultation = self.get_consultation(consultation_id)
        ergebnis = ausfuehren(request, befehle.WEITERLEITEN, {"consultation": str(consultation.pk)})
        if ergebnis.quittung is None:
            self.melden(request, ergebnis, weg=befehle.VORLAGE_GEAENDERT)
        else:
            _terminiert(request, ergebnis)
        return self.redirect_to_paper(consultation.paper)
