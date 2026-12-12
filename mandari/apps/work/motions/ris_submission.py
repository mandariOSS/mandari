# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Antrag digital bei der Verwaltung einreichen (Work → Session, Issue #40).

Ablauf:
1. Die Verwaltung stellt im Session-RIS einen Einreichungs-Token aus
   (``SessionAPIToken`` mit ``can_submit_applications``).
2. Die Fraktion hinterlegt den Token in den Organisationseinstellungen
   (``AdministrationConnection``); dabei wird er geprüft und nur als Hash gespeichert.
3. Aus dem Dokument-Editor heraus wird der Antrag mit Vorschau eingereicht —
   Beschlussvorschlag und Begründung werden aus dem Dokument vorbelegt. Der Status
   wechselt über die definierten Übergänge auf „Eingereicht“, die einreichende Person
   erhält eine Eingangsbestätigung per E-Mail (Issue #316).
4. Was danach in Session passiert (Eingang, Vorlagennummer, Beratungsfolge, Beschluss),
   meldet ``administration_feedback`` zurück (Issue #316).

Zwei Befehle, je beim Eigentümer (Issue #1590): ``submission.submit`` legt den Antrag in Session an
(``send_submission``, ohne offene Transaktion), danach hält ``work.document.record_submission`` die Quittung in Work
fest (``apps/work/befehle/einreichung.py`` mit ``record_receipt``). Die Seite sendet den zweiten Befehl selbst
(``ausfuehren``); ``submit_motion`` führt beide nacheinander aus, etwa für die Demo-Daten.

Arbeitet die Verwaltung in einer anderen mandari-Installation (Issue #542, Betriebsart ``entfernt`` der Verbindung),
geht ``submission.submit`` mit dem ``HttpClient`` dorthin (``verwaltung_entfernt``); festgehalten wird mit
``via: entfernt`` (``record_remote_receipt``), den Rückmeldestand holt ein Zeitplan
(``administration_feedback.sync_remote``).

Gelesen wird bei einer Verwaltung in derselben Installation nur über die Abfragen von Session (``verwaltung_lokal``:
Stand des Tokens, Anhangsregel, eingereichter Antrag, Issue #1590); Work importiert dafür nichts aus Session.
"""

from __future__ import annotations

import hashlib
import html
import logging
import re
import uuid
from contextlib import ExitStack
from datetime import date, timedelta
from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.common.encryption import TenantEncryption

from . import verwaltung_lokal
from .models import StatusTransitionError

logger = logging.getLogger(__name__)

# Reihenfolge = Priorität beim Erkennen der Abschnitte im Dokument
SECTION_PATTERNS = [
    ("resolution_proposal", re.compile(r"^(beschluss(vorschlag|text|entwurf|empfehlung)?|antragstext|antrag)\b", re.I)),
    ("resolution_proposal", re.compile(r"(möge|moege|wird gebeten|beschließ|beschliess)", re.I)),
    ("justification", re.compile(r"^(begründung|begruendung|sachverhalt|erläuterung|erlaeuterung)\b", re.I)),
    ("financial_impact", re.compile(r"^(finanzielle auswirkungen|finanzierung|kosten|haushalt)", re.I)),
]
_BLOCK_RE = re.compile(r"<(h[1-6]|p|li|blockquote|td|th|div)\b[^>]*>(.*?)</\1>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")

APPLICATION_TYPE_HINTS = [
    ("inquiry", ("anfrage", "frage")),
    ("urgent", ("dringlich",)),
    ("amendment", ("änderung", "aenderung")),
    ("resolution", ("resolution",)),
    ("motion", ("antrag",)),
]

# Status, aus denen nicht (mehr) eingereicht wird
NOT_SUBMITTABLE_STATUSES = {"completed", "adopted", "rejected", "withdrawn", "archived", "deleted"}
#: Antragsarten des Formulars (Vertrag ``submission.submit``)
APPLICATION_TYPES = ("motion", "inquiry", "resolution", "urgent", "amendment", "other")


class SubmissionError(ValueError):
    """Fachlicher Fehler beim Einreichen (Text ist für Nutzer:innen gedacht)."""


# =============================================================================
# Inhalt aufbereiten
# =============================================================================


def _text(fragment: str) -> str:
    fragment = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.I)
    fragment = _TAG_RE.sub("", fragment)
    fragment = html.unescape(fragment)
    return re.sub(r"[ \t\xa0]+", " ", fragment).strip()


def extract_sections(content_html: str) -> dict:
    """
    Beschlussvorschlag, Begründung und finanzielle Auswirkungen aus dem
    Dokument-HTML herauslösen. Überschriften (h1–h6) oder kurze, fett gesetzte
    Absätze wie „Beschlussvorschlag:" oder „Begründung" trennen die Abschnitte.
    Ohne erkennbare Struktur landet der gesamte Text im Beschlussvorschlag.
    """
    sections = {"resolution_proposal": [], "justification": [], "financial_impact": [], "intro": []}
    current = "intro"
    found_heading = False
    blocks = list(_BLOCK_RE.finditer(content_html or ""))
    if not blocks:
        plain = _text(content_html or "")
        return {
            "resolution_proposal": plain,
            "justification": "",
            "financial_impact": "",
            "structured": False,
        }

    for match in blocks:
        tag = match.group(1).lower()
        inner = match.group(2)
        text = _text(inner)
        if not text:
            continue
        if tag == "div" and ("<p" in inner.lower() or "<h" in inner.lower()):
            continue  # Container, Inhalt kommt über die Kind-Elemente
        is_heading = tag.startswith("h") or (
            len(text) <= 60
            and re.fullmatch(r"\s*<(strong|b)>.*</(strong|b)>\s*:?\s*", inner.strip(), re.S | re.I) is not None
        )
        if is_heading or (len(text) <= 60 and text.endswith(":")):
            label = text.rstrip(":").strip()
            target = None
            for key, pattern in SECTION_PATTERNS:
                if pattern.search(label):
                    target = key
                    break
            if target:
                current = target
                found_heading = True
                continue
        sections[current].append(text)

    if not found_heading:
        return {
            "resolution_proposal": "\n\n".join(sections["intro"]),
            "justification": "",
            "financial_impact": "",
            "structured": False,
        }
    resolution = sections["resolution_proposal"]
    if not resolution:
        resolution = sections["intro"]
    return {
        "resolution_proposal": "\n\n".join(resolution),
        "justification": "\n\n".join(sections["justification"]),
        "financial_impact": "\n\n".join(sections["financial_impact"]),
        "structured": True,
    }


def guess_application_type(motion) -> str:
    """Antragsart aus dem Dokumenttyp ableiten (Standard: Antrag)."""
    doc_type = getattr(motion, "document_type", None)
    label = f"{getattr(doc_type, 'name', '')} {getattr(doc_type, 'slug', '')} {motion.title}".lower()
    for value, hints in APPLICATION_TYPE_HINTS:
        if any(hint in label for hint in hints):
            return value
    return "motion"


# =============================================================================
# Verbindung
# =============================================================================


def get_connection(organization: Any) -> Any:
    from .models import AdministrationConnection

    return (
        AdministrationConnection.objects.filter(organization=organization, is_active=True)
        .select_related("tenant")
        .first()
    )


def connection_state(connection) -> tuple[bool, str]:
    """(nutzbar?, Grund) — prüft Verbindung, Token und Verwaltung."""
    if connection is None:
        return False, "Es ist noch keine Verwaltung verbunden."
    if connection.is_remote:
        return _remote_state(connection)
    # Verwaltung in dieser Installation: Stand von Session über die Drehscheibe (Issue #1590)
    verwaltung = verwaltung_lokal.stand(connection)
    if verwaltung is None:
        return False, "Die Verwaltung ist in dieser Installation nicht mehr vorhanden."
    if not verwaltung.aktiv:
        return False, f"Die Verwaltung „{verwaltung.name}“ ist derzeit deaktiviert."
    if not verwaltung.token_vorhanden:
        return (
            False,
            "Der Einreichungs-Token wurde von der Verwaltung gelöscht oder erneuert. Bitte den neuen Token hinterlegen.",
        )
    if not verwaltung.token_gueltig:
        return False, "Der Einreichungs-Token ist abgelaufen oder wurde zurückgezogen."
    if not verwaltung.darf_einreichen:
        return False, "Der Einreichungs-Token erlaubt keine Antragseinreichung."
    return True, ""


def _remote_state(connection) -> tuple[bool, str]:
    """Zustand einer Verbindung zu einer anderen Installation: dauerhafte Störungen sperren das Einreichen."""
    from . import verwaltung_entfernt

    if verwaltung_entfernt.abgeschaltet():
        return False, verwaltung_entfernt.MELDUNGEN["demo"]
    if not connection.token_encrypted or not connection.remote_tenant:
        return False, "Für die Verwaltung ist kein Einreichungs-Token hinterlegt."
    if connection.remote_error in verwaltung_entfernt.DAUERHAFT:
        return False, verwaltung_entfernt.MELDUNGEN[connection.remote_error] + " Bitte einen neuen Token hinterlegen."
    return True, ""


def _token_hash(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode()).hexdigest()


def _token_in_use(organization, hashed: str) -> None:
    """Ein Token gehört genau einer Organisation: Die Verwaltung stellt je Fraktion einen eigenen aus."""
    from .models import AdministrationConnection

    if (
        AdministrationConnection.objects.filter(token_hash=hashed, is_active=True)
        .exclude(organization=organization)
        .exists()
    ):
        raise SubmissionError(
            "Dieser Token ist bereits mit einer anderen Organisation verbunden. Bitte bei der Verwaltung "
            "einen eigenen Token anfordern."
        )


def connect_remote(organization, raw_token: str, membership, address: str):
    """
    Verbindung zu einer Verwaltung in einer anderen mandari-Installation (Issue #542): Adresse und Token dort prüfen
    (``verwaltung_entfernt.pruefen``), Token verschlüsselt ablegen. Ersetzt eine bestehende Verbindung.
    """
    from . import verwaltung_entfernt
    from .models import AdministrationConnection

    raw_token = (raw_token or "").strip()
    try:
        gegenstelle = verwaltung_entfernt.pruefen(address, raw_token)
    except verwaltung_entfernt.VerwaltungError as fehler:
        raise SubmissionError(fehler.meldung) from None
    hashed = _token_hash(raw_token)
    _token_in_use(organization, hashed)
    now = timezone.now()
    # Vorher verschlüsseln: Verbindung, Angaben der Gegenstelle und Token entstehen in einem Schritt (Issue #1695)
    verschluesselung = TenantEncryption(organization)
    connection, _ = AdministrationConnection.objects.update_or_create(
        organization=organization,
        defaults={
            "mode": AdministrationConnection.ENTFERNT,
            "tenant": None,
            "token_hash": hashed,
            "token_prefix": raw_token[:8],
            "remote_url_encrypted": verschluesselung.encrypt(gegenstelle.adresse),
            "remote_tenant_encrypted": verschluesselung.encrypt(gegenstelle.mandant),
            "remote_tenant_name_encrypted": verschluesselung.encrypt(gegenstelle.name),
            "remote_feedback_url_encrypted": verschluesselung.encrypt(gegenstelle.rueckmeldung),
            "token_encrypted": verschluesselung.encrypt(raw_token),
            "remote_error": "",
            "remote_error_at": None,
            "remote_checked_at": now,
            "connected_by": membership,
            "connected_at": now,
            "is_active": True,
        },
    )
    return connection


def dieselbe_fassung(connection) -> Any:
    """
    Die Verbindung, nur solange sie dieselbe Fassung hat wie beim Aufruf: gleicher Token und gleicher Zeitpunkt des
    Verbindens (``connected_at`` ändert sich bei jedem Verbinden, auch mit demselben Token).
    """
    from .models import AdministrationConnection

    return AdministrationConnection.objects.filter(
        pk=connection.pk, token_hash=connection.token_hash, connected_at=connection.connected_at
    )


def record_remote_error(connection, code: str) -> None:
    """Störung der Verbindung zu einer anderen Installation festhalten (Betriebsdaten, erscheint in den Einstellungen)."""
    # Nur für dieselbe Fassung der Verbindung (``dieselbe_fassung``): Nach erneutem Verbinden, auch mit demselben Token,
    # gilt eine verspätete Antwort nicht mehr
    dieselbe_fassung(connection).update(remote_error=code, remote_error_at=timezone.now())
    connection.remote_error = code


#: So oft hält Work höchstens fest, dass die Gegenstelle erreichbar war (ohne Störung)
REACHABLE_EVERY = timedelta(hours=1)


def record_remote_reachable(connection) -> None:
    """Gegenstelle erreicht: Störung aufheben (Betriebsdaten); ohne Störung höchstens einmal je Stunde schreiben."""
    now = timezone.now()
    checked = connection.remote_checked_at
    dieselbe = dieselbe_fassung(connection)
    if not connection.remote_error and checked is not None and now - checked < REACHABLE_EVERY:
        # Kürzlich erreicht: nur eine inzwischen gespeicherte Störung (paralleler Aufruf) aufheben, sonst nichts schreiben
        dieselbe.exclude(remote_error="").update(remote_error="", remote_error_at=None)
        return
    dieselbe.update(remote_error="", remote_error_at=None, remote_checked_at=now)
    connection.remote_error, connection.remote_checked_at = "", now


def connect_with_token(organization, raw_token: str, membership):
    """
    Token prüfen und Verbindung anlegen bzw. auf die neue Verwaltung umstellen. Das Token prüft Session als Eigentümer
    (``session.api_token.lookup``, Issue #1590); Work speichert wie bisher nur Hash und Präfix.
    """
    from .models import AdministrationConnection

    raw_token = (raw_token or "").strip()
    if len(raw_token) != 64:
        raise SubmissionError("Der Token muss aus 64 Zeichen bestehen. Bitte den kompletten Token einfügen.")
    hashed = _token_hash(raw_token)
    verwaltung = verwaltung_lokal.token_suchen(hashed)
    if verwaltung is None:
        raise SubmissionError("Dieser Token ist nicht bekannt. Bitte bei der Verwaltung einen neuen Token anfordern.")
    if not verwaltung.token_gueltig:
        raise SubmissionError("Dieser Token ist abgelaufen oder wurde zurückgezogen.")
    if not verwaltung.darf_einreichen:
        raise SubmissionError("Dieser Token erlaubt keine Antragseinreichung.")
    if not verwaltung.aktiv:
        raise SubmissionError("Die zugehörige Verwaltung ist deaktiviert.")
    _token_in_use(organization, hashed)

    connection, _ = AdministrationConnection.objects.update_or_create(
        organization=organization,
        defaults={
            "mode": AdministrationConnection.LOKAL,
            "tenant_id": verwaltung.kennung,
            "token_hash": hashed,
            "token_prefix": verwaltung.token_prefix,
            "connected_by": membership,
            "connected_at": timezone.now(),
            "is_active": True,
            # Eine frühere Verbindung zu einer anderen Installation endet hier
            "remote_url_encrypted": None,
            "remote_tenant_encrypted": None,
            "remote_tenant_name_encrypted": None,
            "remote_feedback_url_encrypted": None,
            "token_encrypted": None,
            "remote_error": "",
            "remote_error_at": None,
            "remote_checked_at": None,
        },
    )
    return connection


# =============================================================================
# Einreichen
# =============================================================================


def can_submit(motion, membership) -> tuple[bool, str]:
    """Darf dieses Dokument jetzt eingereicht werden? (Session-Weg und E-Mail-Weg, Issue #580)"""
    # Spät importiert: email_submission importiert dieses Modul
    from .email_submission import submission_block_reason

    remote = _remote_submission(motion)
    if motion.session_application_id or (remote is not None and not vorgemerkt(remote)):
        return False, "Dieses Dokument wurde bereits eingereicht."
    gesperrt = _vormerkung_sperrt(motion, remote, membership) if remote is not None else ""
    if gesperrt:
        # Angenommen, aber nicht festgehalten: Wiederholen darf nur, wer eingereicht hat, über dieselbe Verbindung
        return False, gesperrt
    # Nichtöffentliche Unterlagen verlassen Work nicht (Issue #873)
    if motion.is_sworn_in_only():
        return False, "Dokumente aus „Nichtöffentliche Vorgänge“ werden nicht eingereicht."
    email_reason = submission_block_reason(motion)
    if email_reason:
        return False, email_reason
    if not motion.is_submittable:
        return False, "Dieser Dokumenttyp ist nicht zum Einreichen vorgesehen."
    if motion.status in NOT_SUBMITTABLE_STATUSES:
        return False, f"Im Status „{motion.get_status_display()}“ kann nicht eingereicht werden."
    if motion.status not in ("approved", "submitted") and not membership.has_permission("motions.approve"):
        return False, "Das Dokument muss zuerst freigegeben werden (Status „Freigegeben“)."
    return True, ""


def build_prefill(motion) -> dict:
    sections = extract_sections(motion.get_content_decrypted() or "")
    return {
        "title": motion.title,
        "application_type": guess_application_type(motion),
        "resolution_proposal": sections["resolution_proposal"],
        "justification": sections["justification"],
        "financial_impact": sections["financial_impact"],
        "structured": sections["structured"],
    }


def vorgemerkt(remote: Any) -> bool:
    """
    Von einer anderen Installation angenommen, in Work aber noch nicht festgehalten (``RemoteSubmission`` ohne Stand,
    siehe :func:`remember_remote_receipt`).
    """
    return remote.feedback_at is None


def gleiche_fassung(remote: Any, connection: Any) -> bool:
    """Ist ``connection`` die Fassung der Verbindung, über die der Antrag einging (Adresse und Zeitpunkt des Verbindens)?"""
    return (
        connection is not None
        and connection.is_remote
        and connection.remote_url == remote.remote_url
        and remote.verbunden_am is not None
        and connection.connected_at == remote.verbunden_am
    )


def _vormerkung_sperrt(motion: Any, remote: Any, membership: Any) -> str:
    """
    Grund, warum eine Vormerkung keine Wiederholung zulässt, sonst leer. Wiederholen (nur festhalten, siehe
    ``send_submission``) darf wie beim Festhalten nur die Person, die eingereicht hat (``eingereicht_von``), und nur
    über dieselbe Fassung der Verbindung wie beim Senden (``verbunden_am``). Eine geänderte Verbindung sperrt den
    erneuten Versand, damit kein zweiter Antrag entsteht.
    """
    if not gleiche_fassung(remote, get_connection(motion.organization)):
        return vormerkung_meldung(
            remote,
            "Damit kein zweiter Antrag entsteht, ist ein erneutes Einreichen gesperrt. Bitte "
            "klären Sie den Stand mit dieser Verwaltung.",
        )
    if remote.eingereicht_von_id != membership.pk:
        return vormerkung_meldung(remote, "Abschließen kann die Einreichung nur die Person, die sie eingereicht hat.")
    return ""


def vormerkung_meldung(remote: Any, folge: str) -> str:
    """Meldung zu einer Vormerkung (Verwaltung und Eingangsnummer) mit ``folge`` als zweitem Satz."""
    verwaltung = remote.tenant_name or "der bisher verbundenen Verwaltung"
    nummer = f" (Eingangsnummer {remote.reference})" if remote.reference else ""
    return f"Dieses Dokument ist bei {verwaltung}{nummer} eingegangen, aber in Work nicht abgeschlossen. {folge}"


def remote_submission_of(motion) -> Any:
    """Einreichung (auch Vormerkung) bei einer anderen Installation (Issue #542) oder ``None``."""
    return _remote_submission(motion)


def _remote_submission(motion) -> Any:
    """Einreichung bei einer anderen Installation (Issue #542) oder ``None``."""
    from .models import RemoteSubmission

    try:
        return motion.remote_submission
    except RemoteSubmission.DoesNotExist:
        return None


def attachment_preview(motion) -> tuple[list, list[tuple]]:
    """
    Anhänge für die Einreichung: (werden übermittelt, [(Anhang, Grund)] nicht angenommen) (#584). Die Regel kennt
    Session (``session.application.attachment_check``); ohne Session in dieser Installation prüft allein die
    Verwaltung beim Einreichen.
    """
    documents = list(motion.documents.all())
    reasons = verwaltung_lokal.anhangsgruende([(d.filename, int(d.file_size or 0)) for d in documents])
    accepted, rejected = [], []
    for document, reason in zip(documents, reasons or [None] * len(documents), strict=True):
        if reason is None:
            accepted.append(document)
        else:
            rejected.append((document, reason))
    return accepted, rejected


# =============================================================================
# Einreichen über den Befehl submission.submit (Issue #540)
# =============================================================================

#: Meldung, wenn die Ablage der Anhänge in Session scheitert (fester Text, keine Ausnahme-Details)
ATTACHMENTS_FAILED = (
    "Die Anhänge konnten nicht an die Verwaltung übergeben werden. Der Antrag wurde nicht eingereicht – "
    "bitte später erneut versuchen."
)
#: Meldungen zu Problemen des Befehls, die keinen Text der Verwaltung tragen
SUBMIT_FAILED = "Der Antrag konnte nicht eingereicht werden. Bitte später erneut versuchen."
KEY_REUSED = (
    "Für dieses Dokument liegt schon eine Einreichung mit anderen Angaben vor. Bitte die Seite neu laden und die "
    "Angaben prüfen."
)
#: Gründe der Verwaltung für nicht angenommene Anhänge (Codes aus der Quittung)
ATTACHMENT_REASONS = {
    "dateityp": "Dateityp wird von der Verwaltung nicht angenommen",
    "groesse": "zu groß",
    "virenpruefung": "Virenprüfung nicht bestanden oder nicht verfügbar",
}
#: Felder des Befehls → Bezeichnung im Formular
FIELD_LABELS = {
    "title": "Titel",
    "resolution_proposal": "Beschlussvorschlag",
    "justification": "Begründung",
    "financial_impact": "Finanzielle Auswirkungen",
    "urgency_reason": "Begründung der Dringlichkeit",
    "co_signers": "Mitunterzeichnende",
    "co_signers_text": "Mitunterzeichnende (höchstens 5000 Zeichen)",
    "target_organization": "Zielgremium",
    "deadline": "Gewünschter Beratungstermin",
    "application_type": "Antragsart",
    "submitter": "Name und E-Mail-Adresse der einreichenden Person",
    "attachments": "Anhänge",
}
_CHUNK = 1024 * 1024


def _client():
    """Client für Befehle an die Verwaltung; mandari Session läuft in derselben Installation."""
    from hub.commands import InProcessClient

    return InProcessClient()


def idempotency_key(motion) -> str:
    """
    Idempotenzschlüssel der Einreichung, abgeleitet aus dem eigenen Stand (kein eigenes Feld nötig).

    Dokument und Zeitpunkt seiner letzten Speicherung, so wie es zu Beginn der Anfrage geladen wurde: Scheitert
    nach der Quittung das Speichern in Work, bleibt das Dokument unverändert, die Wiederholung sendet denselben
    Schlüssel und erhält dieselbe Quittung statt eines zweiten Antrags. Ebenso ein zweiter Klick, der dasselbe
    Dokument geladen hat, während der erste noch Anlagen liest. Eine festgehaltene Einreichung speichert das
    Dokument; jede spätere Einreichung (etwa nachdem die Verwaltung den Antrag gelöscht oder eine Probe
    zurückgesetzt hat) trägt deshalb einen neuen Schlüssel.
    """
    stamp = int(motion.updated_at.timestamp() * 1_000_000) if motion.updated_at else 0
    return f"work.motion.{motion.pk}.{stamp}"


def _already_linked(motion) -> bool:
    """Ist das Dokument inzwischen verknüpft (etwa durch einen zweiten Klick, der früher fertig war)?"""
    from .models import Motion, RemoteSubmission

    # Auch eine Vormerkung zählt: Eine Wiederholung kommt nie hierher (``send_submission`` hält sie nur fest), eine
    # hier sichtbare stammt von einem gleichzeitigen Klick
    return (
        Motion.objects.filter(pk=motion.pk, session_application__isnull=False).exists()
        or RemoteSubmission.objects.filter(motion_id=motion.pk).exists()
    )


def _command_body(motion, membership, data: dict, attachments: list[dict], *, remote: bool = False) -> dict:
    """
    Inhalt des Befehls aus den geprüften Formularwerten; leere optionale Angaben bleiben weg. Eine andere Installation
    kennt die Organisation nicht (Issue #542): Dort gehört die Einreichung zum Token, ``submitting_organization`` fehlt.
    """
    user = membership.user
    body: dict = {
        "application_type": data.get("application_type") or "motion",
        "title": data.get("title") or "",
        "resolution_proposal": data.get("resolution_proposal") or "",
        "justification": data.get("justification") or "",
        "submitter": {"name": user.get_full_name() or user.email, "email": user.email},
        "is_urgent": bool(data.get("is_urgent")),
        # Die Verwaltung erzeugt aus den Angaben die Antragsfassung als PDF (#584)
        "application_pdf": True,
    }
    if not remote:
        body["submitting_organization"] = str(motion.organization_id)
    for name in ("financial_impact", "urgency_reason"):
        if data.get(name):
            body[name] = data[name]
    # Wie bisher als Text (eine Person je Zeile), unverändert gespeichert
    if (data.get("co_signers") or "").strip():
        body["co_signers_text"] = data["co_signers"]
    if data.get("deadline"):
        body["deadline"] = data["deadline"].isoformat()
    if data.get("target_organization_id"):
        body["target_organization"] = str(data["target_organization_id"])
    if attachments:
        body["attachments"] = attachments
    return body


def _sha256(handle) -> tuple[int, str]:
    """Größe und SHA-256 einer Datei; setzt sie danach an den Anfang zurück."""
    digest = hashlib.sha256()
    size = 0
    handle.seek(0)
    for chunk in iter(lambda: handle.read(_CHUNK), b""):
        digest.update(chunk)
        size += len(chunk)
    handle.seek(0)
    return size, digest.hexdigest()


def _open_attachments(motion, stack: ExitStack) -> tuple[list[dict], dict, list, list[str]]:
    """
    Anhänge für den Befehl: (Angaben im Inhalt, Dateien je SHA-256, mitgehende Dokumente, nicht Übernommenes).

    Was die Verwaltung nach Dateityp oder Größe nicht annimmt, steht vorher in der Vorschau und geht nicht mit (#584).
    """
    accepted, rejected = attachment_preview(motion)
    skipped = [f"{document.filename} ({reason})" for document, reason in rejected]
    items: list[dict] = []
    files: dict = {}
    documents: list = []
    for document in accepted:
        try:
            handle = stack.enter_context(document.file.open("rb"))
        except (FileNotFoundError, ValueError, OSError):
            skipped.append(f"{document.filename} (Datei nicht gefunden)")
            continue
        size, digest = _sha256(handle)
        items.append({"name": document.filename or "Anhang", "size": size, "sha256": digest})
        files.setdefault(digest, handle)
        documents.append(document)
    return items, files, documents, skipped


def problem_message(problem, *, remote: bool = False) -> str:
    """
    Meldung für Nutzer:innen zu einem Problem des Befehls (feste Texte, Felder mit ihrer Bezeichnung). Bei einer
    anderen Installation (``remote``) nie mit Texten der Gegenstelle (Issue #542).
    """
    if problem.kind == "validierung" and problem.errors:
        labels: list[str] = []
        for item in problem.errors:
            name = str(item.get("pointer", "")).strip("/").split("/")[0]
            label = FIELD_LABELS.get(name, "Angaben")
            if label not in labels:
                labels.append(label)
        return "Bitte prüfen: " + "; ".join(labels) + "."
    if problem.kind == "idempotenzschluessel-wiederverwendet":
        return KEY_REUSED
    if problem.kind == "anlagen-nicht-abgelegt":
        return ATTACHMENTS_FAILED
    if problem.kind in {"keine-berechtigung", "mandant-unbekannt"}:
        if remote:
            from .verwaltung_entfernt import MELDUNGEN

            return MELDUNGEN["anmeldung"] if problem.status == 401 else MELDUNGEN["kein_recht"]
        # Feste Texte des Handlers in mandari Session, ohne Inhalte
        return str(problem.detail)
    if remote and problem.status in (502, 503):
        from .verwaltung_entfernt import MELDUNGEN

        return MELDUNGEN["nicht_erreichbar"]
    return SUBMIT_FAILED


def form_from_post(post) -> tuple[dict, list[str]]:
    """Angaben des Formulars für den Session-Weg und die Fehler darin (feste Texte), wie bisher an der Seite."""
    form = {
        "title": (post.get("title") or "").strip(),
        "application_type": post.get("application_type") or "motion",
        "resolution_proposal": (post.get("resolution_proposal") or "").strip(),
        "justification": (post.get("justification") or "").strip(),
        "financial_impact": (post.get("financial_impact") or "").strip(),
        "co_signers": (post.get("co_signers") or "").strip(),
        "is_urgent": post.get("is_urgent") == "on",
        "urgency_reason": (post.get("urgency_reason") or "").strip(),
        "target_organization_id": post.get("target_organization") or "",
        "deadline": None,
        "deadline_raw": (post.get("deadline") or "").strip(),
    }
    errors = []
    if form["deadline_raw"]:
        try:
            form["deadline"] = date.fromisoformat(form["deadline_raw"])
        except ValueError:
            errors.append("Der gewünschte Beratungstermin ist kein gültiges Datum.")
    if form["application_type"] not in APPLICATION_TYPES:
        errors.append("Ungültige Antragsart.")
    if form["is_urgent"] and not form["urgency_reason"]:
        errors.append("Bitte die Dringlichkeit kurz begründen.")
    if not form["resolution_proposal"]:
        errors.append("Der Beschlussvorschlag darf nicht leer sein.")
    if not form["justification"]:
        errors.append("Die Begründung darf nicht leer sein.")
    if post.get("confirm") != "on":
        errors.append("Bitte bestätigen, dass der Antrag verbindlich eingereicht werden soll.")
    return form, errors


def submit_motion(motion, membership, data: dict, *, skipped: list[str] | None = None):
    """
    Antrag an die verbundene Verwaltung übergeben und das Dokument auf „Eingereicht“ setzen. ``data`` enthält
    die geprüften Formularwerte; liefert den Antrag in Session.

    Beide Befehle nacheinander (siehe Moduldokumentation): ``send_submission`` und ``record_in_work``, mit
    demselben aus dem Dokument abgeleiteten Schlüssel. Scheitert das Festhalten in Work, liefert die Wiederholung
    dieselbe Quittung von Session und hält sie dann fest.
    """
    key = idempotency_key(motion)
    # Der Weg steht vor dem Senden fest und gilt auch für das Festhalten (keine zweite Abfrage der Verbindung)
    connection = get_connection(motion.organization)
    receipt = send_submission(motion, membership, data, skipped=skipped, key=key, connection=connection)
    record_in_work(motion, membership, receipt.aggregate_id, key=key, via=via_for(connection))
    motion.refresh_from_db()
    return motion.session_application or _remote_submission(motion)


def record_in_work(motion: Any, membership: Any, submission_id: Any, *, via: str = "session", key: str) -> None:
    """
    Einreichung über den Befehl ``work.document.record_submission`` in Work festhalten (``via``: ``session`` oder
    ``email``). Ein abgelehnter Befehl ergibt ``SubmissionError`` mit der Meldung des Befehls.
    """
    from hub.commands import Command, CommandError, InProcessClient

    command = Command(
        name="work.document.record_submission",
        body={"document": str(motion.pk), "submission": str(submission_id), "via": via},
        idempotency_key=key,
        tenant_ref=f"org:{motion.organization_id}",
        actor_ref=f"user:{membership.user_id}",
    )
    try:
        InProcessClient().send(command)
    except CommandError as exc:
        raise SubmissionError(str(exc.problem.detail)) from None


#: Ohne Angabe liest ``send_submission`` die Verbindung selbst
_LESEN: Any = object()


def via_for(connection: Any) -> str:
    """Weg des Festhaltens (``work.document.record_submission``) zur Verbindung, mit der eingereicht wurde."""
    return "entfernt" if connection is not None and connection.is_remote else "session"


def send_submission(
    motion,
    membership,
    data: dict,
    *,
    skipped: list[str] | None = None,
    key: str | None = None,
    connection: Any = _LESEN,
):
    """
    Antrag an die verbundene Verwaltung übergeben (Befehl ``submission.submit``); liefert die Quittung von Session.
    ``data`` enthält die geprüften Formularwerte, ``key`` den Schlüssel (sonst aus dem Dokument abgeleitet).

    Der Antrag geht als Befehl ``submission.submit`` an mandari Session (Issue #540); geprüft wird dort. Die
    Quittung ist festgeschrieben, bevor Work seinen Stand speichert (Muster aus #539): Schlüssel aus dem
    Dokument ableiten, Befehl senden, Quittung speichern (``record_in_work``). Scheitert der letzte Schritt,
    liefert die Wiederholung mit demselben Schlüssel dieselbe Quittung. Der Aufruf steht deshalb nie in einer
    offenen Transaktion.

    Wird ``skipped`` übergeben, stehen danach die Anhänge darin, die nicht übernommen wurden (Name mit Grund) –
    etwa nach der Virenprüfung oder weil die Datei fehlt.
    """
    from hub.commands import Command, CommandError

    # ``connection``: die Verbindung, die der Aufrufer auch für das Festhalten nutzt, auch ``None`` (dann ohne zweites
    # Lesen „nicht verbunden“); ohne Angabe hier gelesen
    if connection is _LESEN:
        connection = get_connection(motion.organization)
    vormerkung = _remote_submission(motion) if connection is not None and connection.is_remote else None
    if vormerkung is not None and vorgemerkt(vormerkung):
        # Schon angenommen: nie ein zweites Mal senden. Nach einer Änderung am Dokument hätte die Wiederholung einen
        # neuen Schlüssel und ergäbe einen zweiten Antrag, mit dem alten Schlüssel einen Konflikt (anderer Inhalt); die
        # Wiederholung hält deshalb nur die Vormerkung fest. ``can_submit`` lässt das nur der einreichenden Person über
        # dieselbe Fassung der Verbindung; eine inzwischen gestörte Verbindung (``connection_state``) sperrt nicht, denn
        # es wird nichts gesendet.
        allowed, reason = can_submit(motion, membership)
        if not allowed:
            raise SubmissionError(reason)
        return _quittung_der_vormerkung(vormerkung)
    usable, reason = connection_state(connection)
    if not usable:
        raise SubmissionError(reason)
    allowed, reason = can_submit(motion, membership)
    if not allowed:
        raise SubmissionError(reason)

    # Vor dem Lesen der Anlagen: Der Schlüssel gehört zum Stand, den diese Anfrage geprüft hat.
    key = key or idempotency_key(motion)
    with ExitStack() as stack:
        items, files, documents, not_transferred = _open_attachments(motion, stack)
        # Große Anlagen brauchen Zeit; ist das Dokument inzwischen eingereicht, nicht noch einmal senden.
        if _already_linked(motion):
            raise SubmissionError("Dieses Dokument wurde bereits eingereicht.")
        remote = connection.is_remote
        command = Command(
            name="submission.submit",
            body=_command_body(motion, membership, data, items, remote=remote),
            idempotency_key=key,
            tenant_ref=connection.remote_tenant if remote else f"session:{connection.tenant_id}",
            actor_ref=f"user:{membership.user_id}",
            attachments=files,
        )
        try:
            receipt = _remote_client(connection).send(command) if remote else _client().send(command)
        except CommandError as exc:
            if remote:
                _remote_problem(connection, exc.problem)
            raise SubmissionError(problem_message(exc.problem, remote=remote)) from None
        if remote:
            record_remote_reachable(connection)
            remember_remote_receipt(motion, connection, receipt, membership)

    abgelehnt = receipt.data.get("attachments_rejected")
    for entry in abgelehnt if isinstance(abgelehnt, list) else ():
        if not isinstance(entry, dict):
            continue
        index = entry.get("index")
        name = documents[index].filename if isinstance(index, int) and 0 <= index < len(documents) else "Anhang"
        not_transferred.append(f"{name} ({ATTACHMENT_REASONS.get(entry.get('reason'), 'nicht angenommen')})")
    if not_transferred:
        logger.info("Einreichung %s: %s Anhänge nicht übernommen", receipt.aggregate_id, len(not_transferred))
        if skipped is not None:
            skipped.extend(not_transferred)
    return receipt


def _remote_client(connection) -> Any:
    """``HttpClient`` zur anderen Installation; eine gesperrte Adresse oder die Demo als ``SubmissionError``."""
    from . import verwaltung_entfernt

    try:
        return verwaltung_entfernt.client(connection)
    except verwaltung_entfernt.VerwaltungError as fehler:
        raise SubmissionError(fehler.meldung) from None


def remote_receipt_for(motion: Any, application_id: Any) -> Any:
    """Einreichung (auch Vormerkung) des Dokuments bei einer anderen Installation mit dieser Kennung, sonst ``None``."""
    import uuid

    from .models import RemoteSubmission

    try:
        kennung = uuid.UUID(str(application_id))
    except ValueError:
        return None
    return RemoteSubmission.objects.filter(motion_id=motion.pk, application_id=kennung).first()


def _quittung_der_vormerkung(remote: Any) -> Any:
    """Quittung von ``submission.submit`` aus einer Vormerkung (Kennung und Eingangsnummer wie beim Senden)."""
    from hub.commands import Receipt

    return Receipt(
        command="submission.submit",
        version=1,
        reference=remote.reference,
        received_at=remote.submitted_at or remote.created_at,
        content_hash="",
        aggregate_id=remote.application_id,
    )


def remember_remote_receipt(motion: Any, connection: Any, receipt: Any, membership: Any) -> None:
    """
    Angenommene Einreichung bei einer anderen Installation sofort am Dokument vormerken, bevor Work sie festhält:
    ``RemoteSubmission`` mit Adresse, Kennung, Eingangsnummer und Name der Verwaltung, noch ohne Stand, dazu wer
    eingereicht hat und die Fassung der Verbindung (``verbunden_am``). Die Gegenstelle kennt die Personen dieser
    Installation nicht; wie in derselben Installation hält nur diese Person fest (``work.document.record_submission``).
    Ändert sich die Verbindung bis zum Festhalten (409), bleibt am Dokument, wo der Antrag einging, und ``can_submit``
    sperrt einen erneuten Versand an eine andere Verwaltung. Das Festhalten (``record_remote_receipt``) vervollständigt
    die Vormerkung; was niemand festhält, schließt der Zeitplan nach ``VORMERKUNG_FRIST`` über dieselbe Fassung der
    Verbindung ab. Besteht schon eine (zweiter Klick), bleibt sie.
    """
    from django.db import IntegrityError

    from .models import RemoteSubmission

    if RemoteSubmission.objects.filter(motion_id=motion.pk).exists():
        return
    remote = RemoteSubmission(
        motion=motion,
        application_id=receipt.aggregate_id,
        submitted_at=timezone.now(),
        eingereicht_von=membership,
        verbunden_am=connection.connected_at,
    )
    remote.set_remote_url_encrypted(connection.remote_url)
    remote.set_reference_encrypted(str(receipt.reference or ""))
    remote.set_tenant_name_encrypted(connection.remote_tenant_name)
    try:
        with transaction.atomic():
            remote.save()
    except IntegrityError:
        # Eine gleichzeitige Wiederholung hat schon vorgemerkt (Dokument und Kennung sind eindeutig)
        return


def _remote_problem(connection, problem) -> None:
    """Anmeldung abgelehnt oder Token ohne Recht: Die Verbindung gilt als gestört (Einstellungen zeigen es)."""
    if problem.status == 401:
        record_remote_error(connection, "anmeldung")
    elif problem.status == 403:
        record_remote_error(connection, "kein_recht")
    elif problem.status in (502, 503):
        record_remote_error(connection, "nicht_erreichbar")


def submitted_application(organization: Any, application_id: Any, user_id: Any) -> tuple[Any, Any]:
    """
    Antrag in Session, den diese Person für die Organisation über deren Verbindung eingereicht hat, sonst ``None``
    (``session.application.submission``: Kennung, Eingangsnummer, Verwaltung). Nur solche Einreichungen hält
    ``work.document.record_submission`` an einem Dokument fest.
    """
    connection = get_connection(organization)
    if connection is None:
        return None, None
    if connection.is_remote or not connection.tenant_id:
        return None, connection
    return verwaltung_lokal.eingereicht(connection.tenant_id, organization.pk, application_id, user_id), connection


def application_for(receipt: Any, organization: Any, user: Any) -> dict[str, Any] | None:
    """
    Antrag in Session zu einer Quittung von ``submission.submit`` mit Eingangsnummer, Verwaltung und Zahl der Anhänge
    (für die Meldung nach dem Einreichen); ``None``, wenn Session ihn nicht (mehr) nennt.
    """
    connection = get_connection(organization)
    if connection is None or connection.is_remote or not connection.tenant_id:
        return None
    return verwaltung_lokal.eingereicht(
        connection.tenant_id, organization.pk, receipt.aggregate_id, user.pk, mit_anhaengen=True
    )


@transaction.atomic
def record_remote_receipt(motion, membership, connection, feedback: dict) -> bool:
    """
    Einreichung bei einer anderen Installation festhalten (Issue #542, ``via: entfernt``): ``feedback`` ist der eben
    mit dem Token der Verbindung abgerufene Rückmeldestand des Antrags; dass er abrufbar ist, belegt die Einreichung.
    ``False``, wenn das Dokument schon mit diesem Antrag verknüpft ist (eine Wiederholung).
    """
    from .administration_feedback import (
        apply_remote_feedback,
        feedback_from_dict,
        is_final,
        record_submission_key,
        remote_feedback_clean,
        send_receipt,
    )
    from .models import Motion, RemoteSubmission

    feedback = remote_feedback_clean(feedback)
    locked = Motion.objects.select_for_update().get(pk=motion.pk)
    application_id = str(feedback["id"])
    existing = RemoteSubmission.objects.filter(motion=locked).first()
    gleich = existing is not None and str(existing.application_id) == application_id
    if gleich and not vorgemerkt(existing):
        return False
    if (existing is not None and not gleich) or locked.session_application_id:
        raise SubmissionError("Dieses Dokument wurde bereits eingereicht.")
    if not gleich and RemoteSubmission.objects.filter(application_id=application_id).exists():
        raise SubmissionError("Dieser Antrag ist schon mit einem anderen Dokument verknüpft.")

    # Die Vormerkung vom Senden wird vervollständigt, sonst neu angelegt
    remote = (
        existing
        if gleich
        else RemoteSubmission(
            application_id=application_id, eingereicht_von=membership, verbunden_am=connection.connected_at
        )
    )
    remote.motion = locked
    remote.submitted_at = _datetime(feedback["submitted_at"]) or remote.submitted_at or timezone.now()
    remote.feedback_at = timezone.now()
    remote.abgeschlossen = is_final(feedback)
    remote.set_remote_url_encrypted(connection.remote_url)
    remote.set_reference_encrypted(feedback["reference"])
    remote.set_tenant_name_encrypted(feedback["tenant_name"] or connection.remote_tenant_name)
    remote.set_feedback(feedback)
    remote.save()
    _advance_submitted(locked)
    record_submission_key(locked, application_id)
    # Der erste Stand gilt schon (etwa „eingegangen“): Status und Ereignisse wie bei jedem späteren Abruf, ohne Mail an
    # die Person, die gerade eingereicht hat
    apply_remote_feedback(locked, feedback_from_dict(feedback))

    connection.last_used_at = timezone.now()
    connection.save(update_fields=["last_used_at"])

    if membership is not None:
        # Ohne Person (der Zeitplan schließt eine Vormerkung ab, die Person ist ausgeschieden) keine Bestätigung
        motion_id, membership_id = locked.pk, membership.pk
        transaction.on_commit(lambda: send_receipt(motion_id, membership_id), robust=True)
    return True


def _datetime(value: Any) -> Any:
    from django.utils.dateparse import parse_datetime

    if not isinstance(value, str):
        return None
    try:
        return parse_datetime(value)
    except ValueError:
        return None


def _advance_submitted(locked) -> None:
    """Status über die definierten Übergänge auf „Eingereicht“ (Issue #316); wer mit Freigaberecht einreicht, gibt frei."""
    from .administration_feedback import SUBMISSION_VIA

    locked.administration_status = "submitted"
    locked.save(update_fields=["administration_status", "updated_at"])
    if locked.status == "submitted":
        locked.submitted_at = timezone.now()
        locked.save(update_fields=["submitted_at", "updated_at"])
        return
    try:
        locked.advance_to("submitted", via=SUBMISSION_VIA)
    except StatusTransitionError as exc:
        # Rollt nur den Stand in Work zurück; die Verwaltung hat den Antrag (Quittung), eine Wiederholung mit
        # demselben Schlüssel verknüpft ihn ohne zweiten Eingang.
        raise SubmissionError(f"Im Status „{locked.get_status_display()}“ kann nicht eingereicht werden.") from exc


@transaction.atomic
def record_receipt(motion, membership, connection, application: dict[str, Any]) -> bool:
    """
    Quittung in Work festhalten (``application`` aus ``submitted_application``): Verknüpfung, Status über die
    Übergänge, erstes Rückmeldeereignis. ``False``, wenn das Dokument schon mit diesem Antrag verknüpft ist (eine
    Wiederholung). Befehl ``work.document.record_submission``.
    """
    from .administration_feedback import SUBMISSION_VIA, record_submission, send_receipt, stand_nachtragen_nach_commit
    from .models import Motion

    application_id = uuid.UUID(str(application["id"]))
    locked = Motion.objects.select_for_update().get(pk=motion.pk)
    if locked.session_application_id == application_id:
        return False  # Eine gleichzeitige Wiederholung hat die Quittung schon festgehalten
    if locked.session_application_id or _remote_submission(locked) is not None:
        raise SubmissionError("Dieses Dokument wurde bereits eingereicht.")
    if Motion.objects.filter(session_application_id=application_id).exists():
        raise SubmissionError("Dieser Antrag ist schon mit einem anderen Dokument verknüpft.")

    locked.session_application_id = application_id
    locked.administration_status = "submitted"
    locked.save(update_fields=["session_application", "administration_status", "updated_at"])
    # Status über die definierten Übergänge (Issue #316): Wer mit Freigaberecht einreicht, gibt damit frei
    if locked.status == "submitted":
        locked.submitted_at = timezone.now()
        locked.save(update_fields=["submitted_at", "updated_at"])
    else:
        try:
            locked.advance_to("submitted", via=SUBMISSION_VIA)
        except StatusTransitionError as exc:
            # Rollt nur den Stand in Work zurück; die Verwaltung hat den Antrag (Quittung), eine Wiederholung mit
            # demselben Schlüssel verknüpft ihn ohne zweiten Eingang.
            raise SubmissionError(f"Im Status „{locked.get_status_display()}“ kann nicht eingereicht werden.") from exc
    record_submission(locked, application_id)

    connection.last_used_at = timezone.now()
    connection.save(update_fields=["last_used_at"])

    motion_id, membership_id = locked.pk, membership.pk
    transaction.on_commit(lambda: send_receipt(motion_id, membership_id), robust=True)
    # Erster Stand für einen später ausgeschalteten Sitzungsdienst (Issue #1590); die Verwaltung meldet erst Änderungen
    stand_nachtragen_nach_commit(motion_id)
    return True
