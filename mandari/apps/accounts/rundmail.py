# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rundmail an alle Konten (Issue #1935).

Das System des Betreibers (ERP) schreibt Sicherheitshinweise, Betriebsmitteilungen, wichtige Informationen und
Mitteilungen zum Konto und übergibt die fertige Mail über die Provisioning-API v2
(``PUT /api/provisioning/v2/broadcasts/<ref>``, ``apps.provisioning.v2``). mandari verschickt sie selbst:

- **Empfänger:** aktive Konten mit bestätigter Adresse, dieselbe Regel wie beim Anmeldelink (#1923). Die Adressen
  verlassen mandari nie, nach außen gehen nur Anzahlen.
- **Versand:** Der Auftrag :func:`einreihen` legt je Konto eine Mail der Art ``konto.rundmail`` in den Postausgang
  (immer als Auftrag, ``ALWAYS_QUEUED``), mit dem Idempotenzschlüssel ``konto.rundmail:<rundmail>:<konto>``. Ein
  wiederholter oder doppelter Auftrag legt deshalb keine Mail zweimal an. Ohne Postausgang (Aufträge nicht über das
  Journal) nimmt die Schnittstelle keine Rundmail an (:func:`postausgang_bereit`): Ein Abbruch mitten im Versand
  würde sonst bei der Wiederholung alle bisherigen Empfänger ein zweites Mal anschreiben.
- **Prüfung vor dem Versand:** :func:`noch_zustellen` verwirft Mails an Konten, die inzwischen deaktiviert sind
  oder keine bestätigte Adresse mehr haben.
- **Stand:** :func:`stand` zählt die Zeilen des Postausgangs je Status. Versendete Zeilen hält der Postausgang
  14 Tage, fehlgeschlagene 90 Tage; danach bleiben nur die Zählungen an der Rundmail.

Gedacht nur für Dienstmitteilungen ohne Werbung (Sicherheit, Betrieb, Konto), deshalb ohne Abmeldelink. Den Grund
für den Empfang nennt das aufrufende System im Fuß der Mail.
"""

from __future__ import annotations

import logging
from typing import Any, Final

from django.core.exceptions import ValidationError
from django.db.models import Count, QuerySet
from django.tasks import task
from django.utils import timezone

from apps.common import mail
from apps.common.feldverschluesselung import Unlesbar

from .models import Rundmail, User

logger = logging.getLogger(__name__)

MAILART: Final = "konto.rundmail"


def empfaenger() -> QuerySet[User]:
    """Alle Konten, die eine Rundmail bekommen: aktiv und mit bestätigter Adresse."""
    return User.objects.filter(is_active=True, email_verified=True).order_by("pk")


def zahlen() -> dict[str, int]:
    """Anzahlen für die Rückfrage vor dem Versand; nie eine Adresse."""
    return {
        "count": empfaenger().count(),
        "unverified_count": User.objects.filter(is_active=True, email_verified=False).count(),
    }


def postausgang_bereit() -> bool:
    """Gehen Rundmails über den Postausgang (Idempotenz je Konto)? Sonst nimmt die Schnittstelle keine an."""
    return mail.queue_enabled(MAILART)


def schluessel(rundmail_id: Any, konto_id: Any) -> str:
    """Idempotenzschlüssel der Mail an ein Konto."""
    return f"{MAILART}:{rundmail_id}:{konto_id}"


def _praefix(rundmail_id: Any) -> str:
    return f"{MAILART}:{rundmail_id}:"


def noch_zustellen(idempotenzschluessel: str) -> bool:
    """Prüfung vor dem Versand (Postausgang): Ist das Konto noch aktiv und die Adresse bestätigt?"""
    teile = (idempotenzschluessel or "").split(":")
    if len(teile) != 3 or teile[0] != MAILART:
        return False
    try:
        return User.objects.filter(pk=teile[2], is_active=True, email_verified=True).exists()
    except (ValueError, ValidationError):  # keine UUID
        return False


def starten(rundmail: Rundmail) -> None:
    """Versand anstoßen: der Auftrag bekommt nur die Kennung der Rundmail."""
    einreihen.enqueue(str(rundmail.pk))


@task(queue_name="mail")
def einreihen(rundmail_id: str) -> int:
    """
    Auftrag: je Empfänger eine Mail in den Postausgang, dann Status „eingereiht“ mit den Zählungen.

    Ist eine Adresse gerade nicht lesbar (Tresor nicht erreichbar), scheitert der Auftrag; der Worker wiederholt ihn,
    schon eingereihte Mails legt der Idempotenzschlüssel nicht noch einmal an. Konten mit vernichtetem
    Personenschlüssel (Adresse leer) werden übersprungen.
    """
    rundmail = Rundmail.objects.filter(pk=rundmail_id).first()
    if rundmail is None:
        return 0
    antwort = [rundmail.antwort_an] if rundmail.antwort_an else None
    eingereiht = uebersprungen = 0
    for konto in empfaenger().iterator(chunk_size=200):
        adresse = konto.email
        if isinstance(adresse, Unlesbar):
            raise RuntimeError("Rundmail: Adresse eines Kontos gerade nicht lesbar, Auftrag wird wiederholt")
        if not adresse:
            uebersprungen += 1
            continue
        mail.send(
            kind=MAILART,
            subject=rundmail.betreff,
            body=rundmail.text,
            html_body=rundmail.html,
            to=[adresse],
            reply_to=antwort,
            via_organization=False,
            idempotency_key=schluessel(rundmail.pk, konto.pk),
        )
        eingereiht += 1
    Rundmail.objects.filter(pk=rundmail.pk).update(
        status=Rundmail.Status.EINGEREIHT,
        eingereiht_anzahl=eingereiht,
        uebersprungen_anzahl=uebersprungen,
        eingereiht_am=timezone.now(),
    )
    logger.info("Rundmail %s: %s Mails eingereiht, %s übersprungen", rundmail.ref, eingereiht, uebersprungen)
    return eingereiht


def zustellung(rundmail: Rundmail) -> dict[str, int]:
    """Zeilen des Postausgangs dieser Rundmail je Status (wartend, versendet, fehlgeschlagen)."""
    from apps.common.models import MailOutbox

    zeilen = (
        MailOutbox.objects.filter(idempotency_key__startswith=_praefix(rundmail.pk))
        .order_by()
        .values("status")
        .annotate(anzahl=Count("id"))
    )
    je_status = {zeile["status"]: zeile["anzahl"] for zeile in zeilen}
    return {
        "waiting": int(je_status.get(MailOutbox.Status.WARTEND, 0)),
        "sent": int(je_status.get(MailOutbox.Status.VERSENDET, 0)),
        "failed": int(je_status.get(MailOutbox.Status.FEHLGESCHLAGEN, 0)),
    }


def stand(rundmail: Rundmail) -> dict[str, Any]:
    """Stand einer Rundmail als Antwort der Schnittstelle: nur Anzahlen und Zeitpunkte, keine Adressen."""
    return {
        "ref": rundmail.ref,
        "category": rundmail.kategorie,
        "subject": rundmail.betreff,
        "status": rundmail.status,
        "recipient_count": rundmail.empfaenger_anzahl,
        "queued_count": rundmail.eingereiht_anzahl,
        "skipped_count": rundmail.uebersprungen_anzahl,
        "delivery": zustellung(rundmail),
        "created_at": rundmail.erstellt_am.isoformat(),
        "queued_at": rundmail.eingereiht_am.isoformat() if rundmail.eingereiht_am else None,
    }
