# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Niederschrift-Workflow für das Session RIS (Issue #31).

Zentrale Logik für:
- Anlegen des Protokolls je Sitzung (TOP-Struktur kommt aus der Tagesordnung,
  Teilnehmerverzeichnis aus der Anwesenheitserfassung)
- Statusübergänge Entwurf -> Prüfung -> genehmigt -> veröffentlicht
  (Genehmigungsvermerk in der Folgesitzung, Verknüpfung mit deren TOP „Genehmigung der
  Niederschrift“) bzw. – je Mandant einstellbar – Prüfung -> veröffentlicht ohne
  Genehmigungsschritt (Issue #318)
- Veröffentlichen und Zurücknehmen der öffentlichen Fassung (OParl, Bürgerportal, Issue #318)
- Niederschrift-PDF in Ö-Fassung und interner NÖ-Fassung (gemeinsame
  PDF-Bausteine aus apps/common, amtlicher Briefkopf), mit Berichtigungen
"""

import dataclasses
import logging
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Any, cast

from django.db import transaction
from django.template.loader import render_to_string
from django.utils import timezone

from apps.common.feldverschluesselung import pks_wo, sortiert
from apps.common.params import uuid_param
from apps.common.pdf import html_to_pdf
from apps.session import audit
from apps.session.models import (
    SessionAgendaItem,
    SessionAttendance,
    SessionMeeting,
    SessionProtocol,
    SessionProtocolCorrection,
    SessionTenant,
)
from apps.session.rechte.kreis import Kreis, kreis_von
from apps.session.services import agenda_service, dokumentvorlagen, four_eyes_service, voting_service

logger = logging.getLogger(__name__)

# Erlaubte Statusübergänge (Workflow-Guard): Aktion -> (mögliche Ausgangsstatus, Zielstatus)
#: Recht zum Veröffentlichen und Zurücknehmen (Zurückweisen und Genehmigen: „Niederschriften genehmigen“)
VEROEFFENTLICHEN = "niederschrift.veroeffentlichen"

TRANSITIONS = {
    "submit": (("draft",), "review"),
    "reject": (("review",), "draft"),
    "approve": (("review",), "approved"),
    "publish": (("approved",), "published"),
    # Rücknahme der Veröffentlichung (Issue #318): die Niederschrift bleibt genehmigt und gesperrt
    "unpublish": (("published",), "approved"),
}

#: Felder, die ein Workflow-Schritt schreibt: nie den Inhalt und nie den Verweis auf die öffentliche Fassung.
#: Was der Schritt nicht ändert, bleibt, wie es in der Datenbank steht.
WORKFLOW_FIELDS = (
    "status",
    "review_requested_by",
    "review_requested_at",
    "approved_by",
    "approved_on_behalf_of",
    "approved_at",
    "approval_mode",
    "approval_meeting",
    "approval_agenda_item",
    "approval_note",
    "published_at",
    "updated_at",
)
#: Felder, die das Bearbeiten des allgemeinen Teils schreibt (ohne Status, Vermerke und Dateiverweis)
EDIT_FIELDS = ("content", "chair_name", "recorder_name", "updated_at")

#: Folgesitzungen, deren TOPs zur Genehmigung angeboten werden
APPROVAL_MEETINGS_LIMIT = 10
#: Stichworte eines TOP „Genehmigung der Niederschrift“
APPROVAL_ITEM_KEYWORDS = ("niederschrift", "protokoll")


class WorkflowError(Exception):
    """Workflow-Schritt nicht möglich; die Meldung ist für die Oberfläche formuliert."""

    def __init__(self, user_message: str) -> None:
        super().__init__(user_message)
        #: fester, für Nutzer formulierter Text – nur diesen in Antworten ausgeben
        self.user_message = user_message


@dataclass(frozen=True)
class Schritt:
    """Ausgang eines Workflow-Schritts: Aktion, neuer Status, vertretene Person und ob eine öffentliche Fassung entstand."""

    action: str
    status: str
    vertreten: Any = None
    oeffentliche_fassung: bool = False
    #: Status vor dem Schritt, gelesen unter derselben Sperre wie der Übergang
    vorher: str = ""

    @property
    def meldung(self) -> str:
        """Erfolgsmeldung für die Oberfläche."""
        return step_message(self.action, vertreten=self.vertreten, oeffentliche_fassung=self.oeffentliche_fassung)


def step_message(action: str, *, vertreten: Any = None, oeffentliche_fassung: bool = False) -> str:
    """Erfolgsmeldung eines Workflow-Schritts; in einer Vertretung mit der vertretenen Person."""
    vermerk = f" (in Vertretung für {vertreten.user.email})" if vertreten else ""
    if action == "submit":
        return "Protokoll wurde zur Prüfung gegeben."
    if action == "reject":
        return f"Protokoll wurde mit Anmerkungen zurück in den Entwurf gegeben{vermerk}."
    if action == "approve":
        return f"Niederschrift wurde genehmigt{vermerk}. Ergebnis, Stimmen und Texte sind jetzt schreibgeschützt."
    if action == "publish":
        if not oeffentliche_fassung:
            return (
                f"Niederschrift wurde veröffentlicht{vermerk}. Die Sitzung ist nichtöffentlich – "
                "es entsteht keine öffentliche Fassung."
            )
        return f"Öffentliche Fassung der Niederschrift wurde veröffentlicht{vermerk} (OParl und Bürgerportal)."
    return f"Veröffentlichung wurde zurückgenommen{vermerk}. Die öffentliche Fassung ist aus OParl und Bürgerportal entfernt."


def lock_protocol(protocol: SessionProtocol) -> None:
    """
    Sitzung und Niederschrift bis zum Ende der Transaktion sperren und die Niederschrift frisch lesen.

    Bearbeiten, Workflow-Schritte und die Erneuerung der öffentlichen Fassung nehmen dieselben Sperren in derselben
    Reihenfolge: erst die Sitzung (wie Cockpit und Abstimmungserfassung), dann die Niederschrift. So laufen sie
    nacheinander, und jeder Schritt prüft Status, Bearbeitungsvermerk und Dateiverweis am gespeicherten Stand statt
    an dem, den die Anfrage vorher gelesen hat. Nur die eigene Zeile (``of=("self",)``), nicht Sitzung und Mandant.
    """
    from apps.session.services import cockpit_service

    cockpit_service.lock_meeting(protocol.meeting_id)
    protocol.refresh_from_db(
        from_queryset=SessionProtocol.objects.select_for_update(of=("self",)).select_related(
            "meeting__tenant", "meeting__organization"
        )
    )


def get_or_create_protocol(meeting: SessionMeeting, created_by=None) -> tuple[SessionProtocol, bool]:
    """Protokoll zu einer Sitzung anlegen (falls noch nicht vorhanden)."""
    protocol = getattr(meeting, "protocol", None)
    if protocol is not None:
        return protocol, False
    from apps.session import hub_events

    # Drehscheibe (Issue #535): Entwurf der Niederschrift (ris.meeting.changed mit protocol, intern)
    with hub_events.track(meeting.tenant) as tracked:
        tracked.protocol(meeting)
        protocol = SessionProtocol.objects.create(
            meeting=meeting,
            created_by=created_by,
            content=_initial_content(meeting),
        )
    return protocol, True


def _initial_content(meeting: SessionMeeting) -> str:
    """Vorbefüllter Rahmen für den allgemeinen Teil der Niederschrift."""
    start_local = timezone.localtime(meeting.start)
    lines = [
        f"Niederschrift über die Sitzung „{meeting.name}“",
        f"des Gremiums {meeting.organization.name}",
        f"am {start_local.strftime('%d.%m.%Y')}, Beginn {start_local.strftime('%H:%M')} Uhr.",
        "",
        "Die Beschlussfähigkeit wurde festgestellt.",
    ]
    return "\n".join(lines)


def transition_for(protocol: SessionProtocol, action: str) -> str | None:
    """
    Zielstatus einer Aktion oder None, wenn sie aus dem aktuellen Status unzulässig ist.

    Mandanten ohne Genehmigungsschritt (Issue #318) veröffentlichen direkt aus der Prüfung;
    eine Genehmigung gibt es dort nicht.
    """
    direct = protocol.meeting.tenant.protocol_direct_publication
    if action == "approve" and direct:
        return None
    transition = TRANSITIONS.get(action)
    if transition is None:
        return None
    sources: tuple[str, ...] = transition[0]
    if action == "publish" and direct:
        sources = (*sources, "review")
    return transition[1] if protocol.status in sources else None


def approval_candidates(meeting: SessionMeeting, *, permissions: Collection[str]):
    """
    TOPs „Genehmigung der Niederschrift“ der Folgesitzungen desselben Gremiums (Issue #318).

    Angeboten werden TOPs, deren Betreff „Niederschrift“ oder „Protokoll“ enthält, aus den nächsten
    Sitzungen des Gremiums; nichtöffentliche nur, soweit die Person sie sehen darf (zentrale Prüfung je TOP, #773;
    der NÖ-Teil einer Niederschrift wird im NÖ-Teil der Folgesitzung genehmigt).
    """
    meeting_ids = list(
        SessionMeeting.objects.filter(
            tenant_id=meeting.tenant_id, organization_id=meeting.organization_id, start__gt=meeting.start
        )
        .order_by("start")
        .values_list("pk", flat=True)[:APPROVAL_MEETINGS_LIMIT]
    )
    kandidaten = SessionAgendaItem.objects.filter(meeting_id__in=meeting_ids, is_withdrawn=False)
    # Betreff verschlüsselt (#1695): Stichwörter nach dem Entschlüsseln, unter den TOPs der wenigen Folgesitzungen
    treffer = pks_wo(
        kandidaten, "name", lambda name: any(wort in str(name or "").casefold() for wort in APPROVAL_ITEM_KEYWORDS)
    )
    qs = kandidaten.filter(pk__in=treffer).select_related("meeting").order_by("meeting__start", "order", "number")
    return qs.visible_to(permissions)


def _select_approval_item(
    meeting: SessionMeeting, raw: str, *, permissions: Collection[str]
) -> SessionAgendaItem | None:
    item_id = uuid_param(raw)
    if item_id is None:
        return None
    return approval_candidates(meeting, permissions=permissions).filter(pk=item_id).first()


def perform_action(
    protocol: SessionProtocol,
    action: str,
    *,
    user: Any,
    data: Any,
    request: Any = None,
    permissions: Collection[str] = frozenset(),
) -> str:
    """Workflow-Schritt ausführen (:func:`perform_step`); liefert die Erfolgsmeldung für die Oberfläche."""
    return perform_step(protocol, action, user=user, data=data, request=request, permissions=permissions).meldung


def perform_step(
    protocol: SessionProtocol,
    action: str,
    *,
    user: Any,
    data: Any,
    request: Any = None,
    permissions: Collection[str] = frozenset(),
) -> Schritt:
    """
    Workflow-Schritt ausführen (siehe ``_perform_action``) und an die Drehscheibe melden (Issue #535): Prüfung und
    Entwurf intern, Genehmigung, Veröffentlichung und Rücknahme der öffentlichen Fassung.

    Der Schritt läuft unter der Sperre von Sitzung und Niederschrift (:func:`lock_protocol`): Statusübergang und
    Vier-Augen-Prinzip gelten für den gespeicherten Stand, auch wenn gleichzeitig jemand die Niederschrift
    bearbeitet oder denselben Schritt ein zweites Mal auslöst.
    """
    from apps.session import hub_events

    meeting = protocol.meeting
    with transaction.atomic(), hub_events.track(meeting.tenant) as tracked:
        lock_protocol(protocol)
        tracked.protocol(meeting)
        vorher = protocol.status
        schritt = _perform_action(protocol, action, user=user, data=data, request=request, permissions=permissions)
        return dataclasses.replace(schritt, vorher=vorher)


def _perform_action(
    protocol: SessionProtocol,
    action: str,
    *,
    user: Any,
    data: Any,
    request: Any = None,
    permissions: Collection[str] = frozenset(),
) -> Schritt:
    """
    Workflow-Schritt ausführen: submit, reject, approve, publish, unpublish.

    Prüft Statusübergang, Recht, Vier-Augen-Prinzip und Vertretung (Issue #222). Veröffentlichen
    erzeugt die öffentliche Fassung (OParl, Bürgerportal); scheitert das, bleibt der Status
    unverändert. Zurücknehmen löscht sie sofort (Tombstone, Rücknahme aus dem Bürgerportal).

    Returns:
        Ausgang des Schritts; ``Schritt.meldung`` ist die Erfolgsmeldung für die Oberfläche.

    Raises:
        WorkflowError: Schritt nicht zulässig.
    """
    from apps.session.services import protocol_publication

    meeting = protocol.meeting
    old_status = protocol.status
    target = transition_for(protocol, action)
    if target is None:
        raise WorkflowError(f"Aktion nicht möglich: Statusübergang aus „{protocol.get_status_display()}“ unzulässig.")

    # Vier-Augen-Prinzip und Vertretung (Issue #222): Genehmigen bzw. direktes Veröffentlichen
    # ist die Freigabe; Zurückweisen, späteres Veröffentlichen und Zurücknehmen nicht
    vertreten = None
    if action != "submit":
        release = action == "approve" or (action == "publish" and old_status == "review")
        try:
            vertreten = four_eyes_service.authorize(
                four_eyes_service.PROCESS_PROTOCOL,
                protocol,
                user,
                four_eyes=release,
                recht=VEROEFFENTLICHEN if action in ("publish", "unpublish") else None,
            )
        except four_eyes_service.ApprovalError as exc:
            raise WorkflowError(exc.user_message) from exc
    protocol.status = target
    now = timezone.now()

    if action == "submit":
        protocol.review_requested_by = user
        protocol.review_requested_at = now
        protocol.save(update_fields=WORKFLOW_FIELDS)
        return Schritt(action, target)

    if action == "reject":
        comment = str(data.get("comment", "")).strip()
        with audit.in_vertretung(vertreten):
            protocol.save(update_fields=WORKFLOW_FIELDS)
        # Audit: Zurückweisung mit Kommentar nachvollziehbar machen
        audit.log_event(
            "update",
            protocol,
            user=user,
            request=request,
            on_behalf_of=vertreten,
            changes={
                "status": {"alt": old_status, "neu": protocol.status},
                "zurueckweisungs_kommentar": comment[:300],
            },
        )
        return Schritt(action, target, vertreten)

    if action == "approve":
        protocol.approved_by = user
        protocol.approved_on_behalf_of = vertreten
        protocol.approved_at = now
        # Genehmigungsweg festhalten (Issue #525): übersteht Rücknahme und erneute Veröffentlichung
        protocol.approval_mode = SessionTenant.PROTOCOL_APPROVAL_FOLLOW_UP
        item = _select_approval_item(meeting, str(data.get("approval_item", "")), permissions=permissions)
        if item is not None:
            protocol.approval_agenda_item = item
            protocol.approval_meeting = item.meeting
        else:
            # Nicht lesbare Kennung: keine Folgesitzung (der Filter selbst wirft sonst schon beim Aufbau)
            approval_meeting_id = uuid_param(data.get("approval_meeting"))
            if approval_meeting_id:
                candidates = SessionMeeting.objects.filter(
                    pk=approval_meeting_id, tenant_id=meeting.tenant_id, organization_id=meeting.organization_id
                )
                # Nichtöffentliche Folgesitzungen nur, soweit sichtbar (wie die Auswahl der TOPs, #773)
                candidates = candidates.visible_to(permissions)
                protocol.approval_meeting = candidates.first()
        note = str(data.get("approval_note", "")).strip()[:500]
        if note:
            protocol.approval_note = note
        elif protocol.approval_meeting:
            start_local = timezone.localtime(protocol.approval_meeting.start)
            # Der Vermerk steht in der öffentlichen Fassung: TOP-Nummer nur eines öffentlichen TOP
            public_item = item is not None and item.is_public and item.meeting.is_public
            top = f" unter TOP {item.number}" if item is not None and public_item else ""
            protocol.approval_note = f"Genehmigt in der Sitzung am {start_local.strftime('%d.%m.%Y')}{top}."
        with audit.in_vertretung(vertreten):
            protocol.save(update_fields=WORKFLOW_FIELDS)  # Audit: approve-Aktion über Signal
        return Schritt(action, target, vertreten)

    if action == "publish":
        if old_status == "review":
            # Ohne Genehmigungsschritt (Issue #318): Wer veröffentlicht, gibt frei
            protocol.approved_by = user
            protocol.approved_on_behalf_of = vertreten
            protocol.approved_at = now
            protocol.approval_mode = SessionTenant.PROTOCOL_APPROVAL_DIRECT
        protocol.published_at = now
        try:
            with transaction.atomic():
                with audit.in_vertretung(vertreten):
                    protocol.save(update_fields=WORKFLOW_FIELDS)  # Audit: publish-Aktion über Signal
                public_file = protocol_publication.publish(protocol, user=user)
        except Exception as exc:
            logger.exception("Öffentliche Fassung der Niederschrift %s konnte nicht erzeugt werden", protocol.pk)
            protocol.status = old_status
            raise WorkflowError(
                "Die öffentliche Fassung konnte nicht erzeugt werden; die Niederschrift ist nicht veröffentlicht. "
                "Bitte versuchen Sie es erneut."
            ) from exc
        return Schritt(action, target, vertreten, oeffentliche_fassung=public_file is not None)

    # unpublish: erst die Datei zurücknehmen (Tombstone, solange noch veröffentlicht), dann der Status
    with transaction.atomic():
        protocol_publication.withdraw(protocol)
        with audit.in_vertretung(vertreten):
            protocol.save(update_fields=WORKFLOW_FIELDS)  # Audit: unpublish-Aktion über Signal
    return Schritt(action, target, vertreten)


#: Teilnahme an der Sitzung für das Teilnehmerverzeichnis – anders als bei der Beschlussfähigkeit
#: (attendance_service.PRESENT_STATUSES, „jetzt im Raum“) zählen vorzeitig Gegangene mit
PARTICIPATED_STATUSES = ("present", "joined_late", "left_early")


def presence_note(attendance: SessionAttendance, *, show_mode: bool = False) -> str:
    """
    Vermerk zur Teilnahme im Teilnehmerverzeichnis: verspätet (ab …) bzw. vorzeitig gegangen (bis …).

    Die Uhrzeit erscheint, wenn Ankunft bzw. Abgang erfasst sind; sonst nur der Vermerk. Zugeschaltete
    (Issue #139) mit Zuschalt- und Trennzeit und Störungen, mit ``show_mode`` auch „vor Ort“
    (``participation_service.participation_note``).
    """
    from apps.session.services import participation_service

    return participation_service.participation_note(attendance, show_mode=show_mode)


def participant_directory(meeting: SessionMeeting) -> dict:
    """
    Teilnehmerverzeichnis aus der Anwesenheitserfassung gruppieren.

    „Anwesend“ umfasst alle, die an der Sitzung teilgenommen haben, auch Verspätete und vorzeitig
    Gegangene; ihr Vermerk steht in ``presence_note`` (Uhrzeit, falls erfasst). In hybriden und
    digitalen Sitzungen nennt er die Teilnahmeart je Person (Issue #139).
    """
    from apps.session.services import participation_service

    attendances = list(
        sortiert(  # Namen verschlüsselt (#1696)
            participation_service.with_disruptions(meeting.attendances.select_related("person"), meeting),
            "person__family_name",
            "person__given_name",
        )
    )
    present = [a for a in attendances if a.status in PARTICIPATED_STATUSES]
    show_mode = participation_service.show_mode(meeting, attendances)
    for attendance in present:
        cast(Any, attendance).presence_note = presence_note(attendance, show_mode=show_mode)
    excused = [a for a in attendances if a.status in ("excused", "declined")]
    absent = [a for a in attendances if a.status == "absent"]
    other = [a for a in attendances if a not in present and a not in excused and a not in absent]
    return {"present": present, "excused": excused, "absent": absent, "other": other, "all": attendances}


def public_item_ids(agenda: dict) -> set:
    """IDs aller TOPs (inkl. Unterpunkte) einer Ö-gruppierten Tagesordnung."""
    ids = set()
    for item in agenda["public"]:
        ids.add(item.pk)
        ids.update(sub.pk for sub in item.children_list)
    return ids


def change_lines(correction: SessionProtocolCorrection) -> list[str]:
    """Anzeigezeilen der unverschlüsselten Änderungen einer Berichtigung."""
    lines = []
    for entry in correction.changes or []:
        if not isinstance(entry, dict):
            continue
        label = str(entry.get("feld", ""))
        if entry.get("geaendert"):
            lines.append(f"{label} geändert")
        else:
            lines.append(f"{label}: {entry.get('alt', '–')} → {entry.get('neu', '–')}")
    return lines


def correction_notes(
    protocol: SessionProtocol,
    *,
    internal: bool,
    visible_item_ids: set | None = None,
    verdeckt: Collection[Any] = (),
) -> list[dict]:
    """
    Wirksame Berichtigungen für die Niederschrift: „Berichtigung vom … (Grund)“ (Issue #318).

    Öffentliche Fassung (``internal=False``): nur Berichtigungen des öffentlichen Teils, deren TOP
    noch öffentlich ist; ausschließlich unverschlüsselte Felder, nichts wird entschlüsselt. Interne
    Fassung: alle, der Grund nichtöffentlicher Berichtigungen entschlüsselt. Berichtigungen zu TOPs in ``verdeckt``
    (vertraulich, außerhalb des Kreises der lesenden Person; Issue #774) entfallen.
    """
    notes = []
    corrections = protocol.corrections.filter(status=SessionProtocolCorrection.STATUS_APPLIED).select_related(
        "agenda_item"
    )
    for correction in corrections.order_by("applied_at", "requested_at"):
        if correction.agenda_item_id in verdeckt:
            continue
        if not internal:
            if not correction.is_public:
                continue
            if correction.target == SessionProtocolCorrection.TARGET_ITEM and (
                correction.agenda_item_id is None
                or visible_item_ids is None
                or correction.agenda_item_id not in visible_item_ids
            ):
                continue
            reason = correction.reason
        else:
            reason = correction.reason if correction.is_public else correction.get_reason_decrypted()
        notes.append(
            {
                "item_id": correction.agenda_item_id,
                "date": correction.applied_at or correction.requested_at,
                "subject": correction.subject_label,
                "reason": reason,
                "changes": change_lines(correction),
            }
        )
    return notes


def build_protocol_pdf(
    protocol: SessionProtocol, *, umwandler: Callable[[str], bytes] | None = None, **angaben: Any
) -> bytes:
    """
    Niederschrift-PDF: aus der Hausvorlage der Körperschaft (Issue #1902), sonst im Layout von mandari. ``umwandler``
    setzt das HTML statt ``html_to_pdf``, etwa als PDF/A für das Archiv, und damit immer im Layout von mandari. Weitere
    Angaben wie bei :func:`protokoll_kontext`.
    """
    context = protokoll_kontext(protocol, **angaben)
    if umwandler is None and (pdf := dokumentvorlagen.als_pdf(dokumentvorlagen.NIEDERSCHRIFT, context)) is not None:
        return pdf
    return (umwandler or html_to_pdf)(render_to_string("session/pdf/protocol.html", context))


def build_protocol_docx(protocol: SessionProtocol, **angaben: Any) -> bytes:
    """Niederschrift als Word-Datei (Issue #1902); Angaben wie bei :func:`protokoll_kontext`."""
    return dokumentvorlagen.als_word(dokumentvorlagen.NIEDERSCHRIFT, protokoll_kontext(protocol, **angaben))


def protokoll_kontext(
    protocol: SessionProtocol, *, internal: bool, permissions: Any = None, kreis: Kreis | None = None
) -> dict[str, Any]:
    """
    Inhalt der Niederschrift für PDF und Word: Was hier fehlt, steht in keiner Fassung.

    Args:
        protocol: das Protokoll
        internal: True = interne NÖ-Fassung (inkl. nichtöffentlicher Teile),
                  False = Ö-Fassung (NÖ-Inhalte erscheinen niemals; nichts wird entschlüsselt)
        permissions: Rechte der abrufenden Person; eine nichtöffentliche Vorlage nennt auch die
            interne Fassung nur mit dem NÖ-Recht für Vorlagen (wie Beschlussauszug und Tagesordnung)
        kreis: wessen vertrauliche TOPs mit Inhalt dastehen (Issue #774); ohne Angabe die der abrufenden Person
            (``permissions``), ohne beide nur Platzhalter. Die Ablage übergibt ``kreis.ALLE``.

    Returns:
        dict: Kontext der Vorlage ``session/pdf/protocol.html``
    """
    from apps.session.oparl_publication import UNVEROEFFENTLICHT
    from apps.session.visibility import paper_visible

    meeting = protocol.meeting
    tenant = meeting.tenant
    agenda = agenda_service.grouped_agenda(meeting, include_non_public=internal, kreis=kreis or kreis_von(permissions))

    # NÖ-Texte nur für die interne Fassung entschlüsseln
    def add_votes(item):
        # Namentliche Abstimmung + Befangenheit (Issue #41), dieselben Stimmen wie die Summen (Issue #1059)
        votes = voting_service.protocol_votes(item)
        item.roll_call_votes = votes.roll_call
        item.excluded_persons = votes.excluded
        # Vorlagennummer in der Ö-Fassung nur, wenn die Vorlage selbst veröffentlicht ist (Issue #318);
        # in der internen Fassung nach dem Sichtrecht auf die Vorlage (das Sitzungsrecht genügt nicht)
        paper = item.paper
        item.paper_visible = paper is not None and (
            (internal and (permissions is None or paper_visible(permissions, paper)))
            or (paper.is_public and paper.status not in UNVEROEFFENTLICHT)
        )

    def decorate(items):
        for item in items:
            item.protocol_note_np = item.get_protocol_note_decrypted() if internal else ""
            item.resolution_np = item.get_resolution_text_decrypted() if internal else ""
            add_votes(item)
            for sub in item.children_list:
                sub.protocol_note_np = sub.get_protocol_note_decrypted() if internal else ""
                sub.resolution_np = sub.get_resolution_text_decrypted() if internal else ""
                add_votes(sub)
        return items

    return {
        "tenant": tenant,
        "meeting": meeting,
        "protocol": protocol,
        "internal": internal,
        "variant_label": "Nichtöffentliche Fassung (intern)" if internal else "Öffentliche Fassung",
        "agenda_public": decorate(agenda["public"]),
        "agenda_non_public": decorate(agenda["non_public"]) if internal else [],
        "participants": participant_directory(meeting),
        "content_np": (protocol.get_content_decrypted() or "") if internal else "",
        "corrections": correction_notes(
            protocol, internal=internal, visible_item_ids=public_item_ids(agenda), verdeckt=agenda["verdeckt"]
        ),
        "generated_at": timezone.localtime(),
        "address_lines": [line for line in (tenant.address or "").splitlines() if line.strip()],
    }
