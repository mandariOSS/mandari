# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Änderungen im Django-Admin von Session und die Schalter des Mandanten melden ihre Ereignisse wie die Befehle
(Änderungsfeed, Issue #1229). Bisher erschienen sie im Feed erst über den Abgleich in den Bestand und ohne
Bürgerportal-Spiegel gar nicht.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any, cast

import pytest
from django.contrib import admin
from django.core.cache import cache
from django.db.models import Max
from django.test import RequestFactory
from django.utils import timezone

from apps.common.models import IdentifierBase
from apps.common.tests.factories import UserFactory
from apps.events.models import Event
from apps.session import hub_events
from apps.session.admin import SessionMeetingAdmin, SessionOrganizationAdmin, SessionPaperAdmin
from apps.session.models import (
    SessionMeeting,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPaper,
    SessionPerson,
    SessionTenant,
)

pytestmark = pytest.mark.django_db

SITE = "https://mandari.example"


@pytest.fixture
def mandant(settings: Any) -> SessionTenant:
    cache.clear()
    settings.SITE_URL = SITE
    settings.SESSION_EVENTS = "aktiv"
    IdentifierBase.objects.update_or_create(pk=1, defaults={"url": SITE})
    return SessionTenant.objects.create(name="Bezirk Nord", slug="nord", oparl_public_since=timezone.now())


@pytest.fixture
def anfrage() -> Any:
    request = RequestFactory().post("/admin/")
    request.user = cast(Any, UserFactory)(is_staff=True, is_superuser=True)
    return request


def _start() -> int:
    return int(Event.objects.aggregate(hoechste=Max("id"))["hoechste"] or 0)


def _typen(seit: int) -> list[str]:
    return list(Event.objects.filter(id__gt=seit).order_by("id").values_list("type", flat=True))


def _sitzung(mandant: SessionTenant, rat: SessionOrganization) -> SessionMeeting:
    return SessionMeeting.objects.create(
        tenant=mandant,
        name="Ratssitzung",
        organization=rat,
        start=timezone.now() + timedelta(days=14),
        location="Rathaus",
        is_public=True,
    )


def test_sitzung_im_admin_aendern_meldet_die_aenderung(mandant: SessionTenant, anfrage: Any) -> None:
    rat = SessionOrganization.objects.create(tenant=mandant, name="Rat", short_name="Rat")
    sitzung = _sitzung(mandant, rat)
    seit = _start()

    sitzung.location = "Ratssaal"
    SessionMeetingAdmin(SessionMeeting, admin.site).save_model(anfrage, sitzung, None, True)

    assert "ris.meeting.changed" in _typen(seit)


def test_sitzung_im_admin_loeschen_meldet_die_ruecknahme(mandant: SessionTenant, anfrage: Any) -> None:
    rat = SessionOrganization.objects.create(tenant=mandant, name="Rat", short_name="Rat")
    sitzung = _sitzung(mandant, rat)
    seit = _start()

    SessionMeetingAdmin(SessionMeeting, admin.site).delete_model(anfrage, sitzung)

    typen = _typen(seit)
    assert typen, "Das Löschen im Admin meldet kein Ereignis"
    assert not SessionMeeting.objects.filter(pk=sitzung.pk).exists()


def test_sammel_loeschen_erfasst_je_mandant(mandant: SessionTenant, anfrage: Any) -> None:
    rat = SessionOrganization.objects.create(tenant=mandant, name="Rat", short_name="Rat")
    _sitzung(mandant, rat)
    _sitzung(mandant, rat)
    seit = _start()

    cast(Any, SessionMeetingAdmin(SessionMeeting, admin.site)).delete_queryset(anfrage, SessionMeeting.objects.all())

    assert not SessionMeeting.objects.exists()
    assert _typen(seit)


def test_gremium_und_vorlage_im_admin_melden_ihre_aenderung(mandant: SessionTenant, anfrage: Any) -> None:
    rat = SessionOrganization.objects.create(tenant=mandant, name="Rat", short_name="Rat")
    vorlage = SessionPaper.objects.create(tenant=mandant, name="Radwege", reference="V/1/2026", is_public=True)
    seit = _start()

    rat.name = "Rat der Stadt"
    SessionOrganizationAdmin(SessionOrganization, admin.site).save_model(anfrage, rat, None, True)
    vorlage.name = "Sichere Radwege"
    SessionPaperAdmin(SessionPaper, admin.site).save_model(anfrage, vorlage, None, True)

    typen = _typen(seit)
    assert "ris.organization.changed" in typen
    assert any(typ.startswith("ris.paper.") for typ in typen)


def test_gremium_loeschen_meldet_auch_seine_mitgliedschaften(mandant: SessionTenant, anfrage: Any) -> None:
    """Löschen nimmt die Mitgliedschaften mit (CASCADE); deren Rücknahme erscheint ebenfalls im Feed."""
    ausschuss = SessionOrganization.objects.create(tenant=mandant, name="Bauausschuss", short_name="BA")
    person = SessionPerson.objects.create(tenant=mandant, given_name="Erika", family_name="Muster")
    SessionOrganizationMembership.objects.create(organization=ausschuss, person=person)
    seit = _start()

    SessionOrganizationAdmin(SessionOrganization, admin.site).delete_model(anfrage, ausschuss)

    arten = set(Event.objects.filter(id__gt=seit).values_list("aggregate_type", flat=True))
    assert {"Organization", "Membership"} <= arten


def test_mandantenwechsel_meldet_die_ruecknahme_beim_bisherigen(mandant: SessionTenant, anfrage: Any) -> None:
    neu = SessionTenant.objects.create(name="Bezirk Süd", slug="sued", oparl_public_since=timezone.now())
    rat = SessionOrganization.objects.create(tenant=mandant, name="Rat", short_name="Rat")
    sitzung = _sitzung(mandant, rat)
    seit = _start()

    sitzung.tenant = neu
    SessionMeetingAdmin(SessionMeeting, admin.site).save_model(anfrage, sitzung, None, True)

    mandanten = set(Event.objects.filter(id__gt=seit).values_list("tenant_ref", flat=True))
    assert {f"session:{mandant.pk}", f"session:{neu.pk}"} <= mandanten


def test_ohne_erfassung_aendert_der_admin_nichts(mandant: SessionTenant, anfrage: Any, settings: Any) -> None:
    settings.SESSION_EVENTS = "aus"
    rat = SessionOrganization.objects.create(tenant=mandant, name="Rat", short_name="Rat")
    sitzung = _sitzung(mandant, rat)
    seit = _start()

    sitzung.location = "Ratssaal"
    SessionMeetingAdmin(SessionMeeting, admin.site).save_model(anfrage, sitzung, None, True)

    assert _typen(seit) == []
    sitzung.refresh_from_db()
    assert sitzung.location == "Ratssaal"


def test_schalter_umsetzungsstand_beobachtet_die_beschluesse(
    mandant: SessionTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Der Schalter gilt für alle Beschlüsse zugleich: Vor dem Umschalten beobachtet die Erfassung deren TOPs."""
    from apps.session.befehle import einstellungen

    beobachtet: list[str] = []
    echt = hub_events.track

    @contextmanager
    def track(tenant: Any) -> Iterator[Any]:
        with echt(tenant) as tracked:
            original = tracked.implementation_items

            def implementation_items() -> None:
                beobachtet.append("umsetzungsstand")
                original()

            cast(Any, tracked).implementation_items = implementation_items
            yield tracked

    monkeypatch.setattr(hub_events, "track", track)
    kontext = cast(Any, type("K", (), {}))()
    kontext.inhalt = {"publish": True}
    kontext.protokoll = lambda *args, **kwargs: None
    kontext.quittung = lambda obj, **kwargs: kwargs
    monkeypatch.setattr(einstellungen, "_mandant", lambda _kontext: mandant)

    ergebnis = einstellungen.umsetzungsstand(kontext)

    assert beobachtet == ["umsetzungsstand"]
    assert cast(Any, ergebnis) == {"status": "veroeffentlicht"}
    mandant.refresh_from_db()
    assert mandant.implementation_publish is True
