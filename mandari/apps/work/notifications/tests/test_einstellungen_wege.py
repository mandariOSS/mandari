# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einstellungen der Benachrichtigungen (Issue #1987): eine Auswahl für E-Mails, je Art drei Wege.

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
            "email_digest": "daily",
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
    prefs = services.save_notification_preferences(mitglied, {"fassung": "2", "email_digest": "never", **an})
    assert prefs.email_enabled is False and prefs.email_digest == "weekly"
    assert prefs.is_type_enabled("task_assigned", "email") is False
    assert prefs.gewaehlt("task_assigned", "email") is True
    assert prefs.gewaehlt("task_comment", "email") is False
    # Ohne Angebot (mit_push fehlt) bleibt auch Push, wie es war
    assert all("push" not in prefs.type_settings[art] for art in CONFIGURABLE_TYPES)


def test_eigener_mailweg_laesst_sich_ohne_eintrag_abwaehlen(org: Any, mitglied: Any, client_for: Any) -> None:
    """Der Hinweis auf eine ausstehende Freigabe kommt auch ohne „In mandari“ per E-Mail: Sein Kästchen bleibt frei."""
    seite = _seite(client_for(mitglied.user), org)
    assert re.findall(r'data-art="(\w+)" data-eigener-mailweg', seite) == ["faction_inv_release"]
    prefs = services.save_notification_preferences(mitglied, {"fassung": "2", "email_digest": "instant"})
    assert prefs.type_settings["faction_inv_release"] == {"in_app": False, "email": False}
    assert prefs.type_settings["faction_reminder"] == {"in_app": False}


def test_ausgeschalteter_push_ist_zu_sehen_und_laesst_sich_einschalten(
    org: Any, mitglied: Any, client_for: Any
) -> None:
    """Über die Schnittstelle lässt sich Push ganz ausschalten. Das hebt nur die Person auf, nie das bloße Speichern."""
    client = client_for(mitglied.user)
    assert 'name="push_enabled"' not in _seite(client, org)
    services.update_notification_preferences(mitglied, push_enabled=False)
    seite = _seite(client, org)
    assert "checked" not in _feld(seite, "push_enabled") and 'name="mit_push"' not in seite

    form = {"fassung": "2", "email_digest": "instant", "type_task_assigned_in_app": "on"}
    prefs = services.save_notification_preferences(mitglied, form)
    assert prefs.push_enabled is False and "push" not in prefs.type_settings["task_assigned"]
    prefs = services.save_notification_preferences(
        mitglied, {**form, "push_enabled": "on", "type_task_comment_in_app": "on", "type_task_comment_push": "on"}
    )
    assert prefs.push_enabled is True
    assert prefs.gewaehlt("task_comment", "push") is True and prefs.gewaehlt("task_assigned", "push") is False


def test_aelterer_stand_versteht_das_formular(org: Any, mitglied: Any, client_for: Any) -> None:
    """Nach einem Rückfall liest er ``email_enabled`` und ``email_digest``; die E-Mails bleiben, wie sie gewählt sind."""
    services.update_notification_preferences(mitglied, email_digest="weekly")
    seite = _seite(client_for(mitglied.user), org)
    assert 'value="on"' in _feld(seite, "email_enabled") and '<option value="weekly" selected>' in seite
    angaben = services.notification_preferences_from_form({"email_enabled": "on", "email_digest": "weekly"})
    assert (angaben["email_enabled"], angaben["email_digest"]) == (True, "weekly")


def test_unbekannte_haeufigkeit_wird_abgewiesen(org: Any, mitglied: Any, client_for: Any) -> None:
    client = client_for(mitglied.user)
    url = reverse("work:profile_notifications", kwargs={"org_slug": org.slug})
    antwort = client.post(url, {"fassung": "2", "email_digest": "stündlich"}, follow=True)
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
    assert '<option value="never" selected>' in seite
    assert "checked" in _feld(seite, "type_task_assigned_email")


def test_ohne_push_fehlt_die_spalte(org: Any, mitglied: Any, client_for: Any, settings: Any) -> None:
    settings.WEB_PUSH = False
    seite = _seite(client_for(mitglied.user), org)
    assert "_push" not in seite and 'name="mit_push"' not in seite and "push-geraet" not in seite


def test_push_nennt_vor_dem_einschalten_empfaenger_und_datenschutz(
    org: Any, mitglied: Any, client_for: Any, settings: Any
) -> None:
    """Wer einwilligt, liest vorher, wohin die Zustellung geht, und findet die Datenschutzerklärung der Installation."""
    settings.WEB_PUSH = True
    settings.DATENSCHUTZ_URL = "https://ris.example.org/datenschutz/"
    seite = _seite(client_for(mitglied.user), org)
    assert "alle mit Sitz in den USA" in seite
    assert 'href="https://ris.example.org/datenschutz/"' in seite


def test_hinweis_fuer_alle_die_freischalten(org: Any, mitglied: Any, make_member: Any, client_for: Any) -> None:
    vorstand = make_member(org, ["dashboard.view", "members.invite"], email="vorstand@example.org")
    assert "Registrierungsanfragen erscheinen immer." in _seite(client_for(vorstand.user), org)
