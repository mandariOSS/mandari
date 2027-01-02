# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Views für Mandari Insight Core.

Server-Side Rendering mit Django Templates + HTMX.
"""

import json
import logging
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.db import DatabaseError
from django.db.models import QuerySet, Sum
from django.http import HttpRequest, JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.views.generic import TemplateView

from apps.common.db_connections import is_pool_exhausted
from apps.common.ki_anbieter import KiEndpunkt, KiHinweis, endpunkt_fuer_insight

from ..kommunenportal import Portalgestaltung, assistent_an
from ..models import (
    ChatUsage,
)
from ..portal import bedeutung_der_vorschau, get_portal
from ..services import chat_guard, chat_nutzung
from ._helpers import ActiveBodyRequiredMixin, get_active_body

#: Sitzungsschlüssel der Einwilligung; der Wert ist die Kennung des Anbieters, für den sie gilt
EINWILLIGUNG = "chat_consent"
#: So lang darf eine Frage aus der Adresse sein (``?frage=``, Einstieg aus der Suche)
FRAGE_HOECHSTENS = 500
#: Antworten ohne Konto am Tag und in der Woche. Ein gebuchtes Portal hat ein eigenes Kontingent und auf der Domain
#: der Kommune keine Konten; deshalb dort mehr
GAST_GRENZEN = (5, 10)
GAST_GRENZEN_IM_PORTAL = (20, 60)

logger = logging.getLogger(__name__)


def gebuchtes_portal(request: HttpRequest) -> Portalgestaltung | None:
    """Gebuchtes Portal der Kommune, in dem die Anfrage läuft (Epic #2040); ``None`` im gemeinsamen Bürgerportal."""
    portal = get_portal(request)
    return portal.gestaltung if portal is not None else None


def _assistent_endpunkt(request: HttpRequest) -> KiEndpunkt | None:
    """Endpunkt des KI-Assistenten; ``None``, wenn er hier abgeschaltet oder kein Endpunkt eingerichtet ist."""
    return endpunkt_fuer_insight() if assistent_an(gebuchtes_portal(request)) else None


def _ki_hinweis(request: HttpRequest) -> KiHinweis | None:
    """Anbieter des KI-Assistenten (Anzeigename, Verarbeitungsort) aus der KI-Konfiguration; ohne Endpunkt ``None``."""
    endpunkt = _assistent_endpunkt(request)
    return endpunkt.hinweis() if endpunkt is not None else None


def assistent_verfuegbar(request: HttpRequest) -> bool:
    """Beantwortet der KI-Assistent hier Fragen (eingeschaltet und Anbieter eingerichtet)?"""
    return _assistent_endpunkt(request) is not None


def _hat_einwilligung(request, hinweis: KiHinweis | None) -> bool:
    """Eine Einwilligung gilt nur für den Anbieter, dem zugestimmt wurde; nach einem Wechsel erneut fragen."""
    return hinweis is not None and request.session.get(EINWILLIGUNG) == hinweis.einwilligungskennung


def _nicht_verfuegbar() -> JsonResponse:
    return JsonResponse(
        {
            "error": "ai_unavailable",
            "message": "Der KI-Assistent ist derzeit nicht verfügbar. Bitte versuchen Sie es später erneut.",
        },
        status=503,
    )


# =============================================================================
# Chat (KI-Assistent)
# =============================================================================


class ChatView(ActiveBodyRequiredMixin, TemplateView):
    """KI-Chat-Interface."""

    template_name = "pages/chat.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        # Ohne freigegebenen Endpunkt kein Chat; Anbieter und Verarbeitungsort für die Einwilligung (Issue #950)
        hinweis = _ki_hinweis(self.request)
        portal = gebuchtes_portal(self.request)
        ctx["ki_endpunkt"] = hinweis
        ctx["ki_assistent_aus"] = not assistent_an(portal)
        ctx["has_chat_consent"] = _hat_einwilligung(self.request, hinweis)
        # Datenschutzerklärung der Kommune im gebuchten Portal, sonst die der Plattform
        ctx["datenschutz_url"] = (
            portal.datenschutz_url if portal is not None and portal.datenschutz_url else ""
        ) or f"{getattr(settings, 'MARKETING_URL', '')}/datenschutz/"
        # Frage aus der Suche: nur vorausgefüllt, gesendet wird sie von Hand. Sonst löste jeder Link eine Antwort aus
        ctx["frage"] = " ".join(self.request.GET.get("frage", "").split())[:FRAGE_HOECHSTENS]

        from ..seo import get_page_seo

        ctx["seo"] = get_page_seo(
            self.request,
            title="KI-Assistent",
            description="Fragen zur Kommunalpolitik stellen: Der KI-Assistent durchsucht Ratsinformationen und antwortet mit Quellenangaben.",
            body=get_active_body(self.request),
        ).to_dict()
        return ctx


def _get_client_ip(request):
    """Extract client IP from request (respects X-Forwarded-For)."""
    x_forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
    if x_forwarded_for:
        return x_forwarded_for.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "127.0.0.1")


def _check_rate_limit(request) -> tuple[bool, dict]:
    """
    Check rate limits for chat usage.

    Tiers:
        Anonymous:    5/day,  10/week  (tracked by IP + session), in a booked portal 20/day, 60/week
        Registered:  25/day, 100/week  (tracked by user_id)
        Staff:       unlimited

    Usage in a booked portal (Epic #2040) and in the shared portal is counted separately.

    Returns:
        (is_allowed, info_dict) where info_dict has remaining_today, remaining_week, resets_at
    """
    now = timezone.now()
    today_start = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = today_start - timedelta(days=today_start.weekday())
    tomorrow = today_start + timedelta(days=1)

    user = request.user if request.user.is_authenticated else None
    portal = gebuchtes_portal(request)
    nutzung = _nutzung_im(portal).filter(filter_result="passed")

    # Staff: unlimited
    if user and user.is_staff:
        return True, {"remaining_today": 999, "remaining_week": 999, "resets_at": None}

    if user:
        # Registered user
        day_limit, week_limit = 25, 100
        day_count = nutzung.filter(user=user, created_at__gte=today_start).count()
        week_count = nutzung.filter(user=user, created_at__gte=week_start).count()
    else:
        # Anonymous: check both IP and session, use the stricter count
        day_limit, week_limit = GAST_GRENZEN if portal is None else GAST_GRENZEN_IM_PORTAL
        ip = _get_client_ip(request)
        session_key = request.session.session_key or ""

        ip_day = nutzung.filter(ip_address=ip, created_at__gte=today_start).count()
        ip_week = nutzung.filter(ip_address=ip, created_at__gte=week_start).count()

        if session_key:
            sess_day = nutzung.filter(session_key=session_key, created_at__gte=today_start).count()
            sess_week = nutzung.filter(session_key=session_key, created_at__gte=week_start).count()
            day_count = max(ip_day, sess_day)
            week_count = max(ip_week, sess_week)
        else:
            day_count = ip_day
            week_count = ip_week

    remaining_today = max(0, day_limit - day_count)
    remaining_week = max(0, week_limit - week_count)
    is_allowed = remaining_today > 0 and remaining_week > 0

    return is_allowed, {
        "remaining_today": remaining_today,
        "remaining_week": remaining_week,
        "resets_at": tomorrow.isoformat(),
    }


def _nutzung_im(portal: Portalgestaltung | None) -> QuerySet[ChatUsage]:
    """Nutzung im gebuchten Portal bzw. im gemeinsamen Bürgerportal; beide haben getrennte Grenzen."""
    if portal is None:
        return ChatUsage.objects.filter(kommunenportal__isnull=True)
    return ChatUsage.objects.filter(kommunenportal=portal.kennung)


def _kontingent_erschoepft(portal: Portalgestaltung) -> bool:
    """
    Hat das gebuchte Portal seine Antworten für heute verbraucht (``Kommunenportal.ki_antworten_am_tag``)?

    Gezählt werden gebuchte Antworten mit mindestens einem Modellaufruf. Gerade laufende zählen noch nicht: Das
    Kontingent wird höchstens um die Antworten überschritten, die zugleich laufen dürfen.
    """
    antworten = chat_nutzung.antworten_heute(portal.kennung)
    if antworten < portal.ki_antworten_am_tag:
        return False
    logger.warning(
        "KI-Assistent: Tageskontingent des Kommunenportals %s erreicht (%d Antworten)", portal.kennung, antworten
    )
    return True


def _tagesgrenze(name: str, standard: int) -> int:
    try:
        return max(1, int(getattr(settings, name, standard)))
    except (TypeError, ValueError):
        return standard


def _tagesobergrenze_erreicht(aufrufe_vorbelegt: int = 0, token_vorbelegt: int = 0) -> bool:
    """
    Kostenbremse (Issue #899): Tagesobergrenze für alle Antworten im gemeinsamen Bürgerportal zusammen. Gebuchte
    Portale haben ihr eigenes Kontingent (``_kontingent_erschoepft``).

    Summiert Modellaufrufe und Token dieser Chat-Nutzungen seit Mitternacht (Ortszeit), egal von wem. Ist
    ``INSIGHT_CHAT_DAILY_MAX_CALLS`` oder ``INSIGHT_CHAT_DAILY_MAX_TOKENS`` erreicht, geht bis zum nächsten Tag keine
    Anfrage mehr an den Anbieter. Die Grenzen je Besucher und Konto (``_check_rate_limit``) lassen sich über viele
    Adressen und Konten umgehen; diese nicht. Eine laufende Antwort kann sie um höchstens eine Antwort überschreiten.

    Gebucht wird erst nach der Antwort. Damit das auch für gleichzeitige Anfragen gilt, zählen die anderen dort gerade
    laufenden Antworten mit ihrem höchsten möglichen Verbrauch mit (``aufrufe_vorbelegt``, ``token_vorbelegt`` aus
    ``chat_guard.platz_belegen``).
    """
    beginn = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    summen = _nutzung_im(None).filter(created_at__gte=beginn).aggregate(aufrufe=Sum("rounds"), token=Sum("tokens_used"))
    aufrufe = (summen["aufrufe"] or 0) + aufrufe_vorbelegt
    token = (summen["token"] or 0) + token_vorbelegt
    max_aufrufe = _tagesgrenze("INSIGHT_CHAT_DAILY_MAX_CALLS", 500)
    max_token = _tagesgrenze("INSIGHT_CHAT_DAILY_MAX_TOKENS", 1_000_000)
    if aufrufe < max_aufrufe and token < max_token:
        return False
    logger.warning(
        "KI-Assistent: Tagesobergrenze erreicht (%d von %d Modellaufrufen, %d von %d Token), keine Anfrage",
        aufrufe,
        max_aufrufe,
        token,
        max_token,
    )
    return True


@require_POST
def chat_message(request):
    """
    API endpoint for chat messages.

    Pipeline:
    1. Parse JSON body
    2. Handle consent-set request
    3. Check DSGVO consent (session)
    4. Check rate limit
    5. Run content filters (PII, spam, injection), dann Kostenbremse (Tagesobergrenze aller Antworten)
    6-7. Antwort über chat_service: Werkzeugrunden über die Ratsdaten der Kommune (Issue #899), Endpunkt aus der
         zentralen KI-Konfiguration (Issue #950)
    8. Log ChatUsage
    9. Return response + sources + remaining counts
    """
    # 1. Parse JSON
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    # 2. Handle consent-set request: gilt nur für den aktuell eingerichteten Anbieter. Der Endpunkt wird je
    # Anfrage genau einmal aufgelöst; Einwilligung und KI-Aufruf beziehen sich auf denselben Endpunkt.
    endpunkt: KiEndpunkt | None = _assistent_endpunkt(request)
    hinweis = endpunkt.hinweis() if endpunkt is not None else None
    if data.get("consent") is True:
        if hinweis is None:
            return _nicht_verfuegbar()
        # Die Seite schickt die Kennung des angezeigten Anbieters mit. Hat er seit dem Seitenaufruf gewechselt,
        # gilt die Zustimmung nicht für den aktuellen; die Seite lädt neu und zeigt ihn im Dialog.
        if data.get("kennung") != hinweis.einwilligungskennung:
            return JsonResponse(
                {
                    "error": "consent_outdated",
                    "message": "Der KI-Anbieter hat sich geändert. Bitte stimmen Sie erneut zu.",
                },
                status=409,
            )
        request.session[EINWILLIGUNG] = hinweis.einwilligungskennung
        request.session.modified = True
        return JsonResponse({"status": "consent_granted"})

    message = data.get("message", "").strip()
    history = data.get("history", [])

    if not message:
        return JsonResponse({"error": "Message is required"}, status=400)

    # 3. Check DSGVO consent (für genau diesen Anbieter)
    if endpunkt is None or hinweis is None:
        return _nicht_verfuegbar()
    if not _hat_einwilligung(request, hinweis):
        return JsonResponse(
            {"error": "consent_required", "message": "Bitte stimmen Sie der Datenverarbeitung zu."},
            status=403,
        )

    # Ensure session exists for tracking
    if not request.session.session_key:
        request.session.create()

    ip_address = _get_client_ip(request)
    session_key = request.session.session_key or ""
    user = request.user if request.user.is_authenticated else None

    # Je Besucher höchstens eine laufende Antwort, belegt vor der Nutzungsgrenze und freigegeben nach dem Buchen:
    # Die Grenze zählt gebuchte Antworten, und überlappende Anfragen sähen sonst alle denselben alten Stand. Belegt
    # wird, woran die Grenze zählt: beim Konto das Konto, sonst Sitzung und Adresse. Staff ist ohne Grenze.
    sperre: list[str] | None = []
    if user is None:
        sperre = chat_guard.besucher_sperren([f"sitzung:{session_key}", f"adresse:{ip_address}"])
    elif not user.is_staff:
        sperre = chat_guard.besucher_sperren([f"konto:{user.pk}"])
    if sperre is None:
        return JsonResponse(
            {
                "error": "answer_in_progress",
                "message": "Ihre vorherige Frage wird noch beantwortet. Bitte warten Sie auf die Antwort.",
            },
            status=429,
        )
    try:
        return _anfrage_pruefen(request, message, history, endpunkt, session_key, ip_address, user)
    finally:
        chat_guard.freigeben(sperre)


def _anfrage_pruefen(
    request: HttpRequest,
    message: str,
    history: Any,
    endpunkt: KiEndpunkt,
    session_key: str,
    ip_address: str,
    user: Any,
) -> JsonResponse:
    """Schritte 4 und 5: Nutzungsgrenze und Inhaltsfilter, danach ein Platz für die laufende Antwort."""
    portal = gebuchtes_portal(request)
    kennung = portal.kennung if portal is not None else None
    # 4. Check rate limit
    is_allowed, rate_info = _check_rate_limit(request)
    if not is_allowed:
        # Log the blocked attempt
        chat_nutzung.erfassen(
            session_key=session_key,
            ip_address=ip_address,
            user=user,
            filter_result="passed",
            tokens_used=0,
            kommunenportal_id=kennung,
        )
        msg = "Tageslimit erreicht."
        if not user and portal is None:
            msg += " Erstellen Sie ein kostenloses Konto für mehr Anfragen."
        elif rate_info["remaining_week"] <= 0:
            msg = "Wochenlimit erreicht. Bitte versuchen Sie es nächste Woche erneut."
        elif portal is not None:
            msg += " Morgen können Sie wieder fragen."
        return JsonResponse(
            {
                "error": "rate_limited",
                "message": msg,
                "remaining_today": rate_info["remaining_today"],
                "remaining_week": rate_info["remaining_week"],
                "resets_at": rate_info["resets_at"],
            },
            status=429,
        )

    # 5. Run content filters
    from insight_ai.services.chat_filters import check_message

    filter_result = check_message(message, session_key)
    if filter_result.get("blocked"):
        chat_nutzung.erfassen(
            session_key=session_key,
            ip_address=ip_address,
            user=user,
            filter_result=filter_result["filter_result"],
            tokens_used=0,
            kommunenportal_id=kennung,
        )
        return JsonResponse(
            {
                "error": "content_blocked",
                "reason": filter_result["reason"],
                "message": filter_result["message"],
                "remaining_today": rate_info["remaining_today"],
                "remaining_week": rate_info["remaining_week"],
            },
            status=422,
        )

    # Platz für die laufende Antwort: Die Kostenbremse rechnet die anderen laufenden Antworten mit ein, und mehr
    # als ``INSIGHT_CHAT_MAX_CONCURRENT`` laufen nicht zugleich
    platz = chat_guard.platz_belegen(gebucht=portal is not None)
    if platz is None:
        return JsonResponse(
            {
                "error": "busy",
                "message": "Der KI-Assistent ist gerade ausgelastet. Bitte versuchen Sie es in einer Minute erneut.",
            },
            status=503,
        )
    try:
        return _antworten(request, message, history, endpunkt, session_key, ip_address, user, rate_info, platz)
    finally:
        # Erst nach dem Buchen: Dazwischen zählte die Antwort sonst weder als laufend noch als gebucht
        chat_guard.freigeben([platz.schluessel])


def _antworten(
    request: HttpRequest,
    message: str,
    history: Any,
    endpunkt: KiEndpunkt,
    session_key: str,
    ip_address: str,
    user: Any,
    rate_info: dict[str, Any],
    platz: chat_guard.Platz,
) -> JsonResponse:
    """Kostenbremse, dann Schritte 6 bis 9: Antwort über den Anbieter, Verbrauch buchen, Antwort ausliefern."""
    # Kostenbremse: Kontingent des gebuchten Portals, sonst die Tagesobergrenze aller Antworten zusammen
    portal = gebuchtes_portal(request)
    if (
        _kontingent_erschoepft(portal)
        if portal is not None
        else _tagesobergrenze_erreicht(platz.aufrufe_vorbelegt, platz.token_vorbelegt)
    ):
        return JsonResponse(
            {
                "error": "daily_budget_reached",
                "message": "Der KI-Assistent hat sein Kontingent für heute ausgeschöpft. Bitte versuchen Sie es "
                "morgen erneut.",
            },
            status=503,
        )

    def verbrauch_buchen(tokens: int, prompt_tokens: int, completion_tokens: int, rounds: int) -> None:
        # Bewusster Tausch (Issue #1024): Während des KI-Aufrufs liegt die Verbindung beim Pool. Bekommt das Buchen
        # danach keine (Pool erschöpft) oder scheitert es an der Datenbank, geht die Antwort trotzdem hinaus; dieser
        # eine Verbrauch fehlt dann in Nutzungsgrenze und Tagesobergrenze. Die Antwort ist schon bezahlt; eine
        # Fehlerseite danach würde sie verwerfen, und die Frage käme gleich noch einmal.
        try:
            chat_nutzung.erfassen(
                session_key=session_key,
                ip_address=ip_address,
                user=user,
                filter_result="passed",
                tokens_used=tokens,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                rounds=min(rounds, 32767),
                kommunenportal_id=portal.kennung if portal is not None else None,
            )
        except DatabaseError as exc:
            # Ohne Nutzerdaten: weder Frage noch Sitzung, Adresse oder Konto
            logger.warning(
                "KI-Assistent: Verbrauch nicht gebucht (%s, %d Token), Antwort wird trotzdem ausgeliefert",
                "Pool erschöpft" if is_pool_exhausted(exc) else type(exc).__name__,
                tokens,
            )
        # Für die Prüfung auf doppelte Fragen nur eine Prüfsumme im Cache, nie der Fragetext (Issue #1767)
        from insight_ai.services.chat_filters import beantwortet_merken

        beantwortet_merken(message, session_key)

    # 6-7. Werkzeugrunden über die Ratsdaten der Kommune und Antwort
    # Außerhalb des try: Eine abgeschaltete Kommune endet mit dem Hinweis statt als interner Fehler
    body = get_active_body(request)
    body_id = str(body.id) if body else None
    try:
        from insight_ai.services.chat_service import process_chat_message

        result = process_chat_message(
            message=message,
            history=history,
            body_id=body_id,
            endpunkt=endpunkt,
            bedeutung=bedeutung_der_vorschau(request, body_id),
        )
    except ValueError as e:
        # Anbieter nicht eingerichtet oder ohne Antwort. Liefen schon Modellaufrufe, zählen sie trotzdem
        # (Nutzungsgrenze und Tagesobergrenze): Gescheiterte Antworten sollen sich nicht beliebig wiederholen lassen.
        verbrauch = getattr(e, "usage", None)
        if verbrauch is not None:
            verbrauch_buchen(
                verbrauch.total_tokens, verbrauch.prompt_tokens, verbrauch.completion_tokens, verbrauch.rounds
            )
        logger.warning("Chat AI unavailable: %s", e)
        return _nicht_verfuegbar()
    except Exception:
        logger.exception("Chat error")
        return JsonResponse(
            {
                "error": "internal_error",
                "message": "Ein interner Fehler ist aufgetreten. Bitte versuchen Sie es erneut.",
            },
            status=500,
        )

    # 8. Log usage
    verbrauch_buchen(
        int(result.get("tokens_used", 0)),
        int(result.get("prompt_tokens", 0)),
        int(result.get("completion_tokens", 0)),
        int(result.get("rounds", 0)),
    )

    # Update remaining counts (decrement by 1)
    rate_info["remaining_today"] = max(0, rate_info["remaining_today"] - 1)
    rate_info["remaining_week"] = max(0, rate_info["remaining_week"] - 1)

    # 9. Return response; ``ai_generated`` kennzeichnet die Antwort maschinenlesbar (EU AI Act Art. 50, Issue #938)
    return JsonResponse(
        {
            "response": result["response"],
            "ai_generated": True,
            "sources": result["sources"],
            "remaining_today": rate_info["remaining_today"],
            "remaining_week": rate_info["remaining_week"],
        }
    )
