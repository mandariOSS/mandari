# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Beschlüsse als Befehle (Issue #1589, Befehlsschicht #1588): Ausfertigung, Übergabe und Beschlusskontrolle.

Recht ist jeweils „Sitzungen bearbeiten“; die Regeln stehen in ``services.resolution_service`` und
``services.four_eyes_service``:

- ``session.resolution_number.assign``: Sammel-Ausfertigung einer Sitzung, Beschlussnummern für alle gefassten
  Beschlüsse ohne Nummer (Issue #32).
- ``session.resolution_forwarding.create``: Versand- oder Übergabevermerk eines Beschlussauszugs, mit
  Vier-Augen-Prinzip (Issue #222).
- ``session.implementation.update``: Beschlusskontrolle eines angenommenen Beschlusses (Issue #37).

Ereignisse für die Drehscheibe (``ris.resolution.adopted`` mit Beschlussnummer,
``ris.resolution.implementation_changed``) entstehen wie bisher über ``hub_events.track`` in derselben Transaktion.
Nichtöffentliche Sitzungen und TOPs gibt es nur mit dem Recht, nichtöffentliche Sitzungen zu sehen; sonst 404.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Final

from django.utils import timezone

from hub.commands import CommandError, HandlerResult

from .. import hub_events
from ..models import SessionAgendaItem, SessionMeeting, SessionResolutionForwarding
from ..services import four_eyes_service, resolution_service
from . import Kontext, befehl

NUMMERN_VERGEBEN: Final = "session.resolution_number.assign"
UEBERGABE: Final = "session.resolution_forwarding.create"
BESCHLUSSKONTROLLE: Final = "session.implementation.update"
RECHT: Final = "edit_meetings"

SITZUNG_UNBEKANNT: Final = "Die Sitzung ist nicht bekannt."
TOP_UNBEKANNT: Final = "Der Tagesordnungspunkt ist nicht bekannt."
STELLE_FEHLT: Final = "Bitte die zuständige Stelle angeben."
NUR_ANGENOMMENE: Final = "Beschlusskontrolle ist nur für angenommene Beschlüsse möglich."
VIER_AUGEN: Final = "vier-augen-prinzip"

#: Felder der Beschlusskontrolle am TOP (Vertrag -> Modell)
UMSETZUNG: Final = {
    "status": "implementation_status",
    "recipient": "implementation_recipient",
    "deadline": "implementation_deadline",
    "note": "implementation_note",
    "public_note": "implementation_public_note",
    "public": "implementation_public",
}


def _top(kontext: Kontext, *, sperren: bool = False) -> SessionAgendaItem:
    """TOP des Mandanten, den die Person sehen darf; sonst 404."""
    sichtbar = SessionAgendaItem.objects.visible_to(kontext.rechte).select_related(
        "meeting__organization", "meeting__tenant"
    )
    top: SessionAgendaItem = kontext.hole(
        sichtbar, kontext.inhalt["agenda_item"], meldung=TOP_UNBEKANNT, sperren=sperren, meeting__tenant=kontext.tenant
    )
    return top


@befehl(NUMMERN_VERGEBEN, recht=RECHT, im_bereich=True)
def nummern_vergeben(kontext: Kontext) -> HandlerResult:
    """Beschlussnummern für alle gefassten Beschlüsse einer Sitzung; das Prüfprotokoll schreiben die Signale."""
    sichtbar = SessionMeeting.objects.all().visible_to(kontext.rechte).select_related("organization", "tenant")
    sitzung: SessionMeeting = kontext.hole(sichtbar, kontext.inhalt["meeting"], meldung=SITZUNG_UNBEKANNT)
    vergeben = resolution_service.ensure_numbers_for_meeting(sitzung)
    return kontext.quittung(sitzung, vergeben=vergeben)


@befehl(UEBERGABE, recht="beschluss.auszug_uebergeben", im_bereich=True)
def uebergabe_vermerken(kontext: Kontext) -> HandlerResult:
    """Übergabe eines Beschlussauszugs dokumentieren (wer, wann, an wen, auf welchem Weg)."""
    inhalt = kontext.inhalt
    top = _top(kontext)
    stelle = str(inhalt.get("recipient", "")).strip()
    if not stelle:
        raise CommandError.rule(STELLE_FEHLT, "recipient")
    # Vier-Augen-Prinzip (Issue #222): nicht, wer die Niederschrift erstellt bzw. zuletzt bearbeitet hat
    try:
        four_eyes_service.authorize(four_eyes_service.PROCESS_FORWARDING, top, kontext.session_user)
    except four_eyes_service.ApprovalError as exc:
        raise CommandError.of(403, VIER_AUGEN, exc.user_message) from None
    uebergabe = SessionResolutionForwarding.objects.create(
        agenda_item=top,
        recipient=stelle,
        method=inhalt.get("method", "internal"),
        note=str(inhalt.get("note", "")).strip(),
        sent_by=kontext.session_user,
    )
    # Übergabe nachweisbar protokollieren (wer, wann, an wen)
    kontext.protokoll(
        "create",
        uebergabe,
        beschluss=top.resolution_number or f"TOP {top.number}",
        empfaenger=stelle,
        uebergabeweg=uebergabe.get_method_display(),
    )
    return kontext.quittung(uebergabe, top=str(top.pk))


@befehl(BESCHLUSSKONTROLLE, recht="beschluss.umsetzung_bearbeiten", im_bereich=True)
def beschlusskontrolle(kontext: Kontext) -> HandlerResult:
    """Umsetzungsstand, Zuständigkeit, Frist und Vermerke eines angenommenen Beschlusses; nur genannte Felder."""
    inhalt = kontext.inhalt
    top = _top(kontext, sperren=True)
    if top.vote_result != "approved":
        raise CommandError.rule(NUR_ANGENOMMENE, "agenda_item")
    vorher = {
        "status": top.get_implementation_status_display(),
        "stelle": top.implementation_recipient,
        "frist": top.implementation_deadline.isoformat() if top.implementation_deadline else "",
    }
    for feld, modellfeld in UMSETZUNG.items():
        if feld in inhalt:
            setattr(top, modellfeld, _umsetzungswert(feld, inhalt[feld]))
    top.implementation_updated_at = timezone.now()
    top.implementation_updated_by = kontext.session_user
    # Drehscheibe (Issue #535): Umsetzungsstand (öffentlich nur, wenn zur Veröffentlichung freigegeben)
    with hub_events.track(kontext.tenant) as tracked:
        tracked.agenda(top.meeting)
        top.save(
            update_fields=[*UMSETZUNG.values(), "implementation_updated_at", "implementation_updated_by", "updated_at"]
        )
    frist = top.implementation_deadline
    kontext.protokoll(
        "update",
        top,
        beschluss=top.resolution_number or f"TOP {top.number}",
        beschlusskontrolle_vorher=vorher,
        umsetzungsstand=top.get_implementation_status_display(),
        zustaendige_stelle=top.implementation_recipient,
        frist=frist.isoformat() if frist else "",
    )
    return kontext.quittung(top, umsetzungsstand=top.implementation_status)


def _umsetzungswert(feld: str, wert: Any) -> Any:
    """Wert des Vertrags für das Modell: Datum als ``date``, Texte ohne Leerraum am Rand."""
    if feld == "deadline":
        return date.fromisoformat(wert) if wert else None
    if feld in ("recipient", "note", "public_note"):
        return str(wert).strip()
    return wert
