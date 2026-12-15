# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Support-Tickets als Befehle (Issue #1590): anlegen, antworten, schließen, wieder öffnen.

- ``work.support_ticket.create`` (Recht „Support-Tickets erstellen“): Ticket mit Beschreibung und bis zu fünf
  Anlagen; das Support-Team wird benachrichtigt.
- ``work.support_ticket.reply``, ``.close`` und ``.reopen`` (Recht „Support anzeigen“): nur wer das Ticket erstellt
  hat oder den Support der Organisation verwaltet (``support.manage``). Eine Antwort öffnet ein wartendes,
  zurückgestelltes oder gelöstes Ticket wieder. Ein an das Ticketsystem des Betreibers übergebenes Ticket (Issue
  #1952) läuft per E-Mail weiter; die drei Befehle lehnen es ab.

Beschreibung und Nachrichten liegen verschlüsselt (``set_description_encrypted``, ``set_content_encrypted``).
Anlagen gehen als Anlagen des Befehls mit; ungeeignete (Dateityp, über 10 MB) fallen wie bisher stillschweigend weg,
das Ticket bzw. die Nachricht bleibt. Ein Ticket, das die Person nicht sehen darf, ist 404. Das Prüfprotokoll nennt nur
Ticket und Status, nie Betreff oder Text.
"""

from __future__ import annotations

from typing import Any, Final, cast

from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.common.uploads import DOCUMENTS, MB, validate_upload
from hub.commands import CommandError, HandlerResult

from ..support import ereignisse as support_ereignisse
from ..support.models import SupportTicket, SupportTicketAttachment, SupportTicketMessage
from . import Kontext, befehl, formulare

ANLEGEN: Final = "work.support_ticket.create"
ANTWORTEN: Final = "work.support_ticket.reply"
SCHLIESSEN: Final = "work.support_ticket.close"
WIEDER_OEFFNEN: Final = "work.support_ticket.reopen"

ERSTELLEN: Final = "support.create"
SEHEN: Final = "support.view"
#: Wer alle Tickets der Organisation sieht und beantwortet (wie in den Ansichten)
VERWALTEN: Final = "support.manage"

UNBEKANNT: Final = "Das Ticket ist nicht bekannt."
PFLICHTFELDER: Final = "Bitte füllen Sie alle Pflichtfelder aus."
NACHRICHT_FEHLT: Final = "Bitte geben Sie eine Nachricht ein."
UEBERGEBEN: Final = (
    "Dieses Ticket bearbeitet das Support-Team per E-Mail weiter. Bitte antworten Sie auf die E-Mail des Supports."
)
MAX_ANLAGE: Final = 10 * MB
#: Status, aus denen eine Antwort das Ticket wieder öffnet bzw. „Wieder öffnen“ zulässig ist
ANTWORT_OEFFNET: Final = ("waiting", "on_hold", "resolved")
OEFFNEN_AUS: Final = ("resolved", "closed", "on_hold")


def _hub() -> Any:
    """NotificationHub spät importieren (Zyklus work.notifications → work.support)."""
    from apps.work.notifications.services import NotificationHub

    return NotificationHub


def _status_melden(ticket: SupportTicket, alt: str, kontext: Kontext) -> None:
    """Statuswechsel melden; ohne Abonnement ``benachrichtigung`` (aktiv) benachrichtigt der Aufruf selbst (#529)."""
    if not support_ereignisse.status_geaendert(ticket, alt, ticket.status, kontext.membership):
        _hub().notify_support_ticket_status_change(ticket, alt, ticket.status)


def _ticket(kontext: Kontext) -> SupportTicket:
    """Ticket der Organisation, das die Person sehen darf (erstellt oder Support verwalten), sonst 404."""
    ticket: SupportTicket = kontext.hole(
        SupportTicket, kontext.inhalt["support_ticket"], meldung=UNBEKANNT, sperren=True
    )
    if ticket.created_by_id != kontext.membership.pk and not kontext.darf(VERWALTEN):
        raise CommandError.of(404, "nicht-gefunden", UNBEKANNT)
    if ticket.an_helpdesk_uebergeben:
        raise CommandError.rule(UEBERGEBEN)
    return ticket


def _anlagen_speichern(kontext: Kontext, ticket: SupportTicket, nachricht: SupportTicketMessage | None = None) -> int:
    """Geeignete Anlagen an Ticket bzw. Nachricht speichern; liefert ihre Zahl."""
    gespeichert = 0
    for datei in formulare.dateien(kontext):
        try:
            validate_upload(datei, allowed=DOCUMENTS, max_bytes=MAX_ANLAGE, bezeichnung="Anlage")
        except ValidationError:
            continue  # ungeeignete Anlage übergehen, Ticket bzw. Nachricht bleibt bestehen
        SupportTicketAttachment.objects.create(
            ticket=ticket,
            message=nachricht,
            file=datei,
            filename=datei.name or "Anhang",
            mime_type=datei.content_type or "application/octet-stream",
            file_size=datei.size or 0,
        )
        gespeichert += 1
    return gespeichert


@befehl(ANLEGEN, recht=ERSTELLEN)
def anlegen(kontext: Kontext) -> HandlerResult:
    """Ticket anlegen; die Quittung nennt die Kennung des Tickets."""
    inhalt = kontext.inhalt
    betreff = str(inhalt.get("subject") or "").strip()
    beschreibung = str(inhalt.get("description") or "").strip()
    if not betreff or not beschreibung:
        raise CommandError.rule(PFLICHTFELDER)
    ticket = SupportTicket(
        organization=kontext.organization,
        subject=betreff,
        category=inhalt.get("category", "question"),
        priority=inhalt.get("priority", "normal"),
        created_by=kontext.membership,
    )
    cast(Any, ticket).set_description_encrypted(beschreibung)  # Verschlüsselung ohne Typangaben
    ticket.save()
    anlagen = _anlagen_speichern(kontext, ticket)
    _hub().notify_support_ticket_created(ticket, kontext.membership)
    kontext.protokoll("create", ticket, beschreibung="Support-Ticket", kategorie=ticket.category, anlagen=anlagen)
    return kontext.quittung(ticket)


@befehl(ANTWORTEN, recht=SEHEN)
def antworten(kontext: Kontext) -> HandlerResult:
    """Nachricht zum Ticket; ein wartendes, zurückgestelltes oder gelöstes Ticket ist danach wieder offen."""
    ticket = _ticket(kontext)
    text = str(kontext.inhalt.get("content") or "").strip()
    if not text:
        raise CommandError.rule(NACHRICHT_FEHLT, "content")
    nachricht = SupportTicketMessage(ticket=ticket, author_membership=kontext.membership)
    cast(Any, nachricht).set_content_encrypted(text)
    nachricht.save()
    anlagen = _anlagen_speichern(kontext, ticket, nachricht)

    ticket.last_customer_reply_at = timezone.now()
    alt = ticket.status
    if ticket.status in ANTWORT_OEFFNET:
        if ticket.status == "on_hold":
            ticket.on_hold_at = None
            ticket.on_hold_reason = ""
        ticket.status = "open"
        _status_melden(ticket, alt, kontext)
    ticket.save()
    kontext.protokoll("create", nachricht, beschreibung="Nachricht zu einem Support-Ticket", anlagen=anlagen)
    return kontext.quittung(ticket, message=str(nachricht.pk), status=ticket.status)


@befehl(SCHLIESSEN, recht=SEHEN)
def schliessen(kontext: Kontext) -> HandlerResult:
    """Ticket schließen."""
    ticket = _ticket(kontext)
    alt = ticket.status
    ticket.status = "closed"
    ticket.closed_at = timezone.now()
    ticket.save()
    _status_melden(ticket, alt, kontext)
    kontext.protokoll("status", ticket, beschreibung="Support-Ticket", status="closed")
    return kontext.quittung(ticket, status=ticket.status)


@befehl(WIEDER_OEFFNEN, recht=SEHEN)
def wieder_oeffnen(kontext: Kontext) -> HandlerResult:
    """
    Gelöstes, geschlossenes oder zurückgestelltes Ticket wieder öffnen. Bei einem offenen Ticket ändert sich nichts;
    die Quittung sagt unter ``reopened``, ob es wieder geöffnet wurde.
    """
    ticket = _ticket(kontext)
    if ticket.status not in OEFFNEN_AUS:
        return kontext.quittung(ticket, status=ticket.status, reopened=False)
    alt = ticket.status
    ticket.status = "open"
    ticket.resolved_at = None
    ticket.closed_at = None
    ticket.on_hold_at = None
    ticket.on_hold_reason = ""
    ticket.save()
    _status_melden(ticket, alt, kontext)
    kontext.protokoll("status", ticket, beschreibung="Support-Ticket", status="open")
    return kontext.quittung(ticket, status=ticket.status, reopened=True)
