# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungsgeld und Monatspauschalen abrechnen, als Befehle (Issue #1589, Befehlsschicht #1588), Recht „Sitzungsgeld
verwalten“. Die Stammdaten (Sätze, Pauschalen, Zuordnungen, Auftraggeberkonto) stehen in ``sitzungsgeld.py``.

- **Sitzungsgeld je Sitzung** für einen Zeitraum, auf Wunsch eines Gremiums: ``session.allowance.generate``
  (Abrechnungslauf), ``.approve`` (Genehmigung), ``.cancel`` (eine Position von Hand), ``.export_sepa`` und
  ``.export_csv``; dazu ``.export_year_csv`` für die Jahresübersicht.
- **Monatspauschalen** für einen Abrechnungsmonat: ``session.monthly_allowance.generate``, ``.approve``, ``.cancel``,
  ``.export_sepa`` und ``.export_csv``.

Geprüft und geschrieben wird mit den bestehenden Diensten (``allowance_service``, ``four_eyes_service``):
Vier-Augen-Prinzip, Abgleich mit Anwesenheit und Absage, SEPA-Export unter Sperre mit fortlaufender Referenz. Alles
eines Befehls liegt in seiner Transaktion; vor Genehmigung und SEPA-Export storniert er Positionen ohne Grundlage, und
diese Stornierungen bleiben auch, wenn danach nichts zu genehmigen oder zu exportieren ist.

**Exporte:** Der Befehl kennzeichnet und protokolliert. Die Datei baut die View danach mit einer Lesefunktion
(``allowance_service.exported_sepa_xml``, ``csv_export_allowances``, ``monthly_csv_export_allowances``,
``year_summary``). Quittungen tragen nur Zahlen, Codes und Kennungen, keine Namen und keine Bankdaten.

**Ereignisse** im selben Commit, mit dem Schalter der Session-Ereignisse (``hub_events.mode``: aus, Schatten, aktiv):
je genehmigter Position ``session.allowance.approved``, je SEPA-Export ``session.payment.exported``.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from datetime import date
from typing import Any, Final

from django.db import transaction

from apps.events import CanonicalRef, publish, tenant_ref
from hub.commands import CommandError, HandlerResult

from .. import hub_events
from ..models import SessionAllowance, SessionMonthlyAllowance, SessionOrganization, SessionTenant
from ..services import allowance_service, four_eyes_service
from . import BEREICH, Kontext, befehl

logger = logging.getLogger(__name__)

LAUF: Final = "session.allowance.generate"
GENEHMIGEN: Final = "session.allowance.approve"
STORNIEREN: Final = "session.allowance.cancel"
SEPA_EXPORT: Final = "session.allowance.export_sepa"
CSV_EXPORT: Final = "session.allowance.export_csv"
JAHR_CSV_EXPORT: Final = "session.allowance.export_year_csv"
MONATSLAUF: Final = "session.monthly_allowance.generate"
MONAT_GENEHMIGEN: Final = "session.monthly_allowance.approve"
MONAT_STORNIEREN: Final = "session.monthly_allowance.cancel"
MONAT_SEPA_EXPORT: Final = "session.monthly_allowance.export_sepa"
MONAT_CSV_EXPORT: Final = "session.monthly_allowance.export_csv"
RECHT: Final = "manage_allowances"

#: Ereignisse (Verträge in ``hub/contracts``), personenbezogen
GENEHMIGT: Final = "session.allowance.approved"
EXPORTIERT: Final = "session.payment.exported"
PERSONENBEZOGEN: Final = "personenbezogen"
#: Höchstzahl der Positionen je ``session.payment.exported`` (``maxItems`` im Vertrag); mehr gehen in weitere
POSITIONEN_JE_EREIGNIS: Final = 10000
#: Namensraum der Kennung eines Exports (Objekt ``Export``) aus Mandant und Referenz: immer dieselbe je Export
EXPORT_NAMENSRAUM: Final = uuid.uuid5(uuid.NAMESPACE_URL, "urn:mandari:session:payment-export")

ZEITRAUM_LAUF: Final = "Ungültiger Zeitraum für den Abrechnungslauf."
ZEITRAUM_GENEHMIGUNG: Final = "Ungültiger Zeitraum für die Genehmigung."
ZEITRAUM_SEPA: Final = "Ungültiger Zeitraum für den SEPA-Export."
ZEITRAUM_CSV: Final = "Ungültiger Zeitraum für den CSV-Export."
GREMIUM_UNBEKANNT: Final = "Das Gremium ist nicht bekannt."
POSITION_UNBEKANNT: Final = "Die Position ist nicht bekannt."
POSTEN_UNBEKANNT: Final = "Posten nicht gefunden."
POSITION_NICHT_STORNIERBAR: Final = (
    "Nur ausstehende oder genehmigte Positionen, die noch nicht exportiert sind, lassen sich stornieren."
)
POSTEN_NICHT_STORNIERBAR: Final = (
    "Nur ausstehende oder genehmigte Posten, die noch nicht exportiert sind, lassen sich stornieren."
)


# =============================================================================
# Sitzungsgeld je Sitzung
# =============================================================================


@befehl(LAUF, recht=RECHT)
def abrechnungslauf(kontext: Kontext) -> HandlerResult:
    """
    Positionen des Zeitraums aus den Anwesenheiten erzeugen und vorhandene abgleichen (Abrechnungslauf).

    Läufe eines Mandanten laufen nacheinander (Zeilensperre am Mandanten bis zum Ende der Transaktion): Jeder Lauf
    liest den Bestand für die Grenzen je Tag und Jahr erst, wenn der vorige fertig ist. ``FOR NO KEY UPDATE`` hält
    Schreibzugriffe mit Fremdschlüssel auf den Mandanten nicht auf.
    """
    start, ende = _zeitraum(kontext, ZEITRAUM_LAUF)
    gremium = _gremium(kontext)
    SessionTenant.objects.select_for_update(no_key=True).filter(pk=kontext.tenant.pk).first()
    stats = allowance_service.generate_allowances(
        kontext.tenant, start, ende, organization=gremium, created_by=kontext.session_user
    )
    zahlen = {
        "erzeugt": stats["created"],
        "wieder_aufgenommen": stats["reactivated"],
        "storniert": stats["cancelled"],
        "summe": f"{stats['total']:.2f}",
        "uebersprungen_vorhanden": stats["skipped_existing"],
        "uebersprungen_satz_null": stats["skipped_zero"],
        "uebersprungen_grenze": stats["skipped_limit"],
        "ohne_sitzungsende": stats["without_duration"],
        "uebersprungen_zu_hoch": len(stats["too_high"]),
        "profil_nicht_lesbar": stats["profile_unreadable"],
    }
    lauf = {"zeitraum": _zeitraum_text(start, ende), "gremium": gremium.name if gremium else "alle"}
    kontext.protokoll("create", kontext.tenant, abrechnungslauf=lauf | zahlen)
    # Ohne Person: Art, Tag und Regel genügen, um Regel oder Profil zu prüfen
    zu_hoch = [
        {"art": art, "tag": tag.isoformat(), "regel": str(regel.pk) if regel is not None else None}
        for art, tag, regel in stats["too_high"]
    ]
    return _quittung(kontext, **zahlen, zu_hoch=zu_hoch)


@befehl(GENEHMIGEN, recht="sitzungsgeld.anordnen")
def genehmigen(kontext: Kontext) -> HandlerResult:
    """Ausstehende Positionen des Zeitraums genehmigen (Vier-Augen-Prinzip), vorher die ohne Grundlage stornieren."""
    start, ende = _zeitraum(kontext, ZEITRAUM_GENEHMIGUNG)
    gremium = _gremium(kontext)
    # Korrekturen seit dem Lauf zuerst nachziehen: Ohne Grundlage wird nichts genehmigt
    storniert = allowance_service.cancel_obsolete_allowances(kontext.tenant, start, ende, gremium)
    offen = allowance_service.listed_allowances(
        kontext.tenant, start, ende, kontext.rechte, organization_id=_kennung(gremium), status="pending"
    )
    genehmigt: list[Any] = []
    stats = allowance_service.approve_allowances(
        offen, kontext.session_user, four_eyes=_vier_augen(kontext), approved=genehmigt
    )
    _genehmigt_melden(kontext, genehmigt)
    return _quittung(
        kontext,
        genehmigt=stats["approved"],
        vier_augen_gesperrt=stats["blocked_four_eyes"],
        nachweis_fehlt=stats.get("blocked_evidence", 0),
        storniert=storniert,
    )


@befehl(STORNIEREN, recht=RECHT)
def stornieren(kontext: Kontext) -> HandlerResult:
    """
    Position von Hand stornieren (Verzicht, Doppelerfassung); nur offene, noch nicht exportierte, sonst 409.

    Protokoll „Entschädigung storniert“ über das Audit-Signal; der nächste Abrechnungslauf nimmt sie nicht wieder auf.
    """
    position = kontext.hole(
        SessionAllowance.objects.select_related("person", "attendance__meeting"),
        kontext.inhalt["allowance"],
        meldung=POSITION_UNBEKANNT,
    )
    if not allowance_service.cancel_allowances([position], note=allowance_service.MANUAL_CANCEL_NOTE):
        raise CommandError.of(409, "nicht-stornierbar", POSITION_NICHT_STORNIERBAR)
    return kontext.quittung(position, status="cancelled")


@befehl(SEPA_EXPORT, recht="sitzungsgeld.exportieren")
def sepa_export(kontext: Kontext) -> HandlerResult:
    """
    Genehmigte Positionen des Zeitraums als SEPA-Überweisungen exportieren und als übergeben kennzeichnen (ausgezahlt
    erst nach der Bestätigung, ``befehle.auszahlung``).

    Ohne gültiges Auftraggeberkonto 409. Vorher werden Positionen ohne Grundlage storniert: Was abgesagt oder nicht
    mehr anrechenbar ist, wird nicht überwiesen. Die Datei baut die View aus der Referenz der Quittung.
    """
    start, ende = _zeitraum(kontext, ZEITRAUM_SEPA)
    gremium = _gremium(kontext)
    konto = _auftraggeberkonto(kontext)
    storniert = allowance_service.cancel_obsolete_allowances(kontext.tenant, start, ende, gremium)
    auswahl = allowance_service.listed_allowances(
        kontext.tenant, start, ende, kontext.rechte, organization_id=_kennung(gremium)
    )
    export = _exportieren(kontext, auswahl, allowance_service.KIND_SESSION, konto)
    if export.reference:
        kontext.protokoll(
            "download",
            kontext.tenant,
            sitzungsgeld_export={
                "format": "sepa-pain.001",
                "referenz": export.reference,
                "zeitraum": _zeitraum_text(start, ende),
                "transaktionen": export.transaction_count,
                "summe": f"{export.total:.2f}",
                "ohne_iban": export.skipped,
            },
        )
    return _sepa_quittung(kontext, export, storniert=storniert)


@befehl(CSV_EXPORT, recht="sitzungsgeld.exportieren")
def csv_export(kontext: Kontext) -> HandlerResult:
    """
    Abruf der CSV-Datei fürs Finanzverfahren protokollieren; die Quittung nennt die Zahl der Positionen.

    Ein unbekanntes Gremium ergibt wie bisher eine leere Auswahl (gefiltert wird nur im Mandanten).
    """
    start, ende = _zeitraum(kontext, ZEITRAUM_CSV)
    positionen = allowance_service.csv_export_allowances(
        kontext.tenant,
        start,
        ende,
        kontext.rechte,
        organization_id=kontext.inhalt.get("organization"),
        status=str(kontext.inhalt.get("status", "")),
    )
    kontext.protokoll(
        "download",
        kontext.tenant,
        sitzungsgeld_export={"format": "csv", "zeitraum": _zeitraum_text(start, ende), "positionen": len(positionen)},
    )
    return _quittung(kontext, positionen=len(positionen))


@befehl(JAHR_CSV_EXPORT, recht="sitzungsgeld.exportieren")
def jahr_csv_export(kontext: Kontext) -> HandlerResult:
    """Abruf der Jahresübersicht als CSV-Datei protokollieren."""
    jahr = int(kontext.inhalt["year"])
    kontext.protokoll("download", kontext.tenant, sitzungsgeld_export={"format": "jahresuebersicht-csv", "jahr": jahr})
    return _quittung(kontext, jahr=jahr)


# =============================================================================
# Monatspauschalen
# =============================================================================


@befehl(MONATSLAUF, recht=RECHT)
def monatslauf(kontext: Kontext) -> HandlerResult:
    """Posten des Monats für alle aktiven Zuordnungen erzeugen; vorhandene bleiben unverändert."""
    monat = _monat(kontext)
    ergebnis = allowance_service.generate_monthly_allowances(
        kontext.tenant, monat.year, monat.month, created_by=kontext.session_user
    )
    kontext.protokoll("create", kontext.tenant, monatslauf=monat.strftime("%m/%Y"), neu=ergebnis["created"])
    return _quittung(kontext, erzeugt=ergebnis["created"], vorhanden=ergebnis["skipped"])


@befehl(MONAT_GENEHMIGEN, recht="sitzungsgeld.anordnen")
def monat_genehmigen(kontext: Kontext) -> HandlerResult:
    """Ausstehende Posten des Monats genehmigen (Vier-Augen-Prinzip)."""
    monat = _monat(kontext)
    offen = allowance_service.period_monthly_allowances(kontext.tenant, monat).filter(status="pending")
    genehmigt: list[Any] = []
    stats = allowance_service.approve_monthly_allowances(
        offen, kontext.session_user, four_eyes=_vier_augen(kontext), approved=genehmigt
    )
    kontext.protokoll("approve", kontext.tenant, monat=monat.strftime("%m/%Y"), genehmigt=stats["approved"])
    _genehmigt_melden(kontext, genehmigt)
    return _quittung(kontext, genehmigt=stats["approved"], vier_augen_gesperrt=stats["blocked_four_eyes"])


@befehl(MONAT_STORNIEREN, recht=RECHT)
def monat_stornieren(kontext: Kontext) -> HandlerResult:
    """Posten von Hand stornieren; nur offene, noch nicht exportierte, sonst 409. Der Posten bleibt bestehen."""
    posten = kontext.hole(
        SessionMonthlyAllowance.objects.select_related("person", "rate"),
        kontext.inhalt["monthly_allowance"],
        meldung=POSTEN_UNBEKANNT,
    )
    if not allowance_service.cancel_allowances([posten], note=allowance_service.MANUAL_CANCEL_NOTE):
        raise CommandError.of(409, "nicht-stornierbar", POSTEN_NICHT_STORNIERBAR)
    return kontext.quittung(posten, status="cancelled")


@befehl(MONAT_SEPA_EXPORT, recht="sitzungsgeld.exportieren")
def monat_sepa_export(kontext: Kontext) -> HandlerResult:
    """Genehmigte Posten des Monats als SEPA-Überweisungen exportieren und als übergeben kennzeichnen."""
    monat = _monat(kontext)
    konto = _auftraggeberkonto(kontext)
    auswahl = allowance_service.period_monthly_allowances(kontext.tenant, monat)
    export = _exportieren(kontext, auswahl, allowance_service.KIND_MONTHLY, konto)
    if export.reference:
        kontext.protokoll(
            "download",
            kontext.tenant,
            export="monatspauschalen_sepa",
            monat=monat.strftime("%m/%Y"),
            referenz=export.reference,
            transaktionen=export.transaction_count,
            summe=str(export.total),
            uebersprungen=export.skipped,
        )
    return _sepa_quittung(kontext, export)


@befehl(MONAT_CSV_EXPORT, recht="sitzungsgeld.exportieren")
def monat_csv_export(kontext: Kontext) -> HandlerResult:
    """Abruf der CSV-Datei der Monatspauschalen protokollieren; ohne Posten gibt es weder Datei noch Eintrag."""
    monat = _monat(kontext)
    posten = allowance_service.monthly_csv_export_allowances(kontext.tenant, monat)
    if posten:
        kontext.protokoll(
            "download", kontext.tenant, export="monatspauschalen_csv", monat=monat.strftime("%m/%Y"), anzahl=len(posten)
        )
    return _quittung(kontext, positionen=len(posten))


# =============================================================================
# Hilfen
# =============================================================================


def _zeitraum(kontext: Kontext, meldung: str) -> tuple[date, date]:
    """Zeitraum aus dem Inhalt (Datumsformat prüft der Vertrag); endet er vor seinem Beginn: 422 mit ``meldung``."""
    start = date.fromisoformat(str(kontext.inhalt["period_start"]))
    ende = date.fromisoformat(str(kontext.inhalt["period_end"]))
    if start > ende:
        raise CommandError.rule(meldung, "period_end")
    return start, ende


def _zeitraum_text(start: date, ende: date) -> str:
    return f"{start.isoformat()} bis {ende.isoformat()}"


def _monat(kontext: Kontext) -> date:
    """Abrechnungsmonat (Monatserster); Jahr und Monat begrenzt der Vertrag."""
    return date(int(kontext.inhalt["year"]), int(kontext.inhalt["month"]), 1)


def _gremium(kontext: Kontext) -> Any:
    """Gremium des Mandanten aus dem Inhalt; ohne Angabe ``None`` (alle Gremien), unbekannt 404."""
    kennung = kontext.inhalt.get("organization")
    if not kennung:
        return None
    return kontext.hole(SessionOrganization, kennung, meldung=GREMIUM_UNBEKANNT)


def _kennung(objekt: Any) -> Any:
    return objekt.pk if objekt is not None else None


def _vier_augen(kontext: Kontext) -> bool:
    return four_eyes_service.required(kontext.tenant, four_eyes_service.PROCESS_ALLOWANCE)


def _auftraggeberkonto(kontext: Kontext) -> dict[str, Any]:
    """Auftraggeberkonto der Kommune; fehlt es oder ist es ungültig: 409 mit dem Satz der Oberfläche."""
    konto = allowance_service.debtor_settings(kontext.tenant)
    problem = allowance_service.debtor_problem(konto)
    if problem:
        raise CommandError.of(409, "auftraggeberkonto-ungueltig", problem)
    return konto


def _exportieren(kontext: Kontext, auswahl: Any, art: str, konto: dict[str, Any]) -> allowance_service.SepaExport:
    """SEPA-Export der Auswahl über den Dienst (Sperre, Referenz, Kennzeichnung) und Ereignis dazu."""
    export = allowance_service.export_sepa(
        kontext.tenant,
        auswahl,
        kind=art,
        debtor_name=konto.get("debtor_name") or kontext.tenant.name,
        debtor_iban=konto["debtor_iban"],
        debtor_bic=konto.get("debtor_bic", ""),
    )
    _export_melden(kontext, export, art)
    return export


def _sepa_quittung(kontext: Kontext, export: allowance_service.SepaExport, *, storniert: int = 0) -> HandlerResult:
    """Quittung eines SEPA-Exports: Referenz (leer, wenn nichts exportiert wurde), Zahlen, Personen ohne IBAN."""
    return _quittung(
        kontext,
        referenz=export.reference,
        transaktionen=export.transaction_count,
        positionen=export.exported,
        summe=f"{export.total:.2f}",
        ohne_iban=[str(kennung) for kennung in export.skipped_persons],
        storniert=storniert,
    )


def _quittung(kontext: Kontext, **daten: Any) -> HandlerResult:
    """Quittung für einen Vorgang des Mandanten (Lauf, Genehmigung, Export): Kennung des Mandanten, Zahlen und Codes."""
    return HandlerResult(reference=str(kontext.tenant.pk), data=daten)


# =============================================================================
# Ereignisse
# =============================================================================


def _genehmigt_melden(kontext: Kontext, positionen: Sequence[Any]) -> None:
    """``session.allowance.approved`` je genehmigter Position: Kennungen von Position, Person und Sitzung."""
    ereignisse: list[tuple[CanonicalRef, dict[str, Any]]] = []
    for position in positionen:
        if isinstance(position, SessionMonthlyAllowance):
            nutzlast = {"allowance": str(position.pk), "person": str(position.person_id), "kind": "monthly"}
        elif position.attendance_id is not None:
            nutzlast = {
                "allowance": str(position.pk),
                "person": str(position.person_id),
                "kind": "meeting",
                "meeting": str(position.attendance.meeting_id),
                "position_kind": position.kind,
            }
        elif position.fraktionsteilnahme_id is not None:
            nutzlast = {
                "allowance": str(position.pk),
                "person": str(position.person_id),
                "kind": "faction_meeting",
                "faction_meeting": str(position.fraktionsteilnahme.sitzung_id),
                "position_kind": position.kind,
            }
        else:
            nutzlast = {
                "allowance": str(position.pk),
                "person": str(position.person_id),
                "kind": "expense",
                "position_kind": position.kind,
            }
        ereignisse.append((CanonicalRef("Allowance", position.pk), nutzlast))
    _melden(kontext, GENEHMIGT, ereignisse)


def _export_melden(kontext: Kontext, export: allowance_service.SepaExport, art: str) -> None:
    """``session.payment.exported`` für einen erfolgten Export: Referenz, Art und die gekennzeichneten Positionen."""
    if not export.reference:
        return
    objekt = CanonicalRef("Export", uuid.uuid5(EXPORT_NAMENSRAUM, f"{kontext.tenant.pk}:{export.reference}"))
    kennungen = [str(position.pk) for position in export.positions]
    _melden(
        kontext,
        EXPORTIERT,
        [
            (
                objekt,
                {"reference": export.reference, "kind": art, "allowances": kennungen[i : i + POSITIONEN_JE_EREIGNIS]},
            )
            for i in range(0, len(kennungen), POSITIONEN_JE_EREIGNIS)
        ],
    )


def _melden(kontext: Kontext, typ: str, ereignisse: Sequence[tuple[CanonicalRef, dict[str, Any]]]) -> None:
    """
    Ereignisse in der Transaktion des Befehls schreiben, mit dem Schalter der Session-Ereignisse.

    ``aus``: nichts. ``schatten``: eigener Sicherungspunkt, ein Fehler beim Schreiben lässt die Abrechnung bestehen und
    steht nur im Protokoll (Fehlerklasse, keine Inhalte). ``aktiv``: scheitert ein Ereignis, scheitert der Befehl.
    """
    modus = hub_events.mode(kontext.tenant)
    if not ereignisse or modus == hub_events.AUS:
        return
    mandant = tenant_ref(BEREICH, kontext.tenant.pk)

    def schreiben() -> None:
        for objekt, nutzlast in ereignisse:
            publish(
                typ,
                version=1,
                aggregate=objekt,
                tenant=mandant,
                visibility=PERSONENBEZOGEN,
                payload=nutzlast,
                actor_ref=kontext.command.actor_ref,
                correlation_id=kontext.command.correlation_id,
            )

    if modus == hub_events.AKTIV:
        schreiben()
        return
    try:
        with transaction.atomic():
            schreiben()
    except Exception as exc:  # noqa: BLE001 – Schattenbetrieb: die Abrechnung geht vor
        logger.warning("Session-Ereignis %s im Schattenbetrieb übersprungen (%s)", typ, type(exc).__name__)
