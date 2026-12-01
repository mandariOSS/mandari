# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Textbausteine und Standard-Tagesordnungspunkte als Befehle (Issue #85, Befehlsschicht #1588): anlegen, ändern,
löschen.

Das kleine Beispiel des Musters aus ``apps.session.befehle``: Vertrag in ``hub/contracts/schemas/session.textblock.*``,
Fachfunktion hier, die View (``apps/session/views/textblocks.py``) liest nur das Formular. Recht: „Einstellungen
verwalten“. Textbausteine sind interne Formulierungshilfen des Mandanten, kein Teil des RIS-Bestands; deshalb gibt es
keine Ereignisse für die Drehscheibe, wohl aber Einträge im Prüfprotokoll. Dasselbe gilt für Standard-TOPs
(``session.standard_agenda_item.*``): Sie sind Vorgaben für neue Tagesordnungen, erst die übernommenen Punkte gehören
zur Sitzung.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from hub.commands import CommandError, HandlerResult

from ..models import SessionOrganization, SessionStandardAgendaItem, SessionTextBlock
from . import Kontext, befehl

ANLEGEN: Final = "session.textblock.create"
AENDERN: Final = "session.textblock.update"
LOESCHEN: Final = "session.textblock.delete"
RECHT: Final = "manage_settings"
#: Felder des Vertrags, die ein Textbaustein speichert
FELDER: Final = ("title", "content", "category", "order", "is_active")
UNBEKANNT: Final = "Der Textbaustein ist nicht bekannt."

TOP_ANLEGEN: Final = "session.standard_agenda_item.create"
TOP_AENDERN: Final = "session.standard_agenda_item.update"
TOP_LOESCHEN: Final = "session.standard_agenda_item.delete"
#: Felder des Vertrags, die ein Standard-TOP speichert (ohne Gremium, das als Kennung kommt)
TOP_FELDER: Final = ("name", "placement", "order", "is_public", "is_active")
TOP_UNBEKANNT: Final = "Standard-TOP nicht gefunden."
GREMIUM_UNBEKANNT: Final = "Das Gremium ist nicht bekannt."


@befehl(ANLEGEN, recht=RECHT)
def anlegen(kontext: Kontext) -> HandlerResult:
    """Textbaustein anlegen."""
    baustein = SessionTextBlock.objects.create(tenant=kontext.tenant, **_werte(kontext))
    kontext.protokoll("create", baustein, titel=baustein.title, kategorie=baustein.category)
    return kontext.quittung(baustein)


@befehl(AENDERN, recht=RECHT)
def aendern(kontext: Kontext) -> HandlerResult:
    """Textbaustein ändern; nur die genannten Felder ändern sich."""
    baustein = kontext.hole(SessionTextBlock, kontext.inhalt["textblock"], meldung=UNBEKANNT, sperren=True)
    werte = _werte(kontext)
    for feld, wert in werte.items():
        setattr(baustein, feld, wert)
    baustein.save()
    kontext.protokoll("update", baustein, titel=baustein.title, kategorie=baustein.category, felder=sorted(werte))
    return kontext.quittung(baustein)


@befehl(LOESCHEN, recht=RECHT)
def loeschen(kontext: Kontext) -> HandlerResult:
    """Textbaustein löschen."""
    baustein = kontext.hole(SessionTextBlock, kontext.inhalt["textblock"], meldung=UNBEKANNT, sperren=True)
    quittung = kontext.quittung(baustein)
    kontext.protokoll("delete", baustein)
    baustein.delete()
    return quittung


def _werte(kontext: Kontext) -> Mapping[str, Any]:
    """Felder des Inhalts für das Modell; Texte ohne Leerraum am Rand (nur Leerraum: 422)."""
    werte = {feld: kontext.inhalt[feld] for feld in FELDER if feld in kontext.inhalt}
    return {**werte, **kontext.texte("title", "content")}


@befehl(TOP_ANLEGEN, recht=RECHT)
def top_anlegen(kontext: Kontext) -> HandlerResult:
    """Standard-TOP anlegen."""
    top = SessionStandardAgendaItem.objects.create(tenant=kontext.tenant, **_top_werte(kontext))
    kontext.protokoll("create", top, betreff=top.name, position=top.placement)
    return kontext.quittung(top)


@befehl(TOP_AENDERN, recht=RECHT)
def top_aendern(kontext: Kontext) -> HandlerResult:
    """Standard-TOP ändern; nur die genannten Felder ändern sich."""
    top = kontext.hole(
        SessionStandardAgendaItem, kontext.inhalt["standard_agenda_item"], meldung=TOP_UNBEKANNT, sperren=True
    )
    werte = _top_werte(kontext)
    for feld, wert in werte.items():
        setattr(top, feld, wert)
    top.save()
    kontext.protokoll("update", top, betreff=top.name, position=top.placement)
    return kontext.quittung(top)


@befehl(TOP_LOESCHEN, recht=RECHT)
def top_loeschen(kontext: Kontext) -> HandlerResult:
    """Standard-TOP löschen; übernommene Punkte bestehender Tagesordnungen bleiben."""
    top = kontext.hole(
        SessionStandardAgendaItem, kontext.inhalt["standard_agenda_item"], meldung=TOP_UNBEKANNT, sperren=True
    )
    quittung = kontext.quittung(top)
    kontext.protokoll("delete", top)
    top.delete()
    return quittung


def _top_werte(kontext: Kontext) -> dict[str, Any]:
    """Felder des Inhalts für das Modell; das Gremium muss zum Mandanten gehören (sonst 422 am Feld)."""
    werte: dict[str, Any] = {feld: kontext.inhalt[feld] for feld in TOP_FELDER if feld in kontext.inhalt}
    werte.update(kontext.texte("name"))
    if "organization" in kontext.inhalt:
        kennung = kontext.inhalt["organization"]
        gremium = SessionOrganization.objects.filter(tenant=kontext.tenant, pk=kennung).first() if kennung else None
        if kennung and gremium is None:
            raise CommandError.rule(GREMIUM_UNBEKANNT, "organization")
        werte["organization"] = gremium
    return werte
