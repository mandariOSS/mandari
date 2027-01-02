# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Benachrichtigungen (Issue #951, Teilpaket 4).

Mit eingeschaltetem Schalter rendert NotificationCenterView work/notifications/neu/liste.html. Geprüft werden
Gleichstand (apps.work.tests.gleichstand), der Reiter „Ungelesen“ (filtert jetzt wirklich), Seitenwahl, Schalter und
Rückweg, Rechte und die Kopplung von „Als gelesen markieren“ über Datenattribute statt einer Abstandsklasse.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from apps.common.templatetags.zeitangaben import zeitpunkt_kurz_text
from apps.common.tests.factories import MembershipFactory, UserFactory
from apps.work.notifications.models import Notification
from apps.work.notifications.services import NotificationHub
from apps.work.notifications.views import zeitgruppen

pytestmark = pytest.mark.django_db

VORLAGE = Path(settings.BASE_DIR) / "templates" / "work" / "notifications" / "neu" / "liste.html"


@pytest.fixture
def person(org: Any, make_member: Any) -> Any:
    # Mit tasks.view: „Anzeigen“ führt in die Aufgaben; ohne das Recht fehlt der Link (#951)
    return make_member(org, ["dashboard.view", "tasks.view"], email="vera@example.org")


@pytest.fixture
def kollegin(org: Any, make_member: Any) -> Any:
    return make_member(org, ["dashboard.view"], email="mira@example.org")


def _benachrichtigung(empfaenger: Any, titel: str, gelesen: bool = False, **kwargs: Any) -> Notification:
    return Notification.objects.create(
        recipient=empfaenger,
        notification_type=kwargs.pop("typ", "task_assigned"),
        title=titel,
        message=kwargs.pop("text", "Bitte ansehen."),
        is_read=gelesen,
        **kwargs,
    )


@pytest.fixture
def bestand(org: Any, person: Any, kollegin: Any) -> list[Notification]:
    return [
        _benachrichtigung(person, "Neue Aufgabe & mehr", actor=kollegin, link=f"/work/{org.slug}/tasks/"),
        _benachrichtigung(person, "Freigabe angefragt", typ="motion_approval_req"),
        _benachrichtigung(person, "Sitzung morgen", gelesen=True, typ="meeting_reminder", link="/work/x/"),
    ]


def _url(org: Any) -> str:
    return reverse("work:notifications", kwargs={"org_slug": org.slug})


def test_liste(org: Any, person: Any, bestand: list[Notification], client_for: Any) -> None:
    client = client_for(person.user)
    html = client.get(_url(org)).content.decode()
    # „Als gelesen markieren“ hängt an einem Datenattribut statt an einer Abstandsklasse
    assert 'data-parent="[data-benachrichtigung]"' in html
    assert "2 ungelesen von 3." in html and "Neue Aufgabe &amp; mehr" in html
    assert html.count("data-ungelesen-punkt") == 4  # Punkt und Hinweis für Bildschirmleser je ungelesener
    assert "Aufgabe zugewiesen" in html and "Von " in html
    assert client.get(_url(org) + "?filter=all").status_code == 200


def test_reiter_ungelesen_zeigt_nur_ungelesene(
    org: Any, person: Any, bestand: list[Notification], client_for: Any
) -> None:
    client = client_for(person.user)
    antwort = client.get(_url(org), {"filter": "unread"})
    titel = {n.title for n in antwort.context["notifications"]}
    assert titel == {"Neue Aufgabe & mehr", "Freigabe angefragt"}
    html = antwort.content.decode()
    assert 'aria-current="page"' in html and "Sitzung morgen" not in html


class _Links(HTMLParser):
    """Links mit hx-post (Als gelesen markieren) und ihr data-after-request."""

    def __init__(self) -> None:
        super().__init__()
        self.links: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag == "a" and a.get("hx-post") and a.get("href"):
            self.links[a["href"] or ""] = a.get("data-after-request") or ""


def test_anzeigen_folgt_dem_link(org: Any, person: Any, bestand: list[Notification], client_for: Any) -> None:
    # htmx 2 unterdrückt bei hx-post an einem Link das Folgen; data-after-request="follow-href" holt es nach
    sammler = _Links()
    sammler.feed(client_for(person.user).get(_url(org)).content.decode())
    assert sammler.links == {f"/work/{org.slug}/tasks/": "follow-href", "/work/x/": "follow-href"}


def test_seitenwahl_und_leerzustand(org: Any, person: Any, client_for: Any) -> None:
    client = client_for(person.user)
    assert "Sie haben noch keine Benachrichtigungen erhalten." in client.get(_url(org)).content.decode()
    for i in range(22):
        _benachrichtigung(person, f"Nachricht {i}", gelesen=i % 2 == 0)
    erste = client.get(_url(org))
    assert erste.context["has_more"] and "Ältere Benachrichtigungen" in erste.content.decode()
    ungelesen = client.get(_url(org), {"filter": "unread"})
    assert not ungelesen.context["has_more"]  # 11 ungelesene passen auf eine Seite
    assert "?page=2&amp;filter=unread" not in ungelesen.content.decode()
    zweite = client.get(_url(org), {"page": 2})
    assert len(zweite.context["notifications"]) == 2


def test_alle_gelesen_nur_mit_ungelesenen(org: Any, person: Any, client_for: Any) -> None:
    client = client_for(person.user)
    _benachrichtigung(person, "Gelesen", gelesen=True)
    assert "Alle als gelesen markieren" not in client.get(_url(org)).content.decode()
    _benachrichtigung(person, "Neu")
    NotificationHub.invalidate_count_cache(person)  # type: ignore[no-untyped-call]  # Zahl der Ungelesenen im Cache
    assert "Alle als gelesen markieren" in client.get(_url(org)).content.decode()


def test_auch_gaeste_sehen_ihre_benachrichtigungen(org: Any, person: Any, client_for: Any) -> None:
    konto = UserFactory(email="gast@example.org")  # type: ignore[no-untyped-call]
    gast: Any = MembershipFactory(user=konto, organization=org, is_guest=True)  # type: ignore[no-untyped-call]
    for mitglied in (person, gast):
        antwort = client_for(mitglied.user).get(_url(org))
        assert antwort.status_code == 200
        assert "work/notifications/neu/liste.html" in {t.name for t in antwort.templates}


def test_vorlage_ohne_farbkreise_und_kaesten() -> None:
    text = VORLAGE.read_text(encoding="utf-8")
    assert "<c-rahmen.kopfband" in text and "<c-rahmen.reiter" in text
    assert "notification.color" not in text and "rounded-xl" not in text and ' style="' not in text
    assert 'data-parent="[data-benachrichtigung]"' in text and ".p-4" not in text


def test_zeitangabe_auf_deutsch(org: Any, person: Any, client_for: Any) -> None:
    """Ältere Einträge nennen den Zeitpunkt (#1987), nicht wie bei ``naturaltime`` „1 Tage, 4 Stunden her“ (#1789)."""
    eintrag = _benachrichtigung(person, "Älterer Eintrag")
    vorher = timezone.now() - timedelta(days=1, hours=4, minutes=5)
    Notification.objects.filter(pk=eintrag.pk).update(created_at=vorher)
    html = client_for(person.user).get(_url(org)).content.decode()
    assert zeitpunkt_kurz_text(vorher) in html
    assert "1 Tage" not in html and "Stunden her" not in html


@pytest.mark.parametrize(
    ("jetzt", "erwartet"),
    [
        # Mittwoch: Montag gehört noch zu dieser Woche
        ("2026-12-23T09:00", {"Heute": [0, 8], "Gestern": [10, 32], "Diese Woche": [40, 56], "Älter": [60, 400]}),
        # Montag: Gestern liegt in der Vorwoche, „Diese Woche“ gibt es nicht
        ("2026-12-21T09:00", {"Heute": [0, 8], "Gestern": [10, 32], "Älter": [40, 56, 60, 400]}),
    ],
)
def test_zeitgruppen(jetzt: str, erwartet: dict[str, list[int]]) -> None:
    """Je Zeitraum eine Gruppe, leere fehlen; Grenzen sind Kalendertage in Deutschland (Issue #1987)."""
    zeit = timezone.make_aware(datetime.fromisoformat(jetzt))
    alle = [Notification(title=str(h), created_at=zeit - timedelta(hours=h)) for h in (0, 8, 10, 32, 40, 56, 60, 400)]
    gruppen = zeitgruppen(alle, zeit)
    assert {g["titel"]: [int(n.title) for n in g["eintraege"]] for g in gruppen} == erwartet  # type: ignore[attr-defined]


def test_glocke_meldet_nur_ungelesene(org: Any, person: Any, bestand: list[Notification], client_for: Any) -> None:
    """Ein Eintrag mit Ziel ist ein Link, einer ohne ein Knopf; nur Ungelesene nennen die Adresse zum Melden."""
    client = client_for(person.user)
    html = client.get(reverse("work:notifications_partial", kwargs={"org_slug": org.slug})).json()["html"]
    assert html.count("data-gelesen=") == 2 and html.count("(ungelesen)") == 2
    assert html.count("<a href=") == 2 and html.count('<button type="button"') == html.count("</button>") == 1
    assert "hx-post" not in html  # htmx kennt nachgeladenen Inhalt nicht; gemeldet wurde so nie etwas
    Notification.objects.all().delete()
    leer = client.get(reverse("work:notifications_partial", kwargs={"org_slug": org.slug})).json()["html"]
    assert "Keine Benachrichtigungen" in leer


def test_hinweis_auf_push(org: Any, person: Any, client_for: Any, settings: Any) -> None:
    settings.WEB_PUSH = True
    """Unter der Glocke steht der Hinweis nur, wo die Installation Push anbietet."""
    client = client_for(person.user)
    assert 'data-testid="push-hinweis"' in client.get(_url(org)).content.decode()
    settings.WEB_PUSH = False
    assert 'data-testid="push-hinweis"' not in client.get(_url(org)).content.decode()
