# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungsansicht der laufenden Fraktionssitzung (Issue #874).

Seite (über :class:`FactionMeetingDetailView`, wenn der Schalter der Organisation an ist), TOP-Wechsel und
Unterlagen als HTMX-Teile sowie ein Aktions-Endpunkt für Notizen, Beschluss, Aufgaben, Unterlagen,
Anwesenheit und neue TOPs (Issue #1166). Fachlogik und Datenzugriffe in :mod:`apps.work.faction.sitzung`; jede
Änderung ist ein Befehl (:mod:`apps.work.befehle.laufende_sitzung` und die Befehle der Tagesordnung, Issue #1590).
"""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any, cast

from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views.generic import View
from django_htmx.http import HttpResponseClientRedirect

from apps.common.mixins import WorkViewMixin
from apps.common.uploads import is_embeddable
from apps.work.befehle import ausfuehren, formulare, laufende_sitzung
from apps.work.befehle import fraktionssitzungen as befehle_sitzungen
from apps.work.befehle import tagesordnung as befehle_tagesordnung
from apps.work.rahmen import neues_design
from apps.work.sanitize import safe_editor_html
from hub.commands import Ergebnis
from hub.commands.problems import VALIDATION_KIND
from hub.ris import selectors as ris

from .. import agenda, deletion, sitzung, zuruecknehmen
from ..models import FactionAgendaItem, FactionDecision, FactionMeeting
from ..quorum import quorum_der_sitzung
from ..regeln import ABSTIMMUNGEN_AUS
from ..sitzungsarten import darf_sehen
from ..visibility import can_view_internal, is_item_internal
from ._helpers import _can_import_internal, offene_vorschlaege
from .panel import darf_im_panel_bearbeiten
from .vorbereiten import _detail_config

if TYPE_CHECKING:
    from apps.tenants.models import Membership, Organization

logger = logging.getLogger(__name__)

SEITE = "work/faction/sitzung/seite.html"
TOP = "work/faction/sitzung/_top.html"
UNTERLAGE = "work/faction/sitzung/_unterlage.html"
UNTERLAGEN = "work/faction/sitzung/_unterlagen.html"
UNTEN = "work/faction/sitzung/_unten.html"
AUFGABEN = "work/faction/sitzung/_aufgaben.html"
ANWESENHEIT = "work/faction/sitzung/_anwesenheit.html"
TAGESORDNUNG = "work/faction/sitzung/_tagesordnung.html"
#: Ereignis (``HX-Trigger``), wenn ein Teil nicht mehr zur offenen Seite passt: Die Seite bietet „Neu laden“ an
VERALTET = "echtzeit-veraltet"

#: Feste Meldungen (nie Ausnahmetexte an den Browser)
KEINE_BERECHTIGUNG = "Keine Berechtigung für diese Aktion."
ANDERES_KONTO = "In diesem Browser ist inzwischen ein anderes Konto angemeldet. Die Notizen wurden nicht gespeichert."
UNGUELTIG = "Ungültige Eingabe."

ERGEBNISSE = dict(FactionDecision.RESULT_CHOICES)
PUNKT_ERGEBNIS = {"accepted": "zustimmung", "modified": "zustimmung", "rejected": "ablehnung", "postponed": "andere"}


def _wert(request: HttpRequest, name: str) -> str:
    """Formularwert ohne umgebende Leerzeichen (fehlend: leer)."""
    return str(request.POST.get(name) or "").strip()


# =============================================================================
# Kontext
# =============================================================================


def _urls(meeting: FactionMeeting) -> dict[str, str]:
    org_slug = meeting.organization.slug
    platzhalter = "00000000-0000-0000-0000-000000000000"
    return {
        "aktion": reverse("work:faction_session_action", kwargs={"org_slug": org_slug, "meeting_id": meeting.pk}),
        "top": reverse(
            "work:faction_session_item", kwargs={"org_slug": org_slug, "meeting_id": meeting.pk, "item_id": platzhalter}
        ),
        "seite": reverse("work:faction_detail", kwargs={"org_slug": org_slug, "meeting_id": meeting.pk}),
        "platzhalter": platzhalter,
        # Teile zum Nachladen nach einem Echtzeit-Hinweis (Issue #1821)
        "anwesenheit": reverse(
            "work:faction_session_part", kwargs={"org_slug": org_slug, "meeting_id": meeting.pk, "teil": "anwesenheit"}
        ),
        "tagesordnung": reverse(
            "work:faction_session_part", kwargs={"org_slug": org_slug, "meeting_id": meeting.pk, "teil": "tagesordnung"}
        ),
    }


def _stufen(
    meeting: FactionMeeting, ordnung: sitzung.Tagesordnung, quorum: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """Ablaufleiste Planung → Einladung → Sitzung → Protokoll; die laufende Sitzung ist Stufe 3."""
    tops = len(ordnung.zeilen) + ordnung.gesperrt
    if meeting.invitation_sent_at:
        einladung = f"am {timezone.localtime(meeting.invitation_sent_at):%d.%m.} versendet"
    else:
        einladung = "nicht versendet"
    lage = "läuft"
    if quorum and quorum["has_list"]:
        lage = "beschlussfähig" if quorum["met"] else "nicht beschlussfähig"
    return [
        {"nr": 1, "name": "Planung", "unter": f"{tops} TOP" if tops == 1 else f"{tops} TOPs", "stand": "erledigt"},
        {
            "nr": 2,
            "name": "Einladung",
            "unter": einladung,
            "stand": "erledigt" if meeting.invitation_sent_at else "offen",
        },
        {"nr": 3, "name": "Sitzung", "unter": lage, "stand": "aktuell"},
        {"nr": 4, "name": "Protokoll", "unter": "nach der Sitzung", "stand": "offen"},
    ]


def _rechte(membership: Any, meeting: FactionMeeting) -> dict[str, bool]:
    return {
        "protokollieren": sitzung.darf_protokollieren(membership, meeting),
        "anwesenheit": sitzung.darf_anwesenheit_pflegen(membership, meeting),
        # Mitglieder ohne Einladung in die Anwesenheit aufnehmen (Issue #1436)
        "nachtragen": sitzung.darf_teilnahme_nachtragen(membership, meeting),
        "rollen": sitzung.darf_rollen_setzen(membership, meeting),
        "anhaengen": sitzung.darf_unterlagen_anhaengen(membership, meeting),
        "beenden": membership.has_permission("faction.start"),
        # Versehentlichen Start zurücknehmen (Issue #1566)
        "zuruecknehmen": zuruecknehmen.darf_zuruecknehmen(membership, meeting),
        "intern": can_view_internal(membership),
        "top_neu": sitzung.darf_top_hinzufuegen(membership, meeting),
        # TOP in der laufenden Sitzung verschieben, auch in den anderen Teil (Issue #1436)
        "top_verschieben": sitzung.darf_top_verschieben(membership, meeting),
        # Regeln der Sitzungsart (Issue #1240): neue nichtöffentliche TOPs, Abstimmungen
        "noe_neu": can_view_internal(membership) and meeting.nichtoeffentlich_erlaubt,
        "abstimmungen": meeting.abstimmungen_erlaubt,
        "abstimmen": meeting.abstimmungen_erlaubt and sitzung.darf_protokollieren(membership, meeting),
        # Bearbeiten wie vor der Sitzung (Issue #1773): Sitzung ändern und absagen, Panel des TOPs, löschen, Historie
        "verwalten": agenda.editable_by(meeting, membership),
        "top_bearbeiten": darf_im_panel_bearbeiten(meeting, membership),
        "loeschen": deletion.can_delete(membership),
        "historie": membership.has_permission("faction.view_audit"),
        "unterlage_einlesen": _can_import_internal(membership, meeting),
    }


def _basis(view: Any, meeting: FactionMeeting) -> dict[str, Any]:
    """Was jeder Teil der Seite braucht: Sitzung, Organisation, Mitglied, Rechte, Beschlussfähigkeit, Adressen."""
    return {
        "meeting": meeting,
        "organization": view.organization,
        "org_slug": view.organization.slug,
        "membership": view.membership,
        "rechte": _rechte(view.membership, meeting),
        # Ohne Abstimmungen in der Sitzungsart keine Beschlussfähigkeit (Issue #1240)
        "quorum": quorum_der_sitzung(meeting),
        "sitzung_urls": _urls(meeting),
        # Offene Vorschläge unter der Tagesordnung (Issue #1287); die Abfrage läuft erst, wenn die Vorlage sie zeigt
        "can_approve_proposals": view.membership.has_permission("agenda.approve"),
        "can_view_internal": can_view_internal(view.membership),
        "pending_proposals": offene_vorschlaege(meeting, intern=can_view_internal(view.membership)),
    }


def _kopf_kontext(
    meeting: FactionMeeting, ordnung: sitzung.Tagesordnung, quorum: dict[str, Any] | None, rechte: dict[str, bool]
) -> dict[str, Any]:
    """
    Kopf und Anwesenheit: Ablaufleiste, Anwesenheit, Auswahl für Sitzungsleitung und Schriftführung. Wer Mitglieder
    nachtragen darf (``rechte``), bekommt auch die Mitglieder ohne Einladung (Issue #1436).
    """
    return {
        "ordnung": ordnung,
        "stufen": _stufen(meeting, ordnung, quorum),
        "anw": sitzung.anwesenheit(meeting, mit_uebrigen=rechte.get("nachtragen", False)),
        "rollen_auswahl": sitzung.rollen_auswahl(meeting.organization),
    }


def _verschieben(membership: Any, meeting: FactionMeeting, item: FactionAgendaItem) -> dict[str, bool]:
    """Was das Menü „Verschieben“ am TOP anbietet; leer ohne Recht oder wenn nichts geht."""
    if not sitzung.darf_top_verschieben(membership, meeting):
        return {}
    moeglich = sitzung.verschiebbar(meeting, membership, item)
    return moeglich if any(moeglich.values()) else {}


def seiten_kontext(view: Any, meeting: FactionMeeting, top_id: Any = None) -> dict[str, Any]:
    """Kontext der ganzen Seite: Kopf, Tagesordnung, aktueller TOP, Leiste unten, Anwesenheit."""
    ordnung = sitzung.tagesordnung(meeting, view.membership)
    zeile = sitzung.aktueller_top(ordnung, top_id)
    kontext = _basis(view, meeting)
    kontext |= _kopf_kontext(meeting, ordnung, kontext["quorum"], kontext["rechte"])
    kontext["detail_config"] = _detail_config(meeting)
    if zeile is not None:
        kontext |= top_kontext(view, meeting, zeile.item, ordnung=ordnung)
    return kontext


def top_kontext(
    view: Any, meeting: FactionMeeting, item: FactionAgendaItem, *, ordnung: sitzung.Tagesordnung | None = None
) -> dict[str, Any]:
    """Kontext eines TOPs: Kopf mit Beratungsverlauf, Unterlagen, Protokoll (Notizen, Einträge, Aufgaben), Leiste."""
    membership = view.membership
    if ordnung is None:
        ordnung = sitzung.tagesordnung(meeting, membership)
    vor, nach = ordnung.nachbarn(item.pk)
    # Links sind keine Unterlage zum Lesen (Issue #1289): Sie stehen im Kopf des TOPs, die Arbeitsfläche teilt sich nur
    # für Vorlagen, Dokumente, Anlagen und das Protokoll der vorigen Sitzung. Der Reiter „links“ bleibt abrufbar.
    alle_unterlagen = sitzung.unterlagen(item, membership)
    unterlagen = [u for u in alle_unterlagen if u.art != "links"]
    top_links: list[Any] = next((u.objekt for u in alle_unterlagen if u.art == "links"), [])
    intern = is_item_internal(item)
    personen, gruppen = sitzung.personen_und_gruppen(meeting.organization, nur_vereidigte=intern)
    notizen = sitzung.notizen(item)
    decision = item.recorded_decision
    kontext = {
        "item": item,
        "intern": intern,
        # Mit dem TOP kommt die Tagesordnung neu (oob): Neue TOPs anderer erscheinen beim nächsten TOP-Wechsel
        "ordnung": ordnung,
        "vor": vor,
        "nach": nach,
        "unterlagen": unterlagen,
        "top_links": top_links,
        "verlauf": sitzung.beratungsverlauf(item, meeting.organization)
        if sitzung.darf_beratungsverlauf_sehen(membership)
        else [],
        "herkunft": sitzung.herkunft(item, membership),
        "beschreibung": cast(Any, item).get_description_decrypted() or "",
        "notizen_html": safe_editor_html(notizen),
        "eintraege": sitzung.protokolleintraege(item, membership),
        "aufgaben": sitzung.aufgaben_des_tops(item, membership),
        "decision": decision,
        "beschluss_punkt": PUNKT_ERGEBNIS.get(decision.result, "andere") if decision else "",
        "ergebnisse": ERGEBNISSE,
        "aktuelle_zeile": ordnung.finde(item.pk),
        # Menü „Verschieben“ am TOP (Issue #1436): leer ohne Recht oder ohne Möglichkeit
        "verschieben": _verschieben(membership, meeting, item),
        "notizen_config": {
            "itemId": str(item.pk),
            "stand": sitzung.fingerabdruck(notizen),
            "editierbar": sitzung.darf_protokollieren(membership, meeting),
            "platzhalter": f"Notizen zu TOP {item.number}",
            # Live-Mitschreiben (WebSocket, apps/work/faction/live.py) und @-Erwähnen (Issue #874)
            "live": True,
            "personen": sitzung.erwaehnbare_personen(personen),
            # Wer eine Erwähnung einfügt (data-von, Auslöser der Benachrichtigung)
            "ich": str(membership.pk),
        },
        "zustaendig_config": {
            "personen": [{"id": str(m.pk), "name": m.user.get_display_name()} for m in personen],
            "gruppen": [
                {"id": g.schluessel, "name": g.name, "art": g.art, "anzahl": len(g.mitglieder)} for g in gruppen
            ],
        },
        "heute_plus_woche": (timezone.localdate() + timedelta(days=7)).isoformat(),
    }
    if unterlagen:
        kontext |= unterlage_kontext(unterlagen[0], membership, getattr(view, "request", None))
        kontext["aktive_unterlage"] = unterlagen[0].schluessel
    return kontext


def unterlage_kontext(unterlage: sitzung.Unterlage, membership: Any, request: Any) -> dict[str, Any]:
    """
    Inhalt eines Reiters: Text der RIS-Datei, Dokumentinhalt, Vorschau der Anlage oder Links.

    Den Inhalt einer Unterlage aus „Nichtöffentliche Vorgänge“ gibt sie nur mit Eintrag in der Änderungshistorie
    heraus, wie der Editor (Issue #873); das gilt für den Reiter, den TOP und die ganze Seite.
    """
    kontext: dict[str, Any] = {
        "unterlage": unterlage,
        "text": "",
        "text_gekuerzt": False,
        "html": "",
        "vorschau_url": "",
    }
    objekt = unterlage.objekt
    if unterlage.art == "ris_datei":
        # Der Text ist beim Laden der Reiter zurückgestellt und kommt erst hier (eine Abfrage für den gezeigten Reiter),
        # nur sein Anfang wie in den Dokumentzeilen: Der ganze Text kann Millionen Zeichen lang sein
        (mit_anfang,) = ris.with_text_start([objekt])
        kontext["text"] = str(getattr(mit_anfang, "text_anfang", "")).strip()
        kontext["text_gekuerzt"] = bool(getattr(mit_anfang, "text_gekuerzt", False))
        kontext["vorschau_url"] = reverse("insight_core:insight:file_proxy", args=[objekt.pk])
        # Ohne Text: PDFs (und Dateien ohne Angabe) in der Vorschau, andere Formate als Dokumentzeile zum Herunterladen
        art = (objekt.mime_type or "").lower()
        dateiname = (objekt.file_name or objekt.name or "").lower()
        kontext["ist_pdf"] = not art or "pdf" in art or dateiname.endswith(".pdf")
    elif unterlage.art == "dokument":
        kontext["html"] = safe_editor_html(objekt.get_content_decrypted())
        if objekt.is_sworn_in_only():
            from apps.work.motions import non_public

            non_public.log_access(objekt, membership, request, non_public.ACCESS_SESSION)
    elif unterlage.art == "anlage":
        name = (objekt.filename or "").lower()
        kontext["ist_pdf"] = name.endswith(".pdf")
        kontext["ist_bild"] = is_embeddable(name)
    return kontext


# =============================================================================
# Seite und Teile
# =============================================================================


def _sitzung_oder_404(view: Any, meeting_id: Any) -> FactionMeeting:
    meeting = sitzung.sitzung_laden(view.organization, meeting_id)
    # Sitzungsarten (Issue #1239): unsichtbare Sitzungen wie unbekannte
    if meeting is None or not neues_design(meeting.organization) or not darf_sehen(view.membership, meeting):
        raise Http404
    return meeting


def _top_oder_404(view: Any, meeting: FactionMeeting, item_id: Any) -> FactionAgendaItem:
    item = sitzung.top_laden(meeting, item_id)
    if item is None:
        raise Http404
    # Nichtöffentlich strikt (Issue #64): auch über die Teile der neuen Ansicht nichts für Nicht-Vereidigte
    if not sitzung.darf_top_sehen(item, view.membership):
        raise PermissionDenied("Gesperrte Information")
    return item


class _SitzungsView(WorkViewMixin, View):
    """Gemeinsame Basis: Mitgliedschaft und Organisation sind nach der Prüfung des WorkViewMixin gesetzt."""

    permission_required = "faction.view_public"

    @property
    def mitglied(self) -> Membership:
        return cast("Membership", self.membership)

    @property
    def org(self) -> Organization:
        return cast("Organization", self.organization)


class FactionSessionItemView(_SitzungsView):
    """GET: ein TOP der laufenden Sitzung als HTMX-Teil (Mitte, rechts und Leiste unten); sonst zur Seite."""

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        meeting = _sitzung_oder_404(self, kwargs["meeting_id"])
        item = _top_oder_404(self, meeting, kwargs["item_id"])
        if not self.is_htmx:
            url = reverse("work:faction_detail", kwargs={"org_slug": self.org.slug, "meeting_id": meeting.pk})
            return redirect(f"{url}?top={item.pk}")
        kontext = _basis(self, meeting) | top_kontext(self, meeting, item) | {"oob": True}
        return HttpResponse(render_to_string(TOP, kontext, request=request))


class FactionSessionPartView(_SitzungsView):
    """
    GET: ein Teil der laufenden Sitzung zum Nachladen nach einem Echtzeit-Hinweis (Issue #1821).

    ``anwesenheit``: Anwesenheit mit Beschlussfähigkeit, dazu der Kopf (oob), wie nach einer Aktion der Schriftführung.
    ``tagesordnung``: Inhalt der Tagesordnung links (neue, verschobene, besprochene TOPs, offene Vorschläge). Den TOP in
    der Mitte lädt die Seite nicht nach: Seine Notizen laufen live über das Mitschreiben.

    Läuft die Sitzung nicht mehr (beendet, abgesagt, Start zurückgenommen), passt die offene Seite nicht mehr: 204 mit dem
    Ereignis ``echtzeit-veraltet``, die Seite bietet „Neu laden“ an, statt Eingaben durch ein Neuladen zu verwerfen.
    """

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        meeting = _sitzung_oder_404(self, kwargs["meeting_id"])
        teil = kwargs["teil"]
        if teil not in ("anwesenheit", "tagesordnung"):
            raise Http404
        if not sitzung.zeigt_sitzungsansicht(meeting, None):
            return HttpResponse(status=204, headers={"HX-Trigger": VERALTET})
        kontext = _basis(self, meeting)
        ordnung = sitzung.tagesordnung(meeting, self.mitglied)
        if teil == "tagesordnung":
            kontext["ordnung"] = ordnung
            return HttpResponse(render_to_string(TAGESORDNUNG, kontext, request=request))
        kontext |= _kopf_kontext(meeting, ordnung, kontext["quorum"], kontext["rechte"]) | {"oob_kopf": True}
        return HttpResponse(render_to_string(ANWESENHEIT, kontext, request=request))


class FactionSessionDocumentView(_SitzungsView):
    """GET: Inhalt eines Reiters unter „Unterlagen“ (HTMX-Teil)."""

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        meeting = _sitzung_oder_404(self, kwargs["meeting_id"])
        item = _top_oder_404(self, meeting, kwargs["item_id"])
        unterlage = sitzung.unterlage_finden(item, self.mitglied, kwargs["schluessel"])
        if unterlage is None:
            raise Http404
        kontext = {"meeting": meeting, "item": item, "org_slug": self.org.slug} | unterlage_kontext(
            unterlage, self.mitglied, request
        )
        return HttpResponse(render_to_string(UNTERLAGE, kontext, request=request))


# =============================================================================
# Aktionen
# =============================================================================


def _mit_meldung(antwort: HttpResponse, meldung: str) -> HttpResponse:
    antwort["HX-Trigger"] = json.dumps({"showToast": {"message": meldung, "type": "success"}})
    return antwort


def _status(ergebnis: Ergebnis) -> int:
    return ergebnis.problem.status if ergebnis.problem is not None else 500


def _ungueltig(ergebnis: Ergebnis) -> set[str]:
    """Felder, die der Vertrag des Befehls abgelehnt hat (422 ``validierung``); leer bei anderen Ablehnungen."""
    problem = ergebnis.problem
    if problem is None or problem.kind != VALIDATION_KIND:
        return set()
    return set(ergebnis.feldfehler)


def _abgelehnt(ergebnis: Ergebnis, felder: dict[str, str] | None = None) -> HttpResponse:
    """
    Antwort auf einen abgelehnten Befehl wie bisher: fehlendes Recht 403, Unbekanntes 404, Konflikte 409 mit dem Satz
    des Befehls, Fehler im Inhalt und fachliche Ablehnungen 400 mit dem Satz. ``felder`` nennt den bisherigen Satz für
    Felder, die schon der Vertrag ablehnt (etwa einen zu langen Titel).
    """
    status = _status(ergebnis)
    problem = ergebnis.problem
    if status == 403:
        gesperrt = problem is not None and problem.detail == befehle_tagesordnung.GESPERRT
        return HttpResponse(befehle_tagesordnung.GESPERRT if gesperrt else KEINE_BERECHTIGUNG, status=403)
    if status == 404:
        raise Http404
    if status in (409, 500, 503):
        return HttpResponse(ergebnis.meldung, status=status)
    ungueltig = _ungueltig(ergebnis)
    for feld, satz in (felder or {}).items():
        if feld in ungueltig:
            return HttpResponse(satz, status=400)
    return HttpResponse(ergebnis.meldung or UNGUELTIG, status=400)


class FactionSessionActionView(_SitzungsView):
    """
    POST: Notizen, Beschluss, Aufgaben, Unterlagen, Anwesenheit, Rollen und TOPs der laufenden Sitzung.

    Jede Änderung ist ein Befehl (Issue #1590, ``apps.work.befehle.laufende_sitzung`` und die Befehle der Tagesordnung
    und Teilnahme); die Handler lesen nur das Formular und antworten wie bisher. Die Suchen nach Vorlagen und Dokumenten
    und das Öffnen einer erfassten Abstimmung lesen nur.
    """

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        meeting = _sitzung_oder_404(self, kwargs["meeting_id"])
        handlers = {
            "notizen": self._notizen,
            "beschluss": self._beschluss,
            "beschluss_aendern": self._beschluss_aendern,
            "beschluss_entfernen": self._beschluss_entfernen,
            "aufgaben": self._aufgaben,
            "aufgabe_erledigt": self._aufgabe_erledigt,
            "datei": self._datei,
            "vorlage_suchen": self._vorlage_suchen,
            "vorlage": self._vorlage,
            "dokument_suchen": self._dokument_suchen,
            "dokument": self._dokument,
            "anwesenheit": self._anwesenheit,
            "gast": self._gast,
            "rollen": self._rollen,
            "top_neu": self._top_neu,
            "top_verschieben": self._top_verschieben,
        }
        handler = handlers.get(_wert(request, "action"))
        if handler is None:
            return HttpResponse(UNGUELTIG, status=400)
        return handler(request, meeting)

    # -- Hilfen ----------------------------------------------------------

    def _top(self, request: HttpRequest, meeting: FactionMeeting) -> FactionAgendaItem:
        return _top_oder_404(self, meeting, _wert(request, "item_id"))

    def _render(self, request: HttpRequest, template: str, kontext: dict[str, Any]) -> HttpResponse:
        return HttpResponse(render_to_string(template, kontext, request=request))

    def _top_basis(self, meeting: FactionMeeting, item: FactionAgendaItem) -> dict[str, Any]:
        return _basis(self, meeting) | top_kontext(self, meeting, item)

    @staticmethod
    def _am_top(meeting: FactionMeeting, item: FactionAgendaItem) -> dict[str, Any]:
        """Inhalt der Befehle am TOP: Der TOP gehört zu genau dieser Sitzung."""
        return {"item": str(item.pk), "meeting": str(meeting.pk)}

    # -- Notizen ---------------------------------------------------------

    def _notizen(self, request: HttpRequest, meeting: FactionMeeting) -> HttpResponse:
        item = self._top(request, meeting)
        # Die Seite nennt die Mitgliedschaft, für die sie aufgebaut wurde. Blieb ein Fenster mit ungesicherten Notizen
        # offen und ist im Browser inzwischen ein anderes Konto angemeldet, wird nichts unter dessen Namen gespeichert
        seite_von = str(request.POST.get("mitglied") or "")
        if seite_von and seite_von != str(self.mitglied.pk):
            return JsonResponse({"fehler": ANDERES_KONTO, "anderes_konto": True}, status=403)
        inhalt = self._am_top(meeting, item) | {"html": str(request.POST.get("html") or "")}
        if "stand" in request.POST:
            inhalt["base"] = str(request.POST["stand"])
        ergebnis = ausfuehren(request, laufende_sitzung.NOTIZEN, inhalt)
        if ergebnis.ok and ergebnis.quittung is not None:
            item.refresh_from_db(fields=["notes_updated_at"])
            return JsonResponse({"stand": ergebnis.quittung.data["stand"], "gespeichert_um": _uhrzeit(item)})
        problem = ergebnis.problem
        if problem is not None and problem.kind == "konflikt":
            # Jemand hat inzwischen gespeichert: aktueller Stand zurück, der Browser behält beide Fassungen
            item.refresh_from_db(fields=["notes_encrypted", "notes_updated_at"])
            aktuell = sitzung.notizen(item)
            antwort = {
                "stand": sitzung.fingerabdruck(aktuell),
                "gespeichert_um": _uhrzeit(item),
                "konflikt": True,
                "html": str(safe_editor_html(aktuell)),
            }
            return JsonResponse(antwort, status=409)
        if _status(ergebnis) == 403:
            return JsonResponse({"fehler": KEINE_BERECHTIGUNG}, status=403)
        if "html" in _ungueltig(ergebnis):
            return JsonResponse({"fehler": "Die Notizen sind zu lang."}, status=400)
        status = _status(ergebnis)
        return JsonResponse({"fehler": ergebnis.meldung or UNGUELTIG}, status=status if status != 422 else 400)

    # -- Beschluss -------------------------------------------------------

    def _beschluss(self, request: HttpRequest, meeting: FactionMeeting) -> HttpResponse:
        item = self._top(request, meeting)
        try:
            stimmen = {k: max(0, int(_wert(request, k) or 0)) for k in ("votes_yes", "votes_no", "votes_abstain")}
        except ValueError:
            return HttpResponse("Ungültige Stimmzahlen.", status=400)
        inhalt = self._am_top(meeting, item) | stimmen
        inhalt |= {"result": _wert(request, "result") or "accepted", "decision_text": _wert(request, "decision_text")}
        # Ohne Anmerkungen: vorhandene aus der bisherigen Ansicht bleiben
        ergebnis = ausfuehren(request, befehle_tagesordnung.ABSTIMMUNG_ERFASSEN, inhalt)
        if not ergebnis.ok:
            return _abgelehnt(ergebnis, {"result": UNGUELTIG})
        item.refresh_from_db()
        kontext = self._top_basis(meeting, item) | {"oob_zeile": True}
        return _mit_meldung(self._render(request, UNTEN, kontext), "Beschluss erfasst")

    def _beschluss_aendern(self, request: HttpRequest, meeting: FactionMeeting) -> HttpResponse:
        """Erfasste Abstimmung zum Ändern öffnen: Sie bleibt gespeichert, bis eine neue erfasst ist (nur lesend)."""
        item = self._top(request, meeting)
        if not sitzung.darf_protokollieren(self.mitglied, meeting):
            return HttpResponse(KEINE_BERECHTIGUNG, status=403)
        if not meeting.abstimmungen_erlaubt:
            return HttpResponse(ABSTIMMUNGEN_AUS, status=400)
        return self._render(request, UNTEN, self._top_basis(meeting, item) | {"aendern": True})

    def _beschluss_entfernen(self, request: HttpRequest, meeting: FactionMeeting) -> HttpResponse:
        """Erfasste Abstimmung wieder entfernen, etwa wenn sie am falschen TOP steht (Issue #1773)."""
        item = self._top(request, meeting)
        ergebnis = ausfuehren(request, befehle_tagesordnung.ABSTIMMUNG_ENTFERNEN, {"item": str(item.pk)})
        if not ergebnis.ok:
            return _abgelehnt(ergebnis)
        # Neu laden: Die entfernte Abstimmung hängt noch am geladenen TOP
        kontext = self._top_basis(meeting, _top_oder_404(self, meeting, item.pk)) | {"oob_zeile": True}
        return _mit_meldung(self._render(request, UNTEN, kontext), "Abstimmung entfernt")

    # -- Aufgaben ----------------------------------------------------------

    def _aufgaben(self, request: HttpRequest, meeting: FactionMeeting) -> HttpResponse:
        item = self._top(request, meeting)
        # Wie bisher: ein zu langer Titel wird gekürzt (das Feld begrenzt ihn ohnehin)
        inhalt = self._am_top(meeting, item) | {"title": _wert(request, "titel")[: sitzung.AUFGABE_TITEL_MAX]}
        if _wert(request, "faellig"):
            inhalt["due_date"] = _wert(request, "faellig")
        personen = [wert for wert in request.POST.getlist("personen") if wert]
        gruppen = [wert for wert in request.POST.getlist("gruppen") if wert]
        if personen:
            inhalt["persons"] = personen
        if gruppen:
            inhalt["groups"] = gruppen
        ergebnis = ausfuehren(request, laufende_sitzung.AUFGABEN, inhalt)
        if not ergebnis.ok or ergebnis.quittung is None:
            return _abgelehnt(ergebnis, {"due_date": "Ungültiges Datum."})
        anzahl = len(ergebnis.quittung.data["tasks"])
        antwort = self._render(request, AUFGABEN, self._top_basis(meeting, item) | {"nach_anlegen": True})
        return _mit_meldung(antwort, "Aufgabe angelegt" if anzahl == 1 else f"{anzahl} Aufgaben angelegt")

    def _aufgabe_erledigt(self, request: HttpRequest, meeting: FactionMeeting) -> HttpResponse:
        """Aufgabe aus dem TOP abhaken oder wieder öffnen, mit dem Recht des Aufgabenboards."""
        item = self._top(request, meeting)
        inhalt = self._am_top(meeting, item) | {"task": _wert(request, "task_id")}
        ergebnis = ausfuehren(request, laufende_sitzung.AUFGABE_UMSCHALTEN, inhalt)
        if not ergebnis.ok or ergebnis.quittung is None:
            return HttpResponse(KEINE_BERECHTIGUNG, status=403)
        antwort = self._render(request, AUFGABEN, self._top_basis(meeting, item))
        erledigt = bool(ergebnis.quittung.data["is_completed"])
        return _mit_meldung(antwort, "Aufgabe erledigt" if erledigt else "Aufgabe wieder offen")

    # -- Unterlagen ----------------------------------------------------------

    def _unterlagen_antwort(
        self, request: HttpRequest, meeting: FactionMeeting, item: FactionAgendaItem, meldung: str, schluessel: str
    ) -> HttpResponse:
        kontext = self._top_basis(meeting, item)
        neu = next((u for u in kontext["unterlagen"] if u.schluessel == schluessel), None)
        if neu is not None:
            kontext |= unterlage_kontext(neu, self.mitglied, request) | {"aktive_unterlage": neu.schluessel}
        # Erste Unterlage eines TOPs: die Spalte „Unterlagen“ entsteht erst, deshalb der ganze TOP
        vorlage = TOP if _wert(request, "ziel") == "fokus" else UNTERLAGEN
        return _mit_meldung(self._render(request, vorlage, kontext), meldung)

    def _darf_anhaengen(self, meeting: FactionMeeting) -> bool:
        return sitzung.darf_unterlagen_anhaengen(self.mitglied, meeting)

    def _datei(self, request: HttpRequest, meeting: FactionMeeting) -> HttpResponse:
        """Datei als Tischvorlage anhängen: Die Datei geht als Anlage des Befehls mit (Name, Größe, SHA-256)."""
        item = self._top(request, meeting)
        inhalt: dict[str, Any] = {"item": str(item.pk)}
        anlagen: dict[str, Any] = {}
        datei = request.FILES.get("file")
        if datei is not None:
            angaben, anlagen = formulare.anlagen([datei])
            inhalt["file"] = angaben[0]
        ergebnis = ausfuehren(request, befehle_tagesordnung.ANHANG_HOCHLADEN, inhalt, anlagen=anlagen)
        if not ergebnis.ok or ergebnis.quittung is None:
            return _abgelehnt(ergebnis)
        schluessel = f"a-{ergebnis.quittung.aggregate_id}"
        return self._unterlagen_antwort(request, meeting, item, "Datei angehängt", schluessel)

    def _vorlage_suchen(self, request: HttpRequest, meeting: FactionMeeting) -> HttpResponse:
        item = self._top(request, meeting)
        if not self._darf_anhaengen(meeting):
            return JsonResponse({"treffer": []}, status=403)
        return JsonResponse({"treffer": sitzung.vorlagen_suchen(item, self.org, _wert(request, "q"))})

    def _vorlage(self, request: HttpRequest, meeting: FactionMeeting) -> HttpResponse:
        item = self._top(request, meeting)
        inhalt = {"item": str(item.pk), "paper": _wert(request, "paper_id")}
        ergebnis = ausfuehren(request, befehle_tagesordnung.VORLAGE_VERKNUEPFEN, inhalt)
        if _status(ergebnis) == 403:
            return HttpResponse(KEINE_BERECHTIGUNG, status=403)
        # Eine Vorlage außerhalb der Kommunen der Organisation verknüpft der Befehl nicht (die Quittung nennt keine)
        daten = ergebnis.quittung.data if ergebnis.quittung is not None else {}
        paper_id = daten.get("paper", "")
        if not paper_id:
            return HttpResponse("Vorlage nicht gefunden.", status=404)
        reiter = sitzung.unterlagen(item, self.mitglied)
        schluessel = next(
            (u.schluessel for u in reiter if str(getattr(u.vorlage or u.objekt, "pk", "")) == paper_id), ""
        )
        return self._unterlagen_antwort(request, meeting, item, "RIS-Vorlage verknüpft", schluessel)

    def _dokument_suchen(self, request: HttpRequest, meeting: FactionMeeting) -> HttpResponse:
        item = self._top(request, meeting)
        if not self._darf_anhaengen(meeting):
            return JsonResponse({"treffer": []}, status=403)
        return JsonResponse({"treffer": sitzung.dokumente_suchen(item, self.mitglied, _wert(request, "q"))})

    def _dokument(self, request: HttpRequest, meeting: FactionMeeting) -> HttpResponse:
        item = self._top(request, meeting)
        inhalt = {"item": str(item.pk), "motion": _wert(request, "motion_id")}
        ergebnis = ausfuehren(request, befehle_tagesordnung.ANTRAG_VERKNUEPFEN, inhalt)
        if _status(ergebnis) == 403:
            return HttpResponse(KEINE_BERECHTIGUNG, status=403)
        if not ergebnis.ok or ergebnis.quittung is None:
            # Unbekannt oder für das Mitglied nicht sichtbar
            return HttpResponse("Dokument nicht gefunden.", status=404)
        schluessel = f"d-{ergebnis.quittung.data['motion']}"
        return self._unterlagen_antwort(request, meeting, item, "Dokument verknüpft", schluessel)

    # -- Anwesenheit und Rollen ------------------------------------------------

    def _anwesenheit_antwort(self, request: HttpRequest, meeting: FactionMeeting) -> HttpResponse:
        meeting.refresh_from_db()
        kontext = _basis(self, meeting)
        ordnung = sitzung.tagesordnung(meeting, self.mitglied)
        kontext |= _kopf_kontext(meeting, ordnung, kontext["quorum"], kontext["rechte"]) | {"oob_kopf": True}
        return self._render(request, ANWESENHEIT, kontext)

    def _anwesenheit_befehl(
        self,
        request: HttpRequest,
        meeting: FactionMeeting,
        name: str,
        inhalt: dict[str, Any],
        *,
        ungueltig: str = UNGUELTIG,
    ) -> HttpResponse:
        """Befehl zur Anwesenheit; Erfolg: Liste und Kopf neu, sonst 403 bzw. 400 mit ``ungueltig`` (leer: Satz)."""
        ergebnis = ausfuehren(request, name, {"meeting": str(meeting.pk), **inhalt})
        if ergebnis.ok:
            return self._anwesenheit_antwort(request, meeting)
        if _status(ergebnis) == 403:
            return HttpResponse(KEINE_BERECHTIGUNG, status=403)
        return HttpResponse(ungueltig or ergebnis.meldung, status=400)

    def _anwesenheit(self, request: HttpRequest, meeting: FactionMeeting) -> HttpResponse:
        inhalt: dict[str, Any] = {}
        for feld, name in (("status", "status"), ("participation_type", "participation_type")):
            if _wert(request, feld):
                inhalt[name] = _wert(request, feld)
        # Mitglied ohne Einladung (Issue #1436): Teilnahme anlegen und setzen
        if _wert(request, "membership_id"):
            inhalt["membership"] = _wert(request, "membership_id")
        elif _wert(request, "attendance_id"):
            inhalt["attendance"] = _wert(request, "attendance_id")
        return self._anwesenheit_befehl(request, meeting, laufende_sitzung.ANWESENHEIT, inhalt)

    def _gast(self, request: HttpRequest, meeting: FactionMeeting) -> HttpResponse:
        # Wie bisher höchstens 200 Zeichen (das Feld begrenzt den Namen ohnehin)
        inhalt = {"attendee_type": "guest", "guest_name": _wert(request, "guest_name")[:200]}
        return self._anwesenheit_befehl(request, meeting, befehle_sitzungen.TEILNAHME_HINZUFUEGEN, inhalt, ungueltig="")

    def _rollen(self, request: HttpRequest, meeting: FactionMeeting) -> HttpResponse:
        # Ein leerer Wert entfernt die Rolle, ein fehlendes Feld lässt sie
        inhalt = {
            name: _wert(request, feld) or None
            for feld, name in (("leitung", "chair"), ("schriftfuehrung", "minute_taker"))
            if feld in request.POST
        }
        return self._anwesenheit_befehl(request, meeting, laufende_sitzung.ROLLEN, inhalt)

    # -- TOP ergänzen (Issue #1166) --------------------------------------------

    def _top_neu(self, request: HttpRequest, meeting: FactionMeeting) -> HttpResponse:
        """
        TOP in der laufenden Sitzung ergänzen. Antwort wie ein TOP-Wechsel auf den neuen TOP (TOP, Leiste unten und
        Tagesordnung, dazu der Kopf mit der Zahl der TOPs); die Notizen des offenen TOPs sichert der Browser vorher
        (``data-sichern-vorher``). Ohne TOP auf der Seite (leere Tagesordnung) lädt der Browser die Seite neu.
        """
        inhalt: dict[str, Any] = {
            "meeting": str(meeting.pk),
            "title": _wert(request, "title"),
            "visibility": _wert(request, "visibility") or "public",
            # ungekürzt: top_hinzufuegen zählt wie der Hinweis im Browser und speichert ohne Rand
            "description": str(request.POST.get("description") or ""),
        }
        if _wert(request, "parent_id"):
            inhalt["parent"] = _wert(request, "parent_id")
        # Gleicher Titel wie ein vorhandener TOP (Issue #1436): erst warnen, mit ``doppelt`` trotzdem anlegen
        if _wert(request, "doppelt"):
            inhalt["allow_duplicate"] = True
        ergebnis = ausfuehren(request, laufende_sitzung.TOP_ERGAENZEN, inhalt)
        if not ergebnis.ok or ergebnis.quittung is None:
            if ergebnis.problem is not None and ergebnis.problem.kind == laufende_sitzung.TOP_DOPPELT:
                warnung = HttpResponse(ergebnis.problem.detail, status=409)
                warnung["X-Top-Doppelt"] = "1"
                return warnung
            felder = {"title": sitzung.TOP_TITEL_ZU_LANG, "parent": sitzung.TOP_ELTERN_WEG, "visibility": UNGUELTIG}
            return _abgelehnt(ergebnis, felder)
        neu = ergebnis.quittung.aggregate_id
        if _wert(request, "neu_laden"):
            return HttpResponseClientRedirect(f"{_urls(meeting)['seite']}?top={neu}")
        return self._top_antwort(request, meeting, neu, "hinzugefügt")

    def _top_antwort(self, request: HttpRequest, meeting: FactionMeeting, top_id: Any, was: str) -> HttpResponse:
        """Antwort wie ein TOP-Wechsel auf diesen TOP, dazu Tagesordnung, Leiste unten und Kopf; Meldung „TOP n was“."""
        item = _top_oder_404(self, meeting, top_id)
        ordnung = sitzung.tagesordnung(meeting, self.mitglied)
        kontext = _basis(self, meeting)
        kontext |= _kopf_kontext(meeting, ordnung, kontext["quorum"], kontext["rechte"])
        kontext |= top_kontext(self, meeting, item, ordnung=ordnung) | {"oob": True, "oob_kopf": True}
        antwort = self._render(request, TOP, kontext)
        antwort["HX-Push-Url"] = f"{_urls(meeting)['seite']}?top={item.pk}"
        return _mit_meldung(antwort, f"TOP {item.number} {was}")

    def _top_verschieben(self, request: HttpRequest, meeting: FactionMeeting) -> HttpResponse:
        """
        TOP in der laufenden Sitzung verschieben (Issue #1436): nach oben, nach unten oder in den anderen Teil der
        Tagesordnung. Antwort wie ein TOP-Wechsel auf denselben TOP mit neuer Nummer; die Notizen sichert der Browser
        vorher (``data-sichern-vorher``). Andere sehen die neue Reihenfolge beim nächsten TOP-Wechsel.
        """
        inhalt = {
            "meeting": str(meeting.pk),
            "item": _wert(request, "item_id"),
            "direction": _wert(request, "richtung"),
        }
        ergebnis = ausfuehren(request, laufende_sitzung.TOP_VERSCHIEBEN, inhalt)
        if not ergebnis.ok or ergebnis.quittung is None:
            if "item" in _ungueltig(ergebnis):
                raise Http404
            return _abgelehnt(ergebnis, {"direction": UNGUELTIG})
        return self._top_antwort(request, meeting, ergebnis.quittung.aggregate_id, "verschoben")


def _uhrzeit(item: FactionAgendaItem) -> str:
    """Uhrzeit der letzten Speicherung der Notizen (HH:MM), leer ohne."""
    geaendert = item.notes_updated_at
    return timezone.localtime(geaendert).strftime("%H:%M") if geaendert else ""
