# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungsgeld-Abrechnung (Issue #38).

Abrechnungslauf, Genehmigung (Vier-Augen-Prinzip), Exporte und
Jahresübersicht:

- **Sätze**: je Gremium/Funktion (SessionAllowanceRate), Fallback ist das
  Standard-Sitzungsgeld des Gremiums (SessionOrganization.allowance_amount).
- **Abrechnungslauf**: erzeugt je anrechenbarer Anwesenheit (Status
  present/joined_late/left_early, keine Gäste) im Zeitraum genau eine
  Sitzungsgeld-Position (OneToOne auf die Anwesenheit — idempotent).
- **Vier-Augen-Prinzip**: Wer die Positionen erzeugt hat, darf sie nicht
  selbst genehmigen (je Mandant schaltbar, Standard: an – Issue #222).
- **Exporte**: generisches CSV fürs Finanzverfahren und SEPA-pain.001-XML
  (Überweisungs-Datei); Abrechnungsmitteilung als PDF je Empfänger. Der SEPA-Export
  (:func:`export_sepa`) läuft für Sitzungsgeld und Monatspauschalen gleich: in einer Transaktion,
  mit gesperrten Positionen, nur für genehmigte und noch nicht exportierte Positionen, mit einer
  Referenz aus dem gemeinsamen Zähler je Mandant und Jahr (Issue #428).
- **Bankdaten**: IBAN/BIC/Kontoinhaber werden ausschließlich über die
  verschlüsselten Person-Accessoren gelesen und nur in Export-Pfaden mit
  der Berechtigung ``manage_allowances`` verwendet.
"""

import copy
import io
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from xml.etree.ElementTree import Element, SubElement, tostring
from xml.sax.saxutils import escape  # noqa: F401  (Doku: Escaping via ElementTree)

from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from apps.common import csv_safety

logger = logging.getLogger(__name__)

# Anwesenheits-Status, die Sitzungsgeld auslösen (Issue #38):
# verspätetes Kommen / vorzeitiges Gehen gilt als Teilnahme
ELIGIBLE_STATUSES = ("present", "joined_late", "left_early")

# Funktionen ohne Sitzungsgeld
EXCLUDED_ROLES = ("guest",)

#: Offene Positionen: noch nicht ausgezahlt, also änderbar und stornierbar
OPEN_STATUSES = ("pending", "approved")

#: Vermerk an Positionen, die der Abrechnungslauf storniert, weil ihre Grundlage entfallen ist (Sitzung
#: abgesagt, Anwesenheit korrigiert). Nur solche Positionen leben wieder auf, wenn die Grundlage zurückkehrt;
#: von Hand stornierte bleiben storniert. Der Text ist zugleich das Erkennungsmerkmal (``notes=AUTO_CANCEL_NOTE``)
#: und muss deshalb unverändert bleiben – sonst leben bereits automatisch stornierte Positionen nicht mehr auf.
AUTO_CANCEL_NOTE = "Automatisch storniert: Sitzung abgesagt oder Anwesenheit nicht mehr anrechenbar."
MANUAL_CANCEL_NOTE = "Von Hand storniert."

#: Zulässige Jahre in Abrechnung und Berichten (Eingaben außerhalb gelten als ungültig)
YEAR_MIN = 2000
YEAR_MAX = 2100

#: Höchstbetrag eines Satzes: Beträge sind DecimalField(max_digits=8, decimal_places=2)
MAX_AMOUNT = Decimal("999999.99")


# =============================================================================
# Eingaben
# =============================================================================


def parse_amount(raw: Any, *, maximum: Decimal = MAX_AMOUNT) -> Decimal | None:
    """
    Geldbetrag aus einer Formulareingabe: „30“, „30,5“, „1.234,56“ oder „30.50“.

    Gültig sind endliche Beträge von 0 bis ``maximum`` mit höchstens zwei Nachkommastellen; alles andere
    (leer, Text, NaN, Infinity, Exponentenschreibweise außerhalb des Bereichs, „12,345“) ergibt ``None``.
    Nichts wird gerundet – was gespeichert wird, ist genau der eingegebene Betrag.
    """
    text = str(raw or "").strip().replace(" ", "")
    if "," in text:
        # Deutsche Schreibweise: Punkt als Tausendertrenner, Komma als Dezimaltrenner
        text = text.replace(".", "").replace(",", ".")
    try:
        amount = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    exponent = amount.as_tuple().exponent  # bei NaN/Infinity ein Kennbuchstabe statt einer Zahl
    if not isinstance(exponent, int) or exponent < -2:
        return None
    if not Decimal("0") <= amount <= maximum:
        return None
    return abs(amount).quantize(Decimal("0.01"))  # abs: „-0“ als 0,00 speichern


def parse_year(raw: Any) -> int | None:
    """Jahreszahl zwischen YEAR_MIN und YEAR_MAX, sonst ``None``."""
    try:
        year = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return year if YEAR_MIN <= year <= YEAR_MAX else None


def csv_amount(value: Decimal) -> str:
    """Betrag für CSV-Dateien deutscher Tabellenkalkulationen: zwei Nachkommastellen, Dezimalkomma."""
    return f"{value:.2f}".replace(".", ",")


_IBAN_RE = re.compile(r"^[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}$")
_BIC_RE = re.compile(r"^[A-Z]{6}[A-Z0-9]{2}([A-Z0-9]{3})?$")


def normalize_account_code(value: Any) -> str:
    """IBAN oder BIC ohne Leerraum und in Großbuchstaben."""
    return re.sub(r"\s+", "", str(value or "")).upper()


def iban_problem(value: Any) -> str:
    """
    Warum eine IBAN nicht stimmt – leer, wenn Format und Prüfziffer nach ISO 13616 (Modulo 97) passen.

    Der Grund unterscheidet Format (Länge, Zeichen) und Prüfziffer, damit Sachbearbeitende wissen, wonach
    sie suchen müssen; er passt hinter „Die IBAN ist ungültig: “.
    """
    iban = normalize_account_code(value)
    if not _IBAN_RE.match(iban):
        return "falsches Format (in Deutschland 22 Zeichen: DE, zwei Prüfziffern und 18 Ziffern)"
    rearranged = iban[4:] + iban[:4]
    digits = "".join(str(int(char, 36)) for char in rearranged)
    if int(digits) % 97 != 1:
        return "die Prüfziffer stimmt nicht – bitte auf Tipp- und Zahlendreher prüfen"
    return ""


def valid_iban(value: str) -> bool:
    """IBAN-Format und Prüfziffer nach ISO 13616 (Modulo 97)."""
    return not iban_problem(value)


def valid_bic(value: str) -> bool:
    """BIC nach ISO 9362: vier Buchstaben Institut, zwei Buchstaben Land, zwei Zeichen Ort, optional Filiale."""
    return bool(_BIC_RE.match(normalize_account_code(value)))


# =============================================================================
# Sätze
# =============================================================================


def rate_for(organization, role, rates_map=None) -> Decimal:
    """
    Entschädigungssatz für eine Funktion im Gremium.

    Vorrang: Satz je Funktion (SessionAllowanceRate), sonst das
    Standard-Sitzungsgeld des Gremiums.
    """
    if rates_map is None:
        rates_map = {(r.organization_id, r.role): r.amount for r in organization.allowance_rates.all()}
    specific = rates_map.get((organization.pk, role))
    if specific is not None:
        return specific
    return organization.allowance_amount or Decimal("0.00")


# =============================================================================
# Abrechnungslauf
# =============================================================================


def basis_q(prefix: str = "attendance__") -> Q:
    """
    Grundlage einer Sitzungsgeld-Position: anrechenbare Anwesenheit in einer nicht abgesagten Sitzung.

    Dieselbe Regel gilt beim Erzeugen, beim Genehmigen und vor dem SEPA-Export – eine spätere Korrektur
    (Sitzung abgesagt, Anwesenheit auf „abwesend“ oder Gastrolle) wirkt so auf vorhandene Positionen zurück.
    """
    return Q(**{f"{prefix}meeting__cancelled": False, f"{prefix}status__in": ELIGIBLE_STATUSES}) & ~Q(
        **{f"{prefix}role__in": EXCLUDED_ROLES}
    )


def has_basis(allowance: Any) -> bool:
    """Hat die Position (noch) eine Grundlage? Gleiche Regel wie :func:`basis_q`, ohne Datenbankabfrage."""
    attendance = allowance.attendance
    return (
        not attendance.meeting.cancelled
        and attendance.status in ELIGIBLE_STATUSES
        and attendance.role not in EXCLUDED_ROLES
    )


def period_allowances(tenant: Any, period_start: date, period_end: date, organization: Any = None) -> QuerySet[Any]:
    """Sitzungsgeld-Positionen des Mandanten für Sitzungen im Zeitraum (optional eines Gremiums)."""
    from apps.session.models import SessionAllowance

    qs = SessionAllowance.objects.filter(
        attendance__meeting__tenant=tenant,
        attendance__meeting__start__date__gte=period_start,
        attendance__meeting__start__date__lte=period_end,
    )
    if organization is not None:
        qs = qs.filter(attendance__meeting__organization=organization)
    return qs


def listed_allowances(
    tenant: Any,
    period_start: date,
    period_end: date,
    permissions: Any,
    *,
    organization_id: Any = None,
    status: str = "",
) -> QuerySet[Any]:
    """
    Positionen, wie Übersicht, CSV-Datei und Abrechnung sie zeigen: Zeitraum, optional Gremium und Status.

    Sortiert nach Person und Sitzung, mit Person, Gremium und Beteiligten, dazu der Name der Sitzung als
    ``meeting_label``: Die Abrechnung braucht Person, Gremium, Datum und Betrag jeder Position, den Namen einer
    nichtöffentlichen Sitzung aber nur mit dem Sichtrecht dafür (:func:`meeting_label_expression`).
    """
    qs = (
        period_allowances(tenant, period_start, period_end)
        .select_related(
            "attendance__person",
            "attendance__meeting__organization",
            "created_by__user",
            "approved_by__user",
        )
        .order_by("attendance__meeting__start", "pk")  # Namen verschlüsselt (#1695)
        .annotate(meeting_label=meeting_label_expression(permissions))
    )
    if organization_id is not None:
        qs = qs.filter(attendance__meeting__organization_id=organization_id)
    if status:
        qs = qs.filter(status=status)
    return qs


def csv_export_allowances(
    tenant: Any,
    period_start: date,
    period_end: date,
    permissions: Any,
    *,
    organization_id: Any = None,
    status: str = "",
) -> list[Any]:
    """
    Positionen der CSV-Datei fürs Finanzverfahren (Lesefunktion; der Befehl ``session.allowance.export_csv``
    protokolliert den Abruf, die View liefert die Datei).

    Stornierte Positionen nur auf ausdrücklichen Filter. Offene Positionen ohne Grundlage (Sitzung abgesagt,
    Anwesenheit korrigiert) fehlen: Wer über das Finanzverfahren statt per SEPA auszahlt, überwiese sie sonst.
    Gleiche Regel wie Lauf, Genehmigung und SEPA-Export; storniert wird hier nicht, das erledigt der nächste Lauf
    bzw. die Genehmigung.
    """
    selection = listed_allowances(
        tenant, period_start, period_end, permissions, organization_id=organization_id, status=status
    )
    if not status:
        selection = selection.exclude(status="cancelled")
    return [allowance for allowance in selection if allowance.status not in OPEN_STATUSES or has_basis(allowance)]


#: Bezeichnung einer nichtöffentlichen Sitzung in der Abrechnung für Konten ohne das Sichtrecht dafür
NON_PUBLIC_MEETING_LABEL = "Nichtöffentliche Sitzung"


def meeting_label_expression(permissions: Any, prefix: str = "attendance__meeting__") -> Any:
    """
    Ausdruck für den Sitzungsnamen einer Position (Annotation ``meeting_label``).

    Ausnahme von der Sichtbarkeitsregel für Sitzungen (``visibility.meeting_q``): Die Abrechnung zeigt auch
    Positionen nichtöffentlicher Sitzungen, sonst wäre sie unvollständig. Ohne ``view_non_public_meetings`` steht
    statt des Namens eine neutrale Bezeichnung; Gremium, Datum, Funktion und Betrag bleiben.
    """
    from django.db.models import Case, CharField, F, Value, When

    from apps.session.visibility import NON_PUBLIC_MEETINGS

    name = F(f"{prefix}name")
    if NON_PUBLIC_MEETINGS in permissions:
        return name
    return Case(
        When(**{f"{prefix}is_public": False}, then=Value(NON_PUBLIC_MEETING_LABEL)),
        default=name,
        output_field=CharField(),
    )


def meeting_label(allowance: Any) -> str:
    """Sitzungsname einer Position: die Annotation der Abrechnungsansichten, sonst der Name der Sitzung."""
    label = getattr(allowance, "meeting_label", None)
    return str(label if label is not None else allowance.attendance.meeting.name)


#: Meldung, wenn eine Anwesenheitszeile wegen ihres Sitzungsgelds bestehen bleibt
ATTENDANCE_HAS_ALLOWANCE = (
    "Für diese Anwesenheit ist Sitzungsgeld genehmigt, exportiert oder ausgezahlt. Die Zeile bleibt bestehen; "
    "die Position lässt sich nur in der Abrechnung stornieren."
)


def _removal_block(allowance: Any) -> str:
    """
    Grund, aus dem eine Anwesenheitszeile mit dieser Position nicht entfernt werden darf (leer: sie darf).

    Das Sitzungsgeld hängt an der Anwesenheit und verschwände mit ihr. Genehmigte, exportierte oder ausgezahlte
    Positionen sind geprüft bzw. überwiesen: Sie bleiben, auch wenn die Niederschrift noch offen ist, und lassen
    sich nur in der Abrechnung (``manage_allowances``) stornieren. Ausstehende und stornierte Positionen entfallen
    mit der Zeile, wie sie auch der nächste Abrechnungslauf mangels Grundlage stornieren würde.
    """
    if allowance is None:
        return ""
    if allowance.status in ("approved", "paid") or allowance.export_reference:
        return ATTENDANCE_HAS_ALLOWANCE
    return ""


def remove_attendance(attendance: Any) -> str:
    """
    Anwesenheitszeile entfernen, wenn kein geprüftes Sitzungsgeld daran hängt; sonst der Grund (leer: entfernt).

    Prüfung und Löschen laufen in einer Transaktion unter Zeilensperren: Die Sperre der Anwesenheit hält auch eine
    Position auf, die gerade erst entsteht; die Sperre der Position wartet eine laufende Genehmigung oder einen
    laufenden Export ab und liest danach deren Ergebnis. So verschwindet keine Position, die zwischen Prüfung und
    Löschen genehmigt oder exportiert wurde.
    """
    from apps.session.models import SessionAllowance, SessionAttendance

    with transaction.atomic():
        locked = SessionAttendance.objects.select_for_update().filter(pk=attendance.pk).first()
        if locked is None:
            return ""
        reason = _removal_block(SessionAllowance.objects.select_for_update().filter(attendance=locked).first())
        if reason:
            return reason
        locked.delete()
    return ""


def _stored_state(allowance: Any) -> dict[str, Any] | None:
    """
    Gespeicherter Stand einer Position (Sitzungsgeld oder Monatspauschale) unter Zeilensperre; ``None``: gelöscht.

    Genehmigung und Stornierung prüfen den Status an diesem Stand, nicht am übergebenen Objekt: Das stammt vom
    Beginn der Anfrage und kann überholt sein (inzwischen storniert, genehmigt oder exportiert). Die Sperre gilt
    bis zum Ende der umgebenden Transaktion – ein gleichzeitiger Export wartet oder ist schon festgeschrieben.
    """
    state: dict[str, Any] | None = (
        type(allowance)
        .objects.select_for_update()
        .filter(pk=allowance.pk)
        .values("status", "export_reference", "created_by_id")
        .first()
    )
    return state


def cancel_allowances(allowances: Iterable[Any], *, note: str) -> int:
    """
    Offene, noch nicht exportierte Positionen stornieren (Sitzungsgeld oder Monatspauschalen).

    Ausgezahlte oder bereits exportierte Positionen bleiben unverändert – sie sind überwiesen bzw. stehen in
    einer Überweisungsdatei; maßgeblich ist der gespeicherte Stand (:func:`_stored_state`). Das Protokoll vermerkt
    jede Stornierung über das Audit-Signal („Entschädigung storniert“). ``note`` landet bei
    Sitzungsgeld-Positionen im Notizfeld.
    """
    count = 0
    for allowance in allowances:
        # Je Position eine eigene Transaktion: Die Sperren bleiben kurz
        with transaction.atomic():
            state = _stored_state(allowance)
            if state is None or state["status"] not in OPEN_STATUSES or state["export_reference"]:
                continue
            allowance.status = "cancelled"
            update_fields = ["status", "updated_at"]
            if hasattr(allowance, "notes"):
                allowance.notes = note
                update_fields.append("notes")
            allowance.save(update_fields=update_fields)
            count += 1
    return count


def cancel_obsolete_allowances(tenant: Any, period_start: date, period_end: date, organization: Any = None) -> int:
    """Offene Positionen im Zeitraum stornieren, deren Grundlage entfallen ist (Absage, Anwesenheit korrigiert)."""
    obsolete = (
        period_allowances(tenant, period_start, period_end, organization)
        .filter(status__in=OPEN_STATUSES, export_reference="")
        .exclude(basis_q())
    )
    return cancel_allowances(obsolete, note=AUTO_CANCEL_NOTE)


#: Positionen je Schreibzugriff, wenn der Abrechnungslauf gesammelt speichert (Issue #715)
BULK_BATCH_SIZE = 500

#: Felder, die eine wieder aufgenommene Position neu festsetzt
REVIVED_FIELDS = ("amount", "currency", "status", "created_by", "approved_by", "approved_at", "notes", "updated_at")


def generate_allowances(tenant, period_start, period_end, *, organization=None, created_by=None) -> dict:
    """
    Abrechnungslauf: Sitzungsgeld-Positionen aus Anwesenheiten erzeugen und vorhandene abgleichen.

    Idempotent — Anwesenheiten mit vorhandener Position werden übersprungen
    (OneToOne). Abgesagte Sitzungen zählen nicht. Offene Positionen, deren Grundlage inzwischen entfallen
    ist, storniert der Lauf (``cancelled``); kehrt die Grundlage zurück, lebt eine so stornierte Position
    als „ausstehend“ wieder auf (``reactivated``) und muss erneut genehmigt werden.

    Neue und wieder aufgenommene Positionen speichert der Lauf gesammelt (Issue #715): ein Schreibzugriff je
    Stapel statt je Position und ein Anhängen an die Hash-Kette des Mandantenprotokolls für alle Einträge. Jede
    Position behält ihren eigenen Eintrag („Entschädigung festgesetzt“ bzw. die Änderung bei der Wiederaufnahme),
    in derselben Reihenfolge und mit demselben Inhalt wie beim Speichern einzeln; Positionen und Einträge
    entstehen in einer Transaktion. Scheitert sie, bleibt keine neue oder geänderte Position zurück und die
    Kette ist unverändert.

    Die Stornierungen laufen vorab und außerhalb dieser Transaktion einzeln (:func:`cancel_obsolete_allowances`,
    je Position ein eigener Eintrag mit kurzer Sperre des Kettenkopfs); sie bleiben auch bestehen, wenn das
    gesammelte Speichern danach scheitert. Aus dem Befehl ``session.allowance.generate`` (``apps.session.befehle``)
    liegt beides in der Transaktion des Befehls: Scheitert der Lauf, bleibt auch keine Stornierung zurück.

    Sperrreihenfolge in der Transaktion: erst die Datensätze (neue Positionen, Fremdschlüssel auf die
    Anwesenheiten, wieder aufgenommene Positionen), dann der Kettenkopf, der bis zum Commit gesperrt bleibt.
    Eine gleichzeitige Löschkaskade (etwa eine gelöschte Sitzung), die erst den Kettenkopf sperrt und dann
    dieselben Anwesenheiten oder Positionen löscht, kann sich mit dem Lauf verklemmen. PostgreSQL erkennt die
    Verklemmung und bricht eine der beiden Transaktionen ab; trifft es den Lauf, schlägt er ohne Teilergebnis
    fehl und lässt sich wiederholen.

    Returns:
        dict: created, reactivated, cancelled, skipped_existing, skipped_zero, total (Decimal)
    """
    from apps.session import audit
    from apps.session.models import SessionAllowance, SessionAllowanceRate, SessionAttendance

    stats = {
        "created": 0,
        "reactivated": 0,
        "cancelled": cancel_obsolete_allowances(tenant, period_start, period_end, organization),
        "skipped_existing": 0,
        "skipped_zero": 0,
        "total": Decimal("0.00"),
    }

    attendances = (
        SessionAttendance.objects.filter(
            meeting__tenant=tenant,
            meeting__start__date__gte=period_start,
            meeting__start__date__lte=period_end,
        )
        .filter(basis_q(prefix=""))
        .select_related("meeting__organization", "person")
    )
    if organization is not None:
        attendances = attendances.filter(meeting__organization=organization)

    rates_map = {
        (r.organization_id, r.role): r.amount for r in SessionAllowanceRate.objects.filter(organization__tenant=tenant)
    }

    existing = SessionAllowance.objects.filter(attendance__meeting__tenant=tenant)
    existing_ids = set(existing.values_list("attendance_id", flat=True))
    revivable = {
        allowance.attendance_id: allowance
        for allowance in existing.filter(status="cancelled", export_reference="")
        # Die Notiz ist verschlüsselt (#1695): Vergleich nach dem Laden
        if allowance.notes == AUTO_CANCEL_NOTE
    }

    new: list[Any] = []
    revived_list: list[Any] = []
    entries: list[Any] = []  # Protokolleinträge in der Reihenfolge der Positionen
    now = timezone.now()
    for attendance in attendances:
        if attendance.pk in existing_ids and attendance.pk not in revivable:
            stats["skipped_existing"] += 1
            continue
        org = attendance.meeting.organization
        amount = rate_for(org, attendance.role, rates_map)
        if amount <= 0:
            stats["skipped_zero"] += 1
            continue
        revived = revivable.get(attendance.pk)
        if revived is not None:
            # Grundlage wieder da: neu festsetzen, die Genehmigung gilt nicht mehr (Vier-Augen-Prinzip)
            before = copy.copy(revived)  # gespeicherter Stand für die Änderung im Protokoll
            revived.attendance = attendance  # dieselbe Anwesenheit, mit Person – ohne Abfrage für den Eintrag
            revived.amount = amount
            revived.currency = org.allowance_currency or "EUR"
            revived.status = "pending"
            revived.created_by = created_by
            revived.approved_by = None
            revived.approved_at = None
            revived.notes = ""
            revived.updated_at = now  # bulk_update setzt auto_now nicht selbst
            revived_list.append(revived)
            entries.append(audit.changed_event(before, revived, tenant=tenant))
            stats["reactivated"] += 1
        else:
            allowance = SessionAllowance(
                attendance=attendance,
                amount=amount,
                currency=org.allowance_currency or "EUR",
                status="pending",
                created_by=created_by,
            )
            new.append(allowance)
            entries.append(audit.created_event(allowance, tenant=tenant))
            stats["created"] += 1
        stats["total"] += amount

    if new or revived_list:
        with transaction.atomic():
            SessionAllowance.objects.bulk_create(new, batch_size=BULK_BATCH_SIZE)
            SessionAllowance.objects.bulk_update(revived_list, REVIVED_FIELDS, batch_size=BULK_BATCH_SIZE)
            audit.log_events(entries)

    return stats


# =============================================================================
# Genehmigung (Vier-Augen-Prinzip)
# =============================================================================


def approve_allowances(allowances, approver, *, four_eyes: bool = True, approved: list[Any] | None = None) -> dict:
    """
    Positionen genehmigen — Vier-Augen-Prinzip (Issue #38).

    Positionen, die der/die Genehmigende selbst erzeugt hat, werden
    NICHT genehmigt (blocked_four_eyes). ``four_eyes=False`` nur, wenn der
    Mandant das Vier-Augen-Prinzip für Sitzungsgeld abgeschaltet hat (Issue #222).
    Positionen, deren Grundlage entfallen ist, storniert die Genehmigungs-View vorher mit
    :func:`cancel_obsolete_allowances` – sie kommen hier nicht mehr als „ausstehend“ an. ``approved`` sammelt auf
    Wunsch die genehmigten Positionen (für die Ereignisse des Befehls).

    Returns:
        dict: approved, blocked_four_eyes
    """
    return _approve_all(allowances, approver, four_eyes=four_eyes, approved=approved)


def _approve_all(allowances: Iterable[Any], approver: Any, *, four_eyes: bool, approved: list[Any] | None) -> dict:
    """Positionen nacheinander genehmigen (:func:`_approve`); zählt die Ausgänge, sammelt die genehmigten."""
    stats = {"approved": 0, "blocked_four_eyes": 0}
    now = timezone.now()
    for allowance in allowances:
        outcome = _approve(allowance, approver, now, four_eyes=four_eyes)
        if outcome:
            stats[outcome] += 1
        if outcome == "approved" and approved is not None:
            approved.append(allowance)
    return stats


def _approve(allowance: Any, approver: Any, now: datetime, *, four_eyes: bool) -> str:
    """
    Eine Position (Sitzungsgeld oder Monatspauschale) genehmigen: ``approved``, ``blocked_four_eyes`` oder leer.

    Geprüft wird der gespeicherte Stand unter Zeilensperre (:func:`_stored_state`): Nur ausstehende Positionen
    werden genehmigt – eine inzwischen stornierte bleibt storniert, eine ausgezahlte ausgezahlt. Auch die Person,
    die die Position festgesetzt hat, kommt von dort (nach einer Kontoänderung ist das die ändernde Person,
    :func:`reset_approvals_after_account_change`).
    """
    with transaction.atomic():
        state = _stored_state(allowance)
        if state is None or state["status"] != "pending" or state["export_reference"]:
            return ""
        if four_eyes and state["created_by_id"] is not None and state["created_by_id"] == approver.pk:
            return "blocked_four_eyes"
        # Das Audit-Signal vergleicht das ganze Objekt mit dem gespeicherten Stand: Nach einer Kontoänderung
        # zwischen Laden und Genehmigen trüge es sonst die überholte festsetzende Person als Änderung ein
        allowance.created_by_id = state["created_by_id"]
        allowance.status = "approved"
        allowance.approved_by = approver
        allowance.approved_at = now
        allowance.save(update_fields=["status", "approved_by", "approved_at", "updated_at"])
    return "approved"


# =============================================================================
# Empfängerkonto
# =============================================================================


def bank_account(person: Any) -> tuple[str, str, str]:
    """Empfängerkonto einer Person in vergleichbarer Form: Kontoinhaber, IBAN und BIC (ohne Leerraum, groß)."""
    return (
        (person.get_bank_account_holder_decrypted() or "").strip(),
        normalize_account_code(person.get_bank_iban_decrypted()),
        normalize_account_code(person.get_bank_bic_decrypted()),
    )


def reset_approvals_after_account_change(person: Any, changed_by: Any = None) -> int:
    """
    Genehmigungen offener Auszahlungen an diese Person verfallen lassen, weil sich ihr Empfängerkonto geändert hat.

    Die Exporte lesen das Konto erst beim Abruf aus der Person. Eine Genehmigung im Vier-Augen-Prinzip gilt aber
    der Auszahlung, wie sie bei der Genehmigung vorlag – auch dem Konto. Genehmigte, noch nicht exportierte
    Sitzungsgeld-Positionen und Monatspauschalen und genehmigte, noch nicht ausgezahlte Endgeräte-Zuschüsse gehen
    deshalb zurück auf „ausstehend“ und brauchen eine neue Genehmigung. ``changed_by`` gilt danach als die Person,
    die die Auszahlung festgesetzt hat: Wer das Konto geändert hat, genehmigt sie nicht selbst (wie beim
    Wiederaufleben einer Position im Abrechnungslauf). Ausstehende, stornierte, exportierte und ausgezahlte
    Positionen bleiben unverändert.

    In der Transaktion aufrufen, die auch das Konto speichert, und zwar danach: Ein gleichzeitiger Export hält die
    Positionen gesperrt und sieht bis zu seinem Abschluss nur das bisherige Konto.

    Returns:
        Anzahl der zurückgesetzten Positionen und Zuschüsse
    """
    from apps.session import audit
    from apps.session.models import SessionAllowance, SessionDeviceGrant, SessionMonthlyAllowance

    querysets: tuple[QuerySet[Any], ...] = (
        SessionAllowance.objects.filter(attendance__person=person, status="approved", export_reference=""),
        SessionMonthlyAllowance.objects.filter(person=person, status="approved", export_reference=""),
        SessionDeviceGrant.objects.filter(person=person, status="approved"),
    )
    update_fields = ["status", "approved_by", "approved_at", "updated_at"]
    if changed_by is not None:
        update_fields.append("created_by")
    count = 0
    with transaction.atomic():
        for queryset in querysets:
            for position in queryset.select_for_update(of=("self",)):
                is_grant = isinstance(position, SessionDeviceGrant)
                # Wer den Zuschuss bisher erfasst hatte, steht nach dem Wechsel nur noch im Audit-Eintrag unten
                recorded_by = position.created_by if is_grant and changed_by is not None else None
                position.status = "pending"
                position.approved_by = None
                position.approved_at = None
                if changed_by is not None:
                    position.created_by = changed_by
                position.save(update_fields=update_fields)
                if is_grant:
                    # Zuschüsse laufen nicht über das Audit-Signal (die View protokolliert jeden Schritt selbst)
                    changes: dict[str, Any] = {
                        "person": person.display_name,
                        "status": position.get_status_display(),
                        "grund": "Empfängerkonto geändert",
                    }
                    if changed_by is not None:
                        changes["erfasst_von_bisher"] = recorded_by.user.email if recorded_by is not None else None
                    audit.log_event("update", position, tenant=position.tenant, user=changed_by, changes=changes)
                count += 1
    return count


# =============================================================================
# Exporte
# =============================================================================


#: Arten des SEPA-Exports (Verwendungszweck und Kennzeichnung der Positionen)
KIND_SESSION = "sitzungsgeld"
KIND_MONTHLY = "pauschale"


def _max_used_reference(tenant: Any, prefix: str) -> int:
    """Höchste bereits vergebene Nummer mit diesem Präfix – Sitzungsgeld und Pauschalen zusammen."""
    from apps.session.models import SessionAllowance, SessionMonthlyAllowance

    refs = set(
        SessionAllowance.objects.filter(
            attendance__meeting__tenant=tenant, export_reference__startswith=prefix
        ).values_list("export_reference", flat=True)
    )
    refs.update(
        SessionMonthlyAllowance.objects.filter(tenant=tenant, export_reference__startswith=prefix).values_list(
            "export_reference", flat=True
        )
    )
    max_num = 0
    for ref in refs:
        try:
            max_num = max(max_num, int(ref.rsplit("-", 1)[-1]))
        except (TypeError, ValueError):
            continue
    return max_num


def next_export_reference(tenant: Any) -> str:
    """
    Nächste fortlaufende Export-Referenz, z. B. SG-2026-0003 (Issue #428).

    Ein Zähler je Mandant und Jahr für Sitzungsgeld und Monatspauschalen. Die Zählerzeile bleibt
    bis zum Ende der umgebenden Transaktion gesperrt; bricht der Export ab, ist auch die Nummer
    nicht verbraucht. Der Zähler setzt mindestens auf der höchsten bereits vergebenen Nummer auf –
    so entstehen auch nach Exporten aus älteren Ständen keine Doppelungen.
    """
    from apps.session.models import SessionExportCounter

    year = timezone.localdate().year
    prefix = f"SG-{year}-"
    with transaction.atomic():
        counter, _ = SessionExportCounter.objects.select_for_update().get_or_create(tenant=tenant, year=year)
        counter.value = max(counter.value, _max_used_reference(tenant, prefix)) + 1
        counter.save(update_fields=["value", "updated_at"])
    return f"{prefix}{counter.value:04d}"


def build_export_csv(allowances) -> str:
    """
    Generisches CSV fürs Finanzverfahren (Semikolon, CRLF, UTF-8).

    Enthält Bankdaten (über die verschlüsselten Accessoren) — der Aufruf
    ist auf die Berechtigung manage_allowances beschränkt.
    """
    buffer = io.StringIO()
    writer = csv_safety.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow(
        [
            "Name",
            "Gremium",
            "Sitzung",
            "Datum",
            "Funktion",
            "Betrag",
            "Waehrung",
            "Status",
            "Kontoinhaber",
            "IBAN",
            "BIC",
            "Export-Referenz",
        ]
    )
    for allowance in allowances:
        attendance = allowance.attendance
        person = attendance.person
        writer.writerow(
            [
                person.display_name,
                attendance.meeting.organization.name,
                meeting_label(allowance),
                timezone.localtime(attendance.meeting.start).strftime("%d.%m.%Y"),
                attendance.get_role_display(),
                csv_amount(allowance.amount),
                allowance.currency,
                allowance.get_status_display(),
                person.get_bank_account_holder_decrypted() or "",
                person.get_bank_iban_decrypted() or "",
                person.get_bank_bic_decrypted() or "",
                allowance.export_reference,
            ]
        )
    return buffer.getvalue()


def _sepa_text(value: str, max_length: int = 70) -> str:
    """SEPA-erlaubter Zeichensatz (EPC-Empfehlung), gekürzt."""
    value = value or ""
    replacements = {"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss"}
    for src, dst in replacements.items():
        value = value.replace(src, dst)
    value = re.sub(r"[^A-Za-z0-9/\-?:().,'+ ]", " ", value)
    return value.strip()[:max_length] or "-"


def _person_of(allowance: Any) -> Any:
    """Empfänger einer Position: Sitzungsgeld hängt an der Anwesenheit, Pauschalen an der Person."""
    return getattr(allowance, "person", None) or allowance.attendance.person


def _iban_of(person: Any) -> str:
    """IBAN ohne Leerraum – leer heißt: nicht überweisbar (gleiche Regel für XML und Kennzeichnung)."""
    return re.sub(r"\s+", "", person.get_bank_iban_decrypted() or "")


def _purpose(kind: str, entry: dict[str, Any], reference: str) -> str:
    """Verwendungszweck je Art des Exports (Issue #428)."""
    if kind == KIND_MONTHLY:
        months = ", ".join(f"{period:%m/%Y}" for period in sorted(entry["periods"]))
        return f"Monatspauschale {months} {reference}".strip()
    return f"Sitzungsgeld {entry['count']} Sitzung(en) {reference}".strip()


def build_sepa_xml(
    tenant: Any,
    allowances: Iterable[Any],
    *,
    debtor_name: str,
    debtor_iban: str,
    debtor_bic: str = "",
    reference: str = "",
    execution_date: date | None = None,
    kind: str = KIND_SESSION,
) -> tuple[bytes, int, Decimal, list[str]]:
    """
    SEPA-pain.001.001.03-Überweisungsdatei (Issue #38).

    Je Person eine Sammel-Transaktion (Summe ihrer Positionen). Personen
    ohne hinterlegte IBAN werden übersprungen und namentlich zurückgemeldet.
    ``kind`` bestimmt den Verwendungszweck (Sitzungsgeld oder Monatspauschale).

    Returns:
        Tuple (xml_bytes, transaction_count, total (Decimal), skipped_names)
    """
    execution_date = execution_date or timezone.localdate()

    # Je Person summieren (Bankdaten über die verschlüsselten Accessoren)
    per_person: dict[Any, dict[str, Any]] = {}
    for allowance in allowances:
        person = _person_of(allowance)
        entry = per_person.setdefault(
            person.pk, {"person": person, "amount": Decimal("0.00"), "count": 0, "periods": set()}
        )
        entry["amount"] += allowance.amount
        entry["count"] += 1
        if getattr(allowance, "period", None) is not None:
            entry["periods"].add(allowance.period)

    transactions: list[dict[str, Any]] = []
    skipped: list[str] = []
    for entry in per_person.values():
        person = entry["person"]
        iban = _iban_of(person)
        if not iban:
            skipped.append(person.display_name)
            continue
        transactions.append(
            {
                "name": person.get_bank_account_holder_decrypted() or person.display_name,
                "iban": iban.upper(),
                "bic": re.sub(r"\s+", "", person.get_bank_bic_decrypted() or "").upper(),
                "amount": entry["amount"],
                "purpose": _purpose(kind, entry, reference),
            }
        )

    total = sum((t["amount"] for t in transactions), Decimal("0.00"))
    now = timezone.localtime()
    msg_id = _sepa_text(reference or f"SG-{now:%Y%m%d%H%M%S}", 35)

    ns = "urn:iso:std:iso:20022:tech:xsd:pain.001.001.03"
    root = Element("Document", {"xmlns": ns})
    cstmr = SubElement(root, "CstmrCdtTrfInitn")

    # Group Header
    grp = SubElement(cstmr, "GrpHdr")
    SubElement(grp, "MsgId").text = msg_id
    SubElement(grp, "CreDtTm").text = now.strftime("%Y-%m-%dT%H:%M:%S")
    SubElement(grp, "NbOfTxs").text = str(len(transactions))
    SubElement(grp, "CtrlSum").text = f"{total:.2f}"
    initg = SubElement(grp, "InitgPty")
    SubElement(initg, "Nm").text = _sepa_text(debtor_name or tenant.name)

    # Payment Info
    pmt = SubElement(cstmr, "PmtInf")
    SubElement(pmt, "PmtInfId").text = msg_id
    SubElement(pmt, "PmtMtd").text = "TRF"
    SubElement(pmt, "NbOfTxs").text = str(len(transactions))
    SubElement(pmt, "CtrlSum").text = f"{total:.2f}"
    pmt_tp = SubElement(pmt, "PmtTpInf")
    svc_lvl = SubElement(pmt_tp, "SvcLvl")
    SubElement(svc_lvl, "Cd").text = "SEPA"
    SubElement(pmt, "ReqdExctnDt").text = execution_date.isoformat()
    dbtr = SubElement(pmt, "Dbtr")
    SubElement(dbtr, "Nm").text = _sepa_text(debtor_name or tenant.name)
    dbtr_acct = SubElement(pmt, "DbtrAcct")
    dbtr_acct_id = SubElement(dbtr_acct, "Id")
    SubElement(dbtr_acct_id, "IBAN").text = re.sub(r"\s+", "", debtor_iban or "").upper()
    dbtr_agt = SubElement(pmt, "DbtrAgt")
    fin_inst = SubElement(dbtr_agt, "FinInstnId")
    if debtor_bic:
        SubElement(fin_inst, "BIC").text = re.sub(r"\s+", "", debtor_bic).upper()
    else:
        othr = SubElement(fin_inst, "Othr")
        SubElement(othr, "Id").text = "NOTPROVIDED"
    SubElement(pmt, "ChrgBr").text = "SLEV"

    for index, txn in enumerate(transactions, start=1):
        cdt = SubElement(pmt, "CdtTrfTxInf")
        pmt_id = SubElement(cdt, "PmtId")
        SubElement(pmt_id, "EndToEndId").text = _sepa_text(f"{msg_id}-{index:04d}", 35)
        amt = SubElement(cdt, "Amt")
        instd = SubElement(amt, "InstdAmt", {"Ccy": "EUR"})
        instd.text = f"{txn['amount']:.2f}"
        if txn["bic"]:
            cdtr_agt = SubElement(cdt, "CdtrAgt")
            cdtr_fin = SubElement(cdtr_agt, "FinInstnId")
            SubElement(cdtr_fin, "BIC").text = txn["bic"]
        cdtr = SubElement(cdt, "Cdtr")
        SubElement(cdtr, "Nm").text = _sepa_text(txn["name"])
        cdtr_acct = SubElement(cdt, "CdtrAcct")
        cdtr_acct_id = SubElement(cdtr_acct, "Id")
        SubElement(cdtr_acct_id, "IBAN").text = txn["iban"]
        rmt = SubElement(cdt, "RmtInf")
        SubElement(rmt, "Ustrd").text = _sepa_text(txn["purpose"], 140)

    xml_bytes = b'<?xml version="1.0" encoding="UTF-8"?>\n' + tostring(root, encoding="unicode").encode("utf-8")
    return xml_bytes, len(transactions), total, skipped


def mark_exported(allowances, reference, *, mark_paid=True) -> int:
    """Positionen als exportiert (und ausgezahlt) markieren."""
    now = timezone.now()
    count = 0
    for allowance in allowances:
        allowance.export_reference = reference
        allowance.export_date = now
        update_fields = ["export_reference", "export_date", "updated_at"]
        if mark_paid and allowance.status == "approved":
            allowance.status = "paid"
            allowance.paid_at = now
            update_fields += ["status", "paid_at"]
        allowance.save(update_fields=update_fields)
        count += 1
    return count


@dataclass
class SepaExport:
    """Ergebnis von :func:`export_sepa`."""

    #: Export-Referenz; leer, wenn nichts exportiert wurde
    reference: str = ""
    xml: bytes = b""
    transaction_count: int = 0
    total: Decimal = Decimal("0.00")
    #: Personen ohne IBAN (ihre Positionen bleiben genehmigt und offen)
    skipped: list[str] = field(default_factory=list)
    #: als exportiert gekennzeichnete Positionen
    exported: int = 0
    #: Kennungen der Personen ohne IBAN, in derselben Reihenfolge wie ``skipped``
    skipped_persons: list[Any] = field(default_factory=list)
    #: die als exportiert gekennzeichneten Positionen selbst
    positions: list[Any] = field(default_factory=list)


def export_sepa(
    tenant: Any,
    allowances: QuerySet[Any],
    *,
    kind: str,
    debtor_name: str,
    debtor_iban: str,
    debtor_bic: str = "",
) -> SepaExport:
    """
    SEPA-Export in einem Zug für Sitzungsgeld oder Monatspauschalen (Issue #428).

    ``allowances`` ist das QuerySet der Auswahl (Zeitraum, Gremium bzw. Monat). In einer
    Transaktion werden die Positionen gesperrt und nur die genehmigten, noch nicht exportierten
    übernommen; Referenz, Datei und Kennzeichnung entstehen unter dieser Sperre. Ein zweiter,
    gleichzeitiger Export derselben Auswahl wartet und findet danach nichts mehr – keine Position
    wird zweimal ausgegeben. Beträge und Summen berechnet :func:`build_sepa_xml` unverändert.

    Ohne überweisbare Position (niemand mit IBAN) wird nichts gekennzeichnet und keine Referenz
    verbraucht; ``skipped`` nennt dann die Personen.
    """
    with transaction.atomic():
        positions = list(allowances.select_for_update(of=("self",)).filter(status="approved", export_reference=""))
        if not positions:
            return SepaExport()
        exportable = [a for a in positions if _iban_of(_person_of(a))]
        # Personen ohne IBAN in der Reihenfolge ihrer ersten Position, wie build_sepa_xml sie überspringt
        without_iban = {_person_of(a).pk: _person_of(a).display_name for a in positions if not _iban_of(_person_of(a))}
        if not exportable:
            return SepaExport(skipped=list(without_iban.values()), skipped_persons=list(without_iban))

        reference = next_export_reference(tenant)
        xml_bytes, txn_count, total, skipped = build_sepa_xml(
            tenant,
            positions,
            debtor_name=debtor_name,
            debtor_iban=debtor_iban,
            debtor_bic=debtor_bic,
            reference=reference,
            kind=kind,
        )
        mark = mark_monthly_exported if kind == KIND_MONTHLY else mark_exported
        exported = mark(exportable, reference, mark_paid=True)
    return SepaExport(
        reference=reference,
        xml=xml_bytes,
        transaction_count=txn_count,
        total=total,
        skipped=skipped,
        exported=exported,
        skipped_persons=list(without_iban),
        positions=exportable,
    )


def exported_positions(tenant: Any, reference: str, *, kind: str) -> QuerySet[Any]:
    """Positionen eines SEPA-Exports (Sitzungsgeld oder Monatspauschalen) mit dieser Referenz."""
    from apps.session.models import SessionAllowance, SessionMonthlyAllowance

    if kind == KIND_MONTHLY:
        return (
            SessionMonthlyAllowance.objects.filter(tenant=tenant, export_reference=reference)
            .select_related("person", "rate")
            .order_by("person__created_at", "rate__created_at")  # Namen verschlüsselt (#1695)
        )
    return (
        SessionAllowance.objects.filter(attendance__meeting__tenant=tenant, export_reference=reference)
        .select_related("attendance__person", "attendance__meeting__organization")
        .order_by("attendance__person__created_at", "attendance__meeting__start")  # Namen verschlüsselt (#1695)
    )


def exported_sepa_xml(tenant: Any, reference: str, *, kind: str) -> bytes:
    """
    SEPA-Datei eines erfolgten Exports (Lesefunktion, schreibt nichts).

    Der Befehl (``session.allowance.export_sepa`` bzw. ``session.monthly_allowance.export_sepa``) kennzeichnet die
    Positionen unter Sperre mit der Referenz und quittiert sie; die View baut die Datei danach aus genau diesen
    Positionen mit :func:`build_sepa_xml`, mit dem Auftraggeberkonto des Mandanten und den Konten der Personen. In
    der Datei stehen dieselben Überweisungen wie beim Export: Gekennzeichnet sind nur Positionen von Personen mit
    IBAN.
    """
    debtor = debtor_settings(tenant)
    xml_bytes, _, _, _ = build_sepa_xml(
        tenant,
        exported_positions(tenant, reference, kind=kind),
        debtor_name=debtor.get("debtor_name") or tenant.name,
        debtor_iban=debtor.get("debtor_iban", ""),
        debtor_bic=debtor.get("debtor_bic", ""),
        reference=reference,
        kind=kind,
    )
    return xml_bytes


def debtor_settings(tenant: Any) -> dict[str, Any]:
    """SEPA-Auftraggeberkonto der Kommune aus den Mandanten-Einstellungen."""
    settings = (tenant.settings or {}).get("allowances", {})
    return settings if isinstance(settings, dict) else {}


def debtor_problem(debtor: dict[str, Any]) -> str:
    """Warum mit diesem Auftraggeberkonto keine SEPA-Datei entstehen kann – leer, wenn es passt."""
    if not debtor.get("debtor_iban"):
        return (
            "SEPA-Export nicht möglich — bitte zuerst das Auftraggeberkonto der Kommune bei den Sitzungsgeldern "
            "hinterlegen."
        )
    if not valid_iban(debtor["debtor_iban"]) or (debtor.get("debtor_bic") and not valid_bic(debtor["debtor_bic"])):
        return (
            "SEPA-Export nicht möglich — IBAN oder BIC des Auftraggeberkontos sind ungültig. "
            "Bitte das Auftraggeberkonto bei den Sitzungsgeldern prüfen."
        )
    return ""


def last_export_reference(allowances: QuerySet[Any]) -> str:
    """Zuletzt vergebene Export-Referenz einer Auswahl – für den Hinweis „bereits exportiert“."""
    return (
        allowances.exclude(export_reference="")
        .order_by("-export_date", "-export_reference")
        .values_list("export_reference", flat=True)
        .first()
        or ""
    )


# =============================================================================
# Jahresübersicht
# =============================================================================


#: Beträge je Status in der Jahresübersicht (alles außer ausgezahlt/genehmigt gilt als ausstehend)
_YEAR_AMOUNT_KEYS = ("total", "paid", "approved", "pending")


def _year_amounts() -> dict[str, Any]:
    return {"count": 0, **{key: Decimal("0.00") for key in _YEAR_AMOUNT_KEYS}}


def _add_to_year(amounts: dict[str, Any], allowance: Any) -> None:
    """Eine Position nach der Statuslogik der Jahresübersicht aufaddieren."""
    amounts["count"] += 1
    amounts["total"] += allowance.amount
    if allowance.status == "paid":
        amounts["paid"] += allowance.amount
    elif allowance.status == "approved":
        amounts["approved"] += allowance.amount
    else:
        amounts["pending"] += allowance.amount


def year_summary(tenant: Any, year: int) -> list[dict[str, Any]]:
    """
    Jahresübersicht je Person (Grundlage Steuerbescheinigung, Issue #38).

    Sitzungsgeld (Jahr der Sitzung) und Monatspauschalen (Jahr des Abrechnungsmonats) je Person,
    getrennt ausgewiesen und zusammengerechnet; stornierte Positionen zählen nicht. Zuschüsse
    (z. B. für Endgeräte) sind nicht enthalten.

    Returns:
        Liste von dicts: person, session und monthly (je count, total, paid, approved, pending)
        sowie die Summen count, total, paid, approved, pending über beide Arten
    """
    from apps.session.models import SessionAllowance, SessionMonthlyAllowance

    per_person: dict[Any, dict[str, Any]] = {}

    def entry_for(person: Any) -> dict[str, Any]:
        return per_person.setdefault(
            person.pk,
            {"person": person, "session": _year_amounts(), "monthly": _year_amounts(), **_year_amounts()},
        )

    allowances = (
        SessionAllowance.objects.filter(attendance__meeting__tenant=tenant, attendance__meeting__start__year=year)
        .exclude(status="cancelled")
        .select_related("attendance__person")
    )
    for allowance in allowances:
        entry = entry_for(allowance.attendance.person)
        _add_to_year(entry["session"], allowance)
        _add_to_year(entry, allowance)

    monthly = (
        SessionMonthlyAllowance.objects.filter(tenant=tenant, period__year=year)
        .exclude(status="cancelled")
        .select_related("person")
    )
    for pauschale in monthly:
        entry = entry_for(pauschale.person)
        _add_to_year(entry["monthly"], pauschale)
        _add_to_year(entry, pauschale)

    return sorted(per_person.values(), key=lambda e: (e["person"].family_name, e["person"].given_name))


def year_summary_totals(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Gesamtsummen der Jahresübersicht (Sitzungsgeld, Pauschalen, je Status)."""
    totals = {"session": _year_amounts(), "monthly": _year_amounts(), **_year_amounts()}
    for row in rows:
        for part in ("session", "monthly"):
            totals[part]["count"] += row[part]["count"]
            for key in _YEAR_AMOUNT_KEYS:
                totals[part][key] += row[part][key]
        totals["count"] += row["count"]
        for key in _YEAR_AMOUNT_KEYS:
            totals[key] += row[key]
    return totals


def year_summary_csv(rows: Iterable[dict[str, Any]], year: int) -> str:
    """
    Jahresübersicht als CSV (Semikolon, CRLF).

    Die ersten Spalten behalten Position und Bedeutung (Summen über Sitzungsgeld und Pauschalen);
    die getrennten Beträge stehen dahinter.
    """
    buffer = io.StringIO()
    writer = csv_safety.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow(
        [
            "Jahr",
            "Name",
            "Positionen",
            "Summe",
            "Ausgezahlt",
            "Genehmigt",
            "Ausstehend",
            "Sitzungsgeld Positionen",
            "Sitzungsgeld",
            "Monatspauschalen Positionen",
            "Monatspauschalen",
        ]
    )
    for row in rows:
        writer.writerow(
            [
                year,
                row["person"].display_name,
                row["count"],
                csv_amount(row["total"]),
                csv_amount(row["paid"]),
                csv_amount(row["approved"]),
                csv_amount(row["pending"]),
                row["session"]["count"],
                csv_amount(row["session"]["total"]),
                row["monthly"]["count"],
                csv_amount(row["monthly"]["total"]),
            ]
        )
    return buffer.getvalue()


# =============================================================================
# Abrechnungsmitteilung (PDF)
# =============================================================================


def build_notice_pdf(tenant, person, allowances, period_start, period_end) -> bytes:
    """Abrechnungsmitteilung als PDF je Empfänger (Issue #38)."""
    from django.template.loader import render_to_string

    from apps.common.pdf import html_to_pdf

    total = sum((a.amount for a in allowances), Decimal("0.00"))
    context = {
        "tenant": tenant,
        "person": person,
        "allowances": allowances,
        "period_start": period_start,
        "period_end": period_end,
        "total": total,
        "generated_at": timezone.localtime(),
    }
    html = render_to_string("session/pdf/allowance_notice.html", context)
    return html_to_pdf(html)


def parse_period(raw_from, raw_to):
    """Zeitraum aus Request-Parametern lesen (Default: laufender Monat)."""
    today = timezone.localdate()
    period_start = today.replace(day=1)
    period_end = today
    try:
        if raw_from:
            period_start = datetime.strptime(raw_from, "%Y-%m-%d").date()
        if raw_to:
            period_end = datetime.strptime(raw_to, "%Y-%m-%d").date()
    except ValueError:
        return None, None
    if period_start > period_end:
        return None, None
    return period_start, period_end


# =============================================================================
# Monatliche Pauschalen (EntschVO NRW)
# =============================================================================


def generate_monthly_allowances(tenant, year: int, month: int, *, created_by=None) -> dict:
    """
    Monatslauf: Für alle aktiven Pauschalen-Zuordnungen des Mandanten einen
    Abrechnungsposten für den Monat erzeugen (idempotent — vorhandene
    Posten bleiben unverändert).
    """
    from datetime import date

    from ..models import SessionMonthlyAllowance, SessionPersonMonthlyRate

    period = date(year, month, 1)
    created = 0
    skipped = 0
    assignments = (
        SessionPersonMonthlyRate.objects.filter(person__tenant=tenant, person__is_active=True, rate__is_active=True)
        .select_related("person", "rate")
        .order_by("pk")
    )
    for assignment in assignments:
        if not assignment.active_in_month(period):
            continue
        _, was_created = SessionMonthlyAllowance.objects.get_or_create(
            person=assignment.person,
            rate=assignment.rate,
            period=period,
            defaults={
                "tenant": tenant,
                "amount": assignment.rate.amount,
                "created_by": created_by,
            },
        )
        if was_created:
            created += 1
        else:
            skipped += 1
    return {"created": created, "skipped": skipped, "period": period}


def approve_monthly_allowances(
    allowances, approver, *, four_eyes: bool = True, approved: list[Any] | None = None
) -> dict:
    """Monats-Pauschalen genehmigen (nur Status „Ausstehend") — Vier-Augen-Prinzip.

    Posten, die der/die Genehmigende selbst erzeugt hat (Monatslauf), werden
    NICHT genehmigt (blocked_four_eyes), analog zu ``approve_allowances``.
    """
    return _approve_all(allowances, approver, four_eyes=four_eyes, approved=approved)


def build_monthly_export_csv(allowances) -> str:
    """CSV der Monats-Pauschalen fürs Finanzverfahren (analog Sitzungsgeld-CSV)."""
    buffer = io.StringIO()
    writer = csv_safety.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow(
        [
            "Name",
            "Pauschale",
            "Rechtsgrundlage",
            "Monat",
            "Betrag",
            "Status",
            "Kontoinhaber",
            "IBAN",
            "BIC",
            "Export-Referenz",
        ]
    )
    for allowance in allowances:
        person = allowance.person
        writer.writerow(
            [
                person.display_name,
                allowance.rate.name,
                allowance.rate.legal_basis,
                allowance.period.strftime("%m/%Y"),
                csv_amount(allowance.amount),
                allowance.get_status_display(),
                person.get_bank_account_holder_decrypted() or "",
                person.get_bank_iban_decrypted() or "",
                person.get_bank_bic_decrypted() or "",
                allowance.export_reference,
            ]
        )
    return buffer.getvalue()


def period_monthly_allowances(tenant: Any, period: date) -> QuerySet[Any]:
    """Posten der Monatspauschalen eines Abrechnungsmonats (Monatserster), nach Person und Pauschale."""
    from ..models import SessionMonthlyAllowance

    return (
        SessionMonthlyAllowance.objects.filter(tenant=tenant, period=period)
        .select_related("person", "rate", "approved_by__user")
        .order_by("person__created_at", "rate__created_at")  # Namen verschlüsselt (#1695)
    )


def monthly_csv_export_allowances(tenant: Any, period: date) -> list[Any]:
    """Posten der CSV-Datei der Monatspauschalen (ohne stornierte; Lesefunktion wie :func:`csv_export_allowances`)."""
    return list(period_monthly_allowances(tenant, period).exclude(status="cancelled"))


def mark_monthly_exported(allowances, reference, *, mark_paid=True) -> int:
    """Monats-Pauschalen nach dem Export als ausgezahlt kennzeichnen."""
    count = 0
    now = timezone.now()
    for allowance in allowances:
        allowance.export_reference = reference
        allowance.export_date = now
        # Wie beim Sitzungsgeld: „ausgezahlt“ nur aus „genehmigt“
        if mark_paid and allowance.status == "approved":
            allowance.status = "paid"
            allowance.paid_at = now
        allowance.save(update_fields=["export_reference", "export_date", "status", "paid_at", "updated_at"])
        count += 1
    return count
