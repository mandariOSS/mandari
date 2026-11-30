# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einreichung eines Dokuments bei der Verwaltung in Work festhalten (Issue #1590).

Eingereicht wird außerhalb von Work: über den Befehl ``submission.submit`` beim Eigentümer Session
(``apps/work/motions/ris_submission.py``, wie bisher) oder per E-Mail an die Verwaltungskontakte
(``apps/work/motions/email_submission.py``, ohne mandari Session). Beides läuft ohne offene Transaktion, damit eine
Quittung oder eine zugestellte Mail nie mit einem Fehler in Work verloren geht. Danach hält
``work.document.record_submission`` die Einreichung am Dokument fest:

- ``via: session``: Das Dokument verweist auf den Antrag in Session, sein Status wechselt über die definierten
  Übergänge auf „Eingereicht“, die Rückmeldung beginnt mit dem Eingang, die Person erhält eine Eingangsbestätigung.
  Festgehalten wird nur ein Antrag, den dieselbe Person für die Organisation über deren Verbindung eingereicht hat.
- ``via: email``: Status und erstes Rückmeldeereignis wie oben, die Person erhält eine Kopie; nur zu einer Einreichung
  dieser Person zu diesem Dokument, die mindestens eine Mail zugestellt hat.

Über die Schnittstelle reicht eine Anwendung mit ``submission.submit`` im Bereich der Verwaltung ein (Scope
``einreichung:schreiben``) und hält die Quittung danach mit diesem Befehl fest. Recht: „Anträge ans RIS übermitteln“
und das Bearbeitungsrecht am Dokument. Ein zweiter Aufruf zur selben Einreichung ändert nichts
(``recorded: false``).
"""

from __future__ import annotations

from typing import Any, Final

from hub.commands import CommandError, HandlerResult

from ..motions import email_submission, ris_submission
from ..motions.models import Motion
from . import Kontext, befehl
from .antraege import DOKUMENT, bearbeitbar

FESTHALTEN: Final = "work.document.record_submission"
RECHT: Final = "motions.submit_to_ris"
SESSION: Final = "session"
EMAIL: Final = "email"

EINREICHUNG_UNBEKANNT: Final = "Die Einreichung ist nicht bekannt."


def inhalt(motion: Motion, einreichung: Any, via: str = SESSION) -> dict[str, str]:
    """Inhalt von ``work.document.record_submission`` nach einer Einreichung aus der Seite."""
    return {"document": str(motion.pk), "submission": str(einreichung), "via": via}


def _abgelehnt(fehler: ris_submission.SubmissionError) -> CommandError:
    """Fachlicher Grund aus dem Dienst (feste Sätze, etwa ein Status ohne Übergang) als Konflikt."""
    return CommandError.of(409, "einreichung-nicht-festgehalten", str(fehler))


def _bei_der_verwaltung(kontext: Kontext, motion: Motion) -> bool:
    antrag, verbindung = ris_submission.submitted_application(
        kontext.organization, kontext.inhalt["submission"], kontext.person.pk
    )
    if antrag is None:
        raise CommandError.of(404, "nicht-gefunden", EINREICHUNG_UNBEKANNT)
    try:
        return ris_submission.record_receipt(motion, kontext.membership, verbindung, antrag)
    except ris_submission.SubmissionError as fehler:
        raise _abgelehnt(fehler) from None


def _per_email(kontext: Kontext, motion: Motion) -> bool:
    einreichung = email_submission.delivered_submission(motion, kontext.inhalt["submission"], kontext.membership)
    if einreichung is None:
        raise CommandError.of(404, "nicht-gefunden", EINREICHUNG_UNBEKANNT)
    return email_submission.complete(motion, einreichung, kontext.membership)


@befehl(FESTHALTEN, recht=RECHT)
def festhalten(kontext: Kontext) -> HandlerResult:
    """Einreichung am Dokument festhalten (siehe Moduldokumentation); die Quittung nennt den neuen Status."""
    motion = bearbeitbar(kontext, sperren=True)
    via = kontext.inhalt.get("via", SESSION)
    neu = _per_email(kontext, motion) if via == EMAIL else _bei_der_verwaltung(kontext, motion)
    motion.refresh_from_db(fields=["status", "session_application", "submitted_at", "updated_at"])
    if neu:
        kontext.protokoll("status", motion, beschreibung=DOKUMENT, status=motion.status, eingereicht=via)
    return kontext.quittung(motion, status=motion.status, recorded=neu)
