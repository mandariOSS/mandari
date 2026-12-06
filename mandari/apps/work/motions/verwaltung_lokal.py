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
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

from hub.abfragen import abfragen
from hub.commands import CommandError

TOKEN_STATUS: Final = "session.api_token.status"
#: Antworten, nach denen es die Verwaltung für die Verbindung nicht gibt: Token unbekannt, Session abgeschaltet
_NICHT_DA: Final = frozenset({404, 501})


@dataclass(frozen=True)
class Verwaltung:
    """Stand der Verwaltung einer Verbindung in dieser Installation, wie ihn Session meldet."""

    kennung: str
    name: str
    aktiv: bool
    token_gueltig: bool
    darf_einreichen: bool

    @property
    def mandant(self) -> str:
        """Mandant für Befehle und Abfragen an Session (``session:<uuid>``)."""
        return f"session:{self.kennung}"

    @property
    def verbunden(self) -> bool:
        """Verwaltung aktiv und Token gültig: Beide Seiten stehen zur Verbindung."""
        return self.aktiv and self.token_gueltig


def stand(connection: Any) -> Verwaltung | None:
    """Stand der Verwaltung einer Verbindung in dieser Installation (siehe Moduldokumentation)."""
    if connection is None or connection.is_remote or not connection.tenant_id or not connection.token_hash:
        return None
    try:
        daten = abfragen(TOKEN_STATUS, {"token_hash": connection.token_hash}, mandant=f"session:{connection.tenant_id}")
    except CommandError as fehler:
        if fehler.problem.status in _NICHT_DA:
            return None
        raise
    return Verwaltung(
        kennung=str(daten["tenant"]["id"]),
        name=str(daten["tenant"]["name"]),
        aktiv=bool(daten["tenant"]["active"]),
        token_gueltig=bool(daten["valid"]),
        darf_einreichen=bool(daten["can_submit"]),
    )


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
