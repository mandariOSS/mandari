# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Befehle der RIS-Ansichten in Work (Issue #1590).

- ``work.document.create_from_inquiry``: Antwortentwurf von „Anfrage beantworten“ als Dokument übernehmen
  (``apps/work/ris/anfrage_dokument.py``, Issue #1488). Rechte wie die Übernahme in der Oberfläche: RIS-Daten
  anzeigen, Anträge erstellen und anzeigen (der Editor verlangt das Leserecht).
- ``work.risreassignment.revert``: Übernahme der Work-Daten nach einer Neuveröffentlichung im RIS zurücknehmen
  (``apps/work/ris/verknuepfungen.py``, Issues #547, #868). Recht „Organisationseinstellungen bearbeiten“: Die
  Rücknahme betrifft die Daten der ganzen Organisation, auch private Notizen und Redebeiträge anderer.

Das Umhängen selbst ist kein Befehl: Es läuft als Zeitplan im Worker, ohne Person, hinter ``WORK_RIS_RELINK``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from django.utils import timezone

from hub.commands import CommandError, HandlerResult
from hub.ris import neuveroeffentlichung as ris_neu

from ..ris import anfrage_dokument, verknuepfungen
from ..ris.models import RisNeuzuordnung
from . import Kontext, befehl

AUS_ANFRAGE: Final = "work.document.create_from_inquiry"
ZURUECKNEHMEN: Final = "work.risreassignment.revert"

UEBERNAHME_UNBEKANNT: Final = "Die Übernahme ist nicht bekannt."
KEIN_UMZUG: Final = "Bei dieser Zuordnung sind keine Daten umgezogen; es gibt nichts zurückzunehmen."
SCHON_ZURUECK: Final = "Diese Übernahme ist schon zurückgenommen."
ABGLEICH_LAEUFT: Final = (
    "Gerade gleicht Work die Daten mit dem Ratsinformationssystem ab. Bitte versuchen Sie es in einigen Minuten erneut."
)


def inhalt_aus_anfrage(post: Mapping[str, Any]) -> dict[str, Any]:
    """Inhalt von ``work.document.create_from_inquiry`` aus dem Formular „Als Dokument übernehmen“."""
    return {"seal": str(post.get("siegel", ""))}


def inhalt_zuruecknehmen(post: Mapping[str, Any]) -> dict[str, Any]:
    """Inhalt von ``work.risreassignment.revert`` aus dem Formular „Übernahme zurücknehmen“."""
    return {"reassignment": str(post.get("uebernahme", ""))}


@befehl(AUS_ANFRAGE, recht=anfrage_dokument.RECHTE)
def aus_anfrage(kontext: Kontext) -> HandlerResult:
    paket = anfrage_dokument.oeffnen({"siegel": kontext.inhalt["seal"]}, kontext.organization, kontext.membership)
    if paket is None:
        raise CommandError.rule(anfrage_dokument.UNGUELTIG, "seal")
    dokument, neu = anfrage_dokument.anlegen(
        kontext.organization, kontext.membership, paket, heute=timezone.localdate()
    )
    if dokument is None:
        # Dasselbe Paket läuft gerade ein zweites Mal: Das Dokument steht gleich in der Liste
        raise CommandError.of(409, "schon-angelegt", anfrage_dokument.SCHON_ANGELEGT)
    if neu:
        kontext.protokoll("create", dokument, beschreibung="Dokument", quelle="anfrage")
    return kontext.quittung(dokument, created=neu)


@befehl(ZURUECKNEHMEN, recht="organization.edit")
def zuruecknehmen(kontext: Kontext) -> HandlerResult:
    eintrag: RisNeuzuordnung = kontext.hole(
        RisNeuzuordnung, kontext.inhalt["reassignment"], meldung=UEBERNAHME_UNBEKANNT, sperren=True
    )
    if eintrag.ergebnis != ris_neu.NACHFOLGER or eintrag.nach is None or not eintrag.verschoben:
        raise CommandError.rule(KEIN_UMZUG, "reassignment")
    if eintrag.zurueckgedreht_am is not None:
        raise CommandError.of(409, "schon-zurueckgenommen", SCHON_ZURUECK)
    bericht = verknuepfungen.zuruecknehmen(eintrag)
    if bericht.gesperrt:
        raise CommandError.of(409, "abgleich-laeuft", ABGLEICH_LAEUFT)
    kontext.protokoll(
        "update",
        eintrag,
        beschreibung="Übernahme aus dem Ratsinformationssystem",
        art=eintrag.art,
        zurueckgenommen=bericht.datensaetze,
        offen=len(bericht.offen),
    )
    return kontext.quittung(eintrag, art=eintrag.art, datensaetze=bericht.datensaetze, offen=len(bericht.offen))
