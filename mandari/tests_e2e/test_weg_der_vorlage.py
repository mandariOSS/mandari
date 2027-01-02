# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Der Weg einer Vorlage (Issue #1855) im Browser: Reiter „Beratungsverlauf“ mit vertagter Beratung, neuer Fassung und dem
Punkt am Reiter, dieselben Stationen auf der Seite des Vorgangs, derselbe Stand im TOP der laufenden Fraktionssitzung.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.utils import timezone
from playwright.sync_api import expect

from apps.work.faction.models import FactionAgendaItem, FactionMeeting
from apps.work.faction.tests.ratsinfo import Ratsinfo
from apps.work.meetings.services import save_position
from insight_core.models import OParlAgendaItem, OParlConsultation, OParlPaper
from tests_e2e.conftest import ADMIN_PASSWORD as PASSWORD
from tests_e2e.conftest import BrowserProblems


def _welt(admin: Any) -> dict[str, Any]:
    """„Radweg“: im Verkehrsausschuss vertagt, dort zwei Wochen später empfohlen, dann ergänzt, nun im Rat."""
    org = admin.organization
    ris = Ratsinfo("weg")
    org.body = ris.body
    org.save(update_fields=["body"])
    heute = timezone.localdate()
    ausschuss = ris.gremium("Ausschuss für Umwelt und Verkehr")
    erste, zweite = ris.sitzung(ausschuss, -28), ris.sitzung(ausschuss, -14)
    rat = ris.sitzung(ris.gremium("Rat", "Rat"), 9)
    vorlage = ris.vorlage("Radweg Hauptstraße")
    punkte = [ris.beraten(vorlage, sitzung) for sitzung in (erste, zweite, rat)]
    vertagt, empfohlen, im_rat = punkte
    assert vertagt is not None and empfohlen is not None and im_rat is not None
    OParlAgendaItem.objects.filter(pk=vertagt.pk).update(result="vertagt")
    OParlAgendaItem.objects.filter(pk=empfohlen.pk).update(result="einstimmig empfohlen")
    OParlConsultation.objects.update(role="Vorberatung")
    OParlConsultation.objects.filter(agenda_item_external_id=im_rat.external_id).update(
        role="Entscheidung", authoritative=True
    )
    ergaenzung = ris.vorlage("Radweg Hauptstraße, breitere Einmündung")
    OParlPaper.objects.filter(pk=ergaenzung.pk).update(
        paper_type="Ergänzungsvorlage", date=heute - timedelta(days=6), reference="V/11/1"
    )
    OParlPaper.objects.filter(pk=vorlage.pk).update(
        date=heute - timedelta(days=40), raw_json={"subordinatedPaper": [ergaenzung.external_id]}
    )
    save_position(
        org,
        zweite,
        empfohlen,
        admin,
        {"position": "for", "reasoning": "Der Radweg schließt die Lücke zur Schule.", "speaker": str(admin.pk)},
    )
    return {"ris": ris, "vorlage": vorlage, "rat": rat, "im_rat": im_rat}


def test_reiter_und_vorgang_zeigen_denselben_weg(
    page: Any, goto: Any, login: Any, admin: Any, problems: BrowserProblems, screenshot: Any, axe: Any, dark_mode: Any
) -> None:
    welt = _welt(admin)
    slug = admin.organization.slug
    page.set_viewport_size({"width": 1440, "height": 900})
    login(admin.user.email, PASSWORD)
    vorbereitung = f"/work/{slug}/meetings/{welt['rat'].pk}/prepare/#top-{welt['im_rat'].pk}"
    goto(vorbereitung)
    page.locator("#reiter-verlauf").click()
    stationen = page.locator(".vb-station")
    expect(stationen).to_have_count(5)
    expect(stationen.nth(1)).to_contain_text("vertagt")
    expect(stationen.nth(2)).to_contain_text("Position der Fraktion: Zustimmung")
    expect(stationen.nth(2)).to_contain_text(f"Rede: {admin.user.get_display_name()}")
    expect(stationen.nth(3)).to_contain_text("bezieht sich auf die frühere Fassung")
    expect(stationen.nth(4)).to_contain_text("diese Sitzung")
    stand = page.locator(".vb-weg-stand").inner_text().removeprefix("Stand:").strip()
    screenshot("weg-reiter")
    dark_mode(True)
    screenshot("weg-reiter-dunkel")
    dark_mode(False)
    page.set_viewport_size({"width": 390, "height": 844})
    page.locator("#feld-verlauf .vb-weg").scroll_into_view_if_needed()
    screenshot("weg-reiter-mobil")
    page.set_viewport_size({"width": 1440, "height": 900})
    befunde = axe()
    assert not befunde.failing, befunde.describe()

    # Kommt nach dem Öffnen eine Beratung dazu, meldet das ein Punkt am Reiter; das Öffnen nimmt ihn weg
    hinweis = page.locator("#reiter-verlauf .sr-only")
    expect(hinweis).to_be_hidden()
    welt["ris"].beraten(welt["vorlage"], welt["ris"].sitzung(welt["ris"].gremium("Hauptausschuss"), 5))
    page.locator("#reiter-notiz").click()
    page.reload()
    expect(hinweis).to_have_text("neue Beratung")
    page.locator("#reiter-verlauf").click()
    expect(stationen).to_have_count(6)
    expect(hinweis).to_be_hidden()

    goto(f"/work/{slug}/ris/papers/{welt['vorlage'].pk}/")
    verlauf = page.get_by_test_id("vorgang-verlauf")
    expect(verlauf).to_contain_text("Beschlussvorlage eingebracht")
    expect(verlauf).to_contain_text("Ergänzungsvorlage")
    expect(page.get_by_test_id("vorgang-stand")).to_contain_text(stand.split(". Nächste")[0])
    screenshot("weg-vorgang")
    page.set_viewport_size({"width": 390, "height": 844})
    verlauf.scroll_into_view_if_needed()
    screenshot("weg-vorgang-mobil")
    befunde = axe()
    assert not befunde.failing, befunde.describe()
    problems.assert_clean("Weg der Vorlage")


def test_stand_im_top_der_fraktionssitzung(
    page: Any, goto: Any, login: Any, admin: Any, problems: BrowserProblems, screenshot: Any, axe: Any
) -> None:
    welt = _welt(admin)
    sitzung = FactionMeeting.objects.create(
        organization=admin.organization, title="Fraktionssitzung", start=timezone.now(), status="ongoing"
    )
    top = FactionAgendaItem.objects.create(
        meeting=sitzung, title="Radweg Hauptstraße", number="1", related_agenda_item=welt["im_rat"]
    )
    page.set_viewport_size({"width": 1440, "height": 900})
    login(admin.user.email, PASSWORD)
    goto(f"/work/{admin.organization.slug}/faction/{sitzung.pk}/?top={top.pk}")
    expect(page.get_by_test_id("fs-top-stand")).to_contain_text("im Ausschuss für Umwelt und Verkehr")
    screenshot("weg-fraktionssitzung")
    page.set_viewport_size({"width": 390, "height": 844})
    screenshot("weg-fraktionssitzung-mobil")
    befunde = axe()
    assert not befunde.failing, befunde.describe()
    problems.assert_clean("Stand im TOP")
