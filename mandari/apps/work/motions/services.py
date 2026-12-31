# SPDX-License-Identifier: AGPL-3.0-or-later
"""
AI-powered document assistant service for Work DMS.

Key goals:
- Ein OpenAI-kompatibler Endpunkt aus der zentralen KI-Konfiguration (``apps.common.ki_anbieter``, Issue #950):
  kein fest eingebauter Anbieter, kein Rückfall, nur Hosts aus ``KI_ERLAUBTE_HOSTS``
- Organization-level API keys and model/provider overrides
- Modellstufe je Aufgabe nach Aufwand (``Stufe``, Issue #1641)
- KI-Credits je Organisation: freies Monatskontingent, dann gekauftes Guthaben (``ki_credits``); Tages- und
  Wochengrenzen in Tokens bleiben als Bremse
- Context-aware chat for collaborative document editing
"""

import json
import logging
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

import httpx
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.db.models import F
from django.db.models.functions import Greatest
from django.utils import timezone

from apps.common.db_connections import release_idle_thread_connections
from apps.common.ki_anbieter import KiEndpunkt, Preis, Stufe, endpunkt_fuer_work, laengenlimit_hinweis
from apps.common.pseudonyme import HINWEIS as PLATZHALTER_HINWEIS
from apps.common.pseudonyme import Pseudonyme

from . import ki_credits
from .ai_security import AIInputSanitizer, AIOutputFilter, AIRateLimiter
from .models import OrganizationAITokenUsage

logger = logging.getLogger(__name__)


def _strip_html(value: str) -> str:
    """
    Marken durch ein Leerzeichen ersetzen und Leerraum verdichten.

    Ein Durchlauf von vorn nach hinten statt eines regulären Ausdrucks: Der Text kommt ungekürzt vom Browser, und
    ein Muster, das von jeder öffnenden Klammer bis zum Ende sucht, braucht bei vielen Klammern quadratische Zeit.
    Eine Klammer ohne Abschluss und ein leeres Klammerpaar bleiben wie bisher als Text stehen.
    """
    if not value:
        return ""
    parts: list[str] = []
    position = 0
    while True:
        start = value.find("<", position)
        if start == -1:
            parts.append(value[position:])
            break
        ende = value.find(">", start + 1)
        if ende == -1:
            parts.append(value[position:])
            break
        if ende == start + 1:
            parts.append(value[position : start + 1])
            position = start + 1
            continue
        parts.append(value[position:start])
        parts.append(" ")
        position = ende + 1
    return " ".join("".join(parts).split())


def _estimate_tokens(value: str) -> int:
    # Good enough estimation for budget pre-checking.
    return max(1, len(value or "") // 4)


@dataclass
class AIResponse:
    """Standardized AI response."""

    success: bool
    content: str = ""
    error: str = ""
    suggestions: list = None
    total_tokens: int = 0

    def __post_init__(self):
        if self.suggestions is None:
            self.suggestions = []


@dataclass(frozen=True)
class _Belegung:
    """
    Vor einem Aufruf im Kontingent der Organisation gebuchte Token und Credits.

    ``stichtag`` ist der Tag der Buchung: Berichtigung und Rücknahme treffen dieselben Zeilen (Tag, Woche, Monat),
    auch wenn der Aufruf über Mitternacht läuft. Ohne Organisation gibt es keine Zeilen (``stichtag`` ist ``None``).
    ``credits`` ist ``None``, wenn der Aufruf keine Credits kostet (eigener Schlüssel der Organisation).
    """

    stichtag: date | None
    token: int
    credits: ki_credits.CreditBelegung | None = None


class MotionAIService:
    """
    AI-powered assistance for collaborative document editing.
    """

    SYSTEM_PROMPT = """Du bist ein deutscher Assistent für kommunalpolitische Dokumente.
Du hilfst beim Schreiben, Umformulieren, Prüfen und Strukturieren.
Nutze den bereitgestellten Dokumentkontext präzise und antworte konkret."""

    CHAT_SYSTEM_PROMPT = """Du bist der KI-Co-Editor in einem kollaborativen Dokument (Beta).
Verhalte dich wie ein pragmatischer Redaktionsassistent:
- Beziehe dich auf den bereitgestellten Dokumentkontext
- Erkläre kurz und klar
- Gib konkrete Formulierungsvorschläge in Deutsch
- Erfinde keine Fakten
- Wenn Informationen fehlen, stelle Rückfragen"""

    MOTION_TYPES = {
        "motion": "Antrag",
        "inquiry": "Anfrage",
        "statement": "Stellungnahme",
        "amendment": "Änderungsantrag",
    }

    #: Meldung, wenn kein freigegebener Endpunkt eingerichtet ist
    NICHT_EINGERICHTET = "KI ist nicht eingerichtet."

    def __init__(self, organization=None, user_id: int | None = None, *, transport: httpx.BaseTransport | None = None):
        self.organization = organization
        self.user_id = user_id
        # Nur für Tests (httpx.MockTransport); im Betrieb der Standard-Transport von httpx
        self._transport = transport
        # Belegung aus ``kontingent_reservieren``, bis ``verbrauch_buchen`` sie auf den echten Verbrauch berichtigt
        self._belegung: _Belegung | None = None
        # Preis des Endpunkts aus ``kontingent_reservieren`` für die Credits in ``verbrauch_buchen``
        self._preis: Preis | None = None

    def _resolve_provider_config(self, stufe: Stufe = Stufe.MITTEL) -> KiEndpunkt | None:
        """
        Endpunkt aus der zentralen KI-Konfiguration (``endpunkt_fuer_work``), bei jedem Aufruf neu geprüft.

        1. Organisation mit eigenem API Key (Organization → KI): ihre Konfiguration.
        2. Sonst die KI-Einstellungen, wenn „KI in Work aktiviert“ und ein Key gesetzt ist: Modell der ``stufe``.
        3. Sonst ``None``: Die KI ist aus. Es gibt keinen Rückfall auf einen fest eingebauten Anbieter.
        """
        return endpunkt_fuer_work(self.organization, stufe)

    def _increment_rate_limit(self) -> None:
        if self.user_id:
            organization_id = str(self.organization.id) if self.organization else None
            AIRateLimiter.increment(self.user_id, organization_id=organization_id)

    def _reserve_rate_limit(self) -> tuple[bool, str]:
        """Grenze je Person prüfen und den Aufruf im selben Schritt zählen (``AIRateLimiter.reserve``)."""
        if not self.user_id:
            return True, ""
        organization_id = str(self.organization.id) if self.organization else None
        return AIRateLimiter.reserve(self.user_id, organization_id=organization_id)

    def _release_rate_limit(self) -> None:
        if self.user_id:
            organization_id = str(self.organization.id) if self.organization else None
            AIRateLimiter.release(self.user_id, organization_id=organization_id)

    #: Meldung, wenn Monatskontingent und Guthaben an KI-Credits nicht mehr reichen
    QUOTA_EXCEEDED_MESSAGE = ki_credits.AUFGEBRAUCHT

    def _check_org_token_limits(self, estimated_tokens: int) -> tuple[bool, str]:
        """Tages- und Wochengrenze in Tokens und KI-Credits (Monat über dem Kontingent ohne Guthaben)."""
        if not self.organization:
            return True, ""

        day_used = OrganizationAITokenUsage.get_tokens_used(self.organization, OrganizationAITokenUsage.PERIOD_DAY)
        week_used = OrganizationAITokenUsage.get_tokens_used(self.organization, OrganizationAITokenUsage.PERIOD_WEEK)

        if day_used + estimated_tokens > self.organization.ai_token_limit_daily:
            return False, "Tageslimit für KI-Tokens erreicht."
        if week_used + estimated_tokens > self.organization.ai_token_limit_weekly:
            return False, "Wochenlimit für KI-Tokens erreicht."
        if ki_credits.ueberzogen(self.organization):
            return False, self.QUOTA_EXCEEDED_MESSAGE
        return True, ""

    def _reserve_org_tokens(
        self, estimated_tokens: int, estimated_credits: Decimal | None = None
    ) -> tuple[bool, str, _Belegung | None]:
        """
        Kontingent der Organisation prüfen und ``estimated_tokens`` sowie ``estimated_credits`` im selben Schritt
        buchen (``None``: Aufruf ohne Credits, eigener Schlüssel).

        Tokens werden je Zeitraum mit einem UPDATE gebucht, das die Grenze als Bedingung trägt: Zwei Anfragen, die
        zugleich eintreffen, können nicht beide denselben alten Stand sehen. Die Monatszeile zählt nur noch (Grenze
        sind dort die Credits, ``ki_credits.reservieren`` unter Zeilensperre). Passt etwas nicht mehr, bleibt nichts
        gebucht. Die Transaktion endet vor dem Anbieteraufruf; danach berichtigt ``_adjust_org_tokens`` die
        Schätzung auf den echten Verbrauch oder nimmt sie zurück.
        """
        if not self.organization:
            return True, "", _Belegung(None, estimated_tokens)

        grenzen = (
            (
                OrganizationAITokenUsage.PERIOD_DAY,
                self.organization.ai_token_limit_daily,
                "Tageslimit für KI-Tokens erreicht.",
            ),
            (
                OrganizationAITokenUsage.PERIOD_WEEK,
                self.organization.ai_token_limit_weekly,
                "Wochenlimit für KI-Tokens erreicht.",
            ),
            (OrganizationAITokenUsage.PERIOD_MONTH, None, ""),
        )
        stichtag = timezone.localdate()
        with transaction.atomic():
            for period_type, limit, meldung in grenzen:
                if limit is not None and estimated_tokens > limit:
                    transaction.set_rollback(True)
                    return False, meldung, None
                period_start = OrganizationAITokenUsage._period_start(period_type, stichtag)
                OrganizationAITokenUsage.objects.get_or_create(
                    organization=self.organization,
                    period_type=period_type,
                    period_start=period_start,
                    defaults={"tokens_used": 0, "requests_count": 0},
                )
                zeilen = OrganizationAITokenUsage.objects.filter(
                    organization=self.organization, period_type=period_type, period_start=period_start
                )
                if limit is not None:
                    zeilen = zeilen.filter(tokens_used__lte=limit - estimated_tokens)
                if not zeilen.update(
                    tokens_used=F("tokens_used") + estimated_tokens, requests_count=F("requests_count") + 1
                ):
                    transaction.set_rollback(True)
                    return False, meldung, None
            credits = None
            if estimated_credits is not None:
                credits = ki_credits.reservieren(self.organization, estimated_credits, stichtag)
                if credits is None:
                    transaction.set_rollback(True)
                    return False, self.QUOTA_EXCEEDED_MESSAGE, None
        return True, "", _Belegung(stichtag, estimated_tokens, credits)

    def _adjust_org_tokens(
        self,
        belegung: _Belegung,
        delta_tokens: int,
        delta_requests: int = 0,
        credits: Decimal | None = None,
    ) -> _Belegung:
        """
        Gebuchte Belegung berichtigen (echter Verbrauch statt Schätzung) oder zurücknehmen; nie unter null.

        ``credits`` ist der echte Verbrauch in Credits (``None``: Credits bleiben wie belegt). Rückgabe: die
        Belegung nach der Berichtigung.
        """
        if not self.organization or belegung.stichtag is None:
            return belegung
        if credits is not None and belegung.credits is not None:
            belegung = _Belegung(
                belegung.stichtag,
                belegung.token,
                ki_credits.berichtigen(self.organization, belegung.credits, credits),
            )
        if delta_tokens == 0 and delta_requests == 0:
            return belegung
        for period_type in (
            OrganizationAITokenUsage.PERIOD_DAY,
            OrganizationAITokenUsage.PERIOD_WEEK,
            OrganizationAITokenUsage.PERIOD_MONTH,
        ):
            OrganizationAITokenUsage.objects.filter(
                organization=self.organization,
                period_type=period_type,
                period_start=OrganizationAITokenUsage._period_start(period_type, belegung.stichtag),
            ).update(
                tokens_used=Greatest(F("tokens_used") + delta_tokens, 0),
                requests_count=Greatest(F("requests_count") + delta_requests, 0),
            )
        return belegung

    def _belegung_zuruecknehmen(self, belegung: _Belegung) -> None:
        """Belegte Token und Credits zurückgeben; scheitert das an der Datenbank, bleibt die Schätzung gebucht."""
        try:
            self._adjust_org_tokens(belegung, -belegung.token, -1, credits=Decimal(0))
        except DatabaseError as exc:
            logger.warning("KI-Kontingent: Belegung nicht zurückgenommen (%s)", type(exc).__name__)

    def get_quota_status(self) -> dict:
        """
        KI-Credits der Organisation für die Anzeige im KI-Panel (Issue #1641), in ganzen Credits.

        ``limit`` ist alles, was der Organisation in diesem Monat zur Verfügung steht (freie Credits und Guthaben),
        ``used`` der Verbrauch der freien Credits, ``remaining`` was übrig ist; das Panel zeigt ``limit - used``.
        ``monat`` und ``guthaben`` einzeln. ``limit`` ist ``None`` (keine Anzeige) ohne Organisation und mit eigenem
        Schlüssel.
        """
        if not self.organization or ki_credits.eigener_schluessel(self.organization):
            return {"limit": None, "used": 0, "remaining": None, "monat": None, "guthaben": 0}
        werte = ki_credits.stand(self.organization).als_dict()
        return {
            "limit": werte["monat"] + werte["guthaben"],
            "used": werte["verbraucht"],
            "remaining": werte["rest"] + werte["guthaben"],
            "monat": werte["monat"],
            "guthaben": werte["guthaben"],
        }

    def _record_token_usage(self, total_tokens: int) -> None:
        if self.organization and total_tokens > 0:
            OrganizationAITokenUsage.increment_usage(self.organization, total_tokens)

    # --- Kontingente für KI-Aufrufe außerhalb des Editors (Fragen an die Ratsdaten, Issue #853) ----------------

    def ki_abgeschaltet(self) -> bool:
        """KI für die Organisation ausgeschaltet: Schalter ``ai_enabled`` aus."""
        if not self.organization:
            return False
        return not self.organization.ai_enabled

    def verbrauch_buchen(self, total_tokens: int, eingabe: int | None = None, ausgabe: int | None = None) -> None:
        """
        Nach einem Aufruf, auch einem gescheiterten: Er zählt für die Grenze je Person, seine Token und Credits
        zählen für das Kontingent der Organisation.

        Nach ``kontingent_reservieren`` ist die Grenze je Person schon gezählt; die geschätzten Token und Credits
        werden auf den echten Verbrauch berichtigt. Credits rechnen mit ``eingabe`` und ``ausgabe``; fehlen sie,
        wird ``total_tokens`` aufgeteilt (``ki_credits.aufteilen``).
        """
        belegung, self._belegung = self._belegung, None
        preis, self._preis = self._preis, None
        if eingabe is None or ausgabe is None:
            eingabe, ausgabe = ki_credits.aufteilen(total_tokens)
        credits = ki_credits.credits_fuer(preis, eingabe=eingabe, ausgabe=ausgabe)
        if belegung is None:
            self._increment_rate_limit()
            self._record_token_usage(total_tokens)
            if self.organization and preis is not None and credits > 0:
                ki_credits.verbrauchen(self.organization, credits)
            return
        # Ein Aufruf ohne Verbrauch zählte bisher nicht als Anfrage der Organisation; dabei bleibt es
        self._adjust_org_tokens(belegung, total_tokens - belegung.token, 0 if total_tokens > 0 else -1, credits=credits)

    def kontingent_reservieren(self, geschaetzte_token: int, endpunkt: KiEndpunkt | None = None) -> tuple[bool, str]:
        """
        Vor einem Aufruf: Grenze je Person (``AIRateLimiter``), Token-Grenzen der Organisation (Tag, Woche) für
        ``geschaetzte_token`` und die KI-Credits zum Preis von ``endpunkt`` prüfen und im selben Schritt belegen.

        Der Aufruf zählt damit schon, bevor er zum Anbieter geht: Anfragen, die während einer laufenden Antwort
        eintreffen, sehen ihn. ``(False, Meldung)``, wenn eine Grenze erreicht ist; dann ist nichts belegt. Danach
        folgt immer ``verbrauch_buchen``, auch nach einem gescheiterten Aufruf.
        """
        erlaubt, meldung = self._reserve_rate_limit()
        if not erlaubt:
            return False, meldung
        preis = endpunkt.preis if endpunkt is not None else None
        geschaetzt = None
        if preis is not None:
            eingabe, ausgabe = ki_credits.aufteilen(geschaetzte_token)
            geschaetzt = ki_credits.credits_fuer(preis, eingabe=eingabe, ausgabe=ausgabe)
        erlaubt, meldung, belegung = self._reserve_org_tokens(geschaetzte_token, geschaetzt)
        if not erlaubt:
            self._release_rate_limit()
            return False, meldung
        self._belegung = belegung
        self._preis = preis
        return True, ""

    def _call_api(
        self,
        messages: list[dict],
        max_tokens: int = 2000,
        temperature: float = 0.5,
        stufe: Stufe = Stufe.MITTEL,
    ) -> AIResponse:
        if getattr(settings, "DEMO_INSTANCE", False):
            # Öffentliche Demo (Issue #99): keine Aufrufe an KI-Anbieter oder frei eintragbare Adressen.
            return AIResponse(success=False, error="KI-Funktionen sind in der Demo-Umgebung abgeschaltet.")
        if self.organization is not None and not self.organization.ai_enabled:
            return AIResponse(success=False, error="KI ist für diese Organisation deaktiviert.")
        # Prüfen und Zählen in einem Schritt, vor dem Anbieteraufruf: Der Aufruf dauert bis zu 90 s, und Anfragen,
        # die in dieser Zeit eintreffen, müssen ihn in der Grenze je Person und im Kontingent schon sehen.
        allowed, limit_message = self._reserve_rate_limit()
        if not allowed:
            return AIResponse(success=False, error=limit_message)
        # Wie bisher zählt nur eine gelungene Antwort; jeder andere Ausgang gibt die Belegung zurück
        gezaehlt = False
        belegung: _Belegung | None = None
        try:
            endpunkt = self._resolve_provider_config(stufe)
            if endpunkt is None:
                return AIResponse(success=False, error=self.NICHT_EINGERICHTET)
            antwort, belegung, gezaehlt = self._call_endpunkt(endpunkt, messages, max_tokens, temperature)
            return antwort
        finally:
            if not gezaehlt:
                self._release_rate_limit()
            if belegung is not None:
                self._belegung_zuruecknehmen(belegung)

    def _pseudonymisieren(self, messages: list[dict[str, str]]) -> tuple[Pseudonyme, list[dict[str, str]]]:
        """Nachrichten ohne Namen und Kontaktdaten, dazu die Zuordnung für die Antwort (``apps.common.pseudonyme``)."""
        namen: list[str] = []
        if self.organization is not None:
            mitglieder = self.organization.memberships.values_list("user__first_name", "user__last_name")
            namen = [f"{vorname} {nachname}" for vorname, nachname in mitglieder if vorname and nachname]
        pseudonyme = Pseudonyme(namen)
        texte = pseudonyme.verbergen(m["content"] for m in messages)
        neu = [{**m, "content": text} for m, text in zip(messages, texte, strict=True)]
        if pseudonyme:
            neu.insert(1, {"role": "system", "content": PLATZHALTER_HINWEIS})
        return pseudonyme, neu

    def _call_endpunkt(
        self, endpunkt: KiEndpunkt, messages: list[dict], max_tokens: int, temperature: float
    ) -> tuple[AIResponse, _Belegung | None, bool]:
        """
        Anbieteraufruf mit vorab gebuchten Token. Rückgabe: Antwort, noch offene Belegung (der Aufrufer nimmt sie
        zurück) und ob der Aufruf für die Grenze je Person zählt.
        """
        # Obergrenze für die Antwortlänge (AISettings.max_output_tokens; 0 = keine)
        if endpunkt.max_output_tokens > 0:
            max_tokens = min(max_tokens, endpunkt.max_output_tokens)

        estimated_prompt_tokens = sum(_estimate_tokens(str(m.get("content", ""))) for m in messages)
        estimated_total = estimated_prompt_tokens + max_tokens
        estimated_credits = (
            ki_credits.credits_fuer(endpunkt.preis, eingabe=estimated_prompt_tokens, ausgabe=max_tokens)
            if endpunkt.preis is not None
            else None
        )
        allowed, budget_message, belegung = self._reserve_org_tokens(estimated_total, estimated_credits)
        if not allowed or belegung is None:
            return AIResponse(success=False, error=budget_message), None, False

        # Namen und Kontaktdaten bleiben hier (#2076): Der Anbieter sieht Platzhalter, die Antwort bekommt sie zurück
        pseudonyme, messages = self._pseudonymisieren(messages)

        # OpenAI-kompatible Chat-Completions; die Adresse ist geprüft (KI_ERLAUBTE_HOSTS)
        payload = {
            "model": endpunkt.modell,
            "messages": messages,
            # max_tokens, bei Anbietern, die es nicht beachten, auch max_completion_tokens
            **endpunkt.laengengrenze(max_tokens),
            "temperature": temperature,
        }
        headers = {
            "Authorization": f"Bearer {endpunkt.api_key}",
            "Content-Type": "application/json",
        }

        # Der KI-Aufruf dauert bis zu 90 s: die Datenbankverbindung solange an den Pool zurückgeben (Issue #1024);
        # in einer offenen Transaktion bleibt sie
        release_idle_thread_connections()
        try:
            timeout = httpx.Timeout(90.0, connect=15.0)
            with httpx.Client(timeout=timeout, transport=self._transport, follow_redirects=False) as client:
                response = client.post(endpunkt.chat_url, json=payload, headers=headers)
                response.raise_for_status()
            data = response.json()

            message = ((data.get("choices") or [{}])[0]).get("message") or {}
            content = message.get("content") or ""
            if not isinstance(content, str):
                content = ""
            usage = data.get("usage") or {}
            total_tokens = int(usage.get("total_tokens") or 0)
            if total_tokens <= 0:
                total_tokens = _estimate_tokens(content) + estimated_prompt_tokens
            eingabe = int(usage.get("prompt_tokens") or 0)
            ausgabe = int(usage.get("completion_tokens") or 0)
            if eingabe + ausgabe <= 0:
                eingabe, ausgabe = ki_credits.aufteilen(total_tokens)
            # Nachweis je Aufruf: Anbieter, Host, Modell, Tokens; nie Inhalt oder Schlüssel
            logger.info(
                "KI-Aufruf: anbieter=%s host=%s modell=%s tokens=%d",
                endpunkt.anbieter,
                endpunkt.host,
                endpunkt.modell,
                total_tokens,
            )

            # Die Schätzung auf den echten Verbrauch berichtigen. Ab hier bleibt gebucht, was gebucht ist: Die Token
            # sind verbraucht, auch wenn das Berichtigen oder die Nachprüfung unten scheitert. Sonst ließe sich
            # derselbe Aufruf beliebig oft wiederholen, ohne dass das Kontingent ihn je sieht.
            gebucht, belegung = belegung, None
            credits = ki_credits.credits_fuer(endpunkt.preis, eingabe=eingabe, ausgabe=ausgabe)
            vorab_credits = gebucht.credits.gesamt if gebucht.credits is not None else Decimal(0)
            self._adjust_org_tokens(gebucht, total_tokens - gebucht.token, credits=credits)

            # Strong post-check to enforce budget strictly: nur wenn der Aufruf mehr verbraucht hat als vorab
            # gebucht. Sonst hat er das Kontingent nicht über den vorab geprüften Stand hinaus belastet.
            if total_tokens > gebucht.token or credits > vorab_credits:
                allowed, budget_message = self._check_org_token_limits(0)
                if not allowed:
                    return AIResponse(success=False, error=budget_message), None, False

            safe_content = AIOutputFilter.filter(pseudonyme.einsetzen(content), allow_html=True)
            return AIResponse(success=True, content=safe_content, total_tokens=total_tokens), None, True
        except httpx.HTTPStatusError as e:
            # Ohne Antworttext: Er kann Teile der Anfrage enthalten
            hinweis = laengenlimit_hinweis(e.response.status_code, e.response.text)
            if hinweis is not None:
                logger.warning(
                    "KI-Aufruf abgelehnt (HTTP %d): %s (anbieter=%s host=%s modell=%s max_tokens=%d)",
                    e.response.status_code,
                    hinweis,
                    endpunkt.anbieter,
                    endpunkt.host,
                    endpunkt.modell,
                    max_tokens,
                )
                return AIResponse(success=False, error="Die Anfrage ist für das KI-Modell zu lang."), belegung, False
            logger.warning(
                "KI-Aufruf gescheitert: anbieter=%s host=%s modell=%s status=%s",
                endpunkt.anbieter,
                endpunkt.host,
                endpunkt.modell,
                e.response.status_code,
            )
            return AIResponse(success=False, error=f"KI-Provider Fehler: {e.response.status_code}"), belegung, False
        except Exception as e:
            logger.warning(
                "KI-Aufruf gescheitert: anbieter=%s host=%s modell=%s fehler=%s",
                endpunkt.anbieter,
                endpunkt.host,
                endpunkt.modell,
                type(e).__name__,
            )
            return AIResponse(success=False, error="KI-Service nicht verfügbar."), belegung, False

    def improve_text(self, text: str, instruction: str, motion_type: str = "motion", context: str = "") -> AIResponse:
        if not text.strip():
            return AIResponse(success=False, error="Kein Text zum Verbessern")

        text = AIInputSanitizer.sanitize(text)
        instruction = AIInputSanitizer.sanitize(instruction)
        context = AIInputSanitizer.sanitize(context) if context else ""
        type_name = self.MOTION_TYPES.get(motion_type, "Antrag")

        messages = [
            {"role": "system", "content": self.SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"""Verbessere den folgenden Text eines {type_name}s.
Anweisung: {instruction}
{f"Kontext: {context}" if context else ""}
Text:
{text}
Antworte nur mit dem verbesserten Text.""",
            },
        ]
        return self._call_api(messages, max_tokens=2000, temperature=0.4, stufe=Stufe.MITTEL)

    def check_formalities(self, content: str, motion_type: str = "motion") -> AIResponse:
        if not content.strip():
            return AIResponse(success=False, error="Kein Inhalt zum Prüfen")

        content = AIInputSanitizer.sanitize(content)
        type_name = self.MOTION_TYPES.get(motion_type, "Antrag")
        messages = [
            {"role": "system", "content": self.SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"""Prüfe den folgenden {type_name} auf formale Korrektheit.
Antworte als JSON:
{{"issues": [], "suggestions": [], "summary": ""}}
Inhalt:
{content}""",
            },
        ]
        result = self._call_api(messages, max_tokens=1200, temperature=0.2, stufe=Stufe.MITTEL)
        if not result.success:
            return result
        try:
            data = json.loads(result.content)
            return AIResponse(
                success=True,
                content=data.get("summary", ""),
                suggestions=data.get("issues", []) + data.get("suggestions", []),
                total_tokens=result.total_tokens,
            )
        except json.JSONDecodeError:
            return result

    def suggest_improvements(self, content: str) -> AIResponse:
        if not content.strip():
            return AIResponse(success=False, error="Kein Inhalt")
        content = AIInputSanitizer.sanitize(content)
        messages = [
            {"role": "system", "content": self.SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"""Analysiere den Text und nenne maximal 5 konkrete Verbesserungen als JSON-Array.
Text:
{content}""",
            },
        ]
        result = self._call_api(messages, max_tokens=900, temperature=0.3, stufe=Stufe.MITTEL)
        if not result.success:
            return result
        try:
            suggestions = json.loads(result.content)
            return AIResponse(
                success=True,
                suggestions=[s.get("suggestion", str(s)) for s in suggestions],
                total_tokens=result.total_tokens,
            )
        except json.JSONDecodeError:
            lines = [line.strip("- ").strip() for line in result.content.split("\n") if line.strip()]
            return AIResponse(success=True, suggestions=lines[:5], total_tokens=result.total_tokens)

    def generate_title(self, content: str) -> AIResponse:
        if not content.strip():
            return AIResponse(success=False, error="Kein Inhalt")
        content = AIInputSanitizer.sanitize(content)
        messages = [
            {"role": "system", "content": self.SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"""Erstelle einen prägnanten Titel (max. 100 Zeichen) für den Text.
Text:
{content[:3000]}""",
            },
        ]
        result = self._call_api(messages, max_tokens=180, temperature=0.2, stufe=Stufe.NIEDRIG)
        if result.success:
            result.content = result.content.strip().strip('"')[:500]
        return result

    def expand_bullet_points(self, bullet_points: str, motion_type: str = "motion", context: str = "") -> AIResponse:
        if not bullet_points.strip():
            return AIResponse(success=False, error="Keine Stichpunkte")
        bullet_points = AIInputSanitizer.sanitize(bullet_points)
        context = AIInputSanitizer.sanitize(context) if context else ""
        type_name = self.MOTION_TYPES.get(motion_type, "Antrag")
        messages = [
            {"role": "system", "content": self.SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"""Formuliere aus den Stichpunkten einen vollständigen {type_name}.
{f"Kontext: {context}" if context else ""}
Stichpunkte:
{bullet_points}""",
            },
        ]
        return self._call_api(messages, max_tokens=2600, temperature=0.5, stufe=Stufe.HOCH)

    def generate_summary(self, content: str, max_length: int = 300) -> AIResponse:
        if not content.strip():
            return AIResponse(success=False, error="Kein Inhalt")
        content = AIInputSanitizer.sanitize(content)
        messages = [
            {"role": "system", "content": self.SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"""Erstelle eine öffentliche Zusammenfassung mit max. {max_length} Zeichen.
Text:
{content[:4000]}""",
            },
        ]
        result = self._call_api(messages, max_tokens=500, temperature=0.3, stufe=Stufe.NIEDRIG)
        if result.success:
            result.content = result.content[:max_length]
        return result

    def chat_with_document(
        self,
        document_html: str,
        user_message: str,
        selected_text: str = "",
        history: list[dict] | None = None,
    ) -> AIResponse:
        if not user_message.strip():
            return AIResponse(success=False, error="Leere Nachricht")

        user_message = AIInputSanitizer.sanitize(user_message)
        selected_text = AIInputSanitizer.sanitize(selected_text or "")
        document_text = AIInputSanitizer.sanitize(_strip_html(document_html))[:16000]

        messages = [{"role": "system", "content": self.CHAT_SYSTEM_PROMPT}]
        if document_text:
            messages.append(
                {
                    "role": "system",
                    "content": f"Dokumentkontext (gekürzt):\n{document_text}",
                }
            )
        if selected_text:
            messages.append(
                {
                    "role": "system",
                    "content": f"Aktuell markierter Text:\n{selected_text[:2000]}",
                }
            )

        # Keep conversation history short for cost control.
        for msg in (history or [])[-8:]:
            role = msg.get("role")
            content = AIInputSanitizer.sanitize(str(msg.get("content", "")))
            if role in {"user", "assistant"} and content:
                messages.append({"role": role, "content": content[:4000]})

        messages.append({"role": "user", "content": user_message})
        return self._call_api(messages, max_tokens=1400, temperature=0.4, stufe=Stufe.MITTEL)

    def is_available(self) -> bool:
        # Schalter aus = KI für diese Organisation deaktiviert (aufgebrauchte Credits meldet erst der Aufruf).
        if self.ki_abgeschaltet():
            return False
        return self._resolve_provider_config() is not None


# ---------------------------------------------------------------------------
# Speichern ohne Kollaborationsverbindung (#184)
# ---------------------------------------------------------------------------

#: Hinweis, wenn ein Speichern auf einen inzwischen geänderten Stand trifft.
KONFLIKT_HINWEIS = (
    "Das Dokument wurde inzwischen an anderer Stelle geändert. "
    "Laden Sie die Seite neu, um den aktuellen Stand zu sehen, oder überschreiben Sie ihn bewusst."
)


def inhalt_ueberholt(basis_hash: str, erzwingen: bool, alt: str, neu: str) -> bool:
    """
    Würde ein Speichern einen neueren Stand still überschreiben (#184)?

    Der Editor schickt ohne Kollaborationsverbindung den Fingerabdruck des Stands mit, von dem er ausgeht
    (``basis_hash``). Passt er nicht mehr zum gespeicherten Inhalt und unterscheidet sich der neue Inhalt, hat
    inzwischen jemand anderes gespeichert. Nur ein ausdrückliches Überschreiben (``erzwingen``) setzt sich dann durch.
    """
    from .models import content_fingerprint

    if not basis_hash or erzwingen or alt == neu:
        return False
    return basis_hash != content_fingerprint(alt)


def lock_for_save(motion: Any) -> Any:
    """
    Das Dokument frisch und mit Zeilensperre lesen (in einer Transaktion aufrufen).

    Zwischen dem Laden zu Beginn einer Anfrage und ihrem Schreiben können Status, Sichtbarkeit, Ordner, Papierkorb
    oder die Einreichung an anderer Stelle geändert worden sein. Wer Inhalt speichert, prüft seine Stufe deshalb auf
    diesem Stand und schreibt nur seine eigenen Felder; ein gleichzeitiger Statuswechsel wartet auf die Sperre.
    """
    from .models import Motion

    # Ohne den Editor-Zustand: Er kann mehrere MB groß sein und wird hier nur ersetzt, nie gelesen
    return Motion.objects.select_for_update().defer(*Motion.YJS_FIELDS).get(pk=motion.pk)


# ---------------------------------------------------------------------------
# Reihenfolge der Speicher-POSTs für Titel, Dokumenttyp und Briefpapier (#1199)
# ---------------------------------------------------------------------------

#: Felder des Speicher-POST, die nicht über Yjs laufen und deren Reihenfolge der Zähler ``Motion.meta_version`` sichert.
META_FELDER = ("title", "document_type_id", "letterhead_id")

#: Hinweis, wenn ein Speichern von einem überholten Stand dieser Felder ausgeht (nur für Formulare ohne JavaScript;
#: der Editor wiederholt mit dem Stand des Servers).
META_UEBERHOLT_HINWEIS = (
    "Titel, Dokumenttyp oder Briefpapier wurden inzwischen an anderer Stelle gespeichert. "
    "Laden Sie die Seite neu und wiederholen Sie die Änderung."
)


def meta_stand_zaehlen(motion: Any, *, mit_meta: bool, basis: int | None) -> bool:
    """
    Zählt den Stand von Titel, Dokumenttyp und Briefpapier weiter und erkennt überholte Speicher-Aufrufe (#1199).

    Der Editor schickt mit diesen Feldern ``meta_version`` mit, den Stand, von dem er ausgeht (``basis``). Bricht der
    Browser einen Aufruf nach dem Zeitlimit ab und verarbeitet der Server ihn erst nach dem Wiederholversuch, hat der
    Wiederholversuch den Zähler schon weitergezählt: Der ältere Aufruf passt nicht mehr und schreibt nichts. Geprüft
    und gezählt wird in einer Anweisung (``UPDATE … WHERE meta_version = …``). Der Aufrufer schreibt die Felder in
    derselben Transaktion; die Zeilensperre hält bis dahin, ein gleichzeitiger Aufruf wartet und sieht dann den neuen
    Stand.

    Ohne ``basis`` (ältere Fassung des Editors im Browser, Formulare) wird nur gezählt, nicht geprüft. Aufrufe ohne
    eines der Felder (``mit_meta`` falsch) lassen den Zähler unberührt. Für sie wird er unter Zeilensperre nachgeladen:
    Ein Speichern mit Text schreibt danach das ganze Dokument und setzte sonst einen inzwischen weitergezählten Stand
    zurück.

    In einer Transaktion aufrufen. ``True``, wenn angenommen; ``motion.meta_version`` trägt danach den Stand der
    Datenbank.
    """
    from .models import Motion

    zeile = Motion.objects.filter(pk=motion.pk)
    if not mit_meta:
        motion.meta_version = zeile.select_for_update().values_list("meta_version", flat=True).get()
        return True
    if basis is not None:
        angenommen = bool(zeile.filter(meta_version=basis).update(meta_version=F("meta_version") + 1))
    else:
        angenommen = bool(zeile.update(meta_version=F("meta_version") + 1))
    motion.meta_version = zeile.values_list("meta_version", flat=True).get()
    return angenommen


# ---------------------------------------------------------------------------
# Metadaten aus dem Editor: nur Objekte der eigenen Organisation
# ---------------------------------------------------------------------------


class FremdeAuswahlError(ValueError):
    """Eine im Formular übergebene ID gehört nicht zur Organisation (oder ist ungültig)."""


def _aus_organisation(model: Any, organization: Any, raw_id: str) -> Any:
    """Objekt der Organisation zu einer Formular-ID; leer ergibt ``None``, fremd/ungültig ``FremdeAuswahlError``."""
    if not raw_id:
        return None
    try:
        found = model.objects.filter(id=raw_id, organization=organization).first()
    except (ValueError, ValidationError):
        found = None
    if found is None:
        raise FremdeAuswahlError(raw_id)
    return found


def document_type_for(organization: Any, raw_id: str) -> Any:
    """Dokumenttyp der Organisation (Editor-Auswahl)."""
    from .models import MotionType

    return _aus_organisation(MotionType, organization, raw_id)


def letterhead_for(organization: Any, raw_id: str) -> Any:
    """Briefkopf der Organisation (Editor-Auswahl)."""
    from .models import OrganizationLetterhead

    return _aus_organisation(OrganizationLetterhead, organization, raw_id)


def withdraw_pending_approvals(membership: Any) -> int:
    """
    Offene Freigabe-Anfragen an ein Mitglied löschen (Issue #420).

    Wird beim Entfernen der Mitgliedschaft aufgerufen: Eine entfernte Person kann nicht mehr
    entscheiden, die Anfrage bliebe sonst für immer offen. Bereits getroffene Entscheidungen
    gehören zum Dokument und bleiben mit geleertem Verweis erhalten. Liefert die Anzahl.
    """
    from .models import MotionApproval

    count, _ = MotionApproval.objects.filter(approver=membership, approved__isnull=True).delete()
    return int(count)
