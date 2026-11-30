# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Provisioning-API für das Billing-/Kundenportal (SaaS-Betrieb).

Erlaubt einem externen, vertrauenswürdigen System (Billing-Portal) das
Anlegen und Verwalten von Organisationen. Authentifizierung über einen
statischen API-Key (Env PROVISIONING_API_KEY, Header
"Authorization: Bearer <key>"). Ohne gesetzten Key ist die API deaktiviert
(alle Requests -> 404), damit Community-Installationen keine offene
Angriffsfläche haben.
"""

import hmac
import json
import logging
import os
import re

from django.db import transaction
from django.http import Http404, JsonResponse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from apps.tenants import schreiben
from apps.tenants.models import Organization

from .services import (
    create_organization_with_admin_invitation,
    find_system_inviter,
    invitation_accept_url,
    send_admin_invitation,
)

logger = logging.getLogger(__name__)

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,39}$")


def _configured_key() -> str:
    return os.environ.get("PROVISIONING_API_KEY", "")


def _check_auth(request) -> bool:
    """Konstantzeit-Vergleich des Bearer-Tokens."""
    key = _configured_key()
    if not key:
        return False
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return False
    return hmac.compare_digest(header[7:], key)


class ProvisioningView(View):
    """Basisklasse: API-Key-Pflicht, JSON-Parsing, 404 wenn deaktiviert."""

    @method_decorator(csrf_exempt)
    def dispatch(self, request, *args, **kwargs):
        if not _configured_key():
            # API nicht konfiguriert -> nach außen unsichtbar
            raise Http404
        if not _check_auth(request):
            return JsonResponse({"error": "unauthorized"}, status=401)
        return super().dispatch(request, *args, **kwargs)

    def json_body(self, request) -> dict:
        try:
            return json.loads(request.body.decode("utf-8") or "{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return {}


def _org_payload(org: Organization) -> dict:
    return {
        "slug": org.slug,
        "name": org.name,
        "is_active": org.is_active,
        "plan": org.plan,
        "member_limit": org.member_limit,
        "billing_reference": org.billing_reference,
        # member_count zählt nur reguläre Mitglieder (Gäste separat)
        "member_count": org.get_active_member_count(),
        # Gast-Zugänge: Limit (Standard 25, Addon-erweiterbar) + Belegung
        "guest_limit": org.guest_limit,
        "guest_count": org.get_active_guest_count(),
        "work_url": f"/work/{org.slug}/",
        # Alle verknüpften Kommunen (primärer FK + M2M)
        "bodies": [
            {"slug": body.slug, "name": body.get_display_name()} for body in org.get_all_bodies().order_by("name")
        ],
        # Parteizugehörigkeit (primäre Parteigruppe + M2M)
        "parties": [party.name for party in org.get_all_parties().order_by("name")],
    }


class OrganizationCollectionView(ProvisioningView):
    """
    GET  /api/provisioning/organizations/ — Organisationen auflisten
    POST /api/provisioning/organizations/ — Organisation anlegen
    """

    def get(self, request):
        """Liste aller Organisationen (für Bestandskunden-Import ins Portal)."""
        orgs = []
        for org in Organization.objects.all().order_by("name"):
            payload = _org_payload(org)
            owner = org.owner
            if owner is None:
                # Fallback: ältestes aktives Admin-Mitglied
                admin_membership = (
                    org.memberships.filter(is_active=True, roles__is_admin=True)
                    .select_related("user")
                    .order_by("joined_at")
                    .first()
                )
                owner = admin_membership.user if admin_membership else None
            payload["owner_email"] = owner.email if owner else None
            payload["created_at"] = org.created_at.isoformat()
            orgs.append(payload)
        return JsonResponse({"organizations": orgs, "count": len(orgs)})

    def post(self, request):
        data = self.json_body(request)
        name = (data.get("name") or "").strip()
        slug = (data.get("slug") or "").strip().lower()
        admin_email = (data.get("admin_email") or "").strip().lower()
        plan = (data.get("plan") or "hosted").strip()
        billing_reference = (data.get("billing_reference") or "").strip()
        member_limit = data.get("member_limit")
        guest_limit = data.get("guest_limit")

        errors = {}
        if not name:
            errors["name"] = "erforderlich"
        if not SLUG_RE.match(slug):
            errors["slug"] = "3-40 Zeichen, nur a-z, 0-9 und Bindestrich"
        if not admin_email or "@" not in admin_email:
            errors["admin_email"] = "gültige E-Mail erforderlich"
        if member_limit is not None and (not isinstance(member_limit, int) or member_limit < 1):
            errors["member_limit"] = "positive Zahl oder null"
        if guest_limit is not None and (not isinstance(guest_limit, int) or guest_limit < 0):
            errors["guest_limit"] = "Zahl >= 0 oder weglassen (Standard 25)"
        if errors:
            return JsonResponse({"error": "validation", "fields": errors}, status=400)

        if Organization.objects.filter(slug=slug).exists():
            return JsonResponse({"error": "slug_taken"}, status=409)

        system_user = find_system_inviter()
        if system_user is None:
            logger.error("[Provisioning] Kein Superuser als Einladungs-Absender vorhanden")
            return JsonResponse({"error": "no_system_user"}, status=500)

        with transaction.atomic():
            org_kwargs = {
                "name": name,
                "slug": slug,
                "plan": plan,
                "billing_reference": billing_reference,
                "member_limit": member_limit,
                "is_active": True,
            }
            if guest_limit is not None:
                org_kwargs["guest_limit"] = guest_limit
            # Gemeinsamer Weg mit v2 (services.py): Organisation, Standard-Rollen, Admin-Einladung
            org, invitation = create_organization_with_admin_invitation(
                admin_email=admin_email, inviter=system_user, **org_kwargs
            )

        accept_url = invitation_accept_url(invitation)
        invitation_sent = send_admin_invitation(org, invitation, accept_url)

        logger.info(f"[Provisioning] Organisation '{slug}' angelegt (Plan {plan}) für {admin_email}")
        payload = _org_payload(org)
        payload["invitation_sent"] = invitation_sent
        return JsonResponse(payload, status=201)


class OrganizationDetailView(ProvisioningView):
    """GET/PATCH /api/provisioning/organizations/<slug>/"""

    def get_org(self, slug: str) -> Organization | None:
        return Organization.objects.filter(slug=slug).first()

    def get(self, request, slug):
        org = self.get_org(slug)
        if org is None:
            return JsonResponse({"error": "not_found"}, status=404)
        return JsonResponse(_org_payload(org))

    def patch(self, request, slug):
        org = self.get_org(slug)
        if org is None:
            return JsonResponse({"error": "not_found"}, status=404)

        geaendert = schreiben.vertragsangaben_aendern(org, self.json_body(request))
        if not geaendert:
            return JsonResponse({"error": "no_valid_fields"}, status=400)
        logger.info(f"[Provisioning] Organisation '{slug}' aktualisiert: {geaendert}")
        return JsonResponse(_org_payload(org))
