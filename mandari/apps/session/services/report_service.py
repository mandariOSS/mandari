# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Statistiken und Berichte für den Sitzungsdienst (Issue #84).

- Anwesenheitsstatistik je Person (eingeladen/anwesend/entschuldigt, Quote)
- Sitzungsstatistik je Gremium (Sitzungen, TOPs, Beschlüsse, Ø-Dauer)
- Sitzungsgeld-Jahresbericht (Summen je Person und Status)
- Vorlagen-Durchlaufzeiten (Entwurf bis Freigabe)
"""

from decimal import Decimal
from statistics import median
from typing import Any

from django.db.models import Count, Q
from django.utils import timezone

from ..models import (
    POSTENART_SITZUNGSGELD,
    SessionAgendaItem,
    SessionAllowance,
    SessionAttendance,
    SessionMeeting,
    SessionPaper,
)
from ..visibility import meeting_q

# Als „anwesend" zählen auch Verspätete und vorzeitig Gegangene
PRESENT_STATUSES = ("present", "joined_late", "left_early")
#: Beschlüsse; „vertagt“ ist keiner (Issue #592)
DECIDED_RESULTS = ("approved", "rejected", "noted")


def _meetings(tenant, year, organization=None, *, permissions):
    """Sitzungen des Jahres, die die Person sehen darf (Zugriff bzw. Rechte wie in :mod:`apps.session.visibility`)."""
    qs = SessionMeeting.objects.filter(meeting_q(permissions), tenant=tenant, start__year=year, cancelled=False)
    if organization is not None:
        qs = qs.filter(organization=organization)
    return qs


def attendance_stats(tenant, year, organization=None, *, permissions):
    """Anwesenheit je Person: eingeladen, anwesend, entschuldigt, Quote."""
    meetings = _meetings(tenant, year, organization, permissions=permissions)
    rows = (
        SessionAttendance.objects.filter(meeting__in=meetings)
        .values("person_id", "person__given_name", "person__family_name")
        .annotate(
            invited=Count("id"),
            present=Count("id", filter=Q(status__in=PRESENT_STATUSES)),
            excused=Count("id", filter=Q(status__in=("excused", "declined"))),
            absent=Count("id", filter=Q(status="absent")),
        )
        .order_by("person_id")
    )
    result = []
    for row in rows:
        rate = round(row["present"] / row["invited"] * 100) if row["invited"] else 0
        result.append(
            {
                "name": f"{row['person__given_name']} {row['person__family_name']}".strip(),
                "_sortierung": (str(row["person__family_name"]).casefold(), str(row["person__given_name"]).casefold()),
                "invited": row["invited"],
                "present": row["present"],
                "excused": row["excused"],
                "absent": row["absent"],
                "rate": rate,
            }
        )
    result.sort(key=lambda zeile: zeile.pop("_sortierung"))  # Namen verschlüsselt (#1696): nach Nachnamen
    return result


def meeting_stats(tenant, year, *, permissions):
    """Sitzungsstatistik je Gremium: Sitzungen, TOPs, Beschlüsse, Ø-Dauer."""
    meetings = _meetings(tenant, year, permissions=permissions).select_related("organization")
    per_org: dict = {}
    for meeting in meetings:
        entry = per_org.setdefault(
            meeting.organization_id,
            {"organization": meeting.organization, "meetings": 0, "durations": []},
        )
        entry["meetings"] += 1
        start = meeting.actual_start or meeting.start
        end = meeting.actual_end or meeting.end
        if start and end and end > start:
            entry["durations"].append((end - start).total_seconds() / 60)

    items = (
        SessionAgendaItem.objects.filter(meeting__in=meetings)
        .values("meeting__organization_id")
        .annotate(
            tops=Count("id"),
            resolutions=Count("id", filter=Q(vote_result__in=DECIDED_RESULTS)),
        )
    )
    item_map = {row["meeting__organization_id"]: row for row in items}

    result = []
    for org_id, entry in per_org.items():
        row = item_map.get(org_id, {})
        durations = entry.pop("durations")
        entry["tops"] = row.get("tops", 0)
        entry["resolutions"] = row.get("resolutions", 0)
        entry["avg_duration"] = round(sum(durations) / len(durations)) if durations else None
        result.append(entry)
    return sorted(result, key=lambda e: e["organization"].name)


def allowance_stats(tenant, year):
    """
    Entschädigungs-Summen je Person (ohne Stornierungen):
    Sitzungsgelder + monatliche Pauschalen (EntschVO NRW).
    """
    from datetime import date

    from ..models import SessionMonthlyAllowance
    from .allowance_service import zeitraum_q

    rows = (
        SessionAllowance.objects.filter(tenant=tenant)
        .filter(zeitraum_q(date(year, 1, 1), date(year, 12, 31)))
        .exclude(status="cancelled")
        .select_related("person")
    )
    per_person: dict = {}

    def _amounts() -> dict:
        # Beträge als Decimal mit zwei Nachkommastellen – auch ohne Positionen („0.00“ statt „0“)
        return {"count": 0, "amount": Decimal("0.00"), "paid": Decimal("0.00"), "monthly": Decimal("0.00")}

    totals = _amounts()

    def _entry(person):
        return per_person.setdefault(person.pk, {"name": person.display_name, **_amounts()})

    for allowance in rows:
        entry = _entry(allowance.person)
        # Gezählt werden Sitzungen (Sitzungsgeld); Wegepauschale, Verdienstausfall und Auslagen nur im Betrag
        if allowance.kind == POSTENART_SITZUNGSGELD:
            entry["count"] += 1
            totals["count"] += 1
        entry["amount"] += allowance.amount
        totals["amount"] += allowance.amount
        if allowance.status == "paid":
            entry["paid"] += allowance.amount
            totals["paid"] += allowance.amount

    monthly_rows = (
        SessionMonthlyAllowance.objects.filter(tenant=tenant, period__year=year)
        .exclude(status="cancelled")
        .select_related("person")
    )
    for allowance in monthly_rows:
        entry = _entry(allowance.person)
        entry["monthly"] += allowance.amount
        entry["amount"] += allowance.amount
        totals["monthly"] += allowance.amount
        totals["amount"] += allowance.amount
        if allowance.status == "paid":
            entry["paid"] += allowance.amount
            totals["paid"] += allowance.amount

    return sorted(per_person.values(), key=lambda e: e["name"]), totals


def paper_throughput(tenant: Any, year: int) -> dict[str, Any]:
    """
    Durchlaufzeit der Vorlagen (Anlage bis Freigabe) in Tagen, für die im Jahr freigegebenen Vorlagen.

    Maßgeblich ist der Freigabezeitpunkt (``approved_at``), nicht die letzte Änderung: Spätere Bearbeitungen
    oder Statuswechsel verschieben weder das Jahr noch die Dauer.
    """
    papers = SessionPaper.objects.filter(tenant=tenant, approved_at__isnull=False, approved_at__year=year).only(
        "created_at", "approved_at"
    )
    durations = [(paper.approved_at - paper.created_at).days for paper in papers if paper.created_at]
    if not durations:
        return {"count": 0, "median_days": None, "max_days": None}
    return {
        "count": len(durations),
        "median_days": round(median(durations)),
        "max_days": max(durations),
    }


def available_years(tenant: Any) -> list[int]:
    # Jahr in Ortszeit: Eine Sitzung am 01.01. um 00:30 Uhr gehört nicht ins Vorjahr (UTC)
    years = {
        timezone.localtime(value).year
        for value in SessionMeeting.objects.filter(tenant=tenant).values_list("start", flat=True)
        if value
    }
    years.add(timezone.localdate().year)
    return sorted(years, reverse=True)
