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
  gelten dann wie immer.
* **Gespeichert wird nur bereinigter Text.** Vor dem Verschlüsseln fallen Kopfzeilen der Weiterleitung, zitierte Zeilen
  und Signaturen weg; erkannte Kontaktdaten und Hausnummern ersetzt ein Platzhalter. Namen erkennt Work nicht, die
  entfernt die Person vor dem Entwurf. Den ursprünglichen Absender und Anhänge speichert Work nicht.
* **Nur echte Weiterleitungen von Mitgliedern.** Angenommen wird nur, was an die eingeschaltete Adresse der Organisation
  geht, von der Adresse eines aktiven Mitglieds (kein Gast) kommt (genau eine eindeutige Absenderadresse) und laut
  Prüfung des eigenen Mailservers (oberste ``Authentication-Results`` mit der Kennung ``WORK_ANFRAGEN_PRUEFER``) echt
  ist: DMARC für die Absenderdomain bestanden oder eine gültige DKIM-Signatur der Absenderdomain. Alles andere fällt
  weg, ohne Antwort. Höchstens ``MAX_JE_TAG`` Anfragen je
  Organisation und ``MAX_JE_PERSON`` je Person und Tag, Nachrichten bis ``MAX_GROESSE`` Bytes.
* **Nur die Person, die weitergeleitet hat**, sieht die Anfrage. Nach dem Entwurf oder auf „Verwerfen“ ist sie gelöscht.
  Nach ``AUFBEWAHRUNG_TAGE`` Tagen zeigt die Seite sie nicht mehr, gelöscht wird sie beim nächsten Lauf des Zeitplans.
  Im Postfach löscht der Abruf jede bearbeitete Nachricht; das Postfach muss deshalb allein diesem Zweck dienen.
"""

from __future__ import annotations

import email
import email.policy
import hashlib
import imaplib
import logging
import re
import ssl
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import getaddresses
from html import unescape
from typing import Any, Final, cast

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

logger = logging.getLogger(__name__)

AUFBEWAHRUNG_TAGE: Final = 30
MAX_JE_TAG: Final = 50
MAX_JE_PERSON: Final = 20
MAX_TEXT: Final = 20_000
MAX_BETREFF: Final = 200
#: Größere Nachrichten (Anhänge) holt der Abruf gar nicht erst, er löscht sie ungelesen
MAX_GROESSE: Final = 2_000_000
#: Höchstens so viele Nachrichten und so viele Sekunden je Abruf (der nächste Lauf holt den Rest)
MAX_JE_ABRUF: Final = 200
ZEITBUDGET: Final = 180.0
#: Nach so vielen gescheiterten Versuchen gilt eine Nachricht als unlesbar und wird gelöscht
MAX_VERSUCHE: Final = 3
ERSATZ: Final = "[entfernt]"

#: Kopfzeilen einer weitergeleiteten Nachricht im Text (Thunderbird, Outlook, Apple Mail, Gmail; deutsch und englisch)
_KOPFZEILE: Final = re.compile(
    r"^[ \t]*(?:Von|From|An|To|Cc|Kopie|Gesendet|Sent|Datum|Date|Betreff|Subject|Antwort an|Reply-To)[ \t]*:.*$",
    re.IGNORECASE | re.MULTILINE,
)
#: Beginn einer weitergeleiteten Nachricht (eine Zeile): Thunderbird, Gmail, Outlook (auch die Linie aus
#: Unterstrichen) und Apple Mail („Anfang der weitergeleiteten Nachricht:“, der Inhalt darunter mit „>“ zitiert)
_WEITERLEITUNG: Final = re.compile(
    r"^[ \t]*(?:-{2,}[ \t]*(?:Weitergeleitete Nachricht|Forwarded message|Original-Nachricht|Original Message|"
    r"Ursprüngliche Nachricht)[ \t]*-{2,}|(?:Anfang der weitergeleiteten Nachricht|Begin forwarded message)[ \t]*:|"
    r"_{20,})[ \t]*$",
    re.IGNORECASE,
)
_ZITAT: Final = re.compile(r"^[ \t]*>[ \t]?")
_BETREFF_VORSATZ: Final = re.compile(r"^\s*(?:(?:wg|fwd?|wtr|aw|re)\s*:\s*)+", re.IGNORECASE)
_BLOCK_ENDE: Final = re.compile(r"</(?:p|div|h[1-6]|li|tr|blockquote)\s*>|<br\s*/?>", re.IGNORECASE)
#: Marken; ohne ``<`` im Inneren, damit die Suche linear bleibt
_MARKE: Final = re.compile(r"<[^<>]*>")


# --- Adresse ----------------------------------------------------------------------------------------------


def konfiguriert() -> bool:
    """Gibt es einen Eingang (Adresse, Zugang zum Postfach und Kennung der Prüfung des eigenen Mailservers)?"""
    return bool(
        "@" in str(getattr(settings, "WORK_ANFRAGEN_ADRESSE", ""))
        and getattr(settings, "WORK_ANFRAGEN_IMAP_HOST", "")
        and getattr(settings, "WORK_ANFRAGEN_IMAP_BENUTZER", "")
        and getattr(settings, "WORK_ANFRAGEN_IMAP_PASSWORT", "")
        and getattr(settings, "WORK_ANFRAGEN_PRUEFER", "")
    )


def _basis() -> tuple[str, str]:
    lokal, _at, domain = str(settings.WORK_ANFRAGEN_ADRESSE).lower().partition("@")
    return lokal, domain


def neue_kennung() -> uuid.UUID:
    """Zufällige Kennung für die Adresse (UUID, 122 Bit Zufall)."""
    return uuid.uuid4()


def adresse(eingang: Any) -> str:
    """Adresse der Organisation zum Weiterleiten; die Kennung steht darin als 32 Hexziffern."""
    lokal, domain = _basis()
    return f"{lokal}+{uuid.UUID(str(eingang.kennung)).hex}@{domain}"


def kennung_aus(empfaenger: str) -> uuid.UUID | None:
    """
    Kennung aus einer Empfängeradresse, wenn sie zum Eingang gehört; sonst ``None``. Getrennt wird am letzten
    Pluszeichen: Die Adresse des Postfachs darf selbst eins enthalten (``anfragen+work@…``).
    """
    lokal, domain = _basis()
    name, _at, ziel = empfaenger.strip().lower().partition("@")
    basis, plus, kennung = name.rpartition("+")
    if ziel != domain or basis != lokal or not plus or not re.fullmatch(r"[0-9a-f]{32}", kennung):
        return None
    return uuid.UUID(hex=kennung)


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
    """
    Adresse des Absenders, nur bei genau einer fehlerfreien Kopfzeile ``From`` mit genau einer Adresse; sonst leer.
    Mehrdeutiges (zwei Kopfzeilen, mehrere Adressen, Gruppen, ``<a@b>@c``) lesen Mailserver womöglich anders als Work.
    """
    koepfe = nachricht.get_all("From") or []
    if len(koepfe) != 1:
        return ""
    kopf: Any = koepfe[0]
    try:
        adressen = list(kopf.addresses)
        gruppen = list(kopf.groups)
        fehler = list(kopf.defects)
    except AttributeError:  # nicht mit email.policy.default gelesen
        return ""
    if fehler or len(adressen) != 1 or len(gruppen) != 1 or gruppen[0].display_name is not None:
        return ""
    adresse = adressen[0]
    if not adresse.username or not adresse.domain or "@" in adresse.username or "@" in adresse.domain:
        return ""
    return f"{adresse.username}@{adresse.domain}".strip().lower()


def _teile_der_pruefung(wert: str) -> list[str]:
    """
    ``Authentication-Results`` (RFC 8601) in Kennung und Teilergebnisse zerlegen: Kommentare in Klammern fallen weg,
    ein Semikolon in Anführungszeichen trennt nicht. Leerraum einheitlich, alles klein.
    """
    teile: list[str] = []
    aktuell: list[str] = []
    tiefe, zitat, flucht = 0, False, False
    for zeichen in wert:
        if flucht:
            flucht = False
            if not tiefe:
                aktuell.append(zeichen)
        elif zeichen == "\\":
            flucht = True
        elif zitat:
            aktuell.append(zeichen)
            zitat = zeichen != '"'
        elif zeichen == "(":
            tiefe += 1
        elif zeichen == ")" and tiefe:
            tiefe -= 1
        elif tiefe:
            continue
        elif zeichen == '"':
            zitat = True
            aktuell.append(zeichen)
        elif zeichen == ";":
            teile.append("".join(aktuell))
            aktuell = []
        else:
            aktuell.append(zeichen)
    teile.append("".join(aktuell))
    return [" ".join(teil.split()).lower() for teil in teile]


def echt(nachricht: EmailMessage, absender: str) -> bool:
    """
    Hat der eigene Mailserver die Nachricht als echt bestätigt? Es zählt nur die oberste ``Authentication-Results`` mit
    der Kennung ``WORK_ANFRAGEN_PRUEFER``: Der eigene Server setzt sie zuletzt, also oben; weiter unten kann jeder
    Absender eine Kopfzeile dieses Namens mitschicken. Echt heißt: ``dmarc=pass`` mit ``header.from`` gleich der
    Absenderdomain, oder ``dkim=pass`` mit ``header.d`` der Absenderdomain bzw. einer ihrer übergeordneten Domains.
    """
    pruefer = str(getattr(settings, "WORK_ANFRAGEN_PRUEFER", "")).strip().lower()
    domain = absender.rpartition("@")[2]
    if not pruefer or not domain:
        return False
    for wert in nachricht.get_all("Authentication-Results") or []:
        kennung, *ergebnisse = _teile_der_pruefung(str(wert))
        if kennung.split(" ")[0] != pruefer:
            continue
        for ergebnis in ergebnisse:
            methode, *angaben = ergebnis.split(" ")
            eigenschaften = {
                name: inhalt.strip('"') for name, _gleich, inhalt in (angabe.partition("=") for angabe in angaben)
            }
            if methode == "dmarc=pass" and eigenschaften.get("header.from") == domain:
                return True
            d = eigenschaften.get("header.d", "")
            if methode == "dkim=pass" and "." in d and (domain == d or domain.endswith("." + d)):
                return True
        return False
    return False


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
        inhalt = unescape(_MARKE.sub(" ", _BLOCK_ENDE.sub("\n", inhalt[: MAX_TEXT * 10])))
    zeilen = (" ".join(zeile.split()) for zeile in inhalt.replace("\r\n", "\n").split("\n"))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(zeilen)).strip()[:MAX_TEXT]


def bereinigen(text: str) -> str:
    """
    Text, wie Work ihn speichert: ohne Kopfzeilen der Weiterleitung, ohne zitierte Zeilen, ohne Signaturen (ab „-- “
    bis zur nächsten weitergeleiteten Nachricht), mit Platzhaltern statt erkannter Kontaktdaten und Hausnummern.

    Ist die weitergeleitete Nachricht selbst zitiert (Apple Mail: jede Zeile mit „>“), gilt eine Zitatebene als ihr
    Inhalt; erst tiefer Zitiertes fällt weg.
    """
    from insight_ai.services.chat_filters import PII_PATTERNS
    from insight_core.services.ortsschutz import hausnummern_auslassen

    zeilen = []
    signatur = False
    #: False: zitierte Zeilen fallen weg; None: direkt nach einer Weiterleitung, noch offen; True: eine Ebene gilt
    zitiert: bool | None = False
    for zeile in text.split("\n"):
        if _WEITERLEITUNG.match(zeile):
            signatur, zitiert = False, None
            continue
        if zitiert is None and zeile.strip():
            zitiert = bool(_ZITAT.match(zeile))
        if _ZITAT.match(zeile):
            zeile = _ZITAT.sub("", zeile, count=1)
            if not zitiert or _ZITAT.match(zeile):
                continue
        if zeile.strip() in {"--", "-- "}:
            signatur = True
        if not signatur:
            zeilen.append(zeile)
    text = _KOPFZEILE.sub("", "\n".join(zeilen))
    for muster, _art in PII_PATTERNS:
        text = muster.sub(ERSATZ, text)
    text = hausnummern_auslassen(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _mitglied(organization: Any, absender: str) -> Any:
    """Aktive Mitgliedschaft (kein Gast) mit dieser Adresse, sonst ``None``."""
    from apps.accounts.models import User
    from apps.tenants.models import Membership

    if not absender:
        return None
    # Die Adresse des Kontos ist mit dem Personenschlüssel verschlüsselt (#1696): über ihren Blind-Index gesucht
    return (
        Membership.objects.filter(
            organization=organization, user__in=User.objects.mit_email(absender), is_active=True, is_guest=False
        )
        .select_related("user")
        .first()
    )


def _unter_grenze(schluessel: str, grenze: int, now: datetime) -> bool:
    """Tageszähler im Cache; unabhängig davon, ob Anfragen danach gelöscht werden."""
    voll = f"work-eingang:{schluessel}:{now:%Y%m%d}"
    cache.add(voll, 0, timeout=2 * 24 * 3600)
    try:
        return int(cache.incr(voll)) <= grenze
    except ValueError:  # Eintrag inzwischen verfallen
        cache.set(voll, 1, timeout=2 * 24 * 3600)
        return True


def verarbeiten(nachricht: EmailMessage, bericht: Bericht, *, now: datetime | None = None) -> None:
    """Eine Nachricht prüfen und als eingegangene Anfrage ablegen (oder verwerfen, mit Grund im Bericht)."""
    from .models import AnfrageEingang, EingegangeneAnfrage

    now = now or timezone.now()
    kennungen = [k for k in (kennung_aus(a) for a in _empfaenger(nachricht)) if k]
    eingang = AnfrageEingang.objects.select_related("organization").filter(kennung__in=kennungen).first()
    if eingang is None or not eingang.aktiv:
        bericht.ablehnen("unbekannte Adresse")
        return
    absender = _absender(nachricht)
    mitglied = _mitglied(eingang.organization, absender)
    if mitglied is None:
        bericht.ablehnen("kein Mitglied")
        return
    if not echt(nachricht, absender):
        bericht.ablehnen("nicht bestätigt")
        return
    if not _unter_grenze(f"org:{eingang.organization_id}", MAX_JE_TAG, now) or not _unter_grenze(
        f"person:{mitglied.pk}", MAX_JE_PERSON, now
    ):
        bericht.ablehnen("zu viele")
        return
    text = bereinigen(_text(nachricht))
    if not text:
        bericht.ablehnen("ohne Text")
        return
    betreff = bereinigen(_BETREFF_VORSATZ.sub("", " ".join(str(nachricht.get("Subject") or "").split()))[:MAX_BETREFF])
    # Ohne Message-ID: Absender, Betreff und ganzer Text. Dieselbe Nachricht noch einmal bleibt ein Duplikat, zwei
    # Anfragen mit gleichem Anfang nicht.
    kennung = str(nachricht.get("Message-ID") or "").strip() or f"{absender}|{betreff}|{text}"
    anfrage: Any = EingegangeneAnfrage(
        organization=eingang.organization,
        weitergeleitet_von=mitglied,
        nachricht=uuid.UUID(bytes=hashlib.sha256(kennung.encode("utf-8", "replace")).digest()[:16]),
    )
    anfrage.set_betreff_encrypted(betreff or "Ohne Betreff")
    anfrage.set_text_encrypted(text)
    try:
        with transaction.atomic():
            anfrage.save()
    except IntegrityError:
        bericht.ablehnen("schon vorhanden")
        return
    bericht.angenommen += 1
    _benachrichtigen(anfrage)


def _benachrichtigen(anfrage: Any) -> None:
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


def _frist(now: datetime | None = None) -> datetime:
    """Was vor diesem Zeitpunkt einging, ist abgelaufen."""
    return (now or timezone.now()) - timedelta(days=AUFBEWAHRUNG_TAGE)


def aufraeumen(now: datetime | None = None) -> int:
    """
    Eingegangene Anfragen nach ``AUFBEWAHRUNG_TAGE`` löschen; liefert ihre Zahl. Das geschieht beim nächsten Lauf von
    ``befehl:anfragen_abholen`` nach Ablauf der Frist; schon ab Ablauf zeigt und übernimmt die Seite sie nicht mehr.
    """
    from .models import EingegangeneAnfrage

    geloescht, _arten = EingegangeneAnfrage.objects.filter(eingegangen_am__lt=_frist(now)).delete()
    return geloescht


def _groesse(imap: Any, uid: bytes) -> int | None:
    """Größe der Nachricht laut Server; ``None``, wenn er keine nennt."""
    _status, teile = imap.uid("FETCH", uid, "(RFC822.SIZE)")
    for teil in teile or []:
        kopf = teil[0] if isinstance(teil, tuple) else teil
        treffer = re.search(rb"RFC822\.SIZE (\d+)", kopf or b"")
        if treffer:
            return int(treffer.group(1))
    return None


def _loeschen(imap: Any, uid: bytes) -> None:
    imap.uid("STORE", uid, "+FLAGS", "(\\Deleted)")
    imap.expunge()


def _noch_einmal(roh: bytes) -> bool:
    """Gescheiterte Nachricht später erneut versuchen? Nach ``MAX_VERSUCHE`` Versuchen nicht mehr."""
    schluessel = f"work-eingang:versuch:{hashlib.sha256(roh).hexdigest()}"
    cache.add(schluessel, 0, timeout=7 * 24 * 3600)
    try:
        return int(cache.incr(schluessel)) < MAX_VERSUCHE
    except ValueError:
        return True


def abholen(*, verbindung: Any = None) -> Bericht:
    """
    Neue Nachrichten aus dem Postfach holen, verarbeiten und dort löschen, jede für sich (ein Abbruch verliert nichts
    und wiederholt nichts Erledigtes). Zu große Nachrichten werden ungelesen gelöscht; scheitert die Verarbeitung,
    bleibt die Nachricht für den nächsten Lauf liegen, nach ``MAX_VERSUCHE`` Versuchen wird sie gelöscht.
    ``verbindung``: eine bestehende IMAP-Verbindung (Tests); sonst über TLS mit Prüfung des Zertifikats.
    """
    bericht = Bericht()
    if verbindung is None and not konfiguriert():
        return bericht
    # Kennungen bleiben Bytes wie in der Antwort des Servers; imaplib nimmt sie so an
    imap: Any = verbindung or imaplib.IMAP4_SSL(
        settings.WORK_ANFRAGEN_IMAP_HOST,
        settings.WORK_ANFRAGEN_IMAP_PORT,
        ssl_context=ssl.create_default_context(),
        timeout=60,
    )
    beginn = time.monotonic()
    try:
        if verbindung is None:
            imap.login(settings.WORK_ANFRAGEN_IMAP_BENUTZER, settings.WORK_ANFRAGEN_IMAP_PASSWORT)
        imap.select(settings.WORK_ANFRAGEN_IMAP_ORDNER)
        _status, daten = imap.uid("SEARCH", None, "UNDELETED")
        for uid in (daten[0] or b"").split()[:MAX_JE_ABRUF]:
            if time.monotonic() - beginn > ZEITBUDGET:
                break
            groesse = _groesse(imap, uid)
            if groesse is not None and groesse > MAX_GROESSE:
                bericht.ablehnen("zu groß")
                _loeschen(imap, uid)
                continue
            roh = None
            if groesse is not None:
                _status, teile = imap.uid("FETCH", uid, "(RFC822)")
                roh = next((teil[1] for teil in teile or [] if isinstance(teil, tuple) and len(teil) > 1), None)
            if not roh:
                # Ohne Größe oder Inhalt nichts löschen, was nie gelesen wurde: später erneut, höchstens dreimal
                if _noch_einmal(b"uid:" + uid):
                    bericht.ablehnen("später erneut")
                    continue
                bericht.ablehnen("unlesbar")
            else:
                try:
                    verarbeiten(email.message_from_bytes(roh, policy=email.policy.default), bericht)
                except Exception:
                    logger.exception("Eingang für Anfragen: Nachricht nicht verarbeitet")
                    if _noch_einmal(roh):
                        bericht.ablehnen("später erneut")
                        continue
                    bericht.ablehnen("unlesbar")
            # Bearbeitet ist bearbeitet: Im Postfach bleibt nichts liegen, auch keine abgelehnte Nachricht
            _loeschen(imap, uid)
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


def _eigene(membership: Any) -> Any:
    """Eigene weitergeleitete Anfragen der Person, die noch nicht abgelaufen sind."""
    from .models import EingegangeneAnfrage

    return EingegangeneAnfrage.objects.filter(
        organization=membership.organization, weitergeleitet_von=membership, eingegangen_am__gte=_frist()
    ).select_related("organization")


def _betreff(anfrage: Any) -> str:
    """Betreff für die Liste; ein nicht entschlüsselbarer verhindert die Seite nicht (verwerfen lässt er sich)."""
    from apps.common.encryption import DecryptionError

    try:
        return cast(str, anfrage.get_betreff_decrypted()) or "Ohne Betreff"
    except DecryptionError:
        logger.warning("Eingang für Anfragen: Betreff von %s nicht lesbar", anfrage.pk)
        return "Betreff nicht lesbar"


def offene(membership: Any) -> list[Eintrag]:
    """
    Weitergeleitete Anfragen der Person, neueste zuerst (nur Betreff und Zeitpunkt). Alle: Mehr als ``MAX_JE_PERSON``
    je Tag über ``AUFBEWAHRUNG_TAGE`` Tage kann es nicht geben, und jede muss sich verwerfen lassen.
    """
    return [
        Eintrag(id=str(a.pk), betreff=_betreff(a), eingegangen_am=a.eingegangen_am)
        for a in _eigene(membership)[: MAX_JE_PERSON * AUFBEWAHRUNG_TAGE]
    ]


def zum_uebernehmen(membership: Any, kennung: str) -> tuple[str, str] | None:
    """
    Text einer eigenen weitergeleiteten Anfrage für das Formular: (Kennung, Text). Fremde, unbekannte, abgelaufene
    und nicht entschlüsselbare: ``None``.
    """
    from apps.common.encryption import DecryptionError

    from .models import EingegangeneAnfrage

    try:
        anfrage = _eigene(membership).get(pk=kennung)
        return str(anfrage.pk), cast(Any, anfrage).get_text_decrypted() or ""
    except (EingegangeneAnfrage.DoesNotExist, ValueError, ValidationError):
        return None
    except DecryptionError:
        logger.warning("Eingang für Anfragen: Text von %s nicht lesbar", kennung)
        return None
