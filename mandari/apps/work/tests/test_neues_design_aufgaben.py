# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Aufgaben (Issue #951, Teilpaket 4): Board und Neue Aufgabe.

Geprüft werden die Seiten, die Karten in den Antworten der Board-API (Schnellanlage) und des Panels (OOB), die
Kopplung an kanbanBoard (IDs, Klassen, Datenattribute), Rechte und die Bausteine. Das Verhalten im Browser (Ziehen,
Panel, Schnellanlage) prüft tests_e2e/test_teil4_neu.py.
"""

from __future__ import annotations

import re
from datetime import timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from apps.common.feldverschluesselung import pks_wo
from apps.common.tests.factories import MembershipFactory, UserFactory
from apps.work.motions.models import Motion
from apps.work.tasks.models import Task, TaskLabel
from apps.work.tasks.tests.test_board_page import PLACEHOLDER, read_config

pytestmark = pytest.mark.django_db

VORLAGEN = Path(settings.BASE_DIR) / "templates" / "work" / "tasks" / "neu"


@pytest.fixture
def person(org: Any, make_member: Any) -> Any:
    return make_member(org, ["tasks.view", "tasks.create", "tasks.manage", "motions.view"], email="vera@example.org")


@pytest.fixture
def bestand(org: Any, person: Any, make_member: Any) -> dict[str, Any]:
    kollegin = make_member(org, ["tasks.view"], email="mira@example.org")
    label = TaskLabel.objects.create(organization=org, name="Haushalt & Finanzen", color="amber")
    offen = Task.objects.create(
        organization=org,
        title="Rede vorbereiten",
        created_by=person,
        assigned_to=person,
        visibility="organization",
        priority="urgent",
        due_date=timezone.localdate() - timedelta(days=1),
        description="Kernpunkte",
    )
    offen.labels.add(label)
    Task.objects.create(
        organization=org,
        title="Presse",
        created_by=person,
        assigned_to=kollegin,
        visibility="organization",
        status="in_progress",
        priority="high",
    )
    Task.objects.create(
        organization=org,
        title="Erledigt",
        created_by=person,
        assigned_to=person,
        visibility="organization",
        status="done",
        is_completed=True,
    )
    return {"offen": offen, "label": label, "kollegin": kollegin}


def _url(name: str, org: Any, **kwargs: Any) -> str:
    return reverse(f"work:{name}", kwargs={"org_slug": org.slug, **kwargs})


def test_board(org: Any, person: Any, bestand: dict[str, Any], client_for: Any) -> None:
    client = client_for(person.user)
    html = client.get(_url("tasks", org)).content.decode()
    for kennung in ("column-todo", "column-in_progress", "column-done", "count-todo", "task-panel-container"):
        assert f'id="{kennung}"' in html, kennung
    assert f'id="task-card-{bestand["offen"].id}"' in html
    assert 'class="task-card ' in html and f'data-card-label="{bestand["label"].id}"' in html
    assert "Haushalt &amp; Finanzen" in html and "überfällig" in html and "Dringend" in html
    assert "Sortable.min.js" in html
    assert "1 überfällig" in html
    for url in (
        _url("tasks", org) + "?view=all",
        _url("tasks", org) + "?view=all&completed=1&priority=urgent&q=Rede",
        _url("tasks", org) + f"?view=my&label={bestand['label'].id}&overdue=1",
        _url("tasks", org) + f"?open={bestand['offen'].id}",
    ):
        assert client.get(url).status_code == 200, url


def test_board_konfiguration_komponenten_und_kein_inline_skript(
    org: Any, person: Any, bestand: dict[str, Any], client_for: Any
) -> None:
    antwort = client_for(person.user).get(_url("tasks", org) + f"?open={bestand['offen'].id}")
    html = antwort.content.decode()
    for komponente in ("kanbanBoard", "importManager", "fileImportManager"):
        assert f'x-data="{komponente}"' in html, komponente
    konfiguration = read_config(html)
    assert konfiguration["autoOpenTaskId"] == str(bestand["offen"].id)
    assert konfiguration["urls"]["api"] == _url("tasks_api", org)
    assert konfiguration["urls"]["panel"] == f"/work/{org.slug}/tasks/{PLACEHOLDER}/panel/"
    for marker in ("function kanbanBoard", "kanbanBoardInstance", "function importManager", ".kanban-board {"):
        assert marker not in html, marker
    assert not re.search(r"\son(change|click|submit)=\"", html)
    vorlagen = {t.name for t in antwort.templates if t.name}
    for vorlage in (
        "work/tasks/neu/_filter.html",
        "work/tasks/neu/_spalte.html",
        "work/tasks/neu/_weiteres.html",
        "work/tasks/partials/_import_modal.html",
        "work/tasks/partials/_file_import_modal.html",
        "cotton/ui/seitenblatt.html",
    ):
        assert vorlage in vorlagen, vorlage


def test_neue_aufgabe(org: Any, person: Any, bestand: dict[str, Any], client_for: Any) -> None:
    client = client_for(person.user)
    html = client.get(_url("task_create", org)).content.decode()
    assert 'x-data="assignmentHandler"' in html and 'id="task-tags" type="application/json"' in html
    motion = Motion.objects.create(organization=org, author=person, title="Antrag Radweg", visibility="organization")
    html = client.get(_url("task_create", org) + f"?related_motion={motion.id}").content.decode()
    assert "Antrag Radweg" in html
    assert f'name="related_motion" value="{motion.id}"' in html
    # Ungültig abgeschickt: dieselbe Vorlage mit Fehler am Titel
    fehler = client.post(_url("task_create", org), {"title": "", "priority": "medium", "status": "todo"})
    assert fehler.status_code == 200 and "work/tasks/neu/neu.html" in {t.name for t in fehler.templates}


class _Sichtbarkeit(HTMLParser):
    """Gewählte Option der Sichtbarkeit und Alpine-Ausdrücke, in denen ein Wert der Sichtbarkeit steht."""

    def __init__(self) -> None:
        super().__init__()
        self.gewaehlt: list[str] = []
        self.ausdruecke: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag == "input" and a.get("name") == "visibility" and "checked" in a:
            self.gewaehlt.append(a.get("value") or "")
        self.ausdruecke += [w or "" for k, w in attrs if k.startswith(("x-", "@", ":")) and "visibility:" in (w or "")]


def test_sichtbarkeit_vom_server_vorbelegt(org: Any, person: Any, client_for: Any) -> None:
    client = client_for(person.user)
    leer = _Sichtbarkeit()
    leer.feed(client.get(_url("task_create", org)).content.decode())
    assert leer.gewaehlt == ["private"]
    for wert, erwartet in (("organization", ["organization"]), ("unbekannt", ["private"])):
        sammler = _Sichtbarkeit()
        antwort = client.post(_url("task_create", org), {"title": "", "visibility": wert, "tags": "[]"})
        sammler.feed(antwort.content.decode())
        assert sammler.gewaehlt == erwartet, wert
        assert all(wert not in ausdruck for ausdruck in sammler.ausdruecke), sammler.ausdruecke


def test_anlegen_wie_bisher(org: Any, person: Any, client_for: Any) -> None:
    antwort = client_for(person.user).post(
        _url("task_create", org),
        {"title": "Neue Aufgabe", "priority": "high", "status": "todo", "visibility": "private", "tags": '["A"]'},
    )
    assert antwort.status_code == 302
    assert (
        Task.objects.get(pk__in=pks_wo(Task.objects.filter(), "title", lambda w: w == "Neue Aufgabe")).priority
        == "high"
    )


def test_schnellanlage_liefert_die_karte(org: Any, person: Any, client_for: Any) -> None:
    client = client_for(person.user)
    daten = {"action": "quick_add", "title": "Schnell", "status": "todo"}
    html = client.post(_url("tasks_api", org), daten, HTTP_HX_REQUEST="true").content.decode()
    assert "rounded-md border border-gray-200" in html and "border-l-4" not in html
    assert 'class="task-card' in html
    assert 'id="count-todo"' in html and "hx-swap-oob" in html


def test_panel_tauscht_die_karte(org: Any, person: Any, bestand: dict[str, Any], client_for: Any) -> None:
    client = client_for(person.user)
    aufgabe = bestand["offen"]
    url = _url("task_panel_action", org, task_id=aufgabe.id)
    daten = {"action": "toggle_label", "label_id": str(bestand["label"].id)}
    html = client.post(url, daten, HTTP_HX_REQUEST="true").content.decode()
    # Die Karte selbst trägt hx-swap-oob: htmx 2 setzt bei outerHTML das OOB-Element ein, eine Hülle mit derselben
    # Kennung ergäbe eine doppelte, verschachtelte Karte
    assert f'id="task-card-{aufgabe.id}" hx-swap-oob="outerHTML"' in html and "border-l-4" not in html
    assert html.count(f'id="task-card-{aufgabe.id}"') == 1


def test_import_nur_mit_erstellrecht(org: Any, bestand: dict[str, Any], client_for: Any) -> None:
    html = client_for(bestand["kollegin"].user).get(_url("tasks", org)).content.decode()
    assert "Exportieren" in html and "Aus Protokollen" not in html
    # Ohne Erstellrecht weder „Neue Aufgabe“ noch Schnellanlage (Knöpfe ohne Recht ausblenden, Entscheidung 07.12.2026)
    assert _url("task_create", org) not in html and "data-quick-add" not in html


def test_rechte_je_rolle(org: Any, person: Any, bestand: dict[str, Any], make_member: Any, client_for: Any) -> None:
    konto = UserFactory(email="gast@example.org")  # type: ignore[no-untyped-call]
    gast: Any = MembershipFactory(user=konto, organization=org, is_guest=True)  # type: ignore[no-untyped-call]
    ohne = make_member(org, ["dashboard.view"], email="ohne@example.org")
    for mitglied, erwartet in (
        (person, (200, 200)),
        (bestand["kollegin"], (200, 403)),
        (gast, (302, 302)),
        (ohne, (403, 403)),
    ):
        client = client_for(mitglied.user)
        codes = tuple(client.get(_url(name, org)).status_code for name in ("tasks", "task_create"))
        assert codes == erwartet, mitglied.user.email


def test_vorlagen_ohne_farbrahmen_chips_und_overlays() -> None:
    for datei in sorted(VORLAGEN.glob("*.html")):
        text = datei.read_text(encoding="utf-8")
        assert "border-l-4" not in text and "rounded-xl" not in text and ' style="' not in text, datei.name
        assert "fixed inset-0" not in text and "-100 dark:bg-{{" not in text, datei.name
        assert len(text.splitlines()) <= 300, datei.name
    board = (VORLAGEN / "board.html").read_text(encoding="utf-8")
    assert "<c-ui.seitenblatt" in board and "<c-rahmen.kopfband" in board
    assert "<c-ui.alpine-modal" in (VORLAGEN / "neu.html").read_text(encoding="utf-8")
