# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Öffentliche Live-Seite einer Sitzung (Issue #915): Status, Zwei-Klick-Player, TOP und Person mit Links, Verlauf,
Aktualisierung per htmx, ``noindex``, 404 ohne Quelle. Den Link aus den Sitzungsseiten prüft test_live_verweis.py.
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
from hub.live.models import Broadcast, BroadcastSection, BroadcastSpeech, BroadcastStatus
from hub.live.services import WIEDERAUFNAHME
from hub.live.tests.conftest import EMBED_ID, Welt, kennung
from insight_core.models import (
    REASON_DELETED_AT_SOURCE,
    REASON_WITHDRAWN,
    OParlAgendaItem,
    OParlMeeting,
    OParlOrganization,
    OParlPerson,
)

pytestmark = pytest.mark.django_db


def _url(meeting: OParlMeeting) -> str:
    return reverse("insight_core:insight:meeting_live", args=[meeting.pk])


def _top_url(welt: Welt) -> str:
    """Tagesordnungspunkt 5 auf der Seite der Sitzung (Sprungmarke ``top-<uuid>``)."""
    return reverse("insight_core:insight:meeting_detail", args=[welt.sitzung.pk]) + f"#top-{welt.top5.pk}"


def test_laufende_uebertragung(client: Client, welt: Welt, laufend: Broadcast) -> None:
    antwort = client.get(_url(welt.sitzung))
    assert antwort.status_code == 200
    html = antwort.content.decode()
    assert "Die Übertragung läuft seit 16:15 Uhr." in html
    assert "TOP 5 – Neubau einer Grundschule" in html
    # TOP → Tagesordnungspunkt auf der Seite dieser Sitzung (Sprungmarke), jetzt und im Verlauf; die Vorlage nur
    # als Nebenlink. Person eindeutig → Link auf die Personenseite
    top = _top_url(welt)
    assert html.count(f'<a href="{top}"') == 2, "jetzt laufender TOP und Verlauf"
    assert re.search(r'<a href="' + re.escape(top) + r'"[^>]*>TOP 5 – Neubau einer Grundschule</a>', html)
    vorlage = reverse("insight_core:insight:paper_detail", args=[welt.vorlage.pk])
    assert re.search(r'<a href="' + re.escape(vorlage) + r'"[^>]*>Vorlage<span class="sr-only"> zu TOP 5</span>', html)
    assert not re.search(r'<a href="' + re.escape(vorlage) + r'"[^>]*>TOP', html), "Vorlage nicht als Hauptziel"
    assert reverse("insight_core:insight:person_detail", args=[welt.muster.pk]) in html
    assert "Erika Muster</a> (Fraktion A)" in html
    # ohne Zuordnung nur Text, Funktion statt Fraktion
    assert "Gisela Gast, Bürgermeisterin" in html
    assert 'aria-live="polite"' in html
    assert 'hx-trigger="every 15s"' in html


def test_noindex_und_kein_cache(client: Client, welt: Welt, laufend: Broadcast) -> None:
    antwort = client.get(_url(welt.sitzung))
    assert antwort["X-Robots-Tag"] == "noindex, nofollow"
    assert 'content="noindex, nofollow"' in antwort.content.decode()
    assert antwort["Cache-Control"] == "no-cache"


def test_player_erst_nach_klick(client: Client, welt: Welt, laufend: Broadcast) -> None:
    einbettung = f"https://playout.3qsdn.com/embed/{EMBED_ID}"
    html = client.get(_url(welt.sitzung)).content.decode()
    # Die Seitenvorlage hat eigene iframes (Dokumentvorschau); der Player fehlt bis zum Klick
    assert einbettung not in html and 'title="Übertragung:' not in html
    assert "Übertragung laden" in html and "IP-Adresse" in html

    antwort = client.get(_url(welt.sitzung), {"player": "1"})
    html = antwort.content.decode()
    assert f'<iframe src="{einbettung}"' in html
    richtlinie = antwort["Content-Security-Policy"]
    assert re.search(r"frame-src [^;]*https://playout\.3qsdn\.com", richtlinie)


def test_aktualisierung_nur_der_live_teil_und_204_ohne_neues(client: Client, welt: Welt, laufend: Broadcast) -> None:
    antwort = client.get(_url(welt.sitzung), {"teil": "stand"})
    assert antwort.status_code == 200
    html = antwort.content.decode()
    assert "<html" not in html and "Die Übertragung läuft" in html
    assert 'hx-swap-oob="innerHTML:#live-verlauf"' in html
    version = re.search(r"v=([^\"&]+)\"", html)
    assert version is not None
    assert client.get(_url(welt.sitzung), {"teil": "stand", "v": version.group(1)}).status_code == 204

    BroadcastSpeech.objects.create(
        broadcast=laufend,
        section=laufend.current_section,
        name_read="Max Beispiel",
        started_at=welt.jetzt + timedelta(minutes=5),
    )
    assert client.get(_url(welt.sitzung), {"teil": "stand", "v": version.group(1)}).status_code == 200


def test_beendet_mit_verlauf(client: Client, welt: Welt, laufend: Broadcast) -> None:
    laufend.status = BroadcastStatus.BEENDET
    laufend.ended_at = timezone.localtime(welt.jetzt).replace(hour=18, minute=25)
    laufend.save()
    html = client.get(_url(welt.sitzung)).content.decode()
    assert "Die Übertragung wurde um 18:25 Uhr beendet." in html
    assert "Am Wort" not in html, "nach dem Ende spricht niemand mehr"
    assert "Gisela Gast" in html and "Erika Muster" in html, "der Verlauf bleibt"


def test_beendet_fragt_nur_waehrend_moeglicher_wiederaufnahme_nach(
    client: Client, welt: Welt, laufend: Broadcast
) -> None:
    """Nach einer langen Pause kann die Übertragung wieder anlaufen; so lange fragt die Seite weiter nach."""
    laufend.status = BroadcastStatus.BEENDET
    laufend.ended_at = timezone.now() - WIEDERAUFNAHME + timedelta(minutes=5)
    laufend.save()
    assert "hx-trigger" in client.get(_url(welt.sitzung)).content.decode()
    laufend.ended_at = timezone.now() - WIEDERAUFNAHME - timedelta(minutes=5)
    laufend.save()
    assert "hx-trigger" not in client.get(_url(welt.sitzung)).content.decode()


def test_geplant_ohne_uebertragung(client: Client, welt: Welt) -> None:
    html = client.get(_url(welt.sitzung)).content.decode()
    assert "Die Übertragung hat noch nicht begonnen." in html
    assert "Noch keine Einträge." in html


def test_vergangene_sitzung_ohne_uebertragung_nicht_uebertragen(client: Client, welt: Welt) -> None:
    """Ohne Übertragungsdatensatz und lange nach dem Beginn: „nicht übertragen“, keine Abfrage alle 15 s mehr."""
    welt.sitzung.start = timezone.now() - timedelta(days=90)
    welt.sitzung.save()
    html = client.get(_url(welt.sitzung)).content.decode()
    assert "Diese Sitzung wurde nicht übertragen." in html
    assert "hx-trigger" not in html
    welt.sitzung.start = timezone.now() - timedelta(hours=2)
    welt.sitzung.save()
    html = client.get(_url(welt.sitzung)).content.decode()
    assert "Die Übertragung hat noch nicht begonnen." in html, "kurz nach dem Beginn kann sie noch kommen"
    assert "hx-trigger" in html


def test_kopf_nennt_das_gremium_nur_einmal(client: Client, welt: Welt) -> None:
    """Die Überschrift ist meist schon der Gremiumsname; die Zeile darunter wiederholt ihn dann nicht."""

    def kopf() -> str:
        html = client.get(_url(welt.sitzung)).content.decode()
        treffer = re.search(r'<header class="mb-6.*?</header>', html, re.DOTALL)
        assert treffer is not None
        return treffer.group(0)

    assert re.findall(r">\s*Rat\s*<", kopf()) == [">Rat<"], "nur die Überschrift"
    zweites = OParlOrganization.objects.create(external_id=kennung("organizations"), body=welt.body, name="Ausschuss")
    welt.sitzung.organizations.add(zweites)
    assert "<span>Rat</span>" in kopf(), "gemeinsame Sitzung: die Zeile nennt das Gremium der Übertragung"


def test_ohne_quelle_404(client: Client, welt: Welt) -> None:
    andere = OParlOrganization.objects.create(external_id=kennung("organizations"), body=welt.body, name="Ausschuss")
    sitzung = OParlMeeting.objects.create(external_id=kennung("meetings"), body=welt.body, start=timezone.now())
    sitzung.organizations.set([andere])
    assert client.get(_url(sitzung)).status_code == 404


def test_inaktive_quelle_ohne_uebertragung_404(client: Client, welt: Welt, settings: Any) -> None:
    welt.quelle.active = False
    welt.quelle.save()
    assert client.get(_url(welt.sitzung)).status_code == 404
    settings.LIVE_UEBERTRAGUNG_AKTIV = False
    welt.quelle.active = True
    welt.quelle.save()
    assert client.get(_url(welt.sitzung)).status_code == 404, "Schalter aus: keine Seite ohne Übertragung"


def test_sitzungsseite_hat_sprungmarken_je_tagesordnungspunkt(client: Client, welt: Welt) -> None:
    """Ziel der TOP-Links der Live-Seite: je Tagesordnungspunkt eine stabile Sprungmarke unter dem festen Kopf."""
    html = client.get(reverse("insight_core:insight:meeting_detail", args=[welt.sitzung.pk])).content.decode()
    for punkt in (welt.top1, welt.top5, welt.top51):
        # Seit #1260 ein Eintrag der flachen Tagesordnung (<li>), vorher ein Kasten (<div>)
        marke = re.search(r'<(?:li|div) id="top-' + str(punkt.pk) + r'" class="([^"]*)"', html)
        assert marke is not None, punkt.number
        assert "scroll-mt-20" in marke.group(1).split()


def test_top_ohne_tagesordnungspunkt_ohne_link(client: Client, welt: Welt, laufend: Broadcast) -> None:
    """Ist der gelesene TOP keinem Tagesordnungspunkt zugeordnet, steht er ohne Link da (keine Vorlage geraten)."""
    abschnitt = laufend.current_section
    assert abschnitt is not None
    abschnitt.agenda_item, abschnitt.number = None, "9"
    abschnitt.save()
    html = client.get(_url(welt.sitzung)).content.decode()
    assert "TOP 9" in html and "#top-" not in html
    assert reverse("insight_core:insight:paper_detail", args=[welt.vorlage.pk]) not in html


def test_wortmeldung_fuer_abonnenten(welt: Welt, laufend: Broadcast) -> None:
    daten = selectors.wortmeldung(laufend.current_speech_id)  # type: ignore[arg-type]
    assert daten is not None
    assert (daten.person_id, daten.body_id, daten.organization_id) == (welt.muster.pk, welt.body.pk, welt.rat.pk)
    assert (daten.fraktion_gelesen, daten.zuordnung, daten.lesungen) == ("Fraktion A", "eindeutig", 3)
    assert daten.eindeutig
    unsicher = BroadcastSpeech.objects.get(name_read="Gisela Gast")
    gast = selectors.wortmeldung(unsicher.pk)
    assert gast is not None and not gast.eindeutig and gast.funktion_gelesen == "Bürgermeisterin"
    assert selectors.wortmeldung("00000000-0000-0000-0000-000000000000") is None


def test_stand_aendert_sich_mit_titel_und_verweisen_der_abschnitte(welt: Welt, laufend: Broadcast) -> None:
    """Gleiche Zahl von Abschnitten und Verweisen, anderer Inhalt: Geöffnete Seiten laden den Live-Teil neu."""
    import dataclasses
    import uuid

    from insight_core.views.live import _version

    stand = selectors.live_stand(welt.sitzung.pk)
    assert stand is not None and stand.jetzt_abschnitt is not None
    abschnitt = stand.jetzt_abschnitt
    assert abschnitt.agenda_item_id is not None

    def mit(**werte: Any) -> str:
        return _version(dataclasses.replace(stand, jetzt_abschnitt=dataclasses.replace(abschnitt, **werte)))

    bisher = _version(stand)
    assert mit() == bisher
    # Neu zugeordnet: weiter ein Verweis, aber auf einen anderen Punkt bzw. eine andere Vorlage
    assert mit(agenda_item_id=uuid.uuid4()) != bisher
    assert mit(paper_id=uuid.uuid4()) != bisher
    assert mit(titel="Anderer Titel") != bisher
    # Der Status steht weiter vorn (die Seite liest ihn aus dem Stand)
    assert mit(titel="Anderer Titel").split(".")[0] == stand.status


def test_ruecknahme_und_neuzuordnung_zwischen_zwei_abrufen_laden_den_live_teil_neu(
    client: Client, welt: Welt, laufend: Broadcast
) -> None:
    """Ein Punkt wird zurückgenommen, ein anderer Abschnitt neu zugeordnet: gleich viele Verweise, anderer Stand."""
    frueher = BroadcastSection.objects.create(
        broadcast=laufend, agenda_item=None, number="1", started_at=welt.jetzt - timedelta(minutes=20)
    )
    vorher = client.get(_url(welt.sitzung), {"teil": "stand"}).content.decode()
    version = re.search(r"v=([^\"&]+)\"", vorher)
    assert version is not None
    assert client.get(_url(welt.sitzung), {"teil": "stand", "v": version.group(1)}).status_code == 204

    OParlAgendaItem.objects.filter(pk=welt.top5.pk).update(deleted=True)
    BroadcastSection.objects.filter(pk=frueher.pk).update(agenda_item=welt.top1)

    # Wieder genau ein Abschnitt mit Verweis, aber ein anderer: kein 204 für die geöffnete Seite
    assert client.get(_url(welt.sitzung), {"teil": "stand", "v": version.group(1)}).status_code == 200


def test_zurueckgenommener_punkt_ohne_titel_verweis_und_vorlage(client: Client, welt: Welt, laufend: Broadcast) -> None:
    """Nimmt der Herausgeber einen Punkt zurück, bleibt der Abschnitt im Verlauf, aber ohne Titel und Verweise."""
    BroadcastSection.objects.filter(broadcast=laufend).update(title_read="Gelesen: Neubau der Schule")
    vorher = client.get(_url(welt.sitzung), {"teil": "stand"}).content.decode()
    assert "Neubau einer Grundschule" in vorher
    version = re.search(r"v=([^\"&]+)\"", vorher)
    assert version is not None

    OParlAgendaItem.objects.filter(pk=welt.top5.pk).update(deleted=True)

    # Eine geöffnete Seite mit dem bisherigen Stand bekommt den Live-Teil neu (kein 204 mit altem Titel)
    assert client.get(_url(welt.sitzung), {"teil": "stand", "v": version.group(1)}).status_code == 200

    for parameter in ({}, {"teil": "stand"}):
        html = client.get(_url(welt.sitzung), parameter).content.decode()
        assert "Neubau einer Grundschule" not in html
        assert "Gelesen: Neubau der Schule" not in html
        assert f"#top-{welt.top5.pk}" not in html
        assert reverse("insight_core:insight:paper_detail", args=[welt.vorlage.pk]) not in html
    stand = selectors.live_stand(welt.sitzung.pk)
    assert stand is not None
    abschnitte = [*stand.verlauf, *([stand.jetzt_abschnitt] if stand.jetzt_abschnitt else [])]
    assert abschnitte
    assert all((a.titel, a.agenda_item_id, a.paper_id) == ("", None, None) for a in abschnitte)


@pytest.mark.parametrize("grund", [REASON_DELETED_AT_SOURCE, REASON_WITHDRAWN])
def test_wortmeldung_einer_geloeschten_person_erscheint_nicht(
    client: Client, welt: Welt, laufend: Broadcast, grund: str
) -> None:
    """
    Wird die Person in der Quelle gelöscht oder zurückgenommen, nennen Live-Seite, Live-Teil und Kinomodus ihren
    gelesenen Namen und ihre Fraktion nicht mehr, auch nicht unter „Am Wort“; andere Wortmeldungen bleiben.
    """
    vorher = client.get(_url(welt.sitzung), {"teil": "stand"}).content.decode()
    assert "Erika Muster" in vorher
    version = re.search(r"v=([^\"&]+)\"", vorher)
    assert version is not None

    OParlPerson.objects.filter(pk=welt.muster.pk).update(deleted=True, deletion_reason=grund)

    # Eine geöffnete Seite mit dem bisherigen Stand bekommt den Live-Teil neu (kein 204 mit dem alten Namen)
    assert client.get(_url(welt.sitzung), {"teil": "stand", "v": version.group(1)}).status_code == 200
    kino = reverse("insight_core:insight:meeting_live_kino", args=[welt.sitzung.pk])
    for url, parameter in ((_url(welt.sitzung), {}), (_url(welt.sitzung), {"teil": "stand"}), (kino, {})):
        html = client.get(url, parameter).content.decode()
        assert "Erika Muster" not in html
        assert "Fraktion A" not in html
        assert reverse("insight_core:insight:person_detail", args=[welt.muster.pk]) not in html
    html = client.get(_url(welt.sitzung)).content.decode()
    assert "Gisela Gast, Bürgermeisterin" in html, "Wortmeldungen anderer bleiben"
    stand = selectors.live_stand(welt.sitzung.pk)
    assert stand is not None
    assert stand.am_wort is None


def test_version_aendert_sich_mit_der_person_am_wort(welt: Welt, laufend: Broadcast) -> None:
    """Wechselt „Am Wort“ zu einer schon erfassten Wortmeldung, lädt eine geöffnete Seite den Live-Teil neu."""
    from insight_core.views.live import _version

    stand = selectors.live_stand(welt.sitzung.pk)
    assert stand is not None
    assert laufend.current_speech_id is not None
    andere = BroadcastSpeech.objects.filter(broadcast=laufend).exclude(pk=laufend.current_speech_id).get()
    Broadcast.objects.filter(pk=laufend.pk).update(current_speech=andere)
    danach = selectors.live_stand(welt.sitzung.pk)
    assert danach is not None
    assert _version(danach) != _version(stand)
