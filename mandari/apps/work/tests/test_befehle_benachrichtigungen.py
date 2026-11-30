# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Benachrichtigungen als gelesen markieren als Befehle (Issue #1590).

``work.notification.mark_seen`` und ``.mark_all_seen`` (``apps/work/befehle/persoenlich.py``) laufen aus der Glocke
und der Benachrichtigungsseite und über ``POST /api/mandari/v1/work/<organisation>/befehle/…``. Sie ändern nur Eigenes
der Person: Es genügt die Mitgliedschaft, auch als Gast; Benachrichtigungen anderer sind 404.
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
from apps.work import befehle
from apps.work.befehle import persoenlich
from apps.work.faction.models import FactionAuditLog
from apps.work.notifications.models import Notification, NotificationType
from apps.work.notifications.services import NotificationHub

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


def _benachrichtigung(mitglied: Any, titel: str = "Aufgabe zugewiesen") -> Notification:
    return Notification.objects.create(
        recipient=mitglied, notification_type=NotificationType.TASK_ASSIGNED, title=titel, message="Bitte prüfen"
    )


class TestOberflaeche:
    def test_eine_und_alle_als_gelesen(self, org: Any, mitglied: Any) -> None:
        erste, zweite, dritte = (_benachrichtigung(mitglied, titel) for titel in ("Eins", "Zwei", "Drei"))
        client = angemeldet(mitglied.user)
        assert NotificationHub.get_unread_count(mitglied) == 3

        eine = client.post(
            reverse("work:notification_mark_read", kwargs={"org_slug": org.slug, "notification_id": erste.pk})
        )
        assert eine.json() == {"success": True}
        erste.refresh_from_db()
        assert erste.is_read and erste.read_at is not None
        # Der gemerkte Zähler gilt nicht mehr
        assert NotificationHub.get_unread_count(mitglied) == 2

        alle = client.post(reverse("work:notifications_mark_all_read", kwargs={"org_slug": org.slug}))
        assert alle.json() == {"success": True, "count": 2}
        assert not Notification.objects.filter(recipient=mitglied, is_read=False).exists()
        # Eigenes der Person: kein Eintrag im Prüfprotokoll der Organisation
        assert not FactionAuditLog.objects.filter(object_id__in=[erste.pk, zweite.pk, dritte.pk]).exists()

    def test_fremde_benachrichtigung_wie_bisher_404(self, org: Any, mitglied: Any, make_member: Any) -> None:
        andere = make_member(org, ["dashboard.view"], email="andere@example.org")
        fremde = _benachrichtigung(andere)
        antwort = angemeldet(mitglied.user).post(
            reverse("work:notification_mark_read", kwargs={"org_slug": org.slug, "notification_id": fremde.pk})
        )
        assert antwort.status_code == 404 and antwort.json() == {"success": False, "error": "Not found"}
        fremde.refresh_from_db()
        assert not fremde.is_read


class TestSchnittstelle:
    def test_gelesen_ueber_sitzung_und_token(self, org: Any, mitglied: Any) -> None:
        erste, zweite = _benachrichtigung(mitglied), _benachrichtigung(mitglied, "Zweite")
        antwort = api(mitglied.user, org, persoenlich.GELESEN, {"notification": str(erste.pk)})
        assert antwort.status_code == 201 and antwort.json()["reference"] == str(erste.pk)
        erste.refresh_from_db()
        assert erste.is_read

        bis = timezone.now()
        spaeter = _benachrichtigung(mitglied, "Kam danach")
        Notification.objects.filter(pk=spaeter.pk).update(created_at=bis + timedelta(seconds=5))
        alle, _anwendung = mit_token(mitglied.user, org, persoenlich.ALLE_GELESEN, {"until": bis.isoformat()})
        assert alle.status_code == 201, alle.content
        assert alle.json()["data"] == {"count": 1}
        zweite.refresh_from_db()
        spaeter.refresh_from_db()
        # Was nach dem genannten Zeitpunkt kam, bleibt ungelesen
        assert zweite.is_read and not spaeter.is_read

    def test_auch_als_gast(self, org: Any, make_member: Any) -> None:
        gast = make_member(org, [], email="gast@example.org")
        gast.is_guest = True
        gast.save(update_fields=["is_guest"])
        eigene = _benachrichtigung(gast)
        antwort = api(gast.user, org, persoenlich.GELESEN, {"notification": str(eigene.pk)})
        assert antwort.status_code == 201, antwort.content


class TestAblehnungen:
    def test_fremde_benachrichtigung_404(self, org: Any, mitglied: Any, make_member: Any) -> None:
        andere = make_member(org, ["dashboard.view"], email="andere@example.org")
        fremde = _benachrichtigung(andere)
        antwort = api(mitglied.user, org, persoenlich.GELESEN, {"notification": str(fremde.pk)})
        assert antwort.status_code == 404 and antwort.json()["detail"] == persoenlich.UNBEKANNT

    def test_ohne_mitgliedschaft_403(self, org: Any, mitglied: Any, make_member: Any) -> None:
        aussen = make_member(OrganizationFactory(), ["dashboard.view"])  # type: ignore[no-untyped-call]
        antwort = api(aussen.user, org, persoenlich.ALLE_GELESEN, {"until": timezone.now().isoformat()})
        assert antwort.status_code == 403 and antwort.json()["detail"] == befehle.KEIN_ZUGANG

    def test_ungueltiger_inhalt_422(self, org: Any, mitglied: Any) -> None:
        assert api(mitglied.user, org, persoenlich.GELESEN, {"notification": "eins"}).status_code == 422
        assert api(mitglied.user, org, persoenlich.ALLE_GELESEN, {"alle": True}).status_code == 422
        assert api(mitglied.user, org, persoenlich.ALLE_GELESEN, {"until": "gestern"}).status_code == 422


@pytest.mark.parametrize(
    ("name", "fachfunktion"),
    [(persoenlich.GELESEN, persoenlich.gelesen), (persoenlich.ALLE_GELESEN, persoenlich.alle_gelesen)],
)
def test_ein_weg_je_befehl(name: str, fachfunktion: Any) -> None:
    assert ist_freigegebene_fachfunktion(name, fachfunktion)
