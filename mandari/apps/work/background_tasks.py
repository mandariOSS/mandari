# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Background tasks for the Work module.

Uses Django 6.0's native background tasks feature.
Tasks are configured via TASKS setting in settings.py.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from django.conf import settings
from django.tasks import TaskContext, task
from django.template.loader import render_to_string

from apps.work.notifications.zustellung import MAILART, SCHLUESSEL, SCHLUESSEL_BUENDEL

__all__ = ["MAILART", "SCHLUESSEL", "SCHLUESSEL_BUENDEL"]

logger = logging.getLogger(__name__)


def _empfaenger_hindernis(notification: Any) -> str | None:
    """
    Darf die Mail zu dieser Benachrichtigung am heutigen Stand (noch) an die Empfängerin gehen? Sonst der Grund.

    Zwischen Anlegen und Versand kann die Mitgliedschaft oder das Konto deaktiviert sein oder die Person den Bezug
    verloren haben (Vereidigung entzogen, TOP nichtöffentlich gestellt, Sitzungsart geändert): dieselben Prüfungen wie
    beim Anlegen, denn eine Mail lässt sich nicht zurückholen.
    """
    from apps.work.notifications.services import NotificationHub

    if not notification.recipient.is_active or not notification.recipient.user.is_active:
        return "recipient is no longer active"
    if NotificationHub.bezug_verborgen(notification.recipient, notification.notification_type, notification.metadata):
        return "reference is no longer visible to the recipient"
    return None


def benachrichtigungsmail_zustellen(schluessel: str) -> bool:
    """
    Prüfung des Postausgangs vor jedem Versandversuch (``mail.vor_dem_versand``, Issue #529).

    Eine Benachrichtigungsmail wartet im Postausgang, solange Warteschlange und Wiederholungen dauern. Sie geht nur
    raus, wenn es die Benachrichtigung noch gibt, die Empfängerin sie noch bekommen darf und noch bekommen will
    (``zustellung.noch_zustellen``: gelesen, abbestellt, Bezug verloren), und nicht in ihrer Ruhezeit. Eine Mail dieser Art ohne Schlüssel einer
    Benachrichtigung hat keinen Bezug, den es zu prüfen gäbe. Bei einer Sammelmail gilt die Prüfung für jede enthaltene
    Benachrichtigung (``zustellung.buendel_zustellen``, Issue #1987).
    """
    from django.core.exceptions import ValidationError

    from apps.work.notifications.zustellung import buendel_zustellen, einzelne_zustellen

    if not schluessel.startswith(SCHLUESSEL):
        return True
    try:
        if schluessel.startswith(SCHLUESSEL_BUENDEL):
            return buendel_zustellen(schluessel.removeprefix(SCHLUESSEL_BUENDEL))
        return einzelne_zustellen(schluessel.removeprefix(SCHLUESSEL))
    except (ValueError, ValidationError):
        return False


@task(queue_name="mail")
def send_notification_email_task(notification_id: str):
    """
    Send email for a notification asynchronously.

    This task is scheduled to run in the background after a notification is created.
    Idempotent: a notification whose email was already sent is skipped (at-least-once delivery).
    Versand über den Mail-Dienst auf dem Weg der Organisation der Empfängerin (eigenes SMTP oder
    mandari-Standard, Issue #528). Passt ``work.benachrichtigung`` zu ``MAIL_QUEUE``, legt der Auftrag die Mail
    in den Postausgang (Issue #529): Wiederholung, endgültige Ablehnung und Aufbewahrung wie bei jeder Mail des
    Postausgangs; der Schlüssel je Benachrichtigung legt sie auch bei einem wiederholten Auftrag nur einmal an. Vor
    jedem Versandversuch prüft der Postausgang die Empfängerin erneut (``benachrichtigungsmail_zustellen``). Sonst
    versendet der Auftrag selbst.
    """
    from apps.work.notifications import zustellung
    from apps.work.notifications.models import Notification, NotificationPreference

    try:
        notification = Notification.objects.select_related(
            "recipient__user", "recipient__organization", "actor__user"
        ).get(id=notification_id)
    except Notification.DoesNotExist:
        logger.error(f"Notification {notification_id} not found")
        return

    if notification.email_sent:
        logger.info("Notification email %s already sent, skipping", notification_id)
        return

    # Zwischen Anlegen und Versand deaktiviert, Bezug verloren, schon gelesen oder Mail abbestellt: keine Mail mehr
    prefs = NotificationPreference.objects.filter(membership=notification.recipient).first()
    grund = zustellung.noch_zustellen(notification, prefs)
    if grund is not None:
        logger.info("Notification email %s skipped, %s", notification_id, grund)
        Notification.objects.filter(pk=notification.pk).update(email_ab=None, email_buendel=None)
        return

    # Inzwischen auf eine Zusammenfassung umgestellt oder in der Ruhezeit: mit ihr bzw. danach zustellen
    spaeter = zustellung.ruhezeit_ende(prefs)
    if prefs is not None and prefs.email_digest != "instant":
        spaeter = zustellung.naechste_zusammenfassung(prefs)
    if spaeter is not None:
        Notification.objects.filter(pk=notification.pk).update(email_ab=spaeter, email_buendel=None)
        return

    try:
        zustellung.senden([notification], prefs, schluessel=f"{SCHLUESSEL}{notification.id}")
        logger.info("Notification email %s sent", notification_id)
    except Exception:
        # Weiterreichen: Mit TASKS_BACKEND=journal wiederholt der Runner den Versand mit wachsender
        # Wartezeit; das sofort ausführende Backend fängt den Fehler selbst ab (wie bisher kein Abbruch).
        logger.exception("Failed to send notification email %s", notification_id)
        raise


@task(queue_name="mail")
def benachrichtigungen_mailen(buendel: str) -> int:
    """
    Mehrere Benachrichtigungen einer Mitgliedschaft in einer Mail versenden (Issue #1987): Auftrag des Zeitplans
    ``benachrichtigungen_buendeln``. Wiederholbar: Der Schlüssel des Bündels legt die Mail im Postausgang nur einmal
    an, und schon Versendetes überspringt er.
    """
    from apps.work.notifications.zustellung import buendel_senden

    return buendel_senden(buendel)


@task(queue_name="mail")
def push_an_geraet(geraet_id: str, notification_ids: list[str], bis: str) -> bool:
    """
    Push-Mitteilung an ein Gerät (Issue #1987): eine Benachrichtigung oder mehrere als Zusammenfassung, höchstens bis
    ``bis`` (ISO-Zeitpunkt). Ein Auftrag je Gerät: Antwortet ein Pushdienst nicht, wiederholt der Runner nur diesen.
    """
    from apps.work.notifications import push

    return push.an_geraet(geraet_id, notification_ids, datetime.fromisoformat(bis))


@task(queue_name="mail")
def push_nach_ruhezeit(membership_id: str, seit: str, ende: str) -> int:
    """Am Ende einer Ruhezeit: was dort angefallen und noch ungelesen ist, in einer Mitteilung je Gerät (Issue #1987)."""
    from apps.work.notifications import push

    return push.nach_ruhezeit(membership_id, datetime.fromisoformat(seit), datetime.fromisoformat(ende))


@task(queue_name="mail")
def push_probe(geraet_id: str, user_id: str) -> bool:
    """Probemitteilung an ein Gerät dieser Person (Issue #1987)."""
    from apps.work.notifications import push

    return push.probe(geraet_id, user_id)


@task()
def fraktionssitzung_einladen_task(meeting_id: str, update: bool, seit: str, schluessel: str) -> int:
    """
    Einladung bzw. Aktualisierung einer Fraktionssitzung versenden (Issue #529): Auftrag des Abonnements
    ``benachrichtigung`` zu ``work.factionmeeting.invited``, Warteschlange ``default`` (Tagesordnung als PDF, eine Mail
    je Person). Wiederholbar: Wer die aktuelle Fassung der Einladung (ICS-SEQUENCE) schon bekam, bekommt sie nicht noch
    einmal, eine neuere immer (``seit``, ISO-Zeitpunkt des Ereignisses, gilt noch für Teilnahmen ohne gemerkte Fassung
    und für den Kreis des Erstversands); ``schluessel`` macht die Mail je Person im Postausgang eindeutig.
    """
    from django.utils.dateparse import parse_datetime

    from apps.work.faction.invitations import einladung_im_auftrag

    return einladung_im_auftrag(meeting_id, update=update, seit=parse_datetime(seit), schluessel=schluessel)


@task()
def fraktionssitzung_offene_erinnern_task(meeting_id: str, seit: str, schluessel: str) -> int:
    """
    „Offene erinnern“ als Auftrag (Issue #529, zu ``work.factionmeeting.rsvp_reminded``); wiederholbar wie
    :func:`fraktionssitzung_einladen_task`.
    """
    from django.utils.dateparse import parse_datetime

    from apps.work.faction.invitations import offene_erinnern_im_auftrag

    return offene_erinnern_im_auftrag(meeting_id, seit=parse_datetime(seit), schluessel=schluessel)


@task()
def vorschlaege_aus_dem_ris_task(organization_id: str) -> int:
    """Vorlagen aus dem RIS für die kommenden Fraktionssitzungen vorschlagen (Issue #1826); wiederholbar."""
    from apps.tenants.models import Organization
    from apps.work.faction.ris_vorschlaege import abgleichen

    organization = Organization.objects.filter(pk=organization_id, is_active=True).first()
    return len(abgleichen(organization).vorgeschlagen) if organization is not None else 0


@task()
def positionsaufgaben_task(organization_id: str, item_ids: list[str]) -> int:
    """Aufgaben „Position vorschlagen“ zu angenommenen Vorschlägen aus dem RIS anlegen (Issue #1839); wiederholbar."""
    from apps.tenants.models import Organization
    from apps.work.durchlauf.zustaendigkeit import aufgaben_anlegen

    organization = Organization.objects.filter(pk=organization_id, is_active=True).first()
    return len(aufgaben_anlegen(organization, item_ids)) if organization is not None else 0


class ExportBusyError(Exception):
    """Ein anderer Versuch hat den Export gerade begonnen; der Runner versucht es später erneut."""


@task(takes_context=True)
def generate_dsgvo_export_task(context: TaskContext[Any, Any], export_id: str):
    """
    Generate a DSGVO data export in the background.

    Collects user data, generates JSON or PDF, and writes to disk.

    Wiederaufnehmbar: Bricht ein Versuch ab (Zeitgrenze, Absturz, Speichergrenze), steht der Export noch
    auf „processing“. Einen weiteren Versuch gibt der Runner erst aus, wenn der vorige beendet ist; ab dem
    zweiten Versuch wird der Export deshalb übernommen, ebenso ein abgebrochener (``DATA_EXPORT_STALE_AFTER``).
    Die Datei wird dabei neu geschrieben.
    """
    import json as json_mod
    from pathlib import Path

    from django.db.models import Q
    from django.utils import timezone

    from apps.work.organization.models import DATA_EXPORT_FAILED_MESSAGE, DATA_EXPORT_STALE_AFTER, DataExport

    try:
        export = DataExport.objects.select_related("membership__user", "organization").get(id=export_id)
    except DataExport.DoesNotExist:
        logger.error(f"DataExport {export_id} not found")
        return

    if export.status not in ("pending", "processing"):
        logger.info(f"DataExport {export_id} already {export.status}, skipping")
        return

    jetzt = timezone.now()
    uebernehmbar = Q(status="pending") | Q(status="processing", started_at__lt=jetzt - DATA_EXPORT_STALE_AFTER)
    uebernehmbar |= Q(status="processing", started_at__isnull=True)
    if context.attempt > 1:
        uebernehmbar |= Q(status="processing")
    # Bedingt und in einem Schritt: Von zwei gleichzeitigen Aufträgen übernimmt nur einer den Export
    if not DataExport.objects.filter(pk=export.pk).filter(uebernehmbar).update(status="processing", started_at=jetzt):
        export.refresh_from_db(fields=["status"])
        if export.status == "processing":
            raise ExportBusyError(export_id)
        logger.info(f"DataExport {export_id} already {export.status}, skipping")
        return
    export.status = "processing"
    export.started_at = jetzt
    # Statuswechsel per QuerySet.update: offene Seiten der Person ausdrücklich benachrichtigen (Echtzeit, Issue #1821)
    from apps.work.echtzeit import datenexport_melden

    datenexport_melden(export.membership_id)

    try:
        from apps.work.organization.export_service import dsgvo_export_service

        data = dsgvo_export_service.collect_user_data(
            user=export.membership.user,
            membership=export.membership,
            organization=export.organization,
        )

        if export.export_format == "pdf":
            html_content = render_to_string(
                "work/profile/export/dsgvo_export.html",
                {
                    "data": data,
                    "user": export.membership.user,
                    "organization": export.organization,
                    "export_date": timezone.now(),
                },
            )
            file_bytes = dsgvo_export_service._html_to_pdf(html_content)
            ext = "pdf"
        else:
            content = json_mod.dumps(data, indent=2, ensure_ascii=False, default=str)
            file_bytes = content.encode("utf-8")
            ext = "json"

        from apps.work.files import DATA_EXPORTS

        # MEDIA_ROOT/exports/<org_id>/<membership_id>/ – geschütztes Präfix, /media/ liefert es nie aus;
        # heruntergeladen wird nur über work:export_download (Organisation und Mitgliedschaft geprüft)
        rel_dir = Path(DATA_EXPORTS) / str(export.organization_id) / str(export.membership_id)
        abs_dir = Path(settings.MEDIA_ROOT) / rel_dir
        abs_dir.mkdir(parents=True, exist_ok=True)

        filename = f"dsgvo-export-{export.id}.{ext}"
        rel_path = rel_dir / filename
        abs_path = abs_dir / filename

        abs_path.write_bytes(file_bytes)

        export.status = "completed"
        export.file_path = rel_path.as_posix()
        export.file_size = len(file_bytes)
        export.completed_at = timezone.now()
        fields = ("status", "file_path", "file_size", "completed_at")
        if not DataExport.objects.filter(pk=export.pk).update(**{name: getattr(export, name) for name in fields}):
            # Mitgliedschaft samt Export inzwischen gelöscht (Auslauf, Issue #1237): keine Datei zurücklassen
            abs_path.unlink(missing_ok=True)
            logger.info(f"DataExport {export_id} wurde während der Erstellung gelöscht")
            return
        datenexport_melden(export.membership_id)

        logger.info(f"DSGVO export {export_id} completed ({export.file_size_human})")

    except Exception as e:
        logger.error(f"DSGVO export {export_id} failed: {e}")
        export.status = "failed"
        # Feste Meldung für die Anzeige; Details stehen im Protokoll
        export.error_message = DATA_EXPORT_FAILED_MESSAGE
        export.completed_at = timezone.now()
        export.save(update_fields=["status", "error_message", "completed_at"])
