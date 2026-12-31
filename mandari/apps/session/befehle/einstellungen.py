# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einstellungen des Mandanten als Befehle (Issue #1589, Befehlsschicht #1588), Recht „Einstellungen verwalten“.

- **Allgemein:** Erinnerungen (``session.reminder_settings.save``), Zwei-Faktor-Pflicht
  (``session.two_factor_policy.save``) und Umsetzungsstand im Bürgerportal (``session.implementation_tracking.save``).
- **Bürgerportal und OParl:** veröffentlichen oder mit einer der drei Möglichkeiten beenden
  (``session.portal_publication.save``), Schnittstelle freischalten oder sperren (``session.oparl_access.save``) und die
  Lizenz der offenen Daten (``session.oparl_license.save``). Die Regeln bleiben in ``services.portal_publication`` und
  ``services.oparl_access``; sie sperren die Zeile des Mandanten und schreiben das Prüfprotokoll selbst, der Befehl
  ergänzt den Weg.
- **Datenschutz:** Fristen, Hinweisseite und Lesezugriffe (``session.privacy_settings.save``) und der Löschlauf
  (``session.privacy_purge.run``, auch als Probelauf) über ``services.privacy_service``.
- **Einreichungs-Zugänge:** anlegen, erneuern und zurückziehen (``session.api_token.create``, ``.renew``, ``.revoke``).
  Das Token erzeugt der Aufrufer, gespeichert wird nur sein Hash: Quittungen bleiben gespeichert und nennen nie ein
  Geheimnis. Erneuern behält den Zugang und damit die Zuordnung seiner Einreichungen (Issue #542).

Einstellungen sind Verwaltungsdaten des Mandanten (``intern``). Quittungen nennen den Stand als Code
(``status``) und Zahlen, nie Inhalte.
"""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Any, Final

from django.utils import timezone

from hub.commands import CommandError, HandlerResult
from hub.commands.channel import current_channel

from .. import hub_events
from ..models import SessionAPIToken, SessionTenant
from ..services import application_service, oparl_access, portal_publication, privacy_service
from . import MANDANT_UNBEKANNT, Kontext, befehl

ERINNERUNGEN: Final = "session.reminder_settings.save"
ZWEI_FAKTOR: Final = "session.two_factor_policy.save"
UMSETZUNGSSTAND: Final = "session.implementation_tracking.save"
BUERGERPORTAL: Final = "session.portal_publication.save"
OPARL_SCHNITTSTELLE: Final = "session.oparl_access.save"
LIZENZ: Final = "session.oparl_license.save"
DATENSCHUTZ: Final = "session.privacy_settings.save"
LOESCHLAUF: Final = "session.privacy_purge.run"
ZUGANG_ANLEGEN: Final = "session.api_token.create"
ZUGANG_ZURUECKZIEHEN: Final = "session.api_token.revoke"
ZUGANG_ERNEUERN: Final = "session.api_token.renew"
GELTUNGSBEREICH: Final = "session.scoped_permissions.save"
RECHT: Final = "manage_settings"

#: Stand in der Quittung
UNVERAENDERT: Final = "unveraendert"
#: Stand „veröffentlicht“ im Vertrag ``session.portal_publication.save``; die übrigen sind die Möglichkeiten zum Beenden
VEROEFFENTLICHT: Final = "published"
ZUGANG_UNBEKANNT: Final = "Der Einreichungs-Zugang ist nicht bekannt."
ZUGANG_ZURUECKGEZOGEN: Final = "Ein zurückgezogener Zugang lässt sich nicht erneuern. Bitte einen neuen Zugang anlegen."
ZUGANG_ABGELAUFEN: Final = "Der Zugang ist abgelaufen und lässt sich nicht erneuern. Bitte einen neuen Zugang anlegen."
NAME_FEHLT: Final = "Bitte einen Namen angeben, z. B. den Namen der Fraktion."
TOKEN_VERGEBEN: Final = "Dieses Token ist schon vergeben. Bitte ein neues erzeugen."
#: Datenschutz: Felder des Vertrags -> Namen im Prüfprotokoll
FRISTEN_PROTOKOLL: Final = {
    "persons_years": "personen_jahre",
    "audit_years": "audit_jahre",
    "archive_years": "archiv_jahre",
    "np_content_years": "noe_jahre",
}


def _weg() -> dict[str, Any]:
    """Weg des Befehls für Einträge, die ein Dienst selbst schreibt (Oberfläche oder Schnittstelle mit Anwendung)."""
    return current_channel().audit_details()


def _mandant(kontext: Kontext) -> SessionTenant:
    """Zeile des Mandanten bis zum Ende des Befehls gesperrt, frisch gelesen (Einstellungen ohne verlorene Änderungen)."""
    tenant: SessionTenant = kontext.hole(
        SessionTenant, kontext.tenant.pk, meldung=MANDANT_UNBEKANNT, sperren=True, is_active=True
    )
    return tenant


# =============================================================================
# Allgemein
# =============================================================================


@befehl(ERINNERUNGEN, recht=RECHT)
def erinnerungen(kontext: Kontext) -> HandlerResult:
    """Fristen-Erinnerungen und Erinnerung zur Ladung (Issues #83, #619); nur die genannten Felder ändern sich."""
    inhalt = kontext.inhalt
    tenant = _mandant(kontext)
    alt = tenant.reminder_config()
    neu = dict(alt)
    for feld in (*SessionTenant.REMINDER_DEFAULTS, "rsvp_reason", "rsvp_audience"):
        if feld in inhalt:
            neu[feld] = inhalt[feld]
    if "rsvp_days" in inhalt:
        neu["rsvp_days"] = SessionTenant.parse_rsvp_days(list(inhalt["rsvp_days"]))
    # Früheste Erinnerung auch im bisherigen Feld (ältere Auswertungen lesen nur dieses)
    neu["rsvp_days_before"] = neu["rsvp_days"][0]
    tenant.reminder_settings = neu
    tenant.save(update_fields=["reminder_settings", "updated_at"])
    kontext.protokoll("update", tenant, erinnerungen={"alt": alt, "neu": tenant.reminder_config()})
    return kontext.quittung(tenant)


@befehl(ZWEI_FAKTOR, recht=RECHT, nur_person=True, bestaetigung=True)
def zwei_faktor(kontext: Kontext) -> HandlerResult:
    """
    Zwei-Faktor-Pflicht für alle Personen; für Verwaltungsrechte gilt sie immer (``two_factor_policy``). Dazu die Zeit
    ohne Eingabe, nach der Personen mit Verwaltungsrechten abgemeldet werden (``apps.accounts.leerlauf``).
    """
    tenant = _mandant(kontext)
    neu = {
        "require_2fa": bool(kontext.inhalt["required"]),
        "admin_idle_minutes": kontext.inhalt.get("admin_idle_minutes", tenant.admin_idle_minutes),
    }
    geaendert = {
        feld: {"alt": getattr(tenant, feld), "neu": wert} for feld, wert in neu.items() if getattr(tenant, feld) != wert
    }
    if not geaendert:
        return kontext.quittung(tenant, status=UNVERAENDERT)
    for feld, stand in geaendert.items():
        setattr(tenant, feld, stand["neu"])
    tenant.save(update_fields=[*geaendert, "updated_at"])
    kontext.protokoll("update", tenant, **geaendert)
    return kontext.quittung(tenant, status="eingeschaltet" if neu["require_2fa"] else "ausgeschaltet")


@befehl(UMSETZUNGSSTAND, recht="einstellung.veroeffentlichung_verwalten")
def umsetzungsstand(kontext: Kontext) -> HandlerResult:
    """Öffentliches Beschluss-Tracking ein- oder ausschalten (Issue #48)."""
    tenant = _mandant(kontext)
    veroeffentlichen = bool(kontext.inhalt["publish"])
    if tenant.implementation_publish == veroeffentlichen:
        return kontext.quittung(tenant, status=UNVERAENDERT)
    alt = tenant.implementation_publish
    # Der Schalter gilt für alle Beschlüsse zugleich: deren Umsetzungsstand erscheint im Änderungsfeed bzw. geht daraus
    # zurück (Issue #1229)
    with hub_events.track(tenant) as tracked:
        tracked.implementation_items()
        tenant.implementation_publish = veroeffentlichen
        tenant.save(update_fields=["implementation_publish", "updated_at"])
    kontext.protokoll(
        "publish" if veroeffentlichen else "update",
        tenant,
        implementation_publish={"alt": alt, "neu": veroeffentlichen},
    )
    return kontext.quittung(tenant, status="veroeffentlicht" if veroeffentlichen else "zurueckgenommen")


# =============================================================================
# Bürgerportal und OParl
# =============================================================================


@befehl(BUERGERPORTAL, recht="einstellung.veroeffentlichung_verwalten")
def buergerportal(kontext: Kontext) -> HandlerResult:
    """
    Im Bürgerportal (wieder) veröffentlichen (Issue #36) oder mit einer Möglichkeit beenden bzw. wechseln (Issue #618).

    Veröffentlichen geht erst nach Freischaltung der Schnittstelle: Das Bürgerportal liest sie.
    """
    modus = str(kontext.inhalt["mode"])
    if modus == VEROEFFENTLICHT:
        try:
            wirkung = portal_publication.resume_publication(kontext.tenant, user=kontext.session_user, angaben=_weg())
        except oparl_access.OParlAccessError:
            raise CommandError.of(409, "oparl-nicht-freigeschaltet", oparl_access.RELEASE_REQUIRED) from None
        stand = "veroeffentlicht"
    else:
        tenant = _mandant(kontext)
        wirkung = portal_publication.end_publication(tenant, modus, user=kontext.session_user, angaben=_weg())
        stand = "beendet"
    if wirkung is None:
        return kontext.quittung(kontext.tenant, status=UNVERAENDERT)
    return kontext.quittung(kontext.tenant, status=stand, eintraege=wirkung.entries)


@befehl(OPARL_SCHNITTSTELLE, recht="einstellung.schnittstellen_verwalten", nur_person=True)
def oparl_schnittstelle(kontext: Kontext) -> HandlerResult:
    """
    OParl-Schnittstelle freischalten oder die Freischaltung zurücknehmen (Issue #319).

    Zurücknehmen nur, solange der Mandant nicht im Bürgerportal veröffentlicht.
    """
    if kontext.inhalt["public"]:
        geaendert = oparl_access.release(kontext.tenant, user=kontext.session_user, angaben=_weg())
        return kontext.quittung(kontext.tenant, status="freigeschaltet" if geaendert else UNVERAENDERT)
    try:
        geaendert = oparl_access.lock(kontext.tenant, user=kontext.session_user, angaben=_weg())
    except oparl_access.OParlAccessError:
        raise CommandError.of(409, "buergerportal-veroeffentlicht", oparl_access.LOCK_BLOCKED) from None
    return kontext.quittung(kontext.tenant, status="gesperrt" if geaendert else UNVERAENDERT)


@befehl(LIZENZ, recht="einstellung.schnittstellen_verwalten")
def lizenz(kontext: Kontext) -> HandlerResult:
    """Lizenz der offenen Daten aus der festen Liste (OParl ``license``); leer heißt keine Angabe."""
    try:
        geaendert = oparl_access.set_license(
            kontext.tenant, str(kontext.inhalt["license"]), user=kontext.session_user, angaben=_weg()
        )
    except oparl_access.OParlAccessError:
        raise CommandError.rule(oparl_access.UNKNOWN_LICENSE, "license") from None
    return kontext.quittung(kontext.tenant, status="gespeichert" if geaendert else UNVERAENDERT)


# =============================================================================
# Datenschutz (Issue #43)
# =============================================================================


@befehl(DATENSCHUTZ, recht=RECHT, nur_person=True)
def datenschutz(kontext: Kontext) -> HandlerResult:
    """Aufbewahrungsfristen, Hinweisseite und Protokoll der Lesezugriffe; nur die genannten Felder ändern sich."""
    inhalt = kontext.inhalt
    tenant = _mandant(kontext)
    alt = privacy_service.get_privacy_settings(tenant)
    einstellungen = dict(tenant.settings or {})
    gespeichert = einstellungen.get("privacy")
    privacy = dict(gespeichert) if isinstance(gespeichert, dict) else {}
    for feld in privacy_service.RETENTION_KEYS:
        if feld in inhalt:
            privacy[feld] = int(inhalt[feld])
    if "notice" in inhalt:
        privacy["notice"] = str(inhalt["notice"]).strip()
    if "read_logging" in inhalt:
        # Lesezugriffe auf nichtöffentliche Inhalte protokollieren (Issue #221)
        privacy["read_logging"] = bool(inhalt["read_logging"])
    einstellungen["privacy"] = privacy
    tenant.settings = einstellungen
    tenant.save(update_fields=["settings", "updated_at"])

    neu = privacy_service.get_privacy_settings(tenant)
    angaben: dict[str, Any] = {name: {"alt": alt[feld], "neu": neu[feld]} for feld, name in FRISTEN_PROTOKOLL.items()}
    angaben["hinweisseite_geaendert"] = alt["notice"] != neu["notice"]
    angaben["lesezugriffe_protokollieren"] = {"alt": alt["read_logging"], "neu": neu["read_logging"]}
    kontext.protokoll("update", tenant, dsgvo_einstellungen=angaben)
    return kontext.quittung(tenant)


@befehl(LOESCHLAUF, recht=RECHT, nur_person=True)
def loeschlauf(kontext: Kontext) -> HandlerResult:
    """
    Anonymisierungs- und Löschlauf nach den Fristen, auch als Probelauf.

    Je Aufruf begrenzt (``UI_PURGE_LIMIT``, kein langer Lauf in einer Anfrage); den Rest übernimmt der nächste Lauf.
    """
    from ..services.audit_log_service import UI_PURGE_LIMIT

    probelauf = bool(kontext.inhalt["dry_run"])
    stand = privacy_service.run_privacy_purge(
        kontext.tenant,
        dry_run=probelauf,
        user=kontext.session_user,
        audit_limit=UI_PURGE_LIMIT,
        angaben=_weg(),
    )
    return kontext.quittung(
        kontext.tenant,
        probelauf=probelauf,
        personen_anonymisiert=stand["persons_anonymized"],
        noe_inhalte_geleert=stand["np_meetings_cleared"],
        audit_geloescht=stand["audit_deleted"],
        audit_archiviert=bool(stand.get("audit_archive")),
        archivpakete_geloescht=len(stand["archives_deleted"]),
        audit_nicht_verkettet=bool(stand["audit_not_chained"]),
        # Feste Sätze der Datenarten, die der Lauf auslässt (keine Inhalte)
        uebersprungen=list(stand["skipped"]),
    )


# =============================================================================
# Einreichungs-Zugänge (Issue #40)
# =============================================================================


@befehl(ZUGANG_ANLEGEN, recht="einstellung.schnittstellen_verwalten", nur_person=True, bestaetigung=True)
def zugang_anlegen(kontext: Kontext) -> HandlerResult:
    """Einreichungs-Zugang mit dem Token des Aufrufers anlegen; gespeichert wird nur der Hash."""
    inhalt = kontext.inhalt
    name = str(inhalt["name"]).strip()
    if not name:
        raise CommandError.rule(NAME_FEHLT, "name")
    roh = str(inhalt["token"])
    if application_service.token_hash_in_use(SessionAPIToken.hash_token(roh)):
        raise CommandError.of(409, "token-vergeben", TOKEN_VERGEBEN)
    zugang = SessionAPIToken.create_with_token(
        kontext.tenant,
        name,
        roh,
        description=str(inhalt.get("description", "")).strip(),
        can_submit_applications=True,
        can_read_meetings=bool(inhalt.get("can_read_meetings", False)),
        can_read_papers=bool(inhalt.get("can_read_papers", False)),
        expires_at=_ablauf(inhalt.get("expires_on")),
        created_by=kontext.session_user,
    )
    _protokoll_zugang(kontext, "create", zugang)
    return kontext.quittung(zugang)


@befehl(ZUGANG_ZURUECKZIEHEN, recht="einstellung.schnittstellen_verwalten", nur_person=True)
def zugang_zurueckziehen(kontext: Kontext) -> HandlerResult:
    """Einreichungs-Zugang zurückziehen; schon zurückgezogen bleibt er es."""
    zugang = kontext.hole(SessionAPIToken, kontext.inhalt["api_token"], meldung=ZUGANG_UNBEKANNT, sperren=True)
    if not zugang.is_active:
        return kontext.quittung(zugang, status=UNVERAENDERT)
    zugang.is_active = False
    zugang.save(update_fields=["is_active", "updated_at"])
    _protokoll_zugang(kontext, "update", zugang, zurueckgezogen=True)
    return kontext.quittung(zugang, status="zurueckgezogen")


@befehl(ZUGANG_ERNEUERN, recht="einstellung.schnittstellen_verwalten", nur_person=True, bestaetigung=True)
def zugang_erneuern(kontext: Kontext) -> HandlerResult:
    """
    Neues Token für denselben Zugang (Issue #542); das bisherige gilt sofort nicht mehr. Einreichungen bleiben dem Zugang
    zugeordnet (``submitted_via_token``), die Fraktion liest ihren Rückmeldestand mit dem neuen Token weiter.
    """
    zugang = kontext.hole(SessionAPIToken, kontext.inhalt["api_token"], meldung=ZUGANG_UNBEKANNT, sperren=True)
    if not zugang.is_active:
        raise CommandError.of(409, "zugang-zurueckgezogen", ZUGANG_ZURUECKGEZOGEN)
    if not zugang.is_valid():
        # Ein neues Token gälte sofort nicht: Der Ablauf bleibt beim Erneuern
        raise CommandError.of(409, "zugang-abgelaufen", ZUGANG_ABGELAUFEN)
    roh = str(kontext.inhalt["token"])
    neu = SessionAPIToken.hash_token(roh)
    if application_service.token_hash_in_use(neu):
        raise CommandError.of(409, "token-vergeben", TOKEN_VERGEBEN)
    zugang.token = neu
    zugang.token_prefix = roh[:8]
    zugang.save(update_fields=["token", "token_prefix", "updated_at"])
    _protokoll_zugang(kontext, "update", zugang, erneuert=True)
    return kontext.quittung(zugang, status="erneuert")


def _ablauf(tag: object) -> datetime | None:
    """Letzter Tag des Zugangs bis 23:59 Uhr Ortszeit; ohne Angabe kein Ablauf."""
    if not tag:
        return None
    return timezone.make_aware(datetime.combine(date.fromisoformat(str(tag)), time(23, 59)))


def _protokoll_zugang(kontext: Kontext, aktion: str, zugang: SessionAPIToken, **angaben: Any) -> None:
    """Anlegen, Erneuern und Zurückziehen im Prüfprotokoll: Name und Rechte, nie das Token selbst."""
    from .. import audit

    audit.log_event(
        aktion,
        zugang,
        tenant=kontext.tenant,
        user=kontext.session_user,
        object_repr=f"Einreichungs-Zugang „{zugang.name}“",
        changes={
            "zugang": zugang.name,
            "einreichen": zugang.can_submit_applications,
            "sitzungen_lesen": zugang.can_read_meetings,
            "vorlagen_lesen": zugang.can_read_papers,
            "gueltig_bis": zugang.expires_at.isoformat() if zugang.expires_at else None,
            **angaben,
            **_weg(),
        },
    )


#: Meldung, wenn jemand ohne Administrator-Rolle den Schalter „Rechte mit Geltungsbereich“ umlegen will
NUR_ADMINISTRATION: Final = "Rechte mit Geltungsbereich schaltet nur die Administration des Mandanten ein oder aus."


@befehl(GELTUNGSBEREICH, recht="konto.rollen_verwalten", nur_person=True, bestaetigung=True)
def geltungsbereich(kontext: Kontext) -> HandlerResult:
    """
    Schalter „Rechte mit Geltungsbereich“ (Issue #775): nur die Administration des Mandanten, mit Prüfprotokoll.

    Ausgeschaltet bleiben die Zuweisungen gespeichert und wirken nicht (``rechte.aufloesung``).
    """
    from ..permissions import SessionPermissionChecker

    if not SessionPermissionChecker(kontext.session_user).schaltet_geltungsbereich:
        raise CommandError.of(403, "keine-berechtigung", NUR_ADMINISTRATION)
    tenant = _mandant(kontext)
    an = bool(kontext.inhalt["enabled"])
    if tenant.scoped_permissions_enabled == an:
        return kontext.quittung(tenant, status=UNVERAENDERT)
    alt = tenant.scoped_permissions_enabled
    tenant.scoped_permissions_enabled = an
    tenant.save(update_fields=["scoped_permissions_enabled", "updated_at"])
    kontext.protokoll("update", tenant, rechte_mit_geltungsbereich={"alt": alt, "neu": an})
    return kontext.quittung(tenant, status="eingeschaltet" if an else "ausgeschaltet")
