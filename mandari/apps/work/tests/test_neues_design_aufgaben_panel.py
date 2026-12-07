# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Aufgaben-Panel im neuen Erscheinungsbild (Issue #951, Entscheidung 07.12.2026): innen Abschnitte statt Kästen, Labels
als Punkt mit Text.

Das neue Board fordert Panel und Teilfragmente mit dem Kopf ``X-Work-Gestaltung: neu`` an (``task-board.ts`` gibt die
hx-headers des Boards bei ``htmx.ajax`` mit); ohne Kopf bleibt die bisherige Fassung. Geprüft werden Gleichstand
(bearbeitbar, lesend, Ende-zu-Ende-Kommentar), die Antworten der Aktionen und die Bausteine.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.work.e2e.models import E2ERaum
from apps.work.tasks.models import Task, TaskChecklistItem, TaskLabel
from apps.work.tests.gleichstand import fehlt, funktionen

pytestmark = pytest.mark.django_db

VORLAGEN = Path(settings.BASE_DIR) / "templates" / "work" / "tasks" / "neu"
NEU = {"HTTP_X_WORK_GESTALTUNG": "neu", "HTTP_HX_REQUEST": "true"}
BISHER = {"HTTP_HX_REQUEST": "true"}

#: Begründete Unterschiede zur bisherigen Fassung:
#: - ``click()``: Die bisherige Ablagefläche öffnete die Dateiauswahl per Klick auf das Feld; neu ist es ein
#:   ``<label for>`` am Dateifeld (ohne Skript, per Tastatur erreichbar)
AUSNAHMEN = {"Aufruf click()"}


@pytest.fixture
def org(org: Any) -> Any:
    org.work_new_design = True
    org.save(update_fields=["work_new_design"])
    return org


@pytest.fixture
def person(org: Any, make_member: Any) -> Any:
    return make_member(org, ["tasks.view", "tasks.create", "tasks.manage"], email="vera@example.org")


@pytest.fixture
def aufgabe(org: Any, person: Any, client_for: Any) -> Task:
    label = TaskLabel.objects.create(organization=org, name="Haushalt & Finanzen", color="amber")
    TaskLabel.objects.create(organization=org, name="Presse", color="sky")
    aufgabe = Task.objects.create(
        organization=org,
        title="Rede vorbereiten",
        description="Kernpunkte",
        created_by=person,
        assigned_to=person,
        visibility="organization",
    )
    aufgabe.labels.add(label)
    TaskChecklistItem.objects.create(task=aufgabe, title="Zahlen prüfen", is_completed=True, position=0)
    TaskChecklistItem.objects.create(task=aufgabe, title="Entwurf schreiben", position=1)
    client = client_for(person.user)
    aktion = _url("task_panel_action", org, task_id=aufgabe.id)
    client.post(aktion, {"action": "add_comment", "content": "Bitte bis Freitag"}, **BISHER)
    datei = SimpleUploadedFile("notiz.txt", b"Inhalt", content_type="text/plain")
    client.post(aktion, {"action": "upload_attachment", "file": datei}, **BISHER)
    assert aufgabe.attachments.count() == 1 and aufgabe.checklist_items.count() == 2
    return aufgabe


def _url(name: str, org: Any, **kwargs: Any) -> str:
    return reverse(f"work:{name}", kwargs={"org_slug": org.slug, **kwargs})


def _panels(client: Any, org: Any, aufgabe: Task) -> tuple[str, str, str]:
    url = _url("task_panel", org, task_id=aufgabe.id)
    bisher, neu = client.get(url, **BISHER), client.get(url, **NEU)
    assert bisher.status_code == neu.status_code == 200
    vorlagen = {t.name for t in neu.templates}
    assert "work/tasks/neu/_panel.html" in vorlagen and "work/tasks/_panel.html" not in vorlagen
    assert "work/tasks/neu/_panel.html" not in {t.name for t in bisher.templates}
    return url, bisher.content.decode(), neu.content.decode()


def test_gleichstand_bearbeitbar(org: Any, person: Any, aufgabe: Task, client_for: Any) -> None:
    url, bisher, neu = _panels(client_for(person.user), org, aufgabe)
    assert fehlt(funktionen(bisher, url, nur_main=False), funktionen(neu, url, nur_main=False), AUSNAHMEN) == []
    # Abschnitte statt Kästen, Labels als Punkt mit Text
    for titel in ("Labels", "Checkliste", "Anhänge", "Aktivität"):
        assert re.search(rf'<h2 [^>]*class="text-base font-semibold[^"]*">{titel}[ <]', neu), titel
    assert "bg-amber-500" in neu and "Haushalt &amp; Finanzen" in neu
    assert "1 von 2 erledigt" in neu and "notiz.txt" in neu and "Bitte bis Freitag" in neu
    assert "rounded-lg border" not in neu and "bg-gray-50 dark:bg-gray-800/50 rounded" not in neu


def test_gleichstand_lesend(org: Any, aufgabe: Task, make_member: Any, client_for: Any) -> None:
    kollegin = make_member(org, ["tasks.view"], email="mira@example.org")
    url, bisher, neu = _panels(client_for(kollegin.user), org, aufgabe)
    assert fehlt(funktionen(bisher, url, nur_main=False), funktionen(neu, url, nur_main=False)) == []
    assert 'id="task-update-form"' not in neu and "Aufgabe löschen" not in neu and "Label hinzufügen" not in neu
    assert "Rede vorbereiten" in neu and "Kernpunkte" in neu and "Haushalt &amp; Finanzen" in neu
    # Kommentieren geht auch ohne Bearbeitungsrecht
    assert 'value="add_comment"' in neu


def test_gleichstand_verschluesselter_kommentar(org: Any, person: Any, aufgabe: Task, client_for: Any) -> None:
    E2ERaum.objects.update_or_create(organization=org, defaults={"aktiv": True})
    url, bisher, neu = _panels(client_for(person.user), org, aufgabe)
    assert fehlt(funktionen(bisher, url, nur_main=False), funktionen(neu, url, nur_main=False), AUSNAHMEN) == []
    assert 'x-data="e2eKommentarFormular"' in neu and 'value="add_comment"' not in neu


@pytest.mark.parametrize(
    ("aktion", "vorlage_neu", "vorlage_bisher"),
    [
        ("add_checklist_item", "work/tasks/neu/_panel_checkliste.html", "work/tasks/_panel_checklist.html"),
        ("toggle_label", "work/tasks/neu/_panel_labels.html", "work/tasks/_panel_labels.html"),
        ("add_comment", "work/tasks/neu/_panel_aktivitaet.html", "work/tasks/_panel_activity.html"),
        ("toggle_complete", "work/tasks/neu/_panel.html", "work/tasks/_panel.html"),
    ],
)
def test_aktionen_antworten_in_der_fassung_des_boards(
    org: Any, person: Any, aufgabe: Task, client_for: Any, aktion: str, vorlage_neu: str, vorlage_bisher: str
) -> None:
    client = client_for(person.user)
    url = _url("task_panel_action", org, task_id=aufgabe.id)
    label = TaskLabel.objects.filter(organization=org).exclude(id__in=aufgabe.labels.values("id")).get()
    daten = {"action": aktion, "title": "Neu", "label_id": str(label.id), "content": "Gut"}
    for kopf, erwartet, fremd in ((NEU, vorlage_neu, vorlage_bisher), (BISHER, vorlage_bisher, vorlage_neu)):
        antwort = client.post(url, daten, **kopf)
        assert antwort.status_code == 200, (aktion, antwort.status_code)
        vorlagen = {t.name for t in antwort.templates}
        assert erwartet in vorlagen and fremd not in vorlagen, (aktion, sorted(vorlagen))


def test_anhang_hochladen_antwortet_neu(org: Any, person: Any, aufgabe: Task, client_for: Any) -> None:
    client = client_for(person.user)
    datei = SimpleUploadedFile("zweite.txt", b"Mehr", content_type="text/plain")
    antwort = client.post(
        _url("task_panel_action", org, task_id=aufgabe.id), {"action": "upload_attachment", "file": datei}, **NEU
    )
    assert antwort.status_code == 200
    assert "work/tasks/neu/_panel_anhaenge.html" in {t.name for t in antwort.templates}
    assert "zweite.txt" in antwort.content.decode()


def test_panel_vorlagen_ohne_kaesten() -> None:
    for datei in sorted(VORLAGEN.glob("_panel*.html")):
        text = datei.read_text(encoding="utf-8")
        assert "rounded-lg border" not in text and "bg-gray-50" not in text and "shadow" not in text, datei.name
        assert "-100 dark:bg-{{" not in text and ' style="' not in text, datei.name
    labels = (VORLAGEN / "_panel_labels.html").read_text(encoding="utf-8")
    assert "bg-{{ label.color }}-500" in labels
