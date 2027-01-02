# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vier-Augen-Prinzip, Genehmigungsweg der Niederschrift und Vertretungen als Befehle (Issues #222, #318, #1589).

- ``session.four_eyes.configure``: Vier-Augen-Prinzip je Vorgangsart, alle zugleich (Recht „Einstellungen
  verwalten“).
- ``session.protocol_approval.configure``: Genehmigung der Niederschrift in der Folgesitzung oder direkte
  Veröffentlichung (Recht „Einstellungen verwalten“).
- ``session.delegation.create`` / ``revoke``: Vertretungen eintragen und aufheben (Recht „Benutzer verwalten“). Die
  Regeln (Zeitraum, Umfang, keine Rechteausweitung) stehen in ``services/delegation_service.py``; eine aufgehobene
  Vertretung bleibt als Nachweis.

Jede Änderung steht im Prüfprotokoll des Mandanten.
"""

from __future__ import annotations

import datetime
from typing import Any, Final

from hub.commands import CommandError, HandlerResult

from ..models import SessionDelegation, SessionTenant, SessionUser
from ..services import delegation_service, four_eyes_service
from . import Kontext, befehl

VIER_AUGEN: Final = "session.four_eyes.configure"
GENEHMIGUNGSWEG: Final = "session.protocol_approval.configure"
VERTRETUNG_EINTRAGEN: Final = "session.delegation.create"
VERTRETUNG_AUFHEBEN: Final = "session.delegation.revoke"

PERSONEN_FEHLEN: Final = "Bitte vertretene Person und Vertretung aus diesem Mandanten wählen."
ZEITRAUM_FEHLT: Final = "Bitte Beginn und Ende der Vertretung angeben."
GENEHMIGUNGSWEG_UNBEKANNT: Final = "Unbekannter Genehmigungsweg."
UNBEKANNT: Final = "Die Vertretung ist nicht bekannt."
SCHON_AUFGEHOBEN: Final = "Diese Vertretung war bereits aufgehoben."


def beschreibung(delegation: SessionDelegation) -> str:
    """„… vertritt … vom … bis …“ für Prüfprotokoll und Meldungen."""
    return (
        f"{delegation.deputy.user.email} vertritt {delegation.principal.user.email} vom "
        f"{delegation.start_date:%d.%m.%Y} bis {delegation.end_date:%d.%m.%Y}"
    )


@befehl(VIER_AUGEN, recht="ablauf.verwalten", nur_person=True)
def vier_augen(kontext: Kontext) -> HandlerResult:
    """Vier-Augen-Prinzip je Vorgangsart; die Quittung nennt die geänderten Felder."""
    tenant = SessionTenant.objects.select_for_update().get(pk=kontext.tenant.pk)
    felder = list(four_eyes_service.TENANT_FIELDS.values())
    alt = {name: getattr(tenant, name) for name in felder}
    for name in felder:
        setattr(tenant, name, kontext.inhalt[name])
    aenderungen = {
        name: {"alt": alt[name], "neu": getattr(tenant, name)} for name in felder if alt[name] != getattr(tenant, name)
    }
    if aenderungen:
        tenant.save(update_fields=[*felder, "updated_at"])
        kontext.protokoll("update", tenant, **aenderungen)
    return kontext.quittung(tenant, geaendert=sorted(aenderungen))


@befehl(GENEHMIGUNGSWEG, recht="ablauf.verwalten", nur_person=True)
def genehmigungsweg(kontext: Kontext) -> HandlerResult:
    """Genehmigungsweg der Niederschrift (Issue #318)."""
    tenant = SessionTenant.objects.select_for_update().get(pk=kontext.tenant.pk)
    modus = kontext.inhalt["protocol_approval_mode"]
    alt = tenant.protocol_approval_mode or SessionTenant.PROTOCOL_APPROVAL_FOLLOW_UP
    if alt != modus:
        tenant.protocol_approval_mode = modus
        tenant.save(update_fields=["protocol_approval_mode", "updated_at"])
        kontext.protokoll("update", tenant, protocol_approval_mode={"alt": alt, "neu": modus})
    return kontext.quittung(tenant, protocol_approval_mode=modus)


@befehl(VERTRETUNG_EINTRAGEN, recht="konto.vertretungen_verwalten", nur_person=True)
def vertretung_eintragen(kontext: Kontext) -> HandlerResult:
    """Vertretung eintragen; Fehler der Regeln als 422 mit dem Satz aus ``delegation_service``."""
    inhalt = kontext.inhalt
    principal = _person(kontext, inhalt["principal"])
    deputy = _person(kontext, inhalt["deputy"])
    if principal is None or deputy is None:
        raise CommandError.rule(PERSONEN_FEHLEN, "principal" if principal is None else "deputy")
    try:
        delegation = delegation_service.create(
            kontext.tenant,
            principal=principal,
            deputy=deputy,
            start_date=datetime.date.fromisoformat(inhalt["start_date"]),
            end_date=datetime.date.fromisoformat(inhalt["end_date"]),
            scopes=inhalt.get("scopes", []),
            created_by=kontext.session_user,
        )
    except delegation_service.DelegationError as exc:
        raise CommandError.rule(str(exc)) from None
    kontext.protokoll(
        "create",
        delegation,
        vertretung={"alt": None, "neu": beschreibung(delegation)},
        umfang={"alt": None, "neu": ", ".join(delegation.scope_labels)},
    )
    return kontext.quittung(delegation)


@befehl(VERTRETUNG_AUFHEBEN, recht="konto.vertretungen_verwalten", nur_person=True)
def vertretung_aufheben(kontext: Kontext) -> HandlerResult:
    """Vertretung aufheben; sie bleibt als Nachweis in der Übersicht."""
    queryset = SessionDelegation.objects.select_related("principal__user", "deputy__user")
    delegation = kontext.hole(queryset, kontext.inhalt["delegation"], meldung=UNBEKANNT, sperren=True)
    if not delegation_service.revoke(delegation, by=kontext.session_user):
        raise CommandError.of(409, "schon-aufgehoben", SCHON_AUFGEHOBEN)
    kontext.protokoll("update", delegation, vertretung_aufgehoben={"alt": beschreibung(delegation), "neu": None})
    return kontext.quittung(delegation)


def _person(kontext: Kontext, kennung: Any) -> SessionUser | None:
    person: SessionUser | None = (
        SessionUser.objects.select_related("user").filter(pk=kennung, tenant=kontext.tenant).first()
    )
    return person
