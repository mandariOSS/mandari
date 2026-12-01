# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Formulare des Aufgabenbereichs als Inhalt der Befehle (Issue #1590, ``apps.work.befehle.aufgaben``).

Die Views lesen damit nur die Anfrage in die Form des Vertrags: Leerraum am Rand weg, leere Angaben weg bzw. als
``null``, Listen als Listen. Geprüft wird beim Befehl, nicht hier.
"""

from __future__ import annotations

import json
from typing import Any

from .forms import WEITERE_GESENDET, WEITERE_STAND

#: Felder des Formulars „Neue Aufgabe“, die leer wegfallen (dann gilt die Vorgabe der Aufgabe)
NEU_FELDER = ("description", "status", "priority", "visibility", "due_date", "assigned_to", "related_motion")
#: Felder des Panels, die als Text mitgehen
PANEL_TEXTE = ("title", "description", "status", "priority", "visibility")
#: Felder des Panels, die leer „ohne“ heißen
PANEL_OHNE = ("due_date", "assigned_to")


def _wert(post: Any, feld: str, vorgabe: str = "") -> str:
    return str(post[feld]).strip() if feld in post else vorgabe


def neue_aufgabe(post: Any) -> dict[str, Any]:
    """Formular „Neue Aufgabe“ als Inhalt von ``work.task.create``."""
    inhalt: dict[str, Any] = {"title": _wert(post, "title")}
    for feld in NEU_FELDER:
        if _wert(post, feld):
            inhalt[feld] = _wert(post, feld)
    roh = _wert(post, "tags")
    if roh:
        try:
            inhalt["tags"] = json.loads(roh)
        except ValueError:
            inhalt["tags"] = roh  # kein JSON: Der Vertrag lehnt ab, das Formular zeigt es am Feld
    if WEITERE_GESENDET in post:
        inhalt["additional_assignees"] = post.getlist("weitere_zustaendige")
    return inhalt


def schnelle_aufgabe(post: Any) -> dict[str, Any]:
    """Schnelleingabe auf dem Board als Inhalt von ``work.task.create``."""
    return {
        "title": _wert(post, "title"),
        "status": _wert(post, "status", "todo"),
        "priority": _wert(post, "priority", "medium"),
    }


def panel(post: Any, task: Any) -> dict[str, Any]:
    """Panel-Formular als Inhalt von ``work.task.update``; nur die gesendeten Felder."""
    inhalt: dict[str, Any] = {"task": str(task.pk)}
    for feld in PANEL_TEXTE:
        if feld in post:
            inhalt[feld] = _wert(post, feld) if feld == "title" else str(post[feld])
    for feld in PANEL_OHNE:
        if feld in post:
            inhalt[feld] = _wert(post, feld) or None
    if WEITERE_GESENDET in post:
        inhalt["additional_assignees"] = post.getlist("weitere_zustaendige")
    if WEITERE_STAND in post:
        inhalt["additional_assignees_known"] = [t.strip() for t in _wert(post, WEITERE_STAND).split(",") if t.strip()]
    return inhalt


def label(post: Any) -> dict[str, Any]:
    """Neues Label als Inhalt von ``work.task_label.create``; ohne Farbe die Vorgabe."""
    inhalt: dict[str, Any] = {"name": _wert(post, "name")}
    if _wert(post, "color"):
        inhalt["color"] = _wert(post, "color")
    return inhalt
