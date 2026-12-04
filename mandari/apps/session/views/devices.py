# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Endgeräte für die digitale Ratsarbeit — UI.

- Gerätebestand (iPads etc.): anlegen, ausgeben, zurücknehmen, Defekt,
  Ausmusterung — mit Historie und Übergabeprotokoll-PDF
- Einmalige Endgeräte-Zuschüsse: erfassen, genehmigen, auszahlen, CSV

Alle Views erfordern die Berechtigung ``manage_devices``.
"""

import logging
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from apps.common.feldverschluesselung import sortiert
from apps.common.formatting import format_money
from apps.common.pdf import html_to_pdf

from .. import audit
from ..befehle import ausfuehren, ladung
from ..models import (
    SessionDevice,
    SessionDeviceGrant,
    SessionPerson,
)
from ..permissions import SessionViewMixin
from ..rahmen import neues_design

logger = logging.getLogger(__name__)

_BOM = "﻿"

#: Spanne eines Endgeräte-Zuschusses (einmalig je Mandatsträger)
GRANT_MIN = Decimal("0.01")
GRANT_MAX = Decimal("99999.00")


def _get_person(view, raw_id):
    if not raw_id:
        return None
    try:
        return SessionPerson.objects.filter(tenant=view.session_tenant, pk=raw_id).first()
    except (ValueError, DjangoValidationError):
        return None


class DeviceListView(SessionViewMixin, TemplateView):
    """Übersicht: Gerätebestand und Zuschüsse."""

    template_name = "session/devices/index.html"
    permission_required = "manage_devices"

    def get_template_names(self):
        # Neues Erscheinungsbild je Mandant (Issue #944); die bisherige Seite bleibt unverändert
        return ["session/neu/endgeraete.html"] if neues_design(self.session_tenant) else [self.template_name]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        devices = list(
            SessionDevice.objects.filter(tenant=self.session_tenant)
            .select_related("issued_to")
            .prefetch_related("logs__person", "logs__created_by__user")
        )
        grants = list(
            SessionDeviceGrant.objects.filter(tenant=self.session_tenant).select_related("person", "approved_by__user")
        )
        context.update(
            {
                "devices": devices,
                "devices_issued": sum(1 for d in devices if d.status == "issued"),
                "devices_stock": sum(1 for d in devices if d.status == "in_stock"),
                "grants": grants,
                "grants_sum": sum(g.amount for g in grants if g.status != "cancelled"),
                "persons": sortiert(  # Namen verschlüsselt (#1696)
                    SessionPerson.objects.filter(tenant=self.session_tenant, is_active=True),
                    "family_name",
                    "given_name",
                ),
            }
        )
        return context


class DeviceSaveView(SessionViewMixin, View):
    """Endgerät anlegen."""

    permission_required = "manage_devices"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        label = request.POST.get("label", "").strip()[:200]
        if not label:
            messages.error(request, ladung.BEZEICHNUNG_FEHLT)
            return redirect("session:devices", tenant_slug=tenant_slug)
        inhalt = {
            "label": label,
            "serial_number": request.POST.get("serial_number", "").strip()[:100],
            "inventory_number": request.POST.get("inventory_number", "").strip()[:100],
            "accessories": request.POST.get("accessories", "").strip()[:300],
        }
        ergebnis = ausfuehren(request, ladung.GERAET_ANLEGEN, inhalt)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
        else:
            device = SessionDevice.objects.get(pk=ergebnis.quittung.reference)
            messages.success(request, f"Endgerät „{device}“ aufgenommen.")
        return redirect("session:devices", tenant_slug=tenant_slug)


#: Aktion aus der Adresse → Befehl
AKTIONEN: dict[str, str] = {
    "issue": ladung.AUSGEBEN,
    "return": ladung.ZURUECKNEHMEN,
    "defect": ladung.DEFEKT,
    "repair": ladung.INSTANDSETZEN,
    "retire": ladung.AUSMUSTERN,
}


class DeviceActionView(SessionViewMixin, View):
    """
    Statuswechsel eines Geräts: ausgeben, zurücknehmen, Defekt, wieder einsatzbereit, Ausmusterung.

    Erlaubt sind nur diese Übergänge: Bestand → ausgegeben → Bestand; Bestand oder ausgegeben → defekt
    → Bestand („wieder einsatzbereit“); alles außer ausgemustert → ausgemustert (endgültig).
    """

    permission_required = "manage_devices"
    http_method_names = ["post"]

    def post(self, request, tenant_slug, device_id, action):
        device = get_object_or_404(SessionDevice.objects.filter(tenant=self.session_tenant), pk=device_id)
        befehl = AKTIONEN.get(action)
        if befehl is None:
            messages.error(request, "Unbekannte Aktion.")
            return redirect("session:devices", tenant_slug=tenant_slug)
        inhalt = {"device": str(device.pk), "note": request.POST.get("note", "").strip()[:500]}
        if action == "issue":
            person = _get_person(self, request.POST.get("person"))
            if person is None:
                messages.error(request, ladung.AUSGABE_NICHT_MOEGLICH)
                return redirect("session:devices", tenant_slug=tenant_slug)
            inhalt["person"] = str(person.pk)
        ergebnis = ausfuehren(request, befehl, inhalt)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return redirect("session:devices", tenant_slug=tenant_slug)
        device.refresh_from_db()
        meldungen = {
            "issue": f"{device.label} an {device.issued_to.display_name if device.issued_to else ''} ausgegeben — "
            "Übergabeprotokoll als PDF verfügbar.",
            "return": f"{device.label} zurückgenommen.",
            "defect": f"{device.label} als defekt erfasst.",
            "repair": f"{device.label} ist wieder im Bestand.",
            "retire": f"{device.label} ausgemustert.",
        }
        messages.success(request, meldungen[action])
        return redirect("session:devices", tenant_slug=tenant_slug)


class DeviceHandoverPdfView(SessionViewMixin, View):
    """Übergabe-/Rückgabeprotokoll als PDF (mit Unterschriftenzeilen)."""

    permission_required = "manage_devices"
    http_method_names = ["get"]

    def get(self, request, tenant_slug, device_id):
        device = get_object_or_404(
            SessionDevice.objects.filter(tenant=self.session_tenant).select_related("issued_to"),
            pk=device_id,
        )
        tenant = self.session_tenant
        context = {
            "tenant": tenant,
            "device": device,
            "person": device.issued_to,
            "variant": "Übergabeprotokoll" if device.status == "issued" else "Geräteprotokoll",
            "generated_at": timezone.localtime(),
            "address_lines": [line for line in (tenant.address or "").splitlines() if line.strip()],
        }
        pdf_bytes = html_to_pdf(render_to_string("session/pdf/device_handover.html", context))
        audit.log_event(
            "download",
            device,
            tenant=tenant,
            user=self.session_user,
            request=request,
            changes={"export": "uebergabeprotokoll", "geraet": str(device)},
        )
        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = 'attachment; filename="uebergabeprotokoll.pdf"'
        return response


class DeviceGrantSaveView(SessionViewMixin, View):
    """Endgeräte-Zuschuss erfassen."""

    permission_required = "manage_devices"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        person = _get_person(self, request.POST.get("person"))
        amount = request.POST.get("amount", "").strip()
        if person is None or not amount:
            messages.error(request, ladung.ZUSCHUSS_ANGABEN)
            return redirect("session:devices", tenant_slug=tenant_slug)
        ergebnis = ausfuehren(
            request,
            ladung.ZUSCHUSS_ERFASSEN,
            {"person": str(person.pk), "amount": amount, "note": request.POST.get("note", "").strip()[:500]},
        )
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return redirect("session:devices", tenant_slug=tenant_slug)
        if ergebnis.quittung.data.get("bereits_zuschuss"):
            messages.warning(
                request,
                f"Hinweis: Für {person.display_name} existiert bereits ein Zuschuss — "
                "der Zuschuss ist üblicherweise einmalig je Wahlperiode.",
            )
        grant = SessionDeviceGrant.objects.get(pk=ergebnis.quittung.reference)
        messages.success(request, f"Zuschuss über {format_money(grant.amount)} für {person.display_name} erfasst.")
        return redirect("session:devices", tenant_slug=tenant_slug)


class DeviceGrantActionView(SessionViewMixin, View):
    """Zuschuss genehmigen, als ausgezahlt markieren oder stornieren."""

    permission_required = "manage_devices"
    http_method_names = ["post"]

    BEFEHLE = {
        "approve": ladung.ZUSCHUSS_GENEHMIGEN,
        "pay": ladung.ZUSCHUSS_AUSZAHLEN,
        "cancel": ladung.ZUSCHUSS_STORNIEREN,
    }

    def post(self, request, tenant_slug, grant_id, action):
        grant = get_object_or_404(
            SessionDeviceGrant.objects.filter(tenant=self.session_tenant).select_related("person"),
            pk=grant_id,
        )
        befehl = self.BEFEHLE.get(action)
        if befehl is None:
            messages.error(request, "Unbekannte Aktion.")
            return redirect("session:devices", tenant_slug=tenant_slug)
        ergebnis = ausfuehren(request, befehl, {"device_grant": str(grant.pk)})
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return redirect("session:devices", tenant_slug=tenant_slug)
        grant.refresh_from_db()
        messages.success(request, f"Zuschuss für {grant.person.display_name}: {grant.get_status_display()}.")
        return redirect("session:devices", tenant_slug=tenant_slug)


class DeviceGrantCsvExportView(SessionViewMixin, View):
    """CSV der Zuschüsse (mit Bankdaten) fürs Finanzverfahren."""

    permission_required = "manage_devices"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        import io

        from apps.common import csv_safety

        grants = list(
            SessionDeviceGrant.objects.filter(tenant=self.session_tenant)
            .exclude(status="cancelled")
            .select_related("person")
        )
        grants = sortiert(grants, "person__family_name", "person__given_name")  # Namen verschlüsselt (#1695)
        if not grants:
            messages.warning(request, "Keine Zuschüsse vorhanden.")
            return redirect("session:devices", tenant_slug=tenant_slug)

        # Bankdaten wie überall nur mit dem Recht für Sitzungsgelder (Kämmerei), nicht mit der Geräteverwaltung
        with_bank = self.has_permission("manage_allowances")
        buffer = io.StringIO()
        writer = csv_safety.writer(buffer, delimiter=";", lineterminator="\r\n")
        header = ["Name", "Betrag", "Status", "Vermerk"]
        writer.writerow([*header, "Kontoinhaber", "IBAN", "BIC"] if with_bank else header)
        for grant in grants:
            person = grant.person
            row = [
                person.display_name,
                f"{grant.amount:.2f}".replace(".", ","),
                grant.get_status_display(),
                grant.note[:200],
            ]
            if with_bank:
                row += [
                    person.get_bank_account_holder_decrypted() or "",
                    person.get_bank_iban_decrypted() or "",
                    person.get_bank_bic_decrypted() or "",
                ]
            writer.writerow(row)
        audit.log_event(
            "download",
            self.session_tenant,
            tenant=self.session_tenant,
            user=self.session_user,
            request=request,
            changes={"export": "endgeraete_zuschuesse_csv", "anzahl": len(grants), "bankdaten": with_bank},
        )
        response = HttpResponse(_BOM + buffer.getvalue(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="endgeraete-zuschuesse.csv"'
        return response
