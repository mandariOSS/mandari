# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abfragen, die Session als Eigentümer beantwortet (``hub.abfragen``, Issue #1590).

mandari Work liest Daten des Sitzungsdienstes nur über diese Abfragen und schreibt über die Befehle von Session; es
importiert weder Modelle noch Dienste von Session (Vertrag „Fachmodule kennen sich nicht“). Ergebnisse sind JSON-Werte
wie über die Schnittstelle, Zeitpunkte in ISO 8601.

**Verbindung einer Fraktion** – ``session.api_token.status``: Stand des Einreichungs-Tokens mit dem Hash ``token_hash``
beim Mandanten (so speichert Work seine Verbindung zur Verwaltung): gültig, darf einreichen, Präfix, dazu Name des
Mandanten und ob er aktiv ist. Ein Token, das es beim Mandanten nicht (mehr) gibt, ergibt 404. Ein Auslöser ist nicht
nötig: Den Hash kennt nur, wer das Token hatte, und die Antwort nennt nichts, was über das Token hinausgeht.

**Ladungen im Portal** (Issue #225): Auslöser ist die angemeldete Person (``user:<id>``). Ihre Person im Sitzungsdienst
ermittelt ``portal_link_service.person_for_user_in_tenant`` mit denselben Bedingungen wie für die Befehle
``attendance.respond`` und ``invitation.acknowledge``: Konto aktiv mit bestätigter Adresse, Mitglied (kein Gast, mit
„Sitzungen ansehen“) einer Organisation, die aktiv und mit gültigem Token mit dem Mandanten verbunden ist, und genau eine
aktive Person des Mandanten mit dieser Adresse.

- ``session.invitation.portal_list``: anstehende Ladungen der Person (Sitzungen ab heute), älteste zuerst: je Sitzung
  die Versände mit Empfangsstand, die eigene Rückmeldung, eine Vertretungsanfrage und ob die Sitzung noch Rückmeldungen
  annimmt. Ohne Zuordnung ``person: null`` und keine Ladungen.
- ``session.invitation.portal_recipient``: ein Versand an die Person (``recipient``) mit Sitzung und Person, wie sie
  die Befehle brauchen, und ob die Sitzung noch Rückmeldungen annimmt. Ohne Zuordnung 403, ein fremder oder
  unbekannter Versand 404.
- ``session.invitation.portal_agenda``: die Tagesordnung dieses Versands als PDF aus dem heutigen Stand. Den
  nichtöffentlichen Teil gibt es nur, solange die Person zum Empfängerkreis der vollständigen Ladung gehört (dieselbe
  Regel wie beim Versand); eine Nachladung enthält nur die Nachtrags-TOPs.
- ``session.person.names``: Namen von Personen des Mandanten in der Reihenfolge der Kennungen (``ids``), etwa der
  benachrichtigten Stellvertretungen aus der Quittung von ``attendance.respond``; nur für eine zugeordnete Person.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Final

from hub.abfragen import Abfrage, Datei, abfrage_handler
from hub.commands import CommandError
from hub.commands.fachfunktion import person_aus

from .commands import DELIVERED, INVITATION_UNKNOWN, NOT_THIS_PERSON, TENANT_UNKNOWN
from .models import SessionAPIToken, SessionInvitationRecipient, SessionPerson, SessionTenant
from .services import invitation_response_service, invitation_service

TOKEN_STATUS: Final = "session.api_token.status"
PORTAL_LIST: Final = "session.invitation.portal_list"
PORTAL_RECIPIENT: Final = "session.invitation.portal_recipient"
PORTAL_AGENDA: Final = "session.invitation.portal_agenda"
PERSON_NAMES: Final = "session.person.names"

#: Feste Meldungen (nie mit Werten aus den Parametern)
TOKEN_UNKNOWN: Final = "Dieses Token ist bei der Verwaltung nicht bekannt."
INVALID: Final = "Die Angaben der Abfrage sind ungültig."
#: So viele Namen höchstens je Abfrage (die Quittung nennt die benachrichtigten Stellvertretungen)
MAX_NAMES: Final = 100
_TOKEN_HASH_LENGTH: Final = 64


# =============================================================================
# Verbindung einer Fraktion
# =============================================================================


@abfrage_handler(TOKEN_STATUS)
def token_status(abfrage: Abfrage) -> dict[str, Any]:
    """Stand eines Einreichungs-Tokens beim Mandanten (siehe Moduldokumentation)."""
    kennung = _mandant_kennung(abfrage)
    token_hash = abfrage.parameter.get("token_hash")
    if not isinstance(token_hash, str) or len(token_hash) != _TOKEN_HASH_LENGTH:
        raise CommandError.invalid(INVALID, {"token_hash": "fehlt oder hat nicht die Form eines Hashes"})
    token = SessionAPIToken.objects.select_related("tenant").filter(token=token_hash, tenant_id=kennung).first()
    if token is None:
        raise CommandError.of(404, "nicht-gefunden", TOKEN_UNKNOWN)
    tenant = token.tenant
    return {
        "tenant": {"id": str(tenant.pk), "name": tenant.name, "active": bool(tenant.is_active)},
        "valid": bool(token.is_valid()),
        "can_submit": bool(token.can_submit_applications),
        "prefix": token.token_prefix,
    }


# =============================================================================
# Ladungen im Portal (mandari Work)
# =============================================================================


@abfrage_handler(PORTAL_LIST)
def portal_list(abfrage: Abfrage) -> dict[str, Any]:
    """Anstehende Ladungen der Person des Auslösers (siehe Moduldokumentation)."""
    tenant = _mandant(abfrage)
    person = _person(abfrage, tenant)
    if person is None:
        return {"person": None, "invitations": []}
    return {
        "person": {"id": str(person.pk), "name": person.display_name},
        "invitations": [_ladung(entry) for entry in invitation_response_service.portal_invitations(person)],
    }


@abfrage_handler(PORTAL_RECIPIENT)
def portal_recipient(abfrage: Abfrage) -> dict[str, Any]:
    """Ein Versand an die Person des Auslösers mit Sitzung und Rückmeldefrist (siehe Moduldokumentation)."""
    person, recipient = _versand(abfrage)
    meeting = recipient.dispatch.meeting
    return {
        "recipient": str(recipient.pk),
        "meeting": str(meeting.pk),
        "person": str(person.pk),
        "open_for_responses": invitation_response_service.is_open_for_responses(meeting),
    }


@abfrage_handler(PORTAL_AGENDA)
def portal_agenda(abfrage: Abfrage) -> Datei:
    """
    Tagesordnung eines Versands als PDF in der Fassung, die der Person nach heutigem Stand zusteht.

    Das PDF entsteht bei jedem Abruf aus dem heutigen Stand der Tagesordnung. Den nichtöffentlichen Teil und den
    Zugangsweg für Zugeschaltete gibt es deshalb nur, solange die Person zum Empfängerkreis der vollständigen Ladung
    gehört (Sitz in einem beteiligten Gremium zum Sitzungsdatum, mehr als Gast). Wer vor der Sitzung ausgeschieden oder
    Gast geworden ist, erhält die öffentliche Fassung.
    """
    person, recipient = _versand(abfrage)
    meeting = recipient.dispatch.meeting
    supplementary = recipient.dispatch.dispatch_type == "supplementary"
    # Dieselbe Regel wie beim Versand: Empfängerkreis nach heutigem Stand, nicht nach dem der Ladung
    full_agenda = recipient.includes_non_public and any(
        entry["person"].pk == person.pk and entry["include_non_public"]
        for entry in invitation_service.get_recipients(meeting)
    )
    pdf = invitation_service.build_agenda_pdf(meeting, include_non_public=full_agenda, supplementary_only=supplementary)
    name = "nachtrags-tagesordnung.pdf" if supplementary else "einladung-tagesordnung.pdf"
    return Datei(name=name, inhalt=pdf, typ="application/pdf")


@abfrage_handler(PERSON_NAMES)
def person_names(abfrage: Abfrage) -> dict[str, Any]:
    """Namen von Personen des Mandanten in der Reihenfolge der Kennungen (siehe Moduldokumentation)."""
    tenant = _mandant(abfrage)
    if _person(abfrage, tenant) is None:
        raise CommandError.of(403, "keine-berechtigung", NOT_THIS_PERSON)
    ids = abfrage.parameter.get("ids")
    if not isinstance(ids, list) or len(ids) > MAX_NAMES or not all(isinstance(i, str) and _uuid(i) for i in ids):
        raise CommandError.invalid(INVALID, {"ids": f"Liste von höchstens {MAX_NAMES} Kennungen"})
    names = {str(p.pk): p.display_name for p in SessionPerson.objects.filter(tenant=tenant, pk__in=ids)}
    return {"names": [names[pk] for pk in ids if pk in names]}


# =============================================================================
# Hilfen
# =============================================================================


def _ladung(entry: invitation_response_service.PortalInvitation) -> dict[str, Any]:
    """Eine Sitzung mit allen Versänden an die Person und ihrer Rückmeldung als JSON-Werte."""
    meeting = entry.meeting
    attendance = entry.attendance
    substitute_for = entry.substitute_for
    return {
        "meeting": {
            "id": str(meeting.pk),
            "name": meeting.name,
            "organization": meeting.organization.name,
            "start": _zeit(meeting.start),
            "cancelled": bool(meeting.cancelled),
            "location": meeting.location or "",
            "room": meeting.room or "",
        },
        "dispatches": [
            {
                "recipient": str(row.pk),
                "type": row.dispatch.dispatch_type,
                "type_label": row.dispatch.get_dispatch_type_display(),
                "sent_at": _zeit(row.dispatch.sent_at),
                "acknowledged_at": _zeit(row.acknowledged_at),
                "acknowledgeable": row.acknowledged_at is None and row.status in DELIVERED,
            }
            for row in entry.rows
        ],
        "attendance": (
            {
                "status": attendance.status,
                "substitute_requested": bool(attendance.substitute_requested),
                "responded_at": _zeit(attendance.responded_at),
            }
            if attendance is not None
            else None
        ),
        "substitute_for": substitute_for.display_name if substitute_for is not None else None,
        "open_for_responses": entry.can_respond,
    }


def _versand(abfrage: Abfrage) -> tuple[SessionPerson, SessionInvitationRecipient]:
    """Person des Auslösers und ihr Versand ``recipient``; ohne Zuordnung 403, fremd oder unbekannt 404."""
    tenant = _mandant(abfrage)
    person = _person(abfrage, tenant)
    if person is None:
        raise CommandError.of(403, "keine-berechtigung", NOT_THIS_PERSON)
    kennung = _uuid(abfrage.parameter.get("recipient"))
    recipient = invitation_response_service.portal_recipient(person, kennung) if kennung else None
    if recipient is None:
        raise CommandError.of(404, "nicht-gefunden", INVITATION_UNKNOWN)
    return person, recipient


def _mandant_kennung(abfrage: Abfrage) -> uuid.UUID:
    art, _, roh = (abfrage.mandant or "").partition(":")
    kennung = _uuid(roh) if art == "session" else None
    if kennung is None:
        raise CommandError.of(404, "mandant-unbekannt", TENANT_UNKNOWN)
    return kennung


def _mandant(abfrage: Abfrage) -> SessionTenant:
    """Aktiver Mandant der Abfrage (``session:<uuid>``), sonst 404."""
    tenant = SessionTenant.objects.filter(pk=_mandant_kennung(abfrage), is_active=True).first()
    if tenant is None:
        raise CommandError.of(404, "mandant-unbekannt", TENANT_UNKNOWN)
    return tenant


def _person(abfrage: Abfrage, tenant: SessionTenant) -> SessionPerson | None:
    """Person des Auslösers ``user:<id>`` im Mandanten (Zuordnung wie bei den Rückmeldebefehlen), sonst ``None``."""
    from apps.accounts.models import User

    from .services.portal_link_service import person_for_user_in_tenant

    kennung = person_aus(abfrage.akteur)
    user = User.objects.filter(pk=kennung, is_active=True).first() if kennung is not None else None
    return person_for_user_in_tenant(user, tenant) if user is not None else None


def _uuid(roh: Any) -> uuid.UUID | None:
    if isinstance(roh, uuid.UUID):
        return roh
    if not isinstance(roh, str):
        return None
    try:
        return uuid.UUID(roh)
    except ValueError:
        return None


def _zeit(wert: datetime | None) -> str | None:
    return wert.isoformat() if wert is not None else None
