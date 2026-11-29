# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Hilfen für die Tests der Befehle von Session (Issue #1589): Konten mit Rechten, Formular der Oberfläche und Aufruf über
die gemeinsame Schnittstelle, dazu die gemeinsamen Ablehnungen jedes Befehls (Recht fehlt, fremder Mandant, Inhalt
gegen den Vertrag).
"""

from __future__ import annotations

import copy
import json
import uuid
from typing import Any, cast

from django.contrib.messages import get_messages
from django.test import Client

from apps.accounts.models import User
from apps.common.tests.factories import UserFactory
from apps.session import befehle
from apps.session.models import SessionRole, SessionTenant, SessionUser
from hub.commands import get_dispatcher


def konto(tenant: SessionTenant, **rechte: bool) -> tuple[User, SessionUser]:
    """Anmeldung mit einem Zugang zum Mandanten und einer Rolle mit den genannten Rechten."""
    user = cast(User, UserFactory())  # type: ignore[no-untyped-call]
    session_user = SessionUser.objects.create(user=user, tenant=tenant, is_active=True)
    rolle = SessionRole.objects.create(tenant=tenant, name=f"Rolle {uuid.uuid4().hex[:8]}", **rechte)
    session_user.roles.add(rolle)
    return user, session_user


def angemeldet(user: User) -> Client:
    client = Client()
    client.force_login(user)
    return client


def formular(user: User, url: str, daten: dict[str, Any] | None = None, **extra: Any) -> tuple[Any, list[str]]:
    """Formular der Oberfläche abschicken; je Aufruf eigene Sitzung, die Meldungen sind die dieser Anfrage."""
    antwort = angemeldet(user).post(url, daten or {}, **extra)
    return antwort, [str(meldung) for meldung in get_messages(antwort.wsgi_request)]


def api(user: User, tenant: SessionTenant | str, befehl: str, inhalt: dict[str, Any]) -> Any:
    """Befehl über die gemeinsame Schnittstelle mit der Browser-Sitzung."""
    slug = tenant if isinstance(tenant, str) else tenant.slug
    return angemeldet(user).post(
        f"/api/mandari/v1/session/{slug}/befehle/{befehl}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )


def beispiel(befehl: str) -> dict[str, Any]:
    """Erstes Beispiel aus dem Vertrag des Befehls."""
    return copy.deepcopy(dict(get_dispatcher().registry.latest(befehl).examples[0]))


def pruefe_freigabe(befehl: str, fachfunktion: Any) -> None:
    """Oberfläche und Schnittstelle rufen denselben registrierten Handler: die Fachfunktion hinter ``@befehl``."""
    assert get_dispatcher().handlers[(befehl, 1)].__wrapped__ is fachfunktion  # type: ignore[attr-defined]
    assert get_dispatcher().exposure(befehl, 1) == befehle.FREIGABE


def pruefe_ablehnungen(tenant: SessionTenant, fremd: SessionTenant, befehl: str, **volle_rechte: bool) -> None:
    """
    Ablehnungen, die für jeden Befehl gelten: ohne Recht 403, mit Zugang nur zu einem anderen Mandanten 403, Inhalt
    gegen den Vertrag 422, unbekannter Mandant 404.
    """
    inhalt = beispiel(befehl)
    ohne, _ = konto(tenant, can_view_meetings=False, can_view_papers=False)
    antwort = api(ohne, tenant, befehl, inhalt)
    assert antwort.status_code == 403, (befehl, antwort.content)
    assert antwort.json()["detail"] == befehle.KEIN_RECHT

    anderswo, _ = konto(fremd, **volle_rechte)
    antwort = api(anderswo, tenant, befehl, inhalt)
    assert antwort.status_code == 403, (befehl, antwort.content)
    assert antwort.json()["detail"] == befehle.KEIN_ZUGANG

    berechtigt, _ = konto(tenant, **volle_rechte)
    antwort = api(berechtigt, tenant, befehl, {**inhalt, "unbekannt": 1})
    assert antwort.status_code == 422, (befehl, antwort.content)
    assert antwort.json()["type"].endswith("/validierung")

    antwort = api(berechtigt, "nirgendwo", befehl, inhalt)
    assert antwort.status_code == 404, (befehl, antwort.content)
