# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Session middleware for tenant isolation and security.

Provides:
- SessionTenantMiddleware: Sets the current tenant context
- Mandantentrennung erfolgt in der Anwendung (Tenant-Filter in Views und Querysets),
  nicht per Row-Level-Security in der Datenbank
"""

from django.http import Http404
from django.utils.deprecation import MiddlewareMixin

from apps.session.audit import clear_current_request, set_current_request

#: Erste Pfadsegmente unter /session/, die kein Mandant sind. Ein Mandant darf keinen dieser Slugs tragen.
RESERVED_SLUGS = frozenset({"static", "api", "health", "invite", "leitstelle", "mandat"})


class SessionTenantMiddleware(MiddlewareMixin):
    """
    Middleware that sets the tenant context for Session requests.

    For all requests to /session/<tenant_slug>/, this middleware:
    1. Extracts the tenant slug from the URL
    2. Validates the tenant exists and is active
    3. Sets request.session_tenant for views to use

    Security:
    - Validates tenant exists before processing
    - Ensures tenant isolation at the request level
    """

    def process_request(self, request):
        """Extract and validate tenant from URL."""
        # Anmeldung über den Anmeldedienst (Issue #95): nach ihrer Höchstdauer abmelden, auf jedem Pfad. Danach gilt
        # wieder der Identitätsdienst; wer dort gesperrt ist, kommt nicht mehr hinein.
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and hasattr(request, "session"):
            from django.contrib.auth import logout

            from apps.accounts.anmeldeschritt import abgelaufen

            if abgelaufen(request.session):
                logout(request)
        # Only process /session/ URLs
        if not request.path.startswith("/session/"):
            request.session_tenant = None
            request.session_user = None
            return

        # Extract tenant slug from path
        # Format: /session/<tenant_slug>/...
        parts = request.path.strip("/").split("/")
        if len(parts) < 2:
            request.session_tenant = None
            request.session_user = None
            return

        tenant_slug = parts[1]

        # Skip for static paths like /session/static/, die tenant-unabhängige
        # Einladungs-Annahme (/session/invite/<token>/) und die mandantenübergreifende
        # Leitstellen-Übersicht (/session/leitstelle/<gruppe>/, Issue #317) und der Bereich
        # der Mandatstragenden (/session/mandat/, Issue #152)
        if tenant_slug in RESERVED_SLUGS:
            request.session_tenant = None
            request.session_user = None
            return

        # Import here to avoid circular imports
        from apps.session.models import SessionTenant, SessionUser

        # Get tenant
        try:
            tenant = SessionTenant.objects.get(slug=tenant_slug, is_active=True)
            request.session_tenant = tenant
        except SessionTenant.DoesNotExist:
            raise Http404("Mandant nicht gefunden") from None

        # Get session user if authenticated
        request.session_user = None
        if request.user.is_authenticated:
            try:
                request.session_user = (
                    SessionUser.objects.select_related("tenant")
                    .prefetch_related("roles")
                    .get(
                        user=request.user,
                        tenant=tenant,
                        is_active=True,
                    )
                )
                # Update last access
                from django.utils import timezone

                SessionUser.objects.filter(pk=request.session_user.pk).update(last_access=timezone.now())
            except SessionUser.DoesNotExist:
                # User is authenticated but not a member of this tenant
                pass

        # Request für das Audit-Logging bereitstellen (Thread-Local)
        set_current_request(request)

        return

    def process_response(self, request, response):
        """Thread-Local-Request nach der Verarbeitung aufräumen."""
        clear_current_request()
        return response

    def process_exception(self, request, exception):
        """Thread-Local-Request auch bei Fehlern aufräumen."""
        clear_current_request()
        return
