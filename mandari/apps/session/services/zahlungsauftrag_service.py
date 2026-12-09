# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zahlungsaufträge an das angebundene Finanzverfahren (Issue #593, ADR 20261209, Teil A5).

Session entscheidet, was gezahlt wird (Genehmigung im Vier-Augen-Prinzip), der Ausgangsadapter der Drehscheibe bucht
nur (``hub.adapters``, Adapter ``finanzverfahren.sap_s4``). Der Weg:

1. **Übergeben** (:func:`uebergeben`): Genehmigte, noch nicht exportierte Posten eines Zeitraums werden unter Sperre je
   Person zu einem Zahlungsauftrag gebündelt. Jeder Auftrag erhält eine Referenz aus dem Zähler der SEPA-Exporte; die
   Posten tragen sie als Export-Referenz (so greifen alle bisherigen Sperren gegen Storno und doppelten Export) und
   bleiben genehmigt, bis das Finanzverfahren gebucht hat. Posten an den Arbeitgeber gehen weiter über die SEPA-Datei;
   Personen ohne Kreditornummer oder mit gerade nicht lesbarem Profil bleiben offen und werden gemeldet, ebenso
   Posten in einer anderen Währung als Euro (Aufträge und Belege sind in Euro).
2. **Inhalt** (:func:`inhalt`): Der Adapter liest den Auftrag über die Abfrage ``session.payment_order.export``:
   Referenz, Kreditornummer, Zeitraum und je Postenart und Steuerart Betrag und Zahl. Keine Namen, keine Bankdaten.
3. **Rückmeldung** über Befehle (:func:`gebucht`, :func:`ausgezahlt`, :func:`abgelehnt`, :func:`zurueckgekommen`):
   Ein abgelehnter Auftrag gibt seine Posten wieder frei (genehmigt, ohne Referenz), ein Rückläufer setzt sie auf
   „Rückläufer“; ändert sich dann das Konto, gehen sie zurück in die Genehmigung.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Final

from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone

from apps.common.feldverschluesselung import Unlesbar

from . import allowance_service, entschaedigung_service

#: Adapter der Drehscheibe für SAP S/4HANA (``hub.adapters.finanzverfahren``)
ADAPTER: Final = "finanzverfahren.sap_s4"
#: Auslöser der Rückmeldungen des Adapters (``system:adapter.<name>``)
SYSTEMAUFTRAG: Final = f"adapter.{ADAPTER}"

#: Feste Codes des Adapters (Ablehnung, Prüfung der Verbindung) → Satz für die Oberfläche
GRUENDE: Final = {
    "ok": "Das Finanzverfahren ist erreichbar und hat die Anmeldung angenommen.",
    "kreditor_unbekannt": "Die Kreditornummer ist im Buchungskreis nicht angelegt.",
    "kreditor_gesperrt": "Der Kreditor ist für Buchungen gesperrt.",
    "kontierung_fehlt": "Für eine Postenart fehlt das Sachkonto.",
    "sap_abgelehnt": "Das Finanzverfahren hat den Beleg abgelehnt (Meldung im Anwendungsprotokoll von SAP).",
    "ausgeschaltet": "Die Anbindung war ausgeschaltet.",
    "anmeldung": "Das Finanzverfahren hat Benutzer oder Kennwort abgelehnt.",
    "abgelehnt": "Das Finanzverfahren hat die Anfrage abgelehnt; bitte die Rechte der Kommunikationsvereinbarung prüfen.",
    "antwort_unlesbar": "Die Antwort des Finanzverfahrens war nicht lesbar; bitte Adresse und Dienste prüfen.",
    "nur_https": "Zugangsdaten gehen nur über https; http ist in dieser Installation nicht freigegeben.",
    "verbindung": "Das Finanzverfahren war nicht erreichbar.",
    "zeitgrenze": "Das Finanzverfahren hat nicht rechtzeitig geantwortet.",
    "dienstfehler": "Das Finanzverfahren hat mit einem Fehler geantwortet.",
    "ueberlastet": "Das Finanzverfahren war überlastet.",
    "nicht_pruefbar": "Bitte zuerst die Adresse speichern.",
}
SONSTIGER_GRUND: Final = "Das Finanzverfahren hat den Beleg nicht angenommen."


def grund(code: str) -> str:
    return GRUENDE.get(code, SONSTIGER_GRUND)


def mandant_ref(tenant: Any) -> str:
    return f"session:{tenant.pk}"


def anbindung_bereit(tenant: Any) -> bool:
    """Ist das Finanzverfahren für den Mandanten eingeschaltet und vollständig (Adresse)?"""
    from hub.adapters import anbindungen

    anbindung = anbindungen.holen(mandant_ref(tenant), ADAPTER)
    return bool(anbindung is not None and anbindung.bereit)


@dataclass
class Uebergabe:
    """Ergebnis von :func:`uebergeben`."""

    auftraege: list[Any] = field(default_factory=list)
    posten: int = 0
    summe: Decimal = Decimal("0.00")
    #: Personen ohne Kreditornummer im Profil (ihre Posten bleiben genehmigt und offen)
    ohne_kreditor: list[Any] = field(default_factory=list)
    #: Personen, deren Profil gerade nicht lesbar ist (Schlüsseltresor)
    profil_nicht_lesbar: list[Any] = field(default_factory=list)
    #: Posten an den Arbeitgeber (gehen weiter über die SEPA-Datei)
    an_arbeitgeber: int = 0
    #: Posten in einer anderen Währung als Euro (bleiben genehmigt und offen)
    andere_waehrung: int = 0


def _kreditor(profil: Any) -> str | None:
    """Kreditornummer aus dem Profil; ``None``, solange das Profil nicht lesbar ist."""
    if profil is None:
        return ""
    if entschaedigung_service.profil_unlesbar(profil):
        return None
    wert = profil.kreditornummer
    return "" if isinstance(wert, Unlesbar) else str(wert or "").strip()


def uebergeben(tenant: Any, auswahl: QuerySet[Any], *, zeitraum: tuple[date, date], von: Any) -> Uebergabe:
    """
    Genehmigte, noch nicht exportierte Posten der Auswahl je Person zu Zahlungsaufträgen bündeln (unter Sperre).

    Ein zweiter, gleichzeitiger Aufruf für dieselbe Auswahl wartet und findet danach nichts mehr. Die Reihenfolge der
    Aufträge folgt der Reihenfolge der Personen (Anlage), damit Referenzen nachvollziehbar vergeben werden.
    """
    from apps.session.models import SessionZahlungsauftrag

    ergebnis = Uebergabe()
    with transaction.atomic():
        posten = list(
            auswahl.select_for_update(of=("self",))
            .filter(status="approved", export_reference="", zahlungsauftrag__isnull=True)
            .order_by("person__created_at", "person_id", "created_at", "pk")
        )
        an_person = [p for p in posten if p.zahlungsempfaenger != "arbeitgeber"]
        ergebnis.an_arbeitgeber = len(posten) - len(an_person)
        in_euro = [p for p in an_person if (p.currency or "EUR").upper() == "EUR"]
        ergebnis.andere_waehrung = len(an_person) - len(in_euro)
        je_person: dict[Any, list[Any]] = defaultdict(list)
        for eintrag in in_euro:
            je_person[eintrag.person_id].append(eintrag)
        profile = allowance_service.profiles_for(je_person)
        jetzt = timezone.now()
        mit_kreditor: list[tuple[Any, list[Any]]] = []
        for person_id, liste in je_person.items():
            kreditor = _kreditor(profile.get(person_id))
            if kreditor is None:
                ergebnis.profil_nicht_lesbar.append(person_id)
            elif not kreditor:
                ergebnis.ohne_kreditor.append(person_id)
            else:
                mit_kreditor.append((person_id, liste))
        referenzen = allowance_service.next_export_references(tenant, len(mit_kreditor))
        for (person_id, liste), referenz in zip(mit_kreditor, referenzen, strict=True):
            summe = sum((p.amount for p in liste), Decimal("0.00"))
            auftrag = SessionZahlungsauftrag.objects.create(
                tenant=tenant,
                person_id=person_id,
                **SessionZahlungsauftrag.referenz_teile(referenz),
                betrag=summe,
                anzahl=len(liste),
                zeitraum_von=zeitraum[0],
                zeitraum_bis=zeitraum[1],
                angeordnet_von=von,
                angeordnet_am=jetzt,
            )
            for eintrag in liste:
                eintrag.export_reference = referenz
                eintrag.export_date = jetzt
                eintrag.zahlungsauftrag = auftrag
                eintrag.save(update_fields=["export_reference", "export_date", "zahlungsauftrag", "updated_at"])
            ergebnis.auftraege.append(auftrag)
            ergebnis.posten += len(liste)
            ergebnis.summe += summe
    return ergebnis


def inhalt(auftrag: Any) -> dict[str, Any]:
    """
    Inhalt eines Auftrags für den Adapter (Abfrage ``session.payment_order.export``): Referenz, Kreditornummer,
    Zeitraum, Summe und je Postenart und Steuerart Betrag und Zahl der Posten, in fester Reihenfolge. Ohne Namen und
    Bankdaten. Ist das Profil gerade nicht lesbar, ``ProfilUnlesbarError``.
    """
    from apps.session.models import SessionEntschaedigungsprofil

    profil = SessionEntschaedigungsprofil.objects.filter(person_id=auftrag.person_id).first()
    kreditor = _kreditor(profil)
    if kreditor is None:
        raise entschaedigung_service.ProfilUnlesbarError
    summen: dict[tuple[str, str], list[Any]] = defaultdict(lambda: [Decimal("0.00"), 0])
    for kind, steuer, betrag in auftrag.posten.values_list("kind", "steuer", "amount"):
        eintrag = summen[(kind, steuer or "")]
        eintrag[0] += betrag
        eintrag[1] += 1
    return {
        "payment_order": str(auftrag.pk),
        "reference": auftrag.referenz,
        "status": auftrag.status,
        "creditor": kreditor,
        "amount": f"{auftrag.betrag:.2f}",
        "currency": "EUR",
        "period_start": auftrag.zeitraum_von.isoformat(),
        "period_end": auftrag.zeitraum_bis.isoformat(),
        "positions": [
            {"kind": kind, "tax": steuer, "amount": f"{betrag:.2f}", "count": anzahl}
            for (kind, steuer), (betrag, anzahl) in sorted(summen.items())
        ],
    }


def gebucht(auftrag: Any, beleg: str) -> bool:
    """Das Finanzverfahren hat gebucht: Auftrag „übergeben“ mit Belegnummer, Posten „übergeben“. Wiederholt: nichts."""
    from apps.session.models import SessionZahlungsauftrag

    if auftrag.status != SessionZahlungsauftrag.ANGEORDNET:
        return False
    auftrag.status = SessionZahlungsauftrag.UEBERGEBEN
    auftrag.belegnummer = beleg[:40]
    auftrag.uebergeben_am = timezone.now()
    auftrag.save(update_fields=["status", "belegnummer", "uebergeben_am", "geaendert_am"])
    auftrag.posten.filter(status="approved").update(status="transferred", updated_at=timezone.now())
    return True


def ausgezahlt(auftrag: Any, tag: date) -> bool:
    """Ausgleich im Finanzverfahren: Auftrag und Posten „ausgezahlt“. Wiederholt oder nach einem Rückläufer: nichts."""
    from apps.session.models import SessionZahlungsauftrag

    if auftrag.status not in (SessionZahlungsauftrag.ANGEORDNET, SessionZahlungsauftrag.UEBERGEBEN):
        return False
    jetzt = timezone.now()
    auftrag.status = SessionZahlungsauftrag.AUSGEZAHLT
    auftrag.ausgezahlt_am = tag
    auftrag.uebergeben_am = auftrag.uebergeben_am or jetzt
    auftrag.save(update_fields=["status", "ausgezahlt_am", "uebergeben_am", "geaendert_am"])
    auftrag.posten.filter(status__in=("approved", "transferred")).update(status="paid", paid_at=jetzt, updated_at=jetzt)
    return True


def abgelehnt(auftrag: Any, code: str) -> bool:
    """
    Das Finanzverfahren hat den Beleg abgelehnt (etwa Kreditor unbekannt, Kontierung fehlt): Auftrag „abgelehnt“ mit
    Code; die Posten sind wieder genehmigt und offen, für eine neue Übergabe oder die SEPA-Datei.
    """
    from apps.session.models import SessionZahlungsauftrag

    if auftrag.status != SessionZahlungsauftrag.ANGEORDNET:
        return False
    auftrag.status = SessionZahlungsauftrag.ABGELEHNT
    auftrag.fehlercode = code[:40]
    auftrag.save(update_fields=["status", "fehlercode", "geaendert_am"])
    auftrag.posten.filter(status="approved").update(
        export_reference="", export_date=None, zahlungsauftrag=None, updated_at=timezone.now()
    )
    return True


def zurueckgekommen(auftrag: Any, code: str) -> bool:
    """Die Zahlung kam zurück (Rückläufer): Auftrag und Posten „Rückläufer“. Wiederholt: nichts."""
    from apps.session.models import SessionZahlungsauftrag

    if auftrag.status not in (SessionZahlungsauftrag.UEBERGEBEN, SessionZahlungsauftrag.AUSGEZAHLT):
        return False
    auftrag.status = SessionZahlungsauftrag.ZURUECK
    auftrag.fehlercode = code[:40]
    auftrag.save(update_fields=["status", "fehlercode", "geaendert_am"])
    auftrag.posten.filter(status__in=("transferred", "paid")).update(
        status="returned", paid_at=None, updated_at=timezone.now()
    )
    return True


def offene(tenant: Any, *, grenze: int, nach: Any = None) -> list[dict[str, str]]:
    """
    Noch nicht abgeschlossene Aufträge für den Abgleich des Adapters: angeordnet (Rückmeldung der Buchung fehlt noch)
    und übergeben (gebucht, noch nicht ausgezahlt), mit Stand und Belegnummer. Seitenweise nach Kennung, damit der
    Abgleich alle erreicht, auch wenn die ältesten lange offen bleiben; ``nach`` ist die letzte Kennung der vorigen
    Seite.
    """
    from apps.session.models import SessionZahlungsauftrag

    auftraege = SessionZahlungsauftrag.objects.filter(
        tenant=tenant, status__in=(SessionZahlungsauftrag.ANGEORDNET, SessionZahlungsauftrag.UEBERGEBEN)
    )
    if nach is not None:
        auftraege = auftraege.filter(pk__gt=nach)
    return [
        {"payment_order": str(a.pk), "status": a.status, "reference": a.referenz, "document": a.belegnummer}
        for a in auftraege.order_by("pk")[:grenze]
    ]


def letzte_uebergabe(tenant: Any) -> dict[str, Any] | None:
    """
    Stand der letzten Übergabe (alle Aufträge eines Aufrufs tragen denselben Zeitpunkt): Zahl der Aufträge, noch
    unterwegs, gebucht, abgelehnt mit Gründen. ``None`` ohne Übergabe.
    """
    from apps.session.models import SessionZahlungsauftrag

    zeit = (
        SessionZahlungsauftrag.objects.filter(tenant=tenant)
        .order_by("-angeordnet_am")
        .values_list("angeordnet_am", flat=True)
        .first()
    )
    if zeit is None:
        return None
    auftraege = list(
        SessionZahlungsauftrag.objects.filter(tenant=tenant, angeordnet_am=zeit).values_list("status", "fehlercode")
    )
    stand = Counter(status for status, _ in auftraege)
    gruende = Counter(grund(code) for status, code in auftraege if status == SessionZahlungsauftrag.ABGELEHNT)
    return {
        "zeit": zeit,
        "anzahl": len(auftraege),
        "unterwegs": stand[SessionZahlungsauftrag.ANGEORDNET],
        "gebucht": len(auftraege) - stand[SessionZahlungsauftrag.ANGEORDNET] - stand[SessionZahlungsauftrag.ABGELEHNT],
        "abgelehnt": stand[SessionZahlungsauftrag.ABGELEHNT],
        "gruende": sorted(gruende.items()),
    }
