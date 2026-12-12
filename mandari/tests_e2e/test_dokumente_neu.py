# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Dokumente im neuen Erscheinungsbild im Browser (Issue #951, Teilpaket 1).

- Liste: Ordner anlegen über den gemeinsamen Dialog (Escape schließt, Fokus kehrt zurück), Ansicht Tabelle/Kacheln,
  Mehrfachauswahl verschiebt in einen Ordner, ganze Zeile öffnet den Editor, Filter sendet bei Auswahl ab.
- Wie in einem Cloud-Speicher (Issue #1820): Teilen aus dem Menü der Zeile, Ziehen auf einen Ordner, Unterordner im
  geöffneten Ordner, alle auswählen und in den Papierkorb, im Papierkorb die Auswahl wiederherstellen.
- Neues Dokument: „Weiter zum Editor“ erst mit Titel, Standardvorlage der gewählten Art (createMotion über das
  Feldmodell der Bausteine), Anlegen führt in den Editor.
- Alle sechs Seiten: axe ohne kritische/schwere Befunde, kein waagerechtes Überlaufen bei 1280, 1920 und 390 px.
"""

from __future__ import annotations

from typing import Any

import pytest

from apps.common.feldverschluesselung import pks_wo
from apps.common.tests.factories import MembershipFactory, UserFactory
from apps.work.motions.models import (
    DocumentFolder,
    Motion,
    MotionShare,
    MotionTemplate,
    MotionType,
    OrganizationLetterhead,
)
from tests_e2e.conftest import ADMIN_PASSWORD, BrowserProblems, wait_for_bundle

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def vorsitz(admin: Any) -> Any:
    org = admin.organization
    org.work_new_design = True
    org.save(update_fields=["work_new_design"])
    Motion.objects.create(organization=org, author=admin, title="Antrag: Musterweg (Demo)", visibility="organization")
    return admin


def _anmelden(page: Any, live_server: Any, membership: Any) -> None:
    page.goto(f"{live_server.url}/accounts/login/")
    wait_for_bundle(page)
    page.fill("input[name=email]", membership.user.email)
    page.fill("input[name=password]", ADMIN_PASSWORD)
    page.click("button[type=submit]")
    page.wait_for_load_state("networkidle")


def test_liste_ordner_ansicht_und_verschieben(
    page: Any, live_server: Any, vorsitz: Any, problems: BrowserProblems
) -> None:
    page.set_viewport_size({"width": 1440, "height": 900})
    _anmelden(page, live_server, vorsitz)
    page.goto(f"{live_server.url}/work/{vorsitz.organization.slug}/documents/")
    wait_for_bundle(page)
    expect(page.locator('main[data-gestaltung="neu"]')).to_have_count(1)

    # Ordner anlegen: gemeinsamer Dialog, Escape schließt ihn
    ordner = page.get_by_role("complementary", name="Ordner")
    knopf = ordner.get_by_role("button", name="Ordner anlegen")
    knopf.click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("Neuer Ordner")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    knopf.click()
    dialog.get_by_label("Name").fill("Haushalt 2027")
    dialog.get_by_role("button", name="Ordner anlegen").click()
    page.wait_for_load_state("networkidle")
    assert DocumentFolder.objects.filter(
        pk__in=pks_wo(
            DocumentFolder.objects.filter(organization=vorsitz.organization), "name", lambda w: w == ("Haushalt 2027")
        )
    ).exists()
    expect(ordner).to_contain_text("Haushalt 2027")

    page.goto(f"{live_server.url}/work/{vorsitz.organization.slug}/documents/")
    wait_for_bundle(page)

    # Ansicht: Kacheln und zurück (gemerkt in localStorage)
    tabelle, kacheln = page.get_by_test_id("dokumente-tabelle"), page.get_by_test_id("dokumente-kacheln")
    expect(tabelle).to_be_visible()
    page.get_by_role("button", name="Kacheln").click()
    expect(kacheln).to_be_visible()
    expect(tabelle).to_be_hidden()
    page.get_by_role("button", name="Tabelle").click()
    expect(tabelle).to_be_visible()

    # Mehrfachauswahl: verschieben in den neuen Ordner (Dialog „Verschieben nach“, Issue #1820)
    tabelle.get_by_label("„Antrag: Musterweg (Demo)“ auswählen").check()
    leiste = page.get_by_role("region", name="Auswahl", exact=True)
    expect(leiste).to_contain_text("1 ausgewählt")
    leiste.get_by_role("button", name="Verschieben nach …").click()
    verschieben = page.get_by_test_id("verschieben-dialog")
    expect(verschieben).to_be_visible()
    verschieben.get_by_label("Haushalt 2027").check()
    with page.expect_response(lambda r: "move-to-folder" in r.url) as antwort:
        verschieben.get_by_role("button", name="Hierher verschieben").click()
    assert antwort.value.ok, antwort.value.status
    page.wait_for_load_state("networkidle")
    antrag = Motion.objects.get(
        pk__in=pks_wo(Motion.objects.filter(), "title", lambda w: w == "Antrag: Musterweg (Demo)")
    )
    assert antrag.folder is not None and antrag.folder.name == "Haushalt 2027"

    # Filter senden bei Auswahl ab und behalten die Auswahl
    page.locator("#filter-status").select_option("draft")
    page.wait_for_url("**status=draft**")
    expect(page.locator("#filter-status")).to_have_value("draft")

    # Die ganze Zeile öffnet den Editor
    page.goto(f"{live_server.url}/work/{vorsitz.organization.slug}/documents/")
    wait_for_bundle(page)
    page.get_by_test_id("dokumente-tabelle").locator("tbody tr").first.locator("td").nth(2).click()
    page.wait_for_url(f"**/documents/{antrag.id}/**")
    problems.assert_clean("Dokumentenliste")


def test_ordner_menue_in_der_letzten_zeile_ganz_sichtbar(page: Any, live_server: Any, vorsitz: Any) -> None:
    """Das Menü der Zeile ragt über die Tabelle hinaus und wird nicht abgeschnitten (#1018, seit #1820 mit allen Aktionen)."""
    for name in ("Haushalt 2027", "Verkehr", "Schule"):
        DocumentFolder.objects.create(organization=vorsitz.organization, name=name, created_by=vorsitz)
    page.set_viewport_size({"width": 1440, "height": 900})
    _anmelden(page, live_server, vorsitz)
    page.goto(f"{live_server.url}/work/{vorsitz.organization.slug}/documents/")
    wait_for_bundle(page)

    tabelle = page.get_by_test_id("dokumente-tabelle")
    tabelle.get_by_role("button", name="Aktionen für „Antrag: Musterweg (Demo)“").click()
    menue = tabelle.get_by_role("menu", name="Aktionen für „Antrag: Musterweg (Demo)“")
    expect(menue).to_be_visible()
    expect(menue.get_by_role("menuitem", name="In den Papierkorb")).to_be_visible()
    # Was am unteren Rand des Menüs zu sehen ist, gehört zum Menü (abgeschnitten läge dort die Seite darunter)
    sichtbar = menue.evaluate(
        """(el) => {
            const r = el.getBoundingClientRect()
            const punkt = document.elementFromPoint(r.left + r.width / 2, r.bottom - 4)
            return r.bottom <= window.innerHeight && !!punkt && el.contains(punkt)
        }"""
    )
    assert sichtbar, "das Ordner-Menü wird abgeschnitten"


def test_ablage_wie_cloud_speicher(page: Any, live_server: Any, vorsitz: Any, problems: BrowserProblems) -> None:
    """Teilen aus dem Menü, Ziehen auf einen Ordner, Unterordner, Entf/Escape, Papierkorb, wiederherstellen (#1820)."""
    org = vorsitz.organization
    haushalt = DocumentFolder.objects.create(organization=org, name="Haushalt", created_by=vorsitz)
    DocumentFolder.objects.create(organization=org, name="Anträge 2027", parent=haushalt, created_by=vorsitz)
    gast = MembershipFactory(  # type: ignore[no-untyped-call]
        user=UserFactory(email="gast@example.org"),  # type: ignore[no-untyped-call]
        organization=org,
        is_guest=True,
    )
    antrag = Motion.objects.get(organization=org)
    liste = f"{live_server.url}/work/{org.slug}/documents/"
    page.set_viewport_size({"width": 1440, "height": 900})
    _anmelden(page, live_server, vorsitz)
    page.goto(liste)
    wait_for_bundle(page)
    tabelle = page.get_by_test_id("dokumente-tabelle")

    # Teilen aus dem Menü der Zeile: Gast hinzufügen; „Fertig“ lädt die Liste nach der Änderung neu
    tabelle.get_by_role("button", name="Aktionen für „Antrag: Musterweg (Demo)“").click()
    page.get_by_role("menuitem", name="Teilen …").click()
    teilen = page.get_by_test_id("teilen-dokument")
    expect(teilen).to_be_visible()
    expect(page.locator("#teilen-adresse")).to_be_focused()
    page.locator("#teilen-adresse").fill("gast@example.org")
    teilen.get_by_role("button", name="Freigeben").click()
    expect(page.get_by_test_id("teilen-meldung")).to_contain_text("Für gast@example.org freigegeben")
    assert MotionShare.objects.filter(motion=antrag, user=gast.user).exists()
    with page.expect_navigation():
        page.get_by_test_id("teilen-dokument").get_by_role("button", name="Fertig").click()
    wait_for_bundle(page)

    # Ziehen auf einen Ordner der Spalte
    zeile = page.get_by_test_id("dokumente-tabelle").locator("tr[data-dokument]").first
    ziel = page.get_by_role("complementary", name="Ordner").locator(f'[data-ziel-ordner="{haushalt.id}"]')
    with page.expect_response(lambda r: "move-to-folder" in r.url):
        zeile.drag_to(ziel)
    page.wait_for_load_state("networkidle")
    antrag.refresh_from_db()
    assert antrag.folder_id == haushalt.id

    # Geöffneter Ordner: Unterordner oben, darunter die eigenen Dokumente
    page.goto(f"{liste}?ordner={haushalt.id}")
    wait_for_bundle(page)
    expect(page.get_by_test_id("unterordner")).to_contain_text("Anträge 2027")
    expect(page.get_by_test_id("dokumente-tabelle")).to_contain_text("Antrag: Musterweg (Demo)")

    # Alle auswählen: Escape hebt die Auswahl auf, auch wenn der Fokus noch auf dem Kästchen liegt
    page.get_by_test_id("alle-auswaehlen").check()
    expect(page.get_by_test_id("auswahl-papierkorb")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.get_by_test_id("auswahl-papierkorb")).to_be_hidden()

    # Entf legt die Auswahl in den Papierkorb (mit Rückfrage)
    page.get_by_test_id("alle-auswaehlen").check()
    page.keyboard.press("Delete")
    with page.expect_navigation():
        page.get_by_role("alertdialog").get_by_role("button", name="In den Papierkorb").click()
    antrag.refresh_from_db()
    assert antrag.deleted_at is not None

    # Papierkorb: Auswahl wiederherstellen
    page.goto(f"{liste}trash/")
    wait_for_bundle(page)
    page.locator("#papierkorb-alle").check()
    page.get_by_test_id("papierkorb-auswahl").get_by_role("button", name="Wiederherstellen").click()
    with page.expect_navigation():
        page.get_by_role("alertdialog").get_by_role("button", name="Wiederherstellen").click()
    antrag.refresh_from_db()
    assert antrag.deleted_at is None
    problems.assert_clean("Ablage wie Cloud-Speicher")


def test_neues_dokument_mit_standardvorlage(
    page: Any, live_server: Any, vorsitz: Any, problems: BrowserProblems
) -> None:
    org = vorsitz.organization
    art = MotionType.objects.create(organization=org, name="Anfrage", slug="anfrage", is_default=True)
    MotionTemplate.objects.create(
        organization=org, name="Anfrage kurz", motion_type=art, is_default=True, content_template="<p>Frage</p>"
    )
    page.set_viewport_size({"width": 1440, "height": 900})
    _anmelden(page, live_server, vorsitz)
    page.goto(f"{live_server.url}/work/{org.slug}/documents/create/")
    wait_for_bundle(page)

    weiter = page.get_by_role("button", name="Weiter zum Editor")
    expect(weiter).to_be_disabled()
    expect(page.locator("#template")).to_have_value(str(MotionTemplate.objects.get().id))
    expect(page.get_by_test_id("vorlage-angaben")).to_contain_text("Art: Anfrage")
    page.locator("#title").fill("Anfrage zur Straßenbeleuchtung")
    expect(weiter).to_be_enabled()
    weiter.click()
    page.wait_for_url("**/documents/*/")
    neu = Motion.objects.get(
        pk__in=pks_wo(Motion.objects.filter(), "title", lambda w: w == "Anfrage zur Straßenbeleuchtung")
    )
    assert neu.document_type == art and neu.template is not None
    problems.assert_clean("Neues Dokument")


@pytest.mark.parametrize("ansicht", ["neu", "bisher"])
def test_briefkopf_folgt_der_vorlage(page: Any, live_server: Any, vorsitz: Any, ansicht: str) -> None:
    """Das Briefpapier der Vorlage gewinnt gegen den vorbelegten Standard-Briefkopf (#1600)."""
    org = vorsitz.organization
    standard = OrganizationLetterhead.objects.create(
        organization=org, name="Fraktion", kind="generated", is_default=True
    )
    koalition = OrganizationLetterhead.objects.create(organization=org, name="Koalition", kind="generated")
    vorlage = MotionTemplate.objects.create(organization=org, name="Koalitionsantrag", letterhead=koalition)
    MotionTemplate.objects.create(organization=org, name="Ohne Briefpapier")
    page.set_viewport_size({"width": 1440, "height": 900})
    _anmelden(page, live_server, vorsitz)
    page.goto(f"{live_server.url}/work/{org.slug}/documents/create/{'?ansicht=bisher' if ansicht == 'bisher' else ''}")
    wait_for_bundle(page)

    briefkopf = page.locator("#letterhead")
    expect(briefkopf).to_have_value(str(standard.id))
    page.locator("#template").select_option(label="Koalitionsantrag")
    expect(briefkopf).to_have_value(str(koalition.id))
    page.locator("#template").select_option(label="Ohne Briefpapier")
    expect(briefkopf).to_have_value(str(standard.id))
    page.locator("#template").select_option(label="Koalitionsantrag")
    expect(briefkopf).to_have_value(str(koalition.id))

    page.locator("#title").fill("Koalitionsantrag Radwege")
    page.get_by_role("button", name="Weiter zum Editor").click()
    page.wait_for_url("**/documents/*/")
    neu = Motion.objects.get(pk__in=pks_wo(Motion.objects.filter(), "title", lambda w: w == "Koalitionsantrag Radwege"))
    assert neu.template == vorlage
    assert neu.letterhead == koalition


@pytest.mark.parametrize(
    ("name", "pfad"),
    [
        ("dokumente", "documents/"),
        ("neues-dokument", "documents/create/"),
        ("import", "documents/import/"),
        ("papierkorb", "documents/trash/"),
        ("freigaben", "freigaben/"),
        ("einreichen", "submit"),
    ],
)
def test_seiten_barrierefrei_ohne_ueberlauf(
    page: Any,
    live_server: Any,
    vorsitz: Any,
    axe: Any,
    screenshot: Any,
    problems: BrowserProblems,
    name: str,
    pfad: str,
) -> None:
    org = vorsitz.organization
    if pfad == "submit":
        pfad = f"documents/{Motion.objects.get(organization=org).id}/submit-ris/"
    _anmelden(page, live_server, vorsitz)
    url = f"{live_server.url}/work/{org.slug}/{pfad}"
    for breite, hoehe in ((1280, 900), (1920, 1080), (390, 844)):
        page.set_viewport_size({"width": breite, "height": hoehe})
        page.goto(url)
        wait_for_bundle(page)
        expect(page.locator('main[data-gestaltung="neu"]')).to_have_count(1)
        ueberlauf = page.evaluate("() => document.scrollingElement.scrollWidth - window.innerWidth")
        assert ueberlauf <= 0, f"{name} bei {breite} px: {ueberlauf} px waagerecht übergelaufen"
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(url)
    wait_for_bundle(page)
    ergebnis = axe()
    assert not ergebnis.failing, f"axe auf {name}:\n{ergebnis.describe()}"
    screenshot(f"work-951-{name}")
    problems.assert_clean(name)
