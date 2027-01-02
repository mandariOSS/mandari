# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fraktionssitzungen als Befehle (Issue #1590): Status, Angaben, Einladung, Tagesordnung, Protokoll und Teilnahme.

Jeder Befehl läuft auf beiden Wegen durch dieselbe Fachfunktion (``apps/work/befehle``):

- **Oberfläche:** die bisherigen Aktionen der Sitzung (``work:faction_action``), des TOP-Panels
  (``work:faction_item_panel_action``) und des sofortigen Speicherns (``work:faction_item_fields``).
- **Schnittstelle:** ``POST /api/mandari/v1/work/<organisation>/befehle/<befehl>/v1`` mit der Browser-Sitzung oder
  einem Access-Token im Namen einer Person (Scope ``work:schreiben``).

Dazu die Ablehnungen: fehlendes Recht (403), fremde Organisation (403 bzw. 404 für Objekte), ungültiger Inhalt (422),
und das Änderungsprotokoll mit der handelnden Mitgliedschaft auch über die Schnittstelle.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.oidc import catalog
from apps.accounts.tests import oidc_hilfen as h
from apps.accounts.tests.test_login_2fa import enable_2fa
from apps.common.feldverschluesselung import fuer_update, pks_wo
from apps.work import befehle
from apps.work.befehle import fraktionssitzungen as fs
from apps.work.befehle import protokoll, tagesordnung
from apps.work.faction.models import (
    FactionAgendaItem,
    FactionAgendaItemAttachment,
    FactionAttendance,
    FactionAuditLog,
    FactionDecision,
    FactionMeeting,
    FactionProtocolEntry,
)
from apps.work.motions.models import Motion
from apps.work.notifications.models import Notification
from apps.work.organization.models import MemberAbsence
from apps.work.tasks.models import Task
from hub.commands import get_dispatcher

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@dataclass
class Welt:
    org: Any
    vorsitz: Any
    mitglied: Any
    meeting: FactionMeeting
    item: FactionAgendaItem
    zweiter: FactionAgendaItem
    extra: dict[str, Any] = field(default_factory=dict)

    def status(self, status: str, **felder: Any) -> None:
        FactionMeeting.objects.filter(pk=self.meeting.pk).update(status=status, **felder)
        self.meeting.refresh_from_db()


@pytest.fixture
def welt(org: Any, make_member: Any) -> Welt:
    """Organisation mit vereidigtem Vorsitz (alle Rechte), einem Mitglied und einer geplanten Sitzung mit zwei TOPs."""
    vorsitz = make_member(org, is_admin=True, email="vorsitz@example.org")
    mitglied = make_member(org, ["faction.view_public"], email="mitglied@example.org")
    for person in (vorsitz, mitglied):
        person.is_sworn_in = True
        person.save(update_fields=["is_sworn_in"])
    meeting = FactionMeeting.objects.create(
        organization=org,
        title="Fraktionssitzung",
        start=timezone.now() + timedelta(days=3),
        status="planned",
        created_by=vorsitz,
    )
    item = FactionAgendaItem.objects.create(meeting=meeting, number="1", title="Haushalt", order=1)
    zweiter = FactionAgendaItem.objects.create(meeting=meeting, number="2", title="Radverkehr", order=2)
    FactionAttendance.objects.create(meeting=meeting, membership=vorsitz, status="invited")
    FactionAttendance.objects.create(meeting=meeting, membership=mitglied, status="invited")
    return Welt(org=org, vorsitz=vorsitz, mitglied=mitglied, meeting=meeting, item=item, zweiter=zweiter)


def _client(user: Any) -> Client:
    client = Client()
    client.force_login(user)
    return client


def _api(client: Client, org: Any, befehl: str, inhalt: dict[str, Any], **kopf: str) -> Any:
    url = f"/api/mandari/v1/work/{org.slug}/befehle/{befehl}/v1"
    headers = {"Idempotency-Key": str(uuid.uuid4()), **kopf}
    return client.post(url, data=json.dumps(inhalt), content_type="application/json", headers=headers)


def _eintrag(w: Welt, **felder: Any) -> Any:
    eintrag: Any = FactionProtocolEntry.objects.create(
        meeting=w.meeting, agenda_item=w.item, created_by=w.vorsitz, order=1, **felder
    )
    eintrag.set_content_encrypted("Stellungnahme vorbereiten")
    eintrag.save()
    return eintrag


def _vorschlag(w: Welt) -> FactionAgendaItem:
    return FactionAgendaItem.objects.create(
        meeting=w.meeting, title="Vorschlag", proposal_status="proposed", proposed_by=w.mitglied, order=9
    )


# =============================================================================
# Fälle: je Befehl Vorbereitung, Inhalt, Aktion der Oberfläche und Wirkung
# =============================================================================


@dataclass(frozen=True)
class Fall:
    befehl: str
    #: Vorbereitung; liefert den Inhalt des Befehls
    inhalt: Callable[[Welt], dict[str, Any]]
    #: Aktion der Oberfläche: (Ort, Formular); Ort ``sitzung``, ``panel`` oder ``felder``. ``None``: nur Schnittstelle,
    #: die Oberfläche nutzt einen anderen Befehl (Anwesenheit: ``laufende_sitzung.ANWESENHEIT``)
    oberflaeche: Callable[[Welt, dict[str, Any]], tuple[str, dict[str, Any]]] | None
    #: Wirkung nach dem Befehl
    wirkung: Callable[[Welt, dict[str, Any]], bool]
    #: Status der Schnittstelle, wenn der Befehl fachlich abgelehnt wird (ohne Wirkung)
    abgelehnt: int | None = None


M = "meeting"


def _m(w: Welt) -> dict[str, Any]:
    return {M: str(w.meeting.pk)}


def _sitzung_aktion(action: str, **mehr: str) -> Callable[[Welt, dict[str, Any]], tuple[str, dict[str, Any]]]:
    return lambda w, inhalt: ("sitzung", {"action": action, **mehr})


def _status_ist(status: str) -> Callable[[Welt, dict[str, Any]], bool]:
    return lambda w, inhalt: FactionMeeting.objects.get(pk=w.meeting.pk).status == status


def _laufend(w: Welt) -> dict[str, Any]:
    w.status("ongoing", started_at=timezone.now())
    return _m(w)


def _beendet(w: Welt) -> dict[str, Any]:
    w.status("completed", started_at=timezone.now() - timedelta(hours=2))
    return _m(w)


def _eingeladen(w: Welt) -> dict[str, Any]:
    w.status("invited", invitation_sent=True, invitation_sent_at=timezone.now(), rsvp_enabled=True)
    return _m(w)


def _teilnahme(w: Welt) -> FactionAttendance:
    return FactionAttendance.objects.get(meeting=w.meeting, membership=w.mitglied)


def _mit_eintrag(art: str = "note") -> Callable[[Welt], dict[str, Any]]:
    def vorbereiten(w: Welt) -> dict[str, Any]:
        w.extra["eintrag"] = _eintrag(w, entry_type=art, action_assignee=w.mitglied if art == "action" else None)
        return {**_m(w), "entry": str(w.extra["eintrag"].pk)}

    return vorbereiten


def _mit_antrag(verknuepft: bool) -> Callable[[Welt], dict[str, Any]]:
    def vorbereiten(w: Welt) -> dict[str, Any]:
        antrag = Motion.objects.create(organization=w.org, author=w.vorsitz, title="Antrag", visibility="organization")
        if verknuepft:
            w.item.related_motions.add(antrag)
        return {"item": str(w.item.pk), "motion": str(antrag.pk)}

    return vorbereiten


def _mit_anhang(w: Welt) -> dict[str, Any]:
    anhang = FactionAgendaItemAttachment.objects.create(
        agenda_item=w.item,
        file=SimpleUploadedFile("anlage.pdf", b"%PDF-1.4 Anlage", content_type="application/pdf"),
        filename="anlage.pdf",
        mime_type="application/pdf",
        file_size=15,
        uploaded_by=w.vorsitz,
    )
    return {"item": str(w.item.pk), "attachment": str(anhang.pk)}


def _mit_link(w: Welt) -> dict[str, Any]:
    links = [{"label": "Rat", "url": "https://x.org"}]
    FactionAgendaItem.objects.filter(pk=w.item.pk).update(**fuer_update(w.item, {"reference_links": links}))
    return {"item": str(w.item.pk), "index": 0}


def _mit_abstimmung(w: Welt) -> dict[str, Any]:
    from apps.work.faction import services as faction_services

    w.item.refresh_from_db()
    faction_services.record_decision(
        w.item, w.vorsitz, votes_yes=5, votes_no=0, votes_abstain=0, result="accepted", decision_text=""
    )
    return {"item": str(w.item.pk)}


def _panel(action: str, **felder: str) -> Callable[[Welt, dict[str, Any]], tuple[str, dict[str, Any]]]:
    """Panel-Aktion; Werte in ``{…}`` kommen aus dem Inhalt des Befehls."""

    return lambda w, inhalt: ("panel", {"action": action, **_werte(felder, inhalt)})


def _sitzung_mit(action: str, **felder: str) -> Callable[[Welt, dict[str, Any]], tuple[str, dict[str, Any]]]:
    return lambda w, inhalt: ("sitzung", {"action": action, **_werte(felder, inhalt)})


def _werte(felder: dict[str, str], inhalt: dict[str, Any]) -> dict[str, str]:
    """Formularwerte; ``{name}`` steht für den Wert des Inhalts."""
    return {k: str(inhalt.get(v[1:-1], "")) if v.startswith("{") else v for k, v in felder.items()}


FAELLE: list[Fall] = [
    # -- Anlegen (Dialog „Neue Sitzung“ der Liste)
    Fall(
        fs.ANLEGEN,
        lambda w: {"title": "Klausurtagung", "start_date": "2027-01-16", "start_time": "10:00"},
        lambda w, i: ("liste", {"title": "Klausurtagung", "start_date": "2027-01-16", "start_time": "10:00"}),
        lambda w, i: FactionMeeting.objects.filter(
            organization=w.org,
            pk__in=pks_wo(FactionMeeting.objects.filter(organization=w.org), "title", lambda w: w == "Klausurtagung"),
        ).exists(),
    ),
    # -- Status
    Fall(fs.STARTEN, _m, _sitzung_aktion("start"), _status_ist("ongoing")),
    Fall(fs.BEENDEN, _laufend, _sitzung_aktion("end"), _status_ist("completed")),
    Fall(fs.START_ZURUECKNEHMEN, _laufend, _sitzung_aktion("undo_start"), _status_ist("planned")),
    Fall(fs.ABSAGEN, _m, _sitzung_aktion("cancel"), _status_ist("cancelled")),
    Fall(
        fs.STATUS_AENDERN,
        lambda w: {**_m(w), "status": "invited"},
        _sitzung_aktion("update_status", status="invited"),
        _status_ist("invited"),
    ),
    Fall(
        fs.LOESCHEN,
        lambda w: {**_m(w), "confirmation": "Fraktionssitzung"},
        _sitzung_aktion("delete", confirmation="Fraktionssitzung"),
        lambda w, i: not FactionMeeting.objects.filter(pk=w.meeting.pk).exists(),
    ),
    Fall(
        fs.AENDERN,
        lambda w: {**_m(w), "title": "Klausur", "location": "Rathaus"},
        _sitzung_aktion("update", title="Klausur", location="Rathaus"),
        lambda w, i: FactionMeeting.objects.filter(
            pk__in=pks_wo(
                FactionMeeting.objects.filter(
                    pk__in=pks_wo(FactionMeeting.objects.filter(pk=w.meeting.pk), "title", lambda w: w == ("Klausur"))
                ),
                "location",
                lambda w: w == ("Rathaus"),
            )
        ).exists(),
    ),
    Fall(
        fs.EINLADEN,
        _m,
        _sitzung_aktion("invite"),
        lambda w, i: FactionMeeting.objects.get(pk=w.meeting.pk).invitation_sent,
    ),
    Fall(
        fs.AENDERUNG_UEBERNEHMEN,
        _eingeladen,
        _sitzung_aktion("keep_agenda"),
        lambda w, i: FactionMeeting.objects.get(pk=w.meeting.pk).agenda_change_acknowledged_at is not None,
    ),
    Fall(
        fs.OFFENE_ERINNERN,
        _eingeladen,
        _sitzung_aktion("remind_open"),
        lambda w, i: FactionMeeting.objects.get(pk=w.meeting.pk).rsvp_reminder_sent_at is not None,
    ),
    Fall(
        fs.VERSAND_FREIGEBEN,
        _m,
        _sitzung_aktion("release_invitations"),
        lambda w, i: FactionMeeting.objects.get(pk=w.meeting.pk).invitation_released_at is not None,
    ),
    Fall(
        fs.PROTOKOLL_GENEHMIGEN,
        _beendet,
        _sitzung_aktion("approve_protocol"),
        lambda w, i: FactionMeeting.objects.get(pk=w.meeting.pk).protocol_approved,
    ),
    Fall(
        fs.TEILNAHMEN_BESTAETIGEN,
        _beendet,
        _sitzung_aktion("confirm_attendance"),
        lambda w, i: FactionMeeting.objects.get(pk=w.meeting.pk).attendance_confirmed_at is not None,
    ),
    # Ohne verknüpfte Kommune keine Ratssitzung: fachlich abgelehnt
    Fall(
        tagesordnung.RIS_UEBERNEHMEN,
        lambda w: {**_m(w), "ris_meeting": str(uuid.uuid4()), "items": [str(uuid.uuid4())]},
        _sitzung_mit("ris_uebernehmen", ris_meeting_id="{ris_meeting}"),
        lambda w, i: True,
        abgelehnt=422,
    ),
    # -- Teilnahme
    Fall(
        fs.ANTWORTEN,
        lambda w: {**_eingeladen(w), "status": "declined", "response_message": "Krank"},
        _sitzung_aktion("respond", status="declined", response_message="Krank"),
        lambda w, i: FactionAttendance.objects.get(meeting=w.meeting, membership=w.vorsitz).status == "declined",
    ),
    Fall(
        fs.EINCHECKEN,
        lambda w: {**_laufend(w), "attendance": str(_teilnahme(w).pk)},
        None,
        lambda w, i: _teilnahme(w).status == "present",
    ),
    Fall(
        fs.AUSCHECKEN,
        lambda w: {**_laufend(w), "attendance": str(_teilnahme(w).pk)},
        None,
        lambda w, i: _teilnahme(w).checked_out_at is not None,
    ),
    Fall(
        fs.TEILNAHMEART,
        lambda w: {**_laufend(w), "attendance": str(_teilnahme(w).pk), "participation_type": "online"},
        None,
        lambda w, i: _teilnahme(w).participation_type == "online",
    ),
    Fall(
        fs.TEILNAHME_HINZUFUEGEN,
        lambda w: {**_m(w), "attendee_type": "guest", "guest_name": "Erika Gast"},
        _sitzung_aktion("add_attendee", attendee_type="guest", guest_name="Erika Gast"),
        lambda w, i: FactionAttendance.objects.filter(
            pk__in=pks_wo(
                FactionAttendance.objects.filter(meeting=w.meeting), "guest_name", lambda w: w == ("Erika Gast")
            )
        ).exists(),
    ),
    # -- Tagesordnung
    Fall(
        tagesordnung.ANLEGEN,
        lambda w: {**_m(w), "title": "Klimaschutz", "visibility": "public"},
        _sitzung_aktion("add_item", title="Klimaschutz", visibility="public"),
        lambda w, i: FactionAgendaItem.objects.filter(
            pk__in=pks_wo(FactionAgendaItem.objects.filter(meeting=w.meeting), "title", lambda w: w == ("Klimaschutz"))
        ).exists(),
    ),
    Fall(
        tagesordnung.AENDERN,
        lambda w: {"item": str(w.item.pk), "title": "Haushalt 2027"},
        _sitzung_mit("edit_item", item_id="{item}", title="Haushalt 2027"),
        lambda w, i: FactionAgendaItem.objects.get(pk=w.item.pk).title == "Haushalt 2027",
    ),
    Fall(
        tagesordnung.LOESCHEN,
        lambda w: {**_m(w), "item": str(w.zweiter.pk)},
        _sitzung_mit("delete_item", item_id="{item}"),
        lambda w, i: not FactionAgendaItem.objects.filter(pk=w.zweiter.pk).exists(),
    ),
    Fall(
        tagesordnung.VERSCHIEBEN,
        lambda w: {**_m(w), "item": str(w.zweiter.pk), "direction": "up"},
        _sitzung_mit("move_item", item_id="{item}", direction="up"),
        lambda w, i: FactionAgendaItem.objects.get(pk=w.zweiter.pk).number == "1",
    ),
    Fall(
        tagesordnung.VORSCHLAGEN,
        lambda w: {**_m(w), "title": "Radweg Südring", "description": "Bitte beraten"},
        _sitzung_aktion("propose", title="Radweg Südring", description="Bitte beraten"),
        lambda w, i: FactionAgendaItem.objects.filter(
            pk__in=pks_wo(
                FactionAgendaItem.objects.filter(proposal_status="proposed"), "title", lambda w: w == ("Radweg Südring")
            )
        ).exists(),
    ),
    Fall(
        tagesordnung.ANNEHMEN,
        lambda w: {"item": str(_vorschlag(w).pk)},
        _sitzung_mit("accept_proposal", item_id="{item}"),
        lambda w, i: FactionAgendaItem.objects.get(pk=i["item"]).proposal_status == "active",
    ),
    Fall(
        tagesordnung.ABLEHNEN,
        lambda w: {"item": str(_vorschlag(w).pk), "reason": "Später"},
        _sitzung_mit("reject_proposal", item_id="{item}", reason="Später"),
        lambda w, i: FactionAgendaItem.objects.get(pk=i["item"]).proposal_status == "rejected",
    ),
    Fall(
        tagesordnung.MEHRERE_ANNEHMEN,
        lambda w: {**_m(w), "items": [str(_vorschlag(w).pk), str(_vorschlag(w).pk)]},
        lambda w, i: ("sitzung", {"action": "accept_proposals", "item_ids": i["items"]}),
        lambda w, i: FactionAgendaItem.objects.filter(pk__in=i["items"], proposal_status="active").count() == 2,
    ),
    Fall(
        tagesordnung.MEHRERE_ABLEHNEN,
        lambda w: {**_m(w), "items": [str(_vorschlag(w).pk), str(_vorschlag(w).pk)]},
        lambda w, i: ("sitzung", {"action": "reject_proposals", "item_ids": i["items"]}),
        lambda w, i: FactionAgendaItem.objects.filter(pk__in=i["items"], proposal_status="rejected").count() == 2,
    ),
    Fall(
        tagesordnung.ANTRAG_VERKNUEPFEN,
        _mit_antrag(verknuepft=False),
        _panel("link_motion", motion_id="{motion}"),
        lambda w, i: w.item.related_motions.filter(pk=i["motion"]).exists(),
    ),
    Fall(
        tagesordnung.ANTRAG_LOESEN,
        _mit_antrag(verknuepft=True),
        _panel("unlink_motion", motion_id="{motion}"),
        lambda w, i: not w.item.related_motions.exists(),
    ),
    # Ohne verknüpfte Kommune gibt es keine Vorlage: nichts zu verknüpfen
    Fall(
        tagesordnung.VORLAGE_VERKNUEPFEN,
        lambda w: {"item": str(w.item.pk), "paper": str(uuid.uuid4())},
        _panel("link_paper", paper_id="{paper}"),
        lambda w, i: not w.item.related_papers.exists(),
    ),
    Fall(
        tagesordnung.VORLAGE_LOESEN,
        lambda w: {"item": str(w.item.pk), "paper": str(uuid.uuid4())},
        _panel("unlink_paper", paper_id="{paper}"),
        lambda w, i: not w.item.related_papers.exists(),
    ),
    Fall(
        tagesordnung.LINK_HINZUFUEGEN,
        lambda w: {"item": str(w.item.pk), "label": "Rat", "url": "https://www.example.org/rat"},
        _panel("add_link", link_label="Rat", link_url="https://www.example.org/rat"),
        lambda w, i: FactionAgendaItem.objects.get(pk=w.item.pk).reference_links
        == [{"label": "Rat", "url": "https://www.example.org/rat"}],
    ),
    Fall(
        tagesordnung.LINK_ENTFERNEN,
        _mit_link,
        _panel("remove_link", link_index="0"),
        lambda w, i: FactionAgendaItem.objects.get(pk=w.item.pk).reference_links == [],
    ),
    Fall(
        tagesordnung.AUFGABE_ANLEGEN,
        lambda w: {"item": str(w.item.pk), "title": "Stellungnahme"},
        _panel("create_task", title="Stellungnahme"),
        lambda w, i: Task.objects.filter(
            related_faction_agenda_item=w.item,
            pk__in=pks_wo(
                Task.objects.filter(related_faction_agenda_item=w.item), "title", lambda w: w == "Stellungnahme"
            ),
        ).exists(),
    ),
    # Über HTTP gehen keine Dateien mit: die Schnittstelle lehnt ab, die Oberfläche hängt an
    Fall(
        tagesordnung.ANHANG_HOCHLADEN,
        lambda w: {"item": str(w.item.pk)},
        lambda w, i: ("panel", {"action": "upload_attachment"}),
        lambda w, i: FactionAgendaItemAttachment.objects.filter(agenda_item=w.item).exists(),
        abgelehnt=422,
    ),
    Fall(
        tagesordnung.ANHANG_LOESCHEN,
        _mit_anhang,
        _panel("delete_attachment", attachment_id="{attachment}"),
        lambda w, i: not FactionAgendaItemAttachment.objects.filter(agenda_item=w.item).exists(),
    ),
    Fall(
        tagesordnung.ABSTIMMUNG_ERFASSEN,
        lambda w: {"item": str(w.item.pk), "votes_yes": 6, "votes_no": 1, "result": "accepted"},
        _sitzung_mit("record_decision", agenda_item_id="{item}", votes_yes="6", votes_no="1", result="accepted"),
        lambda w, i: FactionDecision.objects.filter(agenda_item=w.item, votes_yes=6).exists(),
    ),
    Fall(
        tagesordnung.ABSTIMMUNG_ENTFERNEN,
        _mit_abstimmung,
        _panel("clear_decision"),
        lambda w, i: not FactionDecision.objects.filter(agenda_item=w.item).exists(),
    ),
    # -- Protokoll
    Fall(
        protokoll.ANLEGEN,
        lambda w: {**_m(w), "content": "Wortbeitrag", "agenda_item": str(w.item.pk), "entry_type": "note"},
        _sitzung_mit("add_entry", content="Wortbeitrag", agenda_item_id="{agenda_item}", entry_type="note"),
        lambda w, i: FactionProtocolEntry.objects.filter(meeting=w.meeting, agenda_item=w.item).exists(),
    ),
    Fall(
        protokoll.AENDERN,
        lambda w: {**_mit_eintrag()(w), "content": "Korrigiert"},
        _sitzung_mit("edit_entry", entry_id="{entry}", content="Korrigiert"),
        lambda w, i: cast(Any, FactionProtocolEntry.objects.get(pk=i["entry"])).get_content_decrypted() == "Korrigiert",
    ),
    Fall(
        protokoll.LOESCHEN,
        _mit_eintrag(),
        _sitzung_mit("delete_entry", entry_id="{entry}"),
        lambda w, i: not FactionProtocolEntry.objects.filter(pk=i["entry"]).exists(),
    ),
    Fall(
        protokoll.AUFGABE_ANLEGEN,
        _mit_eintrag("action"),
        _sitzung_mit("create_task", entry_id="{entry}"),
        lambda w, i: Task.objects.filter(related_faction_meeting=w.meeting).exists(),
    ),
]
_IDS = [fall.befehl for fall in FAELLE]


def _oberflaeche(w: Welt, fall: Fall, inhalt: dict[str, Any]) -> Any:
    assert fall.oberflaeche is not None
    ort, formular = fall.oberflaeche(w, inhalt)
    org_slug, meeting_id = w.org.slug, w.meeting.pk
    if ort == "liste":
        url = reverse("work:faction", kwargs={"org_slug": org_slug})
    elif ort == "panel":
        url = reverse(
            "work:faction_item_panel_action",
            kwargs={"org_slug": org_slug, "meeting_id": meeting_id, "item_id": w.item.pk},
        )
    else:
        url = reverse("work:faction_action", kwargs={"org_slug": org_slug, "meeting_id": meeting_id})
    if fall.befehl == tagesordnung.ANHANG_HOCHLADEN:
        formular["file"] = SimpleUploadedFile("anlage.pdf", b"%PDF-1.4 Anlage", content_type="application/pdf")
    return _client(w.vorsitz.user).post(url, formular)


#: Module mit Fällen in dieser Datei; die laufende Sitzung und nichtöffentliche Unterlagen prüft
#: ``test_befehle_laufende_sitzung.py``
MODULE = {f"apps.work.befehle.{name}" for name in ("fraktionssitzungen", "protokoll", "tagesordnung")}


def test_jeder_befehl_hat_einen_fall() -> None:
    namen = {
        name
        for (name, _version), handler in get_dispatcher().handlers.items()
        if name.startswith("work.faction") and getattr(handler, "__wrapped__", handler).__module__ in MODULE
    }
    assert namen == set(_IDS)


@pytest.mark.parametrize("fall", [f for f in FAELLE if f.oberflaeche], ids=lambda f: f.befehl)
def test_oberflaeche(welt: Welt, fall: Fall) -> None:
    inhalt = fall.inhalt(welt)
    response = _oberflaeche(welt, fall, inhalt)

    assert response.status_code in (200, 204, 302), response.content
    assert fall.wirkung(welt, inhalt)


@pytest.mark.parametrize("fall", FAELLE, ids=_IDS)
def test_schnittstelle(welt: Welt, fall: Fall) -> None:
    inhalt = fall.inhalt(welt)
    response = _api(_client(welt.vorsitz.user), welt.org, fall.befehl, inhalt)

    if fall.abgelehnt:
        assert response.status_code == fall.abgelehnt, response.content
        return
    assert response.status_code == 201, response.content
    assert response.json()["command"] == fall.befehl
    assert fall.wirkung(welt, inhalt)


@pytest.mark.parametrize("fall", FAELLE, ids=_IDS)
def test_ohne_recht(welt: Welt, fall: Fall) -> None:
    """Ein Mitglied, das nur den öffentlichen Teil sehen darf, ändert nichts (403), außer seiner eigenen Antwort."""
    inhalt = fall.inhalt(welt)
    stand = _stand(welt)
    response = _api(_client(welt.mitglied.user), welt.org, fall.befehl, inhalt)

    if fall.befehl == fs.ANTWORTEN:
        assert response.status_code == 201, response.content  # die eigene Zu- oder Absage
        return
    assert response.status_code in (403, 404), response.content
    assert _stand(welt) == stand


def _stand(w: Welt) -> tuple[Any, ...]:
    """Grober Stand der Sitzung: Status, TOPs, Einträge, Teilnahmen, Abstimmungen, Aufgaben."""
    return (
        FactionMeeting.objects.filter(pk=w.meeting.pk).values_list("status", "title", "protocol_approved").first(),
        sorted(FactionAgendaItem.objects.filter(meeting=w.meeting).values_list("title", "number", "proposal_status")),
        FactionProtocolEntry.objects.filter(meeting=w.meeting).count(),
        sorted(FactionAttendance.objects.filter(meeting=w.meeting).values_list("status", "participation_type")),
        FactionDecision.objects.filter(agenda_item__meeting=w.meeting).count(),
        Task.objects.filter(organization=w.org).count(),
        FactionAgendaItemAttachment.objects.filter(agenda_item__meeting=w.meeting).count(),
    )


# =============================================================================
# Ablehnungen
# =============================================================================


class TestAblehnungen:
    def test_andere_organisation(self, welt: Welt, make_member: Any) -> None:
        from apps.common.tests.factories import OrganizationFactory

        fremd = OrganizationFactory(name="Fraktion Fremd", slug="fraktion-fremd")  # type: ignore[no-untyped-call]
        admin_fremd = make_member(fremd, is_admin=True, email="fremd@example.org")

        # Unter dem Kurznamen der Organisation: keine Mitgliedschaft
        response = _api(_client(admin_fremd.user), welt.org, fs.ABSAGEN, _m(welt))
        assert response.status_code == 403
        assert response.json()["detail"] == befehle.KEIN_ZUGANG
        # Unter dem eigenen Kurznamen: Die Sitzung der anderen Organisation gibt es dort nicht
        response = _api(_client(admin_fremd.user), fremd, fs.ABSAGEN, _m(welt))
        assert response.status_code == 404
        response = _api(
            _client(admin_fremd.user), fremd, tagesordnung.AENDERN, {"item": str(welt.item.pk), "title": "X"}
        )
        assert response.status_code == 404
        assert FactionMeeting.objects.get(pk=welt.meeting.pk).status == "planned"
        assert FactionAgendaItem.objects.get(pk=welt.item.pk).title == "Haushalt"

    def test_ungueltiger_inhalt(self, welt: Welt) -> None:
        client = _client(welt.vorsitz.user)

        falsch = _api(client, welt.org, fs.STATUS_AENDERN, {**_m(welt), "status": "vertagt"})
        unbekannt = _api(client, welt.org, fs.ABSAGEN, {**_m(welt), "grund": "x"})
        leer = _api(client, welt.org, tagesordnung.ANLEGEN, {**_m(welt), "title": "   "})

        assert falsch.status_code == unbekannt.status_code == leer.status_code == 422
        assert falsch.json()["errors"][0]["pointer"] == "/status"
        # Fachliche Regel mit ganzem Satz, den die Oberfläche unverändert zeigt
        assert leer.json()["detail"] == tagesordnung.TITEL_FEHLT
        assert leer.json()["type"].endswith("/unzulaessig")

    def test_nichtoeffentlicher_top_nur_fuer_vereidigte(self, welt: Welt, make_member: Any) -> None:
        intern = FactionAgendaItem.objects.create(
            meeting=welt.meeting, title="Personal", visibility="internal", order=5
        )
        verwalter = make_member(welt.org, ["faction.view_public", "faction.manage"], email="verwalter@example.org")

        response = _api(_client(verwalter.user), welt.org, tagesordnung.AENDERN, {"item": str(intern.pk), "title": "X"})

        assert response.status_code == 403
        assert response.json()["detail"] == tagesordnung.GESPERRT
        assert FactionAgendaItem.objects.get(pk=intern.pk).title == "Personal"

    def test_vorschlag_ohne_recht_und_nach_beginn(self, welt: Welt) -> None:
        inhalt = {**_m(welt), "title": "Radweg"}
        ohne = _api(_client(welt.mitglied.user), welt.org, tagesordnung.VORSCHLAGEN, inhalt)
        welt.status("ongoing")
        zu_spaet = _api(_client(welt.vorsitz.user), welt.org, tagesordnung.VORSCHLAGEN, inhalt)

        assert ohne.status_code == 403
        assert ohne.json()["detail"] == "Keine Berechtigung zum Einreichen von Vorschlägen."
        assert zu_spaet.status_code == 409
        assert zu_spaet.json()["detail"] == tagesordnung.VORSCHLAEGE_ZU
        assert not FactionAgendaItem.objects.filter(
            pk__in=pks_wo(FactionAgendaItem.objects.filter(), "title", lambda w: w == ("Radweg"))
        ).exists()

    def test_top_gehoert_zur_genannten_sitzung(self, welt: Welt) -> None:
        """Die Seite einer Sitzung ändert keinen TOP einer anderen Sitzung derselben Organisation."""
        andere = FactionMeeting.objects.create(
            organization=welt.org, title="Andere", start=welt.meeting.start, status="planned", created_by=welt.vorsitz
        )
        fremder_top = FactionAgendaItem.objects.create(meeting=andere, number="1", title="Fremd", order=1)
        url = reverse("work:faction_action", kwargs={"org_slug": welt.org.slug, "meeting_id": welt.meeting.pk})
        client = _client(welt.vorsitz.user)

        response = client.post(url, {"action": "edit_item", "item_id": str(fremder_top.pk), "title": "Geändert"})
        api = _api(client, welt.org, tagesordnung.AENDERN, {**_m(welt), "item": str(fremder_top.pk), "title": "X"})

        assert response.status_code == api.status_code == 404
        assert FactionAgendaItem.objects.get(pk=fremder_top.pk).title == "Fremd"

    def test_bestaetigte_sitzung_geht_nicht_vor_den_beginn(self, welt: Welt) -> None:
        welt.status("completed", attendance_confirmed_at=timezone.now())

        response = _api(_client(welt.vorsitz.user), welt.org, fs.STATUS_AENDERN, {**_m(welt), "status": "planned"})

        assert response.status_code == 409
        assert FactionMeeting.objects.get(pk=welt.meeting.pk).status == "completed"

    def test_aufgabe_aus_dem_protokoll_haengt_am_top(self, welt: Welt) -> None:
        """Über den TOP gilt der Sichtschutz für Aufgaben aus nichtöffentlichen TOPs."""
        inhalt = _mit_eintrag("action")(welt)

        response = _api(_client(welt.vorsitz.user), welt.org, protokoll.AUFGABE_ANLEGEN, inhalt)

        assert response.status_code == 201, response.content
        assert Task.objects.get(pk=response.json()["aggregate_id"]).related_faction_agenda_item_id == welt.item.pk

    def test_oberflaeche_zeigt_die_bisherigen_meldungen(self, welt: Welt) -> None:
        """Abgelehnte Befehle antworten in der Oberfläche wie bisher (Meldung, Status ohne Text)."""
        from django.contrib.messages import get_messages

        url = reverse("work:faction_action", kwargs={"org_slug": welt.org.slug, "meeting_id": welt.meeting.pk})
        welt.status("cancelled")
        response = _client(welt.vorsitz.user).post(url, {"action": "cancel"})
        assert [str(m) for m in get_messages(response.wsgi_request)] == [fs.SCHON_ABGESAGT]

        welt.status("planned")
        mitglied = _client(welt.mitglied.user)
        assert mitglied.post(url, {"action": "add_item", "title": "TOP"}, HTTP_HX_REQUEST="true").status_code == 403
        response = mitglied.post(url, {"action": "start"})
        assert [str(m) for m in get_messages(response.wsgi_request)] == ["Keine Berechtigung zum Starten."]


# =============================================================================
# Ein Weg, Protokoll und Anwendungen
# =============================================================================


@pytest.mark.parametrize("name", _IDS)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str) -> None:
    handler = get_dispatcher().handlers[(name, 1)]
    assert handler.__wrapped__.__module__.startswith("apps.work.befehle.")  # type: ignore[attr-defined]
    assert get_dispatcher().exposure(name, 1) == befehle.FREIGABE


def test_protokoll_nennt_die_mitgliedschaft_auch_ueber_die_schnittstelle(welt: Welt) -> None:
    """Die Model-Signale schreiben das Änderungsprotokoll; über die Schnittstelle nennt es die Person des Befehls."""
    app = h.anwendung(name="Fraktionsapp", scopes=["openid", catalog.WORK_SCHREIBEN])[0]
    with h.eingeschaltet():
        enable_2fa(welt.vorsitz.user)
        token = h.access_token(app, welt.vorsitz.user, scope=f"openid {catalog.WORK_SCHREIBEN}")
        response = _api(Client(), welt.org, fs.ABSAGEN, _m(welt), Authorization=f"Bearer {token}")

    assert response.status_code == 201, response.content
    eintrag = FactionAuditLog.objects.filter(organization=welt.org, object_id=welt.meeting.pk).latest("created_at")
    assert eintrag.membership_id == welt.vorsitz.pk


def test_beide_wege_ergeben_denselben_top(welt: Welt) -> None:
    url = reverse("work:faction_action", kwargs={"org_slug": welt.org.slug, "meeting_id": welt.meeting.pk})
    _client(welt.vorsitz.user).post(url, {"action": "add_item", "title": "Gleich", "visibility": "public"})
    _api(_client(welt.vorsitz.user), welt.org, tagesordnung.ANLEGEN, {**_m(welt), "title": "Gleich"})

    tops = FactionAgendaItem.objects.filter(
        pk__in=pks_wo(FactionAgendaItem.objects.filter(meeting=welt.meeting), "title", lambda w: w == ("Gleich"))
    ).order_by("order")
    assert [(t.visibility, t.parent_id, t.proposal_status) for t in tops] == [("public", None, "active")] * 2
    assert len({t.number for t in tops}) == 2


def test_aufgaben_aus_der_sitzung_entstehen_wie_im_aufgabenbereich(welt: Welt) -> None:
    """
    Ein Weg für alle (Issue #481): Verlauf, Platz am Ende der Spalte und Zuweisung kommen vom Aufgabendienst, ob aus
    einem TOP oder aus dem Protokoll. Ohne Angabe ist zuständig, wer die Aufgabe anlegt.
    """
    client = _client(welt.vorsitz.user)
    item = {"item": str(welt.item.pk)}
    mit = _eintrag(welt, entry_type="action", action_assignee=welt.mitglied)
    ohne = _eintrag(welt, entry_type="action")
    for befehl, inhalt in (
        (tagesordnung.AUFGABE_ANLEGEN, {**item, "title": "Zahlen prüfen", "assigned_to": str(welt.mitglied.pk)}),
        (tagesordnung.AUFGABE_ANLEGEN, {**item, "title": "Raum buchen"}),
        (protokoll.AUFGABE_ANLEGEN, {**_m(welt), "entry": str(mit.pk)}),
        (protokoll.AUFGABE_ANLEGEN, {**_m(welt), "entry": str(ohne.pk)}),
    ):
        antwort = _api(client, welt.org, befehl, inhalt)
        assert antwort.status_code == 201, antwort.content

    aufgaben = list(Task.objects.filter(organization=welt.org).order_by("created_at"))
    assert [a.assigned_to for a in aufgaben] == [welt.mitglied, welt.vorsitz, welt.mitglied, welt.vorsitz]
    assert len({a.position for a in aufgaben}) == 4
    assert {a.related_faction_agenda_item_id for a in aufgaben} == {welt.item.pk}
    for aufgabe in aufgaben:
        assert aufgabe.activities.get(activity_type="created").actor == welt.vorsitz
        assert aufgabe.created_by == welt.vorsitz


@pytest.mark.parametrize(("vereidigt", "mit_top"), [(False, True), (True, False), (False, False)])
def test_vertretung_bekommt_keinen_internen_protokolltext(
    welt: Welt, make_member: Any, vereidigt: bool, mit_top: bool
) -> None:
    """Ein Protokolleintrag ohne TOP ist intern: Die Aufgabe daraus geht nur an eine vereidigte Vertretung weiter."""
    rechte = ["tasks.view", "faction.view_public", "faction.view_non_public"]
    zustaendig = make_member(welt.org, rechte, email="zustaendig@example.org")
    vertretung = make_member(welt.org, rechte, email="vertretung@example.org")
    for person, stand in ((zustaendig, True), (vertretung, vereidigt)):
        person.is_sworn_in = stand
        person.save(update_fields=["is_sworn_in"])
    heute = timezone.localdate()
    MemberAbsence.objects.create(
        organization=welt.org,
        membership=zustaendig,
        start_date=heute - timedelta(days=1),
        end_date=heute + timedelta(days=1),
        deputy=vertretung,
        notify_deputy=True,
    )
    eintrag = _eintrag(welt, entry_type="action", action_assignee=zustaendig)
    if not mit_top:
        FactionProtocolEntry.objects.filter(pk=eintrag.pk).update(agenda_item=None)

    antwort = _api(
        _client(welt.vorsitz.user), welt.org, protokoll.AUFGABE_ANLEGEN, {**_m(welt), "entry": str(eintrag.pk)}
    )

    assert antwort.status_code == 201, antwort.content
    assert Notification.objects.filter(recipient=zustaendig).count() == 1
    assert Notification.objects.filter(recipient=vertretung).exists() is (vereidigt or mit_top)
