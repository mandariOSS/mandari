# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Single Sign-on je Session-Mandant über OpenID Connect oder SAML 2.0 (Issue #95, ``docs/session/anmeldedienst.md``).

Eine Kommune schaltet in Session unter Einstellungen › Datenschutz und Zugänge › Anmeldedienst die Anmeldung über
ihren Identitätsdienst ein (Entra ID, Keycloak, ADFS, Dienste kommunaler Rechenzentren), ohne Änderung am Code.

- ``oidc``: mandari als Client (Code-Ablauf mit PKCE, Prüfung der ID-Tokens mit joserfc).
- ``saml``: mandari als Service Provider (pysaml2, Signaturprüfung mit ``xmlsec1``).
- ``konten``: Konto finden, beim ersten Login anlegen oder sicher verknüpfen, Rollen aus Gruppen, zweiter Faktor.
- ``einstellungen``: Regeln der Einrichtung (Befehl ``session.sso.configure``).
- ``netz``: Abrufe beim Anmeldedienst nur an öffentliche Adressen (oder vom Betrieb freigegebene Hosts).
- ``views``: Start, Rückleitung (OIDC), Assertion Consumer Service und Metadaten (SAML), Einstellungsseite.

Grundsätze (Sicherheitsprüfung #95):

- **Keine Kontoübernahme über die E-Mail-Adresse.** Ein Konto findet der Anmeldedienst nur über die Verknüpfung
  (``SessionSsoKonto``: Aussteller und Kennung). Neu angelegt wird nur mit erlaubter E-Mail-Domain. Ein vorhandenes
  Konto mit derselben Adresse wird nur verknüpft, wenn es keinen Zugang außerhalb dieses Mandanten hat, nicht zur
  Plattform-Administration gehört und keine Verwaltungsrolle im Mandanten hat (die behält ihre Anmeldung mit
  Passwort als Notzugang).
- **Verknüpfte Konten melden sich nur über den Anmeldedienst an**, solange er eingeschaltet ist: kein Passwort, kein
  „Passwort vergessen“. Wer im Anmeldedienst gesperrt ist, kommt nicht mehr hinein; eine Anmeldung gilt höchstens
  ``max_session_hours``.
- **Rollen nur aus genau benannten Gruppen** des Mandanten; der Anmeldedienst nimmt nur Rollen weg, die er selbst
  vergeben hat. Ohne Rolle kein Zugang.
- **Kein Replay:** ``state``, ``nonce`` und PKCE (OIDC), Anfrage-Kennung, Bindung an den Browser und einmalige
  Assertions (SAML).
- **Zweiter Faktor:** Die Pflicht von mandari entfällt nur, wenn der Mandant es einstellt und der Anmeldedienst die
  Mehr-Faktor-Anmeldung belegt (``amr`` mit ``mfa`` oder ein eingetragener ``acr``-Wert bzw. Authentifizierungskontext);
  im Zweifel bleibt sie.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any, Final

#: Laufende Anmeldung in der Sitzung (OIDC): Mandant, state, nonce, PKCE, Ziel, Zeit
VORGANG: Final = "sso_vorgang"
#: Abgeschlossene Anmeldung in der Sitzung: Mandant, Zeit, Ende (``bis``), Mehr-Faktor beim Anmeldedienst
ANMELDUNG: Final = "sso_anmeldung"
#: Anmeldung, die noch auf den zweiten Faktor von mandari wartet (``accounts:login_2fa``); wird beim Login übernommen
AUSSTEHEND: Final = "sso_anmeldung_ausstehend"
#: So lange gilt eine begonnene Anmeldung (Sekunden)
VORGANG_DAUER: Final = 600


class AnmeldeError(Exception):
    """
    Die Anmeldung über den Anmeldedienst ist gescheitert. ``meldung`` ist für die Person (fest, ohne Werte aus der
    Antwort), ``protokoll`` ein kurzer Grund fürs Prüfprotokoll (nie Tokens oder Assertions).
    """

    def __init__(self, meldung: str, *, protokoll: str = "") -> None:
        super().__init__(protokoll or meldung)
        self.meldung = meldung
        self.protokoll = protokoll or meldung


@dataclass(frozen=True)
class Angaben:
    """Was der Anmeldedienst über die Person bestätigt hat (nach allen Prüfungen)."""

    issuer: str
    subject: str
    email: str
    #: ``email_verified`` des Anmeldedienstes, ``None``, wenn er es nicht nennt (SAML, Entra ID)
    email_verified: bool | None
    vorname: str
    nachname: str
    gruppen: tuple[str, ...]
    #: Der Anmeldedienst belegt eine Anmeldung mit mehreren Faktoren
    mfa: bool
    #: Kurzer Nachweis fürs Prüfprotokoll (amr/acr bzw. Authentifizierungskontext)
    nachweis: str = ""


def zweiter_faktor_erfuellt(sitzung: Any) -> str:
    """
    Kennung des Mandanten, für den die Anmeldung in ``sitzung`` den zweiten Faktor erfüllt, sonst ``""``.

    Nur, wenn die Person sich über dessen Anmeldedienst angemeldet hat, der Dienst die Mehr-Faktor-Anmeldung belegt hat,
    der Mandant sie jetzt noch anerkennt und die Anmeldung nicht älter ist als seine Höchstdauer.
    """
    try:
        anmeldung = sitzung.get(ANMELDUNG) if sitzung is not None else None
    except Exception:
        return ""
    if not isinstance(anmeldung, dict) or anmeldung.get("mfa") is not True:
        return ""
    from ..models import SessionAnmeldedienst

    try:
        mandant = uuid.UUID(str(anmeldung.get("mandant", "")))
    except ValueError:
        return ""
    dienst = (
        SessionAnmeldedienst.objects.filter(tenant_id=mandant, enabled=True, mfa_from_idp=True, tenant__is_active=True)
        .only("max_session_hours", "tenant_id")
        .first()
    )
    if dienst is None or time.time() - float(anmeldung.get("zeit", 0)) > dienst.max_session_hours * 3600:
        return ""
    return str(dienst.tenant_id)


def anmeldung_uebernehmen(sender: Any, request: Any = None, user: Any = None, **kwargs: Any) -> None:
    """
    Signal ``user_logged_in``: Nach dem zweiten Schritt (``accounts:login_2fa``) die wartende Anmeldung über den
    Anmeldedienst übernehmen, nur für dasselbe Konto und nur innerhalb der Dauer eines Vorgangs.
    """
    sitzung = getattr(request, "session", None)
    if sitzung is None or user is None:
        return
    ausstehend = sitzung.pop(AUSSTEHEND, None)
    if not isinstance(ausstehend, dict) or ausstehend.get("user") != str(user.pk):
        return
    if time.time() - float(ausstehend.get("zeit", 0)) > VORGANG_DAUER:
        return
    sitzung[ANMELDUNG] = {schluessel: ausstehend.get(schluessel) for schluessel in ("mandant", "zeit", "bis", "mfa")}


def abgelaufen(sitzung: Any) -> bool:
    """Ist die Höchstdauer der Anmeldung über den Anmeldedienst in dieser Sitzung überschritten?"""
    try:
        anmeldung = sitzung.get(ANMELDUNG)
    except Exception:
        return False
    return isinstance(anmeldung, dict) and time.time() > float(anmeldung.get("bis") or 0)
