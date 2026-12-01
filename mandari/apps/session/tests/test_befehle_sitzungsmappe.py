# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungsmappe anfordern als Befehl (Issue #1589, ``apps/session/befehle/sitzungsmappe.py``).

Beide Wege: der Knopf der Sitzungsseite (mit und ohne HTMX) und die gemeinsame Schnittstelle. Dazu die Ablehnungen:
Recht fehlt, fremder Mandant, Vertrag, nicht abrufbare Fassung, nichtöffentliche Sitzung ohne NÖ-Recht. Erzeugt wird
im Hintergrund; das prüft ``test_sitzungsmappe.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.session.befehle import sitzungsmappe as sm
from apps.session.models import SessionMeeting, SessionMeetingPackage, SessionOrganization, SessionTenant

from .befehle_hilfen import angemeldet, api, formular, konto, pruefe_ablehnungen, pruefe_freigabe

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


@pytest.fixture
def fremd() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Fremdstadt", slug="fremdstadt")


def sitzung(tenant: SessionTenant, **felder: Any) -> SessionMeeting:
    rat = SessionOrganization.objects.create(tenant=tenant, name="Rat", organization_type="council")
    start = timezone.now() + timedelta(days=7)
    return SessionMeeting.objects.create(tenant=tenant, name="Ratssitzung", organization=rat, start=start, **felder)


def test_handler_ist_die_fachfunktion_und_freigegeben() -> None:
    pruefe_freigabe(sm.ANFORDERN, sm.anfordern)


def test_ablehnungen(tenant: SessionTenant, fremd: SessionTenant) -> None:
    pruefe_ablehnungen(tenant, fremd, sm.ANFORDERN, is_admin=True)


def test_anfordern_ueber_beide_wege(tenant: SessionTenant) -> None:
    meeting = sitzung(tenant)
    user, person = konto(tenant)  # Sitzungen und Vorlagen sehen: die öffentliche Fassung
    url = f"/session/{tenant.slug}/meetings/{meeting.pk}/mappe/anfordern/"

    antwort, meldungen = formular(user, url, {"variant": "public"})
    assert antwort["Location"] == f"/session/{tenant.slug}/meetings/{meeting.pk}/"
    assert meldungen == ["Die Sitzungsmappe (Öffentliche Fassung, Fassung 1) wird im Hintergrund erstellt."]
    package = SessionMeetingPackage.objects.get(meeting=meeting)
    assert (package.variant, package.requested_by_id) == ("public", person.pk)

    _, meldungen = formular(user, url, {"variant": "public"})
    assert meldungen == ["Die Sitzungsmappe ist bereits auf dem aktuellen Stand."]
    antwort = api(user, tenant, sm.ANFORDERN, {"meeting": str(meeting.pk), "variant": "public"})
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"] == {"variant": "public", "version": 1, "created": False}

    htmx = angemeldet(user).post(url, {"variant": "public"}, headers={"HX-Request": "true"})
    assert htmx.status_code == 200


def test_nicht_abrufbare_fassung_und_noe_sitzung(tenant: SessionTenant) -> None:
    meeting = sitzung(tenant)
    user, _ = konto(tenant)
    url = f"/session/{tenant.slug}/meetings/{meeting.pk}/mappe/anfordern/"

    assert angemeldet(user).post(url, {"variant": "internal"}).status_code == 403
    assert angemeldet(user).post(url, {"variant": "kaputt"}).status_code == 403
    antwort = api(user, tenant, sm.ANFORDERN, {"meeting": str(meeting.pk), "variant": "internal"})
    assert antwort.status_code == 403 and antwort.json()["detail"] == sm.NICHT_ABRUFBAR

    SessionMeeting.objects.filter(pk=meeting.pk).update(is_public=False)
    antwort = api(user, tenant, sm.ANFORDERN, {"meeting": str(meeting.pk), "variant": "public"})
    assert antwort.status_code == 404 and antwort.json()["detail"] == sm.UNBEKANNT
    assert not SessionMeetingPackage.objects.exists()


def test_sitzung_eines_anderen_mandanten(tenant: SessionTenant, fremd: SessionTenant) -> None:
    fremde = sitzung(fremd)
    admin, _ = konto(tenant, is_admin=True)
    antwort = api(admin, tenant, sm.ANFORDERN, {"meeting": str(fremde.pk), "variant": "public"})
    assert antwort.status_code == 404
