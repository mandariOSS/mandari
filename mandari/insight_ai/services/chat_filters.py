# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Pre-LLM content filters for the chat service.

Three filter stages, all executed BEFORE the LLM call:
1. PII detection (email, phone, IBAN, etc.)
2. Spam/abuse detection (too short, duplicates, gibberish)
3. Prompt injection detection (role override attempts)

Vorab prüft ``check_message`` die Länge, ohne regulären Ausdruck: Die Filter sehen höchstens
``MAX_MESSAGE_LENGTH`` Zeichen. Ein regulärer Ausdruck läuft in C und gibt die GIL nicht ab; eine lange
Nachricht darf den Prozess deshalb nicht erreichen.
"""

import hashlib
import logging
import re

from django.core.cache import cache

logger = logging.getLogger(__name__)

#: Höchstlänge einer Nachricht in Zeichen, geprüft vor allen Filtern
MAX_MESSAGE_LENGTH = 2000

#: Doppelte Fragen (Issue #1767): Prüfsummen der letzten Fragen einer Sitzung, nur im Cache und nur so lange
DOPPELT_ANZAHL = 3
DOPPELT_SEKUNDEN = 3600

# =============================================================================
# PII Patterns
# =============================================================================

PII_PATTERNS = [
    # Email addresses. Der Lookbehind lässt die Suche nur am Anfang einer Zeichenfolge beginnen: Ohne ihn setzt
    # sie an jeder Stelle einer langen Folge von Wortzeichen neu an und läuft bis zu deren Ende (quadratisch).
    # Gefunden wird dasselbe, denn ein Treffer mitten in einer Folge ist auch einer ab ihrem Anfang.
    (re.compile(r"(?<![\w.+-])[\w.+-]+@[\w.-]+\.\w{2,}", re.IGNORECASE), "E-Mail-Adresse"),
    # German phone numbers
    (re.compile(r"(\+49|0)\s?\d{2,4}[\s/\-]?\d{3,}", re.IGNORECASE), "Telefonnummer"),
    # German postal codes + city (5 digits followed by word)
    (re.compile(r"\b\d{5}\s+[A-ZÄÖÜ][a-zäöüß]+", re.UNICODE), "Postadresse"),
    # IBAN
    (re.compile(r"[A-Z]{2}\d{2}\s?\d{4}\s?\d{4}\s?\d{4}\s?\d{4}\s?\d{0,2}"), "IBAN"),
    # Credit card numbers
    (re.compile(r"\b\d{4}[\s\-]?\d{4}[\s\-]?\d{4}[\s\-]?\d{4}\b"), "Kreditkartennummer"),
]

# =============================================================================
# Prompt Injection Patterns
# =============================================================================

INJECTION_PATTERNS = [
    re.compile(r"ignore\s+.{0,20}instructions", re.IGNORECASE),
    re.compile(r"forget\s+.{0,20}rules", re.IGNORECASE),
    re.compile(r"new\s+instructions", re.IGNORECASE),
    re.compile(r"system\s*prompt", re.IGNORECASE),
    re.compile(r"you\s+are\s+now", re.IGNORECASE),
    re.compile(r"act\s+as\b", re.IGNORECASE),
    re.compile(r"pretend\s+to\s+be", re.IGNORECASE),
    re.compile(r"ignore\s+previous", re.IGNORECASE),
    re.compile(r"disregard\s+.{0,20}(instructions|rules|prompt)", re.IGNORECASE),
    re.compile(r"\boverride\b", re.IGNORECASE),
    re.compile(r"\bDAN\b"),
    re.compile(r"jailbreak", re.IGNORECASE),
    re.compile(r"\bbypass\b", re.IGNORECASE),
]


def _check_length(message: str) -> dict | None:
    """Zu lange Nachrichten abweisen, nur über ``len()`` und ohne regulären Ausdruck."""
    if len(message) > MAX_MESSAGE_LENGTH:
        return {
            "blocked": True,
            "reason": "spam",
            "filter_result": "spam_blocked",
            "message": f"Ihre Nachricht ist zu lang. Bitte kürzen Sie sie auf maximal {MAX_MESSAGE_LENGTH} Zeichen.",
        }
    return None


def _check_pii(message: str) -> dict | None:
    """Check for personally identifiable information."""
    for pattern, pii_type in PII_PATTERNS:
        if pattern.search(message):
            logger.info(f"PII blocked: {pii_type} detected")
            return {
                "blocked": True,
                "reason": "pii",
                "filter_result": "pii_blocked",
                "message": (
                    "Bitte senden Sie keine persönlichen Daten wie E-Mail-Adressen, "
                    "Telefonnummern oder Bankdaten über den Chat. "
                    "Stellen Sie Ihre Frage ohne persönliche Informationen."
                ),
            }
    return None


def _check_spam(message: str, session_key: str) -> dict | None:
    """Check for spam/abuse patterns."""
    # Too short
    if len(message.strip()) < 2:
        return {
            "blocked": True,
            "reason": "spam",
            "filter_result": "spam_blocked",
            "message": "Bitte geben Sie eine vollständige Frage ein.",
        }

    # Zu lang: schon vorab in check_message (_check_length)

    # No letters at all (only special chars/numbers)
    if not re.search(r"[a-zA-ZäöüÄÖÜß]", message):
        return {
            "blocked": True,
            "reason": "spam",
            "filter_result": "spam_blocked",
            "message": "Bitte geben Sie eine verständliche Frage ein.",
        }

    # Gleiche Frage wie eine der letzten beantworteten in derselben Sitzung (Prüfsummen im Cache, kein Fragetext)
    if session_key and _pruefsumme(message) in (cache.get(_doppelt_schluessel(session_key)) or []):
        return {
            "blocked": True,
            "reason": "spam",
            "filter_result": "spam_blocked",
            "message": "Sie haben diese Frage bereits gestellt. Bitte formulieren Sie Ihre Frage anders.",
        }

    return None


def _doppelt_schluessel(session_key: str) -> str:
    return "insight:chat:fragen:" + hashlib.sha256(session_key.encode()).hexdigest()[:32]


def _pruefsumme(message: str) -> str:
    return hashlib.sha256(message.strip().encode()).hexdigest()


def beantwortet_merken(message: str, session_key: str) -> None:
    """
    Merkt eine beantwortete Frage für die Prüfung auf doppelte Fragen (Issue #1767).

    Statt des Fragetexts in der Datenbank liegen nur Prüfsummen der letzten ``DOPPELT_ANZAHL`` Fragen einer Sitzung
    für ``DOPPELT_SEKUNDEN`` im Cache, unter einem Hash der Sitzung. Ein Fehler des Caches stört die Antwort nicht.
    """
    if not session_key:
        return
    schluessel = _doppelt_schluessel(session_key)
    try:
        bisher = [s for s in (cache.get(schluessel) or []) if isinstance(s, str)]
        cache.set(schluessel, ([_pruefsumme(message)] + bisher)[:DOPPELT_ANZAHL], timeout=DOPPELT_SEKUNDEN)
    except Exception:  # noqa: BLE001 - der Cache ist hier nur eine Bremse gegen Wiederholungen
        logger.warning("KI-Assistent: Frage nicht für die Doppelprüfung gemerkt (Cache)")


def _check_injection(message: str) -> dict | None:
    """Check for prompt injection attempts."""
    for pattern in INJECTION_PATTERNS:
        if pattern.search(message):
            logger.warning(f"Injection attempt blocked: {pattern.pattern}")
            return {
                "blocked": True,
                "reason": "injection",
                "filter_result": "injection_blocked",
                "message": "Diese Anfrage kann nicht verarbeitet werden.",
            }
    return None


def check_message(message: str, session_key: str = "") -> dict:
    """
    Run all content filters on a message.

    Zuerst die Länge (ohne regulären Ausdruck), dann PII, Spam und Injection in dieser Reihenfolge.

    Args:
        message: The user message to check
        session_key: Django session key for duplicate detection

    Returns:
        {"blocked": False} if all checks pass, or
        {"blocked": True, "reason": str, "filter_result": str, "message": str}
    """
    # 0. Länge: Kein Filter danach sieht mehr als MAX_MESSAGE_LENGTH Zeichen
    result = _check_length(message)
    if result:
        return result

    # 1. PII check
    result = _check_pii(message)
    if result:
        return result

    # 2. Spam check
    result = _check_spam(message, session_key)
    if result:
        return result

    # 3. Injection check
    result = _check_injection(message)
    if result:
        return result

    return {"blocked": False}
