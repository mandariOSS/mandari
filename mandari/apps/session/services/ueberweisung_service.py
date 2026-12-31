# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Überweisungen der SEPA-Dateien und ihre Bestätigung (Issue #593, ADR 20261209, Teil A5).

1. **Anlegen** (:func:`anlegen`): Der SEPA-Export legt je Überweisung der Datei eine Zeile an. Ihre Nummer steht als
   Ende-zu-Ende-Kennung in der Datei (``SG-2026-0004-0001``); die Posten gelten als „übergeben“.
2. **Kontoauszug** (:func:`uebernehmen`): Buchungen mit unseren Kennungen, gelesen aus camt.053 (``kontoauszug``) oder
   von einem Finanzverfahren gemeldet. Belastung heißt „ausgezahlt“, Gutschrift „Rückläufer“. Bucht die Bank die Datei
   in einer Summe, bestätigt die Referenz der Datei alle Überweisungen auf einmal, wenn die Summe stimmt. Weicht ein
   Betrag ab, ändert sich nichts und die Buchung steht als Abweichung im Ergebnis.
3. **Von Hand** (:func:`bestaetigen`, :func:`zurueckgekommen`): für Kommunen ohne elektronischen Kontoauszug.
4. **Rückläufer noch einmal auszahlen** (:func:`erneut`): zurück in die Genehmigung, ohne die bisherige Referenz. Ändert
   sich das Konto der Person, geschieht das von selbst (``allowance_service.reset_approvals_after_account_change``).

Wiederholtes Einlesen ändert nichts: Eine bestätigte Überweisung bleibt bestätigt, ein Rückläufer bleibt Rückläufer.
Dateien aus der Zeit vor den Überweisungen haben keine; ihre Posten stehen schon auf „ausgezahlt“ und ihre Buchungen
zählen als nicht zugeordnet.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Final

from django.db import transaction
from django.db.models import Count, F, Min, Q, QuerySet, Sum
from django.utils import timezone

from . import allowance_service

#: Ende-zu-Ende-Kennung einer Überweisung und Referenz einer Datei, wie der Export sie vergibt
KENNUNG: Final = re.compile(r"(SG-[0-9]{4}-[0-9]{4,8})-([0-9]{4,8})")
REFERENZ: Final = re.compile(r"SG-([0-9]{4})-([0-9]{4,8})")


@dataclass(frozen=True)
class Buchung:
    """Eine Buchung des Kontoauszugs zu einer Überweisung (``kennung``) oder zu einer ganzen Datei (``referenz``)."""

    tag: date
    betrag: Decimal
    #: Gutschrift, also zurückgekommen; sonst Belastung
    eingang: bool = False
    kennung: str = ""
    referenz: str = ""
    #: Grund des Rückläufers (``models.RUECKLAEUFERCODES``)
    code: str = ""


@dataclass
class Ergebnis:
    """Ausgang von :func:`uebernehmen`: geänderte Überweisungen, schon bekannte und nicht zuordenbare Buchungen."""

    ausgezahlt: list[Any] = field(default_factory=list)
    zurueck: list[Any] = field(default_factory=list)
    #: Buchungen, deren Stand schon so gespeichert war
    unveraendert: int = 0
    #: Kennungen ohne Überweisung in mandari (frühere Dateien, andere Anwendung)
    unbekannt: list[str] = field(default_factory=list)
    #: Kennungen, deren gebuchter Betrag nicht zur Überweisung oder Datei passt; nichts geändert
    abweichend: list[str] = field(default_factory=list)


def _teile(referenz: str) -> dict[str, int] | None:
    treffer = REFERENZ.fullmatch(referenz)
    return {"jahr": int(treffer[1]), "nummer": int(treffer[2])} if treffer else None


def der_datei(tenant: Any, referenz: str) -> QuerySet[Any]:
    """Überweisungen einer Datei, nach ihrer Nummer; unbekannte Referenz: keine."""
    from apps.session.models import SessionUeberweisung

    teile = _teile(referenz)
    zeilen = SessionUeberweisung.objects.filter(tenant=tenant)
    return zeilen.filter(**teile).order_by("position") if teile else zeilen.none()


def anlegen(tenant: Any, referenz: str, *, kind: str) -> list[Any]:
    """Überweisungen eines Exports aus den gekennzeichneten Posten anlegen, in der Reihenfolge der Datei."""
    from apps.session.models import SessionUeberweisung

    teile = _teile(referenz)
    if teile is None:
        raise ValueError("Die Referenz eines Exports hat die Form SG-<Jahr>-<Nummer>.")
    empfaenger = allowance_service.je_empfaenger(allowance_service.exported_positions(tenant, referenz, kind=kind))
    return SessionUeberweisung.objects.bulk_create(
        [
            SessionUeberweisung(
                tenant=tenant,
                person=eintrag["person"],
                position=position,
                art=kind,
                zahlungsempfaenger=eintrag["payee"],
                betrag=eintrag["amount"],
                anzahl=eintrag["count"],
                **teile,
            )
            for position, eintrag in enumerate(empfaenger, start=1)
        ]
    )


def nummern(tenant: Any, referenz: str) -> dict[tuple[Any, str], int]:
    """Nummer der Überweisung je Person und Zahlungsempfänger einer Datei (für die Ende-zu-Ende-Kennung)."""
    return {
        (person_id, empfaenger): position
        for person_id, empfaenger, position in der_datei(tenant, referenz).values_list(
            "person_id", "zahlungsempfaenger", "position"
        )
    }


def posten(ueberweisung: Any) -> QuerySet[Any]:
    """Posten einer Überweisung: gleiche Referenz, Person und gleicher Zahlungsempfänger."""
    from apps.session.models import SessionAllowance, SessionMonthlyAllowance

    auswahl = {
        "tenant_id": ueberweisung.tenant_id,
        "person_id": ueberweisung.person_id,
        "export_reference": ueberweisung.referenz,
    }
    if ueberweisung.art == allowance_service.KIND_MONTHLY:
        return SessionMonthlyAllowance.objects.filter(**auswahl)
    return SessionAllowance.objects.filter(**auswahl, zahlungsempfaenger=ueberweisung.zahlungsempfaenger)


def _stand_setzen(ueberweisung: Any, von: Sequence[str], auf: str, bezahlt_am: datetime | None) -> None:
    """Stand der Posten einer Überweisung; einzeln gespeichert, damit das Protokoll jeden Schritt zeigt."""
    for eintrag in posten(ueberweisung).select_for_update(of=("self",)).filter(status__in=von):
        eintrag.status = auf
        eintrag.paid_at = bezahlt_am
        eintrag.save(update_fields=["status", "paid_at", "updated_at"])


def ausgezahlt(ueberweisung: Any, tag: date) -> bool:
    """Ausgeführt: Überweisung und Posten „ausgezahlt“. Schon bestätigt oder zurückgekommen: nichts."""
    if ueberweisung.status != ueberweisung.UEBERGEBEN:
        return False
    ueberweisung.status = ueberweisung.AUSGEZAHLT
    ueberweisung.ausgezahlt_am = tag
    ueberweisung.save(update_fields=["status", "ausgezahlt_am", "geaendert_am"])
    _stand_setzen(ueberweisung, ("transferred",), "paid", timezone.make_aware(datetime.combine(tag, time(12))))
    return True


def zurueckgekommen(ueberweisung: Any, tag: date, code: str) -> bool:
    """Zurückgekommen: Überweisung und Posten „Rückläufer“ mit Grund. Wiederholt: nichts."""
    if ueberweisung.status == ueberweisung.ZURUECK:
        return False
    ueberweisung.status = ueberweisung.ZURUECK
    ueberweisung.zurueck_am = tag
    ueberweisung.fehlercode = code or "sonstiger_grund"
    ueberweisung.save(update_fields=["status", "zurueck_am", "fehlercode", "geaendert_am"])
    _stand_setzen(ueberweisung, ("transferred", "paid"), "returned", None)
    return True


def erneut(ueberweisung: Any, von: Any) -> int:
    """Posten eines Rückläufers zurück in die Genehmigung; Anzahl der Posten (0, wenn das schon geschehen ist)."""
    zurueck = posten(ueberweisung).select_for_update(of=("self",)).filter(status="returned")
    return allowance_service.zurueck_in_die_genehmigung(list(zurueck), von)


def bestaetigen(tenant: Any, referenz: str, tag: date) -> list[Any]:
    """Alle noch offenen Überweisungen einer Datei als ausgeführt bestätigen (ohne Kontoauszug)."""
    with transaction.atomic():
        return [u for u in der_datei(tenant, referenz).select_for_update(of=("self",)) if ausgezahlt(u, tag)]


def uebernehmen(tenant: Any, buchungen: Iterable[Buchung]) -> Ergebnis:
    """
    Buchungen eines Kontoauszugs auf die Überweisungen anwenden, in der Reihenfolge der Buchungstage; am selben Tag
    die Belastung vor der Gutschrift. Die betroffenen Überweisungen sind dabei gesperrt.
    """
    ergebnis = Ergebnis()
    reihenfolge = sorted(buchungen, key=lambda b: (b.tag, b.eingang))
    with transaction.atomic():
        dateien = _gesperrte_dateien(tenant, reihenfolge)
        for buchung in reihenfolge:
            referenz, einzeln = buchung.referenz, None
            if treffer := KENNUNG.fullmatch(buchung.kennung):
                referenz, einzeln = treffer[1], int(treffer[2])
            zeilen = dateien.get(referenz, [])
            if einzeln is not None:
                zeilen = [u for u in zeilen if u.position == einzeln]
            name = buchung.kennung or buchung.referenz
            if not zeilen:
                ergebnis.unbekannt.append(name)
            elif sum((u.betrag for u in zeilen), Decimal("0.00")) != buchung.betrag:
                ergebnis.abweichend.append(name)
            elif buchung.eingang:
                geaendert = [u for u in zeilen if zurueckgekommen(u, buchung.tag, buchung.code)]
                ergebnis.zurueck += geaendert
                ergebnis.unveraendert += not geaendert
            else:
                geaendert = [u for u in zeilen if ausgezahlt(u, buchung.tag)]
                ergebnis.ausgezahlt += geaendert
                ergebnis.unveraendert += not geaendert
    return ergebnis


def _gesperrte_dateien(tenant: Any, buchungen: Iterable[Buchung]) -> dict[str, list[Any]]:
    """Überweisungen aller genannten Dateien unter Sperre, je Referenz."""
    from apps.session.models import SessionUeberweisung

    auswahl = Q()
    for buchung in buchungen:
        treffer = KENNUNG.fullmatch(buchung.kennung)
        if teile := _teile(treffer[1] if treffer else buchung.referenz):
            auswahl |= Q(**teile)
    dateien: dict[str, list[Any]] = defaultdict(list)
    if auswahl:
        zeilen = SessionUeberweisung.objects.select_for_update(of=("self",)).filter(auswahl, tenant=tenant)
        for ueberweisung in zeilen.order_by("jahr", "nummer", "position"):
            dateien[ueberweisung.referenz].append(ueberweisung)
    return dateien


# =============================================================================
# Lesen für die Oberfläche
# =============================================================================


def dateien(tenant: Any) -> QuerySet[Any]:
    """SEPA-Dateien des Mandanten mit Summe und Stand ihrer Überweisungen, die neueste zuerst."""
    from apps.session.models import SessionUeberweisung as U

    return (
        U.objects.filter(tenant=tenant)
        .values("jahr", "nummer", "art")
        .annotate(
            summe=Sum("betrag"),
            anzahl=Count("pk"),
            uebergeben=Count("pk", filter=Q(status=U.UEBERGEBEN)),
            ausgezahlt=Count("pk", filter=Q(status=U.AUSGEZAHLT)),
            zurueck=Count("pk", filter=Q(status=U.ZURUECK)),
            erstellt=Min("erstellt_am"),
        )
        .order_by(F("jahr").desc(), F("nummer").desc())
    )


def offene_ruecklaeufer(tenant: Any) -> list[Any]:
    """Rückläufer, deren Posten noch auf ein neues Konto oder eine neue Genehmigung warten, der älteste zuerst."""
    from apps.session.models import SessionAllowance, SessionMonthlyAllowance, SessionUeberweisung

    offen = {
        *SessionAllowance.objects.filter(tenant=tenant, status="returned").values_list("export_reference", "person_id"),
        *SessionMonthlyAllowance.objects.filter(tenant=tenant, status="returned").values_list(
            "export_reference", "person_id"
        ),
    }
    if not offen:
        return []
    zeilen = (
        SessionUeberweisung.objects.filter(
            tenant=tenant, status=SessionUeberweisung.ZURUECK, person_id__in={person for _, person in offen}
        )
        .select_related("person")
        .order_by("zurueck_am", "jahr", "nummer", "position")
    )
    return [u for u in zeilen if (u.referenz, u.person_id) in offen]
