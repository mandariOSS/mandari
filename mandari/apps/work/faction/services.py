# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Services for faction meeting functionality.

Includes:
- FactionMeetingEmailService: Email invitations and reminders
- AgendaProposalService: Handle agenda item proposals from Sachkundige Bürger*innen
- ProtocolApprovalService: Manage protocol approval workflow
"""

import logging
from collections.abc import Callable
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.template.loader import render_to_string
from django.utils import timezone

from apps.common.email import render_email
from apps.common.feldverschluesselung import fuer_update, verschluesseln
from apps.common.ical import build_ics_event
from apps.common.pdf import html_to_pdf
from apps.work.pdf_bilder import inline_remote_images

logger = logging.getLogger(__name__)

# Erinnerungen: Vorlauf vor Sitzungsbeginn und Lock gegen parallele Läufe
FACTION_REMINDER_WINDOW_HOURS = 48
_REMINDER_LOCK_KEY = "faction:reminder:lock"
_REMINDER_LOCK_TIMEOUT = 10 * 60


def invitation_attendances(meeting, *, update: bool = False):
    """
    Teilnahmen, an die eine Einladung geht (Mail und In-App): Erstversand an alle Eingeladenen,
    Aktualisierung an alle außer Absagen – jeweils nur aktive Mitglieder. Beim Deaktivieren bleiben
    die Teilnahmen an schon angelegten Sitzungen stehen; sie dürfen keine Einladung mehr auslösen.
    """
    attendances = meeting.attendances.filter(membership__isnull=False, membership__is_active=True)
    if update:
        return attendances.exclude(status="declined")
    return attendances.filter(status="invited")


def not_sent_invitation_count(meeting, *, update: bool = False) -> int:
    """
    Wie viele Einladungen des letzten Versands nicht rausgingen, für die Meldung nach dem Versand (Issue #855). Eine
    Aktualisierung zählt nur ihre Empfänger: Der alte Fehler einer Person, die inzwischen abgesagt hat, gehört nicht dazu.
    """
    attendances = invitation_attendances(meeting, update=True) if update else meeting.attendances.all()
    return attendances.exclude(invitation_error="").count()


def invitation_agenda(meeting, *, include_internal: bool) -> tuple[list, list]:
    """
    TOPs der Einladungsmail in der Reihenfolge der Tagesordnung, als flache Listen.

    Unterpunkte (TOP 3.1, 3.2 …) stehen direkt unter ihrem TOP, auch wenn sie erst nach den übrigen
    TOPs angelegt wurden und deshalb eine höhere ``order`` haben. Sichtbarkeit wie im Tagesordnungs-PDF:
    im öffentlichen Teil NÖ-Unterpunkte nur mit ``include_internal``, den NÖ-Teil nur mit ``include_internal``.
    """
    from .visibility import visible_children

    top_level = (
        meeting.agenda_items.filter(proposal_status="active", parent__isnull=True)
        .prefetch_related("children")
        .order_by("order", "number")
    )
    public_items: list = []
    internal_items: list = []
    for item in top_level:
        if item.visibility == "public":
            target, children = public_items, visible_children(item, include_internal=include_internal)
        elif include_internal:
            target, children = internal_items, visible_children(item, include_internal=True)
        else:
            continue
        target.append(item)
        target.extend(child for child in children if child.proposal_status == "active")
    return public_items, internal_items


def _invitation_error_text(error: Exception, address: str) -> str:
    """Grund, warum eine Einladung nicht rausging, als Satz für das Versandergebnis (ohne Interna des Servers)."""
    import smtplib

    if isinstance(error, smtplib.SMTPRecipientsRefused):
        return f"Der Mailserver hat die Adresse {address} abgelehnt."
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return "Der Mailserver hat die Anmeldung abgelehnt. Bitte den E-Mail-Versand in den Einstellungen prüfen."
    if isinstance(error, (smtplib.SMTPException, OSError)):
        return "Der Mailserver war nicht erreichbar oder hat den Versand abgelehnt."
    return "Der Versand ist fehlgeschlagen."


def _record_invitation_result(
    attendance, *, error: str = "", without_internal: bool = False, fassung: int | None = None
) -> None:
    """
    Versandergebnis der Einladung je Person speichern (Issue #1071): Zeitpunkt der Übergabe an den Mailversand oder
    der Grund, warum nichts rausging. Gilt jeweils für den letzten Versand (Erstversand oder Aktualisierung).

    ``fassung`` (ICS-SEQUENCE der versandten Einladung, Issue #529): Nach einer Übergabe merkt sich die Teilnahme die
    neueste Fassung, die sie bekommen hat; eine ältere, später übergebene Fassung setzt sie nicht zurück.
    """
    from django.db.models import F, Value
    from django.db.models.functions import Coalesce, Greatest

    from .models import FactionAttendance

    werte = {
        "invitation_mailed_at": None if error else timezone.now(),
        "invitation_error": error[:300],
        "invitation_without_internal": without_internal and not error,
    }
    neueste = not error and fassung is not None
    try:
        # Der Grund ist verschlüsselt (#1695): update() ruft pre_save nicht auf
        aenderung = fuer_update(attendance, werte)
        if neueste:
            aenderung["invitation_mailed_sequence"] = Greatest(
                Coalesce(F("invitation_mailed_sequence"), Value(fassung)), Value(fassung)
            )
        FactionAttendance.objects.filter(pk=attendance.pk).update(**aenderung)
    except Exception:
        # Das Ergebnis ist eine Anzeige; ein Fehler beim Speichern darf den Versand nicht abbrechen
        logger.exception("Versandergebnis der Einladung nicht gespeichert (attendance=%s)", attendance.pk)
        return
    for feld, wert in werte.items():
        setattr(attendance, feld, wert)
    if neueste:
        bisher = attendance.invitation_mailed_sequence
        attendance.invitation_mailed_sequence = fassung if bisher is None else max(bisher, fassung)


def _record_reminder_result(attendance, *, error: str = "", sitzung: bool = False) -> None:
    """
    Ergebnis einer Erinnerung je Person (Issue #1071), wie beim Versand der Einladung: an die offene Rückmeldung
    bzw. (``sitzung``) an die Sitzung selbst.
    """
    from .models import FactionAttendance

    if sitzung:
        zeit, grund = "reminder_mailed_at", "reminder_error"
    else:
        zeit, grund = "rsvp_reminder_mailed_at", "rsvp_reminder_error"
    werte = {zeit: None if error else timezone.now(), grund: error[:300]}
    try:
        FactionAttendance.objects.filter(pk=attendance.pk).update(**fuer_update(attendance, werte))
    except Exception:
        logger.exception("Ergebnis der Erinnerung nicht gespeichert (attendance=%s)", attendance.pk)
        return
    for feld, wert in werte.items():
        setattr(attendance, feld, wert)


class TestmailError(Exception):
    """Testmail der Einladung nicht verschickt; die Meldung ist ein Satz für die Oberfläche."""


class FactionMeetingEmailService:
    """
    Service for sending faction meeting emails (Issue #59).

    Einladungen auf dem Niveau der Session-Ladungen mit den geteilten
    Bausteinen aus apps/common:
    - ICS-Kalenderanhang (SEQUENCE wird bei Aktualisierungen erhöht)
    - Tagesordnungs-PDF getrennt Ö/NÖ (Nicht-Vereidigte erhalten nur Ö)
    - Deep-Link zur Sitzung + RSVP-Hinweis
    - Aktualisierungs-/Nachladungsversand nach TO-Änderungen
    - Erinnerungen ~48 h vor Sitzungsbeginn (einmalig je Sitzung)
    """

    # -- Bausteine -------------------------------------------------------

    def get_meeting_url(self, meeting) -> str:
        """Deep-Link zur Sitzungsansicht im Work-Portal."""
        base = getattr(settings, "SITE_URL", "").rstrip("/")
        return f"{base}/work/{meeting.organization.slug}/faction/{meeting.id}/"

    def build_meeting_ics(self, meeting, sequence: int | None = None) -> bytes:
        """ICS-Kalenderanhang (gemeinsamer Baustein apps/common/ical.py)."""
        description_parts = []
        if meeting.description:
            description_parts.append(meeting.description)
        if meeting.video_link:
            description_parts.append(f"Video-Link: {meeting.video_link}")
        description_parts.append(f"Sitzung im Work-Portal: {self.get_meeting_url(meeting)}")

        return build_ics_event(
            uid=f"faction-meeting-{meeting.pk}@mandari",
            summary=meeting.title,
            start=meeting.start,
            end=meeting.end,
            description="\n".join(description_parts),
            location=meeting.location or ("Online" if meeting.is_virtual else ""),
            organizer_name=meeting.organization.name,
            sequence=meeting.invitation_sequence if sequence is None else sequence,
        )

    def build_agenda_pdf(self, meeting, *, include_internal: bool) -> bytes:
        """
        Tagesordnungs-PDF (gemeinsamer Baustein apps/common/pdf.py).

        Args:
            include_internal: NÖ-Teil aufnehmen (nur für Vereidigte mit
                Berechtigung für den nicht-öffentlichen Teil)
        """
        public_items = (
            meeting.agenda_items.filter(visibility="public", proposal_status="active", parent__isnull=True)
            .prefetch_related("children")
            .order_by("order", "number")
        )
        internal_items = []
        if include_internal:
            internal_items = (
                meeting.agenda_items.filter(visibility="internal", proposal_status="active", parent__isnull=True)
                .prefetch_related("children")
                .order_by("order", "number")
            )

        from .visibility import visible_children

        # Unterpunkte: im öffentlichen Teil ohne NÖ-Unterpunkte, außer in der internen Fassung
        for item in public_items:
            item.visible_children = visible_children(item, include_internal=include_internal)
        for item in internal_items:
            item.visible_children = visible_children(item, include_internal=True)

        context = {
            "meeting": meeting,
            "organization": meeting.organization,
            "public_agenda_items": public_items,
            "internal_agenda_items": internal_items,
            "include_internal": include_internal,
            "generated_at": timezone.localtime(),
        }
        html = render_to_string("work/faction/pdf/agenda.html", context)
        return html_to_pdf(inline_remote_images(html))

    def _include_internal(self, membership) -> bool:
        """NÖ-Teil nur für Vereidigte — zentrale Sichtbarkeitsfunktion (Issue #64)."""
        from .visibility import can_view_internal

        return can_view_internal(membership)

    # -- Einladungen -----------------------------------------------------

    def send_invitations(
        self,
        meeting,
        *,
        update: bool = False,
        invitation_mode: str = "opt_in",
        seit=None,
        schluessel: str | None = None,
    ) -> int:
        """
        Send invitation emails to all invited members.

        Args:
            update: Aktualisierung/Nachladung nach TO-Änderungen — geht an
                alle Mitglieder, die nicht abgesagt haben (ICS-SEQUENCE
                wurde vom Aufrufer bereits erhöht)
            invitation_mode: Opt-in/Opt-out je Organisation (Issue #62) —
                steuert nur den Hinweistext (im Opt-out-Modus gilt man als
                angemeldet und sagt bei Bedarf ab)
            seit: Versand als Auftrag (Issue #529), siehe :meth:`empfaenger`
            schluessel: Idempotenzschlüssel des Versands; je Person ergänzt um Teilnahme und Fassung (Postausgang)

        Versandt wird die Fassung ``meeting.invitation_sequence`` (vor Tagesordnung und Kalenderdatei gelesen, deren
        Inhalt also mindestens so neu ist); jede Teilnahme merkt sich die Fassung, die sie bekommen hat.

        Returns the count of successfully sent emails.
        """
        fassung = meeting.invitation_sequence
        attendances = self.empfaenger(meeting, update=update, seit=seit)

        # PDF-Varianten nur einmal erzeugen (Ö-only und vollständig) + ICS
        pdf_public = self.build_agenda_pdf(meeting, include_internal=False)
        pdf_full = self.build_agenda_pdf(meeting, include_internal=True)
        ics_bytes = self.build_meeting_ics(meeting)

        sent_count = 0
        for attendance in attendances:
            if self._send_invitation_email(
                meeting,
                attendance,
                pdf_public=pdf_public,
                pdf_full=pdf_full,
                ics_bytes=ics_bytes,
                update=update,
                invitation_mode=invitation_mode,
                # Mit der Fassung: Die Wiederholung eines Auftrags nach einer Aktualisierung verschickt die neue
                # Fassung, statt sie im Postausgang als schon verschickt zu überspringen
                schluessel=f"{schluessel}:{attendance.pk}:{fassung}" if schluessel else None,
                fassung=fassung,
            ):
                sent_count += 1

        return sent_count

    @staticmethod
    def empfaenger(meeting, *, update: bool = False, seit=None):
        """
        Teilnahmen, an die eine Einladung geht; Gastzugänge (nur freigegebene Dokumente) erhalten keine.

        ``seit`` (Versand als Auftrag, Issue #529): Wer die Fassung ``meeting.invitation_sequence`` oder eine neuere
        schon bekam (Wiederholung des Auftrags, bisheriger Weg beim Umschalten, Auftrag einer späteren Aktualisierung),
        bekommt sie nicht noch einmal; eine neuere, noch nicht zugestellte Fassung geht immer raus. Teilnahmen ohne
        gemerkte Fassung (Versand vor diesem Feld) zählen wie bisher nach dem Zeitpunkt: seit ``seit`` angeschrieben.
        Beim Erstversand gehen die Mails an alle, die beim Ereignis eingeladen waren: auch an die, die seitdem über den
        Hinweis in Work zu- oder abgesagt haben (beim bisherigen Weg kamen Mail und Hinweis zusammen), außer an
        Absagen, und nicht an später Nachgetragene (die schreibt der Einladungslauf an).
        """
        from django.db.models import Q

        if seit is not None and not update:
            attendances = (
                meeting.attendances.filter(membership__isnull=False, membership__is_active=True)
                .filter(Q(status="invited") | Q(responded_at__gte=seit))
                .exclude(status="declined")
            )
            if meeting.invitation_sent_at is not None:
                attendances = attendances.filter(created_at__lte=meeting.invitation_sent_at)
        else:
            attendances = invitation_attendances(meeting, update=update)
        if seit is not None:
            attendances = attendances.exclude(
                Q(invitation_mailed_sequence__gte=meeting.invitation_sequence)
                | Q(invitation_mailed_sequence__isnull=True, invitation_mailed_at__gte=seit)
            )
        return attendances.exclude(membership__is_guest=True).select_related("membership__user")

    def _send_invitation_email(
        self,
        meeting,
        attendance,
        *,
        pdf_public,
        pdf_full,
        ics_bytes,
        update=False,
        invitation_mode="opt_in",
        schluessel: str | None = None,
        fassung: int | None = None,
    ) -> bool:
        """Send a single invitation email (mit ICS- und Tagesordnungs-Anhang).

        ``fassung``: ICS-SEQUENCE der versandten Einladung, ohne Angabe die der Sitzung (Issue #529).
        """
        if fassung is None:
            fassung = meeting.invitation_sequence
        user = attendance.membership.user
        if not user.email:
            logger.warning(f"Skipping invitation for user {user.id} - no email address")
            _record_invitation_result(attendance, error="Keine E-Mail-Adresse hinterlegt.")
            return False

        # NÖ-Teil nur für Vereidigte mit entsprechender Berechtigung
        include_internal = self._include_internal(attendance.membership)
        subject, text_content, html_content = self._invitation_content(
            meeting, user, include_internal=include_internal, update=update, invitation_mode=invitation_mode
        )

        try:
            # Versand über den Weg der Organisation – eigenes SMTP oder mandari-Standard (Issue #65);
            # Tagesordnung (ggf. mit NÖ-Teil) liegt bis zum Versand mit ihrem Schlüssel verschlüsselt
            from apps.common import mail

            uebergeben = mail.send(
                kind="work.fraktion.einladung",
                organization=meeting.organization,
                subject=subject,
                body=text_content,
                html_body=html_content,
                to=[user.email],
                attachments=[
                    ("tagesordnung.pdf", pdf_full if include_internal else pdf_public, "application/pdf"),
                    ("sitzung.ics", ics_bytes, "text/calendar"),
                ],
                idempotency_key=schluessel,
                fail_silently=False,
            )
            if not uebergeben:
                _record_invitation_result(attendance, error="Keine gültige E-Mail-Adresse hinterlegt.")
                return False
            logger.info(f"Invitation sent to {user.email} for meeting {meeting.id} (update={update})")
            _record_invitation_result(attendance, without_internal=not include_internal, fassung=fassung)
            return True
        except Exception as e:
            logger.error(f"Failed to send invitation to {user.email}: {e}")
            _record_invitation_result(attendance, error=_invitation_error_text(e, user.email))
            return False

    def _invitation_content(
        self, meeting, user, *, include_internal: bool, update: bool = False, invitation_mode: str | None = None
    ) -> tuple[str, str, str | None]:
        """Betreff, Text und HTML der Einladung an ``user`` (auch für die Testmail, Issue #1071)."""
        if invitation_mode is None:
            from .invitations import get_invitation_settings

            invitation_mode = get_invitation_settings(meeting)["invitation_mode"]
        public_items, internal_items = invitation_agenda(meeting, include_internal=include_internal)

        meeting_url = self.get_meeting_url(meeting)
        context = {
            "meeting": meeting,
            "user": user,
            "organization": meeting.organization,
            "public_agenda_items": public_items,
            "internal_agenda_items": internal_items,
            "is_sworn_in": include_internal,
            "is_update": update,
            "invitation_mode": invitation_mode,
            "is_opt_out": invitation_mode == "opt_out",
            # Zu- und Absagen nur, wenn für die Sitzung eingeschaltet (Issue #871)
            "rsvp_enabled": meeting.rsvp_enabled,
            "meeting_url": meeting_url,
        }

        subject = f"Aktualisierte Einladung: {meeting.title}" if update else f"Einladung: {meeting.title}"

        try:
            html_content, text_content = render_email("work/faction/email/invitation.html", context)
        except Exception as e:
            logger.error(f"Failed to render email template: {e}")
            # Fall back to simple text
            html_content = None
            text_content = self._get_simple_invitation_text(
                meeting,
                user,
                public_items,
                internal_items,
                meeting_url=meeting_url,
                update=update,
                opt_out=invitation_mode == "opt_out",
                rsvp=meeting.rsvp_enabled,
            )
        return subject, text_content, html_content

    def _get_simple_invitation_text(
        self,
        meeting,
        user,
        public_items=None,
        internal_items=None,
        meeting_url="",
        update=False,
        opt_out=False,
        rsvp=False,
    ) -> str:
        """Generate simple text fallback for invitation email."""
        intro = (
            "die Tagesordnung der folgenden Fraktionssitzung wurde aktualisiert:"
            if update
            else "du bist zur folgenden Fraktionssitzung eingeladen:"
        )
        # Ortszeit und deutsche Wochentags-/Monatsnamen – unabhängig von der gerade aktiven Sprache
        from django.utils import translation
        from django.utils.formats import date_format

        local_start = timezone.localtime(meeting.start)
        with translation.override("de"):
            datum = date_format(local_start, "l, d. F Y")
        lines = [
            f"Hallo {user.first_name or user.email},",
            "",
            intro,
            "",
            f"{meeting.title}",
            f"Datum: {datum}",
            f"Uhrzeit: {local_start:%H:%M} Uhr",
        ]

        if meeting.location:
            lines.append(f"Ort: {meeting.location}")

        if meeting.video_link:
            lines.append(f"Video-Link: {meeting.video_link}")

        if meeting_url:
            lines.append(f"Sitzung im Work-Portal: {meeting_url}")

        # Add agenda items
        if public_items:
            lines.extend(["", "TAGESORDNUNG", ""])
            for item in public_items:
                zusatz = " (nicht-öffentlich)" if item.visibility == "internal" else ""
                lines.append(f"TOP {item.number}: {item.title}{zusatz}")

        if internal_items:
            lines.extend(["", "NICHT-ÖFFENTLICHER TEIL", ""])
            for item in internal_items:
                lines.append(f"TOP {item.number}: {item.title}")

        if rsvp:
            rsvp_line = (
                "Du bist angemeldet. Falls du nicht teilnehmen kannst, sage bitte in der Sitzungsansicht ab (Absagen)."
                if opt_out
                else "Bitte sage direkt in der Sitzungsansicht zu oder ab (Zusagen/Absagen)."
            )
            lines.extend(["", rsvp_line])
        lines.extend(
            [
                "",
                "Viele Grüße,",
                f"{meeting.organization.name}",
            ]
        )

        return "\n".join(lines)

    # -- Erinnerungen ----------------------------------------------------

    def send_reminder(self, meeting, hours_before: int = 24) -> int:
        """
        Erinnerung verschicken: mit Zu- und Absagen an Zusagen und Vielleicht-Antworten, ohne sie
        (Issue #871) an alle eingeladenen Mitglieder außer Gästen und Absagen.

        Returns the count of successfully sent emails.
        """
        # Nur aktive Mitglieder: Teilnahmen an schon angelegten Sitzungen bleiben beim Deaktivieren stehen
        active = meeting.attendances.filter(membership__isnull=False, membership__is_active=True)
        if meeting.rsvp_enabled:
            recipients = active.filter(status__in=["confirmed", "tentative"])
        else:
            recipients = active.filter(membership__is_guest=False).exclude(status__in=["declined", "absent", "excused"])
        # Wer schon an diese Sitzung erinnert wurde, bekommt keine zweite Erinnerung (Issue #1071)
        attendances = list(recipients.filter(reminder_mailed_at__isnull=True).select_related("membership__user"))
        sent_count = 0

        for attendance in attendances:
            if self._send_reminder_email(meeting, attendance, hours_before, sitzung=True):
                sent_count += 1

        # In-App-Erinnerung (Issue #70) — E-Mail ging bereits separat raus
        self._notify_reminder(meeting, attendances, hours_before)

        return sent_count

    def _notify_reminder(self, meeting, attendances, hours_before: int) -> None:
        """In-App-Benachrichtigung zur Sitzungserinnerung (Issue #70)."""
        try:
            from apps.work.notifications.models import NotificationType
            from apps.work.notifications.services import NotificationHub

            recipients = [a.membership for a in attendances]
            if not recipients:
                return

            local_start = timezone.localtime(meeting.start)
            NotificationHub.send_bulk(
                recipients=recipients,
                notification_type=NotificationType.FACTION_MEETING_REMINDER,
                title="Erinnerung: Fraktionssitzung",
                message=(
                    f'"{meeting.title}" beginnt in etwa {hours_before} Stunden '
                    f"({local_start.strftime('%d.%m.%Y %H:%M')} Uhr)."
                ),
                link=f"/work/{meeting.organization.slug}/faction/{meeting.id}/",
                metadata={"meeting_id": str(meeting.id), "hours_before": hours_before},
                send_email=False,
            )
        except Exception:
            logger.exception("In-App-Erinnerung fehlgeschlagen (meeting=%s)", meeting.id)

    def _send_reminder_email(
        self,
        meeting,
        attendance,
        hours_before: int,
        *,
        offen: bool = False,
        sitzung: bool = False,
        schluessel: str | None = None,
    ) -> bool:
        """
        Eine Erinnerung senden. ``offen``: Erinnerung an die fehlende Rückmeldung („Offene erinnern“, Issue #1071);
        ``sitzung``: Erinnerung an die Sitzung (Erinnerungslauf). In beiden Fällen wird das Ergebnis je Person
        festgehalten wie beim Versand der Einladung.
        """
        festhalten = offen or sitzung
        user = attendance.membership.user
        if not user.email:
            if festhalten:
                _record_reminder_result(attendance, error="Keine E-Mail-Adresse hinterlegt.", sitzung=sitzung)
            return False

        context = {
            "meeting": meeting,
            "user": user,
            "organization": meeting.organization,
            "attendance": attendance,
            "hours_before": hours_before,
            "rueckmeldung_offen": offen,
            "meeting_url": self.get_meeting_url(meeting),
        }

        if offen:
            subject = f"Bitte um Rückmeldung: {meeting.title}"
        else:
            subject = f"Erinnerung: {meeting.title} in {hours_before} Stunden"

        try:
            html_content, text_content = render_email("work/faction/email/reminder.html", context)
        except Exception:
            # Fall back to simple text
            html_content = None
            text_content = (
                f"Erinnerung: Zu {meeting.title} fehlt noch deine Rückmeldung."
                if offen
                else f"Erinnerung: {meeting.title} findet in {hours_before} Stunden statt."
            )

        try:
            # Versand über den Weg der Organisation (Issue #65)
            from apps.common import mail

            uebergeben = mail.send(
                kind="work.fraktion.erinnerung",
                organization=meeting.organization,
                subject=subject,
                body=text_content,
                html_body=html_content,
                to=[user.email],
                idempotency_key=schluessel,
                fail_silently=False,
            )
            if festhalten:
                _record_reminder_result(
                    attendance,
                    error="" if uebergeben else "Keine gültige E-Mail-Adresse hinterlegt.",
                    sitzung=sitzung,
                )
            return bool(uebergeben) if festhalten else True
        except Exception as e:
            logger.error(f"Failed to send reminder to {user.email}: {e}")
            if festhalten:
                _record_reminder_result(attendance, error=_invitation_error_text(e, user.email), sitzung=sitzung)
            return False

    def send_rsvp_reminder(self, meeting, *, seit=None, schluessel: str | None = None) -> tuple[int, int]:
        """
        „Offene erinnern“ (Issue #1071): nur an eingeladene aktive Mitglieder ohne Rückmeldung (keine Gäste).
        Liefert (verschickt, nicht verschickt); das Ergebnis steht je Person an der Teilnahme.

        Als Auftrag (Issue #529): Wer seit ``seit`` schon erinnert wurde, bekommt keine weitere Erinnerung; ``schluessel``
        ist der Idempotenzschlüssel des Versands, je Person ergänzt um die Teilnahme (Postausgang).
        """
        offen = invitation_attendances(meeting).exclude(membership__is_guest=True)
        if seit is not None:
            offen = offen.exclude(rsvp_reminder_mailed_at__gte=seit)
        attendances = list(offen.select_related("membership__user"))
        hours_before = max(1, int((meeting.start - timezone.now()).total_seconds() // 3600))
        ok = sum(
            1
            for a in attendances
            if self._send_reminder_email(
                meeting, a, hours_before, offen=True, schluessel=f"{schluessel}:{a.pk}" if schluessel else None
            )
        )
        return ok, len(attendances) - ok

    # -- Testmail der Einladung --------------------------------------------

    def send_test_invitation(self, meeting, membership) -> str:
        """
        Testmail der Einladung an die eigene Adresse (Issue #1071, wie „Testmail senden“ unter Einstellungen ›
        E-Mail-Versand, #65): derselbe Text und dieselben Anhänge, die diese Person beim Versand erhielte (mit
        nichtöffentlichem Teil nur für Vereidigte), sofort über den Versandweg der Organisation. Ändert nichts an der
        Sitzung und am Versandergebnis. Liefert die Erfolgsmeldung; Fehler als ``TestmailError`` mit Satz.
        """
        from apps.common import mail
        from apps.common.org_email import OrgMailError

        user = membership.user
        if not user.email:
            raise TestmailError("Ihr Benutzerkonto hat keine E-Mail-Adresse.")
        include_internal = self._include_internal(membership)
        subject, text_content, html_content = self._invitation_content(meeting, user, include_internal=include_internal)
        try:
            ok = mail.send(
                kind="work.fraktion.einladung.test",
                organization=meeting.organization,
                subject=f"Testmail – {subject}",
                body=text_content,
                html_body=html_content,
                to=[user.email],
                attachments=[
                    (
                        "tagesordnung.pdf",
                        self.build_agenda_pdf(meeting, include_internal=include_internal),
                        "application/pdf",
                    ),
                    ("sitzung.ics", self.build_meeting_ics(meeting), "text/calendar"),
                ],
                fail_silently=False,
                sofort=True,
            )
        except OrgMailError as exc:
            logger.warning("Testmail der Einladung über Organisations-SMTP fehlgeschlagen (meeting=%s)", meeting.pk)
            raise TestmailError(
                "Testmail nicht verschickt: Der Versand über den eigenen Mailserver war nicht möglich. Bitte prüfen "
                "Sie die Zugangsdaten unter Einstellungen › E-Mail-Versand."
            ) from exc
        except Exception as exc:  # noqa: BLE001 – Fehler verständlich anzeigen
            logger.warning("Testmail der Einladung fehlgeschlagen (meeting=%s)", meeting.pk)
            raise TestmailError(f"Testmail nicht verschickt. {_invitation_error_text(exc, user.email)}") from exc
        if not ok:
            raise TestmailError("Testmail nicht verschickt: Ihre E-Mail-Adresse ist ungültig.")
        jetzt = timezone.localtime()
        return f"Testmail an {user.email} versendet, {jetzt:%H:%M}. Bitte prüfen Sie Ihr Postfach."


def _claim_reminder(meeting, now) -> bool:
    """
    Erinnerung an die Sitzung beanspruchen, bevor etwas rausgeht (Issue #1071): Nur wer ``reminder_sent_at`` als
    erster Lauf setzt, verschickt. So entsteht auch bei parallelen Läufen keine zweite Erinnerung.
    """
    from django.db import transaction

    from .models import FactionMeeting

    with transaction.atomic():
        # Nach der Sperre noch einmal prüfen: inzwischen abgesagt, begonnen oder nicht mehr eingeladen → keine Erinnerung
        locked = (
            FactionMeeting.objects.select_for_update()
            .filter(
                pk=meeting.pk,
                reminder_sent_at__isnull=True,
                status__in=["planned", "invited"],
                invitation_sent=True,
                start__gt=now,
            )
            .first()
        )
        if locked is None:
            return False
        locked.reminder_sent_at = now
        locked.save(update_fields=["reminder_sent_at"])
    meeting.reminder_sent_at = now
    return True


def meeting_reminder_hours(ziel) -> int | None:
    """
    Vorlauf der Erinnerung an die Sitzung in Stunden, ``None`` wenn ausgeschaltet (Einstellung, Issue #1071), für
    eine Sitzung oder Sitzungsart je Art (Issue #1240).
    """
    from .invitations import get_invitation_settings

    einstellungen = get_invitation_settings(ziel)
    if not einstellungen["meeting_reminder_enabled"]:
        return None
    return int(einstellungen["meeting_reminder_hours"])


def run_faction_reminder_pass(now=None) -> dict:
    """
    Periodischer Erinnerungslauf (Issue #59).

    Wird vom Zeitplan ``fraktionserinnerungen_senden`` (apps/work/schedules.py) aufgerufen —
    analog zum Auto-Georef-Lauf. Verschickt einmalig je Sitzung eine Erinnerung, sobald der Sitzungsbeginn
    weniger als den eingestellten Vorlauf entfernt ist (Einstellung „Erinnerung an die Sitzung“, Standard an und
    48 Stunden, Issue #1071): mit Zu- und Absagen an Zusagen und Vielleicht-Antworten, sonst an alle Eingeladenen.

    Ein Cache-Lock verhindert parallele Läufe (mehrere Worker/Prozesse); zusätzlich beansprucht jeder Lauf die
    Sitzung vor dem Versand (``_claim_reminder``) und überspringt Personen, die schon erinnert wurden.

    Returns:
        Statistik-Dict (meetings, sent bzw. skipped-Grund).
    """
    from django.core.cache import cache

    from .invitations import MEETING_REMINDER_MAX_HOURS
    from .models import FactionMeeting

    now = now or timezone.now()

    if not cache.add(_REMINDER_LOCK_KEY, "1", timeout=_REMINDER_LOCK_TIMEOUT):
        return {"skipped": "lock"}

    try:
        stats = {"meetings": 0, "sent": 0}
        window_end = now + timedelta(hours=MEETING_REMINDER_MAX_HOURS)
        meetings = FactionMeeting.objects.filter(
            status__in=["planned", "invited"],
            invitation_sent=True,
            reminder_sent_at__isnull=True,
            start__gt=now,
            start__lte=window_end,
        ).select_related("organization", "meeting_type")

        service = FactionMeetingEmailService()
        # Vorlauf je Sitzungsart (Issue #1240), einmal je Art gelesen
        vorlauf: dict = {}
        for meeting in meetings:
            if meeting.meeting_type_id not in vorlauf:
                vorlauf[meeting.meeting_type_id] = meeting_reminder_hours(meeting)
            stunden = vorlauf[meeting.meeting_type_id]
            if stunden is None or meeting.start > now + timedelta(hours=stunden):
                continue
            # Einmalig je Sitzung — auch bei 0 Empfängern oder einem Fehler nicht erneut versuchen
            if not _claim_reminder(meeting, now):
                continue
            hours_before = max(1, int((meeting.start - now).total_seconds() // 3600))
            try:
                sent = service.send_reminder(meeting, hours_before=hours_before)
            except Exception:
                logger.exception("Erinnerungsversand fehlgeschlagen (meeting=%s)", meeting.id)
                continue
            stats["meetings"] += 1
            stats["sent"] += sent

        if stats["meetings"]:
            logger.info(
                "Fraktions-Erinnerungen: %d Sitzung(en), %d E-Mail(s) versendet",
                stats["meetings"],
                stats["sent"],
            )
        return stats
    finally:
        cache.delete(_REMINDER_LOCK_KEY)


def org_member(organization, raw_id):
    """Aktive Mitgliedschaft (kein Gastzugang) der Organisation zu einer Formular-ID, sonst ``None``."""
    import uuid

    from apps.tenants.models import Membership

    try:
        member_id = uuid.UUID(str(raw_id))
    except (TypeError, ValueError, AttributeError):
        return None
    return Membership.objects.filter(id=member_id, organization=organization, is_active=True, is_guest=False).first()


ZUSTAENDIG_NUR_VEREIDIGTE = (
    "Dieser Punkt ist nichtöffentlich. Zuständig kann nur sein, wer den nichtöffentlichen Teil sehen darf."
)


class ZustaendigNurVereidigteError(ValueError):
    """Zuständige Person für Nichtöffentliches, die den nichtöffentlichen Teil nicht sehen darf."""

    def __init__(self) -> None:
        super().__init__(ZUSTAENDIG_NUR_VEREIDIGTE)


def darf_zustaendig_sein(member, item) -> bool:
    """
    Darf die Person eine Aufgabe aus diesem TOP bekommen? Bei nichtöffentlichen TOPs (auch als Unterpunkt) nur
    Vereidigte, wie in der Sitzungsansicht (``sitzung.empfaenger_aufloesen``): Die Aufgabe trägt den Titel des TOPs
    oder den Text des Protokolleintrags, und wer zuständig ist, liest sie. Einträge ohne TOP gelten als intern
    (``item`` ist ``None``).
    """
    from .visibility import is_item_internal, is_sworn_member

    if item is not None and not is_item_internal(item):
        return True
    return is_sworn_member(member)


def zustaendige_person(organization, raw_id, item):
    """
    Zuständige Person aus einer Formular-ID (:func:`org_member`); ``ZustaendigNurVereidigteError``, wenn sie den TOP
    nicht sehen darf (:func:`darf_zustaendig_sein`).
    """
    member = org_member(organization, raw_id)
    if member is not None and not darf_zustaendig_sein(member, item):
        raise ZustaendigNurVereidigteError()
    return member


def discard_open_invitations(membership) -> int:
    """
    Teilnahmen eines Mitglieds an noch nicht begonnenen Sitzungen löschen (Issue #420).

    Wird beim Entfernen der Mitgliedschaft aufgerufen: Einladungen und Zusagen für künftige
    Sitzungen sind persönlich und gegenstandslos. Teilnahmen an bereits begonnenen Sitzungen
    gehören zur Anwesenheitsliste der Sitzung und bleiben mit geleertem Verweis erhalten.
    Liefert die Anzahl gelöschter Teilnahmen.
    """
    from .models import FactionAttendance

    count, _ = FactionAttendance.objects.filter(membership=membership, meeting__start__gt=timezone.now()).delete()
    return count


def preserve_member_names(membership) -> int:
    """
    Namen eines Mitglieds an Anwesenheit, Protokolleinträgen und Sitzungsrollen sichern (Issue #591, #874).

    Wird vor dem Löschen der Mitgliedschaft aufgerufen: Danach leert ``SET_NULL`` die Verweise,
    Protokolle, Anwesenheitslisten und Teilnahmebestätigungen zeigen den hier gesicherten Namen.
    Gilt unabhängig von der Genehmigung des Protokolls; der Eintrag selbst bleibt unverändert
    (``update()`` ohne Sperrprüfung und ohne Änderungshistorie, nur das Namensfeld).
    Liefert die Anzahl aktualisierter Einträge.
    """
    from apps.common.formatting import member_name_snapshot

    from .models import FactionAttendance, FactionMeeting, FactionProtocolEntry

    name = member_name_snapshot(membership)
    count = 0
    # Sitzungsleitung und Schriftführung der Sitzung (Issue #874) wie Anwesenheit und Protokolleinträge.
    # Die Namensfelder sind verschlüsselt (#1695): update() ruft pre_save nicht auf, daher hier verschlüsseln; alle
    # Einträge gehören zur Organisation der Mitgliedschaft.
    for model in (FactionAttendance, FactionProtocolEntry, FactionMeeting):
        for fk, snapshot_field in model.MEMBER_NAME_SNAPSHOTS.items():
            wert = (
                verschluesseln(membership.organization, f"work.{model.__name__}.{snapshot_field}", name) if name else ""
            )
            count += model.objects.filter(**{fk: membership}).update(**{snapshot_field: wert})
    return count


def record_decision(
    item,
    membership,
    *,
    votes_yes: int,
    votes_no: int,
    votes_abstain: int,
    result: str,
    decision_text: str,
    notes: str | None = None,
):
    """
    Abstimmungsergebnis eines TOPs erfassen oder ändern (TOP-Panel, Protokoll, Sitzungsansicht #874).

    Hält die Kopie am TOP (``has_decision``/``votes_*``) aktuell und genehmigt über den Genehmigungs-TOP das
    Vorprotokoll. ``notes=None`` lässt vorhandene Anmerkungen unverändert (die Sitzungsansicht hat kein Feld dafür).
    In einer Sitzungsart ohne Abstimmungen meldet sie ``regeln.AbstimmungenAusError`` (Issue #1240); die Wege der
    Oberfläche prüfen das vorher selbst. Auf dem Genehmigungs-TOP einer Sitzung, die nicht begonnen hat, meldet sie
    ``regeln.GenehmigungNurInSitzungError``.
    """
    from .regeln import pruefe_abstimmung, pruefe_genehmigung_in_sitzung, pruefe_protokoll_offen

    pruefe_abstimmung(item.meeting)
    pruefe_genehmigung_in_sitzung(item)
    with transaction.atomic():
        # Beschlüsse einer Sitzung mit genehmigtem Protokoll sind fest (Issue #63), gleich über welchen Weg;
        # Prüfung und Schreiben unter der Sperre der Sitzung
        pruefe_protokoll_offen(item.meeting)
        # Unter derselben Sperre: Wurde die Sitzung seit dem Laden abgesagt, entsteht am Genehmigungs-TOP keine
        # Abstimmung mehr
        pruefe_genehmigung_in_sitzung(item, gespeichert=True)
        return _record_decision(
            item,
            membership,
            votes_yes=votes_yes,
            votes_no=votes_no,
            votes_abstain=votes_abstain,
            result=result,
            decision_text=decision_text,
            notes=notes,
        )


def clear_decision(item) -> None:
    """Beschluss eines TOPs entfernen (TOP-Panel); nicht nach genehmigtem Protokoll (``ProtokollGenehmigtError``)."""
    from .models import FactionDecision
    from .regeln import pruefe_protokoll_offen

    with transaction.atomic():
        pruefe_protokoll_offen(item.meeting)
        FactionDecision.objects.filter(agenda_item=item).delete()
        item.has_decision = False
        item.votes_for = 0
        item.votes_against = 0
        item.votes_abstain = 0
        # Wie beim Erfassen nur die Felder des Beschlusses schreiben: Notizen, die die Schriftführung gleichzeitig
        # speichert, bleiben erhalten. Ihren Stand vorher nachladen, damit die Änderungshistorie nichts erfindet.
        item.refresh_from_db(fields=["notes_encrypted", "notes_updated_at"])
        item.save(update_fields=["has_decision", "votes_for", "votes_against", "votes_abstain", "updated_at"])


def _record_decision(
    item,
    membership,
    *,
    votes_yes: int,
    votes_no: int,
    votes_abstain: int,
    result: str,
    decision_text: str,
    notes: str | None,
):
    from .models import FactionDecision

    defaults = {
        "votes_yes": votes_yes,
        "votes_no": votes_no,
        "votes_abstain": votes_abstain,
        "result": result,
        "decision_text": decision_text,
        "recorded_by": membership,
    }
    if notes is not None:
        defaults["notes"] = notes
    decision, _created = FactionDecision.objects.update_or_create(agenda_item=item, defaults=defaults)

    item.has_decision = True
    item.votes_for = votes_yes
    item.votes_against = votes_no
    item.votes_abstain = votes_abstain
    # Nur die Felder des Beschlusses schreiben: Notizen, die die Schriftführung gleichzeitig speichert
    # (``sitzung.notizen_speichern``), bleiben erhalten statt mit dem Stand vom Beginn der Anfrage überschrieben.
    # Den Stand der Notizen vorher nachladen, damit auch die Änderungshistorie keine Notizänderung erfindet.
    item.refresh_from_db(fields=["notes_encrypted", "notes_updated_at"])
    item.save(update_fields=["has_decision", "votes_for", "votes_against", "votes_abstain", "updated_at"])

    apply_approval_item_decision(item, decision, item.meeting, membership)
    return decision


def apply_approval_item_decision(agenda_item, decision, meeting, membership):
    """
    Genehmigungs-TOP auswerten: eine angenommene Abstimmung auf dem
    automatischen ersten TOP genehmigt das Protokoll der vorherigen Sitzung
    (ProtocolApprovalService setzt Status, Flag und Genehmigungs-Metadaten).
    """
    if not agenda_item.is_approval_item or not agenda_item.approves_meeting_id:
        return False
    if decision is None or not decision.passed:
        return False
    # Die Kette reicht in die Zukunft (Issue #1295): Genehmigt wird nur das Protokoll einer Sitzung, die stattfand
    from .kette import BEGONNEN, hat_stattgefunden

    if not hat_stattgefunden(agenda_item.approves_meeting):
        return False
    # Die Fraktion genehmigt in der Sitzung: Eine Abstimmung vor deren Beginn (oder in einer abgesagten Sitzung)
    # genehmigt nichts, gleich über welchen Weg sie erfasst wurde. Stand der Datenbank, nicht der des geladenen Objekts.
    from .models import FactionMeeting

    if not FactionMeeting.objects.filter(pk=meeting.pk, status__in=BEGONNEN).exists():
        return False
    return ProtocolApprovalService.approve_protocol(
        agenda_item.approves_meeting,
        approved_in_meeting=meeting,
        approved_by=membership,
    )


def safe_link_url(url: str) -> bool:
    """Verweise nur als http(s)-Adresse (kein ``javascript:``, ``data:`` u. Ä.)."""
    from urllib.parse import urlsplit

    try:
        parts = urlsplit((url or "").strip())
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and bool(parts.netloc)


def visible_item_tasks(item, membership):
    """Aufgaben am TOP im Rahmen der Aufgaben-Sichtbarkeit (private Aufgaben anderer bleiben verborgen)."""
    from apps.work.tasks.selectors import visible_tasks

    base = item.tasks.select_related("assigned_to__user", "created_by__user")
    return visible_tasks(item.meeting.organization, membership, base=base)


def visible_linked_motions(item, membership):
    """Mit dem TOP verknüpfte Dokumente, soweit das Mitglied sie sehen darf (Motion.visible_to)."""
    from apps.work.motions.models import Motion

    return Motion.visible_to(membership).filter(id__in=item.related_motions.values("id"))


def _decorate_protocol_items(items, entries_by_item, *, include_internal: bool):
    """
    TOPs für das Niederschrift-PDF mit Einträgen/Beschlüssen anreichern (NÖ-Unterpunkte nur intern).

    Notizen aus der Sitzungsansicht (Issue #874) liest das Template über ``FactionAgendaItem.notes_html``.
    """
    from .visibility import is_item_internal

    decorated = []
    for item in items:
        item.entries_list = entries_by_item.get(item.id, [])
        item.decision_obj = item.recorded_decision
        item.children_list = []
        for child in item.children.all().order_by("order", "number"):
            if not include_internal and is_item_internal(child):
                continue
            child.entries_list = entries_by_item.get(child.id, [])
            child.decision_obj = child.recorded_decision
            item.children_list.append(child)
        decorated.append(item)
    return decorated


def build_faction_protocol_pdf(meeting, *, internal: bool, umwandler: Callable[[str], bytes] | None = None) -> bytes:
    """
    Niederschrift-PDF für eine Fraktionssitzung erzeugen (Issue #60).

    Args:
        meeting: die FactionMeeting
        internal: True = interne Fassung (inkl. NÖ-Teil und TOP-loser
                  Einträge), False = öffentliche Fassung (ausschließlich
                  Ö-TOPs und deren Einträge — NÖ- und TOP-lose Inhalte
                  erscheinen niemals)
        umwandler: setzt das HTML statt ``html_to_pdf``, etwa als PDF/A für das Archiv

    Returns:
        bytes: PDF-Inhalt
    """
    public_items = list(
        meeting.agenda_items.filter(visibility="public", proposal_status="active", parent__isnull=True)
        .prefetch_related("children")
        .order_by("order", "number")
    )
    internal_items = []
    if internal:
        internal_items = list(
            meeting.agenda_items.filter(visibility="internal", proposal_status="active", parent__isnull=True)
            .prefetch_related("children")
            .order_by("order", "number")
        )

    # Protokolleinträge entschlüsseln und je TOP gruppieren
    entries_by_item: dict = {}
    general_entries = []
    for entry in meeting.protocol_entries.select_related(
        "speaker__user", "action_assignee__user", "agenda_item"
    ).order_by("order", "created_at"):
        payload = {
            "type_display": entry.get_entry_type_display(),
            "entry_type": entry.entry_type,
            "content": entry.get_content_decrypted() or "",
            "speaker": entry.speaker_name,
            "assignee": entry.action_assignee_name if entry.entry_type == "action" else "",
        }
        if entry.agenda_item_id:
            entries_by_item.setdefault(entry.agenda_item_id, []).append(payload)
        else:
            # TOP-lose Einträge: ausschließlich in der internen Fassung
            general_entries.append(payload)

    # Teilnehmerverzeichnis aus der Anwesenheitserfassung
    attendances = list(meeting.attendances.select_related("membership__user"))
    participants = {
        "present": [a for a in attendances if a.status == "present"],
        "excused": [a for a in attendances if a.status in ("excused", "declined")],
        "absent": [a for a in attendances if a.status == "absent"],
        "other": [a for a in attendances if a.status not in ("present", "excused", "declined", "absent")],
        "all": attendances,
    }

    context = {
        "meeting": meeting,
        "organization": meeting.organization,
        "internal": internal,
        "variant_label": "Interne Fassung (inkl. nichtöffentlicher Teil)" if internal else "Öffentliche Fassung",
        "agenda_public": _decorate_protocol_items(public_items, entries_by_item, include_internal=internal),
        "agenda_internal": (
            _decorate_protocol_items(internal_items, entries_by_item, include_internal=True) if internal else []
        ),
        "general_entries": general_entries if internal else [],
        "participants": participants,
        "generated_at": timezone.localtime(),
    }
    html = render_to_string("work/faction/pdf/protocol.html", context)
    return (umwandler or html_to_pdf)(inline_remote_images(html))


class AgendaProposalService:
    """
    Service for handling agenda item proposals from Sachkundige Bürger*innen.

    Allows members with 'agenda.propose' permission to suggest agenda items
    for upcoming meetings. These proposals must be reviewed and approved
    by members with 'agenda.approve' permission (Vorsitz, Stellvertretung,
    Geschäftsführung; Issue #872). Erst angenommene Vorschläge stehen mit
    Nummer auf der Tagesordnung.
    """

    @classmethod
    def create_proposal(
        cls,
        meeting,
        title: str,
        description: str,
        proposed_by,
        visibility: str = "public",
    ):
        """
        Create a new agenda item proposal.

        Args:
            meeting: The FactionMeeting to add the proposal to
            title: Title of the proposed agenda item
            description: Description/content of the proposal
            proposed_by: Membership of the person proposing
            visibility: 'public' or 'internal'

        Returns:
            The created FactionAgendaItem in 'proposed' status
        """
        from .models import FactionAgendaItem

        item = FactionAgendaItem(
            meeting=meeting,
            title=title,
            visibility=visibility,
            proposal_status="proposed",
            proposed_by=proposed_by,
            proposed_at=timezone.now(),
            order=9999,  # Will be reordered when accepted
        )
        item.set_description_encrypted(description)
        # Genehmigende informieren; mit WORK_NOTIFICATION_SUBSCRIPTION=aktiv über das Abonnement (Issue #529), das
        # Ereignis dann in derselben Transaktion wie der Vorschlag
        from . import ereignisse

        im_abonnement = ereignisse.aktiv()
        with transaction.atomic():
            item.save()
            if im_abonnement:
                ereignisse.vorgeschlagen(item, proposed_by)

        logger.info(f"Agenda proposal created: '{title}' for meeting {meeting.id} by {proposed_by.user.email}")

        if not im_abonnement:
            vorher = timezone.now()
            cls._notify_managers(meeting, item, proposed_by)
            # Nur im Schatten geschrieben: nach dem bisherigen Weg, mit dem Zeitpunkt davor
            ereignisse.vorgeschlagen(item, proposed_by, occurred_at=vorher)

        return item

    @classmethod
    def approvers(cls, meeting, item):
        """
        Wer über den Vorschlag entscheidet: aktive Mitglieder mit ``agenda.approve`` (Issue #872).

        NÖ strikt (Issue #64): Vorschläge für den nicht-öffentlichen Teil sehen nur Vereidigte.
        Gastzugänge haben keine Rechte (``PermissionChecker``).
        """
        from apps.common.permissions import PermissionChecker

        from .visibility import can_view_item

        approvers = []
        memberships = meeting.organization.memberships.filter(is_active=True, is_guest=False).prefetch_related(
            "roles__permissions", "individual_permissions", "denied_permissions"
        )
        for membership in memberships:
            if PermissionChecker(membership).can_approve_agenda_items() and can_view_item(item, membership):
                approvers.append(membership)
        return approvers

    @staticmethod
    def _meeting_date(meeting) -> str:
        return timezone.localtime(meeting.start).strftime("%d.%m.%Y")

    @classmethod
    def _notify_managers(cls, meeting, item, proposed_by, **optionen):
        """Vorsitz, Stellvertretung und Geschäftsführung (``agenda.approve``) über den Vorschlag informieren.

        ``optionen`` (``event_key``, ``send_email``, ``direct_since``) gibt das Abonnement ``benachrichtigung`` mit
        (``work.factionagendaitem.proposed``). Liefert die angelegten Benachrichtigungen.
        """
        from apps.work.notifications.models import NotificationType
        from apps.work.notifications.services import NotificationHub

        managers = [m for m in cls.approvers(meeting, item) if m.id != proposed_by.id]
        if not managers:
            return []

        if item.visibility == "internal":
            # NÖ strikt (Issue #64): Benachrichtigungen samt E-Mail gehen bei Abwesenheit auch an die Vertretung,
            # die nicht vereidigt sein muss. Titel und Inhalt stehen daher nur in der Sitzung.
            title = "Neuer nicht-öffentlicher TOP-Vorschlag"
            message = (
                f"Für die Sitzung am {cls._meeting_date(meeting)} liegt ein neuer nicht-öffentlicher TOP-Vorschlag "
                "vor. Details stehen nur in der Sitzung."
            )
        else:
            title = "Neuer TOP-Vorschlag"
            message = f'{proposed_by.user.get_display_name()} hat einen TOP vorgeschlagen: "{item.title}"'

        return NotificationHub.send_bulk(
            recipients=managers,
            notification_type=NotificationType.FACTION_MEETING_UPDATED,
            title=title,
            message=message,
            link=f"/work/{meeting.organization.slug}/faction/{meeting.id}/",
            actor=proposed_by,
            metadata={"meeting_id": str(meeting.id), "item_id": str(item.id)},
            # Wer selbst genehmigt, bekommt den Hinweis nicht zusätzlich als Vertretung (Issue #1512)
            vertretung_nicht={m.id for m in managers},
            **optionen,
        )

    @classmethod
    def notify_proposal_decided(cls, item, reviewed_by, *, accepted: bool, reason: str = "", **optionen) -> list:
        """
        Nach der Entscheidung über einen Vorschlag: die vorschlagende Person (:meth:`_notify_decision`) und die übrigen
        Genehmigenden (:meth:`_notify_other_approvers`). ``optionen`` (``event_key``, ``send_email``, ``direct_since``)
        gibt das Abonnement ``benachrichtigung`` mit (``work.factionagendaitem.proposal_decided``, Issue #529).
        """
        angelegt = cls._notify_decision(item, reviewed_by, accepted=accepted, reason=reason, **optionen)
        return angelegt + cls._notify_other_approvers(item, reviewed_by, accepted=accepted, reason=reason, **optionen)

    @classmethod
    def _notify_decision(cls, item, reviewed_by, *, accepted: bool, reason: str = "", **optionen) -> list:
        """
        Vorschlagende Person über die Entscheidung informieren (eigener Typ, je Einstellung abschaltbar, Issue #70).

        Nicht-öffentliche Vorschläge ohne Titel und Begründung (NÖ strikt, Issue #64): Die Benachrichtigung geht bei
        Abwesenheit auch an die Vertretung; die Begründung steht in der Sitzung bei den eigenen Vorschlägen.
        """
        if not item.proposed_by:
            return []
        from apps.work.notifications.models import NotificationType
        from apps.work.notifications.services import NotificationHub

        meeting = item.meeting
        outcome = "angenommen" if accepted else "nicht angenommen"
        if item.visibility == "internal":
            message = (
                f"Ihr nicht-öffentlicher TOP-Vorschlag für die Sitzung am {cls._meeting_date(meeting)} wurde "
                f"{outcome}. Details stehen nur in der Sitzung."
            )
        else:
            message = f'Ihr Vorschlag "{item.title}" wurde {outcome}.'
            if reason:
                message += f" Grund: {reason}"

        benachrichtigung = NotificationHub.send(
            recipient=item.proposed_by,
            notification_type=NotificationType.FACTION_PROPOSAL_DECIDED,
            title="TOP-Vorschlag angenommen" if accepted else "TOP-Vorschlag abgelehnt",
            message=message,
            link=f"/work/{meeting.organization.slug}/faction/{meeting.id}/",
            actor=reviewed_by,
            metadata={
                "meeting_id": str(item.meeting_id),
                "item_id": str(item.id),
                "decision": "accepted" if accepted else "rejected",
            },
            **optionen,
        )
        return [benachrichtigung] if benachrichtigung else []

    @staticmethod
    def _proposal_notices_read(item) -> None:
        """
        Die Hinweise auf einen entschiedenen Vorschlag gelten als gelesen (Issue #1512): Er verschwindet bei den
        Genehmigenden aus der Liste „Vorschläge“. Gleich bei der Entscheidung, auch wenn das Abonnement
        ``benachrichtigung`` die Nachricht über die Entscheidung anlegt; dessen Regel ruft es noch einmal auf, für
        Hinweise, die es zum Vorschlag erst nach der Entscheidung festgeschrieben hat (Issue #529).
        """
        from apps.work.notifications.models import Notification, NotificationType
        from apps.work.notifications.services import NotificationHub

        erledigt = Notification.objects.filter(
            notification_type=NotificationType.FACTION_MEETING_UPDATED, metadata__item_id=str(item.id), is_read=False
        ).exclude(metadata__has_key="decision")
        gelesen = list(erledigt.values_list("recipient_id", flat=True))
        if gelesen:
            erledigt.update(is_read=True, read_at=timezone.now())
            NotificationHub.invalidate_count_caches(gelesen)

    @classmethod
    def _notify_other_approvers(cls, item, reviewed_by, *, accepted: bool, reason: str = "", **optionen) -> list:
        """
        Die übrigen Genehmigenden erfahren, wer über den Vorschlag entschieden hat (Issue #1512): Er verschwindet bei
        ihnen aus der Liste „Vorschläge“ (:meth:`_proposal_notices_read`), sonst sähe es so aus, als hätte er sich
        selbst erledigt.

        Entscheidende und vorschlagende Person bekommen diese Nachricht nicht; die vorschlagende erfährt es über
        ``_notify_decision``. Nicht-öffentlich ohne Titel und Begründung wie bei ``_notify_managers`` (NÖ strikt,
        Issue #64): Bei Abwesenheit geht die Nachricht auch an die Vertretung, die nicht vereidigt sein muss.
        """
        from apps.work.notifications.models import NotificationType
        from apps.work.notifications.services import NotificationHub

        meeting = item.meeting
        empfaenger = [m for m in cls.approvers(meeting, item) if m.id != reviewed_by.id and m.id != item.proposed_by_id]
        if not empfaenger:
            return []

        wer = reviewed_by.user.get_display_name()
        datum = cls._meeting_date(meeting)
        if item.visibility == "internal":
            title = (
                "Nicht-öffentlicher TOP-Vorschlag aufgenommen"
                if accepted
                else "Nicht-öffentlicher TOP-Vorschlag abgelehnt"
            )
            ergebnis = "in die Tagesordnung aufgenommen" if accepted else "abgelehnt"
            message = (
                f"{wer} hat einen nicht-öffentlichen TOP-Vorschlag für die Sitzung am {datum} {ergebnis}. "
                "Details stehen nur in der Sitzung."
            )
        else:
            title = "TOP-Vorschlag aufgenommen" if accepted else "TOP-Vorschlag abgelehnt"
            von = f" von {item.proposed_by.user.get_display_name()}" if item.proposed_by else ""
            if accepted:
                message = (
                    f'{wer} hat den Vorschlag "{item.title}"{von} in die Tagesordnung der Sitzung am {datum} '
                    "aufgenommen."
                )
            else:
                message = f'{wer} hat den Vorschlag "{item.title}"{von} für die Sitzung am {datum} abgelehnt.'
                if reason:
                    message += f" Grund: {reason}"

        return NotificationHub.send_bulk(
            recipients=empfaenger,
            notification_type=NotificationType.FACTION_MEETING_UPDATED,
            title=title,
            message=message,
            link=f"/work/{meeting.organization.slug}/faction/{meeting.id}/",
            actor=reviewed_by,
            metadata={
                "meeting_id": str(meeting.id),
                "item_id": str(item.id),
                "decision": "accepted" if accepted else "rejected",
            },
            # Nicht als Vertretung an Genehmigende, die sie schon selbst bekommen, und nicht an die vorschlagende Person
            vertretung_nicht={m.id for m in empfaenger} | {reviewed_by.id, item.proposed_by_id},
            **optionen,
        )

    @classmethod
    def accept_proposal(cls, item, reviewed_by, assign_number: str = None, visibility: str | None = None):
        """
        Accept a proposed agenda item.

        Args:
            item: The FactionAgendaItem to accept
            reviewed_by: Membership of the reviewer
            assign_number: Optional TOP number to assign
            visibility: Teil der Tagesordnung, wenn er vom Vorschlag abweicht (Issue #1160); die Prüfung der
                Vereidigung liegt beim Aufrufer

        Returns:
            True if accepted, False if already processed

        Nach genehmigtem Protokoll ändert sich die Tagesordnung nicht mehr: ``ProtokollGenehmigtError``.
        """
        from django.db import transaction

        from apps.work.durchlauf import zustaendigkeit

        from . import agenda, ereignisse
        from .models import FactionAgendaItem
        from .regeln import pruefe_protokoll_offen

        im_abonnement = ereignisse.aktiv()
        # Aus dem RIS (Issue #1826): Niemand wartet auf die Entscheidung, und es sind viele auf einmal
        aus_dem_ris = item.proposal_source == FactionAgendaItem.PROPOSAL_SOURCE_RIS
        with transaction.atomic():
            # Sitzung und Vorschlag sperren: gleichzeitige Annahmen erhalten verschiedene Nummern, ein doppelter
            # Klick entscheidet (und benachrichtigt) nur einmal (Issue #872). Dieselbe Sperre wie die Genehmigung
            # des Protokolls; ist es genehmigt, kommt kein TOP mehr auf die Tagesordnung.
            pruefe_protokoll_offen(item.meeting)
            current = (
                FactionAgendaItem.objects.select_for_update().filter(pk=item.pk, proposal_status="proposed").first()
            )
            if current is None:
                return False

            # Vor der Annahme setzen: Ihr Eintrag im Änderungsverlauf gilt schon für den gewählten Teil
            if visibility:
                if visibility != current.visibility:
                    # Art ohne nichtöffentlichen Teil (Issue #1240): nichts in den NÖ-Teil
                    from .regeln import pruefe_nichtoeffentlich

                    pruefe_nichtoeffentlich(item.meeting, visibility)
                current.visibility = visibility

            # Nummer und Platz am Ende des jeweiligen Teils — ermittelt, solange der Vorschlag noch nicht mitzählt
            number = assign_number or agenda.next_number(item.meeting, current.visibility)
            order = agenda.next_order(item.meeting)

            if not current.accept_proposal(reviewed_by):
                return False
            current.number = number
            current.order = order
            current.save(update_fields=["number", "order", "visibility"])
            if not assign_number:
                # Gleicht Altbestand aus, in dem offene oder abgelehnte Vorschläge noch mitgezählt wurden
                agenda.renumber(item.meeting, current.visibility)
            # Mit WORK_NOTIFICATION_SUBSCRIPTION=aktiv benachrichtigt das Abonnement (Issue #529)
            if im_abonnement and not aus_dem_ris:
                ereignisse.vorschlag_entschieden(current, reviewed_by, accepted=True)
            # Aufgabe „Position vorschlagen“ an die Zuständigen (Issue #1839)
            zustaendigkeit.angenommen([current])

        item.refresh_from_db()
        logger.info(f"Agenda proposal accepted: '{item.title}' by {reviewed_by.user.email}")
        cls._proposal_notices_read(item)
        if not im_abonnement and not aus_dem_ris:
            vorher = timezone.now()
            cls.notify_proposal_decided(item, reviewed_by, accepted=True)
            # Nur im Schatten geschrieben: nach dem bisherigen Weg, mit dem Zeitpunkt davor
            ereignisse.vorschlag_entschieden(item, reviewed_by, accepted=True, occurred_at=vorher)
        return True

    @classmethod
    def reject_proposal(cls, item, reviewed_by, reason: str = ""):
        """
        Reject a proposed agenda item.

        Args:
            item: The FactionAgendaItem to reject
            reviewed_by: Membership of the reviewer
            reason: Reason for rejection

        Returns:
            True if rejected, False if already processed
        """
        from django.db import transaction

        from . import ereignisse
        from .models import FactionAgendaItem

        im_abonnement = ereignisse.aktiv()
        aus_dem_ris = item.proposal_source == FactionAgendaItem.PROPOSAL_SOURCE_RIS
        with transaction.atomic():
            # Doppelter Klick oder zwei Genehmigende gleichzeitig: nur eine Entscheidung und eine Benachrichtigung
            current = (
                FactionAgendaItem.objects.select_for_update().filter(pk=item.pk, proposal_status="proposed").first()
            )
            if current is None or not current.reject_proposal(reviewed_by, reason):
                return False
            # Mit WORK_NOTIFICATION_SUBSCRIPTION=aktiv benachrichtigt das Abonnement (Issue #529)
            if im_abonnement and not aus_dem_ris:
                ereignisse.vorschlag_entschieden(current, reviewed_by, accepted=False)

        item.refresh_from_db()
        logger.info(f"Agenda proposal rejected: '{item.title}' by {reviewed_by.user.email}")
        cls._proposal_notices_read(item)
        if not im_abonnement and not aus_dem_ris:
            vorher = timezone.now()
            cls.notify_proposal_decided(item, reviewed_by, accepted=False, reason=reason)
            # Nur im Schatten geschrieben: nach dem bisherigen Weg, mit dem Zeitpunkt davor
            ereignisse.vorschlag_entschieden(item, reviewed_by, accepted=False, occurred_at=vorher)
        return True

    @classmethod
    def decide_many(cls, meeting, items, reviewed_by, *, accepted: bool) -> int:
        """
        Mehrere Vorschläge einer Sitzung auf einmal aufnehmen oder ablehnen (Issue #1826), in der Reihenfolge von
        ``items``. Vorschläge von Mitgliedern gehen den Weg der Einzelentscheidung (die vorschlagende Person bekommt
        Bescheid); die aus dem RIS bekommen Platz und Nummer in einem Zug. Schon entschiedene zählen nicht mit.
        """
        from django.db import transaction

        from apps.work.durchlauf import zustaendigkeit

        from . import agenda
        from .models import FactionAgendaItem
        from .regeln import pruefe_protokoll_offen

        entscheiden = cls.accept_proposal if accepted else cls.reject_proposal
        zahl = 0
        with transaction.atomic():
            agenda.lock_meeting(meeting)
            if accepted:
                pruefe_protokoll_offen(meeting)
            offen = FactionAgendaItem.objects.select_for_update().filter(meeting=meeting, proposal_status="proposed")
            je_id = offen.in_bulk([item.pk for item in items])
            platz = agenda.next_order(meeting)
            teile = set()
            aufgenommen = []
            for item in (je_id[item.pk] for item in items if item.pk in je_id):
                item.meeting = meeting
                if item.proposal_source != FactionAgendaItem.PROPOSAL_SOURCE_RIS:
                    zahl += bool(entscheiden(item, reviewed_by))
                    platz = max(platz, agenda.next_order(meeting))
                    continue
                if not accepted:
                    zahl += bool(item.reject_proposal(reviewed_by))
                    continue
                item.accept_proposal(reviewed_by)
                item.order = platz
                item.save(update_fields=["order"])
                platz += 1
                zahl += 1
                teile.add(item.visibility)
                aufgenommen.append(item)
            for teil in teile:
                agenda.renumber(meeting, teil)
            zustaendigkeit.angenommen(aufgenommen)
        return zahl

    @classmethod
    def get_pending_proposals(cls, meeting):
        """Get all pending proposals for a meeting."""
        return meeting.agenda_items.filter(proposal_status="proposed")

    @classmethod
    def get_proposals_by_member(cls, membership):
        """Get all proposals by a specific member across all meetings."""
        from .models import FactionAgendaItem

        return (
            FactionAgendaItem.objects.filter(proposed_by=membership).select_related("meeting").order_by("-proposed_at")
        )


class ProtocolApprovalService:
    """
    Service for managing protocol approval workflow.

    The workflow:
    1. Meeting ends -> Protocol status is 'draft'
    2. Protocol is submitted for approval -> Status becomes 'pending'
    3. In the next meeting, the approval agenda item is voted on
    4. If approved -> Previous meeting's protocol status becomes 'approved'
    """

    @classmethod
    def submit_for_approval(cls, meeting):
        """
        Submit a meeting's protocol for approval in the next meeting.

        Args:
            meeting: The FactionMeeting whose protocol is ready

        Returns:
            True if submitted, False if already approved
        """
        if not meeting.submit_protocol_for_approval():
            return False

        logger.info(f"Protocol submitted for approval: meeting {meeting.id}")
        return True

    @classmethod
    def approve_protocol(cls, meeting, approved_in_meeting, approved_by):
        """
        Approve a meeting's protocol.

        Args:
            meeting: The FactionMeeting whose protocol is being approved
            approved_in_meeting: The meeting where approval is happening
                (None bei direkter Genehmigung über die Sitzungsansicht)
            approved_by: Membership who approved

        Returns:
            True if approved, False if already approved
        """
        if meeting.protocol_approved:
            return False

        from . import ereignisse
        from .agenda import lock_meeting
        from .kette import BEGONNEN
        from .models import FactionMeeting

        im_abonnement = ereignisse.aktiv()
        with transaction.atomic():
            # Ein gleichzeitiges „Start zurücknehmen“ (Issue #1566) stellt Sitzungen vor den Beginn. Deshalb unter
            # Sperre mit dem Stand der Datenbank: Die genehmigende Sitzung (Genehmigungs-TOP) hat begonnen; sie zuerst
            # sperren, damit das Zurücknehmen dort wartet und danach die Genehmigung sieht.
            if approved_in_meeting is not None:
                lock_meeting(approved_in_meeting)
                if not FactionMeeting.objects.filter(pk=approved_in_meeting.pk, status__in=BEGONNEN).exists():
                    return False
            # Das geladene Objekt kann älter sein als eine Genehmigung auf dem anderen Weg (direkt oder über den
            # Genehmigungs-TOP). Die erste Genehmigung gilt, Person und Zeitpunkt werden nicht ersetzt.
            lock_meeting(meeting)
            if FactionMeeting.objects.filter(pk=meeting.pk, protocol_approved=True).exists():
                return False
            # Genehmigt wird das Protokoll einer Sitzung, die stattfand; direkt über die Sitzungsansicht erst nach
            # ihrem Ende, über den Genehmigungs-TOP auch während sie läuft (wie apply_approval_item_decision)
            erlaubt = ("completed",) if approved_in_meeting is None else BEGONNEN
            if not FactionMeeting.objects.filter(pk=meeting.pk, status__in=erlaubt).exists():
                return False
            meeting.protocol_status = "approved"
            meeting.protocol_approved = True
            meeting.protocol_approved_at = timezone.now()
            meeting.protocol_approved_by = approved_by
            meeting.protocol_approved_in = approved_in_meeting
            meeting.save(
                update_fields=[
                    "protocol_status",
                    "protocol_approved",
                    "protocol_approved_at",
                    "protocol_approved_by",
                    "protocol_approved_in",
                ]
            )
            if im_abonnement:
                ereignisse.protokoll_genehmigt(meeting, approved_by)

        logger.info(
            f"Protocol approved: meeting {meeting.id} "
            f"approved in meeting {approved_in_meeting.id if approved_in_meeting else 'direct'} "
            f"by {approved_by.user.email}"
        )

        # In-App-Benachrichtigung an die Mitglieder (Issue #70) — nur der
        # Sitzungstitel, keine Protokollinhalte; mit WORK_NOTIFICATION_SUBSCRIPTION=aktiv über das Abonnement
        if not im_abonnement:
            vorher = timezone.now()
            cls._notify_protocol_approved(meeting, approved_by)
            # Nur im Schatten geschrieben: nach dem bisherigen Weg, mit dem Zeitpunkt davor
            ereignisse.protokoll_genehmigt(meeting, approved_by, occurred_at=vorher)

        return True

    @classmethod
    def _notify_protocol_approved(cls, meeting, approved_by, **optionen) -> list:
        """Mitglieder über die Protokoll-Genehmigung informieren (Issue #70), ohne Mail; eine Vertretung bekommt den
        Hinweis wie bisher mit Mail, auch aus dem Abonnement.

        ``optionen`` (``event_key``, ``direct_since``, ``send_email``) gibt das Abonnement ``benachrichtigung`` mit
        (``work.factionmeeting.protocol_approved``, Issue #529); ``send_email`` gilt dabei nur für die Vertretung (im
        Schatten keine Mail).
        """
        vertretung_mail = optionen.pop("send_email", True)
        try:
            from apps.work.notifications.models import NotificationType
            from apps.work.notifications.services import NotificationHub

            from .sitzungsarten import empfaenger

            # Teilnehmende der Art und Eingeladene (Issue #1239), bei der Standardart alle Mitglieder
            recipients = list(empfaenger(meeting).exclude(id=approved_by.id).select_related("user"))
            if not recipients:
                return []

            return NotificationHub.send_bulk(
                recipients=recipients,
                notification_type=NotificationType.FACTION_PROTOCOL_APPROVED,
                title="Protokoll genehmigt",
                message=f'Das Protokoll der Sitzung "{meeting.title}" wurde genehmigt.',
                link=f"/work/{meeting.organization.slug}/faction/{meeting.id}/",
                actor=approved_by,
                metadata={"meeting_id": str(meeting.id)},
                send_email=False,
                vertretung_mail=vertretung_mail,
                **optionen,
            )
        except Exception:
            logger.exception("Benachrichtigung zur Protokoll-Genehmigung fehlgeschlagen (meeting=%s)", meeting.id)
            return []

    @classmethod
    def get_pending_approvals(cls, organization):
        """
        Get all meetings with protocols pending approval.

        Args:
            organization: The Organization to filter by

        Returns:
            QuerySet of FactionMeeting with pending protocol status
        """
        from .models import FactionMeeting

        return FactionMeeting.objects.filter(
            organization=organization,
            protocol_status="pending",
        ).order_by("-start")

    @classmethod
    def auto_create_approval_item(cls, meeting):
        """
        Automatically create the protocol approval agenda item.

        Called when a new meeting is created to add the standard
        first agenda item for approving the previous meeting's protocol.

        Args:
            meeting: The new FactionMeeting

        Returns:
            The created FactionAgendaItem or None if no previous meeting
        """
        if not meeting.previous_meeting:
            # No previous meeting to approve
            return meeting.create_approval_agenda_item()

        # Ensure previous meeting's protocol is in pending status
        prev = meeting.previous_meeting
        if prev.protocol_status == "draft" and prev.status == "completed":
            prev.submit_protocol_for_approval()

        return meeting.create_approval_agenda_item()
