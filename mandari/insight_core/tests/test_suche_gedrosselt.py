"""
Suche ohne Anmeldung über verschlüsselte Inhalte (#1695): Sie entschlüsselt im Speicher (gemessen rund 0,1 ms je
Beschluss, bei 10.000 Beschlüssen rund 1 s je Suche) und ist deshalb je IP-Adresse gedrosselt.
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.session.models import SessionAgendaItem, SessionMeeting, SessionOrganization, SessionTenant
from insight_core import throttle
from insight_core.models import OParlBody, OParlSource

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _grenze(settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    settings.INSIGHT_SEARCH_PER_IP_MINUTE = 1
    # Festes Zeitfenster: Alle Anfragen eines Tests zählen in derselben Minute, auch über eine Minutengrenze hinweg
    monkeypatch.setattr(throttle, "time", SimpleNamespace(time=lambda: 1_800_000_000.0))


@pytest.fixture
def kommune() -> OParlBody:
    tenant = SessionTenant.objects.create(
        name="Bezirk Nord",
        slug="nord-suche",
        insight_publish=True,
        implementation_publish=True,
        oparl_public_since=timezone.now(),
    )
    source = OParlSource.objects.get(sync_config__session_tenant="nord-suche")
    body = OParlBody.objects.create(
        external_id=f"{source.url}body/", source=source, name="Bezirk Nord", slug="nord-suche"
    )
    tenant.oparl_body = body
    tenant.save(update_fields=["oparl_body"])
    rat = SessionOrganization.objects.create(tenant=tenant, name="Rat", organization_type="council")
    sitzung = SessionMeeting.objects.create(
        tenant=tenant, organization=rat, name="Rat", start=timezone.now() - timedelta(days=1), is_public=True
    )
    SessionAgendaItem.objects.create(
        meeting=sitzung,
        number="1",
        name="Radweg an der Hauptstraße",
        resolution_number="B-17",
        vote_result="approved",
        implementation_public=True,
    )
    return body


def _suchen(client: Client, suchtext: str) -> Any:
    return client.get(reverse("insight_core:insight:decision_tracking"), {"q": suchtext})


def _aktiv(body: OParlBody) -> Client:
    client = Client()
    session = client.session
    session["active_body_id"] = str(body.pk)
    session.save()
    return client


def test_beschlusssuche_gedrosselt_nur_noch_nach_nummer(kommune: OParlBody) -> None:
    client = _aktiv(kommune)

    erste = _suchen(client, "radweg")
    assert [item.name for item in erste.context["items"]] == ["Radweg an der Hauptstraße"]
    assert not erste.context["suche_gedrosselt"]

    zweite = _suchen(client, "radweg")
    assert zweite.context["suche_gedrosselt"] and list(zweite.context["items"]) == []
    assert "Viele Suchen in kurzer Zeit" in zweite.content.decode()

    nummer = _suchen(client, "B-17")
    assert [item.name for item in nummer.context["items"]] == ["Radweg an der Hauptstraße"]


def test_andere_adresse_hat_eigene_grenze(kommune: OParlBody) -> None:
    _suchen(_aktiv(kommune), "radweg")
    _suchen(_aktiv(kommune), "radweg")  # gleiche Adresse, jetzt gedrosselt

    andere = _aktiv(kommune).get(
        reverse("insight_core:insight:decision_tracking"), {"q": "radweg"}, REMOTE_ADDR="198.51.100.9"
    )
    assert not andere.context["suche_gedrosselt"]
    assert len(andere.context["items"]) == 1


def test_ohne_suchtext_nicht_gezaehlt(kommune: OParlBody) -> None:
    client = _aktiv(kommune)
    for _ in range(3):
        assert not client.get(reverse("insight_core:insight:decision_tracking")).context["suche_gedrosselt"]
    assert not _suchen(client, "radweg").context["suche_gedrosselt"]


def test_protokollsuche_gedrosselt() -> None:
    quelle = OParlSource.objects.create(name="Test-RIS", url="https://ris.example.org/system")
    body = OParlBody.objects.create(
        external_id="https://ris.example.org/body/1", source=quelle, name="Stadt Test", slug="stadt-test"
    )
    adresse = reverse("insight_core:public_protocols", kwargs={"body_slug": body.slug})
    client = Client()

    assert not client.get(adresse, {"q": "haushalt"}).context.get("suche_gedrosselt")
    gedrosselt = client.get(adresse, {"q": "haushalt"})
    assert gedrosselt.context["suche_gedrosselt"]
    assert "Viele Suchen in kurzer Zeit" in gedrosselt.content.decode()
