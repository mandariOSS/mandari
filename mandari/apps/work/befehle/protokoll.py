# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Protokolleinträge einer Fraktionssitzung als Befehle (Issue #1590, Befehlsschicht #1588).

- ``work.factionprotocolentry.create``: Eintrag (Wortbeitrag, Beschluss, Aufgabe, Notiz) erfassen, solange das
  Protokoll nicht genehmigt ist; danach nur noch sichtbare Nachträge (Issue #63), das Original bleibt unverändert.
- ``.update`` und ``.delete``: wer protokollieren darf oder den eigenen Eintrag, solange nicht genehmigt.
- ``.create_task``: aus einem Aufgaben-Eintrag eine Aufgabe anlegen (Recht „Aufgaben erstellen“), je Eintrag einmal.

Protokollieren dürfen Ersteller:in der Sitzung, wer „vollständig verwalten“, „Protokolle erstellen“ oder „bearbeiten“
hat, und während und nach der Sitzung die eingetragene Schriftführung. Einträge zu nichtöffentlichen TOPs nur Vereidigte (403); Personen nur aus der eigenen Organisation.
"""

from __future__ import annotations

from typing import Any, Final, cast

from hub.commands import CommandError, HandlerResult

from . import Kontext, befehl
from .fraktionssitzungen import ANSEHEN, sitzung, verwehrt
from .tagesordnung import GESPERRT

ANLEGEN: Final = "work.factionprotocolentry.create"
AENDERN: Final = "work.factionprotocolentry.update"
LOESCHEN: Final = "work.factionprotocolentry.delete"
AUFGABE_ANLEGEN: Final = "work.factionprotocolentry.create_task"

EINTRAG_UNBEKANNT: Final = "Der Protokolleintrag ist nicht bekannt."
INHALT_FEHLT: Final = "Inhalt ist erforderlich."
NACHTRAG_NUR_GENEHMIGT: Final = "Nachträge gibt es nur für endgültig genehmigte Protokolle."
NUR_NACHTRAEGE: Final = "Nach der Genehmigung sind nur noch Nachträge möglich."
NUR_AUFGABEN: Final = "Nur Aufgaben-Einträge können ins Task-Board übernommen werden."
SCHON_AUFGABE: Final = "Aus diesem Eintrag wurde bereits eine Aufgabe angelegt."


def protokolliert(kontext: Kontext, meeting: Any) -> bool:
    """Führt die Person Protokoll (ohne Blick auf die Genehmigung)? Nach ihr erfasst sie Nachträge."""
    return bool(
        meeting.created_by_id == kontext.membership.pk
        or kontext.darf("faction.manage")
        or kontext.darf("protocols.create")
        or kontext.darf("protocols.edit")
    )


def kann_protokollieren(kontext: Kontext, meeting: Any) -> bool:
    """
    Protokolleinträge erfassen, solange das Protokoll nicht genehmigt ist; ab Beginn der Sitzung auch die
    Schriftführung (wie Notizen und Abstimmungen, ``sitzung.darf_protokollieren``).
    """
    from apps.work.faction import sitzung as live

    if meeting.protocol_approved:
        return False
    return protokolliert(kontext, meeting) or live.darf_protokollieren(kontext.membership, meeting)


def _eintrag(kontext: Kontext, meeting: Any = None, *, sperren: bool = False) -> Any:
    """Eintrag einer sichtbaren Sitzung der Organisation (sonst 404), zu nichtöffentlichen TOPs nur für Vereidigte."""
    from apps.work.faction.models import FactionProtocolEntry
    from apps.work.faction.visibility import can_view_item

    filter_ = {"agenda_item_id": kontext.inhalt["agenda_item"]} if kontext.inhalt.get("agenda_item") else {}
    if meeting is None:
        meeting = sitzung(kontext)
    eintrag = kontext.hole(
        FactionProtocolEntry.objects.select_related("agenda_item", "agenda_item__parent").filter(**filter_),
        kontext.inhalt["entry"],
        meldung=EINTRAG_UNBEKANNT,
        sperren=sperren,
        meeting=meeting,
    )
    if eintrag.agenda_item_id and not can_view_item(eintrag.agenda_item, kontext.membership):
        raise verwehrt(GESPERRT)
    return eintrag


def _darf_aendern(kontext: Kontext, meeting: Any, eintrag: Any) -> None:
    eigener = eintrag.created_by_id == kontext.membership.pk and not meeting.protocol_approved
    if not kann_protokollieren(kontext, meeting) and not eigener:
        raise verwehrt()


@befehl(ANLEGEN, recht=ANSEHEN)
def anlegen(kontext: Kontext) -> HandlerResult:
    """
    Protokolleintrag erfassen, optional zu einem TOP dieser Sitzung. Nach der Genehmigung nur Nachträge (``addendum``),
    durch wer protokollieren durfte; der Inhalt steht vor dem ersten Speichern fest (die Sperre des Modells erlaubt
    danach keine Änderung).
    """
    from apps.work.faction import services as faction_services
    from apps.work.faction.models import FactionProtocolEntry
    from apps.work.faction.visibility import can_view_item

    meeting = sitzung(kontext)
    inhalt = kontext.inhalt
    art = inhalt.get("entry_type", "addendum" if meeting.protocol_approved else "note")
    genehmigt = meeting.protocol_approved
    if genehmigt and art != "addendum":
        raise verwehrt(NUR_NACHTRAEGE)
    if not genehmigt and art == "addendum":
        raise CommandError.rule(NACHTRAG_NUR_GENEHMIGT, "entry_type")
    if not (protokolliert(kontext, meeting) if genehmigt else kann_protokollieren(kontext, meeting)):
        raise verwehrt()
    text = str(inhalt.get("content", "")).strip()
    if not text:
        raise CommandError.rule(INHALT_FEHLT, "content")
    # Ein TOP nur aus DIESER Sitzung (sonst hinge der Eintrag an einem fremden TOP); einen unbekannten übergeht es
    item = meeting.agenda_items.filter(pk=inhalt["agenda_item"]).first() if inhalt.get("agenda_item") else None
    if item is not None and not can_view_item(item, kontext.membership):
        raise verwehrt(GESPERRT)
    eintrag: Any = FactionProtocolEntry(
        meeting=meeting,
        entry_type=art,
        created_by=kontext.membership,
        order=meeting.protocol_entries.count() + 1,
        agenda_item=item,
    )
    if genehmigt:
        eintrag.set_content_encrypted(text)
        eintrag._audit_created_action = "addendum"
        eintrag.save()
        return kontext.quittung(eintrag, entry_type=art)
    if art == "speech" and inhalt.get("speaker"):
        eintrag.speaker = cast(Any, faction_services).org_member(kontext.organization, inhalt["speaker"])
    if art == "action":
        if inhalt.get("action_assignee"):
            # Nichtöffentlicher TOP oder Eintrag ohne TOP: zuständig nur, wer den nichtöffentlichen Teil sehen darf
            try:
                eintrag.action_assignee = cast(Any, faction_services).zustaendige_person(
                    kontext.organization, inhalt["action_assignee"], item
                )
            except faction_services.ZustaendigNurVereidigteError:
                raise CommandError.rule(faction_services.ZUSTAENDIG_NUR_VEREIDIGTE, "action_assignee") from None
        if inhalt.get("action_due_date"):
            eintrag.action_due_date = inhalt["action_due_date"]
    eintrag.save()
    eintrag.set_content_encrypted(text)
    eintrag.save()
    return kontext.quittung(eintrag, entry_type=art)


@befehl(AENDERN, recht=ANSEHEN)
def aendern(kontext: Kontext) -> HandlerResult:
    """Inhalt, Art und sprechende Person eines Eintrags ändern; mit ``agenda_item`` nur Einträge dieses TOPs."""
    from apps.work.faction import services as faction_services

    meeting = sitzung(kontext)
    eintrag = _eintrag(kontext, meeting, sperren=True)
    _darf_aendern(kontext, meeting, eintrag)
    text = str(kontext.inhalt.get("content", "")).strip()
    if not text:
        raise CommandError.rule(INHALT_FEHLT, "content")
    eintrag.set_content_encrypted(text)
    if kontext.inhalt.get("entry_type") == "addendum":
        raise CommandError.rule(NACHTRAG_NUR_GENEHMIGT, "entry_type")
    if kontext.inhalt.get("entry_type"):
        eintrag.entry_type = kontext.inhalt["entry_type"]
    if kontext.inhalt.get("speaker"):
        eintrag.speaker = cast(Any, faction_services).org_member(kontext.organization, kontext.inhalt["speaker"])
    eintrag.save()
    return kontext.quittung(eintrag)


@befehl(LOESCHEN, recht=ANSEHEN)
def loeschen(kontext: Kontext) -> HandlerResult:
    """Eintrag löschen; ein unbekannter Eintrag ändert nichts."""
    meeting = sitzung(kontext)
    try:
        eintrag = _eintrag(kontext, meeting, sperren=True)
    except CommandError as exc:
        if exc.problem.status == 404:
            return kontext.quittung(meeting)
        raise
    _darf_aendern(kontext, meeting, eintrag)
    quittung = kontext.quittung(eintrag)
    eintrag.delete()
    return quittung


@befehl(AUFGABE_ANLEGEN, recht=ANSEHEN)
def aufgabe_anlegen(kontext: Kontext) -> HandlerResult:
    """
    Aus einem Aufgaben-Eintrag eine Aufgabe anlegen, je Eintrag einmal, auch bei gleichzeitigen Aufrufen. Die Aufgabe
    trägt den Text des Eintrags und geht an die eingetragene Person; den Erledigt-Stand am Eintrag setzt nur, wer
    protokollieren darf (genehmigte Protokolle bleiben unverändert, Issue #63).
    """
    from apps.work.faction import services as faction_services
    from apps.work.tasks import services as task_services

    meeting = sitzung(kontext)
    eintrag = _eintrag(kontext, meeting)
    if eintrag.entry_type != "action":
        raise CommandError.rule(NUR_AUFGABEN, "entry")
    if not kontext.darf("tasks.create"):
        raise verwehrt()
    # Erneut prüfen: Der Eintrag kann älter sein als die Regel, oder sein TOP ging erst danach in den NÖ-Teil
    if eintrag.action_assignee_id and not faction_services.darf_zustaendig_sein(
        eintrag.action_assignee, eintrag.agenda_item
    ):
        raise CommandError.rule(faction_services.ZUSTAENDIG_NUR_VEREIDIGTE, "entry")
    text = eintrag.get_content_decrypted() or ""
    titel = text[:200] if text else f"Aufgabe aus Fraktionssitzung {meeting.title}"
    teile = [
        f"Aus Fraktionssitzung: {meeting.title}",
        f"TOP: {eintrag.agenda_item.title}" if eintrag.agenda_item else "TOP: Allgemein",
    ]
    task = task_services.task_from_protocol_entry(
        eintrag, kontext.membership, title=titel, description="\n".join(teile), assignee=eintrag.action_assignee
    )
    if task is None:
        raise CommandError.of(409, "schon-angelegt", SCHON_AUFGABE)
    if kann_protokollieren(kontext, meeting):
        eintrag.action_completed = True
        eintrag.save(update_fields=["action_completed", "updated_at"])
    return kontext.quittung(task, entry=str(eintrag.pk))
