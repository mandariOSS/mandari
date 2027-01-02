# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Entschädigung 2.0 als Befehle (Issue #152), Recht „Sitzungsgeld verwalten“.

- **Regeln** nach Hauptsatzung und Landesrecht: ``session.allowance_rule.save`` (anlegen oder ändern) und
  ``.delete``. Eine Regel, nach der schon abgerechnet wurde, bleibt als Fassung stehen: Änderbar ist dann nur noch
  „gültig bis“, löschen geht nicht (409); die neue Fassung ist eine neue Regel.
- **Entschädigungsprofil** einer Person: ``session.allowance_profile.save`` (Personengruppe, Kreditornummer,
  Verdienstausfall, Arbeitgeber, Weg). Nur die Person selbst sendet ihn, nie eine Anwendung (Bankdaten des
  Arbeitgebers). Ändert sich das Konto des Arbeitgebers, verfallen Genehmigungen offener Posten an ihn.
- **Fraktionssitzungen:** ``session.faction_meeting.report`` (melden mit Teilnehmenden), ``.update`` (solange
  gemeldet), ``.recognize`` (anerkennen), ``.reject`` (ablehnen, offene Posten werden storniert) und ``.delete``
  (nur ohne Posten). Aus mandari Work meldet der Vorstand der Fraktion selbst: ``session.faction_meeting.submit``
  (``apps/session/commands.py``).
- **Posten von Hand:** ``session.allowance.add`` (etwa Fahrkarte, Kinderbetreuung, Auslage) und
  ``session.allowance.update`` (Betrag, Menge, Beschreibung, Nachweis eines ausstehenden Postens).

Beträge, Stunden und Kilometer kommen als Text wie auf der Seite („12,50“ oder „12.50“).
"""

from __future__ import annotations

from datetime import date, time
from decimal import Decimal
from typing import Any, Final

from django.db.models import ProtectedError, RestrictedError
from django.utils import timezone

from hub.commands import CommandError, HandlerResult

from ..models import (
    NACHWEISARTEN,
    PERSONENGRUPPEN,
    POSTENARTEN,
    STEUERARTEN,
    SessionAllowance,
    SessionAttendance,
    SessionEntschaedigungsprofil,
    SessionEntschaedigungsregel,
    SessionFraktionssitzung,
    SessionFraktionssitzungTeilnahme,
    SessionOrganization,
    SessionPerson,
    SessionZahlungsauftrag,
)
from ..services import allowance_service, entschaedigung_service, fraktionsmeldung
from . import Kontext, befehl

REGEL_SETZEN: Final = "session.allowance_rule.save"
REGEL_LOESCHEN: Final = "session.allowance_rule.delete"
PROFIL_SETZEN: Final = "session.allowance_profile.save"
FRAKTION_MELDEN: Final = "session.faction_meeting.report"
FRAKTION_AENDERN: Final = "session.faction_meeting.update"
FRAKTION_ANERKENNEN: Final = "session.faction_meeting.recognize"
FRAKTION_ABLEHNEN: Final = "session.faction_meeting.reject"
FRAKTION_LOESCHEN: Final = "session.faction_meeting.delete"
POSTEN_ANLEGEN: Final = "session.allowance.add"
POSTEN_AENDERN: Final = "session.allowance.update"
RECHT: Final = "manage_allowances"

#: Höchstwerte für Stunden und Kilometer (Eingaben darüber sind Tippfehler)
MAX_STUNDEN: Final = Decimal("24")
MAX_KM: Final = Decimal("9999")

REGEL_UNBEKANNT: Final = "Die Regel ist nicht bekannt."
PERSON_UNBEKANNT: Final = "Die Person ist nicht bekannt."
GREMIUM_UNBEKANNT: Final = "Das Gremium ist nicht bekannt."
FRAKTION_UNBEKANNT: Final = "Die Fraktion ist nicht bekannt."
FRAKTIONSSITZUNG_UNBEKANNT: Final = "Die Fraktionssitzung ist nicht bekannt."
POSTEN_UNBEKANNT: Final = "Der Posten ist nicht bekannt."
SITZUNG_UNBEKANNT: Final = "Für diese Person gibt es in dieser Sitzung keine Anwesenheit."
REGEL_IN_GEBRAUCH: Final = (
    "Nach dieser Regel wurde schon abgerechnet. Sie bleibt als Fassung bestehen: Bitte „gültig bis“ setzen und für "
    "die Zeit danach eine neue Regel anlegen."
)
REGEL_NUR_ENDE: Final = (
    "Nach dieser Regel wurde schon abgerechnet. Änderbar ist nur noch „gültig bis“; für neue Beträge bitte eine neue "
    "Regel anlegen."
)
KEINE_FRAKTION: Final = "Fraktionssitzungen gibt es nur für Fraktionen und Gruppen."
NUR_GEMELDET: Final = "Nur gemeldete Fraktionssitzungen lassen sich ändern oder anerkennen."
SCHON_ABGELEHNT: Final = "Die Fraktionssitzung ist bereits abgelehnt."
ABGERECHNET: Final = (
    "Für diese Fraktionssitzung sind Posten genehmigt, exportiert oder ausgezahlt. Bitte diese zuerst in der "
    "Abrechnung klären."
)
NICHT_LOESCHBAR: Final = (
    "Für diese Fraktionssitzung gibt es schon Posten. Bitte ablehnen statt löschen, damit die Abrechnung "
    "nachvollziehbar bleibt."
)
POSTEN_VORHANDEN: Final = "Für diesen Anlass gibt es diesen Posten schon. Bitte den vorhandenen Posten ändern."
POSTEN_NICHT_AENDERBAR: Final = "Nur ausstehende, noch nicht exportierte Posten lassen sich ändern."
KREDITOR_IN_UEBERGABE: Final = (
    "Für diese Person läuft gerade eine Übergabe an das Finanzverfahren. Die Kreditornummer lässt sich ändern, "
    "sobald das Finanzverfahren die Buchung bestätigt oder abgelehnt hat."
)
PROFIL_UNLESBAR: Final = (
    "Das Entschädigungsprofil der Person ist gerade nicht lesbar (Schlüsseltresor). Bitte in einigen Minuten erneut "
    "versuchen."
)
BETRAG_ZU_HOCH: Final = "Der Betrag ist zu hoch (höchstens 999.999,99 €). Bitte Menge und Satz prüfen."
NACHWEIS_NOETIG: Final = "Für diesen Posten ist ein Nachweis nötig. Bitte „fehlt“ oder „liegt vor“ wählen."
ANLASS_FEHLT: Final = "Bitte eine Sitzung, eine Fraktionssitzung oder einen Tag angeben."

#: Steuer eines Postens, den die Verwaltung ohne passende Regel von Hand anlegt
STEUER_VON_HAND: Final = {
    "sitzungsgeld": "aufwand",
    "fahrtkosten_beleg": "steuerfrei",
    "betreuung": "steuerfrei",
    "auslage": "steuerfrei",
    "wegepauschale": "steuerfrei",
    "fahrtkosten_km": "steuerfrei",
    "arbeitgeber_erstattung": "arbeitgeber",
}

#: Felder einer Regel, die der Befehl setzt (ohne ``gueltig_bis``)
REGEL_FELDER: Final = (
    "art",
    "personengruppe",
    "anlass",
    "gremiumsart",
    "organization",
    "betrag",
    "hoechstbetrag",
    "hoechststunden_tag",
    "zuschlag_stunden",
    "zeitfenster_von",
    "zeitfenster_bis",
    "nur_werktags",
    "hoechstzahl_tag",
    "hoechstzahl_jahr",
    "nachweis",
    "steuer",
    "gueltig_ab",
)


# =============================================================================
# Eingaben
# =============================================================================


def _werte(choices: Any) -> set[str]:
    return {wert for wert, _ in choices}


def _betrag(inhalt: Any, feld: str, meldung: str, *, pflicht: bool = False, maximum: Decimal | None = None) -> Any:
    """Betrag, Stunden oder Kilometer aus dem Inhalt; leer: ``None`` (bei Pflicht 422)."""
    roh = inhalt.get(feld)
    if roh in (None, ""):
        if pflicht:
            raise CommandError.rule(meldung, feld)
        return None
    wert = allowance_service.parse_amount(roh, maximum=maximum or allowance_service.MAX_AMOUNT)
    if wert is None:
        raise CommandError.rule(meldung, feld)
    return wert


def _uhrzeit(inhalt: Any, feld: str) -> time | None:
    roh = inhalt.get(feld)
    if not roh:
        return None
    try:
        return time.fromisoformat(str(roh))
    except ValueError as exc:
        raise CommandError.rule("Bitte eine Uhrzeit wie 18:30 angeben.", feld) from exc


def _datum(inhalt: Any, feld: str) -> date | None:
    roh = inhalt.get(feld)
    return date.fromisoformat(str(roh)) if roh else None


def _auswahl(modell: Any, feld: str) -> list[tuple[str, str]]:
    """Auswahlwerte eines Modellfelds (mit leerem Wert, wenn das Feld ihn kennt)."""
    return list(modell._meta.get_field(feld).choices)


def _wahl(inhalt: Any, feld: str, choices: Any, vorgabe: str = "") -> str:
    wert = str(inhalt.get(feld, vorgabe) or vorgabe)
    if wert not in _werte(choices):
        raise CommandError.rule("Dieser Wert ist nicht vorgesehen.", feld)
    return wert


# =============================================================================
# Regeln
# =============================================================================


@befehl(REGEL_SETZEN, recht="sitzungsgeld.saetze_verwalten")
def regel_setzen(kontext: Kontext) -> HandlerResult:
    """Regel anlegen oder ändern; nach einer Abrechnung ist nur noch „gültig bis“ änderbar."""
    inhalt = kontext.inhalt
    regel = None
    if inhalt.get("rule"):
        regel = kontext.hole(SessionEntschaedigungsregel, inhalt["rule"], meldung=REGEL_UNBEKANNT, sperren=True)
    werte = _regel_werte(kontext)
    gueltig_bis = _datum(inhalt, "gueltig_bis")
    if gueltig_bis is not None and gueltig_bis < werte["gueltig_ab"]:
        raise CommandError.rule("„Gültig bis“ liegt vor „gültig ab“.", "gueltig_bis")
    if regel is None:
        regel = SessionEntschaedigungsregel.objects.create(
            tenant=kontext.tenant, gueltig_bis=gueltig_bis, created_by=kontext.session_user, **werte
        )
        return kontext.quittung(regel, angelegt=True)
    if regel.posten.exists():
        if any(getattr(regel, feld) != wert for feld, wert in werte.items()):
            raise CommandError.of(409, "regel-in-gebrauch", REGEL_NUR_ENDE)
        regel.gueltig_bis = gueltig_bis
        regel.save(update_fields=["gueltig_bis", "updated_at"])
        return kontext.quittung(regel, angelegt=False)
    for feld, wert in werte.items():
        setattr(regel, feld, wert)
    regel.gueltig_bis = gueltig_bis
    regel.save()
    return kontext.quittung(regel, angelegt=False)


def _regel_werte(kontext: Kontext) -> dict[str, Any]:
    inhalt = kontext.inhalt
    gremium = None
    if inhalt.get("organization"):
        gremium = kontext.hole(SessionOrganization, inhalt["organization"], meldung=GREMIUM_UNBEKANNT)
    von, bis = _uhrzeit(inhalt, "zeitfenster_von"), _uhrzeit(inhalt, "zeitfenster_bis")
    if von is not None and bis is not None and bis <= von:
        raise CommandError.rule("Das Zeitfenster endet vor seinem Beginn.", "zeitfenster_bis")
    stunden_meldung = "Bitte Stunden von 0 bis 24 mit höchstens einer Nachkommastelle angeben."
    werte: dict[str, Any] = {
        "art": _wahl(inhalt, "art", POSTENARTEN),
        "personengruppe": _wahl(inhalt, "personengruppe", [("", ""), *PERSONENGRUPPEN]),
        "anlass": _wahl(inhalt, "anlass", SessionEntschaedigungsregel.ANLASS_CHOICES),
        "gremiumsart": _wahl(inhalt, "gremiumsart", _auswahl(SessionEntschaedigungsregel, "gremiumsart")),
        "organization": gremium,
        "betrag": _betrag(inhalt, "betrag", "Bitte einen gültigen Betrag angeben.", pflicht=True),
        "hoechstbetrag": _betrag(inhalt, "hoechstbetrag", "Bitte einen gültigen Höchstbetrag angeben."),
        "hoechststunden_tag": _einstellig(_betrag(inhalt, "hoechststunden_tag", stunden_meldung, maximum=MAX_STUNDEN)),
        "zuschlag_stunden": _einstellig(
            _betrag(inhalt, "zuschlag_stunden", stunden_meldung, maximum=MAX_STUNDEN) or Decimal("0")
        ),
        "zeitfenster_von": von,
        "zeitfenster_bis": bis,
        "nur_werktags": bool(inhalt.get("nur_werktags", False)),
        "hoechstzahl_tag": inhalt.get("hoechstzahl_tag"),
        "hoechstzahl_jahr": inhalt.get("hoechstzahl_jahr"),
        "nachweis": _wahl(inhalt, "nachweis", NACHWEISARTEN, "keiner"),
        "steuer": _wahl(inhalt, "steuer", STEUERARTEN, "aufwand"),
        "gueltig_ab": _datum(kontext.inhalt, "gueltig_ab"),
    }
    return werte


def _einstellig(wert: Decimal | None) -> Decimal | None:
    """Stunden mit höchstens einer Nachkommastelle (wie das Feld)."""
    if wert is None:
        return None
    if wert != wert.quantize(Decimal("0.1")):
        raise CommandError.rule("Stunden bitte mit höchstens einer Nachkommastelle angeben.", "zuschlag_stunden")
    return wert.quantize(Decimal("0.1"))


@befehl(REGEL_LOESCHEN, recht="sitzungsgeld.saetze_verwalten")
def regel_loeschen(kontext: Kontext) -> HandlerResult:
    """Regel löschen, nur solange nicht nach ihr abgerechnet wurde (sonst 409: „gültig bis“ setzen)."""
    regel = kontext.hole(SessionEntschaedigungsregel, kontext.inhalt["rule"], meldung=REGEL_UNBEKANNT, sperren=True)
    quittung = kontext.quittung(regel)
    try:
        regel.delete()
    except (ProtectedError, RestrictedError) as exc:
        raise CommandError.of(409, "regel-in-gebrauch", REGEL_IN_GEBRAUCH) from exc
    return quittung


# =============================================================================
# Entschädigungsprofil
# =============================================================================


@befehl(PROFIL_SETZEN, recht=RECHT, nur_person=True)
def profil_setzen(kontext: Kontext) -> HandlerResult:
    """
    Entschädigungsprofil einer Person speichern; nur die übergebenen Felder ändern sich.

    IBAN und BIC des Arbeitgebers mit Prüfziffer; ändert sich das Konto, verfallen Genehmigungen offener Posten an
    den Arbeitgeber (Vier-Augen-Prinzip wie beim Konto der Person). Ebenso bei einer neuen Kreditornummer für die
    Posten an die Person (Issue #593): Das Finanzverfahren zahlt an den Kreditor, die Genehmigung galt dem bisherigen.
    Läuft für die Person gerade eine Übergabe (Auftrag „wird übergeben“), bleibt die Kreditornummer bis zur
    Rückmeldung gesperrt (409), weil der Adapter sie beim Buchen liest. Im Protokoll stehen nur die Namen der
    geänderten Felder, nie die Werte.
    """
    inhalt = kontext.inhalt
    person = kontext.hole(SessionPerson, inhalt["person"], meldung=PERSON_UNBEKANNT)
    profil = SessionEntschaedigungsprofil.objects.select_for_update().filter(person=person).first()
    if profil is None:
        profil = SessionEntschaedigungsprofil(tenant=kontext.tenant, person=person)
    elif entschaedigung_service.profil_unlesbar(profil):
        # Sonst würde aus einem leer angezeigten Wert ein leerer gespeichert (wie bei Personen, #1696)
        raise CommandError.of(409, "nicht-lesbar", PROFIL_UNLESBAR)
    konto_vorher = (profil.arbeitgeber_name, profil.arbeitgeber_iban, profil.arbeitgeber_bic)
    kreditor_vorher = profil.kreditornummer
    geaendert: list[str] = []

    def setzen(feld: str, wert: Any) -> None:
        if getattr(profil, feld) != wert:
            setattr(profil, feld, wert)
            geaendert.append(feld)

    if "personengruppe" in inhalt:
        setzen("personengruppe", _wahl(inhalt, "personengruppe", [("", ""), *PERSONENGRUPPEN]))
    if "verdienstausfall" in inhalt:
        setzen("verdienstausfall", _wahl(inhalt, "verdienstausfall", profil.VERDIENSTAUSFALL_CHOICES))
    if "verkehrsmittel" in inhalt:
        setzen("verkehrsmittel", _wahl(inhalt, "verkehrsmittel", profil.VERKEHRSMITTEL_CHOICES))
    if "kreditornummer" in inhalt:
        setzen("kreditornummer", str(inhalt["kreditornummer"] or "").strip())
    if "stundensatz" in inhalt:
        satz = _betrag(inhalt, "stundensatz", "Bitte einen gültigen Stundensatz angeben.")
        setzen("stundensatz", allowance_service.csv_amount(satz) if satz is not None else "")
    if "entfernung_km" in inhalt:
        km = _betrag(inhalt, "entfernung_km", "Bitte eine Entfernung von 0 bis 9.999 km angeben.", maximum=MAX_KM)
        setzen("entfernung_km", allowance_service.csv_amount(km) if km is not None else "")
    if "nachweis_gueltig_bis" in inhalt:
        setzen("nachweis_gueltig_bis", _datum(inhalt, "nachweis_gueltig_bis"))
    if "haushaltsfuehrung" in inhalt:
        setzen("haushaltsfuehrung", bool(inhalt["haushaltsfuehrung"]))
    if "arbeitgeber_name" in inhalt:
        setzen("arbeitgeber_name", str(inhalt["arbeitgeber_name"] or "").strip()[:200])
    if "arbeitgeber_iban" in inhalt:
        iban = allowance_service.normalize_account_code(inhalt["arbeitgeber_iban"])[:34]
        if iban and not allowance_service.valid_iban(iban):
            raise CommandError.rule(
                "Die IBAN des Arbeitgebers ist ungültig (Format oder Prüfziffer).", "arbeitgeber_iban"
            )
        setzen("arbeitgeber_iban", iban)
    if "arbeitgeber_bic" in inhalt:
        bic = allowance_service.normalize_account_code(inhalt["arbeitgeber_bic"])[:11]
        if bic and not allowance_service.valid_bic(bic):
            raise CommandError.rule("Die BIC des Arbeitgebers ist ungültig (8 oder 11 Zeichen).", "arbeitgeber_bic")
        setzen("arbeitgeber_bic", bic)

    if geaendert or profil._state.adding:
        profil.save()
    zurueckgesetzt = 0
    if (profil.arbeitgeber_name, profil.arbeitgeber_iban, profil.arbeitgeber_bic) != konto_vorher:
        zurueckgesetzt = allowance_service.reset_approvals_after_account_change(
            person, kontext.session_user, payee="arbeitgeber"
        )
    if profil.kreditornummer != kreditor_vorher:
        zurueckgesetzt += allowance_service.reset_approvals_after_account_change(
            person, kontext.session_user, payee="person", nur_posten=True
        )
        # Nach dem Zurücksetzen prüfen: Es sperrt die Posten; eine gleichzeitige Übergabe ist dann schon sichtbar
        if SessionZahlungsauftrag.objects.filter(person=person, status=SessionZahlungsauftrag.ANGEORDNET).exists():
            raise CommandError.of(409, "uebergabe-laeuft", KREDITOR_IN_UEBERGABE)
    return kontext.quittung(profil, geaendert=sorted(geaendert), genehmigungen_zurueckgesetzt=zurueckgesetzt)


# =============================================================================
# Fraktionssitzungen
# =============================================================================


@befehl(FRAKTION_MELDEN, recht=RECHT)
def fraktion_melden(kontext: Kontext) -> HandlerResult:
    """Fraktionssitzung mit Teilnehmenden melden (Status „gemeldet“)."""
    sitzung = SessionFraktionssitzung(
        tenant=kontext.tenant, gemeldet_von=kontext.session_user, quelle="erfassung", status="gemeldet"
    )
    _fraktion_fuellen(kontext, sitzung)
    sitzung.save()
    _teilnahmen_setzen(kontext, sitzung)
    return kontext.quittung(sitzung, teilnehmende=sitzung.teilnahmen.count())


@befehl(FRAKTION_AENDERN, recht=RECHT)
def fraktion_aendern(kontext: Kontext) -> HandlerResult:
    """Gemeldete Fraktionssitzung ändern (Zeit, Art, Teilnehmende); anerkannte oder abgelehnte nicht (409)."""
    sitzung = _fraktionssitzung(kontext)
    if sitzung.status != SessionFraktionssitzung.STATUS_GEMELDET:
        raise CommandError.of(409, "nicht-gemeldet", NUR_GEMELDET)
    _fraktion_fuellen(kontext, sitzung)
    sitzung.save()
    if "teilnehmende" in kontext.inhalt:
        _teilnahmen_setzen(kontext, sitzung)
    return kontext.quittung(sitzung, teilnehmende=sitzung.teilnahmen.count())


@befehl(FRAKTION_ANERKENNEN, recht="sitzungsgeld.pruefen")
def fraktion_anerkennen(kontext: Kontext) -> HandlerResult:
    """Gemeldete Fraktionssitzung anerkennen; der nächste Abrechnungslauf legt die Posten an."""
    sitzung = _fraktionssitzung(kontext)
    if sitzung.status != SessionFraktionssitzung.STATUS_GEMELDET:
        raise CommandError.of(409, "nicht-gemeldet", NUR_GEMELDET)
    sitzung.status = SessionFraktionssitzung.STATUS_ANERKANNT
    sitzung.entschieden_von = kontext.session_user
    sitzung.entschieden_am = timezone.now()
    sitzung.save(update_fields=["status", "entschieden_von", "entschieden_am", "updated_at"])
    return kontext.quittung(sitzung, status=sitzung.status)


@befehl(FRAKTION_ABLEHNEN, recht="sitzungsgeld.pruefen")
def fraktion_ablehnen(kontext: Kontext) -> HandlerResult:
    """
    Fraktionssitzung ablehnen, mit Begründung. Offene Posten einer schon anerkannten Sitzung werden storniert (sie
    leben wieder auf, wenn sie später doch anerkannt wird); genehmigte, exportierte oder ausgezahlte: 409.
    """
    sitzung = _fraktionssitzung(kontext)
    if sitzung.status == SessionFraktionssitzung.STATUS_ABGELEHNT:
        raise CommandError.of(409, "schon-abgelehnt", SCHON_ABGELEHNT)
    posten = SessionAllowance.objects.select_for_update().filter(fraktionsteilnahme__sitzung=sitzung)
    if posten.exclude(status__in=("pending", "cancelled")).exists() or posten.exclude(export_reference="").exists():
        raise CommandError.of(409, "schon-abgerechnet", ABGERECHNET)
    storniert = allowance_service.cancel_allowances(
        list(posten.filter(status="pending")), note=allowance_service.AUTO_CANCEL_NOTE
    )
    sitzung.status = SessionFraktionssitzung.STATUS_ABGELEHNT
    sitzung.anmerkung = kontext.texte("anmerkung").get("anmerkung", "")
    sitzung.entschieden_von = kontext.session_user
    sitzung.entschieden_am = timezone.now()
    sitzung.save()
    return kontext.quittung(sitzung, status=sitzung.status, storniert=storniert)


@befehl(FRAKTION_LOESCHEN, recht=RECHT)
def fraktion_loeschen(kontext: Kontext) -> HandlerResult:
    """Fraktionssitzung löschen, nur solange es keine Posten zu ihr gibt (sonst 409: ablehnen)."""
    sitzung = _fraktionssitzung(kontext)
    if SessionAllowance.objects.filter(fraktionsteilnahme__sitzung=sitzung).exists():
        raise CommandError.of(409, "posten-vorhanden", NICHT_LOESCHBAR)
    quittung = kontext.quittung(sitzung)
    sitzung.delete()
    return quittung


def _fraktionssitzung(kontext: Kontext) -> Any:
    return kontext.hole(
        SessionFraktionssitzung, kontext.inhalt["faction_meeting"], meldung=FRAKTIONSSITZUNG_UNBEKANNT, sperren=True
    )


def _fraktion_fuellen(kontext: Kontext, sitzung: Any) -> None:
    inhalt = kontext.inhalt
    if "faction" in inhalt or sitzung.fraktion_id is None:
        fraktion = kontext.hole(SessionOrganization, inhalt["faction"], meldung=FRAKTION_UNBEKANNT)
        if fraktion.organization_type not in ("faction", SessionOrganization.TYPE_GROUP):
            raise CommandError.rule(KEINE_FRAKTION, "faction")
        sitzung.fraktion = fraktion
    if "datum" in inhalt:
        sitzung.datum = _datum(inhalt, "datum")
    if "beginn" in inhalt:
        sitzung.beginn = _uhrzeit(inhalt, "beginn")
    if "ende" in inhalt:
        sitzung.ende = _uhrzeit(inhalt, "ende")
    if "art" in inhalt:
        sitzung.art = _wahl(inhalt, "art", SessionFraktionssitzung.ART_CHOICES, "gesamt")
    if "bezeichnung" in inhalt:
        sitzung.bezeichnung = str(inhalt["bezeichnung"] or "").strip()
    if sitzung.beginn is None or sitzung.ende is None:
        raise CommandError.rule("Bitte Beginn und Ende angeben.", "beginn")
    if sitzung.ende == sitzung.beginn:
        raise CommandError.rule("Die Sitzung endet, wenn sie beginnt.", "ende")


def _teilnahmen_setzen(kontext: Kontext, sitzung: Any) -> None:
    """Teilnehmende genau wie im Inhalt: fehlende entfallen, neue kommen hinzu, Zeiten werden übernommen."""
    eintraege = list(kontext.inhalt.get("teilnehmende", []))
    gewuenscht: dict[Any, tuple[time | None, time | None]] = {}
    for eintrag in eintraege:
        person = kontext.hole(SessionPerson, eintrag["person"], meldung=PERSON_UNBEKANNT)
        gewuenscht[person] = (_uhrzeit(eintrag, "ankunft"), _uhrzeit(eintrag, "abgang"))
    fraktionsmeldung.teilnahmen_schreiben(sitzung, gewuenscht)


# =============================================================================
# Posten von Hand
# =============================================================================


@befehl(POSTEN_ANLEGEN, recht=RECHT)
def posten_anlegen(kontext: Kontext) -> HandlerResult:
    """Posten von Hand anlegen (:func:`posten_eintragen`)."""
    return posten_eintragen(kontext)


def posten_eintragen(kontext: Kontext) -> HandlerResult:
    """
    Ausstehender Posten zu einer Anwesenheit, einer Fraktionssitzung oder nur zu einem Tag, von Hand angelegt oder aus
    einer eingereichten Angabe übernommen (``befehle/angaben.py``, gleiches Recht).

    Regel und Nachweis kommen wie beim Lauf aus den Regeln; Belegposten (Fahrkarte, Betreuung, Auslage) brauchen
    ohne Regel einen Nachweis. Wer ihn anlegt, gilt als festsetzende Person (Vier-Augen-Prinzip).
    """
    inhalt = kontext.inhalt
    person = kontext.hole(SessionPerson, inhalt["person"], meldung=PERSON_UNBEKANNT)
    art = _wahl(inhalt, "kind", POSTENARTEN)
    attendance = teilnahme = None
    tag: date | None
    if inhalt.get("meeting"):
        attendance = _anwesenheit(kontext, person)
        anlass_art, gremium = entschaedigung_service.ANLASS_GREMIUM, attendance.meeting.organization
        tag = timezone.localtime(attendance.meeting.start).date()
    elif inhalt.get("faction_meeting"):
        teilnahme = _teilnahme(kontext, person)
        anlass_art, gremium = entschaedigung_service.ANLASS_FRAKTION, teilnahme.sitzung.fraktion
        tag = teilnahme.sitzung.datum
    else:
        tag = _datum(inhalt, "datum")
        if tag is None:
            raise CommandError.rule(ANLASS_FEHLT, "datum")
        anlass_art, gremium = "", None
    vorhanden = SessionAllowance.objects.filter(kind=art)
    if attendance is not None and vorhanden.filter(attendance=attendance).exists():
        raise CommandError.of(409, "posten-vorhanden", POSTEN_VORHANDEN)
    if teilnahme is not None and vorhanden.filter(fraktionsteilnahme=teilnahme).exists():
        raise CommandError.of(409, "posten-vorhanden", POSTEN_VORHANDEN)
    try:
        regel, nachweis = entschaedigung_service.nachweis_fuer_neuen_posten(
            kontext.tenant, art, anlass_art, gremium, person, tag
        )
    except entschaedigung_service.ProfilUnlesbarError as exc:
        raise CommandError.of(503, "profil-nicht-lesbar", PROFIL_UNLESBAR) from exc
    if nachweis and inhalt.get("nachweis_liegt_vor"):
        nachweis = "liegt_vor"
    menge = _betrag(inhalt, "menge", "Bitte eine gültige Menge angeben.", maximum=MAX_KM)
    einzelsatz = _betrag(inhalt, "einzelsatz", "Bitte einen gültigen Satz angeben.")
    betrag = _betrag(inhalt, "betrag", "Bitte einen gültigen Betrag angeben.")
    if betrag is None:
        if menge is None or einzelsatz is None:
            raise CommandError.rule("Bitte einen Betrag oder Menge und Satz angeben.", "betrag")
        betrag = (menge * einzelsatz).quantize(Decimal("0.01"))
    if regel is not None and regel.hoechstbetrag is not None:
        betrag = min(betrag, regel.hoechstbetrag)
    _betrag_speicherbar(betrag)
    posten = SessionAllowance.objects.create(
        tenant=kontext.tenant,
        person=person,
        kind=art,
        attendance=attendance,
        fraktionsteilnahme=teilnahme,
        datum=tag if attendance is None and teilnahme is None else None,
        regel=regel,
        menge=menge,
        einzelsatz=einzelsatz,
        amount=betrag,
        currency="EUR",
        steuer=regel.steuer if regel is not None else STEUER_VON_HAND.get(art, "steuerpflichtig"),
        zahlungsempfaenger="arbeitgeber" if art == entschaedigung_service.ARBEITGEBER else "person",
        nachweis=nachweis,
        beschreibung=str(inhalt.get("beschreibung") or "").strip(),
        status="pending",
        created_by=kontext.session_user,
    )
    return kontext.quittung(posten, betrag=allowance_service.csv_amount(betrag), nachweis=nachweis)


def _betrag_speicherbar(betrag: Decimal) -> None:
    """Endbetrag (nach Menge × Satz und Höchstbetrag) muss in das Betragsfeld passen, sonst 422 statt 500."""
    if betrag > allowance_service.MAX_AMOUNT:
        raise CommandError.rule(BETRAG_ZU_HOCH, "betrag")


def _anwesenheit(kontext: Kontext, person: Any) -> Any:
    attendance = (
        SessionAttendance.objects.select_related("meeting__organization")
        .filter(meeting_id=kontext.inhalt["meeting"], meeting__tenant=kontext.tenant, person=person)
        .first()
    )
    if attendance is None:
        raise CommandError.of(404, "nicht-gefunden", SITZUNG_UNBEKANNT)
    return attendance


def _teilnahme(kontext: Kontext, person: Any) -> Any:
    teilnahme = (
        SessionFraktionssitzungTeilnahme.objects.select_related("sitzung__fraktion")
        .filter(sitzung_id=kontext.inhalt["faction_meeting"], sitzung__tenant=kontext.tenant, person=person)
        .first()
    )
    if teilnahme is None:
        raise CommandError.of(404, "nicht-gefunden", FRAKTIONSSITZUNG_UNBEKANNT)
    return teilnahme


@befehl(POSTEN_AENDERN, recht=RECHT)
def posten_aendern(kontext: Kontext) -> HandlerResult:
    """Ausstehenden Posten ändern (:func:`posten_ueberschreiben`)."""
    return posten_ueberschreiben(kontext)


def posten_ueberschreiben(kontext: Kontext, *, festsetzen: bool = False) -> HandlerResult:
    """
    Ausstehenden Posten ändern: Betrag, Menge, Satz, Beschreibung, Nachweis; von Hand oder aus einer eingereichten
    Angabe (``befehle/angaben.py``, gleiches Recht).

    Wer Betrag, Menge oder Satz ändert, gilt danach als festsetzende Person und genehmigt den Posten nicht selbst.
    Den Nachweis als vorliegend zu kennzeichnen ist Teil der Prüfung und ändert das nicht. ``festsetzen``: Die Person
    setzt den Posten auch dann fest, wenn sich keine Zahl ändert (Übernehmen einer Angabe).
    """
    inhalt = kontext.inhalt
    posten = kontext.hole(SessionAllowance, inhalt["allowance"], meldung=POSTEN_UNBEKANNT, sperren=True)
    if posten.status != "pending" or posten.export_reference:
        raise CommandError.of(409, "nicht-aenderbar", POSTEN_NICHT_AENDERBAR)
    geaendert: list[str] = []
    for feld, meldung in (
        ("menge", "Bitte eine gültige Menge angeben."),
        ("einzelsatz", "Bitte einen gültigen Satz angeben."),
        ("betrag", "Bitte einen gültigen Betrag angeben."),
    ):
        if feld not in inhalt:
            continue
        wert = _betrag(inhalt, feld, meldung, pflicht=feld == "betrag", maximum=MAX_KM if feld == "menge" else None)
        ziel = "amount" if feld == "betrag" else feld
        if getattr(posten, ziel) != wert:
            setattr(posten, ziel, wert)
            geaendert.append(ziel)
    neu_rechnen = "betrag" not in inhalt and {"menge", "einzelsatz"} & set(geaendert)
    if neu_rechnen and posten.menge is not None and posten.einzelsatz is not None:
        posten.amount = (posten.menge * posten.einzelsatz).quantize(Decimal("0.01"))
        geaendert.append("amount")
    if (
        posten.regel_id is not None
        and posten.regel.hoechstbetrag is not None
        and posten.amount > posten.regel.hoechstbetrag
    ):
        posten.amount = posten.regel.hoechstbetrag
    _betrag_speicherbar(posten.amount)
    if geaendert or festsetzen:
        posten.created_by = kontext.session_user
    if "beschreibung" in inhalt:
        posten.beschreibung = str(inhalt["beschreibung"] or "").strip()
        geaendert.append("beschreibung")
    if "nachweis" in inhalt:
        nachweis = _wahl(inhalt, "nachweis", SessionAllowance.NACHWEIS_CHOICES)
        if not nachweis and entschaedigung_service.nachweis_noetig(posten):
            raise CommandError.rule(NACHWEIS_NOETIG, "nachweis")
        if posten.nachweis != nachweis:
            posten.nachweis = nachweis
            geaendert.append("nachweis")
    posten.save()
    return kontext.quittung(
        posten, geaendert=sorted(set(geaendert)), betrag=allowance_service.csv_amount(posten.amount)
    )
