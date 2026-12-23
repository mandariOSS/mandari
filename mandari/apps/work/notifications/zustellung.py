# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zustellung von Benachrichtigungen per E-Mail (Issue #1987): wann eine Mail geht und was in einer Mail zusammenkommt.

- **Sofort:** Die erste Benachrichtigung geht gleich hinaus. Kommen innerhalb von
  ``WORK_BENACHRICHTIGUNG_BUENDELN_MINUTEN`` (Standard 10) weitere, sammelt die nächste Mail sie. Zehn Kommentare
  hintereinander ergeben so zwei Mails statt zehn.
- **Ruhezeit:** Nichts geht verloren. Was in der Ruhezeit anfällt, kommt danach in einer Mail.
- **Täglich, wöchentlich:** eine Zusammenfassung um ``ZUSAMMENFASSUNG_UM``, wöchentlich am Montag; endet die Ruhezeit
  später, dann mit ihrem Ende.
- **Gelesen heißt erledigt:** Was die Person in mandari schon gelesen hat, steht in keiner späteren Mail.

``Notification.email_ab`` nennt den Zeitpunkt, ab dem die Mail gehen darf (leer: keine Mail). ``email_buendel`` nennt die
Mail, zu der eine Benachrichtigung gehört: ihre eigene Kennung bei einer einzelnen Mail, sonst eine gemeinsame. Solange es
leer ist, wartet sie auf den Zeitplan ``benachrichtigungen_buendeln`` (``apps/work/schedules.py``, jede Minute).

Ohne Worker (``TASKS_BACKEND=immediate``) gibt es keinen Zeitplan. Dann gehen Mails wie bisher sofort und einzeln;
Zusammenfassungen und Mails nach der Ruhezeit verschickt ``manage.py benachrichtigungen_versenden`` (Crontab).

Gescheitertes geht nicht verloren: Mit Worker wiederholt es die Warteschlange. Gibt sie auf (oder gibt es keine), nimmt der
nächste Lauf die Benachrichtigung in eine neue Mail auf, höchstens ``AUFGEBEN_NACH`` lang.

Abbestellen (RFC 8058): Jede Mail trägt einen signierten Link, mit dem das Mailprogramm oder die Person ohne Anmeldung
die Mails einer Organisation beendet oder auf eine Zusammenfassung umstellt (``abbestell_link``, ``umstellen``).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from datetime import datetime, time, timedelta
from itertools import batched
from typing import Any, Final, cast
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.conf import settings
from django.core import signing
from django.db import transaction
from django.db.models import Max
from django.urls import reverse
from django.utils import timezone

from apps.common import mail
from apps.common.email import render_email

from .models import ANNOUNCEMENT_WITHDRAWN_KEY, PREFERENCE_CATEGORIES, Notification, NotificationPreference

logger = logging.getLogger(__name__)

#: Mailart und Präfix des Idempotenzschlüssels im Postausgang: ``…:<kennung>`` für eine einzelne Benachrichtigung,
#: ``…:buendel:<kennung>:<anzahl>`` für mehrere in einer Mail
MAILART: Final = "work.benachrichtigung"
SCHLUESSEL: Final = f"{MAILART}:"
SCHLUESSEL_BUENDEL: Final = f"{SCHLUESSEL}buendel:"

#: Uhrzeit der täglichen und wöchentlichen Zusammenfassung (Ortszeit), nach den Erinnerungen an fällige Aufgaben
#: (``send_task_due_reminders``, 07:15); wöchentlich an diesem Wochentag (0 = Montag)
ZUSAMMENFASSUNG_UM: Final = time(7, 30)
ZUSAMMENFASSUNG_WOCHENTAG: Final = 0
#: Mehr Einträge zeigt eine Mail nicht; der Rest steht als Zahl mit Link auf die Übersicht darunter
HOECHSTENS_IN_MAIL: Final = 25
#: Höchstens so viele Empfängerinnen je Lauf; der Rest folgt im nächsten
EMPFAENGER_JE_LAUF: Final = 500

#: Einen endgültig gescheiterten Versand nimmt der nächste Lauf wieder auf, frühestens nach dieser Zeit (ohne Worker könnte
#: er noch laufen) und höchstens so lange nach dem geplanten Zeitpunkt
ERNEUT_NACH: Final = timedelta(minutes=10)
AUFGEBEN_NACH: Final = timedelta(days=1)

#: Parameter im Link einer Mail oder Push-Mitteilung: Die geöffnete Seite in Work markiert die Benachrichtigung damit als
#: gelesen (``static/js/notifications.js``)
KENNUNG_IM_LINK: Final = "benachrichtigung"

SALZ_ABBESTELLEN: Final = "work.benachrichtigung.abbestellen"

#: Überschriften der Bereiche in einer Sammelmail (Schlüssel aus ``PREFERENCE_CATEGORIES``)
BEREICHE: Final[dict[str, str]] = {
    "meetings": "Sitzungen und Termine",
    "tasks": "Aufgaben",
    "motions": "Dokumente",
    "faction": "Interne Sitzungen",
    "organization": "Organisation",
    "support": "Support",
    "system": "Mitteilungen",
}


# ---------------------------------------------------------------------------
# Wann
# ---------------------------------------------------------------------------


def _ortszeit(tag: datetime, uhrzeit: time) -> datetime:
    return timezone.make_aware(datetime.combine(tag.date(), uhrzeit))


def _uhrzeit(wert: Any) -> time | None:
    """Uhrzeit aus dem Modell; ein frisch angelegter Datensatz trägt den Standard noch als Text."""
    if isinstance(wert, str):
        try:
            return time.fromisoformat(wert)
        except ValueError:
            return None
    return wert if isinstance(wert, time) else None


def ruhezeit(prefs: NotificationPreference, jetzt: datetime | None = None) -> tuple[datetime, datetime] | None:
    """Beginn und Ende der laufenden Ruhezeit oder ``None``, wenn gerade keine gilt."""
    beginn, ende = _uhrzeit(prefs.quiet_hours_start), _uhrzeit(prefs.quiet_hours_end)
    if not prefs.quiet_hours_enabled or beginn is None or ende is None or beginn == ende:
        return None
    lokal = timezone.localtime(jetzt)
    uhr = lokal.time()
    if beginn < ende:
        return (_ortszeit(lokal, beginn), _ortszeit(lokal, ende)) if beginn <= uhr < ende else None
    # Über Mitternacht, etwa 22:00 bis 07:00
    if uhr >= beginn:
        return _ortszeit(lokal, beginn), _ortszeit(lokal + timedelta(days=1), ende)
    return (_ortszeit(lokal - timedelta(days=1), beginn), _ortszeit(lokal, ende)) if uhr < ende else None


def ruhezeit_ende(prefs: NotificationPreference | None, jetzt: datetime | None = None) -> datetime | None:
    """Ende der laufenden Ruhezeit oder ``None``, wenn gerade keine gilt."""
    grenzen = ruhezeit(prefs, jetzt) if prefs is not None else None
    return grenzen[1] if grenzen else None


def naechste_zusammenfassung(prefs: NotificationPreference, jetzt: datetime | None = None) -> datetime:
    """Zeitpunkt der nächsten täglichen bzw. wöchentlichen Zusammenfassung, nie in der Ruhezeit."""
    lokal = timezone.localtime(jetzt)
    tag = lokal
    if prefs.email_digest == "weekly":
        tag += timedelta(days=(ZUSAMMENFASSUNG_WOCHENTAG - lokal.weekday()) % 7)
    termin = _ortszeit(tag, ZUSAMMENFASSUNG_UM)
    if termin <= lokal:
        termin = _ortszeit(tag + timedelta(days=7 if prefs.email_digest == "weekly" else 1), ZUSAMMENFASSUNG_UM)
    return ruhezeit_ende(prefs, termin) or termin


def buendeln_minuten() -> int:
    """Abstand, in dem weitere Mails gesammelt werden; 0 schaltet das Bündeln ab."""
    return max(0, int(getattr(settings, "WORK_BENACHRICHTIGUNG_BUENDELN_MINUTEN", 10)))


def zeitplan_laeuft() -> bool:
    """Gibt es einen Worker mit Zeitplänen? Nur dann darf eine Mail auf einen späteren Lauf warten."""
    from django.tasks import task_backends

    from apps.events.tasks_backend import JournalBackend

    return isinstance(task_backends["default"], JournalBackend)


def mail_erwuenscht(prefs: NotificationPreference | None, notification_type: str) -> bool:
    """Will die Person zu dieser Art überhaupt Mails (sofort oder gesammelt)? Ohne Einstellung: ja."""
    if prefs is None:
        return True
    return prefs.email_digest != "never" and prefs.is_type_enabled(notification_type, "email")


def _naechster_platz(notification: Notification, jetzt: datetime) -> datetime:
    """
    Zeitpunkt der Mail bei „Sofort“: jetzt, wenn zuletzt keine ging; sonst mit den übrigen des Zeitfensters.

    Wartet schon eine Sammelmail, kommt die Benachrichtigung mit hinein.
    """
    abstand = timedelta(minutes=buendeln_minuten())
    if not abstand or not zeitplan_laeuft():
        return jetzt
    letzte = (
        Notification.objects.filter(recipient_id=notification.recipient_id, email_ab__gt=jetzt - abstand)
        .exclude(pk=notification.pk)
        .aggregate(letzte=Max("email_ab"))["letzte"]
    )
    if letzte is None:
        return jetzt
    # Liegt der Zeitpunkt noch vor uns, wartet dort schon eine Sammelmail (oder das Ende der Ruhezeit)
    return cast(datetime, letzte) if letzte > jetzt else cast(datetime, letzte) + abstand


def zeitpunkt(
    notification: Notification, prefs: NotificationPreference, jetzt: datetime | None = None
) -> datetime | None:
    """Ab wann die Mail zu dieser Benachrichtigung gehen darf; ``None``: keine Mail."""
    jetzt = jetzt or timezone.now()
    if not mail_erwuenscht(prefs, notification.notification_type):
        return None
    if prefs.email_digest in ("daily", "weekly"):
        return naechste_zusammenfassung(prefs, jetzt)
    return ruhezeit_ende(prefs, jetzt) or _naechster_platz(notification, jetzt)


def planen(notification: Notification) -> None:
    """Mail zu einer neuen Benachrichtigung: gleich als Auftrag oder vorgemerkt für die nächste Sammelmail."""
    prefs, _ = NotificationPreference.objects.get_or_create(membership=notification.recipient)
    jetzt = timezone.now()
    ab = zeitpunkt(notification, prefs, jetzt)
    if ab is None:
        return
    notification.email_ab = ab
    if ab <= jetzt:
        notification.email_buendel = notification.pk
    notification.save(update_fields=["email_ab", "email_buendel"])
    if ab > jetzt:
        return

    # Mail-Auftrag (Warteschlange "mail"): mit TASKS_BACKEND=journal im Runner, sonst sofort.
    # Aus einem Ereignis mit Idempotenzschlüssel je Ereignis und Empfänger (Issue #529).
    from apps.events.tasks_backend import enqueue_once
    from apps.work.background_tasks import send_notification_email_task

    enqueue_once(cast(Any, send_notification_email_task), _einzelschluessel(notification), str(notification.id))


def _einzelschluessel(notification: Notification) -> str:
    """Idempotenzschlüssel des Auftrags zu einer einzelnen Mail."""
    return str(notification.event_key or notification.pk)


def neu_planen(membership: Any) -> int:
    """
    Nach geänderten Einstellungen: Vorgemerktes auf den neuen Zeitpunkt legen oder verwerfen. Wer von „Wöchentlich“ auf
    „Sofort“ wechselt, bekommt Gesammeltes mit dem nächsten Lauf; wer Mails abstellt, keine mehr. Was schon fällig ist und
    nur noch auf den Lauf wartet, bleibt fällig, sonst verschöbe jedes Speichern die Zusammenfassung um einen Tag.
    """
    prefs = NotificationPreference.objects.filter(membership=membership).first()
    if prefs is None:
        return 0
    jetzt = timezone.now()
    geaendert = 0
    for notification in _vorgemerkt().filter(recipient=membership):
        ab: datetime | None = None
        if mail_erwuenscht(prefs, notification.notification_type):
            if notification.email_ab <= jetzt:
                ab = ruhezeit_ende(prefs, jetzt) or notification.email_ab
            elif prefs.email_digest in ("daily", "weekly"):
                ab = naechste_zusammenfassung(prefs, jetzt)
            else:
                ab = ruhezeit_ende(prefs, jetzt) or jetzt
        if ab != notification.email_ab:
            Notification.objects.filter(pk=notification.pk).update(email_ab=ab)
            geaendert += 1
    return geaendert


# ---------------------------------------------------------------------------
# Was zusammenkommt
# ---------------------------------------------------------------------------


def _vorgemerkt() -> Any:
    """Benachrichtigungen, die auf eine Sammelmail warten."""
    return Notification.objects.filter(email_ab__isnull=False, email_buendel__isnull=True, email_sent=False)


def _gescheiterte_vormerken(jetzt: datetime) -> None:
    """
    Was einer Mail zugeordnet, aber nicht versendet ist und keinen Auftrag mehr hat, wartet wieder auf den Lauf: Der
    Mailserver war zu lange nicht erreichbar, oder ohne Worker wiederholt niemand. Nach ``AUFGEBEN_NACH`` steht es nur
    noch in mandari. An den Postausgang Übergebenes gilt als versendet (``senden``), um dessen Wiederholung kümmert er sich.

    Ohne Obergrenze: Solange der Mailserver schweigt, warten die ältesten auf ihren Auftrag; sie dürfen den jüngeren, deren
    Auftrag tot ist, nicht den Platz nehmen.
    """
    from apps.events.tasks_backend import pending_keys
    from apps.work.background_tasks import benachrichtigungen_mailen, send_notification_email_task

    zeilen = Notification.objects.filter(
        email_buendel__isnull=False,
        email_sent=False,
        email_ab__gt=jetzt - AUFGEBEN_NACH,
        email_ab__lte=jetzt - ERNEUT_NACH,
    ).only("pk", "event_key", "email_buendel")
    for schritt in batched(list(zeilen), EMPFAENGER_JE_LAUF):
        einzeln = {
            _einzelschluessel(zeile): zeile.email_buendel for zeile in schritt if zeile.email_buendel == zeile.pk
        }
        gesammelt = {
            str(zeile.email_buendel): zeile.email_buendel for zeile in schritt if zeile.email_buendel != zeile.pk
        }
        for auftrag, buendel in ((send_notification_email_task, einzeln), (benachrichtigungen_mailen, gesammelt)):
            for schluessel in pending_keys(cast(Any, auftrag), buendel):
                del buendel[schluessel]
        Notification.objects.filter(
            email_buendel__in=[*einzeln.values(), *gesammelt.values()], email_sent=False
        ).update(email_buendel=None)


def buendeln(jetzt: datetime | None = None) -> dict[str, int]:
    """
    Zeitplan: fällige Benachrichtigungen je Mitgliedschaft zu einer Mail zusammenfassen und einreihen.

    Ist eine fällig, kommt alles Vorgemerkte der Person mit, sonst folgte kurz darauf die nächste Mail. Gelesenes
    entfällt. Mit Worker stehen Zuordnen und Einreihen in einer Transaktion: Ein Abbruch lässt nichts halb zugeordnet
    zurück. Ohne ihn geht die Mail gleich hier hinaus, nach der Transaktion; scheitert sie, sind die übrigen Personen
    trotzdem an der Reihe. Endgültig Gescheitertes nimmt der Lauf wieder auf (``_gescheiterte_vormerken``).
    """
    from django.tasks import TaskResultStatus

    from apps.events.tasks_backend import enqueue_once
    from apps.work.background_tasks import benachrichtigungen_mailen

    auftrag = cast(Any, benachrichtigungen_mailen)
    jetzt = jetzt or timezone.now()
    mit_worker = zeitplan_laeuft()
    _gescheiterte_vormerken(jetzt)
    faellig = _vorgemerkt().filter(email_ab__lte=jetzt).order_by().values_list("recipient_id", flat=True).distinct()
    ergebnis = {"mails": 0, "benachrichtigungen": 0, "gelesen": 0}
    for recipient_id in list(faellig[:EMPFAENGER_JE_LAUF]):
        with transaction.atomic():
            zeilen = list(
                _vorgemerkt()
                .filter(recipient_id=recipient_id)
                .select_for_update(skip_locked=True)
                .values_list("pk", "is_read")
            )
            gelesen = [pk for pk, ist_gelesen in zeilen if ist_gelesen]
            offen = [pk for pk, ist_gelesen in zeilen if not ist_gelesen]
            if gelesen:
                Notification.objects.filter(pk__in=gelesen).update(email_ab=None)
                ergebnis["gelesen"] += len(gelesen)
            if not offen:
                continue
            kennung = uuid.uuid4()
            Notification.objects.filter(pk__in=offen).update(email_buendel=kennung)
            if mit_worker:
                enqueue_once(auftrag, str(kennung), str(kennung))
        if not mit_worker and auftrag.enqueue(str(kennung)).status == TaskResultStatus.FAILED:
            logger.warning("Sammelmail %s nicht versendet, der nächste Lauf versucht es erneut", kennung)
            continue
        ergebnis["mails"] += 1
        ergebnis["benachrichtigungen"] += len(offen)
    return ergebnis


def noch_zustellen(notification: Notification, prefs: NotificationPreference | None) -> str | None:
    """Grund, warum eine Benachrichtigung doch nicht (mehr) per Mail geht, sonst ``None``."""
    from apps.work.background_tasks import _empfaenger_hindernis

    if notification.is_read:
        return "already read in mandari"
    if isinstance(notification.metadata, dict) and notification.metadata.get(ANNOUNCEMENT_WITHDRAWN_KEY):
        return "announcement withdrawn"
    if not mail_erwuenscht(prefs, notification.notification_type):
        return "email disabled for this type"
    if not cast(Any, notification.recipient).user.email:
        return "recipient has no email address"
    return _empfaenger_hindernis(notification)


def buendel_senden(kennung: str) -> int:
    """Auftrag: die Benachrichtigungen eines Bündels in einer Mail versenden; liefert ihre Zahl (0: nichts zu tun)."""
    zeilen = list(
        Notification.objects.filter(email_buendel=kennung, email_sent=False)
        .select_related("recipient__user", "recipient__organization", "actor__user")
        .order_by("created_at")
    )
    if not zeilen:
        return 0
    prefs = NotificationPreference.objects.filter(membership=zeilen[0].recipient).first()
    entfallen = [zeile for zeile in zeilen if noch_zustellen(zeile, prefs) is not None]
    if entfallen:
        Notification.objects.filter(pk__in=[zeile.pk for zeile in entfallen]).update(email_ab=None, email_buendel=None)
    offen = [zeile for zeile in zeilen if zeile not in entfallen]
    if not offen:
        return 0
    ende = ruhezeit_ende(prefs)
    if ende is not None:
        # Seit dem Einreihen hat die Ruhezeit begonnen: danach mit allem, was bis dahin noch kommt
        Notification.objects.filter(pk__in=[zeile.pk for zeile in offen]).update(email_ab=ende, email_buendel=None)
        return 0
    senden(offen, prefs, schluessel=f"{SCHLUESSEL_BUENDEL}{kennung}:{len(offen)}")
    return len(offen)


def _neu_vormerken(kennungen: Sequence[Any], ab: datetime | None) -> None:
    """Einträge einer verworfenen Mail aus ihr lösen: neu geplant zu ``ab``, bei ``None`` ohne Mail."""
    Notification.objects.filter(pk__in=kennungen).update(
        email_ab=ab, email_buendel=None, email_sent=False, email_sent_at=None
    )


def einzelne_zustellen(kennung: str) -> bool:
    """Prüfung des Postausgangs vor jedem Versuch: Darf die Mail zu einer einzelnen Benachrichtigung noch hinaus?"""
    notification = Notification.objects.select_related("recipient__user").filter(pk=kennung).first()
    if notification is None:
        logger.info("Notification email dropped before delivery, notification no longer exists")
        return False
    prefs = NotificationPreference.objects.filter(membership=notification.recipient).first()
    grund = noch_zustellen(notification, prefs)
    if grund is not None:
        logger.info("Notification email %s dropped before delivery, %s", notification.pk, grund)
        return False
    ende = ruhezeit_ende(prefs)
    if ende is not None:
        # Die Ruhezeit begann, während die Mail wartete (etwa auf den Mailserver): Sie kommt danach mit der nächsten
        _neu_vormerken([notification.pk], ende)
        return False
    return True


def buendel_zustellen(schluessel: str) -> bool:
    """
    Prüfung des Postausgangs vor jedem Versuch: Darf die Sammelmail ``<kennung>:<anzahl>`` so noch hinaus?

    Hat die Person einen Eintrag inzwischen gelesen, die Art abbestellt oder den Bezug verloren oder ist einer gelöscht
    (dann fehlt er in der Anzahl), wird die ganze Mail verworfen und der Rest neu vorgemerkt: Eine fertige Mail lässt sich
    nicht kürzen. Hat inzwischen die Ruhezeit begonnen, kommt sie danach neu.
    """
    kennung, _, anzahl = schluessel.partition(":")
    zeilen = list(Notification.objects.filter(email_buendel=kennung).select_related("recipient__user"))
    if not zeilen:
        return False
    prefs = NotificationPreference.objects.filter(membership=zeilen[0].recipient).first()
    entfallen = [zeile.pk for zeile in zeilen if noch_zustellen(zeile, prefs) is not None]
    ende = ruhezeit_ende(prefs)
    if ende is None and not entfallen and str(len(zeilen)) == anzahl:
        return True
    rest = [zeile.pk for zeile in zeilen if zeile.pk not in entfallen]
    _neu_vormerken(entfallen, None)
    _neu_vormerken(rest, ende or timezone.now())
    logger.info("Sammelmail %s verworfen, %s Benachrichtigung(en) neu vorgemerkt", kennung, len(rest))
    return False


# ---------------------------------------------------------------------------
# Die Mail
# ---------------------------------------------------------------------------


def _basis() -> str:
    return str(getattr(settings, "SITE_URL", "http://localhost:8000")).rstrip("/")


def bezug(notification: Notification) -> str:
    """Kennung des Gegenstands (Aufgabe, Dokument, Sitzung), damit Mails dazu im Postfach zusammenstehen."""
    metadaten = notification.metadata if isinstance(notification.metadata, dict) else {}
    for name in ("task_id", "motion_id", "meeting_id", "termin_id", "umfrage_id", "ticket_id"):
        if metadaten.get(name):
            return f"{name.removesuffix('_id')}-{metadaten[name]}"
    return ""


def kopfzeilen(offen: Sequence[Notification]) -> dict[str, str]:
    """Kopfzeilen einer Benachrichtigungsmail: Abbestellen mit einem Klick, keine Abwesenheitsantworten, Themenfaden."""
    membership = offen[0].recipient
    host = urlsplit(_basis()).hostname or "mandari"
    kopf = {
        "List-Unsubscribe": f"<{abbestell_link(membership)}>",
        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        "List-Id": f"Benachrichtigungen <{membership.organization.slug}.work.{host}>",
        "Auto-Submitted": "auto-generated",
        "X-Auto-Response-Suppress": "All",
    }
    faden = bezug(offen[0]) if len(offen) == 1 else ""
    if faden:
        kopf["References"] = kopf["In-Reply-To"] = f"<{faden}.work@{host}>"
    return kopf


def betreff(offen: Sequence[Notification], prefs: NotificationPreference | None) -> str:
    """Betreff mit Organisation: Wer in mehreren mitarbeitet, sieht im Posteingang, worum es geht."""
    organisation = offen[0].recipient.organization.name
    if len(offen) == 1:
        return f"{offen[0].title} ({organisation})"
    if prefs is not None and prefs.email_digest == "weekly":
        return f"Wochenzusammenfassung: {len(offen)} Benachrichtigungen ({organisation})"
    if prefs is not None and prefs.email_digest == "daily":
        return f"Tageszusammenfassung: {len(offen)} Benachrichtigungen ({organisation})"
    return f"{len(offen)} neue Benachrichtigungen ({organisation})"


def link_mit_kennung(notification: Notification) -> str:
    """
    Ziel der Benachrichtigung in mandari, in Work mit ihrer Kennung: Die geöffnete Seite markiert sie damit als gelesen.
    Ohne eigenes Ziel die Übersicht; nie eine Adresse außerhalb von mandari.
    """
    ziel = str(notification.link or "")
    teile = urlsplit(ziel)
    if not ziel.startswith("/") or ziel.startswith("//") or teile.netloc or "\\" in ziel:
        slug = cast(Any, notification.recipient).organization.slug
        teile = urlsplit(reverse("work:notifications", kwargs={"org_slug": slug}))
    if not teile.path.startswith("/work/"):
        return ziel
    parameter = [*parse_qsl(teile.query, keep_blank_values=True), (KENNUNG_IM_LINK, str(notification.pk))]
    return urlunsplit(("", "", teile.path, urlencode(parameter), teile.fragment))


def _bereich(notification_type: str) -> str:
    for bereich, arten in PREFERENCE_CATEGORIES.items():
        if notification_type in arten:
            return bereich
    return "system"


def _gruppen(offen: Sequence[Notification]) -> list[dict[str, Any]]:
    """Nach Bereichen in der Reihenfolge der Einstellungen, darin die neueste zuerst."""
    gruppen: dict[str, list[dict[str, Any]]] = {}
    for notification in sorted(offen, key=lambda n: n.created_at, reverse=True)[:HOECHSTENS_IN_MAIL]:
        eintrag = {
            "benachrichtigung": notification,
            "ziel": link_mit_kennung(notification) if notification.link else "",
        }
        gruppen.setdefault(_bereich(notification.notification_type), []).append(eintrag)
    return [
        {"titel": titel, "eintraege": gruppen[bereich]} for bereich, titel in BEREICHE.items() if bereich in gruppen
    ]


def inhalt(offen: Sequence[Notification], prefs: NotificationPreference | None) -> tuple[str, dict[str, Any]]:
    """Vorlage und Kontext der Mail zu einer oder mehreren Benachrichtigungen derselben Mitgliedschaft."""
    membership = offen[0].recipient
    organisation = membership.organization
    basis = _basis()
    vorlage = "notification" if len(offen) == 1 else "sammlung"
    return f"work/notifications/email/{vorlage}.html", {
        "notification": offen[0],
        "ziel": link_mit_kennung(offen[0]) if offen[0].link else "",
        "gruppen": _gruppen(offen),
        "weitere": max(0, len(offen) - HOECHSTENS_IN_MAIL),
        "betreff": betreff(offen, prefs),
        "zusammenfassung": prefs.email_digest if prefs is not None else "instant",
        "organisation": organisation,
        "actor": offen[0].actor,
        "base_url": basis,
        "uebersicht_url": basis + reverse("work:notifications", kwargs={"org_slug": organisation.slug}),
        "einstellungen_url": basis + reverse("work:notification_preferences", kwargs={"org_slug": organisation.slug}),
        "abbestellen_url": abbestell_link(membership),
    }


def senden(offen: Sequence[Notification], prefs: NotificationPreference | None, *, schluessel: str) -> None:
    """
    Eine Mail zu einer oder mehreren Benachrichtigungen derselben Mitgliedschaft versenden und vermerken.

    Beides in einer Transaktion: Liegt die fertige Mail im Postausgang, gelten genau ihre Einträge als versendet. Ein
    wiederholter Auftrag kann sie danach weder ändern noch Einträge aus ihr lösen, die der Postausgang dann nicht mehr prüfte.
    """
    membership = offen[0].recipient
    vorlage, kontext = inhalt(offen, prefs)
    html, text = render_email(vorlage, kontext)
    with transaction.atomic():
        mail.send(
            kind=MAILART,
            subject=str(kontext["betreff"]),
            body=text,
            html_body=html,
            to=[membership.user.email],
            organization=membership.organization,
            idempotency_key=schluessel,
            headers=kopfzeilen(offen),
        )
        # Versendet bzw. zum Versand angenommen
        Notification.objects.filter(pk__in=[zeile.pk for zeile in offen]).update(
            email_sent=True, email_sent_at=timezone.now()
        )


# ---------------------------------------------------------------------------
# Abbestellen ohne Anmeldung
# ---------------------------------------------------------------------------


def abbestell_link(membership: Any) -> str:
    """Link in Mail und Kopfzeile. Er kann nur Mails dieser Mitgliedschaft umstellen und läuft deshalb nicht ab."""
    token = signing.Signer(salt=SALZ_ABBESTELLEN).sign_object(str(membership.pk))
    return _basis() + reverse("work:benachrichtigung_abbestellen", kwargs={"token": token})


def mitgliedschaft_aus(token: str) -> Any | None:
    """Mitgliedschaft zu einem Link oder ``None`` (ungültig, gelöscht)."""
    from django.core.exceptions import ValidationError

    from apps.tenants.models import Membership

    try:
        kennung = signing.Signer(salt=SALZ_ABBESTELLEN).unsign_object(token)
        return Membership.objects.select_related("organization").filter(pk=str(kennung)).first()
    except (signing.BadSignature, ValueError, ValidationError):
        return None


#: Auswahl auf der Seite zum Abbestellen
UMSTELLUNGEN: Final[dict[str, str]] = {
    "daily": "Einmal täglich gesammelt",
    "weekly": "Einmal wöchentlich gesammelt",
    "aus": "Keine E-Mails mehr",
}


def umstellen(membership: Any, wahl: str) -> NotificationPreference:
    """E-Mails einer Mitgliedschaft beenden oder auf eine Zusammenfassung umstellen; Vorgemerktes zieht mit."""
    if wahl not in UMSTELLUNGEN:
        raise ValueError("Unbekannte Auswahl")
    prefs, _ = NotificationPreference.objects.get_or_create(membership=membership)
    prefs.email_enabled = wahl != "aus"
    if wahl != "aus":
        prefs.email_digest = wahl
    prefs.save(update_fields=["email_enabled", "email_digest", "updated_at"])
    neu_planen(membership)
    return prefs
