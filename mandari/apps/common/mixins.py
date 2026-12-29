# SPDX-License-Identifier: AGPL-3.0-or-later
"""
View mixins for the Work module.

Provides:
- OrganizationMixin: Base mixin for all organization-scoped views
- PermissionRequiredMixin: Permission checking for views
- HTMXMixin: HTMX-Erkennung (auch für Session- und Insight-Views)
"""

from typing import NoReturn, cast

from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest
from django.shortcuts import redirect
from django_htmx.middleware import HtmxDetails

from .permissions import PermissionChecker


class DemoAbgelaufenError(Exception):
    """Die Demo-Organisation ist abgelaufen und die Person hat sonst keinen Zugang mehr (Issue #1406)."""


class OrganizationMixin(LoginRequiredMixin):
    """
    Base mixin for all organization-scoped views.

    Extracts the organization from the URL (org_slug) and validates
    that the current user is a member.

    Attributes:
        organization: The current Organization instance
        membership: The user's Membership in the organization

    URL pattern should include: path('<slug:org_slug>/...', ...)
    """

    organization = None
    membership = None

    # Gast-Zugänge (Membership.is_guest) dürfen nur explizit freigegebene
    # Views nutzen (Gast-Übersicht, Dokument-Editor mit Share, Konto).
    # Alle anderen Views leiten auf die Gast-Übersicht um.
    guest_allowed = False

    # Mitgliedschaften im Auslauf „Nur Lesen, Löschung nach 30 Tagen“ (Issue #1237) erreichen nur Views mit
    # expiry_allowed (Auslauf-Seite und Download der eigenen Daten); alle anderen leiten dorthin um. Solche
    # Views prüfen keine Rechte über permission_required und zeigen nur Daten der eigenen Mitgliedschaft.
    expiry_allowed = False

    def handle_expiry_restriction(self, request):
        """
        Zentrale Gate-Stelle für den Auslauf: None, wenn der Zugriff weiterlaufen darf, sonst die Umleitung auf
        die Auslauf-Seite der Organisation.
        """
        if self.membership is None or self.membership.is_active or self.expiry_allowed:
            return None
        return redirect("work:membership_expiry", org_slug=self.organization.slug)

    def handle_guest_restriction(self, request):
        """
        Zentrale Gate-Stelle für Gäste.

        Returns None, wenn der Zugriff weiterlaufen darf, sonst eine
        Redirect-Response auf die Gast-Übersicht ("Freigegebene Dokumente").
        """
        if not self.membership or not getattr(self.membership, "is_guest", False):
            return None
        if self.guest_allowed:
            return None
        return redirect("work:guest_documents", org_slug=self.organization.slug)

    @staticmethod
    def _nicht_erreichbar(request, org_slug) -> NoReturn:
        """
        Organisation gesperrt oder unbekannt: Hinweis „Demozeit abgelaufen“ (Issue #1406), wenn sie eine abgelaufene
        Demo ist und die Person sonst keinen Zugang mehr hat, sonst 404.
        """
        from apps.tenants import demo
        from apps.tenants.models import Organization

        organization = Organization.objects.filter(slug=org_slug).first()
        if (
            organization is not None
            and demo.ist_abgelaufen(organization)
            and demo.abgelaufene_demo_fuer(request.user) is not None
        ):
            raise DemoAbgelaufenError
        raise Http404("Organisation nicht gefunden")

    def setup_organization_context(self, request, **kwargs):
        """
        Set up organization and membership context.

        Returns True if context was set up successfully.
        Raises Http404 or PermissionDenied on failure.
        """
        # Import here to avoid circular imports
        from apps.tenants.models import Membership, Organization

        # Get organization slug from URL
        org_slug = kwargs.get("org_slug")
        if not org_slug:
            raise Http404("Keine Organisation angegeben")

        # Die OrganizationMiddleware hat Organisation, Mitgliedschaft, Rollen und Rechte für diese Adresse schon
        # geladen. Nur ohne sie (RequestFactory, Organisation gesperrt) wird hier abgefragt.
        geladen = getattr(request, "organization", None)
        if geladen is not None and geladen.slug == org_slug:
            self.organization = geladen
        else:
            try:
                self.organization = Organization.objects.get(slug=org_slug, is_active=True)
            except Organization.DoesNotExist:
                self._nicht_erreichbar(request, org_slug)
        # Demo-Organisation (Issue #1406): Ende erreicht, der Zeitplan sperrt erst zur nächsten vollen Stunde
        from apps.tenants import demo

        if demo.ist_abgelaufen(self.organization):
            self._nicht_erreichbar(request, org_slug)

        # Get membership for current user
        mitglied = getattr(request, "membership", None)
        if (
            mitglied is not None
            and mitglied.is_active
            and mitglied.organization_id == self.organization.pk
            and mitglied.user_id == request.user.pk
        ):
            self.membership = mitglied
            return True
        try:
            self.membership = (
                Membership.objects.select_related("organization")
                .prefetch_related("roles__permissions", "individual_permissions", "denied_permissions")
                .get(user=request.user, organization=self.organization, is_active=True)
            )
        except Membership.DoesNotExist:
            # Auslauf „Nur Lesen“ (Issue #1237): Zugang nur zur Auslauf-Seite (handle_expiry_restriction)
            self.membership = (
                Membership.objects.select_related("organization")
                .filter(
                    user=request.user,
                    organization=self.organization,
                    is_active=False,
                    is_guest=False,
                    deletion_scheduled_at__isnull=False,
                )
                .first()
            )
            if self.membership is None:
                raise PermissionDenied("Kein Zugang zu dieser Organisation") from None

        # Set on request for easy access (eine Mitgliedschaft im Auslauf gilt dort weiter als keine)
        request.organization = self.organization
        request.membership = self.membership if self.membership.is_active else None

        return True

    def dispatch(self, request, *args, **kwargs):
        """Set up organization context before view processing."""
        # IMPORTANT: First check if user is authenticated
        # If not, redirect to login (handled by LoginRequiredMixin)
        if not request.user.is_authenticated:
            return self.handle_no_permission()

        # Set up organization context
        try:
            self.setup_organization_context(request, **kwargs)
        except DemoAbgelaufenError:
            return redirect("accounts:demo_abgelaufen")

        # Auslauf: nur die Auslauf-Seite
        expiry_response = self.handle_expiry_restriction(request)
        if expiry_response is not None:
            return expiry_response

        # Gäste: nur explizit freigegebene Views
        guest_response = self.handle_guest_restriction(request)
        if guest_response is not None:
            return guest_response

        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        """Add organization context to templates."""
        context = super().get_context_data(**kwargs)
        context["organization"] = self.organization
        context["membership"] = self.membership
        context["org_slug"] = self.organization.slug
        # Org-Switcher: alle aktiven Mitgliedschaften/Gastzugänge des Nutzers.
        # Ein Nutzer kann gleichzeitig Mitglied und/oder Gast in mehreren
        # Organisationen sein (Membership ist (user, organization)-spezifisch).
        context["user_organizations"] = (
            self.request.user.memberships.filter(is_active=True, organization__is_active=True)
            .select_related("organization")
            .order_by("organization__name")
        )
        return context

    def get_queryset(self):
        """Filter queryset by organization if applicable."""
        qs = super().get_queryset()
        if hasattr(qs.model, "organization"):
            return qs.filter(organization=self.organization)
        return qs


class PermissionRequiredMixin(OrganizationMixin):
    """
    Mixin that checks for specific permissions.

    Usage:
        class MyView(PermissionRequiredMixin, TemplateView):
            permission_required = "motions.create"
            # or
            permission_required = ["motions.create", "motions.edit"]

        # For any-of semantics:
        class MyView(PermissionRequiredMixin, TemplateView):
            permission_required = ["motions.edit", "motions.edit_all"]
            permission_require_all = False
    """

    permission_required: str | list[str] | None = None
    permission_require_all: bool = True  # Require all permissions by default

    def dispatch(self, request, *args, **kwargs):
        """Check permissions before view processing."""
        # IMPORTANT: First check if user is authenticated
        # If not, redirect to login (handled by LoginRequiredMixin)
        if not request.user.is_authenticated:
            return self.handle_no_permission()

        # Set up organization context (reuses parent's method)
        try:
            self.setup_organization_context(request, **kwargs)
        except DemoAbgelaufenError:
            return redirect("accounts:demo_abgelaufen")

        # Auslauf „Nur Lesen“: nur die Auslauf-Seite, dort ohne Rechteprüfung (Issue #1237)
        expiry_response = self.handle_expiry_restriction(request)
        if expiry_response is not None:
            return expiry_response
        if not self.membership.is_active:
            return LoginRequiredMixin.dispatch(self, request, *args, **kwargs)

        # Gäste: nur explizit freigegebene Views (zentrale Gate-Stelle).
        # Auf freigegebenen Views wird die reguläre Berechtigungsprüfung
        # übersprungen — Gäste haben KEINE Berechtigungen; der Zugriff wird
        # dort ausschließlich share-basiert in der View/im Modell geprüft.
        if self.membership and getattr(self.membership, "is_guest", False):
            guest_response = self.handle_guest_restriction(request)
            if guest_response is not None:
                return guest_response
        elif self.permission_required:
            # SECURITY: Check permissions BEFORE processing the view
            self.check_permissions()

        # Now process the actual view via parent's dispatch chain
        return LoginRequiredMixin.dispatch(self, request, *args, **kwargs)

    def check_permissions(self):
        """Verify the user has required permissions."""
        from django.conf import settings

        if not self.membership:
            raise PermissionDenied("Nicht authentifiziert")

        checker = PermissionChecker(self.membership)

        # Normalize to list
        permissions = self.permission_required
        if isinstance(permissions, str):
            permissions = [permissions]

        # Debug logging only in DEBUG mode
        if settings.DEBUG:
            import logging

            logger = logging.getLogger("apps.common.mixins")
            logger.info(f"[PermCheck] User: {self.membership.user.email}")
            logger.info(f"[PermCheck] Roles: {list(self.membership.roles.values_list('name', flat=True))}")
            logger.info(f"[PermCheck] Checking: {permissions}")
            logger.info(f"[PermCheck] is_admin: {checker.is_admin()}")

            # Check each permission individually for debugging
            for perm in permissions:
                has_perm = checker.has_permission(perm)
                logger.info(f"[PermCheck]   {perm}: {has_perm}")

        # Check permissions
        if self.permission_require_all:
            if not checker.has_all_permissions(permissions):
                if settings.DEBUG:
                    logger.warning("[PermCheck] DENIED - missing required permissions")
                raise PermissionDenied("Fehlende Berechtigung")
        else:
            if not checker.has_any_permission(permissions):
                if settings.DEBUG:
                    logger.warning("[PermCheck] DENIED - no matching permissions")
                raise PermissionDenied("Fehlende Berechtigung")

        if settings.DEBUG:
            logger.info("[PermCheck] GRANTED")

    def has_permission(self, permission: str) -> bool:
        """
        Check if current user has a permission.

        Useful in templates: {% if view.has_permission "motions.create" %}
        """
        if not self.membership:
            return False
        return PermissionChecker(self.membership).has_permission(permission)


class HtmxHttpRequest(HttpRequest):
    """Anfrage mit ``request.htmx`` aus der django-htmx-Middleware (Typangabe für mypy)."""

    htmx: HtmxDetails


class HTMXMixin:
    """HTMX-Erkennung für klassenbasierte Views über django-htmx (``request.htmx``)."""

    request: HttpRequest

    @property
    def is_htmx(self) -> bool:
        """Anfrage kommt von htmx (Header ``HX-Request: true``)."""
        return bool(cast(HtmxHttpRequest, self.request).htmx)


class WorkViewMixin(HTMXMixin, PermissionRequiredMixin):
    """
    Combined mixin for Work module views.

    Combines:
    - Login required
    - Organization context
    - Permission checking
    - HTMX support
    """

    pass
