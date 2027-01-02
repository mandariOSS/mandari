# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Eigene Termine und Terminumfragen als Befehle (Issue #1590, Termine #1489).

Sichtbarkeit, Rechte und Formulare stehen in ``apps.work.termine.termine`` und ``apps.work.termine.umfrage`` und
bleiben dort; geprüft wird mit denselben Formularen wie bisher (``TerminForm``, ``UmfrageForm``). Hier liegen nur die
Befehle, die sie aufrufen. Alle verlangen „Öffentliche Sitzungen anzeigen“ (wie die Seiten), dazu:

- **Termine:** ``work.appointment.create`` (Recht „Termine im Kalender anlegen“), ``.update`` und ``.delete`` (wer
  angelegt hat oder alle Termine verwaltet), ``.respond`` (nur die eigene Einladung).
- **Terminumfragen:** ``work.appointment_poll.create`` (Recht „Termine im Kalender anlegen“), ``.respond`` (die
  Gefragten), ``.add_proposal``, ``.decide``, ``.delete``, ``.share_link`` und ``.revoke_link`` (Link für Gäste ohne
  Konto) (wer angelegt hat oder alle Termine verwaltet). Gäste antworten ohne Befehl über ``apps.work.termine.gaeste``.

Ein Termin oder eine Umfrage, die die Person nicht sieht, ist 404. Benachrichtigungen gehen wie bisher erst nach dem
Commit hinaus (``apps.work.termine.meldungen``). Das Prüfprotokoll nennt nur Art und Kennung, nie Titel oder Texte.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from django.utils.datastructures import MultiValueDict

from hub.commands import CommandError, HandlerResult

from ..termine import termine, umfrage
from ..termine.models import Termin, Terminumfrage
from . import EIGENES, KEIN_RECHT, Kontext, befehl, formulare

TERMIN_ANLEGEN: Final = "work.appointment.create"
TERMIN_AENDERN: Final = "work.appointment.update"
TERMIN_LOESCHEN: Final = "work.appointment.delete"
TERMIN_ANTWORTEN: Final = "work.appointment.respond"
UMFRAGE_ANLEGEN: Final = "work.appointment_poll.create"
UMFRAGE_ANTWORTEN: Final = "work.appointment_poll.respond"
UMFRAGE_ERGAENZEN: Final = "work.appointment_poll.add_proposal"
UMFRAGE_FESTLEGEN: Final = "work.appointment_poll.decide"
UMFRAGE_LOESCHEN: Final = "work.appointment_poll.delete"
UMFRAGE_LINK: Final = "work.appointment_poll.share_link"
UMFRAGE_LINK_WIDERRUFEN: Final = "work.appointment_poll.revoke_link"
GERAET_ANLEGEN: Final = "work.calendar_device.create"
GERAET_ENTFERNEN: Final = "work.calendar_device.delete"

SEHEN: Final = "meetings.view"

TERMIN_UNBEKANNT: Final = "Termin nicht gefunden."
UMFRAGE_UNBEKANNT: Final = "Terminumfrage nicht gefunden."
TERMIN_NICHT_AENDERN: Final = "Keine Berechtigung, diesen Termin zu ändern."
TERMIN_NICHT_LOESCHEN: Final = "Keine Berechtigung, diesen Termin zu löschen."
UMFRAGE_NICHT_AENDERN: Final = "Keine Berechtigung, diese Terminumfrage zu ändern."
UMFRAGE_NICHT_ABSCHLIESSEN: Final = "Keine Berechtigung, diese Terminumfrage abzuschließen."
UMFRAGE_NICHT_LOESCHEN: Final = "Keine Berechtigung, diese Terminumfrage zu löschen."
KEINE_SITZUNG: Final = "Keine Berechtigung, interne Sitzungen anzulegen."
NICHT_EINGELADEN: Final = "Die Antwort ließ sich nicht speichern: Sie sind zu diesem Termin nicht eingeladen."
NICHT_GEFRAGT: Final = (
    "Die Antwort ließ sich nicht speichern: Die Umfrage ist abgeschlossen, Sie sind nicht gefragt oder die Antwort "
    "nennt keinen Vorschlag der Umfrage."
)
NICHT_FESTGELEGT: Final = "Der Vorschlag ließ sich nicht festlegen."
UMFRAGE_KEIN_LINK: Final = "Keine Berechtigung, Gäste zu dieser Terminumfrage einzuladen."
LINK_GESCHLOSSEN: Final = "Die Umfrage ist abgeschlossen; ein Link für Gäste ist nicht mehr möglich."
LINK_NUR_PERSON: Final = "Den Link für Gäste erzeugt nur die Person selbst, nicht eine Anwendung in ihrem Namen."
GERAET_UNBEKANNT: Final = "Dieser Zugang ist nicht bekannt."
GERAET_NAME_FEHLT: Final = "Bitte geben Sie dem Zugang einen Namen, etwa „iPhone“."
GERAET_NUR_PERSON: Final = (
    "Zugänge für Kalenderprogramme legt nur die Person selbst an, nicht eine Anwendung in ihrem Namen."
)

#: Ergebnis von ``work.appointment_poll.decide``
ALS_TERMIN: Final = "appointment"
ALS_SITZUNG: Final = "meeting"

#: Felder des Vertrags -> Felder von ``TerminForm``
TERMIN_ZUM_FORMULAR: Final = {
    "title": "title",
    "day": "tag",
    "start_time": "beginn",
    "end_time": "ende",
    "last_day": "bis_tag",
    "all_day": "all_day",
    "location": "location",
    "video_url": "video_url",
    "description": "description",
    "faction_meeting": "faction_meeting",
    "invitees": "eingeladene",
    "visibility": "visibility",
    "meeting_type": "meeting_type",
}
TERMIN_ZUM_VERTRAG: Final = {formular: vertrag for vertrag, formular in TERMIN_ZUM_FORMULAR.items()}
#: Felder des Vertrags -> Felder von ``UmfrageForm`` (die Vorschläge kommen als Zeilen dazu)
UMFRAGE_ZUM_FORMULAR: Final = {
    "title": "title",
    "location": "location",
    "description": "description",
    "answer_by": "antwort_bis",
    "ask": "wen",
    "meeting_type": "meeting_type",
    "asked": "gefragte",
    "results_visibility": "ergebnis_sichtbar",
}
UMFRAGE_ZUM_VERTRAG: Final = {formular: vertrag for vertrag, formular in UMFRAGE_ZUM_FORMULAR.items()}
#: Teile eines Vorschlags im Vertrag -> Formularfelder (Zeilen der neuen Umfrage, Ergänzen)
VORSCHLAG_ZUM_FORMULAR: Final = {"day": "tag", "start_time": "beginn", "end_time": "ende"}


def _formulardaten(
    inhalt: Mapping[str, Any], zuordnung: Mapping[str, str], anfang: Mapping[str, Any]
) -> dict[str, Any]:
    """
    Inhalt als Daten eines Formulars (Formularnamen). Was der Inhalt nicht nennt, kommt aus ``anfang``; ``null`` im
    Inhalt heißt „leer“ (das Formular sagt, ob das Feld nötig ist).
    """
    daten: dict[str, Any] = {}
    for vertrag, formular in zuordnung.items():
        if vertrag in inhalt:
            wert = inhalt[vertrag]
            wert = "" if wert is None else wert
        elif anfang.get(formular) is not None:
            wert = anfang[formular]
        else:
            continue
        daten[formular] = [str(teil) for teil in wert] if isinstance(wert, list | tuple) else wert
    return daten


def _als_formular(daten: Mapping[str, Any]) -> MultiValueDict[str, Any]:
    """Daten wie aus einer Anfrage (``getlist``): Listen bleiben Listen, alles andere ein Wert."""
    return MultiValueDict({name: list(wert) if isinstance(wert, list) else [wert] for name, wert in daten.items()})


# =============================================================================
# Termine
# =============================================================================


def _termin(kontext: Kontext, *, bearbeiten: str = "") -> Termin:
    """Sichtbarer Termin der Organisation (sonst 404); mit ``bearbeiten`` nur, wer ihn ändern darf (sonst 403)."""
    termin = termine.finden(kontext.membership, kontext.inhalt["appointment"])
    if termin is None:
        raise CommandError.of(404, "nicht-gefunden", TERMIN_UNBEKANNT)
    if bearbeiten and not termine.darf_aendern(kontext.membership, termin):
        raise CommandError.of(403, "keine-berechtigung", bearbeiten)
    return termin


@befehl(TERMIN_ANLEGEN, recht=(SEHEN, termine.ANLEGEN))
def termin_anlegen(kontext: Kontext) -> HandlerResult:
    """Eigenen Termin anlegen; neu Eingeladene werden benachrichtigt."""
    if not termine.darf_anlegen(kontext.membership):
        raise CommandError.of(403, "keine-berechtigung", KEIN_RECHT)  # etwa Gastzugänge
    daten = _formulardaten(kontext.inhalt, TERMIN_ZUM_FORMULAR, {"visibility": Termin.ALLE})
    form = termine.TerminForm(_als_formular(daten), membership=kontext.membership)
    formulare.pruefen(form, TERMIN_ZUM_VERTRAG)
    # Aus einem Kalenderprogramm (CalDAV): dessen Kennung und Dateiname, verschlüsselt (Issue #1489, Schritt 3)
    uid = str(kontext.inhalt.get("calendar_uid") or "")
    datei = str(kontext.inhalt.get("calendar_resource") or "")
    if datei and (fehler := termine.dateiname_fehler(kontext.organization.pk, datei)):
        raise CommandError.rule(fehler, "calendar_resource")
    termin = form.speichern(termine.neu(kontext.organization, kontext.membership))
    if uid or datei:
        ablage: Any = termin
        ablage.set_ical_uid_encrypted(uid)
        ablage.set_ical_name_encrypted(datei)
        termin.save(update_fields=["ical_uid_encrypted", "ical_name_encrypted"])
    kontext.protokoll("create", termin, beschreibung="Termin", sichtbarkeit=termin.visibility)
    return kontext.quittung(termin)


@befehl(TERMIN_AENDERN, recht=SEHEN)
def termin_aendern(kontext: Kontext) -> HandlerResult:
    """Termin ändern; nur die genannten Felder ändern sich. Einladungen gleichen sich an ``invitees`` an."""
    termin = _termin(kontext, bearbeiten=TERMIN_NICHT_AENDERN)
    anfang = termine.anfangswerte(termin)
    daten = _formulardaten(kontext.inhalt, TERMIN_ZUM_FORMULAR, anfang)
    form = termine.TerminForm(_als_formular(daten), membership=kontext.membership, termin=termin, initial=anfang)
    formulare.pruefen(form, TERMIN_ZUM_VERTRAG)
    form.speichern(termin)
    felder = sorted(feld for feld in kontext.inhalt if feld != "appointment")
    kontext.protokoll("update", termin, beschreibung="Termin", felder=felder)
    return kontext.quittung(termin)


@befehl(TERMIN_LOESCHEN, recht=SEHEN)
def termin_loeschen(kontext: Kontext) -> HandlerResult:
    """Termin samt Einladungen löschen."""
    termin = _termin(kontext, bearbeiten=TERMIN_NICHT_LOESCHEN)
    quittung = kontext.quittung(termin)
    kontext.protokoll("delete", termin, beschreibung="Termin")
    termin.delete()
    return quittung


@befehl(TERMIN_ANTWORTEN, recht=SEHEN)
def termin_antworten(kontext: Kontext) -> HandlerResult:
    """Zusage, „vielleicht“ oder Absage auf die eigene Einladung."""
    termin = _termin(kontext)
    antwort = str(kontext.inhalt["response"])
    if not termine.antworten(termin, kontext.membership, antwort):
        raise CommandError.rule(NICHT_EINGELADEN)
    kontext.protokoll("participation", termin, beschreibung="Termin", antwort=antwort)
    return kontext.quittung(termin, response=antwort)


# =============================================================================
# Terminumfragen
# =============================================================================


def _umfrage(kontext: Kontext, *, bearbeiten: str = "") -> Terminumfrage:
    """Sichtbare Umfrage der Organisation (sonst 404); mit ``bearbeiten`` nur, wer sie ändern darf (sonst 403)."""
    gefunden = umfrage.finden(kontext.membership, kontext.inhalt["appointment_poll"])
    if gefunden is None:
        raise CommandError.of(404, "nicht-gefunden", UMFRAGE_UNBEKANNT)
    if bearbeiten and not umfrage.darf_aendern(kontext.membership, gefunden):
        raise CommandError.of(403, "keine-berechtigung", bearbeiten)
    return gefunden


def _vorschlag(teile: Mapping[str, Any]) -> dict[str, str]:
    """Ein Vorschlag als Formularwerte; Fehlendes ist leer (das Formular sagt, was fehlt)."""
    return {formular: str(teile.get(vertrag) or "") for vertrag, formular in VORSCHLAG_ZUM_FORMULAR.items()}


@befehl(UMFRAGE_ANLEGEN, recht=(SEHEN, termine.ANLEGEN))
def umfrage_anlegen(kontext: Kontext) -> HandlerResult:
    """Terminumfrage mit mindestens zwei Vorschlägen anlegen; die Gefragten werden benachrichtigt."""
    if not termine.darf_anlegen(kontext.membership):
        raise CommandError.of(403, "keine-berechtigung", KEIN_RECHT)  # etwa Gastzugänge
    daten = _formulardaten(kontext.inhalt, UMFRAGE_ZUM_FORMULAR, {"wen": umfrage.ALLE})
    zeilen = [_vorschlag(teile) for teile in kontext.inhalt.get("proposals") or []]
    for name in VORSCHLAG_ZUM_FORMULAR.values():
        daten[f"vorschlag_{name}"] = [zeile[name] for zeile in zeilen]
    form = umfrage.UmfrageForm(_als_formular(daten), membership=kontext.membership)
    formulare.pruefen(form, UMFRAGE_ZUM_VERTRAG)
    neue = form.speichern(kontext.organization)
    kontext.protokoll("create", neue, beschreibung="Terminumfrage", vorschlaege=len(form.vorschlaege))
    return kontext.quittung(neue)


@befehl(UMFRAGE_ANTWORTEN, recht=SEHEN)
def umfrage_antworten(kontext: Kontext) -> HandlerResult:
    """Antworten der gefragten Person je Vorschlag (ja, wenn nötig, nein); die Quittung nennt ihre Zahl."""
    gefunden = _umfrage(kontext)
    wahlen = {f"wahl-{antwort['proposal']}": antwort["choice"] for antwort in kontext.inhalt["answers"]}
    gespeichert = umfrage.antworten(gefunden, kontext.membership, wahlen)
    if not gespeichert:
        raise CommandError.rule(NICHT_GEFRAGT)
    kontext.protokoll("participation", gefunden, beschreibung="Terminumfrage", antworten=gespeichert)
    return kontext.quittung(gefunden, saved=gespeichert)


@befehl(UMFRAGE_ERGAENZEN, recht=SEHEN)
def umfrage_ergaenzen(kontext: Kontext) -> HandlerResult:
    """Einen weiteren Zeitpunkt in die offene Umfrage aufnehmen; die Gefragten werden benachrichtigt."""
    gefunden = _umfrage(kontext, bearbeiten=UMFRAGE_NICHT_AENDERN)
    fehler = umfrage.vorschlag_ergaenzen(gefunden, _vorschlag(kontext.inhalt), kontext.membership)
    if fehler:
        raise CommandError.rule(fehler)
    kontext.protokoll("update", gefunden, beschreibung="Terminumfrage", vorschlag="ergaenzt")
    return kontext.quittung(gefunden)


@befehl(UMFRAGE_FESTLEGEN, recht=SEHEN)
def umfrage_festlegen(kontext: Kontext) -> HandlerResult:
    """
    Einen Vorschlag festlegen: Daraus wird ein Termin der Gefragten oder (``outcome`` ``meeting``, Recht
    „Fraktionssitzungen erstellen“) eine interne Sitzung; die Umfrage ist abgeschlossen. Die Quittung nennt unter
    ``outcome`` die Art und unter ``appointment`` bzw. ``meeting`` die Kennung.
    """
    gefunden = _umfrage(kontext, bearbeiten=UMFRAGE_NICHT_ABSCHLIESSEN)
    vorschlag = str(kontext.inhalt["proposal"])
    if kontext.inhalt.get("outcome", ALS_TERMIN) == ALS_SITZUNG:
        if not umfrage.darf_sitzung_anlegen(kontext.membership):
            raise CommandError.of(403, "keine-berechtigung", KEINE_SITZUNG)
        art = str(kontext.inhalt.get("meeting_type") or "")
        sitzung = umfrage.festlegen_als_sitzung(gefunden, vorschlag, kontext.membership, art)
        if sitzung is None:
            raise CommandError.rule(NICHT_FESTGELEGT, "proposal")
        kontext.protokoll("status", gefunden, beschreibung="Terminumfrage", ergebnis=ALS_SITZUNG)
        return kontext.quittung(gefunden, outcome=ALS_SITZUNG, meeting=str(sitzung.pk))
    termin = umfrage.festlegen(gefunden, vorschlag, kontext.membership)
    if termin is None:
        raise CommandError.rule(NICHT_FESTGELEGT, "proposal")
    kontext.protokoll("status", gefunden, beschreibung="Terminumfrage", ergebnis=ALS_TERMIN)
    return kontext.quittung(gefunden, outcome=ALS_TERMIN, appointment=str(termin.pk))


@befehl(UMFRAGE_LOESCHEN, recht=SEHEN)
def umfrage_loeschen(kontext: Kontext) -> HandlerResult:
    """Umfrage löschen; ein daraus entstandener Termin bleibt."""
    gefunden = _umfrage(kontext, bearbeiten=UMFRAGE_NICHT_LOESCHEN)
    quittung = kontext.quittung(gefunden)
    kontext.protokoll("delete", gefunden, beschreibung="Terminumfrage")
    gefunden.delete()
    return quittung


@befehl(UMFRAGE_LINK, recht=SEHEN, nur_person=LINK_NUR_PERSON)
def umfrage_link(kontext: Kontext) -> HandlerResult:
    """
    Link für Gäste ohne Konto einschalten (Issue #1489); ein neuer Link ersetzt den bisherigen. Der Link ist signiert
    (``apps.work.termine.gaeste``), es wird kein Token gespeichert. Die Quittung sagt, ob es schon einen Link gab
    (``renewed``).
    """
    from ..termine import gaeste

    gefunden = _umfrage(kontext, bearbeiten=UMFRAGE_KEIN_LINK)
    if gefunden.abgeschlossen_am is not None:
        raise CommandError.rule(LINK_GESCHLOSSEN)
    erneuert = gefunden.gast_link_seit is not None
    gaeste.link_setzen(gefunden)
    kontext.protokoll("update", gefunden, beschreibung="Terminumfrage", gast_link="erneuert" if erneuert else "neu")
    return kontext.quittung(gefunden, renewed=erneuert)


@befehl(UMFRAGE_LINK_WIDERRUFEN, recht=SEHEN)
def umfrage_link_widerrufen(kontext: Kontext) -> HandlerResult:
    """Link für Gäste widerrufen; auch die eigenen Links der Gäste gelten nicht mehr, ihre Antworten bleiben."""
    from ..termine import gaeste

    gefunden = _umfrage(kontext, bearbeiten=UMFRAGE_KEIN_LINK)
    widerrufen = gaeste.link_widerrufen(gefunden)
    if widerrufen:
        kontext.protokoll("update", gefunden, beschreibung="Terminumfrage", gast_link="widerrufen")
    return kontext.quittung(gefunden, revoked=widerrufen)


# =============================================================================
# Zugänge für Kalenderprogramme (CalDAV, Issue #1489, Schritt 3)
# =============================================================================


@befehl(GERAET_ANLEGEN, recht=SEHEN, nur_person=GERAET_NUR_PERSON, bestaetigung=True)
def geraet_anlegen(kontext: Kontext) -> HandlerResult:
    """
    Zugang für ein Kalenderprogramm anlegen. Das Passwort ist signiert und wird nicht gespeichert; die Seite zeigt es
    einmal (``apps.work.termine.caldav_zugang.passwort``). Die Quittung nennt die Kennung des Zugangs.
    """
    from ..termine.models import KalenderGeraet

    name = str(kontext.inhalt.get("name") or "").strip()
    if not name:
        raise CommandError.rule(GERAET_NAME_FEHLT, "name")
    geraet = KalenderGeraet(membership=kontext.membership)
    ablage: Any = geraet
    ablage.set_name_encrypted(name[:100])
    geraet.save()
    kontext.protokoll("create", geraet, beschreibung="Zugang für ein Kalenderprogramm")
    return kontext.quittung(geraet)


@befehl(GERAET_ENTFERNEN, recht=EIGENES, nur_person=GERAET_NUR_PERSON)
def geraet_entfernen(kontext: Kontext) -> HandlerResult:
    """Eigenen Zugang für ein Kalenderprogramm entfernen; das Passwort gilt sofort nicht mehr."""
    from ..termine.models import KalenderGeraet

    geraet: KalenderGeraet = kontext.hole(
        KalenderGeraet,
        kontext.inhalt["device"],
        meldung=GERAET_UNBEKANNT,
        sperren=True,
        membership=kontext.membership,
    )
    quittung = kontext.quittung(geraet)
    kontext.protokoll("delete", geraet, beschreibung="Zugang für ein Kalenderprogramm")
    geraet.delete()
    return quittung
