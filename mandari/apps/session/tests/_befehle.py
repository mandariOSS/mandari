# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Hilfen für die Tests der Befehle von Abstimmung, Beschluss und Niederschrift (Issue #1589).

Beide Wege laufen durch dieselbe Fachfunktion: die Oberfläche (Formular, Meldungen) und die gemeinsame Schnittstelle
``POST /api/mandari/v1/session/<mandant>/befehle/<befehl>/v1`` mit Browser-Sitzung oder Access-Token.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from django.contrib.messages import get_messages
from django.test import Client

from apps.accounts.models import TwoFactorDevice
from apps.accounts.oidc import catalog
from apps.accounts.tests import oidc_hilfen as h
from apps.accounts.tests.test_login_2fa import enable_2fa
from apps.session.models import SessionRole, SessionTenant, SessionUser
from apps.session.tests._niederschrift import client

SCOPE = catalog.SITZUNG_SCHREIBEN


def api(benutzer: SessionUser | Client, tenant: SessionTenant, befehl: str, inhalt: dict[str, Any], **kopf: str) -> Any:
    """Befehl über die Schnittstelle, mit der Browser-Sitzung der Person oder einem vorbereiteten Client."""
    browser = benutzer if isinstance(benutzer, Client) else client(benutzer)
    headers = {"Idempotency-Key": str(uuid.uuid4()), **kopf}
    return browser.post(
        f"/api/mandari/v1/session/{tenant.slug}/befehle/{befehl}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers=headers,
    )


def formular(benutzer: SessionUser, url: str, daten: dict[str, Any] | None = None) -> tuple[Any, list[str]]:
    """Formular abschicken, je Aufruf mit eigener Sitzung: Die Meldungen sind die dieser Anfrage."""
    response = client(benutzer).post(url, daten or {})
    return response, [str(meldung) for meldung in get_messages(response.wsgi_request)]


def mit_token(benutzer: SessionUser, tenant: SessionTenant, befehl: str, inhalt: dict[str, Any]) -> Any:
    """Befehl mit einem Access-Token im Namen der Person (Scope ``sitzung:schreiben``)."""
    app = h.anwendung(name=f"Ratsapp {uuid.uuid4().hex[:6]}", scopes=["openid", SCOPE])[0]
    with h.eingeschaltet():
        if not TwoFactorDevice.objects.filter(user=benutzer.user).exists():
            enable_2fa(benutzer.user)
        token = h.access_token(app, benutzer.user, scope=f"openid {SCOPE}")
        response = api(Client(), tenant, befehl, inhalt, Authorization=f"Bearer {token}")
    return response, app


def api_zugang(benutzer: SessionUser) -> SessionUser:
    """Recht „API-Zugang“ dazu (eigene Rolle)."""
    rolle = SessionRole.objects.create(
        tenant=benutzer.tenant, name=f"API {uuid.uuid4().hex[:6]}", can_access_api=True, can_view_meetings=False
    )
    benutzer.roles.add(rolle)
    return benutzer
