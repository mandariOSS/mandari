# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rechte aus dem Mandat als Befehle (Issue #761); die Regel selbst steht in ``rechte/mandat.py``.

- **Regeln je Körperschaft:** ``session.mandate_rules.save`` legt fest, was Mandatstragende in anderen Gremien ihrer
  Körperschaft sehen, mit Ausnahmen je Gremium. Leer gilt die Vorgabe des Landes.
- **Anwendungen:** ``session.mandate_api.save`` lässt den Abruf mit einem Mandatskonto über freigegebene Anwendungen zu.
- **Zugewiesene Einsicht:** ``session.mandate_access.create`` und ``.revoke`` für Personen ohne Mandat, befristet und nur
  mit dokumentierter Verpflichtung zur Verschwiegenheit.

**Keine Rechteausweitung:** Alle Wege öffnen Nichtöffentliches für andere. Zulassen darf das nur, wer es im ganzen
Mandanten selbst sieht. Sie gehen nur über die Person selbst, nie über eine Anwendung in ihrem Namen; das Aufheben
braucht keine Bestätigung, weil es nur einschränkt.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Final

from django.utils import timezone

from hub.commands import CommandError, HandlerResult

from ..models import SessionBody, SessionMandateAccess, SessionOrganization, SessionPerson
from ..rechte.pruefung import als_zugriff
from ..services import body_service, mandatsrechte
from . import Kontext, befehl

REGELN: Final = "session.mandate_rules.save"
ANWENDUNGEN: Final = "session.mandate_api.save"
ZUWEISEN: Final = "session.mandate_access.create"
AUFHEBEN: Final = "session.mandate_access.revoke"
EINSTELLUNGEN: Final = "manage_settings"
BENUTZER: Final = "manage_users"
#: Längste zugewiesene Einsicht, eine Wahlperiode (§ 47 Abs. 2 NKomVG)
HOECHSTDAUER_JAHRE: Final = 5
#: Gremien ohne eigene Sitzungsunterlagen für Mandatstragende: Ämter; Fraktionen und Gruppen öffnen nur den eigenen Kreis
OHNE_EINSICHT: Final = ("department", "faction", "group")

OHNE_NOE: Final = (
    "Diese Einstellung öffnet anderen Nichtöffentliches. Festlegen darf sie nur, wer nichtöffentliche Sitzungen und "
    "Vorlagen selbst sehen darf."
)
KOERPERSCHAFT_UNBEKANNT: Final = "Die Körperschaft ist nicht bekannt."
GREMIUM_UNBEKANNT: Final = "Ein Gremium gehört nicht zu dieser Körperschaft oder hat keine Sitzungsunterlagen."
GREMIEN_UNBEKANNT: Final = "Ein ausgewähltes Gremium ist nicht bekannt oder hat keine Sitzungsunterlagen."
PERSON_UNBEKANNT: Final = "Die Person ist nicht bekannt."
PERSON_INAKTIV: Final = "Die Person ist deaktiviert; bitte zuerst wieder aktivieren."
EINSICHT_UNBEKANNT: Final = "Die zugewiesene Einsicht ist nicht bekannt."
ENDE_VOR_BEGINN: Final = "Das Ende liegt vor dem Beginn."
ENDE_VERGANGEN: Final = "Das Ende liegt in der Vergangenheit."
ZU_LANG: Final = f"Eine Einsicht gilt längstens {HOECHSTDAUER_JAHRE} Jahre; danach bitte neu zuweisen."
VERPFLICHTUNG_ZUKUNFT: Final = "Die Verpflichtung zur Verschwiegenheit muss schon erfolgt sein."
VERPFLICHTUNG_SPAETER: Final = "Die Einsicht beginnt erst nach der Verpflichtung zur Verschwiegenheit."

#: Feld des Vertrags → Feld der Körperschaft mit dem Wert, der „Vorgabe“ bedeutet
REGELFELDER: Final[dict[str, tuple[str, Any]]] = {
    "committees": ("mandate_committees", ""),
    "special_committees": ("mandate_special_committees", ""),
    "local_councils": ("mandate_local_councils", ""),
    "advisory_non_public": ("mandate_advisory_non_public", None),
    "faction_chair": ("mandate_faction_chair", None),
    "grace_days": ("mandate_grace_days", None),
    "substitute_days": ("mandate_substitute_days", None),
}


def sieht_alles_noe(rechte: Any) -> bool:
    """Nichtöffentliche Sitzungen und Vorlagen im ganzen Mandanten: Voraussetzung, um sie anderen zu öffnen."""
    zugriff = als_zugriff(rechte)
    return bool(zugriff.alle_noe_sitzungen and zugriff.alle_noe_vorlagen)


def _nur_mit_noe(kontext: Kontext) -> None:
    if not sieht_alles_noe(kontext.rechte):
        raise CommandError.of(403, "keine-berechtigung", OHNE_NOE)


def gremien_der_koerperschaft(tenant: Any, body: SessionBody) -> Any:
    """Gremien, für die es eine Ausnahme geben kann (mit denen ohne Angabe, wenn es die Standardkörperschaft ist)."""
    return SessionOrganization.objects.filter(body_service.body_q(body), tenant=tenant).exclude(
        organization_type__in=OHNE_EINSICHT
    )


@befehl(REGELN, recht=EINSTELLUNGEN, nur_person=True, bestaetigung=True)
def regeln_speichern(kontext: Kontext) -> HandlerResult:
    """Regeln einer Körperschaft und die Ausnahmen ihrer Gremien; der Inhalt ersetzt beides ganz."""
    _nur_mit_noe(kontext)
    inhalt = kontext.inhalt
    body: SessionBody = kontext.hole(SessionBody, inhalt["body"], meldung=KOERPERSCHAFT_UNBEKANNT, sperren=True)
    geaendert = []
    for name, (feld, vorgabe) in REGELFELDER.items():
        wert = inhalt.get(name, vorgabe)
        if getattr(body, feld) != wert:
            setattr(body, feld, wert)
            geaendert.append(feld)
    if geaendert:
        # Alter und neuer Wert stehen über das Signal der Körperschaft im Prüfprotokoll
        body.save(update_fields=[*geaendert, "updated_at"])
    ausnahmen = {str(a["organization"]): str(a["access"]) for a in inhalt.get("exceptions", ())}
    gremien = {
        str(gremium.pk): gremium
        for gremium in gremien_der_koerperschaft(kontext.tenant, body).select_for_update(of=("self",)).order_by("pk")
    }
    if not ausnahmen.keys() <= gremien.keys():
        raise CommandError.rule(GREMIUM_UNBEKANNT, "exceptions")
    for kennung, gremium in gremien.items():
        stufe = ausnahmen.get(kennung, "")
        if gremium.mandate_access != stufe:
            gremium.mandate_access = stufe
            gremium.save(update_fields=["mandate_access", "updated_at"])
    return kontext.quittung(body)


@befehl(ANWENDUNGEN, recht=EINSTELLUNGEN, nur_person=True, bestaetigung=True)
def anwendungen_zulassen(kontext: Kontext) -> HandlerResult:
    """Abruf mit einem Mandatskonto über freigegebene Anwendungen zulassen oder sperren."""
    aktiv = bool(kontext.inhalt["active"])
    if aktiv:
        _nur_mit_noe(kontext)
    tenant = kontext.tenant
    if tenant.mandate_api_access != aktiv:
        tenant.mandate_api_access = aktiv
        tenant.save(update_fields=["mandate_api_access", "updated_at"])
        kontext.protokoll("update", tenant, mandatskonten_anwendungen="zugelassen" if aktiv else "gesperrt")
    return kontext.quittung(tenant, active=aktiv)


def _spaetestens(beginn: date) -> date:
    """Letzter zulässiger Tag einer Einsicht ab ``beginn``."""
    try:
        return beginn.replace(year=beginn.year + HOECHSTDAUER_JAHRE)
    except ValueError:  # 29. Februar
        return beginn.replace(year=beginn.year + HOECHSTDAUER_JAHRE, day=28)


def _zeitraum(kontext: Kontext) -> tuple[date, date, date]:
    """Beginn, Ende und Verpflichtung geprüft (422 mit dem Feld)."""
    von, bis, verpflichtet = (
        date.fromisoformat(str(kontext.inhalt[feld])) for feld in ("valid_from", "valid_until", "obligation_date")
    )
    heute = timezone.localdate()
    regel = (
        (ENDE_VOR_BEGINN, "valid_until", bis < von),
        (ENDE_VERGANGEN, "valid_until", bis < heute),
        (ZU_LANG, "valid_until", bis > _spaetestens(von)),
        (VERPFLICHTUNG_ZUKUNFT, "obligation_date", verpflichtet > heute),
        (VERPFLICHTUNG_SPAETER, "valid_from", verpflichtet > von),
    )
    for meldung, feld, verletzt in regel:
        if verletzt:
            raise CommandError.rule(meldung, feld)
    return von, bis, verpflichtet


@befehl(ZUWEISEN, recht="konto.rollen_verwalten", nur_person=True, bestaetigung=True)
def einsicht_zuweisen(kontext: Kontext) -> HandlerResult:
    """Befristete Einsicht in einzelne Gremien für eine Person ohne Mandat."""
    _nur_mit_noe(kontext)
    nachweis = kontext.texte("obligation_evidence")["obligation_evidence"]
    von, bis, verpflichtet = _zeitraum(kontext)
    person: SessionPerson = kontext.hole(
        SessionPerson, kontext.inhalt["person"], meldung=PERSON_UNBEKANNT, sperren=True
    )
    if not person.is_active:
        raise CommandError.of(409, "person-inaktiv", PERSON_INAKTIV)
    kennungen = {str(kennung) for kennung in kontext.inhalt["organizations"]}
    gremien = list(
        SessionOrganization.objects.filter(tenant=kontext.tenant, pk__in=kennungen).exclude(
            organization_type__in=OHNE_EINSICHT
        )
    )
    if len(gremien) != len(kennungen):
        raise CommandError.rule(GREMIEN_UNBEKANNT, "organizations")
    einsicht = SessionMandateAccess.objects.create(
        tenant=kontext.tenant,
        person=person,
        valid_from=von,
        valid_until=bis,
        obligation_date=verpflichtet,
        obligation_evidence=nachweis,
        created_by=kontext.session_user,
    )
    einsicht.organizations.set(gremien)
    kontext.protokoll(
        "permissions_changed",
        person,
        zugewiesene_einsicht="zugewiesen",
        gremien=sorted(str(gremium) for gremium in gremien),
        von=von.isoformat(),
        bis=bis.isoformat(),
        verpflichtet_am=verpflichtet.isoformat(),
    )
    mandatsrechte.abgleichen(person.pk)
    return kontext.quittung(einsicht, person=str(person.pk))


@befehl(AUFHEBEN, recht="konto.rollen_verwalten", nur_person=True)
def einsicht_aufheben(kontext: Kontext) -> HandlerResult:
    """Zugewiesene Einsicht sofort aufheben; sie bleibt als Nachweis."""
    einsicht: SessionMandateAccess = kontext.hole(
        SessionMandateAccess.objects.select_related("person"),
        kontext.inhalt["access"],
        meldung=EINSICHT_UNBEKANNT,
        sperren=True,
        tenant=kontext.tenant,
    )
    if einsicht.revoked_at is not None:
        return kontext.quittung(einsicht, status="unveraendert")
    einsicht.revoked_at = timezone.now()
    einsicht.save(update_fields=["revoked_at"])
    kontext.protokoll(
        "permissions_changed", einsicht.person, zugewiesene_einsicht="aufgehoben", bis=einsicht.valid_until.isoformat()
    )
    mandatsrechte.abgleichen(einsicht.person_id)
    return kontext.quittung(einsicht, status="aufgehoben", person=str(einsicht.person_id))
