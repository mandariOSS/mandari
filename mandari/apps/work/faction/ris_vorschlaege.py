# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vorlagen aus dem Ratsinformationssystem als Vorschläge in die Fraktionssitzung legen (Issue #1826).

Erscheint im RIS eine Tagesordnung oder eine Beratung in einem Gremium der Fraktion, schlägt Work die Vorlagen für die
nächste Fraktionssitzung davor vor. Wer die Tagesordnung genehmigt, nimmt auf oder lehnt ab, einzeln oder gesammelt;
erst dann entsteht der TOP. „Vorlagen importieren“ (``ratssitzung.py``, Issue #1819) bleibt daneben bestehen.

- **Unsere Gremien** (:func:`unsere_gremien`): die Gremien, die den aktiven Mitgliedern zugeordnet sind oder in denen
  sie laut RIS sitzen (``kalender.gremien_der_organisation``), ohne Fraktionen; ist keines bekannt, alle Gremien der
  Kommunen der Organisation.
- **Welche Sitzung** (:func:`_ziel`): die nächste geplante Sitzung, an der die ganze Fraktion teilnimmt oder deren Art
  genau dieses Gremium vorbereitet, mit Beginn vor der Beratung. Gibt es keine, wartet die Vorlage: Der nächste Abgleich
  findet sie wieder.
- **Nicht doppelt:** Eine Vorlage, die in einer Fraktionssitzung der Organisation schon einmal TOP oder Vorschlag war
  (auch abgelehnt), kommt nicht noch einmal. Ein offener Vorschlag, dessen Sitzung vorbei oder abgesagt ist, zieht in
  die nächste um, solange die Beratung noch ansteht.
- **Noch einmal:** Hat die Fraktion die Vorlage schon beraten und steht sie nun im nächsten Gremium, kommt sie nur wieder,
  wenn es eine neue Fassung gibt oder das Ergebnis von der Position abweicht (``apps.work.durchlauf.position``, Issue
  #1839); der Grund steht dann in der Beschreibung des Vorschlags.
- **Bezug nachtragen:** Steht eine Vorlage erst später auf einer Tagesordnung, bekommt der vorhandene TOP den Ratspunkt.
- **Nichtöffentliche Ratspunkte** werden nichtöffentliche Vorschläge (nur Vereidigte sehen sie) und nur in
  Sitzungsarten mit nichtöffentlichem Teil vorgeschlagen.

Den Takt geben die Ereignisse der Datendrehscheibe vor (Abonnement ``work.vorschlaege``, :func:`aus_dem_ris`), dazu eine
neu angelegte Fraktionssitzung und stündlich der Erzeugungslauf der Sitzungen (:func:`alle_abgleichen`). Der Abgleich
(:func:`abgleichen`) stellt jedes Mal denselben Sollzustand her; doppelt zugestellte Ereignisse ändern nichts.

Abschaltbar je Organisation: Einstellungen › Fraktionssitzungen, „Vorlagen automatisch vorschlagen“
(``organization.settings["faction"]["ris_proposals"]``, Standard an).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, Final, cast

from django.db import transaction
from django.utils import timezone
from django.utils.functional import cached_property

if TYPE_CHECKING:
    from uuid import UUID

    from apps.tenants.models import Organization
    from hub.ris.recherche import Beratung

    from .models import FactionAgendaItem, FactionMeeting

logger = logging.getLogger(__name__)

#: Schalter der Organisation (``organization.settings["faction"]``)
SCHALTER: Final = "ris_proposals"
#: Wie weit im Voraus Beratungen Vorschläge werden; ebenso lange zurück zählt eine Vorlage, deren Beratung noch keine
#: Sitzung nennt, als neu
VORLAUF: Final = timedelta(days=28)
#: Platz offener Vorschläge (wie ``AgendaProposalService.create_proposal``); die Annahme vergibt den richtigen
PLATZ: Final = 9999

ABONNEMENT: Final = "work.vorschlaege"
ABONNEMENT_BATCH: Final = 500
RIS_TYPEN: Final = (
    "ris.meeting.scheduled",
    "ris.meeting.changed",
    "ris.agendaitem.changed",
    "ris.consultation.changed",
)


@dataclass
class Abgleich:
    """Was ein Abgleich geändert hat."""

    vorgeschlagen: list[FactionAgendaItem] = field(default_factory=list)
    umgezogen: int = 0
    verknuepft: int = 0


def eingeschaltet(organization: Organization) -> bool:
    from .regeln import einstellungen_der_organisation

    return bool(einstellungen_der_organisation(organization).get(SCHALTER, True))


def unsere_gremien(organization: Organization, bodies: Any) -> frozenset[UUID]:
    """Gremien der Kommunen ``bodies``, in denen die Organisation vertreten ist; leer heißt: keine Angabe, alle gelten."""
    from apps.work.meetings.kalender import gremien_der_organisation
    from hub.ris import recherche

    return recherche.gremien_ohne_fraktionen(bodies, gremien_der_organisation(organization))


# =============================================================================
# Abgleich
# =============================================================================


def _offene_sitzungen(organization: Organization, jetzt: datetime) -> list[FactionMeeting]:
    """Sitzungen, die noch Vorschläge annehmen und noch nicht begonnen haben, die nächste zuerst."""
    from .agenda import PROPOSAL_OPEN_STATUSES
    from .models import FactionMeeting

    return list(
        FactionMeeting.objects.filter(organization=organization, status__in=PROPOSAL_OPEN_STATUSES, start__gt=jetzt)
        .select_related("organization", "meeting_type")
        .order_by("start", "pk")
    )


def _bereitet_vor(sitzung: FactionMeeting, gremien: frozenset[UUID]) -> bool:
    """Nimmt die ganze Fraktion teil, oder bereitet die Sitzungsart genau eines der beratenden Gremien vor?"""
    art = sitzung.meeting_type
    if art is None or art.participants_mode == "all":
        return True
    return art.participants_mode == "committee" and art.participants_committee_id in gremien


def _nichtoeffentlich(beratung: Beratung) -> bool:
    return beratung.agenda_item is not None and not beratung.agenda_item.public


def _passt(sitzung: FactionMeeting, beratung: Beratung) -> bool:
    """Liegt die Fraktionssitzung vor der Beratung, und kann sie die Vorlage aufnehmen?"""
    beginn = beratung.meeting.start if beratung.meeting is not None else None
    if beginn is not None and sitzung.start >= beginn:
        return False
    if _nichtoeffentlich(beratung) and not sitzung.nichtoeffentlich_erlaubt:
        return False
    return _bereitet_vor(sitzung, beratung.gremium_ids)


def _ziel(sitzungen: Iterable[FactionMeeting], beratung: Beratung) -> FactionMeeting | None:
    return next((s for s in sitzungen if _passt(s, beratung)), None)


def _gruppen(beratungen: list[Beratung]) -> list[list[Beratung]]:
    """Beratungen je Ratspunkt zusammenfassen (ein Punkt kann mehrere Vorlagen haben); ohne Punkt jede für sich."""
    gruppen: dict[Any, list[Beratung]] = {}
    for beratung in beratungen:
        schluessel = ("punkt", beratung.agenda_item.pk) if beratung.agenda_item else ("vorlage", beratung.paper.pk)
        gruppen.setdefault(schluessel, []).append(beratung)
    return list(gruppen.values())


def _titel(beratung: Beratung) -> str:
    from .ratssitzung import TITEL_LAENGE

    punkt = beratung.agenda_item
    name = (punkt.name if punkt is not None else "") or beratung.paper.name or beratung.paper.reference or "Vorlage"
    return " ".join(name.split())[:TITEL_LAENGE]


def abgleichen(organization: Organization, *, jetzt: datetime | None = None) -> Abgleich:
    """
    Vorschläge der Organisation auf den Stand des RIS bringen (siehe Modulbeschreibung). Ohne Kommune, mit dem Schalter
    aus oder ohne kommende Fraktionssitzung geschieht nichts. Gesperrt wird je Organisation, damit zwei Läufe
    dieselbe Vorlage nicht doppelt vorschlagen.
    """
    from apps.tenants.models import Organization as Organisation
    from apps.work.durchlauf.position import neu_zu_beraten
    from apps.work.meetings.selectors import organization_bodies
    from hub.ris import recherche

    ergebnis = Abgleich()
    jetzt = jetzt or timezone.now()
    bodies = organization_bodies(organization)
    if bodies is None or not organization.is_active or not eingeschaltet(organization):
        return ergebnis
    sitzungen = _offene_sitzungen(organization, jetzt)
    if not sitzungen:
        return ergebnis
    beratungen = recherche.anstehende_beratungen(
        bodies,
        gremien=unsere_gremien(organization, bodies),
        bis=jetzt + VORLAUF,
        ohne_sitzung_seit=timezone.localdate(jetzt) - VORLAUF,
        heute=jetzt,
    )
    if not beratungen:
        return ergebnis
    erneut = neu_zu_beraten(organization, jetzt=jetzt)
    with transaction.atomic():
        # FOR NO KEY UPDATE: andere Anlagen in der Organisation (Fremdschlüssel) laufen weiter
        list(Organisation.objects.select_for_update(no_key=True).filter(pk=organization.pk).values_list("pk"))
        je_vorlage = _bekannte(organization, [b.paper.pk for b in beratungen])
        punkte = _bekannte_punkte(organization, [b.agenda_item.pk for b in beratungen if b.agenda_item])
        for gruppe in _gruppen(beratungen):
            erste = gruppe[0]
            vorhanden = [item for b in gruppe for item in je_vorlage.get(b.paper.pk, [])]
            grund = erneut.get(erste.agenda_item.pk, "") if erste.agenda_item is not None else ""
            if vorhanden and not (grund and _abgeschlossen(vorhanden, jetzt)):
                ergebnis.verknuepft += _bezug_nachtragen(vorhanden, erste, punkte)
                ergebnis.umgezogen += _umziehen(vorhanden, erste, sitzungen, jetzt)
                continue
            if erste.agenda_item is not None and erste.agenda_item.pk in punkte:
                continue
            ziel = _ziel(sitzungen, erste)
            if ziel is not None:
                ergebnis.vorgeschlagen.append(_vorschlagen(ziel, gruppe, jetzt, grund))
    if ergebnis.vorgeschlagen:
        transaction.on_commit(partial(_melden, organization, [item.pk for item in ergebnis.vorgeschlagen]))
    return ergebnis


def _abgeschlossen(items: list[FactionAgendaItem], jetzt: datetime) -> bool:
    """Hat die Fraktion die Vorlage beraten, und steht sie in keiner kommenden Sitzung (auch nicht als Vorschlag)?"""
    return any(item.proposal_status == "active" for item in items) and all(
        item.meeting.start <= jetzt or item.meeting.status == "cancelled" for item in items
    )


def _bekannte(organization: Organization, vorlagen: list[Any]) -> dict[Any, list[FactionAgendaItem]]:
    """TOPs und Vorschläge (auch abgelehnte) aller Fraktionssitzungen der Organisation je Vorlage."""
    from .models import FactionAgendaItem

    paare = list(
        FactionAgendaItem.related_papers.through.objects.filter(
            factionagendaitem__meeting__organization=organization, oparlpaper_id__in=vorlagen
        ).values_list("oparlpaper_id", "factionagendaitem_id")
    )
    items = FactionAgendaItem.objects.select_related("meeting", "parent").in_bulk({item for _, item in paare})
    bekannt: dict[Any, list[FactionAgendaItem]] = {}
    for vorlage, item in paare:
        if item in items:
            bekannt.setdefault(vorlage, []).append(items[item])
    return bekannt


def _bekannte_punkte(organization: Organization, punkte: list[Any]) -> set[Any]:
    from .models import FactionAgendaItem

    return set(
        FactionAgendaItem.objects.filter(
            meeting__organization=organization, related_agenda_item_id__in=punkte
        ).values_list("related_agenda_item_id", flat=True)
    )


def _bezug_nachtragen(items: list[FactionAgendaItem], beratung: Beratung, punkte: set[Any]) -> int:
    """
    Vorhandenen TOPs der Vorlage ohne Ratspunkt den Punkt der Beratung eintragen, sobald es ihn gibt. Ein
    nichtöffentlicher Punkt nur an einem nichtöffentlichen TOP: Der Bezug verriete ihn sonst allen.
    """
    from .models import FactionAgendaItem
    from .visibility import is_item_internal

    punkt = beratung.agenda_item
    if punkt is None or punkt.pk in punkte:
        return 0
    ohne = [
        item.pk
        for item in items
        if item.related_agenda_item_id is None
        and item.proposal_status != "rejected"
        and (punkt.public or is_item_internal(item))
    ]
    if not ohne:
        return 0
    punkte.add(punkt.pk)
    return FactionAgendaItem.objects.filter(pk__in=ohne, related_agenda_item__isnull=True).update(
        related_agenda_item=punkt
    )


def _umziehen(
    items: list[FactionAgendaItem], beratung: Beratung, sitzungen: list[FactionMeeting], jetzt: datetime
) -> int:
    """
    Offene Vorschläge aus dem RIS, über die in ihrer Sitzung niemand mehr entscheidet (vorbei, abgesagt), in die nächste
    passende Sitzung legen; steht die Vorlage dort oder anderswo schon als TOP, bleibt der alte Vorschlag liegen.
    """
    from .models import FactionAgendaItem

    if any(item.proposal_status != "proposed" for item in items):
        return 0
    offen = {s.pk for s in sitzungen}
    umzuziehen = [
        item
        for item in items
        if item.proposal_source == FactionAgendaItem.PROPOSAL_SOURCE_RIS and item.meeting_id not in offen
    ]
    if len(umzuziehen) != len(items):
        return 0
    ziel = _ziel(sitzungen, beratung)
    if ziel is None:
        return 0
    return FactionAgendaItem.objects.filter(pk__in=[item.pk for item in umzuziehen], proposal_status="proposed").update(
        meeting=ziel, proposed_at=jetzt
    )


def _vorschlagen(
    sitzung: FactionMeeting, gruppe: list[Beratung], jetzt: datetime, grund: str = ""
) -> FactionAgendaItem:
    """Vorschlag anlegen; ``grund`` steht als Beschreibung am TOP, wenn die Fraktion erneut berät (Issue #1839)."""
    from .models import FactionAgendaItem

    erste = gruppe[0]
    item = FactionAgendaItem(
        meeting=sitzung,
        title=_titel(erste),
        visibility="internal" if _nichtoeffentlich(erste) else "public",
        proposal_status="proposed",
        proposal_source=FactionAgendaItem.PROPOSAL_SOURCE_RIS,
        proposed_at=jetzt,
        order=PLATZ,
        related_agenda_item=erste.agenda_item,
    )
    if grund:
        cast(Any, item).set_description_encrypted(grund)
    item.save()
    item.related_papers.add(*[b.paper for b in gruppe])
    return item


# =============================================================================
# Hinweis an die Genehmigenden
# =============================================================================


def _melden(organization: Organization, item_ids: list[Any]) -> None:
    """
    Wer Vorschläge genehmigt, bekommt je Fraktionssitzung einen Hinweis mit der Zahl der Vorlagen, keinen je Vorlage.
    Liegt zu der Sitzung noch ein ungelesener, kommt kein weiterer. Nichtöffentliche zählt er nicht mit; gibt es nur
    solche, geht er ohne Zahl an die Vereidigten (NÖ strikt, Issue #64).
    """
    from apps.work.notifications.models import Notification, NotificationType
    from apps.work.notifications.services import NotificationHub

    from .models import FactionAgendaItem
    from .services import AgendaProposalService

    je_sitzung: dict[Any, list[FactionAgendaItem]] = {}
    for item in FactionAgendaItem.objects.filter(pk__in=item_ids, proposal_status="proposed").select_related(
        "meeting__organization", "meeting__meeting_type"
    ):
        je_sitzung.setdefault(item.meeting_id, []).append(item)
    for items in je_sitzung.values():
        sitzung = items[0].meeting
        oeffentliche = [item for item in items if item.visibility != "internal"]
        genehmigende = cast(Any, AgendaProposalService).approvers(sitzung, (oeffentliche or items)[0])
        merkmal = {"meeting_id": str(sitzung.pk), "ris_vorschlaege": True}
        schon = set(
            Notification.objects.filter(
                recipient__in=genehmigende,
                is_read=False,
                metadata__meeting_id=str(sitzung.pk),
                metadata__ris_vorschlaege=True,
            ).values_list("recipient_id", flat=True)
        )
        empfaenger = [m for m in genehmigende if m.pk not in schon]
        if not empfaenger:
            continue
        datum = timezone.localtime(sitzung.start).strftime("%d.%m.%Y")
        zahl = len(oeffentliche)
        if zahl == 1:
            text = f"Eine Vorlage aus dem Ratsinformationssystem ist für die Sitzung am {datum} vorgeschlagen."
        elif zahl:
            text = f"{zahl} Vorlagen aus dem Ratsinformationssystem sind für die Sitzung am {datum} vorgeschlagen."
        else:
            text = f"Für die Sitzung am {datum} liegen neue nichtöffentliche Vorschläge vor."
        NotificationHub.send_bulk(
            recipients=empfaenger,
            notification_type=NotificationType.FACTION_MEETING_UPDATED,
            title="Vorlagen zur Tagesordnung vorgeschlagen",
            message=text,
            link=f"/work/{organization.slug}/faction/{sitzung.pk}/",
            metadata=merkmal,
            vertretung_nicht={m.pk for m in genehmigende},
        )


# =============================================================================
# Auslöser
# =============================================================================


def _organisationen(body_ids: Iterable[Any]) -> list[Organization]:
    from django.db.models import Q

    from apps.tenants.models import Organization

    kommunen = list(body_ids)
    return list(
        Organization.objects.filter(Q(body_id__in=kommunen) | Q(bodies__in=kommunen), is_active=True)
        .distinct()
        .order_by("pk")
    )


def _sicher_abgleichen(organizations: Iterable[Organization]) -> int:
    """Abgleich mehrerer Organisationen; scheitert eine, laufen die übrigen weiter."""
    zahl = 0
    for organization in organizations:
        try:
            zahl += len(abgleichen(organization).vorgeschlagen)
        except Exception:
            logger.exception("Vorschläge aus dem RIS nicht abgeglichen (organization=%s)", organization.pk)
    return zahl


def aus_dem_ris(ereignisse: list[Any], delivery: Any = None) -> None:
    """
    Zustellung ``work.vorschlaege``: Ereignisse zu Sitzungen, Tagesordnungspunkten und Beratungen gleichen die
    Organisationen der betroffenen Kommunen ab, je Lauf der Zustellung einmal.
    """
    kommunen = {ereignis.body_id for ereignis in ereignisse if ereignis.body_id}
    if kommunen:
        _sicher_abgleichen(_organisationen(kommunen))


def alle_abgleichen() -> int:
    """Alle Organisationen mit kommender Fraktionssitzung abgleichen (stündlicher Erzeugungslauf); neue Vorschläge."""
    from apps.tenants.models import Organization

    from .agenda import PROPOSAL_OPEN_STATUSES

    return _sicher_abgleichen(
        Organization.objects.filter(
            is_active=True,
            faction_meetings__status__in=PROPOSAL_OPEN_STATUSES,
            faction_meetings__start__gt=timezone.now(),
        )
        .distinct()
        .order_by("pk")
    )


def _angelegt(sender: Any, instance: FactionMeeting, created: bool = False, raw: bool = False, **kwargs: Any) -> None:
    """
    Neu angelegte Fraktionssitzung: nach dem Festschreiben im Hintergrund abgleichen, wenn sie die nächste ist. Legt
    eine Reihe viele auf einmal an, genügt ein Lauf; die späteren holt der stündliche nach.
    """
    from .agenda import PROPOSAL_OPEN_STATUSES
    from .models import FactionMeeting

    jetzt = timezone.now()
    if not created or raw or instance.start is None or instance.start <= jetzt:
        return
    if FactionMeeting.objects.filter(
        organization_id=instance.organization_id,
        status__in=PROPOSAL_OPEN_STATUSES,
        start__gt=jetzt,
        start__lt=instance.start,
    ).exists():
        return
    from apps.work.background_tasks import vorschlaege_aus_dem_ris_task

    transaction.on_commit(partial(vorschlaege_aus_dem_ris_task.enqueue, str(instance.organization_id)))


def register() -> None:
    from django.db.models.signals import post_save

    from .models import FactionMeeting

    post_save.connect(_angelegt, sender=FactionMeeting, dispatch_uid="faction_ris_vorschlaege_angelegt")


class Vorschlagsliste:
    """Offene Vorschläge aus dem RIS einer Sitzung für die Anzeige; liest erst, wenn die Vorlage danach fragt."""

    def __init__(self, meeting: FactionMeeting, *, intern: bool) -> None:
        self._meeting = meeting
        self._intern = intern

    @cached_property
    def _items(self) -> list[FactionAgendaItem]:
        from .models import FactionAgendaItem

        items = FactionAgendaItem.objects.filter(
            meeting=self._meeting, proposal_status="proposed", proposal_source=FactionAgendaItem.PROPOSAL_SOURCE_RIS
        )
        if not self._intern:
            items = items.exclude(visibility="internal")
        return list(
            items.select_related("meeting__organization")
            .prefetch_related("related_papers")
            .order_by("proposed_at", "created_at")
        )

    @property
    def zahl(self) -> int:
        return len(self._items)

    @cached_property
    def gruppen(self) -> list[dict[str, Any]]:
        return gruppiert(self._items, self._meeting.organization)


def gruppiert(vorschlaege: Iterable[FactionAgendaItem], organization: Organization) -> list[dict[str, Any]]:
    """
    Offene Vorschläge aus dem RIS für die Anzeige, nach der Beratung (Gremium und Datum) zusammengefasst, die früheste
    zuerst. Den Stand der Beratung liest die Seite aus dem RIS: Er kann sich seit dem Vorschlag geändert haben.
    """
    from apps.work.meetings.selectors import organization_bodies
    from hub.ris import recherche
    from hub.ris.dokumentreihenfolge import natuerlich

    items = list(vorschlaege)
    bodies = organization_bodies(organization) if items else None
    stand: Mapping[Any, Beratung] = {}
    if bodies is not None:
        vorlagen = {p.pk: p for item in items for p in item.related_papers.all()}
        stand = recherche.naechste_beratungen(
            bodies, list(vorlagen.values()), heute=timezone.now(), gremien=unsere_gremien(organization, bodies)
        )
    spaeter = timezone.now() + timedelta(days=3650)  # ohne Termin ans Ende
    gruppen: dict[tuple[Any, ...], dict[str, Any]] = {}
    for item in items:
        papiere = list(item.related_papers.all())
        beratung = stand.get(papiere[0].pk) if papiere else None
        beginn = beratung.meeting.start if beratung is not None and beratung.meeting is not None else None
        gremium = beratung.gremium if beratung is not None else ""
        schluessel = (beginn or spaeter, gremium)
        gruppe = gruppen.setdefault(schluessel, {"gremium": gremium, "beginn": beginn, "zeilen": []})
        gruppe["zeilen"].append(
            {"item": item, "vorlagen": papiere, "punkt": beratung.agenda_item if beratung else None}
        )
    for gruppe in gruppen.values():
        # Nach der Tagesordnung der Beratung, Vorlagen ohne Punkt danach
        gruppe["zeilen"].sort(
            key=lambda z: (z["punkt"] is None, natuerlich(z["punkt"].number or "" if z["punkt"] else ""))
        )
    return [gruppen[schluessel] for schluessel in sorted(gruppen)]
