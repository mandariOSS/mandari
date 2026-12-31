# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungsvorbereitung als Befehle (Issue #1590): Sitzungsnotizen, Position, private Notiz, Redebeitrag, Diskussion,
Vorgangs-Kommentare, ergänzende Dokumente, Anmerkungen an Dateien und Aufgaben aus einem TOP.

Die Regeln stehen in ``apps.work.meetings.services`` und bleiben dort; hier liegen nur die Befehle, die sie aufrufen,
und die Übersetzung der Angaben der Seite in den Inhalt der Befehle (``inhalt_…``). Recht in der Organisation ist
überall „Sitzungen vorbereiten“, für Aufgaben dazu „Aufgaben erstellen“. Sitzungen, TOPs, Vorlagen und Dateien des RIS
gelten nur aus den Körperschaften der Organisation, Anlagen und Anmerkungen nur aus der Organisation (sonst 404).

- **Vorbereitung der Sitzung:** ``work.meeting_preparation.update_notes``, ``.complete`` und ``.reopen``. Die
  Vorbereitung entsteht mit dem ersten Befehl, der etwas zur Sitzung speichert, nie beim Ansehen der Seite.
- **Je TOP:** ``work.agenda_item_position.save`` (Position der Organisation, wer redet), dazu ``.adopt_previous`` und
  ``.dismiss_previous`` (vorgeschlagene Position aus der letzten Beratung) und ``.acknowledge_outcome`` (Hinweis auf ein
  abweichendes Ergebnis, Issue #1839), ``work.agenda_private_note.save`` (nur
  für die Person), ``work.agenda_speech_note.save``, ``.delete`` und ``.create_document`` (Redebeitrag, als Dokument
  im Dokumenteditor, Issue #1861), ``work.agenda_item_note.create``
  und ``.delete`` (Diskussion; ein TOP mit Vorlage schreibt einen Kommentar zur Vorlage),
  ``work.supplementary_document.add_link``, ``.upload`` und ``.delete`` (Anlagen) und
  ``work.task.create_from_agenda_item``.
- **Vorlagen und Dateien:** ``work.paper_comment.create`` und ``.delete``, ``work.file_annotation.create`` und
  ``.delete``.

Hindernisse der Dienste (``PreparationError``) kommen mit demselben Satz als 422 ``unzulaessig``; ein verknüpftes
Dokument ohne Zugriff und die Anmerkung einer anderen Person als 403. Gelöscht wird nur Eigenes, Fremdes ist 404 wie
bisher. Automatisches Speichern (Notizen, Position, Notiz, Redebeitrag) schreibt wie das Speichern im Editor keinen
Eintrag ins Änderungsprotokoll; Beiträge, Kommentare, Anlagen, Anmerkungen, Aufgaben und der Abschluss der
Vorbereitung schon, nie mit Inhalten. Echtzeit-Ereignisse gehen erst nach dem Festschreiben hinaus.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any, Final

from django.http import Http404

from apps.common.params import uuid_param
from hub.commands import CommandError, HandlerResult

from ..durchlauf import ergebnis, position
from ..meetings import selectors, services
from ..meetings.serializers import TRUE_VALUES
from ..meetings.services import PreparationError
from . import Kontext, befehl, e2e, formulare
from ._dienste import nicht_gefunden, verweigert

NOTIZEN_SPEICHERN: Final = "work.meeting_preparation.update_notes"
ABSCHLIESSEN: Final = "work.meeting_preparation.complete"
WIEDER_OEFFNEN: Final = "work.meeting_preparation.reopen"
POSITION_SPEICHERN: Final = "work.agenda_item_position.save"
POSITION_UEBERNEHMEN: Final = "work.agenda_item_position.adopt_previous"
POSITION_VERWERFEN: Final = "work.agenda_item_position.dismiss_previous"
ERGEBNIS_BESTAETIGEN: Final = "work.agenda_item_position.acknowledge_outcome"
NOTIZ_SPEICHERN: Final = "work.agenda_private_note.save"
REDEBEITRAG_SPEICHERN: Final = "work.agenda_speech_note.save"
REDEBEITRAG_LOESCHEN: Final = "work.agenda_speech_note.delete"
REDEBEITRAG_ALS_DOKUMENT: Final = "work.agenda_speech_note.create_document"
BEITRAG_SCHREIBEN: Final = "work.agenda_item_note.create"
VERSCHLUESSELT_SCHREIBEN: Final = "work.encrypted_agenda_item_note.create"
BEITRAG_LOESCHEN: Final = "work.agenda_item_note.delete"
KOMMENTAR_SCHREIBEN: Final = "work.paper_comment.create"
KOMMENTAR_LOESCHEN: Final = "work.paper_comment.delete"
VERWEIS_ANLEGEN: Final = "work.supplementary_document.add_link"
DATEI_HOCHLADEN: Final = "work.supplementary_document.upload"
ANLAGE_ENTFERNEN: Final = "work.supplementary_document.delete"
ANMERKUNG_SCHREIBEN: Final = "work.file_annotation.create"
ANMERKUNG_LOESCHEN: Final = "work.file_annotation.delete"
AUFGABE_AUS_TOP: Final = "work.task.create_from_agenda_item"

VORBEREITEN: Final = "meetings.prepare"
DOKUMENTE_ANLEGEN: Final = "motions.create"
AUFGABEN_ERSTELLEN: Final = "tasks.create"

SITZUNG_UNBEKANNT: Final = "Die Sitzung ist nicht bekannt."
TOP_UNBEKANNT: Final = "Der Tagesordnungspunkt ist nicht bekannt."
VORLAGE_UNBEKANNT: Final = "Die Vorlage ist nicht bekannt."
DATEI_UNBEKANNT: Final = "Die Datei ist nicht bekannt."
BEITRAG_UNBEKANNT: Final = "Der Beitrag ist nicht bekannt."
#: Ende-zu-Ende-Verschlüsselung eingeschaltet (Issue #1697): Mitglieder der Gruppe schreiben nur verschlüsselt
NUR_VERSCHLUESSELT: Final = (
    "Diese Organisation verschlüsselt die Diskussion Ende-zu-Ende; mandari nimmt Ihre Beiträge nur verschlüsselt an."
)
BEITRAG_VORHANDEN: Final = "Einen Beitrag mit dieser Kennung gibt es schon."
ANDERE_VORLAGE: Final = "Die Vorlage dieses Tagesordnungspunkts hat sich geändert. Bitte laden Sie die Seite neu."
KOMMENTAR_UNBEKANNT: Final = "Der Kommentar ist nicht bekannt."
ANLAGE_UNBEKANNT: Final = "Die Anlage ist nicht bekannt."
ANMERKUNG_UNBEKANNT: Final = "Die Anmerkung ist nicht bekannt."

#: Beschreibungen im Prüfprotokoll: nie Titel oder Texte
VORBEREITUNG: Final = "Sitzungsvorbereitung"
BEITRAG: Final = "Beitrag zur Diskussion eines TOPs"
KOMMENTAR: Final = "Kommentar zu einer Vorlage"
ANLAGE: Final = "Anlage zu einem TOP"
ANMERKUNG: Final = "Anmerkung an einer Datei"
DOKUMENT: Final = "Dokument"
AUFGABE: Final = "Aufgabe"

#: Felder, die die Befehle zum Speichern nur ändern, wenn der Inhalt sie nennt
POSITIONSFELDER: Final = ("position", "position_text", "is_final", "reasoning", "outcome", "speaker")
REDEFELDER: Final = ("title", "content", "estimated_duration", "is_shared", "linked_document")


# =============================================================================
# Inhalt aus den Angaben der Seite (Views)
# =============================================================================


def _text(wert: Any) -> str:
    return "" if wert is None else str(wert)


def _haken(wert: Any) -> bool:
    return wert in TRUE_VALUES


def _zahl(wert: Any, *, mindestens: int) -> int | None:
    """Ganze Zahl wie bisher in den Diensten (``int``, nie unter ``mindestens``); ``None``, wenn sie unlesbar ist."""
    try:
        return max(mindestens, int(wert or 0))
    except (TypeError, ValueError):
        return None


def _vorlage(inhalt: dict[str, Any], angaben: Mapping[str, Any]) -> None:
    """Vorlage als Anker einer Anlage: nur eine gültige Kennung, sonst bleibt die Anlage am TOP wie bisher."""
    vorlage = uuid_param(angaben.get("paper_id"))
    if vorlage:
        inhalt["paper"] = vorlage
    # ``share_across_committees`` nimmt der Befehl weiter an (Vertrag v1), es wirkt nicht mehr: Anlagen an einem TOP mit
    # Vorlage gelten immer für die Vorlage (#1875)
    if "share_across_committees" in angaben:
        inhalt["share_across_committees"] = _haken(angaben.get("share_across_committees"))


def inhalt_notizen(sitzung: Any, notizen: Any) -> dict[str, Any]:
    """Inhalt von ``work.meeting_preparation.update_notes`` aus dem automatischen Speichern."""
    return {"meeting": str(sitzung), "notes": _text(notizen)}


def inhalt_position(top: Any, angaben: Mapping[str, Any]) -> dict[str, Any]:
    """Inhalt von ``work.agenda_item_position.save``: nur die genannten Felder."""
    inhalt: dict[str, Any] = {"agenda_item": str(top)}
    if "position" in angaben:
        inhalt["position"] = angaben["position"]
    if "position_text" in angaben:
        inhalt["position_text"] = _text(angaben.get("position_text"))
    if "is_final" in angaben:
        inhalt["is_final"] = _haken(angaben["is_final"])
    if "reasoning" in angaben:
        inhalt["reasoning"] = _text(angaben.get("reasoning"))
    if "outcome" in angaben:
        inhalt["outcome"] = angaben["outcome"]
    if "speaker" in angaben:
        inhalt["speaker"] = _text(angaben["speaker"]) or None
    return inhalt


def inhalt_top(top: Any) -> dict[str, Any]:
    """Inhalt der Entscheidungen zu Vorschlag und Ergebnis: nur der TOP."""
    return {"agenda_item": str(top)}


def inhalt_notiz(top: Any, angaben: Mapping[str, Any]) -> dict[str, Any]:
    """Inhalt von ``work.agenda_private_note.save``."""
    return {"agenda_item": str(top), "content": _text(angaben.get("content", ""))}


def inhalt_redebeitrag(top: Any, angaben: Mapping[str, Any]) -> dict[str, Any]:
    """
    Inhalt von ``work.agenda_speech_note.save``: nur die genannten Felder. Eine unlesbare Redezeit bleibt wie bisher
    unbeachtet, eine negative zählt als 0; ein leeres Dokument löst die Verknüpfung.
    """
    inhalt: dict[str, Any] = {"agenda_item": str(top)}
    for feld in ("title", "content"):
        if feld in angaben:
            inhalt[feld] = _text(angaben.get(feld))
    if "estimated_duration" in angaben:
        dauer = _zahl(angaben.get("estimated_duration"), mindestens=0)
        if dauer is not None:
            inhalt["estimated_duration"] = dauer
    if "is_shared" in angaben:
        inhalt["is_shared"] = _haken(angaben.get("is_shared"))
    if "linked_document" in angaben:
        dokument = angaben.get("linked_document")
        inhalt["linked_document"] = str(dokument) if dokument else None
    return inhalt


def inhalt_redebeitrag_dokument(top: Any) -> dict[str, Any]:
    """Inhalt von ``work.agenda_speech_note.create_document``: nur der TOP."""
    return {"agenda_item": str(top)}


def inhalt_beitrag(top: Any, angaben: Mapping[str, Any]) -> dict[str, Any]:
    """Inhalt von ``work.agenda_item_note.create``; ohne Sichtbarkeit gilt die Organisation."""
    inhalt: dict[str, Any] = {
        "agenda_item": str(top),
        "content": _text(angaben.get("content", "")),
        "is_decision": _haken(angaben.get("is_decision", False)),
    }
    if angaben.get("visibility"):
        inhalt["visibility"] = _text(angaben["visibility"])
    return inhalt


def inhalt_verschluesselt(top: Any, angaben: Mapping[str, Any]) -> dict[str, Any] | None:
    """Inhalt von ``work.encrypted_agenda_item_note.create``, wenn die Seite verschlüsselt sendet (``e2e``).

    Ende-zu-Ende verschlüsselt (Issue #1697): Chiffrat und Kennung kommen aus dem Browser, kein Klartext. Ohne ``e2e``
    ``None``: Dann ist es ein Beitrag im Klartext (``inhalt_beitrag``).
    """
    if not angaben.get("e2e"):
        return None
    inhalt: dict[str, Any] = {
        "agenda_item": str(top),
        "comment": _text(angaben.get("comment", "")),
        "ciphertext": _text(angaben.get("ciphertext", "")),
        "is_decision": _haken(angaben.get("is_decision", False)),
    }
    if "paper" in angaben:
        inhalt["paper"] = _text(angaben.get("paper"))
    return inhalt


def inhalt_kommentar(vorlage: Any, angaben: Mapping[str, Any]) -> dict[str, Any]:
    """Inhalt von ``work.paper_comment.create``; ohne Sichtbarkeit gilt die Organisation."""
    inhalt: dict[str, Any] = {
        "paper": str(vorlage),
        "content": _text(angaben.get("content", "")),
        "is_recommendation": _haken(angaben.get("is_recommendation", False)),
    }
    if angaben.get("visibility"):
        inhalt["visibility"] = _text(angaben["visibility"])
    return inhalt


def inhalt_verweis(top: Any, angaben: Mapping[str, Any]) -> dict[str, Any]:
    """Inhalt von ``work.supplementary_document.add_link``."""
    inhalt: dict[str, Any] = {
        "agenda_item": str(top),
        "title": _text(angaben.get("title", "")).strip(),
        "url": _text(angaben.get("url", "")).strip(),
    }
    if angaben.get("description"):
        inhalt["description"] = _text(angaben["description"])
    _vorlage(inhalt, angaben)
    return inhalt


def inhalt_datei(top: Any, angaben: Mapping[str, Any], datei: Mapping[str, Any] | None) -> dict[str, Any]:
    """Inhalt von ``work.supplementary_document.upload``; ``datei`` sind Name, Größe und SHA-256 der Datei."""
    inhalt: dict[str, Any] = {"agenda_item": str(top)}
    if datei is not None:
        inhalt["file"] = dict(datei)
    titel = _text(angaben.get("title", "")).strip()
    if titel:
        inhalt["title"] = titel
    if angaben.get("description"):
        inhalt["description"] = _text(angaben["description"])
    _vorlage(inhalt, angaben)
    return inhalt


def inhalt_anmerkung(art: Any, datei: Any, angaben: Mapping[str, Any]) -> dict[str, Any]:
    """Inhalt von ``work.file_annotation.create``; eine unlesbare Seite ist wie bisher die erste."""
    return {
        "anchor_type": _text(art),
        "file": str(datei),
        "page": _zahl(angaben.get("page") or 1, mindestens=1) or 1,
        "content": _text(angaben.get("content")),
    }


def inhalt_aufgabe(top: Any, angaben: Mapping[str, Any]) -> dict[str, Any]:
    """Inhalt von ``work.task.create_from_agenda_item``; leere Angaben zu Zuständig und Fälligkeit entfallen."""
    inhalt: dict[str, Any] = {"agenda_item": str(top), "title": _text(angaben.get("title")).strip()}
    for feld in ("assigned_to", "due_date"):
        if angaben.get(feld):
            inhalt[feld] = _text(angaben[feld]).strip()
    return inhalt


# =============================================================================
# Hilfen der Fachfunktionen
# =============================================================================


@contextmanager
def _dienstfehler(feld: str | None = None) -> Iterator[None]:
    """``PreparationError`` als Ablehnung mit demselben Satz: 403 bleibt 403, sonst 422 ``unzulaessig``."""
    try:
        yield
    except PreparationError as fehler:
        if fehler.status == 403:
            raise verweigert(str(fehler)) from None
        raise CommandError.rule(str(fehler), feld) from None


def _sitzung(kontext: Kontext) -> Any:
    """Sitzung aus den Körperschaften der Organisation, sonst 404."""
    with nicht_gefunden(SITZUNG_UNBEKANNT):
        koerperschaften = selectors.organization_bodies(kontext.organization)
        if koerperschaften is None:
            raise Http404
        return selectors.get_meeting_or_404(koerperschaften, kontext.inhalt["meeting"])


def _top(kontext: Kontext) -> Any:
    """TOP einer Sitzung aus den Körperschaften der Organisation, sonst 404."""
    with nicht_gefunden(TOP_UNBEKANNT):
        return selectors.get_org_agenda_item_or_404(kontext.organization, kontext.inhalt["agenda_item"])


def _unbekannt(meldung: str) -> CommandError:
    return CommandError.of(404, "nicht-gefunden", meldung)


# =============================================================================
# Vorbereitung der Sitzung
# =============================================================================


@befehl(NOTIZEN_SPEICHERN, recht=VORBEREITEN)
def notizen_speichern(kontext: Kontext) -> HandlerResult:
    """Sitzungsnotizen der Organisation speichern; legt die Vorbereitung an und markiert sie als begonnen."""
    sitzung = _sitzung(kontext)
    vorbereitung = services.save_meeting_notes(
        kontext.organization, sitzung, kontext.membership, kontext.inhalt["notes"]
    )
    return kontext.quittung(vorbereitung)


@befehl(ABSCHLIESSEN, recht=VORBEREITEN)
def abschliessen(kontext: Kontext) -> HandlerResult:
    """Vorbereitung als abgeschlossen markieren (früher „Als vorbereitet markieren“)."""
    vorbereitung = services.complete_preparation(kontext.organization, _sitzung(kontext), kontext.membership)
    kontext.protokoll("status", vorbereitung, beschreibung=VORBEREITUNG, vorbereitet=True)
    return kontext.quittung(vorbereitung, is_prepared=True)


@befehl(WIEDER_OEFFNEN, recht=VORBEREITEN)
def wieder_oeffnen(kontext: Kontext) -> HandlerResult:
    """Markierung „vorbereitet“ zurücknehmen."""
    vorbereitung = services.reopen_preparation(kontext.organization, _sitzung(kontext), kontext.membership)
    kontext.protokoll("status", vorbereitung, beschreibung=VORBEREITUNG, vorbereitet=False)
    return kontext.quittung(vorbereitung, is_prepared=False)


# =============================================================================
# Je TOP: Position, Notiz, Redebeitrag
# =============================================================================


@befehl(POSITION_SPEICHERN, recht=VORBEREITEN)
def position_speichern(kontext: Kontext) -> HandlerResult:
    """Position der Organisation zu einem TOP speichern; nur die genannten Felder ändern sich."""
    top = _top(kontext)
    angaben = {feld: kontext.inhalt[feld] for feld in POSITIONSFELDER if feld in kontext.inhalt}
    with _dienstfehler():
        services.save_position(kontext.organization, top.meeting, top, kontext.membership, angaben)
    return kontext.quittung(selectors.get_position(kontext.organization, top))


@befehl(POSITION_UEBERNEHMEN, recht=VORBEREITEN)
def position_uebernehmen(kontext: Kontext) -> HandlerResult:
    """Vorgeschlagene Position aus der letzten Beratung eintragen, mit Begründung und Redenotizen."""
    top = _top(kontext)
    with _dienstfehler():
        position.uebernehmen(kontext.organization, top.meeting, top, kontext.membership)
    return kontext.quittung(selectors.get_position(kontext.organization, top))


@befehl(POSITION_VERWERFEN, recht=VORBEREITEN)
def position_verwerfen(kontext: Kontext) -> HandlerResult:
    """Vorgeschlagene Position ablehnen; die Position des TOPs bleibt offen."""
    top = _top(kontext)
    with _dienstfehler():
        position.verwerfen(kontext.organization, top)
    return kontext.quittung(selectors.get_position(kontext.organization, top))


@befehl(ERGEBNIS_BESTAETIGEN, recht=VORBEREITEN)
def ergebnis_bestaetigen(kontext: Kontext) -> HandlerResult:
    """Hinweis auf ein Ergebnis, das von der eigenen Position abweicht, zur Kenntnis nehmen."""
    top = _top(kontext)
    with _dienstfehler():
        ergebnis.zur_kenntnis(kontext.organization, top)
    return kontext.quittung(selectors.get_position(kontext.organization, top))


@befehl(NOTIZ_SPEICHERN, recht=VORBEREITEN)
def notiz_speichern(kontext: Kontext) -> HandlerResult:
    """Private Notiz der Person zu einem TOP speichern."""
    notiz = services.save_private_note(
        kontext.organization, _top(kontext), kontext.membership, kontext.inhalt["content"]
    )
    return kontext.quittung(notiz)


@befehl(REDEBEITRAG_SPEICHERN, recht=VORBEREITEN)
def redebeitrag_speichern(kontext: Kontext) -> HandlerResult:
    """Eigenen Redebeitrag zu einem TOP speichern; nur die genannten Felder ändern sich."""
    top = _top(kontext)
    angaben = {feld: kontext.inhalt[feld] for feld in REDEFELDER if feld in kontext.inhalt}
    with _dienstfehler("linked_document"):
        redebeitrag = services.save_speech_note(kontext.organization, top, kontext.membership, angaben)
    if "is_shared" in angaben:
        # Das Dokument, das Work für den Redebeitrag angelegt hat, teilt mit (#1861)
        dokument = services.sync_speech_document_visibility(redebeitrag, kontext.membership)
        if dokument is not None:
            kontext.protokoll("update", dokument, beschreibung=DOKUMENT, sichtbarkeit=dokument.visibility)
    return kontext.quittung(redebeitrag, is_shared=redebeitrag.is_shared)


@befehl(REDEBEITRAG_ALS_DOKUMENT, recht=(VORBEREITEN, DOKUMENTE_ANLEGEN))
def redebeitrag_als_dokument(kontext: Kontext) -> HandlerResult:
    """
    Redebeitrag als Dokument (#1861): Work legt ein Dokument im Ordner „Redebeiträge“ an und verknüpft es; ein
    bisheriger Redetext wird übernommen. Ist schon ein Dokument verknüpft, bleibt es dabei.
    """
    top = _top(kontext)
    redebeitrag, dokument, neu = services.create_speech_document(kontext.organization, top, kontext.membership)
    if neu:
        kontext.protokoll("create", dokument, beschreibung=DOKUMENT)
    return kontext.quittung(redebeitrag, document=str(dokument.pk), created=neu)


@befehl(REDEBEITRAG_LOESCHEN, recht=VORBEREITEN)
def redebeitrag_loeschen(kontext: Kontext) -> HandlerResult:
    """Eigenen Redebeitrag zu einem TOP löschen; ohne Redebeitrag bleibt es dabei (wie bisher kein Fehler)."""
    top = _top(kontext)
    vorhanden = selectors.get_own_speech(kontext.membership, top) is not None
    services.delete_speech_note(kontext.membership, top.id)
    return kontext.quittung(top, deleted=vorhanden)


# =============================================================================
# Diskussion und Kommentare zu Vorlagen
# =============================================================================


def _klartext_gesperrt(kontext: Kontext) -> None:
    """Wer zur Gruppe der Ende-zu-Ende-Verschlüsselung gehört, schreibt nur verschlüsselt (Issue #1697)."""
    from ..e2e import dienste as e2e_dienste

    if e2e_dienste.ist_aktiv(kontext.organization) and e2e_dienste.darf_teilnehmen(kontext.membership):
        raise CommandError.of(409, "ende-zu-ende", NUR_VERSCHLUESSELT)


@befehl(BEITRAG_SCHREIBEN, recht=VORBEREITEN)
def beitrag_schreiben(kontext: Kontext) -> HandlerResult:
    """Beitrag zur Diskussion eines TOPs; bei einem TOP mit Vorlage ein Kommentar zur Vorlage."""
    _klartext_gesperrt(kontext)
    top = _top(kontext)
    angaben = {
        "content": kontext.inhalt["content"],
        "visibility": kontext.inhalt.get("visibility", "organization"),
        "is_decision": kontext.inhalt.get("is_decision", False),
    }
    with _dienstfehler("content"):
        beitrag = services.create_thread_note(kontext.organization, top.meeting, top, kontext.membership, angaben)
    eintrag = selectors.thread_entry(kontext.organization, beitrag["source"], beitrag["id"])
    kontext.protokoll("create", eintrag, beschreibung=BEITRAG, sichtbarkeit=beitrag["visibility"])
    return kontext.quittung(eintrag, source=beitrag["source"])


@befehl(VERSCHLUESSELT_SCHREIBEN, recht=VORBEREITEN, nur_person=e2e.NUR_PERSON)
def verschluesselt_schreiben(kontext: Kontext) -> HandlerResult:
    """
    Ende-zu-Ende verschlüsselter Beitrag zur Diskussion eines TOPs (Issue #1697): Megolm-Chiffrat und Kennung aus dem
    Browser; bei einem TOP mit Vorlage ein Kommentar zur Vorlage. Sichtbar immer für die Organisation („Alle
    beratenden Gremien“ verließe sie). Prüfprotokoll und Quittung ohne Inhalt.
    """
    import uuid

    from ..e2e import dienste as e2e_dienste
    from ..e2e.models import matrix_kennung
    from ..meetings.models import AgendaItemNote, PaperComment

    top = _top(kontext)
    # Der Browser bindet den Beitrag an die Vorlage (oder den TOP), die er zeigt; hängt der Server ihn woanders an,
    # wäre er für alle unlesbar
    if "paper" in kontext.inhalt:
        vorlage = selectors.get_primary_paper_for_item(top)
        if str(kontext.inhalt["paper"] or "") != (str(vorlage.pk) if vorlage else ""):
            raise CommandError.of(409, "andere-vorlage", ANDERE_VORLAGE)
    with e2e.fachfehler():
        e2e_dienste.pruefe_teilnahme(kontext.organization, kontext.membership)
        inhalt = e2e_dienste.kommentar_pruefen(
            e2e_dienste.json_aus(kontext.inhalt["ciphertext"], e2e_dienste.MAX_KOMMENTAR)
        )
    kennung = uuid.UUID(str(kontext.inhalt["comment"]))
    # mandant: Die Kennung vergibt der Browser; sie muss in beiden Tabellen neu sein
    if AgendaItemNote.objects.filter(pk=kennung).exists() or PaperComment.objects.filter(pk=kennung).exists():
        raise CommandError.of(409, "schon-vorhanden", BEITRAG_VORHANDEN)
    angaben = {"content": "", "visibility": "organization", "is_decision": kontext.inhalt.get("is_decision", False)}
    with _dienstfehler("ciphertext"):
        beitrag = services.create_thread_note(
            kontext.organization,
            top.meeting,
            top,
            kontext.membership,
            angaben,
            kennung=kennung,
            e2e_inhalt={"absender": matrix_kennung(kontext.membership.pk), "inhalt": inhalt},
        )
    eintrag = selectors.thread_entry(kontext.organization, beitrag["source"], beitrag["id"])
    kontext.protokoll("create", eintrag, beschreibung="Verschlüsselter " + BEITRAG, sichtbarkeit="organization")
    return kontext.quittung(eintrag, source=beitrag["source"])


@befehl(BEITRAG_LOESCHEN, recht=VORBEREITEN)
def beitrag_loeschen(kontext: Kontext) -> HandlerResult:
    """Eigenen Beitrag der Diskussion löschen (Notiz am TOP oder Kommentar zur Vorlage)."""
    eintrag = selectors.own_thread_entry(kontext.membership, kontext.inhalt["note"])
    if eintrag is None:
        raise _unbekannt(BEITRAG_UNBEKANNT)
    quittung = kontext.quittung(eintrag)
    kontext.protokoll("delete", eintrag, beschreibung=BEITRAG)
    services.delete_thread_note(kontext.membership, eintrag.pk)
    return quittung


@befehl(KOMMENTAR_SCHREIBEN, recht=VORBEREITEN)
def kommentar_schreiben(kontext: Kontext) -> HandlerResult:
    """Kommentar zu einer Vorlage der Körperschaften der Organisation (gremienübergreifend)."""
    _klartext_gesperrt(kontext)
    with nicht_gefunden(VORLAGE_UNBEKANNT):
        vorlage = selectors.get_org_paper_or_404(kontext.organization, kontext.inhalt["paper"])
    angaben = {
        "content": kontext.inhalt["content"],
        "visibility": kontext.inhalt.get("visibility", "organization"),
        "is_recommendation": kontext.inhalt.get("is_recommendation", False),
    }
    with _dienstfehler("content"):
        kommentar = services.create_paper_comment(kontext.organization, vorlage, kontext.membership, angaben)
    kontext.protokoll("create", kommentar, beschreibung=KOMMENTAR, sichtbarkeit=kommentar.visibility)
    return kontext.quittung(kommentar)


@befehl(KOMMENTAR_LOESCHEN, recht=VORBEREITEN)
def kommentar_loeschen(kontext: Kontext) -> HandlerResult:
    """Eigenen Kommentar zu einer Vorlage löschen."""
    kommentar = selectors.own_paper_comment(kontext.membership, kontext.inhalt["comment"])
    if kommentar is None:
        raise _unbekannt(KOMMENTAR_UNBEKANNT)
    quittung = kontext.quittung(kommentar)
    kontext.protokoll("delete", kommentar, beschreibung=KOMMENTAR)
    services.delete_paper_comment(kontext.membership, kommentar.pk)
    return quittung


# =============================================================================
# Anlagen und Anmerkungen
# =============================================================================


@befehl(VERWEIS_ANLEGEN, recht=VORBEREITEN)
def verweis_anlegen(kontext: Kontext) -> HandlerResult:
    """Verweis als Anlage zu einem TOP; berät der TOP eine Vorlage, steht er in allen Gremien dazu (#1875)."""
    top = _top(kontext)
    inhalt = kontext.inhalt
    angaben = {
        "title": inhalt["title"],
        "url": inhalt["url"],
        "description": inhalt.get("description", ""),
        "paper_id": inhalt.get("paper"),
    }
    with _dienstfehler():
        anlage = services.add_document_link(kontext.organization, top.meeting, top, kontext.membership, angaben)
    kontext.protokoll("create", anlage, beschreibung=ANLAGE, art=anlage.document_type)
    return kontext.quittung(anlage)


@befehl(DATEI_HOCHLADEN, recht=VORBEREITEN)
def datei_hochladen(kontext: Kontext) -> HandlerResult:
    """Datei als Anlage zu einem TOP (Dokumente bis 50 MB); die Datei geht als Anlage des Befehls mit."""
    top = _top(kontext)
    (datei,) = formulare.dateien(kontext, "file")
    inhalt = kontext.inhalt
    with _dienstfehler("file"):
        anlage = services.add_document_upload(
            kontext.organization,
            top,
            kontext.membership,
            datei,
            title=str(inhalt.get("title", "")).strip(),
            paper_id=inhalt.get("paper"),
            description=str(inhalt.get("description", "")),
        )
    kontext.protokoll("create", anlage, beschreibung=ANLAGE, art=anlage.document_type)
    return kontext.quittung(anlage)


@befehl(ANLAGE_ENTFERNEN, recht=VORBEREITEN)
def anlage_entfernen(kontext: Kontext) -> HandlerResult:
    """Selbst hinzugefügte Anlage entfernen, eine Datei samt Datei."""
    anlage = selectors.own_supplementary_document(kontext.membership, kontext.inhalt["document"])
    if anlage is None:
        raise _unbekannt(ANLAGE_UNBEKANNT)
    quittung = kontext.quittung(anlage)
    kontext.protokoll("delete", anlage, beschreibung=ANLAGE, art=anlage.document_type)
    services.delete_document(kontext.membership, anlage.pk)
    return quittung


@befehl(ANMERKUNG_SCHREIBEN, recht=VORBEREITEN)
def anmerkung_schreiben(kontext: Kontext) -> HandlerResult:
    """Anmerkung zu einer Seite einer Datei des RIS oder einer Anlage; die Quittung nennt die Zahl am Anker."""
    inhalt = kontext.inhalt
    with nicht_gefunden(DATEI_UNBEKANNT):
        anker = selectors.resolve_file_anchor(kontext.organization, inhalt["anchor_type"], inhalt["file"])
    angaben = {"content": inhalt["content"], "page": inhalt.get("page", 1)}
    with _dienstfehler("content"):
        geschrieben, anzahl = services.add_file_annotation(kontext.organization, kontext.membership, anker, angaben)
    anmerkung = selectors.get_file_annotation(kontext.organization, geschrieben["id"])
    kontext.protokoll("create", anmerkung, beschreibung=ANMERKUNG, seite=geschrieben["page"])
    return kontext.quittung(anmerkung, count=anzahl)


@befehl(ANMERKUNG_LOESCHEN, recht=VORBEREITEN)
def anmerkung_loeschen(kontext: Kontext) -> HandlerResult:
    """Anmerkung löschen: nur wer sie geschrieben hat (403); andere Organisationen sehen sie nicht (404)."""
    anmerkung = selectors.get_file_annotation(kontext.organization, kontext.inhalt["annotation"])
    if anmerkung is None:
        raise _unbekannt(ANMERKUNG_UNBEKANNT)
    quittung = kontext.quittung(anmerkung)
    with _dienstfehler():
        services.delete_file_annotation(kontext.organization, kontext.membership, anmerkung.pk)
    kontext.protokoll("delete", anmerkung, beschreibung=ANMERKUNG)
    return quittung


# =============================================================================
# Aufgabe aus einem TOP
# =============================================================================


@befehl(AUFGABE_AUS_TOP, recht=(VORBEREITEN, AUFGABEN_ERSTELLEN))
def aufgabe_aus_top(kontext: Kontext) -> HandlerResult:
    """Aufgabe zu einem TOP, für die Organisation sichtbar und mit TOP und Sitzung verknüpft (#856)."""
    top = _top(kontext)
    angaben = {feld: kontext.inhalt[feld] for feld in ("title", "assigned_to", "due_date") if feld in kontext.inhalt}
    with _dienstfehler():
        aufgabe = services.create_agenda_task(kontext.organization, top, kontext.membership, angaben)
    kontext.protokoll("create", aufgabe, beschreibung=AUFGABE, status=aufgabe.status, sichtbarkeit=aufgabe.visibility)
    return kontext.quittung(aufgabe)
