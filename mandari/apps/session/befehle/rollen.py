# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rollen als Befehle (Issue #1589, Befehlsschicht #1588): anlegen, ändern, löschen, Recht „Rollen verwalten“.

Dieselben Schutzregeln wie bisher auf der Seite, jetzt beim Eigentümer und damit auch für Anwendungen:

- **Keine Rechteausweitung:** Administrator-Rollen legt nur an, ändert und löscht nur, wer selbst Administrator ist;
  sonst vergibt oder entzieht man nur Rechte, die man selbst hat (Kontrollrechte nur Administratoren). Maßgeblich ist
  die Person des Befehls (``Kontext.session_user``), nie die Anwendung.
- **Letzter Administrator-Zugang:** Die letzte Admin-Rolle wird weder entmachtet noch gelöscht (409).
- **Zuweisungen:** Eine Rolle mit zugewiesenen Personen und eine Standardrolle werden nicht gelöscht (409). Eine Rolle,
  die früher zugewiesen war, wird deaktiviert statt gelöscht: Ihre aufgehobenen Zuweisungen bleiben als Nachweis (#775).

**Rechte** (Issue #775): ``rights`` nennt Einzelrechte des Katalogs (``sitzung.laden``) und ersetzt die bisherigen ganz.
``permissions`` nennt wie bisher Sammelrechte (``edit_meetings``): Ein neu genanntes gibt alle seine Einzelrechte, bei
einem schon vergebenen bleibt die Auswahl der Einzelrechte, wie sie ist; alles nicht Genannte entfällt.

Rechteänderungen stehen als eigener, sprechender Eintrag im Prüfprotokoll (erteilt, entzogen; Issue #221) und als
Ereignis ``session.role.changed`` im Journal.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any, Final

from apps.common.feldverschluesselung import filtern
from hub.commands import CommandError, HandlerResult

from ..models import SessionRole, SessionUser
from ..permissions import grantable_permissions, role_within_scope
from ..rechte import katalog, zuweisungen
from ..rechte.rollen import ist_administration
from ..services import role_service
from . import Kontext, befehl

ANLEGEN: Final = "session.role.create"
AENDERN: Final = "session.role.update"
LOESCHEN: Final = "session.role.delete"
RECHT: Final = "konto.rollen_verwalten"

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
BEIDE_ANGABEN: Final = "Bitte entweder Einzelrechte (rights) oder Sammelrechte (permissions) angeben, nicht beides."


@befehl(ANLEGEN, recht=RECHT, nur_person=True, bestaetigung=True)
def anlegen(kontext: Kontext) -> HandlerResult:
    """Rolle mit Name, Beschreibung, Administrator-Vollmacht und Rechten anlegen."""
    return _speichern(kontext, None)


@befehl(AENDERN, recht=RECHT, nur_person=True, bestaetigung=True)
def aendern(kontext: Kontext) -> HandlerResult:
    """Rolle ändern; nur die genannten Felder, ``rights`` bzw. ``permissions`` ersetzt die Rechte ganz."""
    rolle = kontext.hole(SessionRole, kontext.inhalt["role"], meldung=UNBEKANNT, sperren=True)
    return _speichern(kontext, rolle)


@befehl(LOESCHEN, recht=RECHT, nur_person=True, bestaetigung=True)
def loeschen(kontext: Kontext) -> HandlerResult:
    """
    Rolle löschen: keine Standardrolle, nur im eigenen Umfang, nie der letzte Admin-Zugang, ohne Zuweisungen. War sie
    früher zugewiesen, wird sie deaktiviert statt gelöscht (Quittung ``status``: ``deaktiviert`` oder ``geloescht``).
    """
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
    entzogen = katalog.vergebene_rechte(rolle) - katalog.OHNE_WIRKUNG
    if rolle.assignments.exists():
        if not rolle.is_active:
            return kontext.quittung(rolle, status="unveraendert")
        rolle.is_active = False
        rolle.save(update_fields=["is_active", "updated_at"])
        kontext.protokoll("update", rolle, rolle=rolle.name, deaktiviert=True)
        # Eine deaktivierte oder gelöschte Rolle wirkt nicht mehr: ``admin`` nennt den Stand nach der Änderung
        role_service.rolle_melden(rolle, "deactivated", entzogen=entzogen)
        return kontext.quittung(rolle, status="deaktiviert")
    quittung = kontext.quittung(rolle, status="geloescht")
    kontext.protokoll("delete", rolle, rolle=rolle.name)
    role_service.rolle_melden(rolle, "deleted", entzogen=entzogen)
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

    alt_rechte = frozenset() if rolle is None else katalog.vergebene_rechte(rolle) - katalog.OHNE_WIRKUNG
    alt_admin = False if rolle is None else bool(rolle.is_admin)
    alt_name = "" if rolle is None else rolle.name
    will_admin = bool(inhalt.get("is_admin", alt_admin))
    war_aktiv = True if rolle is None else bool(rolle.is_active)
    wird_aktiv = bool(inhalt.get("active", war_aktiv))
    neue_rechte = _rechte(inhalt, alt_rechte)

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
    # Eine reaktivierte Rolle gibt ihre Rechte wieder frei: Dann zählen alle, nicht nur die geänderten
    beruehrt = neue_rechte ^ alt_rechte if war_aktiv == wird_aktiv else neue_rechte | alt_rechte
    ausserhalb = (
        [] if admin else sorted(katalog.KATALOG[recht].bezeichnung for recht in beruehrt if recht not in vergebbar)
    )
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
    rolle.is_active = wird_aktiv
    katalog.rechte_setzen(rolle, neue_rechte)
    rolle.save()

    # Rechteänderung als eigener, sprechender Eintrag mit erteilten und entzogenen Rechten (Issue #221)
    erteilt, entzogen = neue_rechte - alt_rechte, alt_rechte - neue_rechte
    rechte_geaendert = anlegen_ or bool(erteilt or entzogen) or alt_admin != will_admin
    aenderungen: dict[str, Any] = {
        "rolle": name,
        "admin": will_admin if anlegen_ else {"alt": alt_admin, "neu": will_admin},
        "rechte": sorted(neue_rechte),
        "erteilt": sorted(erteilt),
        "entzogen": sorted(entzogen),
    }
    if war_aktiv != wird_aktiv:
        aenderungen["reaktiviert"] = True
    if anlegen_:
        aenderungen["angelegt"] = True
    elif alt_name != name:
        aenderungen["name"] = {"alt": alt_name, "neu": name}
    kontext.protokoll("permissions_changed" if rechte_geaendert else "update", rolle, **aenderungen)
    if war_aktiv != wird_aktiv:
        role_service.rolle_melden(rolle, "reactivated", erteilt=neue_rechte, admin=will_admin)
    elif rechte_geaendert:
        role_service.rolle_melden(
            rolle,
            "created" if anlegen_ else "changed",
            erteilt=erteilt,
            entzogen=entzogen,
            # Eine deaktivierte Administrator-Rolle gibt keine Vollmacht
            admin=will_admin and wird_aktiv,
        )
    return kontext.quittung(rolle)


def _rechte(inhalt: Mapping[str, Any], bisher: frozenset[str]) -> frozenset[str]:
    """Neue Einzelrechte der Rolle aus ``rights`` oder ``permissions``, sonst die bisherigen; Unbekanntes: 422."""
    if "rights" in inhalt and "permissions" in inhalt:
        raise CommandError.rule(BEIDE_ANGABEN, "rights")
    if "rights" in inhalt:
        rechte = frozenset(inhalt["rights"])
        # Rechte ohne Funktion oder ohne Wirkung vergibt niemand einzeln; eine Rolle, die sie schon hat, behält sie
        _bekannt(rechte - bisher, {recht.kennung for recht in katalog.VERGEBBAR}, "rights")
        return rechte
    if "permissions" not in inhalt:
        return bisher
    namen = set(inhalt["permissions"])
    _bekannt(namen, role_service.SAMMELRECHTE, "permissions")
    rechte = frozenset()
    for name in namen:
        einzeln = katalog.rechte_aus_haekchen([name])
        rechte |= einzeln & bisher if katalog.LEITRECHTE[name] in bisher else einzeln
    return rechte


def _bekannt(angaben: Collection[str], erlaubt: Collection[str], feld: str) -> None:
    unbekannt = sorted(set(angaben) - set(erlaubt))
    if unbekannt:
        raise CommandError.rule(f"Diese Rechte gibt es nicht: {', '.join(unbekannt)}.", feld)
