# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anträge und Anfragen als Befehle (Issue #1589, Befehlsschicht #1588): bearbeiten und in eine Vorlage umwandeln.

Die Seiten (``apps/session/views/applications.py``) lesen nur das Formular; geprüft und geschrieben wird hier, für die
Oberfläche wie für Anwendungen über die gemeinsame Schnittstelle:

- ``session.application.process`` (Recht „Anträge bearbeiten“): Status, zuständiges Gremium und Bearbeitungsnotizen.
  „In Vorlage umgewandelt“ setzt nur die Umwandlung, und ein umgewandelter Antrag bleibt dabei, solange seine Vorlage
  besteht (``application_service.manual_statuses``). Mit „Eingegangen“ hält der Befehl Eingangszeit und bearbeitende
  Person fest. Die Zeile bleibt bis zum Ende des Befehls gesperrt: Die Regel gilt für den gespeicherten Stand, nicht
  für einen, den eine gleichzeitige Umwandlung gerade überholt.
- ``session.application.convert`` (Rechte „Anträge bearbeiten“ und „Vorlagen anlegen“): der eine Weg der Umwandlung
  (``application_service.convert_to_paper``, Issue #316) mit Nummer aus dem Nummernkreis, Vorlage im Entwurf und
  ``ris.paper.created`` im selben Commit. Ein schon umgewandelter Antrag liefert seine Vorlage (``angelegt`` false).

Das Prüfprotokoll schreiben die Signale von Antrag und Vorlage (``AUDITED_MODELS``) mit der Person des Befehls, ohne
die Inhalte des Antrags. Die einreichende Organisation erfährt Statuswechsel über die Rückmeldung an Work (nach dem
Commit), nie die Bearbeitungsnotizen.

Einreichen und Zurücknehmen (``submission.submit``, ``submission.withdraw``) führt ``apps/session/commands.py`` aus;
beide stehen mit dem Scope ``einreichung:schreiben`` ebenfalls in der gemeinsamen Schnittstelle (Issue #542).
"""

from __future__ import annotations

from typing import Any, Final

from django.utils import timezone

from hub.commands import CommandError, HandlerResult

from ..models import SessionApplication, SessionOrganization
from ..services.application_service import CONVERTED, ConversionError, convert_to_paper, manual_statuses
from ..services.numbering_service import NumberingError
from . import Kontext, befehl

BEARBEITEN: Final = "session.application.process"
UMWANDELN: Final = "session.application.convert"
RECHT: Final = "process_applications"
RECHTE_UMWANDELN: Final = ("process_applications", "create_papers")
#: Status, mit dem Eingangszeit und bearbeitende Person festgehalten werden
EINGEGANGEN: Final = "received"

UNBEKANNT: Final = "Der Antrag ist nicht bekannt."
NUR_DURCH_UMWANDLUNG: Final = "Den Status „In Vorlage umgewandelt“ setzt nur die Umwandlung in eine Vorlage."
BLEIBT_UMGEWANDELT: Final = (
    "Der Antrag ist in eine Vorlage umgewandelt und behält diesen Status, solange die Vorlage besteht."
)
GREMIUM_UNBEKANNT: Final = "Das gewählte Gremium gibt es in diesem Mandanten nicht, oder es ist nicht aktiv."


@befehl(BEARBEITEN, recht=RECHT)
def bearbeiten(kontext: Kontext) -> HandlerResult:
    """Status, zuständiges Gremium und Bearbeitungsnotizen; nur die genannten Felder ändern sich."""
    inhalt = kontext.inhalt
    antrag = kontext.hole(SessionApplication, inhalt["application"], meldung=UNBEKANNT, sperren=True)
    if "status" in inhalt:
        status = str(inhalt["status"])
        if status not in manual_statuses(antrag):
            meldung = NUR_DURCH_UMWANDLUNG if status == CONVERTED else BLEIBT_UMGEWANDELT
            raise CommandError.rule(meldung, "status")
        antrag.status = status
        if status == EINGEGANGEN and not antrag.received_at:
            antrag.received_at = timezone.now()
            antrag.received_by = kontext.session_user
    if "target_organization" in inhalt:
        antrag.target_organization = _gremium(kontext, antrag, inhalt["target_organization"])
    if "processing_notes" in inhalt:
        antrag.processing_notes = str(inhalt["processing_notes"]).strip()
    # Ein save(): Das Prüfprotokoll (Signal) hält den Wechsel fest, die Rückmeldung an Work folgt nach dem Commit
    antrag.save()
    return kontext.quittung(antrag, status=antrag.status)


@befehl(UMWANDELN, recht=RECHTE_UMWANDELN)
def umwandeln(kontext: Kontext) -> HandlerResult:
    """Antrag in eine Vorlage im Entwurf umwandeln; ein schon umgewandelter Antrag liefert seine Vorlage."""
    inhalt = kontext.inhalt
    antrag = kontext.hole(SessionApplication.objects.select_related("tenant"), inhalt["application"], meldung=UNBEKANNT)
    try:
        # Der Dienst sperrt den Antrag und prüft den Stand danach erneut (zwei gleichzeitige Umwandlungen)
        vorlage, angelegt = convert_to_paper(
            antrag,
            session_user=kontext.session_user,
            name=kontext.texte("name").get("name", ""),
            paper_type=str(inhalt.get("paper_type", "")),
            main_organization_id=inhalt.get("main_organization"),
        )
    except ConversionError as exc:
        if exc.field:
            raise CommandError.rule(str(exc), exc.field) from None
        raise CommandError.of(409, "umwandlung-nicht-moeglich", str(exc)) from None
    except NumberingError as exc:
        # Feste Sätze des Nummernkreises (Konfiguration), keine Inhalte des Antrags
        raise CommandError.of(409, "keine-nummer", str(exc)) from None
    return kontext.quittung(vorlage, antrag=str(antrag.pk), angelegt=angelegt)


def _gremium(kontext: Kontext, antrag: SessionApplication, kennung: Any) -> SessionOrganization | None:
    """Zuständiges Gremium: aktiv und im Mandanten; das bisherige bleibt auch dann, wenn es inzwischen ruht."""
    if kennung is None:
        return None
    if str(kennung) == str(antrag.target_organization_id):
        return antrag.target_organization
    gremium = SessionOrganization.objects.filter(pk=kennung, tenant=kontext.tenant, is_active=True).first()
    if gremium is None:
        raise CommandError.rule(GREMIUM_UNBEKANNT, "target_organization")
    return gremium
