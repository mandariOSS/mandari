# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Session admin configuration.

Uses Django Unfold admin theme for a modern, clean interface.

IMPORTANT: This admin is for SYSTEM-LEVEL management only.
Personal data (users, persons, attendance, allowances, etc.) is managed
through the Session portal itself, NOT through Django admin.

This ensures data isolation between tenants and prevents Django admins
from accessing personal information.
"""

import uuid
from typing import Any

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.options import csrf_protect_m
from django.db import models, transaction
from django.http import HttpRequest
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html
from unfold.admin import ModelAdmin, TabularInline
from unfold.decorators import action
from unfold.widgets import UnfoldAdminTextInputWidget

from apps.common.admin_mixins import (
    BestaetigungAdminMixin,
    GeheimtextNichtSortierbarMixin,
    GeheimtextSucheMixin,
    ImmutableAdminMixin,
    confirm_before_change,
    status_pill,
)

from . import audit
from .models import (
    AKTE_GREMIUM,
    SessionAgendaItem,
    SessionAnmeldedienst,
    SessionAPIToken,
    SessionApplication,
    SessionAuditLog,
    SessionBody,
    SessionConsultation,
    SessionFile,
    SessionLegislativeTerm,
    SessionMeeting,
    SessionOrganization,
    SessionPaper,
    SessionProtocol,
    SessionRole,
    SessionStateProfile,
    SessionTenant,
    SessionTenantGroup,
    SessionTenantGroupMembership,
    SessionTenantGroupTenant,
)

# NOTE: The following models are intentionally NOT registered in Django admin
# to ensure data isolation and privacy:
# - SessionUser: User-tenant relationships (personal data)
# - SessionPerson: Council members with personal details (address, bank, etc.)
# - SessionAttendance: Individual attendance records
# - SessionAllowance: Payment information
# - SessionOrganizationMembership: Member relationships
#
# These are managed through the Session portal itself.


class TokenErzeugenForm(forms.Form):
    """Bestätigung „API-Token erzeugen“ am Mandanten: Ohne abgeschicktes Formular entsteht kein Token."""

    name = forms.CharField(
        label="Name",
        max_length=100,
        help_text="Wofür der Zugang gedacht ist, z. B. der Name der Fraktion.",
        widget=UnfoldAdminTextInputWidget,
    )


def _save_each(queryset, **changes) -> int:
    """Sammel-Aktion als Einzel-Speichern: Signale (Audit, Rückmeldungen) laufen für jedes Objekt."""
    count = 0
    for obj in queryset:
        for field, value in changes.items():
            setattr(obj, field, value)
        obj.save(update_fields=[*changes, "updated_at"])
        count += 1
    return count


#: So viele verwendende Objekte je Art nennt die Löschbestätigung einzeln
_USAGE_LIMIT = 10


def _usage_lines(label: str, queryset, describe=str) -> list[str]:
    """
    Verwendende Objekte als Zeilen für die Liste „geschützte Objekte“ der Löschbestätigung.

    ``describe=None`` nennt nur die Anzahl – für Personenbezug, den der Admin nicht zeigt.
    """
    total = queryset.count()
    if not total:
        return []
    if describe is None:
        return [f"{label}: {total}"]
    lines = [f"{label}: {describe(obj)}" for obj in queryset[:_USAGE_LIMIT]]
    if total > _USAGE_LIMIT:
        lines.append(f"{label}: … und {total - _USAGE_LIMIT} weitere")
    return lines


class EreignisseImAdminMixin:
    """
    Änderungen im Admin melden dieselben Ereignisse wie die Befehle der Schnittstelle (Änderungsfeed, Issue #1229).

    Vor dem Speichern, dem Speichern der Inlines und dem Löschen beobachtet ``beobachten`` die betroffenen Objekte;
    ``hub_events.track`` schreibt am Ende die Ereignisse. Ist die Erfassung für den Mandanten aus, ändert sich nichts.
    """

    def ereignis_mandant(self, obj: Any) -> Any:
        """Mandant, dessen Ereignisse die Änderung betrifft; ``None``: keine Erfassung."""
        return getattr(obj, "tenant", None)

    def beobachten(self, tracked: Any, obj: Any, *, created: bool) -> None:
        """Betroffene Objekte beobachten (vor der Änderung)."""
        raise NotImplementedError

    def beobachten_inlines(self, tracked: Any, obj: Any) -> None:
        """Was die Inlines ändern (vor ``save_related``); ohne Inlines nichts."""

    def gespeichert(self, obj: Any) -> Any:
        """Der gespeicherte Stand des Objekts (vor der Änderung im Formular) oder ``None``."""
        return type(obj)._default_manager.filter(pk=obj.pk).first()

    def save_model(self, request: HttpRequest, obj: Any, form: Any, change: bool) -> None:
        from . import hub_events

        tenant = self.ereignis_mandant(obj)
        # Wechselt das Objekt den Mandanten (Feld im Formular), meldet der bisherige die Rücknahme
        vorher = self.gespeichert(obj) if change else None
        alt = self.ereignis_mandant(vorher) if vorher is not None else None
        if alt is not None and (tenant is None or alt.pk != tenant.pk):
            with transaction.atomic(), hub_events.track(alt) as tracked_alt:
                self.beobachten(tracked_alt, vorher, created=False)
                self.beobachten_inlines(tracked_alt, vorher)
                self._speichern_mit_erfassung(request, obj, form, change, tenant, created=True)
            return
        self._speichern_mit_erfassung(request, obj, form, change, tenant, created=not change)

    def _speichern_mit_erfassung(
        self, request: HttpRequest, obj: Any, form: Any, change: bool, tenant: Any, *, created: bool
    ) -> None:
        from . import hub_events

        if tenant is None:
            super().save_model(request, obj, form, change)  # type: ignore[misc]
            return
        with hub_events.track(tenant) as tracked:
            self.beobachten(tracked, obj, created=created)
            super().save_model(request, obj, form, change)  # type: ignore[misc]

    def save_related(self, request: HttpRequest, form: Any, formsets: Any, change: bool) -> None:
        from . import hub_events

        tenant = self.ereignis_mandant(form.instance)
        if tenant is None:
            super().save_related(request, form, formsets, change)  # type: ignore[misc]
            return
        with hub_events.track(tenant) as tracked:
            self.beobachten_inlines(tracked, form.instance)
            super().save_related(request, form, formsets, change)  # type: ignore[misc]

    def delete_model(self, request: HttpRequest, obj: Any) -> None:
        from . import hub_events

        tenant = self.ereignis_mandant(obj)
        if tenant is None:
            super().delete_model(request, obj)  # type: ignore[misc]
            return
        with hub_events.track(tenant) as tracked:
            self.beobachten(tracked, obj, created=False)
            self.beobachten_inlines(tracked, obj)
            super().delete_model(request, obj)  # type: ignore[misc]

    def delete_queryset(self, request: HttpRequest, queryset: Any) -> None:
        """Sammel-Löschen: je Mandant eine Erfassung (eine Auswahl im Admin kann mehrere Mandanten enthalten)."""
        from . import hub_events

        je_mandant: dict[Any, tuple[Any, list[Any]]] = {}
        for obj in queryset:
            tenant = self.ereignis_mandant(obj)
            if tenant is not None:
                je_mandant.setdefault(tenant.pk, (tenant, []))[1].append(obj)
        erfasst = [obj.pk for _tenant, objs in je_mandant.values() for obj in objs]
        # Alles oder nichts wie bisher ``queryset.delete()``: Scheitert die Meldung eines Mandanten im aktiven Betrieb,
        # bleiben auch die übrigen erhalten
        with transaction.atomic():
            for tenant, objs in je_mandant.values():
                with hub_events.track(tenant) as tracked:
                    for obj in objs:
                        self.beobachten(tracked, obj, created=False)
                        self.beobachten_inlines(tracked, obj)
                    teil = queryset.filter(pk__in=[obj.pk for obj in objs])
                    super().delete_queryset(request, teil)  # type: ignore[misc]
            rest = queryset.exclude(pk__in=erfasst)
            if rest.exists():
                super().delete_queryset(request, rest)  # type: ignore[misc]


class DeleteOnlyUnusedMixin:
    """
    Löschen im Admin nur für Objekte, die nirgends verwendet werden (Issue #427).

    ``delete_usages(pks)`` liefert je Art verwendender Objekte ``(Bezeichnung, QuerySet, Darstellung)``.
    Gibt es welche, nennt die Bestätigungsseite (Einzel- und Sammel-Löschen) sie als geschützt, und
    Django löscht nichts – auch nicht bei einem abgeschickten Formular.
    """

    delete_blocked_message = "Die Auswahl wird noch verwendet und lässt sich nicht löschen."

    def delete_usages(self, pks):
        raise NotImplementedError

    def get_deleted_objects(self, objs, request):
        pks = [obj.pk for obj in objs]
        protected = [line for usage in self.delete_usages(pks) for line in _usage_lines(*usage)]
        if protected:
            self.message_user(request, self.delete_blocked_message, level=messages.WARNING, fail_silently=True)
            return [], {}, set(), protected
        return super().get_deleted_objects(objs, request)


def _meeting_label(meeting) -> str:
    return f"{meeting} ({timezone.localtime(meeting.start):%d.%m.%Y})"


# =============================================================================
# TENANT ADMIN
# =============================================================================


@admin.register(SessionStateProfile)
class SessionStateProfileAdmin(ModelAdmin):
    """
    Landesprofile (Issue #138): nur lesend.

    Quelle ist apps/session/presets/landesprofile.json; Änderungen kommen per Release und
    ``manage.py session_state_profiles --sync``, damit Doku, Datei und Datenbank übereinstimmen.
    """

    list_display = ["name", "code", "hybrid_council", "hybrid_committees", "digital_council", "as_of", "verification"]
    search_fields = ["name", "code", "law"]

    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class SessionBodyInline(TabularInline):
    """
    Körperschaften des Mandanten (Issue #756): Der Betrieb legt weitere an, etwa die Mitgliedsgemeinden einer
    Samtgemeinde. Die Standardkörperschaft entsteht mit dem Mandanten und wechselt nur in den
    Session-Einstellungen; gelöscht wird hier nichts (Gremien und Vorlagen hängen daran).
    """

    model = SessionBody
    extra = 0
    fields = ["name", "short_name", "slug", "body_type", "ags", "rgs", "parent", "is_active", "is_default"]
    readonly_fields = ["is_default"]
    prepopulated_fields = {"slug": ("name",)}
    verbose_name = "Körperschaft"
    verbose_name_plural = "Körperschaften (die Verwaltung führt den Sitzungsdienst für jede davon)"

    def has_delete_permission(self, request, obj=None):
        return False

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        # Übergeordnete Körperschaft nur aus demselben Mandanten
        if db_field.name == "parent":
            match = getattr(request, "resolver_match", None)
            tenant_id = match.kwargs.get("object_id") if match else None
            kwargs["queryset"] = (
                SessionBody.objects.filter(tenant_id=tenant_id) if tenant_id else SessionBody.objects.none()
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(SessionTenant)
class SessionTenantAdmin(BestaetigungAdminMixin, GeheimtextSucheMixin, GeheimtextNichtSortierbarMixin, ModelAdmin):
    """Admin for Session tenants."""

    inlines = [SessionBodyInline]

    list_display = [
        "name",
        "slug",
        "contact_email",
        "organization_count",
        "user_count",
        "is_active_display",
        "created_at",
    ]
    list_filter = ["is_active", "created_at"]
    # Kontaktadresse verschlüsselt (#1695): gesucht wird nach Name und Slug
    search_fields = ["name", "slug"]
    geheimtext_suchfelder = ("contact_email",)  # im Speicher nach dem Entschlüsseln
    prepopulated_fields = {"slug": ("name",)}
    # Freischaltung und Lizenz der OParl-Schnittstelle nur über die Einstellungen des Mandanten (Audit-Log, Issue #319)
    readonly_fields = [
        "encryption_key",
        "oparl_public_since",
        "oparl_license",
        "oparl_license_valid_since",
        # Rechte mit Geltungsbereich (Issue #772): nur lesend, bis die Prüfstellen den Zugriffskontext auswerten
        # (#773) – vorher bewirkte Einschalten nichts
        "scoped_permissions_enabled",
        "created_at",
        "updated_at",
    ]
    actions = ["activate_tenants", "deactivate_tenants"]
    actions_detail = ["generate_api_token_action"]

    fieldsets = (
        (None, {"fields": ("name", "slug", "short_name", "description", "body_type", "ags")}),
        (
            "OParl-Verknüpfung",
            {
                "fields": (
                    "oparl_body",
                    "oparl_public_since",
                    "oparl_license",
                    "oparl_license_valid_since",
                    "dcat_contributor_id",
                ),
                "classes": ("collapse",),
                "description": "Verknüpfung mit einer OParl-Kommune für die automatische Synchronisation öffentlicher Daten. "
                "Die eigene OParl-Schnittstelle schaltet der Mandant in seinen Einstellungen frei; dort legt er auch "
                "die Lizenz der offenen Daten fest. Die Kennung bei GovData erscheint im Datenkatalog nach DCAT-AP.de.",
            },
        ),
        (
            "Branding",
            {
                "fields": ("logo", "primary_color", "secondary_color"),
            },
        ),
        (
            "Kontakt",
            {
                "fields": ("contact_email", "contact_phone", "website", "address"),
            },
        ),
        (
            "Speicher",
            {
                "fields": ("speicher_gb",),
                "description": "Obergrenze für die Dateien des Mandanten; den Stand zeigt Session unter Einstellungen.",
                "classes": ("collapse",),
            },
        ),
        (
            "Sitzungsformate (Issue #138)",
            {
                "fields": (
                    "state_profile",
                    ("hybrid_basis_kind", "hybrid_basis_date"),
                    "hybrid_basis_reference",
                    "digital_public_registration_days",
                ),
                "classes": ("collapse",),
            },
        ),
        (
            "Einstellungen",
            {
                "fields": ("settings", "is_active", "scoped_permissions_enabled", "hub_events"),
            },
        ),
        (
            "System",
            {
                "fields": ("encryption_key", "created_at", "updated_at"),
                "classes": ("collapse",),
            },
        ),
    )

    @admin.display(description="Gremien")
    def organization_count(self, obj):
        return obj.organizations.count()

    @admin.display(description="Benutzer")
    def user_count(self, obj):
        return obj.users.filter(is_active=True).count()

    @admin.display(description="Aktiv", boolean=True)
    def is_active_display(self, obj):
        return obj.is_active

    # Mandant anlegen nur über den Assistenten (Issue #317): Rollen, Nummernkreis, Wahlperiode und
    # Administrator entstehen dort gemeinsam; das nackte Formular legte Mandanten ohne Rollen an.
    def get_urls(self):
        from django.urls import path

        from .admin_provisioning import provision_view

        eigene = [
            path(
                "anlegen/",
                self.admin_site.admin_view(lambda request: provision_view(self, request)),
                name="session_sessiontenant_provision",
            ),
        ]
        return eigene + super().get_urls()

    def add_view(self, request, form_url="", extra_context=None):
        from django.shortcuts import redirect

        return redirect("admin:session_sessiontenant_provision")

    def save_model(self, request, obj, form, change):
        # Deaktivieren/Reaktivieren im Formular: Signal nimmt die Bürgerportal-Quelle zurück bzw.
        # stellt sie wieder her und protokolliert, wer gehandelt hat (Issue #317)
        from . import hub_events
        from .admin_provisioning import actor_for

        obj._lifecycle_actor = actor_for(request)
        obj._lifecycle_request = request
        # Drehscheibe (Issue #860): Die Körperschaft der Schnittstelle (Name, Kurzname, Art, AGS, Kontakt, Website)
        # pflegt der Betrieb nur hier; ris.body.changed nennt die geänderten Felder. Aktivieren und Deaktivieren
        # melden wie die Freischaltung nichts.
        with hub_events.track(obj) as tracked:
            if change:
                tracked.body()
            super().save_model(request, obj, form, change)
        # Der pre_save-Hook merkt sich den gespeicherten Stand vor dem Speichern (signals.py)
        if change and getattr(obj, "_is_active_old", None) is False and obj.is_active:
            self._warn_locked(request, [obj])
        self._warn_events_without_worker(request, obj)

    @staticmethod
    def _warn_events_without_worker(request: HttpRequest, tenant: SessionTenant) -> None:
        """
        Mandant meldet Ereignisse an die Datendrehscheibe, die Installation verlangt aber keinen Sequenzierer
        (Issue #533): Ohne ihn bekämen die Ereignisse keine Folgenummer, und Health meldete das nicht.
        """
        from apps.events.presence import required_roles
        from apps.session import hub_events

        if hub_events.enabled(tenant) and "sequencer" not in required_roles():
            messages.warning(
                request,
                "Ereignisse an die Datendrehscheibe brauchen den Sequenzierer im Worker. Die Installation verlangt "
                "ihn nicht: Setzen Sie EVENTS_WORKER_REQUIRED=true, damit Health und Admin sein Fehlen melden.",
                fail_silently=True,
            )

    @staticmethod
    def _warn_locked(request, tenants) -> None:
        """Reaktiviert, aber OParl-Schnittstelle gesperrt (Issue #319) – anders als vor der Deaktivierung."""
        gesperrt = [tenant.name for tenant in tenants if tenant.is_active and not tenant.oparl_public]
        if gesperrt:
            messages.warning(
                request,
                "OParl-Schnittstelle nicht freigeschaltet (antwortet mit 404, kein Bürgerportal): "
                + ", ".join(gesperrt)
                + ". Die Verwaltung schaltet sie in den Session-Einstellungen frei.",
                fail_silently=True,
            )

    # Einzeln über den Service statt queryset.update(): Rücknahme bzw. Wiederherstellung der
    # Bürgerportal-Quelle und Audit-Log laufen für jeden Mandanten (Issue #317).
    @admin.action(
        description="Ausgewählte Mandanten aktivieren (Bürgerportal wiederherstellen)", permissions=["change"]
    )
    def activate_tenants(self, request, queryset):
        from .admin_provisioning import actor_for
        from .services import tenant_provisioning

        aktiviert = [
            tenant
            for tenant in queryset
            if tenant_provisioning.set_tenant_active(tenant, True, actor=actor_for(request), request=request).changed
        ]
        messages.success(request, f"{len(aktiviert)} Mandant(en) wurden aktiviert.")
        self._warn_locked(request, aktiviert)

    @admin.action(description="Ausgewählte Mandanten deaktivieren (Bürgerportal zurücknehmen)", permissions=["change"])
    def deactivate_tenants(self, request, queryset):
        from .admin_provisioning import actor_for
        from .services import tenant_provisioning

        count = 0
        entries = 0
        for tenant in queryset:
            result = tenant_provisioning.set_tenant_active(tenant, False, actor=actor_for(request), request=request)
            count += int(result.changed)
            entries += result.portal.entries if result.portal else 0
        messages.success(
            request,
            f"{count} Mandant(en) wurden deaktiviert; {entries} Einträge aus dem Bürgerportal zurückgenommen.",
        )

    @action(description="API-Token generieren", url_path="generate-token", permissions=["change"])
    def generate_api_token_action(self, request, object_id):
        """
        Neuen API-Token für den Mandanten erzeugen – nur mit Änderungsrecht am Mandanten.

        Der Aufruf (GET) zeigt nur die Bestätigungsseite; erzeugt wird erst mit dem abgeschickten
        Formular (POST, CSRF-geschützt über ``admin_view``). Wer im Admin erzeugt hat, steht in der
        Beschreibung des Tokens und im Audit-Log des Mandanten. Der Token erscheint einmalig auf einer
        eigenen, nicht zwischengespeicherten Seite, nie in einer Meldung (die im Messages-Cookie stünde).
        """
        from .admin_provisioning import actor_for

        # Eigene Adresse, an den Ansichten von ``BestaetigungAdminMixin`` vorbei
        self.bestaetigen(request)
        tenant = get_object_or_404(self.model, pk=object_id)
        context = {**self.admin_site.each_context(request), "opts": self.model._meta, "tenant": tenant}
        form = TokenErzeugenForm(request.POST if request.method == "POST" else None)
        if not form.is_valid():
            context.update(title="API-Token erzeugen", form=form)
            return TemplateResponse(request, "admin/session/sessiontenant/token_confirm.html", context)

        name = form.cleaned_data["name"]
        durch = actor_for(request)
        with transaction.atomic():
            token_obj, raw_token = SessionAPIToken.create_token(
                tenant=tenant,
                name=name,
                description=f"Im Admin erzeugt am {timezone.localtime():%d.%m.%Y %H:%M} – {durch}",
            )
            audit.log_event(
                "create",
                token_obj,
                tenant=tenant,
                request=request,
                changes={"name": name, "token_prefix": token_obj.token_prefix, "durch": durch},
            )
        context.update(title="API-Token erzeugt", token=token_obj, raw_token=raw_token)
        response = TemplateResponse(request, "admin/session/sessiontenant/token_created.html", context)
        response["Cache-Control"] = "private, no-store"
        return response


# =============================================================================
# ROLE ADMIN (no personal data)
# =============================================================================


class _BefehlOhneAdminTransaktion(admin.ModelAdmin):
    """
    Speichern und Löschen ohne die Transaktion, die Djangos Admin bei POST darum legt: Befehle laufen in ihrer eigenen
    Transaktion und nie in einer offenen (die Quittung ist festgeschrieben, bevor der Aufrufer sie erhält). Als Basis
    hinter Unfolds ``ModelAdmin`` eingehängt (MRO), damit dessen Anpassungen (Formular-Helfer, Aktionen) erhalten bleiben
    und nur Djangos ``changeform_view``/``delete_view`` ersetzt sind.
    """

    @csrf_protect_m
    def changeform_view(
        self, request: HttpRequest, object_id: Any = None, form_url: str = "", extra_context: Any = None
    ) -> Any:
        return self._changeform_view(request, object_id, form_url, extra_context)

    @csrf_protect_m
    def delete_view(self, request: HttpRequest, object_id: Any, extra_context: Any = None) -> Any:
        return self._delete_view(request, object_id, extra_context)


@admin.register(SessionRole)
class SessionRoleAdmin(
    BestaetigungAdminMixin,
    GeheimtextSucheMixin,
    GeheimtextNichtSortierbarMixin,
    ModelAdmin,
    _BefehlOhneAdminTransaktion,
):
    """
    Rollen der Session-Mandanten (nur Rollen, keine Zuweisungen an Personen).

    Rollenpflege über denselben Dienst wie die Oberfläche (Issue #775): Anlegen, Ändern und Löschen laufen als Befehle
    ``session.role.create``/``.update``/``.delete`` im Namen des eigenen Zugangs im Mandanten – mit denselben Regeln
    (nur im eigenen Umfang, letzter Administrator-Zugang, keine Rolle mit Zuweisungen löschen) und mit Prüfprotokoll.
    Ohne Zugang mit dem Recht „Benutzer verwalten“ im Mandanten weist der Befehl ab und nichts wird gespeichert.
    Priorität und Farbe (ohne Rechtewirkung) speichert der Admin danach direkt; „Systemrolle“ ist nur lesbar, das
    wirkungslose Häkchen „OParl-API-Zugang“ steht nicht im Formular.
    """

    list_display = ["name", "tenant", "is_admin", "is_system_role", "priority"]
    list_filter = ["tenant", "is_admin", "is_system_role"]
    # Der Name ist verschlüsselt (#1695): keine Suche und Sortierung danach in der Datenbank
    search_fields = ["tenant__name"]
    geheimtext_suchfelder = ("name",)  # im Speicher nach dem Entschlüsseln
    ordering = ["tenant__name", "-priority", "created_at"]
    readonly_fields = ["is_system_role"]
    #: Kein Sammellöschen: jede Rolle einzeln über den Befehl
    actions = None

    _ABGEWIESEN = "_session_rolle_abgewiesen"

    def get_readonly_fields(self, request: HttpRequest, obj: Any = None) -> Any:
        # Der Mandant einer bestehenden Rolle ändert sich nicht (der Befehl kennt keinen Wechsel)
        felder = list(super().get_readonly_fields(request, obj))
        return [*felder, "tenant"] if obj is not None else felder

    def _befehl(self, request: HttpRequest, name: str, inhalt: dict[str, Any], tenant_id: Any) -> Any:
        from hub.commands.oberflaeche import ausfuehren

        ergebnis = ausfuehren(request, name, inhalt, mandant=f"session:{tenant_id}")
        if not ergebnis.ok:
            setattr(request, self._ABGEWIESEN, True)
            messages.error(request, f"Nicht gespeichert: {ergebnis.meldung}")
        return ergebnis

    def save_model(self, request: HttpRequest, obj: Any, form: Any, change: bool) -> None:
        from .befehle import rollen
        from .services.role_service import permission_fields

        felder = [feld for _gruppe, eintraege in permission_fields() for feld, _label in eintraege]
        inhalt: dict[str, Any] = {
            "name": obj.name,
            "description": obj.description,
            "is_admin": bool(obj.is_admin),
            "permissions": [feld[4:] for feld in felder if getattr(obj, feld)],
        }
        if change:
            ergebnis = self._befehl(request, rollen.AENDERN, {"role": str(obj.pk), **inhalt}, obj.tenant_id)
        else:
            ergebnis = self._befehl(request, rollen.ANLEGEN, inhalt, obj.tenant_id)
        if not ergebnis.ok:
            return
        if not change:
            obj.pk = uuid.UUID(ergebnis.quittung.reference)
            obj._state.adding = False
        # Darstellung ohne Rechtewirkung
        SessionRole.objects.filter(pk=obj.pk).update(priority=obj.priority, color=obj.color)

    def save_related(self, request: HttpRequest, form: Any, formsets: Any, change: bool) -> None:
        if not getattr(request, self._ABGEWIESEN, False):
            super().save_related(request, form, formsets, change)

    def delete_model(self, request: HttpRequest, obj: Any) -> None:
        from .befehle import rollen

        ergebnis = self._befehl(request, rollen.LOESCHEN, {"role": str(obj.pk)}, obj.tenant_id)
        if ergebnis.ok:
            # Admin-Verlauf erst nach dem Löschen (Django schreibt ihn sonst vorher, auch bei Abweisung)
            super().log_deletions(request, [obj])

    def log_addition(self, request: HttpRequest, obj: Any, message: Any) -> Any:
        return None if getattr(request, self._ABGEWIESEN, False) else super().log_addition(request, obj, message)

    def log_change(self, request: HttpRequest, obj: Any, message: Any) -> Any:
        return None if getattr(request, self._ABGEWIESEN, False) else super().log_change(request, obj, message)

    def log_deletions(self, request: HttpRequest, queryset: Any) -> Any:
        # Siehe delete_model: der Verlauf entsteht dort, nur wenn der Befehl gelöscht hat
        return None

    def response_add(self, request: HttpRequest, obj: Any, post_url_continue: Any = None) -> Any:
        if getattr(request, self._ABGEWIESEN, False):
            return redirect(reverse("admin:session_sessionrole_add"))
        return super().response_add(request, obj, post_url_continue)

    def response_change(self, request: HttpRequest, obj: Any) -> Any:
        if getattr(request, self._ABGEWIESEN, False):
            return redirect(reverse("admin:session_sessionrole_change", args=[obj.pk]))
        return super().response_change(request, obj)

    def response_delete(self, request: HttpRequest, obj_display: Any, obj_id: Any) -> Any:
        if getattr(request, self._ABGEWIESEN, False):
            return redirect(reverse("admin:session_sessionrole_change", args=[obj_id]))
        return super().response_delete(request, obj_display, obj_id)

    fieldsets = (
        (None, {"fields": ("tenant", "name", "description")}),
        (
            "Dashboard",
            {
                "fields": ("can_view_dashboard",),
            },
        ),
        (
            "Sitzungen",
            {
                "fields": (
                    "can_view_meetings",
                    "can_create_meetings",
                    "can_edit_meetings",
                    "can_delete_meetings",
                    "can_view_non_public_meetings",
                ),
            },
        ),
        (
            "Vorlagen",
            {
                "fields": (
                    "can_view_papers",
                    "can_create_papers",
                    "can_edit_papers",
                    "can_delete_papers",
                    "can_approve_papers",
                    "can_view_non_public_papers",
                ),
            },
        ),
        (
            "Anträge",
            {
                "fields": (
                    "can_view_applications",
                    "can_process_applications",
                ),
            },
        ),
        (
            "Protokolle",
            {
                "fields": (
                    "can_view_protocols",
                    "can_create_protocols",
                    "can_edit_protocols",
                    "can_approve_protocols",
                ),
            },
        ),
        (
            "Anwesenheit & Sitzungsgelder",
            {
                "fields": (
                    "can_manage_attendance",
                    "can_conduct_meetings",
                    "can_manage_allowances",
                ),
            },
        ),
        (
            "Administration",
            {
                "fields": (
                    "can_manage_users",
                    "can_manage_organizations",
                    "can_manage_settings",
                    "can_view_audit_log",
                    "can_export_audit_log",
                ),
            },
        ),
        (
            "API",
            {
                # „OParl-API-Zugang“ (HIDDEN_ROLE_FLAGS) fehlt bewusst: ohne Wirkung und dem Befehl unbekannt
                "fields": ("can_access_api",),
            },
        ),
        (
            "Rolleneinstellungen",
            {
                "fields": ("is_admin", "is_system_role", "priority", "color"),
            },
        ),
    )


# NOTE: SessionUser admin removed - user management is done through Session portal


# =============================================================================
# ORGANIZATION ADMIN (committee structure only, no members)
# =============================================================================


@admin.register(SessionOrganization)
class SessionOrganizationAdmin(
    GeheimtextSucheMixin, GeheimtextNichtSortierbarMixin, EreignisseImAdminMixin, DeleteOnlyUnusedMixin, ModelAdmin
):
    """
    Admin for Session organizations (committee structure).

    NOTE: Organization memberships are NOT shown here to protect personal data.
    Members are managed through the Session portal.

    Löschen nur ohne Sitzungen und Vorgänge (Issue #427): Die Kaskade nähme sonst Sitzungen samt
    Tagesordnung, Anwesenheit und Niederschrift, Beratungsstationen, Umlaufbeschlüsse und
    Mitzeichnungen mit. Gremien, die nicht mehr tagen, werden deaktiviert.
    """

    def beobachten(self, tracked: Any, obj: Any, *, created: bool) -> None:
        tracked.organization(obj, created=created)

    def beobachten_inlines(self, tracked: Any, obj: Any) -> None:
        # Löschen nimmt die Mitgliedschaften mit (CASCADE): auch deren Rücknahme melden
        tracked.memberships(obj)

    delete_blocked_message = (
        "Gremien mit Sitzungen, Beratungsfolgen, Umlaufbeschlüssen, Mitzeichnungen oder Dokumenten in ihrer "
        "Gremienakte lassen sich nicht löschen. Deaktivieren Sie das Gremium stattdessen (Status → Aktiv)."
    )

    def delete_usages(self, pks):
        from django.db.models import Q

        from .models import SessionCircularResolution, SessionCosignature

        meetings = (
            SessionMeeting.objects.filter(Q(organization__in=pks) | Q(joint_organizations__in=pks))
            .select_related("organization")
            .distinct()
        )
        return [
            ("Sitzung", meetings, _meeting_label),
            (
                "Beratungsstation",
                SessionConsultation.objects.filter(organization__in=pks).select_related("paper", "organization"),
                lambda station: f"{station.paper.display_reference} – {station.organization.name}",
            ),
            ("Umlaufbeschluss", SessionCircularResolution.objects.filter(organization__in=pks), str),
            (
                "Mitzeichnung",
                SessionCosignature.objects.filter(department__in=pks).select_related("paper", "department"),
                lambda cosignature: f"{cosignature.paper.display_reference} – {cosignature.department.name}",
            ),
            # Ablage (Issue #154): Mit dem Gremium ginge seine Gremienakte; ihre Dokumente blieben ohne Akte zurück
            (
                "Dokument der Gremienakte",
                SessionFile.objects.filter(akte__organization__in=pks, akte__art=AKTE_GREMIUM).defer("text_content"),
                lambda datei: str(datei.name or ""),
            ),
        ]

    list_display = ["name", "tenant", "organization_type", "member_count", "is_active"]
    list_filter = ["tenant", "organization_type", "is_active"]
    search_fields = ["tenant__name"]  # Name ist verschlüsselt (#1695)
    geheimtext_suchfelder = ("name", "short_name")  # im Speicher nach dem Entschlüsseln
    # NOTE: No membership inline - protects personal data

    fieldsets = (
        (None, {"fields": ("tenant", "name", "short_name", "organization_type", "committee_kind")}),
        (
            "OParl-Verknüpfung",
            {
                "fields": ("oparl_organization",),
                "classes": ("collapse",),
            },
        ),
        (
            "Hierarchie",
            {
                "fields": ("parent",),
            },
        ),
        (
            "Einstellungen",
            {
                "fields": (
                    "default_meeting_location",
                    "default_meeting_start_time",
                ),
            },
        ),
        (
            "Sitzungsgelder",
            {
                "fields": ("allowance_amount", "allowance_currency"),
            },
        ),
        (
            "Status",
            {
                "fields": ("is_active", "start_date", "end_date"),
            },
        ),
    )

    @admin.display(description="Mitglieder")
    def member_count(self, obj):
        """Show member count without exposing personal data."""
        return obj.memberships.count()


# NOTE: SessionPerson admin removed - person management is done through Session portal
# This protects sensitive personal data (contact info, bank details, etc.)


# =============================================================================
# MEETING ADMIN (no attendance data - personal information)
# =============================================================================


def _locked(meeting_id) -> bool:
    """Niederschrift der Sitzung genehmigt? Dann schreibgeschützt (Issue #318)."""
    from .services import protocol_lock

    return meeting_id is not None and protocol_lock.is_locked(meeting_id)


class SessionAgendaItemInline(TabularInline):
    """Inline for agenda items."""

    model = SessionAgendaItem
    extra = 1
    fields = ["number", "name", "is_public", "paper", "order"]

    # Genehmigte Niederschrift (Issue #318): Tagesordnung und Vorlagenzuordnung fest, keine neuen oder gelöschten
    # TOPs; offen bleibt nur die Rücknahme auf nichtöffentlich. Das Modell setzt die Sperre ohnehin durch; der
    # Admin bietet sie gar nicht erst an.
    def get_readonly_fields(self, request, obj=None):
        if obj is not None and _locked(obj.pk):
            return ["number", "name", "paper", "order"]
        return super().get_readonly_fields(request, obj)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and _locked(obj.pk):
            return False
        return super().has_delete_permission(request, obj)

    def get_extra(self, request, obj=None, **kwargs):
        if obj is not None and _locked(obj.pk):
            return 0
        return super().get_extra(request, obj, **kwargs)


# NOTE: SessionAttendanceInline removed - attendance is managed through Session portal
# This protects personal data (who attended which meetings)


class SessionMeetingAdminForm(forms.ModelForm):
    """Status „Abgesagt“ und Häkchen gleichen sich wie im Sitzungsformular ab – auch die Rücknahme der Absage."""

    class Meta:
        model = SessionMeeting
        fields = "__all__"

    def clean(self):
        cleaned = super().clean()
        if {"meeting_state", "cancelled"} <= set(self.fields):
            self.instance.align_cancellation_input(cleaned, self.changed_data)
        return cleaned


@admin.register(SessionMeeting)
class SessionMeetingAdmin(GeheimtextSucheMixin, GeheimtextNichtSortierbarMixin, EreignisseImAdminMixin, ModelAdmin):
    """
    Admin for Session meetings.

    NOTE: Attendance records are NOT shown here to protect personal data.
    Attendance is managed through the Session portal.
    """

    def beobachten(self, tracked: Any, obj: Any, *, created: bool) -> None:
        tracked.meeting(obj, created=created)

    def beobachten_inlines(self, tracked: Any, obj: Any) -> None:
        # Tagesordnung im Inline; beim Löschen auch die Niederschrift (OneToOne, CASCADE)
        tracked.protocol(obj)

    list_display = [
        "name",
        "organization",
        "start",
        "meeting_state_display",
        "is_public_display",
        "cancelled_display",
        "attendance_count",
    ]
    list_filter = ["tenant", "organization", "meeting_state", "is_public", "cancelled"]
    search_fields = ["tenant__name"]  # Namen von Sitzung und Gremium sind verschlüsselt (#1695)
    geheimtext_suchfelder = ("name", "organization__name")  # im Speicher nach dem Entschlüsseln
    form = SessionMeetingAdminForm
    date_hierarchy = "start"
    inlines = [SessionAgendaItemInline]  # Attendance inline removed for privacy
    # Sitzungsformat (Issue #138) nur lesend: die Prüfung gegen das Landesprofil läuft im Session-Portal
    readonly_fields = ["format", "format_reason", "public_access_url", "public_access_note"]
    actions = ["mark_scheduled", "mark_completed", "cancel_meetings"]

    fieldsets = (
        (None, {"fields": ("tenant", "name", "organization")}),
        (
            "OParl-Verknüpfung",
            {
                "fields": ("oparl_meeting",),
                "classes": ("collapse",),
            },
        ),
        (
            "Datum & Zeit",
            {
                "fields": (
                    ("start", "end"),
                    ("actual_start", "actual_end"),
                ),
            },
        ),
        (
            "Ort",
            {
                "fields": (
                    "location",
                    "room",
                    ("street_address", "postal_code", "locality"),
                ),
            },
        ),
        (
            "Status",
            {
                "fields": ("meeting_state", "is_public", "cancelled", "cancellation_reason"),
            },
        ),
        (
            "Sitzungsformat",
            {
                "fields": ("format", "format_reason", "public_access_url", "public_access_note"),
                "classes": ("collapse",),
                "description": "Nur lesend: Das Format wird im Session-Portal gegen das Landesprofil geprüft.",
            },
        ),
        (
            "Einladung",
            {
                "fields": ("invitation_sent_at", "invitation_text"),
                "classes": ("collapse",),
            },
        ),
        # NOTE: created_by removed - references SessionUser (personal data)
    )

    def has_delete_permission(self, request, obj=None):
        """Sitzungen mit genehmigter Niederschrift bleiben erhalten (Issue #318)."""
        if obj is not None and _locked(obj.pk):
            return False
        return super().has_delete_permission(request, obj)

    def delete_queryset(self, request, queryset):
        """Sammel-Löschen überspringt Sitzungen mit genehmigter Niederschrift (Issue #318)."""
        from .services import protocol_lock

        locked = protocol_lock.locked_meeting_ids(queryset.values_list("pk", flat=True))
        if locked:
            self.message_user(
                request,
                f"{len(locked)} Sitzung(en) mit genehmigter Niederschrift wurden nicht gelöscht.",
                level=messages.WARNING,
                fail_silently=True,
            )
        super().delete_queryset(request, queryset.exclude(pk__in=locked))

    @admin.display(description="Status")
    def meeting_state_display(self, obj):
        colors = {
            "scheduled": "#60a5fa",  # blue
            "invitation_sent": "#a78bfa",  # purple
            "in_progress": "#fbbf24",  # yellow
            "completed": "#34d399",  # green
            "archived": "#9ca3af",  # gray
        }
        return status_pill(colors.get(obj.meeting_state, "#9ca3af"), obj.get_meeting_state_display())

    @admin.display(description="Öffentlich", boolean=True)
    def is_public_display(self, obj):
        return obj.is_public

    @admin.display(description="Abgesagt", boolean=True)
    def cancelled_display(self, obj):
        return obj.cancelled

    @admin.display(description="Teilnehmer")
    def attendance_count(self, obj):
        return obj.attendances.count()

    # Sammel-Aktionen speichern jede Sitzung einzeln statt per queryset.update(): Nur so laufen
    # Audit-Log, OParl-Veröffentlichung und die Rückmeldung an einreichende Fraktionen (Issue #316).

    @admin.action(description="Als geplant markieren", permissions=["change"])
    def mark_scheduled(self, request, queryset):
        count = _save_each(queryset, meeting_state="scheduled", cancelled=False)
        messages.success(request, f"{count} Sitzung(en) als geplant markiert.")

    @admin.action(description="Als abgeschlossen markieren", permissions=["change"])
    def mark_completed(self, request: HttpRequest, queryset: models.QuerySet[SessionMeeting]) -> None:
        # Abgesagte Sitzungen bleiben abgesagt (abgesagt gewinnt im Modell) – nicht als Erfolg zählen
        abgesagt = queryset.filter(models.Q(cancelled=True) | models.Q(meeting_state="cancelled"))
        skipped = abgesagt.count()
        count = _save_each(queryset.exclude(pk__in=abgesagt.values("pk")), meeting_state="completed")
        messages.success(request, f"{count} Sitzung(en) als abgeschlossen markiert.")
        if skipped:
            messages.warning(
                request,
                f"{skipped} abgesagte Sitzung(en) übersprungen – zuerst die Absage zurücknehmen.",
            )

    @admin.action(description="Absagen", permissions=["change"])
    def cancel_meetings(self, request, queryset):
        count = _save_each(queryset, cancelled=True)
        messages.success(request, f"{count} Sitzung(en) abgesagt.")


# =============================================================================
# PAPER ADMIN
# =============================================================================


class SessionFileInline(TabularInline):
    """Inline for file attachments."""

    model = SessionFile
    extra = 1
    fields = ["name", "file", "is_public"]


@admin.register(SessionPaper)
class SessionPaperAdmin(
    GeheimtextSucheMixin, GeheimtextNichtSortierbarMixin, EreignisseImAdminMixin, DeleteOnlyUnusedMixin, ModelAdmin
):
    """
    Admin for Session papers.

    NOTE: Workflow fields (created_by, approved_by) removed to protect personal data.

    Löschen nur, solange die Vorlage auf keiner Tagesordnung steht (Issue #427): Sonst verlöre der TOP
    seine Vorlage und die Station der Beratungsfolge ihr Ergebnis – bei genehmigter Niederschrift
    lehnt das Modell das ohnehin ab.
    """

    def beobachten(self, tracked: Any, obj: Any, *, created: bool) -> None:
        tracked.paper(obj, created=created)

    def beobachten_inlines(self, tracked: Any, obj: Any) -> None:
        # Anlagen im Inline: ``paper`` beobachtet sie mit
        tracked.paper(obj)

    delete_blocked_message = (
        "Vorlagen, die auf einer Tagesordnung stehen, lassen sich nicht löschen. Nehmen Sie die Vorlage "
        "zuerst im Sitzungsdienst von der Tagesordnung."
    )

    def delete_usages(self, pks):
        from django.db.models import Q

        items = (
            SessionAgendaItem.objects.filter(Q(paper__in=pks) | Q(consultation__paper__in=pks))
            .select_related("meeting__organization")
            .distinct()
        )
        return [("Tagesordnungspunkt", items, lambda item: f"TOP {item.number} – {_meeting_label(item.meeting)}")]

    list_display = ["reference", "name", "paper_type", "status", "is_public", "date"]
    list_filter = ["tenant", "paper_type", "status", "is_public"]
    search_fields = ["reference"]  # Betreff ist verschlüsselt (#1695)
    geheimtext_suchfelder = ("name",)  # im Speicher nach dem Entschlüsseln
    date_hierarchy = "date"
    inlines = [SessionFileInline]

    fieldsets = (
        (None, {"fields": ("tenant", "reference", "name", "paper_type")}),
        (
            "OParl-Verknüpfung",
            {
                "fields": ("oparl_paper",),
                "classes": ("collapse",),
            },
        ),
        (
            "Inhalt",
            {
                "fields": ("main_text", "resolution_text"),
            },
        ),
        (
            "Sichtbarkeit",
            {
                "fields": ("is_public", "status"),
            },
        ),
        (
            "Termine",
            {
                "fields": ("date", "deadline"),
            },
        ),
        (
            "Zuordnungen",
            {
                "fields": (
                    "main_organization",
                    # originator_person removed - personal data
                ),
            },
        ),
        (
            "Herkunft",
            {
                "fields": ("source_application",),
                "classes": ("collapse",),
            },
        ),
        # NOTE: Workflow section removed - created_by/approved_by reference SessionUser
    )


# =============================================================================
# LEGISLATIVE TERM ADMIN (Wahlperioden, Issue #35)
# =============================================================================


@admin.register(SessionLegislativeTerm)
class SessionLegislativeTermAdmin(
    GeheimtextSucheMixin, GeheimtextNichtSortierbarMixin, EreignisseImAdminMixin, DeleteOnlyUnusedMixin, ModelAdmin
):
    """
    Admin für Wahlperioden (werden über die OParl-API als legislativeTerm ausgeliefert).

    Löschen wie im Sitzungsdienst (``TermDeleteView``) nur ohne zugeordnete Sitzungen und Besetzungen.
    """

    def beobachten(self, tracked: Any, obj: Any, *, created: bool) -> None:
        tracked.legislative_term(obj, created=created)

    list_display = ["name", "tenant", "start_date", "end_date"]
    list_filter = ["tenant"]
    search_fields = ["tenant__name"]  # Name ist verschlüsselt (#1695)
    geheimtext_suchfelder = ("name",)  # im Speicher nach dem Entschlüsseln

    delete_blocked_message = (
        "Wahlperioden mit zugeordneten Sitzungen oder Besetzungen lassen sich nicht löschen – wie im Sitzungsdienst."
    )

    def delete_usages(self, pks):
        from .models import SessionOrganizationMembership

        return [
            (
                "Sitzung",
                SessionMeeting.objects.filter(legislative_term__in=pks).select_related("organization"),
                _meeting_label,
            ),
            # Besetzungen sind personenbezogen: nur die Anzahl
            ("Besetzungen", SessionOrganizationMembership.objects.filter(legislative_term__in=pks), None),
        ]


# =============================================================================
# CONSULTATION ADMIN (Beratungsfolge, Issue #34)
# =============================================================================


@admin.register(SessionConsultation)
class SessionConsultationAdmin(GeheimtextSucheMixin, EreignisseImAdminMixin, ModelAdmin):
    """Admin für Beratungsstationen (Beratungsfolge einer Vorlage)."""

    def ereignis_mandant(self, obj: Any) -> Any:
        return obj.paper.tenant if obj.paper_id else None

    def beobachten(self, tracked: Any, obj: Any, *, created: bool) -> None:
        # Die Beratungsfolge beobachtet ``paper`` mit (auch die Beratung in einer Sitzung)
        tracked.paper(obj.paper)

    list_display = ["paper", "order", "organization", "role", "authoritative", "result", "meeting"]
    list_filter = ["role", "authoritative", "result", "paper__tenant"]
    search_fields = ["paper__reference"]  # Betreff und Gremienname sind verschlüsselt (#1695)
    geheimtext_suchfelder = ("paper__name", "organization__name")  # im Speicher nach dem Entschlüsseln
    raw_id_fields = ["paper", "organization", "meeting", "agenda_item"]
    ordering = ["paper", "order"]

    def get_readonly_fields(self, request, obj=None):
        """Station eines TOP mit genehmigter Niederschrift: Ergebnis folgt dem TOP (Issue #318)."""
        if obj is not None and obj.agenda_item_id and _locked(obj.agenda_item.meeting_id):
            return ["result", "agenda_item", "meeting"]
        return super().get_readonly_fields(request, obj)


# =============================================================================
# APPLICATION ADMIN
# =============================================================================


@admin.register(SessionApplication)
class SessionApplicationAdmin(GeheimtextSucheMixin, GeheimtextNichtSortierbarMixin, ModelAdmin):
    """
    Admin for Session applications.

    NOTE: Personal submitter details are hidden. Only organization shown.
    Detailed application data is managed through the Session portal.
    """

    list_display = [
        "reference",
        "title",
        "application_type",
        "status_display",
        "submitting_organization",
        "is_urgent_display",
        "submitted_at",
    ]
    list_filter = ["tenant", "application_type", "status", "is_urgent"]
    search_fields = ["reference"]  # Titel und Einreicher sind verschlüsselt (#1695)
    geheimtext_suchfelder = ("title",)  # im Speicher nach dem Entschlüsseln
    date_hierarchy = "submitted_at"
    readonly_fields = ["reference", "submitted_at"]
    actions = ["mark_received", "mark_in_review", "mark_accepted", "mark_rejected"]
    actions_detail = ["create_paper_from_application"]

    fieldsets = (
        (None, {"fields": ("tenant", "reference", "title", "application_type")}),
        (
            "Inhalt",
            {
                "fields": ("justification", "resolution_proposal", "financial_impact"),
            },
        ),
        (
            "Einreicher (nur Organisation)",
            {
                "fields": (
                    "submitting_organization",
                    # Personal data fields removed: submitter_name, email, phone
                ),
                "description": "Detaillierte Einreicher-Informationen sind im Session-Portal einsehbar.",
            },
        ),
        (
            "Zielgremium",
            {
                "fields": ("target_organization",),
            },
        ),
        (
            "Dringlichkeit",
            {
                "fields": ("is_urgent", "urgency_reason", "deadline"),
            },
        ),
        (
            "Status",
            {
                "fields": ("status", "received_at", "processing_notes"),
                # received_by removed - references SessionUser
            },
        ),
    )

    @admin.display(description="Status")
    def status_display(self, obj):
        colors = {
            "submitted": "#fbbf24",  # yellow
            "received": "#60a5fa",  # blue
            "in_review": "#a78bfa",  # purple
            "accepted": "#34d399",  # green
            "answered": "#34d399",  # green
            "rejected": "#f87171",  # red
            "withdrawn": "#9ca3af",  # gray
        }
        return status_pill(colors.get(obj.status, "#9ca3af"), obj.get_status_display())

    @admin.display(description="Dringend", boolean=True)
    def is_urgent_display(self, obj):
        return obj.is_urgent

    @admin.action(description="Als empfangen markieren", permissions=["change"])
    def mark_received(self, request, queryset):
        count = 0
        for app in queryset.filter(status="submitted"):
            app.status = "received"
            app.received_at = timezone.now()
            # received_by not set through admin - handled in Session portal
            app.save()
            count += 1
        messages.success(request, f"{count} Antrag/Anträge als empfangen markiert.")

    # Einzel-Speichern statt queryset.update(): Statuswechsel lösen Audit-Log und die Rückmeldung an
    # die einreichende Fraktion aus – genau wie im Session-Portal (Issue #316).

    @admin.action(description="In Prüfung setzen", permissions=["change"])
    def mark_in_review(self, request, queryset):
        count = _save_each(queryset.filter(status__in=["submitted", "received"]), status="in_review")
        messages.success(request, f"{count} Antrag/Anträge in Prüfung gesetzt.")

    @admin.action(description="Annehmen", permissions=["change"])
    def mark_accepted(self, request, queryset):
        count = _save_each(
            queryset.exclude(status__in=["accepted", *SessionApplication.FINAL_STATUSES]), status="accepted"
        )
        messages.success(request, f"{count} Antrag/Anträge angenommen.")

    @admin.action(description="Ablehnen", permissions=["change"])
    def mark_rejected(self, request, queryset):
        count = _save_each(
            queryset.exclude(status__in=["accepted", *SessionApplication.FINAL_STATUSES]), status="rejected"
        )
        messages.success(request, f"{count} Antrag/Anträge abgelehnt.")

    @action(description="Vorlage erstellen", url_path="create-paper", permissions=["change"])
    def create_paper_from_application(self, request, object_id):
        """
        Vorlage über denselben Dienst wie das Session-Portal anlegen (Nummernkreis, Rückmeldung) –
        nur mit Änderungsrecht am Antrag.
        """
        from apps.session.services.application_service import ConversionError, convert_to_paper
        from apps.session.services.numbering_service import NumberingError

        app = get_object_or_404(self.model.objects.select_related("tenant"), pk=object_id)
        zurueck = reverse("admin:session_sessionapplication_change", args=[app.pk])
        # Der Aufruf (GET) zeigt nur die Bestätigung; angelegt wird erst mit dem abgeschickten Formular (POST)
        bestaetigung = confirm_before_change(
            self,
            request,
            title="Vorlage erstellen",
            text="Aus diesem Antrag eine Vorlage anlegen? Die einreichende Fraktion erhält eine Rückmeldung.",
            back_url=zurueck,
        )
        if bestaetigung is not None:
            return bestaetigung
        back = redirect(zurueck)
        try:
            paper, created = convert_to_paper(app, main_organization_id=app.target_organization_id)
        except (ConversionError, NumberingError):
            messages.error(
                request,
                "Umwandlung nicht möglich – bitte Status des Antrags, Zielgremium und Nummernkreis prüfen.",
            )
            return back
        if created:
            messages.success(request, f"Vorlage '{paper.display_reference}' wurde aus dem Antrag erstellt.")
        else:
            messages.info(request, f"Der Antrag wurde bereits in die Vorlage '{paper.display_reference}' umgewandelt.")
        return back


# =============================================================================
# PROTOCOL ADMIN
# =============================================================================


@admin.register(SessionProtocol)
class SessionProtocolAdmin(GeheimtextSucheMixin, EreignisseImAdminMixin, ModelAdmin):
    """
    Admin for Session protocols.

    NOTE: Workflow data (created_by, approved_by) hidden for privacy.
    """

    def ereignis_mandant(self, obj: Any) -> Any:
        return obj.meeting.tenant if obj.meeting_id else None

    def beobachten(self, tracked: Any, obj: Any, *, created: bool) -> None:
        tracked.protocol(obj.meeting)

    list_display = ["meeting", "status", "approved_at"]
    list_filter = ["status", "meeting__tenant"]
    search_fields = ["meeting__tenant__name"]  # Name der Sitzung ist verschlüsselt (#1695)
    geheimtext_suchfelder = ("meeting__name",)  # im Speicher nach dem Entschlüsseln

    def get_readonly_fields(self, request, obj=None):
        """Genehmigte Niederschrift: Inhalt und Status nur über Workflow und Berichtigung (Issue #318)."""
        if obj is not None and obj.is_locked:
            return ["meeting", "content", "status", "approved_at"]
        return super().get_readonly_fields(request, obj)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and obj.is_locked:
            return False
        return super().has_delete_permission(request, obj)

    def delete_queryset(self, request, queryset):
        """Sammel-Löschen überspringt genehmigte Niederschriften (Issue #318)."""
        from .services import protocol_lock

        super().delete_queryset(request, queryset.exclude(status__in=protocol_lock.LOCKED_STATUSES))

    fieldsets = (
        (None, {"fields": ("meeting",)}),
        (
            "Inhalt",
            {
                "fields": ("content",),
            },
        ),
        (
            "Status",
            {
                "fields": ("status", "approved_at"),
            },
        ),
        # Workflow section removed - references SessionUser
    )


# =============================================================================
# AUDIT LOG ADMIN
# =============================================================================


@admin.register(SessionAuditLog)
class SessionAuditLogAdmin(GeheimtextSucheMixin, GeheimtextNichtSortierbarMixin, ImmutableAdminMixin, ModelAdmin):
    """
    Admin for Session audit logs.

    NOTE: User information is hidden for privacy.
    Only shows action types and counts, not who performed them.
    """

    list_display = ["created_at", "action", "model_name", "object_repr"]
    list_filter = ["tenant", "action", "model_name", "created_at"]
    search_fields = ["tenant__name"]  # Objektbeschreibung ist verschlüsselt (#1695)
    geheimtext_suchfelder = ("object_repr",)  # im Speicher nach dem Entschlüsseln
    date_hierarchy = "created_at"
    readonly_fields = [
        "tenant",
        "action",
        "model_name",
        "object_id",
        "object_repr",
        "changes",
        "created_at",
        "seq",
        "prev_hash",
        "entry_hash",
    ]
    # Excluded: user, ip_address, user_agent - personal data

    fieldsets = (
        (None, {"fields": ("tenant", "action", "model_name", "object_id", "object_repr")}),
        (
            "Änderungen",
            {
                "fields": ("changes",),
            },
        ),
        (
            "Zeitstempel",
            {
                "fields": ("created_at",),
            },
        ),
        # Hash-Kette je Mandant (Issue #221)
        ("Hash-Kette", {"fields": ("seq", "prev_hash", "entry_hash")}),
        # User/IP information not shown - privacy
    )


# =============================================================================
# API TOKEN ADMIN
# =============================================================================


#: Wo Tokens entstehen – nur dort wird der Token einmalig angezeigt und als Hash gespeichert
TOKEN_ADD_HINT = (
    "Gespeichert ist nur der Hash des Tokens; der Token selbst wurde bei der Anlage einmalig angezeigt. "
    "Neue Tokens legt der Mandant im Sitzungsdienst unter „Einstellungen → Einreichungs-Zugänge“ an; "
    "im Admin über die Aktion „API-Token generieren“ am Mandanten."
)


@admin.register(SessionAPIToken)
class SessionAPITokenAdmin(BestaetigungAdminMixin, GeheimtextSucheMixin, GeheimtextNichtSortierbarMixin, ModelAdmin):
    """
    Admin for Session API tokens.

    Anlegen ist hier gesperrt: Das Formular kann keinen Token erzeugen (Token und Präfix sind nicht
    editierbar) und legte Einträge ohne Token an. Tokens entstehen im Sitzungsdienst oder über die
    Aktion am Mandanten; hier bleiben Ansicht, Bearbeiten und Deaktivieren.

    Wieder aktivieren lässt sich ein Token hier nicht: Ein im Sitzungsdienst zurückgezogener Zugang
    bleibt zurückgezogen (``is_active`` ist schreibgeschützt, eine Sammelaktion dafür gibt es nicht).
    Bei Bedarf legt der Mandant einen neuen Zugang an. Deaktivieren und Änderungen im Formular landen
    mit dem handelnden Admin-Konto im Audit-Log des Mandanten; der Mandant eines Tokens ist fest.
    """

    list_display = [
        "name",
        "tenant",
        "token_prefix_display",
        "is_active_display",
        "permissions_display",
        "last_used_at",
        "usage_count",
        "expires_at",
    ]
    list_filter = [
        "tenant",
        "is_active",
        "can_submit_applications",
        "can_read_meetings",
        "can_read_papers",
    ]
    search_fields = ["tenant__name", "token_prefix"]  # Name ist verschlüsselt (#1695)
    geheimtext_suchfelder = ("name",)  # im Speicher nach dem Entschlüsseln
    readonly_fields = [
        "token",
        "token_prefix",
        "is_active",
        "last_used_at",
        "usage_count",
        "created_at",
        "updated_at",
    ]
    # last_used_ip removed for privacy
    actions = ["deactivate_tokens"]

    fieldsets = (
        (None, {"fields": ("tenant", "name", "description")}),
        (
            "Token",
            {
                "fields": ("token_prefix", "token"),
                "description": TOKEN_ADD_HINT,
            },
        ),
        (
            "Berechtigungen",
            {
                "fields": (
                    "can_submit_applications",
                    "can_read_meetings",
                    "can_read_papers",
                ),
            },
        ),
        (
            "Sicherheit",
            {
                "fields": (
                    "is_active",
                    "rate_limit_per_minute",
                    "allowed_ips",
                    "expires_at",
                ),
            },
        ),
        # created_by removed - references SessionUser
        (
            "Nutzungsstatistik",
            {
                "fields": ("last_used_at", "usage_count"),
                # last_used_ip removed for privacy
                "classes": ("collapse",),
            },
        ),
        (
            "Zeitstempel",
            {
                "fields": ("created_at", "updated_at"),
                "classes": ("collapse",),
            },
        ),
    )

    @admin.display(description="Token")
    def token_prefix_display(self, obj):
        return format_html(
            '<code style="background: #f3f4f6; padding: 2px 6px; border-radius: 4px;">{}</code>...',
            obj.token_prefix,
        )

    @admin.display(description="Aktiv", boolean=True)
    def is_active_display(self, obj):
        return obj.is_valid()

    @admin.display(description="Berechtigungen")
    def permissions_display(self, obj):
        perms = []
        if obj.can_submit_applications:
            perms.append("Anträge")
        if obj.can_read_meetings:
            perms.append("Öffentliche Sitzungen")
        if obj.can_read_papers:
            perms.append("Öffentliche Vorlagen")
        return ", ".join(perms) if perms else "-"

    @admin.action(description="Ausgewählte Tokens deaktivieren", permissions=["change"])
    def deactivate_tokens(self, request, queryset):
        """Einzeln speichern und je Token im Audit-Log des Mandanten festhalten, wer deaktiviert hat."""
        from .admin_provisioning import actor_for

        durch = actor_for(request)
        count = 0
        for token in queryset.filter(is_active=True).select_related("tenant"):
            with transaction.atomic():
                token.is_active = False
                token.save(update_fields=["is_active", "updated_at"])
                audit.log_event(
                    "update",
                    token,
                    tenant=token.tenant,
                    request=request,
                    changes={"is_active": {"alt": True, "neu": False}, "durch": durch},
                )
            count += 1
        messages.success(request, f"{count} Token(s) wurden deaktiviert.")

    def get_readonly_fields(self, request, obj=None):
        # Der Mandant eines bestehenden Tokens ist fest (kein Umhängen in einen anderen Mandanten)
        felder = list(super().get_readonly_fields(request, obj))
        return [*felder, "tenant"] if obj is not None else felder

    def save_model(self, request, obj, form, change):
        """Änderungen im Formular mit Feldnamen und handelndem Admin-Konto protokollieren (ohne Werte)."""
        from .admin_provisioning import actor_for

        with transaction.atomic():
            super().save_model(request, obj, form, change)
            if change and form.changed_data:
                audit.log_event(
                    "update",
                    obj,
                    tenant=obj.tenant,
                    request=request,
                    changes={"felder": sorted(form.changed_data), "durch": actor_for(request)},
                )

    def has_add_permission(self, request):
        return False

    def add_view(self, request, form_url="", extra_context=None):
        """Direkter Aufruf der Anlage: Hinweis auf den Weg über den Sitzungsdienst."""
        messages.info(request, TOKEN_ADD_HINT)
        return redirect("admin:session_sessionapitoken_changelist")


# =============================================================================
# MANDANTENGRUPPEN UND LEITSTELLE (Issue #317)
# =============================================================================


class SessionTenantGroupTenantInline(TabularInline):
    model = SessionTenantGroupTenant
    extra = 0
    autocomplete_fields = ["tenant"]
    verbose_name = "Mandant"
    verbose_name_plural = "Mandanten der Gruppe (ein Mandant gehört höchstens einer Gruppe an)"


class SessionTenantGroupMembershipInline(TabularInline):
    model = SessionTenantGroupMembership
    extra = 0
    autocomplete_fields = ["user"]
    fields = ["user", "role", "is_active", "note"]
    verbose_name = "Mitglied der Leitstelle"
    verbose_name_plural = "Leitstelle (Mitglieder und Gruppenrolle)"


@admin.register(SessionTenantGroup)
class SessionTenantGroupAdmin(BestaetigungAdminMixin, ModelAdmin):
    """
    Mandantengruppen mit Leitstelle (Issue #317).

    Die Gruppenrolle gilt nur für die Leitstellen-Übersicht; sie öffnet keine Mandantenseite und
    ersetzt keine Rolle im Mandanten. Jede Änderung an Mitgliedern und Mandanten der Gruppe steht im
    Protokoll der betroffenen Mandanten („Rechte geändert“).
    """

    list_display = ["name", "slug", "tenant_count", "member_count", "is_active"]
    list_filter = ["is_active"]
    search_fields = ["name", "slug"]
    prepopulated_fields = {"slug": ("name",)}
    readonly_fields = ["created_at", "updated_at"]
    inlines = [SessionTenantGroupTenantInline, SessionTenantGroupMembershipInline]
    fieldsets = (
        (None, {"fields": ("name", "slug", "description", "is_active")}),
        ("Zeitstempel", {"fields": ("created_at", "updated_at"), "classes": ("collapse",)}),
    )

    @admin.display(description="Mandanten")
    def tenant_count(self, obj):
        return obj.tenant_links.count()

    @admin.display(description="Leitstelle")
    def member_count(self, obj):
        return obj.memberships.filter(is_active=True).count()

    # Das Protokoll der Mandanten nennt, wer die Leitstellen-Rechte geändert hat (Signale lesen den Request)
    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        audit.set_current_request(request)
        try:
            return super().changeform_view(request, object_id, form_url, extra_context)
        finally:
            audit.clear_current_request()

    def delete_view(self, request, object_id, extra_context=None):
        audit.set_current_request(request)
        try:
            return super().delete_view(request, object_id, extra_context)
        finally:
            audit.clear_current_request()


@admin.register(SessionAnmeldedienst)
class SessionAnmeldedienstAdmin(BestaetigungAdminMixin, ModelAdmin):
    """
    Anmeldedienst je Mandant (Single Sign-on, Issue #95). Einrichten tut der Mandant selbst in Session; hier bestätigt
    nur der Betrieb, welche E-Mail-Domains nachweislich zur Verwaltung gehören. Erst bestätigte Domains öffnen den
    ersten Login über den Anmeldedienst (sonst könnte ein Mandant Konten für fremde Adressen anlegen).
    """

    list_display = ("tenant", "enabled", "protocol", "display_name", "allowed_domains", "confirmed_domains")
    list_filter = ("enabled", "protocol")
    search_fields = ("tenant__name", "tenant__slug")
    fields = (
        "tenant",
        "enabled",
        "protocol",
        "display_name",
        "oidc_issuer",
        "saml_idp_entity_id",
        "allowed_domains",
        "confirmed_domains",
        "updated_at",
    )
    readonly_fields = (
        "tenant",
        "enabled",
        "protocol",
        "display_name",
        "oidc_issuer",
        "saml_idp_entity_id",
        "allowed_domains",
        "updated_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def save_model(self, request: HttpRequest, obj: Any, form: Any, change: bool) -> None:
        obj.confirmed_domains = sorted(
            {str(d).strip().lower().lstrip("@").rstrip(".") for d in (obj.confirmed_domains or []) if str(d).strip()}
        )
        super().save_model(request, obj, form, change)
        audit.log_event(
            "update",
            obj,
            tenant=obj.tenant,
            user=None,
            request=request,
            changes={"bestaetigte_domains": obj.confirmed_domains, "durch": "Betrieb"},
            actor_from_request=False,
        )
