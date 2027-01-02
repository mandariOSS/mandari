# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Befehle für Rollenzuweisungen mit Geltungsbereich oder Frist (Issue #775, ADR „Rechte mit Geltungsbereich“).

Eine Zuweisung gibt einer Person eine Rolle für eine Körperschaft, ein Gremium oder ein Amt (mit den Ämtern und
Sachgebieten darunter), wahlweise befristet. Mandantenweite, unbefristete Rollen bleiben bei „Rollen zuweisen“
(``session.user.assign_roles``), weil ``SessionUser.roles`` für sie maßgeblich ist.

- Nur bei eingeschaltetem Schalter „Rechte mit Geltungsbereich“ des Mandanten; ohne ihn wirkte die Zuweisung nicht.
- Keine Rechteausweitung: Die Rolle liegt im eigenen Umfang (wie bei „Rollen zuweisen“); Administrator-Rollen nur
  mandantenweit und unbefristet.
- Jede Zuweisung und Aufhebung steht mit Anlass im Prüfprotokoll; das Ereignis ``session.grant.changed`` meldet der
  Dienst ``rechte.zuweisungen``.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Final

from django.utils import timezone

from hub.commands import CommandError, HandlerResult

from ..models import SessionRole, SessionRoleAssignment, SessionUser
from ..rechte import zuweisungen
from . import Kontext, befehl
from .benutzer import AUSSERHALB, PERSON_UNBEKANNT, _im_umfang
from .mitzeichnung import nicht_selbst

ANLEGEN: Final = "session.role_assignment.create"
AUFHEBEN: Final = "session.role_assignment.revoke"
RECHT: Final = "konto.rollen_verwalten"

ABGESCHALTET: Final = (
    "Rechte mit Geltungsbereich sind in diesem Mandanten nicht eingeschaltet; eine solche Zuweisung wirkte nicht."
)
OHNE_BEREICH: Final = (
    "Ohne Geltungsbereich gilt eine Rolle im ganzen Mandanten – bitte ein Ende angeben oder unter „Rollen“ zuweisen."
)
DOPPELT: Final = "Diese Rolle hat die Person für diesen Geltungsbereich und Zeitraum schon."
SPIEGEL: Final = "Diese Rolle gilt im ganzen Mandanten und unbefristet – bitte unter „Rollen“ entziehen."
ROLLE_UNBEKANNT: Final = "Die Rolle gibt es in diesem Mandanten nicht."
ZUWEISUNG_UNBEKANNT: Final = "Die Zuweisung ist nicht bekannt."
ZUGANG_DEAKTIVIERT: Final = "Der Zugang ist deaktiviert; bitte zuerst reaktivieren."
ENDE_VERGANGEN: Final = "Das Ende liegt in der Vergangenheit."
NUR_AMT: Final = "Zuständig ist man nur für ein Amt. Bitte ein Amt als Geltungsbereich wählen."


def _datum(wert: Any) -> date | None:
    return date.fromisoformat(str(wert)) if wert else None


def _angaben(zuweisung: SessionRoleAssignment, anlass: str) -> dict[str, Any]:
    """Angaben für das Prüfprotokoll: Rolle, Geltungsbereich, Zeitraum und Anlass, nur Kennungen und Namen."""
    angaben: dict[str, Any] = {
        "rolle": zuweisung.role.name,
        "person": str(zuweisung.user_id),
        "bereich": zuweisung.scope_type,
        "anlass": anlass,
    }
    if zuweisung.scope_id is not None:
        angaben["bereich_kennung"] = str(zuweisung.scope_id)
    if zuweisung.valid_from is not None:
        angaben["gueltig_von"] = zuweisung.valid_from.isoformat()
    if zuweisung.valid_until is not None:
        angaben["gueltig_bis"] = zuweisung.valid_until.isoformat()
    if zuweisung.responsible:
        angaben["zustaendig"] = True
    return angaben


@befehl(ANLEGEN, recht=RECHT, nur_person=True, bestaetigung=True)
def anlegen(kontext: Kontext) -> HandlerResult:
    """Rolle mit Geltungsbereich oder Frist zuweisen (siehe Moduldokumentation)."""
    if not kontext.tenant.scoped_permissions_enabled:
        raise CommandError.of(409, "geltungsbereich-aus", ABGESCHALTET)
    inhalt = kontext.inhalt
    anlass = kontext.texte("note")["note"]
    ziel: SessionUser = kontext.hole(SessionUser, inhalt["user"], meldung=PERSON_UNBEKANNT, sperren=True)
    if not ziel.is_active:
        raise CommandError.of(409, "zugang-deaktiviert", ZUGANG_DEAKTIVIERT)
    rolle: SessionRole = kontext.hole(
        SessionRole.objects.filter(is_active=True), inhalt["role"], meldung=ROLLE_UNBEKANNT, sperren=True
    )
    if not _im_umfang(kontext.session_user, [rolle]):
        raise CommandError.of(403, "keine-berechtigung", AUSSERHALB)
    art = str(inhalt["scope_type"])
    kennung = inhalt.get("scope_id")
    von, bis = _datum(inhalt.get("valid_from")), _datum(inhalt.get("valid_until"))
    zustaendig = bool(inhalt.get("responsible", False))
    if zustaendig:
        if art != SessionRoleAssignment.SCOPE_DEPARTMENT:
            raise CommandError.rule(NUR_AMT, "responsible")
        nicht_selbst(kontext, ziel)
    # Im ganzen Mandanten nur befristet: unbefristet gilt allein ``SessionUser.roles`` („Rollen zuweisen“)
    if art == SessionRoleAssignment.SCOPE_TENANT and bis is None:
        raise CommandError.rule(OHNE_BEREICH, "valid_until")
    # Eine schon abgelaufene Zuweisung wirkte nie und stünde nur als scheinbar aktiv in der Liste
    if bis is not None and bis < timezone.localdate():
        raise CommandError.rule(ENDE_VERGANGEN, "valid_until")
    if SessionRoleAssignment.objects.filter(
        user=ziel,
        role=rolle,
        scope_type=art,
        scope_id=kennung,
        valid_from=von,
        valid_until=bis,
        responsible=zustaendig,
        revoked_at__isnull=True,
    ).exists():
        raise CommandError.of(409, "schon-zugewiesen", DOPPELT)
    try:
        zuweisung = zuweisungen.zuweisen(
            ziel,
            rolle,
            bereich_art=art,
            bereich_kennung=kennung,
            gueltig_von=von,
            gueltig_bis=bis,
            quelle=SessionRoleAssignment.SOURCE_MANUAL,
            vermerk=anlass,
            von=kontext.session_user,
            zustaendig=zustaendig,
        )
    except ValueError as exc:
        # Meldungen des Dienstes sind fest und ohne Werte aus dem Inhalt
        feld = "valid_until" if "Ende" in str(exc) else ("role" if "Rolle" in str(exc) else "scope_id")
        raise CommandError.rule(str(exc), feld) from None
    kontext.protokoll("create", zuweisung, **_angaben(zuweisung, anlass))
    return kontext.quittung(zuweisung, user=str(ziel.pk), role=str(rolle.pk))


@befehl(AUFHEBEN, recht=RECHT, nur_person=True)
def aufheben(kontext: Kontext) -> HandlerResult:
    """Zuweisung mit Geltungsbereich oder Frist aufheben; sie bleibt als Nachweis."""
    zuweisung: SessionRoleAssignment = kontext.hole(
        SessionRoleAssignment.objects.select_related("role"),
        kontext.inhalt["assignment"],
        meldung=ZUWEISUNG_UNBEKANNT,
        sperren=True,
    )
    if zuweisung.is_mirror:
        raise CommandError.of(409, "rolle-im-mandanten", SPIEGEL)
    if not _im_umfang(kontext.session_user, [zuweisung.role]):
        raise CommandError.of(403, "keine-berechtigung", AUSSERHALB)
    if zuweisung.revoked_at is not None:
        return kontext.quittung(zuweisung, status="unveraendert")
    anlass = str(kontext.inhalt.get("note", "")).strip()
    zuweisungen.aufheben(zuweisung, von=kontext.session_user)
    kontext.protokoll("update", zuweisung, aufgehoben=True, **_angaben(zuweisung, anlass))
    return kontext.quittung(zuweisung, status="aufgehoben")
