# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rundmail an alle Konten (Issue #1935).

Das System des Betreibers (ERP) schreibt Sicherheitshinweise, Betriebsmitteilungen, wichtige Informationen und
Mitteilungen zum Konto und übergibt die fertige Mail über die Provisioning-API v2
(``PUT /api/provisioning/v2/broadcasts/<ref>``, ``apps.provisioning.v2``). mandari verschickt sie selbst:

- **Empfänger:** aktive Konten mit bestätigter Adresse, dieselbe Regel wie beim Anmeldelink (#1923). Beim Anlegen
  hält :func:`festhalten` genau diese Konten fest (:class:`~apps.accounts.models.RundmailEmpfaenger`); wer danach
  seine Adresse bestätigt, bekommt die Rundmail nicht. Die Adressen verlassen mandari nie, nach außen gehen nur
  Anzahlen.
- **Versand:** Der Auftrag :func:`einreihen` legt je festgehaltenem Konto eine Mail der Art ``konto.rundmail`` in
  den Postausgang (immer als Auftrag, ``ALWAYS_QUEUED``), mit dem Idempotenzschlüssel
  ``konto.rundmail:<rundmail>:<konto>``, und vermerkt das Konto in derselben Transaktion als eingereiht (Zeile im
  Postausgang und Vermerk gibt es nur zusammen). Eine Wiederaufnahme reiht nur offene Konten ein, auch nachdem der
  Postausgang versendete Zeilen gelöscht hat. Ohne Postausgang (Aufträge nicht über das
  Journal) nimmt die Schnittstelle keine Rundmail an (:func:`postausgang_bereit`), ebenso keine, die größer ist als
  der Postausgang annimmt (:func:`passt_in_postausgang`): Beides schickte sonst direkt, ohne Idempotenz.
- **Prüfung vor dem Versand:** :func:`noch_zustellen` verwirft Mails an Konten, die inzwischen deaktiviert sind
  oder keine bestätigte Adresse mehr haben.
- **Stand:** :func:`stand` zählt die festgehaltenen Konten je Zustand und die Zeilen des Postausgangs je Status.
  Versendete Zeilen hält der Postausgang 14 Tage, fehlgeschlagene 90 Tage; die Zustände je Konto bleiben.

Gedacht nur für Dienstmitteilungen ohne Werbung (Sicherheit, Betrieb, Konto), deshalb ohne Abmeldelink. Den Grund
für den Empfang nennt das aufrufende System im Fuß der Mail.
"""

from __future__ import annotations

import logging
from typing import Any, Final

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, QuerySet
from django.tasks import task
from django.utils import timezone

from apps.common import mail
from apps.common.feldverschluesselung import Unlesbar

from .models import Rundmail, RundmailEmpfaenger, User

logger = logging.getLogger(__name__)

MAILART: Final = "konto.rundmail"
POSTAUSGANG_MAX_VORGABE: Final = 20 * 1024 * 1024


def empfaenger() -> QuerySet[User]:
    """Alle Konten, die eine neue Rundmail bekämen: aktiv und mit bestätigter Adresse."""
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


def passt_in_postausgang(text: str, html: str) -> bool:
    """
    Nimmt der Postausgang die Mail an? Größere Mails schickt ``mail.send`` direkt, ohne Idempotenzschlüssel und ohne
    Prüfung vor dem Versand; für Rundmails nie. Größe wie ``Mail.size`` (Text und HTML, keine Anhänge).
    """
    grenze = int(getattr(settings, "MAIL_QUEUE_MAX_BYTES", POSTAUSGANG_MAX_VORGABE))
    return len(text.encode("utf-8")) + len(html.encode("utf-8")) <= grenze


def festhalten(rundmail: Rundmail, konto_ids: list[Any]) -> None:
    """Empfängerkreis beim Anlegen festhalten: je Konto eine offene Zeile."""
    RundmailEmpfaenger.objects.bulk_create(
        [RundmailEmpfaenger(rundmail=rundmail, konto_id=konto_id) for konto_id in konto_ids], batch_size=1000
    )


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


def _vermerken(eintrag: RundmailEmpfaenger, zustand: str) -> None:
    RundmailEmpfaenger.objects.filter(pk=eintrag.pk).update(zustand=zustand)


@task(queue_name="mail")
def einreihen(rundmail_id: str) -> int:
    """
    Auftrag: je offenem Empfänger eine Mail in den Postausgang, dann Status „eingereiht“.

    Ist eine Adresse gerade nicht lesbar (Tresor nicht erreichbar), scheitert der Auftrag; der Worker wiederholt ihn
    und reiht nur noch offene Konten ein. Übersprungen werden Konten, die inzwischen gelöscht, deaktiviert oder ohne
    bestätigte Adresse sind, und solche mit vernichtetem Personenschlüssel (Adresse leer).
    """
    rundmail = Rundmail.objects.filter(pk=rundmail_id).first()
    if rundmail is None:
        return 0
    if not postausgang_bereit() or not passt_in_postausgang(rundmail.text, rundmail.html):
        # Die Schnittstelle nimmt solche Rundmails nicht an; ändert sich die Einstellung erst nach dem Anlegen,
        # wird nie direkt geschickt (ohne Idempotenz und ohne Vermerk in derselben Transaktion)
        logger.error("Rundmail %s: Postausgang aus oder Mail zu groß, nichts eingereiht", rundmail.ref)
        return 0
    antwort = [rundmail.antwort_an] if rundmail.antwort_an else None
    offen = (
        RundmailEmpfaenger.objects.filter(rundmail=rundmail, zustand=RundmailEmpfaenger.Zustand.OFFEN)
        .select_related("konto")
        .order_by("pk")
    )
    eingereiht = 0
    for eintrag in offen.iterator(chunk_size=200):
        konto = eintrag.konto
        if konto is None or not konto.is_active or not konto.email_verified:
            _vermerken(eintrag, RundmailEmpfaenger.Zustand.UEBERSPRUNGEN)
            continue
        adresse = konto.email
        if isinstance(adresse, Unlesbar):
            raise RuntimeError("Rundmail: Adresse eines Kontos gerade nicht lesbar, Auftrag wird wiederholt")
        if not adresse:
            _vermerken(eintrag, RundmailEmpfaenger.Zustand.UEBERSPRUNGEN)
            continue
        with transaction.atomic():
            # Postausgang und Vermerk zusammen: kein Abbruchfenster, in dem die Mail liegt und das Konto offen bleibt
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
            _vermerken(eintrag, RundmailEmpfaenger.Zustand.EINGEREIHT)
        eingereiht += 1
    Rundmail.objects.filter(pk=rundmail.pk, status=Rundmail.Status.LAEUFT).update(
        status=Rundmail.Status.EINGEREIHT, eingereiht_am=timezone.now()
    )
    zaehlung = zustaende(rundmail)
    logger.info(
        "Rundmail %s: %s Mails eingereiht (%s in diesem Lauf), %s übersprungen",
        rundmail.ref,
        zaehlung["eingereiht"],
        eingereiht,
        zaehlung["uebersprungen"],
    )
    return eingereiht


def zustaende(rundmail: Rundmail) -> dict[str, int]:
    """Festgehaltene Empfänger je Zustand (offen, eingereiht, übersprungen)."""
    zeilen = (
        RundmailEmpfaenger.objects.filter(rundmail=rundmail).order_by().values("zustand").annotate(anzahl=Count("id"))
    )
    je_zustand = {zeile["zustand"]: zeile["anzahl"] for zeile in zeilen}
    return {zustand: int(je_zustand.get(zustand, 0)) for zustand in RundmailEmpfaenger.Zustand.values}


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
    zaehlung = zustaende(rundmail)
    return {
        "ref": rundmail.ref,
        "category": rundmail.kategorie,
        "subject": rundmail.betreff,
        "status": rundmail.status,
        "recipient_count": rundmail.empfaenger_anzahl,
        "queued_count": zaehlung[RundmailEmpfaenger.Zustand.EINGEREIHT],
        "skipped_count": zaehlung[RundmailEmpfaenger.Zustand.UEBERSPRUNGEN],
        "pending_count": zaehlung[RundmailEmpfaenger.Zustand.OFFEN],
        "delivery": zustellung(rundmail),
        "created_at": rundmail.erstellt_am.isoformat(),
        "queued_at": rundmail.eingereiht_am.isoformat() if rundmail.eingereiht_am else None,
    }
