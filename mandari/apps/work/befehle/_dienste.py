# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gemeinsames der Befehle für die Organisation (Issue #1590): Fehler der Dienste als Ablehnung des Befehls.

Die Dienste in ``apps/work/organization/services.py`` melden fachliche Hindernisse als ``ServiceError`` mit einem
ganzen Satz und einer Meldungsstufe. Im Befehl wird daraus dieselbe Ablehnung über beide Wege:

- Stufe „Warnung“ (schon Mitglied, Einladung schon offen): 409 ``schon-vorhanden``; die Oberfläche zeigt den Satz als
  Warnung wie bisher (``ist_hinweis``).
- sonst: 422 ``unzulaessig`` mit dem Satz (``CommandError.rule``); die Oberfläche zeigt ihn unverändert.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Final

from django.contrib.messages import constants as message_levels
from django.http import Http404

from hub.commands import CommandError, Ergebnis

from ..organization.services import ServiceError

#: Art der Ablehnung, wenn es das Gewünschte schon gibt (Stufe „Warnung“ der Dienste)
SCHON_VORHANDEN: Final = "schon-vorhanden"
#: Art der Ablehnung bei fehlendem Recht für die einzelne Handlung
KEIN_RECHT: Final = "keine-berechtigung"


@contextmanager
def dienstfehler(*, feld: str | None = None) -> Iterator[None]:
    """``ServiceError`` aus dem Block als Ablehnung des Befehls mit demselben Satz (siehe Moduldokumentation)."""
    try:
        yield
    except ServiceError as fehler:
        if fehler.level == message_levels.WARNING:
            raise CommandError.of(409, SCHON_VORHANDEN, str(fehler)) from None
        raise CommandError.rule(str(fehler), feld) from None


@contextmanager
def nicht_gefunden(meldung: str) -> Iterator[None]:
    """``Http404`` aus Selektoren im Block als 404 des Befehls mit fester Meldung."""
    try:
        yield
    except Http404:
        raise CommandError.of(404, "nicht-gefunden", meldung) from None


def verweigert(meldung: str) -> CommandError:
    """403 für eine Handlung, die die Person nicht darf, mit dem Satz der Oberfläche."""
    return CommandError.of(403, KEIN_RECHT, meldung)


def ist_hinweis(ergebnis: Ergebnis) -> bool:
    """Ist die Ablehnung nur ein Hinweis (schon vorhanden), den die Oberfläche als Warnung zeigt?"""
    return ergebnis.problem is not None and ergebnis.problem.kind == SCHON_VORHANDEN


def angabe(ergebnis: Ergebnis, schluessel: str, vorgabe: Any = None) -> Any:
    """Angabe aus den Daten der Quittung (etwa ``mail``), ``vorgabe`` ohne Quittung oder ohne die Angabe."""
    if ergebnis.quittung is None:
        return vorgabe
    return ergebnis.quittung.data.get(schluessel, vorgabe)


def text(inhalt: Any, feld: str, vorgabe: Any = "") -> str:
    """
    Textfeld des Inhalts ohne Leerraum am Rand, ``vorgabe`` ohne das Feld. Anders als ``Kontext.texte`` ist ein leeres
    Feld erlaubt: Es leert die Angabe wie das leere Feld auf der Seite; ob sie nötig ist, prüft der Dienst.
    """
    return str(inhalt.get(feld, vorgabe) or "").strip()
