# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Support-Tickets an das Ticketsystem des Betreibers übergeben (Issue #1952), über die Provisioning-API v2.

Mit ``WORK_SUPPORT_HELPDESK=aktiv`` holt das System des Betreibers (in der mandari-Cloud der Helpdesk im ERP) offene
Tickets ab und meldet die Übergabe mit seiner Ticketnummer zurück. Danach läuft das Ticket dort weiter; die Antwort
kommt per E-Mail an die Person, die es angelegt hat. Mit ``aus`` antworten alle Adressen 404 (``disabled``).

- ``GET /api/provisioning/v2/support-tickets/`` – noch nicht übergebene, nicht gelöste oder geschlossene Tickets,
  älteste zuerst, höchstens ``limit`` (Standard und Obergrenze 50), mit Verlauf und Angaben der Anlagen.
- ``GET …/support-tickets/<id>`` – ein Ticket in derselben Form.
- ``GET …/support-tickets/<id>/attachments/<anlage>`` – Datei einer Anlage.
- ``PUT …/support-tickets/<id>`` mit ``{"helpdesk_ref": 123, "messages_seen": 2}`` – Übergabe festhalten. Dieselbe
  Meldung noch einmal ändert nichts (200, ``changed: false``), eine andere Nummer gibt 409 ``ref_conflict``. Kam seit
  dem Abruf eine Nachricht hinzu (mehr als ``messages_seen``), bleibt das Ticket offen: 409 ``messages_changed``, das
  System holt das Ticket neu und trägt die Nachricht nach.

Schlüssel und Netzgrenze wie die übrige Provisioning-API v2 (``ProvisioningV2View``). Die Antworten enthalten Betreff,
Beschreibung und Verlauf entschlüsselt: Im Ticketsystem liegen sie nicht mehr mit dem Schlüssel der Organisation
verschlüsselt (``docs/DATENSCHUTZ.md``). Jede Übergabe steht im Sicherheitsprotokoll (Ereignis ``betrieb``, Aktion
``support_uebergabe``) mit Kennungen, ohne Inhalt.
"""

from __future__ import annotations

import uuid
from typing import Any, Final

from django.conf import settings
from django.db import transaction
from django.http import HttpRequest, HttpResponseBase, JsonResponse
from django.utils import timezone

from apps.provisioning.v2.services import ProvisioningError, validation_error
from apps.provisioning.v2.views import ProvisioningV2View, json_body
from apps.work.files import attachment_response

from .models import SupportTicket, SupportTicketAttachment

#: Tickets je Abruf (Standard und Obergrenze)
SEITE: Final = 50
#: Abgeschlossene Tickets bleiben in Work
ABGESCHLOSSEN: Final = ("resolved", "closed")
FELDER: Final = frozenset({"helpdesk_ref", "messages_seen"})
#: Ticketnummer des Systems: ganze Zahl ab 1 (Obergrenze der Spalte, PositiveIntegerField)
NUMMER_MAX: Final = 2_147_483_647


def aktiv() -> bool:
    """Übergabe an das Ticketsystem des Betreibers eingeschaltet (``WORK_SUPPORT_HELPDESK``)."""
    return getattr(settings, "WORK_SUPPORT_HELPDESK", "aus") == "aktiv"


def offene() -> Any:
    """Tickets, die noch übergeben werden: ohne Nummer im Ticketsystem, weder gelöst noch geschlossen."""
    return SupportTicket.objects.filter(helpdesk_ref__isnull=True).exclude(status__in=ABGESCHLOSSEN)


def _zeit(wert: Any) -> str | None:
    return wert.isoformat() if wert else None


def _person(membership: Any) -> dict[str, str] | None:
    user = getattr(membership, "user", None)
    if user is None:
        return None
    return {"name": user.get_full_name() or user.email, "email": user.email}


def als_dict(ticket: SupportTicket) -> dict[str, Any]:
    """Ticket mit Verlauf (auch internen Notizen) und Anlagen; Texte entschlüsselt."""
    organisation = ticket.organization
    nachrichten = [
        {
            "id": str(nachricht.pk),
            "created_at": _zeit(nachricht.created_at),
            "from": "support" if nachricht.author_staff_id else "customer",
            "author": (
                {"name": nachricht.author_staff.get_full_name() or "Support", "email": ""}
                if nachricht.author_staff is not None
                else _person(nachricht.author_membership)
            ),
            "internal": nachricht.is_internal,
            "text": nachricht.content,
        }
        for nachricht in ticket.messages.select_related("author_membership__user", "author_staff")
    ]
    anlagen = [
        {
            "id": str(anlage.pk),
            "message": str(anlage.message_id) if anlage.message_id else None,
            "filename": anlage.filename,
            "mime_type": anlage.mime_type,
            "size": anlage.file_size,
        }
        for anlage in ticket.attachments.all()
    ]
    return {
        "id": str(ticket.pk),
        "number": ticket.pk.hex[:8],
        "created_at": _zeit(ticket.created_at),
        "updated_at": _zeit(ticket.updated_at),
        "status": ticket.status,
        "category": ticket.category,
        "category_label": ticket.get_category_display(),
        "priority": ticket.priority,
        "priority_label": ticket.get_priority_display(),
        "subject": ticket.subject,
        "description": ticket.description,
        "organization": {
            "ref": organisation.provisioning_ref or None,
            "slug": organisation.slug,
            "name": organisation.name,
        },
        "requester": _person(ticket.created_by),
        "messages": nachrichten,
        "attachments": anlagen,
        "helpdesk_ref": ticket.helpdesk_ref,
        "handed_over_at": _zeit(ticket.helpdesk_uebergeben_am),
    }


def _kennung(wert: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(wert)
    except ValueError:
        return None


def _ganzzahl(wert: object, kleinste: int) -> int | None:
    if isinstance(wert, bool) or not isinstance(wert, int) or not kleinste <= wert <= NUMMER_MAX:
        return None
    return wert


def _uebergabe(data: object) -> tuple[int, int | None]:
    """``helpdesk_ref`` (ganze Zahl ab 1) und ``messages_seen`` (Anzahl Nachrichten beim Abruf, optional) aus dem
    Körper; sonst Fehler 400 je Feld."""
    if not isinstance(data, dict):
        raise validation_error({"__all__": "JSON-Objekt erwartet"})
    fehler = {str(feld): "unbekanntes Feld" for feld in sorted(set(data) - FELDER, key=str)}
    nummer = _ganzzahl(data.get("helpdesk_ref"), 1)
    gesehen = _ganzzahl(data.get("messages_seen"), 0) if "messages_seen" in data else None
    if nummer is None:
        fehler["helpdesk_ref"] = "ganze Zahl ab 1 erwartet"
    if "messages_seen" in data and gesehen is None:
        fehler["messages_seen"] = "ganze Zahl ab 0 erwartet"
    if fehler or nummer is None:
        raise validation_error(fehler)
    return nummer, gesehen


class _UebergabeView(ProvisioningV2View):
    """Wie ``ProvisioningV2View``; ohne Schalter 404 mit ``disabled`` (nach der Schlüsselprüfung)."""

    def http_method_not_allowed(self, request: HttpRequest, *args: Any, **kwargs: Any) -> JsonResponse:
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    @staticmethod
    def abgeschaltet() -> JsonResponse:
        return JsonResponse({"error": "disabled"}, status=404)

    @staticmethod
    def ticket(kennung: str, *, sperren: bool = False) -> SupportTicket | None:
        pk = _kennung(kennung)
        if pk is None:
            return None
        tickets = SupportTicket.objects.select_related("organization", "created_by__user")
        if sperren:
            tickets = tickets.select_for_update(of=("self",))
        return tickets.filter(pk=pk).first()


class SupportTicketListeView(_UebergabeView):
    """``GET /api/provisioning/v2/support-tickets/?limit=<n>``: offene, noch nicht übergebene Tickets."""

    def get(self, request: HttpRequest) -> JsonResponse:
        if not aktiv():
            return self.abgeschaltet()
        try:
            anzahl = int(request.GET.get("limit") or SEITE)
        except ValueError:
            return JsonResponse(validation_error({"limit": "Zahl erwartet"}).payload(), status=400)
        anzahl = max(1, min(anzahl, SEITE))
        alle = offene()
        tickets = alle.select_related("organization", "created_by__user").prefetch_related("attachments")
        eintraege = [als_dict(ticket) for ticket in tickets.order_by("created_at", "pk")[:anzahl]]
        return JsonResponse({"tickets": eintraege, "count": len(eintraege), "pending": alle.count()})


class SupportTicketDetailView(_UebergabeView):
    """``GET`` und ``PUT /api/provisioning/v2/support-tickets/<id>``: lesen bzw. Übergabe festhalten."""

    def get(self, request: HttpRequest, ticket: str) -> JsonResponse:
        if not aktiv():
            return self.abgeschaltet()
        gefunden = self.ticket(ticket)
        if gefunden is None:
            return JsonResponse({"error": "not_found"}, status=404)
        return JsonResponse(als_dict(gefunden))

    def put(self, request: HttpRequest, ticket: str) -> JsonResponse:
        if not aktiv():
            return self.abgeschaltet()
        from apps.accounts.security_audit import record_operation

        try:
            nummer, gesehen = _uebergabe(json_body(request))
            with transaction.atomic():
                gefunden = self.ticket(ticket, sperren=True)
                if gefunden is None:
                    return JsonResponse({"error": "not_found"}, status=404)
                if gefunden.helpdesk_ref is not None and gefunden.helpdesk_ref != nummer:
                    raise ProvisioningError(
                        409, "ref_conflict", message="Das Ticket ist schon unter einer anderen Nummer übergeben."
                    )
                neu = gefunden.helpdesk_ref is None
                if neu and gesehen is not None and gefunden.messages.count() > gesehen:
                    # Zwischen Abruf und Meldung kam eine Nachricht dazu: Sie fehlt im Ticketsystem, also nicht schließen
                    raise ProvisioningError(
                        409,
                        "messages_changed",
                        message="Seit dem Abruf sind Nachrichten hinzugekommen; bitte das Ticket neu abrufen.",
                    )
                if neu:
                    gefunden.helpdesk_ref = nummer
                    gefunden.helpdesk_uebergeben_am = timezone.now()
                    gefunden.save(update_fields=["helpdesk_ref", "helpdesk_uebergeben_am", "updated_at"])
                    # Protokoll und Übergabe gemeinsam: ohne Eintrag keine Übergabe
                    record_operation(
                        request,
                        "support_uebergabe",
                        ticket=str(gefunden.pk),
                        organisation=str(gefunden.organization_id),
                        helpdesk_ref=nummer,
                    )
        except ValueError:
            return JsonResponse({"error": "invalid_json"}, status=400)
        except ProvisioningError as exc:
            return JsonResponse(exc.payload(), status=exc.status)
        return JsonResponse(
            {
                "id": str(gefunden.pk),
                "helpdesk_ref": gefunden.helpdesk_ref,
                "handed_over_at": _zeit(gefunden.helpdesk_uebergeben_am),
                "changed": neu,
            }
        )


class SupportTicketAnlageView(_UebergabeView):
    """``GET /api/provisioning/v2/support-tickets/<id>/attachments/<anlage>``: Datei einer Anlage."""

    def get(self, request: HttpRequest, ticket: str, anlage: str) -> HttpResponseBase:
        if not aktiv():
            return self.abgeschaltet()
        ticket_pk, anlage_pk = _kennung(ticket), _kennung(anlage)
        gefunden = (
            SupportTicketAttachment.objects.filter(pk=anlage_pk, ticket_id=ticket_pk).first()
            if ticket_pk and anlage_pk
            else None
        )
        if gefunden is None or not gefunden.file:
            return JsonResponse({"error": "not_found"}, status=404)
        return attachment_response(gefunden.file, gefunden.filename)
