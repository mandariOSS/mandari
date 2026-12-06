# SPDX-License-Identifier: AGPL-3.0-or-later
"""
„Vorlagen in die Tagesordnung importieren“ (Issue #1819) im Browser: Punkt einer Ratssitzung wählen, mit
„Änderungsantrag vorbereiten“ wechselt er in den nichtöffentlichen Teil; die Auswahl bleibt beim Wechsel „Nach Gremium“
erhalten, dort eine Vorlage ohne Sitzung dazuwählen und beides importieren: zwei TOPs, Entwurf und Aufgabe. Dazu
Screenshots des Dialogs bei 1920 und 390 Pixeln Breite.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from django.utils import timezone
from playwright.sync_api import expect

from apps.work.faction.models import FactionAgendaItem, FactionAttendance, FactionMeeting
from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlMeeting,
    OParlOrganization,
    OParlPaper,
    OParlSource,
)
from tests_e2e.conftest import ADMIN_PASSWORD as PASSWORD
from tests_e2e.conftest import BrowserProblems, wait_for_component


def _welt(admin: Any) -> dict[str, Any]:
    organisation = admin.organization
    admin.is_sworn_in = True
    admin.save(update_fields=["is_sworn_in"])
    source = OParlSource.objects.create(name="Test-RIS", url="https://ris.example.org/system")
    body = OParlBody.objects.create(external_id="https://ris.example.org/body/1", source=source, name="Stadt A")
    organisation.work_new_design = True
    organisation.body = body
    organisation.save(update_fields=["work_new_design", "body"])
    meeting = FactionMeeting.objects.create(
        organization=organisation,
        title="Fraktionssitzung E2E",
        start=timezone.make_aware(datetime(2030, 11, 3, 18, 0)),
        status="planned",
        created_by=admin,
    )
    for nr, titel in enumerate(("Beschlüsse", "Termine"), start=1):
        FactionAgendaItem.objects.create(meeting=meeting, number=str(nr), title=titel, order=nr)
    FactionAttendance.objects.create(meeting=meeting, membership=admin, status="invited")

    rat = OParlMeeting.objects.create(
        external_id="https://ris.example.org/meeting/1",
        body=body,
        name="Rat der Stadt",
        start=meeting.start + timedelta(days=2),
    )
    punkte = {}
    for nr, name in (("1", "Eröffnung"), ("2", "Jugendbeirat einrichten"), ("3", "Haushaltssatzung 2031")):
        punkte[nr] = OParlAgendaItem.objects.create(
            external_id=f"https://ris.example.org/item/{nr}", meeting=rat, number=nr, order=int(nr), name=name
        )
    for nr, ref in (("2", "A/2030/011"), ("3", "A/2030/012")):
        vorlage = OParlPaper.objects.create(
            external_id=f"https://ris.example.org/paper/{nr}",
            body=body,
            name=punkte[nr].name,
            reference=ref,
            paper_type="Beschlussvorlage",
        )
        OParlConsultation.objects.create(
            external_id=f"https://ris.example.org/consultation/{nr}",
            body=body,
            paper=vorlage,
            meeting_external_id=rat.external_id,
            agenda_item_external_id=punkte[nr].external_id,
        )
    ausschuss = OParlOrganization.objects.create(
        external_id="https://ris.example.org/organization/7", body=body, name="Jugendhilfeausschuss"
    )
    offen = OParlPaper.objects.create(
        external_id="https://ris.example.org/paper/9",
        body=body,
        name="Kita-Ausbau Nord",
        reference="A/2030/020",
        paper_type="Beschlussvorlage",
        date=timezone.localdate(),
    )
    OParlConsultation.objects.create(
        external_id="https://ris.example.org/consultation/9",
        body=body,
        paper=offen,
        role="Vorberatung",
        raw_json={"organization": [ausschuss.external_id]},
    )
    return {"meeting": meeting, "punkt": punkte["2"], "offen": offen}


def _dialog_oeffnen(page: Any, goto: Any, login: Any, admin: Any, meeting: FactionMeeting, breite: int) -> Any:
    page.set_viewport_size({"width": breite, "height": 1080 if breite > 600 else 844})
    login(admin.user.email, PASSWORD)
    goto(f"/work/{admin.organization.slug}/faction/{meeting.id}/")
    wait_for_component(page, "fsTagesordnung")
    page.get_by_test_id("fs-ris-oeffnen").click()
    dialog = page.locator("#fs-ris")
    expect(dialog.get_by_test_id("fs-vi-suche")).to_be_visible()
    wait_for_component(page, "fsVorlagenImport")
    return dialog


def test_vorlagen_suchen_waehlen_und_mit_aenderungsantrag_importieren(
    page: Any, goto: Any, login: Any, admin: Any, problems: BrowserProblems, screenshot: Any
) -> None:
    from apps.work.motions.models import Motion
    from apps.work.tasks.models import Task

    welt = _welt(admin)
    meeting, punkt, offen = welt["meeting"], welt["punkt"], welt["offen"]
    dialog = _dialog_oeffnen(page, goto, login, admin, meeting, 1920)

    # Sitzung: Punkt wählen, „Änderungsantrag vorbereiten“ schaltet in den nichtöffentlichen Teil
    zeile = dialog.locator(f'[data-schluessel="t:{punkt.pk}"]')
    zeile.get_by_role("checkbox").first.check()
    zeile.get_by_label("Änderungsantrag vorbereiten").check()
    expect(zeile.get_by_role("button", name="Nichtöffentlich")).to_have_attribute("aria-pressed", "true")
    expect(dialog.get_by_test_id("fs-vi-importieren")).to_have_text("1 importieren")

    # Suche in der Sitzung nach der Nummer
    dialog.get_by_test_id("fs-vi-suche").fill("A/2030/012")
    expect(dialog.locator(".fs-vi-zeile")).to_have_count(1)
    expect(dialog.locator(".fs-vi-zeile")).to_contain_text("Haushaltssatzung 2031")
    dialog.get_by_test_id("fs-vi-suche").fill("")
    expect(dialog.locator(".fs-vi-zeile")).to_have_count(3)

    # Nach Gremium: die Auswahl bleibt, die Vorlage ohne Sitzung steht unter „Noch ohne Tagesordnung“
    dialog.get_by_test_id("fs-vi-nach-gremium").click()
    expect(dialog.get_by_text("Noch ohne Tagesordnung", exact=True)).to_be_visible()
    expect(dialog.locator(f'[data-schluessel="t:{punkt.pk}"] input[name="wahl"]')).to_be_checked()
    ohne = dialog.locator(f'[data-schluessel="v:{offen.pk}"]')
    expect(ohne).to_contain_text("Jugendhilfeausschuss, Sitzung noch offen")
    ohne.get_by_role("checkbox").first.check()
    expect(dialog.get_by_test_id("fs-vi-importieren")).to_have_text("2 importieren")
    expect(dialog.locator(".fs-vi-stand")).to_contain_text("2 gewählt, davon 1 mit Änderungsantrag.")
    screenshot("vorlagen_import_1920")

    dialog.get_by_test_id("fs-vi-importieren").click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Entwurf und Aufgabe für einen Änderungsantrag sind angelegt.")).to_be_visible()

    top = FactionAgendaItem.objects.get(meeting=meeting, related_agenda_item=punkt)
    assert top.visibility == "internal"
    neu = FactionAgendaItem.objects.get(meeting=meeting, related_papers=offen)
    assert neu.visibility == "public" and neu.related_agenda_item_id is None
    antrag = Motion.objects.get(parent_paper__reference="A/2030/011")
    assert list(top.related_motions.all()) == [antrag]
    assert Task.objects.filter(related_motion=antrag, assigned_to=admin).exists()


def test_vorlagen_import_auf_dem_handy(
    page: Any, goto: Any, login: Any, admin: Any, problems: BrowserProblems, screenshot: Any
) -> None:
    welt = _welt(admin)
    dialog = _dialog_oeffnen(page, goto, login, admin, welt["meeting"], 390)
    zeile = dialog.locator(f'[data-schluessel="t:{welt["punkt"].pk}"]')
    zeile.get_by_role("checkbox").first.check()
    expect(zeile.get_by_label("Änderungsantrag vorbereiten")).to_be_visible()
    # Keine waagerechte Scrollleiste im Dialog
    breite = page.evaluate(
        "() => { const d = document.querySelector('#fs-ris'); return d.scrollWidth - d.clientWidth }"
    )
    assert breite <= 1
    screenshot("vorlagen_import_390")
