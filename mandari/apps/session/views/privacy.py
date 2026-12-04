# SPDX-License-Identifier: AGPL-3.0-or-later
"""
DSGVO-Paket — Views (Issue #43).

- PrivacySettingsView: Aufbewahrungsfristen je Datenart + Text der
  öffentlichen Datenschutz-Hinweisseite (manage_settings).
- PrivacyPurgeRunView: Anonymisierungs-/Löschlauf aus der UI starten
  (nachweisbar auditiert; Dry-Run möglich).
- PersonDataExportView: Betroffenenauskunft — Export aller gespeicherten
  Daten zu einer Person als JSON (Art. 15 DSGVO); Bankdaten nur mit
  manage_allowances entschlüsselt. Jeder Export wird auditiert.
- PrivacyNoticeView: öffentliche Hinweisseite "Datenschutz im RIS" je
  Mandant (ohne Login).

Einstellungen und Löschlauf sind Befehle (``session.privacy_settings.save``, ``session.privacy_purge.run``,
Issue #1589); die Views lesen nur das Formular.
"""

import logging

from django.contrib import messages
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils.http import content_disposition_header
from django.views import View
from django.views.generic import TemplateView

from apps.common import audit_chain
from apps.common.demo import ist_demo
from apps.common.feldverschluesselung import sortiert

from .. import audit
from ..befehle import ausfuehren, einstellungen
from ..models import SessionPerson, SessionTenant
from ..permissions import SessionPermissionChecker, SessionViewMixin
from ..rahmen import neues_design
from ..services import privacy_service

logger = logging.getLogger(__name__)


class PrivacySettingsView(SessionViewMixin, TemplateView):
    """Datenschutz-Einstellungen: Fristen je Datenart + Hinweisseiten-Text."""

    template_name = "session/settings/privacy.html"
    permission_required = "manage_settings"

    def get_template_names(self):
        # Neues Erscheinungsbild je Mandant (Issue #944, Teil 2b); die bisherige Seite bleibt unverändert
        return (
            ["session/neu/einstellungen/datenschutz.html"]
            if neues_design(self.session_tenant)
            else [self.template_name]
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["privacy"] = privacy_service.get_privacy_settings(self.session_tenant)
        context["persons_for_export"] = sortiert(  # Namen verschlüsselt (#1696)
            SessionPerson.objects.filter(tenant=self.session_tenant), "family_name", "given_name"
        )
        return context

    def post(self, request, *args, **kwargs):
        # Formular in die Form des Vertrags: Fristen ganzzahlig von 0 bis 100 Jahren, Unlesbares wie bisher 0
        inhalt: dict = {}
        for key in privacy_service.RETENTION_KEYS:
            try:
                inhalt[key] = max(0, min(int(request.POST.get(key, 0) or 0), 100))
            except (TypeError, ValueError):
                inhalt[key] = 0
        inhalt["notice"] = (request.POST.get("notice") or "").strip()[:20000]
        # Lesezugriffe auf nichtöffentliche Inhalte protokollieren (Issue #221)
        inhalt["read_logging"] = request.POST.get("read_logging") == "1"

        ergebnis = ausfuehren(request, einstellungen.DATENSCHUTZ, inhalt)
        if ergebnis.ok:
            messages.success(request, "Datenschutz-Einstellungen gespeichert.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("session:privacy_settings", tenant_slug=self.session_tenant.slug)


class PrivacyPurgeRunView(SessionViewMixin, View):
    """Anonymisierungs-/Löschlauf für den Mandanten starten (auditiert)."""

    permission_required = "manage_settings"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        dry_run = request.POST.get("dry_run") == "1"
        # Aus der Oberfläche begrenzt (kein langer Lauf im Request); Rest beim nächsten Lauf
        ergebnis = ausfuehren(request, einstellungen.LOESCHLAUF, {"dry_run": dry_run})
        if not ergebnis.ok or ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return redirect("session:privacy_settings", tenant_slug=tenant_slug)
        stats = ergebnis.quittung.data
        prefix = "Probelauf: " if dry_run else "Löschlauf abgeschlossen: "
        archive = " (vorher archiviert)" if stats.get("audit_archiviert") else ""
        messages.success(
            request,
            f"{prefix}{stats['personen_anonymisiert']} Person(en) anonymisiert, "
            f"{stats['noe_inhalte_geleert']} Sitzung(en) NÖ-Inhalte geleert, "
            f"{stats['audit_geloescht']} Audit-Eintrag/-Einträge gelöscht{archive}, "
            f"{stats['archivpakete_geloescht']} Archivpaket(e) nach Frist gelöscht.",
        )
        skipped = list(stats.get("uebersprungen", []))
        if skipped:
            # Den Befehl für den Altbestand nennt die Meldung nur der Administration (Issue #745)
            betrieb = SessionPermissionChecker(self.session_user).sieht_betriebshinweise
            texte = skipped if betrieb else [audit_chain.ohne_betriebshinweis(text) for text in skipped]
            meldung = "Übersprungen: " + ", ".join(texte)
            # Zeitplan befehl:session_privacy_purge (apps/common/schedules.py) verkettet selbst; die Demo braucht das nicht
            if stats.get("audit_nicht_verkettet") and not ist_demo():
                meldung += ". Der monatliche Lauf am 1. verkettet den Altbestand und holt die Löschung nach."
            messages.info(request, meldung)
        return redirect("session:privacy_settings", tenant_slug=tenant_slug)


class PersonDataExportView(SessionViewMixin, View):
    """Betroffenenauskunft als JSON-Download (Art. 15 DSGVO, auditiert)."""

    permission_required = "manage_settings"

    def get(self, request, tenant_slug, person_id):
        person = get_object_or_404(SessionPerson, pk=person_id, tenant=self.session_tenant)

        include_bank = SessionPermissionChecker(self.session_user).has_permission("manage_allowances")
        # Mit den Rechten der abrufenden Person: Ohne NÖ-Recht nennt die Auskunft keine nichtöffentlichen Titel
        data = privacy_service.subject_access_export(
            self.session_tenant, person, include_bank=include_bank, permissions=self.session_permissions
        )

        audit.log_event(
            "download",
            person,
            tenant=self.session_tenant,
            user=self.session_user,
            request=request,
            changes={"dsgvo_auskunft": {"bankdaten_entschluesselt": include_bank}},
        )

        response = JsonResponse(data, json_dumps_params={"ensure_ascii": False, "indent": 2})
        # Namen außerhalb von Latin-1 („Łukasiewicz“) und Anführungszeichen: RFC 6266 mit filename*
        response["Content-Disposition"] = content_disposition_header(
            True, f"auskunft-{person.family_name.lower()}-{person.given_name.lower()}.json"
        )
        return response


class PrivacyNoticeView(TemplateView):
    """Öffentliche Hinweisseite "Datenschutz im RIS" je Mandant (ohne Login)."""

    template_name = "pages/public/session_privacy.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        tenant = SessionTenant.objects.filter(slug=kwargs.get("tenant_slug"), is_active=True).first()
        if tenant is None:
            raise Http404("Mandant nicht gefunden")
        context["tenant"] = tenant
        context["notice"] = privacy_service.get_privacy_settings(tenant)["notice"]
        return context
