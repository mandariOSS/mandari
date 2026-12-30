# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ablauf „Position“ (Issue #1839): Kommt eine Vorlage nach dem Ausschuss ins nächste Gremium, wandert die Position mit.

Die Vorbereitung des neuen TOPs schlägt Position, Begründung und Redenotizen der letzten Beratung vor, mit Herkunft
(„beraten am … im …“). Erst „Übernehmen“ trägt sie ein (:func:`uebernehmen`); schon Eingetragenes bleibt stehen.

Neu beraten muss die Fraktion nur, wenn die Vorlage seither eine neue Fassung oder einen Änderungsantrag bekommen hat
oder das Gremium anders entschieden hat als die Fraktion. Dann schlägt die Vorbereitung nichts vor, und die Vorlage
kommt mit dem Grund noch einmal als Vorschlag in die Fraktionssitzung (:func:`neu_zu_beraten`, gelesen von
``apps.work.faction.ris_vorschlaege``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import POSITION, aufgaben, eingeschaltet
from .ergebnis import weicht_ab

if TYPE_CHECKING:
    from uuid import UUID

    from apps.tenants.models import Membership, Organization
    from apps.work.meetings.models import AgendaItemPosition
    from insight_core.models import OParlAgendaItem, OParlMeeting

#: So lange nach der Beratung wandert eine Position noch mit
ZEITRAUM: Final = timedelta(days=365)


@dataclass
class Stand:
    """Kommende Ratspunkte zu Vorlagen, zu denen die Fraktion schon eine Position hat."""

    #: Punkt → Position der letzten Beratung, die er vorgeschlagen bekommt
    mitgewandert: dict[UUID, AgendaItemPosition] = field(default_factory=dict)
    #: Punkt → Grund, aus dem die Fraktion neu berät
    neu_beraten: dict[UUID, str] = field(default_factory=dict)


def herkunft(position: AgendaItemPosition) -> str:
    """„beraten am 03.02.2027: Verkehrsausschuss“, wie die Vorbereitung sie neben dem Vorschlag nennt."""
    sitzung = position.agenda_item.meeting
    wann = f" am {aufgaben.tag(sitzung.start)}" if sitzung.start else ""
    return f"beraten{wann}: {sitzung.bezeichnung()}"


def _grund(quelle: AgendaItemPosition, vorlagen: set[UUID], fassungen: dict[tuple[UUID, date], str]) -> str:
    """Warum die Fraktion neu berät, sonst leer. Ein nichtöffentliches Ergebnis steht nicht im Grund."""
    from hub.ris import folgeberatung

    punkt = quelle.agenda_item
    if punkt.meeting.start is None:
        return ""
    wo = f"{punkt.meeting.bezeichnung()} am {aufgaben.tag(punkt.meeting.start)}"
    if weicht_ab(quelle.position, quelle.outcome):
        if not punkt.public:
            return "Erneute Beratung: Das Ergebnis der letzten Beratung weicht von der Position der Fraktion ab."
        return f"Erneute Beratung: {wo} – {quelle.get_outcome_display()}, abweichend von der Position der Fraktion."
    seit = timezone.localdate(punkt.meeting.start)
    for vorlage in sorted(vorlagen):
        if (vorlage, seit) not in fassungen:
            fassungen[(vorlage, seit)] = folgeberatung.neue_fassung(vorlage, seit)
        if fassung := fassungen[(vorlage, seit)]:
            return f"Erneute Beratung: neue Fassung oder Änderungsantrag seit der letzten Beratung ({fassung})."
    return ""


def stand(organization: Organization, *, jetzt: datetime) -> Stand:
    """Mitwandernde Positionen und neu zu beratende Punkte der Organisation, aus dem heutigen Bestand gelesen."""
    from apps.work.meetings.models import AgendaItemPosition
    from apps.work.meetings.selectors import organization_bodies
    from hub.ris import folgeberatung

    ergebnis = Stand()
    bodies = organization_bodies(organization)
    if bodies is None or not eingeschaltet(organization, POSITION):
        return ergebnis
    eigene = {
        position.agenda_item_id: position
        for position in AgendaItemPosition.objects.filter(
            organization=organization,
            agenda_item__meeting__start__lte=jetzt,
            agenda_item__meeting__start__gte=jetzt - ZEITRAUM,
        )
        .exclude(position="open")
        .select_related("agenda_item__meeting", "organization")
    }
    if not eigene:
        return ergebnis
    quellen: dict[UUID, AgendaItemPosition] = {}
    vorlagen: dict[tuple[UUID, UUID], set[UUID]] = {}
    for folge in folgeberatung.folgeberatungen(bodies, eigene, jetzt=jetzt):
        quelle = eigene[folge.vorher]
        bisher = quellen.get(folge.punkt.pk)
        if bisher is None or _beginn(quelle) > _beginn(bisher):
            quellen[folge.punkt.pk] = quelle
        vorlagen.setdefault((folge.punkt.pk, folge.vorher), set()).add(folge.paper_id)
    fassungen: dict[tuple[UUID, date], str] = {}
    for punkt_id, quelle in quellen.items():
        grund = _grund(quelle, vorlagen[(punkt_id, quelle.agenda_item_id)], fassungen)
        if grund:
            ergebnis.neu_beraten[punkt_id] = grund
        else:
            ergebnis.mitgewandert[punkt_id] = quelle
    return ergebnis


def _beginn(position: AgendaItemPosition) -> tuple[datetime, str]:
    beginn = position.agenda_item.meeting.start
    assert beginn is not None  # die Abfrage nimmt nur Sitzungen mit Beginn
    return beginn, str(position.pk)


def neu_zu_beraten(organization: Organization, *, jetzt: datetime) -> dict[UUID, str]:
    """Kommende Ratspunkte, über deren Vorlage die Fraktion trotz Position neu berät, mit Grund."""
    return stand(organization, jetzt=jetzt).neu_beraten


def abgleichen(organization: Organization, *, jetzt: datetime) -> int:
    """
    Vorschläge an den kommenden Ratspunkten auf den Stand bringen; Zahl der Änderungen. Ein übernommener oder verworfener
    Vorschlag kommt nicht wieder, ein offener verschwindet, sobald es eine eigene Position oder einen Grund zum erneuten
    Beraten gibt oder die Sitzung begonnen hat.
    """
    from apps.work.meetings.models import AgendaItemPosition
    from apps.work.meetings.services import position_senden

    soll = stand(organization, jetzt=jetzt).mitgewandert
    geaendert: list[AgendaItemPosition] = []
    with transaction.atomic():
        je_punkt = {
            p.agenda_item_id: p
            for p in AgendaItemPosition.objects.select_for_update().filter(
                Q(agenda_item__in=list(soll)) | Q(carry_state="open"), organization=organization
            )
        }
        for punkt_id, quelle in soll.items():
            position = je_punkt.pop(punkt_id, None)
            if position is None:
                position, _ = AgendaItemPosition.objects.select_for_update().get_or_create(
                    organization=organization, agenda_item_id=punkt_id
                )
            if position.position != "open" or position.carry_state in ("adopted", "dismissed"):
                je_punkt[punkt_id] = position
                continue
            if position.carry_state != "open" or position.carried_from_id != quelle.pk:
                position.carry_state, position.carried_from = "open", quelle
                geaendert.append(position)
        for position in je_punkt.values():
            if position.carry_state == "open":
                position.carry_state, position.carried_from = "", None
                geaendert.append(position)
        for position in geaendert:
            position.save(update_fields=["carry_state", "carried_from"])
            position_senden(position)
    return len(geaendert)


# =============================================================================
# Entscheiden
# =============================================================================


def _offener_vorschlag(organization: Organization, agenda_item: OParlAgendaItem) -> AgendaItemPosition:
    from apps.work.meetings.models import AgendaItemPosition
    from apps.work.meetings.services import PreparationError

    position = (
        AgendaItemPosition.objects.select_for_update(of=("self",))
        .select_related("carried_from__agenda_item__meeting", "carried_from__organization", "organization")
        .filter(organization=organization, agenda_item=agenda_item, carry_state="open", carried_from__isnull=False)
        .first()
    )
    if position is None:
        raise PreparationError("Über diesen Vorschlag ist schon entschieden.")
    return position


@transaction.atomic
def uebernehmen(
    organization: Organization, meeting: OParlMeeting, agenda_item: OParlAgendaItem, membership: Membership
) -> dict[str, Any]:
    """Vorgeschlagene Position eintragen, mit Begründung und Redenotizen; was schon dasteht, bleibt."""
    from apps.work.meetings.serializers import decrypted
    from apps.work.meetings.services import save_position

    position = _offener_vorschlag(organization, agenda_item)
    quelle = position.carried_from
    assert quelle is not None
    position.carry_state = "adopted"
    position.save(update_fields=["carry_state"])
    angaben: dict[str, Any] = {
        "position": quelle.position,
        "position_text": decrypted(quelle, "position_text"),
        "is_final": quelle.is_final,
    }
    if not decrypted(position, "reasoning").strip():
        angaben["reasoning"] = decrypted(quelle, "reasoning")
    _redenotizen(organization, quelle.agenda_item, agenda_item)
    return save_position(organization, meeting, agenda_item, membership, angaben)


def _redenotizen(organization: Organization, von: OParlAgendaItem, nach: OParlAgendaItem) -> None:
    """Redenotizen je Autorin bzw. Autor mitnehmen; wer am neuen TOP schon eine hat, behält sie."""
    from apps.work.meetings.models import AgendaSpeechNote
    from apps.work.meetings.serializers import decrypted, set_encrypted

    vorhanden = set(
        AgendaSpeechNote.objects.filter(organization=organization, agenda_item=nach).values_list("author_id", flat=True)
    )
    for notiz in AgendaSpeechNote.objects.filter(
        organization=organization, agenda_item=von, author__isnull=False, author__is_active=True
    ).select_related("organization"):
        inhalt = decrypted(notiz, "content")
        if notiz.author_id in vorhanden or not (inhalt.strip() or notiz.linked_document_id):
            continue
        kopie = AgendaSpeechNote(
            organization=organization,
            author_id=notiz.author_id,
            agenda_item=nach,
            title=notiz.title,
            estimated_duration=notiz.estimated_duration,
            linked_document_id=notiz.linked_document_id,
            is_shared=notiz.is_shared,
        )
        set_encrypted(kopie, "content", inhalt)
        kopie.save()


@transaction.atomic
def verwerfen(organization: Organization, agenda_item: OParlAgendaItem) -> dict[str, Any]:
    """Vorschlag ablehnen; die Position des TOPs bleibt offen."""
    from apps.work.meetings.services import position_senden

    position = _offener_vorschlag(organization, agenda_item)
    position.carry_state = "dismissed"
    position.save(update_fields=["carry_state"])
    return position_senden(position)
