# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Treu übernommenes PDF im Editor (Issue #1600).

- Der Editor behält die Satzmaße des Originals (Abstand, Zeilenabstand, Einzug, Tabulator) und setzt ohne
  Unterschneidung wie Word.
- Hinter jeder Seite liegt ihr Hintergrund aus dem Original (Logo, Kopf), die Seitenzahl steht an ihrer Stelle.
- Nach einer Änderung und dem Sichern sind die Maße im gespeicherten Text noch da (Weg über TipTap und Yjs).
"""

from __future__ import annotations

import base64
import io
import mimetypes
import os
import re
from pathlib import Path
from typing import Any, cast

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from apps.common.feldverschluesselung import pks_wo
from apps.work.motions.import_service import MotionImportService
from apps.work.motions.models import Motion
from apps.work.motions.tests.test_pdf_treu import _antrag
from tests_e2e.conftest import login_via_form, wait_for_bundle
from tests_e2e.test_editor import ALPINE_EDITOR, PASSWORD, PERMISSIONS, PROSEMIRROR

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect

pytestmark = pytest.mark.django_db(transaction=True)

DESKTOP = {"width": 1440, "height": 900}
# pdf.js lädt seinen Worker als Modul (.mjs); unter Windows meldet die Registry dafür mitunter text/plain
mimetypes.add_type("text/javascript", ".mjs")
FOTOS = os.environ.get("MANDARI_E2E_FOTOS", "")


@pytest.fixture(autouse=True)
def neues_design(db: Any, org: Any) -> None:
    org.work_new_design = True
    org.save(update_fields=["work_new_design"])


@pytest.fixture
def autorin(db: Any, org: Any, make_member: Any) -> Any:
    membership = make_member(org, PERMISSIONS, email="autorin-import@example.org")
    membership.user.set_password(PASSWORD)
    membership.user.save(update_fields=["password"])
    return membership


@pytest.fixture
def importiert(org: Any, autorin: Any) -> Motion:
    datei = SimpleUploadedFile("antrag.pdf", _antrag(), content_type="application/pdf")
    ergebnis = MotionImportService.import_pdf(datei, org, autorin)
    assert ergebnis.success and ergebnis.motion is not None
    return Motion.objects.get(pk=ergebnis.motion.pk)


def test_importiertes_pdf_im_editor(page: Any, asgi_server: Any, autorin: Any, org: Any, importiert: Motion) -> None:
    # ASGI-Testserver mit Kanal-Ebene: Der Editor sichert über die Live-Zusammenarbeit (Yjs) wie in Produktion
    page.set_viewport_size(DESKTOP)
    login_via_form(page, asgi_server.url, autorin.user.email, PASSWORD)
    page.goto(
        asgi_server.url + reverse("work:document_editor", kwargs={"org_slug": org.slug, "motion_id": importiert.id})
    )
    wait_for_bundle(page)
    page.wait_for_selector(PROSEMIRROR, timeout=15000)
    page.wait_for_function(
        f"() => {ALPINE_EDITOR}.pageCount >= 2 && document.querySelectorAll('.satz-bogen').length >= 2", timeout=20000
    )

    text = page.locator(PROSEMIRROR)
    klassen = text.get_attribute("class") or ""
    assert "dokument-satz" in klassen and "satz-treu" in klassen
    # Satzmaße und Tabulator überstehen das Laden in TipTap
    liste = text.locator("p[style*='tab-size']").first
    stil = liste.get_attribute("style") or ""
    assert "padding-left" in stil and "text-indent" in stil and "line-height" in stil
    assert "\t" in (liste.text_content() or "")
    assert text.locator("p[style*='margin-top']").count() > 3
    # Hintergrund je Seite (pdf.js) und Seitenzahl an der Stelle des Originals
    page.wait_for_selector(".satz-bogen img.satz-briefpapier", timeout=20000)
    expect(page.locator(".satz-bogen").nth(1).locator(".satz-seitenzahl-treu text")).to_have_text("- 2 -")
    if FOTOS:
        Path(FOTOS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(FOTOS) / "editor-pdf-import.png"))

    # Ändern und sichern: Die Maße bleiben im gespeicherten Text
    text.locator("p").first.click()
    page.keyboard.press("End")
    page.keyboard.type(" geändert")
    page.wait_for_function(f"() => {ALPINE_EDITOR}.hasUnsavedChanges() === false", timeout=20000)
    importiert.refresh_from_db()
    gespeichert = importiert.content or ""
    assert "geändert" in gespeichert
    assert "tab-size" in gespeichert and "margin-top" in gespeichert and "line-height" in gespeichert


def test_grosses_dokument_wird_gesichert(
    page: Any, asgi_server: Any, autorin: Any, org: Any, importiert: Motion
) -> None:
    """
    Über 1 MB (eingebettete Bilder, lange Protokolle): Daphne nahm ohne Angabe nur 1 MB je Nachricht an und schloss die
    Verbindung. Der Editor verband neu, sendete wieder und sicherte nie, zeigte aber „Gespeichert“.
    """
    rauschen = Image.frombytes("RGB", (600, 600), os.urandom(600 * 600 * 3))
    puffer = io.BytesIO()
    rauschen.save(puffer, "PNG")
    bild = base64.b64encode(puffer.getvalue()).decode()
    assert len(bild) > 1024 * 1024
    cast(Any, importiert).set_content_encrypted(
        (importiert.content or "") + f'<img src="data:image/png;base64,{bild}" alt="Rauschen">'
    )
    importiert.save()

    page.set_viewport_size(DESKTOP)
    login_via_form(page, asgi_server.url, autorin.user.email, PASSWORD)
    page.goto(
        asgi_server.url + reverse("work:document_editor", kwargs={"org_slug": org.slug, "motion_id": importiert.id})
    )
    wait_for_bundle(page)
    page.wait_for_selector(PROSEMIRROR, timeout=15000)
    page.wait_for_function(f"() => {ALPINE_EDITOR}.pageCount >= 2", timeout=20000)
    # Erst wenn der Anfangsstand steht, ist der Text bearbeitbar
    page.wait_for_function(f"() => document.querySelector('{PROSEMIRROR}')?.isContentEditable === true", timeout=20000)
    # Eingabe am Ende des ersten Absatzes über den Editor selbst, nicht über Klick und Tastatur: Ein Klick kann vor dem
    # Anfangsstand ankommen (die Auswahl läge auf dem Bild am Ende, die Eingabe ersetzte es), und focus() wirkt erst
    # im nächsten Frame (Tastendrücke davor gingen verloren)
    stand = page.evaluate(
        f"""() => {{
            const ed = document.querySelector('{PROSEMIRROR}').editor
            let bild = false
            ed.state.doc.descendants((n) => {{ if (n.type.name === 'image') bild = true }})
            ed.chain().insertContentAt(1 + ed.state.doc.firstChild.content.size, {{ type: 'text', text: ' groß' }}).run()
            return [bild, {ALPINE_EDITOR}.hasUnsavedChanges()]
        }}"""
    )
    assert stand == [True, True], "Bild im Editor, Eingabe zählt als ungesichert"
    page.wait_for_function(f"() => {ALPINE_EDITOR}.hasUnsavedChanges() === false", timeout=30000)
    importiert.refresh_from_db()
    gespeichert = importiert.content or ""
    assert bild[:200] in gespeichert, "das Bild ist mitgesichert"
    assert re.search(r"Spielplatz[^<]*(?:</[a-z]+>)* groß", gespeichert), "die Eingabe steht am ersten Absatz"


def _editor_oeffnen(page: Any, asgi_server: Any, person: Any, org: Any, dokument: Motion) -> None:
    page.set_viewport_size(DESKTOP)
    login_via_form(page, asgi_server.url, person.user.email, PASSWORD)
    page.goto(
        asgi_server.url + reverse("work:document_editor", kwargs={"org_slug": org.slug, "motion_id": dokument.id})
    )
    wait_for_bundle(page)
    page.wait_for_selector(PROSEMIRROR, timeout=15000)
    page.wait_for_function(f"() => {ALPINE_EDITOR}.pageCount >= 2", timeout=20000)


def test_rahmen_und_luecken_ueberstehen_das_sichern(
    page: Any, asgi_server: Any, autorin: Any, org: Any, importiert: Motion
) -> None:
    """
    Der Editor schreibt Stile über das CSSOM: Vier Zellrahmen fasst Chromium zu ``border-width``, ``border-style`` und
    ``border-color`` zusammen, und gleiche Nachbarläufe legt ProseMirror zu einem zusammen. Beim ersten Sichern
    verloren so alle Zellen mit vier Rahmen ihre Rahmen und Zeilen mit gleichen Lücken die zweite Lücke (#1600).
    """
    rahmen = "0.75pt solid #000000"
    zelle = "; ".join(f"border-{seite}: {rahmen}" for seite in ("top", "right", "bottom", "left"))
    luecke = '<span style="word-spacing: 18.65pt"> </span>'
    zusatz = (
        f"<p>Ort{luecke}Datum{luecke}Unterschrift</p>"
        '<table class="editor-table" data-rahmen="treu"><tbody><tr>'
        f'<td colwidth="200" style="{zelle}"><p>Zelle</p></td></tr></tbody></table>'
    )
    cast(Any, importiert).set_content_encrypted((importiert.content or "") + zusatz)
    importiert.save()

    _editor_oeffnen(page, asgi_server, autorin, org, importiert)
    page.wait_for_function(f"() => document.querySelector('{PROSEMIRROR}')?.isContentEditable === true", timeout=20000)
    page.evaluate(
        f"""() => {{
            const ed = document.querySelector('{PROSEMIRROR}').editor
            ed.chain().insertContentAt(1 + ed.state.doc.firstChild.content.size, {{ type: 'text', text: ' neu' }}).run()
        }}"""
    )
    page.wait_for_function(f"() => {ALPINE_EDITOR}.hasUnsavedChanges() === false", timeout=30000)
    importiert.refresh_from_db()
    gespeichert = importiert.content or ""
    assert " neu" in gespeichert
    stil = re.search(r'<td[^>]*style="([^"]*)"[^>]*><p>Zelle', gespeichert)
    assert stil is not None, "die Zelle behält einen Stil"
    for seite in ("top", "right", "bottom", "left"):
        assert re.search(rf"border-{seite}: 0\.75pt solid (?:#000000|rgb\(0, 0, 0\))", stil.group(1)), seite
    assert gespeichert.count("word-spacing: 18.65pt") == 2, "beide Lücken der Zeile bleiben"


def test_entwurf_kennzeichnen_zeigt_wasserzeichen(
    page: Any, asgi_server: Any, autorin: Any, org: Any, importiert: Motion
) -> None:
    """Als Entwurf gekennzeichnet: „Entwurf“ quer über jeder Seite, unter dem Text; wieder aufheben (#1600)."""
    _editor_oeffnen(page, asgi_server, autorin, org, importiert)
    expect(page.locator(".satz-wasserzeichen")).to_have_count(0)

    page.locator(".ke-kopf [data-menue-knopf=datei]").click()
    schalter = page.locator(".ke-kopf").get_by_role("menuitemcheckbox", name="Als Entwurf kennzeichnen")
    expect(schalter).to_have_attribute("aria-checked", "false")
    schalter.click()

    seiten = page.evaluate(f"() => {ALPINE_EDITOR}.pageCount")
    expect(page.locator(".satz-bogen .satz-wasserzeichen")).to_have_count(seiten)
    expect(page.locator(".satz-bogen .satz-wasserzeichen text").first).to_have_text("Entwurf")
    importiert.refresh_from_db()
    assert importiert.draft_mark is True
    # Der Text liegt über dem Wasserzeichen und bleibt bearbeitbar
    stapel = page.evaluate(
        f"""() => {{
            const text = document.querySelector('{PROSEMIRROR}').getBoundingClientRect()
            const p = document.querySelector('{PROSEMIRROR} p').getBoundingClientRect()
            const oben = document.elementFromPoint(p.left + 5, p.top + p.height / 2)
            return !!oben?.closest('{PROSEMIRROR}') && text.width > 0
        }}"""
    )
    assert stapel, "der Text liegt über dem Wasserzeichen"
    if FOTOS:
        Path(FOTOS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(FOTOS) / "editor-entwurf-wasserzeichen.png"))

    page.locator(".ke-kopf [data-menue-knopf=datei]").click()
    schalter = page.locator(".ke-kopf").get_by_role("menuitemcheckbox", name="Als Entwurf kennzeichnen")
    expect(schalter).to_have_attribute("aria-checked", "true")
    schalter.click()
    expect(page.locator(".satz-wasserzeichen")).to_have_count(0)
    importiert.refresh_from_db()
    assert importiert.draft_mark is False


def test_als_vorlage_speichern(page: Any, asgi_server: Any, org: Any, make_member: Any) -> None:
    """Koalitionsantrag als Vorlage: Briefpapier ohne Antragsnummer, Vorlage in der Organisation (#1600)."""
    from apps.work.motions import vorlagen
    from apps.work.motions.models import MotionTemplate
    from apps.work.tests.test_befehle_dokumente import KOPFZEILE, _koalitionsantrag

    vorstand = make_member(org, [*PERMISSIONS, "organization.edit"], email="vorstand-vorlage@example.org")
    vorstand.user.set_password(PASSWORD)
    vorstand.user.save(update_fields=["password"])
    datei = SimpleUploadedFile("koalition.pdf", _koalitionsantrag(), content_type="application/pdf")
    ergebnis = MotionImportService.import_pdf(datei, org, vorstand)
    assert ergebnis.success and ergebnis.motion is not None
    dokument = Motion.objects.get(pk=ergebnis.motion.pk)

    _editor_oeffnen(page, asgi_server, vorstand, org, dokument)
    page.locator(".ke-kopf [data-menue-knopf=datei]").click()
    page.locator(".ke-kopf").get_by_role("menuitem", name="Als Vorlage speichern …").click()
    dialog = page.get_by_test_id("dialog-vorlage")
    expect(dialog).to_be_visible()
    dialog.get_by_label("Name der Vorlage").fill("Koalitionsantrag")
    dialog.get_by_label("Name des Briefpapiers").fill("Koalition Grüne · SPD · Volt")
    # Die Antragsnummer ergänzt die Verwaltung: vorab abgewählt und so gekennzeichnet
    expect(dialog.get_by_label(KOPFZEILE)).not_to_be_checked()
    expect(dialog).to_contain_text("von der Verwaltung ergänzt")
    if FOTOS:
        Path(FOTOS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(FOTOS) / "editor-als-vorlage.png"))
    dialog.get_by_role("button", name="Vorlage speichern").click()
    expect(dialog).to_contain_text("Die Vorlage „Koalitionsantrag“ ist angelegt")

    vorlage = MotionTemplate.objects.get(
        pk__in=pks_wo(MotionTemplate.objects.filter(organization=org), "name", lambda w: w == ("Koalitionsantrag"))
    )
    assert vorlage.letterhead is not None and vorlage.letterhead.name == "Koalition Grüne · SPD · Volt"
    neu = vorlagen.briefpapier_lesen(vorlage.letterhead)
    assert KOPFZEILE not in _pdf_text(neu)
    assert "Ratsantrag" in vorlage.content_template


def _pdf_text(daten: bytes) -> str:
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(daten)
    return "\n".join(pdf[i].get_textpage().get_text_range() for i in range(len(pdf)))
