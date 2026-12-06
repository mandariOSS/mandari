# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Der Beispiel-Client ``beispiele/eigene-anwendung/fraktions_app.py`` gegen die echte Schnittstelle (Issue #1591).

Der Client läuft unverändert gegen einen Live-Server mit eingeschaltetem Anbieter: Anmeldung mit PKCE über die
Zustimmungsseite, ID-Token und ``userinfo``, Organisationen, Aufgaben, Fraktionssitzungen und Termine mit
``work:lesen``, eine Aufgabe per Befehl
mit ``work:schreiben`` erledigen, Abmelden mit Widerruf. So fällt auf, wenn Schnittstelle und Beispiel
auseinanderlaufen; die Prüfung gegen die Beschreibung steht im Beispiel selbst (``test_fraktions_app.py``).
"""

from __future__ import annotations

import importlib.util
import sys
import urllib.parse
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from apps.accounts.oidc import catalog
from apps.accounts.oidc.models import OAuthRefreshToken, OAuthTokenUse
from apps.accounts.tests import oidc_hilfen as h
from apps.accounts.tests.test_login_2fa import enable_2fa
from apps.work.faction.models import FactionMeeting
from apps.work.tasks.models import Task
from apps.work.termine.models import Termin

pytestmark = pytest.mark.django_db(transaction=True)

BEISPIEL = Path(__file__).resolve().parents[4] / "beispiele" / "eigene-anwendung" / "fraktions_app.py"
SCOPES = f"openid profile {catalog.WORK_LESEN} {catalog.WORK_SCHREIBEN}"


def _beispiel() -> ModuleType:
    spec = importlib.util.spec_from_file_location("fraktions_app", BEISPIEL)
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    sys.modules["fraktions_app"] = modul
    spec.loader.exec_module(modul)
    return modul


@pytest.fixture
def installation(live_server: Any) -> Iterator[str]:
    cache.clear()
    with h.eingeschaltet(SITE_URL=live_server.url, provider={"OIDC_ISS_ENDPOINT": live_server.url}):
        yield live_server.url
    cache.clear()


def test_beispiel_gegen_die_schnittstelle(installation: str, org: Any, make_member: Any) -> None:
    beispiel = _beispiel()
    rechte = ["dashboard.view", "tasks.view", "tasks.create", "faction.view_public", "meetings.view"]
    mitglied = make_member(org, rechte, email="paula@example.org")
    enable_2fa(mitglied.user)
    aufgabe = Task.objects.create(organization=org, title="Haushaltsrede vorbereiten", created_by=mitglied)
    beginn = timezone.now() + timedelta(days=2)
    FactionMeeting.objects.create(organization=org, title="Fraktionssitzung", start=beginn, status="invited")
    Termin.objects.create(organization=org, title="Vorgespräch", start=beginn, created_by=mitglied)
    app, secret = h.anwendung(name="Fraktions-App", scopes=SCOPES.split())

    einstellungen = beispiel.Einstellungen(
        mandari_url=installation,
        client_id=app.client_id,
        client_secret=secret,
        app_url=h.REDIRECT_URI.removesuffix("/rueckweg"),
        scopes=SCOPES,
    )
    mandari = beispiel.Mandari(einstellungen)
    sitzung = beispiel.Sitzung()

    # Die Person meldet sich im Browser an und stimmt zu (zweiter Faktor in der Sitzung: geschützter Scope)
    browser = Client()
    browser.force_login(mitglied.user)
    h.zweiter_faktor(browser)
    adresse = urllib.parse.urlsplit(mandari.anmeldeadresse(sitzung))
    parameter = dict(urllib.parse.parse_qsl(adresse.query))
    seite = browser.get(adresse.path, parameter)
    if seite.status_code == 200:
        form = seite.context["form"]
        daten = {name: form[name].value() or "" for name in form.fields if name != "allow"}
        seite = browser.post(f"{adresse.path}?{adresse.query}", {**daten, "allow": "on"})
    assert seite.status_code == 302, seite.status_code
    rueckweg = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(seite["Location"]).query))

    mandari.rueckweg(sitzung, rueckweg)
    assert sitzung.name

    organisationen = mandari.organisationen(sitzung)
    assert [eintrag["kurzname"] for eintrag in organisationen] == [org.slug]
    assert [eintrag["titel"] for eintrag in mandari.aufgaben(sitzung, org.slug)] == ["Haushaltsrede vorbereiten"]
    assert [eintrag["titel"] for eintrag in mandari.fraktionssitzungen(sitzung, org.slug)] == ["Fraktionssitzung"]
    assert [eintrag["titel"] for eintrag in mandari.termine(sitzung, org.slug)] == ["Vorgespräch"]
    seite = beispiel.App(einstellungen, mandari).startseite(sitzung)
    assert "Haushaltsrede vorbereiten" in seite and "Fraktionssitzung" in seite and "Vorgespräch" in seite

    quittung = mandari.erledigen(sitzung, org.slug, str(aufgabe.pk))
    assert quittung["reference"] == str(aufgabe.pk)
    assert Task.objects.get(pk=aufgabe.pk).is_completed

    mandari.abmelden(sitzung)
    assert not OAuthRefreshToken.objects.filter(application=app, revoked__isnull=True).exists()
    pfade = list(OAuthTokenUse.objects.order_by("id").values_list("path", flat=True))
    assert pfade[0] == "/oauth/userinfo/" and f"/api/mandari/v1/work/{org.slug}/aufgaben/" in pfade
