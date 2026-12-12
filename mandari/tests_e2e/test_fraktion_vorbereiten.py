# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Tagesordnung der Fraktionssitzung vor der Sitzung (Issue #1071) im Browser: Ziehen am Griff, Verschieben mit den
Pfeiltasten am Griff (Fokus bleibt, Ansage), Ein- und Ausrücken als Unterpunkt (Issue #1285) und sofort speichern von Titel und Beschreibung beim Verlassen des Felds,
auch wenn der Server kurz nicht erreichbar ist (Eingabe bleibt im Browser, wird erneut gesendet).
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from django.utils import timezone
from playwright.sync_api import expect

from apps.common.feldverschluesselung import pks_wo
from apps.work.faction.models import FactionAgendaItem, FactionAttendance, FactionMeeting
from tests_e2e.conftest import ADMIN_PASSWORD as PASSWORD
from tests_e2e.conftest import BrowserProblems, wait_for_component

SICHERUNGEN = "() => Object.keys(localStorage).filter((k) => k.startsWith('mandari.eingaben.'))"


def _sitzung(admin: Any) -> FactionMeeting:
    organisation = admin.organization
    organisation.work_new_design = True
    organisation.save(update_fields=["work_new_design"])
    meeting = FactionMeeting.objects.create(
        organization=organisation,
        title="Fraktionssitzung E2E",
        start=timezone.make_aware(datetime(2030, 11, 3, 18, 0)),
        status="planned",
        created_by=admin,
    )
    for nr, titel in enumerate(("Haushalt 2031", "Verkehr", "Presse"), start=1):
        FactionAgendaItem.objects.create(meeting=meeting, number=str(nr), title=titel, order=nr)
    FactionAttendance.objects.create(meeting=meeting, membership=admin, status="invited")
    return meeting


def _titel(meeting: FactionMeeting) -> list[str]:
    return list(
        FactionAgendaItem.objects.filter(meeting=meeting, parent__isnull=True)
        .order_by("order")
        .values_list("title", flat=True)
    )


def _oeffnen(page: Any, goto: Any, login: Any, admin: Any, meeting: FactionMeeting, top: str = "") -> None:
    page.set_viewport_size({"width": 1440, "height": 900})
    login(admin.user.email, PASSWORD)
    goto(f"/work/{admin.organization.slug}/faction/{meeting.id}/" + (f"?ansicht=tagesordnung&top={top}" if top else ""))
    wait_for_component(page, "fsTagesordnung")


def test_tops_ziehen_und_mit_pfeiltasten_verschieben(
    page: Any, goto: Any, login: Any, admin: Any, problems: BrowserProblems, screenshot: Any
) -> None:
    meeting = _sitzung(admin)
    _oeffnen(page, goto, login, admin, meeting)
    presse = FactionAgendaItem.objects.get(
        pk__in=pks_wo(FactionAgendaItem.objects.filter(meeting=meeting), "title", lambda w: w == ("Presse"))
    )

    # Tastatur: Griff fokussieren, Pfeil hoch – der Fokus bleibt am Griff, die Ansage nennt die neue Nummer
    griff = page.locator(f'[data-griff="{presse.pk}"]')
    griff.focus()
    page.keyboard.press("ArrowUp")
    expect(page.locator(".fs-teil").first.locator(".fs-top-titel").nth(1)).to_have_text("Presse")
    expect(page.locator(f'[data-griff="{presse.pk}"]')).to_be_focused()
    expect(page.locator("[x-text='ansage']")).to_have_text("TOP verschoben, jetzt 2.")
    assert _titel(meeting) == ["Haushalt 2031", "Presse", "Verkehr"]

    # Maus: „Verkehr“ am Griff ganz nach oben ziehen
    verkehr = FactionAgendaItem.objects.get(
        pk__in=pks_wo(FactionAgendaItem.objects.filter(meeting=meeting), "title", lambda w: w == ("Verkehr"))
    )
    ziel = page.locator(
        f"#top-{FactionAgendaItem.objects.get(pk__in=pks_wo(FactionAgendaItem.objects.filter(meeting=meeting), 'title', lambda w: w == ('Haushalt 2031'))).pk}"
    )
    quelle = page.locator(f'[data-griff="{verkehr.pk}"]')
    quelle.hover()
    page.mouse.down()
    box = ziel.bounding_box()
    # Senkrecht ziehen: Wer weiter nach rechts geht, rückt den TOP ein (Issue #1285)
    page.mouse.move(box["x"] + 12, box["y"] + 4, steps=12)
    page.mouse.up()
    expect(page.locator(".fs-teil").first.locator(".fs-top-titel").first).to_have_text("Verkehr")
    # Die Antwort des Servers bringt die neuen Nummern
    expect(page.locator(f"#top-{verkehr.pk} .nr")).to_have_text("1")
    assert _titel(meeting) == ["Verkehr", "Haushalt 2031", "Presse"]
    nummern = dict(FactionAgendaItem.objects.filter(meeting=meeting).values_list("title", "number"))
    assert nummern == {"Verkehr": "1", "Haushalt 2031": "2", "Presse": "3"}
    screenshot("fraktion_vorbereiten_ziehen_1440")


def _ziehen(page: Any, griff: Any, ziel: Any) -> None:
    griff.hover()
    page.mouse.down()
    griff_box = griff.bounding_box()
    # Erst anheben, damit Sortable die Ablage vorbereitet und auch ein leerer Teil Höhe bekommt
    page.mouse.move(griff_box["x"] + 6, griff_box["y"] + 14, steps=4)
    expect(page.locator("[x-data^='fsTagesordnung']")).to_have_class(re.compile(r"\bfs-zieht\b"))
    box = ziel.bounding_box()
    # Auf Höhe des Griffs bleiben: Weiter rechts würde der TOP zum Unterpunkt (Issue #1285)
    page.mouse.move(griff_box["x"] + griff_box["width"] / 2, box["y"] + box["height"] / 2, steps=16)
    page.mouse.up()


def _seitwaerts(page: Any, griff: Any, dx: float) -> None:
    """Am Griff greifen und nur waagerecht ziehen (ohne Loslassen)."""
    griff.hover()
    box = griff.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.down()
    page.mouse.move(x + (4 if dx > 0 else -4), y + 2, steps=4)
    expect(page.locator("[x-data^='fsTagesordnung']")).to_have_class(re.compile(r"\bfs-zieht\b"))
    page.mouse.move(x + dx, y + 2, steps=12)


def test_top_zum_unterpunkt_machen_und_zurueck(
    page: Any, goto: Any, login: Any, admin: Any, problems: BrowserProblems, screenshot: Any
) -> None:
    """Issue #1285: nach rechts gezogen wird aus TOP 3 der Unterpunkt 2.1, nach links wieder TOP 3; Pfeiltasten."""
    meeting = _sitzung(admin)
    _oeffnen(page, goto, login, admin, meeting)
    verkehr = FactionAgendaItem.objects.get(
        pk__in=pks_wo(FactionAgendaItem.objects.filter(meeting=meeting), "title", lambda w: w == ("Verkehr"))
    )
    presse = FactionAgendaItem.objects.get(
        pk__in=pks_wo(FactionAgendaItem.objects.filter(meeting=meeting), "title", lambda w: w == ("Presse"))
    )
    # Die Zeile in der Liste; Sortable hängt beim Ziehen eine Kopie mit derselben id an body
    zeile = page.locator(f"ol.fs-tops > #top-{presse.pk}")

    # Nach rechts: Die Ablage rückt ein und zeigt die künftige Nummer
    _seitwaerts(page, page.locator(f'[data-griff="{presse.pk}"]'), 60)
    expect(zeile).to_have_attribute("data-ebene-neu", "1")
    expect(zeile.locator(".nr")).to_have_text("2.1")
    screenshot("fraktion_vorbereiten_unterpunkt_ziehen_1440")
    page.mouse.up()
    expect(zeile).to_have_class(re.compile(r"\bunter\b"))
    expect(zeile.locator(".nr")).to_have_text("2.1")
    presse.refresh_from_db()
    assert presse.parent_id == verkehr.pk and presse.number == "2.1"

    # Nach links: wieder ein eigener TOP
    _seitwaerts(page, page.locator(f'[data-griff="{presse.pk}"]'), -60)
    expect(zeile).to_have_attribute("data-ebene-neu", "0")
    expect(zeile.locator(".nr")).to_have_text("3")
    page.mouse.up()
    expect(zeile).not_to_have_class(re.compile(r"\bunter\b"))
    presse.refresh_from_db()
    assert presse.parent_id is None and presse.number == "3"

    # Tastatur: Pfeil rechts rückt unter den TOP darüber, Pfeil links wieder heraus; der Fokus bleibt am Griff
    page.locator(f'[data-griff="{verkehr.pk}"]').focus()
    page.keyboard.press("ArrowRight")
    expect(page.locator(f"#top-{verkehr.pk} .nr")).to_have_text("1.1")
    expect(page.locator(f'[data-griff="{verkehr.pk}"]')).to_be_focused()
    expect(page.locator("[x-text='ansage']")).to_have_text("TOP verschoben, jetzt 1.1.")
    assert FactionAgendaItem.objects.get(pk=presse.pk).number == "2"
    page.keyboard.press("ArrowLeft")
    expect(page.locator(f"#top-{verkehr.pk} .nr")).to_have_text("2")
    verkehr.refresh_from_db()
    assert verkehr.parent_id is None
    problems.assert_clean("TOP ein- und ausrücken")


def test_top_zwischen_oeffentlichem_und_nichtoeffentlichem_teil_ziehen(
    page: Any, goto: Any, login: Any, admin: Any, problems: BrowserProblems, screenshot: Any
) -> None:
    """Issue #1160: auch in einen leeren Teil; aus dem nichtöffentlichen Teil heraus erst nach der Rückfrage."""
    admin.is_sworn_in = True
    admin.save(update_fields=["is_sworn_in"])
    meeting = _sitzung(admin)
    _oeffnen(page, goto, login, admin, meeting)
    verkehr = FactionAgendaItem.objects.get(
        pk__in=pks_wo(FactionAgendaItem.objects.filter(meeting=meeting), "title", lambda w: w == ("Verkehr"))
    )

    # In den leeren nichtöffentlichen Teil
    _ziehen(page, page.locator(f'[data-griff="{verkehr.pk}"]'), page.locator('ol[data-teil="internal"]'))
    nichtoeffentlich = page.get_by_test_id("fs-teil-intern")
    expect(nichtoeffentlich.locator(f"#top-{verkehr.pk} .nr")).to_have_text("NÖ 1")
    verkehr.refresh_from_db()
    assert verkehr.visibility == "internal" and verkehr.number == "NÖ 1"
    expect(page.get_by_test_id("fs-teil-oeffentlich").locator(".fs-top-titel")).to_have_text(
        ["Haushalt 2031", "Presse"]
    )
    assert (
        FactionAgendaItem.objects.get(
            pk__in=pks_wo(FactionAgendaItem.objects.filter(meeting=meeting), "title", lambda w: w == ("Presse"))
        ).number
        == "2"
    )
    screenshot("fraktion_vorbereiten_teil_wechseln_1440")

    # Zurück in den öffentlichen Teil: Abbrechen lässt ihn, wo er ist
    wait_for_component(page, "fsTagesordnung")
    ziel = page.get_by_test_id("fs-teil-oeffentlich").locator(".fs-top").first
    _ziehen(page, page.locator(f'[data-griff="{verkehr.pk}"]'), ziel)
    expect(page.get_by_text("auch Nicht-Vereidigte")).to_be_visible()
    screenshot("fraktion_vorbereiten_teil_rueckfrage_1440")
    page.get_by_role("button", name="Abbrechen", exact=True).click()
    expect(nichtoeffentlich.locator(f"#top-{verkehr.pk}")).to_be_visible()
    verkehr.refresh_from_db()
    assert verkehr.visibility == "internal"

    # Mit Bestätigung
    wait_for_component(page, "fsTagesordnung")
    ziel = page.get_by_test_id("fs-teil-oeffentlich").locator(".fs-top").first
    _ziehen(page, page.locator(f'[data-griff="{verkehr.pk}"]'), ziel)
    page.get_by_role("button", name="Verschieben", exact=True).click()
    # Die Zeile liegt schon dort, erst die Antwort des Servers bringt die neue Nummer
    expect(page.get_by_test_id("fs-teil-oeffentlich").locator(f"#top-{verkehr.pk} .nr")).to_have_text(
        re.compile(r"^\d+$")
    )
    verkehr.refresh_from_db()
    assert verkehr.visibility == "public"
    problems.assert_clean("TOP zwischen den Teilen ziehen")


def test_titel_und_beschreibung_sofort_speichern_auch_nach_stoerung(
    page: Any, goto: Any, login: Any, admin: Any, problems: BrowserProblems, screenshot: Any
) -> None:
    meeting = _sitzung(admin)
    verkehr = FactionAgendaItem.objects.get(
        pk__in=pks_wo(FactionAgendaItem.objects.filter(meeting=meeting), "title", lambda w: w == ("Verkehr"))
    )
    _oeffnen(page, goto, login, admin, meeting, top=str(verkehr.pk))

    titel = page.locator(f"#ti-{verkehr.pk}")
    titel.fill("Verkehr und Radwege")
    titel.press("Tab")
    expect(page.get_by_test_id("fs-speicherstand").get_by_text("Gespeichert", exact=True)).to_be_visible()
    expect(page.locator(f"#top-{verkehr.pk} .fs-top-titel")).to_have_text("Verkehr und Radwege")
    verkehr.refresh_from_db()
    assert verkehr.title == "Verkehr und Radwege"

    # Server nicht erreichbar: Eingabe bleibt im Browser und geht nach der Störung raus
    ziel = f"**/item/{verkehr.pk}/felder/"
    page.route(ziel, lambda route: route.abort("connectionrefused"))
    beschreibung = page.locator(f"#b-{verkehr.pk}")
    beschreibung.fill("Antrag Tempo 30 vorbereiten")
    page.locator(f"#ti-{verkehr.pk}").focus()
    expect(page.get_by_test_id("fs-speicherstand").get_by_text("Work versucht es erneut")).to_be_visible()
    page.wait_for_function(
        f"() => ({SICHERUNGEN})().some((k) => localStorage.getItem(k).includes('Tempo 30'))", timeout=10000
    )
    screenshot("fraktion_vorbereiten_stoerung_1440")
    page.unroute(ziel)
    page.get_by_test_id("fs-speicherstand").get_by_role("button", name="Erneut versuchen").click()
    expect(page.get_by_test_id("fs-speicherstand").get_by_text("Gespeichert", exact=True)).to_be_visible(timeout=15000)
    verkehr.refresh_from_db()
    assert verkehr.get_description_decrypted() == "Antrag Tempo 30 vorbereiten"
    page.wait_for_function(f"() => ({SICHERUNGEN})().length === 0", timeout=10000)
