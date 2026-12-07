# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Admin configuration for tenants app.

Uses Django Unfold admin theme for a modern, clean interface.

IMPORTANT: This admin is for SYSTEM-LEVEL management only.
Personal data (memberships, invitations) is managed through the Work portal
by default. However, owner assignment is available for initial setup.
"""

from typing import Any

from django import forms
from django.contrib import admin
from django.http import HttpRequest
from unfold.admin import ModelAdmin

from apps.accounts.models import User
from apps.common.admin import anbieter_auswahl_mit_freigabe, pruefe_ki_endpunkt, pruefe_ki_schluessel
from apps.common.admin_mixins import GeheimtextNichtSortierbarMixin

from .models import (
    Membership,
    Organization,
    PartyGroup,
    Permission,
    Role,
)


@admin.register(PartyGroup)
class PartyGroupAdmin(ModelAdmin):
    """Admin for party group hierarchy."""

    list_display = ["name", "abbreviation", "parent", "level", "is_active", "created_at"]
    list_filter = ["is_active", "parent"]
    search_fields = ["name", "abbreviation", "slug"]
    prepopulated_fields = {"slug": ["name"]}
    ordering = ["name"]

    fieldsets = (
        (None, {"fields": ("name", "abbreviation", "slug", "description", "parent")}),
        (
            "Status",
            {
                "fields": ("is_active",),
            },
        ),
    )

    def level(self, obj):
        return obj.level

    level.short_description = "Hierarchieebene"


class OrganizationAdminForm(forms.ModelForm):
    """Custom form for Organization admin with owner selection."""

    def _bestaetigung_uebernehmen(self, obj: Organization) -> None:
        """
        Haken „Parteizugehörigkeit bestätigt“ (Issue #1820) in ``partei_bestaetigt_am`` übernehmen, nur wenn er gegenüber
        dem beim Öffnen angezeigten Stand geändert wurde (``show_hidden_initial``). Sonst gilt der Stand der Datenbank:
        Ein altes Formular mit gesetztem Haken stellt eine inzwischen widerrufene Bestätigung nicht wieder her, und eine
        im selben Schritt geänderte Partei bleibt unbestätigt (``Organization.save`` hebt die Bestätigung auf).
        """
        from django.utils import timezone

        if "partei_bestaetigt" not in self.changed_data:
            return
        if self.cleaned_data.get("partei_bestaetigt"):
            obj.partei_bestaetigen(timezone.now())
        elif obj.partei_bestaetigt_am is not None:
            obj.partei_bestaetigung_beenden()

    def _papierkorb_uebernehmen(self, obj: Organization) -> None:
        """
        Frist des Papierkorbs (Issue #1820) gegen den aktuellen Stand der Datenbank, unter derselben Zeilensperre wie
        der Befehl in Work: Ohne Änderung im Formular bleibt der gespeicherte Stand (auch wenn Work ihn seit dem Laden
        des Formulars geändert hat); eine geänderte Frist gilt wie dort, eine kürzere ab jetzt.
        """
        from django.db import transaction
        from django.utils import timezone

        gewuenscht = obj.papierkorb_tage
        with transaction.atomic():
            aktuell = (
                Organization.objects.select_for_update()
                .filter(pk=obj.pk)
                .values_list("papierkorb_tage", "papierkorb_frist_seit")
                .first()
            )
        if aktuell is None:
            return
        obj.papierkorb_tage, obj.papierkorb_frist_seit = aktuell
        if "papierkorb_tage" in self.changed_data:
            obj.papierkorb_frist_setzen(gewuenscht, timezone.now())

    ai_api_key = forms.CharField(
        required=False,
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "new-password"}),
        label="KI API Key",
        help_text="Leer lassen, um den bestehenden Key unverändert zu lassen.",
    )
    ai_api_key_loeschen = forms.BooleanField(
        required=False,
        label="Eigenen KI API Key löschen",
        help_text="Entfernt den eigenen Key; danach gelten die KI-Einstellungen der Plattform.",
    )
    partei_bestaetigt = forms.BooleanField(
        required=False,
        # Angezeigter Stand reist mit: Nur eine Änderung gegenüber ihm gilt (``_bestaetigung_uebernehmen``)
        show_hidden_initial=True,
        label="Parteizugehörigkeit geprüft und bestätigt",
        help_text=(
            "Nur setzen, wenn geprüft ist, dass die Organisation zu dieser Partei gehört (die Partei aus einer Buchung "
            "hat die Kundin selbst eingetragen). Erst dann sendet und empfängt sie Freigaben an die ganze Partei. "
            "Ändert sich die Partei, endet die Bestätigung und muss neu gesetzt werden (Issue #1820)."
        ),
    )

    class Meta:
        model = Organization
        fields = "__all__"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # Allow selecting any active user as owner
        # This enables initial setup before members are added
        # Adresse verschlüsselt (#1696): nicht danach sortieren; die Auswahl rendert der Admin als Kennungsfeld
        self.fields["owner"].queryset = User.objects.filter(is_active=True).order_by("-date_joined")
        self.fields["owner"].required = False

        if self.instance and self.instance.pk and self.instance.ai_api_key_encrypted:
            self.fields[
                "ai_api_key"
            ].help_text = "Ein Key ist gesetzt. Für Rotation neuen Key eintragen, sonst leer lassen."
        if "ai_provider" in self.fields:
            self.fields["ai_provider"].choices = anbieter_auswahl_mit_freigabe(list(self.fields["ai_provider"].choices))
        self.fields["partei_bestaetigt"].initial = bool(self.instance.pk and self.instance.partei_bestaetigt_am)

    #: Felder der eigenen KI-Konfiguration; geprüft wird nur, wenn sich eines davon ändert, damit andere
    #: Änderungen an der Organisation nicht an einer inzwischen gesperrten Adresse scheitern
    KI_FELDER = ("ai_provider", "ai_base_url", "ai_anzeigename", "ai_verarbeitungsort", "ai_api_key")

    def clean(self):
        cleaned_data = super().clean()
        # Ein eigener Key ohne eigenen Anbieter schaltet die KI ab (kein Rückfall auf die Plattform); ein
        # gespeicherter Key gehört zu seinem Anbieter und geht nach einem Wechsel nicht an den neuen
        pruefe_ki_schluessel(
            self,
            anbieter_feld="ai_provider",
            url_feld="ai_base_url",
            schluessel_feld="ai_api_key",
            loeschen_feld="ai_api_key_loeschen",
            gespeichert=bool(self.instance.pk and self.instance.ai_api_key_encrypted),
            ohne_anbieter="Anbieter wählen oder eigenen Key löschen.",
        )
        if cleaned_data.get("partei_bestaetigt") and not cleaned_data.get("party_group"):
            self.add_error("partei_bestaetigt", "Ohne Partei gibt es nichts zu bestätigen.")
        if any(feld in self.changed_data for feld in self.KI_FELDER):
            pruefe_ki_endpunkt(
                self,
                anbieter_feld="ai_provider",
                url_feld="ai_base_url",
                anzeigename_feld="ai_anzeigename",
                ort_feld="ai_verarbeitungsort",
            )
        return cleaned_data

    def save(self, commit=True):
        obj = super().save(commit=False)
        api_key = self.cleaned_data.get("ai_api_key", "").strip()
        if api_key:
            obj.set_ai_api_key(api_key)
        elif self.cleaned_data.get("ai_api_key_loeschen"):
            obj.set_ai_api_key("")
        self._bestaetigung_uebernehmen(obj)
        if obj.pk:
            self._papierkorb_uebernehmen(obj)
        if commit:
            obj.save()
            self.save_m2m()
        return obj


@admin.register(Organization)
class OrganizationAdmin(ModelAdmin):
    """
    Admin for Work organizations (political parties, factions).

    OWNER MANAGEMENT:
    - Owner can be set here for initial setup
    - Owner selection is limited to active members of the organization
    - For new organizations, create the org first, then add members via
      Work portal, then return here to set the owner
    """

    form = OrganizationAdminForm

    list_display = [
        "name",
        "party_group",
        "body",
        "member_count",
        "owner_display",
        "is_active",
        "created_at",
    ]
    list_filter = ["is_active", "party_group", "body", "require_2fa", "work_new_design", "partei_bestaetigt_am"]
    search_fields = ["name", "slug"]
    prepopulated_fields = {"slug": ["name"]}
    filter_horizontal = ["oparl_organizations", "bodies", "parties"]
    readonly_fields = [
        "encryption_key",
        "created_at",
        "updated_at",
        "member_list_link",
        "provisioning_status",
        "provisioning_status_changed_at",
        "demo_loeschung_am",
        "demo_erinnert_stunden",
        "partei_bestaetigt_am",
        "papierkorb_frist_seit",
    ]
    autocomplete_fields = ["owner"]

    fieldsets = (
        (
            None,
            {
                "fields": ("name", "slug", "description"),
            },
        ),
        (
            "Eigentümer",
            {
                "fields": ("owner", "member_list_link"),
                "description": (
                    "Der Eigentümer hat volle Kontrolle über die Organisation. "
                    "Wählen Sie einen aktiven Mitglied aus der Liste. "
                    "Neue Mitglieder werden über das Work-Portal hinzugefügt."
                ),
            },
        ),
        (
            "Zuordnung: Stadt/Kommune und Partei",
            {
                "fields": (
                    "body",
                    "party_group",
                    "partei_bestaetigt",
                    "partei_bestaetigt_am",
                    "bodies",
                    "parties",
                    "oparl_organizations",
                ),
                "description": (
                    "Jede aktive Organisation gehört genau EINER Stadt/Kommune ('Stadt/Kommune') "
                    "und EINER Partei ('Partei') an — beide Felder sind Pflicht bei aktiven "
                    "Organisationen. 'Weitere Kommunen (RIS-Zugriff)' gewährt zusätzlichen Zugriff "
                    "auf andere Ratsinformationssysteme; 'Parteien' dient nur der Vernetzung."
                ),
            },
        ),
        (
            "Plan & Limits",
            {
                "fields": (
                    "plan",
                    "billing_reference",
                    "member_limit",
                    "guest_limit",
                    "provisioning_ref",
                    "provisioning_status",
                    "provisioning_status_changed_at",
                    "demo_laufzeit_tage",
                    "demo_endet_am",
                    "demo_loeschung_am",
                    "demo_erinnert_stunden",
                ),
                "description": (
                    "Gäste zählen nicht gegen das Mitglieder-Limit, reguläre Mitglieder "
                    "nicht gegen das Gast-Limit (Standard 25, per Addon erweiterbar). "
                    "Referenz und Status setzt die Provisioning-API v2; ein leeres Feld "
                    "„Bereitstellungs-Referenz“ löst die Verknüpfung. "
                    "Demo: Die Laufzeit beginnt mit der ersten angenommenen Einladung; danach sperrt der "
                    "Zeitplan die Organisation (Daten bleiben). Verlängern: „Demo endet am“ verschieben und "
                    "„Aktiv“ wieder setzen (Issue #1406). Mit DEMO_LOESCHFRIST_TAGE löscht der Zeitplan eine gesperrte "
                    "Demo so viele Tage nach ihrem Ende endgültig, samt Dateien und Konten ohne weitere Bindung; die Administratoren werden 7 Tage und 24 Stunden "
                    "vorher per Mail erinnert (Issue #1575)."
                ),
                "classes": ("collapse",),
            },
        ),
        (
            "Branding",
            {"fields": ("logo", "primary_color", "secondary_color"), "classes": ("collapse",)},
        ),
        ("Öffentliche Informationen", {"fields": ("website",), "classes": ("collapse",)}),
        (
            "E-Mail (SMTP)",
            {
                "fields": (
                    "smtp_host",
                    "smtp_port",
                    "smtp_username",
                    "smtp_use_tls",
                    "smtp_from_email",
                    "smtp_from_name",
                ),
                "classes": ("collapse",),
            },
        ),
        (
            "KI (DMS-Editor)",
            {
                "fields": (
                    "ai_enabled",
                    "ai_provider",
                    "ai_base_url",
                    "ai_anzeigename",
                    "ai_verarbeitungsort",
                    "ai_model",
                    "ai_api_key",
                    "ai_api_key_loeschen",
                    "ki_credits_monat",
                    "ai_token_limit_daily",
                    "ai_token_limit_weekly",
                ),
                "description": (
                    "KI-Credits pro Monat und optional eine eigene KI-Konfiguration für Schreibhilfe und Co-Editor. "
                    "Ohne eigenen KI API Key gelten die KI-Einstellungen der Plattform; mit eigenem Key verbraucht "
                    "die Organisation keine Credits. Gekauftes Guthaben: Work → KI-Guthaben. Tages- und "
                    "Wochenlimit in Tokens bleiben als Bremse. Nur Hosts aus KI_ERLAUBTE_HOSTS wirken."
                ),
                "classes": ("collapse",),
            },
        ),
        (
            "Einstellungen",
            {
                "fields": (
                    "settings",
                    "require_2fa",
                    "work_new_design",
                    "papierkorb_tage",
                    "papierkorb_frist_seit",
                    "is_active",
                )
            },
        ),
        (
            "System",
            {"fields": ("encryption_key", "created_at", "updated_at"), "classes": ("collapse",)},
        ),
    )

    def get_changeform_initial_data(self, request: HttpRequest) -> dict[str, Any]:
        """Neue Organisationen starten im neuen Erscheinungsbild von Work (#1773), wie die Bereitstellung."""
        initial: dict[str, Any] = dict(super().get_changeform_initial_data(request))
        initial.setdefault("work_new_design", True)
        return initial

    def member_count(self, obj):
        """Show member count."""
        return obj.memberships.filter(is_active=True).count()

    member_count.short_description = "Mitglieder"

    def owner_display(self, obj):
        """Show owner name or status."""
        if obj.owner:
            full_name = f"{obj.owner.first_name} {obj.owner.last_name}".strip()
            return full_name or obj.owner.email
        return "Kein Eigentümer"

    owner_display.short_description = "Eigentümer"

    def member_list_link(self, obj):
        """Link to view members in Work portal."""
        if obj.pk:
            count = obj.memberships.filter(is_active=True).count()
            return f"{count} aktive Mitglieder (Verwaltung im Work-Portal)"
        return "Speichern Sie zuerst die Organisation"

    member_list_link.short_description = "Mitglieder"

    def demo_loeschung_am(self, obj):
        """Ab wann der Zeitplan eine gesperrte Demo löscht (Issue #1575)."""
        from django.utils import timezone

        from apps.tenants import demo

        zeitpunkt = demo.loeschung_am(obj) if obj.pk else None
        if zeitpunkt is None:
            return "–"
        text = timezone.localtime(zeitpunkt).strftime("%d.%m.%Y %H:%M")
        return text if not obj.is_active else f"{text} (nur, wenn die Demo dann gesperrt ist)"

    demo_loeschung_am.short_description = "Demo wird gelöscht ab"


@admin.register(Permission)
class PermissionAdmin(ModelAdmin):
    """Admin for Work permissions."""

    list_display = ["codename", "name", "category"]
    list_filter = ["category"]
    search_fields = ["codename", "name"]
    ordering = ["category", "codename"]


@admin.register(Role)
class RoleAdmin(GeheimtextNichtSortierbarMixin, ModelAdmin):
    """Admin for Work roles."""

    list_display = [
        "name",
        "organization",
        "is_admin",
        "is_system_role",
        "priority",
        "permission_count",
    ]
    list_filter = ["is_admin", "is_system_role", "organization"]
    # Rollennamen verschlüsselt (#1695): gesucht wird nach der Organisation
    search_fields = ["organization__name"]
    filter_horizontal = ["permissions"]

    fieldsets = (
        (None, {"fields": ("organization", "name", "description")}),
        (
            "Berechtigungen",
            {
                "fields": ("permissions",),
            },
        ),
        (
            "Einstellungen",
            {
                "fields": ("is_admin", "is_system_role", "priority", "color"),
            },
        ),
    )

    def permission_count(self, obj):
        if obj.is_admin:
            return "Alle"
        return obj.permissions.count()

    permission_count.short_description = "Berechtigungen"


@admin.register(Membership)
class MembershipAdmin(ModelAdmin):
    """
    Admin for organization memberships.

    Allows managing which users belong to which organizations.
    """

    list_display = [
        "user_display",
        "organization",
        "roles_display",
        "is_guest",
        "is_active",
        "joined_at",
    ]
    list_filter = ["is_active", "is_guest", "organization", "roles"]
    # Adresse und Namen des Kontos sind verschlüsselt (#1696): Suche über die Organisation
    search_fields = ["organization__name"]
    autocomplete_fields = ["user", "organization", "oparl_person", "invited_by"]
    filter_horizontal = [
        "roles",
        "individual_permissions",
        "denied_permissions",
        "oparl_committees",
    ]
    readonly_fields = ["joined_at", "updated_at", "invitation_accepted_at"]
    ordering = ["-joined_at"]

    fieldsets = (
        (
            "Mitgliedschaft",
            {
                "fields": ("user", "organization", "is_active", "is_guest"),
            },
        ),
        (
            "Rollen & Berechtigungen",
            {
                "fields": ("roles", "individual_permissions", "denied_permissions"),
                "description": (
                    "Rollen definieren die Hauptberechtigungen. "
                    "Individuelle Berechtigungen werden zusätzlich gewährt. "
                    "Verweigerte Berechtigungen überschreiben Rollenberechtigungen."
                ),
            },
        ),
        (
            "OParl-Verknüpfung",
            {
                "fields": ("oparl_person", "oparl_committees"),
                "classes": ("collapse",),
                "description": "Verknüpfung mit dem Ratsinformationssystem",
            },
        ),
        (
            "Einladung",
            {
                "fields": ("invited_by", "invitation_accepted_at"),
                "classes": ("collapse",),
            },
        ),
        (
            "System",
            {
                "fields": ("joined_at", "updated_at"),
                "classes": ("collapse",),
            },
        ),
    )

    def user_display(self, obj):
        """Show user name and email."""
        if obj.user.first_name or obj.user.last_name:
            name = f"{obj.user.first_name} {obj.user.last_name}".strip()
            return f"{name} ({obj.user.email})"
        return obj.user.email

    user_display.short_description = "Benutzer"

    def roles_display(self, obj):
        """Show role names."""
        roles = obj.roles.all()
        if not roles:
            return "Keine Rollen"
        return ", ".join([r.name for r in roles[:3]])

    roles_display.short_description = "Rollen"


# NOTE: User admin is registered in apps.accounts.admin
# This ensures search_fields are available for autocomplete
