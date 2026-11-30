# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Nichtöffentliche Unterlage einlesen und TOPs übernehmen als Befehle (Issue #1590, Ablauf Issue #873).

Die Views (``apps/work/faction/views/internal_import.py``) lesen nur das Formular; Rechte, Prüfung der Datei und das
Schreiben über ``apps.work.faction.internal_documents`` liegen hier.

- ``work.factionmeeting.upload_internal_document``: PDF einlesen, im Ordner „Nichtöffentliche Vorgänge“ ablegen und TOPs
  vorschlagen. Die Vorschläge liest die Seite danach mit ``internal_documents.proposals_for`` (verschlüsselt
  zwischengespeichert); die Quittung nennt nur ihre Zahl, nie Titel.
- ``work.factionmeeting.import_internal_items``: gewählte Vorschläge als nichtöffentliche TOPs anlegen.

Nur vereidigte Mitglieder mit Genehmigungsrecht und „Dokumente anzeigen“ (``internal_documents.can_import``), sonst 403;
nur solange die Tagesordnung offen ist (409).
"""

from __future__ import annotations

import logging
from typing import Any, Final

from hub.commands import CommandError, HandlerResult

from . import Kontext, befehl, formulare
from .fraktionssitzungen import ANSEHEN, sitzung, verwehrt

logger = logging.getLogger(__name__)

EINLESEN: Final = "work.factionmeeting.upload_internal_document"
UEBERNEHMEN: Final = "work.factionmeeting.import_internal_items"

UNTERLAGE_UNBEKANNT: Final = "Unterlage nicht gefunden."
#: Größte Unterlage (gescannte Sitzungsunterlagen sind selten größer)
MAX_BYTES: Final = 25 * 1024 * 1024


def _sitzung(kontext: Kontext) -> Any:
    """Sitzung, für die das Mitglied Unterlagen einlesen darf (403) und deren Tagesordnung offen ist (409)."""
    from apps.work.faction import internal_documents

    meeting = sitzung(kontext)
    if not internal_documents.can_import(kontext.membership, meeting):
        raise verwehrt(internal_documents.NOT_ALLOWED)
    if not internal_documents.is_editable(meeting):
        raise CommandError.of(409, "nicht-aenderbar", internal_documents.NOT_EDITABLE)
    return meeting


@befehl(EINLESEN, recht=ANSEHEN)
def einlesen(kontext: Kontext) -> HandlerResult:
    """
    PDF-Unterlage einlesen (``internal_documents.import_document``): Text erkennen, Datei ablegen, TOPs vorschlagen.
    Die Datei geht als Anlage des Befehls mit; ohne Datei, mit einer anderen Datei als PDF bis 25 MB oder unlesbar 422.
    """
    from django.core.exceptions import ValidationError

    from apps.common.uploads import PDF, validate_upload
    from apps.work.faction import internal_documents
    from apps.work.motions import non_public

    meeting = _sitzung(kontext)
    datei = formulare.dateien(kontext, "file")[0] if kontext.inhalt.get("file") else None
    try:
        validate_upload(datei, allowed=PDF, max_bytes=MAX_BYTES, bezeichnung="Datei")
    except ValidationError as exc:
        raise CommandError.rule(" ".join(exc.messages), "file") from None
    try:
        ergebnis = internal_documents.import_document(meeting, kontext.membership, datei)
    except Exception:
        # Wie bisher: Ein Fehler beim Erkennen oder Ablegen ist eine unlesbare Datei, kein Serverfehler
        logger.exception("Nichtöffentliche Unterlage für Sitzung %s nicht eingelesen", meeting.pk)
        raise CommandError.rule(non_public.UNREADABLE, "file") from None
    if ergebnis.error or ergebnis.motion is None:
        raise CommandError.rule(ergebnis.error or non_public.UNREADABLE, "file")
    return kontext.quittung(ergebnis.motion, meeting=str(meeting.pk), vorschlaege=len(ergebnis.proposals or []))


@befehl(UEBERNEHMEN, recht=ANSEHEN)
def uebernehmen(kontext: Kontext) -> HandlerResult:
    """
    Gewählte Vorschläge als nichtöffentliche TOPs anlegen (``internal_documents.confirm_items``); schon übernommene
    entstehen kein zweites Mal. Nur Unterlagen aus „Nichtöffentliche Vorgänge“, die das Mitglied sieht (sonst 404).
    """
    from apps.work.faction import internal_documents
    from apps.work.motions.models import Motion

    meeting = _sitzung(kontext)
    motion = kontext.hole(Motion, kontext.inhalt["document"], meldung=UNTERLAGE_UNBEKANNT)
    if not motion.is_sworn_in_only() or not motion.can_access(kontext.membership):
        raise CommandError.of(404, "nicht-gefunden", UNTERLAGE_UNBEKANNT)
    eintraege = list(kontext.inhalt["items"])
    auswahl = internal_documents.selected_proposals(
        numbers=[str(eintrag.get("number", "")) for eintrag in eintraege],
        titles=[str(eintrag["title"]) for eintrag in eintraege],
        chosen=[str(stelle) for stelle in range(len(eintraege))],
    )
    if not auswahl:
        raise CommandError.rule(internal_documents.NOTHING_SELECTED, "items")
    angelegt = internal_documents.confirm_items(meeting, kontext.membership, motion, auswahl)
    return kontext.quittung(meeting, document=str(motion.pk), angelegt=len(angelegt), gewaehlt=len(auswahl))
