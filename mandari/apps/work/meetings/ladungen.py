# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ladungen der Verwaltung im Work-Portal über die Abfragen von Session (Issues #225, #1590).

Work liest Ladungen, Versände und Tagesordnung nur über die Abfragen, die Session als Eigentümer beantwortet
(``apps/session/abfragen.py``), und meldet über die Befehle von Session zurück (``attendance.respond``,
``invitation.acknowledge``). Die Person im Sitzungsdienst ermittelt Session selbst aus dem Konto des Auslösers, mit
denselben Bedingungen wie für die Befehle (bestätigte, eindeutige E-Mail-Adresse, aktive Verbindung mit gültigem
Token). Die Ergebnisse sind JSON-Werte; die Klassen hier machen daraus die Objekte, die beide Vorlagen der Seite lesen
(``work/meetings/session_invitations.html`` und ``work/meetings/neu/ladungen.html``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from django.utils.dateparse import parse_datetime

from apps.work.motions.verwaltung_lokal import Verwaltung
from hub.abfragen import Datei, abfragen

PORTAL_LIST: Final = "session.invitation.portal_list"
PORTAL_RECIPIENT: Final = "session.invitation.portal_recipient"
PORTAL_AGENDA: Final = "session.invitation.portal_agenda"
PERSON_NAMES: Final = "session.person.names"

#: Befehle von Session, angesprochen über ihren Namen (Work kennt die Fachmodule nicht, nur ihre Verträge)
RESPOND: Final = "attendance.respond"
ACKNOWLEDGE: Final = "invitation.acknowledge"
PORTAL: Final = "portal"
#: Längster Grund einer Absage (Vertrag ``attendance.respond``, ``reason.maxLength``)
MAX_REASON_LENGTH: Final = 2000
#: Hinweis, wenn die Vertretungsanfrage abbrach (Quittung ``vertretungsanfrage_abgebrochen``)
SUBSTITUTION_FAILED: Final = "Die Stellvertretung konnte nicht angefragt werden. Bitte die Absage erneut speichern."


# =============================================================================
# Anzeige: dieselben Namen, die die Vorlagen lesen
# =============================================================================


@dataclass(frozen=True)
class Gremium:
    name: str


@dataclass(frozen=True)
class Sitzung:
    pk: str
    name: str
    organization: Gremium
    start: datetime | None
    cancelled: bool
    location: str
    room: str


@dataclass(frozen=True)
class Versandart:
    """Art und Zeitpunkt eines Versands (Ladung, Nachladung)."""

    dispatch_type: str
    label: str
    sent_at: datetime | None

    def get_dispatch_type_display(self) -> str:
        return self.label


@dataclass(frozen=True)
class Versand:
    """Ein Versand an die Person mit Empfangsstand; ``id`` ist der Ladungsempfänger in Session."""

    id: str
    dispatch: Versandart
    acknowledged_at: datetime | None
    bestaetigbar: bool


@dataclass(frozen=True)
class Rueckmeldung:
    status: str
    substitute_requested: bool
    responded_at: datetime | None


@dataclass(frozen=True)
class Vertretung:
    display_name: str


@dataclass(frozen=True)
class Ladung:
    """Eine Sitzung mit allen Versänden an die Person und ihrer Rückmeldung."""

    meeting: Sitzung
    rows: tuple[Versand, ...]
    attendance: Rueckmeldung | None
    substitute_for: Vertretung | None
    can_respond: bool

    @property
    def latest(self) -> Versand:
        return self.rows[-1]

    @property
    def open_rows(self) -> list[Versand]:
        """Zugestellte Versände, deren Empfang noch nicht bestätigt ist."""
        return [row for row in self.rows if row.bestaetigbar]


@dataclass(frozen=True)
class Person:
    """Person im Sitzungsdienst, der das Konto zugeordnet ist."""

    pk: str
    name: str


@dataclass(frozen=True)
class EigenerVersand:
    """Ein Versand an die Person, wie ihn die Rückmeldebefehle brauchen."""

    recipient: str
    meeting: str
    person: str
    offen: bool


@dataclass(frozen=True)
class Formular:
    """Eingaben des Rückmeldeformulars: action (acknowledge/confirm/decline), reason, substitute."""

    action: str
    reason: str = ""
    substitute_requested: bool = False

    @property
    def zusage(self) -> bool | None:
        """``True`` bei Zusage, ``False`` bei Absage, sonst ``None``."""
        return {"confirm": True, "decline": False}.get(self.action)


# =============================================================================
# Abfragen an Session
# =============================================================================


def portal(verwaltung: Verwaltung, user: Any) -> tuple[Person | None, list[Ladung]]:
    """Person des Kontos im Sitzungsdienst und ihre anstehenden Ladungen (ohne Zuordnung: ``None`` und keine)."""
    daten = abfragen(PORTAL_LIST, mandant=verwaltung.mandant, akteur=_akteur(user))
    person = daten["person"]
    if person is None:
        return None, []
    return Person(pk=str(person["id"]), name=str(person["name"])), [_ladung(e) for e in daten["invitations"]]


def eigener_versand(verwaltung: Verwaltung, user: Any, recipient_id: Any) -> EigenerVersand:
    """Versand an die Person des Kontos; ``CommandError`` 403 ohne Zuordnung, 404 für fremde und unbekannte."""
    daten = abfragen(
        PORTAL_RECIPIENT, {"recipient": str(recipient_id)}, mandant=verwaltung.mandant, akteur=_akteur(user)
    )
    return EigenerVersand(
        recipient=str(daten["recipient"]),
        meeting=str(daten["meeting"]),
        person=str(daten["person"]),
        offen=bool(daten["open_for_responses"]),
    )


def tagesordnung(verwaltung: Verwaltung, user: Any, recipient_id: Any) -> Datei:
    """Tagesordnung eines Versands als PDF in der Fassung, die der Person heute zusteht (Fehler wie oben)."""
    datei = abfragen(PORTAL_AGENDA, {"recipient": str(recipient_id)}, mandant=verwaltung.mandant, akteur=_akteur(user))
    if not isinstance(datei, Datei):
        raise TypeError(f"{PORTAL_AGENDA} liefert keine Datei")
    return datei


def namen(verwaltung: Verwaltung, user: Any, ids: Any) -> list[str]:
    """Namen der Personen in der Reihenfolge der Kennungen (etwa der benachrichtigten Stellvertretungen)."""
    kennungen = [str(kennung) for kennung in ids] if isinstance(ids, list) else []
    if not kennungen:
        return []
    daten = abfragen(PERSON_NAMES, {"ids": kennungen}, mandant=verwaltung.mandant, akteur=_akteur(user))
    return [str(name) for name in daten["names"]]


# =============================================================================
# Rückmeldung: Formular und Inhalt der Befehle
# =============================================================================


def formular(data: Mapping[str, Any]) -> Formular:
    """Formulardaten lesen; der Grund ist auf die Länge des Vertrags gekürzt."""
    return Formular(
        action=str(data.get("action", "") or ""),
        reason=str(data.get("reason", "") or "")[:MAX_REASON_LENGTH],
        substitute_requested=bool(data.get("substitute")),
    )


def rueckmeldung(versand: EigenerVersand, form: Formular) -> dict[str, Any]:
    """
    Rückmeldeformular als Inhalt von ``attendance.respond`` (Issue #541). Grund und Vertretungswunsch gehören nur zu
    einer Absage; bei einer Zusage bleiben sie weg, wie die Rückmeldung sie ohnehin verwirft.
    """
    body: dict[str, Any] = {
        "meeting": versand.meeting,
        "person": versand.person,
        "response": "confirmed" if form.zusage else "declined",
        "source": PORTAL,
    }
    if form.zusage is False:
        body["substitute_requested"] = form.substitute_requested
        if form.reason.strip():
            body["reason"] = form.reason.strip()
    return body


def empfang(versand: EigenerVersand) -> dict[str, Any]:
    """Inhalt von ``invitation.acknowledge`` für den Versand."""
    return {"recipient": versand.recipient, "meeting": versand.meeting, "source": PORTAL}


# =============================================================================
# Hilfen
# =============================================================================


def _akteur(user: Any) -> str | None:
    return f"user:{user.pk}" if getattr(user, "is_authenticated", False) else None


def _ladung(daten: Mapping[str, Any]) -> Ladung:
    meeting = daten["meeting"]
    attendance = daten["attendance"]
    return Ladung(
        meeting=Sitzung(
            pk=str(meeting["id"]),
            name=str(meeting["name"]),
            organization=Gremium(name=str(meeting["organization"])),
            start=_zeit(meeting["start"]),
            cancelled=bool(meeting["cancelled"]),
            location=str(meeting["location"]),
            room=str(meeting["room"]),
        ),
        rows=tuple(
            Versand(
                id=str(row["recipient"]),
                dispatch=Versandart(
                    dispatch_type=str(row["type"]), label=str(row["type_label"]), sent_at=_zeit(row["sent_at"])
                ),
                acknowledged_at=_zeit(row["acknowledged_at"]),
                bestaetigbar=bool(row["acknowledgeable"]),
            )
            for row in daten["dispatches"]
        ),
        attendance=(
            Rueckmeldung(
                status=str(attendance["status"]),
                substitute_requested=bool(attendance["substitute_requested"]),
                responded_at=_zeit(attendance["responded_at"]),
            )
            if attendance is not None
            else None
        ),
        substitute_for=(
            Vertretung(display_name=str(daten["substitute_for"])) if daten["substitute_for"] is not None else None
        ),
        can_respond=bool(daten["open_for_responses"]),
    )


def _zeit(wert: Any) -> datetime | None:
    return parse_datetime(wert) if isinstance(wert, str) else None
