# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Session permission system.

Provides:
- Permission checking utilities
- Permission-based view mixins
- Role-based access control
"""

import time
from collections.abc import Callable, Collection
from typing import Any

from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.http import Http404

from apps.common.demo import ist_demo
from apps.common.mixins import HTMXMixin
from apps.common.params import without_nul
from apps.session.rechte import katalog
from apps.session.rechte.pruefung import Zugriff, zugriff_fuer

USER_TENANTS_MAX_AGE = 600
USER_TENANTS_SESSION_KEY = "session_user_tenants"
USER_GROUPS_SESSION_KEY = "session_user_leitstellen"

#: Werte von ``SessionPermissionMixin.im_bereich``
AM_OBJEKT = "objekt"
LISTE = "liste"

#: Kontrollrechte (Issue #221): Protokoll einsehen bzw. exportieren und prüfen. Funktionstrennung:
#: Sie sind nicht in der Administrator-Vollmacht enthalten und werden je Rolle vergeben.
AUDIT_PERMISSIONS = frozenset({"view_audit_log", "export_audit_log"})


def user_tenants(request: Any) -> list[dict[str, str]]:
    """
    Aktive Mandanten des angemeldeten Nutzers für den Mandantenwechsel (slug, name).

    Liegt in der ohnehin geladenen Login-Session und wird höchstens alle zehn Minuten
    erneuert – so kostet die Seitenleiste keine zusätzliche Abfrage je Seitenaufruf
    (Performance-Budgets). Neue Mitgliedschaften erscheinen spätestens nach zehn Minuten.
    """
    user = request.user
    jetzt = time.time()
    eintrag = request.session.get(USER_TENANTS_SESSION_KEY)
    if (
        not isinstance(eintrag, dict)
        or eintrag.get("u") != str(user.pk)
        or jetzt - float(eintrag.get("t", 0)) > USER_TENANTS_MAX_AGE
    ):
        liste = [
            {"slug": slug, "name": name}
            for slug, name in user.session_memberships.filter(is_active=True, tenant__is_active=True)
            .order_by("tenant__name")
            .values_list("tenant__slug", "tenant__name")
        ]
        eintrag = {"u": str(user.pk), "t": jetzt, "list": liste}
        request.session[USER_TENANTS_SESSION_KEY] = eintrag
    return list(eintrag["list"])


def user_leitstellen(request: Any) -> list[dict[str, str]]:
    """
    Leitstellen (Mandantengruppen) des angemeldeten Nutzers für den Link in der Seitenleiste (Issue #317).

    Zwischengespeichert wie :func:`user_tenants` – die Seitenleiste kostet keine zusätzliche Abfrage.
    Der Link ist nur ein Wegweiser: Die Übersicht prüft die Mitgliedschaft bei jedem Aufruf selbst.
    """
    user = request.user
    jetzt = time.time()
    eintrag = request.session.get(USER_GROUPS_SESSION_KEY)
    if (
        not isinstance(eintrag, dict)
        or eintrag.get("u") != str(user.pk)
        or jetzt - float(eintrag.get("t", 0)) > USER_TENANTS_MAX_AGE
    ):
        liste = [
            {"slug": slug, "name": name}
            for slug, name in user.session_group_memberships.filter(is_active=True, group__is_active=True)
            .order_by("group__name")
            .values_list("group__slug", "group__name")
        ]
        eintrag = {"u": str(user.pk), "t": jetzt, "list": liste}
        request.session[USER_GROUPS_SESSION_KEY] = eintrag
    return list(eintrag["list"])


# Vollständiger Rechtesatz der Administrator-Rolle – ohne die Kontrollrechte (AUDIT_PERMISSIONS),
# die auch Administratoren nur über die Einzelhaken ihrer Rolle erhalten (Issue #221)
ALL_PERMISSIONS = frozenset(
    {
        "view_dashboard",
        "view_meetings",
        "create_meetings",
        "edit_meetings",
        "delete_meetings",
        "view_non_public_meetings",
        "view_papers",
        "create_papers",
        "edit_papers",
        "delete_papers",
        "approve_papers",
        "view_non_public_papers",
        "view_applications",
        "process_applications",
        "view_protocols",
        "create_protocols",
        "edit_protocols",
        "approve_protocols",
        "manage_attendance",
        # Sitzungscockpit (Issue #140)
        "conduct_meetings",
        "manage_allowances",
        "manage_devices",
        "manage_users",
        "manage_organizations",
        "manage_settings",
        "access_api",
    }
)


def role_permissions(session_user: Any) -> set[str]:
    """
    Rechte aus den eigenen Rollen – ohne Vertretungen.

    Grundlage für Vertretungen (Issue #222): Eine Vertretung erhält höchstens diese Rechte
    der vertretenen Person, nie deren Rechte aus weiteren Vertretungen (keine Kettenvertretung).

    Administratoren haben alle Fachrechte; die Kontrollrechte (Protokoll einsehen und
    exportieren, Issue #221) kommen auch bei ihnen nur aus den Einzelhaken der Rolle.

    Über den Rechtekatalog aufgelöst (``apps.session.rechte``, Issues #772 und #775): die Katalogrechte der Rollen
    (``vorlage.freigeben``) und dazu die bisherigen Rechtenamen, deren Leitrecht darunter ist (``approve_papers``).
    Grundlage sind nur die mandantenweiten, unbefristeten Rollen aus ``SessionUser.roles``, ohne zusätzliche Abfrage.
    """
    from apps.session.rechte.aufloesung import rechte_aus_rollen

    return rechte_aus_rollen(session_user)


def is_admin_user(session_user: Any) -> bool:
    """Hat die Person eine Administrator-Rolle? (nutzt vorgeladene Rollen; ``rechte.rollen.ist_administration``)"""
    from apps.session.rechte.rollen import ist_administration

    return ist_administration(session_user)


def grantable_permissions(session_user: Any) -> set[str]:
    """
    Rechte, die diese Person über Rollen, Rollenzuweisungen, Einladungen und Vertretungen
    vergeben oder entziehen darf: nur Rechte aus den eigenen Rollen – nie aus Vertretungen.

    Die Kontrollrechte (Issue #221) vergeben nur Administratoren. Sie haben sie selbst meist nicht
    (Funktionstrennung), richten aber die Rolle der Revision bzw. des Datenschutzes ein.
    """
    own = role_permissions(session_user)
    kontrolle = AUDIT_PERMISSIONS | katalog.KONTROLLRECHTE
    if is_admin_user(session_user):
        return own | kontrolle
    return own - kontrolle


def role_within_scope(role: Any, grantable: set[str], *, admin: bool) -> bool:
    """Darf jemand mit diesem Umfang die Rolle zuweisen oder entziehen? (Administratoren: jede Rolle)"""
    if admin:
        return True
    return not role.is_admin and katalog.vergebene_rechte(role) - katalog.OHNE_WIRKUNG <= grantable


class SessionPermissionChecker:
    """
    Utility class for checking permissions.

    Usage:
        checker = SessionPermissionChecker(session_user)
        if checker.has_permission("view_meetings"):
            # ...
    """

    def __init__(self, session_user: Any, zugriff: Zugriff | None = None) -> None:
        """
        Initialize with a SessionUser instance.

        Args:
            session_user: The SessionUser to check permissions for
            zugriff: Schon berechneter Zugriff der Anfrage, auf Seiten zu einem Objekt an diesem verortet
                (``Zugriff.an``, Issue #773); ohne ihn die Rechte aus Rollen und Vertretungen
        """
        self.session_user = session_user
        self._permissions_cache = zugriff

    @property
    def permissions(self) -> set | frozenset:
        """Get all permissions as a set (cached)."""
        if self._permissions_cache is None:
            self._permissions_cache = self._collect_permissions()
        return self._permissions_cache

    def _collect_permissions(self) -> set:
        """Rechte aus den eigenen Rollen plus Freigaberechte aus aktiven Vertretungen (Issue #222)."""
        if not self.session_user:
            return set()
        own = role_permissions(self.session_user)
        from apps.session.services import delegation_service

        return own | delegation_service.delegated_permissions(self.session_user, own)

    @property
    def irgendwo(self) -> Collection[str]:
        """
        Rechte, die im ganzen Mandanten oder in einem Geltungsbereich gelten (Issue #773): für „Neue Vorlage“ auf
        Listenseiten. Für Aktionen an einem Objekt gilt ``permissions``.
        """
        return getattr(self.permissions, "irgendwo_menge", self.permissions)

    def has_permission(self, permission: str) -> bool:
        """Check if user has a specific permission."""
        return permission in self.permissions

    def has_any_permission(self, permissions: list[str]) -> bool:
        """Check if user has at least one of the permissions."""
        return bool(set(permissions) & self.permissions)

    def has_all_permissions(self, permissions: list[str]) -> bool:
        """Check if user has all of the permissions."""
        return set(permissions).issubset(self.permissions)

    def is_admin(self) -> bool:
        """Check if user is an administrator."""
        if not self.session_user:
            return False
        return is_admin_user(self.session_user)

    @property
    def schaltet_geltungsbereich(self) -> bool:
        """
        Schalter „Rechte mit Geltungsbereich“ (Issue #775): nur die Administration des Mandanten. Die Administrator-
        Vollmacht ist eine Eigenschaft der Rolle, kein Katalogrecht; deshalb hier an der zentralen Stelle.
        """
        return is_admin_user(self.session_user)

    @property
    def sieht_betriebshinweise(self) -> bool:
        """
        Befehle für den Betrieb auf Seiten der Verwaltung (Issue #745): nur für die Administration des Mandanten und
        nie in der öffentlichen Demo. Die Audit-Seiten nennen ihre Befehle allen mit Kontrollrecht, außer in der Demo.
        """
        return is_admin_user(self.session_user) and not ist_demo()


class SessionMixin(LoginRequiredMixin):
    """
    Base mixin for all Session views.

    Ensures:
    - User is logged in
    - Tenant context is set
    - Session user exists for this tenant

    Attributes:
        session_tenant: The current SessionTenant
        session_user: The current SessionUser
    """

    session_tenant = None
    session_user = None
    _session_permissions: Zugriff | None = None

    @property
    def session_permissions(self) -> Zugriff:
        """
        Zugriff der angemeldeten Person, einmal je Anfrage berechnet – Grundlage für ``visible_to()`` und ``darf()``.

        Als Menge die bisherigen Rechtenamen (``SessionPermissionChecker``), dazu der Zugriffskontext mit den
        Geltungsbereichen (``apps.session.rechte.pruefung``, Issue #773).
        """
        if self._session_permissions is None:
            self._session_permissions = zugriff_fuer(self.session_user)
        return self._session_permissions

    def dispatch(self, request, *args, **kwargs):
        """Set up session context before view processing."""
        from apps.session.models import SessionTenant, SessionUser

        # Such- und Filterparameter ohne Nullbytes: PostgreSQL bricht sonst mit HTTP 500 ab (Issue #708)
        request.GET = without_nul(request.GET)

        # Get tenant slug from URL
        tenant_slug = kwargs.get("tenant_slug")
        if not tenant_slug:
            raise Http404("Kein Mandant angegeben")

        # Get tenant – mit der Zahl seiner aktiven Körperschaften (Issue #756): Filter und Auswahl erscheinen erst ab
        # der zweiten, und die Frage kostet so keine eigene Abfrage
        from apps.session.services.body_service import annotate_body_count

        try:
            self.session_tenant = annotate_body_count(SessionTenant.objects.all()).get(slug=tenant_slug, is_active=True)
        except SessionTenant.DoesNotExist:
            raise Http404("Mandant nicht gefunden") from None

        # Set on request
        request.session_tenant = self.session_tenant

        # Get session user for current user
        if request.user.is_authenticated:
            from apps.session.services.delegation_service import annotate_active

            try:
                # Vertretungen (Issue #222): ob heute eine wirkt, kommt ohne eigene Abfrage mit
                self.session_user = annotate_active(
                    SessionUser.objects.select_related("tenant").prefetch_related("roles")
                ).get(
                    user=request.user,
                    tenant=self.session_tenant,
                    is_active=True,
                )
            except SessionUser.DoesNotExist:
                raise PermissionDenied("Kein Zugang zu diesem Mandanten") from None
        else:
            # LoginRequiredMixin will handle redirect
            pass

        request.session_user = self.session_user

        # Sicherheit: Berechtigungen VOR der eigentlichen View-Verarbeitung
        # prüfen (insbesondere vor POST-Mutationen). Anonyme Nutzer werden
        # weiterhin von LoginRequiredMixin zum Login umgeleitet.
        if request.user.is_authenticated:
            self.check_view_permissions()

        antwort = super().dispatch(request, *args, **kwargs)
        if request.user.is_authenticated:
            self.check_objekt_geprueft()
        return antwort

    def check_view_permissions(self):
        """Hook für Berechtigungsprüfungen (Default: keine)."""
        return

    def check_objekt_geprueft(self) -> None:
        """Hook nach der Verarbeitung: Hat eine Seite für Rechte mit Geltungsbereich ihr Objekt geprüft? (Issue #773)"""
        return

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        """Add session context to templates."""
        context = super().get_context_data(**kwargs)
        context["session_tenant"] = self.session_tenant
        context["session_user"] = self.session_user
        context["tenant_slug"] = self.session_tenant.slug
        zugriff = self.session_permissions
        context["permission_checker"] = SessionPermissionChecker(self.session_user, zugriff)
        # Arbeitsvorrat und Navigation: Rechte, die irgendwo im Mandanten gelten (Issue #773)
        irgendwo = zugriff.irgendwo_menge
        # Mandantenwechsel (z. B. Bezirke mit gemeinsamer Leitstelle): aktive Mandanten des Nutzers
        context["user_tenants"] = user_tenants(self.request)
        # Leitstellen-Übersicht (Issue #317): nur ein Wegweiser, der Zugriff wird dort selbst geprüft
        context["user_leitstellen"] = user_leitstellen(self.request)

        # Arbeitsvorrat-Badge (Issue #33): Anzahl zu prüfender Vorlagen
        if "vorlage.freigeben" in irgendwo:
            from apps.session.models import SessionPaper

            review_qs = SessionPaper.objects.filter(tenant=self.session_tenant, status="review")
            review_qs = review_qs.filter(zugriff.recht_q("vorlage.freigeben"))
            context["papers_review_count"] = review_qs.visible_to(zugriff).count()

        # Arbeitsvorrat-Badge (Issue #81): offene Mitzeichnungen der eigenen Ämter
        if "vorlage.mitzeichnen" in irgendwo:
            from apps.session.services import cosign_service

            context["cosign_count"] = cosign_service.my_pending_cosignatures(
                self.session_user, self.session_permissions
            ).count()

        from apps.session.rahmen import OFFENE_ANTRAEGE, rahmen_kontext

        # Arbeitsvorrat-Badge (Issue #944): offene Anträge an „Anträge“, gezählt wie auf dem Start
        if "antrag.sehen" in irgendwo:
            from apps.session.models import SessionApplication

            context["pending_applications_count"] = SessionApplication.objects.filter(
                zugriff.antrag_q(), tenant=self.session_tenant, status__in=OFFENE_ANTRAEGE
            ).count()

        # Navigation des Rahmens (Issue #944), aus dem Kontext oben, ohne weitere Abfrage
        context.update(rahmen_kontext(self, context))
        return context

    def get_queryset(self):
        """Filter queryset by tenant if applicable."""
        qs = super().get_queryset()
        if hasattr(qs.model, "tenant"):
            return qs.filter(tenant=self.session_tenant)
        return qs


class SessionPermissionMixin(SessionMixin):
    """
    Mixin that checks for specific permissions.

    Rechte sind Kennungen des Katalogs (``apps.session.rechte.katalog``, etwa ``sitzung.laden``). Ein bisheriger
    Rechtename (``edit_meetings``) steht für sein Leitrecht (``sitzung.bearbeiten``).

    Usage:
        class MyView(SessionPermissionMixin, TemplateView):
            permission_required = "sitzung.laden"
            # or
            permission_required = ["view_meetings", "edit_meetings"]

        # For any-of semantics:
        class MyView(SessionPermissionMixin, TemplateView):
            permission_required = ["edit_meetings", "manage_meetings"]
            permission_require_all = False
    """

    permission_required: str | list[str] | None = None
    permission_require_all: bool = True
    #: Genügt ein Recht mit Geltungsbereich (Issue #773)? Leer: nein, es muss im ganzen Mandanten gelten.
    #: ``AM_OBJEKT``: ja, die Seite verortet ihren Zugriff an ihrem Objekt (:meth:`bezug`; ``get_object`` tut es selbst).
    #: ``LISTE``: ja, die Seite zeigt nur, was ihre Filter hergeben (``visible_to``, ``Zugriff.recht_q``), oder sendet
    #: einen Befehl, der selbst am Objekt prüft.
    im_bereich: str = ""
    _nur_im_bereich: bool = False
    _verortet: bool = False

    def check_view_permissions(self):
        """Berechtigungen prüfen — läuft VOR der View-Verarbeitung (SessionMixin)."""
        if self.permission_required:
            self.check_permissions()

    def check_permissions(self):
        """Verify the user has required permissions."""
        if not self.session_user:
            raise PermissionDenied("Nicht authentifiziert")
        zugriff = self.session_permissions
        if self._hat_noetige(zugriff.__contains__):
            return
        if not self.im_bereich or not self._hat_noetige(zugriff.irgendwo_menge.__contains__):
            raise PermissionDenied("Fehlende Berechtigung")
        self._nur_im_bereich = True

    def _hat_noetige(self, hat: Callable[[str], bool]) -> bool:
        noetig = self.permission_required or ()
        if isinstance(noetig, str):
            noetig = [noetig]
        return (all if self.permission_require_all else any)(hat(recht) for recht in noetig)

    def bezug(self, objekt: Any) -> Any:
        """
        Zugriff am Objekt dieser Seite verorten (``Zugriff.an``) und das Objekt zurückgeben. Danach gelten für die Seite,
        ihre Knöpfe und ihre Unterlisten auch die Rechte, die die Person hier über einen Geltungsbereich hat. 403, wenn
        ein nötiges Recht nur in anderen Geltungsbereichen gilt.
        """
        self._session_permissions = self.session_permissions.an(objekt)
        if self._nur_im_bereich:
            if not self._hat_noetige(self._session_permissions.moeglich):
                raise PermissionDenied("Fehlende Berechtigung")
            self._verortet = True
        return objekt

    def get_object(self, queryset: Any = None) -> Any:
        """Objekt der Seite (Detail- und Bearbeiten-Seiten), gleich mit verortetem Zugriff."""
        return self.bezug(super().get_object(queryset))  # type: ignore[misc]

    def check_objekt_geprueft(self) -> None:
        """Wer nur mit Geltungsbereich hereinkam, bekommt ohne geprüftes Objekt nichts zu sehen (Programmierfehler)."""
        if self._nur_im_bereich and self.im_bereich != LISTE and not self._verortet:
            raise PermissionDenied("Fehlende Berechtigung")

    def has_permission(self, permission: str) -> bool:
        """
        Check if current user has a permission.

        Useful in templates: {% if view.has_permission "create_meetings" %}
        """
        return permission in self.session_permissions


class SessionViewMixin(HTMXMixin, SessionPermissionMixin):
    """
    Combined mixin for Session views.

    Combines:
    - Login required
    - Tenant context
    - Permission checking
    - HTMX support
    """

    pass
