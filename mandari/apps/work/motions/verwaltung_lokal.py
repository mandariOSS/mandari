# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Verwaltung in derselben Installation (Issue #1590): Work fragt mandari Session über die Drehscheibe.

Gegenstück zu ``verwaltung_entfernt`` (Verwaltung in einer anderen Installation, über HTTP). Von der Verwaltung kennt
Work nur, was seine Verbindung speichert (``AdministrationConnection`` in der Betriebsart ``lokal``: Kennung des
Mandanten und Hash des Einreichungs-Tokens). Alles Weitere beantwortet Session als Eigentümer über Abfragen
(``hub.abfragen``, Handler in ``apps/session/abfragen.py``); geschrieben wird über die Befehle von Session. Work
importiert dafür weder Modelle noch Dienste von Session.

- ``stand``: Stand der Verwaltung einer Verbindung (Name, aktiv, Token gültig und mit Recht zum Einreichen) über
  ``session.api_token.status``. ``None``, wenn das Token dort nicht (mehr) existiert oder Session in dieser Installation
  abgeschaltet ist.
- ``verbundene_verwaltung``: die Verwaltung, mit der eine Organisation aktiv und mit gültigem Token verbunden ist; die
  Voraussetzung für die Ladungen im Portal (Issue #225).
- ``sitzungsdienst_an``: Beantwortet diese Installation den Rückmeldestand? Nein, wenn Session hier ausgeschaltet ist
  (``MODUL_SESSION=aus``); dann zeigt Work den zuletzt bekannten Stand (``administration_feedback``).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Final

from hub.abfragen import Datei, abfragen, angemeldet
from hub.commands import CommandError

TOKEN_STATUS: Final = "session.api_token.status"
TOKEN_LOOKUP: Final = "session.api_token.lookup"
APPLICATION_FEEDBACK: Final = "session.application.feedback"
ANSWER_DOCUMENT: Final = "session.application.answer_document"
PAPER_REFERENCES: Final = "session.application.paper_references"
SUBMITTED: Final = "session.application.submission"
SUBMITTED_LIST: Final = "session.application.submitted_list"
TARGET_ORGANIZATIONS: Final = "session.application.target_organizations"
ATTACHMENT_CHECK: Final = "session.application.attachment_check"
#: Antworten, nach denen es die Verwaltung oder den Antrag für diese Anfrage nicht gibt: unbekannt, fremd,
#: Session in dieser Installation abgeschaltet
_NICHT_DA: Final = frozenset({403, 404, 501})
#: Inhalt nicht mehr gespeichert
_WEG: Final = 410
#: So viele Kennungen je Abfrage höchstens (``session.application.paper_references``, ``.attachment_check``)
MAX_JE_ABFRAGE: Final = 200

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Verwaltung:
    """Stand der Verwaltung einer Verbindung in dieser Installation, wie ihn Session meldet."""

    kennung: str
    name: str
    aktiv: bool
    token_vorhanden: bool
    token_gueltig: bool
    darf_einreichen: bool
    token_prefix: str = ""

    @property
    def mandant(self) -> str:
        """Mandant für Befehle und Abfragen an Session (``session:<uuid>``)."""
        return f"session:{self.kennung}"

    @property
    def verbunden(self) -> bool:
        """Verwaltung aktiv und Token gültig: Beide Seiten stehen zur Verbindung."""
        return self.aktiv and self.token_gueltig


@dataclass(frozen=True)
class Gremium:
    """Gremium der Verwaltung, an das sich ein Antrag richten kann (Auswahl beim Einreichen)."""

    id: str
    name: str


def stand(connection: Any) -> Verwaltung | None:
    """Stand der Verwaltung einer Verbindung in dieser Installation (siehe Moduldokumentation)."""
    if connection is None or connection.is_remote or not connection.tenant_id or not connection.token_hash:
        return None
    daten = _oder_none(TOKEN_STATUS, {"token_hash": connection.token_hash}, mandant=f"session:{connection.tenant_id}")
    return _verwaltung(daten) if daten is not None else None


def token_suchen(token_hash: str) -> Verwaltung | None:
    """Verwaltung und Stand des Einreichungs-Tokens zu einem Hash, zum Verbinden; unbekannt: ``None``."""
    daten = _oder_none(TOKEN_LOOKUP, {"token_hash": token_hash})
    return _verwaltung(daten) if daten is not None else None


def verbundene_verwaltung(organization: Any) -> Verwaltung | None:
    """
    Verwaltung, mit der die Organisation in dieser Installation aktiv verbunden ist: Verbindung aktiv, Verwaltung aktiv,
    Token gültig (beide Seiten haben der Verbindung zugestimmt, die Verwaltung kann sie jederzeit beenden). Sonst
    ``None``; Verbindungen zu einer anderen Installation zählen hier nicht.
    """
    from .models import AdministrationConnection

    connection = AdministrationConnection.objects.filter(
        organization=organization, is_active=True, mode=AdministrationConnection.LOKAL
    ).first()
    verwaltung = stand(connection)
    return verwaltung if verwaltung is not None and verwaltung.verbunden else None


# =============================================================================
# Einreichung und Rückmeldung (Issues #316, #540, #584)
# =============================================================================


def sitzungsdienst_an() -> bool:
    """
    Beantwortet diese Installation den Rückmeldestand eingereichter Anträge (``session.application.feedback``)? Nein,
    wenn der Sitzungsdienst hier ausgeschaltet ist (``MODUL_SESSION=aus``, Issue #1594): Dann meldet Session ihre
    Abfragen nicht an.
    """
    return angemeldet(APPLICATION_FEEDBACK)


def rueckmeldestand(
    application_id: Any, organization_id: Any, *, protokollieren: bool = False
) -> dict[str, Any] | None:
    """
    Rückmeldestand eines Antrags der Organisation in der Form der Session-API v1, sonst ``None``. Mit
    ``protokollieren`` wird ein Antrag einer anderen Organisation als verworfene Rückmeldung protokolliert.
    """
    try:
        daten = abfragen(
            APPLICATION_FEEDBACK, {"application": str(application_id), "organization": str(organization_id)}
        )
    except CommandError as fehler:
        if fehler.problem.status == 404 and protokollieren:
            # Das Dokument verweist per Fremdschlüssel auf den Antrag, es gibt ihn also: 404 heißt hier, die
            # Verknüpfung passt nicht mehr zur einreichenden Organisation. Nichts preisgeben.
            logger.warning(
                "Rückmeldung verworfen: Antrag %s gehört nicht zur Organisation des Dokuments", application_id
            )
        if fehler.problem.status in _NICHT_DA:
            return None
        raise
    return dict(daten["feedback"])


def antwortdokument(application_id: Any, organization_id: Any) -> Datei | None:
    """Dokument der Antwort auf einen Antrag der Organisation (Issue #1769); ``None``, wenn es keines gibt."""
    try:
        datei = abfragen(ANSWER_DOCUMENT, {"application": str(application_id), "organization": str(organization_id)})
    except CommandError as fehler:
        if fehler.problem.status in _NICHT_DA or fehler.problem.status == _WEG:
            return None
        raise
    if not isinstance(datei, Datei):
        raise TypeError(f"{ANSWER_DOCUMENT} liefert keine Datei")
    return datei


def drucksachennummern(organization_id: Any, application_ids: list[Any]) -> dict[str, str]:
    """Veröffentlichte Drucksachennummer je Antrag (Kennung als Text); ohne Vorlage fehlt der Antrag."""
    nummern: dict[str, str] = {}
    kennungen = sorted({str(kennung) for kennung in application_ids})
    for start in range(0, len(kennungen), MAX_JE_ABFRAGE):
        daten = _oder_none(
            PAPER_REFERENCES,
            {"organization": str(organization_id), "applications": kennungen[start : start + MAX_JE_ABFRAGE]},
        )
        nummern.update({str(k): str(v) for k, v in (daten or {}).get("references", {}).items()})
    return nummern


def eingereicht(
    verwaltung_kennung: Any, organization_id: Any, application_id: Any, user_id: Any, *, mit_anhaengen: bool = False
) -> dict[str, Any] | None:
    """
    Antrag, den diese Person für die Organisation bei der Verwaltung eingereicht hat (Eingangsnummer, Name der
    Verwaltung, auf Wunsch Zahl der Anhänge), sonst ``None``.
    """
    antrag: dict[str, Any] | None = _oder_none(
        SUBMITTED,
        {"application": str(application_id), "organization": str(organization_id), "with_attachments": mit_anhaengen},
        mandant=f"session:{verwaltung_kennung}",
        akteur=f"user:{user_id}",
    )
    return antrag


def einreichungen(organization_id: Any) -> list[dict[str, Any]]:
    """Die letzten 20 Einreichungen der Organisation bei Verwaltungen dieser Installation, neueste zuerst."""
    daten = _oder_none(SUBMITTED_LIST, {"organization": str(organization_id)})
    return list(daten["applications"]) if daten is not None else []


def zielgremien(verwaltung_kennung: Any) -> list[Gremium]:
    """Gremien der Verwaltung, an die sich ein Antrag richten kann, alphabetisch."""
    daten = _oder_none(TARGET_ORGANIZATIONS, mandant=f"session:{verwaltung_kennung}")
    return [Gremium(id=str(o["id"]), name=str(o["name"])) for o in daten["organizations"]] if daten else []


def anhangsgruende(dateien: list[tuple[str, int]]) -> list[str | None] | None:
    """
    Je Datei (Name, Größe in Bytes) der Grund, aus dem die Verwaltung sie nicht als Anhang annimmt, oder ``None``.
    Ohne Session in dieser Installation ``None``: Dann prüft allein die Verwaltung beim Einreichen.
    """
    gruende: list[str | None] = []
    for start in range(0, len(dateien), MAX_JE_ABFRAGE):
        teil = [{"name": name, "size": size} for name, size in dateien[start : start + MAX_JE_ABFRAGE]]
        daten = _oder_none(ATTACHMENT_CHECK, {"files": teil})
        if daten is None:
            return None
        gruende.extend(None if grund is None else str(grund) for grund in daten["reasons"])
    return gruende


def _oder_none(name: str, parameter: dict[str, Any] | None = None, **kwargs: Any) -> Any:
    """Ergebnis einer Abfrage an Session; unbekannt, fremd oder Session abgeschaltet (``_NICHT_DA``): ``None``."""
    try:
        return abfragen(name, parameter, **kwargs)
    except CommandError as fehler:
        if fehler.problem.status in _NICHT_DA:
            return None
        raise


def _verwaltung(daten: dict[str, Any]) -> Verwaltung:
    tenant, token = daten["tenant"], daten["token"]
    return Verwaltung(
        kennung=str(tenant["id"]),
        name=str(tenant["name"]),
        aktiv=bool(tenant["active"]),
        token_vorhanden=token is not None,
        token_gueltig=token is not None and bool(token["valid"]),
        darf_einreichen=token is not None and bool(token["can_submit"]),
        token_prefix=str(token["prefix"]) if token is not None else "",
    )
