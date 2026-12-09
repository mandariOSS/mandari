# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Service- und Selector-Tests der Sitzungsvorbereitung (Issue #160, Service-Layer).

Geprüft werden die Fachregeln unabhängig von den Views: Org-Grenze über die
Körperschaften, partielle Saves, abgeleiteter Vorbereitungsstatus, Thread-Routing
(PaperComment vs. AgendaItemNote), Anlagen-Anker und Datei-Anmerkungen.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, cast

import pytest
from django.http import Http404
from django.utils import timezone

from apps.work.meetings import selectors, services
from apps.work.meetings.models import (
    AgendaItemNote,
    AgendaItemPosition,
    AgendaSpeechNote,
    AgendaSupplementaryDocument,
    FileAnnotation,
    MeetingPreparation,
    PaperComment,
)
from apps.work.meetings.serializers import build_prepare_config, decrypted, serialize_position
from apps.work.meetings.services import PreparationError
from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlFile,
    OParlMeeting,
    OParlPaper,
    OParlSource,
)


@pytest.fixture
def body(org: Any) -> OParlBody:
    source = OParlSource.objects.create(name="Test-RIS", url="https://ris.example.org/system")
    body = OParlBody.objects.create(external_id="https://ris.example.org/body/1", source=source, name="Stadt Test")
    org.body = body
    org.save(update_fields=["body"])
    return body


@pytest.fixture
def meeting(body: OParlBody) -> OParlMeeting:
    return OParlMeeting.objects.create(
        external_id="https://ris.example.org/meeting/1",
        body=body,
        name="Rat",
        start=timezone.now() + timedelta(days=3),
    )


@pytest.fixture
def item(meeting: OParlMeeting) -> OParlAgendaItem:
    return OParlAgendaItem.objects.create(
        external_id="https://ris.example.org/agenda/1", meeting=meeting, number="1", name="Haushalt", order=1
    )


@pytest.fixture
def paper_item(body: OParlBody, meeting: OParlMeeting) -> tuple[OParlAgendaItem, OParlPaper]:
    """TOP mit beratener Vorlage (Consultation-Verknüpfung über external_id)."""
    agenda_item = OParlAgendaItem.objects.create(
        external_id="https://ris.example.org/agenda/2", meeting=meeting, number="2", name="Spielplatz", order=2
    )
    paper = OParlPaper.objects.create(
        external_id="https://ris.example.org/paper/1", body=body, name="Antrag Spielplatz", reference="V/2026/1"
    )
    OParlConsultation.objects.create(
        external_id="https://ris.example.org/consultation/1",
        body=body,
        paper=paper,
        agenda_item_external_id=agenda_item.external_id,
        meeting_external_id=meeting.external_id,
        role="Entscheidung",
        authoritative=True,
    )
    return agenda_item, paper


@pytest.fixture
def member(org: Any, make_member: Any) -> Any:
    return make_member(org, ["meetings.prepare"], email="vorbereiter@example.org")


@pytest.fixture
def other_member(org: Any, make_member: Any) -> Any:
    return make_member(org, ["meetings.prepare"], email="kollegin@example.org")


# ---------------------------------------------------------------------------
# Selectors: Org-Grenze
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_organization_bodies_is_none_without_linked_body(org: Any) -> None:
    assert selectors.organization_bodies(org) is None
    assert selectors.organization_bodies(None) is None


@pytest.mark.django_db
def test_get_meeting_or_404_respects_body_boundary(org: Any, body: OParlBody, meeting: OParlMeeting) -> None:
    bodies = selectors.organization_bodies(org)
    assert bodies is not None
    assert selectors.get_meeting_or_404(bodies, meeting.id) == meeting

    foreign_body = OParlBody.objects.create(
        external_id="https://ris.example.org/body/2", source=body.source, name="Andere Stadt"
    )
    foreign_meeting = OParlMeeting.objects.create(external_id="https://ris.example.org/meeting/2", body=foreign_body)
    with pytest.raises(Http404):
        selectors.get_meeting_or_404(bodies, foreign_meeting.id)


@pytest.mark.django_db
def test_meetings_for_list_filters_by_time_window(body: OParlBody, meeting: OParlMeeting) -> None:
    bodies = OParlBody.objects.filter(pk=body.pk)
    past = OParlMeeting.objects.create(
        external_id="https://ris.example.org/meeting/past",
        body=body,
        name="Alte Sitzung",
        start=timezone.now() - timedelta(days=10),
    )
    now = timezone.now()
    assert selectors.meetings_for_list(bodies, "upcoming", now) == [meeting]
    assert selectors.meetings_for_list(bodies, "past", now) == [past]
    assert set(selectors.meetings_for_list(bodies, "all", now)) == {meeting, past}

    filtered = selectors.filter_meetings([meeting, past], committee_ids=[], committee_filter="", search_query="alte")
    assert filtered == [past]


# ---------------------------------------------------------------------------
# Position
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_save_position_partial_update_and_derived_status(
    org: Any, meeting: OParlMeeting, item: OParlAgendaItem, member: Any
) -> None:
    payload = services.save_position(org, meeting, item, member, {"position": "for", "reasoning": "Passt."})

    assert payload["position"] == "for"
    assert payload["position_display"] == "Zustimmung"
    assert payload["reasoning"] == "Passt."
    assert payload["set_by"] == member.user.get_display_name()
    assert "success" not in payload

    position = AgendaItemPosition.objects.get(organization=org, agenda_item=item)
    assert decrypted(position, "reasoning") == "Passt."
    assert serialize_position(position)["outcome_display"] == ""

    # Erster inhaltlicher Save markiert die Vorbereitung (abgeleiteter Status)
    preparation = MeetingPreparation.objects.get(organization=org, meeting=meeting)
    assert preparation.is_prepared is True
    assert preparation.prepared_by == member

    # Partieller Save ändert nur das übergebene Feld
    services.save_position(org, meeting, item, member, {"is_final": "on"})
    position.refresh_from_db()
    assert position.is_final is True
    assert position.position == "for"


@pytest.mark.django_db
def test_save_position_andere_als_freitext(org: Any, meeting: OParlMeeting, item: OParlAgendaItem, member: Any) -> None:
    """„Andere …“: eigener Text zur Position ``other``, verschlüsselt; jede andere Position leert ihn."""
    payload = services.save_position(
        org, meeting, item, member, {"position": "other", "position_text": "  Zustimmung mit Maßgabe  "}
    )

    assert payload["position"] == "other"
    assert payload["position_text"] == "Zustimmung mit Maßgabe"
    assert payload["position_display"] == "Zustimmung mit Maßgabe"
    position = AgendaItemPosition.objects.get(organization=org, agenda_item=item)
    assert position.position_text_encrypted
    assert b"Zustimmung" not in bytes(position.position_text_encrypted)
    assert position.position_anzeige == "Zustimmung mit Maßgabe"

    # Nur der Text ändert sich, die Position bleibt „Andere“
    services.save_position(org, meeting, item, member, {"position_text": "Verweisung in den Bauausschuss"})
    position.refresh_from_db()
    assert position.position == "other"
    assert decrypted(position, "position_text") == "Verweisung in den Bauausschuss"

    # Eine feste Position verwirft den eigenen Text
    payload = services.save_position(org, meeting, item, member, {"position": "refer"})
    assert payload["position_text"] == ""
    assert payload["position_display"] == "Verweisung"
    position.refresh_from_db()
    assert position.position_text_encrypted is None

    # Ein Text ohne „Andere“ wird nicht gespeichert; „Andere“ ohne Text heißt „Andere“
    services.save_position(org, meeting, item, member, {"position_text": "Ohne Wirkung"})
    position.refresh_from_db()
    assert position.position_text_encrypted is None
    assert services.save_position(org, meeting, item, member, {"position": "other"})["position_display"] == "Andere"


@pytest.mark.django_db
def test_save_position_andere_zu_lang(org: Any, meeting: OParlMeeting, item: OParlAgendaItem, member: Any) -> None:
    with pytest.raises(PreparationError) as excinfo:
        services.save_position(org, meeting, item, member, {"position": "other", "position_text": "x" * 201})
    assert excinfo.value.status == 400
    assert not AgendaItemPosition.objects.filter(agenda_item=item).exists()


@pytest.mark.django_db
def test_save_position_rejects_invalid_values_without_side_effects(
    org: Any, meeting: OParlMeeting, item: OParlAgendaItem, member: Any
) -> None:
    with pytest.raises(PreparationError) as excinfo:
        services.save_position(org, meeting, item, member, {"position": "maybe"})
    assert excinfo.value.status == 400
    with pytest.raises(PreparationError):
        services.save_position(org, meeting, item, member, {"outcome": "unknown"})
    assert not AgendaItemPosition.objects.filter(agenda_item=item).exists()


@pytest.mark.django_db
def test_save_position_concurrent_first_save_lands_on_existing_row(
    org: Any, meeting: OParlMeeting, item: OParlAgendaItem, member: Any, other_member: Any, monkeypatch: Any
) -> None:
    """Gleichzeitige Erstanlage (#926): Zwischen Lesen und Anlegen legt ein anderes Mitglied die Zeile an."""
    from django.db.models.query import QuerySet

    original_get = QuerySet.get
    zuvorgekommen: list[AgendaItemPosition] = []

    def get_mit_wettlauf(self: QuerySet[Any], *args: Any, **kwargs: Any) -> Any:
        if self.model is AgendaItemPosition and not zuvorgekommen:
            # Der Lesezugriff von save_position findet noch nichts, dann speichert die Kollegin zuerst
            zuvorgekommen.append(
                AgendaItemPosition.objects.create(
                    organization=org, agenda_item=item, position="against", set_by=other_member
                )
            )
            raise AgendaItemPosition.DoesNotExist
        return original_get(self, *args, **kwargs)

    monkeypatch.setattr(QuerySet, "get", get_mit_wettlauf)
    payload = services.save_position(org, meeting, item, member, {"reasoning": "Zu teuer."})

    assert zuvorgekommen
    position = AgendaItemPosition.objects.get(organization=org, agenda_item=item)
    assert position.pk == zuvorgekommen[0].pk
    # Beide Saves sind erhalten: Position der Kollegin, Begründung aus dem zweiten Save
    assert position.position == "against"
    assert decrypted(position, "reasoning") == "Zu teuer."
    assert payload["position"] == "against"
    assert payload["reasoning"] == "Zu teuer."


# ---------------------------------------------------------------------------
# Private Notiz und Redebeitrag
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_save_private_note_is_per_member_and_encrypted(
    org: Any, meeting: OParlMeeting, item: OParlAgendaItem, member: Any, other_member: Any
) -> None:
    services.save_private_note(org, item, member, "   ")
    assert not MeetingPreparation.objects.filter(organization=org, meeting=meeting).exists()

    note = services.save_private_note(org, item, member, "Nachfragen zum Budget")
    assert note.content_encrypted != "Nachfragen zum Budget"
    assert decrypted(note, "content") == "Nachfragen zum Budget"
    assert selectors.get_private_note(member, item.id) == note
    assert selectors.get_private_note(other_member, item.id) is None
    assert MeetingPreparation.objects.filter(organization=org, meeting=meeting, is_prepared=True).exists()


@pytest.mark.django_db
def test_save_speech_note_rejects_inaccessible_document_before_creating(
    org: Any, item: OParlAgendaItem, member: Any, other_member: Any
) -> None:
    from apps.work.motions.models import Motion

    private_doc = Motion.objects.create(organization=org, author=other_member, title="Privat", visibility="private")

    with pytest.raises(PreparationError) as excinfo:
        services.save_speech_note(org, item, member, {"linked_document": str(private_doc.id), "title": "x"})
    assert excinfo.value.status == 403
    assert not AgendaSpeechNote.objects.filter(author=member).exists()

    note = services.save_speech_note(
        org, item, member, {"content": "<p>Rede</p>", "estimated_duration": "abc", "is_shared": "true"}
    )
    assert decrypted(note, "content") == "<p>Rede</p>"
    assert note.estimated_duration == 0
    assert note.is_shared is True
    assert list(selectors.shared_speeches(org, item, exclude_author=other_member)) == [note]
    assert list(selectors.shared_speeches(org, item, exclude_author=member)) == []

    services.delete_speech_note(member, item.id)
    assert selectors.get_own_speech(member, item) is None


# ---------------------------------------------------------------------------
# Diskussions-Thread
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_create_thread_note_routes_to_agenda_note_without_paper(
    org: Any, meeting: OParlMeeting, item: OParlAgendaItem, member: Any, other_member: Any
) -> None:
    with pytest.raises(PreparationError):
        services.create_thread_note(org, meeting, item, member, {"content": "  "})

    serialized = services.create_thread_note(
        org, meeting, item, member, {"content": "Diskussion", "visibility": "unbekannt", "is_decision": "1"}
    )
    assert serialized["source"] == "agenda_note"
    assert serialized["visibility"] == "organization"
    assert serialized["is_decision"] is True
    note = AgendaItemNote.objects.get(id=serialized["id"])
    assert decrypted(note, "content") == "Diskussion"
    assert selectors.thread_notes(org, item.id) == [note]

    # Nur der Autor darf löschen; fremde IDs liefern False (-> 404 in der View)
    assert services.delete_thread_note(other_member, note.id) is False
    assert services.delete_thread_note(member, note.id) is True
    assert selectors.thread_notes(org, item.id) == []


@pytest.mark.django_db
def test_create_thread_note_uses_paper_comment_for_items_with_paper(
    org: Any, meeting: OParlMeeting, paper_item: tuple[OParlAgendaItem, OParlPaper], member: Any
) -> None:
    agenda_item, paper = paper_item
    assert selectors.get_primary_paper_for_item(agenda_item) == paper

    serialized = services.create_thread_note(org, meeting, agenda_item, member, {"content": "Zur Vorlage"})
    assert serialized["source"] == "paper_comment"
    comment = PaperComment.objects.get(id=serialized["id"])
    assert comment.paper == paper
    assert comment.organization == org
    assert selectors.visible_paper_comments(paper, member) == [comment]

    assert services.delete_thread_note(member, comment.id) is True
    assert not PaperComment.objects.filter(id=comment.id).exists()


# ---------------------------------------------------------------------------
# Anlagen und Datei-Anmerkungen
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_add_document_link_validates_title_and_paper_anchor(
    org: Any, body: OParlBody, meeting: OParlMeeting, paper_item: tuple[OParlAgendaItem, OParlPaper], member: Any
) -> None:
    agenda_item, paper = paper_item
    with pytest.raises(PreparationError):
        services.add_document_link(org, meeting, agenda_item, member, {"title": " ", "url": "https://x.example"})

    foreign_paper = OParlPaper.objects.create(external_id="https://ris.example.org/paper/99", body=body)
    doc = services.add_document_link(
        org,
        meeting,
        agenda_item,
        member,
        {"title": "Fremde Vorlage", "url": "https://x.example", "paper_id": str(foreign_paper.id)},
    )
    assert doc.paper is None  # nicht von diesem TOP beraten -> kein Anker
    # Geteilt trotzdem: Der TOP berät eine Vorlage, die Anlage gilt für sie (#1875)
    assert doc.share_across_committees is True

    shared = services.add_document_link(
        org,
        meeting,
        agenda_item,
        member,
        {"title": "Gutachten", "url": "https://x.example/g", "paper_id": str(paper.id), "share_across_committees": "1"},
    )
    assert shared.paper == paper
    assert shared.share_across_committees is True

    docs = selectors.documents_with_annotation_counts(org, agenda_item)
    assert {d.id for d, _count in docs} == {doc.id, shared.id}
    assert all(count == 0 for _doc, count in docs)

    assert services.delete_document(member, doc.id) is True
    assert not AgendaSupplementaryDocument.objects.filter(id=doc.id).exists()
    assert services.delete_document(member, doc.id) is False


@pytest.mark.django_db
def test_file_annotations_are_org_bound_and_author_deletable(
    org: Any, body: OParlBody, member: Any, other_member: Any, make_member: Any
) -> None:
    ris_file = OParlFile.objects.create(external_id="https://ris.example.org/file/1", body=body, name="Anlage.pdf")

    with pytest.raises(Http404):
        selectors.resolve_file_anchor(org, "unknown", ris_file.id)
    anchor = selectors.resolve_file_anchor(org, "oparl", ris_file.id)
    assert anchor == {"oparl_file": ris_file}

    with pytest.raises(PreparationError):
        services.add_file_annotation(org, member, anchor, {"content": "", "page": "2"})
    serialized, count = services.add_file_annotation(org, member, anchor, {"content": "Seite 2 prüfen", "page": "x"})
    assert serialized["page"] == 1
    assert count == 1
    annotation = FileAnnotation.objects.get(id=serialized["id"])
    assert selectors.file_annotations(org, anchor) == [annotation]

    # Nur der Autor darf löschen (403); andere Organisationen sehen die Anmerkung nicht (False -> 404)
    with pytest.raises(PreparationError) as excinfo:
        services.delete_file_annotation(org, other_member, annotation.id)
    assert excinfo.value.status == 403

    from apps.common.tests.factories import OrganizationFactory

    organization_factory: Any = OrganizationFactory
    other_org = organization_factory(name="Andere Fraktion", slug="andere-fraktion")
    stranger = make_member(other_org, ["meetings.prepare"], email="fremd@example.org")
    assert services.delete_file_annotation(other_org, stranger, annotation.id) is False
    assert services.delete_file_annotation(org, member, annotation.id) is True


# ---------------------------------------------------------------------------
# Vorbereitungsseite und Zusammenfassung
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_load_preparation_data_and_prepare_config(
    org: Any, meeting: OParlMeeting, item: OParlAgendaItem, paper_item: tuple[OParlAgendaItem, OParlPaper], member: Any
) -> None:
    agenda_item, paper = paper_item
    services.save_position(org, meeting, item, member, {"position": "against"})
    services.save_speech_note(org, agenda_item, member, {"title": "Mein Beitrag"})
    preparation = services.ensure_preparation(org, meeting, member)
    services.save_meeting_notes(org, meeting, member, "Allgemeines")

    data = selectors.load_preparation_data(org, member, meeting)
    assert [entry.item for entry in data.prepared_items] == [item, agenda_item]
    assert data.prepared_items[0].position is not None
    assert data.prepared_items[1].primary_paper == paper
    assert data.stats == {"total_items": 2, "positioned": 1, "want_to_speak": 1, "with_notes": 0}
    assert data.consultations_by_paper[paper.id][0]["isCurrent"] is True
    assert "_sort" not in data.consultations_by_paper[paper.id][0]

    preparation.refresh_from_db()
    config = build_prepare_config(
        organization=org,
        meeting=meeting,
        preparation=preparation,
        data=data,
        current_user_name="Test",
        account_id=str(member.user.pk),
    )
    assert config["orgSlug"] == org.slug
    # Sicherung im Browser je Konto und Organisation: Kennungen, nicht Namen (#854)
    assert config["accountId"] == str(member.user.pk)
    assert config["orgId"] == str(org.id)
    assert config["orgNotes"] == "Allgemeines"
    assert [entry["name"] for entry in config["items"]] == ["Haushalt", "Spielplatz"]
    assert config["items"][0]["position"] == "against"
    assert config["items"][1]["paper"]["reference"] == "V/2026/1"
    assert config["items"][1]["speechTitle"] == "Mein Beitrag"
    assert config["urls"]["summary"].endswith(f"/meetings/{meeting.id}/summary/")


@pytest.mark.django_db
def test_group_positions_by_type_and_preparation_actions(
    org: Any, meeting: OParlMeeting, item: OParlAgendaItem, member: Any
) -> None:
    services.save_position(org, meeting, item, member, {"position": "defer"})
    positions_by_type, sections, has_positions = selectors.group_positions_by_type(
        selectors.positions_for_meeting(org, meeting)
    )
    assert has_positions is True
    assert len(positions_by_type["defer"]) == 1
    assert "open" not in {section["code"] for section in sections}

    services.reopen_preparation(org, meeting, member)
    preparation = selectors.get_preparation(org, meeting)
    assert preparation is not None
    assert preparation.is_prepared is False
    services.save_meeting_notes(org, meeting, member, "Notiz")
    preparation.refresh_from_db()
    assert decrypted(preparation, "notes") == "Notiz"
    assert preparation.is_prepared is True
    assert services.complete_preparation(org, meeting, member).prepared_by == member


# ---------------------------------------------------------------------------
# Anlagen gelten für die Vorlage, in allen beratenden Gremien (Issue #1875)
# ---------------------------------------------------------------------------


def _top_mit_vorlage(body: OParlBody, sitzung: OParlMeeting, nummer: str, paper: OParlPaper) -> OParlAgendaItem:
    top = OParlAgendaItem.objects.create(
        external_id=f"{sitzung.external_id}/top/{nummer}", meeting=sitzung, number=nummer, name="TOP", order=int(nummer)
    )
    OParlConsultation.objects.create(
        external_id=f"{top.external_id}/beratung",
        body=body,
        paper=paper,
        agenda_item_external_id=top.external_id,
        meeting_external_id=sitzung.external_id,
        role="Vorberatung",
    )
    return top


@pytest.mark.django_db
def test_anlage_aus_dem_ausschuss_steht_auch_am_top_des_rates(
    org: Any, body: OParlBody, meeting: OParlMeeting, paper_item: tuple[OParlAgendaItem, OParlPaper], member: Any
) -> None:
    # TOP 7 im Finanzausschuss: Änderungsantrag der Koalition zu Vorlage XYZ; TOP 2 im Rat (paper_item) berät sie auch
    rat_top, vorlage = paper_item
    ausschuss = OParlMeeting.objects.create(
        external_id="https://ris.example.org/meeting/fa", body=body, name="Finanzausschuss", start=timezone.now()
    )
    fa_top = _top_mit_vorlage(body, ausschuss, "7", vorlage)
    andere = OParlPaper.objects.create(external_id="https://ris.example.org/paper/andere", body=body, name="Andere")
    fremder_top = _top_mit_vorlage(body, ausschuss, "8", andere)

    # Wie aus der Vorbereitung (ohne Haken, ohne Vorlagen-Anker) …
    aenderungsantrag = services.add_document_link(
        org, ausschuss, fa_top, member, {"title": "Änderungsantrag Koalition", "url": "https://x.example/aa"}
    )
    assert aenderungsantrag.share_across_committees is True
    # … und wie eine ältere Anlage, die nie geteilt wurde (Haken war aus)
    aelter = AgendaSupplementaryDocument.objects.create(
        organization=org,
        added_by=member,
        agenda_item=fa_top,
        document_type="link",
        title="Stellungnahme",
        url="https://x.example/st",
    )

    am_rat = {d.id for d, _count in selectors.documents_with_annotation_counts(org, rat_top)}
    assert am_rat == {aenderungsantrag.id, aelter.id}
    assert {d.id for d, _count in selectors.documents_with_annotation_counts(org, fa_top)} == am_rat
    assert selectors.documents_with_annotation_counts(org, fremder_top) == []

    # Ganze Sitzung (Seite der Vorbereitung): dieselben Anlagen am TOP des Rates, als aus einem anderen Gremium
    data = selectors.load_preparation_data(org, member, meeting)
    eintrag = next(e for e in data.prepared_items if e.item == rat_top)
    assert {d.id for d in eintrag.documents} == am_rat
    assert all(d.agenda_item_id != rat_top.id for d in eintrag.documents)

    # Org-Grenze: Eine andere Fraktion derselben Kommune sieht nichts davon
    from apps.common.tests.factories import OrganizationFactory
    from apps.tenants.models import Organization

    andere_fraktion = cast(Organization, OrganizationFactory(name="Andere Fraktion", slug="andere-fraktion"))  # type: ignore[no-untyped-call]
    andere_fraktion.body = body
    andere_fraktion.save(update_fields=["body"])
    assert selectors.documents_with_annotation_counts(andere_fraktion, rat_top) == []


@pytest.mark.django_db
def test_anlage_am_top_mit_genannter_beratung_steht_auch_im_rat(
    org: Any, body: OParlBody, paper_item: tuple[OParlAgendaItem, OParlPaper], member: Any
) -> None:
    """SD.NET-Rückfall (#1523): Der Ausschuss-TOP nennt seine Beratung, die Beratung trägt noch keinen TOP."""
    rat_top, vorlage = paper_item
    ausschuss = OParlMeeting.objects.create(
        external_id="https://ris.example.org/meeting/fa", body=body, name="Finanzausschuss", start=timezone.now()
    )
    fa_top = OParlAgendaItem.objects.create(
        external_id="https://ris.example.org/meeting/fa/top/7",
        meeting=ausschuss,
        number="7",
        name="TOP",
        order=7,
        raw_json={"consultation": {"id": "https://ris.example.org/consultation/fa-7"}},
    )
    OParlConsultation.objects.create(
        external_id="https://ris.example.org/consultation/fa-7",
        body=body,
        paper=vorlage,
        agenda_item_external_id=None,
        meeting_external_id=ausschuss.external_id,
    )
    anlage = AgendaSupplementaryDocument.objects.create(
        organization=org,
        added_by=member,
        agenda_item=fa_top,
        document_type="link",
        title="Änderungsantrag",
        url="https://x.example/aa",
    )

    assert {d.id for d, _count in selectors.documents_with_annotation_counts(org, rat_top)} == {anlage.id}
    data = selectors.load_preparation_data(org, member, rat_top.meeting)
    eintrag = next(e for e in data.prepared_items if e.item == rat_top)
    assert [d.id for d in eintrag.documents] == [anlage.id]


@pytest.mark.django_db
def test_genannte_beratung_gilt_nur_in_ihrer_quelle(
    org: Any, body: OParlBody, paper_item: tuple[OParlAgendaItem, OParlPaper], member: Any
) -> None:
    """Rückfall (#1523): Eine Beratung ohne Kommune hebt die Quellenbindung der anderen genannten Beratungen nicht auf."""
    rat_top, vorlage = paper_item
    ausschuss = OParlMeeting.objects.create(
        external_id="https://ris.example.org/meeting/fa", body=body, name="Finanzausschuss", start=timezone.now()
    )
    andere_quelle = OParlSource.objects.create(name="Anderes RIS", url="https://ris.example.net/system")
    anderer_body = OParlBody.objects.create(
        external_id="https://ris.example.net/body/1", source=andere_quelle, name="Andere Stadt"
    )

    def top_nennt(nummer: str, beratung: str, beratung_body: OParlBody | None) -> AgendaSupplementaryDocument:
        top = OParlAgendaItem.objects.create(
            external_id=f"https://ris.example.org/meeting/fa/top/{nummer}",
            meeting=ausschuss,
            number=nummer,
            name="TOP",
            order=int(nummer),
            raw_json={"consultation": beratung},
        )
        OParlConsultation.objects.create(
            external_id=beratung, body=beratung_body, paper=vorlage, agenda_item_external_id=None
        )
        return AgendaSupplementaryDocument.objects.create(
            organization=org,
            added_by=member,
            agenda_item=top,
            document_type="link",
            title=f"Anlage {nummer}",
            url="https://x.example/a",
        )

    altbestand = top_nennt("7", "https://ris.example.org/consultation/ohne-kommune", None)
    fremd = top_nennt("8", "https://ris.example.net/consultation/fremd", anderer_body)

    am_rat = {d.id for d, _count in selectors.documents_with_annotation_counts(org, rat_top)}
    assert am_rat == {altbestand.id}
    assert fremd.id not in am_rat
