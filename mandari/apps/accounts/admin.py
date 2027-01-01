# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Admin configuration for accounts app.

DSGVO/GDPR COMPLIANCE:
- Minimale Daten sichtbar (nur E-Mail und Name zur Identifikation)
- Persönliche Daten (Telefon, Avatar, Einstellungen) nicht einsehbar
- Session/Login-Daten nicht im Admin (Datenschutz)
- User kann erstellt werden, aber Details werden im Work Portal verwaltet

Dieses Admin dient nur zur:
1. Erstellung von User-Accounts für Work
2. Aktivierung/Deaktivierung von Accounts
3. Zurücksetzen von Passwörtern
4. Staff/Superuser-Verwaltung für System-Admins
"""

from typing import Any

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.forms import UserChangeForm, UserCreationForm
from django.utils import timezone
from unfold.admin import ModelAdmin

from apps.common.admin_mixins import (
    BestaetigungAdminMixin,
    GeheimtextNichtSortierbarMixin,
    ImmutableAdminMixin,
    ReadOnlyAdminMixin,
)

from .models import LoginAttempt, OAuthTokenUse, SecurityAuditLog, User


class GDPRUserCreationForm(UserCreationForm):
    """
    Minimales Formular zur User-Erstellung.
    Nur E-Mail und Passwort erforderlich.
    """

    class Meta:
        model = User
        fields = ("email",)


class GDPRUserChangeForm(UserChangeForm):
    """
    Eingeschränktes Formular zur User-Bearbeitung.
    Versteckt sensible Felder.
    """

    class Meta:
        model = User
        fields = ("email", "first_name", "last_name", "is_active", "is_staff", "is_superuser")


@admin.register(User)
class UserAdmin(BestaetigungAdminMixin, GeheimtextNichtSortierbarMixin, BaseUserAdmin, ModelAdmin):
    """
    DSGVO-konformer User-Admin.

    Zeigt nur minimale Informationen:
    - E-Mail (zur Identifikation, erforderlich)
    - Name (optional, zur besseren Zuordnung)
    - Status (aktiv/inaktiv, Staff)

    NICHT sichtbar (Datenschutz):
    - Telefonnummer
    - Profilbild
    - Einstellungen
    - Login-Historie
    - Session-Daten
    """

    form = GDPRUserChangeForm
    add_form = GDPRUserCreationForm

    def user_change_password(self, request, id, form_url=""):
        """Passwort eines Kontos setzen: wie Speichern nur nach frischer Anmeldung oder Bestätigung (#1885)."""
        self.bestaetigen(request)
        return super().user_change_password(request, id, form_url)

    # Liste zeigt nur minimale Infos
    list_display = (
        "email",
        "display_name_safe",
        "is_active",
        "is_staff",
        "has_2fa",
        "membership_count",
        "date_joined",
    )
    list_filter = ("is_staff", "is_superuser", "is_active")
    # Adresse und Namen sind verschlüsselt (#1696): gesucht wird nach der genauen Adresse über den Blind-Index
    search_fields = ("email",)
    ordering = ("-date_joined",)

    def get_search_results(self, request: Any, queryset: Any, search_term: str) -> tuple[Any, bool]:
        begriff = search_term.strip()
        if not begriff:
            return queryset, False
        return queryset.filter(email_index=User.objects.email_index(begriff)), False

    def save_model(self, request: Any, obj: Any, form: Any, change: bool) -> None:
        """
        Gesperrtes Konto (``is_active`` aus): Alle seine Sitzungen enden sofort samt Einträgen der Geräteliste,
        offenen WebSocket-Verbindungen und Zugängen verbundener Anwendungen (Issue #1885). Ohne das gälte die Sperre
        für HTTP zwar sofort, Tokens und Geräteliste blieben aber stehen.
        """
        super().save_model(request, obj, form, change)
        if change and "is_active" in form.changed_data and not obj.is_active:
            from .oidc import audit as oidc_audit
            from .services import SessionService

            SessionService.end_sessions_after_security_event(obj, by=oidc_audit.BY_ADMINISTRATION, request=request)

    # Kein Zugriff auf sensible Felder
    readonly_fields = ("date_joined", "last_login_info", "terms_version", "terms_accepted_at", "membership_info")

    # Feldsets für Bearbeitung - nur minimale Daten
    fieldsets = (
        (
            "Identifikation",
            {
                "fields": ("email", "password"),
                "description": "E-Mail ist der Login-Name. Passwort kann hier zurückgesetzt werden.",
            },
        ),
        (
            "Name (optional)",
            {
                "fields": ("first_name", "last_name"),
                "description": "Name hilft bei der Zuordnung. Wird im Work Portal vom User selbst verwaltet.",
                "classes": ("collapse",),
            },
        ),
        (
            "Status",
            {
                "fields": ("is_active",),
                "description": "Deaktivierte User können sich nicht einloggen.",
            },
        ),
        (
            "System-Berechtigungen",
            {
                "fields": ("is_staff", "is_superuser"),
                "description": "Nur für System-Administratoren. Work-Berechtigungen werden im Work Portal verwaltet.",
                "classes": ("collapse",),
            },
        ),
        (
            "Info (nur lesen)",
            {
                "fields": ("date_joined", "last_login_info", "terms_version", "terms_accepted_at", "membership_info"),
                "classes": ("collapse",),
            },
        ),
    )

    # Feldsets für Erstellung - nur E-Mail und Passwort
    add_fieldsets = (
        (
            "Neuen Work-User anlegen",
            {
                "classes": ("wide",),
                "fields": ("email", "password1", "password2"),
                "description": (
                    "Erstellt einen neuen User für das Work Portal. "
                    "Der User kann sich dann einloggen und sein Profil selbst vervollständigen. "
                    "Persönliche Daten werden nur im Work Portal verwaltet (DSGVO)."
                ),
            },
        ),
        (
            "Optional: Name",
            {
                "classes": ("wide", "collapse"),
                "fields": ("first_name", "last_name"),
                "description": "Name kann auch später vom User selbst eingetragen werden.",
            },
        ),
    )

    # Entferne groups und user_permissions aus dem Admin
    # Diese werden für Work nicht benötigt (eigenes Berechtigungssystem)
    filter_horizontal = ()

    def display_name_safe(self, obj):
        """Zeigt Namen oder 'Nicht angegeben' an."""
        name = obj.full_name
        if name and name != obj.email.split("@")[0]:
            return name
        return "—"

    display_name_safe.short_description = "Name"

    def has_2fa(self, obj):
        """Zeigt ob 2FA aktiviert ist (ohne Details)."""
        return hasattr(obj, "totp_device") and obj.totp_device.is_confirmed

    has_2fa.boolean = True
    has_2fa.short_description = "2FA"

    def membership_count(self, obj):
        """Zeigt Anzahl der Organisationen (ohne Details)."""
        count = obj.memberships.filter(is_active=True).count()
        if count == 0:
            return "—"
        return f"{count} Org."

    membership_count.short_description = "Mitgliedschaften"

    def last_login_info(self, obj):
        """Zeigt nur ob und wann letzter Login war (nicht wo/wie)."""
        if obj.last_login:
            return timezone.localtime(obj.last_login).strftime("%d.%m.%Y %H:%M")
        return "Noch nie eingeloggt"

    last_login_info.short_description = "Letzter Login"

    def membership_info(self, obj):
        """Zeigt Organisationsnamen (keine persönlichen Details)."""
        orgs = obj.memberships.filter(is_active=True).select_related("organization")
        if not orgs:
            return "Keine Mitgliedschaften"
        return ", ".join([m.organization.name for m in orgs[:5]])

    membership_info.short_description = "Organisationen"

    def get_queryset(self, request):
        """Optimierte Query mit prefetch."""
        return super().get_queryset(request).prefetch_related("memberships__organization")


@admin.register(LoginAttempt)
class LoginAttemptAdmin(ReadOnlyAdminMixin, ModelAdmin):
    """
    Login-Versuche für Sicherheitsmonitoring.

    Zeigt nur aggregierte Daten, keine persönlichen Details.
    Wichtig für: Brute-Force-Erkennung, Account-Sperrung
    """

    list_display = ("email_masked", "ip_address", "was_successful", "timestamp")
    list_filter = ("was_successful", "timestamp")
    search_fields = ("email", "ip_address")
    readonly_fields = (
        "email",
        "ip_address",
        "user_agent",
        "was_successful",
        "failure_reason",
        "timestamp",
    )
    ordering = ("-timestamp",)

    def email_masked(self, obj):
        """Maskiert E-Mail für Datenschutz."""
        email = obj.email
        if "@" in email:
            local, domain = email.split("@", 1)
            if len(local) > 2:
                return f"{local[:2]}***@{domain}"
            return f"***@{domain}"
        return "***"

    email_masked.short_description = "E-Mail (maskiert)"


@admin.register(SecurityAuditLog)
class SecurityAuditLogAdmin(ImmutableAdminMixin, ModelAdmin):
    """
    Mandantenübergreifendes Sicherheitsprotokoll (Issue #221), nur lesend.

    Enthält keine Kennungen im Klartext (Fehlversuche mit unbekannter Kennung nur als HMAC).
    Einträge sind Glieder einer Hash-Kette: weder anlegen noch ändern noch löschen.
    """

    list_display = ("created_at", "event", "user_ref", "ip_address", "seq")
    list_filter = ("event", "created_at")
    search_fields = ("user_ref", "identifier_hash", "ip_address")
    date_hierarchy = "created_at"
    readonly_fields = (
        "created_at",
        "event",
        "user_ref",
        "identifier_hash",
        "ip_address",
        "user_agent",
        "details",
        "seq",
        "prev_hash",
        "entry_hash",
    )
    ordering = ("-created_at",)


@admin.register(OAuthTokenUse)
class OAuthTokenUseAdmin(ImmutableAdminMixin, ModelAdmin):
    """
    Prüfprotokoll je Token (Issue #1591, ``apps/accounts/oidc/usage.py``), nur lesend.

    Ein Eintrag je Aufruf der Schnittstelle mit einem Access-Token; Suche nach Client-ID, Token-Kennung oder Kette
    zeigt alles, was ein Token bzw. eine Anmeldung getan hat. Gelöscht wird nur nach Frist
    (``manage.py oidc_zugriffe_aufraeumen``).
    """

    list_display = ("created", "client_id", "user", "method", "path", "status", "token_id")
    # Ohne Filter nach Status oder Methode: Diese Filter läsen bei jedem Aufruf alle Werte der ganzen Tabelle
    list_filter = ("created",)
    search_fields = ("client_id", "=token_id", "=chain", "path", "ip_address")
    date_hierarchy = "created"
    readonly_fields = (
        "created",
        "application",
        "client_id",
        "user",
        "token_id",
        "chain",
        "method",
        "path",
        "status",
        "scopes",
        "ip_address",
    )
    list_select_related = ("user",)
    ordering = ("-created",)


# ============================================================================
# NICHT im Admin registriert (DSGVO):
# ============================================================================
# - TwoFactorDevice: Enthält Secrets, wird im Work Portal verwaltet
# - WebAuthnCredential: Sicherheitsschlüssel (Zurücksetzen per manage.py reset_two_factor)
# - UserSession: Session-Daten sind sensibel
# - EmailVerificationToken: Tokens sollten nicht einsehbar sein
# - SecurityNotification: Persönliche Sicherheitsnachrichten
#
# Diese werden über das Work Portal vom User selbst verwaltet.
# ============================================================================
