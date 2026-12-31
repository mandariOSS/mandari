# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anträge und Anfragen als Befehle (Issue #1589, Befehlsschicht #1588): bearbeiten und in eine Vorlage umwandeln.

Die Seiten (``apps/session/views/applications.py``) lesen nur das Formular; geprüft und geschrieben wird hier, für die
Oberfläche wie für Anwendungen über die gemeinsame Schnittstelle:

- ``session.application.process`` (Recht „Anträge bearbeiten“): Status, zuständiges Gremium, Bearbeitungsnotizen und
  für den Geschäftsgang (Issue #1769, ``geschaeftsgang.py``) federführendes Amt, einreichendes Gremium, Antwortfrist
  und voraussichtlicher Termin. „In Vorlage umgewandelt“ setzt nur die Umwandlung, „Beantwortet“ nur die Antwort, und ein umgewandelter Antrag bleibt dabei, solange seine Vorlage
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

from datetime import date
from typing import Any, Final

from django.utils import timezone

from hub.commands import CommandError, HandlerResult

from ..models import SessionApplication, SessionOrganization
from ..services import geschaeftsgang_service
from ..services.application_service import CONVERTED, ConversionError, convert_to_paper, manual_statuses
from ..services.numbering_service import NumberingError
from . import Kontext, befehl
from .geschaeftsgang import amt, sichtbare_antraege, tag, termin_pruefen

BEARBEITEN: Final = "session.application.process"
UMWANDELN: Final = "session.application.convert"
RECHT: Final = "process_applications"
RECHTE_UMWANDELN: Final = ("process_applications", "create_papers")
#: Status, mit dem Eingangszeit und bearbeitende Person festgehalten werden
EINGEGANGEN: Final = "received"

UNBEKANNT: Final = "Der Antrag ist nicht bekannt."
NUR_DURCH_UMWANDLUNG: Final = "Den Status „In Vorlage umgewandelt“ setzt nur die Umwandlung in eine Vorlage."
NUR_DURCH_ANTWORT: Final = "Den Status „Beantwortet“ setzt nur die Antwort auf den Antrag."
FRIST_VOR_EINGANG: Final = "Die Antwortfrist liegt vor dem Eingang des Antrags."
BLEIBT_UMGEWANDELT: Final = (
    "Der Antrag ist in eine Vorlage umgewandelt und behält diesen Status, solange die Vorlage besteht."
)
ZUWEISEN_OHNE_RECHT: Final = "Gremien und Amt eines Antrags festlegen darf nur, wer Anträge zuweisen darf."
GREMIUM_UNBEKANNT: Final = "Das gewählte Gremium gibt es in diesem Mandanten nicht, oder es ist nicht aktiv."


@befehl(BEARBEITEN, recht=RECHT, im_bereich=True)
def bearbeiten(kontext: Kontext) -> HandlerResult:
    """Status, Zuständigkeiten, Fristen und Bearbeitungsnotizen; nur die genannten Felder ändern sich."""
    inhalt = kontext.inhalt
    antrag = kontext.hole(sichtbare_antraege(kontext), inhalt["application"], meldung=UNBEKANNT, sperren=True)
    if "status" in inhalt:
        status = str(inhalt["status"])
        if status not in manual_statuses(antrag):
            nur_durch = {CONVERTED: NUR_DURCH_UMWANDLUNG, SessionApplication.ANSWERED: NUR_DURCH_ANTWORT}
            bleibt = antrag.status == CONVERTED and status != CONVERTED
            raise CommandError.rule(BLEIBT_UMGEWANDELT if bleibt else nur_durch[status], "status")
        antrag.status = status
    zugewiesen = _zuweisung(antrag)
    if "target_organization" in inhalt:
        antrag.target_organization = _gremium(kontext, antrag, inhalt["target_organization"])
    if "processing_notes" in inhalt:
        antrag.processing_notes = str(inhalt["processing_notes"]).strip()
    bisher = (antrag.lead_department_id, antrag.origin_organization_id, antrag.response_due)
    termin = antrag.expected_on
    neues_amt = _geschaeftsgang(kontext, antrag)
    if zugewiesen != _zuweisung(antrag):
        kontext.verlange("antrag.zuweisen", ZUWEISEN_OHNE_RECHT)
        # Mit Geltungsbereich auch danach: Kein Antrag wechselt so in ein fremdes Amt oder Gremium (Issue #773)
        kontext.verlange_danach("antrag.zuweisen", antrag)
    if antrag.status == EINGEGANGEN and not antrag.received_at and ("status" in inhalt or neues_amt):
        antrag.received_at = timezone.now()
        antrag.received_by = kontext.session_user
    # Ein save(): Das Prüfprotokoll (Signal) hält den Wechsel fest, die Rückmeldung an Work folgt nach dem Commit
    antrag.save()
    if neues_amt and antrag.is_open:
        geschaeftsgang_service.federfuehrung_mitteilen(antrag, kontext.session_user)
    if bisher != (antrag.lead_department_id, antrag.origin_organization_id, antrag.response_due):
        geschaeftsgang_service.melden(antrag, "assigned")
    elif termin != antrag.expected_on:
        geschaeftsgang_service.melden(antrag, "expected_changed")
    return kontext.quittung(antrag, status=antrag.status)


def _zuweisung(antrag: SessionApplication) -> tuple[Any, ...]:
    """Wem der Antrag zugewiesen ist: beratendes Gremium, federführendes Amt, einreichendes Gremium."""
    return antrag.target_organization_id, antrag.lead_department_id, antrag.origin_organization_id


def _geschaeftsgang(kontext: Kontext, antrag: SessionApplication) -> bool:
    """
    Federführung, einreichendes Gremium, Antwortfrist und Termin übernehmen; wahr, wenn ein Amt neu federführend ist.

    Eine Frist aus einer Regel folgt dem einreichenden Gremium. Eine von Hand gesetzte bleibt, bis ``null`` sie wieder
    nach den Regeln setzt; dieselbe Frist noch einmal genannt (Formular) ändert nichts.
    """
    inhalt = kontext.inhalt
    frist_bisher = antrag.response_due
    if "origin_organization" in inhalt:
        gremium = _einreichendes_gremium(kontext, antrag, inhalt["origin_organization"])
        von_hand = frist_bisher is not None and antrag.response_period_id is None
        if gremium != antrag.origin_organization:
            antrag.origin_organization = gremium
            if not von_hand:
                geschaeftsgang_service.frist_setzen(antrag)
    if "response_due" in inhalt:
        frist = tag(inhalt["response_due"])
        if frist is None:
            geschaeftsgang_service.frist_setzen(antrag)
        elif frist != frist_bisher:
            _frist_von_hand(antrag, frist)
    if "expected_on" in inhalt and (termin := tag(inhalt["expected_on"])) != antrag.expected_on:
        termin_pruefen(termin)
        antrag.expected_on = termin
    if "lead_department" not in inhalt or str(inhalt["lead_department"] or "") == str(antrag.lead_department_id or ""):
        return False
    kennung = inhalt["lead_department"]
    antrag.lead_department = amt(kontext, kennung, "lead_department") if kennung else None
    antrag.lead_assigned_at = timezone.now() if kennung else None
    if kennung and antrag.status == "submitted":
        antrag.status = EINGEGANGEN
    return bool(kennung)


def _frist_von_hand(antrag: SessionApplication, frist: date) -> None:
    if frist < timezone.localtime(antrag.submitted_at).date():
        raise CommandError.rule(FRIST_VOR_EINGANG, "response_due")
    antrag.response_due, antrag.response_period = frist, None


def _einreichendes_gremium(kontext: Kontext, antrag: SessionApplication, kennung: Any) -> SessionOrganization | None:
    """Gremium, von dem der Antrag kommt: aktiv, im Mandanten und kein Amt; das bisherige bleibt auch ruhend."""
    if kennung is None:
        return None
    if str(kennung) == str(antrag.origin_organization_id):
        return antrag.origin_organization
    gremium = (
        SessionOrganization.objects.filter(pk=kennung, tenant=kontext.tenant, is_active=True)
        .exclude(organization_type="department")
        .first()
    )
    if gremium is None:
        raise CommandError.rule(GREMIUM_UNBEKANNT, "origin_organization")
    return gremium


@befehl(UMWANDELN, recht=RECHTE_UMWANDELN, im_bereich=True)
def umwandeln(kontext: Kontext) -> HandlerResult:
    """Antrag in eine Vorlage im Entwurf umwandeln; ein schon umgewandelter Antrag liefert seine Vorlage."""
    inhalt = kontext.inhalt
    antrag = kontext.hole(
        sichtbare_antraege(kontext).select_related("tenant"), inhalt["application"], meldung=UNBEKANNT
    )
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
