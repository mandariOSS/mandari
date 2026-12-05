# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Was die öffentliche Fraktions-API ausliefert, für beide Wege (Issue #71, #1590).

Die abgekündigte Fraktions-API v1 (``apps.work.faction.public_api``, ``/api/public/v1/``) und ihr Nachfolger in der
gemeinsamen Schnittstelle (``apps.work.abfragen_oeffentlich``, ``/api/mandari/v1/fraktionen/``) wählen mit denselben
Funktionen aus. So kann keiner der beiden Wege mehr zeigen als der andere:

- :func:`zugang`: aktivierter Zugang zum Token (Opt-in je Organisation), zählt den Abruf.
- :func:`oeffentliche_sitzungen` und :func:`oeffentliche_sitzung`: nur Sitzungen mit öffentlichem Status (nie
  Entwürfe) und öffentlicher Sitzungsart (Issue #1239), die Liste im eingestellten Zeitraum.
- :func:`oeffentliche_tagesordnung`: nur öffentliche, angenommene TOPs und Unterpunkte; nichtöffentliche erscheinen
  nie, auch nicht als Platzhalter.
- :func:`ort`: der Ort nur, wenn die Fraktion ihn ausliefert.
- :func:`cors`: CORS nach den erlaubten Origins des Zugangs.

Niemals: Protokolle, Beschlüsse, Teilnehmende, Video-Links, Beschreibungen.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Final

from django.db.models import F, QuerySet
from django.http import HttpRequest
from django.http.response import HttpResponseBase
from django.utils import timezone
from django.utils.cache import patch_vary_headers

from apps.common.api.deprecation import Deprecation

from .models import FactionAgendaItem, FactionMeeting, FactionPublicApiAccess
from .sitzungsarten import oeffentlich

#: Statuswerte, die öffentlich sichtbar sind (niemals Entwürfe)
PUBLIC_STATUSES: Final = ("planned", "invited", "ongoing", "completed", "cancelled")

#: Adresse des Nachfolgers in der gemeinsamen Schnittstelle; dahinter das Token des Zugangs
ADRESSE: Final = "/api/mandari/v1/fraktionen"

#: Abkündigung der Fraktions-API v1 mit Release 0.15 (15.12.2026). Wegfall frühestens nach sechs Monaten Ankündigung
#: (docs/RELEASE_POLITIK.md, Abschnitt 6); dasselbe Datum steht im CHANGELOG unter „Abgekündigt“, in
#: docs/SCHNITTSTELLE.md und auf der Einstellungsseite.
ABKUENDIGUNG_V1: Final = Deprecation(
    deprecated_at=datetime(2026, 12, 15, tzinfo=UTC), sunset=datetime(2027, 6, 30, tzinfo=UTC)
)


def zugang(token: str) -> FactionPublicApiAccess | None:
    """Aktivierten API-Zugang zum Token auflösen (None bei unbekannt oder deaktiviert); zählt den Abruf."""
    if not token:
        return None
    access = (
        FactionPublicApiAccess.objects.select_related("organization")
        .filter(token=token, is_enabled=True, organization__is_active=True)
        .first()
    )
    if access is not None:
        # Nutzungsstatistik (nur Zähler und Zeitpunkt, keine IPs)
        FactionPublicApiAccess.objects.filter(pk=access.pk).update(
            request_count=F("request_count") + 1, last_request_at=timezone.now()
        )
    return access


def zeitraum(access: FactionPublicApiAccess) -> tuple[Any, Any]:
    """Zeitfenster des Zugangs: eingestellte Tage zurück und voraus."""
    now = timezone.now()
    return now - timedelta(days=access.past_days), now + timedelta(days=access.future_days)


def oeffentliche_sitzungen(access: FactionPublicApiAccess) -> QuerySet[FactionMeeting]:
    """Öffentliche Sitzungen des Zugangs im eingestellten Zeitraum, nach Beginn aufsteigend."""
    beginn, ende = zeitraum(access)
    return oeffentlich(
        FactionMeeting.objects.filter(
            organization=access.organization,
            status__in=PUBLIC_STATUSES,
            start__gte=beginn,
            start__lte=ende,
        )
    ).order_by("start", "pk")


def oeffentliche_sitzung(access: FactionPublicApiAccess, meeting_id: Any) -> FactionMeeting | None:
    """Eine öffentliche Sitzung des Zugangs (auch außerhalb des Zeitraums, wie seit Issue #71) oder ``None``."""
    return oeffentlich(
        FactionMeeting.objects.filter(id=meeting_id, organization=access.organization, status__in=PUBLIC_STATUSES)
    ).first()


def _oeffentliche_punkte(punkte: QuerySet[FactionAgendaItem]) -> QuerySet[FactionAgendaItem]:
    """
    Öffentliche, angenommene Punkte in der Reihenfolge der Sitzung. Punkte mit Bezug zu einem nichtöffentlichen TOP
    des RIS fehlen, auch wenn die Fraktion sie öffentlich gestellt hat (wie ``apps.work.abfragen.oeffentliche_tops``).
    """
    return (
        punkte.filter(visibility="public", proposal_status="active")
        .exclude(related_agenda_item__public=False)
        .order_by("order", "number")
    )


def oeffentliche_tagesordnung(meeting: FactionMeeting) -> list[tuple[FactionAgendaItem, list[FactionAgendaItem]]]:
    """Öffentliche TOPs mit ihren öffentlichen Unterpunkten; Unterpunkte nichtöffentlicher TOPs fehlen ganz."""
    items = list(_oeffentliche_punkte(meeting.agenda_items.filter(parent__isnull=True)))
    kinder: dict[Any, list[FactionAgendaItem]] = {}
    for kind in _oeffentliche_punkte(FactionAgendaItem.objects.filter(parent__in=items)):
        kinder.setdefault(kind.parent_id, []).append(kind)
    return [(item, kinder.get(item.pk, [])) for item in items]


def ort(meeting: FactionMeeting, access: FactionPublicApiAccess | None) -> str:
    """Ort, wie der Zugang ihn ausliefert: leer ohne „Sitzungsort ausliefern“, sonst der Ort oder „Online“."""
    if access is not None and not access.show_location:
        return ""
    return meeting.location or ("Online" if meeting.is_virtual else "")


def cors(
    response: HttpResponseBase,
    *,
    access: FactionPublicApiAccess | None = None,
    request: HttpRequest | None = None,
) -> HttpResponseBase:
    """
    CORS-Header für die Einbindung auf Fraktions-Webseiten.

    Ohne eingestellte Origins gilt ``*``; sonst kommt der anfragende Origin nur zurück, wenn er auf der Liste steht.
    """
    allowed = access.origin_list() if access else []
    if not allowed:
        response["Access-Control-Allow-Origin"] = "*"
    else:
        # Die Antwort hängt vom Origin ab, auch ohne passenden: Caches dürfen sie nicht für andere Origins verwenden
        patch_vary_headers(response, ["Origin"])
        origin = (request.headers.get("Origin", "") if request else "").rstrip("/")
        if origin in allowed:
            response["Access-Control-Allow-Origin"] = origin
    response["Access-Control-Allow-Methods"] = "GET, OPTIONS"
    response["Access-Control-Allow-Headers"] = "Content-Type"
    response["Access-Control-Max-Age"] = "86400"
    return response


def cache_sekunden(access: FactionPublicApiAccess) -> int:
    """Cache-Dauer des Zugangs, auf 0 bis 86400 Sekunden begrenzt."""
    return max(0, min(access.cache_seconds, 86400))
