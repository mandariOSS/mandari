# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Hinweis zurückstellen und „Was ist neu?“ als Befehle (Issue #1590).

``work.hint.postpone`` („Später“ im Hinweisband der Startseite) und ``work.news.mark_seen`` (Seite „Was ist neu?“)
aus ``apps/work/befehle/persoenlich.py`` laufen aus der Oberfläche und über
``POST /api/mandari/v1/work/<organisation>/befehle/…``. Sie ändern nur Einstellungen der Person.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from apps.common.tests.factories import OrganizationFactory
from apps.work import befehle, neuigkeiten
from apps.work.befehle import persoenlich
from apps.work.dashboard.hinweise import ZWEI_FAKTOR_SPAETER_SCHLUESSEL, zwei_faktor_zurueckgestellt

from .befehlshilfen import angemeldet, api, ist_freigegebene_fachfunktion, mit_token

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def mitglied(org: Any, make_member: Any) -> Any:
    return make_member(org, ["dashboard.view"], email="mitglied@example.org")


class TestOberflaeche:
    def test_spaeter_stellt_die_empfehlung_zurueck(self, org: Any, mitglied: Any) -> None:
        antwort = angemeldet(mitglied.user).post(reverse("work:two_factor_hint_later", kwargs={"org_slug": org.slug}))

        assert antwort.status_code == 302 and antwort["Location"] == reverse(
            "work:dashboard", kwargs={"org_slug": org.slug}
        )
        mitglied.user.refresh_from_db()
        assert zwei_faktor_zurueckgestellt(mitglied.user)
        htmx = angemeldet(mitglied.user).post(
            reverse("work:two_factor_hint_later", kwargs={"org_slug": org.slug}), headers={"HX-Request": "true"}
        )
        assert htmx.status_code == 200 and htmx.content == b""

    def test_neuigkeiten_gelten_mit_dem_oeffnen_als_gesehen(self, org: Any, mitglied: Any) -> None:
        assert neuigkeiten.ungesehen(mitglied.user)
        seite = angemeldet(mitglied.user).get(reverse("work:neuigkeiten", kwargs={"org_slug": org.slug}))

        assert seite.status_code == 200
        mitglied.user.refresh_from_db()
        assert not neuigkeiten.ungesehen(mitglied.user)
        # Schon auf dieser Seite gilt das Neueste als gesehen
        person: Any = seite.wsgi_request.user
        assert person.settings.get(neuigkeiten.GESEHEN_SCHLUESSEL) == neuigkeiten.stand()


class TestSchnittstelle:
    def test_hinweis_und_neuigkeiten(self, org: Any, mitglied: Any) -> None:
        antwort = api(mitglied.user, org, persoenlich.HINWEIS_ZURUECKSTELLEN, {"hint": persoenlich.ZWEI_FAKTOR})
        assert antwort.status_code == 201 and antwort.json()["data"] == {"hint": persoenlich.ZWEI_FAKTOR}
        mitglied.user.refresh_from_db()
        assert ZWEI_FAKTOR_SPAETER_SCHLUESSEL in mitglied.user.settings

        juengster = neuigkeiten.juengster_tag()
        assert juengster is not None
        frueher = api(
            mitglied.user, org, persoenlich.NEUIGKEITEN_GESEHEN, {"until": (juengster - timedelta(days=1)).isoformat()}
        )
        assert frueher.status_code == 201 and frueher.json()["data"] == {"seen": False}
        mitglied.user.refresh_from_db()
        assert neuigkeiten.ungesehen(mitglied.user)

        # Zwischen Deploy und Release-Tag liegt der jüngste Eintrag in der Zukunft
        bis = {"until": max(timezone.localdate(), juengster).isoformat()}
        gesehen, _anwendung = mit_token(mitglied.user, org, persoenlich.NEUIGKEITEN_GESEHEN, bis)
        assert gesehen.status_code == 201, gesehen.content
        assert gesehen.json()["data"] == {"seen": True}
        mitglied.user.refresh_from_db()
        assert not neuigkeiten.ungesehen(mitglied.user)


class TestAblehnungen:
    def test_unbekannter_hinweis_422(self, org: Any, mitglied: Any) -> None:
        antwort = api(mitglied.user, org, persoenlich.HINWEIS_ZURUECKSTELLEN, {"hint": "newsletter"})
        assert antwort.status_code == 422
        mitglied.user.refresh_from_db()
        assert ZWEI_FAKTOR_SPAETER_SCHLUESSEL not in (mitglied.user.settings or {})

    def test_ohne_mitgliedschaft_403(self, org: Any, make_member: Any) -> None:
        aussen = make_member(OrganizationFactory(), ["dashboard.view"])  # type: ignore[no-untyped-call]
        for name, inhalt in (
            (persoenlich.HINWEIS_ZURUECKSTELLEN, {"hint": "two_factor"}),
            (persoenlich.NEUIGKEITEN_GESEHEN, {"until": "2026-11-29"}),
        ):
            antwort = api(aussen.user, org, name, inhalt)
            assert antwort.status_code == 403 and antwort.json()["detail"] == befehle.KEIN_ZUGANG


@pytest.mark.parametrize(
    ("name", "fachfunktion"),
    [
        (persoenlich.HINWEIS_ZURUECKSTELLEN, persoenlich.hinweis_zurueckstellen),
        (persoenlich.NEUIGKEITEN_GESEHEN, persoenlich.neuigkeiten_gesehen),
    ],
)
def test_ein_weg_je_befehl(name: str, fachfunktion: Any) -> None:
    assert ist_freigegebene_fachfunktion(name, fachfunktion)
