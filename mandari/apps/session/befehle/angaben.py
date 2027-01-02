# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Angaben zur Entschädigung als Befehle (Issue #152): Mandatstragende reichen ein, die Verwaltung entscheidet.

- ``session.allowance_claim.submit``: Kilometer, Stunden oder Beleg zu einer eigenen Sitzung, einer Fraktionssitzung oder
  einem anderen Tag. ``session.allowance_claim.withdraw`` nimmt eine offene Angabe zurück und löscht sie mit dem Beleg.
  Berechtigt ist allein das mit der Person verknüpfte Konto (``SessionPerson.account``), ohne Rolle im Mandanten.
- ``session.allowance_claim.accept`` (Recht „Sitzungsgeld verwalten“): Aus der Angabe wird ein ausstehender Posten, oder
  der offene Posten desselben Anlasses übernimmt sie. Angelegt und geändert wird er über dieselben Fachfunktionen wie von
  Hand: Regel, Höchstbetrag, Nachweis und Vier-Augen-Prinzip gelten unverändert. Wer übernimmt, setzt fest und genehmigt
  den Posten deshalb nicht selbst, auch wenn sich keine Zahl ändert. Ein weiterer Beleg zum selben Anlass kommt zum
  Betrag des Postens dazu.
- ``session.allowance_claim.reject``: mit Begründung, die die Person liest.
"""

from __future__ import annotations

import dataclasses
from datetime import date
from decimal import Decimal
from typing import Any, Final

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.utils import timezone

from apps.common.uploads import validate_upload
from hub.commands import Command, CommandError, HandlerResult, command_handler
from hub.commands.fachfunktion import person_aus

from ..models import SessionEntschaedigungsangabe, SessionFraktionssitzung, SessionPerson
from ..services import allowance_service, file_service
from ..services import entschaedigungsangaben as dienst
from . import FREIGABE, Kontext, _mandant_des_befehls, befehl
from .anlagen import _datei, _lesen
from .entschaedigung import RECHT, posten_eintragen, posten_ueberschreiben

EINREICHEN: Final = "session.allowance_claim.submit"
ZURUECKZIEHEN: Final = "session.allowance_claim.withdraw"
UEBERNEHMEN: Final = "session.allowance_claim.accept"
ABLEHNEN: Final = "session.allowance_claim.reject"

KEIN_MANDAT: Final = (
    "Angaben reicht nur die Person selbst ein, mit dem Konto, das der Sitzungsdienst mit ihr verknüpft hat."
)
NICHT_VORGESEHEN: Final = "Für diese Art hat die Verwaltung an diesem Tag keine Regel hinterlegt."
ANLASS_UNBEKANNT: Final = "Zu diesem Anlass ist keine anrechenbare Anwesenheit erfasst."
TAG_FEHLT: Final = "Bitte die Sitzung oder den Tag angeben."
TAG_UNGUELTIG: Final = "Der Tag darf nicht in der Zukunft und höchstens ein Jahr zurückliegen."
BESCHREIBUNG_FEHLT: Final = "Bitte kurz beschreiben, worum es geht."
BELEG_FEHLT: Final = "Bitte den Beleg als PDF oder Foto anhängen."
SCHON_EINGEREICHT: Final = "Dazu liegt schon eine offene Angabe vor. Ziehen Sie sie zurück, um sie zu ändern."
ZU_VIELE: Final = "Es sind schon sehr viele Angaben offen. Bitte warten, bis der Sitzungsdienst sie bearbeitet hat."
UNBEKANNT: Final = "Die Angabe ist nicht bekannt."
SCHON_ENTSCHIEDEN: Final = "Über diese Angabe ist schon entschieden."
NICHT_BERECHENBAR: Final = "Der Betrag lässt sich nicht berechnen. Bitte einen Betrag angeben."
POSTEN_NICHT_OFFEN: Final = (
    "Für diesen Anlass gibt es schon einen Posten, der nicht mehr offen ist. Bitte dort klären oder die Angabe mit "
    "Begründung ablehnen."
)
SCHON_ABGERECHNET: Final = (
    "Zu diesem Anlass ist diese Art schon abgerechnet. Reichen Sie den weiteren Beleg bitte unter „Anderer Tag“ mit "
    "demselben Datum ein."
)
FRAKTION_NICHT_ANERKANNT: Final = "Bitte zuerst die Fraktionssitzung anerkennen."
ART_PASST_NICHT: Final = "Diese Postenart passt nicht zur Angabe."

#: Beschreibung eines Postens nach dem Vertrag von „Posten ändern“
MAX_BESCHREIBUNG: Final = 200
_GRENZEN: Final = {dienst.KM: dienst.MAX_KM, dienst.STUNDEN: dienst.MAX_STUNDEN}
_MENGE_FEHLT: Final = {
    dienst.KM: "Bitte die gefahrenen Kilometer angeben, hin und zurück.",
    dienst.STUNDEN: "Bitte die Stunden angeben, höchstens 24.",
}


# --- Mandatstragende ------------------------------------------------------------------------------------------------


@command_handler(EINREICHEN, exposure=FREIGABE)
def einreichen(command: Command) -> HandlerResult:
    """Eigene Angabe einreichen (siehe Moduldokumentation)."""
    person = _eigene_person(command)
    inhalt = command.body
    art = str(inhalt["art"])
    angabe = SessionEntschaedigungsangabe(tenant=person.tenant, person=person, art=art)
    angabe.beschreibung = str(inhalt.get("beschreibung") or "").strip()
    _anlass_setzen(angabe, inhalt)
    if art not in {a.wert for a in dienst.arten(person.tenant, am=angabe.datum)}:
        raise CommandError.rule(NICHT_VORGESEHEN, "art")
    if not angabe.beschreibung and (art == "auslage" or not (angabe.attendance or angabe.fraktionsteilnahme)):
        raise CommandError.rule(BESCHREIBUNG_FEHLT, "beschreibung")
    einheit = dienst.einheit(art)
    if einheit == dienst.BETRAG:
        if dienst.abgerechnet(angabe):
            raise CommandError.rule(SCHON_ABGERECHNET, "meeting" if angabe.attendance else "faction_meeting")
        angabe.betrag = _zahl(inhalt, "betrag", "Bitte den Betrag des Belegs angeben.", allowance_service.MAX_AMOUNT)
    else:
        angabe.menge = _zahl(inhalt, "menge", _MENGE_FEHLT[einheit], _GRENZEN[einheit])
    offen = SessionEntschaedigungsangabe.objects.filter(person=person, status=SessionEntschaedigungsangabe.EINGEREICHT)
    if (angabe.attendance or angabe.fraktionsteilnahme) and offen.filter(
        art=art, attendance=angabe.attendance, fraktionsteilnahme=angabe.fraktionsteilnahme
    ).exists():
        raise CommandError.of(409, "schon-eingereicht", SCHON_EINGEREICHT)
    if offen.count() >= dienst.MAX_OFFEN:
        raise CommandError.of(409, "zu-viele-offen", ZU_VIELE)
    if inhalt.get("upload"):
        _beleg_anhaengen(command, angabe)
    elif einheit == dienst.BETRAG:
        raise CommandError.rule(BELEG_FEHLT, "upload")
    angabe.save()
    return HandlerResult(
        reference=str(angabe.pk),
        aggregate_id=angabe.pk,
        received_at=angabe.created_at,
        data={"status": angabe.status, "beleg": bool(angabe.beleg)},
    )


@command_handler(ZURUECKZIEHEN, exposure=FREIGABE)
def zurueckziehen(command: Command) -> HandlerResult:
    """Eigene offene Angabe zurückziehen; sie wird mit dem Beleg gelöscht."""
    person = _eigene_person(command)
    angabe = (
        SessionEntschaedigungsangabe.objects.select_for_update()
        .filter(pk=command.body["claim"], tenant=person.tenant, person=person)
        .first()
    )
    if angabe is None:
        raise CommandError.of(404, "nicht-gefunden", UNBEKANNT)
    _nur_offen(angabe)
    kennung = angabe.pk
    angabe.delete()
    return HandlerResult(reference=str(kennung), aggregate_id=kennung, data={"status": "zurueckgezogen"})


def _eigene_person(command: Command) -> Any:
    """Person im Mandanten, mit der das Konto des Auslösers verknüpft ist, unter Zeilensperre; sonst 403."""
    tenant = _mandant_des_befehls(command)
    konto = person_aus(command.actor_ref)
    person = (
        SessionPerson.objects.select_for_update(of=("self",))
        .select_related("tenant")
        .filter(tenant=tenant, account_id=konto, account__is_active=True)
        .first()
        if konto is not None
        else None
    )
    if person is None:
        raise CommandError.of(403, "keine-berechtigung", KEIN_MANDAT)
    return person


def _anlass_setzen(angabe: Any, inhalt: Any) -> None:
    """Eigene Anwesenheit, eigene Teilnahme oder ein anderer Tag; der Tag steht danach immer."""
    if inhalt.get("meeting"):
        angabe.attendance = dienst.anwesenheiten(angabe.person).filter(meeting_id=inhalt["meeting"]).first()
        if angabe.attendance is None:
            raise CommandError.of(404, "nicht-gefunden", ANLASS_UNBEKANNT)
        angabe.datum = timezone.localtime(angabe.attendance.meeting.start).date()
    elif inhalt.get("faction_meeting"):
        angabe.fraktionsteilnahme = (
            dienst.teilnahmen(angabe.person).filter(sitzung_id=inhalt["faction_meeting"]).first()
        )
        if angabe.fraktionsteilnahme is None:
            raise CommandError.of(404, "nicht-gefunden", ANLASS_UNBEKANNT)
        angabe.datum = angabe.fraktionsteilnahme.sitzung.datum
    elif inhalt.get("datum"):
        angabe.datum = date.fromisoformat(str(inhalt["datum"]))
        if not dienst.fruehester_tag() <= angabe.datum <= timezone.localdate():
            raise CommandError.rule(TAG_UNGUELTIG, "datum")
    else:
        raise CommandError.rule(TAG_FEHLT, "datum")


def _zahl(inhalt: Any, feld: str, meldung: str, grenze: Decimal) -> Decimal:
    wert = allowance_service.parse_amount(inhalt.get(feld), maximum=grenze)
    if not wert:
        raise CommandError.rule(meldung, feld)
    return wert


def _beleg_anhaengen(command: Command, angabe: Any) -> None:
    """Beleg prüfen (Größe, Hash, Typ, Virenscan) und verschlüsselt ablegen; der Name steht nur verschlüsselt."""
    datei = _datei(Kontext(command=command, tenant=angabe.tenant, session_user=None))
    try:
        validate_upload(datei, allowed=dienst.BELEG_ENDUNGEN, max_bytes=dienst.MAX_BYTES, bezeichnung="Datei")
        file_service.scan_upload(datei)
    except ValidationError as fehler:
        raise CommandError.rule(" ".join(fehler.messages), "upload") from None
    except file_service.FileValidationError as fehler:
        raise CommandError.rule(str(fehler), "upload") from None
    except Exception:
        # Der Virenscan meldet einen Befund mit eigener Ausnahme; nach außen nur der feste Satz
        raise CommandError.rule("Der Virenscan hat die Datei abgelehnt.", "upload") from None
    angabe.beleg_name = str(datei.name or "Beleg")[:255]
    angabe.beleg = ContentFile(_lesen(datei), name="beleg")


# --- Verwaltung -----------------------------------------------------------------------------------------------------


@befehl(UEBERNEHMEN, recht=RECHT)
def uebernehmen(kontext: Kontext) -> HandlerResult:
    """Angabe als Posten übernehmen, auf Wunsch mit anderer Menge, anderem Betrag oder anderer Art des Verdienstausfalls."""
    inhalt = kontext.inhalt
    angabe = _offene_angabe(kontext)
    if angabe.fraktionsteilnahme is not None and (
        angabe.fraktionsteilnahme.sitzung.status != SessionFraktionssitzung.STATUS_ANERKANNT
    ):
        raise CommandError.of(409, "nicht-anerkannt", FRAKTION_NICHT_ANERKANNT)
    kind = inhalt.get("kind")
    if kind is not None and kind not in dict(dienst.postenarten(angabe.art)):
        raise CommandError.rule(ART_PASST_NICHT, "kind")
    einheit = dienst.einheit(angabe.art)
    menge = betrag = None
    if inhalt.get("menge") and einheit != dienst.BETRAG:
        menge = _zahl(inhalt, "menge", _MENGE_FEHLT[einheit], _GRENZEN[einheit])
    if inhalt.get("betrag"):
        betrag = _zahl(inhalt, "betrag", NICHT_BERECHENBAR, allowance_service.MAX_AMOUNT)
    pruefung = dienst.pruefen(kontext.tenant, [angabe], kind=kind, menge=menge, sperren=True)[0]
    betrag = betrag if betrag is not None else pruefung.betrag
    if betrag is None:
        raise CommandError.rule(NICHT_BERECHENBAR, "betrag")
    werte = {"betrag": allowance_service.csv_amount(betrag)}
    if pruefung.menge is not None:
        werte["menge"] = allowance_service.csv_amount(pruefung.menge)
    if pruefung.einzelsatz is not None:
        werte["einzelsatz"] = allowance_service.csv_amount(pruefung.einzelsatz)
    if pruefung.posten is None:
        quittung = posten_eintragen(_mit_inhalt(kontext, _neuer_posten(angabe, pruefung.kind, werte)))
    elif pruefung.posten_offen:
        aenderung: dict[str, Any] = {"allowance": str(pruefung.posten.pk), **werte}
        if angabe.beleg:
            aenderung["nachweis"] = "liegt_vor"
        if pruefung.dazu:
            aenderung["beschreibung"] = _zusammen(pruefung.posten.beschreibung, angabe.beschreibung)
        quittung = posten_ueberschreiben(_mit_inhalt(kontext, aenderung), festsetzen=True)
    else:
        raise CommandError.of(409, "posten-nicht-offen", POSTEN_NICHT_OFFEN)
    angabe.posten_id = quittung.aggregate_id
    return _entscheiden(
        kontext,
        angabe,
        SessionEntschaedigungsangabe.UEBERNOMMEN,
        allowance=str(quittung.aggregate_id),
        betrag=quittung.data["betrag"],
        geaendert=pruefung.posten is not None,
    )


@befehl(ABLEHNEN, recht=RECHT)
def ablehnen(kontext: Kontext) -> HandlerResult:
    """Angabe mit Begründung ablehnen."""
    kontext.texte("anmerkung")
    return _entscheiden(kontext, _offene_angabe(kontext), SessionEntschaedigungsangabe.ABGELEHNT)


def _offene_angabe(kontext: Kontext) -> Any:
    angabe = kontext.hole(
        SessionEntschaedigungsangabe.objects.select_related(
            "person", "attendance__meeting__organization", "fraktionsteilnahme__sitzung__fraktion"
        ),
        kontext.inhalt["claim"],
        meldung=UNBEKANNT,
        sperren=True,
    )
    _nur_offen(angabe)
    return angabe


def _nur_offen(angabe: Any) -> None:
    if not angabe.offen:
        raise CommandError.of(409, "schon-entschieden", SCHON_ENTSCHIEDEN)


def _entscheiden(kontext: Kontext, angabe: Any, status: str, **daten: Any) -> HandlerResult:
    angabe.status = status
    angabe.begruendung = str(kontext.inhalt.get("anmerkung") or "").strip()
    angabe.entschieden_von, angabe.entschieden_am = kontext.session_user, timezone.now()
    angabe.save()
    return kontext.quittung(angabe, status=status, **daten)


def _neuer_posten(angabe: Any, kind: str, werte: dict[str, str]) -> dict[str, Any]:
    """Inhalt von „Posten anlegen“ zu einer Angabe."""
    inhalt: dict[str, Any] = {"person": str(angabe.person_id), "kind": kind, **werte}
    if angabe.attendance is not None:
        inhalt["meeting"] = str(angabe.attendance.meeting_id)
    elif angabe.fraktionsteilnahme is not None:
        inhalt["faction_meeting"] = str(angabe.fraktionsteilnahme.sitzung_id)
    else:
        inhalt["datum"] = angabe.datum.isoformat()
    if angabe.beschreibung:
        inhalt["beschreibung"] = str(angabe.beschreibung)
    if angabe.beleg:
        inhalt["nachweis_liegt_vor"] = True
    return inhalt


def _zusammen(*texte: Any) -> str:
    """Beschreibungen mehrerer Belege in einem Posten, höchstens so lang, wie der Vertrag erlaubt."""
    return "; ".join(str(text) for text in texte if text)[:MAX_BESCHREIBUNG]


def _mit_inhalt(kontext: Kontext, inhalt: dict[str, Any]) -> Kontext:
    """Derselbe Befehl, dieselbe Person, anderer Inhalt: für den Teil, den dieser Befehl mit ausführt."""
    return dataclasses.replace(kontext, command=dataclasses.replace(kontext.command, body=inhalt))
