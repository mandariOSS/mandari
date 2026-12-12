# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungserzeugung aus der Sitzungsreihe + modulare Ausfallregeln (Issue #61).

Erzeugt aus aktiven FactionMeetingSchedule-Reihen rollierend Sitzungen
innerhalb eines Horizonts (FACTION_SCHEDULE_HORIZON_DAYS). Die Erzeugung
ist idempotent: je Reihe und Solltermin entsteht höchstens eine Sitzung
(UniqueConstraint auf schedule + scheduled_date).

Ausfallregeln (modular, je Regel eine Prüf-Funktion):
1. Manuelle Ausnahmen/Urlaubszeiträume (FactionMeetingException, optional
   mit Enddatum): Termine im Zeitraum entfallen ersatzlos.
2. RIS-Regeln (FactionSuspensionRule): "Nach einer Sitzung von Gremium X
   fällt die nächste Fraktionssitzung aus" — z.B. nur Ratssitzungen. Die
   Gremien stammen aus den OParl-Organizations der verknüpften Kommune(n).

Ausgefallene Termine werden ersatzlos gestrichen: Sie werden als Sitzung
mit Status "cancelled" und Ausfallgrund angelegt (als "entfällt" sichtbar),
es wird nicht verschoben. Eine nachträglich eingetragene Pause streicht auch
schon angelegte, noch nicht eingeladene Termine (``cancel_meetings_in_exception``).

Erzeugt bis (Issue #871): Die Reihe merkt sich, bis zu welchem Solltermin sie
angelegt hat (``generated_until``). Ein gelöschter Termin kommt deshalb nicht
wieder; die Reihe setzt mit dem nächsten Termin fort.

Läuft periodisch als Zeitplan im Worker (apps/work/schedules.py, Issue #515) — analog
zum Erinnerungslauf (Issue #59) und Auto-Georef-Lauf.
"""

import logging
from datetime import datetime, timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

logger = logging.getLogger(__name__)

_SCHEDULE_LOCK_KEY = "faction:schedule:lock"
_SCHEDULE_LOCK_TIMEOUT = 10 * 60

DEFAULT_HORIZON_DAYS = 90


def _horizon_days() -> int:
    return max(1, int(getattr(settings, "FACTION_SCHEDULE_HORIZON_DAYS", DEFAULT_HORIZON_DAYS)))


# =============================================================================
# Terminberechnung je Wiederholungsregel
# =============================================================================


def _align_to_weekday(date, weekday):
    """Erstes Datum >= date mit dem gewünschten Wochentag."""
    return date + timedelta(days=(weekday - date.weekday()) % 7)


def _biweekly_anchor(schedule):
    """Ankertermin für 2-Wochen-Reihen (Parität ab Anlage der Reihe)."""
    created = timezone.localtime(schedule.created_at).date() if schedule.created_at else timezone.localdate()
    return _align_to_weekday(created, schedule.weekday)


def _nth_weekday_of_month(year, month, weekday, last=False):
    """Erster bzw. letzter Wochentag eines Monats."""
    import calendar

    if last:
        last_day = calendar.monthrange(year, month)[1]
        date = datetime(year, month, last_day).date()
        return date - timedelta(days=(date.weekday() - weekday) % 7)
    date = datetime(year, month, 1).date()
    return _align_to_weekday(date, weekday)


def occurrence_dates(schedule, from_date, to_date):
    """Solltermine der Reihe im Zeitraum [from_date, to_date] (aufsteigend)."""
    recurrence = schedule.recurrence
    dates = []

    if recurrence in ("weekly", "biweekly"):
        step = 7 if recurrence == "weekly" else 14
        current = _align_to_weekday(from_date, schedule.weekday)
        if recurrence == "biweekly":
            anchor = _biweekly_anchor(schedule)
            offset_days = (current - anchor).days % 14
            if offset_days:
                current += timedelta(days=14 - offset_days)
        while current <= to_date:
            if current >= from_date:
                dates.append(current)
            current += timedelta(days=step)
        return dates

    # Monatliche Reihen: "monthly" wird deterministisch wie "monthly_first"
    # behandelt (erster passender Wochentag im Monat)
    last = recurrence == "monthly_last"
    year, month = from_date.year, from_date.month
    while True:
        date = _nth_weekday_of_month(year, month, schedule.weekday, last=last)
        if date > to_date:
            break
        if date >= from_date:
            dates.append(date)
        month += 1
        if month > 12:
            month = 1
            year += 1
    return dates


def previous_occurrence(schedule, date):
    """Vorheriger Solltermin der Reihe vor dem gegebenen Termin."""
    recurrence = schedule.recurrence
    if recurrence == "weekly":
        return date - timedelta(days=7)
    if recurrence == "biweekly":
        return date - timedelta(days=14)
    last = recurrence == "monthly_last"
    year, month = date.year, date.month
    month -= 1
    if month < 1:
        month = 12
        year -= 1
    return _nth_weekday_of_month(year, month, schedule.weekday, last=last)


def _occurrence_start(schedule, date):
    """Aware-Beginn-Zeitpunkt eines Solltermins (Ortszeit der Installation, Sommerzeit inklusive)."""
    start = datetime.combine(date, schedule.time)
    if timezone.is_naive(start):
        start = timezone.make_aware(start, timezone.get_default_timezone())
    return start


# =============================================================================
# Ausfallregeln (modular)
# =============================================================================


def check_manual_exceptions(schedule, date, exceptions=None) -> str | None:
    """
    Regel 1: Manuelle Ausnahmen/Urlaubszeiträume.

    Returns:
        Ausfallgrund oder None, wenn der Termin stattfindet.
    """
    if exceptions is None:
        exceptions = list(schedule.exceptions.all())
    for exception in exceptions:
        if exception.exception_type in ("special", "deleted"):
            # Sondertermine sagen nichts ab; gelöschte Termine legt die Erzeugung gar nicht erst an
            continue
        if exception.covers(date):
            reason = exception.reason or "Manuelle Ausnahme"
            return f"Entfällt: {reason}"
    return None


def check_ris_rules(schedule, date, rules=None) -> str | None:
    """
    Regel 2: RIS-Regeln — nach einer Sitzung von Gremium X fällt die
    nächste Fraktionssitzung aus.

    Prüft, ob zwischen dem vorherigen Solltermin (exklusiv) und diesem
    Solltermin (inklusive) eine nicht abgesagte Sitzung eines der
    konfigurierten Gremien stattfindet.

    Returns:
        Ausfallgrund oder None, wenn der Termin stattfindet.
    """
    if rules is None:
        rules = list(schedule.suspension_rules.filter(is_active=True).select_related("ris_organization"))
    if not rules:
        return None

    from hub.ris import selectors as ris

    window_start = _occurrence_start(schedule, previous_occurrence(schedule, date))
    window_end = _occurrence_start(schedule, date)

    ris_meeting = ris.meetings_of_organizations(
        [rule.ris_organization_id for rule in rules],
        starts_after=window_start,
        starts_until=window_end,
        include_cancelled=False,
    ).first()
    if ris_meeting is None:
        return None

    org_names = {rule.ris_organization_id: rule.ris_organization.name for rule in rules}
    matched = next((org for org in ris_meeting.organizations.all() if org.id in org_names), None)
    name = org_names.get(matched.id) if matched else "RIS-Gremium"
    when = timezone.localtime(ris_meeting.start).strftime("%d.%m.%Y")
    return f"Entfällt nach Sitzung von {name} am {when}"


# Reihenfolge der modularen Ausfallregeln
CANCELLATION_RULES = [check_manual_exceptions, check_ris_rules]


def evaluate_cancellation(schedule, date, *, exceptions=None, rules=None) -> str | None:
    """Alle Ausfallregeln prüfen — erster Treffer gewinnt."""
    reason = check_manual_exceptions(schedule, date, exceptions=exceptions)
    if reason:
        return reason
    return check_ris_rules(schedule, date, rules=rules)


# =============================================================================
# Erzeugung
# =============================================================================


def deleted_occurrence_dates(exceptions) -> set:
    """Daten der gelöschten Termine einer Reihe (Ausnahmeart „Gelöscht“, Issue #1071)."""
    return {e.original_date for e in exceptions if e.exception_type == "deleted"}


def create_occurrence(schedule, date, *, exceptions=None, rules=None):
    """
    Einen Solltermin der Reihe anlegen, wie es der Erzeugungslauf tut: entfällt er nach den Ausfallregeln, als
    „Entfällt“ mit Grund, sonst geplant mit Nummer, Verkettung, Anwesenheiten, Genehmigungs-TOP und
    Standard-Tagesordnung. Prüft nicht, ob es den Termin schon gibt (das tut der Aufrufer).
    """
    from apps.work.faction.models import FactionAttendance, FactionMeeting
    from apps.work.faction.regeln import einstellungen

    organization = schedule.organization
    # Regeln der Sitzungsart der Reihe (Issue #1240): Organisation, darüber die Übersteuerung der Art
    faction_settings = einstellungen(schedule.meeting_type)
    start = _occurrence_start(schedule, date)
    reason = evaluate_cancellation(schedule, date, exceptions=exceptions, rules=rules)

    meeting_type = schedule.meeting_type
    meeting = FactionMeeting(
        organization=organization,
        # Sitzungsart der Reihe (Issue #1231): Nummer und vorherige Sitzung zählen nur innerhalb der Art
        meeting_type=meeting_type,
        schedule=schedule,
        scheduled_date=date,
        title=schedule.name,
        start=start,
        end=start + timedelta(minutes=schedule.duration_minutes or 120),
        location=schedule.default_location,
        is_virtual=bool(schedule.default_video_link),
        video_link=schedule.default_video_link,
        # Zu- und Absagen wie in der Reihe eingestellt (Issue #871, Standard aus)
        rsvp_enabled=schedule.rsvp_enabled,
        created_by=None,
    )

    if reason:
        # Ersatzlos gestrichen — als "entfällt" sichtbar, kein Verschieben
        meeting.status = "cancelled"
        meeting.cancellation_reason = reason[:300]
        meeting._audit_created_action = "auto_cancelled"
        meeting.save()
        return meeting

    meeting.status = "planned"
    meeting.meeting_number = FactionMeeting.get_next_meeting_number(organization, meeting_type)

    # Die vorherige Sitzung (der Termin davor, Issue #1295) setzt das Speichern über die Protokollkette (kette.py)
    meeting._audit_created_action = "generated"
    meeting.save()

    # Anwesenheiten für die Teilnehmenden der Art (Issue #1239, wie manuelle Anlage)
    from apps.work.faction.sitzungsarten import teilnehmende

    for member in teilnehmende(meeting_type):
        FactionAttendance.objects.create(meeting=meeting, membership=member, status="invited")

    # Automatischer erster TOP (Genehmigung TO/Protokoll)
    if faction_settings.get("auto_create_approval_item", True):
        from apps.work.faction.services import ProtocolApprovalService

        try:
            ProtocolApprovalService.auto_create_approval_item(meeting)
        except Exception:
            logger.exception("Genehmigungs-TOP konnte nicht erstellt werden (meeting=%s)", meeting.id)

    # Standard-Tagesordnung der Organisation (Issue #872), eigene Funktion in agenda.py
    from apps.work.faction.agenda import apply_standard_agenda

    try:
        apply_standard_agenda(meeting)
    except Exception:
        logger.exception("Standard-Tagesordnung konnte nicht übernommen werden (meeting=%s)", meeting.id)

    return meeting


def generate_meetings_for_schedule(schedule, now=None) -> dict:
    """
    Sitzungen einer Reihe im rollierenden Horizont erzeugen (idempotent).

    Returns:
        Statistik-Dict: created, cancelled, skipped
    """
    from apps.work.faction.models import FactionMeeting

    now = now or timezone.now()
    today = timezone.localtime(now, timezone.get_default_timezone()).date()
    horizon_end = today + timedelta(days=_horizon_days())

    stats = {"created": 0, "cancelled": 0, "skipped": 0}

    # Erzeugt bis (Issue #871): Solltermine bis generated_until sind schon angelegt worden.
    # Was danach gelöscht wurde, bleibt gelöscht – die Reihe beginnt hinter dem Wasserstand.
    from_date = today
    if schedule.generated_until is not None and schedule.generated_until >= today:
        from_date = schedule.generated_until + timedelta(days=1)
    if from_date > horizon_end:
        return stats

    exceptions = list(schedule.exceptions.all())
    rules = list(schedule.suspension_rules.filter(is_active=True).select_related("ris_organization"))
    existing_dates = set(
        FactionMeeting.objects.filter(schedule=schedule, scheduled_date__isnull=False).values_list(
            "scheduled_date", flat=True
        )
    )
    # Gelöschte Termine (Issue #1071) kommen nie wieder, auch wenn der Wasserstand nach einer Änderung neu beginnt
    deleted_dates = deleted_occurrence_dates(exceptions)

    for date in occurrence_dates(schedule, from_date, horizon_end):
        if date in existing_dates or date in deleted_dates:
            stats["skipped"] += 1
            continue

        start = _occurrence_start(schedule, date)
        if start <= now:
            # Heutige Termine, deren Beginn bereits verstrichen ist,
            # werden nicht mehr nachträglich erzeugt
            stats["skipped"] += 1
            continue

        meeting = create_occurrence(schedule, date, exceptions=exceptions, rules=rules)
        stats["cancelled" if meeting.status == "cancelled" else "created"] += 1

    # Wasserstand nur vorwärts und ohne save(): Die Änderungshistorie soll nicht stündlich die Reihe nennen
    from apps.work.faction.models import FactionMeetingSchedule

    FactionMeetingSchedule.objects.filter(pk=schedule.pk).filter(
        Q(generated_until__isnull=True) | Q(generated_until__lt=horizon_end)
    ).update(generated_until=horizon_end)
    schedule.generated_until = max(horizon_end, schedule.generated_until or horizon_end)

    return stats


def cancel_meetings_in_exception(exception, now=None) -> int:
    """
    Nachträglich eingetragene Pause (Issue #871): schon angelegte Termine im Zeitraum entfallen.

    Betrifft nur Termine der Reihe, die noch bevorstehen, nicht eingeladen sind und im Status
    Entwurf/Geplant stehen. Eingeladene Sitzungen sagt der Vorsitz selbst ab (die Eingeladenen sollen
    davon erfahren). Nur der Status wechselt; Tagesordnung und Notizen bleiben, die Absage lässt sich
    über den Status wieder zurücknehmen.

    Returns:
        Anzahl der Termine, die entfallen.
    """
    from apps.work.faction.models import FactionMeeting

    if exception.exception_type == "special":
        return 0
    now = now or timezone.now()
    end = exception.end_date or exception.original_date
    reason = f"Entfällt: {exception.reason or 'Manuelle Ausnahme'}"[:300]
    meetings = FactionMeeting.objects.filter(
        schedule=exception.schedule,
        scheduled_date__gte=exception.original_date,
        scheduled_date__lte=end,
        status__in=["draft", "planned"],
        invitation_sent=False,
        start__gt=now,
    )
    count = 0
    for meeting in meetings:
        meeting.status = "cancelled"
        meeting.cancellation_reason = reason
        meeting.save(update_fields=["status", "cancellation_reason", "updated_at"])
        count += 1
    return count


def cancel_meetings_by_ris_rules(schedule, now=None) -> int:
    """
    Nachträglich eingetragene RIS-Ausfallregel (Issue #896): schon angelegte Termine entfallen nach der Regel.

    Seit die Reihe ihre Termine sofort anlegt, gibt es sie meist schon, wenn die Regel dazukommt. Dieselben Grenzen
    wie bei Pausen (:func:`cancel_meetings_in_exception`): nur bevorstehende, nicht eingeladene Termine in
    Entwurf/Geplant; nur der Status wechselt, die Absage lässt sich über den Status wieder zurücknehmen.

    Returns:
        Anzahl der Termine, die entfallen.
    """
    from apps.work.faction.models import FactionMeeting

    now = now or timezone.now()
    rules = list(schedule.suspension_rules.filter(is_active=True).select_related("ris_organization"))
    meetings = FactionMeeting.objects.filter(
        schedule=schedule,
        scheduled_date__isnull=False,
        status__in=["draft", "planned"],
        invitation_sent=False,
        start__gt=now,
    )
    count = 0
    for meeting in meetings:
        reason = check_ris_rules(schedule, meeting.scheduled_date, rules=rules)
        if not reason:
            continue
        meeting.status = "cancelled"
        meeting.cancellation_reason = reason[:300]
        meeting.save(update_fields=["status", "cancellation_reason", "updated_at"])
        count += 1
    return count


def _schedule_lock_key(schedule_id) -> str:
    """Sperre je Reihe (Issue #896): Zeitplanlauf und sofortige Erzeugung schließen sich je Reihe aus."""
    return f"{_SCHEDULE_LOCK_KEY}:{schedule_id}"


def _generate_locked(schedule, now=None) -> dict | None:
    """
    Reihe unter ihrer Sperre erzeugen; ``None``, wenn sie gerade an anderer Stelle erzeugt wird.

    Den Wasserstand nach dem Sperren frisch lesen: Der Zeitplanlauf hält die Reihen seit seinem Beginn im Speicher.
    Mit altem Stand kämen inzwischen gelöschte Termine wieder (``generated_until``, Issue #871).
    """
    from django.core.cache import cache

    key = _schedule_lock_key(schedule.pk)
    if not cache.add(key, "1", timeout=_SCHEDULE_LOCK_TIMEOUT):
        return None
    try:
        schedule.refresh_from_db(fields=["generated_until"])
        return generate_meetings_for_schedule(schedule, now=now)
    finally:
        cache.delete(key)


def restore_occurrence(schedule, date, now=None):
    """
    Gelöschten Termin wieder anlegen (Issue #1071, „Wiederherstellen“), nachdem seine Ausnahme entfernt wurde.

    Nur für aktive Reihen, bevorstehende Solltermine im Horizont und wenn es den Termin nicht schon gibt; sonst
    ``None``. Unter der Sperre der Reihe wie die Erzeugung, damit nichts doppelt entsteht.
    """
    from django.core.cache import cache

    from apps.work.faction.models import FactionMeeting

    now = now or timezone.now()
    today = timezone.localtime(now, timezone.get_default_timezone()).date()
    if not schedule.is_active or not today <= date <= today + timedelta(days=_horizon_days()):
        return None
    if date not in occurrence_dates(schedule, date, date) or _occurrence_start(schedule, date) <= now:
        return None
    key = _schedule_lock_key(schedule.pk)
    if not cache.add(key, "1", timeout=_SCHEDULE_LOCK_TIMEOUT):
        return None
    try:
        if FactionMeeting.objects.filter(schedule=schedule, scheduled_date=date).exists():
            return None
        return create_occurrence(schedule, date)
    finally:
        cache.delete(key)


def approval_item_unchanged(meeting) -> bool:
    """
    Steht der Genehmigungs-TOP noch so da, wie Work ihn angelegt hat (Titel, Beschreibung, genehmigte Sitzung)? Nur
    dann darf Work ihn nach einer Verschiebung oder Neunummerierung neu beschriften (Issue #1071).
    """
    item = meeting.agenda_items.filter(is_approval_item=True).first()
    if item is None:
        return False
    title, description = meeting.approval_item_texts()
    current = item.get_description_decrypted() or ""
    return bool(
        item.title == title and current == description and item.approves_meeting_id == meeting.previous_meeting_id
    )


def renumber_upcoming(organization, now=None) -> int:
    """
    Nummern der künftigen, noch nicht eingeladenen Sitzungen nach Datum ordnen (Issue #1071), nach dem Bearbeiten
    einer Reihe oder dem Wiederherstellen eines Termins. Vergeben werden nur die Nummern, die diese Sitzungen schon
    haben (eingeladene und vergangene behalten ihre), und zwar je Sitzungsart für sich (Issue #1231). Unbearbeitete
    Genehmigungs-TOPs bekommen den neuen Titel (Platzhalter ``{nr}``). Liefert die Zahl der umnummerierten Sitzungen.
    """
    from itertools import groupby

    from django.db import transaction

    from apps.work.faction.models import FactionMeeting

    now = now or timezone.now()
    with transaction.atomic():
        meetings = list(
            FactionMeeting.objects.select_for_update()
            .filter(
                organization=organization,
                start__gt=now,
                invitation_sent=False,
                invitation_claimed_at__isnull=True,
                meeting_number__isnull=False,
                status__in=["draft", "planned", "cancelled"],
            )
            .order_by("meeting_type_id", "start", "created_at")
        )
        unchanged = {m.pk: approval_item_unchanged(m) for m in meetings}
        changed = 0
        for _meeting_type_id, group in groupby(meetings, key=lambda m: m.meeting_type_id):
            same_type = list(group)
            numbers = sorted(m.meeting_number for m in same_type)
            for meeting, number in zip(same_type, numbers, strict=True):
                if meeting.meeting_number == number:
                    continue
                meeting.meeting_number = number
                meeting.save(update_fields=["meeting_number", "updated_at"])
                changed += 1
        if changed:
            # Auch {nr_letzte_sitzung} der Folgesitzung kann sich geändert haben: alle unbearbeiteten neu beschriften
            # (frisch geladen, damit die vorherige Sitzung mit ihrer neuen Nummer zählt)
            for fresh in FactionMeeting.objects.filter(pk__in=[pk for pk, ok in unchanged.items() if ok]):
                if not approval_item_unchanged(fresh):
                    fresh.create_approval_agenda_item()
    return changed


def generate_meetings_now(schedule) -> dict | None:
    """
    Termine einer Reihe sofort erzeugen (Issue #896): nach dem Anlegen und nach Änderungen an der Reihe.

    Der stündliche Zeitplan bleibt für das Weiterrollen zuständig. Erzeugt er die Reihe gerade, übernimmt er das
    (dieselbe Sperre je Reihe, kein doppeltes Anlegen). Pausierte Reihen erzeugen nichts. Fehler werden nur
    protokolliert: Die Änderung an der Reihe ist gespeichert, der nächste Lauf holt die Termine nach.
    """
    from apps.work.faction.models import FactionMeetingSchedule

    try:
        # Gespeicherten Stand lesen: Nach dem Anlegen hält das Objekt die Formularwerte (Uhrzeit als Text)
        schedule = FactionMeetingSchedule.objects.select_related("organization").filter(pk=schedule.pk).first()
        if schedule is None or not schedule.is_active or not schedule.organization.is_active:
            return None
        return _generate_locked(schedule)
    except Exception:
        logger.exception("Sofortige Sitzungserzeugung fehlgeschlagen (schedule=%s)", schedule.pk)
        return None


def run_faction_schedule_pass(now=None) -> dict:
    """
    Periodischer Erzeugungslauf (Issue #61).

    Wird vom Zeitplan ``fraktionssitzungen_erzeugen`` (apps/work/schedules.py) aufgerufen —
    analog zum Erinnerungslauf. Ein Cache-Lock verhindert parallele Läufe.

    Returns:
        Statistik-Dict (schedules, created, cancelled bzw. skipped-Grund).
    """
    from django.core.cache import cache

    from apps.work.faction.models import FactionMeetingSchedule

    now = now or timezone.now()

    if not cache.add(_SCHEDULE_LOCK_KEY, "1", timeout=_SCHEDULE_LOCK_TIMEOUT):
        return {"skipped": "lock"}

    try:
        stats = {"schedules": 0, "created": 0, "cancelled": 0}
        schedules = FactionMeetingSchedule.objects.filter(is_active=True, organization__is_active=True).select_related(
            "organization"
        )
        for schedule in schedules:
            try:
                result = _generate_locked(schedule, now=now)
            except Exception:
                logger.exception("Sitzungserzeugung fehlgeschlagen (schedule=%s)", schedule.id)
                continue
            if result is None:
                # Die Reihe wird gerade sofort nach einer Änderung erzeugt (Issue #896)
                continue
            stats["schedules"] += 1
            stats["created"] += result["created"]
            stats["cancelled"] += result["cancelled"]

        # Protokollkette (Issue #1295): Bestand und alles, was am Speichern vorbei geändert wurde, in Ordnung bringen
        from apps.work.faction import kette

        stats["relinked"] = kette.alle_ordnen()

        if stats["created"] or stats["cancelled"]:
            logger.info(
                "Fraktions-Sitzungserzeugung: %d Reihe(n), %d erzeugt, %d entfallen",
                stats["schedules"],
                stats["created"],
                stats["cancelled"],
            )
        return stats
    finally:
        cache.delete(_SCHEDULE_LOCK_KEY)
