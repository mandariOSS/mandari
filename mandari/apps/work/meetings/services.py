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
    serialize_agenda_note,
    serialize_file_annotation,
    serialize_paper_comment_as_note,
    serialize_position,
    set_encrypted,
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

    Nur die übergebenen Felder position / position_text / is_final / reasoning / outcome werden geändert. Der
    Freitext ``position_text`` gilt nur für die Position „Andere“ (``other``) und fällt bei jeder anderen weg.
    Liefert das Antwort-Payload (ohne ``success``) und sendet den Echtzeit-Broadcast.
    """
    if "position" in payload and payload["position"] not in dict(AgendaItemPosition.POSITION_CHOICES):
        raise PreparationError("Ungültige Position")
    if "outcome" in payload and payload["outcome"] not in dict(AgendaItemPosition.OUTCOME_CHOICES):
        raise PreparationError("Ungültiges Ergebnis")
    eigene_position = str(payload.get("position_text") or "").strip()
    if len(eigene_position) > AgendaItemPosition.POSITION_TEXT_MAX:
        raise PreparationError(f"Die eigene Position hat höchstens {AgendaItemPosition.POSITION_TEXT_MAX} Zeichen.")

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
    position.set_by = membership
    position.save()

    # Abgeleiteter Vorbereitungsstatus: erster inhaltlicher Save
    if position.position != "open" or position.outcome or position.reasoning_encrypted:
        record_activity(organization, meeting, membership)

    result = {**serialize_position(position), "set_by": membership.user.get_display_name()}
    paper = selectors.get_primary_paper_for_item(agenda_item)
    _broadcast(
        organization.id,
        {"type": "position", "event": "updated", "agenda_item_id": str(agenda_item.id), "position": result},
        agenda_item_id=agenda_item.id,
        paper_id=paper.id if paper else None,
    )
    return result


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


def resolve_paper_anchor(
    agenda_item: OParlAgendaItem, paper_id: object, share_flag: object
) -> tuple[OParlPaper | None, bool]:
    """
    Vorlagen-Anker validieren: Die Vorlage muss tatsächlich von diesem TOP beraten werden
    (sonst könnte man beliebige Papers verknüpfen). Liefert (paper, share_across_committees).
    """
    if not paper_id:
        return None, False
    papers = {str(p.id): p for p in selectors.papers_of_item(agenda_item)}
    paper = papers.get(str(paper_id))
    if paper is None:
        return None, False
    return paper, _truthy(share_flag)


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
    paper, share_across = resolve_paper_anchor(
        agenda_item, payload.get("paper_id"), payload.get("share_across_committees", False)
    )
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
    share_flag: object,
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
    paper, share_across = resolve_paper_anchor(agenda_item, paper_id, share_flag)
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
