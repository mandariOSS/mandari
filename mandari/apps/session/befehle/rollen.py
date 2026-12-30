# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rollen als Befehle (Issue #1589, Befehlsschicht #1588): anlegen, ändern, löschen, Recht „Benutzer verwalten“.

Dieselben Schutzregeln wie bisher auf der Seite, jetzt beim Eigentümer und damit auch für Anwendungen:

- **Keine Rechteausweitung:** Administrator-Rollen legt nur an, ändert und löscht nur, wer selbst Administrator ist;
  sonst vergibt oder entzieht man nur Rechte, die man selbst hat (Kontrollrechte nur Administratoren). Maßgeblich ist
  die Person des Befehls (``Kontext.session_user``), nie die Anwendung.
- **Letzter Administrator-Zugang:** Die letzte Admin-Rolle wird weder entmachtet noch gelöscht (409).
- **Zuweisungen:** Eine Rolle mit zugewiesenen Personen und eine Standardrolle werden nicht gelöscht (409).

Rechteänderungen stehen als eigener, sprechender Eintrag im Prüfprotokoll (erteilt, entzogen; Issue #221).
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any, Final

from apps.common.feldverschluesselung import filtern
from hub.commands import CommandError, HandlerResult

from ..models import SessionRole, SessionUser
from ..permissions import grantable_permissions, role_within_scope
from ..rechte import zuweisungen
from ..rechte.rollen import ist_administration
from ..services import role_service
from . import Kontext, befehl

ANLEGEN: Final = "session.role.create"
AENDERN: Final = "session.role.update"
LOESCHEN: Final = "session.role.delete"
RECHT: Final = "manage_users"

UNBEKANNT: Final = "Rolle nicht gefunden."
NUR_ADMIN: Final = "Administrator-Rollen legt nur an und ändert nur, wer selbst Administrator ist."
LETZTE_ADMIN_ENTMACHTEN: Final = (
    "Diese Rolle ist der letzte Administrator-Zugang des Mandanten und kann nicht entmachtet werden."
)
LETZTE_ADMIN_LOESCHEN: Final = "Diese Rolle ist der letzte Administrator-Zugang und kann nicht gelöscht werden."
AUSSERHALB_LOESCHEN: Final = (
    "Rollen mit Rechten, die Sie selbst nicht haben – darunter Administrator-Rollen und die Kontrollrechte –, löscht "
    "nur ein Administrator."
)


@befehl(ANLEGEN, recht=RECHT, nur_person=True, bestaetigung=True)
def anlegen(kontext: Kontext) -> HandlerResult:
    """Rolle mit Name, Beschreibung, Administrator-Vollmacht und Rechten anlegen."""
    return _speichern(kontext, None)


@befehl(AENDERN, recht=RECHT, nur_person=True, bestaetigung=True)
def aendern(kontext: Kontext) -> HandlerResult:
    """Rolle ändern; nur die genannten Felder, ``permissions`` ersetzt die Rechte ganz."""
    rolle = kontext.hole(SessionRole, kontext.inhalt["role"], meldung=UNBEKANNT, sperren=True)
    return _speichern(kontext, rolle)


@befehl(LOESCHEN, recht=RECHT, nur_person=True, bestaetigung=True)
def loeschen(kontext: Kontext) -> HandlerResult:
    """Rolle löschen: keine Standardrolle, nur im eigenen Umfang, nie der letzte Admin-Zugang, ohne Zuweisungen."""
    rolle = kontext.hole(SessionRole, kontext.inhalt["role"], meldung=UNBEKANNT, sperren=True)
    if rolle.is_system_role:
        raise CommandError.of(
            409, "standardrolle", f"„{rolle.name}“ ist eine Standardrolle und kann nicht gelöscht werden."
        )
    admin = ist_administration(kontext.session_user)
    if not role_within_scope(rolle, grantable_permissions(kontext.session_user), admin=admin):
        raise CommandError.of(403, "keine-berechtigung", AUSSERHALB_LOESCHEN)
    if role_service.is_last_admin_role(kontext.tenant, rolle):
        raise CommandError.of(409, "letzter-administrator-zugang", LETZTE_ADMIN_LOESCHEN)
    zugewiesen = SessionUser.objects.filter(tenant=kontext.tenant, roles=rolle).count()
    # Auch Zuweisungen mit Geltungsbereich oder Frist: Sie verschwänden sonst ohne Aufhebung und ohne Ereignis (#775)
    zugewiesen += rolle.assignments.filter(revoked_at__isnull=True).exclude(zuweisungen.spiegel_q()).count()
    if zugewiesen:
        raise CommandError.of(
            409,
            "rolle-zugewiesen",
            f"Rolle „{rolle.name}“ ist noch {zugewiesen} Benutzer(n) zugewiesen — bitte zuerst die Zuweisungen ändern.",
        )
    quittung = kontext.quittung(rolle)
    kontext.protokoll("delete", rolle, rolle=rolle.name)
    rolle.delete()
    return quittung


def _speichern(kontext: Kontext, rolle: SessionRole | None) -> HandlerResult:
    inhalt = kontext.inhalt
    anlegen_ = rolle is None
    name = kontext.texte("name")["name"] if "name" in inhalt else str(getattr(rolle, "name", ""))
    if not name:
        raise CommandError.rule("Bitte einen Rollennamen angeben.", "name")
    # Rollennamen sind je Mandant eindeutig, beim Anlegen wie beim Umbenennen
    # Der Name ist verschlüsselt (#1695): verglichen wird nach dem Laden
    gleichnamig = SessionRole.objects.filter(tenant=kontext.tenant)
    if rolle is not None:
        gleichnamig = gleichnamig.exclude(pk=rolle.pk)
    if filtern(gleichnamig, name=name).exists():
        raise CommandError.rule(f"Eine Rolle „{name}“ existiert bereits.", "name")

    labels = {feld: label for _gruppe, eintraege in role_service.permission_fields() for feld, label in eintraege}
    felder = list(labels)
    alt_rechte: set[str] = set() if rolle is None else {feld for feld in felder if getattr(rolle, feld)}
    alt_admin = False if rolle is None else bool(rolle.is_admin)
    alt_name = "" if rolle is None else rolle.name
    will_admin = bool(inhalt.get("is_admin", alt_admin))
    neue_rechte = _rechte(inhalt["permissions"], labels) if "permissions" in inhalt else set(alt_rechte)

    # Schutz: Die letzte Admin-Rolle darf nicht entmachtet werden
    if (
        rolle is not None
        and rolle.is_admin
        and not will_admin
        and role_service.is_last_admin_role(kontext.tenant, rolle)
    ):
        raise CommandError.of(409, "letzter-administrator-zugang", LETZTE_ADMIN_ENTMACHTEN)
    # Keine Rechteausweitung: Administrator-Rolle nur durch Administratoren, sonst nur eigene Rechte
    admin = ist_administration(kontext.session_user)
    if not admin and (alt_admin or will_admin):
        raise CommandError.of(403, "keine-berechtigung", NUR_ADMIN)
    vergebbar = grantable_permissions(kontext.session_user)
    ausserhalb = [] if admin else sorted(str(labels[f]) for f in neue_rechte ^ alt_rechte if f[4:] not in vergebbar)
    if ausserhalb:
        raise CommandError.of(
            403,
            "keine-berechtigung",
            "Diese Rechte vergibt oder entzieht nur, wer sie selbst hat (Kontrollrechte nur Administratoren): "
            + ", ".join(ausserhalb)
            + ".",
        )

    if rolle is None:
        rolle = SessionRole(tenant=kontext.tenant)
    rolle.name = name
    if "description" in inhalt or anlegen_:
        rolle.description = str(inhalt.get("description", "")).strip()
    rolle.is_admin = will_admin
    for feld in felder:
        setattr(rolle, feld, feld in neue_rechte)
    rolle.save()

    erteilt = {feld for feld in felder if getattr(rolle, feld)}
    # Rechteänderung als eigener, sprechender Eintrag mit erteilten und entzogenen Rechten (Issue #221)
    rechte_geaendert = anlegen_ or erteilt != alt_rechte or alt_admin != will_admin
    aenderungen: dict[str, Any] = {
        "rolle": name,
        "admin": will_admin if anlegen_ else {"alt": alt_admin, "neu": will_admin},
        "rechte": sorted(f[4:] for f in erteilt),
        "erteilt": sorted(f[4:] for f in erteilt - alt_rechte),
        "entzogen": sorted(f[4:] for f in alt_rechte - erteilt),
    }
    if anlegen_:
        aenderungen["angelegt"] = True
    elif alt_name != name:
        aenderungen["name"] = {"alt": alt_name, "neu": name}
    kontext.protokoll("permissions_changed" if rechte_geaendert else "update", rolle, **aenderungen)
    return kontext.quittung(rolle)


def _rechte(codes: Collection[str], labels: dict[str, Any]) -> set[str]:
    """Felder ``can_<code>`` zu den Codes; unbekannte oder verborgene Rechte: 422."""
    felder = {f"can_{code}" for code in codes}
    unbekannt = sorted(feld[4:] for feld in felder if feld not in labels)
    if unbekannt:
        raise CommandError.rule(f"Diese Rechte gibt es nicht: {', '.join(unbekannt)}.", "permissions")
    return felder
