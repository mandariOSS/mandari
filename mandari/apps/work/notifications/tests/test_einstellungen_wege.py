# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einstellungen der Benachrichtigungen im neuen Erscheinungsbild (Issue #1987): eine Auswahl für E-Mails, je Art drei Wege.

Gesperrte Kästchen schickt der Browser nicht mit. Was gerade nicht wählbar ist, darf Speichern deshalb nicht abwählen.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from django.urls import reverse

from apps.work.notifications.models import (
    BEREICHE,
    CONFIGURABLE_TYPES,
    PREFERENCE_CATEGORIES,
    PUSH_VORGABE,
    NotificationPreference,
)
from apps.work.organization import services

pytestmark = pytest.mark.django_db


@pytest.fixture
def mitglied(org: Any, make_member: Any) -> Any:
    org.work_new_design = True
    org.save(update_fields=["work_new_design"])
    return make_member(org, ["dashboard.view", "faction.view"], email="mitglied@example.org")


def _seite(client: Any, org: Any) -> str:
    text: str = client.get(reverse("work:profile_notifications", kwargs={"org_slug": org.slug})).content.decode()
    return text


def _feld(seite: str, name: str) -> str:
    treffer = re.search(rf'<input[^>]*name="{name}"[^>]*>', seite)
    assert treffer, name
    return treffer.group(0)


def test_jeder_bereich_hat_titel_und_inhalt() -> None:
    assert list(BEREICHE) == list(PREFERENCE_CATEGORIES)


def test_wege_je_art_speichern(mitglied: Any) -> None:
    prefs = services.save_notification_preferences(
        mitglied,
        {
            "fassung": "2",
            "mit_push": "1",
            "email_wahl": "daily",
            "type_task_assigned_in_app": "on",
            "type_task_assigned_push": "on",
            "type_motion_comment_in_app": "on",
            "type_motion_comment_email": "on",
        },
    )
    assert (prefs.email_enabled, prefs.email_digest) == (True, "daily")
    assert prefs.type_settings["task_assigned"] == {"in_app": True, "email": False, "push": True}
    assert prefs.type_settings["motion_comment"] == {"in_app": True, "email": True, "push": False}
    # Ohne „In mandari“ sind E-Mail und Push gesperrt: abgewählt ist nur, was die Person abwählen konnte
    assert prefs.type_settings["member_joined"] == {"in_app": False}
    assert prefs.gewaehlt("member_joined", "email") is True
    assert prefs.is_type_enabled("member_joined", "in_app") is False


def test_keine_emails_laesst_die_wahl_je_art_stehen(mitglied: Any) -> None:
    services.update_notification_preferences(
        mitglied, email_digest="weekly", types={"task_assigned": {"email": True}, "task_comment": {"email": False}}
    )
    an = {f"type_{art}_in_app": "on" for art in CONFIGURABLE_TYPES}
    prefs = services.save_notification_preferences(mitglied, {"fassung": "2", "email_wahl": "aus", **an})
    assert prefs.email_enabled is False and prefs.email_digest == "weekly"
    assert prefs.is_type_enabled("task_assigned", "email") is False
    assert prefs.gewaehlt("task_assigned", "email") is True
    assert prefs.gewaehlt("task_comment", "email") is False
    # Ohne Angebot (mit_push fehlt) bleibt auch Push, wie es war
    assert all("push" not in prefs.type_settings[art] for art in CONFIGURABLE_TYPES)


def test_unbekannte_haeufigkeit_wird_abgewiesen(org: Any, mitglied: Any, client_for: Any) -> None:
    client = client_for(mitglied.user)
    url = reverse("work:profile_notifications", kwargs={"org_slug": org.slug})
    antwort = client.post(url, {"fassung": "2", "email_wahl": "stündlich"}, follow=True)
    assert "Benachrichtigungseinstellungen gespeichert." not in antwort.content.decode()
    assert not NotificationPreference.objects.filter(membership=mitglied).exclude(email_digest="instant").exists()


def test_seite_zeigt_die_gespeicherte_wahl(org: Any, mitglied: Any, client_for: Any) -> None:
    client = client_for(mitglied.user)
    seite = _seite(client, org)
    assert '<option value="instant" selected>' in seite and "Registrierungsanfragen" not in seite
    for titel, _inhalt in BEREICHE.values():
        assert titel in seite
    for art in CONFIGURABLE_TYPES:
        assert "checked" in _feld(seite, f"type_{art}_email"), art
        assert ("checked" in _feld(seite, f"type_{art}_push")) is (art in PUSH_VORGABE), art

    # E-Mails aus: Die Arten bleiben gewählt; früher zeigte die Seite sie leer, und Speichern schaltete sie ab
    services.update_notification_preferences(mitglied, email_enabled=False)
    seite = _seite(client, org)
    assert '<option value="aus" selected>' in seite
    assert "checked" in _feld(seite, "type_task_assigned_email")


def test_ohne_push_fehlt_die_spalte(org: Any, mitglied: Any, client_for: Any, settings: Any) -> None:
    settings.WEB_PUSH = False
    seite = _seite(client_for(mitglied.user), org)
    assert "_push" not in seite and 'name="mit_push"' not in seite and "push-geraet" not in seite


def test_hinweis_fuer_alle_die_freischalten(org: Any, mitglied: Any, make_member: Any, client_for: Any) -> None:
    vorstand = make_member(org, ["dashboard.view", "members.invite"], email="vorstand@example.org")
    assert "Registrierungsanfragen erscheinen immer." in _seite(client_for(vorstand.user), org)
