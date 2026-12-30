# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Beginn und Ende der Rechte aus dem Mandat festhalten (Issue #761): Nachweis, Prüfprotokoll und Ereignis.

Welche Rechte gelten, berechnet ``rechte.mandat`` bei jedem Abruf aus der Besetzung; dieser Abgleich gewährt und entzieht
nichts. Er vergleicht, für welche Besetzungen und zugewiesenen Einsichten einer Person mit Mandatskonto gerade Rechte
gelten, mit den laufenden Nachweisen (``SessionMandateGrant``) und schreibt jede Abweichung genau einmal ins
Prüfprotokoll der Person und als Ereignis ``session.mandate.changed``.

Er läuft

- sofort, wenn sich eine Besetzung, die Verknüpfung mit einem Konto, der Zustand der Person oder eine zugewiesene
  Einsicht ändert (Signale in ``apps.session.signals`` bzw. der Befehl), und
- täglich für alle (``session_mandatsrechte``): Ein Datum, das von selbst eintritt, löst kein Signal aus.

Ein Nachweis steht je Besetzung, nicht je Gremium, das eine Mitgliedschaft in der Vertretung zusätzlich öffnet: Diese
Regel steht an der Körperschaft und ihre Änderung im Prüfprotokoll. Eine persönliche Stellvertretung ist kein laufendes
Recht, sie wirkt nur im Vertretungsfall und nur für eine Sitzung.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any, Final

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

#: Ereignis je begonnenem, geändertem oder beendetem Recht (Vertrag ``hub/contracts/schemas/session.mandate.changed``)
MANDATE_CHANGED: Final = "session.mandate.changed"
BEGONNEN: Final = "granted"
GEAENDERT: Final = "changed"
ABGELAUFEN: Final = "expired"
BEENDET: Final = "revoked"
#: Wort im Prüfprotokoll
WORTE: Final = {BEGONNEN: "begonnen", GEAENDERT: "geändert", ABGELAUFEN: "abgelaufen", BEENDET: "beendet"}


@dataclass(frozen=True)
class Quelle:
    """Eine Besetzung oder zugewiesene Einsicht, aus der heute Rechte folgen."""

    art: str
    kennung: Any
    organization_id: Any
    funktion: str
    beginn: date | None
    ende: date | None


def quellen(personen: Iterable[Any], tag: date) -> dict[Any, dict[tuple[str, Any, Any], Quelle]]:
    """
    Laufende Quellen je Person (Kennung) am Stichtag. ``personen`` sind Kennungen; ob ein Konto verknüpft ist, prüft der
    Aufrufer.
    """
    from apps.session.models import SessionMandateAccess, SessionMandateGrant, SessionOrganizationMembership

    from .membership_service import active_q

    ergebnis: dict[Any, dict[tuple[str, Any, Any], Quelle]] = defaultdict(dict)
    kennungen = list(personen)
    besetzungen = (
        SessionOrganizationMembership.objects.filter(active_q(tag), person_id__in=kennungen, substitute_for=None)
        .exclude(role="guest")
        .exclude(organization__organization_type="department")
        .order_by()
        .values_list("pk", "person_id", "organization_id", "role", "start_date", "end_date")
    )
    for pk, person_id, organization_id, rolle, beginn, ende in besetzungen:
        art = SessionMandateGrant.SOURCE_MEMBERSHIP
        ergebnis[person_id][(art, pk, organization_id)] = Quelle(art, pk, organization_id, rolle, beginn, ende)
    einsichten = (
        SessionMandateAccess.objects.filter(
            person_id__in=kennungen,
            person__is_active=True,
            revoked_at__isnull=True,
            valid_from__lte=tag,
            valid_until__gte=tag,
            organizations__isnull=False,
        )
        .order_by()
        .values_list("pk", "person_id", "organizations", "valid_from", "valid_until")
    )
    for pk, person_id, organization_id, beginn, ende in einsichten:
        art = SessionMandateGrant.SOURCE_ACCESS
        ergebnis[person_id][(art, pk, organization_id)] = Quelle(art, pk, organization_id, "", beginn, ende)
    return ergebnis


def _weicht_ab(konto: Any, soll: dict[tuple[str, Any, Any], Quelle], laufend: list[Any]) -> bool:
    if len(soll) != len(laufend):
        return True
    for nachweis in laufend:
        quelle = soll.get((nachweis.source, nachweis.source_id, nachweis.organization_id))
        if quelle is None or nachweis.account_id != konto or _geaendert(nachweis, quelle):
            return True
    return False


def _geaendert(nachweis: Any, quelle: Quelle) -> bool:
    return bool(nachweis.role != quelle.funktion or nachweis.valid_until != quelle.ende)


@transaction.atomic
def abgleichen(person_id: Any, *, tag: date | None = None) -> int:
    """Nachweise einer Person abgleichen; Anzahl der Änderungen. Unter Sperre der Person, also nie doppelt."""
    from apps.session import audit
    from apps.session.models import SessionMandateGrant, SessionPerson

    person = SessionPerson.objects.select_for_update(of=("self",)).select_related("tenant").filter(pk=person_id).first()
    if person is None or audit.is_tenant_deleting(person.tenant_id):
        return 0
    stichtag = tag or timezone.localdate()
    laufend = {
        (n.source, n.source_id, n.organization_id, n.account_id): n
        for n in SessionMandateGrant.objects.filter(person=person, ended_at__isnull=True)
    }
    soll = quellen([person.pk], stichtag)[person.pk] if person.account_id is not None else {}
    aenderungen: list[tuple[Any, str, date | None]] = []
    for (art, kennung, organization_id), quelle in soll.items():
        nachweis = laufend.pop((art, kennung, organization_id, person.account_id), None)
        if nachweis is None:
            nachweis = SessionMandateGrant.objects.create(
                tenant_id=person.tenant_id,
                person=person,
                account_id=person.account_id,
                source=art,
                source_id=kennung,
                organization_id=organization_id,
                role=quelle.funktion,
                valid_until=quelle.ende,
            )
            aenderungen.append((nachweis, BEGONNEN, quelle.beginn))
        elif _geaendert(nachweis, quelle):
            nachweis.role, nachweis.valid_until = quelle.funktion, quelle.ende
            nachweis.save(update_fields=["role", "valid_until"])
            aenderungen.append((nachweis, GEAENDERT, quelle.beginn))
    enden = _enden(laufend.values())
    for nachweis in laufend.values():
        nachweis.valid_until = enden.get(nachweis.source_id, nachweis.valid_until)
        nachweis.ended_at = timezone.now()
        nachweis.save(update_fields=["valid_until", "ended_at"])
        abgelaufen = (
            person.is_active
            and person.account_id == nachweis.account_id
            and nachweis.valid_until is not None
            and nachweis.valid_until < stichtag
        )
        aenderungen.append((nachweis, ABGELAUFEN if abgelaufen else BEENDET, None))
    if aenderungen:
        _protokollieren(person, aenderungen)
        _melden(person, aenderungen)
    return len(aenderungen)


def _enden(nachweise: Iterable[Any]) -> dict[Any, date]:
    """Heutiges Ende der Besetzungen hinter beendeten Nachweisen: Es kann zugleich mit dem Ablauf gesetzt worden sein."""
    from apps.session.models import SessionMandateGrant, SessionOrganizationMembership

    kennungen = [n.source_id for n in nachweise if n.source == SessionMandateGrant.SOURCE_MEMBERSHIP]
    if not kennungen:
        return {}
    besetzungen = SessionOrganizationMembership.objects.filter(pk__in=kennungen).order_by()
    return {pk: ende for pk, ende in besetzungen.values_list("pk", "end_date") if ende is not None}


def _protokollieren(person: Any, aenderungen: list[tuple[Any, str, date | None]]) -> None:
    """Ein Eintrag je Änderung an der Person: Gremium, Funktion, Ende und Konto, keine Inhalte."""
    from apps.session import audit
    from apps.session.models import SessionMandateGrant, SessionOrganization, SessionOrganizationMembership

    gremien = {
        gremium.pk: str(gremium)
        for gremium in SessionOrganization.objects.filter(pk__in={n.organization_id for n, _, _ in aenderungen})
    }
    funktionen = dict(SessionOrganizationMembership._meta.get_field("role").flatchoices)
    eintraege = []
    for nachweis, art, _beginn in aenderungen:
        zugewiesen = nachweis.source == SessionMandateGrant.SOURCE_ACCESS
        angaben: dict[str, Any] = {
            "mandatsrecht": WORTE[art],
            "gremium": gremien.get(nachweis.organization_id, "gelöschtes Gremium"),
            "grundlage": "zugewiesene Einsicht" if zugewiesen else funktionen.get(nachweis.role, nachweis.role),
            "bis": nachweis.valid_until.isoformat() if nachweis.valid_until else None,
            "konto": str(nachweis.account_id) if nachweis.account_id else None,
        }
        eintraege.append(audit.build_event("permissions_changed", person, tenant=person.tenant, changes=angaben))
    audit.log_events(eintraege)


def _nutzlast(nachweis: Any, art: str, beginn: date | None) -> dict[str, Any]:
    """Nur Kennungen, Codes und Daten (Vertrag ``session.mandate.changed``)."""
    nutzlast: dict[str, Any] = {
        "grant": str(nachweis.pk),
        "person": str(nachweis.person_id),
        "source": nachweis.source,
        "change": art,
    }
    if nachweis.account_id is not None:
        nutzlast["user"] = str(nachweis.account_id)
    if nachweis.organization_id is not None:
        nutzlast["organization"] = str(nachweis.organization_id)
    if nachweis.role:
        nutzlast["role"] = nachweis.role
    if beginn is not None:
        nutzlast["valid_from"] = beginn.isoformat()
    if nachweis.valid_until is not None:
        nutzlast["valid_until"] = nachweis.valid_until.isoformat()
    return nutzlast


def _melden(person: Any, aenderungen: list[tuple[Any, str, date | None]]) -> None:
    """Ereignisse nach dem Schalter des Mandanten; im Schattenbetrieb bleibt die Änderung trotz eines Fehlers bestehen."""
    from apps.events import CanonicalRef, publish, tenant_ref
    from apps.session import hub_events

    modus = hub_events.mode(person.tenant)
    if modus == hub_events.AUS:
        return

    def schreiben() -> None:
        for nachweis, art, beginn in aenderungen:
            publish(
                MANDATE_CHANGED,
                version=1,
                aggregate=CanonicalRef("MandateGrant", nachweis.pk),
                tenant=tenant_ref("session", person.tenant_id),
                visibility="personenbezogen",
                payload=_nutzlast(nachweis, art, beginn),
            )

    if modus == hub_events.AKTIV:
        schreiben()
        return
    try:
        with transaction.atomic():
            schreiben()
    except Exception as exc:  # noqa: BLE001 – Schattenbetrieb: die Änderung der Besetzung geht vor
        logger.warning("Ereignis %s im Schattenbetrieb übersprungen (%s)", MANDATE_CHANGED, type(exc).__name__)


def _abweichende(tenant: Any, tag: date) -> Iterator[Any]:
    """Personen des Mandanten, deren Nachweise nicht zum Stand von heute passen (drei Abfragen je Mandant)."""
    from apps.session.models import SessionMandateGrant, SessionPerson

    konten = dict(
        SessionPerson.objects.filter(tenant=tenant, account__isnull=False).order_by().values_list("pk", "account_id")
    )
    laufend: dict[Any, list[Any]] = defaultdict(list)
    for nachweis in SessionMandateGrant.objects.filter(tenant=tenant, ended_at__isnull=True):
        laufend[nachweis.person_id].append(nachweis)
    soll = quellen(konten, tag)
    for person_id in sorted(set(konten) | set(laufend), key=str):
        if _weicht_ab(konten.get(person_id), soll.get(person_id, {}), laufend.get(person_id, [])):
            yield person_id


def alle_abgleichen(*, tenant_slug: str | None = None, tag: date | None = None) -> dict[str, int]:
    """
    Täglicher Lauf über alle aktiven Mandanten; je Person eine Transaktion. Ein Fehler bei einer Person hält die übrigen
    nicht auf, zählt aber (der Befehl endet dann mit einem Fehler).
    """
    from apps.session.models import SessionTenant

    stichtag = tag or timezone.localdate()
    zahlen = {"geaendert": 0, "fehler": 0}
    mandanten = SessionTenant.objects.filter(is_active=True)
    if tenant_slug:
        mandanten = mandanten.filter(slug=tenant_slug)
    for tenant in mandanten.order_by("pk").iterator():
        for person_id in _abweichende(tenant, stichtag):
            try:
                zahlen["geaendert"] += abgleichen(person_id, tag=stichtag)
            except Exception:
                logger.exception("Mandatsrechte: Abgleich der Person %s fehlgeschlagen.", person_id)
                zahlen["fehler"] += 1
    return zahlen


# =============================================================================
# Signale (angemeldet in apps.session.signals)
# =============================================================================


def besetzung_geaendert(sender: Any, instance: Any, **kwargs: Any) -> None:
    """Besetzung angelegt, geändert oder entfernt: Nachweise ihrer Person, wenn sie ein Mandatskonto hat."""
    if kwargs.get("raw"):
        return
    if instance.person.account_id is not None:
        abgleichen(instance.person_id)


def person_geaendert(sender: Any, instance: Any, created: bool, **kwargs: Any) -> None:
    """Konto verknüpft oder gelöst, Person deaktiviert oder wieder aktiv."""
    if kwargs.get("raw"):
        return
    bisher = getattr(instance, "_audit_old", None)
    if bisher is not None:
        if (bisher.account_id, bisher.is_active) == (instance.account_id, instance.is_active):
            return
    elif instance.account_id is None:
        return
    abgleichen(instance.pk)


# =============================================================================
# Anzeige auf der Seite der Person
# =============================================================================


@dataclass(frozen=True)
class Zeile:
    """Gremien mit denselben Rechten aus denselben Gründen, in Worten."""

    gremien: list[str]
    stufe: str
    gruende: list[str]
    aufgaben: list[str]


def _gremiennamen(tenant: Any, gremien: Iterable[Any]) -> dict[str, str]:
    """
    Name je Gremium. Führt der Mandant mehrere Körperschaften, steht die Körperschaft dahinter: In einer Samtgemeinde
    heißt sonst jeder „Rat“ gleich.
    """
    from . import body_service

    if not body_service.has_multiple(tenant):
        return {str(gremium.pk): str(gremium.name) for gremium in gremien}
    koerperschaften = {body.pk: str(body.name) for body in body_service.bodies(tenant, include_inactive=True)}
    standard = body_service.default_body(tenant).pk
    return {
        str(gremium.pk): f"{gremium.name} ({koerperschaften[body_service.effective_body_id(gremium, standard)]})"
        for gremium in gremien
    }


def in_worten(person: Any, stufen: Mapping[str, str]) -> dict[str, Any]:
    """
    Was die Person kraft Mandats sieht und welche Aufgaben sie hat, zusammengefasst nach Grund. Unabhängig davon, ob
    ein Konto verknüpft ist: So sieht die Verwaltung vor der Einladung, was sie freigibt.
    """
    from apps.session.models import SessionOrganization
    from apps.session.rechte import mandat

    from .membership_service import running_q

    rechte = mandat.fuer_person(person)
    vertretungen = person.memberships.filter(running_q(timezone.localdate()), substitute_for__isnull=False).values_list(
        "organization_id", flat=True
    )
    betroffen = {str(pk) for pk in vertretungen}
    namen = _gremiennamen(
        person.tenant,
        SessionOrganization.objects.filter(pk__in=betroffen | {g.organization_id for g in rechte.gremien}),
    )
    gruppen: dict[tuple[Any, ...], list[str]] = defaultdict(list)
    for recht in rechte.gremien:
        # Zugewiesene Einsicht steht als eigene Zeile mit Zeitraum und Nachweis (laufende_einsichten)
        gruende = [grund for grund in recht.gruende if not grund.startswith(mandat.ZUGEWIESEN)]
        if not gruende:
            continue
        if recht.nur_bis:
            gruende.append(f"beendet, nur Sitzungen bis {recht.nur_bis:%d.%m.%Y}")
        aufgaben = tuple(text for code, text in mandat.AUFGABEN.items() if code in recht.aufgaben)
        gruppen[(recht.stufe, tuple(gruende), aufgaben)].append(namen.get(recht.organization_id, ""))
    zeilen = [
        Zeile(sorted(gremien, key=str.casefold), stufen[stufe], list(gruende), list(aufgaben))
        for (stufe, gruende, aufgaben), gremien in gruppen.items()
    ]
    # Eigene Gremien (mit den meisten Aufgaben) zuerst
    zeilen.sort(key=lambda zeile: (-len(zeile.aufgaben), zeile.gremien[0].casefold()))
    return {
        "zeilen": zeilen,
        "vertretungen": sorted((namen[pk] for pk in betroffen), key=str.casefold),
    }


def auskunft(person: Any) -> dict[str, Any]:
    """Rechte aus dem Mandat und zugewiesene Einsichten für die Auskunft nach Art. 15 DSGVO."""
    from apps.session.models import SessionOrganizationMembership

    funktionen = dict(SessionOrganizationMembership._meta.get_field("role").flatchoices)
    return {
        "zeitraeume": [
            {
                "gremium": nachweis.organization.name if nachweis.organization is not None else None,
                "grundlage": funktionen.get(nachweis.role, nachweis.role) or nachweis.get_source_display(),
                "begonnen_am": nachweis.started_at.isoformat(),
                "beendet_am": nachweis.ended_at.isoformat() if nachweis.ended_at else None,
            }
            for nachweis in person.mandate_grants.select_related("organization").order_by("started_at")
        ],
        "zugewiesene_einsichten": [
            {
                "gremien": sorted((str(g.name) for g in einsicht.organizations.all()), key=str.casefold),
                "von": einsicht.valid_from.isoformat(),
                "bis": einsicht.valid_until.isoformat(),
                "verpflichtet_am": einsicht.obligation_date.isoformat(),
                "nachweis": einsicht.obligation_evidence,
                "aufgehoben_am": einsicht.revoked_at.isoformat() if einsicht.revoked_at else None,
            }
            for einsicht in person.mandate_accesses.prefetch_related("organizations").order_by("created_at")
        ],
    }


def laufende_einsichten(person: Any) -> list[tuple[Any, list[str]]]:
    """Laufende und künftige zugewiesene Einsichten mit den Namen ihrer Gremien."""
    einsichten = (
        person.mandate_accesses.filter(revoked_at__isnull=True, valid_until__gte=timezone.localdate())
        .prefetch_related("organizations")
        .order_by("valid_from")
    )
    return [
        (e, sorted(_gremiennamen(person.tenant, e.organizations.all()).values(), key=str.casefold)) for e in einsichten
    ]
