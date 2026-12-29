# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Der Durchlauf einer Vorlage (Issue #1839) im Browser: In der Vorbereitung der Ratssitzung steht die Position aus dem
Ausschuss als Vorschlag und wird mit einem Klick übernommen, „Es redet“ gibt der Person ihre Aufgabe. Im Ausschuss steht
das Ergebnis aus dem Ratsinformationssystem mit dem Hinweis, dass das Gremium anders entschieden hat.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.utils import timezone
from playwright.sync_api import expect

from apps.work.durchlauf import abgleich
from apps.work.faction.tests.ratsinfo import Ratsinfo
from apps.work.meetings.models import AgendaItemPosition
from apps.work.meetings.services import save_position
from apps.work.tasks.models import Task
from insight_core.models import OParlAgendaItem, OParlMeeting
from tests_e2e.conftest import ADMIN_PASSWORD as PASSWORD
from tests_e2e.conftest import BrowserProblems


def _welt(admin: Any, ergebnis: str) -> dict[str, Any]:
    """„Radweg“ im Ausschuss beraten (vorgestern, Zustimmung), nun im Rat."""
    org = admin.organization
    ris = Ratsinfo("durchlauf")
    org.body = ris.body
    org.save(update_fields=["body"])
    ausschuss = ris.sitzung(ris.gremium("Ausschuss für Umwelt und Verkehr"), 4)
    rat = ris.sitzung(ris.gremium("Rat", "Rat"), 9)
    vorlage = ris.vorlage("Radweg Hauptstraße")
    vorher, nachher = ris.beraten(vorlage, ausschuss), ris.beraten(vorlage, rat)
    assert vorher is not None and nachher is not None
    save_position(
        org, ausschuss, vorher, admin, {"position": "for", "reasoning": "Der Radweg schließt die Lücke zur Schule."}
    )
    OParlMeeting.objects.filter(pk=ausschuss.pk).update(start=timezone.now() - timedelta(days=2))
    OParlAgendaItem.objects.filter(pk=vorher.pk).update(result=ergebnis)
    abgleich.abgleichen(org)
    return {"ausschuss": ausschuss, "rat": rat, "vorher": vorher, "nachher": nachher}


def _adresse(admin: Any, sitzung: Any, punkt: Any) -> str:
    return f"/work/{admin.organization.slug}/meetings/{sitzung.pk}/prepare/#top-{punkt.pk}"


def test_position_wandert_mit_und_rede_wird_aufgabe(
    page: Any, goto: Any, login: Any, admin: Any, problems: BrowserProblems, screenshot: Any, axe: Any, dark_mode: Any
) -> None:
    welt = _welt(admin, "einstimmig beschlossen")
    page.set_viewport_size({"width": 1440, "height": 900})
    login(admin.user.email, PASSWORD)
    goto(_adresse(admin, welt["rat"], welt["nachher"]))
    zeile = page.get_by_test_id("vb-vorschlag")
    expect(zeile).to_contain_text("Zustimmung")
    expect(zeile).to_contain_text("Ausschuss für Umwelt und Verkehr")
    screenshot("durchlauf-vorschlag")
    dark_mode(True)
    screenshot("durchlauf-vorschlag-dunkel")
    dark_mode(False)
    page.set_viewport_size({"width": 390, "height": 844})
    screenshot("durchlauf-vorschlag-mobil")
    page.set_viewport_size({"width": 1440, "height": 900})
    befunde = axe()
    assert not befunde.failing, befunde.describe()
    zeile.get_by_role("button", name="Übernehmen").click()
    expect(zeile).to_have_count(0)
    expect(page.get_by_role("radio", name="Zustimmung")).to_be_checked()
    page.locator("#reiter-begruendung").click()
    expect(page.locator("#reasoning-input")).to_have_value("Der Radweg schließt die Lücke zur Schule.")
    page.locator("#reiter-rede").click()
    with page.expect_response(lambda r: "/position/" in r.url and r.request.method == "POST"):
        page.get_by_label("Es redet").select_option(str(admin.pk))
    screenshot("durchlauf-redner")
    befunde = axe()
    assert not befunde.failing, befunde.describe()
    position = AgendaItemPosition.objects.get(agenda_item=welt["nachher"])
    assert (position.position, position.carry_state, position.speaker_id) == ("for", "adopted", admin.pk)
    task = Task.objects.get(anlass=Task.ANLASS_REDE)
    goto(f"/work/{admin.organization.slug}/tasks/?open={task.pk}")
    expect(page.get_by_text("Work hat die Aufgabe erstellt")).to_be_visible()
    screenshot("durchlauf-aufgabe")
    problems.assert_clean("Durchlauf")


def test_abweichendes_ergebnis_bestaetigen(
    page: Any, goto: Any, login: Any, admin: Any, problems: BrowserProblems, screenshot: Any, axe: Any
) -> None:
    welt = _welt(admin, "mehrheitlich abgelehnt")
    page.set_viewport_size({"width": 1440, "height": 900})
    login(admin.user.email, PASSWORD)
    goto(_adresse(admin, welt["ausschuss"], welt["vorher"]))
    zeile = page.get_by_test_id("vb-abweichung")
    expect(zeile).to_contain_text("Abgelehnt, unsere Position war Zustimmung")
    page.locator("#reiter-begruendung").click()
    expect(page.locator("#outcome-select")).to_have_value("rejected")
    expect(page.locator("label[for=outcome-select]")).to_contain_text("aus dem Ratsinformationssystem")
    screenshot("durchlauf-abweichung")
    befunde = axe()
    assert not befunde.failing, befunde.describe()
    zeile.get_by_role("button", name="Zur Kenntnis genommen").click()
    expect(zeile).to_have_count(0)
    assert AgendaItemPosition.objects.get(agenda_item=welt["vorher"]).deviation == "acknowledged"
    problems.assert_clean("Abweichung")


def test_schalter_der_ablaeufe(page: Any, goto: Any, login: Any, admin: Any, screenshot: Any, axe: Any) -> None:
    page.set_viewport_size({"width": 1440, "height": 900})
    login(admin.user.email, PASSWORD)
    goto(f"/work/{admin.organization.slug}/organization/faction-settings/")
    abschnitt = page.locator("#einst-vorschlaege")
    abschnitt.scroll_into_view_if_needed()
    schalter = abschnitt.get_by_role("switch")
    expect(schalter).to_have_count(5)
    with page.expect_response(lambda r: r.request.method == "POST"):
        abschnitt.get_by_role("switch", name="Position ins nächste Gremium mitnehmen").uncheck()
    screenshot("durchlauf-schalter")
    befunde = axe()
    assert not befunde.failing, befunde.describe()
    admin.organization.refresh_from_db()
    assert admin.organization.settings["faction"]["carry_positions"] is False
