# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungsgeld-Abrechnung — UI (Issue #38).

Jede Aktion verlangt ihr Einzelrecht (``sitzungsgeld.…``); die Übersichten öffnet jedes davon, Positionen mit Namen
zeigen sie nicht, wer nur die Sätze verwaltet (``entschaedigung.AbrechnungsseiteMixin``, Issue #775).
Ablauf: Sätze pflegen -> Abrechnungslauf für einen Zeitraum -> Genehmigung
(Vier-Augen-Prinzip) -> Export (CSV/SEPA) -> Jahresübersicht.
Jeder Export wird auditiert.

Geschrieben wird nur über Befehle (``apps/session/befehle/sitzungsgeld.py`` für die Stammdaten,
``apps/session/befehle/abrechnung.py`` für Lauf, Genehmigung, Stornierung und Exporte). Bei Exporten kennzeichnet und
protokolliert der Befehl; die Datei baut die View danach mit einer Lesefunktion des Dienstes.
"""

import logging
from datetime import date
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from apps.common.feldverschluesselung import sortiert
from apps.common.params import date_param, uuid_param

from ..befehle import abrechnung, ausfuehren, sitzungsgeld
from ..models import (
    NACHWEISARTEN,
    PERSONENGRUPPEN,
    POSTENARTEN,
    STEUERARTEN,
    SessionAllowance,
    SessionAllowanceRate,
    SessionEntschaedigungsregel,
    SessionFraktionssitzung,
    SessionMeeting,
    SessionOrganization,
    SessionPerson,
)
from ..permissions import SessionViewMixin
from ..rechte.katalog import SITZUNGSGELD, SITZUNGSGELD_POSTEN
from ..services import (
    allowance_service,
    entschaedigung_service,
    entschaedigungsangaben,
    meine_entschaedigung,
    zahlungsauftrag_service,
)
from . import entschaedigung as entschaedigung_views
from .meine_entschaedigung import pdf_antwort

logger = logging.getLogger(__name__)

# UTF-8-BOM für Excel-kompatible CSV-Dateien
_BOM = "﻿"


def _allowance_queryset(view, period_start, period_end, organization_id="", status=""):
    """Positionen des Mandanten im Zeitraum (tenant-sicher, mit Filtern; ungültige Gremiumskennung: keine)."""
    organization_pk = uuid_param(organization_id) if organization_id else None
    qs = allowance_service.listed_allowances(
        view.session_tenant,
        period_start,
        period_end,
        view.session_permissions,
        organization_id=organization_pk,
        status=status,
    )
    return qs.none() if organization_id and organization_pk is None else qs


_INVALID_ORGANIZATION = "Unbekanntes Gremium – bitte ein Gremium aus der Liste wählen."


def _organization_param(view: Any, raw: Any) -> tuple[bool, Any]:
    """
    Gremium aus einem Formularwert: ``(gültig, Gremium)``. Leer heißt alle Gremien, also ``(True, None)``.

    Eine Kennung, die keine UUID ist, ist ungültig (``(False, None)``); die UUID eines fremden oder
    unbekannten Gremiums ergibt wie bisher 404.
    """
    if not raw:
        return True, None
    organization_pk = uuid_param(raw)
    if organization_pk is None:
        return False, None
    return True, get_object_or_404(SessionOrganization, pk=organization_pk, tenant=view.session_tenant)


def _period_body(period_start, period_end, organization=None) -> dict[str, str]:
    """Zeitraum (und Gremium) als Inhalt eines Befehls."""
    body = {"period_start": period_start.isoformat(), "period_end": period_end.isoformat()}
    if organization is not None:
        body["organization"] = str(organization.pk)
    return body


def person_names(tenant, person_ids) -> list[str]:
    """Namen der Personen zu den Kennungen einer Quittung, in deren Reihenfolge."""
    names = {
        str(person.pk): person.display_name
        for person in SessionPerson.objects.filter(tenant=tenant, pk__in=list(person_ids))
    }
    return [names[person_id] for person_id in person_ids if person_id in names]


def _list_url(view, period_start, period_end, organization=None) -> str:
    """Rücksprung auf die Übersicht mit Zeitraum (und Gremium)."""
    query = {"from": period_start.isoformat(), "to": period_end.isoformat()}
    if organization is not None:
        query["organization"] = str(organization.pk)
    return f"{reverse('session:allowances', kwargs={'tenant_slug': view.session_tenant.slug})}?{urlencode(query)}"


def _report_corrections(request, cancelled: int, reactivated: int = 0) -> None:
    """Hinweis auf Positionen, die der Abgleich mit Anwesenheit und Absage storniert oder wieder aufgenommen hat."""
    if cancelled:
        messages.warning(
            request,
            f"{cancelled} Position(en) storniert: Die Sitzung wurde abgesagt oder die Anwesenheit ist nicht mehr "
            "anrechenbar.",
        )
    if reactivated:
        messages.info(
            request,
            f"{reactivated} stornierte Position(en) wieder aufgenommen (Anwesenheit wieder anrechenbar) – "
            "bitte erneut genehmigen.",
        )


def warn_nothing_to_export(request, selection, text: str) -> None:
    """
    Hinweis, wenn der SEPA-Export nichts Neues findet. Wurde die Auswahl gerade exportiert (etwa bei
    einem Doppelklick), nennt er die Referenz der erzeugten Datei (Issue #428).
    """
    reference = allowance_service.last_export_reference(selection)
    if reference:
        text += f" Zuletzt exportiert mit Referenz {reference}."
    messages.warning(request, text)


class AllowanceListView(entschaedigung_views.AbrechnungsseiteMixin, TemplateView):
    """Sitzungsgeld-Übersicht: Sätze, Abrechnungslauf, Positionen, Exporte."""

    template_name = "session/neu/sitzungsgelder.html"
    permission_required = list(SITZUNGSGELD)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        period_start, period_end = allowance_service.parse_period(
            self.request.GET.get("from", ""), self.request.GET.get("to", "")
        )
        if period_start is None:
            messages.error(self.request, "Ungültiger Zeitraum — es wird der laufende Monat angezeigt.")
            period_start, period_end = allowance_service.parse_period("", "")

        organization_id = self.request.GET.get("organization", "")
        if organization_id and uuid_param(organization_id) is None:
            messages.error(self.request, f"{_INVALID_ORGANIZATION} Es werden alle Gremien angezeigt.")
            organization_id = ""
        status = self.request.GET.get("status", "")
        # Namen und Beträge nur mit einem Recht an den Positionen, nicht schon mit dem für die Sätze
        allowances = (
            list(_allowance_queryset(self, period_start, period_end, organization_id, status))
            if context["darf_posten"]
            else []
        )
        for allowance in allowances:
            # Grundlage entfallen (Sitzung abgesagt, Anwesenheit korrigiert): Genehmigung und Export stornieren
            allowance.basis_missing = allowance.status in allowance_service.OPEN_STATUSES and not (
                allowance_service.has_basis(allowance)
            )

        context["period_start"] = period_start
        context["period_end"] = period_end
        context["selected_organization"] = organization_id
        context["selected_status"] = status
        context["allowances"] = allowances
        # Stornierte Positionen zählen nicht zur Summe
        context["total_amount"] = sum((a.amount for a in allowances if a.status != "cancelled"), Decimal("0.00"))
        context["pending_count"] = sum(1 for a in allowances if a.status == "pending")
        context["approved_count"] = sum(1 for a in allowances if a.status == "approved")
        context["paid_count"] = sum(1 for a in allowances if a.status == "paid")
        context["transferred_count"] = sum(1 for a in allowances if a.status == "transferred")
        # Finanzverfahren (Issue #593): Übergabe nur mit eingeschalteter Anbindung, Stand der letzten Übergabe
        context["finanzverfahren"] = zahlungsauftrag_service.anbindung_bereit(self.session_tenant)
        context["letzte_uebergabe"] = (
            zahlungsauftrag_service.letzte_uebergabe(self.session_tenant) if context["finanzverfahren"] else None
        )

        context["organizations"] = sortiert(
            SessionOrganization.objects.filter(tenant=self.session_tenant, is_active=True), "name"
        )
        context["rates"] = SessionAllowanceRate.objects.filter(organization__tenant=self.session_tenant).select_related(
            "organization"
        )
        context["rate_roles"] = SessionAllowanceRate._meta.get_field("role").choices
        context["allowance_statuses"] = SessionAllowance._meta.get_field("status").choices
        context["debtor"] = allowance_service.debtor_settings(self.session_tenant) if context["darf_saetze"] else {}
        context.update(self._entschaedigung(allowances, period_start, period_end))
        return context

    def _entschaedigung(self, allowances, period_start, period_end) -> dict:
        """Regeln, Prüfhinweise und Auswahl für „Posten hinzufügen“ (Entschädigung 2.0, Issue #152)."""
        hinweise = entschaedigung_service.pruefhinweise(allowances)
        for allowance in allowances:
            allowance.hinweise = hinweise.get(allowance.pk, [])
        tenant = self.session_tenant
        sitzungen = (
            SessionMeeting.objects.filter(
                tenant=tenant, cancelled=False, start__date__gte=period_start, start__date__lte=period_end
            )
            .select_related("organization")
            .annotate(label=allowance_service.meeting_label_expression(self.session_permissions, prefix=""))
            .order_by("start")
        )
        fraktionssitzungen = (
            SessionFraktionssitzung.objects.filter(
                tenant=tenant,
                status=SessionFraktionssitzung.STATUS_ANERKANNT,
                datum__gte=period_start,
                datum__lte=period_end,
            )
            .select_related("fraktion")
            .order_by("datum", "beginn")
        )
        return {
            "regeln": entschaedigung_views.regeln_fuer_liste(tenant),
            "postenarten": POSTENARTEN,
            "personengruppen": PERSONENGRUPPEN,
            "anlaesse": SessionEntschaedigungsregel.ANLASS_CHOICES[1:],
            "gremiumsarten": SessionOrganization._meta.get_field("organization_type").choices,
            "nachweisarten": NACHWEISARTEN,
            "steuerarten": STEUERARTEN,
            "personen": sortiert(
                SessionPerson.objects.filter(tenant=tenant, is_active=True), "family_name", "given_name"
            ),
            "anlass_sitzungen": sitzungen,
            "anlass_fraktionssitzungen": fraktionssitzungen,
            "pruefhinweise_anzahl": sum(1 for a in allowances if a.hinweise),
            "angaben_moeglich": bool(entschaedigungsangaben.arten(tenant)),
            "angaben_offen": entschaedigungsangaben.offene(tenant).count(),
            "fraktionssitzungen_gemeldet": SessionFraktionssitzung.objects.filter(
                tenant=tenant,
                status=SessionFraktionssitzung.STATUS_GEMELDET,
                datum__gte=period_start,
                datum__lte=period_end,
            ).count(),
            "heute": timezone.localdate(),
        }


class AllowanceRateSaveView(SessionViewMixin, View):
    """Entschädigungssatz je Gremium/Funktion speichern."""

    permission_required = "sitzungsgeld.saetze_verwalten"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        valid, organization = _organization_param(self, request.POST.get("organization"))
        if organization is None:
            messages.error(request, _INVALID_ORGANIZATION if not valid else "Bitte ein Gremium wählen.")
            return redirect("session:allowances", tenant_slug=tenant_slug)
        role = request.POST.get("role", "member")
        valid_roles = {c[0] for c in SessionAllowanceRate._meta.get_field("role").choices}
        if role not in valid_roles:
            role = "member"
        amount = request.POST.get("amount", "").strip()
        if not amount:
            messages.error(request, sitzungsgeld.SATZ_BETRAG)
            return redirect("session:allowances", tenant_slug=tenant_slug)
        ergebnis = ausfuehren(
            request,
            sitzungsgeld.SATZ_SETZEN,
            {"organization": str(organization.pk), "role": role, "amount": amount},
        )
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return redirect("session:allowances", tenant_slug=tenant_slug)
        rate = SessionAllowanceRate.objects.get(pk=ergebnis.quittung.reference)
        messages.success(
            request,
            f"Satz für {organization.name} / {rate.get_role_display()}: {ergebnis.quittung.data['betrag']} EUR gespeichert.",
        )
        return redirect("session:allowances", tenant_slug=tenant_slug)


class AllowanceRateDeleteView(SessionViewMixin, View):
    """Entschädigungssatz löschen (Fallback: Gremiums-Standardsatz)."""

    permission_required = "sitzungsgeld.saetze_verwalten"
    http_method_names = ["post"]

    def post(self, request, tenant_slug, rate_id):
        rate = get_object_or_404(SessionAllowanceRate, pk=rate_id, organization__tenant=self.session_tenant)
        ergebnis = ausfuehren(request, sitzungsgeld.SATZ_LOESCHEN, {"allowance_rate": str(rate.pk)})
        if ergebnis.ok:
            messages.success(request, "Entschädigungssatz entfernt.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("session:allowances", tenant_slug=tenant_slug)


class AllowanceDebtorSaveView(SessionViewMixin, View):
    """SEPA-Auftraggeberkonto der Kommune speichern (Mandanten-Einstellungen)."""

    permission_required = "sitzungsgeld.saetze_verwalten"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        inhalt = {feld: str(request.POST.get(feld) or "") for feld in ("debtor_name", "debtor_iban", "debtor_bic")}
        ergebnis = ausfuehren(request, sitzungsgeld.AUFTRAGGEBER_SETZEN, inhalt)
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
            return redirect("session:allowances", tenant_slug=tenant_slug)
        messages.success(request, "Auftraggeberkonto für den SEPA-Export gespeichert.")
        return redirect("session:allowances", tenant_slug=tenant_slug)


class AllowanceGenerateView(SessionViewMixin, View):
    """Abrechnungslauf: Positionen aus Anwesenheiten erzeugen."""

    permission_required = "manage_allowances"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        period_start, period_end = allowance_service.parse_period(
            request.POST.get("from", ""), request.POST.get("to", "")
        )
        if period_start is None:
            messages.error(request, "Ungültiger Zeitraum für den Abrechnungslauf.")
            return redirect("session:allowances", tenant_slug=tenant_slug)

        valid, organization = _organization_param(self, request.POST.get("organization"))
        if not valid:
            messages.error(request, _INVALID_ORGANIZATION)
            return redirect("session:allowances", tenant_slug=tenant_slug)

        back = redirect(_list_url(self, period_start, period_end, organization))
        ergebnis = ausfuehren(request, abrechnung.LAUF, _period_body(period_start, period_end, organization))
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return back
        run = ergebnis.quittung.data
        messages.success(
            request,
            f"Abrechnungslauf: {run['erzeugt']} Position(en) über {run['summe']} EUR erzeugt "
            f"({run['uebersprungen_vorhanden']} bereits abgerechnet, {run['uebersprungen_satz_null']} ohne Satz).",
        )
        if run.get("uebersprungen_grenze"):
            messages.info(
                request,
                f"{run['uebersprungen_grenze']} Posten nicht erzeugt: Höchstzahl je Tag oder Jahr laut Regel erreicht.",
            )
        if run.get("zu_hoch"):
            faelle = ", ".join(
                f"{dict(POSTENARTEN).get(fall['art'], fall['art'])} am {date.fromisoformat(fall['tag']):%d.%m.%Y}"
                for fall in run["zu_hoch"][:5]
            )
            messages.warning(
                request,
                f"{len(run['zu_hoch'])} Posten nicht erzeugt, der Betrag läge über 999.999,99 € ({faelle}). Bitte "
                "Satz und Höchstbetrag der Regel sowie die Entfernung im Entschädigungsprofil prüfen.",
            )
        if run.get("profil_nicht_lesbar"):
            messages.warning(
                request,
                f"Für {run['profil_nicht_lesbar']} Person(en) ist das Entschädigungsprofil gerade nicht lesbar; für "
                "sie hat der Lauf nichts angelegt. Bitte den Lauf später wiederholen.",
            )
        if run.get("ohne_sitzungsende"):
            messages.warning(
                request,
                f"Für {run['ohne_sitzungsende']} Teilnahme(n) fehlt das Ende der Sitzung; Verdienstausfall ist dort "
                "nicht berechnet. Bitte das Ende in der Sitzung eintragen und den Lauf wiederholen.",
            )
        _report_corrections(request, run["storniert"], run["wieder_aufgenommen"])
        return back


class AllowanceApproveView(SessionViewMixin, View):
    """Genehmigung der Positionen im Zeitraum (Vier-Augen-Prinzip)."""

    permission_required = "sitzungsgeld.anordnen"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        period_start, period_end = allowance_service.parse_period(
            request.POST.get("from", ""), request.POST.get("to", "")
        )
        if period_start is None:
            messages.error(request, "Ungültiger Zeitraum für die Genehmigung.")
            return redirect("session:allowances", tenant_slug=tenant_slug)

        valid, organization = _organization_param(self, request.POST.get("organization"))
        if not valid:
            messages.error(request, _INVALID_ORGANIZATION)
            return redirect("session:allowances", tenant_slug=tenant_slug)
        back = redirect(_list_url(self, period_start, period_end, organization))
        # Der Befehl zieht zuerst die Korrekturen seit dem Lauf nach: Ohne Grundlage wird nichts genehmigt
        ergebnis = ausfuehren(request, abrechnung.GENEHMIGEN, _period_body(period_start, period_end, organization))
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return back
        stats = ergebnis.quittung.data
        _report_corrections(request, stats["storniert"])
        if stats["vier_augen_gesperrt"]:
            messages.warning(
                request,
                f"{stats['vier_augen_gesperrt']} Position(en) nicht genehmigt — Vier-Augen-Prinzip: "
                "Sie haben den Abrechnungslauf selbst erzeugt oder das Empfängerkonto geändert.",
            )
        if stats.get("nachweis_fehlt"):
            messages.warning(
                request,
                f"{stats['nachweis_fehlt']} Posten nicht genehmigt — der Nachweis fehlt. Nach Eingang bitte beim "
                "Posten „Nachweis liegt vor“ setzen.",
            )
        if stats["genehmigt"]:
            messages.success(request, f"{stats['genehmigt']} Position(en) genehmigt.")
        elif not stats["vier_augen_gesperrt"] and not stats.get("nachweis_fehlt"):
            messages.info(request, "Keine ausstehenden Positionen im Zeitraum.")
        return back


class AllowanceCancelView(SessionViewMixin, View):
    """
    Position von Hand stornieren, z. B. bei Verzicht oder Doppelerfassung.

    Nur offene (ausstehend/genehmigt) und noch nicht exportierte Positionen; ausgezahlte sind überwiesen und
    werden außerhalb von mandari korrigiert. Eine von Hand stornierte Position lebt im nächsten Abrechnungslauf
    nicht wieder auf. Protokoll: „Entschädigung storniert“ über das Audit-Signal.
    """

    permission_required = "manage_allowances"
    http_method_names = ["post"]

    def post(self, request, tenant_slug, allowance_id):
        allowance = get_object_or_404(
            SessionAllowance.objects.select_related("person", "attendance__meeting", "fraktionsteilnahme__sitzung"),
            pk=allowance_id,
            tenant=self.session_tenant,
        )
        ergebnis = ausfuehren(request, abrechnung.STORNIEREN, {"allowance": str(allowance.pk)})
        if ergebnis.ok:
            tag = allowance.anlass_datum
            messages.success(
                request,
                f"Position für {allowance.person.display_name}" + (f" ({tag:%d.%m.%Y})" if tag else "") + " storniert.",
            )
        else:
            messages.error(request, ergebnis.meldung)
        period_start = date_param(request.POST.get("from"))
        period_end = date_param(request.POST.get("to"))
        if period_start and period_end:
            return redirect(_list_url(self, period_start, period_end))
        return redirect("session:allowances", tenant_slug=tenant_slug)


class AllowanceCsvExportView(SessionViewMixin, View):
    """Generischer CSV-Export fürs Finanzverfahren (auditiert)."""

    permission_required = "sitzungsgeld.exportieren"

    def get(self, request, tenant_slug):
        period_start, period_end = allowance_service.parse_period(
            request.GET.get("from", ""), request.GET.get("to", "")
        )
        if period_start is None:
            return HttpResponse(status=400)

        status = request.GET.get("status", "")
        raw_organization = request.GET.get("organization", "")
        organization_pk = uuid_param(raw_organization)
        statuses = {value for value, _ in SessionAllowance._meta.get_field("status").choices or ()}
        allowances: list = []
        # Ungültige Gremiumskennung oder unbekannter Status: wie bisher eine Datei ohne Positionen
        if (not raw_organization or organization_pk) and (not status or status in statuses):
            # Der Befehl protokolliert den Abruf; die Positionen liest dieselbe Funktion wie der Befehl (stornierte
            # nur auf ausdrücklichen Filter, offene ohne Grundlage nie)
            body = _period_body(period_start, period_end)
            if organization_pk:
                body["organization"] = organization_pk
            if status:
                body["status"] = status
            ergebnis = ausfuehren(request, abrechnung.CSV_EXPORT, body)
            if not ergebnis.ok:
                messages.error(request, ergebnis.meldung)
                return redirect(_list_url(self, period_start, period_end))
            allowances = allowance_service.csv_export_allowances(
                self.session_tenant,
                period_start,
                period_end,
                self.session_permissions,
                organization_id=organization_pk,
                status=status,
            )
        csv_text = allowance_service.build_export_csv(allowances)

        response = HttpResponse(_BOM + csv_text, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = (
            f'attachment; filename="sitzungsgeld-{period_start.isoformat()}-{period_end.isoformat()}.csv"'
        )
        return response


class AllowanceSepaExportView(SessionViewMixin, View):
    """
    SEPA-pain.001-Export der GENEHMIGTEN Positionen (auditiert).

    Kennzeichnet die exportierten Positionen als übergeben (ausgezahlt erst nach der Bestätigung, Issue #593) und vergibt eine
    fortlaufende Export-Referenz fürs Finanzverfahren. Atomar und unter Sperre
    (``allowance_service.export_sepa``): Ein doppelt ausgelöster Export gibt
    keine Position zweimal aus (Issue #428).
    """

    permission_required = "sitzungsgeld.exportieren"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        period_start, period_end = allowance_service.parse_period(
            request.POST.get("from", ""), request.POST.get("to", "")
        )
        if period_start is None:
            messages.error(request, "Ungültiger Zeitraum für den SEPA-Export.")
            return redirect("session:allowances", tenant_slug=tenant_slug)

        valid, organization = _organization_param(self, request.POST.get("organization"))
        if not valid:
            messages.error(request, _INVALID_ORGANIZATION)
            return redirect("session:allowances", tenant_slug=tenant_slug)
        back = redirect(_list_url(self, period_start, period_end, organization))

        # Der Befehl prüft das Auftraggeberkonto, zieht die Korrekturen seit der Genehmigung nach (ohne Grundlage
        # keine Überweisung) und kennzeichnet nur Positionen von Personen MIT IBAN als übergeben
        ergebnis = ausfuehren(request, abrechnung.SEPA_EXPORT, _period_body(period_start, period_end, organization))
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return back
        export = ergebnis.quittung.data
        _report_corrections(request, export["storniert"])
        reference, skipped = export["referenz"], person_names(self.session_tenant, export["ohne_iban"])
        if not reference and not export["ohne_iban"]:
            selection = _allowance_queryset(
                self, period_start, period_end, str(organization.pk) if organization else ""
            )
            warn_nothing_to_export(
                request, selection, "Keine genehmigten Positionen im Zeitraum — nichts zu exportieren."
            )
            return back
        if not reference:
            messages.error(
                request,
                "SEPA-Export nicht möglich — für keine der Personen ist eine IBAN hinterlegt: " + ", ".join(skipped),
            )
            return back
        if skipped:
            messages.warning(
                request,
                "Ohne IBAN übersprungen (Positionen bleiben genehmigt): " + ", ".join(skipped),
            )

        xml = allowance_service.exported_sepa_xml(self.session_tenant, reference, kind=allowance_service.KIND_SESSION)
        response = HttpResponse(xml, content_type="application/xml")
        response["Content-Disposition"] = f'attachment; filename="{reference}-pain001.xml"'
        return response


class AllowanceNoticePdfView(SessionViewMixin, View):
    """Abrechnungsmitteilung als PDF je Empfänger (Issue #38)."""

    permission_required = list(SITZUNGSGELD_POSTEN)
    permission_require_all = False

    def get(self, request, tenant_slug, person_id):
        period_start, period_end = allowance_service.parse_period(
            request.GET.get("from", ""), request.GET.get("to", "")
        )
        if period_start is None:
            return HttpResponse(status=400)

        person = get_object_or_404(SessionPerson, pk=person_id, tenant=self.session_tenant)
        allowances = list(_allowance_queryset(self, period_start, period_end).filter(person=person))
        if not allowances:
            messages.warning(request, f"Keine Sitzungsgeld-Positionen für {person.display_name} im Zeitraum.")
            return redirect("session:allowances", tenant_slug=tenant_slug)

        pdf_bytes = allowance_service.build_notice_pdf(
            self.session_tenant, person, allowances, period_start, period_end
        )
        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = (
            f'attachment; filename="abrechnung-{person.family_name.lower()}-'
            f'{period_start.isoformat()}-{period_end.isoformat()}.pdf"'
        )
        return response


class AllowanceCertificateView(SessionViewMixin, View):
    """Jahresbescheinigung einer Person als PDF (Issue #152), dieselbe wie in „Meine Entschädigung“."""

    permission_required = list(SITZUNGSGELD_POSTEN)
    permission_require_all = False

    def get(self, request, tenant_slug, person_id):
        year = allowance_service.parse_year(request.GET.get("year"))
        if year is None:
            return HttpResponse(status=400)
        person = get_object_or_404(
            SessionPerson.objects.select_related("tenant"), pk=person_id, tenant=self.session_tenant
        )
        inhalt = meine_entschaedigung.bescheinigung_pdf(person, year)
        if inhalt is None:
            messages.info(request, f"{year} wurde für {person.display_name} nichts ausgezahlt.")
            jahr_url = reverse("session:allowance_year", kwargs={"tenant_slug": tenant_slug})
            return redirect(f"{jahr_url}?year={year}")
        return pdf_antwort(inhalt, f"bescheinigung-entschaedigung-{year}.pdf")


class AllowanceYearView(entschaedigung_views.AbrechnungsseiteMixin, TemplateView):
    """Jahresübersicht je Person (Grundlage Steuerbescheinigung)."""

    template_name = "session/neu/sitzungsgelder_jahr.html"

    def get(self, request, *args, **kwargs):
        current_year = timezone.localdate().year
        raw_year = request.GET.get("year")
        year = allowance_service.parse_year(raw_year) if raw_year else current_year
        if year is None:
            if request.GET.get("format") == "csv":
                return HttpResponse(status=400)
            messages.error(
                request,
                f"Ungültiges Jahr – bitte ein Jahr von {allowance_service.YEAR_MIN} bis "
                f"{allowance_service.YEAR_MAX} angeben. Angezeigt wird {current_year}.",
            )
            year = current_year
        self.year = year

        if request.GET.get("format") == "csv":
            # Der Befehl protokolliert den Abruf, die Datei entsteht aus der Jahresübersicht
            ergebnis = ausfuehren(request, abrechnung.JAHR_CSV_EXPORT, {"year": year})
            if not ergebnis.ok:
                messages.error(request, ergebnis.meldung)
                year_url = reverse("session:allowance_year", kwargs={"tenant_slug": self.session_tenant.slug})
                return redirect(f"{year_url}?year={year}")
            rows = allowance_service.year_summary(self.session_tenant, year)
            csv_text = allowance_service.year_summary_csv(rows, year)
            response = HttpResponse(_BOM + csv_text, content_type="text/csv; charset=utf-8")
            response["Content-Disposition"] = f'attachment; filename="sitzungsgeld-jahr-{year}.csv"'
            return response

        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["year"] = self.year
        context["year_min"] = allowance_service.YEAR_MIN
        context["year_max"] = allowance_service.YEAR_MAX
        # Personenseite verlangt das Sitzungs-Sichtrecht – ohne es kein Link (sonst 403)
        context["can_view_persons"] = self.has_permission("person.sehen")
        context["rows"] = allowance_service.year_summary(self.session_tenant, self.year)
        context["totals"] = allowance_service.year_summary_totals(context["rows"])
        return context
