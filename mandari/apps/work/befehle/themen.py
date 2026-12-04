# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Themenkatalog der Organisation als Befehle (Issue #1590): Thema anlegen, ändern, löschen.

Themen ordnen Dokumente und stellen die Fachgebiete der Mitglieder. Sie gehören der Mandantenverwaltung
(``apps.tenants.models.Topic``), die sie schreibt (``apps.tenants.schreiben``); Work prüft das Recht
„Organisationseinstellungen bearbeiten“, die Regeln der Seite (Name nötig und je Organisation eindeutig) und hält jede
Änderung im Änderungsprotokoll der Organisation fest.
"""

from __future__ import annotations

from typing import Any, Final

from apps.common.feldverschluesselung import erster_mit
from apps.tenants import schreiben
from hub.commands import CommandError, HandlerResult

from . import Kontext, befehl

ANLEGEN: Final = "work.topic.create"
AENDERN: Final = "work.topic.update"
LOESCHEN: Final = "work.topic.delete"
RECHT: Final = "organization.edit"

UNBEKANNT: Final = "Das Thema ist nicht bekannt."
NAME_FEHLT: Final = "Name ist erforderlich."
#: Farbe eines neuen Themas ohne Angabe
FARBE: Final = "blue"


def _thema(kontext: Kontext) -> Any:
    from apps.tenants.models import Topic

    return kontext.hole(Topic, kontext.inhalt["topic"], meldung=UNBEKANNT, sperren=True)


def _name(kontext: Kontext, *, bisher: Any = None) -> str:
    """Name ohne Leerraum am Rand; nötig und je Organisation eindeutig (Sätze der Seite)."""
    from apps.tenants.models import Topic

    name = str(kontext.inhalt.get("name", getattr(bisher, "name", ""))).strip()
    if not name:
        raise CommandError.rule(NAME_FEHLT, "name")
    andere = Topic.objects.filter(organization=kontext.organization)
    if bisher is not None:
        andere = andere.exclude(pk=bisher.pk)
    # Namen verschlüsselt (#1695): Vergleich nach dem Laden
    if erster_mit(andere, "name", name) is not None:
        raise CommandError.rule(f"Das Thema '{name}' existiert bereits.", "name")
    return name


@befehl(ANLEGEN, recht=RECHT)
def anlegen(kontext: Kontext) -> HandlerResult:
    """Thema am Ende des Katalogs anlegen."""
    name = _name(kontext)
    thema = schreiben.thema_anlegen(kontext.organization, name=name, color=str(kontext.inhalt.get("color", FARBE)))
    kontext.protokoll("create", thema, beschreibung=f"Thema {name}"[:500], farbe=thema.color)
    return kontext.quittung(thema)


@befehl(AENDERN, recht=RECHT)
def aendern(kontext: Kontext) -> HandlerResult:
    """Name, Farbe oder Sortierung ändern; nur die genannten Felder."""
    thema = _thema(kontext)
    alt = {"name": thema.name, "farbe": thema.color, "sortierung": thema.sort_order}
    schreiben.thema_speichern(
        thema,
        name=_name(kontext, bisher=thema),
        color=str(kontext.inhalt.get("color", thema.color)),
        sort_order=int(kontext.inhalt.get("sort_order", thema.sort_order)),
    )
    neu = {"name": thema.name, "farbe": thema.color, "sortierung": thema.sort_order}
    geaendert = {feld: {"alt": alt[feld], "neu": wert} for feld, wert in neu.items() if alt[feld] != wert}
    kontext.protokoll("update", thema, beschreibung=f"Thema {thema.name}"[:500], **geaendert)
    return kontext.quittung(thema)


@befehl(LOESCHEN, recht=RECHT)
def loeschen(kontext: Kontext) -> HandlerResult:
    """Thema löschen; Dokumente und Fachgebiete verlieren nur die Zuordnung."""
    thema = _thema(kontext)
    quittung = kontext.quittung(thema)
    kontext.protokoll("delete", thema, beschreibung=f"Thema {thema.name}"[:500])
    schreiben.thema_loeschen(thema)
    return quittung
