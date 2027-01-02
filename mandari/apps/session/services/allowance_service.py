# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungsgeld-Abrechnung (Issue #38).

Abrechnungslauf, Genehmigung (Vier-Augen-Prinzip), Exporte und
Jahresübersicht:

- **Sätze**: je Gremium/Funktion (SessionAllowanceRate), Fallback ist das
  Standard-Sitzungsgeld des Gremiums (SessionOrganization.allowance_amount).
- **Abrechnungslauf**: erzeugt je anrechenbarer Anwesenheit (Status
  present/joined_late/left_early, keine Gäste) und je Teilnahme an einer anerkannten
  Fraktionssitzung im Zeitraum die Posten nach den Regeln (Issue #152,
  ``entschaedigung_service``): Sitzungsgeld, Fahrtkosten oder Wegepauschale, Verdienstausfall.
  Je Anlass und Art höchstens ein Posten — idempotent.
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
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from xml.etree.ElementTree import Element, SubElement, tostring
from xml.sax.saxutils import escape  # noqa: F401  (Doku: Escaping via ElementTree)

from django.db import transaction
from django.db.models import F, Q, QuerySet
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
    """
    Hat die Position (noch) eine Grundlage? Gleiche Regel wie :func:`basis_q`, ohne Datenbankabfrage.

    Posten einer Fraktionssitzung brauchen deren Anerkennung; Posten ohne Sitzung (Auslagen) haben immer eine.
    """
    if allowance.attendance_id is None:
        if allowance.fraktionsteilnahme_id is None:
            return True
        return bool(allowance.fraktionsteilnahme.sitzung.status == FRAKTION_ANERKANNT)
    attendance = allowance.attendance
    return (
        not attendance.meeting.cancelled
        and attendance.status in ELIGIBLE_STATUSES
        and attendance.role not in EXCLUDED_ROLES
    )


#: Status einer Fraktionssitzung, deren Posten abgerechnet werden
FRAKTION_ANERKANNT = "anerkannt"


def zeitraum_q(period_start: date, period_end: date) -> Q:
    """
    Posten, deren Anlass im Zeitraum liegt: Tag der Sitzung, der Fraktionssitzung oder (ohne beides) Tag am Posten.

    Für Posten einer Gremiensitzung gilt wie vor Issue #152 der aktuelle Tag der Sitzung: Wird sie verlegt, wandert
    der Posten mit.
    """
    return (
        Q(
            attendance__isnull=False,
            attendance__meeting__start__date__gte=period_start,
            attendance__meeting__start__date__lte=period_end,
        )
        | Q(
            fraktionsteilnahme__isnull=False,
            fraktionsteilnahme__sitzung__datum__gte=period_start,
            fraktionsteilnahme__sitzung__datum__lte=period_end,
        )
        | Q(attendance__isnull=True, fraktionsteilnahme__isnull=True, datum__gte=period_start, datum__lte=period_end)
    )


def gremium_q(organization_id: Any) -> Q:
    """Posten aus Sitzungen eines Gremiums bzw. Sitzungen einer Fraktion."""
    return Q(attendance__meeting__organization_id=organization_id) | Q(
        fraktionsteilnahme__sitzung__fraktion_id=organization_id
    )


def period_allowances(tenant: Any, period_start: date, period_end: date, organization: Any = None) -> QuerySet[Any]:
    """Posten des Mandanten mit Anlass im Zeitraum (optional eines Gremiums bzw. einer Fraktion)."""
    from apps.session.models import SessionAllowance

    qs = SessionAllowance.objects.filter(tenant=tenant).filter(zeitraum_q(period_start, period_end))
    if organization is not None:
        qs = qs.filter(gremium_q(organization.pk))
    return qs


def without_basis(allowances: QuerySet[Any]) -> QuerySet[Any]:
    """
    Posten der Auswahl ohne Grundlage (:func:`has_basis`): Sitzung abgesagt, Anwesenheit korrigiert, Fraktionssitzung
    nicht (mehr) anerkannt. Posten ohne Sitzung haben immer eine Grundlage.
    """
    gremium = allowances.filter(attendance__isnull=False).exclude(basis_q())
    fraktion = allowances.filter(fraktionsteilnahme__isnull=False).exclude(
        fraktionsteilnahme__sitzung__status=FRAKTION_ANERKANNT
    )
    return allowances.filter(Q(pk__in=gremium.values("pk")) | Q(pk__in=fraktion.values("pk")))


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
            "person",
            "attendance__person",
            "attendance__meeting__organization",
            "fraktionsteilnahme__sitzung__fraktion",
            "created_by__user",
            "approved_by__user",
        )
        # Namen verschlüsselt (#1695): nach Anlass und Art statt nach Namen
        .order_by(
            F("attendance__meeting__start").asc(nulls_last=True),
            F("fraktionsteilnahme__sitzung__datum").asc(nulls_last=True),
            F("datum").asc(nulls_last=True),
            "kind",
            "pk",
        )
        .annotate(meeting_label=meeting_label_expression(permissions))
    )
    if organization_id is not None:
        qs = qs.filter(gremium_q(organization_id))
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
    Positionen nichtöffentlicher Sitzungen, sonst wäre sie unvollständig. Sieht die Person die Sitzung nicht, steht
    statt des Namens eine neutrale Bezeichnung; Gremium, Datum, Funktion und Betrag bleiben.
    """
    from django.db.models import Case, Value, When

    from apps.session.models import SessionMeeting
    from apps.session.visibility import meeting_q

    name = F(f"{prefix}name")
    sichtbar = meeting_q(permissions, prefix)
    if not sichtbar:
        return name
    return Case(
        # Ohne Sitzung (Auslagen, Fraktionssitzung) gibt es keinen Namen und nichts zu verdecken
        When(Q(**{f"{prefix}pk__isnull": True}) | sichtbar, then=name),
        default=Value(NON_PUBLIC_MEETING_LABEL),
        # Das Feld selbst, nicht CharField: Es entschlüsselt den Namen beim Lesen (#1695)
        output_field=SessionMeeting._meta.get_field("name"),
    )


def meeting_label(allowance: Any) -> str:
    """
    Anlass einer Position: bei Gremiensitzungen die Annotation der Abrechnungsansichten bzw. der Name der Sitzung,
    sonst die Art der Fraktionssitzung oder die Beschreibung des Postens (:attr:`SessionAllowance.anlass_text`).
    """
    if allowance.attendance_id is None:
        return str(allowance.anlass_text)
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
        for allowance in SessionAllowance.objects.select_for_update().filter(attendance=locked):
            reason = _removal_block(allowance)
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
    fields = ["status", "export_reference", "created_by_id"]
    if hasattr(allowance, "nachweis"):
        fields.append("nachweis")
    state: dict[str, Any] | None = (
        type(allowance).objects.select_for_update().filter(pk=allowance.pk).values(*fields).first()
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
    obsolete = without_basis(
        period_allowances(tenant, period_start, period_end, organization).filter(
            status__in=OPEN_STATUSES, export_reference=""
        )
    )
    return cancel_allowances(obsolete, note=AUTO_CANCEL_NOTE)


#: Positionen je Schreibzugriff, wenn der Abrechnungslauf gesammelt speichert (Issue #715)
BULK_BATCH_SIZE = 500

#: Felder, die eine wieder aufgenommene Position neu festsetzt
REVIVED_FIELDS = (
    "amount",
    "currency",
    "status",
    "created_by",
    "approved_by",
    "approved_at",
    "notes",
    "updated_at",
    "regel",
    "menge",
    "einzelsatz",
    "steuer",
    "zahlungsempfaenger",
    "nachweis",
)


def generate_allowances(tenant, period_start, period_end, *, organization=None, created_by=None) -> dict:
    """
    Abrechnungslauf: Posten aus Anwesenheiten und anerkannten Fraktionssitzungen erzeugen und vorhandene abgleichen.

    Idempotent — je Anlass (Anwesenheit bzw. Teilnahme an einer Fraktionssitzung) und Art gibt es höchstens einen
    Posten; vorhandene werden übersprungen. Welche Posten entstehen, rechnet ``entschaedigung_service.Regelwerk``:
    immer Sitzungsgeld, dazu Fahrtkosten oder Wegepauschale und Verdienstausfall bzw. Haushaltsführung, wenn Regeln
    und Entschädigungsprofil sie hergeben (Issue #152). Ohne Regeln entsteht wie bisher nur Sitzungsgeld.
    Abgesagte Sitzungen zählen nicht. Offene Positionen, deren Grundlage inzwischen entfallen ist, storniert der Lauf
    (``cancelled``); kehrt die Grundlage zurück, lebt eine so stornierte Position als „ausstehend“ wieder auf
    (``reactivated``) und muss erneut genehmigt werden. Posten über einer Grenze der Regel (höchstens je Tag bzw.
    Jahr) entstehen nicht (``skipped_limit``).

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
        dict: created, reactivated, cancelled, skipped_existing, skipped_zero, skipped_limit, without_duration,
        too_high (Art, Tag, Regel je Vorschlag über der Speichergrenze, nicht angelegt), profile_unreadable
        (Personen, deren Profil gerade nicht lesbar ist: für sie entsteht nichts), total (Decimal)
    """
    from apps.session import audit
    from apps.session.models import SessionAllowance, SessionAttendance, SessionFraktionssitzungTeilnahme
    from apps.session.services import entschaedigung_service

    stats = {
        "created": 0,
        "reactivated": 0,
        "cancelled": cancel_obsolete_allowances(tenant, period_start, period_end, organization),
        "skipped_existing": 0,
        "skipped_zero": 0,
        "skipped_limit": 0,
        "without_duration": 0,
        "too_high": [],
        "profile_unreadable": 0,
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
    teilnahmen = (
        SessionFraktionssitzungTeilnahme.objects.filter(
            sitzung__tenant=tenant,
            sitzung__status=FRAKTION_ANERKANNT,
            sitzung__datum__gte=period_start,
            sitzung__datum__lte=period_end,
        )
        .select_related("sitzung__fraktion", "person")
        .order_by("sitzung__datum", "sitzung__beginn", "pk")
    )
    if organization is not None:
        attendances = attendances.filter(meeting__organization=organization)
        teilnahmen = teilnahmen.filter(sitzung__fraktion=organization)
    anlaesse = [entschaedigung_service.anlass_aus_anwesenheit(a) for a in attendances]
    anlaesse += [entschaedigung_service.anlass_aus_teilnahme(t) for t in teilnahmen]
    regelwerk = entschaedigung_service.Regelwerk.laden(
        tenant, {anlass.person.pk for anlass in anlaesse}, period_start, period_end
    )

    def key(attendance_id: Any, teilnahme_id: Any, kind: str) -> tuple[str, Any, str]:
        return ("a", attendance_id, kind) if attendance_id is not None else ("f", teilnahme_id, kind)

    existing = SessionAllowance.objects.filter(tenant=tenant).filter(
        Q(attendance__isnull=False) | Q(fraktionsteilnahme__isnull=False)
    )
    existing_keys = {key(a, f, k) for a, f, k in existing.values_list("attendance_id", "fraktionsteilnahme_id", "kind")}
    revivable = {
        key(allowance.attendance_id, allowance.fraktionsteilnahme_id, allowance.kind): allowance
        for allowance in existing.filter(status="cancelled", export_reference="")
        # Die Notiz ist verschlüsselt (#1695): Vergleich nach dem Laden
        if allowance.notes == AUTO_CANCEL_NOTE
    }

    new: list[Any] = []
    revived_list: list[Any] = []
    entries: list[Any] = []  # Protokolleinträge in der Reihenfolge der Positionen
    now = timezone.now()
    for anlass in anlaesse:
        currency = (anlass.gremium.allowance_currency or "EUR") if anlass.gremium is not None else "EUR"
        teilnahme_id = anlass.teilnahme.pk if anlass.teilnahme is not None else None
        attendance_id = anlass.attendance.pk if anlass.attendance is not None else None
        for vorschlag in regelwerk.vorschlaege(anlass):
            position_key = key(attendance_id, teilnahme_id, vorschlag.kind)
            if position_key in existing_keys and position_key not in revivable:
                stats["skipped_existing"] += 1
                continue
            if vorschlag.amount <= 0:
                stats["skipped_zero"] += 1
                continue
            if not regelwerk.erlaubt(anlass, vorschlag):
                stats["skipped_limit"] += 1
                continue
            regelwerk.zaehlen(anlass, vorschlag)
            werte = {
                "amount": vorschlag.amount,
                "currency": currency if vorschlag.kind == entschaedigung_service.SITZUNGSGELD else "EUR",
                "regel": vorschlag.regel,
                "menge": vorschlag.menge,
                "einzelsatz": vorschlag.einzelsatz,
                "steuer": vorschlag.steuer,
                "zahlungsempfaenger": vorschlag.zahlungsempfaenger,
                "nachweis": vorschlag.nachweis,
            }
            revived = revivable.get(position_key)
            if revived is not None:
                entries.append(_revive(revived, anlass, werte, created_by=created_by, now=now, tenant=tenant))
                revived_list.append(revived)
                stats["reactivated"] += 1
            else:
                allowance = SessionAllowance(
                    tenant=tenant,
                    person=anlass.person,
                    kind=vorschlag.kind,
                    attendance=anlass.attendance,
                    fraktionsteilnahme=anlass.teilnahme,
                    status="pending",
                    created_by=created_by,
                    **werte,
                )
                new.append(allowance)
                entries.append(audit.created_event(allowance, tenant=tenant))
                stats["created"] += 1
            stats["total"] += vorschlag.amount
        for kind in sorted(entschaedigung_service.NUR_VON_HAND):
            # Belegposten von Hand entstehen nicht aus Regeln: Mit der Grundlage leben sie mit Betrag und Nachweis wieder
            # auf, von Hand stornierte nicht (``revivable`` kennt nur automatisch stornierte)
            revived = revivable.get(key(attendance_id, teilnahme_id, kind))
            if revived is not None:
                entries.append(_revive(revived, anlass, {}, created_by=created_by, now=now, tenant=tenant))
                revived_list.append(revived)
                stats["reactivated"] += 1
                stats["total"] += revived.amount
    stats["without_duration"] = regelwerk.ohne_dauer
    stats["too_high"] = list(regelwerk.zu_hoch)
    stats["profile_unreadable"] = len(regelwerk.unlesbar)

    if new or revived_list:
        with transaction.atomic():
            SessionAllowance.objects.bulk_create(new, batch_size=BULK_BATCH_SIZE)
            SessionAllowance.objects.bulk_update(revived_list, REVIVED_FIELDS, batch_size=BULK_BATCH_SIZE)
            audit.log_events(entries)

    return stats


def _revive(revived: Any, anlass: Any, werte: dict[str, Any], *, created_by: Any, now: datetime, tenant: Any) -> Any:
    """
    Automatisch stornierten Posten wieder aufnehmen, weil seine Grundlage zurück ist; liefert den Protokolleintrag.

    Er wird neu festgesetzt (``werte`` aus dem Vorschlag, leer bei Belegposten von Hand: Betrag und Nachweis bleiben),
    die Genehmigung gilt nicht mehr (Vier-Augen-Prinzip). Person und Anlass sind schon geladen, damit der
    Protokolleintrag keine Abfrage je Posten braucht.
    """
    from apps.session import audit

    revived.person = anlass.person
    if anlass.attendance is not None:
        revived.attendance = anlass.attendance
    else:
        revived.fraktionsteilnahme = anlass.teilnahme
    before = copy.copy(revived)  # gespeicherter Stand für die Änderung im Protokoll
    for name, value in werte.items():
        setattr(revived, name, value)
    revived.status = "pending"
    revived.created_by = created_by
    revived.approved_by = None
    revived.approved_at = None
    revived.notes = ""
    revived.updated_at = now  # bulk_update setzt auto_now nicht selbst
    return audit.changed_event(before, revived, tenant=tenant)


# =============================================================================
# Genehmigung (Vier-Augen-Prinzip)
# =============================================================================


def approve_allowances(allowances, approver, *, four_eyes: bool = True, approved: list[Any] | None = None) -> dict:
    """
    Positionen genehmigen — Vier-Augen-Prinzip (Issue #38).

    Positionen, die der/die Genehmigende selbst erzeugt hat, werden
    NICHT genehmigt (blocked_four_eyes). ``four_eyes=False`` nur, wenn der
    Mandant das Vier-Augen-Prinzip für Sitzungsgeld abgeschaltet hat (Issue #222).
    Posten mit fehlendem Nachweis bleiben ausstehend (blocked_evidence, Issue #152).
    Positionen, deren Grundlage entfallen ist, storniert die Genehmigungs-View vorher mit
    :func:`cancel_obsolete_allowances` – sie kommen hier nicht mehr als „ausstehend“ an. ``approved`` sammelt auf
    Wunsch die genehmigten Positionen (für die Ereignisse des Befehls).

    Returns:
        dict: approved, blocked_four_eyes; blocked_evidence nur, wenn ein Nachweis fehlte
    """
    return _approve_all(allowances, approver, four_eyes=four_eyes, approved=approved)


def _approve_all(allowances: Iterable[Any], approver: Any, *, four_eyes: bool, approved: list[Any] | None) -> dict:
    """Positionen nacheinander genehmigen (:func:`_approve`); zählt die Ausgänge, sammelt die genehmigten."""
    stats = {"approved": 0, "blocked_four_eyes": 0}
    now = timezone.now()
    for allowance in allowances:
        outcome = _approve(allowance, approver, now, four_eyes=four_eyes)
        if outcome:
            stats[outcome] = stats.get(outcome, 0) + 1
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
        if state.get("nachweis") == "fehlt":
            return "blocked_evidence"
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


def _referenz_loesen(position: Any) -> list[str]:
    """Rückläufer von seiner Datei bzw. seinem Zahlungsauftrag lösen; die geänderten Felder zum Speichern."""
    position.export_reference = ""
    position.export_date = None
    felder = ["export_reference", "export_date"]
    if hasattr(position, "zahlungsauftrag_id"):
        position.zahlungsauftrag = None
        felder.append("zahlungsauftrag")
    return felder


def zurueck_in_die_genehmigung(positionen: Iterable[Any], von: Any) -> int:
    """
    Rückläufer ohne neues Konto noch einmal auszahlen (Issue #593): zurück auf „ausstehend“, ohne Referenz. Sie brauchen
    eine neue Genehmigung; ``von`` gilt als die Person, die sie festgesetzt hat, und genehmigt sie nicht selbst.
    """
    anzahl = 0
    for position in positionen:
        felder = _referenz_loesen(position)
        position.status = "pending"
        position.approved_by = None
        position.approved_at = None
        if von is not None:
            position.created_by = von
            felder.append("created_by")
        position.save(update_fields=[*felder, "status", "approved_by", "approved_at", "updated_at"])
        anzahl += 1
    return anzahl


def reset_approvals_after_account_change(
    person: Any, changed_by: Any = None, *, payee: str = "person", nur_posten: bool = False
) -> int:
    """
    Genehmigungen offener Auszahlungen an diese Person verfallen lassen, weil sich ihr Empfängerkonto geändert hat.

    Die Exporte lesen das Konto erst beim Abruf aus der Person. Eine Genehmigung im Vier-Augen-Prinzip gilt aber
    der Auszahlung, wie sie bei der Genehmigung vorlag – auch dem Konto. Genehmigte, noch nicht exportierte
    Sitzungsgeld-Positionen und Monatspauschalen und genehmigte, noch nicht ausgezahlte Endgeräte-Zuschüsse gehen
    deshalb zurück auf „ausstehend“ und brauchen eine neue Genehmigung. ``changed_by`` gilt danach als die Person,
    die die Auszahlung festgesetzt hat: Wer das Konto geändert hat, genehmigt sie nicht selbst (wie beim
    Wiederaufleben einer Position im Abrechnungslauf). Ausstehende, stornierte, exportierte und ausgezahlte
    Positionen bleiben unverändert. Rückläufer (Issue #593) gehen ebenfalls zurück in die Genehmigung, ohne ihre
    bisherige Referenz: Mit dem neuen Konto lassen sie sich wieder auszahlen.

    Gleichzeitige Genehmigung: Zuerst werden die ausstehenden Positionen gesperrt (nicht geändert), danach die
    genehmigten zurückgesetzt. Eine Genehmigung, die schon läuft, ist dann festgeschrieben und wird zurückgesetzt;
    eine, die später kommt, wartet, bis die Kontoänderung festgeschrieben ist (``_approve`` prüft den gespeicherten
    Stand unter Zeilensperre). Keine Genehmigung beruht so auf einem Konto, das bei ihrem Festschreiben schon
    überholt war.

    ``payee="arbeitgeber"``: Das Konto des Arbeitgebers im Entschädigungsprofil hat sich geändert; dann gilt das nur
    für Posten, die an den Arbeitgeber gehen (Issue #152).

    ``nur_posten``: nur Sitzungsgeld-Positionen, keine Monatspauschalen und Zuschüsse. So bei einer neuen
    Kreditornummer (Issue #593): Nur diese Positionen gehen an das Finanzverfahren, die übrigen per SEPA an die IBAN.

    In der Transaktion aufrufen, die auch das Konto speichert, und zwar danach: Ein gleichzeitiger Export hält die
    Positionen gesperrt und sieht bis zu seinem Abschluss nur das bisherige Konto.

    Returns:
        Anzahl der zurückgesetzten Positionen und Zuschüsse
    """
    from apps.session import audit
    from apps.session.models import SessionAllowance, SessionDeviceGrant, SessionMonthlyAllowance

    positions = SessionAllowance.objects.filter(
        Q(status="approved", export_reference="") | Q(status="returned"), person=person, zahlungsempfaenger=payee
    )
    querysets: tuple[QuerySet[Any], ...] = (positions,)
    ausstehend: tuple[QuerySet[Any], ...] = (
        SessionAllowance.objects.filter(person=person, zahlungsempfaenger=payee, status="pending", export_reference=""),
    )
    if payee == "person" and not nur_posten:
        querysets += (
            SessionMonthlyAllowance.objects.filter(
                Q(status="approved", export_reference="") | Q(status="returned"), person=person
            ),
            SessionDeviceGrant.objects.filter(person=person, status="approved"),
        )
        ausstehend += (SessionMonthlyAllowance.objects.filter(person=person, status="pending", export_reference=""),)
    update_fields = ["status", "approved_by", "approved_at", "updated_at"]
    if changed_by is not None:
        update_fields.append("created_by")
    count = 0
    with transaction.atomic():
        for queryset in ausstehend:
            list(queryset.select_for_update(of=("self",)).values_list("pk", flat=True))
        for queryset in querysets:
            for position in queryset.select_for_update(of=("self",)):
                is_grant = isinstance(position, SessionDeviceGrant)
                # Wer den Zuschuss bisher erfasst hatte, steht nach dem Wechsel nur noch im Audit-Eintrag unten
                recorded_by = position.created_by if is_grant and changed_by is not None else None
                felder = list(update_fields)
                if position.status == "returned":
                    felder += _referenz_loesen(position)
                position.status = "pending"
                position.approved_by = None
                position.approved_at = None
                if changed_by is not None:
                    position.created_by = changed_by
                position.save(update_fields=felder)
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
        SessionAllowance.objects.filter(tenant=tenant, export_reference__startswith=prefix).values_list(
            "export_reference", flat=True
        )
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
    return next_export_references(tenant, 1)[0]


def next_export_references(tenant: Any, anzahl: int) -> list[str]:
    """
    ``anzahl`` fortlaufende Export-Referenzen auf einmal (Zahlungsaufträge einer Übergabe): Der Bestand wird nur
    einmal gelesen, der gesperrte Zähler um ``anzahl`` fortgeschrieben. Sonst wie :func:`next_export_reference`.
    """
    from apps.session.models import SessionExportCounter

    if anzahl < 1:
        return []
    year = timezone.localdate().year
    prefix = f"SG-{year}-"
    with transaction.atomic():
        counter, _ = SessionExportCounter.objects.select_for_update().get_or_create(tenant=tenant, year=year)
        erste = max(counter.value, _max_used_reference(tenant, prefix)) + 1
        counter.value = erste + anzahl - 1
        counter.save(update_fields=["value", "updated_at"])
    return [f"{prefix}{nummer:04d}" for nummer in range(erste, erste + anzahl)]


def build_export_csv(allowances) -> str:
    """
    Generisches CSV fürs Finanzverfahren (Semikolon, CRLF, UTF-8).

    Enthält Bankdaten (über die verschlüsselten Accessoren) — der Aufruf
    ist auf die Berechtigung manage_allowances beschränkt. Die ersten zwölf Spalten behalten Position und Bedeutung
    wie vor Issue #152; Art, Menge, Satz, Steuer, Zahlungsempfänger und Kreditornummer stehen dahinter. Geht ein
    Posten an den Arbeitgeber, nennen Kontoinhaber, IBAN und BIC dessen Konto.
    """
    allowances = list(allowances)
    profile = profiles_for(_person_of(a).pk for a in allowances)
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
            "Art",
            "Menge",
            "Satz",
            "Steuer",
            "Zahlungsempfaenger",
            "Kreditornummer",
        ]
    )
    for allowance in allowances:
        person = _person_of(allowance)
        holder, iban, bic = payee_account(allowance, profile)
        gremium = allowance.gremium
        tag = allowance.anlass_datum
        profil = profile.get(person.pk)
        writer.writerow(
            [
                person.display_name,
                gremium.name if gremium is not None else "",
                meeting_label(allowance),
                tag.strftime("%d.%m.%Y") if tag else "",
                allowance.funktion_text,
                csv_amount(allowance.amount),
                allowance.currency,
                allowance.get_status_display(),
                holder,
                iban,
                bic,
                allowance.export_reference,
                allowance.get_kind_display(),
                csv_amount(allowance.menge) if allowance.menge is not None else "",
                csv_amount(allowance.einzelsatz) if allowance.einzelsatz is not None else "",
                allowance.get_steuer_display() if allowance.steuer else "",
                allowance.get_zahlungsempfaenger_display(),
                profil.kreditornummer if profil is not None else "",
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
    """Person einer Position (Entschädigungsposten und Monatspauschalen tragen sie selbst)."""
    return allowance.person


def profiles_for(person_ids: Iterable[Any]) -> dict[Any, Any]:
    """Entschädigungsprofile der Personen in einer Abfrage (Kreditornummer, Konto des Arbeitgebers)."""
    from apps.session.models import SessionEntschaedigungsprofil

    return {p.person_id: p for p in SessionEntschaedigungsprofil.objects.filter(person_id__in=set(person_ids))}


def payee_account(allowance: Any, profiles: dict[Any, Any] | None = None) -> tuple[str, str, str]:
    """
    Kontoinhaber, IBAN und BIC des Zahlungsempfängers, wie gespeichert: die Person oder, bei Posten an den Arbeitgeber
    (Issue #152), das Konto des Arbeitgebers aus dem Entschädigungsprofil. ``profiles`` aus :func:`profiles_for`
    spart die Abfrage je Posten.
    """
    person = _person_of(allowance)
    if getattr(allowance, "zahlungsempfaenger", "person") == "arbeitgeber":
        profil = profiles.get(person.pk) if profiles is not None else profiles_for([person.pk]).get(person.pk)
        if profil is None:
            return "", "", ""
        return profil.arbeitgeber_name or "", profil.arbeitgeber_iban or "", profil.arbeitgeber_bic or ""
    return (
        person.get_bank_account_holder_decrypted() or "",
        person.get_bank_iban_decrypted() or "",
        person.get_bank_bic_decrypted() or "",
    )


def _iban_of(allowance: Any, profiles: dict[Any, Any] | None = None) -> str:
    """IBAN des Empfängers ohne Leerraum – leer heißt: nicht überweisbar (gleiche Regel für XML und Kennzeichnung)."""
    return re.sub(r"\s+", "", payee_account(allowance, profiles)[1])


def _payee_name(allowance: Any) -> str:
    """Name des Empfängers für Rückmeldungen (Person, bei Posten an den Arbeitgeber mit Zusatz)."""
    name = _person_of(allowance).display_name
    if getattr(allowance, "zahlungsempfaenger", "person") == "arbeitgeber":
        return f"{name} (Arbeitgeber)"
    return name


def _purpose(kind: str, entry: dict[str, Any], reference: str) -> str:
    """Verwendungszweck je Art des Exports (Issue #428) und Empfänger (Issue #152)."""
    if kind == KIND_MONTHLY:
        months = ", ".join(f"{period:%m/%Y}" for period in sorted(entry["periods"]))
        return f"Monatspauschale {months} {reference}".strip()
    if entry["payee"] == "arbeitgeber":
        return f"Erstattung Verdienstausfall {entry['person'].display_name} {reference}".strip()
    if entry["kinds"] <= {KIND_SESSION}:
        return f"Sitzungsgeld {entry['count']} Sitzung(en) {reference}".strip()
    return f"Entschaedigung {entry['count']} Posten {reference}".strip()


def je_empfaenger(allowances: Iterable[Any]) -> list[dict[str, Any]]:
    """
    Posten je Zahlungsempfänger (Person oder deren Arbeitgeber) zusammengefasst, in der Reihenfolge ihrer ersten
    Position: eine Überweisung der SEPA-Datei je Eintrag.
    """
    per_payee: dict[Any, dict[str, Any]] = {}
    for allowance in allowances:
        person = _person_of(allowance)
        payee = getattr(allowance, "zahlungsempfaenger", "person")
        entry = per_payee.setdefault(
            (person.pk, payee),
            {
                "person": person,
                "payee": payee,
                "first": allowance,
                "amount": Decimal("0.00"),
                "count": 0,
                "periods": set(),
                "kinds": set(),
            },
        )
        entry["amount"] += allowance.amount
        entry["count"] += 1
        entry["kinds"].add(getattr(allowance, "kind", KIND_SESSION))
        if getattr(allowance, "period", None) is not None:
            entry["periods"].add(allowance.period)
    return list(per_payee.values())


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
    nummern: Mapping[tuple[Any, str], int] | None = None,
) -> tuple[bytes, int, Decimal, list[str]]:
    """
    SEPA-pain.001.001.03-Überweisungsdatei (Issue #38).

    Je Empfänger eine Sammel-Transaktion (Summe seiner Positionen): die Person, bei Posten an den Arbeitgeber dessen
    Konto (Issue #152). Empfänger ohne hinterlegte IBAN werden übersprungen und namentlich zurückgemeldet.
    ``kind`` bestimmt den Verwendungszweck (Sitzungsgeld oder Monatspauschale). ``nummern`` nennt je Person und
    Zahlungsempfänger die Nummer der gespeicherten Überweisung (Ende-zu-Ende-Kennung, Issue #593); ohne sie zählt die
    Reihenfolge in der Datei.

    Returns:
        Tuple (xml_bytes, transaction_count, total (Decimal), skipped_names)
    """
    execution_date = execution_date or timezone.localdate()

    # Je Empfänger summieren (Bankdaten über die verschlüsselten Accessoren)
    allowances = list(allowances)
    profiles = profiles_for(
        _person_of(a).pk for a in allowances if getattr(a, "zahlungsempfaenger", "person") == "arbeitgeber"
    )
    transactions: list[dict[str, Any]] = []
    skipped: list[str] = []
    for entry in je_empfaenger(allowances):
        holder, iban, bic = payee_account(entry["first"], profiles)
        iban = re.sub(r"\s+", "", iban)
        if not iban:
            skipped.append(_payee_name(entry["first"]))
            continue
        transactions.append(
            {
                "name": holder or entry["person"].display_name,
                "iban": iban.upper(),
                "bic": re.sub(r"\s+", "", bic).upper(),
                "amount": entry["amount"],
                "purpose": _purpose(kind, entry, reference),
                "number": (nummern or {}).get((entry["person"].pk, entry["payee"]), len(transactions) + 1),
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

    for txn in transactions:
        cdt = SubElement(pmt, "CdtTrfTxInf")
        pmt_id = SubElement(cdt, "PmtId")
        SubElement(pmt_id, "EndToEndId").text = _sepa_text(f"{msg_id}-{txn['number']:04d}", 35)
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


def mark_exported(allowances: Iterable[Any], reference: str) -> int:
    """
    Positionen oder Monatspauschalen nach dem Export kennzeichnen: genehmigte gelten als „übergeben“. „Ausgezahlt“
    heißen sie erst, wenn die Zahlung bestätigt ist (Kontoauszug oder von Hand, Issue #593).
    """
    now = timezone.now()
    count = 0
    for allowance in allowances:
        allowance.export_reference = reference
        allowance.export_date = now
        update_fields = ["export_reference", "export_date", "updated_at"]
        if allowance.status == "approved":
            allowance.status = "transferred"
            update_fields.append("status")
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

    Je Überweisung entsteht eine ``SessionUeberweisung`` (Issue #593): An ihrer Kennung erkennt der Kontoauszug, was
    ausgeführt wurde und was zurückkam.
    """
    from . import ueberweisung_service

    with transaction.atomic():
        positions = list(allowances.select_for_update(of=("self",)).filter(status="approved", export_reference=""))
        if not positions:
            return SepaExport()
        profiles = profiles_for(
            _person_of(a).pk for a in positions if getattr(a, "zahlungsempfaenger", "") == "arbeitgeber"
        )
        exportable = [a for a in positions if _iban_of(a, profiles)]
        # Empfänger ohne IBAN in der Reihenfolge ihrer ersten Position, wie build_sepa_xml sie überspringt
        without_iban = {_person_of(a).pk: _payee_name(a) for a in positions if not _iban_of(a, profiles)}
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
        exported = mark_exported(exportable, reference)
        ueberweisung_service.anlegen(tenant, reference, kind=kind)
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
        SessionAllowance.objects.filter(tenant=tenant, export_reference=reference)
        .select_related(
            "person", "attendance__person", "attendance__meeting__organization", "fraktionsteilnahme__sitzung__fraktion"
        )
        .order_by(  # Namen verschlüsselt (#1695)
            "person__created_at",
            F("attendance__meeting__start").asc(nulls_last=True),
            F("fraktionsteilnahme__sitzung__datum").asc(nulls_last=True),
            F("datum").asc(nulls_last=True),
            "kind",
            "pk",
        )
    )


def exported_sepa_xml(tenant: Any, reference: str, *, kind: str) -> bytes:
    """
    SEPA-Datei eines erfolgten Exports (Lesefunktion, schreibt nichts).

    Der Befehl (``session.allowance.export_sepa`` bzw. ``session.monthly_allowance.export_sepa``) kennzeichnet die
    Positionen unter Sperre mit der Referenz und quittiert sie; die View baut die Datei danach aus genau diesen
    Positionen mit :func:`build_sepa_xml`, mit dem Auftraggeberkonto des Mandanten und den Konten der Personen. In
    der Datei stehen dieselben Überweisungen wie beim Export: Gekennzeichnet sind nur Positionen von Personen mit
    IBAN. Die Ende-zu-Ende-Kennungen kommen aus den gespeicherten Überweisungen.
    """
    from . import ueberweisung_service

    debtor = debtor_settings(tenant)
    xml_bytes, _, _, _ = build_sepa_xml(
        tenant,
        exported_positions(tenant, reference, kind=kind),
        debtor_name=debtor.get("debtor_name") or tenant.name,
        debtor_iban=debtor.get("debtor_iban", ""),
        debtor_bic=debtor.get("debtor_bic", ""),
        reference=reference,
        kind=kind,
        nummern=ueberweisung_service.nummern(tenant, reference),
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

#: Steuerliche Einordnung in der Jahresübersicht (Issue #152); Sitzungsgeld und Pauschalen ohne Angabe sind
#: Aufwandsentschädigung
YEAR_TAX_KEYS = ("aufwand", "steuerfrei", "steuerpflichtig", "arbeitgeber")


def _year_amounts() -> dict[str, Any]:
    return {"count": 0, **{key: Decimal("0.00") for key in _YEAR_AMOUNT_KEYS}}


def _year_taxes() -> dict[str, Decimal]:
    return {key: Decimal("0.00") for key in YEAR_TAX_KEYS}


def _add_to_year(amounts: dict[str, Any], allowance: Any) -> None:
    """Eine Position nach der Statuslogik der Jahresübersicht aufaddieren."""
    amounts["count"] += 1
    amounts["total"] += allowance.amount
    if allowance.status == "paid":
        amounts["paid"] += allowance.amount
    elif allowance.status in ("approved", "transferred"):
        amounts["approved"] += allowance.amount
    else:
        amounts["pending"] += allowance.amount
    if "tax" in amounts:
        amounts["tax"][getattr(allowance, "steuer", "") or "aufwand"] += allowance.amount


def year_summary(tenant: Any, year: int) -> list[dict[str, Any]]:
    """
    Jahresübersicht je Person (Grundlage Steuerbescheinigung, Issue #38).

    Entschädigungsposten (Jahr des Anlasses) und Monatspauschalen (Jahr des Abrechnungsmonats) je Person,
    getrennt ausgewiesen und zusammengerechnet; stornierte Positionen zählen nicht. Zuschüsse
    (z. B. für Endgeräte) sind nicht enthalten. ``tax`` teilt die Summe nach steuerlicher Einordnung
    (:data:`YEAR_TAX_KEYS`, Issue #152).

    Returns:
        Liste von dicts: person, session und monthly (je count, total, paid, approved, pending)
        sowie die Summen count, total, paid, approved, pending und tax über beide Arten
    """
    from apps.session.models import SessionAllowance, SessionMonthlyAllowance

    per_person: dict[Any, dict[str, Any]] = {}

    def entry_for(person: Any) -> dict[str, Any]:
        return per_person.setdefault(
            person.pk,
            {
                "person": person,
                "session": _year_amounts(),
                "monthly": _year_amounts(),
                **_year_amounts(),
                "tax": _year_taxes(),
            },
        )

    allowances = (
        SessionAllowance.objects.filter(tenant=tenant)
        .filter(zeitraum_q(date(year, 1, 1), date(year, 12, 31)))
        .exclude(status="cancelled")
        .select_related("person")
    )
    for allowance in allowances:
        entry = entry_for(allowance.person)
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
    totals = {"session": _year_amounts(), "monthly": _year_amounts(), **_year_amounts(), "tax": _year_taxes()}
    for row in rows:
        for part in ("session", "monthly"):
            totals[part]["count"] += row[part]["count"]
            for key in _YEAR_AMOUNT_KEYS:
                totals[part][key] += row[part][key]
        totals["count"] += row["count"]
        for key in _YEAR_AMOUNT_KEYS:
            totals[key] += row[key]
        for key in YEAR_TAX_KEYS:
            totals["tax"][key] += row.get("tax", _year_taxes())[key]
    return totals


def year_summary_csv(rows: Iterable[dict[str, Any]], year: int) -> str:
    """
    Jahresübersicht als CSV (Semikolon, CRLF).

    Die ersten Spalten behalten Position und Bedeutung (Summen über Sitzungsgeld und Pauschalen);
    die getrennten Beträge stehen dahinter, danach die Summen nach steuerlicher Einordnung (Issue #152).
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
            "Aufwandsentschaedigung",
            "Steuerfrei",
            "Steuerpflichtig",
            "An Arbeitgeber",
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
                *(csv_amount(row.get("tax", _year_taxes())[key]) for key in YEAR_TAX_KEYS),
            ]
        )
    return buffer.getvalue()


# =============================================================================
# Abrechnungsmitteilung (PDF)
# =============================================================================


def build_notice_pdf(tenant, person, allowances, period_start, period_end, *, pauschalen=()) -> bytes:
    """
    Abrechnungsmitteilung als PDF je Empfänger (Issue #38); ``pauschalen`` ergänzt die Monatspauschalen des Zeitraums
    (Selbstauskunft „Meine Entschädigung“, Issue #152).
    """
    from django.template.loader import render_to_string

    from apps.common.pdf import html_to_pdf

    total = sum((a.amount for a in [*allowances, *pauschalen]), Decimal("0.00"))
    context = {
        "tenant": tenant,
        "person": person,
        "allowances": allowances,
        "pauschalen": pauschalen,
        "anzahl": len(allowances) + len(pauschalen),
        "period_start": period_start,
        "period_end": period_end,
        "total": total,
        "generated_at": timezone.localtime(),
    }
    html = render_to_string("session/pdf/allowance_notice.html", context)
    return html_to_pdf(html)


def laufender_monat() -> tuple[date, date]:
    """Erster Tag des laufenden Monats bis heute (Vorgabe für Zeiträume der Abrechnung)."""
    today = timezone.localdate()
    return today.replace(day=1), today


def parse_period(raw_from: str, raw_to: str) -> tuple[date, date] | tuple[None, None]:
    """Zeitraum aus Request-Parametern lesen (Default: laufender Monat)."""
    period_start, period_end = laufender_monat()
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
