# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Verweis der Sitzungsseite von Insight auf die Live-Seite (Issue #951, Entscheidung vom 05.12.2026).

Nur, wenn es die Live-Seite gibt (Quelle mit bekanntem Anbieter; ohne Übertragung nur bei aktiver Quelle und
eingeschalteter Funktion) und die Sitzung übertragen wird, wurde oder noch werden kann. Bisher war die Live-Seite
bewusst nur über ihre Adresse erreichbar. Die Recherche von Work prüft apps/work/ris/tests/test_neues_design.py.
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from hub.live import selectors
from hub.live.models import Broadcast, BroadcastStatus
from hub.live.tests.conftest import Welt, kennung
from insight_core.models import OParlMeeting, OParlOrganization

pytestmark = pytest.mark.django_db


def _live(meeting: OParlMeeting) -> str:
    return reverse("insight_core:insight:meeting_live", args=[meeting.pk])


def _sitzungsseite(client: Client, meeting: OParlMeeting) -> str:
    antwort = client.get(reverse("insight_core:insight:meeting_detail", args=[meeting.pk]))
    assert antwort.status_code == 200
    return antwort.content.decode()


def test_laufende_uebertragung(client: Client, welt: Welt, laufend: Broadcast) -> None:
    verweis = selectors.live_verweis(welt.sitzung)
    assert verweis is not None and verweis.laeuft and verweis.url == _live(welt.sitzung)
    html = _sitzungsseite(client, welt.sitzung)
    karte = html[html.index('data-testid="sitzungsformat"') :]
    karte = karte[: karte.index("</section>")]
    link = re.search(r'<a [^>]*href="' + re.escape(_live(welt.sitzung)) + r'"[^>]*>(.*?)</a>', karte, re.DOTALL)
    assert link is not None and "Live-Übertragung, läuft jetzt" in link.group(1)
    assert 'target="_blank"' not in link.group(0), "Seite von Insight: kein neues Fenster"
    assert 'rel="nofollow"' in link.group(0), "die Live-Seite ist noindex"


def test_geplant_und_beendet(client: Client, welt: Welt, laufend: Broadcast) -> None:
    laufend.status = BroadcastStatus.BEENDET
    laufend.save(update_fields=["status"])
    verweis = selectors.live_verweis(welt.sitzung)
    assert verweis is not None and verweis.status == BroadcastStatus.BEENDET and not verweis.laeuft
    html = _sitzungsseite(client, welt.sitzung)
    assert f'href="{_live(welt.sitzung)}"' in html and "läuft jetzt" not in html

    laufend.delete()
    verweis = selectors.live_verweis(welt.sitzung)
    assert verweis is not None and verweis.status == BroadcastStatus.GEPLANT, "aktive Quelle: kann noch kommen"


def test_ohne_live_seite_kein_verweis(client: Client, welt: Welt, settings: Any) -> None:
    # Quelle ruht bzw. Funktion aus: ohne Übertragung gibt es keine Live-Seite (404), also keinen Link
    welt.quelle.active = False
    welt.quelle.save(update_fields=["active"])
    assert selectors.live_verweis(welt.sitzung) is None
    assert _live(welt.sitzung) not in _sitzungsseite(client, welt.sitzung)
    welt.quelle.active = True
    welt.quelle.save(update_fields=["active"])
    settings.LIVE_UEBERTRAGUNG_AKTIV = False
    assert selectors.live_verweis(welt.sitzung) is None
    settings.LIVE_UEBERTRAGUNG_AKTIV = True

    # Unbekannter Anbieter: Die Live-Seite antwortet 404
    welt.quelle.provider = "unbekannt"
    welt.quelle.save(update_fields=["provider"])
    assert selectors.live_verweis(welt.sitzung) is None


def test_nicht_uebertragen_ohne_verweis(client: Client, welt: Welt) -> None:
    welt.sitzung.start = timezone.now() - timedelta(days=90)
    welt.sitzung.save(update_fields=["start"])
    assert selectors.live_verweis(welt.sitzung) is None
    assert _live(welt.sitzung) not in _sitzungsseite(client, welt.sitzung)


def test_sitzung_ohne_quelle_ohne_verweis(client: Client, welt: Welt) -> None:
    andere = OParlOrganization.objects.create(external_id=kennung("organizations"), body=welt.body, name="Ausschuss")
    sitzung = OParlMeeting.objects.create(external_id=kennung("meetings"), body=welt.body, start=timezone.now())
    sitzung.organizations.set([andere])
    assert selectors.live_verweis(sitzung) is None
    html = _sitzungsseite(client, sitzung)
    assert _live(sitzung) not in html and 'data-testid="sitzungsformat"' not in html


def test_abgesagt_oder_ohne_beginn_ohne_verweis(client: Client, welt: Welt) -> None:
    """Abgesagte Sitzungen und solche ohne Beginn fragt der Zeitplan nie ab: kein „geplant“ ohne Übertragung."""
    OParlMeeting.objects.filter(pk=welt.sitzung.pk).update(cancelled=True)
    welt.sitzung.refresh_from_db()
    assert selectors.live_verweis(welt.sitzung) is None
    assert _live(welt.sitzung) not in _sitzungsseite(client, welt.sitzung)
    OParlMeeting.objects.filter(pk=welt.sitzung.pk).update(cancelled=False, start=None)
    welt.sitzung.refresh_from_db()
    assert selectors.live_verweis(welt.sitzung) is None


def test_veralteter_stand_wirbt_nicht(welt: Welt, laufend: Broadcast, settings: Any) -> None:
    """„Läuft“, aber niemand schreibt den Stand fort (Quelle ruht, Schalter aus) oder abgesagt: kein Verweis."""
    welt.quelle.active = False
    welt.quelle.save(update_fields=["active"])
    assert selectors.live_verweis(welt.sitzung) is None
    laufend.status = BroadcastStatus.BEENDET
    laufend.save(update_fields=["status"])
    verweis = selectors.live_verweis(welt.sitzung)
    assert verweis is not None and verweis.status == BroadcastStatus.BEENDET, "Beendetes bleibt nachzulesen"

    welt.quelle.active = True
    welt.quelle.save(update_fields=["active"])
    laufend.status = BroadcastStatus.LIVE
    laufend.save(update_fields=["status"])
    settings.LIVE_UEBERTRAGUNG_AKTIV = False
    assert selectors.live_verweis(welt.sitzung) is None
    settings.LIVE_UEBERTRAGUNG_AKTIV = True
    OParlMeeting.objects.filter(pk=welt.sitzung.pk).update(cancelled=True)
    welt.sitzung.refresh_from_db()
    assert selectors.live_verweis(welt.sitzung) is None


def test_ohne_buergerportal_kein_verweis(welt: Welt, laufend: Broadcast, monkeypatch: pytest.MonkeyPatch) -> None:
    """``MODUL_PORTAL=aus``: Es gibt die Live-Seite nicht, die Sitzungsseite von Work bricht nicht ab."""
    from django.urls import NoReverseMatch

    def ohne_portal(*args: Any, **kwargs: Any) -> str:
        raise NoReverseMatch("meeting_live")

    monkeypatch.setattr(selectors, "reverse", ohne_portal)
    assert selectors.live_verweis(welt.sitzung) is None


def test_geloeschte_sitzung_ohne_verweis(welt: Welt, laufend: Broadcast) -> None:
    """In der Quelle gelöscht: Die Sitzungsseite bleibt (fremde RIS), die Live-Seite antwortet 404."""
    OParlMeeting.objects.filter(pk=welt.sitzung.pk).update(deleted=True)
    welt.sitzung.refresh_from_db()
    assert selectors.live_verweis(welt.sitzung) is None
