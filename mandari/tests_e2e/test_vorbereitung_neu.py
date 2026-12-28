# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungsvorbereitung im neuen Design (#856) im Browser.

Kernpfade bei eingeschaltetem Schalter der Organisation: Tagesordnung links, Vorlage groß in der Blattansicht
(pdf.js), Position in der Leiste unten, Begründung und eigene Notiz rechts – gespeichert in der Datenbank,
TOP-Wechsel per Leiste und Pfeiltaste mit Sprungmarke in der Adresse, eine lange Tagesordnung (81 TOPs),
das Handy mit Blättern und Aufgaben aus dem TOP (anlegen, abhaken). Dazu axe-core ohne kritische/schwere Befunde und Bildschirmfotos
(hell, dunkel, Handy).
"""

from __future__ import annotations

import mimetypes
import re
import time
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import expect

from apps.common.feldverschluesselung import pks_wo
from apps.common.management.commands.setup_demo_environment import _minimal_pdf
from apps.work.meetings.models import AgendaItemPosition, AgendaPrivateNote, AgendaSpeechNote
from apps.work.meetings.serializers import decrypted
from apps.work.motions.models import Motion
from apps.work.tasks.models import Task
from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlFile,
    OParlMeeting,
    OParlPaper,
    OParlSource,
)
from tests_e2e.conftest import ADMIN_PASSWORD as PASSWORD
from tests_e2e.conftest import BrowserProblems, component_state, login_via_form, wait_for_component

RIS = "https://ris.example.org"

# Lokal unter Windows liefert die Registry für .mjs „text/plain“; der Worker von pdf.js braucht JavaScript
mimetypes.add_type("text/javascript", ".mjs")


@pytest.fixture
def schalter_an(admin: Any) -> None:
    """Neues Erscheinungsbild für die Organisation einschalten (Schalter aus #852)."""
    admin.organization.work_new_design = True
    admin.organization.save(update_fields=["work_new_design"])


def _sitzung(admin: Any, tmp_path: Path, anzahl: int = 3) -> OParlMeeting:
    source = OParlSource.objects.create(name="E2E-RIS", url=f"{RIS}/system")
    body = OParlBody.objects.create(external_id=f"{RIS}/body/1", source=source, name="Musterstadt")
    admin.organization.body = body
    admin.organization.save(update_fields=["body"])
    meeting = OParlMeeting.objects.create(external_id=f"{RIS}/meeting/1", body=body, name="Rat der Musterstadt")
    pdf = tmp_path / "vorlage.pdf"
    pdf.write_bytes(
        _minimal_pdf(
            "Beschlussvorlage V/2026/1",
            [
                "Beschlussvorschlag",
                "Der Rat beschließt den Radweg im Norden.",
                "",
                "Sachverhalt",
                "Es fehlt ein Radweg.",
            ],
        )
    )
    for nr in range(1, anzahl + 1):
        top = OParlAgendaItem.objects.create(
            external_id=f"{RIS}/agenda/{nr}", meeting=meeting, number=str(nr), name=f"Tagesordnungspunkt {nr}", order=nr
        )
        if nr == 1:
            continue  # Eröffnung ohne Vorlage
        vorlage = OParlPaper.objects.create(
            external_id=f"{RIS}/paper/{nr}", body=body, name=f"Vorlage {nr}", reference=f"V/2026/{nr}"
        )
        OParlConsultation.objects.create(
            external_id=f"{RIS}/consultation/{nr}", body=body, paper=vorlage, agenda_item_external_id=top.external_id
        )
        OParlFile.objects.create(
            external_id=f"{RIS}/file/{nr}",
            body=body,
            paper=vorlage,
            name=f"Vorlage V/2026/{nr}",
            file_name="vorlage.pdf",
            mime_type="application/pdf",
            access_url=f"{RIS}/file/{nr}.pdf",
            local_path=str(pdf),
        )
    return meeting


def _ausgewaehlt(page: Any) -> str:
    return str(component_state(page, "vorbereitung", "data.selectedItemId"))


def _warte_auf_top(page: Any, item_id: str) -> None:
    page.wait_for_function(
        '(id) => window.Alpine.$data(document.querySelector(`[x-data^="vorbereitung"]`)).selectedItemId === id',
        arg=item_id,
    )


class TestVorbereitungNeu:
    def test_kernpfad_desktop(
        self,
        page: Any,
        goto: Any,
        login: Any,
        admin: Any,
        problems: BrowserProblems,
        axe: Any,
        screenshot: Any,
        dark_mode: Any,
        schalter_an: None,
        tmp_path: Path,
    ) -> None:
        meeting = _sitzung(admin, tmp_path)
        tops = list(OParlAgendaItem.objects.filter(meeting=meeting).order_by("order"))
        page.set_viewport_size({"width": 1920, "height": 1080})
        login(admin.user.email, PASSWORD)
        schreibend: list[str] = []
        page.on(
            "request",
            lambda r: schreibend.append(r.url) if r.method in ("POST", "DELETE") and "/meetings/" in r.url else None,
        )
        goto(f"/work/{admin.organization.slug}/meetings/{meeting.id}/prepare/")
        wait_for_component(page, "vorbereitung")

        # Tagesordnung links, erster TOP gewählt; Wechsel über die Leiste unten setzt die Sprungmarke
        for top in tops:
            expect(page.locator(f"#nav-item-{top.id}")).to_be_visible()
        assert _ausgewaehlt(page) == str(tops[0].id)
        page.get_by_role("button", name="Nächster TOP").click()
        _warte_auf_top(page, str(tops[1].id))
        assert page.evaluate("() => location.hash") == f"#top-{tops[1].id}"
        # Öffnen und Wechseln speichert nichts (#887: kein leerer Redebeitrag beim Ansehen)
        page.wait_for_timeout(1500)
        assert schreibend == [], schreibend

        # Vorlage groß: pdf.js zeichnet die Seite, A+ vergrößert sie
        blatt = page.locator(".vb-seite canvas").first
        expect(blatt).to_be_visible(timeout=15000)
        breite = page.locator(".vb-seite").first.bounding_box()["width"]
        page.get_by_role("button", name="Schrift größer").click()
        page.wait_for_function(
            "(b) => document.querySelector('.vb-seite').getBoundingClientRect().width > b + 10", arg=breite
        )

        # Position in der Leiste, Begründung und eigene Notiz rechts → in der Datenbank
        page.locator(".vb-leiste .vb-pos", has_text="Ablehnung").click()
        page.get_by_role("tab", name="Begründung").click()
        page.locator("#reasoning-input").fill("Der Radweg fehlt im Plan.")
        page.get_by_role("tab", name="Notiz").click()
        page.locator("#notiz-eingabe").fill("Rückfrage an die Verwaltung")
        page.wait_for_function(
            "() => { const d = window.Alpine.$data(document.querySelector('[x-data^=\"vorbereitung\"]'));"
            " return d.pendingSaves === 0 && !!d.lastSavedAt && Object.keys(d._timers).length === 0; }",
            timeout=10000,
        )
        position = AgendaItemPosition.objects.get(organization=admin.organization, agenda_item=tops[1])
        assert position.position == "against"
        assert position.get_reasoning_decrypted() == "Der Radweg fehlt im Plan."
        notiz = AgendaPrivateNote.objects.get(author=admin, agenda_item=tops[1])
        assert notiz.get_content_decrypted() == "Rückfrage an die Verwaltung"

        # Pfeiltaste wechselt den TOP (Fokus außerhalb von Eingaben und Blatt)
        page.locator("#top-titel").focus()
        page.keyboard.press("ArrowDown")
        _warte_auf_top(page, str(tops[2].id))

        # Neuladen bleibt beim TOP, die gespeicherte Position steht in der Leiste
        page.goto(f"{page.url.split('#')[0]}#top-{tops[1].id}")
        page.reload()
        wait_for_component(page, "vorbereitung")
        _warte_auf_top(page, str(tops[1].id))
        expect(page.locator(".vb-leiste input[value='against']")).to_be_checked()

        # „Andere …“ ist ein Auswahlfeld; „Eigener Text …“ öffnet daneben ein Textfeld, dessen Text nur zu diesem
        # TOP gehört (#1856)
        andere = page.locator(".vb-leiste select.vb-andere")
        eigene = page.locator(".vb-leiste input[data-eigene-position]")
        alles_gespeichert = (
            "() => { const d = window.Alpine.$data(document.querySelector('[x-data^=\"vorbereitung\"]'));"
            " return d.pendingSaves === 0 && Object.keys(d._timers).length === 0; }"
        )
        expect(eigene).to_have_count(0)
        andere.select_option("other")
        expect(eigene).to_be_focused()
        eigene.fill("Zustimmung mit Maßgabe")
        page.wait_for_function(alles_gespeichert, timeout=10000)
        position.refresh_from_db()
        assert position.position == "other"
        assert position.get_position_text_decrypted() == "Zustimmung mit Maßgabe"
        expect(page.locator(".vb-leiste input[value='against']")).not_to_be_checked()

        # Nächster TOP: eigener Text unabhängig vom vorigen; das Feld zeigt nie den Text eines anderen TOPs
        page.get_by_role("button", name="Nächster TOP").click()
        _warte_auf_top(page, str(tops[2].id))
        expect(andere).to_have_value("")
        expect(eigene).to_have_count(0)
        andere.select_option("other")
        expect(eigene).to_have_value("")
        eigene.fill("Kenntnisnahme, Bericht im Ausschuss erbeten")
        # Wechsel direkt nach dem Tippen speichert noch am richtigen TOP
        page.get_by_role("button", name="Voriger TOP").click()
        _warte_auf_top(page, str(tops[1].id))
        expect(eigene).to_have_value("Zustimmung mit Maßgabe")
        page.wait_for_function(alles_gespeichert, timeout=10000)
        zweite = AgendaItemPosition.objects.get(organization=admin.organization, agenda_item=tops[2])
        assert zweite.position == "other"
        assert zweite.get_position_text_decrypted() == "Kenntnisnahme, Bericht im Ausschuss erbeten"
        position.refresh_from_db()
        assert position.get_position_text_decrypted() == "Zustimmung mit Maßgabe"

        # Feste Position aus der Auswahl: Textfeld weg, Text gelöscht
        andere.select_option("defer")
        page.wait_for_function(alles_gespeichert, timeout=10000)
        expect(eigene).to_have_count(0)
        expect(andere).to_have_value("defer")
        position.refresh_from_db()
        assert position.position == "defer"
        assert position.position_text_encrypted is None

        problems.assert_clean("Vorbereitung neu")
        befunde = axe()
        assert not befunde.failing, befunde.describe()
        screenshot("vorbereitung_neu_1920")
        dark_mode(True)
        wait_for_component(page, "vorbereitung")
        screenshot("vorbereitung_neu_1920_dunkel")
        dark_mode(False)

    def test_echo_leert_noch_nicht_gesendeten_text_nicht(
        self, page: Any, asgi_server: Any, admin: Any, schalter_an: None, tmp_path: Path
    ) -> None:
        """
        Der Server meldet jede Speicherung auch dem eigenen Browser (WebSocket). Das Echo von „endgültig“ trägt den
        alten Stand und darf den eigenen Text und die Begründung nicht leeren, solange sie noch auf das verzögerte
        Speichern warten; sonst schriebe das Speichern danach den leeren Wert (#1856).
        """
        meeting = _sitzung(admin, tmp_path)
        top = OParlAgendaItem.objects.get(meeting=meeting, number="2")
        page.set_viewport_size({"width": 1920, "height": 1080})
        login_via_form(page, asgi_server.url, admin.user.email, PASSWORD)
        page.goto(f"{asgi_server.url}/work/{admin.organization.slug}/meetings/{meeting.id}/prepare/#top-{top.id}")
        wait_for_component(page, "vorbereitung")
        _warte_auf_top(page, str(top.id))
        page.wait_for_function(
            "() => window.Alpine.$data(document.querySelector('[x-data^=\"vorbereitung\"]')).realtime === 'ws'",
            timeout=10000,
        )
        alles_gespeichert = (
            "() => { const d = window.Alpine.$data(document.querySelector('[x-data^=\"vorbereitung\"]'));"
            " return d.pendingSaves === 0 && Object.keys(d._timers).length === 0; }"
        )
        page.locator(".vb-leiste select.vb-andere").select_option("other")
        page.wait_for_function(alles_gespeichert, timeout=10000)
        page.locator(".vb-leiste input[data-eigene-position]").fill("Zustimmung mit Maßgabe")
        page.get_by_role("tab", name="Begründung").click()
        page.locator("#reasoning-input").fill("Nur mit Deckungsvorschlag.")
        # Sofort „endgültig“: Dessen Echo kommt, bevor Text und Begründung gesendet sind
        page.locator(".vb-leiste .wf-haken input").check()
        page.wait_for_timeout(300)
        page.wait_for_function(alles_gespeichert, timeout=10000)
        page.wait_for_timeout(500)
        expect(page.locator(".vb-leiste input[data-eigene-position]")).to_have_value("Zustimmung mit Maßgabe")
        expect(page.locator("#reasoning-input")).to_have_value("Nur mit Deckungsvorschlag.")
        position = AgendaItemPosition.objects.get(organization=admin.organization, agenda_item=top)
        assert position.is_final is True
        assert position.position == "other"
        assert position.get_position_text_decrypted() == "Zustimmung mit Maßgabe"
        assert position.get_reasoning_decrypted() == "Nur mit Deckungsvorschlag."

    def test_lange_tagesordnung_81_tops(
        self, page: Any, goto: Any, login: Any, admin: Any, problems: BrowserProblems, schalter_an: None, tmp_path: Path
    ) -> None:
        meeting = _sitzung(admin, tmp_path, anzahl=81)
        letzter = OParlAgendaItem.objects.get(meeting=meeting, number="81")
        page.set_viewport_size({"width": 1280, "height": 800})
        login(admin.user.email, PASSWORD)
        goto(f"/work/{admin.organization.slug}/meetings/{meeting.id}/prepare/")
        wait_for_component(page, "vorbereitung")
        assert page.locator(".wf-tl-zeile").count() == 81

        # Zehn Wechsel hintereinander bleiben flüssig (Speichern, Unterlage und Diskussion je TOP)
        page.locator("#top-titel").focus()
        start = time.monotonic()
        for _ in range(10):
            page.keyboard.press("ArrowDown")
        page.wait_for_function(
            '() => window.Alpine.$data(document.querySelector(`[x-data^="vorbereitung"]`)).topIndex === 10'
        )
        assert time.monotonic() - start < 5

        # Sprungmarke auf den letzten TOP: Liste scrollt ihn in den Blick
        page.goto(f"{page.url.split('#')[0]}#top-{letzter.id}")
        page.reload()
        wait_for_component(page, "vorbereitung")
        _warte_auf_top(page, str(letzter.id))
        page.get_by_role("button", name="Tagesordnung").first.click()
        expect(page.locator(f"#nav-item-{letzter.id}")).to_be_in_viewport()
        problems.assert_clean("Vorbereitung mit 81 TOPs")

    @pytest.mark.parametrize("breite", [1366, 1440, 1920])
    def test_drei_bereiche_nebeneinander(
        self, page: Any, goto: Any, login: Any, admin: Any, schalter_an: None, tmp_path: Path, breite: int
    ) -> None:
        """Issue #1967: Tagesordnung mit Titeln, Unterlagen und Arbeit stehen am Notebook und am großen Bildschirm
        nebeneinander, auch bei einem TOP ohne Unterlagen; nichts läuft aus seinem Bereich."""
        meeting = _sitzung(admin, tmp_path)
        tops = list(OParlAgendaItem.objects.filter(meeting=meeting).order_by("order"))
        page.set_viewport_size({"width": breite, "height": 900})
        login(admin.user.email, PASSWORD)
        for nummer, top in enumerate(tops[:2]):
            goto(f"/work/{admin.organization.slug}/meetings/{meeting.id}/prepare/#top-{top.id}")
            page.reload()
            wait_for_component(page, "vorbereitung")
            _warte_auf_top(page, str(top.id))
            expect(page.locator(f"#nav-item-{top.id} .titel")).to_be_visible()
            kaesten = [page.locator(w).bounding_box() for w in (".vb-liste", ".vb-unterlagen", ".vb-feld")]
            assert all(k and k["width"] >= 220 for k in kaesten), (top.number, kaesten)
            for links, rechts in pairwise(kaesten):
                assert links["x"] + links["width"] <= rechts["x"] + 1, (top.number, kaesten)
            leer = page.get_by_text("Zu diesem TOP gibt es keine Unterlagen.")
            expect(leer).to_be_visible() if nummer == 0 else expect(leer).to_be_hidden()
            reiter = page.evaluate(
                "() => { const l = document.querySelector('.vb-reiter'); return [l.scrollWidth, l.clientWidth] }"
            )
            assert reiter[0] <= reiter[1], reiter

    @pytest.mark.parametrize("breite", [1440, 390])
    def test_meldung_liegt_ueber_der_leiste(
        self, page: Any, goto: Any, login: Any, admin: Any, schalter_an: None, tmp_path: Path, breite: int
    ) -> None:
        """Issue #1018: Unten rechts lag sie sonst auf dem TOP-Wechsel und nahm ihm die Klicks."""
        meeting = _sitzung(admin, tmp_path)
        page.set_viewport_size({"width": breite, "height": 844 if breite == 390 else 900})
        login(admin.user.email, PASSWORD)
        goto(f"/work/{admin.organization.slug}/meetings/{meeting.id}/prepare/")
        wait_for_component(page, "vorbereitung")
        page.evaluate("() => { window.showToast('Die Position wurde gespeichert.', 'success') }")
        meldung = page.locator("[x-data='toastManager'] [x-show='toast.visible']")
        expect(meldung).to_be_visible()
        page.wait_for_timeout(400)  # Einblenden abwarten
        unten = meldung.bounding_box()
        oben = page.locator(".vb-leiste").bounding_box()
        assert unten and oben
        assert unten["y"] + unten["height"] <= oben["y"], f"Die Meldung {unten} liegt auf der Leiste {oben}"

    def test_handy_ein_top_je_bildschirm(
        self,
        page: Any,
        goto: Any,
        login: Any,
        admin: Any,
        problems: BrowserProblems,
        screenshot: Any,
        schalter_an: None,
        tmp_path: Path,
    ) -> None:
        meeting = _sitzung(admin, tmp_path)
        tops = list(OParlAgendaItem.objects.filter(meeting=meeting).order_by("order"))
        page.set_viewport_size({"width": 390, "height": 844})
        login(admin.user.email, PASSWORD)
        goto(f"/work/{admin.organization.slug}/meetings/{meeting.id}/prepare/#top-{tops[1].id}")
        wait_for_component(page, "vorbereitung")
        _warte_auf_top(page, str(tops[1].id))

        # Tagesordnung, Unterlagen und Position als Blatt; Leiste der Breite ist ausgeblendet
        expect(page.locator(".vb-leiste-position")).to_be_hidden()
        expect(page.locator(".vb-liste")).to_be_hidden()
        page.locator(".vb-mobil-unterlagen .wf-knopf").first.click()
        expect(page.locator(".vb-unterlagen.blatt-offen")).to_be_visible()
        expect(page.locator(".vb-seite canvas").first).to_be_visible(timeout=15000)
        screenshot("vorbereitung_neu_390_unterlage")
        page.get_by_role("button", name="Unterlagen schließen").click()

        page.locator(".vb-pos-mobil").click()
        blatt = page.locator(".vb-pos-blatt")
        expect(blatt).to_be_visible()
        blatt.locator(".vb-pos", has_text="Zustimmung").click()
        page.wait_for_function(
            '() => window.Alpine.$data(document.querySelector(`[x-data^="vorbereitung"]`)).pendingSaves === 0'
        )
        page.keyboard.press("Escape")
        expect(blatt).to_be_hidden()
        expect(page.locator(".vb-pos-mobil")).to_contain_text("Zustimmung")
        screenshot("vorbereitung_neu_390")

        page.get_by_role("button", name="Nächster TOP").click()
        _warte_auf_top(page, str(tops[2].id))
        problems.assert_clean("Vorbereitung am Handy")

    def test_aufgabe_aus_dem_top(
        self,
        page: Any,
        goto: Any,
        login: Any,
        admin: Any,
        problems: BrowserProblems,
        axe: Any,
        screenshot: Any,
        schalter_an: None,
        tmp_path: Path,
    ) -> None:
        meeting = _sitzung(admin, tmp_path)
        top = OParlAgendaItem.objects.get(meeting=meeting, number="2")
        page.set_viewport_size({"width": 1280, "height": 800})
        login(admin.user.email, PASSWORD)
        goto(f"/work/{admin.organization.slug}/meetings/{meeting.id}/prepare/#top-{top.id}")
        wait_for_component(page, "vorbereitung")
        _warte_auf_top(page, str(top.id))

        # Reiter „Aufgaben“: leer, Zuständig steht auf der eigenen Person; Anlegen zeigt die Aufgabe sofort
        page.get_by_role("tab", name="Aufgaben").click()
        expect(page.locator("#feld-aufgaben")).to_contain_text("Noch keine Aufgaben aus diesem TOP.")
        expect(page.get_by_label("Zuständig")).to_have_value(str(admin.id))
        page.get_by_label("Neue Aufgabe").fill("Rückfrage an die Verwaltung stellen")
        page.get_by_label("Fällig am").fill("2026-10-19")
        page.get_by_role("button", name="Anlegen").click()
        eintrag = page.locator(".wf-aufgaben li", has_text="Rückfrage an die Verwaltung stellen")
        expect(eintrag).to_contain_text("fällig 19.10.2026")
        expect(page.get_by_role("tab", name="Aufgaben")).to_contain_text("1")

        task = Task.objects.get(
            pk__in=pks_wo(Task.objects.filter(), "title", lambda w: w == "Rückfrage an die Verwaltung stellen")
        )
        assert task.related_agenda_item_id == top.id
        assert task.related_meeting_id == meeting.id
        assert task.assigned_to_id == admin.id

        # Abhaken wie auf der Karte im Aufgabenboard (Endpunkt des Boards)
        haken = page.get_by_role("checkbox", name="Erledigt: Rückfrage an die Verwaltung stellen")
        with page.expect_response(lambda r: "/tasks/api/" in r.url) as antwort:
            haken.check()
        assert antwort.value.ok
        expect(haken).to_be_checked()
        task.refresh_from_db()
        assert task.is_completed

        # Der Reiter bleibt beim TOP-Wechsel, die Liste folgt dem TOP
        page.get_by_role("button", name="Nächster TOP").click()
        expect(page.locator("#feld-aufgaben")).to_contain_text("Noch keine Aufgaben aus diesem TOP.")
        page.get_by_role("button", name="Voriger TOP").click()
        expect(eintrag).to_be_visible()

        problems.assert_clean("Vorbereitung, Aufgaben")
        befunde = axe()
        assert not befunde.failing, befunde.describe()
        screenshot("vorbereitung_neu_1280_aufgaben")
        # Breiter Bildschirm: Blatt zeichnet in der neuen Breite neu, Zuständig, Fällig und Anlegen in einer Zeile
        breite = page.locator(".vb-seite").first.bounding_box()["width"]
        page.set_viewport_size({"width": 2560, "height": 1300})
        page.wait_for_function(
            "(b) => document.querySelector('.vb-seite').getBoundingClientRect().width > b + 50", arg=breite
        )
        expect(eintrag).to_be_visible()
        screenshot("vorbereitung_neu_2560_aufgaben")

        # Handy: sechs Reiter mit kurzer Beschriftung. Passen sie nicht ganz in die Breite (hier mit festen
        # Scrollbalken), scrollt die Leiste: der gewählte Reiter steht ganz im Blick, die übrigen sind erreichbar.
        # Aufgabe und Formular ohne seitliches Überlaufen der Seite.
        page.set_viewport_size({"width": 390, "height": 844})
        reiter = page.get_by_role("tab", name="Aufgaben")
        expect(reiter).to_have_attribute("aria-selected", "true")
        page.wait_for_function(
            "() => { const l = document.querySelector('.vb-reiter').getBoundingClientRect();"
            " const r = document.getElementById('reiter-aufgaben').getBoundingClientRect();"
            " return r.left >= l.left - 1 && r.right <= l.right + 1; }"
        )
        leiste = page.evaluate(
            "() => { const l = document.querySelector('.vb-reiter');"
            " return {voll: l.scrollWidth, sichtbar: l.clientWidth, ueberlauf: getComputedStyle(l).overflowX,"
            " namen: [...l.querySelectorAll('[role=tab]')].map((t) => t.textContent.trim())} }"
        )
        assert leiste["voll"] <= leiste["sichtbar"] or leiste["ueberlauf"] == "auto", leiste
        assert leiste["voll"] <= leiste["sichtbar"] + 60, leiste
        for name in ("Rede", "Verlauf"):
            expect(page.get_by_role("tab", name=name)).to_be_attached()
        eintrag.scroll_into_view_if_needed()
        expect(eintrag).to_be_in_viewport()
        expect(page.get_by_label("Neue Aufgabe")).to_be_visible()
        assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
        screenshot("vorbereitung_neu_390_aufgaben")

    def test_speichern_ueberbrueckt_neustart(
        self, page: Any, goto: Any, login: Any, admin: Any, schalter_an: None, tmp_path: Path
    ) -> None:
        """Vorfall 07.10.2026 (#854): Position während eines Neustarts gesetzt (502) – wird automatisch nachgeholt."""
        meeting = _sitzung(admin, tmp_path)
        top = OParlAgendaItem.objects.get(meeting=meeting, number="2")
        page.set_viewport_size({"width": 1920, "height": 1080})
        login(admin.user.email, PASSWORD)
        goto(f"/work/{admin.organization.slug}/meetings/{meeting.id}/prepare/#top-{top.id}")
        wait_for_component(page, "vorbereitung")
        _warte_auf_top(page, str(top.id))

        # Die ersten beiden Versuche scheitern wie beim Deploy (Proxy erreicht die Anwendung nicht)
        versuche: list[int] = []

        def neustart(route: Any) -> None:
            versuche.append(1)
            if len(versuche) <= 2:
                route.fulfill(status=502, body="Bad Gateway")
            else:
                route.continue_()

        page.route(f"**/position/{top.id}/", neustart)
        page.locator(".vb-leiste .vb-pos", has_text="Zustimmung").click()
        expect(page.locator("#autosave-status")).to_contain_text("Nicht gespeichert – wird wiederholt")
        assert not AgendaItemPosition.objects.filter(organization=admin.organization, agenda_item=top).exists()

        # Ohne weiteres Zutun: dritter Versuch geht durch, Anzeige wieder „Gespeichert“
        expect(page.locator("#autosave-status")).to_contain_text("Gespeichert", timeout=15000)
        assert len(versuche) == 3, versuche
        position = AgendaItemPosition.objects.get(organization=admin.organization, agenda_item=top)
        assert position.position == "for"

    def test_aelterer_browser_bekommt_legacy_build(
        self,
        page: Any,
        goto: Any,
        login: Any,
        admin: Any,
        problems: BrowserProblems,
        schalter_an: None,
        tmp_path: Path,
    ) -> None:
        """Safari vor 26.2 kennt Map-Upsert und Math.sumPrecise nicht: Die Vorbereitung lädt den Legacy-Build."""
        page.add_init_script(
            "delete Map.prototype.getOrInsertComputed; delete WeakMap.prototype.getOrInsertComputed;"
            " delete Map.prototype.getOrInsert; delete WeakMap.prototype.getOrInsert; delete Math.sumPrecise;"
            " window.__vorher = [typeof Math.sumPrecise, typeof Map.prototype.getOrInsertComputed];"
        )
        meeting = _sitzung(admin, tmp_path)
        top = OParlAgendaItem.objects.get(meeting=meeting, number="2")
        page.set_viewport_size({"width": 1440, "height": 900})
        login(admin.user.email, PASSWORD)
        goto(f"/work/{admin.organization.slug}/meetings/{meeting.id}/prepare/#top-{top.id}")
        wait_for_component(page, "vorbereitung")
        _warte_auf_top(page, str(top.id))
        assert page.evaluate("() => window.__vorher") == ["undefined", "undefined"]

        # Seite gezeichnet und Text markierbar: Der moderne Build bräche hier in render() ab
        expect(page.locator(".vb-seite canvas").first).to_be_visible(timeout=15000)
        expect(page.locator(".vb-seite .textLayer").first).to_contain_text("Radweg")
        expect(page.locator(".vb-ersatz")).to_be_hidden()
        problems.assert_clean("Vorbereitung mit Legacy-Build von pdf.js")

    def test_ohne_pdfjs_zeigt_der_browser_die_unterlage(
        self,
        page: Any,
        goto: Any,
        login: Any,
        admin: Any,
        problems: BrowserProblems,
        schalter_an: None,
        tmp_path: Path,
    ) -> None:
        """Lässt sich pdf.js nicht laden, zeigt der PDF-Betrachter des Browsers die Unterlage im selben Bereich."""
        page.route("**/assets/pdf-*.js", lambda route: route.abort())
        meeting = _sitzung(admin, tmp_path)
        top = OParlAgendaItem.objects.get(meeting=meeting, number="2")
        datei = OParlFile.objects.get(external_id=f"{RIS}/file/2")
        page.set_viewport_size({"width": 1440, "height": 900})
        login(admin.user.email, PASSWORD)
        goto(f"/work/{admin.organization.slug}/meetings/{meeting.id}/prepare/#top-{top.id}")
        wait_for_component(page, "vorbereitung")
        _warte_auf_top(page, str(top.id))

        rahmen = page.locator(".vb-ersatz iframe")
        expect(rahmen).to_have_attribute("src", f"/insight/dokumente/{datei.id}/preview/", timeout=15000)
        expect(page.locator(".vb-ersatz")).to_be_visible()
        expect(page.get_by_text("Die Unterlage lässt sich hier nicht anzeigen.")).to_be_hidden()
        expect(page.locator(".vb-blatt")).to_be_hidden()
        problems.assert_clean("Vorbereitung ohne pdf.js")

    def test_redebeitrag_scrollt_und_editor_im_fenster(
        self,
        page: Any,
        goto: Any,
        login: Any,
        admin: Any,
        problems: BrowserProblems,
        axe: Any,
        screenshot: Any,
        schalter_an: None,
        tmp_path: Path,
    ) -> None:
        """
        Ein langer Redebeitrag scrollt im Reiter bis zum letzten Absatz: Der Editor setzte als Dokumenteditor dem Feld
        eine Mindesthöhe von einer A4-Seite, das Feld schnitt den Text ab. Bearbeitet wird im Dokumenteditor im Fenster
        über der Vorbereitung (ohne Seitenleiste); „Fertig“ sichert, die Vorschau zeigt den neuen Stand.
        """
        meeting = _sitzung(admin, tmp_path)
        verknuepft_top = OParlAgendaItem.objects.get(meeting=meeting, number="2")
        neuer_top = OParlAgendaItem.objects.get(meeting=meeting, number="3")
        dokument = Motion.objects.create(
            organization=admin.organization, author=admin, title="Rede zur Nordtangente", visibility="organization"
        )
        satz = "Die Busse sind fünf bis sechs Minuten schneller und deutlich pünktlicher. "
        cast_dokument: Any = dokument
        cast_dokument.set_content_encrypted("".join(f"<p>Absatz {nr}: {satz * 3}</p>" for nr in range(1, 31)))
        dokument.save()
        AgendaSpeechNote.objects.create(
            organization=admin.organization, author=admin, agenda_item=verknuepft_top, linked_document=dokument
        )
        page.set_viewport_size({"width": 1440, "height": 900})
        login(admin.user.email, PASSWORD)
        goto(f"/work/{admin.organization.slug}/meetings/{meeting.id}/prepare/#top-{verknuepft_top.id}")
        wait_for_component(page, "vorbereitung")
        _warte_auf_top(page, str(verknuepft_top.id))

        page.get_by_role("tab", name="Rede").click()
        text = page.locator("#feld-rede .vb-rede-text")
        letzter = text.locator("p", has_text="Absatz 30:")
        # Sichtbar, nicht nur vorhanden: Der Editor ist schon vor dem Klick gefüllt, der Reiter erscheint erst kurz danach.
        # Bis dahin misst das Feld 0 Pixel
        expect(letzter).to_be_visible(timeout=10000)
        # Keine Seitenlücken des Dokumenteditors und keine Mindesthöhe am Feld: Es ist kleiner als sein Inhalt und scrollt
        assert text.evaluate("(el) => el.style.minHeight") == ""
        expect(text.locator(".page-gap")).to_have_count(0)
        assert text.evaluate("(el) => el.scrollHeight > el.clientHeight + 100")
        _scrolle_ans_ende(page, text)
        _sichtbar_in(letzter, text)

        # Bearbeiten: der Dokumenteditor im Fenster über der Vorbereitung, ohne Seitenleiste von Work
        page.locator("#feld-rede .vb-rede-verknuepft").get_by_role("button", name="Bearbeiten").click()
        fenster = page.get_by_role("dialog", name="Rede zur Nordtangente")
        expect(fenster).to_be_visible()
        rahmen = page.frame_locator(".vb-editor-rahmen iframe")
        editor = rahmen.locator("#editor-container .ProseMirror")
        expect(editor).to_contain_text("Absatz 30:", timeout=15000)
        expect(rahmen.locator("#work-navigation")).to_have_count(0)
        _editor_im_fenster_bereit(page)
        editor.click()
        page.keyboard.press("Control+End")
        page.keyboard.type(" Neuer Schluss im Fenster.")
        befunde = axe()
        assert not befunde.failing, befunde.describe()
        screenshot("vorbereitung_neu_1440_redebeitrag_editor")
        # „Fertig“ sichert die letzten Eingaben vor dem Schließen; die Vorschau lädt den neuen Stand
        fenster.get_by_role("button", name="Fertig").click()
        expect(fenster).to_be_hidden()
        expect(text).to_contain_text("Neuer Schluss im Fenster.")
        dokument.refresh_from_db()
        assert "Neuer Schluss im Fenster." in decrypted(dokument, "content")

        # Neuer Redebeitrag: „Redebeitrag schreiben“ legt das Dokument an und öffnet es gleich im Fenster
        page.get_by_role("button", name="Nächster TOP").click()
        _warte_auf_top(page, str(neuer_top.id))
        page.get_by_role("button", name="Redebeitrag schreiben").click()
        fenster = page.get_by_role("dialog", name=re.compile(r"^Redebeitrag zu TOP 3"))
        expect(fenster).to_be_visible()
        editor = page.frame_locator(".vb-editor-rahmen iframe").locator("#editor-container .ProseMirror")
        expect(editor).to_be_visible(timeout=15000)
        _editor_im_fenster_bereit(page)
        editor.click()
        page.keyboard.type("Sehr geehrte Damen und Herren,")
        fenster.get_by_role("button", name="Fertig").click()
        expect(fenster).to_be_hidden()
        expect(text).to_contain_text("Sehr geehrte Damen und Herren,")
        assert AgendaSpeechNote.objects.get(author=admin, agenda_item=neuer_top).linked_document_id is not None

        # Handy: das Feld hat eine feste Höhe und scrollt bis zum letzten Absatz
        page.set_viewport_size({"width": 390, "height": 844})
        page.get_by_role("button", name="Voriger TOP").click()
        _warte_auf_top(page, str(verknuepft_top.id))
        expect(letzter).to_be_attached(timeout=10000)
        text.evaluate("(el) => el.scrollIntoView({block: 'center'})")
        assert text.evaluate("(el) => el.scrollHeight > el.clientHeight + 100")
        _scrolle_ans_ende(page, text)
        _sichtbar_in(letzter, text)
        problems.assert_clean("Vorbereitung, Redebeitrag im Editor-Fenster")


def _editor_im_fenster_bereit(page: Any) -> None:
    """Der Dokumenteditor im Fenster hat seinen Anfangsstand geladen (in den Tests ohne Verbindung für Yjs)."""
    rahmen = page.locator(".vb-editor-rahmen iframe").element_handle().content_frame()
    rahmen.wait_for_function(
        "() => !!window.Alpine && Alpine.$data(document.querySelector('.editor-wrapper')).collabEnabled === false"
    )


def _scrolle_ans_ende(page: Any, feld: Any) -> None:
    """Mit dem Mausrad über dem Feld nach unten scrollen, bis es am Ende steht (wie ein Mensch, nicht per Skript)."""
    feld.hover()
    for _ in range(40):
        page.mouse.wheel(0, 600)
        page.wait_for_timeout(50)
        if feld.evaluate("(el) => el.scrollTop + el.clientHeight >= el.scrollHeight - 2"):
            return
    raise AssertionError("Das Feld des Redebeitrags lässt sich nicht bis zum Ende scrollen")


def _sichtbar_in(element: Any, feld: Any) -> None:
    """Das Element steht ganz im sichtbaren Bereich des Felds und des Fensters."""
    lage = element.evaluate(
        "(el, feld) => { const e = el.getBoundingClientRect(), f = feld.getBoundingClientRect();"
        " return {unten: e.bottom, feldUnten: f.bottom, oben: e.top, feldOben: f.top, fenster: window.innerHeight}; }",
        feld.element_handle(),
    )
    assert lage["oben"] >= lage["feldOben"] - 1, lage
    assert lage["unten"] <= lage["feldUnten"] + 1, lage
    assert lage["unten"] <= lage["fenster"], lage
