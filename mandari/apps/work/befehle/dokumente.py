# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Befehle für Dokumente in Work (Issue #1600, erste Befehle von #1590).

- ``work.document.set_draft_mark``: Dokument als Entwurf kennzeichnen (Wasserzeichen „Entwurf“ im Editor und im PDF)
  oder die Kennzeichnung aufheben. Recht „Eigene Anträge bearbeiten“ und Bearbeitungszugriff auf das Dokument.
- ``work.template.create_from_document``: Vorlage der Organisation aus einem Dokument, mit dessen Briefpapier
  (``apps/work/motions/vorlagen.py``). Recht „Organisationseinstellungen bearbeiten“ und Zugriff auf das Dokument.
"""

from __future__ import annotations

from typing import Final

from hub.commands import CommandError, HandlerResult

from ..motions import vorlagen
from ..motions.models import Motion
from . import Kontext, befehl

ENTWURF_KENNZEICHNEN: Final = "work.document.set_draft_mark"
VORLAGE_AUS_DOKUMENT: Final = "work.template.create_from_document"

DOKUMENT_UNBEKANNT: Final = "Das Dokument ist nicht bekannt."
KEIN_BEARBEITEN: Final = "Dieses Dokument dürfen Sie nicht bearbeiten."
BRIEFPAPIER_ZU_GROSS: Final = "Das Briefpapier des Dokuments ist zu groß für eine Vorlage."


def _dokument(kontext: Kontext, *, sperren: bool = False) -> Motion:
    """Dokument der Organisation, das die Person sehen darf; sonst 404 (auch, wenn sie es nicht sehen darf)."""
    dokument: Motion = kontext.hole(Motion, kontext.inhalt["document"], meldung=DOKUMENT_UNBEKANNT, sperren=sperren)
    if not dokument.can_access(kontext.membership):
        raise CommandError.of(404, "nicht-gefunden", DOKUMENT_UNBEKANNT)
    return dokument


@befehl(ENTWURF_KENNZEICHNEN, recht="motions.edit")
def entwurf_kennzeichnen(kontext: Kontext) -> HandlerResult:
    dokument = _dokument(kontext, sperren=True)
    if not dokument.can_edit(kontext.membership):
        raise CommandError.of(403, "keine-berechtigung", KEIN_BEARBEITEN)
    wert = bool(kontext.inhalt["draft_mark"])
    if dokument.draft_mark != wert:
        dokument.draft_mark = wert
        dokument.save(update_fields=["draft_mark", "updated_at"])
        kontext.protokoll("update", dokument, beschreibung="Dokument", entwurf=wert)
    return kontext.quittung(dokument, draft_mark=wert)


@befehl(VORLAGE_AUS_DOKUMENT, recht="organization.edit")
def vorlage_anlegen(kontext: Kontext) -> HandlerResult:
    dokument = _dokument(kontext)
    werte = kontext.texte("name", "letterhead_name")
    try:
        vorlage = vorlagen.aus_dokument(
            dokument,
            name=werte["name"],
            briefpapier_name=werte.get("letterhead_name", ""),
            weglassen=kontext.inhalt.get("omit_letterhead_texts", []),
        )
    except ValueError as fehler:
        raise CommandError.of(409, "briefpapier-zu-gross", BRIEFPAPIER_ZU_GROSS) from fehler
    kontext.protokoll("create", vorlage, beschreibung=f"Vorlage {vorlage.name}"[:500])
    if vorlage.letterhead is None:
        return kontext.quittung(vorlage)
    if vorlage.letterhead_id != dokument.letterhead_id:
        # Neu angelegt: Kopie des dokumenteigenen Briefpapiers
        kontext.protokoll("create", vorlage.letterhead, beschreibung=f"Briefpapier {vorlage.letterhead.name}"[:500])
    return kontext.quittung(vorlage, letterhead=str(vorlage.letterhead_id))
