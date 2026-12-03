"""Admin-Protokoll ohne Klartext (Teil von #1695): Art und Kennung statt ``str(obj)``."""

from __future__ import annotations

import io
from typing import cast

import pytest
from django.contrib import admin
from django.contrib.admin.models import ADDITION, CHANGE, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.http import HttpRequest
from django.test import RequestFactory

from apps.accounts.models import User
from apps.common.admin_protokoll import neutrale_bezeichnung
from apps.common.tests.factories import UserFactory
from apps.tenants.models import Organization

pytestmark = pytest.mark.django_db


def _person(**felder: object) -> User:
    return cast(User, UserFactory(**felder))  # type: ignore[no-untyped-call]


def _anfrage(user: User) -> HttpRequest:
    anfrage = RequestFactory().post("/admin/")
    anfrage.user = user
    return anfrage


def test_admin_schreibt_nur_art_und_kennung(org: Organization) -> None:
    org.name = "Geheime Findungskommission"
    model_admin = admin.site._registry[Organization]
    anfrage = _anfrage(_person(is_staff=True, is_superuser=True))

    hinzu = model_admin.log_addition(anfrage, org, [{"added": {}}])
    geaendert = model_admin.log_change(anfrage, org, [{"changed": {"fields": ["Name"]}}])

    erwartet = f"{Organization._meta.verbose_name} {org.pk}"
    for eintrag in (hinzu, geaendert):
        eintrag.refresh_from_db()
        assert eintrag.object_repr == erwartet
        assert "Findungskommission" not in eintrag.object_repr
    assert (hinzu.action_flag, geaendert.action_flag) == (ADDITION, CHANGE)
    assert geaendert.get_change_message() == "Name geändert."


def test_loeschen_mehrerer_objekte_ohne_bezeichnung(org: Organization) -> None:
    zweite = Organization.objects.create(name="Zweite geheime Runde", slug="zweite-runde")
    model_admin = admin.site._registry[Organization]

    eintraege = model_admin.log_deletions(
        _anfrage(_person(is_staff=True)), Organization.objects.filter(pk__in=[org.pk, zweite.pk])
    )

    assert len(eintraege) == 2
    reprs = set(LogEntry.objects.values_list("object_repr", flat=True))
    assert reprs == {neutrale_bezeichnung(Organization, org.pk), neutrale_bezeichnung(Organization, zweite.pk)}


def test_befehl_neutralisiert_den_bestand(org: Organization) -> None:
    user = _person(is_staff=True)
    art = ContentType.objects.get_for_model(Organization)
    alt = LogEntry.objects.create(
        user=user, content_type=art, object_id=str(org.pk), object_repr=org.name, action_flag=CHANGE
    )
    ohne_art = LogEntry.objects.create(user=user, object_id="7", object_repr="Klartext ohne Art", action_flag=CHANGE)

    ausgabe = io.StringIO()
    call_command("admin_protokoll_neutralisieren", "--dry-run", stdout=ausgabe)
    assert "2 würden geändert" in ausgabe.getvalue()
    alt.refresh_from_db()
    assert alt.object_repr == org.name

    call_command("admin_protokoll_neutralisieren", stdout=io.StringIO())
    alt.refresh_from_db()
    ohne_art.refresh_from_db()
    assert alt.object_repr == neutrale_bezeichnung(Organization, org.pk)
    assert ohne_art.object_repr == "Eintrag 7"

    ausgabe = io.StringIO()
    call_command("admin_protokoll_neutralisieren", stdout=ausgabe)
    assert "0 geändert" in ausgabe.getvalue()
