# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Eingang per Weiterleitung für „Anfrage beantworten“ (Issue #1488, Schritt 5).

Jede Organisation kann eine Adresse bekommen: ``<lokal>+<kennung>@<domain>`` zu ``WORK_ANFRAGEN_ADRESSE``. Ein Mitglied
leitet eine Bürger- oder Presseanfrage aus seinem Mailprogramm dorthin weiter; der Zeitplan ``befehl:anfragen_abholen``
holt die Nachricht per IMAP ab und legt sie als ``EingegangeneAnfrage`` ab. Auf der Seite „Anfrage beantworten“ sieht
die Person ihre weitergeleiteten Anfragen, übernimmt eine ins Formular und erstellt daraus wie gewohnt den Entwurf.

Grenzen:

* **Kein KI-Aufruf beim Eingang.** Eine weitergeleitete Mail enthält fast immer Namen und Kontaktdaten. Sie geht erst an
  den KI-Dienst, wenn die Person sie geprüft und den Entwurf selbst angestoßen hat; die Filter gegen Kontaktdaten
  gelten dann wie immer. Beim Übernehmen ersetzt Work erkannte Kontaktdaten schon durch einen Platzhalter und lässt
  die Kopfzeilen der Weiterleitung weg; Namen erkennt es nicht, die entfernt die Person.
* **Nur von Mitgliedern.** Angenommen wird nur, was von der Adresse eines aktiven Mitglieds (kein Gast) der
  Organisation kommt, an die Kennung dieser Organisation geht und deren Eingang eingeschaltet ist. Alles andere fällt
  weg, ohne Antwort. Höchstens ``MAX_JE_TAG`` Anfragen je Organisation und Tag.
* **Nur die Person, die weitergeleitet hat**, sieht die Anfrage. Gespeichert werden Betreff und Text verschlüsselt,
  nicht der ursprüngliche Absender und keine Anhänge. Nach dem Entwurf oder auf „Verwerfen“ ist die Anfrage gelöscht,
  sonst nach ``AUFBEWAHRUNG_TAGE`` Tagen. Im Postfach löscht der Abruf jede gelesene Nachricht.
"""

from __future__ import annotations

import email
import email.policy
import hashlib
import imaplib
import logging
import re
import secrets
import ssl
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import getaddresses
from html import unescape
from typing import Any, Final

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

logger = logging.getLogger(__name__)

AUFBEWAHRUNG_TAGE: Final = 30
MAX_JE_TAG: Final = 50
MAX_TEXT: Final = 20_000
MAX_BETREFF: Final = 200
#: Höchstens so viele Nachrichten je Abruf (der nächste Lauf holt den Rest)
MAX_JE_ABRUF: Final = 200
ERSATZ: Final = "[entfernt]"

#: Kopfzeilen einer weitergeleiteten Nachricht im Text (Thunderbird, Outlook, Apple Mail, Gmail; deutsch und englisch)
_KOPFZEILE: Final = re.compile(
    r"^\s*(?:>\s*)?(?:Von|From|An|To|Cc|Kopie|Gesendet|Sent|Datum|Date|Betreff|Subject|Antwort an|Reply-To)\s*:.*$",
    re.IGNORECASE | re.MULTILINE,
)
_WEITERLEITUNG: Final = re.compile(
    r"^\s*-{2,}\s*(?:Weitergeleitete Nachricht|Forwarded message|Original-Nachricht|Original Message|Ursprüngliche "
    r"Nachricht)\s*-{2,}\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_BETREFF_VORSATZ: Final = re.compile(r"^\s*(?:(?:wg|fwd?|wtr|aw|re)\s*:\s*)+", re.IGNORECASE)
_BLOCK_ENDE: Final = re.compile(r"</(?:p|div|h[1-6]|li|tr|blockquote)\s*>|<br\s*/?>", re.IGNORECASE)


# --- Adresse ----------------------------------------------------------------------------------------------


def konfiguriert() -> bool:
    """Gibt es einen Eingang (Adresse und Zugang zum Postfach)?"""
    return bool(
        "@" in str(getattr(settings, "WORK_ANFRAGEN_ADRESSE", ""))
        and getattr(settings, "WORK_ANFRAGEN_IMAP_HOST", "")
        and getattr(settings, "WORK_ANFRAGEN_IMAP_BENUTZER", "")
        and getattr(settings, "WORK_ANFRAGEN_IMAP_PASSWORT", "")
    )


def _basis() -> tuple[str, str]:
    lokal, _at, domain = str(settings.WORK_ANFRAGEN_ADRESSE).lower().partition("@")
    return lokal, domain


def neue_kennung() -> str:
    """Zufällige Kennung für die Adresse: 20 Kleinbuchstaben und Ziffern (rund 100 Bit)."""
    return secrets.token_hex(10)


def adresse(eingang: Any) -> str:
    """Adresse der Organisation zum Weiterleiten."""
    lokal, domain = _basis()
    return f"{lokal}+{eingang.kennung}@{domain}"


def kennung_aus(empfaenger: str) -> str | None:
    """Kennung aus einer Empfängeradresse, wenn sie zum Eingang gehört; sonst ``None``."""
    lokal, domain = _basis()
    name, _at, ziel = empfaenger.strip().lower().partition("@")
    basis, plus, kennung = name.partition("+")
    if ziel != domain or basis != lokal or not plus or not re.fullmatch(r"[0-9a-f]{20}", kennung):
        return None
    return kennung


def eingang_der(organization: Any) -> Any:
    from .models import AnfrageEingang

    return AnfrageEingang.objects.filter(organization=organization).first()


# --- Nachricht verarbeiten ---------------------------------------------------------------------------------


@dataclass
class Bericht:
    """Ergebnis eines Abrufs: angenommen und abgelehnt (mit Grund, ohne Inhalte)."""

    angenommen: int = 0
    abgelehnt: dict[str, int] = field(default_factory=dict)

    def ablehnen(self, grund: str) -> None:
        self.abgelehnt[grund] = self.abgelehnt.get(grund, 0) + 1


def _empfaenger(nachricht: EmailMessage) -> list[str]:
    kopf = [
        str(wert) for name in ("Delivered-To", "X-Original-To", "To", "Cc") for wert in nachricht.get_all(name) or []
    ]
    return [adresse for _name, adresse in getaddresses(kopf) if adresse]


def _absender(nachricht: EmailMessage) -> str:
    absender = getaddresses([str(nachricht.get("From") or "")])
    return absender[0][1].strip().lower() if absender else ""


def _text(nachricht: EmailMessage) -> str:
    """Text der Nachricht: der Textteil, sonst der HTML-Teil ohne Marken; Anhänge nie."""
    teil = nachricht.get_body(preferencelist=("plain", "html"))
    if teil is None:
        return ""
    try:
        inhalt = str(teil.get_content())
    except (LookupError, UnicodeDecodeError):
        return ""
    if teil.get_content_subtype() == "html":
        inhalt = unescape(re.sub(r"<[^>]*>", " ", _BLOCK_ENDE.sub("\n", inhalt[: MAX_TEXT * 10])))
    zeilen = (" ".join(zeile.split()) for zeile in inhalt.replace("\r\n", "\n").split("\n"))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(zeilen)).strip()[:MAX_TEXT]


def _mitglied(organization: Any, absender: str) -> Any:
    """Aktive Mitgliedschaft (kein Gast) mit dieser Adresse, sonst ``None``."""
    from apps.tenants.models import Membership

    if not absender:
        return None
    return (
        Membership.objects.filter(
            organization=organization, user__email__iexact=absender, is_active=True, is_guest=False
        )
        .select_related("user")
        .first()
    )


def verarbeiten(nachricht: EmailMessage, bericht: Bericht, *, now: datetime | None = None) -> None:
    """Eine Nachricht prüfen und als eingegangene Anfrage ablegen (oder verwerfen, mit Grund im Bericht)."""
    from .models import AnfrageEingang, EingegangeneAnfrage

    now = now or timezone.now()
    kennungen = [k for k in (kennung_aus(a) for a in _empfaenger(nachricht)) if k]
    eingang = AnfrageEingang.objects.select_related("organization").filter(kennung__in=kennungen).first()
    if eingang is None or not eingang.aktiv:
        bericht.ablehnen("unbekannte Adresse")
        return
    mitglied = _mitglied(eingang.organization, _absender(nachricht))
    if mitglied is None:
        bericht.ablehnen("kein Mitglied")
        return
    seit = now - timedelta(days=1)
    if EingegangeneAnfrage.objects.filter(organization=eingang.organization, eingegangen_am__gte=seit).count() >= (
        MAX_JE_TAG
    ):
        bericht.ablehnen("zu viele")
        return
    text = _text(nachricht)
    if not text:
        bericht.ablehnen("ohne Text")
        return
    kennung = str(nachricht.get("Message-ID") or "").strip() or f"{_absender(nachricht)}|{text[:500]}"
    anfrage = EingegangeneAnfrage(
        organization=eingang.organization,
        weitergeleitet_von=mitglied,
        nachricht=hashlib.sha256(kennung.encode("utf-8", "replace")).hexdigest(),
    )
    betreff = _BETREFF_VORSATZ.sub("", " ".join(str(nachricht.get("Subject") or "").split()))[:MAX_BETREFF]
    anfrage.set_betreff_encrypted(betreff or "Ohne Betreff")
    anfrage.set_text_encrypted(text)
    try:
        with transaction.atomic():
            anfrage.save()
    except IntegrityError:
        bericht.ablehnen("schon vorhanden")
        return
    bericht.angenommen += 1
    _benachrichtigen(anfrage, betreff)


def _benachrichtigen(anfrage: Any, betreff: str) -> None:
    """Hinweis an die Person, die weitergeleitet hat (in Work, ohne Mail: Sie hat die Mail selbst geschickt)."""
    from apps.work.notifications.models import NotificationType
    from apps.work.notifications.services import NotificationHub

    link = reverse("work:ris_anfrage", kwargs={"org_slug": anfrage.organization.slug}) + f"?eingang={anfrage.pk}"
    try:
        NotificationHub.send(
            recipient=anfrage.weitergeleitet_von,
            notification_type=NotificationType.SYSTEM_MESSAGE,
            title="Anfrage eingegangen",
            message="Ihre weitergeleitete Anfrage liegt unter „Anfrage beantworten“ bereit.",
            link=link,
            send_email=False,
        )
    except Exception:
        logger.exception("Eingang für Anfragen: Hinweis nicht angelegt")


# --- Abruf und Aufräumen -----------------------------------------------------------------------------------


def aufraeumen(now: datetime | None = None) -> int:
    """Eingegangene Anfragen nach ``AUFBEWAHRUNG_TAGE`` löschen; liefert ihre Zahl."""
    from .models import EingegangeneAnfrage

    grenze = (now or timezone.now()) - timedelta(days=AUFBEWAHRUNG_TAGE)
    geloescht, _arten = EingegangeneAnfrage.objects.filter(eingegangen_am__lt=grenze).delete()
    return geloescht


def abholen(*, verbindung: Any = None) -> Bericht:
    """
    Neue Nachrichten aus dem Postfach holen, verarbeiten und dort löschen. ``verbindung``: eine bestehende
    IMAP-Verbindung (Tests); sonst baut der Abruf eine über TLS mit Prüfung des Zertifikats auf.
    """
    bericht = Bericht()
    if verbindung is None and not konfiguriert():
        return bericht
    imap = verbindung or imaplib.IMAP4_SSL(
        settings.WORK_ANFRAGEN_IMAP_HOST,
        settings.WORK_ANFRAGEN_IMAP_PORT,
        ssl_context=ssl.create_default_context(),
        timeout=60,
    )
    try:
        if verbindung is None:
            imap.login(settings.WORK_ANFRAGEN_IMAP_BENUTZER, settings.WORK_ANFRAGEN_IMAP_PASSWORT)
        imap.select(settings.WORK_ANFRAGEN_IMAP_ORDNER)
        _status, daten = imap.uid("SEARCH", None, "ALL")
        uids = (daten[0] or b"").split()[:MAX_JE_ABRUF]
        for uid in uids:
            _status, teile = imap.uid("FETCH", uid, "(RFC822)")
            roh = next((teil[1] for teil in teile if isinstance(teil, tuple) and len(teil) > 1), None)
            if roh:
                try:
                    verarbeiten(email.message_from_bytes(roh, policy=email.policy.default), bericht)  # type: ignore[arg-type]
                except Exception:
                    logger.exception("Eingang für Anfragen: Nachricht nicht verarbeitet")
                    bericht.ablehnen("Fehler")
            # Gelesen ist gelesen: Im Postfach bleibt nichts liegen, auch keine abgelehnte Nachricht
            imap.uid("STORE", uid, "+FLAGS", "(\\Deleted)")
        imap.expunge()
    finally:
        if verbindung is None:
            try:
                imap.logout()
            except Exception:
                logger.warning("Eingang für Anfragen: Abmelden vom Postfach gescheitert")
    return bericht


# --- Für die Seite ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Eintrag:
    id: str
    betreff: str
    eingegangen_am: datetime


def offene(membership: Any) -> list[Eintrag]:
    """Weitergeleitete Anfragen der Person, neueste zuerst (nur Betreff und Zeitpunkt)."""
    from .models import EingegangeneAnfrage

    return [
        Eintrag(id=str(a.pk), betreff=a.get_betreff_decrypted() or "Ohne Betreff", eingegangen_am=a.eingegangen_am)
        for a in EingegangeneAnfrage.objects.filter(
            organization=membership.organization, weitergeleitet_von=membership
        ).select_related("organization")[:20]
    ]


def zum_uebernehmen(membership: Any, kennung: str) -> tuple[str, str] | None:
    """
    Text einer eigenen weitergeleiteten Anfrage für das Formular, ohne Kopfzeilen der Weiterleitung und mit
    Platzhaltern statt erkannter Kontaktdaten: (Kennung, Text). Fremde und unbekannte Kennungen: ``None``.
    """
    from insight_ai.services.chat_filters import PII_PATTERNS

    from .models import EingegangeneAnfrage

    try:
        anfrage = EingegangeneAnfrage.objects.select_related("organization").get(
            pk=kennung, organization=membership.organization, weitergeleitet_von=membership
        )
    except (EingegangeneAnfrage.DoesNotExist, ValueError, ValidationError):
        return None
    text = _WEITERLEITUNG.sub("", _KOPFZEILE.sub("", anfrage.get_text_decrypted() or ""))
    for muster, _art in PII_PATTERNS:
        text = muster.sub(ERSATZ, text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return str(anfrage.pk), text
