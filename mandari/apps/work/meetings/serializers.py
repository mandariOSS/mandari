# SPDX-License-Identifier: AGPL-3.0-or-later
"""
JSON-Darstellungen der Sitzungsvorbereitung (Issue #160, Service-Layer).

Reine Funktionen ohne Datenbankzugriff: Sie bilden Modelle auf die Strukturen ab, die
die API-Antworten, die Echtzeit-Broadcasts und die Alpine-Komponente ``vorbereitung``
(``frontend/alpine/prepare-meeting.ts``) erwarten. Werden von Views und Services
gemeinsam genutzt, damit Antwort und Broadcast identisch bleiben.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import TYPE_CHECKING, Any, cast

from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from apps.common.formatting import member_name
from apps.work.sanitize import sanitize_editor_html
from hub.ris import dokumentreihenfolge

if TYPE_CHECKING:
    from apps.tenants.models import Membership, Organization
    from apps.work.tasks.models import Task
    from insight_core.models import OParlFile, OParlMeeting

    from .models import (
        AgendaItemNote,
        AgendaItemPosition,
        AgendaSpeechNote,
        AgendaSupplementaryDocument,
        FileAnnotation,
        MeetingPreparation,
        PaperComment,
    )
    from .selectors import PreparationData, PreparedItem

TRUE_VALUES = (True, "true", "1", "on")


def decrypted(obj: object, field: str) -> str:
    """Entschlüsselten Wert eines ``EncryptedTextField`` lesen (``get_<feld>_decrypted``)."""
    return str(getattr(obj, f"get_{field}_decrypted")())


def set_encrypted(obj: object, field: str, value: str) -> None:
    """Wert eines ``EncryptedTextField`` verschlüsselt setzen (``set_<feld>_encrypted``)."""
    getattr(obj, f"set_{field}_encrypted")(value)


def is_pdf_file(mime_type: str | None, *names: str | None) -> bool:
    """PDF-Erkennung wie im RIS-Bereich: MIME-Typ, ersatzweise Dateiendung."""
    if (mime_type or "").split(";")[0].strip().lower() == "application/pdf":
        return True
    return any(str(n or "").lower().endswith(".pdf") for n in names)


# ---------------------------------------------------------------------------
# Diskussions-Thread
# ---------------------------------------------------------------------------


def e2e_angaben(eintrag: Any, art: str, ort: Any) -> dict[str, Any] | None:
    """
    Verschlüsselter Beitrag für den Browser (Issue #1697): Ereignis im Matrix-Format, Art, Stelle und Autor. Die
    Oberfläche prüft gegen die Stelle, an der sie den Beitrag zeigt, nicht gegen diese Angabe.

    ``umgehaengt``: Der Beitrag hängt nach einer Neuveröffentlichung im RIS an einem Nachfolger, verschlüsselt war er an
    ``von`` (``e2e_ort``). Der Browser zeigt ihn nur, wenn ``von`` mit der Stelle im Klartext übereinstimmt, und nennt
    dann die Stelle aus dem Klartext (ADR-Nachtrag vom 05.12.2026).
    """
    from apps.work.e2e.dienste import ereignis_fuer
    from apps.work.e2e.models import matrix_kennung

    ereignis = ereignis_fuer(eintrag, eintrag.organization_id)
    if ereignis is None:
        return None
    autor = matrix_kennung(eintrag.author_id) if eintrag.author_id else ""
    angaben = {"ereignis": ereignis, "art": art, "ort": str(ort), "kommentar": str(eintrag.pk), "autor": autor}
    gebunden = getattr(eintrag, "e2e_ort", None)
    if gebunden is not None and str(gebunden) != str(ort):
        angaben["umgehaengt"] = {"von": str(gebunden)}
    return angaben


def serialize_paper_comment_as_note(comment: PaperComment, membership: Membership) -> dict[str, Any]:
    """
    PaperComment im Format des TOP-Diskussions-Threads serialisieren.

    ARCHITEKTUR: PaperComment ist DER Thread für TOPs mit Vorlage.
    is_recommendation und is_decision heißen im UI (Etappe 2) einheitlich
    "Position der Fraktion" — beide Flags bleiben im Backend erhalten.
    """
    return {
        "id": str(comment.id),
        "content": decrypted(comment, "content"),
        # Ende-zu-Ende verschlüsselt (Issue #1697): der Browser entschlüsselt und füllt ``content``
        "e2e": e2e_angaben(comment, "vorgang", comment.paper_id),
        "is_decision": comment.is_recommendation,
        "is_recommendation": comment.is_recommendation,
        "is_pinned": False,
        "author": member_name(comment.author),
        "organization": comment.organization.name,
        "is_own": comment.author == membership,
        "is_own_org": comment.organization_id == membership.organization_id,
        "created_at": comment.created_at.isoformat(),
        "visibility": comment.visibility,
        "visibility_display": comment.get_visibility_display(),
        "origin": None,
        "source": "paper_comment",
    }


def serialize_paper_comment(comment: PaperComment, membership: Membership) -> dict[str, Any]:
    """PaperComment für die Vorlagen-Kommentar-API (gremienübergreifend)."""
    return {
        "id": str(comment.id),
        "content": decrypted(comment, "content"),
        "e2e": e2e_angaben(comment, "vorgang", comment.paper_id),
        "visibility": comment.visibility,
        "visibility_display": comment.get_visibility_display(),
        "is_recommendation": comment.is_recommendation,
        "author": member_name(comment.author),
        "organization": comment.organization.name,
        "is_own": comment.author == membership,
        "is_own_org": comment.organization == membership.organization,
        "created_at": comment.created_at.isoformat(),
    }


def serialize_agenda_note(
    note: AgendaItemNote, membership: Membership, origin_meeting: OParlMeeting | None = None
) -> dict[str, Any]:
    """AgendaItemNote für den Diskussions-Thread serialisieren."""
    origin = None
    if origin_meeting is not None:
        label = str(cast(Any, origin_meeting).get_display_name())
        if origin_meeting.start:
            label = f"{label}, {timezone.localtime(origin_meeting.start).strftime('%d.%m.%Y')}"
        origin = {"meeting_id": str(origin_meeting.id), "label": label}
    return {
        "id": str(note.id),
        "content": decrypted(note, "content"),
        "e2e": e2e_angaben(note, "notiz", note.agenda_item_id),
        "is_decision": note.is_decision,
        "is_recommendation": note.is_decision,
        "is_pinned": note.is_pinned,
        "author": member_name(note.author),
        "is_own": note.author == membership,
        "created_at": note.created_at.isoformat(),
        "visibility": note.visibility,
        "visibility_display": note.get_visibility_display(),
        "origin": origin,
        "source": "agenda_note",
    }


# ---------------------------------------------------------------------------
# Position, Redebeitrag, Anmerkungen
# ---------------------------------------------------------------------------


def serialize_position(position: AgendaItemPosition | None) -> dict[str, Any]:
    """Org-weite Position eines TOPs (leere Standardwerte, wenn noch keine existiert)."""
    if position is None:
        return {
            "position": "open",
            "position_display": "Noch offen",
            "position_text": "",
            "is_final": False,
            "reasoning": "",
            "outcome": "",
            "outcome_display": "",
            **serialize_durchlauf(None),
        }
    return {
        "position": position.position,
        "position_display": position.position_anzeige,
        "position_text": decrypted(position, "position_text"),
        "is_final": position.is_final,
        "reasoning": decrypted(position, "reasoning"),
        "outcome": position.outcome,
        "outcome_display": position.get_outcome_display() if position.outcome else "",
        **serialize_durchlauf(position),
    }


def serialize_durchlauf(position: AgendaItemPosition | None) -> dict[str, Any]:
    """
    Was die Abläufe der Vorlage beitragen (Issue #1839): wer redet, die vorgeschlagene Position aus der letzten Beratung,
    die Herkunft des Ergebnisses und der Hinweis auf eine Abweichung.
    """
    from apps.work.durchlauf.position import herkunft

    vorschlag = None
    if position is not None and position.carry_state == "open" and position.carried_from is not None:
        quelle = position.carried_from
        vorschlag = {
            "position": quelle.position,
            "position_display": quelle.position_anzeige,
            "reasoning": decrypted(quelle, "reasoning"),
            "source": herkunft(quelle),
        }
    return {
        "speaker": str(position.speaker_id) if position is not None and position.speaker_id else "",
        "carried": vorschlag,
        "outcome_source": position.outcome_source if position is not None else "",
        "deviation": position is not None and position.deviation == "open",
    }


def linked_document_ref(note: AgendaSpeechNote | None, membership: Membership | None) -> dict[str, Any] | None:
    """
    Verweis auf das als Redebeitrag verknüpfte Dokument, für alle Ausgaben derselbe.

    Den Titel gibt es nur mit aktuellem Zugriff. Die Verknüpfung wird beim Setzen geprüft; danach kann die
    Freigabe entzogen oder das Dokument privat gestellt worden sein. Dann bleibt nur die Kennung mit
    ``access: False``, und die Oberfläche zeigt „Dokument ohne Zugriff“.
    """
    doc = note.linked_document if note is not None else None
    if doc is None:
        return None
    if membership is not None and doc.can_access(membership):
        return {"id": str(doc.id), "title": doc.title}
    return {"id": str(doc.id), "title": None, "access": False}


def serialize_speech_note(note: AgendaSpeechNote | None, membership: Membership) -> dict[str, Any]:
    """Redebeitrag inkl. aufgelöstem linked_document-Inhalt (read-only, can_access-geprüft)."""
    if note is None:
        return {
            "content": "",
            "title": "",
            "estimated_duration": 0,
            "is_shared": False,
            "linked_document": None,
            "content_readonly": False,
        }
    content = decrypted(note, "content")
    readonly = False
    doc = note.linked_document
    linked = linked_document_ref(note, membership)
    if doc is not None and linked is not None:
        # Ohne Zugriff (z. B. entzogene Freigabe) bleibt die Verknüpfung sichtbar, der Inhalt nicht
        content = decrypted(doc, "content") if linked.get("access", True) else ""
        readonly = True
    return {
        # Redetext ist Editor-HTML: nur die Positivliste geht an den Client (auch Altbestand)
        "content": sanitize_editor_html(content),
        "title": note.title,
        "estimated_duration": note.estimated_duration,
        "is_shared": note.is_shared,
        "linked_document": linked,
        "content_readonly": readonly,
    }


def has_speech_content(note: AgendaSpeechNote | None) -> bool:
    """
    Gilt der eigene Redebeitrag als vorhanden?

    Leere Einträge (ohne Titel, Text, Dauer und verknüpftes Dokument) zählen nicht: Das Öffnen eines TOPs hat bis
    #887 solche Einträge angelegt. Sie bleiben in der Datenbank unverändert, werden nur nicht als Redebeitrag gezeigt.
    """
    if note is None:
        return False
    if note.title or note.estimated_duration or note.linked_document_id:
        return True
    return bool(strip_tags(decrypted(note, "content")).strip())


def serialize_shared_speech(note: AgendaSpeechNote) -> dict[str, Any]:
    """Geteilter Redebeitrag eines anderen Mitglieds (Autor + bereinigter Inhalt)."""
    return {
        "author": member_name(note.author),
        "content": sanitize_editor_html(decrypted(note, "content")),
    }


def serialize_agenda_task(task: Task, org_slug: str, *, darf_abhaken: bool) -> dict[str, Any]:
    """
    Aufgabe aus einem TOP für den Reiter „Aufgaben“ der neuen Vorbereitung (#856); Link öffnet sie im Board.

    ``darf_abhaken``: Das Mitglied darf die Aufgabe bearbeiten (``tasks.services.can_edit_task``) und sie damit wie
    auf der Karte im Board als erledigt markieren.
    """
    return {
        "id": str(task.id),
        "title": task.title,
        "assignee": member_name(task.assigned_to) if task.assigned_to_id else "",
        "due": task.due_date.strftime("%d.%m.%Y") if task.due_date else "",
        "done": bool(task.is_completed),
        "canToggle": darf_abhaken,
        "url": f"{reverse('work:tasks', kwargs={'org_slug': org_slug})}?open={task.id}",
    }


def serialize_file_annotation(annotation: FileAnnotation, membership: Membership) -> dict[str, Any]:
    """FileAnnotation für die Kommentarspur der PDF-Vorschau serialisieren."""
    return {
        "id": str(annotation.id),
        "page": annotation.page,
        "content": decrypted(annotation, "content"),
        "author": member_name(annotation.author),
        "is_own": annotation.author_id == membership.id,
        "created_at": annotation.created_at.isoformat(),
    }


# ---------------------------------------------------------------------------
# Ergänzende Dokumente
# ---------------------------------------------------------------------------


def preview_info(doc: AgendaSupplementaryDocument) -> dict[str, Any]:
    """
    Vorschau-Informationen einer Anlage (Muster RIS-Inline-Vorschau).

    PDF-Uploads werden über die geprüfte Download-View eingebettet im iframe angezeigt
    (Anmerkungs-Anker "doc"), OParl-Referenzen über den file_proxy (Anmerkungs-Anker "oparl").
    """
    if doc.document_type == "file" and doc.file and is_pdf_file(doc.mime_type, doc.filename, doc.title):
        return {
            "is_pdf": True,
            "preview_kind": "doc",
            "preview_id": str(doc.id),
            "preview_url": f"{doc.display_url}?vorschau=1",
        }
    if doc.document_type == "oparl" and doc.oparl_file_id:
        f = doc.oparl_file
        if f is not None and is_pdf_file(f.mime_type, f.file_name, f.name):
            return {
                "is_pdf": True,
                "preview_kind": "oparl",
                "preview_id": str(f.id),
                "preview_url": reverse("insight_core:insight:file_proxy", args=[f.id]),
            }
    return {"is_pdf": False, "preview_kind": None, "preview_id": None, "preview_url": ""}


def serialize_new_document(doc: AgendaSupplementaryDocument) -> dict[str, Any]:
    """Antwort nach dem Anlegen einer Anlage (Link oder Upload)."""
    return {
        "id": str(doc.id),
        "title": doc.title,
        "url": doc.display_url,
        "document_type": doc.document_type,
        "paper_id": str(doc.paper_id) if doc.paper_id else None,
        "share_across_committees": doc.share_across_committees,
        "annotations": 0,
        **preview_info(doc),
    }


def serialize_document(doc: AgendaSupplementaryDocument, agenda_item_id: Any, annotations: int) -> dict[str, Any]:
    """Anlage in der Dokumentenliste eines TOPs (inkl. Anmerkungs-Zähler und Herkunft)."""
    return {
        "id": str(doc.id),
        "title": doc.title,
        "url": doc.display_url,
        "document_type": doc.document_type,
        "description": doc.description,
        "added_by": member_name(doc.added_by),
        "created_at": doc.created_at.isoformat(),
        "paper_id": str(doc.paper_id) if doc.paper_id else None,
        "share_across_committees": doc.share_across_committees,
        "is_from_other_item": doc.agenda_item_id != agenda_item_id,
        "annotations": annotations,
        **preview_info(doc),
    }


# ---------------------------------------------------------------------------
# Sitzungsliste / Kalender
# ---------------------------------------------------------------------------


def serialize_calendar_event(meeting: OParlMeeting, org_slug: str) -> dict[str, Any]:
    """Sitzung als FullCalendar-Ereignis."""
    org_name = ""
    try:
        orgs = meeting.organizations.all()
        if orgs:
            org_name = orgs[0].name or ""
    except Exception:  # noqa: BLE001 — fehlerhafte Gremienzuordnung darf den Kalender nicht brechen
        pass
    return {
        "id": str(meeting.id),
        # Eigener Name oder Gremium, nicht „Sitzung“: Manche RIS nennen jede Sitzung so (Issue #1508)
        "title": meeting.bezeichnung(),
        "start": meeting.start.isoformat() if meeting.start else None,
        "end": meeting.end.isoformat() if meeting.end else None,
        "url": f"/work/{org_slug}/meetings/{meeting.id}/",
        "extendedProps": {"committee": org_name, "cancelled": meeting.cancelled},
        "color": "#ef4444" if meeting.cancelled else None,
    }


# ---------------------------------------------------------------------------
# Vorbereitungsseite: Konfiguration der Alpine-Komponente ``vorbereitung``
# ---------------------------------------------------------------------------


def _serialize_ris_file(f: OParlFile, annotation_counts: dict[Any, int]) -> dict[str, Any]:
    return {
        "id": str(f.id),
        "name": f.name or f.file_name or "Dokument",
        "url": f.access_url or f.download_url,
        "previewUrl": reverse("insight_core:insight:file_proxy", args=[f.id]),
        "mimeType": f.mime_type or "",
        "isPdf": is_pdf_file(f.mime_type, f.file_name, f.name),
        "size": f.size_human,
        "pageCount": f.page_count or 0,
        "annotations": annotation_counts.get(f.id, 0),
    }


def _ris_files_of(entry: PreparedItem, withdrawn_items: Collection[Any] = ()) -> list[OParlFile]:
    """
    RIS-Dateien eines TOPs: direkt am Punkt, dann die der Vorlagen, jede Gruppe Hauptdokument vor den Anlagen der
    Reihe nach (``hub.ris.dokumentreihenfolge``); jede Datei einmal. Ein zurückgenommener TOP zeigt
    keine (auch nicht über die Vorlage), gelöschte und zurückgenommene Dateien fehlen, ebenso Dateien der Vorlagen,
    die an einem zurückgenommenen TOP hängen (``withdrawn_items``): Die Seite gäbe sonst ihre Originaladresse aus.
    """
    if entry.item.withdrawn_by_publisher:
        return []
    seen: set[Any] = set()
    files: list[OParlFile] = []
    vorlagen = [f for p in entry.papers for f in dokumentreihenfolge.ordnen(p.files.all(), p)]
    for f in [*dokumentreihenfolge.ordnen(entry.files), *vorlagen]:
        if f.id in seen or f.deleted or (f.agenda_item_id and f.agenda_item_id in withdrawn_items):
            continue
        seen.add(f.id)
        files.append(f)
    return files


def _durchlauf_im_top(position: AgendaItemPosition | None) -> dict[str, Any]:
    angaben = serialize_durchlauf(position)
    return {
        "speaker": angaben["speaker"],
        "carried": angaben["carried"],
        "outcomeSource": angaben["outcome_source"],
        "deviation": angaben["deviation"],
    }


def serialize_prepared_item(
    entry: PreparedItem, index: int, data: PreparationData, membership: Membership | None = None
) -> dict[str, Any]:
    """
    Ein TOP mit allen Sektionen für ``vorbereitung`` (Feldnamen sind Vertrag mit dem Frontend).

    ``membership`` ist das Mitglied, für das die Seite entsteht: Der Titel eines als Redebeitrag verknüpften
    Dokuments erscheint nur mit dessen aktuellem Zugriff (ohne Angabe nie).
    """
    item = entry.item
    position = entry.position
    speech = entry.own_speech
    paper = entry.primary_paper
    # Nach einer Neuveröffentlichung nicht zuzuordnen oder nicht mehr auf der Tagesordnung (Issue #547)
    hinweis = None if item.deletion_label else data.ris_hinweise.get(item.id)
    return {
        "id": str(item.id),
        "number": item.number or str(index + 1),
        "name": item.name or "Ohne Titel",
        # Öffentlicher oder nichtöffentlicher Teil der Tagesordnung (Gliederung der TOP-Liste, #856)
        "isPublic": bool(item.public),
        # Im RIS-Bestand gelöscht oder zurückgezogen (Issue #524): Hinweis statt Fehler, die Arbeitsdaten bleiben
        "withdrawn": item.deletion_label or (hinweis.titel if hinweis else ""),
        "withdrawnHint": hinweis.text if hinweis else "",
        # Position (org-weit)
        "position": position.position if position else "open",
        # Eigene Position bei „Andere“ (Freitext)
        "positionText": decrypted(position, "position_text") if position else "",
        "isFinal": position.is_final if position else False,
        "reasoning": decrypted(position, "reasoning") if position else "",
        "outcome": position.outcome if position else "",
        "setBy": position.set_by.user.get_display_name() if position and position.set_by else None,
        # Abläufe der Vorlage (Issue #1839): Redner, Vorschlag aus der letzten Beratung, Ergebnis aus dem RIS
        **_durchlauf_im_top(position),
        # Positionen derselben Org aus anderen Gremien zur selben Vorlage
        "crossPositions": data.cross_positions.get(item.id, []),
        # Private Notiz (pro User)
        "privateNote": decrypted(entry.private_note, "content") if entry.private_note else "",
        # Redebeitrag (pro User)
        "hasSpeechNote": has_speech_content(speech),
        "speechTitle": speech.title if speech else "",
        "speechContent": sanitize_editor_html(decrypted(speech, "content")) if speech else "",
        "speechDuration": speech.estimated_duration if speech else 0,
        "speechShared": speech.is_shared if speech else False,
        "speechLinkedDocument": linked_document_ref(speech, membership),
        "sharedSpeeches": [serialize_shared_speech(s) for s in entry.shared_speeches],
        # Vorlage
        "paper": {
            "id": str(paper.id),
            "name": paper.name or "Ohne Titel",
            "reference": paper.reference or "",
            "paperType": paper.paper_type or "",
            "consultationCount": getattr(paper, "_prefetched_consultation_count", 0),
            "consultations": data.consultations_by_paper.get(paper.id, []),
        }
        if paper
        else None,
        "hasFiles": entry.has_files,
        # Erst die Dateien direkt am TOP (Issue #1528), dann die der Vorlagen; jede Datei einmal
        "files": [
            _serialize_ris_file(f, data.file_annotation_counts)
            for f in _ris_files_of(entry, data.withdrawn_file_items)
            if f.access_url or f.download_url
        ],
        # Dokumente (TOP-Anhänge + geteilte Vorlagen-Anhänge)
        "documents": [
            {
                "id": str(d.id),
                "title": d.title,
                "url": d.display_url,
                "type": d.document_type,
                "addedBy": member_name(d.added_by),
                "paperId": str(d.paper_id) if d.paper_id else None,
                "sharedAcrossCommittees": d.share_across_committees,
            }
            for d in entry.documents
        ],
        # Alias für Altbestand im Template (documentLinks)
        "documentLinks": [
            {"id": str(d.id), "title": d.title, "url": d.display_url}
            for d in entry.documents
            if d.document_type == "link"
        ],
        "notesCount": len(entry.notes),
    }


def _e2e_aktiv(organization: Organization, membership: Membership | None) -> bool:
    from apps.work.e2e import dienste

    return bool(membership is not None and dienste.ist_aktiv(organization) and dienste.darf_teilnehmen(membership))


def sitzungsbezeichnung(meeting: OParlMeeting) -> str:
    """
    „Rat, 12.03.2026“: Gremium bzw. Name der Sitzung und Datum. Der Browser verschlüsselt sie mit jedem Beitrag am TOP
    (Issue #1697): Nach einem Umhängen im RIS nennt die Herkunftszeile so auch die Sitzung, denn Punkte wie
    „Mitteilungen der Verwaltung“ heißen in jeder Sitzung gleich.
    """
    name = meeting.get_display_name()
    if meeting.start is None:
        return name
    return f"{name}, {timezone.localdate(meeting.start):%d.%m.%Y}"


def build_prepare_config(
    *,
    organization: Organization,
    meeting: OParlMeeting,
    preparation: MeetingPreparation | None,
    data: PreparationData,
    current_user_name: str,
    account_id: str,
    membership: Membership | None = None,
) -> dict[str, Any]:
    """
    Ein JSON-Objekt für den Client (``json_script`` im Template) — keine String-Interpolation in JS.

    ``membership``: das Mitglied, für das die Seite entsteht (Zugriff auf ein verknüpftes Dokument).
    ``preparation``: ``None``, solange niemand etwas zur Sitzung gespeichert hat (die Seite legt sie nicht an).

    ``accountId`` (Kennung des Kontos, nie der Name) und ``orgId`` trennen die Sicherung ungespeicherter Eingaben im
    Browser je Konto und Organisation (#854, frontend/js/eingaben-sicherung.ts): Dieselbe Ratssitzung wird in jeder
    Organisation getrennt vorbereitet.
    """
    from .models import AgendaItemPosition

    return {
        "orgSlug": organization.slug,
        # Ende-zu-Ende-Verschlüsselung der Diskussion (Issue #1697): aktiv = diese Person schreibt nur verschlüsselt
        "e2e": {"aktiv": _e2e_aktiv(organization, membership), "org": organization.slug},
        "meetingId": str(meeting.id),
        # Für den Klartext verschlüsselter Beiträge am TOP: Gremium und Datum („Rat, 12.03.2026“, Issue #1697)
        "sitzung": sitzungsbezeichnung(meeting),
        "orgId": str(organization.id),
        "accountId": account_id,
        "currentUser": current_user_name,
        "positionLabels": {code: str(label) for code, label in AgendaItemPosition.POSITION_CHOICES},
        "outcomeLabels": {code: str(label) for code, label in AgendaItemPosition.OUTCOME_CHOICES if code},
        "orgNotes": (decrypted(preparation, "notes") if preparation is not None else "") or "",
        "items": [
            serialize_prepared_item(entry, idx, data, membership) for idx, entry in enumerate(data.prepared_items)
        ],
        "urls": {
            "summary": reverse(
                "work:meeting_summary", kwargs={"org_slug": organization.slug, "meeting_id": meeting.id}
            ),
        },
    }
