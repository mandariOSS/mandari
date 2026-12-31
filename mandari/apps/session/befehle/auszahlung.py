# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Auszahlung per SEPA-Datei bestätigen, als Befehle (Issue #593): „ausgezahlt“ heißt ein Posten erst, wenn die Zahlung
ausgeführt ist.

- ``session.payment.import_statement``: Buchungen eines Kontoauszugs übernehmen. Die Oberfläche liest sie aus einer
  camt.053-Datei (``services.kontoauszug``) und schickt nur die Buchungen zu unseren Dateien; ein Finanzverfahren kann
  sie ebenso über die Schnittstelle melden. Die Datei selbst kommt nie in den Befehl und wird nicht gespeichert.
- ``session.payment.confirm``: alle offenen Überweisungen einer SEPA-Datei von Hand als ausgeführt bestätigen.
- ``session.payment.report_return``: einen Rückläufer von Hand erfassen.
- ``session.payment.reissue``: Posten eines Rückläufers ohne neues Konto noch einmal in die Genehmigung geben.

Recht: „Sitzungsgeld verwalten“, wie beim Export. Quittungen nennen Zahlen und Kennungen, keine Namen und keine Bankdaten.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Final

from hub.commands import CommandError, HandlerResult

from ..models import SessionUeberweisung
from ..services import ueberweisung_service
from . import Kontext, befehl
from .abrechnung import RECHT, _quittung

KONTOAUSZUG: Final = "session.payment.import_statement"
BESTAETIGEN: Final = "session.payment.confirm"
RUECKLAEUFER: Final = "session.payment.report_return"
ERNEUT: Final = "session.payment.reissue"

DATEI_UNBEKANNT: Final = "Zu dieser Referenz gibt es keine SEPA-Datei mit Überweisungen."
UEBERWEISUNG_UNBEKANNT: Final = "Die Überweisung ist nicht bekannt."
NICHTS_OFFEN: Final = "Alle Überweisungen dieser Datei sind schon bestätigt oder zurückgekommen."
SCHON_ZURUECK: Final = "Diese Überweisung ist schon als Rückläufer erfasst."
KEIN_RUECKLAEUFER: Final = "Zu dieser Überweisung gibt es keine offenen Rückläufer mehr."
EINE_KENNUNG: Final = "Je Buchung bitte entweder die Kennung der Überweisung oder die Referenz der Datei angeben."
IN_DER_ZUKUNFT: Final = "Der Tag liegt in der Zukunft."


def _tag(kontext: Kontext, feld: str) -> date:
    """Tag aus dem Inhalt (Format prüft der Vertrag); eine Zahlung in der Zukunft gibt es nicht."""
    from django.utils import timezone

    tag = date.fromisoformat(str(kontext.inhalt[feld]))
    if tag > timezone.localdate():
        raise CommandError.rule(IN_DER_ZUKUNFT, feld)
    return tag


def _buchung(angaben: dict[str, Any]) -> ueberweisung_service.Buchung:
    """Eine Buchung aus dem Inhalt; genau eine der beiden Kennungen sagt, wozu sie gehört."""
    kennung, referenz = str(angaben.get("end_to_end_id") or ""), str(angaben.get("reference") or "")
    if bool(kennung) == bool(referenz):
        raise CommandError.rule(EINE_KENNUNG, "bookings")
    return ueberweisung_service.Buchung(
        tag=date.fromisoformat(str(angaben["booked_on"])),
        betrag=Decimal(str(angaben["amount"])),
        eingang=angaben["direction"] == "credit",
        kennung=kennung,
        referenz=referenz,
        code=str(angaben.get("code") or ""),
    )


@befehl(KONTOAUSZUG, recht=RECHT)
def kontoauszug(kontext: Kontext) -> HandlerResult:
    """Buchungen übernehmen; wiederholt ändert sich nichts."""
    ergebnis = ueberweisung_service.uebernehmen(kontext.tenant, [_buchung(b) for b in kontext.inhalt["bookings"]])
    zahlen = {
        "ausgezahlt": len(ergebnis.ausgezahlt),
        "zurueck": len(ergebnis.zurueck),
        "unveraendert": ergebnis.unveraendert,
        "unbekannt": sorted(set(ergebnis.unbekannt)),
        "abweichend": sorted(set(ergebnis.abweichend)),
    }
    kontext.protokoll("update", kontext.tenant, kontoauszug=zahlen)
    return _quittung(kontext, **zahlen)


@befehl(BESTAETIGEN, recht=RECHT)
def bestaetigen(kontext: Kontext) -> HandlerResult:
    """Alle offenen Überweisungen einer Datei bestätigen; ohne offene 409."""
    referenz, tag = str(kontext.inhalt["reference"]), _tag(kontext, "paid_on")
    if not ueberweisung_service.der_datei(kontext.tenant, referenz).exists():
        raise CommandError.of(404, "nicht-gefunden", DATEI_UNBEKANNT)
    bestaetigt = ueberweisung_service.bestaetigen(kontext.tenant, referenz, tag)
    if not bestaetigt:
        raise CommandError.of(409, "nichts-offen", NICHTS_OFFEN)
    kontext.protokoll(
        "update",
        kontext.tenant,
        auszahlung={"referenz": referenz, "ausgezahlt_am": tag.isoformat(), "ueberweisungen": len(bestaetigt)},
    )
    return _quittung(kontext, referenz=referenz, ausgezahlt=len(bestaetigt))


def _ueberweisung(kontext: Kontext) -> Any:
    return kontext.hole(SessionUeberweisung, kontext.inhalt["transfer"], meldung=UEBERWEISUNG_UNBEKANNT, sperren=True)


@befehl(RUECKLAEUFER, recht=RECHT)
def ruecklaeufer(kontext: Kontext) -> HandlerResult:
    """Einen Rückläufer von Hand erfassen (Tag und Grund); schon erfasst 409."""
    ueberweisung, tag, code = _ueberweisung(kontext), _tag(kontext, "returned_on"), str(kontext.inhalt["code"])
    if not ueberweisung_service.zurueckgekommen(ueberweisung, tag, code):
        raise CommandError.of(409, "schon-zurueck", SCHON_ZURUECK)
    kontext.protokoll("update", ueberweisung, ueberweisung={"stand": ueberweisung.status, "grund": code})
    return kontext.quittung(ueberweisung, stand=ueberweisung.status)


@befehl(ERNEUT, recht=RECHT)
def erneut(kontext: Kontext) -> HandlerResult:
    """Posten eines Rückläufers zurück in die Genehmigung (Vier-Augen-Prinzip gilt); ohne offene 409."""
    ueberweisung = _ueberweisung(kontext)
    anzahl = ueberweisung_service.erneut(ueberweisung, kontext.session_user)
    if not anzahl:
        raise CommandError.of(409, "kein-ruecklaeufer", KEIN_RUECKLAEUFER)
    kontext.protokoll("update", ueberweisung, ueberweisung={"erneut_zur_genehmigung": anzahl})
    return kontext.quittung(ueberweisung, posten=anzahl)
