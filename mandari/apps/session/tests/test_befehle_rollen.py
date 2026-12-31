# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rollen als Befehle (Issue #1589, ``apps/session/befehle/rollen.py``).

Die Oberfläche prüfen ``test_rechte_pruefstellen.py``, ``test_rechte_katalog.py`` und
``test_neues_design_teil2b_einstellungen_1.py``; sie rufen jetzt dieselben Befehle auf. Hier steht der Weg über die
gemeinsame Schnittstelle: Anlegen, Ändern, Löschen, keine Rechteausweitung (auch nicht über eine Anwendung), der
letzte Administrator-Zugang, Zuweisungen und das Prüfprotokoll mit erteilten und entzogenen Rechten.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts.models import User
from apps.common.feldverschluesselung import pks_wo
from apps.common.tests.factories import UserFactory
from apps.session import befehle
from apps.session.befehle import rollen as r
from apps.session.models import SessionAuditLog, SessionRole, SessionTenant, SessionUser
from apps.session.rechte import katalog
from hub.commands import get_dispatcher

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


def konto(tenant: SessionTenant, **rechte: bool) -> tuple[User, SessionRole]:
    user = cast(User, UserFactory())  # type: ignore[no-untyped-call]
    session_user = SessionUser.objects.create(user=user, tenant=tenant, is_active=True)
    rolle = SessionRole.objects.create(tenant=tenant, name=f"Rolle {uuid.uuid4().hex[:8]}", **rechte)
    session_user.roles.add(rolle)
    return user, rolle


def api(user: User, tenant: SessionTenant, befehl: str, inhalt: dict[str, Any]) -> Any:
    client = Client()
    client.force_login(user)
    return client.post(
        f"/api/mandari/v1/session/{tenant.slug}/befehle/{befehl}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )


@pytest.mark.parametrize(
    ("name", "fachfunktion"), [(r.ANLEGEN, r.anlegen), (r.AENDERN, r.aendern), (r.LOESCHEN, r.loeschen)]
)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: Any) -> None:
    assert get_dispatcher().handlers[(name, 1)].__wrapped__ is fachfunktion  # type: ignore[attr-defined]
    assert get_dispatcher().exposure(name, 1) == befehle.FREIGABE


def test_anlegen_aendern_loeschen_mit_pruefprotokoll(tenant: SessionTenant) -> None:
    admin, _ = konto(tenant, is_admin=True)

    antwort = api(
        admin, tenant, r.ANLEGEN, {"name": "Sitzungsdienst", "permissions": ["view_meetings", "edit_meetings"]}
    )
    assert antwort.status_code == 201, antwort.content
    rolle = SessionRole.objects.get(pk=antwort.json()["reference"])
    assert rolle.can_view_meetings and rolle.can_edit_meetings and not rolle.can_manage_users

    antwort = api(admin, tenant, r.AENDERN, {"role": str(rolle.pk), "permissions": ["view_meetings"]})
    assert antwort.status_code == 201, antwort.content
    rolle.refresh_from_db()
    assert rolle.can_view_meetings and not rolle.can_edit_meetings and rolle.name == "Sitzungsdienst"
    eintrag = SessionAuditLog.objects.filter(tenant=tenant, action="permissions_changed").latest("created_at")
    # Das Sammelrecht entzieht alle Einzelrechte, die daraus folgen (Issue #775)
    assert set(eintrag.changes["entzogen"]) == katalog.rechte_aus_haekchen(["edit_meetings"])

    doppelt = api(admin, tenant, r.ANLEGEN, {"name": "Sitzungsdienst"})
    assert doppelt.status_code == 422 and doppelt.json()["detail"] == "Eine Rolle „Sitzungsdienst“ existiert bereits."
    unbekannt = api(admin, tenant, r.ANLEGEN, {"name": "X", "permissions": ["alles_duerfen"]})
    assert unbekannt.status_code == 422 and unbekannt.json()["type"].endswith("/unzulaessig")

    assert api(admin, tenant, r.LOESCHEN, {"role": str(rolle.pk)}).status_code == 201
    assert not SessionRole.objects.filter(pk=rolle.pk).exists()


def test_keine_rechteausweitung_ohne_administrator(tenant: SessionTenant) -> None:
    # Benutzerverwaltung ohne Sitzungsrechte und ohne Administrator-Vollmacht
    verwaltung, _ = konto(tenant, can_manage_users=True)

    admin_rolle = api(verwaltung, tenant, r.ANLEGEN, {"name": "Neu", "is_admin": True})
    assert admin_rolle.status_code == 403 and admin_rolle.json()["detail"] == r.NUR_ADMIN
    fremdes_recht = api(verwaltung, tenant, r.ANLEGEN, {"name": "Neu", "permissions": ["edit_meetings"]})
    assert fremdes_recht.status_code == 403
    assert "Diese Rechte vergibt oder entzieht nur, wer sie selbst hat" in fremdes_recht.json()["detail"]
    eigenes_recht = api(verwaltung, tenant, r.ANLEGEN, {"name": "Neu", "permissions": ["manage_users"]})
    assert eigenes_recht.status_code == 201, eigenes_recht.content
    assert set(SessionRole.objects.filter(tenant=tenant).values_list("name", flat=True)) >= {"Neu"}
    assert not SessionRole.objects.filter(
        pk__in=pks_wo(SessionRole.objects.filter(tenant=tenant, can_edit_meetings=True), "name", lambda w: w == ("Neu"))
    ).exists()


def test_letzter_administrator_zugang(tenant: SessionTenant) -> None:
    admin, admin_rolle = konto(tenant, is_admin=True)

    entmachten = api(admin, tenant, r.AENDERN, {"role": str(admin_rolle.pk), "is_admin": False})
    assert entmachten.status_code == 409 and entmachten.json()["detail"] == r.LETZTE_ADMIN_ENTMACHTEN
    loeschen = api(admin, tenant, r.LOESCHEN, {"role": str(admin_rolle.pk)})
    assert loeschen.status_code == 409 and loeschen.json()["detail"] == r.LETZTE_ADMIN_LOESCHEN
    admin_rolle.refresh_from_db()
    assert admin_rolle.is_admin


def test_zugewiesene_rolle_bleibt(tenant: SessionTenant) -> None:
    admin, _ = konto(tenant, is_admin=True)
    _, zugewiesen = konto(tenant, can_view_meetings=True)

    antwort = api(admin, tenant, r.LOESCHEN, {"role": str(zugewiesen.pk)})
    assert antwort.status_code == 409 and antwort.json()["type"].endswith("/rolle-zugewiesen")
    assert SessionRole.objects.filter(pk=zugewiesen.pk).exists()


def test_nur_mit_recht_und_im_eigenen_mandanten(tenant: SessionTenant) -> None:
    leser, rolle = konto(tenant, can_view_meetings=True)
    assert api(leser, tenant, r.AENDERN, {"role": str(rolle.pk), "is_admin": True}).status_code == 403

    fremd = SessionTenant.objects.create(name="Fremd", slug="fremd")
    fremder_admin, _ = konto(fremd, is_admin=True)
    assert api(fremder_admin, fremd, r.LOESCHEN, {"role": str(rolle.pk)}).status_code == 404
    rolle.refresh_from_db()
    assert not rolle.is_admin
