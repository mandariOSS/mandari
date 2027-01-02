# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Selbstauskunft „Meine Entschädigung“ (Issue #152): Mandatstragende sehen die eigenen Posten, ohne den Sitzungsdienst zu
fragen, und laden Abrechnungsmitteilung und Jahresbescheinigung herunter.

- **Wer:** das Konto, das mit der Person verknüpft ist (``SessionPerson.account``, ``services/mandatskonten.py``). Eine
  Rolle im Sitzungsdienst braucht es nicht, und eine Rolle öffnet hier nichts. Nach dem Mandatsende bleibt die Auskunft,
  solange die Verknüpfung besteht: Die Bescheinigung für das letzte Jahr entsteht erst danach.
- **Was:** alle eigenen Posten außer stornierten. Sitzungen stehen mit ihrem Namen, auch nichtöffentliche: Die Person
  war dabei. Bankverbindung nur mit den letzten vier Zeichen, damit ein altes Konto auffällt.
- **Jahr:** Die Übersicht und die Mitteilung zählen nach dem Tag des Anlasses, wie die Jahresübersicht der Verwaltung.
  Die Bescheinigung zählt nach dem Tag der Auszahlung.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Final, cast

from django.db.models import F, QuerySet
from django.utils import timezone

from apps.common.feldverschluesselung import Unlesbar
from apps.session.models import (
    POSTENART_SITZUNGSGELD,
    STEUERARTEN,
    SessionAllowance,
    SessionMonthlyAllowance,
    SessionPerson,
)

from . import allowance_service

NULL: Final = Decimal("0.00")
#: Freigegeben oder schon auf dem Weg, aber noch nicht als ausgezahlt bestätigt
UNTERWEGS: Final = frozenset({"approved", "transferred"})
PAUSCHALE: Final = "Monatspauschale"
#: Stand in Worten der Mandatstragenden statt der Verwaltung („Ausstehend“, „Übergeben“, „Rückläufer“)
STAENDE: Final = {
    "pending": "In Prüfung",
    "approved": "Genehmigt",
    "transferred": "Auszahlung läuft",
    "paid": "Ausgezahlt",
    "returned": "Zurückgekommen",
}


@dataclass(frozen=True)
class Posten:
    """Ein Posten der Übersicht, für Sitzungsgeld und Monatspauschalen gleich."""

    tag: date
    anlass: str
    art: str
    betrag: Decimal
    status: str
    status_text: str
    ausgezahlt_am: date | None
    an_arbeitgeber: bool = False
    #: Der Posten gilt für den Monat, nicht für einen Tag
    monatlich: bool = False


@dataclass
class Monat:
    """Posten eines Monats, der neueste zuerst."""

    erster: date
    posten: list[Posten] = field(default_factory=list)


@dataclass
class Uebersicht:
    """Posten eines Jahres mit ihren Summen; ohne Erstattungen an den Arbeitgeber, die nicht an die Person gehen."""

    jahr: int
    monate: list[Monat] = field(default_factory=list)
    ausgezahlt: Decimal = NULL
    unterwegs: Decimal = NULL
    in_pruefung: Decimal = NULL
    zurueck: Decimal = NULL
    arbeitgeber: Decimal = NULL


@dataclass
class Bescheinigung:
    """In einem Kalenderjahr Ausgezahltes je Art und je steuerlicher Einordnung."""

    jahr: int
    arten: list[tuple[str, int, Decimal]]
    steuern: list[tuple[str, Decimal]]
    summe: Decimal
    arbeitgeber: Decimal
    #: Das Jahr läuft noch: Weitere Auszahlungen können folgen
    vorlaeufig: bool


def mandate(konto: Any) -> list[SessionPerson]:
    """Personen zur Kennung eines Kontos (je Mandant höchstens eine), nach dem Namen der Verwaltung."""
    personen = SessionPerson.objects.filter(account_id=konto, tenant__is_active=True).select_related("tenant")
    return sorted(personen, key=lambda person: str(person.tenant.name).casefold())


def jahre(person: SessionPerson) -> list[int]:
    """Jahre mit Posten oder Auszahlungen, das neueste zuerst; das laufende Jahr ist immer dabei."""
    gefunden: set[int | None] = {timezone.localdate().year}
    anlaesse = _sitzungsgelder(person).order_by()
    for zeile in anlaesse.values_list(
        "attendance__meeting__start__year",
        "fraktionsteilnahme__sitzung__datum__year",
        "datum__year",
        "paid_at__year",
    ).distinct():
        gefunden.update(zeile)
    for monat in _pauschalen(person).order_by().values_list("period__year", "paid_at__year").distinct():
        gefunden.update(monat)
    return sorted((jahr for jahr in gefunden if jahr is not None), reverse=True)


def uebersicht(person: SessionPerson, jahr: int) -> Uebersicht:
    """Posten des Jahres nach Monaten und die Summen je Stand."""
    ergebnis = Uebersicht(jahr=jahr)
    monate: dict[date, Monat] = {}
    posten = [*map(_posten, sitzungsgelder(person, *_jahr(jahr))), *map(_pauschale, pauschalen(person, *_jahr(jahr)))]
    for eintrag in sorted(posten, key=lambda p: p.tag, reverse=True):
        erster = eintrag.tag.replace(day=1)
        monate.setdefault(erster, Monat(erster)).posten.append(eintrag)
        if eintrag.an_arbeitgeber:
            ergebnis.arbeitgeber += eintrag.betrag
        elif eintrag.status == "paid":
            ergebnis.ausgezahlt += eintrag.betrag
        elif eintrag.status in UNTERWEGS:
            ergebnis.unterwegs += eintrag.betrag
        elif eintrag.status == "returned":
            ergebnis.zurueck += eintrag.betrag
        else:
            ergebnis.in_pruefung += eintrag.betrag
    ergebnis.monate = list(monate.values())
    return ergebnis


def bescheinigung(person: SessionPerson, jahr: int) -> Bescheinigung:
    """Was im Kalenderjahr ausgezahlt wurde (Tag der Auszahlung), je Art und je steuerlicher Einordnung."""
    arten: dict[str, list[Decimal]] = defaultdict(list)
    steuern: dict[str, Decimal] = defaultdict(Decimal)
    arbeitgeber = NULL
    bezahlt = {"status": "paid", "paid_at__year": jahr}
    for posten in _sitzungsgelder(person).filter(**bezahlt):
        if posten.zahlungsempfaenger == "arbeitgeber":
            arbeitgeber += posten.amount
            continue
        arten[str(posten.get_kind_display())].append(posten.amount)
        steuern[posten.steuer or "aufwand"] += posten.amount
    for pauschale in _pauschalen(person).filter(**bezahlt):
        arten[PAUSCHALE].append(pauschale.amount)
        steuern["aufwand"] += pauschale.amount
    return Bescheinigung(
        jahr=jahr,
        arten=[(art, len(betraege), sum(betraege, NULL)) for art, betraege in sorted(arten.items())],
        steuern=[(text, steuern[art]) for art, text in STEUERARTEN if art in steuern],
        summe=sum(steuern.values(), NULL),
        arbeitgeber=arbeitgeber,
        vorlaeufig=jahr >= timezone.localdate().year,
    )


def konto_ende(person: SessionPerson) -> str:
    """Letzte vier Zeichen der hinterlegten IBAN; leer ohne Konto oder wenn es gerade nicht lesbar ist."""
    iban = cast(Any, person).get_bank_iban_decrypted()
    return "" if isinstance(iban, Unlesbar) else allowance_service.normalize_account_code(iban)[-4:]


def sitzungsgelder(person: SessionPerson, von: date, bis: date) -> QuerySet[SessionAllowance]:
    """Posten mit einem Anlass im Zeitraum (beide Tage eingeschlossen), nach dem Tag des Anlasses."""
    return _sitzungsgelder(person).filter(allowance_service.zeitraum_q(von, bis))


def pauschalen(person: SessionPerson, von: date, bis: date) -> QuerySet[SessionMonthlyAllowance]:
    """Monatspauschalen, deren Monat im Zeitraum beginnt."""
    return _pauschalen(person).filter(period__gte=von, period__lte=bis)


def mitteilung_pdf(person: SessionPerson, von: date, bis: date) -> bytes | None:
    """Abrechnungsmitteilung über alle Posten des Zeitraums; ``None``, wenn es keine gibt."""
    posten = sorted(sitzungsgelder(person, von, bis), key=lambda p: p.anlass_datum)
    monatlich = list(pauschalen(person, von, bis).order_by("period"))
    if not posten and not monatlich:
        return None
    return allowance_service.build_notice_pdf(person.tenant, person, posten, von, bis, pauschalen=monatlich)


def bescheinigung_pdf(person: SessionPerson, jahr: int) -> bytes | None:
    """Jahresbescheinigung; ``None``, wenn in dem Jahr nichts ausgezahlt wurde."""
    from django.template.loader import render_to_string

    from apps.common.pdf import html_to_pdf

    angaben = bescheinigung(person, jahr)
    if not angaben.arten and not angaben.arbeitgeber:
        return None
    kontext = {
        "tenant": person.tenant,
        "person": person,
        "bescheinigung": angaben,
        "generated_at": timezone.localtime(),
    }
    return html_to_pdf(render_to_string("session/pdf/entschaedigung_bescheinigung.html", kontext))


def _jahr(jahr: int) -> tuple[date, date]:
    return date(jahr, 1, 1), date(jahr, 12, 31)


def _sitzungsgelder(person: SessionPerson) -> QuerySet[SessionAllowance]:
    return (
        SessionAllowance.objects.filter(tenant_id=person.tenant_id, person=person)
        .exclude(status="cancelled")
        # Name jeder Sitzung, auch einer nichtöffentlichen: Die Person war dabei
        .annotate(meeting_label=F("attendance__meeting__name"))
        .select_related("attendance__meeting__organization", "fraktionsteilnahme__sitzung__fraktion")
    )


def _pauschalen(person: SessionPerson) -> QuerySet[SessionMonthlyAllowance]:
    return (
        SessionMonthlyAllowance.objects.filter(tenant_id=person.tenant_id, person=person)
        .exclude(status="cancelled")
        .select_related("rate")
    )


def _tag(zeitpunkt: Any) -> date | None:
    return timezone.localtime(zeitpunkt).date() if zeitpunkt is not None else None


def _posten(posten: SessionAllowance) -> Posten:
    art = str(posten.get_kind_display())
    anlass = str(posten.anlass_bezeichnung)
    if posten.gremium is not None and str(posten.gremium.name) not in anlass:
        anlass = f"{posten.gremium.name}: {anlass}"
    return Posten(
        tag=posten.anlass_datum,
        anlass=anlass,
        art="" if posten.kind == POSTENART_SITZUNGSGELD or art == anlass else art,
        betrag=posten.amount,
        status=posten.status,
        status_text=STAENDE[posten.status],
        ausgezahlt_am=_tag(posten.paid_at) if posten.status == "paid" else None,
        an_arbeitgeber=posten.zahlungsempfaenger == "arbeitgeber",
    )


def _pauschale(posten: SessionMonthlyAllowance) -> Posten:
    return Posten(
        tag=posten.period,
        anlass=str(posten.rate.name),
        art=PAUSCHALE,
        betrag=posten.amount,
        status=posten.status,
        status_text=STAENDE[posten.status],
        ausgezahlt_am=_tag(posten.paid_at) if posten.status == "paid" else None,
        monatlich=True,
    )
