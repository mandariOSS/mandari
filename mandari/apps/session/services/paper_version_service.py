# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fassungen von Vorlagen (Issue #226): sichern, anzeigen und wiederherstellen.

Wann entsteht eine Fassung?
- Bei jedem Workflow-Übergang: Der Signal-Hook in ``signals.py`` ruft ``record_transition`` bei
  jedem Statuswechsel der Vorlage – ob Freigabelauf, Mitzeichnung, Terminierung oder
  Bearbeiten-Formular. Der Workflow-Code selbst bleibt unberührt.
- Bei jedem erfassten Beratungsergebnis (``record_consultation``). „Angenommen“ in der
  entscheidenden Beratung kennzeichnet die beschlossene Fassung – genau eine je Vorlage; ohne TOP
  nur an einer freigegebenen Vorlage.
- Von Hand („Fassung sichern“, ``snapshot``).

Eine Fassung hält Texte, Angaben und die Anlagen mit ihrem Inhalt fest (``SessionPaperVersionFile``
verweist auf den gespeicherten Inhalt, nicht auf die Anlage). Wiederherstellen legt eine neue
Fassung an und ist nur im Entwurf möglich (``RESTORE_STATUSES``).

Sichtbarkeit (``version_visible``, ``entry_visible``): nie weiter als die Vorlage bzw. Anlage heute
und nie weiter als zum Zeitpunkt der Fassung. Anlagen, die inzwischen gelöscht sind, sehen nur
Berechtigte für nichtöffentliche Vorlagen.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Set
from dataclasses import dataclass, field
from typing import Any, cast

from django.db import transaction
from django.db.models import Max, Prefetch, Q, QuerySet
from django.utils import timezone

from apps.session import audit
from apps.session.models import (
    SessionAgendaItem,
    SessionConsultation,
    SessionFile,
    SessionFileVersion,
    SessionOrganization,
    SessionPaper,
    SessionPaperVersion,
    SessionPaperVersionFile,
    SessionPerson,
    SessionUser,
)
from apps.session.rechte.pruefung import als_zugriff, darf
from apps.session.services import file_service, file_version_service
from apps.session.services.agenda_service import RELEASED_PAPER_STATUSES

logger = logging.getLogger(__name__)

_log_event = cast(Any, audit).log_event

Version = SessionPaperVersion
Entry = SessionPaperVersionFile

#: Nur im Entwurf lässt sich eine Fassung wiederherstellen. Nach der Freigabe ändert sich eine
#: Vorlage über eine Neufassung (Unternummer) oder nach Zurückweisung wieder im Entwurf.
RESTORE_STATUSES = frozenset({"draft"})

#: Ab der Vorlage zur Freigabe ist der Inhalt einer Vorlage (Texte, Angaben, Anlagen) festgeschrieben:
#: Mitzeichnung und Freigabe beziehen sich auf genau den vorgelegten Stand. In der Prüfung entsteht eine
#: Änderung nach der Zurückweisung im Entwurf (erneutes Vorlegen baut die Mitzeichnungskette neu auf),
#: nach der Freigabe als Neufassung (Unternummer) oder nach Zurückziehen und erneutem Freigabelauf.
CONTENT_LOCKED_STATUSES = frozenset({"review", "approved", "scheduled", "completed", "withdrawn"})
CONTENT_LOCKED_MESSAGE = (
    "Ab der Vorlage zur Freigabe lassen sich Inhalt und Anlagen der Vorlage nicht mehr ändern – Mitzeichnung "
    "und Freigabe beziehen sich auf diesen Stand. In der Prüfung die Vorlage bitte zurückweisen lassen und im "
    "Entwurf ändern; nach der Freigabe eine Neufassung (Unternummer) anlegen oder die Vorlage zurückziehen und "
    "erneut zur Freigabe vorlegen."
)


def content_locked(paper: SessionPaper | None) -> bool:
    """Ist der Inhalt der Vorlage festgeschrieben (in Prüfung, freigegeben, terminiert, abgeschlossen, zurückgezogen)?"""
    return paper is not None and paper.status in CONTENT_LOCKED_STATUSES


#: Felder, die „Wiederherstellen“ aus der Fassung übernimmt. Nicht dabei: Nummer (unveränderlich),
#: Status (Workflow) und Ö/NÖ (Sichtbarkeitsentscheidung, keine Inhaltsfrage).
RESTORED_FIELDS = (
    "name",
    "paper_type",
    "date",
    "deadline",
    "main_text",
    "resolution_text",
    "content_html",
    "has_financial_impact",
    "financial_impact_note",
)
#: Verknüpfungen in ``details`` (Schlüssel -> Modell), ebenfalls wiederherstellbar
RESTORED_RELATIONS: dict[str, type[SessionOrganization] | type[SessionPerson]] = {
    "main_organization": SessionOrganization,
    "lead_department": SessionOrganization,
    "originator_organization": SessionOrganization,
    "originator_person": SessionPerson,
}

#: Beratungsergebnis, das eine Vorlage beschließt
RESOLVED_RESULT = "approved"


class RestoreRefusedError(Exception):
    """Wiederherstellen nicht möglich (nutzerfreundliche Meldung)."""


# =============================================================================
# Stand einer Vorlage erfassen
# =============================================================================


def _named(obj: Any, name: str) -> dict[str, str] | None:
    return {"id": str(obj.pk), "name": name} if obj is not None else None


def _details(paper: SessionPaper) -> dict[str, Any]:
    person = paper.originator_person
    parent = paper.parent_paper
    return {
        "main_organization": _named(paper.main_organization, getattr(paper.main_organization, "name", "")),
        "lead_department": _named(paper.lead_department, getattr(paper.lead_department, "name", "")),
        "originator_organization": _named(
            paper.originator_organization, getattr(paper.originator_organization, "name", "")
        ),
        "originator_person": _named(person, person.display_name if person is not None else ""),
        "parent": (
            {"reference": parent.reference, "relation": paper.get_relation_type_display()}
            if parent is not None
            else None
        ),
    }


def _fields(paper: SessionPaper) -> dict[str, Any]:
    return {
        "name": paper.name,
        "reference": paper.reference,
        "paper_type": paper.paper_type,
        "is_public": paper.is_public,
        "is_confidential": paper.is_confidential,
        "status": paper.status,
        "date": paper.date,
        "deadline": paper.deadline,
        "main_text": paper.main_text,
        "resolution_text": paper.resolution_text,
        # Dokument aus dem Vorlageneditor (Issue #150)
        "content_html": paper.content_html,
        "has_financial_impact": paper.has_financial_impact,
        "financial_impact_note": paper.financial_impact_note,
        "details": _details(paper),
    }


def _entries(paper: SessionPaper) -> list[dict[str, Any]]:
    """Anlagen der Vorlage mit ihrem aktuellen Inhalt (Bestand wird dabei nachträglich erfasst)."""
    files = paper.files.order_by("created_at", "pk").prefetch_related(
        Prefetch("versions", queryset=SessionFileVersion.objects.select_related("blob").order_by("-number"))
    )
    entries = []
    for position, session_file in enumerate(files):
        current = file_version_service.ensure_current_version(session_file, list(session_file.versions.all()))
        blob = current.blob if current is not None else None
        entries.append(
            {
                "attachment_id": session_file.pk,
                "file_version_number": session_file.version,
                "blob": blob,
                "name": session_file.name,
                "mime_type": session_file.mime_type,
                "size": blob.size if blob is not None else session_file.size,
                "sha256": blob.sha256 if blob is not None else "",
                "is_public": session_file.is_public,
                "is_confidential": session_file.is_confidential,
                "position": position,
            }
        )
    return entries


def _fingerprint(fields: dict[str, Any], entries: list[dict[str, Any]]) -> str:
    # Ohne Dokument aus dem Vorlageneditor (Issue #150) und ohne die Stufe „vertraulich“ (Issue #774) bleibt der
    # Fingerabdruck wie zuvor
    nur_mit_wert = ("content_html", "is_confidential")
    payload = {
        "fields": {
            key: value for key, value in fields.items() if key != "status" and not (key in nur_mit_wert and not value)
        },
        "files": [
            [str(e["attachment_id"]), e["sha256"], e["name"], e["is_public"], *(["v"] if e["is_confidential"] else [])]
            for e in entries
        ],
    }
    raw = json.dumps(payload, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def current_fingerprint(paper: SessionPaper) -> str:
    """Fingerabdruck des aktuellen Stands (Texte, Angaben, Anlagen – ohne Status)."""
    return _fingerprint(_fields(paper), _entries(paper))


def snapshot(
    paper: SessionPaper,
    *,
    trigger: str,
    user: SessionUser | None = None,
    note: str = "",
    previous_status: str = "",
    agenda_item: SessionAgendaItem | None = None,
    restored_from: SessionPaperVersion | None = None,
    is_resolved: bool = False,
) -> SessionPaperVersion:
    """Aktuellen Stand der Vorlage als neue, unveränderliche Fassung sichern."""
    with transaction.atomic():
        # Nummern je Vorlage fortlaufend: Zeile der Vorlage sperren, bis die Fassung steht
        list(SessionPaper.objects.select_for_update().filter(pk=paper.pk).values_list("pk", flat=True))
        number = (Version.objects.filter(paper=paper).aggregate(m=Max("number"))["m"] or 0) + 1
        fields = _fields(paper)
        entries = _entries(paper)
        version = Version.objects.create(
            tenant_id=paper.tenant_id,
            paper=paper,
            number=number,
            trigger=trigger,
            note=note[:300],
            previous_status=previous_status,
            is_resolved=is_resolved,
            agenda_item=agenda_item,
            restored_from=restored_from,
            fingerprint=_fingerprint(fields, entries),
            created_by=user,
            **fields,
        )
        Entry.objects.bulk_create([Entry(version=version, **entry) for entry in entries])
    return version


def _actor(tenant_id: Any) -> SessionUser | None:
    """Auslösende Person aus dem laufenden Request oder Befehl (wie das Audit-Log); None bei Hintergrundläufen."""
    return cast("SessionUser | None", cast(Any, audit).handelnde_person(tenant_id))


def _safely[T](action: Callable[[], T]) -> T | None:
    """
    Automatische Fassungen dürfen den Workflow nie aufhalten: Scheitert das Sichern (etwa ein
    Speicherfehler), läuft der Übergang weiter und der Fehler landet im Log.
    """
    try:
        with transaction.atomic():
            return action()
    except Exception:
        logger.exception("Fassung der Vorlage konnte nicht gesichert werden.")
        return None


def _status_label(status: str) -> str:
    return str(dict(SessionPaper._meta.get_field("status").choices or []).get(status, status))


def record_transition(paper: SessionPaper, previous_status: str) -> SessionPaperVersion | None:
    """Fassung bei einem Workflow-Übergang (Statuswechsel) – aufgerufen vom Signal-Hook."""
    note = f"{_status_label(previous_status)} → {_status_label(paper.status)}"
    return _safely(
        lambda: snapshot(
            paper,
            trigger=Version.TRIGGER_TRANSITION,
            user=_actor(paper.tenant_id),
            note=note,
            previous_status=previous_status,
        )
    )


def _decisive(paper: SessionPaper, consultation: SessionConsultation | None) -> bool:
    """Entscheidet diese Beratung abschließend? Ohne Beratungsstation: wenn die Vorlage keine entscheidende hat."""
    if consultation is not None:
        return bool(consultation.authoritative or consultation.role == "decision")
    return not paper.consultations.filter(Q(authoritative=True) | Q(role="decision")).exists()


def record_consultation(
    paper: SessionPaper,
    *,
    result: str,
    result_label: str,
    consultation: SessionConsultation | None = None,
    agenda_item: SessionAgendaItem | None = None,
) -> SessionPaperVersion | None:
    """
    Fassung zu einem erfassten Beratungsergebnis. „Angenommen“ in der entscheidenden Beratung
    kennzeichnet die beschlossene Fassung, sofern die Vorlage noch keine hat.

    Ein Ergebnis ohne TOP (von Hand an der Station) kennzeichnet nur an einer freigegebenen Vorlage: Die
    Kennzeichnung ist unveränderlich und je Vorlage einmalig, ein Ergebnis an einem Entwurf nähme sie der
    späteren Entscheidung des Gremiums. Die Fassung selbst entsteht in jedem Fall.
    """

    def record() -> SessionPaperVersion:
        # Frisch aus der Datenbank und unter der Sperre der Vorlage (``_safely`` hält die Transaktion): Das Objekt am
        # TOP bzw. an der Station kann älter sein als der gespeicherte Stand, und die Freigabe darf zwischen der
        # Prüfung unten und der Fassung nicht zurückgezogen werden. ``snapshot`` sperrt dieselbe Zeile danach erneut.
        current = SessionPaper.objects.select_for_update(of=("self",)).get(pk=paper.pk)
        parts = [result_label]
        if consultation is not None:
            parts.append(f"{consultation.organization.name} ({consultation.get_role_display()})")
        if agenda_item is not None:
            start = timezone.localtime(agenda_item.meeting.start)
            parts.append(f"Sitzung vom {start:%d.%m.%Y}, TOP {agenda_item.number}")
        resolved = (
            result == RESOLVED_RESULT
            and _decisive(current, consultation)
            and (agenda_item is not None or current.status in RELEASED_PAPER_STATUSES)
            and not Version.objects.filter(paper=current, is_resolved=True).exists()
        )
        return snapshot(
            current,
            trigger=Version.TRIGGER_CONSULTATION,
            user=_actor(current.tenant_id),
            note=" · ".join(parts),
            agenda_item=agenda_item,
            is_resolved=resolved,
        )

    return _safely(record)


# =============================================================================
# Sichtbarkeit
# =============================================================================


def paper_visible(permissions: Set[str], paper: SessionPaper) -> bool:
    """Vorlage sichtbar? Dieselbe Regel wie Liste und Detailseite (zentrale Prüfung, #773)."""
    return darf(permissions, "vorlage.sehen", paper)


def _noe(permissions: Set[str], paper: SessionPaper) -> bool:
    """Sieht die Person das Nichtöffentliche dieser Vorlage (auch frühere nichtöffentliche Fassungen)?"""
    return als_zugriff(permissions).sieht_noe_vorlage(paper)


def version_visible(permissions: Set[str], paper: SessionPaper, version: SessionPaperVersion) -> bool:
    """
    Fassung sichtbar? Wie die Vorlage heute und wie zum Zeitpunkt der Fassung. Eine Fassung aus vertraulicher Zeit
    bleibt dem Kreis der Vorlage vorbehalten, auch wenn die Stufe inzwischen aufgehoben ist (Issue #774).
    """
    if not paper_visible(permissions, paper):
        return False
    if version.is_confidential:
        return als_zugriff(permissions).kreis.vorlage_benannt(paper.pk)
    return bool(version.is_public) or _noe(permissions, paper)


def current_attachments(paper: SessionPaper, entries: list[SessionPaperVersionFile]) -> dict[Any, SessionFile]:
    """Heute noch vorhandene Anlagen der Vorlage zu den Einträgen (Kennung -> Anlage)."""
    ids = {entry.attachment_id for entry in entries}
    if not ids:
        return {}
    files = SessionFile.objects.filter(tenant_id=paper.tenant_id, paper=paper, pk__in=ids).select_related("paper")
    return {session_file.pk: session_file for session_file in files}


def entry_visible(
    permissions: Set[str],
    paper: SessionPaper,
    version: SessionPaperVersion,
    entry: SessionPaperVersionFile,
    attachments: dict[Any, SessionFile],
) -> bool:
    """
    Anlage einer Fassung sichtbar? Wie die Anlage heute (``file_service.file_visible``) und wie
    zum Zeitpunkt der Fassung; ist die Anlage inzwischen gelöscht, nur mit dem NÖ-Recht. War die Anlage vertraulich
    (Issue #774), sieht sie nur deren Kreis – nach dem Löschen niemand mehr, denn mit ihr geht auch der Kreis.
    """
    if not version_visible(permissions, paper, version):
        return False
    non_public = _noe(permissions, paper)
    session_file = attachments.get(entry.attachment_id)
    if session_file is None:
        return non_public and not entry.is_confidential
    if not file_service.file_visible(permissions, session_file):
        return False
    if entry.is_confidential:
        return als_zugriff(permissions).kreis.anlage_benannt(session_file.pk)
    return bool(entry.is_public) or non_public


def versions_for(permissions: Set[str], paper: SessionPaper) -> QuerySet[SessionPaperVersion]:
    """Fassungen einer sichtbaren Vorlage nach :func:`version_visible`, als Abfrage."""
    qs = Version.objects.filter(paper=paper)
    if not _noe(permissions, paper):
        qs = qs.filter(is_public=True)
    if not als_zugriff(permissions).kreis.vorlage_benannt(paper.pk):
        qs = qs.filter(is_confidential=False)
    return qs


def visible_versions(permissions: Set[str], paper: SessionPaper) -> list[SessionPaperVersion]:
    """Fassungen der Vorlage, die diese Berechtigungen sehen dürfen (neueste zuerst)."""
    if not paper_visible(permissions, paper):
        return []
    qs = versions_for(permissions, paper).select_related("created_by__user", "restored_from")
    return list(qs.order_by("-number"))


@dataclass
class VersionEntries:
    """Sichtbare Anlagen einer Fassung samt der heute noch vorhandenen Anlagen."""

    entries: list[SessionPaperVersionFile]
    attachments: dict[Any, SessionFile] = field(default_factory=dict)


def visible_entries(permissions: Set[str], paper: SessionPaper, version: SessionPaperVersion) -> VersionEntries:
    entries = list(version.files.select_related("blob").order_by("position"))
    attachments = current_attachments(paper, entries)
    return VersionEntries(
        entries=[e for e in entries if entry_visible(permissions, paper, version, e, attachments)],
        attachments=attachments,
    )


def detail_context(paper: SessionPaper, permissions: Set[str]) -> dict[str, Any]:
    """Kurzüberblick für die Seitenleiste der Vorlage: Anzahl, neueste und beschlossene Fassung."""
    qs = versions_for(permissions, paper)
    latest = qs.order_by("-number").first()
    return {
        "version_latest": latest,
        "version_resolved": qs.filter(is_resolved=True).first() if latest is not None else None,
        "version_can_save": "edit_papers" in permissions,
    }


# =============================================================================
# Wiederherstellen
# =============================================================================


def restore_blocker(paper: SessionPaper) -> str | None:
    """Grund, warum sich gerade keine Fassung wiederherstellen lässt; None, wenn es geht."""
    if paper.status not in RESTORE_STATUSES:
        return (
            f"Wiederherstellen ist nur im Entwurf möglich (aktuell: {paper.get_status_display()}). "
            "Nach der Freigabe entsteht eine Änderung als Neufassung (Unternummer)."
        )
    return None


#: Hinweise nach einer Wiederherstellung (``RestoreResult.hints``): Art -> Kennungen statt Namen
HINT_RELATION_GONE = "angabe_fehlt"
HINT_CONTENT_GONE = "inhalt_fehlt"
HINT_RECREATED = "wieder_angelegt"
HINT_KEPT = "behalten"


@dataclass
class RestoreResult:
    version: SessionPaperVersion
    notes: list[str]
    #: dieselben Hinweise nur mit Art und Kennungen (für die Quittung eines Befehls, ohne Namen)
    hints: list[dict[str, Any]] = field(default_factory=list)


def restore_notes(version: SessionPaperVersion, hints: list[dict[str, Any]]) -> list[str]:
    """
    Hinweise einer Wiederherstellung als Sätze für die Oberfläche, aus Art und Kennungen (``RestoreResult.hints``).

    Namen kommen aus der Fassung (Angaben, Anlagen der Fassung) bzw. aus den heutigen Anlagen der Vorlage.
    """
    details = version.details or {}
    entries = {str(entry.pk): entry.name for entry in version.files.all()}
    kept_ids = [pk for hint in hints if hint.get("art") == HINT_KEPT for pk in hint.get("anlagen", [])]
    kept = {str(pk): name for pk, name in SessionFile.objects.filter(pk__in=kept_ids).values_list("pk", "name")}
    notes: list[str] = []
    for hint in hints:
        art = hint.get("art")
        if art == HINT_RELATION_GONE:
            value = details.get(str(hint.get("feld"))) or {}
            notes.append(f"„{value.get('name', '')}“ gibt es nicht mehr – die bisherige Angabe bleibt.")
        elif art == HINT_CONTENT_GONE:
            name = entries.get(str(hint.get("anlage")), "")
            notes.append(f"„{name}“: Der Inhalt ist nicht mehr vorhanden und wurde nicht wiederhergestellt.")
        elif art == HINT_RECREATED:
            notes.append(
                f"„{entries.get(str(hint.get('anlage')), '')}“ wurde wieder angelegt – nichtöffentlich, bitte prüfen."
            )
        elif art == HINT_KEPT:
            names = [kept.get(str(pk), "") for pk in hint.get("anlagen", [])]
            notes.append("Später hinzugefügte Anlagen bleiben erhalten: " + ", ".join(f"„{name}“" for name in names))
    return notes


def _restore_relations(paper: SessionPaper, details: dict[str, Any], hints: list[dict[str, Any]]) -> None:
    for key, model in RESTORED_RELATIONS.items():
        value = details.get(key)
        if value is None:
            setattr(paper, key, None)
            continue
        obj = model.objects.filter(tenant_id=paper.tenant_id, pk=value.get("id")).first()
        if obj is None:
            hints.append({"art": HINT_RELATION_GONE, "feld": key})
            continue
        setattr(paper, key, obj)


def _restore_files(
    paper: SessionPaper,
    version: SessionPaperVersion,
    *,
    user: SessionUser | None,
    hints: list[dict[str, Any]],
    permissions: Set[str] | None = None,
) -> None:
    """
    Anlagen aus der Fassung zurückholen. Mit ``permissions`` nur Anlagen, die die Person sehen
    darf – nichtöffentliche bleiben ohne NÖ-Recht unberührt und werden nicht genannt.
    """
    note = f"Wiederhergestellt aus Fassung {version.number} der Vorlage"
    current = {session_file.pk: session_file for session_file in paper.files.select_related("paper")}
    entries = list(version.files.select_related("blob").order_by("position"))
    if permissions is not None:
        entries = [e for e in entries if entry_visible(permissions, paper, version, e, current)]
        current = {pk: f for pk, f in current.items() if file_service.file_visible(permissions, f)}
    for entry in entries:
        blob = entry.blob
        if blob is None or not blob.is_available:
            hints.append({"art": HINT_CONTENT_GONE, "anlage": str(entry.pk)})
            continue
        session_file = current.get(entry.attachment_id)
        if session_file is not None:
            file_version_service.restore_content(
                session_file, blob, user=user, name=entry.name, mime_type=entry.mime_type, note=note
            )
            continue
        file_version_service.recreate_attachment(
            paper,
            entry.attachment_id,
            blob,
            user=user,
            name=entry.name,
            mime_type=entry.mime_type,
            note=note,
            is_confidential=entry.is_confidential,
        )
        hints.append({"art": HINT_RECREATED, "anlage": str(entry.pk)})
    in_version = set(version.files.values_list("attachment_id", flat=True))
    kept = [str(pk) for pk in current if pk not in in_version]
    if kept:
        hints.append({"art": HINT_KEPT, "anlagen": kept})


def restore(
    paper: SessionPaper,
    version: SessionPaperVersion,
    *,
    user: SessionUser | None,
    permissions: Set[str] | None = None,
) -> RestoreResult:
    """
    Fassung als neue Fassung wiederherstellen – die Historie bleibt unberührt.

    1. Weicht der aktuelle Stand von der letzten Fassung ab, wird er vorher gesichert.
    2. Texte, Angaben und Anlagen-Inhalte kommen aus der Fassung; gelöschte Anlagen werden
       nichtöffentlich wieder angelegt, später hinzugefügte bleiben erhalten.
    3. Der Stand danach wird als neue Fassung „Wiederherstellung“ gesichert.
    """
    blocker = restore_blocker(paper)
    if blocker:
        raise RestoreRefusedError(blocker)
    if version.paper_id != paper.pk:
        raise RestoreRefusedError("Die Fassung gehört zu einer anderen Vorlage.")
    hints: list[dict[str, Any]] = []
    from apps.session import hub_events

    # Drehscheibe (Issue #534): Angaben und Anlagen der wiederhergestellten Fassung
    with transaction.atomic(), hub_events.track(paper.tenant) as tracked:
        # Vorlage sperren und frisch lesen: Wiederhergestellt wird nur im Entwurf, und Status, Ö/NÖ und Vermerke
        # bleiben, wie sie gespeichert sind – nicht wie die Anfrage sie vorher gelesen hat (ein gleichzeitiges
        # Vorlegen oder Nichtöffentlich-Setzen würde sonst zurückgeschrieben)
        paper.refresh_from_db(
            from_queryset=SessionPaper.objects.select_for_update(of=("self",)).select_related("tenant")
        )
        blocker = restore_blocker(paper)
        if blocker:
            raise RestoreRefusedError(blocker)
        tracked.paper(paper)
        latest = Version.objects.filter(paper=paper).order_by("-number").first()
        if latest is None or latest.fingerprint != current_fingerprint(paper):
            snapshot(
                paper,
                trigger=Version.TRIGGER_BACKUP,
                user=user,
                note=f"Stand vor der Wiederherstellung von Fassung {version.number}",
            )
        for name in RESTORED_FIELDS:
            setattr(paper, name, getattr(version, name))
        _restore_relations(paper, version.details or {}, hints)
        paper.save()
        _restore_files(paper, version, user=user, hints=hints, permissions=permissions)
        restored = snapshot(
            paper,
            trigger=Version.TRIGGER_RESTORE,
            user=user,
            note=f"Wiederhergestellt aus Fassung {version.number}",
            restored_from=version,
        )
        _log_event(
            "update",
            paper,
            user=user,
            changes={"fassung_wiederhergestellt": version.number, "neue_fassung": restored.number},
        )
    return RestoreResult(version=restored, notes=restore_notes(version, hints), hints=hints)


def save_manually(paper: SessionPaper, *, user: SessionUser | None, note: str) -> SessionPaperVersion:
    """„Fassung sichern“: aktuellen Stand von Hand festhalten (mit Audit-Eintrag)."""
    version = snapshot(paper, trigger=Version.TRIGGER_MANUAL, user=user, note=note.strip())
    _log_event("create", version, user=user, changes={"fassung": version.number, "bemerkung": version.note})
    return version
