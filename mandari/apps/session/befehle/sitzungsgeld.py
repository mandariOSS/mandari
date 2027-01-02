# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungsgeld als Befehle, Stammdaten (Issue #1589, Befehlsschicht #1588), Recht „Sitzungsgeld verwalten“.

- **Sätze je Gremium und Funktion:** ``session.allowance_rate.save`` (anlegen oder ändern) und ``.delete``.
- **Auftraggeberkonto der Kommune für den SEPA-Export:** ``session.sepa_debtor.save``; im Prüfprotokoll nur die
  geänderten Felder, die IBAN gekürzt.
- **Monatspauschalen:** ``session.monthly_rate.create``, ``.update`` und ``.delete`` (gelöscht nur, solange nichts
  abgerechnet ist; sonst deaktivieren).
- **Zuordnung einer Pauschale zu einer Person:** ``session.monthly_rate.assign`` und ``.unassign``.

Beträge kommen als Text wie auf der Seite („12,50“ oder „12.50“) und gehen durch ``allowance_service.parse_amount``.
Die Abrechnung selbst (erzeugen, freigeben, stornieren, exportieren) mit Vier-Augen-Prinzip folgt als eigener Schritt.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any, Final

from django.db.models import ProtectedError

from apps.common.feldverschluesselung import filtern
from hub.commands import CommandError, HandlerResult

from ..models import (
    SessionAllowanceRate,
    SessionMonthlyRate,
    SessionOrganization,
    SessionPerson,
    SessionPersonMonthlyRate,
    SessionTenant,
)
from ..services import allowance_service
from . import Kontext, befehl

SATZ_SETZEN: Final = "session.allowance_rate.save"
SATZ_LOESCHEN: Final = "session.allowance_rate.delete"
AUFTRAGGEBER_SETZEN: Final = "session.sepa_debtor.save"
PAUSCHALE_ANLEGEN: Final = "session.monthly_rate.create"
PAUSCHALE_AENDERN: Final = "session.monthly_rate.update"
PAUSCHALE_LOESCHEN: Final = "session.monthly_rate.delete"
ZUORDNEN: Final = "session.monthly_rate.assign"
ZUORDNUNG_LOESCHEN: Final = "session.monthly_rate.unassign"
RECHT: Final = "manage_allowances"

#: Höchstbetrag einer Monatspauschale (wie auf der Seite)
MAX_MONATSPAUSCHALE: Final = Decimal("99999")
GREMIUM_UNBEKANNT: Final = "Das Gremium ist nicht bekannt."
SATZ_UNBEKANNT: Final = "Der Entschädigungssatz ist nicht bekannt."
PAUSCHALE_UNBEKANNT: Final = "Pauschale nicht gefunden."
ZUORDNUNG_UNBEKANNT: Final = "Zuordnung nicht gefunden."
PERSON_ODER_PAUSCHALE: Final = "Bitte Person und Pauschale auswählen."
SATZ_BETRAG: Final = (
    "Ungültiger Betrag für den Entschädigungssatz: bitte einen Betrag von 0,00 bis 999.999,99 € mit höchstens zwei "
    "Nachkommastellen angeben."
)
PAUSCHALE_BETRAG: Final = (
    "Bitte Bezeichnung und gültigen Betrag angeben (0,00 bis 99.999,00 € mit höchstens zwei Nachkommastellen)."
)
PAUSCHALE_IN_GEBRAUCH: Final = (
    "Diese Pauschale wurde bereits abgerechnet und kann nicht gelöscht werden — bitte stattdessen deaktivieren "
    "(Bearbeiten, Haken bei „Aktiv“ entfernen)."
)
IBAN_UNGUELTIG: Final = "Die IBAN des Auftraggeberkontos ist ungültig (Format oder Prüfziffer) – nichts gespeichert."
BIC_UNGUELTIG: Final = "Die BIC des Auftraggeberkontos ist ungültig (8 oder 11 Zeichen) – nichts gespeichert."
#: Felder des Auftraggeberkontos und ihre Namen im Protokoll
AUFTRAGGEBER_PROTOKOLL: Final = {
    "debtor_name": "auftraggeberkonto_inhaber",
    "debtor_iban": "auftraggeberkonto_iban",
    "debtor_bic": "auftraggeberkonto_bic",
}


# =============================================================================
# Sätze je Gremium und Funktion
# =============================================================================


@befehl(SATZ_SETZEN, recht="sitzungsgeld.saetze_verwalten")
def satz_setzen(kontext: Kontext) -> HandlerResult:
    """Satz für Gremium und Funktion anlegen oder ändern."""
    inhalt = kontext.inhalt
    gremium = kontext.hole(SessionOrganization, inhalt["organization"], meldung=GREMIUM_UNBEKANNT)
    rolle = str(inhalt.get("role", "member"))
    if rolle not in {wert for wert, _ in SessionAllowanceRate._meta.get_field("role").choices or ()}:
        raise CommandError.rule("Diese Funktion gibt es nicht.", "role")
    betrag = allowance_service.parse_amount(inhalt["amount"])
    if betrag is None:
        raise CommandError.rule(SATZ_BETRAG, "amount")
    satz, _ = SessionAllowanceRate.objects.update_or_create(
        organization=gremium, role=rolle, defaults={"amount": betrag}
    )
    return kontext.quittung(satz, betrag=allowance_service.csv_amount(betrag))


@befehl(SATZ_LOESCHEN, recht="sitzungsgeld.saetze_verwalten")
def satz_loeschen(kontext: Kontext) -> HandlerResult:
    """Satz löschen; danach gilt der Standardsatz des Gremiums."""
    satz = kontext.hole(
        SessionAllowanceRate,
        kontext.inhalt["allowance_rate"],
        meldung=SATZ_UNBEKANNT,
        sperren=True,
        organization__tenant=kontext.tenant,
    )
    quittung = kontext.quittung(satz)
    satz.delete()
    return quittung


# =============================================================================
# Auftraggeberkonto
# =============================================================================


@befehl(AUFTRAGGEBER_SETZEN, recht="sitzungsgeld.saetze_verwalten", nur_person=True)
def auftraggeber_setzen(kontext: Kontext) -> HandlerResult:
    """Auftraggeberkonto der Kommune speichern; IBAN mit Prüfziffer, BIC nach ISO 9362."""
    werte = auftraggeber_aus(kontext.inhalt)
    tenant = SessionTenant.objects.select_for_update().get(pk=kontext.tenant.pk)
    einstellungen = tenant.settings or {}
    vorher = dict(einstellungen.get("allowances", {}))
    einstellungen.setdefault("allowances", {}).update(werte)
    tenant.settings = einstellungen
    tenant.save(update_fields=["settings", "updated_at"])
    aenderungen = _auftraggeber_aenderungen(vorher, einstellungen["allowances"])
    if aenderungen:
        kontext.protokoll("update", tenant, **aenderungen)
    return HandlerResult(reference=str(tenant.pk), data={"geaendert": sorted(aenderungen)})


def auftraggeber_aus(daten: Mapping[str, Any]) -> dict[str, str]:
    """Auftraggeberkonto aus Formular oder Befehl, bereinigt; ungültige IBAN oder BIC: 422."""
    werte = {
        "debtor_name": str(daten.get("debtor_name") or "").strip()[:70],
        "debtor_iban": allowance_service.normalize_account_code(daten.get("debtor_iban"))[:34],
        "debtor_bic": allowance_service.normalize_account_code(daten.get("debtor_bic"))[:11],
    }
    if werte["debtor_iban"] and not allowance_service.valid_iban(werte["debtor_iban"]):
        raise CommandError.rule(IBAN_UNGUELTIG, "debtor_iban")
    if werte["debtor_bic"] and not allowance_service.valid_bic(werte["debtor_bic"]):
        raise CommandError.rule(BIC_UNGUELTIG, "debtor_bic")
    return werte


def _gekuerzt(iban: str) -> str:
    """IBAN im Protokoll gekürzt: Länderkennung mit Prüfziffern und die letzten vier Stellen."""
    if not iban:
        return ""
    return f"{iban[:4]} … {iban[-4:]}" if len(iban) > 8 else "…"


def _auftraggeber_aenderungen(vorher: Mapping[str, Any], nachher: Mapping[str, Any]) -> dict[str, Any]:
    aenderungen: dict[str, Any] = {}
    for feld, name in AUFTRAGGEBER_PROTOKOLL.items():
        alt, neu = str(vorher.get(feld) or ""), str(nachher.get(feld) or "")
        if alt == neu:
            continue
        if feld == "debtor_iban":
            alt, neu = _gekuerzt(alt), _gekuerzt(neu)
            if alt == neu:
                # Geändert hat sich nur der gekürzte Mittelteil: im Protokoll trotzdem erkennbar machen
                neu = f"{neu} (geändert)"
        aenderungen[name] = {"alt": alt, "neu": neu}
    return aenderungen


# =============================================================================
# Monatspauschalen
# =============================================================================


@befehl(PAUSCHALE_ANLEGEN, recht="sitzungsgeld.saetze_verwalten")
def pauschale_anlegen(kontext: Kontext) -> HandlerResult:
    """Pauschale im Katalog anlegen (aktiv)."""
    return _pauschale_speichern(kontext, None)


@befehl(PAUSCHALE_AENDERN, recht="sitzungsgeld.saetze_verwalten")
def pauschale_aendern(kontext: Kontext) -> HandlerResult:
    """
    Pauschale ändern; ``is_active: false`` deaktiviert sie (nicht mehr abgerechnet). Bereits erzeugte Posten behalten
    ihren Betrag; die jährliche Anpassung ändert den Betrag der vorhandenen Pauschale.
    """
    pauschale = kontext.hole(
        SessionMonthlyRate, kontext.inhalt["monthly_rate"], meldung=PAUSCHALE_UNBEKANNT, sperren=True
    )
    return _pauschale_speichern(kontext, pauschale)


@befehl(PAUSCHALE_LOESCHEN, recht="sitzungsgeld.saetze_verwalten")
def pauschale_loeschen(kontext: Kontext) -> HandlerResult:
    """Pauschale löschen, nur solange nichts abgerechnet ist (sonst 409: deaktivieren)."""
    pauschale = kontext.hole(
        SessionMonthlyRate, kontext.inhalt["monthly_rate"], meldung=PAUSCHALE_UNBEKANNT, sperren=True
    )
    if pauschale.allowances.exists():
        raise CommandError.of(409, "pauschale-abgerechnet", PAUSCHALE_IN_GEBRAUCH)
    quittung = kontext.quittung(pauschale)
    kontext.protokoll("delete", pauschale)
    try:
        pauschale.delete()
    except ProtectedError:
        raise CommandError.of(409, "pauschale-abgerechnet", PAUSCHALE_IN_GEBRAUCH) from None
    return quittung


def _pauschale_speichern(kontext: Kontext, pauschale: SessionMonthlyRate | None) -> HandlerResult:
    inhalt = kontext.inhalt
    name = str(inhalt.get("name", getattr(pauschale, "name", ""))).strip()[:200]
    betrag = (
        allowance_service.parse_amount(inhalt["amount"], maximum=MAX_MONATSPAUSCHALE)
        if "amount" in inhalt
        else getattr(pauschale, "amount", None)
    )
    if not name or betrag is None:
        raise CommandError.rule(PAUSCHALE_BETRAG, "amount" if name else "name")
    werte: dict[str, Any] = {
        "name": name,
        "amount": betrag,
        "legal_basis": str(inhalt.get("legal_basis", getattr(pauschale, "legal_basis", ""))).strip()[:200],
        # Neu angelegt ist eine Pauschale aktiv; beim Ändern entscheidet is_active
        "is_active": True if pauschale is None else bool(inhalt.get("is_active", pauschale.is_active)),
    }
    # Der Name ist verschlüsselt (#1695): verglichen wird nach dem Laden
    doppelt = filtern(SessionMonthlyRate.objects.filter(tenant=kontext.tenant, is_active=True), name__iexact=name)
    if pauschale is not None:
        doppelt = doppelt.exclude(pk=pauschale.pk)
    if werte["is_active"] and doppelt.exists():
        raise CommandError.rule(
            f"Eine aktive Pauschale „{name}“ gibt es bereits – bitte dort den Betrag ändern oder sie vorher deaktivieren.",
            "name",
        )
    if pauschale is None:
        pauschale = SessionMonthlyRate.objects.create(tenant=kontext.tenant, **werte)
        aktion = "create"
    else:
        for feld, wert in werte.items():
            setattr(pauschale, feld, wert)
        pauschale.save()
        aktion = "update"
    kontext.protokoll(aktion, pauschale, pauschale=name, betrag=str(betrag), aktiv=werte["is_active"])
    return kontext.quittung(pauschale, aktiv=werte["is_active"])


# =============================================================================
# Zuordnung zu Personen
# =============================================================================


@befehl(ZUORDNEN, recht=RECHT)
def zuordnen(kontext: Kontext) -> HandlerResult:
    """Pauschale einer Person zuordnen (mit optionalem Zeitraum); eine vorhandene Zuordnung ändert sich."""
    inhalt = kontext.inhalt
    person = SessionPerson.objects.filter(tenant=kontext.tenant, pk=inhalt["person"]).first()
    pauschale = SessionMonthlyRate.objects.filter(tenant=kontext.tenant, pk=inhalt["monthly_rate"]).first()
    if person is None or pauschale is None:
        raise CommandError.rule(PERSON_ODER_PAUSCHALE, "person" if person is None else "monthly_rate")
    zuordnung, neu = SessionPersonMonthlyRate.objects.update_or_create(
        person=person,
        rate=pauschale,
        defaults={"start_date": inhalt.get("start_date") or None, "end_date": inhalt.get("end_date") or None},
    )
    kontext.protokoll("create" if neu else "update", zuordnung, person=person.display_name, pauschale=pauschale.name)
    return kontext.quittung(zuordnung)


@befehl(ZUORDNUNG_LOESCHEN, recht=RECHT)
def zuordnung_loeschen(kontext: Kontext) -> HandlerResult:
    """Zuordnung entfernen; bereits abgerechnete Monate bleiben bestehen."""
    zuordnung = kontext.hole(
        SessionPersonMonthlyRate.objects.select_related("person", "rate"),
        kontext.inhalt["assignment"],
        meldung=ZUORDNUNG_UNBEKANNT,
        sperren=True,
        person__tenant=kontext.tenant,
    )
    quittung = kontext.quittung(zuordnung)
    kontext.protokoll("delete", zuordnung, person=zuordnung.person.display_name, pauschale=zuordnung.rate.name)
    zuordnung.delete()
    return quittung
