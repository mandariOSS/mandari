# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mails zum Kontaktformular (``api.contact_submit``): Hinweis an das Team und Bestätigung an die anfragende Person.

Mit ``INSIGHT_NOTIFICATION_SUBSCRIPTION=aktiv`` gehen beide als Auftrag im Worker raus (Issue #529), sonst wie bisher
aus der Anfrage. Ein Ereignis gibt es hier nicht: Die Anfrage gehört keiner Kommune und keinem Mandanten, die Hülle
verlangt aber einen (``tenant_ref``). Der Auftrag trägt nur die Kennung der Anfrage; Name, Adresse und Nachricht liest
er aus dem verschlüsselten Speicher. ``schatten`` gilt hier wie ``aus``.

Ohne Doppel: je Anfrage höchstens ein Auftrag (``enqueue_once``), angelegt in derselben Transaktion wie die Anfrage;
jede Mail mit eigenem Idempotenzschlüssel für den Postausgang. Ist eine Adresse gerade nicht zu entschlüsseln
(Tresor), wird der Auftrag wiederholt. Ohne Schalter wie bisher: erst die Anfrage speichern, dann die Mails; scheitern
sie, bleibt die Anfrage gespeichert.
"""

from __future__ import annotations

import logging
from typing import Any, Final

from django.conf import settings
from django.db import transaction
from django.tasks import task

from apps.common.mail import ereignisse

from . import benachrichtigung

logger = logging.getLogger(__name__)

#: Postfach des Teams für Anfragen aus dem Kontaktformular
TEAM: Final = "hello@mandari.de"

BETREFF: Final = {
    "demo": "Demo-Anfrage",
    "preise": "Preisanfrage",
    "support": "Support-Anfrage",
    "datenschutz": "Datenschutz-Anfrage",
    "sonstiges": "Kontaktanfrage",
}


def _admin_url(contact: Any) -> str:
    site_url = getattr(settings, "SITE_URL", "http://localhost:8000").rstrip("/")
    return f"{site_url}/admin/insight_core/contactrequest/{contact.id}/change/"


def eingegangen(felder: dict[str, Any], *, bestaetigen: bool, basis_url: str | None = None) -> Any:
    """
    Neue Anfrage aus den Feldern des Formulars anlegen, das Team informieren und, wenn ``bestaetigen`` (Drosselung je
    Adresse in der Anfrage), der anfragenden Person bestätigen: als Auftrag (zusammen mit der Anfrage angelegt) oder
    nach dem Speichern gleich. ``basis_url``: Adresse der Anwendung für den Verweis in den Admin (sonst ``SITE_URL``).
    """
    from ..models import ContactRequest

    with transaction.atomic():
        contact = ContactRequest.objects.create(**felder)
        if benachrichtigung.schalter() == "aktiv":
            from apps.events.tasks_backend import enqueue_once

            enqueue_once(kontakt_mails_versenden, f"kontakt:{contact.pk}", str(contact.pk), bestaetigen)
            return contact
    admin_url = f"{basis_url.rstrip('/')}/admin/insight_core/contactrequest/{contact.id}/change/" if basis_url else None
    try:
        with transaction.atomic():
            senden(contact, bestaetigen=bestaetigen, admin_url=admin_url)
    except Exception as exc:  # noqa: BLE001 – die Anfrage bleibt gespeichert, auch wenn die Mails scheitern
        # Ohne Fehlertext: Er kann die Adresse enthalten
        logger.error("Kontaktformular: Mails nicht versendet", extra={"fehler": type(exc).__name__})
    return contact


def senden(
    contact: Any, *, bestaetigen: bool, admin_url: str | None = None, idempotency_key: str | None = None
) -> None:
    """
    Beide Mails versenden und vermerken (``notification_sent``, ``confirmation_sent``). Aus dem Auftrag
    (``idempotency_key``) geht ein Fehler an den Auftrag: Seine Transaktion nimmt schon angelegte Mails zurück, und er
    wird wiederholt.
    """
    from apps.common import mail

    def _schluessel(teil: str) -> str | None:
        return f"{idempotency_key}:{teil}" if idempotency_key else None

    if mail.send_template(
        kind="insight.kontakt",
        subject=f"[Mandari] {BETREFF.get(contact.subject, 'Kontaktanfrage')} von {contact.name}",
        template_name="emails/contact/notification",
        context={"contact": contact, "admin_url": admin_url or _admin_url(contact)},
        to=[TEAM],
        reply_to=[contact.email],
        idempotency_key=_schluessel("team"),
        fail_silently=idempotency_key is None,
    ):
        contact.notification_sent = True
    # Die Bestätigung geht an eine frei eingetragene Adresse: je Adresse gedrosselt und ohne die eingegebenen Texte,
    # damit das Formular kein Werkzeug für Mails an Dritte ist
    if bestaetigen and mail.send_template(
        kind="insight.kontakt",
        subject="Ihre Anfrage bei Mandari - Bestätigung",
        template_name="emails/contact/confirmation",
        context={"contact": contact},
        to=[contact.email],
        idempotency_key=_schluessel("bestaetigung"),
        fail_silently=idempotency_key is None,
    ):
        contact.confirmation_sent = True
    contact.save(update_fields=["notification_sent", "confirmation_sent"])


@task(queue_name="mail")
def kontakt_mails_versenden(contact_id: str, bestaetigen: bool) -> bool:
    """Auftrag je Anfrage: frisch laden und versenden; ``False``, wenn die Anfrage inzwischen gelöscht ist."""
    from ..models import ContactRequest

    with transaction.atomic():
        contact = ContactRequest.objects.filter(pk=contact_id).first()
        if contact is None:
            return False
        ereignisse.lesbar(contact.email, contact.name)
        senden(contact, bestaetigen=bestaetigen, idempotency_key=f"kontakt:{contact_id}")
    return True
