# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zugänge und Anwendungen der Organisation als Befehle (Issue #1590): Einstellungen › API, Verwaltung und Anwendungen.

Öffentliche Fraktions-API (Recht „Fraktionssitzungen verwalten“, wie die Seite):

- ``work.public_api_access.update``: an- oder ausschalten, Zeitfenster, Inhaltsumfang, CORS-Ursprünge, Cache-Dauer.
- ``work.public_api_access.regenerate_token``: neues Token; bisherige Adressen gelten sofort nicht mehr. Die Adresse
  zeigt die Seite; die Quittung nennt das Token nicht.

Verbindung zur Verwaltung (Einreichungs-Token aus mandari Session, Recht „Fraktionssitzungen verwalten“):

- ``work.submission_connection.connect``: Token prüfen und die Verbindung anlegen oder umstellen; mit ``address`` zu
  einer Verwaltung in einer anderen mandari-Installation (Issue #542, ``motions.verwaltung_entfernt``).
- ``work.submission_connection.disconnect``: Verbindung trennen; die Quittung nennt unter ``disconnected``, ob eine
  bestand.

Eigene Anwendungen der Organisation (Issue #1591, Recht „Organisationseinstellungen bearbeiten“):

- ``work.application.create``, ``.lock``, ``.unlock``, ``.renew_secret``, ``.delete``. Regeln und Sicherheitsprotokoll
  kommen aus der Plattform (``apps.accounts.oidc.registration``), geprüft mit demselben Formular wie auf der Seite. Das
  Client-Secret erzeugt der Aufrufer und nennt es im Inhalt (mindestens 64 Zeichen); gespeichert ist nur sein Hash, die
  Quittung nennt es nie. Anwendungen verwaltet nur die Person selbst (Oberfläche oder Browser-Sitzung): Mit einem
  Access-Token könnte eine Anwendung sonst weitere Anwendungen anlegen oder das Secret einer anderen setzen (403).
  Ohne eingeschalteten Anbieter gibt es die Befehle wie die Seite nicht (404).
"""

from __future__ import annotations

from typing import Any, Final, cast

from apps.common.audit_core import get_current_request
from hub.commands import CommandError, HandlerResult
from hub.commands.channel import current_channel

from ..organization import anwendungen, services
from . import Kontext, befehl, formulare
from ._dienste import verweigert

API_AENDERN: Final = "work.public_api_access.update"
API_TOKEN: Final = "work.public_api_access.regenerate_token"
VERBINDEN: Final = "work.submission_connection.connect"
TRENNEN: Final = "work.submission_connection.disconnect"
ANWENDUNG_ANLEGEN: Final = "work.application.create"
ANWENDUNG_SPERREN: Final = "work.application.lock"
ANWENDUNG_ENTSPERREN: Final = "work.application.unlock"
ANWENDUNG_SECRET: Final = "work.application.renew_secret"
ANWENDUNG_LOESCHEN: Final = "work.application.delete"

#: Recht der Seiten „API“ und „Verwaltung“
FRAKTION: Final = "faction.manage"
#: Recht der Seite „Anwendungen“
ORGANISATION: Final = "organization.edit"

ANWENDUNG_UNBEKANNT: Final = "Diese Anwendung gibt es hier nicht."
KEIN_SECRET: Final = "Für diese Anwendung gibt es kein Client-Secret."
NICHT_EINGESCHALTET: Final = "Die Anmeldung über mandari ist in dieser Installation nicht eingeschaltet."
NUR_PERSON: Final = (
    "Anwendungen verwaltet nur die Person selbst in der Oberfläche, nicht eine Anwendung in ihrem Namen."
)
SECRET_FEHLT: Final = "Eine vertrauliche Anwendung braucht ein Client-Secret mit mindestens 64 Zeichen."
#: Mindestlänge eines Client-Secrets, das der Aufrufer erzeugt (die Plattform erzeugt 128 Zeichen)
SECRET_MINDESTLAENGE: Final = 64


# -- Öffentliche Fraktions-API -----------------------------------------------


@befehl(API_AENDERN, recht=FRAKTION, nur_person=True)
def api_aendern(kontext: Kontext) -> HandlerResult:
    """Optionen der öffentlichen API; nicht genannte bleiben, wie sie sind (Grenzen wie auf der Seite)."""
    from apps.work.faction.models import FactionPublicApiAccess

    zugang: Any = FactionPublicApiAccess.for_organization(kontext.organization)
    inhalt = kontext.inhalt

    def zahl(feld: str, bisher: int) -> str:
        return str(inhalt.get(feld, bisher))

    angaben = services.ApiSettingsInput(
        is_enabled=bool(inhalt.get("is_enabled", zugang.is_enabled)),
        show_location=bool(inhalt.get("show_location", zugang.show_location)),
        show_agenda=bool(inhalt.get("show_agenda", zugang.show_agenda)),
        past_days=zahl("past_days", zugang.past_days),
        future_days=zahl("future_days", zugang.future_days),
        cache_seconds=zahl("cache_seconds", zugang.cache_seconds),
        allowed_origins_raw=str(inhalt.get("allowed_origins", zugang.allowed_origins)),
    )
    # Der Dienst schreibt den Eintrag im Änderungsprotokoll selbst (api_settings_changed)
    aktiv = services.save_api_settings(kontext.organization, kontext.membership, angaben)
    return kontext.quittung(zugang, is_enabled=aktiv)


@befehl(API_TOKEN, recht=FRAKTION, nur_person=True, bestaetigung=True)
def api_token(kontext: Kontext) -> HandlerResult:
    """Neues Token der öffentlichen API; bisherige Adressen gelten sofort nicht mehr."""
    from apps.work.faction.models import FactionPublicApiAccess

    services.regenerate_api_token(kontext.organization, kontext.membership)
    return kontext.quittung(FactionPublicApiAccess.for_organization(kontext.organization))


# -- Verbindung zur Verwaltung -----------------------------------------------


@befehl(VERBINDEN, recht=FRAKTION, nur_person=True)
def verbinden(kontext: Kontext) -> HandlerResult:
    """Einreichungs-Token der Verwaltung prüfen und die Verbindung anlegen oder auf die neue Verwaltung umstellen."""
    from apps.work.motions import ris_submission

    adresse = str(kontext.inhalt.get("address") or "").strip()
    try:
        if adresse:
            verbindung = ris_submission.connect_remote(
                kontext.organization, str(kontext.inhalt["token"]), kontext.membership, adresse
            )
        else:
            verbindung = ris_submission.connect_with_token(
                kontext.organization, str(kontext.inhalt["token"]), kontext.membership
            )
    except ris_submission.SubmissionError as fehler:
        raise CommandError.rule(str(fehler), "address" if adresse else "token") from None
    kontext.protokoll(
        "update", verbindung, beschreibung="Verbindung zur Verwaltung", verbunden=True, betriebsart=verbindung.mode
    )
    mandant = verbindung.remote_tenant if verbindung.is_remote else str(verbindung.tenant_id)
    return kontext.quittung(verbindung, tenant=mandant)


@befehl(TRENNEN, recht=FRAKTION, nur_person=True)
def trennen(kontext: Kontext) -> HandlerResult:
    """Verbindung zur Verwaltung trennen; ohne Verbindung ändert sich nichts."""
    from apps.work.motions import ris_submission

    verbindung: Any = cast(Any, ris_submission).get_connection(kontext.organization)
    getrennt = services.disconnect_ris(kontext.organization)
    if verbindung is None:
        return kontext.quittung(kontext.organization, disconnected=False)
    kontext.protokoll("update", verbindung, beschreibung="Verbindung zur Verwaltung", verbunden=False)
    return kontext.quittung(verbindung, disconnected=getrennt)


# -- Eigene Anwendungen ------------------------------------------------------


def _bereich(kontext: Kontext) -> str:
    """Bereich der Anwendungen dieser Organisation; vorher: nur die Person selbst, nur bei eingeschaltetem Anbieter."""
    from apps.accounts.oidc import provider_enabled

    if current_channel().client_id:
        raise verweigert(NUR_PERSON)
    if not provider_enabled():
        raise CommandError.of(404, "nicht-gefunden", NICHT_EINGESCHALTET)
    return anwendungen.owner(kontext.organization.pk)


def _secret(kontext: Kontext) -> str:
    secret = str(kontext.inhalt.get("client_secret") or "")
    if len(secret) < SECRET_MINDESTLAENGE:
        raise CommandError.rule(SECRET_FEHLT, "client_secret")
    return secret


def _anwendung(kontext: Kontext, bereich: str) -> Any:
    from apps.accounts.oidc import registration

    anwendung = registration.get_owned(bereich, kontext.inhalt["application"])
    if anwendung is None:
        raise CommandError.of(404, "nicht-gefunden", ANWENDUNG_UNBEKANNT)
    return anwendung


def _protokoll(kontext: Kontext, anwendung: Any, vorgang: str) -> None:
    """Eintrag an der Organisation (die Plattform protokolliert die Anwendung selbst im Sicherheitsprotokoll)."""
    kontext.protokoll(
        "update",
        kontext.organization,
        bereich="anwendungen",
        client_id=str(anwendung.client_id),
        vorgang=vorgang,
    )


@befehl(ANWENDUNG_ANLEGEN, recht=ORGANISATION, nur_person=NUR_PERSON, bestaetigung=True)
def anwendung_anlegen(kontext: Kontext) -> HandlerResult:
    """Anwendung registrieren; die Quittung nennt Kennung und ``client_id``, nie das Secret."""
    from apps.accounts.oidc import registration
    from apps.accounts.oidc.registration_views import CONFIDENTIAL, PUBLIC, RegistrationForm

    bereich = _bereich(kontext)
    inhalt = kontext.inhalt
    vertraulich = bool(inhalt.get("confidential", True))
    formular = RegistrationForm(
        {
            "name": str(inhalt.get("name", "")),
            "art": CONFIDENTIAL if vertraulich else PUBLIC,
            "redirect_uris": "\n".join(str(uri) for uri in inhalt.get("redirect_uris", [])),
            "scopes": [str(scope) for scope in inhalt.get("scopes", [])],
        },
        owner=bereich,
    )
    formulare.pruefen(formular, {"art": "confidential"})
    secret = _secret(kontext) if vertraulich else None
    try:
        neu = registration.register(
            get_current_request(),
            bereich,
            user=kontext.person,
            name=str(formular.cleaned_data["name"]),
            confidential=vertraulich,
            redirect_uris=formular.redirect_uri_list(),
            scopes=list(formular.cleaned_data["scopes"]),
            secret=secret,
        )
    except registration.RegistrationError as fehler:
        raise CommandError.rules([("", satz) for satz in fehler.messages]) from None
    _protokoll(kontext, neu.application, "angelegt")
    return kontext.quittung(neu.application, client_id=str(neu.application.client_id))


def _sperren_oder_entsperren(kontext: Kontext, *, aktiv: bool) -> HandlerResult:
    from apps.accounts.oidc import registration

    bereich = _bereich(kontext)
    anwendung = _anwendung(kontext, bereich)
    registration.set_active(get_current_request(), bereich, anwendung.pk, user=kontext.person, active=aktiv)
    _protokoll(kontext, anwendung, "entsperrt" if aktiv else "gesperrt")
    return kontext.quittung(anwendung, client_id=str(anwendung.client_id), is_active=aktiv)


@befehl(ANWENDUNG_SPERREN, recht=ORGANISATION, nur_person=NUR_PERSON)
def anwendung_sperren(kontext: Kontext) -> HandlerResult:
    """Anwendung sperren; alle ihre Zugänge werden widerrufen."""
    return _sperren_oder_entsperren(kontext, aktiv=False)


@befehl(ANWENDUNG_ENTSPERREN, recht=ORGANISATION, nur_person=NUR_PERSON, bestaetigung=True)
def anwendung_entsperren(kontext: Kontext) -> HandlerResult:
    """Gesperrte Anwendung wieder einschalten; Personen stimmen erneut zu."""
    return _sperren_oder_entsperren(kontext, aktiv=True)


@befehl(ANWENDUNG_SECRET, recht=ORGANISATION, nur_person=NUR_PERSON, bestaetigung=True)
def anwendung_secret(kontext: Kontext) -> HandlerResult:
    """Neues Client-Secret einer vertraulichen Anwendung; das bisherige gilt sofort nicht mehr."""
    from apps.accounts.oidc import registration

    bereich = _bereich(kontext)
    anwendung = _anwendung(kontext, bereich)
    secret = _secret(kontext)
    erneuert = registration.new_secret(get_current_request(), bereich, anwendung.pk, user=kontext.person, secret=secret)
    if erneuert is None:
        raise CommandError.rule(KEIN_SECRET, "application")
    _protokoll(kontext, anwendung, "neues Client-Secret")
    return kontext.quittung(anwendung, client_id=str(anwendung.client_id))


@befehl(ANWENDUNG_LOESCHEN, recht=ORGANISATION, nur_person=NUR_PERSON)
def anwendung_loeschen(kontext: Kontext) -> HandlerResult:
    """Anwendung löschen; alle ihre Zugänge werden widerrufen."""
    from apps.accounts.oidc import registration

    bereich = _bereich(kontext)
    anwendung = _anwendung(kontext, bereich)
    quittung = kontext.quittung(anwendung, client_id=str(anwendung.client_id))
    _protokoll(kontext, anwendung, "gelöscht")
    registration.delete(get_current_request(), bereich, anwendung.pk, user=kontext.person)
    return quittung
