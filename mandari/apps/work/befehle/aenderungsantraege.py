# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Änderungsanträge als Befehle (Issue #1590): Profil › Anträge.

Mitglieder beantragen andere Rollen, Gremien oder einzelne Rechte; wer Mitglieder bearbeiten oder Rollen verwalten
darf (Administratoren immer), entscheidet:

- ``work.change_request.submit``: Antrag mit Begründung einreichen; die Administration wird benachrichtigt.
- ``work.change_request.withdraw``: eigenen offenen Antrag zurückziehen.
- ``work.change_request.approve``: Antrag genehmigen und die Änderung anwenden. Ohne Administrator-Rolle nur, wenn
  das keine Rechte über die eigenen hinaus vergibt (wie im Mitglieder-Detail); sonst 422 mit dem Satz der Seite.
- ``work.change_request.reject``: Antrag ablehnen, auf Wunsch mit Kommentar.

Recht wie auf der Seite: „Start ansehen“; das Recht zu entscheiden und alle weiteren Regeln prüft der Dienst
(``apps/work/organization/services.py``), seine Hindernisse kommen mit demselben Satz zurück. Offene Anträge anderer
Organisationen oder entschiedene sind 404. Das Änderungsprotokoll nennt Art und Ausgang, nie die Begründung.
"""

from __future__ import annotations

from typing import Any, Final

from hub.commands import HandlerResult

from ..organization import selectors, services
from ..organization.models import MemberChangeRequest
from . import Kontext, befehl
from ._dienste import dienstfehler, nicht_gefunden, text, verweigert

EINREICHEN: Final = "work.change_request.submit"
ZURUECKZIEHEN: Final = "work.change_request.withdraw"
GENEHMIGEN: Final = "work.change_request.approve"
ABLEHNEN: Final = "work.change_request.reject"

#: Recht der Seite „Anträge“
RECHT: Final = "dashboard.view"

UNBEKANNT: Final = "Der Antrag ist nicht bekannt oder schon entschieden."
#: Satz des Dienstes, wenn die Person nicht entscheiden darf
KEIN_RECHT: Final = "Keine Berechtigung."
#: Art des Antrags -> Feld des Inhalts mit dem Gewünschten
GEWUENSCHT: Final = {
    "role_change": "roles",
    "committee_change": "committees",
    "permission_request": "permissions",
}


def _darf_entscheiden(kontext: Kontext) -> None:
    if not selectors.can_review_change_requests(kontext.membership):
        raise verweigert(KEIN_RECHT)


def _antrag(kontext: Kontext, **filter: Any) -> MemberChangeRequest:
    with nicht_gefunden(UNBEKANNT):
        return selectors.get_pending_change_request_or_404(
            kontext.organization, kontext.inhalt["change_request"], **filter
        )


@befehl(EINREICHEN, recht=RECHT)
def einreichen(kontext: Kontext) -> HandlerResult:
    """Antrag einreichen; Art und Begründung sind nötig."""
    inhalt = kontext.inhalt
    art = str(inhalt.get("request_type", ""))
    gewuenscht = [str(wert) for wert in inhalt.get(GEWUENSCHT.get(art, ""), [])]
    with dienstfehler():
        antrag = services.submit_change_request(
            kontext.organization, kontext.membership, art or None, text(inhalt, "reason"), gewuenscht
        )
    kontext.protokoll("create", antrag, beschreibung="Änderungsantrag", art=antrag.request_type)
    return kontext.quittung(antrag, status=antrag.status)


@befehl(ZURUECKZIEHEN, recht=RECHT)
def zurueckziehen(kontext: Kontext) -> HandlerResult:
    """Eigenen offenen Antrag zurückziehen; Anträge anderer sind 404."""
    antrag = _antrag(kontext, requester=kontext.membership)
    services.withdraw_change_request(kontext.organization, kontext.membership, antrag.pk)
    antrag.refresh_from_db()
    kontext.protokoll("update", antrag, beschreibung="Änderungsantrag", status=antrag.status)
    return kontext.quittung(antrag, status=antrag.status)


@befehl(GENEHMIGEN, recht=RECHT)
def genehmigen(kontext: Kontext) -> HandlerResult:
    """Antrag genehmigen und die Änderung anwenden."""
    _darf_entscheiden(kontext)
    antrag = _antrag(kontext)
    with dienstfehler():
        antrag = services.approve_change_request(kontext.organization, kontext.membership, antrag.pk)
    kontext.protokoll("update", antrag, beschreibung="Änderungsantrag", art=antrag.request_type, status=antrag.status)
    return kontext.quittung(antrag, status=antrag.status)


@befehl(ABLEHNEN, recht=RECHT)
def ablehnen(kontext: Kontext) -> HandlerResult:
    """Antrag ablehnen; der Kommentar geht an die antragstellende Person."""
    _darf_entscheiden(kontext)
    antrag = _antrag(kontext)
    with dienstfehler():
        antrag = services.reject_change_request(
            kontext.organization, kontext.membership, antrag.pk, text(kontext.inhalt, "comment")
        )
    kontext.protokoll("update", antrag, beschreibung="Änderungsantrag", art=antrag.request_type, status=antrag.status)
    return kontext.quittung(antrag, status=antrag.status)
