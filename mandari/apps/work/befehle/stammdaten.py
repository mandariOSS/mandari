# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Stammdaten der Organisation als Befehle (Issue #1590): Einstellungen › Allgemein.

- ``work.organization.update``: Name, Beschreibung, Farben und Logo. Das Logo geht als Anlage des Befehls mit (über die
  Schnittstelle als Teil ``attachment`` einer Anfrage mit ``multipart/form-data``); ``remove_logo`` entfernt es.
- ``work.organization.update_contact``: Kontaktdaten (E-Mail, Telefon, Website, Adresse).
- ``work.organization.assign_parties``: stillgelegt. Die Parteizugehörigkeit legt allein die Plattform fest
  (mandari-Admin, Bereitstellung aus dem ERP); der Befehl lehnt jeden Aufruf, der die Rechteprüfung besteht, mit 403
  ab. Das Schema ``v1`` bleibt für das Journal bestehen.
- ``work.organization.update_security``: Zwei-Faktor-Pflicht für alle Mitglieder (Anmeldesicherheit, Issue #1230).
- ``work.organization.update_discoverability``: in der Suche der eigenen Partei auffindbar oder ausgetragen (Teilen mit
  anderen Organisationen, Issue #582); über den Kurznamen bleibt die Organisation erreichbar.
- ``work.organization.update_trash_retention``: Papierkorb nach 30 oder 90 Tagen automatisch leeren oder nie (Issue
  #1820); eine kürzere Frist gilt ab der Änderung (``Organization.papierkorb_frist_setzen``).

Rechte wie auf der Seite: Sie zu öffnen braucht „Organisation ansehen“, jede Änderung „Organisationseinstellungen
bearbeiten“; fehlt es, kommt 403 mit dem Satz der Seite. Die Regeln stehen unverändert in den Diensten
(``apps/work/organization/services.py``); ihre Hindernisse kommen mit demselben Satz zurück. Die Spalten der Organisation
schreibt die Mandantenverwaltung (``apps.tenants.schreiben``).
"""

from __future__ import annotations

from typing import Final

from hub.commands import HandlerResult

from ..organization import services
from . import Kontext, befehl, formulare
from ._dienste import dienstfehler, text, verweigert

ALLGEMEIN: Final = "work.organization.update"
KONTAKT: Final = "work.organization.update_contact"
PARTEIEN: Final = "work.organization.assign_parties"
SICHERHEIT: Final = "work.organization.update_security"
VERSCHLUESSELUNG: Final = "work.organization.configure_encryption"
AUFFINDBAR: Final = "work.organization.update_discoverability"
PAPIERKORB: Final = "work.organization.update_trash_retention"

#: Recht, die Seite zu öffnen; jede Änderung prüft dazu „Organisationseinstellungen bearbeiten“
SEITE: Final = "organization.view"
BEARBEITEN: Final = "organization.edit"
#: Satz der Seite bei fehlendem Recht (``OrganizationSettingsView``)
KEIN_BEARBEITEN: Final = "Keine Berechtigung zum Bearbeiten."
#: Satz, mit dem der stillgelegte Befehl ``work.organization.assign_parties`` jeden Aufruf ablehnt
PARTEIEN_ZENTRAL: Final = "Die Parteizugehörigkeit legt der mandari-Support fest."


def _darf_bearbeiten(kontext: Kontext) -> None:
    if not kontext.darf(BEARBEITEN):
        raise verweigert(KEIN_BEARBEITEN)


@befehl(ALLGEMEIN, recht=SEITE)
def allgemein(kontext: Kontext) -> HandlerResult:
    """Name, Beschreibung, Farben und Logo; fehlende oder ungültige Farben lassen die bisherigen stehen."""
    _darf_bearbeiten(kontext)
    organisation = kontext.organization
    inhalt = kontext.inhalt
    logo = formulare.dateien(kontext, "logo")
    with dienstfehler(feld="name"):
        services.update_general_settings(
            organisation,
            name=text(inhalt, "name", organisation.name),
            description=text(inhalt, "description", organisation.description),
            primary_color=text(inhalt, "primary_color"),
            secondary_color=text(inhalt, "secondary_color"),
            logo=logo[0] if logo else None,
            remove_logo=bool(inhalt.get("remove_logo", False)),
        )
    kontext.protokoll("update", organisation, bereich="allgemein", logo=bool(organisation.logo))
    return kontext.quittung(organisation)


@befehl(KONTAKT, recht=SEITE)
def kontakt(kontext: Kontext) -> HandlerResult:
    """Kontaktdaten; nur die genannten Felder ändern sich."""
    _darf_bearbeiten(kontext)
    organisation = kontext.organization
    inhalt = kontext.inhalt
    with dienstfehler():
        services.update_contact_settings(
            organisation,
            contact_email=text(inhalt, "contact_email", organisation.contact_email),
            contact_phone=text(inhalt, "contact_phone", organisation.contact_phone),
            website=text(inhalt, "website", organisation.website),
            address=text(inhalt, "address", organisation.address),
        )
    kontext.protokoll("update", organisation, bereich="kontakt")
    return kontext.quittung(organisation)


@befehl(PARTEIEN, recht=SEITE)
def parteien(kontext: Kontext) -> HandlerResult:
    """
    Stillgelegt: Eine Organisation wählt ihre Parteien nicht selbst und sieht keine anderen Parteien der Plattform.

    Über die Parteien tauschen Organisationen künftig Dokumente aus; wer sich selbst einer Partei zuordnen könnte,
    käme an deren Austausch. Die Zuordnung pflegt deshalb nur die Plattform (mandari-Admin, Bereitstellung aus dem
    ERP). Wer die Rechteprüfung des Befehls besteht, erhält immer 403, auch die Verwaltung der Organisation.
    """
    raise verweigert(PARTEIEN_ZENTRAL)


@befehl(SICHERHEIT, recht=SEITE, nur_person=True, bestaetigung=True)
def sicherheit(kontext: Kontext) -> HandlerResult:
    """Zwei-Faktor-Pflicht für alle Mitglieder und Leerlauf-Grenze für Verwaltungsrechte (``apps.accounts.leerlauf``)."""
    _darf_bearbeiten(kontext)
    organisation = kontext.organization
    pflicht = bool(kontext.inhalt["require_2fa"])
    services.update_sign_in_security(
        organisation, required=pflicht, idle_minutes=kontext.inhalt.get("admin_idle_minutes")
    )
    kontext.protokoll(
        "update",
        organisation,
        bereich="sicherheit",
        zwei_faktor_pflicht=pflicht,
        verwaltung_abmelden_minuten=organisation.admin_idle_minutes,
    )
    return kontext.quittung(organisation, require_2fa=pflicht)


@befehl(VERSCHLUESSELUNG, recht=SEITE, nur_person=True, bestaetigung=True)
def verschluesselung(kontext: Kontext) -> HandlerResult:
    """
    Ende-zu-Ende-Verschlüsselung der Kommentare ein- oder ausschalten (Issue #1697). Eingeschaltet nimmt mandari
    Kommentare an Aufgaben und Dokumenten sowie Beiträge der Diskussion in der Sitzungsvorbereitung nur noch als
    Chiffrat aus dem Browser an; schon gespeicherte bleiben, wie sie sind.
    """
    from ..e2e import dienste as e2e_dienste

    _darf_bearbeiten(kontext)
    an = bool(kontext.inhalt["e2e_comments"])
    raum = e2e_dienste.setze_aktiv(kontext.organization, an)
    kontext.protokoll("update", kontext.organization, bereich="verschluesselung", ende_zu_ende=an)
    return kontext.quittung(kontext.organization, e2e_comments=raum.aktiv)


@befehl(AUFFINDBAR, recht=SEITE, nur_person=True)
def auffindbar(kontext: Kontext) -> HandlerResult:
    """In der Suche der eigenen Partei (Teilen mit anderen Organisationen) auffindbar sein oder nicht."""
    _darf_bearbeiten(kontext)
    organisation = kontext.organization
    gelistet = bool(kontext.inhalt["discoverable"])
    services.update_party_search(organisation, listed=gelistet)
    kontext.protokoll("update", organisation, bereich="parteisuche", auffindbar=gelistet)
    return kontext.quittung(organisation, discoverable=gelistet)


@befehl(PAPIERKORB, recht=SEITE, nur_person=True)
def papierkorb(kontext: Kontext) -> HandlerResult:
    """Frist, nach der gelöschte Dokumente im Papierkorb endgültig gelöscht werden (30, 90 Tage oder nie)."""
    _darf_bearbeiten(kontext)
    organisation = kontext.organization
    tage = kontext.inhalt["days"]
    geaendert, bisher = services.update_trash_retention(organisation, days=tage)
    if geaendert:
        kontext.protokoll("update", organisation, bereich="papierkorb", tage=tage, bisher=bisher)
    return kontext.quittung(organisation, days=tage)
