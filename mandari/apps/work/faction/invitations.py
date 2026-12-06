# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einladungslogik je Organisation (Issue #62).

Jede Organisation konfiguriert in den Fraktionseinstellungen:

- **Modus**: Opt-in (Teilnehmende melden sich AN — bisheriges Verhalten)
  oder Opt-out (Teilnehmende melden sich AB — beim Erstversand gelten alle
  eingeladenen Mitglieder als angemeldet/"Zugesagt" und können absagen).
- **Einladungsvorlauf**: frei wählbare Stundenzahl vor Sitzungsbeginn
  (z. B. 48 oder 72 Stunden).
- **Versandart**: automatisch (der periodische Lauf verschickt zum
  Vorlaufzeitpunkt) ODER nach Freigabe: Vorstand/Vorsitz werden rechtzeitig
  benachrichtigt (in-App UND E-Mail; Standard 24 h und nochmals 3 h vor dem
  geplanten Versandzeitpunkt; E-Mails je Typ in den
  Benachrichtigungseinstellungen abschaltbar). Der Versand erfolgt erst
  nach Klick "Freigeben".

Vertretung: Stellv. Vorsitz darf ohne formale Delegation direkt freigeben —
es wird schlicht auditiert, WER es war (Issue #66).

Baut auf dem vorhandenen Versand (Issue #59: ICS/PDF/Nachladung) und der
Sitzungserzeugung (Issue #61) auf; der periodische Lauf hängt wie
Erinnerungen/Erzeugung an einem Zeitplan im Worker (apps/work/schedules.py).

Automatik der Reihe (Issue #871):

- **Automatische Einladung zum festen Zeitpunkt** je Reihe (Standard aus), z. B. am letzten
  Freitag vor der Sitzung um 18 Uhr – ohne Freigabe und mit der Tagesordnung von diesem Zeitpunkt.
  Gerechnet wird in der Ortszeit der Installation (``TIME_ZONE``) samt Sommerzeit. Für Sitzungen
  ohne solche Reihe gelten Vorlauf und Versandart der Organisation unverändert.
- **Erinnerung zum Eintragen von TOPs** (Organisationseinstellung, Standard aus): eine Mail an alle,
  die TOPs eintragen oder vorschlagen dürfen, eine einstellbare Zahl Stunden vor dem geplanten Versand.
- **Genau einmal:** Erinnerung und Erstversand werden vor dem Senden in der Datenbank beansprucht
  (bedingtes UPDATE); ein zweiter Lauf oder Worker findet nichts mehr. Scheitert der Versand als
  Ganzes, wird der Anspruch zurückgegeben und der nächste Lauf versucht es erneut. Wird der Prozess
  mitten im Erstversand beendet, gibt der Einladungslauf den hängenden Anspruch nach
  ``INVITATION_CLAIM_STALE_MINUTES`` frei (mit Warnung im Log) und versendet erneut.
"""

import logging
from datetime import datetime, timedelta

from django.conf import settings as django_settings
from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

_INVITATION_LOCK_KEY = "faction:invitation:lock"
_INVITATION_LOCK_TIMEOUT = 10 * 60

# Rollennamen, die als "Vorstand/Vorsitz" gelten (Freigabe + Bestätigungen)
BOARD_ROLE_NAMES = ("Fraktionsvorsitz", "Stellv. Vorsitz")

INVITATION_MODES = ("opt_in", "opt_out")
INVITATION_DISPATCH_MODES = ("automatic", "approval")

INVITATION_DEFAULTS = {
    "invitation_mode": "opt_in",
    "invitation_lead_hours": 72,
    "invitation_dispatch": "automatic",
    # Erinnerung zum Eintragen von TOPs (Issue #871): Stunden vor dem geplanten Einladungsversand
    "agenda_reminder_enabled": False,
    "agenda_reminder_hours": 24,
    # Erinnerung an die Sitzung (Issue #59, einstellbar seit #1071): Standard an, 48 Stunden vor Beginn
    "meeting_reminder_enabled": True,
    "meeting_reminder_hours": 48,
}

# Wer TOPs eintragen oder vorschlagen darf, bekommt die TOP-Erinnerung
AGENDA_REMINDER_PERMISSIONS = ("agenda.create", "agenda.propose", "agenda.manage", "faction.manage")

# Freigabe-Hinweise: Standardvorlauf vor dem geplanten Versandzeitpunkt
RELEASE_NOTICE_FIRST_HOURS = 24
RELEASE_NOTICE_FINAL_HOURS = 3

# TOP-Erinnerung höchstens zwei Wochen vor dem geplanten Versand
AGENDA_REMINDER_MAX_HOURS = 24 * 14

# Erinnerung an die Sitzung höchstens zwei Wochen vor Beginn
MEETING_REMINDER_MAX_HOURS = 24 * 14

# Ein Anspruch auf den Erstversand, der so lange nicht abgeschlossen ist, gilt als hängend (Prozess beendet)
INVITATION_CLAIM_STALE_MINUTES = 30

#: Ergebnis von ``dispatch_invitations``, wenn das Abonnement ``benachrichtigung`` Mails und Hinweise übernimmt
#: (Issue #529): Die Zahl der Mails steht erst nach dem Auftrag im Versandergebnis je Person
IM_HINTERGRUND = -1
#: Grund im Versandergebnis, wenn der Auftrag die Einladungen nicht versenden konnte (Issue #529)
IM_HINTERGRUND_GESCHEITERT = "Der Versand im Hintergrund ist fehlgeschlagen. Bitte erneut einladen."


# =============================================================================
# Einstellungen + Vorstand/Vorsitz
# =============================================================================


def get_invitation_settings(ziel) -> dict:
    """
    Einladungs-Einstellungen (mit Defaults) einer Sitzung oder Sitzungsart, je Art übersteuerbar (Issue #1240); mit
    einer Organisation die der Organisation selbst.
    """
    from .regeln import einstellungen

    faction_settings = einstellungen(ziel)
    result = dict(INVITATION_DEFAULTS)

    mode = faction_settings.get("invitation_mode")
    if mode in INVITATION_MODES:
        result["invitation_mode"] = mode

    dispatch = faction_settings.get("invitation_dispatch")
    if dispatch in INVITATION_DISPATCH_MODES:
        result["invitation_dispatch"] = dispatch

    try:
        lead = int(faction_settings.get("invitation_lead_hours", result["invitation_lead_hours"]))
        result["invitation_lead_hours"] = max(1, min(lead, 24 * 60))
    except (TypeError, ValueError):
        pass

    result["agenda_reminder_enabled"] = faction_settings.get("agenda_reminder_enabled") is True
    try:
        hours = int(faction_settings.get("agenda_reminder_hours", result["agenda_reminder_hours"]))
        result["agenda_reminder_hours"] = max(1, min(hours, AGENDA_REMINDER_MAX_HOURS))
    except (TypeError, ValueError):
        pass

    result["meeting_reminder_enabled"] = faction_settings.get("meeting_reminder_enabled", True) is not False
    try:
        hours = int(faction_settings.get("meeting_reminder_hours", result["meeting_reminder_hours"]))
        result["meeting_reminder_hours"] = max(1, min(hours, MEETING_REMINDER_MAX_HOURS))
    except (TypeError, ValueError):
        pass

    return result


def fixed_dispatch_at(start: datetime, weekday: int, at_time) -> datetime:
    """
    Letzter Zeitpunkt „Wochentag, Uhrzeit“ vor Sitzungsbeginn (Issue #871).

    Gerechnet in der Ortszeit der Installation (``TIME_ZONE``), damit „freitags 18 Uhr“ auch über
    die Zeitumstellung hinweg 18 Uhr Ortszeit bleibt. Fällt der Zeitpunkt auf den Sitzungstag und
    liegt nicht vor dem Beginn, gilt derselbe Wochentag eine Woche früher.
    """
    tz = timezone.get_default_timezone()
    local_start = timezone.localtime(start, tz)
    day = local_start.date() - timedelta(days=(local_start.weekday() - weekday) % 7)
    candidate = timezone.make_aware(datetime.combine(day, at_time), tz)
    if candidate >= start:
        candidate = timezone.make_aware(datetime.combine(day - timedelta(days=7), at_time), tz)
    return candidate


def auto_invite_schedule(meeting):
    """Reihe der Sitzung, wenn sie automatisch zum festen Zeitpunkt einlädt (Issue #871), sonst ``None``."""
    if meeting.schedule_id is None:
        return None
    schedule = meeting.schedule
    return schedule if schedule.auto_invite_ready else None


def invitation_dispatch_at(meeting, settings: dict | None = None):
    """Geplanter Versandzeitpunkt: fester Zeitpunkt der Reihe, sonst Sitzungsbeginn minus Vorlauf."""
    schedule = auto_invite_schedule(meeting)
    if schedule is not None:
        return fixed_dispatch_at(meeting.start, schedule.auto_invite_weekday, schedule.auto_invite_time)
    settings = settings or get_invitation_settings(meeting)
    return meeting.start - timedelta(hours=settings["invitation_lead_hours"])


def dispatches_automatically(meeting, settings: dict | None = None) -> bool:
    """
    Geht die Einladung zum Versandzeitpunkt ohne weiteren Klick raus?

    Ja bei einer Reihe mit automatischer Einladung (auch im Freigabe-Modus der Organisation), bei
    Versandart „automatisch“ und nach erteilter Freigabe.
    """
    if auto_invite_schedule(meeting) is not None:
        return True
    settings = settings or get_invitation_settings(meeting)
    return settings["invitation_dispatch"] == "automatic" or meeting.invitation_released_at is not None


def _vorstandsrollen(organization) -> list:
    """Kennungen der Rollen Vorstand/Vorsitz der Organisation (Namen verschlüsselt, #1695: Vergleich nach dem Laden)."""
    return [rolle.pk for rolle in organization.roles.all() if str(rolle.name) in BOARD_ROLE_NAMES]


def get_board_members(organization):
    """
    Aktive Mitglieder der Rollen Vorstand/Vorsitz (Freigabe-Empfänger).

    Fallback: Gibt es keine Mitglieder mit Vorstands-Rolle, gelten die
    Mitglieder mit faction.invite als Freigabe-Berechtigte.
    """
    memberships = list(
        organization.memberships.filter(is_active=True, roles__in=_vorstandsrollen(organization))
        .select_related("user")
        .distinct()
    )
    if memberships:
        return memberships

    from apps.common.permissions import PermissionChecker

    fallback = []
    for membership in organization.memberships.filter(is_active=True).select_related("user"):
        if PermissionChecker(membership).has_permission("faction.invite"):
            fallback.append(membership)
    return fallback


def is_board_member(membership) -> bool:
    """Gehört das Mitglied zu Vorstand/Vorsitz (inkl. stellv. Vorsitz)?"""
    if membership is None or not membership.is_active:
        return False
    # Rollennamen verschlüsselt (#1695): Vergleich nach dem Laden
    return any(str(rolle.name) in BOARD_ROLE_NAMES for rolle in membership.roles.all())


def can_release_invitations(membership) -> bool:
    """
    Darf das Mitglied den Einladungsversand freigeben?

    Vorstand/Vorsitz (inkl. stellv. Vorsitz — ohne formale Delegation)
    oder Mitglieder mit faction.invite.
    """
    if membership is None:
        return False
    return is_board_member(membership) or membership.has_permission("faction.invite")


def can_confirm_attendance(membership) -> bool:
    """
    Darf das Mitglied Teilnahmen final bestätigen (Issue #67)?

    Die Rolle Vorstand/Vorsitz — der stellv. Vorsitz darf ohne formale
    Delegation direkt bestätigen (dokumentiert wird nur, wer es war).
    Fallback: Sind keine Vorstands-Rollen besetzt, genügt faction.manage.
    """
    if membership is None or not membership.is_active:
        return False
    if is_board_member(membership):
        return True
    has_board = membership.organization.memberships.filter(
        is_active=True, roles__in=_vorstandsrollen(membership.organization)
    ).exists()
    return not has_board and membership.has_permission("faction.manage")


# =============================================================================
# Versand (zentral — wendet den Opt-in/Opt-out-Modus an)
# =============================================================================


def dispatch_invitations(meeting, *, update: bool = False, actor=None, aus_der_anfrage: bool = False) -> int:
    """
    Einladungen zentral versenden (Issue #62).

    Erstversand: verschickt an alle Eingeladenen; im Opt-out-Modus gelten
    danach alle angeschriebenen Mitglieder als angemeldet ("Zugesagt") und
    können weiterhin absagen. Setzt die Versand-Metadaten der Sitzung.

    Aktualisierung (update=True): wie bisher — der Aufrufer erhöht die
    ICS-SEQUENCE selbst (siehe FactionActionView._invite).

    ``aus_der_anfrage`` (Befehl „Einladen“, Freigabe; Issue #529): Mit ``WORK_NOTIFICATION_SUBSCRIPTION=aktiv``
    entsteht nur das Ereignis ``work.factionmeeting.invited`` (``actor`` löst aus), in derselben Transaktion wie die
    Angaben der Sitzung; das Abonnement ``benachrichtigung`` versendet Mails und Hinweise als Auftrag im Worker, das
    Ergebnis ist :data:`IM_HINTERGRUND`, die Anmeldung im Opt-out-Modus folgt nach dem Versand im Auftrag. Mit
    ``schatten`` entsteht das Ereignis nach dem bisherigen Weg (``apps.work.faction.ereignisse``).

    Returns:
        Anzahl versendeter E-Mails bzw. :data:`IM_HINTERGRUND`.
    """
    from . import ereignisse
    from .services import FactionMeetingEmailService

    settings = get_invitation_settings(meeting)
    if aus_der_anfrage and ereignisse.aktiv():
        with transaction.atomic():
            ereignisse.eingeladen(meeting, update=update, actor=actor)
            if not update:
                # Die Anmeldung im Opt-out-Modus folgt im Auftrag; der Merker hält fest, dass sie aussteht
                meeting.invitation_registration_pending = (
                    settings["invitation_mode"] == "opt_out" and meeting.rsvp_enabled
                )
                _als_eingeladen_vermerken(meeting)
        return IM_HINTERGRUND

    vorher = timezone.now()
    service = FactionMeetingEmailService()
    sent_count = service.send_invitations(meeting, update=update, invitation_mode=settings["invitation_mode"])

    # In-App-Benachrichtigung an die Angeschriebenen (Issue #70) — die
    # E-Mail mit ICS/PDF ging bereits separat raus, daher send_email=False
    _notify_invitations(meeting, update=update)

    if not update:
        opt_out_anmelden(meeting, settings)
        _als_eingeladen_vermerken(meeting)
    elif _anmeldung_faellig(meeting):
        # Auftrag des Erstversands gescheitert, danach zurück auf den bisherigen Weg geschaltet
        opt_out_anmelden(meeting, settings, bis=meeting.invitation_sent_at)

    if aus_der_anfrage:
        # Nur im Schatten geschrieben: nach dem bisherigen Weg, mit dem Zeitpunkt davor
        ereignisse.eingeladen(meeting, update=update, actor=actor, occurred_at=vorher)
    return sent_count


def _als_eingeladen_vermerken(meeting) -> None:
    """Sitzung als eingeladen vermerken, mit dem Merker der ausstehenden Anmeldung (auf dem bisherigen Weg aus)."""
    meeting.invitation_sent = True
    meeting.invitation_sent_at = timezone.now()
    if meeting.status in ("draft", "planned"):
        meeting.status = "invited"
    meeting.save(
        update_fields=[
            "invitation_sent",
            "invitation_sent_at",
            "status",
            "invitation_registration_pending",
            "updated_at",
        ]
    )


def opt_out_anmelden(meeting, settings: dict | None = None, *, bis=None) -> None:
    """
    Opt-out nach dem Erstversand: alle eingeladenen Mitglieder gelten als angemeldet – nur mit Zu- und Absagen
    (Issue #871); ohne sie bleibt die Teilnahme offen, bis die Anwesenheit erfasst wird.

    ``bis`` (Versand als Auftrag): nur Teilnahmen, die bis dahin angelegt waren. Später Nachgetragene meldet der
    Einladungslauf nach ihrer eigenen Einladung an (:func:`apps.work.faction.teilnahme.nachzuegler_einladen`).
    """
    from .services import invitation_attendances

    settings = settings or get_invitation_settings(meeting)
    if settings["invitation_mode"] == "opt_out" and meeting.rsvp_enabled:
        teilnahmen = invitation_attendances(meeting)
        if bis is not None:
            teilnahmen = teilnahmen.filter(created_at__lte=bis)
        _anmelden(teilnahmen)


def einladung_im_auftrag(meeting_id, *, update: bool, seit, schluessel: str) -> int:
    """
    Einladung bzw. Aktualisierung als Auftrag versenden (Issue #529, Auftrag aus dem Abonnement ``benachrichtigung``
    zu ``work.factionmeeting.invited``): Mails wie beim bisherigen Weg, danach beim Erstversand die Anmeldung im
    Opt-out-Modus. Wer die aktuelle Fassung der Einladung (``invitation_sequence``) schon bekam, bekommt sie nicht
    noch einmal (siehe :meth:`~apps.work.faction.services.FactionMeetingEmailService.empfaenger`); eine abgesagte oder
    gelöschte Sitzung bekommt keine mehr. Liefert die Zahl der Mails.

    Ist der Auftrag des Erstversands gescheitert, steht die Sitzung trotzdem auf „eingeladen“, und das erneute Einladen
    läuft als Aktualisierung. Solange der Merker ``invitation_registration_pending`` steht, holt diese die Anmeldung im
    Opt-out-Modus nach, wie sie der Erstversand gemacht hätte: für alle beim Erstversand Eingeladenen, die noch offen
    sind. Gespeicherte Zu- und Absagen bleiben, wie sie sind. Der Merker wird nur einmal gelöscht; danach meldet keine
    Aktualisierung mehr jemanden an.
    """
    from .models import FactionMeeting
    from .services import FactionMeetingEmailService, _record_invitation_result

    meeting = (
        FactionMeeting.objects.select_related("organization", "meeting_type", "schedule")
        .filter(pk=meeting_id, organization__is_active=True)
        .exclude(status="cancelled")
        .first()
    )
    if meeting is None:
        return 0
    settings = get_invitation_settings(meeting)
    service = FactionMeetingEmailService()
    try:
        gesendet = service.send_invitations(
            meeting, update=update, invitation_mode=settings["invitation_mode"], seit=seit, schluessel=schluessel
        )
    except Exception:
        # Versand als Ganzes gescheitert (etwa die Tagesordnung als PDF): Ohne Vermerk stünde im Versandergebnis
        # nichts, und die Anfrage hat schon „wird versendet“ gemeldet
        for attendance in service.empfaenger(meeting, update=update, seit=seit):
            _record_invitation_result(attendance, error=IM_HINTERGRUND_GESCHEITERT)
        raise
    # Auch ein Erstversand ohne Merker (vor dem Feld eingereiht) meldet wie bisher an
    if _anmeldung_faellig(meeting) or not update:
        opt_out_anmelden(meeting, settings, bis=meeting.invitation_sent_at)
    return gesendet


def _anmeldung_faellig(meeting) -> bool:
    """
    Löscht den Merker ``invitation_registration_pending`` (Issue #529); wahr nur für den Aufruf, der ihn gelöscht hat.
    Wer ihn löscht, meldet im Opt-out-Modus an, auch die Aktualisierung nach einem gescheiterten Erstversand.
    """
    from .models import FactionMeeting

    return bool(
        FactionMeeting.objects.filter(pk=meeting.pk, invitation_registration_pending=True).update(
            invitation_registration_pending=False
        )
    )


def _anmelden(teilnahmen) -> None:
    """Opt-out: als angemeldet („Zugesagt“) speichern, einzeln, damit der Verlauf es festhält."""
    for attendance in teilnahmen:
        attendance.status = "confirmed"
        attendance.save(update_fields=["status", "updated_at"])


def offene_erinnern_im_auftrag(meeting_id, *, seit, schluessel: str) -> int:
    """
    „Offene erinnern“ als Auftrag (Issue #529, zu ``work.factionmeeting.rsvp_reminded``): an alle Eingeladenen ohne
    Rückmeldung, die seit dem Ereignis (``seit``) noch nicht erinnert wurden; nichts mehr, wenn die Sitzung abgesagt
    ist oder begonnen hat. Liefert die Zahl der Mails.
    """
    from .models import FactionMeeting
    from .services import FactionMeetingEmailService

    meeting = (
        FactionMeeting.objects.select_related("organization")
        .filter(
            pk=meeting_id, organization__is_active=True, status__in=("planned", "invited"), start__gt=timezone.now()
        )
        .first()
    )
    if meeting is None:
        return 0
    gesendet, _nicht = FactionMeetingEmailService().send_rsvp_reminder(meeting, seit=seit, schluessel=schluessel)
    return gesendet


def dispatch_invitations_once(meeting, now=None, *, actor=None, aus_der_anfrage: bool = False) -> int | None:
    """
    Erstversand genau einmal (Issue #871): beansprucht den Versand vor dem Senden in der Datenbank.

    Der Anspruch trägt seinen Zeitpunkt (``invitation_claimed_at``). Endet der Prozess zwischen Anspruch
    und Abschluss, gibt der Einladungslauf ihn nach ``INVITATION_CLAIM_STALE_MINUTES`` frei. ``actor`` und
    ``aus_der_anfrage`` wie bei :func:`dispatch_invitations`.

    Returns:
        Anzahl versendeter E-Mails (bzw. :data:`IM_HINTERGRUND`), ``None`` wenn schon ein anderer Lauf oder Klick
        verschickt hat.
    """
    from .models import FactionMeeting

    status_vorher = meeting.status
    claimed = FactionMeeting.objects.filter(pk=meeting.pk, invitation_sent=False).update(
        invitation_sent=True, invitation_claimed_at=now or timezone.now()
    )
    if not claimed:
        return None
    # Stand nach dem Anspruch lesen: Hat jemand die Sitzung inzwischen verschoben oder abgesagt (etwa der
    # Rhythmuswechsel der Reihe, der die Termine dabei sperrt), gilt der neue Stand, nicht der beim Aufruf geladene
    meeting.refresh_from_db()
    if meeting.status == "cancelled" and status_vorher != "cancelled":
        FactionMeeting.objects.filter(pk=meeting.pk, invitation_sent_at__isnull=True).update(
            invitation_sent=False, invitation_claimed_at=None
        )
        return None
    try:
        return dispatch_invitations(meeting, actor=actor, aus_der_anfrage=aus_der_anfrage)
    except Exception:
        # Versand als Ganzes gescheitert (z. B. PDF): Anspruch zurückgeben, der nächste Lauf versucht es erneut
        FactionMeeting.objects.filter(pk=meeting.pk, invitation_sent_at__isnull=True).update(
            invitation_sent=False, invitation_claimed_at=None
        )
        raise


def release_stale_invitation_claims(now) -> int:
    """
    Hängende Ansprüche auf den Erstversand freigeben (Issue #871).

    Hängend heißt: beansprucht vor mehr als ``INVITATION_CLAIM_STALE_MINUTES`` Minuten, aber nie
    abgeschlossen (``invitation_sent_at`` leer, Status noch „Entwurf“ oder „Geplant“) – der Prozess
    wurde etwa beim Deploy oder wegen Speichermangels beendet. Ohne Freigabe bliebe die Sitzung ohne
    Einladung stehen, weil der Lauf nur unversandte Sitzungen betrachtet. Nach der Freigabe versendet
    der Lauf erneut an alle Eingeladenen; wer vor dem Abbruch schon eine Mail bekam, erhält sie doppelt.
    Ansprüche aus Versionen vor diesem Feld (``invitation_claimed_at`` leer) bleiben unberührt.

    Returns:
        Anzahl freigegebener Ansprüche.
    """
    from .models import FactionMeeting

    stale = FactionMeeting.objects.filter(
        invitation_sent=True,
        invitation_sent_at__isnull=True,
        invitation_claimed_at__lt=now - timedelta(minutes=INVITATION_CLAIM_STALE_MINUTES),
        status__in=["draft", "planned"],
        start__gt=now,
    )
    released = 0
    for meeting_id, claimed_at in stale.values_list("pk", "invitation_claimed_at"):
        # Bedingt: nur genau diesen Anspruch zurückgeben, falls der Versand doch noch abschließt
        if FactionMeeting.objects.filter(
            pk=meeting_id, invitation_sent_at__isnull=True, invitation_claimed_at=claimed_at
        ).update(invitation_sent=False, invitation_claimed_at=None):
            logger.warning(
                "Einladungsversand nicht abgeschlossen (meeting=%s, beansprucht %s): Anspruch freigegeben, "
                "der Lauf versendet erneut",
                meeting_id,
                claimed_at.isoformat(),
            )
            released += 1
    return released


def _claim_timestamp(meeting, field: str, now) -> bool:
    """Zeitstempel ``field`` setzen, falls noch leer (bedingtes UPDATE); True, wenn dieser Aufruf ihn bekam."""
    from .models import FactionMeeting

    claimed = FactionMeeting.objects.filter(pk=meeting.pk, **{f"{field}__isnull": True}).update(**{field: now})
    if claimed:
        setattr(meeting, field, now)
    return bool(claimed)


def _release_timestamp(meeting, field: str, now) -> None:
    """Anspruch zurückgeben (nur den eigenen Zeitstempel)."""
    from .models import FactionMeeting

    FactionMeeting.objects.filter(pk=meeting.pk, **{field: now}).update(**{field: None})
    setattr(meeting, field, None)


# =============================================================================
# Erinnerung zum Eintragen von TOPs (Issue #871)
# =============================================================================


def agenda_reminder_recipients(meeting) -> list:
    """Eingeladene Mitglieder (ohne Gäste und Absagen), die TOPs eintragen oder vorschlagen dürfen."""
    attendances = (
        meeting.attendances.filter(membership__isnull=False, membership__is_active=True, membership__is_guest=False)
        .exclude(status="declined")
        .select_related("membership__user", "membership__organization")
    )
    recipients = []
    for attendance in attendances:
        membership = attendance.membership
        if any(membership.has_permission(code) for code in AGENDA_REMINDER_PERMISSIONS):
            recipients.append(membership)
    return recipients


def send_agenda_reminder(meeting, dispatch_at) -> int:
    """
    Erinnerung zum Eintragen von TOPs verschicken (über den Versandweg der Organisation).

    Die Mail nennt die bisherige Tagesordnung – den nichtöffentlichen Teil nur für Vereidigte – und den
    geplanten Versand der Einladung.

    Returns:
        Anzahl versendeter E-Mails.
    """
    from apps.common import mail
    from apps.common.email import render_email

    from .services import FactionMeetingEmailService
    from .visibility import can_view_internal

    meeting_url = FactionMeetingEmailService().get_meeting_url(meeting)
    active = meeting.agenda_items.filter(proposal_status="active", parent__isnull=True).order_by("order", "number")
    public_items = list(active.filter(visibility="public"))
    internal_items = list(active.filter(visibility="internal"))
    local_dispatch = timezone.localtime(dispatch_at, timezone.get_default_timezone())

    sent = 0
    for membership in agenda_reminder_recipients(meeting):
        user = membership.user
        if not user.email:
            continue
        context = {
            "meeting": meeting,
            "organization": meeting.organization,
            "user": user,
            "dispatch_at": local_dispatch,
            "public_agenda_items": public_items,
            "internal_agenda_items": internal_items if can_view_internal(membership) else [],
            "meeting_url": meeting_url,
        }
        try:
            html_body, text_body = render_email("work/faction/email/agenda_reminder.html", context)
            if mail.send(
                kind="work.fraktion.top_erinnerung",
                organization=meeting.organization,
                subject=f"TOPs eintragen: {meeting.title}",
                body=text_body,
                html_body=html_body,
                to=[user.email],
                fail_silently=True,
            ):
                sent += 1
        except Exception:
            # Eine Adresse darf die übrigen nicht aufhalten; das Log nennt keine Empfänger
            logger.exception("TOP-Erinnerung nicht versendet (meeting=%s)", meeting.id)
    return sent


def _notify_invitations(meeting, *, update: bool, nur_bis=None, **optionen) -> list:
    """
    In-App-Benachrichtigung für den Einladungsversand (Issue #70).

    Gleicher Empfängerkreis wie der E-Mail-Versand: beim Erstversand alle
    Eingeladenen, bei Aktualisierungen alle, die nicht abgesagt haben. ``nur_bis``: nur Teilnahmen, die bis dahin
    angelegt waren (Abonnement ``benachrichtigung``: später Nachgetragene erreicht der Einladungslauf); ``optionen``
    (``event_key``, ``direct_since``) gibt das Abonnement mit.
    """
    from .services import invitation_attendances

    attendances = invitation_attendances(meeting, update=update)
    if nur_bis is not None:
        attendances = attendances.filter(created_at__lte=nur_bis)
    return _notify_attendances(meeting, attendances.select_related("membership__user"), update=update, **optionen)


def _notify_attendances(meeting, attendances, *, update: bool, **optionen) -> list:
    """In-App-Hinweis zur Einladung an die Mitglieder dieser Teilnahmen (auch für Nachgetragene, Issue #1288).

    Ohne Mail: Die förmliche Einladung mit Tagesordnung und Kalendereintrag geht eigens raus. Eine Vertretung bekommt
    den Hinweis wie bisher mit Mail, auch aus dem Abonnement ``benachrichtigung`` (Issue #529). ``optionen``
    (``event_key``, ``direct_since``, ``send_email``) gibt das Abonnement mit; ``send_email`` gilt dabei nur für die
    Vertretung (im Schatten keine Mail).
    """
    vertretung_mail = optionen.pop("send_email", True)
    try:
        from apps.work.notifications.models import NotificationType
        from apps.work.notifications.services import NotificationHub

        recipients = [a.membership for a in attendances if a.membership_id]
        if not recipients:
            return []

        local_start = timezone.localtime(meeting.start)
        when = local_start.strftime("%d.%m.%Y %H:%M")
        title = "Aktualisierte Einladung" if update else "Einladung zur Fraktionssitzung"
        message = f'"{meeting.title}" am {when} Uhr.'
        if meeting.location:
            message += f" Ort: {meeting.location}."

        return NotificationHub.send_bulk(
            recipients=recipients,
            notification_type=NotificationType.FACTION_INVITATION,
            title=title,
            message=message,
            link=f"/work/{meeting.organization.slug}/faction/{meeting.id}/",
            metadata={"meeting_id": str(meeting.id), "update": update},
            send_email=False,
            vertretung_mail=vertretung_mail,
            **optionen,
        )
    except Exception:
        # Benachrichtigungen dürfen den Versand niemals zum Scheitern bringen
        logger.exception("In-App-Benachrichtigung zum Einladungsversand fehlgeschlagen (meeting=%s)", meeting.id)
        return []


def change_notice_recipients(meeting, *, date_changed: bool) -> list:
    """
    Wer von der Änderung einer eingeladenen Sitzung erfährt (Issue #1227): eingeladene aktive Mitglieder ohne
    Gastzugänge (sie erhalten auch keine Einladung). Ändert sich der Termin, auch wer abgesagt hat – am neuen Termin
    kann es passen; sonst wie bei der aktualisierten Einladung alle außer Absagen.
    """
    attendances = meeting.attendances.filter(
        membership__isnull=False, membership__is_active=True, membership__is_guest=False
    )
    if not date_changed:
        attendances = attendances.exclude(status="declined")
    return [a.membership for a in attendances.select_related("membership__user")]


def notify_invitees_of_change(
    meeting, series_name: str, before: str, changes: list[str], *, date_changed: bool, actor=None, **optionen
) -> list:
    """
    Eingeladene über die Änderung einer Sitzung durch ihre Reihe informieren (Issue #1227): In-App-Benachrichtigung
    und E-Mail über den Benachrichtigungsweg (Art „Fraktionssitzung aktualisiert“, je Person in den
    Benachrichtigungseinstellungen abschaltbar, Ruhezeiten und Sammelmails wie dort eingestellt; Vertretung bei
    Abwesenheit). Die Nachricht nennt Reihe, bisherigen Termin und die Änderungen – Angaben der Sitzung selbst, nie
    Inhalte von TOPs, also auch nichts Nichtöffentliches. Zu- und Absagen bleiben stehen; ändert sich der Termin, bittet
    die Nachricht, sie zu prüfen.

    ``optionen`` (``event_key``, ``send_email``, ``direct_since``) gibt das Abonnement ``benachrichtigung`` mit
    (Issue #529, ``work.factionmeeting.rescheduled``).

    Returns:
        Die angelegten Benachrichtigungen (ohne Vertretungen).
    """
    from apps.work.notifications.models import NotificationType
    from apps.work.notifications.services import NotificationHub

    recipients = change_notice_recipients(meeting, date_changed=date_changed)
    if not recipients or not changes:
        return []
    message = f"Die Sitzungsreihe „{series_name}“ wurde geändert. Für die Sitzung am {before} gilt jetzt: "
    message += "; ".join(changes) + "."
    if date_changed:
        if meeting.rsvp_enabled:
            message += " Bitte prüfen Sie Ihre Zu- oder Absage; sie bleibt bestehen, bis Sie sie ändern."
        else:
            message += " Bitte prüfen Sie, ob Sie zum neuen Termin teilnehmen können."
    return NotificationHub.send_bulk(
        recipients=recipients,
        notification_type=NotificationType.FACTION_MEETING_UPDATED,
        title=f"Sitzung geändert: {meeting.title}"[:255],
        message=message,
        link=f"/work/{meeting.organization.slug}/faction/{meeting.id}/",
        actor=actor,
        metadata={"meeting_id": str(meeting.id), "reihe": True, "termin": date_changed},
        **{"send_email": True, **optionen},
    )


#: Ergebnis von :func:`release_invitations`: freigegeben, versendet wird zum geplanten Zeitpunkt
FREIGEGEBEN = "freigegeben"
#: Ergebnis von :func:`release_invitations`: freigegeben und gleich versendet (bzw. gerade von einem anderen Lauf)
FREIGEGEBEN_VERSENDET = "versendet"
#: Ergebnis von :func:`release_invitations`: freigegeben, das Abonnement ``benachrichtigung`` versendet gleich im
#: Worker (Issue #529); ob alles rausging, steht erst danach im Versandergebnis
FREIGEGEBEN_IM_HINTERGRUND = "im_hintergrund"


def release_invitations(meeting, membership) -> str | None:
    """
    Einladungsversand freigeben (Freigabe-Modus, Issue #62).

    Auditiert über den Feldwechsel, WER freigegeben hat. Liegt der geplante
    Versandzeitpunkt bereits in der Vergangenheit, wird sofort versendet —
    sonst verschickt der periodische Lauf zum Vorlaufzeitpunkt.

    Returns:
        ``None``, wenn die Freigabe nicht möglich war, sonst :data:`FREIGEGEBEN`, :data:`FREIGEGEBEN_VERSENDET` oder
        :data:`FREIGEGEBEN_IM_HINTERGRUND` (Versand als Auftrag gestartet, Issue #529).
    """
    if meeting.invitation_sent or meeting.invitation_released_at is not None:
        return None
    if meeting.status not in ("draft", "planned"):
        return None

    meeting.invitation_released_at = timezone.now()
    meeting.invitation_released_by = membership
    meeting.save(update_fields=["invitation_released_at", "invitation_released_by", "updated_at"])

    settings = get_invitation_settings(meeting)
    if timezone.now() < invitation_dispatch_at(meeting, settings):
        return FREIGEGEBEN
    if dispatch_invitations_once(meeting, actor=membership, aus_der_anfrage=True) == IM_HINTERGRUND:
        return FREIGEGEBEN_IM_HINTERGRUND
    meeting.refresh_from_db(fields=["invitation_sent"])
    return FREIGEGEBEN_VERSENDET if meeting.invitation_sent else FREIGEGEBEN


# =============================================================================
# Freigabe-Hinweise an Vorstand/Vorsitz
# =============================================================================


def _send_release_notice(meeting, dispatch_at, *, final: bool) -> int:
    """
    Freigabe-Hinweis an Vorstand/Vorsitz (in-App UND E-Mail).

    E-Mails sind je Typ individuell in den Benachrichtigungseinstellungen
    abschaltbar (NotificationPreference). Versand über den konfigurierten
    Weg der Organisation (Issue #65).
    """
    from apps.work.notifications.models import NotificationPreference, NotificationType
    from apps.work.notifications.services import NotificationHub

    organization = meeting.organization
    # Sitzungsarten (Issue #1239): nur, wer die Sitzung sehen darf
    from .sitzungsarten import nur_sichtbar

    board = nur_sichtbar(meeting, get_board_members(organization))
    if not board:
        logger.warning("Keine Freigabe-Berechtigten für Organisation %s gefunden", organization.slug)
        return 0

    local_dispatch = timezone.localtime(dispatch_at)
    when = local_dispatch.strftime("%d.%m.%Y %H:%M")
    stage = "in Kürze" if final else "bald"
    title = "Einladungsversand wartet auf Freigabe"
    message = (
        f'Die Einladungen zur Sitzung "{meeting.title}" sollen {stage} versendet werden '
        f"(geplant: {when} Uhr). Bitte den Versand freigeben."
    )
    link = f"/work/{organization.slug}/faction/{meeting.id}/"

    sent = 0
    for membership in board:
        # In-App immer; E-Mail separat über den Organisations-Versandweg,
        # damit die Einstellung je Organisation greift (Issue #65)
        NotificationHub.send(
            recipient=membership,
            notification_type=NotificationType.FACTION_INVITATION_RELEASE,
            title=title,
            message=message,
            link=link,
            metadata={"meeting_id": str(meeting.id), "dispatch_at": dispatch_at.isoformat(), "final": final},
            send_email=False,
        )

        prefs, _created = NotificationPreference.objects.get_or_create(membership=membership)
        if not prefs.is_type_enabled(NotificationType.FACTION_INVITATION_RELEASE, "email"):
            continue
        user = membership.user
        if not user.email:
            continue

        from apps.common import mail

        body = "\n".join(
            [
                f"Hallo {user.first_name or user.email},",
                "",
                message,
                "",
                f"Zur Sitzung: {getattr(django_settings, 'SITE_URL', '').rstrip('/')}{link}",
                "",
                f"Viele Grüße,\n{organization.name}",
            ]
        )
        try:
            # Versand über den konfigurierten Weg der Organisation (Issue #65)
            if mail.send(
                kind="work.fraktion.freigabe",
                organization=organization,
                subject=f"Freigabe erforderlich: {meeting.title}",
                body=body,
                to=[user.email],
                fail_silently=True,
            ):
                sent += 1
        except Exception:
            logger.exception("Freigabe-Hinweis-E-Mail fehlgeschlagen (meeting=%s)", meeting.id)

    return sent


# =============================================================================
# Periodischer Einladungslauf (Zeitplan im Worker)
# =============================================================================


def run_faction_invitation_pass(now=None) -> dict:
    """
    Periodischer Einladungslauf (Issues #62, #871).

    - Versandart "automatic": Einladungen werden zum konfigurierten
      Vorlaufzeitpunkt automatisch versendet (einmalig je Sitzung).
    - Reihe mit automatischer Einladung: Versand zum festen Zeitpunkt der
      Reihe, ohne Freigabe (auch im Freigabe-Modus der Organisation).
    - Versandart "approval": Vorstand/Vorsitz erhalten 24 h und 3 h vor dem
      geplanten Versandzeitpunkt einen Freigabe-Hinweis (je einmal);
      versendet wird erst nach Freigabe.
    - TOP-Erinnerung (falls eingeschaltet): einmal je Sitzung im Fenster vor
      dem geplanten Versand.

    Ein Cache-Lock verhindert parallele Läufe (mehrere Worker/Prozesse); den
    Erstversand und die TOP-Erinnerung sichert zusätzlich ein Anspruch in der
    Datenbank ab (genau einmal).

    Returns:
        Statistik-Dict (dispatched, notices, agenda_reminders bzw. skipped-Grund).
    """
    from django.core.cache import cache

    from .models import FactionMeeting

    now = now or timezone.now()

    if not cache.add(_INVITATION_LOCK_KEY, "1", timeout=_INVITATION_LOCK_TIMEOUT):
        return {"skipped": "lock"}

    try:
        stats = {
            "meetings": 0,
            "dispatched": 0,
            "notices": 0,
            "agenda_reminders": 0,
            "released_claims": release_stale_invitation_claims(now),
            "late_invitations": 0,
        }
        meetings = FactionMeeting.objects.filter(
            status__in=["draft", "planned"],
            invitation_sent=False,
            start__gt=now,
            organization__is_active=True,
        ).select_related("organization", "schedule", "meeting_type")

        for meeting in meetings:
            settings = get_invitation_settings(meeting)
            dispatch_at = invitation_dispatch_at(meeting, settings)

            if _agenda_reminder_due(meeting, settings, dispatch_at, now) and _claim_timestamp(
                meeting, "agenda_reminder_sent_at", now
            ):
                try:
                    sent = send_agenda_reminder(meeting, dispatch_at)
                except Exception:
                    # Erneut versuchen im nächsten Lauf; die Einladung selbst soll davon nicht abhängen
                    logger.exception("TOP-Erinnerung fehlgeschlagen (meeting=%s)", meeting.id)
                    _release_timestamp(meeting, "agenda_reminder_sent_at", now)
                else:
                    from .audit import log_event

                    log_event("agenda_reminder_sent", meeting, is_internal=False, changes={"empfaenger": sent})
                    stats["agenda_reminders"] += 1

            if dispatches_automatically(meeting, settings):
                if now >= dispatch_at:
                    try:
                        sent_count = dispatch_invitations_once(meeting, now=now)
                    except Exception:
                        logger.exception("Automatischer Einladungsversand fehlgeschlagen (meeting=%s)", meeting.id)
                        continue
                    if sent_count is None:
                        continue
                    stats["meetings"] += 1
                    stats["dispatched"] += 1
                continue

            # Freigabe-Modus ohne Freigabe: Hinweise an Vorstand/Vorsitz
            # (höchstens ein Hinweis je Lauf — der 3-h-Hinweis hat Vorrang)
            if meeting.release_notice_final_sent_at is None and now >= dispatch_at - timedelta(
                hours=RELEASE_NOTICE_FINAL_HOURS
            ):
                _send_release_notice(meeting, dispatch_at, final=True)
                meeting.release_notice_final_sent_at = now
                if meeting.release_notice_first_sent_at is None:
                    # 24-h-Hinweis entfällt, wenn der 3-h-Hinweis bereits fällig ist
                    meeting.release_notice_first_sent_at = now
                    meeting.save(
                        update_fields=["release_notice_final_sent_at", "release_notice_first_sent_at", "updated_at"]
                    )
                else:
                    meeting.save(update_fields=["release_notice_final_sent_at", "updated_at"])
                stats["meetings"] += 1
                stats["notices"] += 1
            elif meeting.release_notice_first_sent_at is None and now >= dispatch_at - timedelta(
                hours=RELEASE_NOTICE_FIRST_HOURS
            ):
                _send_release_notice(meeting, dispatch_at, final=False)
                meeting.release_notice_first_sent_at = now
                meeting.save(update_fields=["release_notice_first_sent_at", "updated_at"])
                stats["meetings"] += 1
                stats["notices"] += 1

        # Nach dem Erstversand Nachgetragene (neue Mitglieder, Issue #1288) bekommen ihre Einladung einzeln
        try:
            from .teilnahme import nachzuegler_einladen

            stats["late_invitations"] = nachzuegler_einladen(now)
        except Exception:
            logger.exception("Einladung für Nachgetragene fehlgeschlagen")

        if stats["dispatched"] or stats["notices"] or stats["agenda_reminders"] or stats["late_invitations"]:
            logger.info(
                "Fraktions-Einladungslauf: %d versendet, %d Freigabe-Hinweis(e), %d TOP-Erinnerung(en), "
                "%d Einladung(en) an Nachgetragene",
                stats["dispatched"],
                stats["notices"],
                stats["agenda_reminders"],
                stats["late_invitations"],
            )
        return stats
    finally:
        cache.delete(_INVITATION_LOCK_KEY)


def _agenda_reminder_due(meeting, settings: dict, dispatch_at, now) -> bool:
    """TOP-Erinnerung fällig: eingeschaltet, noch nicht versandt und im Fenster vor dem geplanten Versand."""
    if not settings["agenda_reminder_enabled"] or meeting.agenda_reminder_sent_at is not None:
        return False
    return dispatch_at - timedelta(hours=settings["agenda_reminder_hours"]) <= now < dispatch_at
