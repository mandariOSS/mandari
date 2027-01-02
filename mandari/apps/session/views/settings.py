# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Session views.

Einstellungen und Benutzerverwaltung (Issue #27): Benutzer per E-Mail
einladen (Vorbild: Work-Einladungsflow), Rollen zuweisen/entziehen,
Deaktivieren — ohne Django-Admin.

Geschrieben wird nur über Befehle (Issue #1589): Die Views lesen ihr Formular und rufen
``apps.session.befehle.einstellungen`` bzw. ``apps.session.befehle.benutzer``; prüfen, schreiben
und protokollieren tun die Fachfunktionen, für die Oberfläche wie für die Schnittstelle.
"""

import contextlib
import logging
from typing import Any

from django.contrib import messages
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views import View
from django.views.generic import (
    ListView,
    TemplateView,
)

from apps.accounts import known_device, leerlauf
from apps.common.feldverschluesselung import mit_adresse, sortiert
from apps.common.params import uuid_param
from hub.commands import ausfuehren as befehl_ausfuehren

from ..befehle import BEREICH, ausfuehren, benutzer, einstellungen
from ..befehle import zuweisungen as zuweisungs_befehle
from ..einstellungen import ALLE as EINSTELLUNGSRECHTE
from ..models import (
    SessionInvitation,
    SessionOrganization,
    SessionRole,
    SessionRoleAssignment,
    SessionUser,
)
from ..permissions import SessionViewMixin
from ..rechte.aemter import zustaendig_je_konto
from ..services import user_invitations
from .konto_einladung import KONTO_VORHANDEN, konto_anlegen, konto_vorhanden

logger = logging.getLogger(__name__)

#: Meldung bei unbekannter oder ungültiger Rollenkennung im Formular
UNKNOWN_ROLE = benutzer.ROLLE_UNBEKANNT


def role_ids(raw_ids) -> list[str] | None:
    """Rollenkennungen aus dem Formular in der Form des Vertrags; eine ungültige Kennung ergibt None."""
    ids = {uuid_param(raw) for raw in raw_ids if raw}
    if None in ids:
        return None
    return sorted(str(kennung) for kennung in ids)


# =============================================================================
# SETTINGS
# =============================================================================


class SettingsView(SessionViewMixin, TemplateView):
    """
    Einstellungsübersicht.

    Mit jedem Recht erreichbar, das eine Seite der Einstellungen öffnet: Von hier führen die Reiter dorthin, und
    deren Brotkrumen verlinken hierher. Ihre Abschnitte zeigt die Übersicht mit dem Recht dazu: Anmeldung und
    Erinnerungen mit „Einstellungen verwalten“, Bürgerportal und OParl mit „Veröffentlichung“ bzw. „Schnittstellen“.
    """

    template_name = "session/neu/einstellungen/allgemein.html"
    permission_required = list(EINSTELLUNGSRECHTE)
    permission_require_all = False

    def get_context_data(self, **kwargs):
        from hub.adapters.dcat.http import enabled as dcat_enabled

        from ..models import SessionTenant
        from ..services import oparl_access, portal_publication

        context = super().get_context_data(**kwargs)
        context["darf_einstellen"] = self.has_permission("einstellung.verwalten")
        context["darf_oparl"] = self.has_permission("einstellung.schnittstellen_verwalten")
        context["darf_veroeffentlichen"] = self.has_permission("einstellung.veroeffentlichung_verwalten")
        if not (context["darf_einstellen"] or context["darf_oparl"] or context["darf_veroeffentlichen"]):
            return context
        context["leerlauf_auswahl"] = leerlauf.AUSWAHL
        context["reminder_config"] = self.session_tenant.reminder_config()
        context["rsvp_reason_choices"] = SessionTenant.RSVP_REASON_CHOICES
        context["rsvp_audience_choices"] = SessionTenant.RSVP_AUDIENCE_CHOICES
        # Vor Issue #618 beendet: Bestand ohne Hinweis öffentlich, Auswahl anbieten
        context["portal_legacy_stock"] = portal_publication.legacy_stock(self.session_tenant)
        context["oparl_licenses"] = oparl_access.LICENSES
        # Hinweis auf den Datenkatalog nach DCAT-AP.de (Issue #104): Adresse bzw. „ohne Lizenz kein Katalog“
        context["dcat_enabled"] = dcat_enabled()
        # Körperschaften (Issue #756): Kachel erst ab der zweiten Körperschaft, inaktive eingeschlossen – sonst
        # wäre eine deaktivierte zweite über die Oberfläche nicht mehr zu reaktivieren
        from ..services import body_service

        context["has_several_bodies"] = body_service.has_several(self.session_tenant)
        return context


class ReminderSettingsView(SessionViewMixin, View):
    """Fristen-Erinnerungen konfigurieren (Issue #83), Erinnerung zur Ladung mit Anlass, Kreis, Zeitpunkten (#619)."""

    permission_required = "manage_settings"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        from ..models import SessionTenant

        # Formular in die Form des Vertrags: fehlende Haken sind aus, Unlesbares fällt auf den Standard zurück
        inhalt: dict = {}
        for key, default in SessionTenant.REMINDER_DEFAULTS.items():
            if key == "rsvp_days_before":
                continue  # folgt aus den Zeitpunkten
            if key.endswith("_enabled"):
                inhalt[key] = key in request.POST
            else:
                try:
                    inhalt[key] = max(0, min(60, int(request.POST.get(key, "").strip())))
                except (TypeError, ValueError):
                    inhalt[key] = default
        # Erinnerung zur Ladung (Issue #619): Unbekanntes fällt auf den Standard zurück
        reasons = {key for key, _ in SessionTenant.RSVP_REASON_CHOICES}
        audiences = {key for key, _ in SessionTenant.RSVP_AUDIENCE_CHOICES}
        reason = request.POST.get("rsvp_reason", "")
        audience = request.POST.get("rsvp_audience", "")
        inhalt["rsvp_reason"] = reason if reason in reasons else SessionTenant.RSVP_REASON_RESPONSE
        inhalt["rsvp_audience"] = audience if audience in audiences else SessionTenant.RSVP_AUDIENCE_ALL
        ohne_zeitpunkte = False
        if "rsvp_days" in request.POST:
            days = SessionTenant.parse_rsvp_days(request.POST.get("rsvp_days", ""))
            if days:
                inhalt["rsvp_days"] = days
            else:
                ohne_zeitpunkte = True  # die bisherigen Zeitpunkte bleiben
        elif "rsvp_days_before" in request.POST:
            # Formulare mit nur einem Vorlauf (vor Issue #619): ein Zeitpunkt, begrenzt wie die übrigen Fristen
            try:
                inhalt["rsvp_days"] = [max(0, min(60, int(request.POST.get("rsvp_days_before", "").strip())))]
            except (TypeError, ValueError):
                inhalt["rsvp_days"] = [SessionTenant.REMINDER_DEFAULTS["rsvp_days_before"]]

        ergebnis = ausfuehren(request, einstellungen.ERINNERUNGEN, inhalt)
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
            return redirect("session:settings", tenant_slug=tenant_slug)
        if ohne_zeitpunkte:
            messages.warning(
                request, "Keine gültigen Zeitpunkte angegeben – die bisherigen Zeitpunkte bleiben bestehen."
            )
        messages.success(request, "Erinnerungs-Einstellungen gespeichert.")
        return redirect("session:settings", tenant_slug=tenant_slug)


class TwoFactorPolicyView(SessionViewMixin, View):
    """Zwei-Faktor-Pflicht für alle Nutzer und Leerlauf-Grenze für die Verwaltung (apps/accounts/leerlauf.py).

    Administratoren sowie Nutzer mit Benutzer- oder Einstellungsrechten sind
    unabhängig davon immer verpflichtet (apps/accounts/two_factor_policy.py).
    """

    permission_required = "manage_settings"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        # Das Formular der Leerlauf-Grenze nennt die Pflicht nicht: Sie bleibt, wie sie gerade ist
        required = request.POST.get("require_2fa", "1" if self.session_tenant.require_2fa else "0") == "1"
        inhalt: dict[str, Any] = {"required": required}
        leerlauf_gewaehlt = "admin_idle_minutes" in request.POST
        with contextlib.suppress(KeyError, ValueError):
            inhalt["admin_idle_minutes"] = int(request.POST["admin_idle_minutes"])
        ergebnis = ausfuehren(request, einstellungen.ZWEI_FAKTOR, inhalt)
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
        elif leerlauf_gewaehlt:
            messages.success(request, "Gespeichert. Die Grenze gilt spätestens in fünf Minuten für alle Angemeldeten.")
        elif required:
            messages.success(
                request,
                "Zwei-Faktor-Authentifizierung ist jetzt für alle Nutzer verpflichtend. Wer noch keinen "
                "zweiten Faktor hat, richtet ihn bei der nächsten Anmeldung ein.",
            )
        else:
            messages.success(
                request,
                "Die Pflicht für alle Nutzer ist aufgehoben. Für Administratoren und Nutzer mit "
                "Verwaltungsrechten bleibt sie bestehen.",
            )
        return redirect("session:settings", tenant_slug=tenant_slug)


class ImplementationPublishView(SessionViewMixin, View):
    """Öffentliches Beschluss-Tracking ein-/ausschalten (Issue #48)."""

    permission_required = "einstellung.veroeffentlichung_verwalten"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        publish = request.POST.get("publish") == "1"
        ergebnis = ausfuehren(request, einstellungen.UMSETZUNGSSTAND, {"publish": publish})
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
        elif _status(ergebnis) == "veroeffentlicht":
            messages.success(
                request,
                "Umsetzungsstand wird veröffentlicht: Angenommene öffentliche Beschlüsse erscheinen mit "
                "Status-Zeitleiste und öffentlicher Statusmeldung im Bürgerportal.",
            )
        elif _status(ergebnis) == "zurueckgenommen":
            messages.success(request, "Der Umsetzungsstand wird nicht mehr im Bürgerportal gezeigt.")
        return redirect("session:settings", tenant_slug=tenant_slug)


def _status(ergebnis) -> str:
    """Stand aus der Quittung (``status``), leer ohne Quittung."""
    return str(ergebnis.quittung.data.get("status", "")) if ergebnis.quittung is not None else ""


def _anzahl(ergebnis, feld: str) -> int:
    """Zahl aus der Quittung, 0 ohne Angabe."""
    return int(ergebnis.quittung.data.get(feld, 0) or 0) if ergebnis.quittung is not None else 0


class InsightPublishView(SessionViewMixin, View):
    """
    Im Bürgerportal (wieder) veröffentlichen (Issue #36).

    Der Mandant entscheidet, ab wann seine öffentlichen Daten über die OParl-API ins Bürgerportal
    fließen. Das Einschalten registriert die OParl-Quelle (Signal in signals.py), hebt eine beim
    Beenden gewählte Möglichkeit auf und wird im Audit-Log protokolliert. Beenden geht nur über
    :class:`PortalPublicationEndView` mit Auswahl, was mit dem Bestand geschieht (Issue #618).
    """

    permission_required = "einstellung.veroeffentlichung_verwalten"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        tenant = self.session_tenant
        if request.POST.get("publish") != "1":
            # Alte Formulare ohne Auswahl: erst entscheiden, was mit dem Bestand geschieht
            if tenant.insight_publish:
                messages.info(request, "Bitte wählen Sie, was mit den bereits veröffentlichten Daten geschehen soll.")
                return redirect("session:portal_publication_end", tenant_slug=tenant_slug)
            messages.info(request, "Der Veröffentlichungs-Status ist bereits gesetzt.")
            return redirect("session:settings", tenant_slug=tenant_slug)

        ergebnis = ausfuehren(request, einstellungen.BUERGERPORTAL, {"mode": einstellungen.VEROEFFENTLICHT})
        if not ergebnis.ok:
            # Etwa: erst die OParl-Schnittstelle freischalten (Issue #319); feste Meldung, nie Ausnahmetexte
            messages.error(request, ergebnis.meldung)
        elif _status(ergebnis) == einstellungen.UNVERAENDERT:
            messages.info(request, "Der Veröffentlichungs-Status ist bereits gesetzt.")
        elif entries := _anzahl(ergebnis, "eintraege"):
            messages.success(
                request,
                f"Veröffentlichung aktiviert — {entries} zurückgenommene Einträge sind wieder im "
                "Bürgerportal; Änderungen folgen mit dem nächsten Sync-Zyklus.",
            )
        else:
            messages.success(
                request,
                "Veröffentlichung aktiviert — die öffentlichen Daten dieses Mandanten "
                "erscheinen mit dem nächsten Sync-Zyklus im Bürgerportal.",
            )
        return redirect("session:settings", tenant_slug=tenant_slug)


class OParlAccessView(SessionViewMixin, View):
    """
    OParl-Schnittstelle freischalten bzw. die Freischaltung zurücknehmen (Issue #319).

    Bis zur Freischaltung antwortet die Schnittstelle mit 404 und das Bürgerportal registriert keine
    Quelle. Zurücknehmen geht nur, solange der Mandant nicht im Bürgerportal veröffentlicht. Beides steht
    mit Datum am Mandanten und im Audit-Log.
    """

    permission_required = "einstellung.schnittstellen_verwalten"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        if request.POST.get("public") == "1":
            ergebnis = ausfuehren(request, einstellungen.OPARL_SCHNITTSTELLE, {"public": True})
            if not ergebnis.ok:
                messages.error(request, ergebnis.meldung)
            elif _status(ergebnis) == "freigeschaltet":
                messages.success(
                    request,
                    "OParl-Schnittstelle freigeschaltet – öffentliche Daten sind ab sofort abrufbar.",
                )
            else:
                messages.info(request, "Die OParl-Schnittstelle ist bereits freigeschaltet.")
            return redirect("session:settings", tenant_slug=tenant_slug)
        ergebnis = ausfuehren(request, einstellungen.OPARL_SCHNITTSTELLE, {"public": False})
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
        elif _status(ergebnis) == "gesperrt":
            messages.success(request, "Freischaltung zurückgenommen – die OParl-Schnittstelle antwortet mit 404.")
        else:
            messages.info(request, "Die OParl-Schnittstelle ist nicht freigeschaltet.")
        return redirect("session:settings", tenant_slug=tenant_slug)


class OParlLicenseView(SessionViewMixin, View):
    """Lizenz der offenen Daten festlegen (OParl ``license`` an System und Body), mit Audit-Eintrag."""

    permission_required = "einstellung.schnittstellen_verwalten"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        lizenz = (request.POST.get("license", "") or "").strip()
        ergebnis = ausfuehren(request, einstellungen.LIZENZ, {"license": lizenz})
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
        elif _status(ergebnis) == "gespeichert":
            messages.success(request, "Lizenz der offenen Daten gespeichert.")
        else:
            messages.info(request, "Die Lizenz der offenen Daten ist unverändert.")
        return redirect("session:settings", tenant_slug=tenant_slug)


class PortalPublicationEndView(SessionViewMixin, TemplateView):
    """
    Veröffentlichung im Bürgerportal beenden (Issue #618).

    Schritt 1 (GET): drei Möglichkeiten mit Hilfetext. Schritt 2 (POST ohne ``confirm``):
    Zusammenfassung der Folgen für die gewählte Möglichkeit und den heutigen Bestand. Erst die
    Bestätigung (POST mit ``confirm=1``) beendet bzw. wechselt die Möglichkeit, mit Audit-Eintrag.
    """

    template_name = "session/neu/einstellungen/veroeffentlichung_beenden.html"
    permission_required = "einstellung.veroeffentlichung_verwalten"
    http_method_names = ["get", "post"]

    def get_context_data(self, **kwargs):
        from ..services import portal_publication

        context = super().get_context_data(**kwargs)
        tenant = self.session_tenant
        context.update(
            {
                "options": portal_publication.OPTIONS,
                "current": None if tenant.insight_publish else portal_publication.option(tenant.insight_end_mode),
                "state_label": portal_publication.state_label(tenant),
                "inventory": portal_publication.inventory(tenant),
                "implementation_publish": tenant.implementation_publish,
            }
        )
        return context

    def post(self, request, tenant_slug):
        from ..services import portal_publication

        chosen = portal_publication.option(request.POST.get("mode"))
        if chosen is None:
            messages.error(request, "Bitte wählen Sie eine der drei Möglichkeiten.")
            return redirect("session:portal_publication_end", tenant_slug=tenant_slug)
        if request.POST.get("confirm") != "1":
            context = self.get_context_data(chosen=chosen, step="confirm")
            return self.render_to_response(context)
        ergebnis = ausfuehren(request, einstellungen.BUERGERPORTAL, {"mode": chosen.key})
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
            return redirect("session:portal_publication_end", tenant_slug=tenant_slug)
        if _status(ergebnis) == einstellungen.UNVERAENDERT:
            messages.info(request, f"„{chosen.title}“ ist bereits eingestellt.")
        elif chosen.key == self.session_tenant.PORTAL_END_WITHDRAWN:
            messages.success(
                request,
                "Veröffentlichung dauerhaft zurückgenommen: "
                f"{_anzahl(ergebnis, 'eintraege')} Einträge sind nicht mehr im Bürgerportal.",
            )
        elif chosen.key == self.session_tenant.PORTAL_END_ARCHIVED:
            messages.success(request, "Veröffentlichung beendet. Der Bestand bleibt als Archiv mit Hinweis lesbar.")
        else:
            messages.success(
                request, "Veröffentlichung vorübergehend abgeschaltet. Die Seiten im Bürgerportal zeigen einen Hinweis."
            )
        return redirect("session:settings", tenant_slug=tenant_slug)


class UserListView(SessionViewMixin, ListView):
    """List of session users (mit Rollen-Verwaltung und Einladungen)."""

    model = SessionUser
    template_name = "session/neu/einstellungen/benutzer.html"
    context_object_name = "session_users"
    paginate_by = 50
    #: Konten verwalten oder Rollen vergeben: Beides beginnt in dieser Liste (Issue #775)
    permission_required = ["konto.verwalten", "konto.rollen_verwalten"]
    permission_require_all = False

    def get_queryset(self):
        qs = super().get_queryset()
        # Adresse ist verschlüsselt (#1696): sortiert wird nach dem Laden
        return sortiert(qs.select_related("user").prefetch_related("roles", "departments"), "user__email")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["darf_konten_verwalten"] = self.has_permission("konto.verwalten")
        context["darf_rollen_vergeben"] = self.has_permission("konto.rollen_verwalten")
        context["available_roles"] = SessionRole.objects.filter(tenant=self.session_tenant, is_active=True).order_by(
            "-priority"
        )
        context["departments"] = sortiert(
            SessionOrganization.objects.filter(
                tenant=self.session_tenant, organization_type="department", is_active=True
            ),
            "name",
        )
        je_konto = zustaendig_je_konto(self.session_tenant, context["session_users"])
        for person in context["session_users"]:
            person.zustaendig = je_konto.get(person.pk, [])
        context["pending_invitations"] = SessionInvitation.objects.filter(
            tenant=self.session_tenant,
            accepted_at__isnull=True,
            expires_at__gt=timezone.now(),
        ).order_by("-created_at")
        return context


class ScopedPermissionsView(SessionViewMixin, View):
    """
    Schalter „Rechte mit Geltungsbereich“ (Issue #775): Befehl ``session.scoped_permissions.save``, nur für die
    Administration des Mandanten (prüft der Befehl).
    """

    permission_required = "konto.rollen_verwalten"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        an = request.POST.get("enabled") == "1"
        ergebnis = ausfuehren(request, einstellungen.GELTUNGSBEREICH, {"enabled": an})
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
        elif an:
            messages.success(request, "Rechte mit Geltungsbereich sind eingeschaltet.")
        else:
            messages.success(
                request, "Rechte mit Geltungsbereich sind ausgeschaltet; es gelten nur die Rollen im ganzen Mandanten."
            )
        return redirect("session:users", tenant_slug=tenant_slug)


class UserInviteView(SessionViewMixin, TemplateView):
    """Benutzer per E-Mail einladen (mit vorbelegten Rollen)."""

    template_name = "session/neu/einstellungen/einladen.html"
    permission_required = "manage_users"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["darf_rollen_vergeben"] = self.has_permission("konto.rollen_verwalten")
        context["available_roles"] = SessionRole.objects.filter(tenant=self.session_tenant, is_active=True).order_by(
            "-priority"
        )
        return context

    def post(self, request, *args, **kwargs):
        roles = role_ids(request.POST.getlist("roles"))
        if roles is None:
            messages.error(request, UNKNOWN_ROLE)
            return redirect("session:user_invite", tenant_slug=self.session_tenant.slug)
        email = request.POST.get("email", "").strip().lower()
        ergebnis = ausfuehren(request, benutzer.EINLADEN, {"email": email, "roles": roles})
        if ergebnis.ok:
            messages.success(request, f"Einladung an {email} wurde versendet.")
            return redirect("session:users", tenant_slug=self.session_tenant.slug)
        if ergebnis.problem is not None and ergebnis.problem.kind in {"bereits-mitglied", "einladung-offen"}:
            # Schon Mitglied oder schon eingeladen: steht ohnehin in der Benutzerliste
            messages.warning(request, ergebnis.meldung)
            return redirect("session:users", tenant_slug=self.session_tenant.slug)
        messages.error(request, ergebnis.meldung)
        return redirect("session:user_invite", tenant_slug=self.session_tenant.slug)


class UserRolesUpdateView(SessionViewMixin, View):
    """Rollen eines Benutzers zuweisen/entziehen."""

    permission_required = "konto.rollen_verwalten"
    http_method_names = ["post"]

    def post(self, request, tenant_slug, session_user_id):
        target = get_object_or_404(
            SessionUser.objects.select_related("user"), pk=session_user_id, tenant=self.session_tenant
        )
        roles = role_ids(request.POST.getlist("roles"))
        if roles is None:
            messages.error(request, UNKNOWN_ROLE)
            return redirect("session:users", tenant_slug=tenant_slug)
        ergebnis = ausfuehren(request, benutzer.ROLLEN_ZUWEISEN, {"user": str(target.pk), "roles": roles})
        if ergebnis.ok:
            messages.success(request, f"Rollen von {target.user.email} wurden aktualisiert.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("session:users", tenant_slug=tenant_slug)


class UserAssignmentsView(SessionViewMixin, TemplateView):
    """
    Rollen mit Geltungsbereich oder Frist einer Person (Issue #775): Liste der aktiven Zuweisungen, Zuweisen und
    Aufheben über die Befehle ``session.role_assignment.create``/``.revoke``. Ohne Schalter „Rechte mit
    Geltungsbereich“ nur ein Hinweis.
    """

    template_name = "session/neu/einstellungen/zuweisungen.html"
    permission_required = "konto.rollen_verwalten"

    def _ziel(self):
        return get_object_or_404(
            SessionUser.objects.select_related("user", "tenant"),
            pk=self.kwargs["session_user_id"],
            tenant=self.session_tenant,
        )

    def get_context_data(self, **kwargs):
        from ..rechte import zuweisungen

        context = super().get_context_data(**kwargs)
        ziel = self._ziel()
        context["ziel"] = ziel
        context["eingeschaltet"] = self.session_tenant.scoped_permissions_enabled
        context["zuweisungen"] = zuweisungen.aktive_zuweisungen(ziel)
        context["bereiche"] = zuweisungen.bereichsauswahl(self.session_tenant)
        # Administrator-Rollen gibt es nur mandantenweit und unbefristet („Rollen“). Der Name ist verschlüsselt
        # (#1695): nach dem Laden sortieren statt in der Datenbank
        context["available_roles"] = sorted(
            SessionRole.objects.filter(tenant=self.session_tenant, is_active=True, is_admin=False),
            key=lambda rolle: (-rolle.priority, rolle.name.casefold()),
        )
        return context

    def post(self, request, tenant_slug, session_user_id):
        ziel = self._ziel()
        bereich = request.POST.get("bereich", "")
        art, _, kennung = bereich.partition(":")
        inhalt = {
            "user": str(ziel.pk),
            "role": request.POST.get("role", ""),
            "scope_type": art or "mandant",
            "note": request.POST.get("note", ""),
        }
        if kennung:
            inhalt["scope_id"] = kennung
        for feld, name in (("valid_from", "gueltig_von"), ("valid_until", "gueltig_bis")):
            if request.POST.get(name):
                inhalt[feld] = request.POST[name]
        if request.POST.get("zustaendig") == "1":
            inhalt["responsible"] = True
        ergebnis = ausfuehren(request, zuweisungs_befehle.ANLEGEN, inhalt)
        if ergebnis.ok:
            messages.success(request, f"Rolle für {ziel.user.email} zugewiesen.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("session:user_assignments", tenant_slug=tenant_slug, session_user_id=ziel.pk)


class UserAssignmentRevokeView(SessionViewMixin, View):
    """Zuweisung mit Geltungsbereich oder Frist aufheben (Befehl ``session.role_assignment.revoke``, Issue #775)."""

    permission_required = "konto.rollen_verwalten"
    http_method_names = ["post"]

    def post(self, request, tenant_slug, session_user_id, assignment_id):
        # Zuweisung genau dieser Person in diesem Mandanten (sonst 404 statt Aufhebung über eine fremde Adresse)
        zuweisung = get_object_or_404(
            SessionRoleAssignment, pk=assignment_id, user_id=session_user_id, tenant=self.session_tenant
        )
        inhalt = {"assignment": str(zuweisung.pk)}
        if request.POST.get("note", "").strip():
            inhalt["note"] = request.POST["note"]
        ergebnis = ausfuehren(request, zuweisungs_befehle.AUFHEBEN, inhalt)
        if ergebnis.ok:
            messages.success(request, "Zuweisung aufgehoben.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("session:user_assignments", tenant_slug=tenant_slug, session_user_id=session_user_id)


class UserDeactivateView(SessionViewMixin, View):
    """Benutzer deaktivieren/reaktivieren."""

    permission_required = "manage_users"
    http_method_names = ["post"]

    def post(self, request, tenant_slug, session_user_id):
        target = get_object_or_404(
            SessionUser.objects.select_related("user"), pk=session_user_id, tenant=self.session_tenant
        )
        if not target.is_active:
            ergebnis = ausfuehren(request, benutzer.REAKTIVIEREN, {"user": str(target.pk)})
            if ergebnis.ok:
                messages.success(request, f"{target.user.email} wurde reaktiviert.")
            else:
                messages.error(request, ergebnis.meldung)
            return redirect("session:users", tenant_slug=tenant_slug)

        # Adressen der Einladungen, die mit der Deaktivierung verfallen (die Quittung nennt nur Kennungen)
        offene_des_mandanten = SessionInvitation.objects.filter(tenant=self.session_tenant, accepted_at__isnull=True)
        an_die_person = list(mit_adresse(offene_des_mandanten, target.user.email).values_list("pk", flat=True))
        offene = {
            str(kennung): email
            for kennung, email in offene_des_mandanten.filter(
                Q(pk__in=an_die_person) | Q(invited_by=target)
            ).values_list("pk", "email")
        }
        ergebnis = ausfuehren(request, benutzer.DEAKTIVIEREN, {"user": str(target.pk)})
        if not ergebnis.ok or ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return redirect("session:users", tenant_slug=tenant_slug)
        withdrawn = sorted(
            offene[kennung] for kennung in ergebnis.quittung.data.get("zurueckgezogen", []) if kennung in offene
        )
        message = f"{target.user.email} wurde deaktiviert."
        if withdrawn:
            # Die Eingeladenen erfahren es sonst erst am ungültigen Link: Die Verwaltung sieht, wen sie neu einlädt
            anzahl = (
                "1 offene Einladung wurde" if len(withdrawn) == 1 else f"{len(withdrawn)} offene Einladungen wurden"
            )
            message += f" {anzahl} zurückgezogen: {', '.join(withdrawn)}."
        messages.success(request, message)
        return redirect("session:users", tenant_slug=tenant_slug)


class InvitationResendView(SessionViewMixin, View):
    """
    Offene Einladung erneut senden; die Gültigkeit läuft ab jetzt neu (#239).

    Nur noch gültige Einladungen (die Benutzerliste zeigt abgelaufene nicht mehr; dafür gibt es eine
    neue Einladung) und nur im eigenen Rechteumfang – wie beim Einladen selbst.
    """

    permission_required = "manage_users"
    http_method_names = ["post"]

    def post(self, request, tenant_slug, invitation_id):
        invitation = get_object_or_404(
            SessionInvitation,
            pk=invitation_id,
            tenant=self.session_tenant,
            accepted_at__isnull=True,
        )
        ergebnis = ausfuehren(request, benutzer.ERNEUT_SENDEN, {"invitation": str(invitation.pk)})
        if not ergebnis.ok or ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
        elif ergebnis.quittung.data.get("versendet"):
            messages.success(request, f"Einladung an {invitation.email} wurde erneut versendet.")
        else:
            # Neuer Link, neue Frist und die einladende Person sind trotzdem gespeichert
            messages.error(request, f"Die Einladung an {invitation.email} konnte nicht versendet werden.")
        return redirect("session:users", tenant_slug=self.session_tenant.slug)


class InvitationCancelView(SessionViewMixin, View):
    """Offene Einladung zurückziehen."""

    permission_required = "manage_users"
    http_method_names = ["post"]

    def post(self, request, tenant_slug, invitation_id):
        invitation = get_object_or_404(
            SessionInvitation,
            pk=invitation_id,
            tenant=self.session_tenant,
            accepted_at__isnull=True,
        )
        ergebnis = ausfuehren(request, benutzer.ZURUECKZIEHEN, {"invitation": str(invitation.pk)})
        if ergebnis.ok:
            messages.success(request, f"Einladung an {invitation.email} wurde zurückgezogen.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("session:users", tenant_slug=tenant_slug)


class InvitationAcceptView(View):
    """
    Einladung annehmen (öffentliche, token-basierte URL).

    - Angemeldete Nutzer treten direkt bei (E-Mail muss zur Einladung passen).
    - Nutzer ohne Konto registrieren sich über die Einladung (Passwort setzen).

    Den Beitritt prüft und vergibt der Befehl ``session.invitation.accept`` unter Sperre. Das Konto legt die Seite
    vorher an (Sache der Anmeldung, ``apps.accounts``), erst nach einer frischen Prüfung der Einladung: Für eine
    ungültige Einladung entsteht kein Konto.
    """

    template_name = "session/settings/invitation_accept.html"

    def get(self, request, token):
        invitation = user_invitations.open_invitation(token)
        if invitation is None:
            return render(request, self.template_name, {"invalid": True}, status=404)

        email_matches = request.user.is_authenticated and request.user.email.lower() == invitation.email
        return render(
            request,
            self.template_name,
            {
                "invitation": invitation,
                "email_matches": email_matches,
                "needs_account": not request.user.is_authenticated,
            },
        )

    def post(self, request, token):
        invitation = user_invitations.open_invitation(token, fresh=True)
        if invitation is None:
            return render(request, self.template_name, {"invalid": True}, status=404)
        if not request.user.is_authenticated:
            antwort = self._konto_anlegen(request, token, invitation)
            if antwort is not None:
                return antwort

        ergebnis = befehl_ausfuehren(
            request, benutzer.ANNEHMEN, {"token": token}, mandant=f"{BEREICH}:{invitation.tenant_id}"
        )
        if not ergebnis.ok:
            if ergebnis.problem is not None and ergebnis.problem.status == 404:
                # Inzwischen angenommen, zurückgezogen, mit neuem Link erneut gesendet oder ohne einladende Person
                return render(request, self.template_name, {"invalid": True}, status=404)
            messages.error(request, ergebnis.meldung)
            return redirect("session:invitation_accept", token=token)
        messages.success(request, f"Willkommen im Sitzungsdienst von {invitation.tenant.name}.")
        # Diesen Browser kennt das Konto damit (Mail bei neuem Gerät, Issue #1885)
        antwort = redirect("session:dashboard", tenant_slug=invitation.tenant.slug)
        return known_device.remember(request, antwort, request.user.email)

    def _konto_anlegen(self, request, token, invitation):
        """Konto für die Adresse der Einladung anlegen und anmelden; ``None`` bei Erfolg, sonst die Antwort."""
        # Groß-/Kleinschreibung zählt nicht (wie beim Einladen): kein zweites Konto für dieselbe Adresse
        if konto_vorhanden(invitation.email):
            messages.info(request, KONTO_VORHANDEN)
            return redirect("session:invitation_accept", token=token)
        meldungen = konto_anlegen(request, invitation.email)
        for meldung in meldungen:
            messages.error(request, meldung)
        return redirect("session:invitation_accept", token=token) if meldungen else None
