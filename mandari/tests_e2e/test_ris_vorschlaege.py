# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vorlagen aus dem Ratsinformationssystem als Vorschläge der Fraktionssitzung (Issue #1826) im Browser: auswählen,
gesammelt aufnehmen und ablehnen. Danach steht der Beschluss der Fraktion im Beratungsverlauf der Vorbereitung und
wird mit einem Klick zur Position.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.utils import timezone
from playwright.sync_api import expect

from apps.work.faction import ris_vorschlaege
from apps.work.faction.models import FactionAgendaItem, FactionDecision, FactionMeeting
from apps.work.faction.tests.ratsinfo import Ratsinfo
from apps.work.meetings.models import AgendaItemPosition
from tests_e2e.conftest import ADMIN_PASSWORD as PASSWORD
from tests_e2e.conftest import BrowserProblems, wait_for_component

NAMEN = ("Radweg Hauptstraße", "Neugestaltung des Spielplatzes am Kreuzviertel", "Lärmaktionsplan, 4. Stufe")


def _welt(admin: Any) -> dict[str, Any]:
    ris = Ratsinfo("e2e")
    admin.organization.body = ris.body
    admin.organization.save(update_fields=["body"])
    admin.is_sworn_in = True
    admin.save(update_fields=["is_sworn_in"])
    meeting = FactionMeeting.objects.create(
        organization=admin.organization,
        title="Fraktionssitzung",
        start=timezone.now() + timedelta(days=3),
        status="planned",
        created_by=admin,
    )
    FactionAgendaItem.objects.create(meeting=meeting, number="1", title="Begrüßung", order=1)
    ausschuss = ris.sitzung(ris.gremium("Ausschuss für Umwelt und Verkehr"), 6)
    punkte = [ris.beraten(ris.vorlage(name), ausschuss) for name in NAMEN]
    ris.beraten(ris.vorlage("Haushaltssatzung 2027"), gremium=ris.gremium("Rat"))
    ris_vorschlaege.abgleichen(admin.organization)
    return {"meeting": meeting, "ausschuss": ausschuss, "punkt": punkte[0]}


def test_vorschlaege_gesammelt_entscheiden(
    page: Any, goto: Any, login: Any, admin: Any, problems: BrowserProblems, screenshot: Any, axe: Any, dark_mode: Any
) -> None:
    welt = _welt(admin)
    page.set_viewport_size({"width": 1440, "height": 900})
    login(admin.user.email, PASSWORD)
    adresse = f"/work/{admin.organization.slug}/faction/{welt['meeting'].pk}/"
    goto(adresse)
    wait_for_component(page, "fsRisVorschlaege")
    block = page.get_by_test_id("fs-vorschlaege-ris")
    aufnehmen, ablehnen = (block.get_by_role("button", name=name) for name in ("Aufnehmen", "Ablehnen"))
    expect(block).to_contain_text("4 Vorlagen vorgeschlagen")
    expect(aufnehmen).to_be_disabled()
    screenshot("ris-vorschlaege")
    dark_mode(True)
    screenshot("ris-vorschlaege-dunkel")
    dark_mode(False)
    page.set_viewport_size({"width": 390, "height": 844})
    screenshot("ris-vorschlaege-mobil")
    page.set_viewport_size({"width": 1440, "height": 900})
    befunde = axe()
    assert not befunde.failing, befunde.describe()

    alle = block.get_by_role("checkbox").first
    block.get_by_label(NAMEN[0]).check()
    block.get_by_label(NAMEN[1]).check()
    expect(block).to_contain_text("2 von 4 gewählt")
    assert alle.evaluate("feld => feld.indeterminate") is True
    aufnehmen.click()
    expect(page.get_by_text("2 Vorlagen in die Tagesordnung aufgenommen.").first).to_be_visible()
    expect(page.locator(".fs-top-titel", has_text=NAMEN[0])).to_have_count(1)

    wait_for_component(page, "fsRisVorschlaege")
    alle.check()
    expect(block).to_contain_text("2 von 2 gewählt")
    ablehnen.click()
    expect(page.get_by_text("2 Vorschläge abgelehnt.").first).to_be_visible()
    expect(block).to_have_count(0)
    stand = FactionAgendaItem.objects.filter(meeting=welt["meeting"], proposal_source="ris")
    assert sorted(stand.values_list("proposal_status", flat=True)) == ["active", "active", "rejected", "rejected"]
    problems.assert_clean("Vorschläge")


def test_beschluss_wird_position(
    page: Any, goto: Any, login: Any, admin: Any, problems: BrowserProblems, screenshot: Any, axe: Any
) -> None:
    welt = _welt(admin)
    top = FactionAgendaItem.objects.get(related_agenda_item=welt["punkt"])
    top.accept_proposal(admin)
    FactionAgendaItem.objects.filter(pk=top.pk).update(number="2")
    FactionDecision.objects.create(
        agenda_item=top, votes_yes=7, result="accepted", decision_text="Zustimmen, wenn die Breite 2,50 m beträgt."
    )
    page.set_viewport_size({"width": 1440, "height": 900})
    login(admin.user.email, PASSWORD)
    goto(f"/work/{admin.organization.slug}/meetings/{welt['ausschuss'].pk}/prepare/#top-{welt['punkt'].pk}")
    page.locator("#reiter-verlauf").click()
    station = page.locator(".vb-station.fraktion")
    expect(station).to_contain_text("Beschluss: Angenommen")
    knopf = station.get_by_role("button", name="Position übernehmen: Zustimmung")
    screenshot("beratungsverlauf-fraktion")
    befunde = axe()
    assert not befunde.failing, befunde.describe()
    knopf.click()
    expect(knopf).to_have_count(0)
    expect(page.locator(".vb-station.hier")).to_contain_text("Position der Fraktion: Zustimmung")
    page.wait_for_timeout(300)
    assert AgendaItemPosition.objects.get(agenda_item=welt["punkt"]).position == "for"
    problems.assert_clean("Beratungsverlauf")
