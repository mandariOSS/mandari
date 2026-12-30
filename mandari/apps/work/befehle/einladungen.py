# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zugang zur Organisation als Befehle (Issue #1590): Einladungen, Gastzugänge und die Selbstregistrierung.

- Mitglied einladen, Einladung erneut senden oder zurückziehen, Einladung annehmen.
- Gast einladen (mit Freigaben von Dokumenten und Ordnern) und die Zugangs-Mail erneut senden.
- Offene Registrierungsanfragen freischalten oder ablehnen, Einstellungen der Selbstregistrierung.

Die Fachregeln (Mitglieder- und Gast-Limit, keine Rechteausweitung über Einladungen und Standardrolle, nur das
eingeladene Konto nimmt an) stehen unverändert in ``apps/work/organization/services.py``. Mitgliedschaften und
Einladungen schreibt dort die Mandantenverwaltung (``apps.tenants.schreiben``).

Eine Einladung annehmen kann nur, wer noch nicht Mitglied ist; der Befehl gilt deshalb ohne Mitgliedschaft
(``ohne_mitgliedschaft``): Das Token der Einladung und das angemeldete Konto mit der eingeladenen Adresse genügen.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from apps.common.params import uuid_param
from hub.commands import CommandError, HandlerResult

from ..organization import selectors, services
from . import Kontext, befehl
from ._dienste import dienstfehler
from .mitglieder import rueckkehr_mit_verwaltungsrechten

EINLADEN: Final = "work.invitation.create"
ERNEUT_SENDEN: Final = "work.invitation.resend"
ZURUECKZIEHEN: Final = "work.invitation.cancel"
ANNEHMEN: Final = "work.invitation.accept"
GAST_EINLADEN: Final = "work.guest.invite"
GAST_ZUGANG_SENDEN: Final = "work.guest.resend_access"
FREISCHALTEN: Final = "work.membership.approve_registration"
ABLEHNEN: Final = "work.membership.reject_registration"
REGISTRIERUNG: Final = "work.organization.configure_registration"

#: Ergebnis einer Annahme in der Quittung
BEIGETRETEN: Final = "beigetreten"
SCHON_MITGLIED: Final = "schon-mitglied"

EINLADUNG_UNBEKANNT: Final = "Die Einladung ist nicht bekannt."
ANNAHME_UNBEKANNT: Final = "Einladung nicht gefunden."
NICHT_MEHR_GUELTIG: Final = "Diese Einladung ist nicht mehr gültig."
GAST_UNBEKANNT: Final = "Der Gastzugang ist nicht bekannt."
ANFRAGE_UNBEKANNT: Final = "Die Registrierungsanfrage ist nicht bekannt."
#: Sätze der Seiten bei fehlender oder ungültiger Adresse
EMAIL_FEHLT: Final = "Bitte geben Sie eine E-Mail-Adresse ein."
EMAIL_UNGUELTIG: Final = "Bitte geben Sie eine gültige E-Mail-Adresse ein."

#: Längste Nachricht an Gäste beim erneuten Senden (wie bisher auf der Seite)
MAX_GAST_NACHRICHT: Final = 500
#: Längste Begründung einer Ablehnung (wie bisher im Dienst)
MAX_BEGRUENDUNG: Final = services.REJECTION_REASON_MAX_LENGTH


def _email(kontext: Kontext) -> str:
    return str(kontext.inhalt.get("email", "")).strip().lower()


def _kennungen(kontext: Kontext, feld: str) -> list[str]:
    return [str(kennung) for kennung in kontext.inhalt.get(feld, [])]


def _offene_einladung(kontext: Kontext) -> Any:
    from apps.tenants.models import UserInvitation

    offen = UserInvitation.objects.filter(accepted_at__isnull=True)
    return kontext.hole(offen, kontext.inhalt["invitation"], meldung=EINLADUNG_UNBEKANNT, sperren=True)


def _offene_anfrage(kontext: Kontext) -> Any:
    from apps.tenants.models import Membership

    anfragen = Membership.objects.select_related("user", "organization").filter(
        is_active=False, registration_requested_at__isnull=False
    )
    return kontext.hole(anfragen, kontext.inhalt["membership"], meldung=ANFRAGE_UNBEKANNT)


def _mit_verwaltungsrechten(inhalt: Mapping[str, Any], mandant: str) -> bool:
    """
    Bekommt die eingeladene Person Rechte, mit denen sie die Organisation verwaltet? Das ist ein heikler Schritt. Eine
    deaktivierte Mitgliedschaft lebt mit ihren bisherigen Rechten wieder auf, gleich welche Rollen der Befehl nennt.
    """
    kennungen = [kennung for kennung in map(uuid_param, map(str, inhalt.get("roles", ()))) if kennung]
    if kennungen and selectors.verwaltende_rollen(kennungen).exists():
        return True
    konto = selectors.find_user_by_email(str(inhalt.get("email", "")).strip())
    return konto is not None and selectors.mitgliedschaft_verwaltet(mandant, user=konto, is_active=False)


@befehl(EINLADEN, recht="members.invite", nur_person=True, bestaetigung=_mit_verwaltungsrechten)
def einladen(kontext: Kontext) -> HandlerResult:
    """
    Mitglied per Mail einladen. Hat die Adresse schon eine deaktivierte Mitgliedschaft, wird sie reaktiviert bzw. eine
    offene Registrierungsanfrage freigeschaltet; die Quittung nennt dann die Mitgliedschaft.
    """
    email = _email(kontext)
    if not email:
        raise CommandError.rule(EMAIL_FEHLT, "email")
    with dienstfehler():
        ergebnis = services.invite_member_result(
            kontext.organization,
            kontext.person,
            email,
            _kennungen(kontext, "roles"),
            str(kontext.inhalt.get("message", "")).strip(),
        )
    return kontext.quittung(ergebnis.target, result=ergebnis.kind, mail=ergebnis.mail_sent)


@befehl(ERNEUT_SENDEN, recht="members.invite", nur_person=True)
def erneut_senden(kontext: Kontext) -> HandlerResult:
    """Offene Einladung mit neuem Link erneut mailen; der Link der ersten Mail wird ungültig."""
    einladung = _offene_einladung(kontext)
    with dienstfehler():
        services.resend_invitation(kontext.organization, einladung)
    return kontext.quittung(einladung)


@befehl(ZURUECKZIEHEN, recht="members.invite", nur_person=True)
def zurueckziehen(kontext: Kontext) -> HandlerResult:
    """Offene Einladung zurückziehen."""
    einladung = _offene_einladung(kontext)
    quittung = kontext.quittung(einladung)
    services.cancel_invitation(einladung)
    return quittung


@befehl(ANNEHMEN, ohne_mitgliedschaft=True)
def annehmen(kontext: Kontext) -> HandlerResult:
    """Einladung mit dem Token aus der Mail annehmen; nur das Konto mit der eingeladenen Adresse."""
    einladung = selectors.find_invitation_by_token(str(kontext.inhalt["token"]))
    if einladung is None or einladung.organization_id != kontext.organization.pk:
        raise CommandError.of(404, "nicht-gefunden", ANNAHME_UNBEKANNT)
    if not einladung.is_valid:
        raise CommandError.rule(NICHT_MEHR_GUELTIG, "token")
    with dienstfehler():
        meldung = services.accept_invitation(einladung, kontext.person)
    ergebnis = SCHON_MITGLIED if meldung == services.ALREADY_MEMBER_MESSAGE else BEIGETRETEN
    return kontext.quittung(einladung, result=ergebnis)


@befehl(GAST_EINLADEN, recht="guests.invite", nur_person=True)
def gast_einladen(kontext: Kontext) -> HandlerResult:
    """Gastzugang einrichten, optional mit Freigaben von Dokumenten und Ordnern, und die Zugangs-Mail senden."""
    email = _email(kontext)
    if not email or "@" not in email:
        raise CommandError.rule(EMAIL_UNGUELTIG, "email")
    with dienstfehler():
        ergebnis = services.invite_guest(
            kontext.organization,
            kontext.membership,
            email=email,
            note=str(kontext.inhalt.get("message", "")).strip(),
            share_level=str(kontext.inhalt.get("share_level", "view")),
            document_ids=_kennungen(kontext, "documents"),
            folder_ids=_kennungen(kontext, "folders"),
            allow_download=bool(kontext.inhalt.get("allow_download", True)),
        )
    from apps.tenants.models import Membership

    # Die eben angelegte Gast-Mitgliedschaft (der Dienst nennt sie nicht); das Konto findet er wie beim Einladen
    konto = selectors.find_user_by_email(email)
    gast = (
        Membership.objects.filter(organization=kontext.organization, user=konto, is_guest=True).first()
        if konto is not None
        else None
    )
    bezug = gast if gast is not None else kontext.organization
    return kontext.quittung(bezug, documents=ergebnis.shared_documents, folders=ergebnis.shared_folders)


@befehl(GAST_ZUGANG_SENDEN, recht="guests.invite", nur_person=True)
def gast_zugang_senden(kontext: Kontext) -> HandlerResult:
    """Zugangs-Mail eines aktiven Gastes erneut senden (frischer Passwort-Link bzw. Direktlink)."""
    from apps.tenants.models import Membership

    gaeste = Membership.objects.select_related("user").filter(is_guest=True, is_active=True)
    gast = kontext.hole(gaeste, kontext.inhalt["membership"], meldung=GAST_UNBEKANNT)
    nachricht = str(kontext.inhalt.get("message", "")).strip()[:MAX_GAST_NACHRICHT]
    services.resend_guest_access(kontext.organization, gast, kontext.person, note=nachricht)
    return kontext.quittung(gast)


@befehl(FREISCHALTEN, recht="members.invite", nur_person=True, bestaetigung=rueckkehr_mit_verwaltungsrechten)
def freischalten(kontext: Kontext) -> HandlerResult:
    """Offene Registrierungsanfrage freischalten und die Person per Mail informieren."""
    anfrage = _offene_anfrage(kontext)
    with dienstfehler():
        mail = services.approve_registration(anfrage, actor=kontext.membership)
    return kontext.quittung(anfrage, mail=bool(mail))


@befehl(ABLEHNEN, recht="members.invite", nur_person=True)
def ablehnen(kontext: Kontext) -> HandlerResult:
    """Offene Registrierungsanfrage ablehnen, optional mit Begründung an die Person."""
    anfrage = _offene_anfrage(kontext)
    kennung = anfrage.pk
    _name, mail = services.reject_registration(anfrage, reason=str(kontext.inhalt.get("reason", "")))
    return HandlerResult(reference=str(kennung), aggregate_id=kennung, data={"mail": bool(mail)})


@befehl(REGISTRIERUNG, recht="organization.edit", nur_person=True)
def registrierung_einstellen(kontext: Kontext) -> HandlerResult:
    """Selbstregistrierung ein- oder ausschalten, Freischaltung, erlaubte Domains und Standardrolle."""
    inhalt = kontext.inhalt
    domains = [str(domain) for domain in inhalt.get("email_domains", [])]
    standardrolle = str(inhalt["default_role"]) if inhalt.get("default_role") else ""
    with dienstfehler(feld="default_role"):
        services.save_registration_settings(
            kontext.organization,
            actor=kontext.membership,
            enabled=bool(inhalt["registration_enabled"]),
            auto_approve=bool(inhalt["auto_approve"]),
            domains_text="\n".join(domains),
            default_role_id=standardrolle,
        )
    organisation = kontext.organization
    kontext.protokoll(
        "update",
        organisation,
        beschreibung="Selbstregistrierung",
        registrierung=organisation.registration_enabled,
        freischaltung_automatisch=organisation.registration_auto_approve,
        domains=len(organisation.registration_email_domains or []),
        standardrolle=str(organisation.registration_default_role_id or ""),
    )
    return kontext.quittung(organisation)
