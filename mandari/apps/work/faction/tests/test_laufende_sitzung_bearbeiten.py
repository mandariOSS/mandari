# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Bearbeiten in der laufenden Fraktionssitzung (Issue #1773).

Alles rund um die Sitzung steht in der Sitzungsansicht: Panel des TOPs, TOP löschen, Sitzung bearbeiten,
absagen und löschen, Änderungshistorie, nichtöffentliche Unterlage einlesen und eine erfasste Abstimmung entfernen.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from django.urls import reverse

from apps.work.faction.models import FactionAgendaItem, FactionDecision, FactionMeeting
from apps.work.faction.tests.test_sitzungsansicht import (  # noqa: F401 – Fixtures der Sitzungsansicht
    VORSITZ,
    aktion_url,
    mitglied,
    seite,
    sitzung_laeuft,
    top_url,
    tops,
    vorsitz,
)

pytestmark = pytest.mark.django_db

NEU = {"HTTP_HX_REQUEST": "true"}


def sitzungsaktion(org: Any, meeting: FactionMeeting) -> str:
    return reverse("work:faction_action", kwargs={"org_slug": org.slug, "meeting_id": meeting.pk})


def panel_aktion(org: Any, meeting: FactionMeeting, item: FactionAgendaItem) -> str:
    return reverse(
        "work:faction_item_panel_action", kwargs={"org_slug": org.slug, "meeting_id": meeting.pk, "item_id": item.pk}
    )


def test_seite_bietet_alle_aktionen_mit_den_rechten(
    org: Any,
    make_member: Any,
    sitzung_laeuft: Any,  # noqa: F811
    tops: Any,  # noqa: F811
    client_for: Any,
) -> None:
    leitung = make_member(org, [*VORSITZ, "faction.delete", "faction.view_audit"], email="leitung@example.org")
    leitung.is_sworn_in = True
    leitung.save(update_fields=["is_sworn_in"])
    html = client_for(leitung.user).get(seite(org, sitzung_laeuft), {"top": str(tops["oe"].pk)}).content.decode()

    assert 'data-testid="fs-top-bearbeiten"' in html and 'id="agenda-panel-content"' in html
    assert "Sitzung bearbeiten …" in html and 'name="start_date"' in html and 'name="rsvp_field"' in html
    assert "Sitzung absagen …" in html and 'value="cancel"' in html
    assert "Sitzung löschen …" in html and 'id="delete-meeting-modal"' in html
    assert 'id="delete-item-modal"' in html
    assert f"?meeting={sitzung_laeuft.pk}" in html and "Änderungshistorie" in html
    assert "Nichtöffentliche Unterlage einlesen" in html
    # Fehler meldet allein die Seite, die Notizen sind vor jeder Aktion gesichert
    assert 'data-fehler="seite"' in html


def test_mitglied_ohne_rechte_sieht_keine_bearbeitung(
    org: Any,
    mitglied: Any,  # noqa: F811
    sitzung_laeuft: Any,  # noqa: F811
    tops: Any,  # noqa: F811
    client_for: Any,
) -> None:
    html = client_for(mitglied.user).get(seite(org, sitzung_laeuft), {"top": str(tops["oe"].pk)}).content.decode()
    assert 'x-data="fraktionssitzung"' in html
    for fehlt in (
        "fs-top-bearbeiten",
        "agenda-panel-content",
        "Sitzung bearbeiten",
        "Sitzung absagen",
        "Sitzung löschen",
        "Änderungshistorie",
        "Unterlage einlesen",
    ):
        assert fehlt not in html


def test_protokollrecht_allein_oeffnet_das_panel_ohne_sitzung_zu_aendern(
    org: Any,
    make_member: Any,
    sitzung_laeuft: Any,  # noqa: F811
    tops: Any,  # noqa: F811
    client_for: Any,
) -> None:
    protokoll = make_member(org, ["faction.view_public", "protocols.edit"], email="protokoll@example.org")
    html = client_for(protokoll.user).get(seite(org, sitzung_laeuft), {"top": str(tops["oe"].pk)}).content.decode()
    assert "fs-top-bearbeiten" in html and "agenda-panel-content" in html
    assert "Sitzung bearbeiten" not in html and "delete-item-modal" not in html


def test_schriftfuehrung_oeffnet_das_panel_ohne_eigenes_protokollrecht(
    org: Any,
    make_member: Any,
    sitzung_laeuft: Any,  # noqa: F811
    tops: Any,  # noqa: F811
    client_for: Any,
) -> None:
    """Wer als Schriftführung eingetragen ist, protokolliert in dieser Sitzung auch im Panel (wie in der Ansicht)."""
    schrift = make_member(org, ["faction.view_public"], email="schrift@example.org")
    url = seite(org, sitzung_laeuft)
    auswahl = {"top": str(tops["oe"].pk)}
    assert "fs-top-bearbeiten" not in client_for(schrift.user).get(url, auswahl).content.decode()

    sitzung_laeuft.minute_taker = schrift
    sitzung_laeuft.save(update_fields=["minute_taker"])
    client = client_for(schrift.user)
    assert "fs-top-bearbeiten" in client.get(url, auswahl).content.decode()
    antwort = client.post(
        panel_aktion(org, sitzung_laeuft, tops["oe"]),
        {"action": "add_entry", "entry_type": "note", "content": "Nachfrage zur Wache"},
        **NEU,
    )
    assert antwort.status_code == 200
    assert sitzung_laeuft.protocol_entries.filter(agenda_item=tops["oe"]).count() == 1


def test_top_laedt_nach_aenderung_im_panel_neu(
    org: Any,
    vorsitz: Any,  # noqa: F811
    sitzung_laeuft: Any,  # noqa: F811
    tops: Any,  # noqa: F811
    client_for: Any,
) -> None:
    client, item = client_for(vorsitz.user), tops["oe"]
    antwort = client.post(
        panel_aktion(org, sitzung_laeuft, item), {"action": "update", "title": "Brandschutzbedarfsplan"}, **NEU
    )
    assert "agenda-refresh" in json.loads(antwort["HX-Trigger"])
    # Der TOP der Seite hört auf dieses Ereignis und holt sich samt Leiste und Tagesordnung neu
    html = client.get(top_url(org, sitzung_laeuft, item), **NEU).content.decode()
    assert f'hx-get="{top_url(org, sitzung_laeuft, item)}" hx-trigger="agenda-refresh from:body' in html
    assert html.count("Brandschutzbedarfsplan") >= 2


def test_top_loeschen_laedt_die_sitzungsansicht_neu(
    org: Any,
    vorsitz: Any,  # noqa: F811
    sitzung_laeuft: Any,  # noqa: F811
    tops: Any,  # noqa: F811
    client_for: Any,
) -> None:
    client = client_for(vorsitz.user)
    url = sitzungsaktion(org, sitzung_laeuft)
    antwort = client.post(url, {"action": "delete_item", "item_id": tops["oe2"].pk}, **NEU)
    assert antwort.status_code == 200 and antwort["HX-Redirect"] == seite(org, sitzung_laeuft)
    assert not FactionAgendaItem.objects.filter(pk=tops["oe2"].pk).exists()
    # Neu laden liefert die Tagesordnung ohne Umleitung
    antwort = client.post(url, {"action": "refresh_agenda"}, HTTP_HX_REQUEST="true")
    assert "HX-Redirect" not in antwort and "Feuerwehrbedarfsplan" in antwort.content.decode()


def test_abstimmung_entfernen(
    org: Any,
    vorsitz: Any,  # noqa: F811
    mitglied: Any,  # noqa: F811
    sitzung_laeuft: Any,  # noqa: F811
    tops: Any,  # noqa: F811
    client_for: Any,
) -> None:
    item, url = tops["oe"], aktion_url(org, sitzung_laeuft)
    client = client_for(vorsitz.user)
    client.post(url, {"action": "beschluss", "item_id": item.pk, "votes_yes": "5", "result": "accepted"})
    offen = client.post(url, {"action": "beschluss_aendern", "item_id": item.pk}).content.decode()
    assert 'data-testid="fs-beschluss-entfernen"' in offen

    daten = {"action": "beschluss_entfernen", "item_id": item.pk}
    assert client_for(mitglied.user).post(url, daten).status_code == 403
    assert FactionDecision.objects.filter(agenda_item=item).exists()

    antwort = client.post(url, daten)
    html = antwort.content.decode()
    assert antwort.status_code == 200 and "Abstimmung entfernt" in antwort["HX-Trigger"]
    assert not FactionDecision.objects.filter(agenda_item=item).exists()
    # Leeres Beschlussfeld, ohne „Entfernen“; die Zeile der Tagesordnung kommt ohne Haken mit
    assert "Erfassen" in html and "fs-beschluss-entfernen" not in html
    assert f'id="fs-tl-{item.pk}"' in html and "besprochen" not in html
