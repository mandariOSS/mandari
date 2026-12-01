# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Hilfen für die Tests der Work-Befehle (Issue #1590): Aufruf über die Schnittstelle, Browser-Sitzung, Access-Token und
das Prüfprotokoll.

Ein Befehl von Work läuft auf zwei Wegen durch dieselbe Fachfunktion: aus einer View mit ``ausfuehren(request, …)``
und über ``POST /api/mandari/v1/work/<organisation>/befehle/<befehl>/v1`` mit der Browser-Sitzung oder einem
Access-Token im Namen einer Person (Scope ``work:schreiben``).
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from django.contrib.messages import get_messages
from django.test import Client

from apps.accounts.oidc import catalog
from apps.accounts.tests import oidc_hilfen as h
from apps.accounts.tests.test_login_2fa import enable_2fa
from apps.work.faction.models import FactionAuditLog
from hub.commands import get_dispatcher

SCOPE = catalog.WORK_SCHREIBEN


def angemeldet(user: Any) -> Client:
    client = Client()
    client.force_login(user)
    return client


def api(user: Any, org: Any, befehl: str, inhalt: dict[str, Any], **kopf: str) -> Any:
    """Befehl über die Schnittstelle; mit ``user`` als Browser-Sitzung, ohne für ein Access-Token im Kopf."""
    client = angemeldet(user) if user is not None else Client()
    url = f"/api/mandari/v1/work/{org.slug}/befehle/{befehl}/v1"
    headers = {"Idempotency-Key": str(uuid.uuid4()), **kopf}
    return client.post(url, data=json.dumps(inhalt), content_type="application/json", headers=headers)


def mit_token(user: Any, org: Any, befehl: str, inhalt: dict[str, Any]) -> tuple[Any, str]:
    """Befehl mit einem Access-Token im Namen der Person; liefert Antwort und ``client_id`` der Anwendung."""
    app = h.anwendung(name=f"Fraktionsapp {uuid.uuid4().hex[:6]}", scopes=["openid", SCOPE])[0]
    with h.eingeschaltet():
        enable_2fa(user)
        token = h.access_token(app, user, scope=f"openid {SCOPE}")
        antwort = api(None, org, befehl, inhalt, Authorization=f"Bearer {token}")
    return antwort, app.client_id


def meldungen(response: Any) -> list[str]:
    return [str(meldung) for meldung in get_messages(response.wsgi_request)]


def protokoll(org: Any, objekt: Any, aktion: str) -> FactionAuditLog:
    """Der eine Eintrag im Prüfprotokoll der Organisation zu Objekt und Aktion."""
    return FactionAuditLog.objects.get(organization=org, object_id=objekt.pk, action=aktion)


def ist_freigegebene_fachfunktion(name: str, fachfunktion: Any) -> bool:
    """Oberfläche und Schnittstelle rufen denselben registrierten Handler: die Fachfunktion hinter ``@befehl``."""
    from apps.work import befehle

    handler = get_dispatcher().handlers[(name, 1)]
    eingepackt = getattr(handler, "__wrapped__", None)
    return bool(eingepackt is fachfunktion and get_dispatcher().exposure(name, 1) == befehle.FREIGABE)
