# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Eigenes der Person als Befehle (Issue #1590): Benachrichtigungen, Hinweise auf der Startseite, „Was ist neu?“.

Diese Befehle ändern nur Angaben der Person selbst; dafür genügt die aktive Mitgliedschaft (``EIGENES``), auch als
Gast, wie bei den Seiten dazu:

- ``work.notification.mark_seen``: eine eigene Benachrichtigung als gelesen markieren. Ist sie eine Ankündigung, gilt
  sie in allen Organisationen der Person als gelesen (Issue #857).
- ``work.notification.mark_all_seen``: alle eigenen Benachrichtigungen dieser Organisation als gelesen markieren, die
  bis zum genannten Zeitpunkt eingegangen sind; die Quittung nennt unter ``count`` ihre Zahl.
- ``work.hint.postpone``: einen Hinweis der Startseite zurückstellen („Später“), bisher die Empfehlung zum zweiten
  Faktor (``apps.work.dashboard.hinweise``).
- ``work.news.mark_seen``: den jetzigen Stand von „Was ist neu?“ als gesehen merken (Issue #1463), wenn der
  genannte Tag nicht vor dem jüngsten Eintrag liegt.

Kein Eintrag im Prüfprotokoll der Organisation: Es ändert sich nur, was die Person selbst gelesen oder zurückgestellt
hat, keine Daten der Organisation.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Final, cast

from hub.commands import CommandError, HandlerResult

from .. import neuigkeiten
from ..dashboard import hinweise
from ..notifications import ankuendigung
from ..notifications.models import Notification
from ..notifications.services import NotificationHub
from . import EIGENES, Kontext, befehl

GELESEN: Final = "work.notification.mark_seen"
ALLE_GELESEN: Final = "work.notification.mark_all_seen"
HINWEIS_ZURUECKSTELLEN: Final = "work.hint.postpone"
NEUIGKEITEN_GESEHEN: Final = "work.news.mark_seen"

UNBEKANNT: Final = "Die Benachrichtigung ist nicht bekannt."
#: Hinweise, die sich zurückstellen lassen
ZWEI_FAKTOR: Final = "two_factor"


@befehl(GELESEN, recht=EIGENES)
def gelesen(kontext: Kontext) -> HandlerResult:
    """Eigene Benachrichtigung als gelesen markieren; Benachrichtigungen anderer sind 404."""
    benachrichtigung: Notification = kontext.hole(
        Notification, kontext.inhalt["notification"], meldung=UNBEKANNT, recipient=kontext.membership
    )
    # Modell und Hub ohne Typangaben
    cast(Any, benachrichtigung).mark_as_read()
    cast(Any, NotificationHub).invalidate_count_cache(kontext.membership)
    # Ankündigung (Glocke oder Hinweisband auf Start): gelesen in allen Organisationen der Person
    ankuendigung.gelesen(benachrichtigung)
    return kontext.quittung(benachrichtigung)


@befehl(ALLE_GELESEN, recht=EIGENES)
def alle_gelesen(kontext: Kontext) -> HandlerResult:
    """Alle eigenen Benachrichtigungen der Organisation als gelesen markieren, die bis ``until`` eingegangen sind."""
    bis = datetime.fromisoformat(str(kontext.inhalt["until"]).replace("Z", "+00:00").replace("z", "+00:00"))
    anzahl = NotificationHub.mark_all_as_read(kontext.membership, bis=bis)
    return kontext.quittung(kontext.membership, count=anzahl)


@befehl(HINWEIS_ZURUECKSTELLEN, recht=EIGENES)
def hinweis_zurueckstellen(kontext: Kontext) -> HandlerResult:
    """Hinweis der Startseite für einige Tage zurückstellen (nur das eigene Konto)."""
    if kontext.inhalt["hint"] != ZWEI_FAKTOR:
        raise CommandError.rule("Diesen Hinweis gibt es nicht.", "hint")
    hinweise.zwei_faktor_spaeter(kontext.membership.user)
    return kontext.quittung(kontext.membership, hint=ZWEI_FAKTOR)


@befehl(NEUIGKEITEN_GESEHEN, recht=EIGENES)
def neuigkeiten_gesehen(kontext: Kontext) -> HandlerResult:
    """
    Das Neueste in „Was ist neu?“ als gesehen merken; der Punkt neben der Version entfällt. Liegt ``until`` vor dem
    jüngsten Eintrag, hat die Person ihn noch nicht gesehen: Dann bleibt der Stand, und die Quittung sagt ``seen`` nein.
    """
    juengster = neuigkeiten.juengster_tag()
    gesehen = juengster is None or date.fromisoformat(str(kontext.inhalt["until"])) >= juengster
    if gesehen:
        neuigkeiten.als_gesehen_merken(kontext.membership.user)
    return kontext.quittung(kontext.membership, seen=gesehen)
