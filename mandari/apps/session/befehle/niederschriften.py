# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Niederschriften als Befehle (Issue #1589, Befehlsschicht #1588): anlegen, bearbeiten, Arbeitsschritte, Berichtigung.

Die Regeln stehen in ``services.protocol_service``, ``services.protocol_correction_service``,
``services.voting_service`` und ``services.four_eyes_service`` und bleiben dort; hier liegen die Befehle, die sie
aufrufen. Jeder Befehl nennt die Sitzung (``meeting``); nichtöffentliche Sitzungen gibt es nur mit dem Recht,
nichtöffentliche Sitzungen zu sehen, sonst 404.

- ``session.protocol.create`` (Recht „Niederschriften anlegen“): vorbefüllt aus den Sitzungsdaten; gibt es schon
  eine Niederschrift, bleibt sie.
- ``session.protocol.update`` (Recht „Niederschriften bearbeiten“): allgemeiner Teil, Unterschriften und je TOP
  Protokolltext, Beschlusstext, Ergebnis und Summen, im Entwurf oder in der Prüfung. Ergebnis und Summen gegen
  Landesprofil und Stimmrecht geprüft; was nicht passt, übernimmt der Befehl nicht, die Texte schon, und die Quittung
  nennt die Meldungen (Issue #318, #754, #757).
- ``session.protocol.submit`` (Recht „Niederschriften bearbeiten“), ``.reject``, ``.approve``, ``.publish`` und
  ``.unpublish`` (Recht „Niederschriften genehmigen“): Arbeitsschritte mit Vier-Augen-Prinzip und Vertretung
  (Issue #222); die Quittung nennt eine vertretene Person mit ihrer Kennung.
- ``session.protocol_correction.propose``, ``.confirm`` und ``.reject`` (Recht „Niederschriften genehmigen“):
  Berichtigung nach der Genehmigung (Issue #318).

Ereignisse (``ris.meeting.changed`` mit Niederschrift, ``ris.protocol.approved``, ``ris.protocol.published``,
``ris.object.depublished``, Ergebnisse und Texte der TOPs) entstehen wie bisher über ``hub_events.track`` in derselben
Transaktion.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any, Final, cast

from hub.commands import CommandError, HandlerResult

from .. import hub_events
from ..ablage import uebergabe
from ..models import SessionMeeting, SessionProtocol, SessionProtocolCorrection
from ..rechte.pruefung import Zugriff, als_zugriff
from ..services import (
    four_eyes_service,
    participation_service,
    protocol_correction_service,
    protocol_lock,
    protocol_service,
    voting_service,
)
from . import Kontext, befehl

ANLEGEN: Final = "session.protocol.create"
BEARBEITEN: Final = "session.protocol.update"
ZUR_PRUEFUNG: Final = "session.protocol.submit"
ZURUECKWEISEN: Final = "session.protocol.reject"
GENEHMIGEN: Final = "session.protocol.approve"
VEROEFFENTLICHEN: Final = "session.protocol.publish"
ZURUECKNEHMEN: Final = "session.protocol.unpublish"
BERICHTIGEN: Final = "session.protocol_correction.propose"
BERICHTIGUNG_BESTAETIGEN: Final = "session.protocol_correction.confirm"
BERICHTIGUNG_ABLEHNEN: Final = "session.protocol_correction.reject"
#: Arbeitsschritt (Aktion in ``protocol_service``) -> Befehl
SCHRITTE: Final = {
    "submit": ZUR_PRUEFUNG,
    "reject": ZURUECKWEISEN,
    "approve": GENEHMIGEN,
    "publish": VEROEFFENTLICHEN,
    "unpublish": ZURUECKNEHMEN,
}
ANLEGEN_RECHT: Final = "create_protocols"
BEARBEITEN_RECHT: Final = "edit_protocols"
GENEHMIGEN_RECHT: Final = "approve_protocols"

SITZUNG_UNBEKANNT: Final = "Die Sitzung ist nicht bekannt."
KEINE_NIEDERSCHRIFT: Final = "Für diese Sitzung existiert noch kein Protokoll."
NICHT_BEARBEITBAR: Final = (
    "Genehmigte/veröffentlichte Niederschriften sind nicht mehr bearbeitbar. Korrekturen laufen über eine Berichtigung."
)
NOE_OHNE_RECHT: Final = "Für nichtöffentliche Inhalte fehlt das Recht, nichtöffentliche Sitzungen zu sehen."
KEIN_GEGENSTAND: Final = "Berichtigungen gibt es nur für genehmigte Niederschriften und ihre Teile."
BERICHTIGUNG_UNBEKANNT: Final = "Die Berichtigung ist nicht bekannt."
VIER_AUGEN: Final = "vier-augen-prinzip"
#: Art der Ablehnung, wenn der Gegenstand einer Berichtigung fehlt (die Oberfläche führt dann zur Niederschrift)
OHNE_GEGENSTAND: Final = "kein-gegenstand"

#: Felder der Niederschrift an einem TOP: nie Zeiten oder Abstimmungszeitpunkte des Cockpits
ITEM_FIELDS: Final = (
    "protocol_note",
    "resolution_text",
    "vote_result",
    *voting_service.COUNT_FIELDS,
    "protocol_note_encrypted",
    "updated_at",
)
#: Neue Werte einer Berichtigung (Vertrag -> Feld in ``protocol_correction_service``)
BERICHTIGUNGSFELDER: Final = {
    "vote_result": "vote_result",
    "votes_yes": "votes_yes",
    "votes_no": "votes_no",
    "votes_abstain": "votes_abstain",
    "resolution_text": "resolution_text",
    "protocol_note": "protocol_note",
    "resolution_text_np": "resolution_text_encrypted",
    "protocol_note_np": "protocol_note_encrypted",
    "content": "content",
    "chair_name": "chair_name",
    "recorder_name": "recorder_name",
    "content_np": "content_encrypted",
}


def _sitzung(kontext: Kontext) -> SessionMeeting:
    """Sitzung des Mandanten, die die Person sehen darf; sonst 404."""
    sichtbar = SessionMeeting.objects.all().visible_to(kontext.rechte).select_related("organization", "tenant")
    sitzung: SessionMeeting = kontext.hole(sichtbar, kontext.inhalt["meeting"], meldung=SITZUNG_UNBEKANNT)
    return sitzung


def _niederschrift(sitzung: SessionMeeting) -> SessionProtocol:
    protokoll = SessionProtocol.objects.select_related("meeting__tenant").filter(meeting=sitzung).first()
    if protokoll is None:
        raise CommandError.of(409, "keine-niederschrift", KEINE_NIEDERSCHRIFT)
    return protokoll


# =============================================================================
# Anlegen und bearbeiten
# =============================================================================


@befehl(ANLEGEN, recht=ANLEGEN_RECHT, im_bereich=True)
def anlegen(kontext: Kontext) -> HandlerResult:
    """Niederschrift anlegen; eine vorhandene bleibt unverändert."""
    protokoll, neu = protocol_service.get_or_create_protocol(_sitzung(kontext), created_by=kontext.session_user)
    return kontext.quittung(protokoll, angelegt=neu)


@befehl(BEARBEITEN, recht=BEARBEITEN_RECHT, im_bereich=True)
def bearbeiten(kontext: Kontext) -> HandlerResult:
    """
    Allgemeiner Teil, Unterschriften und TOPs in einer Transaktion unter der Sperre von Sitzung und Niederschrift.

    Wie Cockpit und Arbeitsschritte: Der Status wird unter der Sperre geprüft, gespeichert werden nur die Inhaltsfelder.
    Eine gleichzeitige Genehmigung oder Veröffentlichung sieht entweder diese Bearbeitung oder weist sie ab, ihr Stand
    wird nie überschrieben. Die TOPs lädt der Befehl erst unter der Sperre (Issue #140).
    """
    inhalt = kontext.inhalt
    sitzung = _sitzung(kontext)
    # Nichtöffentliche Teile nur, wer sie an dieser Sitzung sehen darf (zentrale Prüfung, #773)
    zugriff = als_zugriff(kontext.rechte)
    if not zugriff.sieht_noe_niederschrift(sitzung):
        # Vertraulicher TOP: Den nichtöffentlichen Protokolltext schreibt, wer im benannten Kreis steht (#774)
        benannt = {
            str(top.pk) for top in sitzung.agenda_items.filter(is_confidential=True) if zugriff.sieht_noe_top(top)
        }
        texte = (_kennung(top["agenda_item"]) for top in inhalt.get("items", ()) if "protocol_note_np" in top)
        if "content_np" in inhalt or any(kennung not in benannt for kennung in texte):
            raise CommandError.of(403, "keine-berechtigung", NOE_OHNE_RECHT)
    protokoll = _niederschrift(sitzung)
    meldungen: list[dict[str, str]] = []
    # Drehscheibe (Issue #535): Ergebnisse, Summen und Beschlusstexte der TOPs
    with hub_events.track(kontext.tenant) as tracked:
        protocol_service.lock_protocol(protokoll)
        if protokoll.status not in ("draft", "review"):
            raise CommandError.of(409, "niederschrift-genehmigt", NICHT_BEARBEITBAR)
        felder = []
        for feld in ("content", "chair_name", "recorder_name"):
            if feld in inhalt:
                setattr(protokoll, feld, inhalt[feld])
                felder.append(feld)
        if "content_np" in inhalt:
            cast(Any, protokoll).set_content_encrypted(inhalt["content_np"])
            felder.append("content_encrypted")
        if felder:
            protokoll.save(update_fields=[*felder, "updated_at"])
        tracked.agenda(sitzung)
        gespeichert = _tops_speichern(
            sitzung, inhalt.get("items", ()), zugriff=zugriff, meldungen=meldungen, von=kontext.session_user
        )
    # TOPs, die es in der Sitzung nicht (mehr) gibt oder die die Person nicht sehen darf: die übrigen Änderungen gelten,
    # die Quittung nennt sie (ohne zu unterscheiden, warum)
    nicht_gespeichert = sorted({_kennung(top["agenda_item"]) for top in inhalt.get("items", ())} - gespeichert)
    return kontext.quittung(protokoll, meldungen=meldungen, nicht_gespeichert=nicht_gespeichert)


def _kennung(wert: Any) -> str:
    """Kennung in der Schreibweise der Datenbank (der Vertrag lässt auch Großbuchstaben zu)."""
    return str(uuid.UUID(str(wert)))


def _tops_speichern(
    sitzung: SessionMeeting, eintraege: Any, *, zugriff: Zugriff, meldungen: list[dict[str, str]], von: Any
) -> set[str]:
    """Protokolltexte und Beschlussergebnisse je TOP (unter der Sperre der Sitzung); Ergebnis: gespeicherte TOPs."""
    je_top = {_kennung(eintrag["agenda_item"]): eintrag for eintrag in eintraege}
    if not je_top:
        return set()
    items = [
        item
        for item in sitzung.agenda_items.select_related("meeting", "parent").filter(pk__in=list(je_top))
        if item.is_public or zugriff.sieht_noe_top(item)
    ]
    # Stimmrecht (Issue #318): Stimmenzahlen gegen die stimmberechtigten Anwesenden prüfen
    assessed = voting_service.eligibility(sitzung)
    for item in items:
        werte = je_top[str(item.pk)]
        stored = {field: getattr(item, field) for field in ("vote_result", *voting_service.COUNT_FIELDS)}
        if "protocol_note" in werte:
            item.protocol_note = werte["protocol_note"]
        if "resolution_text" in werte:
            item.resolution_text = werte["resolution_text"]
        # In dieser Sitzung unzulässige geheime Wahl bzw. Abstimmung (Issue #754): Texte ja, Ergebnis nur „Vertagt“
        sperre = participation_service.remote_vote_rule(sitzung, item, attendances=assessed.attendances)
        gesperrt = sperre is not None and sperre.barred
        vote = werte.get("vote_result", item.vote_result)
        if sperre is not None and gesperrt and vote not in (item.vote_result, "pending", "deferred"):
            meldungen.append(_fehler(f"TOP {item.number}: {sperre.message}"))
        else:
            item.vote_result = vote
        counts = {field: getattr(item, field) for field in voting_service.COUNT_FIELDS}
        # Offene und namentliche Abstimmung: Die Summen ergeben sich aus den Einzelstimmen und ändern sich nur über die
        # Abstimmungserfassung, sonst widersprächen Summen und namentliche Stimmen einander
        if item.voting_method not in voting_service.INDIVIDUAL_METHODS:
            for field in voting_service.COUNT_FIELDS:
                if field in werte:
                    counts[field] = int(werte[field])
        # Keine Stimmenzahlen für einen gesperrten Vorgang
        if not gesperrt and any(counts[field] != getattr(item, field) for field in voting_service.COUNT_FIELDS):
            # Abgeschlossene Abstimmung im Sitzungscockpit: Störungen zu ihrem Zeitpunkt (Issue #1045); nur dann eine
            # eigene Prüfung je TOP, sonst gilt die gemeinsame
            moment = participation_service.vote_time(item)
            check = voting_service.check_counts(
                item,
                counts["votes_yes"],
                counts["votes_no"],
                counts["votes_abstain"],
                assessed=assessed if moment is None else voting_service.eligibility(sitzung, at=moment),
            )
            if check.exceeded:
                meldungen.append(_fehler(check.message) if check.hard else _hinweis(check.message))
            if not check.hard:
                for field, value in counts.items():
                    setattr(item, field, value)
        _ergebnisregel(item, stored, meldungen)
        if "protocol_note_np" in werte and zugriff.sieht_noe_top(item):
            cast(Any, item).set_protocol_note_encrypted(werte["protocol_note_np"])
        item.save(update_fields=ITEM_FIELDS)
        if item.vote_result != stored["vote_result"]:
            # Ablage (Issue #154): wie bei der Abstimmung, mit dem Ergebnis nach der Ergebnisregel
            uebergabe.beschlossen(item, von=von)
    return {str(item.pk) for item in items}


def _ergebnisregel(item: Any, stored: Mapping[str, Any], meldungen: list[dict[str, str]]) -> None:
    """
    Ergebnisregel des Landesprofils (Issue #757, z. B. Stimmengleichheit = abgelehnt): Ein hier geändertes Ergebnis bzw.
    geänderte Stimmenzahlen, die der Regel widersprechen, nicht übernehmen (die Texte schon). Ein schon so
    gespeicherter Stand (aus der Zeit vor der Regel) bleibt und erhält nur einen Hinweis.
    """
    problem = voting_service.result_rule_problem(item)
    if not problem:
        return
    if all(getattr(item, field) == value for field, value in stored.items()):
        meldungen.append(_hinweis(f"TOP {item.number}: {problem}"))
        return
    for field, value in stored.items():
        setattr(item, field, value)
    meldungen.append(_fehler(f"TOP {item.number}: {problem} Ergebnis und Stimmenzahlen wurden nicht übernommen."))


def _fehler(text: str) -> dict[str, str]:
    return {"stufe": "fehler", "text": text}


def _hinweis(text: str) -> dict[str, str]:
    return {"stufe": "hinweis", "text": text}


# =============================================================================
# Arbeitsschritte
# =============================================================================


def _schritt(kontext: Kontext, action: str, daten: Mapping[str, Any]) -> HandlerResult:
    """Arbeitsschritt über ``protocol_service.perform_step``: Status, Vier-Augen-Prinzip und Vertretung."""
    sitzung = _sitzung(kontext)
    protokoll = _niederschrift(sitzung)
    try:
        schritt = protocol_service.perform_step(
            protokoll, action, user=kontext.session_user, data=daten, permissions=kontext.rechte
        )
    except protocol_service.WorkflowError as exc:
        raise CommandError.of(409, "schritt-nicht-moeglich", exc.user_message) from None
    genehmigt = (action == "approve" and schritt.status == "approved") or (
        # Ohne Genehmigungsschritt (Issue #318) gibt die erste Veröffentlichung aus der Prüfung frei; eine spätere
        # Veröffentlichung (nach dem Zurücknehmen) beginnt bei „genehmigt“ und schließt nichts neu ab
        # (Ausgangsstand unter der Sperre des Schritts gelesen, auch bei gleichzeitigen Befehlen)
        action == "publish" and schritt.vorher == "review" and schritt.status == "published"
    )
    if genehmigt:
        # Ablage (Issue #154): Niederschrift, Beschlussauszüge und Sitzungsunterlagen an das DMS, wenn so eingestellt
        uebergabe.niederschrift_genehmigt(protokoll, von=kontext.session_user)
    return kontext.quittung(
        protokoll,
        status=schritt.status,
        vertreten=str(schritt.vertreten.pk) if schritt.vertreten else None,
        oeffentliche_fassung=schritt.oeffentliche_fassung,
    )


@befehl(ZUR_PRUEFUNG, recht=BEARBEITEN_RECHT, im_bereich=True)
def zur_pruefung(kontext: Kontext) -> HandlerResult:
    """Entwurf zur Prüfung geben."""
    return _schritt(kontext, "submit", {})


@befehl(ZURUECKWEISEN, recht=GENEHMIGEN_RECHT, im_bereich=True)
def zurueckweisen(kontext: Kontext) -> HandlerResult:
    """Prüfung zurück in den Entwurf, mit Anmerkung im Prüfprotokoll."""
    return _schritt(kontext, "reject", {"comment": kontext.inhalt.get("comment", "")})


@befehl(GENEHMIGEN, recht=GENEHMIGEN_RECHT, im_bereich=True)
def genehmigen(kontext: Kontext) -> HandlerResult:
    """Niederschrift genehmigen, mit Genehmigungsvermerk und TOP bzw. Folgesitzung."""
    daten = {name: kontext.inhalt.get(name, "") for name in ("approval_item", "approval_meeting", "approval_note")}
    return _schritt(kontext, "approve", daten)


@befehl(VEROEFFENTLICHEN, recht="niederschrift.veroeffentlichen", im_bereich=True)
def veroeffentlichen(kontext: Kontext) -> HandlerResult:
    """Öffentliche Fassung über OParl und Bürgerportal veröffentlichen."""
    return _schritt(kontext, "publish", {})


@befehl(ZURUECKNEHMEN, recht="niederschrift.veroeffentlichen", im_bereich=True)
def zuruecknehmen(kontext: Kontext) -> HandlerResult:
    """Veröffentlichung zurücknehmen; die Niederschrift bleibt genehmigt."""
    return _schritt(kontext, "unpublish", {})


# =============================================================================
# Berichtigung
# =============================================================================


@befehl(BERICHTIGEN, recht="niederschrift.berichtigen", im_bereich=True)
def berichtigen(kontext: Kontext) -> HandlerResult:
    """Berichtigung beantragen; ohne Vier-Augen-Prinzip sofort wirksam."""
    inhalt = kontext.inhalt
    sitzung = _sitzung(kontext)
    zugriff = als_zugriff(kontext.rechte)
    noe = zugriff.sieht_noe_niederschrift(sitzung)
    protokoll = SessionProtocol.objects.select_related("meeting__tenant").filter(meeting=sitzung).first()
    ziel = inhalt["target"]
    item = None
    if protokoll is not None and protokoll.is_locked and ziel == SessionProtocolCorrection.TARGET_ITEM:
        tops = sitzung.agenda_items.select_related("meeting", "parent")
        item = tops.filter(pk=inhalt["agenda_item"]).first() if inhalt.get("agenda_item") else None
        if item is not None:
            noe = zugriff.sieht_noe_top(item)
            item = item if item.is_public or noe else None
    if (
        protokoll is None
        or not protokoll.is_locked
        or (ziel == SessionProtocolCorrection.TARGET_ITEM and item is None)
        or (ziel == SessionProtocolCorrection.TARGET_GENERAL_NP and not noe)
    ):
        raise CommandError.of(409, OHNE_GEGENSTAND, KEIN_GEGENSTAND)
    daten = {
        BERICHTIGUNGSFELDER[feld]: wert
        for feld, wert in inhalt.get("values", {}).items()
        if feld in BERICHTIGUNGSFELDER
    }
    for stimme in inhalt.get("votes", ()):
        daten[f"{protocol_correction_service.VOTE_PREFIX}{stimme['person']}"] = stimme["vote"]
    try:
        ausgang = protocol_correction_service.propose(
            protokoll,
            target=ziel,
            item=item,
            data=daten,
            reason=str(inhalt.get("reason", "")),
            user=kontext.session_user,
            can_view_np=noe,
        )
    except protocol_correction_service.CorrectionError as exc:
        raise CommandError.rule(exc.user_message) from None
    except four_eyes_service.ApprovalError as exc:
        raise CommandError.of(403, VIER_AUGEN, exc.user_message) from None
    return kontext.quittung(ausgang.correction, wirksam=ausgang.applied, hinweise=list(ausgang.warnings))


def _berichtigung(kontext: Kontext) -> SessionProtocolCorrection:
    """
    Berichtigung der Sitzung, gesperrt bis zum Ende des Befehls; sonst 404.

    Die Sperre ordnet Bestätigen und Ablehnen derselben Berichtigung nacheinander: Die zweite Entscheidung sieht den
    neuen Status und wird abgelehnt. Ohne NÖ-Sichtrecht nur Berichtigungen, die auch heute zum öffentlichen Teil
    gehören (``protocol_correction_service.currently_public``, wie in der Liste der Niederschrift).
    """
    sitzung = _sitzung(kontext)
    berichtigungen = SessionProtocolCorrection.objects.select_related(
        "protocol__meeting__tenant", "agenda_item__parent"
    )
    berichtigung: SessionProtocolCorrection = kontext.hole(
        berichtigungen,
        kontext.inhalt["correction"],
        meldung=BERICHTIGUNG_UNBEKANNT,
        sperren=True,
        protocol__meeting=sitzung,
    )
    if not protocol_correction_service.visible_to(berichtigung, berichtigung.protocol, als_zugriff(kontext.rechte)):
        raise CommandError.of(404, "nicht-gefunden", BERICHTIGUNG_UNBEKANNT)
    return berichtigung


@befehl(BERICHTIGUNG_BESTAETIGEN, recht="niederschrift.berichtigen", im_bereich=True)
def berichtigung_bestaetigen(kontext: Kontext) -> HandlerResult:
    """Beantragte Berichtigung bestätigen und wirksam werden lassen (Vier-Augen-Prinzip)."""
    berichtigung = _berichtigung(kontext)
    try:
        protocol_correction_service.confirm(berichtigung, user=kontext.session_user)
    except protocol_correction_service.CorrectionError as exc:
        raise CommandError.of(409, "berichtigung-nicht-moeglich", exc.user_message) from None
    except four_eyes_service.ApprovalError as exc:
        raise CommandError.of(403, VIER_AUGEN, exc.user_message) from None
    except protocol_lock.ProtocolLockedError as exc:
        raise CommandError.of(409, "niederschrift-genehmigt", exc.user_message) from None
    return kontext.quittung(berichtigung, status=berichtigung.status)


@befehl(BERICHTIGUNG_ABLEHNEN, recht="niederschrift.berichtigen", im_bereich=True)
def berichtigung_ablehnen(kontext: Kontext) -> HandlerResult:
    """Beantragte Berichtigung ablehnen, auch durch die antragstellende Person (Rückzug)."""
    berichtigung = _berichtigung(kontext)
    try:
        protocol_correction_service.reject(
            berichtigung, user=kontext.session_user, note=str(kontext.inhalt.get("note", ""))
        )
    except protocol_correction_service.CorrectionError as exc:
        raise CommandError.of(409, "berichtigung-nicht-moeglich", exc.user_message) from None
    except four_eyes_service.ApprovalError as exc:
        raise CommandError.of(403, VIER_AUGEN, exc.user_message) from None
    return kontext.quittung(berichtigung, status=berichtigung.status)
