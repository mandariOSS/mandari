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
- ``via: entfernt`` (Issue #542): Die Verwaltung arbeitet in einer anderen mandari-Installation, eingereicht wurde dort
  mit dem ``HttpClient``. Festgehalten wird nur ein Antrag, den dieselbe Person über dieselbe Fassung der Verbindung
  eingereicht hat (Vormerkung am Dokument, ``ris_submission.remember_remote_receipt``) und dessen Rückmeldestand die
  Verbindung mit ihrem Token abrufen kann. Der Abruf läuft vor der Sperre des Dokuments (Gesamtfrist 15 s) und liefert den ersten Stand. Ist die andere
  Installation nicht erreichbar, ergibt das 503; die Wiederholung hält dieselbe Einreichung fest.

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
ENTFERNT: Final = "entfernt"

EINREICHUNG_UNBEKANNT: Final = "Die Einreichung ist nicht bekannt."
KEINE_ANDERE_INSTALLATION: Final = "Die Organisation ist mit keiner Verwaltung in einer anderen Installation verbunden."
VERBINDUNG_GEAENDERT: Final = (
    "Die Verbindung zur Verwaltung wurde seit dem Einreichen geändert. Der Antrag ist bei der bisherigen Verwaltung "
    "eingegangen und am Dokument vermerkt; ein erneutes Einreichen ist gesperrt. Bitte klären Sie den Stand dort."
)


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


def _stand_bei_anderer_installation(kontext: Kontext, motion: Motion) -> tuple[Any, dict[str, Any]]:
    """Verbindung und Rückmeldestand des Antrags bei der anderen Installation, vor jeder Sperre (Netzaufruf)."""
    from ..motions import verwaltung_entfernt

    verbindung = ris_submission.get_connection(kontext.organization)
    if verbindung is None or not verbindung.is_remote:
        raise CommandError.of(409, "einreichung-nicht-festgehalten", KEINE_ANDERE_INSTALLATION)
    kennung = kontext.inhalt["submission"]
    vormerkung = ris_submission.remote_receipt_for(motion, kennung)
    if vormerkung is None or vormerkung.eingereicht_von_id != kontext.membership.pk:
        # Wie in derselben Installation: nur, was diese Person an diesem Dokument eingereicht hat
        raise CommandError.of(404, "nicht-gefunden", EINREICHUNG_UNBEKANNT)
    if not ris_submission.gleiche_fassung(vormerkung, verbindung):
        # Seit dem Senden neu verbunden (andere Verwaltung oder neuer Token): Der Antrag ging an die bisherige
        raise CommandError.of(409, "einreichung-nicht-festgehalten", VERBINDUNG_GEAENDERT)
    try:
        stand = verwaltung_entfernt.rueckmeldung_holen(verbindung, kennung)
    except verwaltung_entfernt.VerwaltungError as fehler:
        if fehler.code == "nicht_gefunden":
            raise CommandError.of(404, "nicht-gefunden", EINREICHUNG_UNBEKANNT) from None
        if fehler.code in verwaltung_entfernt.DAUERHAFT:
            ris_submission.record_remote_error(verbindung, fehler.code)
            raise CommandError.of(409, "einreichung-nicht-festgehalten", fehler.meldung) from None
        raise CommandError.of(503, "verwaltung-nicht-erreichbar", fehler.meldung) from None
    # Erreicht: Eine inzwischen gespeicherte Störung dieser Fassung ist aufgehoben
    ris_submission.record_remote_reachable(verbindung)
    return verbindung, stand


def _bei_anderer_installation(kontext: Kontext, motion: Motion, verbindung: Any, stand: dict[str, Any]) -> bool:
    try:
        return ris_submission.record_remote_receipt(motion, kontext.membership, verbindung, stand)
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
    via = kontext.inhalt.get("via", SESSION)
    if via == ENTFERNT:
        # Netzaufruf vor der Sperre des Dokuments
        verbindung, stand = _stand_bei_anderer_installation(kontext, bearbeitbar(kontext))
        motion = bearbeitbar(kontext, sperren=True)
        neu = _bei_anderer_installation(kontext, motion, verbindung, stand)
    elif via == EMAIL:
        motion = bearbeitbar(kontext, sperren=True)
        neu = _per_email(kontext, motion)
    else:
        motion = bearbeitbar(kontext, sperren=True)
        neu = _bei_der_verwaltung(kontext, motion)
    motion.refresh_from_db(fields=["status", "session_application", "submitted_at", "updated_at"])
    if neu:
        kontext.protokoll("status", motion, beschreibung=DOKUMENT, status=motion.status, eingereicht=via)
    return kontext.quittung(motion, status=motion.status, recorded=neu)
