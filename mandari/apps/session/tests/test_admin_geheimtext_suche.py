# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Suche der Session-Admin-Listen in verschlüsselten Feldern (#1695): Titel von Sitzungen, Vorlagen und Gremien stehen
als Geheimtext in der Datenbank; ``GeheimtextSucheMixin`` vergleicht sie nach dem Entschlüsseln im Speicher und behält
die Suche der Datenbank (Aktenzeichen, Mandant) bei.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, cast

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.common import admin_mixins
from apps.common.tests.factories import UserFactory
from apps.session.models import SessionMeeting, SessionOrganization, SessionPaper, SessionTenant

pytestmark = pytest.mark.django_db


@pytest.fixture
def welt() -> dict[str, Any]:
    tenant = SessionTenant.objects.create(name="Stadt Suchfeld", slug="suchfeld")
    rat = SessionOrganization.objects.create(tenant=tenant, name="Rat")
    bau = SessionOrganization.objects.create(tenant=tenant, name="Bauausschuss")
    start = timezone.now() + timedelta(days=7)
    return {
        "tenant": tenant,
        "haushalt": SessionMeeting.objects.create(
            tenant=tenant, name="Haushaltssitzung", organization=rat, start=start
        ),
        "bau": SessionMeeting.objects.create(tenant=tenant, name="Ortstermin", organization=bau, start=start),
        "vorlage": SessionPaper.objects.create(tenant=tenant, name="Radweg Hauptstraße", reference="V/2026/0815"),
        "andere": SessionPaper.objects.create(tenant=tenant, name="Spielplatz", reference="V/2026/0816"),
    }


@pytest.fixture
def client() -> Client:
    user = cast(Any, UserFactory)(is_staff=True, is_superuser=True)
    client = Client()
    client.force_login(user)
    return client


def _treffer(client: Client, liste: str, suche: str) -> set[Any]:
    antwort = client.get(reverse(f"admin:session_{liste}_changelist"), {"q": suche})
    assert antwort.status_code == 200
    return {obj.pk for obj in antwort.context["cl"].result_list}


def test_sitzungen_ueber_entschluesselten_titel_und_gremium(client: Client, welt: dict[str, Any]) -> None:
    assert _treffer(client, "sessionmeeting", "haushalt") == {welt["haushalt"].pk}
    assert _treffer(client, "sessionmeeting", "BAUAUSSCHUSS") == {welt["bau"].pk}
    # Die Suche der Datenbank (Mandant) bleibt
    assert _treffer(client, "sessionmeeting", "Suchfeld") == {welt["haushalt"].pk, welt["bau"].pk}
    assert _treffer(client, "sessionmeeting", "Kreistag") == set()


def test_mehrere_woerter_ueber_klartext_und_geheimtext(client: Client, welt: dict[str, Any]) -> None:
    """Wie die Suche von Django: jedes Wort in irgendeinem Feld, gleich ob Datenbank (Mandant) oder Speicher (Titel)."""
    assert _treffer(client, "sessionmeeting", "Haushalt Suchfeld") == {welt["haushalt"].pk}
    assert _treffer(client, "sessionmeeting", "ortstermin bauausschuss") == {welt["bau"].pk}
    assert _treffer(client, "sessionmeeting", '"Stadt Suchfeld" Haushalt') == {welt["haushalt"].pk}
    assert _treffer(client, "sessionmeeting", "Haushalt Bauausschuss") == set()


def test_vorlagen_ueber_betreff_und_aktenzeichen(client: Client, welt: dict[str, Any]) -> None:
    assert _treffer(client, "sessionpaper", "radweg") == {welt["vorlage"].pk}
    assert _treffer(client, "sessionpaper", "V/2026/0816") == {welt["andere"].pk}
    # Der Geheimtext selbst ist kein Treffer
    assert _treffer(client, "sessionpaper", "enc:v1") == set()


def test_obergrenze_der_gelesenen_zeilen_mit_hinweis(
    client: Client, welt: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(admin_mixins, "GEHEIMTEXT_SUCHE_ZEILEN", 1)
    antwort = client.get(reverse("admin:session_sessionpaper_changelist"), {"q": "e"})

    assert antwort.status_code == 200
    assert len(antwort.context["cl"].result_list) <= 1
    hinweise = [str(m) for m in antwort.context["messages"]]
    assert any("ersten 1 Einträgen" in hinweis for hinweis in hinweise)
