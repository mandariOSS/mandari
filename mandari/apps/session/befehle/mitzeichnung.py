# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mitzeichnung als Befehle (Issue #81, Befehlsschicht #1589): mitzeichnen, zurückweisen, Regeln, Amts-Zuordnungen.

- ``session.cosignature.sign`` / ``reject``: Eine Station entscheidet, wer dem Amt zugeordnet ist, ein Administrator
  oder eine Vertretung mit Umfang „Arbeitsvorrat“ (Issue #222), der Reihe nach und nur, solange die Vorlage in
  Prüfung ist. Die Zurückweisung braucht einen Kommentar und wirft die Vorlage zurück in den Entwurf; die
  Sachbearbeitung erfährt es nach dem Festschreiben per E-Mail.
- ``session.cosignaturerule.create`` / ``delete``: Mitzeichnungsregeln (Recht „Einstellungen verwalten“).
- ``session.department.assign`` / ``unassign``: Personen einem Amt zuordnen (Recht „Benutzer verwalten“). Keine selbst
  verschaffte Zuständigkeit: sich selbst oder eine gerade vertretene Person ordnet nur ein Administrator zu.

Stationen nichtöffentlicher Vorlagen gibt es ohne das Recht „Nichtöffentliche Vorlagen sehen“ nicht (404).
"""

from __future__ import annotations

from typing import Any, Final

from django.db import transaction
from django.utils import timezone

from hub.commands import CommandError, HandlerResult

from .. import audit, hub_events
from ..models import (
    VORLAGENARTEN,
    SessionCosignature,
    SessionCosignatureRule,
    SessionOrganization,
    SessionPaper,
    SessionUser,
)
from ..permissions import is_admin_user
from ..services import cosign_service, delegation_service, paper_mail
from . import Kontext, befehl

MITZEICHNEN: Final = "session.cosignature.sign"
ZURUECKWEISEN: Final = "session.cosignature.reject"
REGEL_ANLEGEN: Final = "session.cosignaturerule.create"
REGEL_LOESCHEN: Final = "session.cosignaturerule.delete"
AMT_ZUORDNEN: Final = "session.department.assign"
AMT_ENTFERNEN: Final = "session.department.unassign"

UNBEKANNT: Final = "Die Mitzeichnungsstation ist nicht bekannt."
NICHT_IN_PRUEFUNG: Final = "Die Vorlage ist nicht (mehr) in Prüfung."
NICHT_DRAN: Final = "Diese Station ist noch nicht an der Reihe oder bereits entschieden."
KOMMENTAR_FEHLT: Final = "Bitte einen Kommentar zur Zurückweisung angeben."
REGEL_UNBEKANNT: Final = "Regel nicht gefunden."
AMT_FEHLT: Final = "Bitte ein Amt/Fachbereich auswählen."
VORLAGENART_UNBEKANNT: Final = "Diese Vorlagenart gibt es nicht."
AUSWAHL_FEHLT: Final = "Bitte Benutzer und Amt auswählen."
SELBST_ZUORDNEN: Final = (
    "Sich selbst oder eine gerade vertretene Person einem Amt zuordnen kann nur ein Administrator – bitte eine "
    "zweite Person mit der Benutzerverwaltung darum bitten."
)


@befehl(MITZEICHNEN, recht="view_papers")
def mitzeichnen(kontext: Kontext) -> HandlerResult:
    """Station mitzeichnen (im eigenen Namen oder in Vertretung)."""
    return _entscheiden(kontext, "signed")


@befehl(ZURUECKWEISEN, recht="view_papers")
def zurueckweisen(kontext: Kontext) -> HandlerResult:
    """Station zurückweisen: Die Vorlage geht zurück in den Entwurf, die Sachbearbeitung erfährt es per E-Mail."""
    return _entscheiden(kontext, "rejected")


def _entscheiden(kontext: Kontext, status: str) -> HandlerResult:
    station = _station(kontext)
    # Erst die Vorlage sperren und frisch lesen, dann die Station – dieselbe Reihenfolge wie im Freigabelauf
    paper = SessionPaper.objects.select_for_update(of=("self",)).select_related("tenant").get(pk=station.paper_id)
    station = SessionCosignature.objects.select_for_update(of=("self",)).select_related("department").get(pk=station.pk)
    station.paper = paper
    if not cosign_service.can_decide(kontext.session_user, station):
        raise CommandError.of(
            403, "keine-berechtigung", f"Sie sind dem Amt „{station.department.name}“ nicht zugeordnet."
        )
    if paper.status != "review":
        raise CommandError.of(409, "nicht-in-pruefung", NICHT_IN_PRUEFUNG)
    if not cosign_service.is_actionable(station):
        raise CommandError.of(409, "nicht-an-der-reihe", NICHT_DRAN)
    kommentar = str(kontext.inhalt.get("comment", "")).strip()
    if status == "rejected" and not kommentar:
        raise CommandError.rule(KOMMENTAR_FEHLT, "comment")
    # Vertretung (Issue #222): Mitzeichnung für eine vertretene Person, im Audit-Log vermerkt
    vertreten = cosign_service.acting_for(kontext.session_user, station)
    station.comment = kommentar
    station.decided_by = kontext.session_user
    station.decided_at = timezone.now()
    station.status = status
    with audit.in_vertretung(vertreten):
        station.save()
        if status == "rejected":
            # Zurückweisung wirft die Vorlage zurück an die Sachbearbeitung (Drehscheibe, Issue #534)
            with hub_events.track(kontext.tenant) as tracked:
                tracked.paper(paper)
                paper.status = "draft"
                paper.approved_by = None
                paper.approved_at = None
                paper.approved_on_behalf_of = None
                paper.save()
            # Wie die Zurückweisung im Freigabelauf: Die Sachbearbeitung erfährt es per E-Mail
            tenant, stelle = kontext.tenant, station.department.name
            transaction.on_commit(
                lambda: paper_mail.notify_creator_rejected(tenant, paper, kommentar, stelle=stelle), robust=True
            )
        # Direkter Eintrag je Mitzeichnung (Issue #221), am Objekt der Vorlage
        kontext.protokoll(
            "cosign",
            paper,
            mitzeichnung=station.department.name,
            station=str(station.pk),
            entscheidung=station.get_status_display(),
            kommentar=kommentar[:300],
        )
    daten: dict[str, Any] = {"status": station.status, "paper": str(paper.pk)}
    if vertreten is not None:
        daten["on_behalf_of"] = str(vertreten.pk)
    return kontext.quittung(station, **daten)


def _station(kontext: Kontext) -> SessionCosignature:
    """Station einer für die Person sichtbaren Vorlage des Mandanten, sonst 404."""
    sichtbar = cosign_service.visible_cosignatures(kontext.session_user, kontext.rechte)
    station: SessionCosignature = kontext.hole(
        sichtbar, kontext.inhalt["cosignature"], meldung=UNBEKANNT, paper__tenant=kontext.tenant
    )
    return station


# =============================================================================
# Regeln und Amts-Zuordnungen
# =============================================================================


@befehl(REGEL_ANLEGEN, recht="manage_settings")
def regel_anlegen(kontext: Kontext) -> HandlerResult:
    """Mitzeichnungsregel: Amt, Vorlagenart (leer: alle), Reihenfolge, nur bei finanziellen Auswirkungen."""
    inhalt = kontext.inhalt
    amt = SessionOrganization.objects.filter(
        tenant=kontext.tenant, organization_type="department", pk=inhalt["department"]
    ).first()
    if amt is None:
        raise CommandError.rule(AMT_FEHLT, "department")
    vorlagenart = str(inhalt.get("paper_type") or "")
    # Nur feste Vorlagenarten: Die Regel speichert einen Schlüssel, keinen freien Text (Kryptoinventar, #1695)
    if vorlagenart and vorlagenart not in dict(VORLAGENARTEN):
        raise CommandError.rule(VORLAGENART_UNBEKANNT, "paper_type")
    regel = SessionCosignatureRule.objects.create(
        tenant=kontext.tenant,
        paper_type=vorlagenart,
        department=amt,
        order=inhalt.get("order", 0),
        only_financial=bool(inhalt.get("only_financial")),
    )
    kontext.protokoll("create", regel, amt=amt.name, vorlagenart=regel.get_paper_type_label())
    return kontext.quittung(regel)


@befehl(REGEL_LOESCHEN, recht="manage_settings")
def regel_loeschen(kontext: Kontext) -> HandlerResult:
    """Mitzeichnungsregel löschen; laufende Mitzeichnungen bleiben, wie sie sind."""
    regel = kontext.hole(SessionCosignatureRule, kontext.inhalt["rule"], meldung=REGEL_UNBEKANNT, sperren=True)
    quittung = kontext.quittung(regel)
    kontext.protokoll("delete", regel)
    regel.delete()
    return quittung


@befehl(AMT_ZUORDNEN, recht="manage_users")
def amt_zuordnen(kontext: Kontext) -> HandlerResult:
    """
    Person einem Amt zuordnen. Die Zuordnung entscheidet über die Mitzeichnungsstation des Amts – auch die einer
    Person, die man gerade im Arbeitsvorrat vertritt; deshalb ordnet sich niemand selbst zu, außer Administratoren.
    """
    person, amt = _zuordnung(kontext)
    if not is_admin_user(kontext.session_user):
        vertretene = delegation_service.principals(kontext.session_user, delegation_service.SCOPE_WORKLIST)
        if person.pk == kontext.session_user.pk or any(p.pk == person.pk for p in vertretene):
            raise CommandError.of(403, "keine-berechtigung", SELBST_ZUORDNEN)
    person.departments.add(amt)
    kontext.protokoll("update", person, amt=amt.name, zuordnung="zugeordnet")
    return kontext.quittung(person, department=str(amt.pk))


@befehl(AMT_ENTFERNEN, recht="manage_users")
def amt_entfernen(kontext: Kontext) -> HandlerResult:
    """Zuordnung einer Person zu einem Amt entfernen."""
    person, amt = _zuordnung(kontext)
    person.departments.remove(amt)
    kontext.protokoll("update", person, amt=amt.name, zuordnung="entfernt")
    return kontext.quittung(person, department=str(amt.pk))


def _zuordnung(kontext: Kontext) -> tuple[SessionUser, SessionOrganization]:
    person = SessionUser.objects.filter(tenant=kontext.tenant, pk=kontext.inhalt["session_user"]).first()
    amt = SessionOrganization.objects.filter(
        tenant=kontext.tenant, organization_type="department", pk=kontext.inhalt["department"]
    ).first()
    if person is None or amt is None:
        raise CommandError.rule(AUSWAHL_FEHLT)
    return person, amt
