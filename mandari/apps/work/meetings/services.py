# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Schreibende Anwendungsfälle der Sitzungsvorbereitung (Issue #160, Service-Layer).

Aufgerufen werden sie aus den Befehlen ``work.*`` in ``apps/work/befehle/vorbereitung.py`` (Issue #1590); die Views
lesen nur die Anfrage und senden den Befehl. Die Funktionen kapseln Validierung, Verschlüsselung, den abgeleiteten
Vorbereitungsstatus (``record_activity``) und die Echtzeit-Broadcasts (erst nach dem Festschreiben). Pfade mit
mehreren Schreibzugriffen laufen in ``transaction.atomic``; fachliche Fehler werden als ``PreparationError`` (mit
HTTP-Status) gemeldet.
"""

from __future__ import annotations

import contextlib
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.common.params import date_param, text_param, uuid_param
from apps.common.uploads import DOCUMENTS, validate_upload
from apps.work.sanitize import sanitize_editor_html
from apps.work.tasks import selectors as task_selectors
from apps.work.tasks import services as task_services
from apps.work.tasks.models import Task

from . import consumers, selectors
from .models import (
    AgendaItemNote,
    AgendaItemPosition,
    AgendaPrivateNote,
    AgendaSpeechNote,
    AgendaSupplementaryDocument,
    FileAnnotation,
    MeetingPreparation,
    PaperComment,
)
from .serializers import (
    TRUE_VALUES,
    decrypted,
    serialize_agenda_note,
    serialize_file_annotation,
    serialize_paper_comment_as_note,
    serialize_position,
    set_encrypted,
    sitzungsbezeichnung,
)

if TYPE_CHECKING:
    from django.core.files.uploadedfile import UploadedFile

    from apps.tenants.models import Membership, Organization
    from insight_core.models import OParlAgendaItem, OParlMeeting, OParlPaper

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
#: Länge des Aufgabentitels (wie ``Task.title``)
MAX_TASK_TITLE = 200


class PreparationError(Exception):
    """Fachlicher Fehler mit Meldung und HTTP-Status für die JSON-Antwort.

    ``message`` geht unverändert an die Oberfläche und ist deshalb immer ein fest
    formulierter Text ohne technische Details (keine Pfade, keine Ausnahmetexte
    Dritter, kein Stack-Trace). Wer hier eine neue Meldung ergänzt, hält sich daran.
    """

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _broadcast(organization_id: Any, payload: dict[str, Any], **groups: Any) -> None:
    """
    Echtzeit-Ereignis senden, erst nach dem Festschreiben der Änderung (Polling bleibt Fallback; Fehler brechen den
    Befehl nie). Scheitert der Befehl, geht kein Ereignis hinaus.
    """
    transaction.on_commit(
        lambda: cast(Any, consumers).broadcast_preparation_event(organization_id, payload, **groups), robust=True
    )


def record_activity(organization: Organization, meeting: OParlMeeting, membership: Membership) -> MeetingPreparation:
    """Abgeleiteter Vorbereitungsstatus: Vorbereitung anlegen/markieren (idempotent)."""
    return cast(MeetingPreparation, cast(Any, MeetingPreparation).record_activity(organization, meeting, membership))


def _truthy(value: object) -> bool:
    return value in TRUE_VALUES


# ---------------------------------------------------------------------------
# Vorbereitung (Sitzungsebene)
# ---------------------------------------------------------------------------


def ensure_preparation(organization: Organization, meeting: OParlMeeting, membership: Membership) -> MeetingPreparation:
    """
    Org-weite Vorbereitung (eine pro Org+Sitzung) holen oder anlegen.

    Nur für schreibende Befehle: Die Seite der Vorbereitung liest ohne Anlegen (``selectors.get_preparation``); die
    Vorbereitung entsteht mit der ersten Änderung.
    """
    preparation = selectors.get_preparation(organization, meeting)
    if preparation is None:
        preparation = MeetingPreparation.objects.create(
            organization=organization, meeting=meeting, membership=membership
        )
    return preparation


@transaction.atomic
def save_meeting_notes(
    organization: Organization, meeting: OParlMeeting, membership: Membership, notes: str
) -> MeetingPreparation:
    """Org-weite Sitzungsnotizen speichern (Auto-Save; legt die Vorbereitung an und markiert sie als begonnen)."""
    preparation = record_activity(organization, meeting, membership)
    set_encrypted(preparation, "notes", notes or "")
    preparation.save(update_fields=["notes_encrypted", "updated_at"])
    return preparation


@transaction.atomic
def complete_preparation(
    organization: Organization, meeting: OParlMeeting, membership: Membership
) -> MeetingPreparation:
    """
    Vorbereitung als abgeschlossen markieren (früher „Als vorbereitet markieren“); holt oder legt sie an.

    Der Status wird inzwischen aus der inhaltlichen Arbeit abgeleitet (``record_activity``); die Handlung bleibt
    als Befehl erhalten.
    """
    preparation = ensure_preparation(organization, meeting, membership)
    preparation.is_prepared = True
    preparation.prepared_at = timezone.now()
    preparation.prepared_by = membership
    preparation.save()
    return preparation


@transaction.atomic
def reopen_preparation(organization: Organization, meeting: OParlMeeting, membership: Membership) -> MeetingPreparation:
    """Markierung „vorbereitet“ zurücknehmen; holt oder legt die Vorbereitung an."""
    preparation = ensure_preparation(organization, meeting, membership)
    preparation.is_prepared = False
    preparation.prepared_at = None
    preparation.prepared_by = None
    preparation.save()
    return preparation


# ---------------------------------------------------------------------------
# Sektion 1: Position
# ---------------------------------------------------------------------------


@transaction.atomic
def save_position(
    organization: Organization,
    meeting: OParlMeeting,
    agenda_item: OParlAgendaItem,
    membership: Membership,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """
    Org-weite Position partiell und idempotent speichern (Debounce-Auto-Save).

    Nur die übergebenen Felder position / position_text / is_final / reasoning / outcome / speaker werden geändert. Der
    Freitext ``position_text`` gilt nur für die Position „Andere“ (``other``) und fällt bei jeder anderen weg.
    Liefert das Antwort-Payload (ohne ``success``) und sendet den Echtzeit-Broadcast.

    Ein hier eingetragenes Ergebnis geht dem aus dem Ratsinformationssystem vor, eine eigene Position dem Vorschlag aus
    der letzten Beratung (Abläufe der Vorlage, Issue #1839, ``apps.work.durchlauf``).
    """
    from apps.work.durchlauf import abgleich

    if "position" in payload and payload["position"] not in dict(AgendaItemPosition.POSITION_CHOICES):
        raise PreparationError("Ungültige Position")
    if "outcome" in payload and payload["outcome"] not in dict(AgendaItemPosition.OUTCOME_CHOICES):
        raise PreparationError("Ungültiges Ergebnis")
    eigene_position = str(payload.get("position_text") or "").strip()
    if len(eigene_position) > AgendaItemPosition.POSITION_TEXT_MAX:
        raise PreparationError(f"Die eigene Position hat höchstens {AgendaItemPosition.POSITION_TEXT_MAX} Zeichen.")
    redner = _redner(organization, payload.get("speaker"))

    # Zeile sperren: Gleichzeitige Teil-Saves (z. B. Position und Begründung, auch von zwei Mitgliedern) lesen sonst
    # beide den alten Stand und das spätere save() setzt das jeweils andere Feld zurück (#854).
    # Die Sperre greift erst, wenn die Zeile existiert. Gleichzeitige Erst-Saves fängt die Eindeutigkeit
    # (Organisation, TOP) ab: Der zweite INSERT scheitert mit IntegrityError in get_or_create's eigenem Savepoint,
    # get_or_create liest dann die inzwischen angelegte Zeile (wieder gesperrt) und arbeitet mit ihr weiter (#926).
    position, _ = AgendaItemPosition.objects.select_for_update().get_or_create(
        organization=organization, agenda_item=agenda_item
    )
    if "position" in payload:
        position.position = payload["position"]
        if position.position != "open" and position.carry_state == "open":
            position.carry_state = "dismissed"
    if "position_text" in payload:
        set_encrypted(position, "position_text", eigene_position)
    if position.position != "other":
        set_encrypted(position, "position_text", "")
    if "is_final" in payload:
        position.is_final = _truthy(payload["is_final"])
    if "reasoning" in payload:
        set_encrypted(position, "reasoning", payload.get("reasoning") or "")
    if "outcome" in payload:
        position.outcome = payload["outcome"]
        position.outcome_source = position.deviation = ""
    redner_neu = "speaker" in payload and position.speaker_id != (redner.pk if redner else None)
    if redner_neu:
        position.speaker = redner
    position.set_by = membership
    position.save()
    abgleich.position_gespeichert(position, membership, redner_neu=redner_neu)

    # Abgeleiteter Vorbereitungsstatus: erster inhaltlicher Save
    if position.position != "open" or position.outcome or position.reasoning_encrypted:
        record_activity(organization, meeting, membership)

    return position_senden(position)


def _redner(organization: Organization, person_id: Any) -> Membership | None:
    """Wer redet: ein aktives Mitglied der Organisation; leer, wenn niemand vorgesehen ist."""
    if not person_id:
        return None
    kennung = uuid_param(str(person_id))
    redner = task_selectors.assignable_members(organization).filter(pk=kennung).first() if kennung else None
    if redner is None:
        raise PreparationError("Diese Person gehört nicht zur Organisation.")
    return redner


def position_senden(position: AgendaItemPosition) -> dict[str, Any]:
    """Position für Antwort und Echtzeit darstellen und an die offenen Vorbereitungen der Organisation schicken."""
    ergebnis = {
        **serialize_position(position),
        "set_by": position.set_by.user.get_display_name() if position.set_by else None,
    }
    paper = selectors.get_primary_paper_for_item(position.agenda_item)
    _broadcast(
        position.organization_id,
        {
            "type": "position",
            "event": "updated",
            "agenda_item_id": str(position.agenda_item_id),
            "position": ergebnis,
        },
        agenda_item_id=position.agenda_item_id,
        paper_id=paper.id if paper else None,
    )
    return ergebnis


# ---------------------------------------------------------------------------
# Sektion 2: Private Notiz
# ---------------------------------------------------------------------------


@transaction.atomic
def save_private_note(
    organization: Organization, agenda_item: OParlAgendaItem, membership: Membership, content: str
) -> AgendaPrivateNote:
    """Private Notiz des Mitglieds idempotent speichern."""
    note, _ = AgendaPrivateNote.objects.get_or_create(
        author=membership, agenda_item=agenda_item, defaults={"organization": organization}
    )
    set_encrypted(note, "content", content)
    note.save()
    if content.strip():
        record_activity(organization, agenda_item.meeting, membership)
    return note


# ---------------------------------------------------------------------------
# Sektion 3: Redebeitrag
# ---------------------------------------------------------------------------


@transaction.atomic
def save_speech_note(
    organization: Organization, agenda_item: OParlAgendaItem, membership: Membership, payload: Mapping[str, Any]
) -> AgendaSpeechNote:
    """
    Redebeitrag partiell speichern: title / content / estimated_duration / is_shared / linked_document.

    content enthält HTML (WYSIWYG) und wird auf die Positivliste des Editors reduziert
    (apps/work/sanitize.py); geteilte Redebeiträge gehen an andere Mitglieder.
    Ein verknüpftes Dokument wird VOR dem Anlegen geprüft (403 ohne Seiteneffekt).
    """
    linked_document = None
    if "linked_document" in payload and payload.get("linked_document"):
        linked_document = selectors.find_linkable_document(organization, membership, payload["linked_document"])
        if linked_document is None:
            raise PreparationError("Kein Zugriff auf dieses Dokument", status=403)

    # Zeile sperren wie bei save_position: gleichzeitige Teil-Saves dürfen sich nicht gegenseitig zurücksetzen
    note, _ = AgendaSpeechNote.objects.select_for_update().get_or_create(
        author=membership, agenda_item=agenda_item, defaults={"organization": organization}
    )
    if "content" in payload:
        set_encrypted(note, "content", sanitize_editor_html(payload.get("content") or ""))
    if "title" in payload:
        note.title = payload.get("title") or ""
    if "estimated_duration" in payload:
        with contextlib.suppress(TypeError, ValueError):
            note.estimated_duration = max(0, int(payload.get("estimated_duration") or 0))
    if "is_shared" in payload:
        note.is_shared = _truthy(payload.get("is_shared"))
    if "linked_document" in payload:
        note.linked_document = linked_document
    note.save()

    record_activity(organization, agenda_item.meeting, membership)
    return note


def delete_speech_note(membership: Membership, item_id: Any) -> None:
    """Eigenen Redebeitrag zu einem TOP löschen."""
    AgendaSpeechNote.objects.filter(author=membership, agenda_item_id=item_id).delete()


# ---------------------------------------------------------------------------
# Redebeitrag als Dokument (Issue #1861)
# ---------------------------------------------------------------------------

#: Dokumenttyp der Redebeiträge je Organisation (legt Work beim ersten Redebeitrag an)
REDE_TYP_SLUG = "redebeitrag"
REDE_TYP_NAME = "Redebeitrag"
#: Ordner auf der Wurzelebene der Dokumente; darunter ein Ordner je Sitzung („Rat, 20.02.2026“)
REDE_ORDNER = "Redebeiträge"
#: Längen wie ``DocumentFolder.name`` und ``AgendaSpeechNote.title``
ORDNERNAME_MAX = 100
REDE_TITEL_MAX = 200


def _rede_dokumenttyp(organization: Organization) -> Any:
    """Dokumenttyp „Redebeitrag“ (nicht einreichbar, ohne Freigabe); ausgeschaltet bleibt er ausgeschaltet."""
    from apps.work.motions.models import MotionType

    typ, _neu = MotionType.objects.get_or_create(
        organization=organization,
        slug=REDE_TYP_SLUG,
        defaults={
            "name": REDE_TYP_NAME,
            "description": "Redebeiträge aus der Sitzungsvorbereitung",
            "icon": "mic",
            "requires_approval": False,
            "is_submittable": False,
            "sort_order": 95,
        },
    )
    return typ if typ.is_active else None


def _ordner(organization: Organization, membership: Membership, name: str, parent: Any) -> Any:
    """
    Ordner dieses Namens unter ``parent`` (``None``: Wurzelebene), sonst neu. Der Name ist verschlüsselt gespeichert
    (#1695), deshalb wird im Speicher verglichen; „Nichtöffentliche Vorgänge“ kommt nie in Frage.
    """
    from apps.work.motions.models import DocumentFolder

    name = name[:ORDNERNAME_MAX]
    for ordner in DocumentFolder.objects.filter(organization=organization, parent=parent, sworn_in_only=False):
        if str(ordner.name or "").strip() == name:
            return ordner
    return DocumentFolder.objects.create(organization=organization, name=name, parent=parent, created_by=membership)


def _rede_titel(agenda_item: OParlAgendaItem) -> str:
    """Titel des Dokuments; bei nichtöffentlichen TOPs ohne den Titel des TOPs (er stünde sonst in der Ablage)."""
    nummer = f"TOP {agenda_item.number}" if agenda_item.number else "TOP"
    if agenda_item.public is False:
        return f"Redebeitrag zu {nummer} (nichtöffentlich)"
    return f"Redebeitrag zu {nummer}: {agenda_item.name or 'Ohne Titel'}"[:REDE_TITEL_MAX]


def _ist_rededokument(dokument: Any, membership: Membership) -> bool:
    """Von Work angelegtes Dokument dieser Person für ihren Redebeitrag."""
    typ = dokument.document_type
    return dokument.author_id == membership.pk and typ is not None and typ.slug == REDE_TYP_SLUG


@transaction.atomic
def create_speech_document(
    organization: Organization, agenda_item: OParlAgendaItem, membership: Membership
) -> tuple[AgendaSpeechNote, Any, bool]:
    """
    Redebeitrag als Dokument: (Redebeitrag, Dokument, neu angelegt).

    Legt bei Bedarf den Dokumenttyp „Redebeitrag“ und die Ordner „Redebeiträge“ / „<Sitzung>“ an, darin das Dokument
    der Person (Entwurf, sie ist Autorin und federführend), und verknüpft es als Redebeitrag des TOPs. Steht schon
    Text im bisherigen Redebeitrag, wird er in das Dokument übernommen; der bisherige Text bleibt unverändert
    gespeichert. Ist schon ein zugängliches Dokument verknüpft, bleibt es dabei (zweiter Klick legt nichts an).

    Sichtbar ist das Dokument nur für die Person; ist der Redebeitrag geteilt und darf sie Sichtbarkeiten ändern, für
    die Organisation. Nichtöffentliche TOPs bleiben immer privat.
    """
    from apps.work.motions.models import Motion

    note, _ = AgendaSpeechNote.objects.select_for_update().get_or_create(
        author=membership, agenda_item=agenda_item, defaults={"organization": organization}
    )
    vorhanden = note.linked_document
    if vorhanden is not None and vorhanden.status != "deleted" and vorhanden.can_access(membership):
        return note, vorhanden, False

    meeting = agenda_item.meeting
    ordner = _ordner(organization, membership, REDE_ORDNER, None)
    if meeting is not None:
        ordner = _ordner(organization, membership, sitzungsbezeichnung(meeting), ordner)
    dokument = Motion(
        organization=organization,
        author=membership,
        responsible=membership,
        title=_rede_titel(agenda_item),
        status="draft",
        visibility="private",
        motion_type="statement",
        document_type=_rede_dokumenttyp(organization),
        folder=ordner,
        related_meeting=meeting,
    )
    cast(Any, dokument).set_content_encrypted(sanitize_editor_html(decrypted(note, "content")))
    dokument.save()
    cast(Any, dokument).apply_default_checklist()

    note.linked_document = dokument
    note.save(update_fields=["linked_document", "updated_at"])
    # Erst nach dem Speichern: Die Rechte am Dokument prüfen Freigaben, die es vorher nicht gibt
    sync_speech_document_visibility(note, membership)
    record_activity(organization, agenda_item.meeting, membership)
    return note, dokument, True


def sync_speech_document_visibility(note: AgendaSpeechNote, membership: Membership) -> Any:
    """
    „Mit Organisation teilen“ am Redebeitrag schaltet die Sichtbarkeit des Dokuments mit, das Work dafür angelegt hat:
    geteilt für die Organisation, sonst privat. Nur mit dem Recht, Sichtbarkeiten zu ändern, nie bei
    nichtöffentlichen TOPs und nie bei Dokumenten, die für einzelne Personen freigegeben sind. Liefert das geänderte
    Dokument, sonst ``None``.
    """
    dokument = note.linked_document
    if dokument is None or not _ist_rededokument(dokument, membership) or note.agenda_item.public is False:
        return None
    if dokument.visibility not in ("private", "organization") or not cast(Any, dokument).can_share(membership):
        return None
    ziel = "organization" if note.is_shared else "private"
    if dokument.visibility == ziel:
        return None
    dokument.visibility = ziel
    dokument.save(update_fields=["visibility", "updated_at"])
    return dokument


def delete_private_member_notes(membership: Membership) -> int:
    """
    Nur für das Mitglied sichtbare Beiträge löschen (Issue #420).

    Wird beim Entfernen der Mitgliedschaft aufgerufen: nicht geteilte Redebeiträge und private
    Vorgangs-Kommentare sind persönliche Notizen. Geteilte Redebeiträge und für die Organisation
    sichtbare Kommentare bleiben mit geleertem Autor erhalten; private TOP-Notizen entfallen per
    Kaskade. Liefert die Anzahl gelöschter Einträge.
    """
    speeches, _ = AgendaSpeechNote.objects.filter(author=membership, is_shared=False).delete()
    comments, _ = PaperComment.objects.filter(author=membership, visibility="private").delete()
    return speeches + comments


# ---------------------------------------------------------------------------
# Sektion 4: Diskussions-Thread
# ---------------------------------------------------------------------------


def _visibility(value: object, choices: list[tuple[str, str]]) -> str:
    visibility = str(value) if value is not None else "organization"
    return visibility if visibility in dict(choices) else "organization"


@transaction.atomic
def create_thread_note(
    organization: Organization,
    meeting: OParlMeeting,
    agenda_item: OParlAgendaItem,
    membership: Membership,
    payload: Mapping[str, Any],
    *,
    kennung: Any = None,
    e2e_inhalt: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Beitrag im Diskussions-Thread eines TOPs anlegen.

    ``e2e_inhalt`` (Issue #1697): Ende-zu-Ende verschlüsselter Beitrag aus dem Browser mit dessen ``kennung``; der
    Inhalt bleibt leer, die Sichtbarkeit ist immer die Organisation. ``e2e_ort`` hält die Vorlage bzw. den TOP fest, an
    die der Browser ihn gebunden hat (bleibt beim Umhängen nach einer Neuveröffentlichung im RIS stehen).

    TOP MIT Vorlage: PaperComment (im gesamten Beratungsverlauf sichtbar);
    TOP OHNE Vorlage: org-lokale AgendaItemNote. Liefert den serialisierten Beitrag;
    nicht-private Beiträge werden gebroadcastet.
    """
    content = str(payload.get("content", "")).strip()
    if not content and e2e_inhalt is None:
        raise PreparationError("Content required")
    is_decision = _truthy(payload.get("is_decision", False))
    visibility = _visibility(payload.get("visibility", "organization"), AgendaItemNote.VISIBILITY_CHOICES)
    if e2e_inhalt is not None:
        visibility = "organization"
    extra: dict[str, Any] = {"e2e_inhalt": e2e_inhalt}
    if kennung is not None:
        extra["id"] = kennung

    paper = selectors.get_primary_paper_for_item(agenda_item)
    if paper:
        comment = PaperComment(
            paper=paper,
            organization=organization,
            author=membership,
            visibility=visibility,
            is_recommendation=is_decision,
            e2e_ort=paper.pk if e2e_inhalt is not None else None,
            **extra,
        )
        set_encrypted(comment, "content", content)
        comment.save(force_insert=True)
        serialized = serialize_paper_comment_as_note(comment, membership)
    else:
        note = AgendaItemNote(
            organization=organization,
            agenda_item=agenda_item,
            author=membership,
            visibility=visibility,
            is_decision=is_decision,
            e2e_ort=agenda_item.pk if e2e_inhalt is not None else None,
            **extra,
        )
        set_encrypted(note, "content", content)
        note.save(force_insert=True)
        serialized = serialize_agenda_note(note, membership)

    record_activity(organization, meeting, membership)

    # Private Beiträge NICHT broadcasten — sie sind nur für den Autor sichtbar;
    # der Autor erhält das Objekt über die Antwort.
    if visibility != "private":
        _broadcast(
            organization.id,
            {"type": "comment", "event": "created", "agenda_item_id": str(agenda_item.id), "comment": serialized},
            agenda_item_id=agenda_item.id,
            paper_id=paper.id if paper else None,
        )
    return serialized


def delete_thread_note(membership: Membership, note_id: Any) -> bool:
    """Eigenen Thread-Beitrag löschen (Alt-Notiz ODER PaperComment); ``False``, wenn nichts gefunden."""
    note = AgendaItemNote.objects.filter(id=note_id, author=membership).first()
    if note is not None:
        agenda_item_id = note.agenda_item_id
        organization_id = note.organization_id
        note.delete()
        _broadcast(
            organization_id,
            {"type": "comment", "event": "deleted", "comment_id": str(note_id)},
            agenda_item_id=agenda_item_id,
        )
        return True
    return delete_paper_comment(membership, note_id)


def create_paper_comment(
    organization: Organization, paper: OParlPaper, membership: Membership, payload: Mapping[str, Any]
) -> PaperComment:
    """Kommentar zu einer Vorlage anlegen (gremienübergreifend); nicht-private werden gebroadcastet."""
    content = str(payload.get("content", "")).strip()
    if not content:
        raise PreparationError("Content required")
    visibility = _visibility(payload.get("visibility", "organization"), PaperComment.VISIBILITY_CHOICES)
    is_recommendation = _truthy(payload.get("is_recommendation", False))

    comment = PaperComment(
        paper=paper,
        organization=organization,
        author=membership,
        visibility=visibility,
        is_recommendation=is_recommendation,
    )
    set_encrypted(comment, "content", content)
    comment.save()

    if visibility != "private":
        _broadcast(
            organization.id,
            {"type": "comment", "event": "created", "comment": serialize_paper_comment_as_note(comment, membership)},
            paper_id=paper.id,
        )
    return comment


def delete_paper_comment(membership: Membership, comment_id: Any) -> bool:
    """Eigenen Vorlagen-Kommentar löschen; ``False``, wenn nicht gefunden."""
    comment = PaperComment.objects.filter(id=comment_id, author=membership).first()
    if comment is None:
        return False
    paper_id = comment.paper_id
    organization_id = comment.organization_id
    comment.delete()
    _broadcast(
        organization_id,
        {"type": "comment", "event": "deleted", "comment_id": str(comment_id)},
        paper_id=paper_id,
    )
    return True


# ---------------------------------------------------------------------------
# Sektion 5: Ergänzende Dokumente
# ---------------------------------------------------------------------------


def resolve_paper_anchor(agenda_item: OParlAgendaItem, paper_id: object) -> tuple[OParlPaper | None, bool]:
    """
    Vorlagen-Anker validieren: Die Vorlage muss tatsächlich von diesem TOP beraten werden
    (sonst könnte man beliebige Papers verknüpfen). Liefert (paper, share_across_committees).

    Geteilt ist jede Anlage an einem TOP, der eine Vorlage berät: Sie gilt für die Vorlage und steht in jedem Gremium
    der Organisation, das sie berät (#1875). Eine Wahl gibt es nicht mehr; ``share_across_committees`` aus älteren
    Aufrufen bleibt ohne Wirkung.
    """
    papers = {str(p.id): p for p in selectors.papers_of_item(agenda_item)}
    return (papers.get(str(paper_id)) if paper_id else None), bool(papers)


def _safe_link_url(url: str) -> bool:
    """Nur http(s)-Adressen (kein ``javascript:``, ``data:`` u. Ä.)."""
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and bool(parts.netloc)


@transaction.atomic
def add_document_link(
    organization: Organization,
    meeting: OParlMeeting,
    agenda_item: OParlAgendaItem,
    membership: Membership,
    payload: Mapping[str, Any],
) -> AgendaSupplementaryDocument:
    """Link (oder OParl-Referenz) als ergänzendes Dokument anlegen."""
    title = str(payload.get("title", "")).strip()
    if not title:
        raise PreparationError("Titel erforderlich")
    # Verweise nur als http(s)-Adresse; hochgeladene Dateien laufen über add_document_upload
    url = str(payload.get("url", "")).strip()
    if not _safe_link_url(url):
        raise PreparationError("Bitte eine Adresse mit http:// oder https:// angeben.")
    # Die Längen begrenzte früher die Spalte; verschlüsselt ist sie ein Textfeld (#1695)
    if len(title) > (AgendaSupplementaryDocument._meta.get_field("title").max_length or 255):
        raise PreparationError("Der Titel ist zu lang.")
    if len(url) > (AgendaSupplementaryDocument._meta.get_field("url").max_length or 200):
        raise PreparationError("Die Adresse ist zu lang.")
    paper, share_across = resolve_paper_anchor(agenda_item, payload.get("paper_id"))
    doc = AgendaSupplementaryDocument.objects.create(
        organization=organization,
        added_by=membership,
        agenda_item=agenda_item,
        paper=paper,
        share_across_committees=share_across,
        document_type="link",
        title=title,
        url=url,
        description=payload.get("description", ""),
    )
    record_activity(organization, meeting, membership)
    return doc


@transaction.atomic
def add_document_upload(
    organization: Organization,
    agenda_item: OParlAgendaItem,
    membership: Membership,
    uploaded_file: UploadedFile[Any] | None,
    *,
    title: str,
    paper_id: object,
    description: str,
) -> AgendaSupplementaryDocument:
    """Datei-Upload (max. 50 MB) als ergänzendes Dokument anlegen."""
    if not uploaded_file:
        raise PreparationError("Keine Datei")
    if not title:
        title = uploaded_file.name or ""
    try:
        validate_upload(uploaded_file, allowed=DOCUMENTS, max_bytes=MAX_UPLOAD_BYTES, bezeichnung="Datei")
    except ValidationError as exc:
        raise PreparationError(exc.messages[0]) from exc
    paper, share_across = resolve_paper_anchor(agenda_item, paper_id)
    doc = AgendaSupplementaryDocument.objects.create(
        organization=organization,
        added_by=membership,
        agenda_item=agenda_item,
        paper=paper,
        share_across_committees=share_across,
        document_type="file",
        title=title,
        file=uploaded_file,
        filename=uploaded_file.name or "",
        mime_type=uploaded_file.content_type or "",
        file_size=uploaded_file.size or 0,
        description=description,
    )
    record_activity(organization, agenda_item.meeting, membership)
    return doc


@transaction.atomic
def delete_document(membership: Membership, doc_id: Any) -> bool:
    """Eigenes ergänzendes Dokument samt Datei löschen; ``False``, wenn nicht gefunden."""
    doc = AgendaSupplementaryDocument.objects.filter(id=doc_id, added_by=membership).first()
    if doc is None:
        return False
    if doc.file:
        doc.file.delete(save=False)
    doc.delete()
    return True


# ---------------------------------------------------------------------------
# Datei-Anmerkungen
# ---------------------------------------------------------------------------


def add_file_annotation(
    organization: Organization, membership: Membership, anchor: dict[str, Any], payload: Mapping[str, Any]
) -> tuple[dict[str, Any], int]:
    """Seitenbezogene Anmerkung an einer PDF anlegen; liefert (serialisierte Anmerkung, Gesamtzahl am Anker)."""
    content = str(payload.get("content") or "").strip()
    if not content:
        raise PreparationError("Inhalt erforderlich")
    try:
        page = max(1, int(payload.get("page") or 1))
    except (TypeError, ValueError):
        page = 1

    annotation = FileAnnotation(organization=organization, author=membership, page=page, **anchor)
    set_encrypted(annotation, "content", content)
    annotation.save()
    count = selectors.count_file_annotations(organization, anchor)
    return serialize_file_annotation(annotation, membership), count


def delete_file_annotation(organization: Organization, membership: Membership, annotation_id: Any) -> bool:
    """Anmerkung löschen — nur der Autor (403), fremde Organisationen sehen sie nicht (``False`` → 404)."""
    annotation = FileAnnotation.objects.filter(id=annotation_id, organization=organization).first()
    if annotation is None:
        return False
    if annotation.author_id != membership.id:
        raise PreparationError("Nur der Autor darf löschen", status=403)
    annotation.delete()
    return True


def create_agenda_task(
    organization: Organization, agenda_item: OParlAgendaItem, membership: Membership, payload: Mapping[str, Any]
) -> Task:
    """
    Aufgabe aus einem TOP der Sitzungsvorbereitung (#856).

    Titel (Pflicht), optional Zuständige:r (aktives Mitglied der eigenen Organisation, kein Gastzugang) und
    Fälligkeit. Die Aufgabe ist für die Organisation sichtbar und mit TOP und Sitzung verknüpft. Geschrieben wird
    über das Aufgaben-Modul (``create_task``: Aktivitätsprotokoll, Ereignis bzw. Benachrichtigung bei Zuweisung an
    andere). Ohne Zuständige:n gilt wie im Aufgabenboard die anlegende Person.
    """
    titel = text_param(payload.get("title"))
    if not titel:
        raise PreparationError("Bitte einen Titel für die Aufgabe angeben.")
    if len(titel) > MAX_TASK_TITLE:
        raise PreparationError("Der Titel ist zu lang (höchstens 200 Zeichen).")

    zustaendig = None
    if payload.get("assigned_to"):
        zustaendig_id = uuid_param(payload.get("assigned_to"))
        if zustaendig_id:
            zustaendig = task_selectors.assignable_members(organization).filter(id=zustaendig_id).first()
        if zustaendig is None:
            raise PreparationError("Die zuständige Person gehört nicht zur Organisation.")

    faellig = None
    if payload.get("due_date"):
        faellig = date_param(payload.get("due_date"))
        if faellig is None:
            raise PreparationError("Bitte ein gültiges Datum für die Fälligkeit angeben.")

    task = Task(title=titel, visibility="organization", due_date=faellig, assigned_to=zustaendig)
    return task_services.create_task(task, organization, membership, related_agenda_item=agenda_item)
