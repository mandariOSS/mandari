# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fraktionssitzungen, die eine Fraktion aus mandari Work meldet (Issue #152).

Nach der Sitzung bestätigt der Vorstand in Work die Anwesenheit; Work schlägt dann die Meldung an den Sitzungsdienst vor,
der Vorstand prüft und sendet sie (``session.faction_meeting.submit``). Hier liegt sie als „gemeldet“ mit der Quelle
„mandari Work“, der Sitzungsdienst erkennt sie wie eine selbst erfasste an oder lehnt sie ab.

- **Grundlage ist die bestätigte Anwesenheit.** Session fragt Work danach (``work.factionmeeting.confirmed_attendance``)
  statt dem Inhalt zu glauben: Tag und anwesende Konten kommen von dort, ebenso ob die meldende Person das darf. Melden
  lässt sich, wer dort als anwesend bestätigt ist, nie jemand anderes.
- **Personen:** Konten ordnet ``portal_link_service.personen_mit_konto`` zu (verknüpftes Mandatskonto, sonst eindeutige
  Adresse). Wen die Verwaltung nicht führt, etwa Beschäftigte der Fraktion, nennt die Quittung als nicht zugeordnet.
- **Fraktion:** nur eine, in der mindestens eine der gemeldeten Personen an diesem Tag Mitglied ist. Gibt es mehrere,
  wählt die meldende Person.
- **Einmal je Sitzung:** Die Kennung der Meldung folgt aus Mandant und Sitzung in Work (:func:`kennung`). Eine zweite
  Meldung ändert die erste, solange der Sitzungsdienst nicht entschieden hat (danach 409).
- **Nur wo es zählt:** Ohne Regel oder Satz für Fraktionssitzungen nimmt die Verwaltung keine Meldungen an
  (:func:`nimmt_an`); Work zeigt den Schritt dann nicht.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, time
from typing import Any, Final

from django.db import IntegrityError, transaction
from django.db.models import Count, Q

from hub.abfragen import abfragen
from hub.commands import CommandError

from ..models import (
    SessionAllowance,
    SessionEntschaedigungsregel,
    SessionFraktionssitzung,
    SessionFraktionssitzungTeilnahme,
    SessionOrganization,
    SessionPerson,
    SessionTenant,
)
from . import portal_link_service
from .membership_service import running_q

#: Abfrage an Work: bestätigte Anwesenheit einer Fraktionssitzung (``apps/work/auskunft.py``)
NACHWEIS: Final = "work.factionmeeting.confirmed_attendance"
QUELLE: Final = "work"
#: Gremiumsarten, die Fraktionssitzungen haben
FRAKTIONSARTEN: Final = ("faction", SessionOrganization.TYPE_GROUP)

NICHT_VERBUNDEN: Final = "Ihre Organisation ist nicht mit dieser Verwaltung verbunden."
NIMMT_NICHT_AN: Final = "Diese Verwaltung nimmt keine Meldungen von Fraktionssitzungen an."
NICHT_BESTAETIGT: Final = "Gemeldet werden nur Mitglieder, deren Anwesenheit bestätigt ist."
NIEMAND_BEKANNT: Final = (
    "Die Verwaltung führt keine der ausgewählten Personen mit diesem Konto. Bitte den Sitzungsdienst bitten, die "
    "Mandatskonten zu verknüpfen."
)
KEINE_FRAKTION: Final = (
    "Die Verwaltung führt keine der ausgewählten Personen als Mitglied einer Fraktion oder Gruppe. Bitte die "
    "Fraktionssitzung direkt beim Sitzungsdienst melden."
)
FRAKTION_WAEHLEN: Final = "Bitte die Fraktion wählen, für die gemeldet wird."
FRAKTION_UNBEKANNT: Final = "Diese Fraktion passt nicht zu den ausgewählten Personen."
SCHON_ENTSCHIEDEN: Final = (
    "Der Sitzungsdienst hat über diese Meldung schon entschieden. Änderungen bitte direkt mit ihm klären."
)
OHNE_DAUER: Final = "Die Sitzung endet, wenn sie beginnt."
TEILNAHME_MIT_POSTEN: Final = (
    "Für eine der entfernten Personen gibt es schon Posten zu dieser Fraktionssitzung. Ihre Teilnahme bleibt "
    "deshalb bestehen, damit die Abrechnung nachvollziehbar bleibt."
)


@dataclass(frozen=True)
class Teilnahme:
    """Eine gemeldete Teilnahme: Konto in Work, auf Wunsch mit Ankunft und Abgang."""

    konto: uuid.UUID
    ankunft: time | None = None
    abgang: time | None = None


@dataclass(frozen=True)
class Lage:
    """Was Session zu einer Fraktionssitzung aus Work weiß, vor und nach der Meldung."""

    nachweis: Mapping[str, Any]
    #: Person je anwesendem Konto; Konten ohne Person fehlen
    personen: dict[uuid.UUID, Any]
    fraktionen: list[Any]
    meldung: Any | None

    @property
    def tag(self) -> date:
        return date.fromisoformat(self.nachweis["date"])


def kennung(tenant: SessionTenant, meeting: Any) -> uuid.UUID:
    """Kennung der Meldung zu einer Sitzung in Work, immer dieselbe: So gibt es je Sitzung höchstens eine."""
    return uuid.uuid5(tenant.pk, f"work:factionmeeting:{uuid.UUID(str(meeting))}")


def nimmt_an(tenant: SessionTenant, tag: date) -> bool:
    """
    Rechnet die Verwaltung Fraktionssitzungen dieses Tages ab (Regel oder Standard-Sitzungsgeld einer Fraktion)?

    Es zählt der Tag der Sitzung wie bei der Abrechnung, nicht der Tag der Meldung.
    """
    regeln = SessionEntschaedigungsregel.objects.filter(
        Q(gueltig_bis__isnull=True) | Q(gueltig_bis__gte=tag),
        Q(gremiumsart__in=("", *FRAKTIONSARTEN)),
        Q(organization__isnull=True) | Q(organization__organization_type__in=FRAKTIONSARTEN),
        tenant=tenant,
        gueltig_ab__lte=tag,
        anlass__in=("", SessionEntschaedigungsregel.ANLASS_FRAKTION),
    )
    return (
        regeln.exists()
        or SessionOrganization.objects.filter(
            tenant=tenant, organization_type__in=FRAKTIONSARTEN, is_active=True, allowance_amount__gt=0
        ).exists()
    )


def lage(tenant: SessionTenant, organization: Any, meeting: Any, akteur: str | None) -> Lage:
    """Stand einer Fraktionssitzung aus Work; die Rechte der Person prüft Work in der Abfrage."""
    if not portal_link_service.ist_verbunden(tenant, organization):
        raise CommandError.of(403, "keine-berechtigung", NICHT_VERBUNDEN)
    nachweis = abfragen(NACHWEIS, {"meeting": str(meeting)}, mandant=f"org:{organization}", akteur=akteur)
    anwesend = {uuid.UUID(konto) for konto in nachweis["accounts"]}
    personen = {
        konto: person
        for person, konto in portal_link_service.personen_mit_konto(tenant, [organization]).items()
        if konto in anwesend
    }
    return Lage(
        nachweis=nachweis,
        personen=personen,
        fraktionen=fraktionen(tenant, personen.values(), date.fromisoformat(nachweis["date"])),
        meldung=SessionFraktionssitzung.objects.filter(tenant=tenant, pk=kennung(tenant, meeting))
        .select_related("fraktion")
        .first(),
    )


def fraktionen(tenant: SessionTenant, personen: Iterable[Any], tag: date) -> list[Any]:
    """Fraktionen und Gruppen, in denen diese Personen am Tag Mitglied sind; die mit den meisten zuerst."""
    return list(
        SessionOrganization.objects.filter(
            running_q(tag, "memberships__"),
            tenant=tenant,
            is_active=True,
            organization_type__in=FRAKTIONSARTEN,
            memberships__person__in=list(personen),
        )
        .annotate(treffer=Count("memberships__person", distinct=True))
        .order_by("-treffer", "pk")
    )


def melden(
    tenant: SessionTenant,
    stand: Lage,
    *,
    meeting: Any,
    teilnahmen: Iterable[Teilnahme],
    fraktion: Any = None,
    beginn: time,
    ende: time,
    art: str,
    bezeichnung: str = "",
) -> tuple[Any, list[uuid.UUID]]:
    """
    Meldung anlegen oder die offene ändern. Liefert sie und die Konten, zu denen die Verwaltung keine Person führt.

    Läuft in der Transaktion des Befehls. Die Meldung ist dabei gesperrt: Zwei gleichzeitige Meldungen derselben
    Sitzung ändern nacheinander dieselbe, auch wenn sie verschiedene Fraktionen nennen.
    """
    if not nimmt_an(tenant, stand.tag):
        raise CommandError.of(409, "keine-meldungen", NIMMT_NICHT_AN)
    gewaehlt = list(teilnahmen)
    bestaetigt = {uuid.UUID(konto) for konto in stand.nachweis["accounts"]}
    if any(teilnahme.konto not in bestaetigt for teilnahme in gewaehlt):
        raise CommandError.rule(NICHT_BESTAETIGT, "teilnehmende")
    if beginn == ende:
        raise CommandError.rule(OHNE_DAUER, "ende")
    bekannt = {stand.personen[t.konto]: t for t in gewaehlt if t.konto in stand.personen}
    if not bekannt:
        raise CommandError.of(409, "niemand-zugeordnet", NIEMAND_BEKANNT)
    gremium = _fraktion(tenant, fraktion, fraktionen(tenant, bekannt, stand.tag))
    meldung = _schreiben(
        tenant,
        kennung(tenant, meeting),
        {
            "fraktion": gremium,
            "datum": stand.tag,
            "beginn": beginn,
            "ende": ende,
            "art": art,
            "bezeichnung": bezeichnung.strip(),
        },
    )
    personen = SessionPerson.objects.filter(tenant=tenant, pk__in=bekannt)
    teilnahmen_schreiben(meldung, {p: (bekannt[p.pk].ankunft, bekannt[p.pk].abgang) for p in personen})
    return meldung, [t.konto for t in gewaehlt if t.konto not in stand.personen]


def _schreiben(tenant: SessionTenant, pk: uuid.UUID, werte: Mapping[str, Any]) -> Any:
    """
    Meldung mit diesen Werten anlegen oder die offene unter Zeilensperre ändern.

    Legt eine gleichzeitige Anfrage sie zuerst an, scheitert das eigene Anlegen an der gemeinsamen Kennung; dann gilt
    dasselbe wie für jede vorhandene Meldung.
    """
    meldung = _gesperrt(tenant, pk)
    if meldung is None:
        neu = SessionFraktionssitzung(
            pk=pk, tenant=tenant, quelle=QUELLE, status=SessionFraktionssitzung.STATUS_GEMELDET, **werte
        )
        try:
            with transaction.atomic():
                neu.save(force_insert=True)
        except IntegrityError:
            meldung = _gesperrt(tenant, pk)
            if meldung is None:
                raise
        else:
            return neu
    if meldung.status != SessionFraktionssitzung.STATUS_GEMELDET:
        raise CommandError.of(409, "schon-entschieden", SCHON_ENTSCHIEDEN)
    for feld, wert in werte.items():
        setattr(meldung, feld, wert)
    meldung.save()
    return meldung


def _gesperrt(tenant: SessionTenant, pk: uuid.UUID) -> Any | None:
    return SessionFraktionssitzung.objects.select_for_update().filter(tenant=tenant, pk=pk).first()


def _fraktion(tenant: SessionTenant, gewaehlt: Any, moeglich: list[Any]) -> Any:
    """Fraktion der Meldung: die gewählte, sonst die einzig mögliche. Gesperrt, damit sie bis dahin nicht entfällt."""
    if not moeglich:
        raise CommandError.of(409, "keine-fraktion", KEINE_FRAKTION)
    if gewaehlt is None:
        if len(moeglich) > 1:
            raise CommandError.rule(FRAKTION_WAEHLEN, "faction")
        gewaehlt = moeglich[0].pk
    elif str(gewaehlt) not in {str(fraktion.pk) for fraktion in moeglich}:
        raise CommandError.rule(FRAKTION_UNBEKANNT, "faction")
    return SessionOrganization.objects.select_for_update().get(tenant=tenant, pk=gewaehlt)


def teilnahmen_schreiben(meldung: Any, angaben: Mapping[Any, tuple[time | None, time | None]]) -> None:
    """
    Teilnehmende einer Fraktionssitzung genau wie angegeben (Person → Ankunft, Abgang): Fehlende entfallen, neue kommen
    hinzu, Zeiten werden übernommen. Eine Teilnahme mit Posten bleibt; ohne sie: 409.
    """
    entfallen = meldung.teilnahmen.exclude(person__in=[person.pk for person in angaben])
    if SessionAllowance.objects.filter(fraktionsteilnahme__in=entfallen).exists():
        raise CommandError.of(409, "posten-vorhanden", TEILNAHME_MIT_POSTEN)
    entfallen.delete()
    vorhanden = {teilnahme.person_id: teilnahme for teilnahme in meldung.teilnahmen.all()}
    for person, (ankunft, abgang) in angaben.items():
        teilnahme = vorhanden.get(person.pk) or SessionFraktionssitzungTeilnahme(sitzung=meldung, person=person)
        teilnahme.ankunft, teilnahme.abgang = ankunft, abgang
        teilnahme.save()


def auskunft(tenant: SessionTenant, stand: Lage) -> dict[str, Any]:
    """Stand für die Seite in Work (Abfrage ``session.faction_meeting.report_state``), nur JSON-Werte."""
    meldung = stand.meldung
    return {
        "accepts": nimmt_an(tenant, stand.tag),
        "administration": tenant.name,
        "attendance": dict(stand.nachweis),
        "assigned": [str(konto) for konto in stand.personen],
        "factions": [{"id": str(fraktion.pk), "name": fraktion.name} for fraktion in stand.fraktionen],
        "report": _meldung(tenant, stand, meldung) if meldung is not None else None,
    }


def _meldung(tenant: SessionTenant, stand: Lage, meldung: Any) -> dict[str, Any]:
    konten = {person: konto for konto, person in stand.personen.items()}
    abgelehnt = meldung.status == SessionFraktionssitzung.STATUS_ABGELEHNT
    teilnahmen = list(meldung.teilnahmen.all())
    return {
        "status": meldung.status,
        "faction": str(meldung.fraktion_id),
        "start": f"{meldung.beginn:%H:%M}",
        "end": f"{meldung.ende:%H:%M}",
        "kind": meldung.art,
        "label": meldung.bezeichnung,
        "participants": len(teilnahmen),
        "accounts": [
            {
                "account": str(konten[t.person_id]),
                "arrival": f"{t.ankunft:%H:%M}" if t.ankunft else None,
                "departure": f"{t.abgang:%H:%M}" if t.abgang else None,
            }
            for t in teilnahmen
            if t.person_id in konten
        ],
        "reported_at": meldung.created_at.isoformat(),
        "decided_at": meldung.entschieden_am.isoformat() if meldung.entschieden_am else None,
        "note": meldung.anmerkung if abgelehnt else "",
    }
