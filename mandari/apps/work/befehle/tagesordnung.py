# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Tagesordnung einer Fraktionssitzung als Befehle (Issue #1590, Befehlsschicht #1588).

Die Views (``apps/work/faction/views/actions.py`` und ``panel.py``) lesen nur das Formular; Rechte, Regeln der Art der
Sitzung (Issue #1240) und der Sichtschutz für Nichtöffentliches (Issue #64) liegen hier, das Schreiben bei den
bestehenden Diensten (``agenda``, ``deletion``, ``ratssitzung``, ``AgendaProposalService``, ``record_decision``).
Nichtöffentliche TOPs sind für Nicht-Vereidigte gesperrt (403, wie bisher in der Oberfläche).

- **TOPs:** ``work.factionagendaitem.create`` (wer die Tagesordnung verwaltet oder TOPs eintragen darf), ``.update``,
  ``.delete`` und ``.move`` (wer die Tagesordnung verwaltet), ``work.factionmeeting.import_ris_items`` (Vorlagen
  und Punkte von Ratssitzungen in die Tagesordnung importieren, auf Wunsch mit Änderungsantrag).
- **Vorschläge:** ``.propose`` (Recht „vorschlagen“ oder „direkt erstellen“, vor Sitzungsbeginn), ``.accept`` und
  ``.reject`` (Recht „Tagesordnungspunkte genehmigen“); mehrere auf einmal ``work.factionmeeting.accept_proposals`` und
  ``.reject_proposals`` (Issue #1826, Vorlagen aus dem RIS).
- **Am TOP** (wer Sitzung und Tagesordnung jetzt bearbeiten darf): ``.link_motion``, ``.unlink_motion``,
  ``.link_paper``, ``.unlink_paper``, ``.add_link``, ``.remove_link``, ``.create_task``,
  ``work.factionagendaitemattachment.create`` und ``.delete``. Anhängen (Datei, RIS-Vorlage, Dokument) darf in der
  laufenden Sitzung auch die Schriftführung (Tischvorlage, Sitzungsansicht Issue #874).
- **Abstimmung** (wer protokollieren darf): ``.record_decision`` und ``.clear_decision``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final, cast

from hub.commands import CommandError, HandlerResult

from . import Kontext, befehl
from .fraktionssitzungen import ANSEHEN, sitzung, verwehrt

ANLEGEN: Final = "work.factionagendaitem.create"
AENDERN: Final = "work.factionagendaitem.update"
LOESCHEN: Final = "work.factionagendaitem.delete"
VERSCHIEBEN: Final = "work.factionagendaitem.move"
RIS_UEBERNEHMEN: Final = "work.factionmeeting.import_ris_items"
VORSCHLAGEN: Final = "work.factionagendaitem.propose"
ANNEHMEN: Final = "work.factionagendaitem.accept"
ABLEHNEN: Final = "work.factionagendaitem.reject"
MEHRERE_ANNEHMEN: Final = "work.factionmeeting.accept_proposals"
MEHRERE_ABLEHNEN: Final = "work.factionmeeting.reject_proposals"
ANTRAG_VERKNUEPFEN: Final = "work.factionagendaitem.link_motion"
ANTRAG_LOESEN: Final = "work.factionagendaitem.unlink_motion"
VORLAGE_VERKNUEPFEN: Final = "work.factionagendaitem.link_paper"
VORLAGE_LOESEN: Final = "work.factionagendaitem.unlink_paper"
LINK_HINZUFUEGEN: Final = "work.factionagendaitem.add_link"
LINK_ENTFERNEN: Final = "work.factionagendaitem.remove_link"
AUFGABE_ANLEGEN: Final = "work.factionagendaitem.create_task"
ANHANG_HOCHLADEN: Final = "work.factionagendaitemattachment.create"
ANHANG_LOESCHEN: Final = "work.factionagendaitemattachment.delete"
ABSTIMMUNG_ERFASSEN: Final = "work.factionagendaitem.record_decision"
ABSTIMMUNG_ENTFERNEN: Final = "work.factionagendaitem.clear_decision"

TOP_UNBEKANNT: Final = "Der TOP ist nicht bekannt."
GESPERRT: Final = "Gesperrte Information"
TITEL_FEHLT: Final = "Titel ist erforderlich."
TEIL_UNBEKANNT: Final = "Unbekannter Teil der Tagesordnung."
KEIN_TOP_DARUEBER: Final = "Über diesem TOP steht keiner, unter den er rücken könnte."
VORSCHLAEGE_ZU: Final = "Für diese Sitzung können keine TOPs mehr vorgeschlagen werden."
NOE_NUR_VEREIDIGTE: Final = "Nicht-öffentliche TOPs können nur vereidigte Mitglieder vorschlagen."
VORSCHLAG_TITEL: Final = "Bitte einen Titel angeben."
VORSCHLAG_UNBEKANNT: Final = "Der Vorschlag ist nicht bekannt."
VORSCHLAEGE_ENTSCHIEDEN: Final = "Über diese Vorschläge ist schon entschieden."
ANTRAG_UNBEKANNT: Final = "Das Dokument ist nicht bekannt."
LINK_FEHLT: Final = "Label und URL sind erforderlich."
LINK_UNGUELTIG: Final = "Bitte eine Adresse mit http:// oder https:// angeben."
ANHANG_UNBEKANNT: Final = "Der Anhang ist nicht bekannt."
DATEI_FEHLT: Final = "Die Datei fehlt."
#: Höchstgröße einer Anlage am TOP
ANHANG_MAX_BYTES: Final = 20 * 1024 * 1024


# =============================================================================
# Hilfen
# =============================================================================


def top(kontext: Kontext, meeting: Any = None, *, feld: str = "item", sperren: bool = False, **filter: Any) -> Any:
    """
    TOP einer Sitzung der Organisation, die das Mitglied sehen darf, sonst 404; nichtöffentliche TOPs nur für
    Vereidigte (sonst 403). Ohne ``meeting`` die Sitzung des TOPs.
    """
    from apps.work.faction.models import FactionAgendaItem
    from apps.work.faction.sitzungsarten import darf_sehen
    from apps.work.faction.visibility import can_view_item

    bezug = {"meeting": meeting} if meeting is not None else {"meeting__organization": kontext.organization}
    # Nennt der Befehl die Sitzung (Seite der Sitzung), gehört der TOP zu genau ihr
    if meeting is None and kontext.inhalt.get("meeting"):
        bezug["meeting_id"] = kontext.inhalt["meeting"]
    item = kontext.hole(
        FactionAgendaItem.objects.select_related("meeting", "meeting__meeting_type", "parent").filter(**filter),
        kontext.inhalt[feld],
        meldung=TOP_UNBEKANNT,
        sperren=sperren,
        **bezug,
    )
    if meeting is None and not darf_sehen(kontext.membership, item.meeting):
        raise CommandError.of(404, "nicht-gefunden", TOP_UNBEKANNT)
    if not can_view_item(item, kontext.membership):
        raise verwehrt(GESPERRT)
    return item


def _verwaltet(kontext: Kontext, meeting: Any) -> None:
    """Wer die Tagesordnung verwaltet (Ersteller:in oder „vollständig verwalten“, nie nach genehmigtem Protokoll)."""
    from apps.work.faction import agenda

    if not agenda.manages(meeting, kontext.membership):
        raise verwehrt()


def _bearbeitbar(kontext: Kontext, meeting: Any) -> None:
    """Wer Sitzung und Tagesordnung jetzt bearbeiten darf (verwaltet und die Sitzung ist offen)."""
    from apps.work.faction import agenda

    if not agenda.editable_by(meeting, kontext.membership):
        raise verwehrt()


def _anhaengen(kontext: Kontext, meeting: Any) -> None:
    """
    Unterlagen am TOP anhängen (Datei, RIS-Vorlage, Dokument): wer Sitzung und Tagesordnung jetzt bearbeiten darf, in
    der laufenden Sitzung auch die Schriftführung (Tischvorlage, ``sitzung.darf_unterlagen_anhaengen``). Nie nach
    genehmigtem Protokoll (Issue #63).
    """
    from apps.work.faction import agenda
    from apps.work.faction import sitzung as live

    if agenda.editable_by(meeting, kontext.membership):
        return
    schriftfuehrung = meeting.status == "ongoing" and live.ist_schriftfuehrung(kontext.membership, meeting)
    if not schriftfuehrung or meeting.protocol_approved:
        raise verwehrt()


def darf_protokollieren(kontext: Kontext, meeting: Any) -> bool:
    """
    Protokolleinträge und Abstimmungen erfassen, solange das Protokoll nicht genehmigt ist: Ersteller:in, „vollständig
    verwalten“, „Protokolle erstellen“ oder „bearbeiten“, in laufenden und beendeten Sitzungen auch die Schriftführung
    (Sitzungsansicht, ``sitzung.darf_protokollieren``).
    """
    from apps.work.faction import sitzung as live

    if meeting.protocol_approved:
        return False
    return bool(
        meeting.created_by_id == kontext.membership.pk
        or kontext.darf("faction.manage")
        or kontext.darf("protocols.create")
        or kontext.darf("protocols.edit")
        or live.darf_protokollieren(kontext.membership, meeting)
    )


def _noe_erlaubt(kontext: Kontext, meeting: Any, teil: str) -> None:
    """Nichtöffentlich nur für Vereidigte (Issue #64) und nur, wenn die Art der Sitzung einen NÖ-Teil hat (Issue #1240)."""
    from apps.work.faction.regeln import NOE_AUS
    from apps.work.faction.visibility import can_view_internal

    if teil != "internal":
        return
    if not can_view_internal(kontext.membership):
        raise verwehrt(GESPERRT)
    if not meeting.nichtoeffentlich_erlaubt:
        raise CommandError.rule(NOE_AUS, "visibility")


def _beschreibung(kontext: Kontext, bisher: str = "", *, vorschlag: bool = False) -> str:
    """Beschreibung ohne Leerraum am Rand; länger als erlaubt nur, wenn sie unverändert bleibt."""
    from apps.work.faction import agenda

    roh = str(kontext.inhalt.get("description", ""))
    zu_lang = agenda.beschreibung_zu_lang(roh, bisher=bisher, vorschlag=vorschlag)
    if zu_lang:
        raise CommandError.rule(zu_lang, "description")
    return roh.strip()


def _beschreibung_setzen(item: Any, text: str) -> None:
    if text:
        item.set_description_encrypted(text)
    else:
        item.description_encrypted = None


# =============================================================================
# TOPs
# =============================================================================


@befehl(ANLEGEN, recht=ANSEHEN)
def anlegen(kontext: Kontext) -> HandlerResult:
    """
    TOP eintragen: wer die Tagesordnung verwaltet, oder mit „Tagesordnungspunkte direkt erstellen“, solange die Sitzung
    offen und ihr Protokoll nicht genehmigt ist (Issue #872). Unter einem nichtöffentlichen TOP ist jeder Unterpunkt
    nichtöffentlich. Nummer und Reihenfolge wie in der laufenden Sitzung (Issue #1166).
    """
    from apps.work.faction import agenda

    meeting = sitzung(kontext)
    if not (
        agenda.manages(meeting, kontext.membership)
        or (kontext.darf("agenda.create") and agenda.open_for_members(meeting))
    ):
        raise verwehrt()
    teil = kontext.inhalt.get("visibility", "public")
    parent = top(kontext, meeting, feld="parent") if kontext.inhalt.get("parent") else None
    if parent is not None and parent.visibility == "internal":
        teil = "internal"
    _noe_erlaubt(kontext, meeting, teil)
    titel = str(kontext.inhalt.get("title", "")).strip()
    if not titel:
        raise CommandError.rule(TITEL_FEHLT, "title")
    item = agenda.add_item(meeting, title=titel, visibility=teil, parent=parent, description=_beschreibung(kontext))
    return kontext.quittung(item, number=item.number)


@befehl(AENDERN, recht=ANSEHEN)
def aendern(kontext: Kontext) -> HandlerResult:
    """
    Titel, Beschreibung und Teil der Tagesordnung ändern; nur die genannten Felder ändern sich. Wer die Tagesordnung
    verwaltet. In den nichtöffentlichen Teil nur Vereidigte; Nummern beider Teile wie beim Ziehen (Issue #1160).
    """
    from apps.work.faction import agenda
    from apps.work.faction.regeln import NOE_AUS, NichtOeffentlichAusError

    item = top(kontext, sperren=True)
    meeting = item.meeting
    _verwaltet(kontext, meeting)
    felder = ["updated_at"]
    if "title" in kontext.inhalt:
        titel = str(kontext.inhalt["title"]).strip()
        if not titel:
            raise CommandError.rule(TITEL_FEHLT, "title")
        item.title = titel
        felder.append("title")
    if "description" in kontext.inhalt:
        _beschreibung_setzen(item, _beschreibung(kontext, bisher=item.get_description_decrypted() or ""))
        felder.append("description_encrypted")
    teil = kontext.inhalt.get("visibility")
    if teil:
        if teil == "internal" and item.visibility != "internal":
            _noe_erlaubt(kontext, meeting, teil)
        # Vor dem Speichern: Ein neuer Titel stünde im Änderungsverlauf sonst noch als öffentlich
        try:
            agenda.move_to_part(meeting, item, teil)
        except NichtOeffentlichAusError:
            raise CommandError.rule(NOE_AUS, "visibility") from None
    item.save(update_fields=felder)
    return kontext.quittung(item, number=item.number)


@befehl(LOESCHEN, recht=ANSEHEN)
def loeschen(kontext: Kontext) -> HandlerResult:
    """
    TOP löschen (nicht den Genehmigungs-TOP); verschwinden Inhalte mit, nur mit Nummer oder Titel als Eingabe
    (Issue #897). Nie, wenn dabei Unterpunkte verschwänden, die das Mitglied nicht sehen darf.
    """
    from apps.work.faction import agenda, deletion

    meeting = sitzung(kontext, sperren=True)
    _verwaltet(kontext, meeting)
    item = deletion.deletable_item(meeting, kontext.inhalt["item"])
    if item is None:
        return kontext.quittung(meeting)
    top(kontext, meeting)
    if deletion.has_hidden_subitems(item, kontext.membership):
        raise verwehrt(deletion.HIDDEN_SUBITEMS)
    try:
        deletion.delete_agenda_item(item, str(kontext.inhalt.get("confirmation", "")), kontext.membership)
    except deletion.DeletionNotAllowedError:
        raise verwehrt(deletion.HIDDEN_SUBITEMS) from None
    except deletion.DeletionNotConfirmedError:
        raise CommandError.rule(deletion.NOT_CONFIRMED_ITEM, "confirmation") from None
    except deletion.DeletionBlockedError:
        raise CommandError.of(409, "loeschen-gesperrt", deletion.BLOCKED) from None
    agenda.renumber(meeting, item.visibility)
    return kontext.quittung(item)


@befehl(VERSCHIEBEN, recht=ANSEHEN)
def verschieben(kontext: Kontext) -> HandlerResult:
    """
    TOP verschieben: ``to`` an die Stelle ``position`` (ab 0) auf der obersten Ebene oder mit ``parent`` als Unterpunkt
    (Issue #1285), auch in den anderen Teil (``part``, Issue #1160); ``up``/``down`` unter den Geschwistern; ``in`` rückt
    unter den TOP darüber ein, ``out`` macht einen Unterpunkt zum eigenen TOP direkt hinter seinem bisherigen. Ohne
    gültige Stelle bleibt alles, wie es ist.
    """
    from apps.work.faction import agenda
    from apps.work.faction.regeln import NOE_AUS, NichtOeffentlichAusError
    from apps.work.faction.visibility import can_view_item

    meeting = sitzung(kontext)
    _verwaltet(kontext, meeting)
    item = top(kontext, meeting, is_approval_item=False, proposal_status="active")

    def sichtbar(eintrag: Any) -> bool:
        return bool(can_view_item(eintrag, kontext.membership))

    try:
        _verschieben(kontext, meeting, item, sichtbar)
    except agenda.VerschiebenError as exc:
        raise CommandError.rule(str(exc), "direction") from None
    except NichtOeffentlichAusError:
        raise CommandError.rule(NOE_AUS, "part") from None
    return kontext.quittung(item)


def _verschieben(kontext: Kontext, meeting: Any, item: Any, sichtbar: Callable[[Any], bool]) -> None:
    from apps.work.faction import agenda
    from apps.work.faction.visibility import can_view_internal, can_view_item, is_item_internal

    richtung = kontext.inhalt["direction"]
    if richtung == "to":
        parent = None
        if kontext.inhalt.get("parent"):
            parent = meeting.agenda_items.filter(pk=kontext.inhalt["parent"], proposal_status="active").first()
            if parent is None or not can_view_item(parent, kontext.membership):
                raise verwehrt()
        # Wirksamer Teil: Unterpunkte eines NÖ-TOPs sind nichtöffentlich, auch wenn sie öffentlich gespeichert sind
        aktuell = "internal" if is_item_internal(item) else item.visibility
        if parent is not None and parent.visibility == "internal":
            ziel = "internal"
        else:
            ziel = kontext.inhalt.get("part") or aktuell
        if ziel != aktuell:
            if not agenda.open_for_members(meeting) or (
                ziel == "internal" and not can_view_internal(kontext.membership)
            ):
                raise verwehrt()
            if ziel == "internal" and not meeting.nichtoeffentlich_erlaubt:
                from apps.work.faction.regeln import NOE_AUS

                raise CommandError.rule(NOE_AUS, "part")
        if "position" in kontext.inhalt:
            agenda.place_item(
                meeting, item, parent=parent, position=kontext.inhalt["position"], visibility=ziel, visible=sichtbar
            )
    elif richtung in ("up", "down"):
        geschwister = [s for s in agenda.siblings(meeting, item.parent, agenda.part_of(item)) if sichtbar(s)]
        stelle = next((i for i, s in enumerate(geschwister) if s.pk == item.pk), None)
        neu = None if stelle is None else stelle - 1 if richtung == "up" else stelle + 1
        if neu is not None and 0 <= neu < len(geschwister):
            agenda.place_item(meeting, item, parent=item.parent, position=neu, visible=sichtbar)
    elif richtung == "in" and item.parent_id is None:
        geschwister = [s for s in agenda.siblings(meeting, None, item.visibility) if sichtbar(s)]
        stelle = next((i for i, s in enumerate(geschwister) if s.pk == item.pk), 0)
        if stelle == 0:
            raise CommandError.rule(KEIN_TOP_DARUEBER, "direction")
        agenda.place_item(meeting, item, parent=geschwister[stelle - 1], position=None, visible=sichtbar)
    elif richtung == "out" and item.parent is not None:
        # Ein nichtöffentlicher Unterpunkt eines öffentlichen TOPs bleibt nichtöffentlich und geht ans Ende des NÖ-Teils
        eltern = item.parent
        position = None
        if ("internal" if is_item_internal(item) else item.visibility) == eltern.visibility:
            oben = [s for s in agenda.siblings(meeting, None, eltern.visibility) if sichtbar(s)]
            position = next((i + 1 for i, s in enumerate(oben) if s.pk == eltern.pk), None)
        agenda.place_item(meeting, item, parent=None, position=position, visible=sichtbar)


@befehl(RIS_UEBERNEHMEN, recht=ANSEHEN)
def ris_uebernehmen(kontext: Kontext) -> HandlerResult:
    """
    Vorlagen in die Tagesordnung importieren (Issue #1819, vorher Punkte einer Ratssitzung übernehmen, Issue #1071):
    wer die Tagesordnung verwaltet, vor Beginn. Ratspunkte (``items``) und Vorlagen ohne Punkt (``papers``) werden TOPs,
    je Kennung in ``internal`` im nichtöffentlichen Teil; für Kennungen in ``amendments`` entstehen Entwurf und Aufgabe
    „Änderungsantrag zu …“. Schon importierte werden übersprungen; die Quittung nennt die Zahl der neuen TOPs,
    Änderungsanträge und nachträglich verknüpften TOPs.
    """
    from apps.work.faction import agenda, ratssitzung

    meeting = sitzung(kontext)
    if not agenda.manages(meeting, kontext.membership) or meeting.status not in agenda.PROPOSAL_OPEN_STATUSES:
        raise verwehrt()
    inhalt = kontext.inhalt
    try:
        ergebnis = ratssitzung.importieren(
            meeting,
            kontext.membership,
            punkte=list(inhalt.get("items", [])),
            vorlagen=list(inhalt.get("papers", [])),
            intern=list(inhalt.get("internal", [])),
            antraege=list(inhalt.get("amendments", [])),
            parent_id=str(inhalt.get("parent", "")),
            ris_meeting_id=inhalt.get("ris_meeting"),
        )
    except ratssitzung.UebernahmeError as exc:
        raise CommandError.rule(str(exc), "items") from None
    for antrag in ergebnis.antraege:
        kontext.protokoll("create", antrag, beschreibung="Dokument")
    return kontext.quittung(
        meeting,
        angelegt=len(ergebnis.tops),
        antraege=len(ergebnis.antraege),
        verknuepft=ergebnis.verknuepft,
    )


# =============================================================================
# Vorschläge
# =============================================================================


@befehl(VORSCHLAGEN, recht=ANSEHEN)
def vorschlagen(kontext: Kontext) -> HandlerResult:
    """TOP vorschlagen (zur Genehmigung), mit „vorschlagen“ oder „direkt erstellen“ und nur vor Sitzungsbeginn (Issue #872)."""
    from apps.work.faction import agenda
    from apps.work.faction.regeln import NOE_AUS
    from apps.work.faction.services import AgendaProposalService
    from apps.work.faction.visibility import can_view_internal

    if not (kontext.darf("agenda.propose") or kontext.darf("agenda.create")):
        raise verwehrt("Keine Berechtigung zum Einreichen von Vorschlägen.")
    meeting = sitzung(kontext)
    if not agenda.open_for_proposals(meeting):
        raise CommandError.of(409, "vorschlaege-geschlossen", VORSCHLAEGE_ZU)
    teil = kontext.inhalt.get("visibility", "public")
    if teil == "internal" and not can_view_internal(kontext.membership):
        raise verwehrt(NOE_NUR_VEREIDIGTE)
    if teil == "internal" and not meeting.nichtoeffentlich_erlaubt:
        raise CommandError.rule(NOE_AUS, "visibility")
    titel = str(kontext.inhalt.get("title", "")).strip()
    if not titel:
        raise CommandError.rule(VORSCHLAG_TITEL, "title")
    item = AgendaProposalService.create_proposal(
        meeting=meeting,
        title=titel,
        description=_beschreibung(kontext, vorschlag=True),
        proposed_by=kontext.membership,
        visibility=teil,
    )
    return kontext.quittung(item)


@befehl(ANNEHMEN, recht="agenda.approve")
def annehmen(kontext: Kontext) -> HandlerResult:
    """
    Vorschlag in die Tagesordnung aufnehmen, optional mit Nummer; wer aufnimmt, entscheidet über den Teil (Issue #1160),
    in den nichtöffentlichen nur Vereidigte.
    """
    from apps.work.faction.regeln import PROTOKOLL_GENEHMIGT, ProtokollGenehmigtError
    from apps.work.faction.services import AgendaProposalService

    item = top(kontext, sperren=True, proposal_status="proposed")
    teil = kontext.inhalt.get("visibility")
    if teil == "internal" and item.visibility != "internal":
        _noe_erlaubt(kontext, item.meeting, teil)
    nummer = str(kontext.inhalt.get("number", "")).strip()
    try:
        cast(Any, AgendaProposalService).accept_proposal(item, kontext.membership, nummer or None, teil)
    except ProtokollGenehmigtError:
        raise CommandError.rule(PROTOKOLL_GENEHMIGT) from None
    return kontext.quittung(item)


@befehl(ABLEHNEN, recht="agenda.approve")
def ablehnen(kontext: Kontext) -> HandlerResult:
    """Vorschlag ablehnen, optional mit Begründung."""
    from apps.work.faction.services import AgendaProposalService

    item = top(kontext, sperren=True, proposal_status="proposed")
    AgendaProposalService.reject_proposal(item, kontext.membership, str(kontext.inhalt.get("reason", "")).strip())
    return kontext.quittung(item)


def _mehrere(kontext: Kontext, *, accepted: bool) -> HandlerResult:
    """
    Gewählte Vorschläge der Sitzung auf einmal entscheiden. Unbekannte und schon entschiedene bleiben außer Acht (zwei
    Genehmigende zugleich); ist keiner mehr offen, 404. Ein nichtöffentlicher unter ihnen braucht die Vereidigung
    (sonst 403, nichts geschieht).
    """
    from apps.work.faction.models import FactionAgendaItem
    from apps.work.faction.regeln import PROTOKOLL_GENEHMIGT, ProtokollGenehmigtError
    from apps.work.faction.services import AgendaProposalService
    from apps.work.faction.visibility import can_view_item

    meeting = sitzung(kontext)
    gewaehlt = [str(kennung) for kennung in kontext.inhalt["items"]]
    offene = {
        str(item.pk): item
        for item in FactionAgendaItem.objects.filter(meeting=meeting, proposal_status="proposed", pk__in=gewaehlt)
    }
    items = [offene[kennung] for kennung in dict.fromkeys(gewaehlt) if kennung in offene]
    if not items:
        raise CommandError.of(404, "nicht-gefunden", VORSCHLAEGE_ENTSCHIEDEN)
    if any(not can_view_item(item, kontext.membership) for item in items):
        raise verwehrt(GESPERRT)
    try:
        zahl = cast(Any, AgendaProposalService).decide_many(meeting, items, kontext.membership, accepted=accepted)
    except ProtokollGenehmigtError:
        raise CommandError.rule(PROTOKOLL_GENEHMIGT) from None
    return kontext.quittung(meeting, entschieden=zahl)


@befehl(MEHRERE_ANNEHMEN, recht="agenda.approve")
def mehrere_annehmen(kontext: Kontext) -> HandlerResult:
    """Mehrere Vorschläge in die Tagesordnung aufnehmen, jeder in seinen Teil (Issue #1826)."""
    return _mehrere(kontext, accepted=True)


@befehl(MEHRERE_ABLEHNEN, recht="agenda.approve")
def mehrere_ablehnen(kontext: Kontext) -> HandlerResult:
    """Mehrere Vorschläge ablehnen; Vorlagen aus dem RIS schlägt Work danach nicht noch einmal vor (Issue #1826)."""
    return _mehrere(kontext, accepted=False)


# =============================================================================
# Verknüpfungen, Links, Aufgaben und Anlagen am TOP
# =============================================================================


@befehl(ANTRAG_VERKNUEPFEN, recht=ANSEHEN)
def antrag_verknuepfen(kontext: Kontext) -> HandlerResult:
    """Dokument (Antrag) am TOP verknüpfen; nur Dokumente, die das Mitglied selbst sehen darf (sonst 404)."""
    from apps.work.motions.models import Motion

    item = top(kontext)
    _anhaengen(kontext, item.meeting)
    motion = kontext.hole(Motion, kontext.inhalt["motion"], meldung=ANTRAG_UNBEKANNT)
    if not motion.can_access(kontext.membership):
        raise CommandError.of(404, "nicht-gefunden", ANTRAG_UNBEKANNT)
    item.related_motions.add(motion)
    return kontext.quittung(item, motion=str(motion.pk))


@befehl(ANTRAG_LOESEN, recht=ANSEHEN)
def antrag_loesen(kontext: Kontext) -> HandlerResult:
    """Verknüpfung mit einem Dokument lösen."""
    item = top(kontext)
    _bearbeitbar(kontext, item.meeting)
    item.related_motions.remove(kontext.inhalt["motion"])
    return kontext.quittung(item)


@befehl(VORLAGE_VERKNUEPFEN, recht=ANSEHEN)
def vorlage_verknuepfen(kontext: Kontext) -> HandlerResult:
    """
    RIS-Vorlage der Körperschaften der Organisation am TOP verknüpfen; unbekannte Vorlagen ändern nichts. Die Quittung
    nennt die verknüpfte Vorlage (``paper``), sonst keine.
    """
    from hub.ris import selectors as ris

    item = top(kontext)
    _anhaengen(kontext, item.meeting)
    bodies = kontext.organization.get_all_bodies()
    paper = ris.paper(bodies, kontext.inhalt["paper"]) if bodies.exists() else None
    if paper:
        item.related_papers.add(paper)
        return kontext.quittung(item, paper=str(paper.pk))
    return kontext.quittung(item)


@befehl(VORLAGE_LOESEN, recht=ANSEHEN)
def vorlage_loesen(kontext: Kontext) -> HandlerResult:
    """Verknüpfung mit einer RIS-Vorlage lösen."""
    item = top(kontext)
    _bearbeitbar(kontext, item.meeting)
    item.related_papers.remove(kontext.inhalt["paper"])
    return kontext.quittung(item)


@befehl(LINK_HINZUFUEGEN, recht=ANSEHEN)
def link_hinzufuegen(kontext: Kontext) -> HandlerResult:
    """Verweis (Bezeichnung und http(s)-Adresse) am TOP ergänzen."""
    from apps.work.faction import services as faction_services

    item = top(kontext, sperren=True)
    _bearbeitbar(kontext, item.meeting)
    label = str(kontext.inhalt.get("label", "")).strip()
    url = str(kontext.inhalt.get("url", "")).strip()
    if not label or not url:
        raise CommandError.rule(LINK_FEHLT, "url")
    if not faction_services.safe_link_url(url):
        raise CommandError.rule(LINK_UNGUELTIG, "url")
    item.reference_links = [*(item.reference_links or []), {"label": label, "url": url}]
    item.save(update_fields=["reference_links"])
    return kontext.quittung(item)


@befehl(LINK_ENTFERNEN, recht=ANSEHEN)
def link_entfernen(kontext: Kontext) -> HandlerResult:
    """Verweis an der Stelle ``index`` (ab 0) entfernen; eine Stelle außerhalb der Liste ändert nichts."""
    item = top(kontext, sperren=True)
    _bearbeitbar(kontext, item.meeting)
    links = list(item.reference_links or [])
    index = kontext.inhalt["index"]
    if 0 <= index < len(links):
        links.pop(index)
        item.reference_links = links
        item.save(update_fields=["reference_links"])
    return kontext.quittung(item)


@befehl(AUFGABE_ANLEGEN, recht=ANSEHEN)
def aufgabe_anlegen(kontext: Kontext) -> HandlerResult:
    """
    Aufgabe zum TOP anlegen. Nichtöffentlicher TOP: zuständig nur, wer ihn sehen darf (die Aufgabe nennt Nummer und
    Titel des TOPs). Ohne Angabe übernimmt sie wie im Aufgabenbereich, wer sie anlegt.
    """
    from apps.work.faction import services as faction_services
    from apps.work.tasks import services as task_services
    from apps.work.tasks.models import Task

    item = top(kontext)
    meeting = item.meeting
    _bearbeitbar(kontext, meeting)
    titel = str(kontext.inhalt.get("title", "")).strip()
    if not titel:
        raise CommandError.rule(TITEL_FEHLT, "title")
    try:
        zustaendig = cast(Any, faction_services).zustaendige_person(
            kontext.organization, kontext.inhalt.get("assigned_to"), item
        )
    except faction_services.ZustaendigNurVereidigteError:
        raise CommandError.rule(faction_services.ZUSTAENDIG_NUR_VEREIDIGTE, "assigned_to") from None
    task = Task(
        title=titel,
        description=f"Aus Fraktionssitzung: {meeting.title}\nTOP: {item.number} {item.title}",
        assigned_to=zustaendig,
        due_date=kontext.inhalt.get("due_date"),
        related_faction_meeting=meeting,
        related_faction_agenda_item=item,
    )
    task_services.create_task(task, kontext.organization, kontext.membership)
    return kontext.quittung(task, item=str(item.pk))


@befehl(ANHANG_HOCHLADEN, recht=ANSEHEN)
def anhang_hochladen(kontext: Kontext) -> HandlerResult:
    """
    Datei als Anlage an den TOP hängen (Dokumente bis 20 MB). Die Datei geht als Anlage des Befehls mit (``file``
    nennt Name, Größe und SHA-256), über die Schnittstelle als Teil ``attachment`` (``multipart/form-data``).
    """
    from django.core.exceptions import ValidationError

    from apps.common.uploads import DOCUMENTS, validate_upload
    from apps.work.faction.models import FactionAgendaItemAttachment

    item = top(kontext)
    _anhaengen(kontext, item.meeting)
    angabe = kontext.inhalt.get("file")
    datei = kontext.command.attachments.get(angabe["sha256"]) if angabe else None
    if angabe and (datei is None or getattr(datei, "size", None) != angabe["size"]):
        raise CommandError.rule(DATEI_FEHLT, "/file/sha256")
    try:
        validate_upload(datei, allowed=DOCUMENTS, max_bytes=ANHANG_MAX_BYTES, bezeichnung="Anlage")
    except ValidationError as exc:
        raise CommandError.rule(exc.messages[0], "file") from None
    if datei is None:  # lehnt validate_upload schon ab
        raise CommandError.rule(DATEI_FEHLT, "file")
    anhang = FactionAgendaItemAttachment.objects.create(
        agenda_item=item,
        file=datei,
        filename=datei.name,
        mime_type=getattr(datei, "content_type", "") or "",
        file_size=datei.size,
        uploaded_by=kontext.membership,
    )
    return kontext.quittung(anhang, item=str(item.pk))


@befehl(ANHANG_LOESCHEN, recht=ANSEHEN)
def anhang_loeschen(kontext: Kontext) -> HandlerResult:
    """Anlage vom TOP entfernen, samt Datei; eine unbekannte Anlage ändert nichts."""
    from apps.work.faction.models import FactionAgendaItemAttachment

    item = top(kontext)
    _bearbeitbar(kontext, item.meeting)
    anhang = FactionAgendaItemAttachment.objects.filter(pk=kontext.inhalt["attachment"], agenda_item=item).first()
    if anhang is None:
        return kontext.quittung(item)
    from apps.work.files import remove_files_on_commit

    quittung = kontext.quittung(anhang, item=str(item.pk))
    # Die Datei erst nach dem Commit entfernen: Scheitert der Befehl, bleibt sie
    remove_files_on_commit([anhang.file])
    anhang.delete()
    return quittung


# =============================================================================
# Abstimmung
# =============================================================================


@befehl(ABSTIMMUNG_ERFASSEN, recht=ANSEHEN)
def abstimmung_erfassen(kontext: Kontext) -> HandlerResult:
    """
    Abstimmungsergebnis eines TOPs erfassen oder ändern, mit Kopie am TOP; eine angenommene Abstimmung über den
    Genehmigungs-TOP genehmigt das Vorprotokoll. Nicht in Arten ohne Abstimmungen (Issue #1240), über den
    Genehmigungs-TOP nur in der Sitzung. ``notes`` fehlt: vorhandene Anmerkungen bleiben.
    """
    from apps.work.faction import services as faction_services
    from apps.work.faction.regeln import (
        ABSTIMMUNGEN_AUS,
        GENEHMIGUNG_NUR_IN_SITZUNG,
        PROTOKOLL_GENEHMIGT,
        GenehmigungNurInSitzungError,
        ProtokollGenehmigtError,
        abstimmung_erfassbar,
    )

    item = top(kontext)
    meeting = item.meeting
    if not darf_protokollieren(kontext, meeting):
        raise verwehrt()
    if not meeting.abstimmungen_erlaubt:
        raise CommandError.rule(ABSTIMMUNGEN_AUS)
    if not abstimmung_erfassbar(item):
        raise CommandError.rule(GENEHMIGUNG_NUR_IN_SITZUNG)
    inhalt = kontext.inhalt
    try:
        faction_services.record_decision(
            item,
            kontext.membership,
            votes_yes=inhalt.get("votes_yes", 0),
            votes_no=inhalt.get("votes_no", 0),
            votes_abstain=inhalt.get("votes_abstain", 0),
            result=inhalt.get("result", "accepted"),
            decision_text=str(inhalt.get("decision_text", "")).strip(),
            notes=str(inhalt["notes"]).strip() if "notes" in inhalt else None,
        )
    except GenehmigungNurInSitzungError:
        raise CommandError.rule(GENEHMIGUNG_NUR_IN_SITZUNG) from None
    except ProtokollGenehmigtError:
        raise CommandError.rule(PROTOKOLL_GENEHMIGT) from None
    return kontext.quittung(item, result=inhalt.get("result", "accepted"))


@befehl(ABSTIMMUNG_ENTFERNEN, recht=ANSEHEN)
def abstimmung_entfernen(kontext: Kontext) -> HandlerResult:
    """Erfasste Abstimmung eines TOPs entfernen; nicht in Arten ohne Abstimmungen und nicht nach genehmigtem Protokoll."""
    from apps.work.faction import services as faction_services
    from apps.work.faction.regeln import ABSTIMMUNGEN_AUS, PROTOKOLL_GENEHMIGT, ProtokollGenehmigtError

    item = top(kontext)
    meeting = item.meeting
    if not darf_protokollieren(kontext, meeting):
        raise verwehrt()
    if not meeting.abstimmungen_erlaubt:
        raise CommandError.rule(ABSTIMMUNGEN_AUS)
    try:
        faction_services.clear_decision(item)
    except ProtokollGenehmigtError:
        raise CommandError.rule(PROTOKOLL_GENEHMIGT) from None
    return kontext.quittung(item)
