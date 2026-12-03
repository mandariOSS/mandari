# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anmeldung über SAML 2.0: mandari als Service Provider des Identitätsdienstes eines Mandanten (Issue #95).

pysaml2 erzeugt die Anfrage (HTTP-Redirect-Binding) und prüft die Antwort (HTTP-POST-Binding an den Assertion
Consumer Service) mit dem Programm ``xmlsec1``. Verlangt sind:

- eine **signierte Assertion** mit einem Schlüssel aus den Metadaten des Identitätsdienstes (nur diese Schlüssel,
  ``only_use_keys_in_metadata``); verschlüsselte Assertions nimmt mandari nicht an (kein Schlüssel beim SP);
- Antwort auf **unsere Anfrage** (``InResponseTo``), keine unaufgeforderten Antworten, Empfänger und Zielgruppe
  (Audience) dieser Service Provider, Zeitfenster mit 60 Sekunden Spielraum;
- Aussteller gleich der Kennung des Identitätsdienstes aus den Metadaten, eine dauerhafte NameID (nicht ``transient``).

**Bindung an den Browser und kein Replay:** Der Assertion Consumer Service bekommt die Antwort als POST einer fremden
Seite; das Sitzungs-Cookie (SameSite=Lax) fehlt dann. Die laufende Anmeldung steht deshalb im Cache unter dem Hash
eines eigenen Cookies (``COOKIE``, nur für die Pfade des Anmeldedienstes, ``SameSite=None`` über https). Sie gilt
genau einmal und ``VORGANG_DAUER`` lang. Jede Assertion-Kennung nimmt mandari nur einmal an (Cache bis zum Ende ihrer
Gültigkeit).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import secrets
import shutil
import time
from typing import Any, Final

from django.conf import settings
from django.core.cache import cache
from django.http import HttpRequest, HttpResponse

from ..models import SessionAnmeldedienst
from . import VORGANG_DAUER, Angaben, AnmeldeError

#: Cookie, das eine laufende SAML-Anmeldung an den Browser bindet
COOKIE: Final = "mandari_sso_saml"
#: NameID-Formate, die sich bei jeder Anmeldung ändern und daher kein Konto wiederfinden
FLUECHTIG: Final = "urn:oasis:names:tc:SAML:2.0:nameid-format:transient"
EMAIL_FORMAT: Final = "urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress"
#: Spielraum für Zeitangaben (Sekunden)
SPIELRAUM: Final = 60
#: Größte angenommene Antwort (Base64)
MAX_ANTWORT: Final = 512 * 1024

NICHT_VERFUEGBAR: Final = "Die Anmeldung über SAML ist auf dieser Installation nicht verfügbar."
UNGUELTIG: Final = "Die Antwort des Anmeldedienstes ist ungültig."
ABGELAUFEN: Final = "Die Anmeldung hat zu lange gedauert oder wurde in einem anderen Browser begonnen. Bitte erneut."
METADATEN_UNGUELTIG: Final = "Die Metadaten des Identitätsdienstes sind ungültig oder nennen keinen Anmeldeendpunkt."

_VORNAME: Final = (
    "givenName",
    "firstName",
    "urn:oid:2.5.4.42",
    "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/givenname",
)
_NACHNAME: Final = (
    "sn",
    "surname",
    "lastName",
    "urn:oid:2.5.4.4",
    "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/surname",
)


def xmlsec1() -> str:
    """Pfad zu ``xmlsec1`` (``SAML_XMLSEC1`` oder im Suchpfad); ohne Programm kein SAML."""
    pfad = str(getattr(settings, "SAML_XMLSEC1", "") or "") or shutil.which("xmlsec1") or ""
    if not pfad:
        raise AnmeldeError(NICHT_VERFUEGBAR, protokoll="xmlsec1 fehlt")
    return pfad


def _konfiguration(dienst: SessionAnmeldedienst, *, entity_id: str, acs_url: str, metadaten: str = "") -> Any:
    from saml2 import BINDING_HTTP_POST
    from saml2.config import SPConfig

    konfiguration = SPConfig()
    konfiguration.load(
        {
            "entityid": entity_id,
            "xmlsec_binary": xmlsec1(),
            "service": {
                "sp": {
                    "name": f"mandari Session {dienst.tenant.name}",
                    "endpoints": {"assertion_consumer_service": [(acs_url, BINDING_HTTP_POST)]},
                    "allow_unsolicited": False,
                    "authn_requests_signed": False,
                    "want_assertions_signed": True,
                    "want_response_signed": False,
                    "only_use_keys_in_metadata": True,
                    "name_id_format_allow_create": True,
                }
            },
            "metadata": {"inline": [metadaten or dienst.saml_metadata]},
            "allow_unknown_attributes": True,
            "accepted_time_diff": SPIELRAUM,
            "delete_tmpfiles": True,
        }
    )
    return konfiguration


def idp_kennung(metadaten: str) -> str:
    """Kennung (entityID) des einzigen Identitätsdienstes mit Anmeldeendpunkt in den Metadaten; sonst ``ValueError``."""
    from saml2.config import Config
    from saml2.mdstore import MetadataStore

    if not metadaten.strip() or len(metadaten) > 2 * 1024 * 1024:
        raise ValueError(METADATEN_UNGUELTIG)
    try:
        programm = xmlsec1()
    except AnmeldeError as exc:
        raise ValueError(exc.meldung) from None
    konfiguration = Config()
    konfiguration.xmlsec_binary = programm
    try:
        speicher = MetadataStore(attrc=[], config=konfiguration)
        speicher.load("inline", metadaten)
    except Exception:
        raise ValueError(METADATEN_UNGUELTIG) from None
    kennungen = [k for k in speicher.keys() if speicher.single_sign_on_service(k)]  # noqa: SIM118 – kein dict
    if len(kennungen) != 1:
        raise ValueError(METADATEN_UNGUELTIG)
    if not list(speicher.certs(kennungen[0], "idpsso", use="signing")):
        raise ValueError(METADATEN_UNGUELTIG)
    return str(kennungen[0])


def sp_metadaten(dienst: SessionAnmeldedienst, *, entity_id: str, acs_url: str) -> str:
    """Metadaten des Service Providers für die Einrichtung beim Identitätsdienst."""
    from saml2.metadata import entity_descriptor

    return str(entity_descriptor(_konfiguration(dienst, entity_id=entity_id, acs_url=acs_url)))


def _vorgang_schluessel(wert: str) -> str:
    return "sso:saml:vorgang:" + hashlib.sha256(wert.encode()).hexdigest()


def anmelden(
    request: HttpRequest, dienst: SessionAnmeldedienst, *, entity_id: str, acs_url: str, weiter: str, pfad: str
) -> HttpResponse:
    """Anfrage an den Identitätsdienst (Redirect) und Vorgang im Cache, gebunden an ein Cookie des Browsers."""
    from saml2 import BINDING_HTTP_REDIRECT
    from saml2.client import Saml2Client

    client = Saml2Client(config=_konfiguration(dienst, entity_id=entity_id, acs_url=acs_url))
    anfrage_id, info = client.prepare_for_authenticate(
        entityid=dienst.saml_idp_entity_id, binding=BINDING_HTTP_REDIRECT
    )
    ziel = dict(info["headers"]).get("Location", "")
    if not ziel:
        raise AnmeldeError(NICHT_VERFUEGBAR, protokoll="kein Anmeldeendpunkt")
    wert = secrets.token_urlsafe(32)
    cache.set(
        _vorgang_schluessel(wert),
        {"mandant": str(dienst.tenant_id), "anfrage": str(anfrage_id), "weiter": weiter, "zeit": int(time.time())},
        VORGANG_DAUER,
    )
    antwort = HttpResponse(status=302)
    antwort["Location"] = ziel
    sicher = request.is_secure()
    antwort.set_cookie(
        COOKIE,
        wert,
        max_age=VORGANG_DAUER,
        path=pfad,
        secure=sicher,
        httponly=True,
        samesite="None" if sicher else "Lax",
    )
    return antwort


def vorgang_einloesen(request: HttpRequest, dienst: SessionAnmeldedienst) -> dict[str, Any]:
    """Den laufenden Vorgang des Browsers holen und dabei löschen (genau einmal)."""
    wert = str(request.COOKIES.get(COOKIE, ""))
    if not wert:
        raise AnmeldeError(ABGELAUFEN, protokoll="SAML: kein Vorgang im Browser")
    schluessel = _vorgang_schluessel(wert)
    vorgang = cache.get(schluessel)
    cache.delete(schluessel)
    if not isinstance(vorgang, dict) or vorgang.get("mandant") != str(dienst.tenant_id):
        raise AnmeldeError(ABGELAUFEN, protokoll="SAML: Vorgang unbekannt oder abgelaufen")
    return vorgang


def antwort_pruefen(
    dienst: SessionAnmeldedienst, saml_response: str, *, anfrage: str, entity_id: str, acs_url: str
) -> Angaben:
    """``SAMLResponse`` prüfen (siehe Moduldokumentation); Ergebnis: die bestätigten Angaben."""
    from saml2 import BINDING_HTTP_POST
    from saml2.client import Saml2Client

    if not saml_response or len(saml_response) > MAX_ANTWORT:
        raise AnmeldeError(UNGUELTIG, protokoll="SAML: Antwort fehlt oder zu groß")
    try:
        base64.b64decode(saml_response, validate=True)
    except (binascii.Error, ValueError):
        raise AnmeldeError(UNGUELTIG, protokoll="SAML: kein Base64") from None
    client = Saml2Client(config=_konfiguration(dienst, entity_id=entity_id, acs_url=acs_url))
    try:
        antwort = client.parse_authn_request_response(saml_response, BINDING_HTTP_POST, outstanding={anfrage: acs_url})
    except Exception as exc:
        raise AnmeldeError(UNGUELTIG, protokoll=f"SAML: {type(exc).__name__}") from None
    if antwort is None or getattr(antwort, "assertion", None) is None or not antwort.name_id:
        raise AnmeldeError(UNGUELTIG, protokoll="SAML: keine Assertion")
    if antwort.in_response_to != anfrage:
        raise AnmeldeError(UNGUELTIG, protokoll="SAML: InResponseTo passt nicht")
    # Aussteller der signierten Assertion (nicht der unsignierten Hülle) und der Antwort
    aussteller = str(getattr(getattr(antwort.assertion, "issuer", None), "text", "") or "").strip()
    if aussteller != dienst.saml_idp_entity_id or str(antwort.issuer() or "") != dienst.saml_idp_entity_id:
        raise AnmeldeError(UNGUELTIG, protokoll="SAML: anderer Aussteller")
    name_id = antwort.name_id
    kennung = str(name_id.text or "").strip()
    if len(kennung) > 255:
        raise AnmeldeError(UNGUELTIG, protokoll="SAML: NameID zu lang")
    if str(getattr(name_id, "format", "") or "") == FLUECHTIG or not kennung:
        raise AnmeldeError(
            "Der Anmeldedienst nennt keine dauerhafte Kennung (NameID). Bitte die Einrichtung prüfen.",
            protokoll="SAML: NameID transient",
        )
    _einmalig(dienst, str(antwort.assertion.id), int(getattr(antwort, "not_on_or_after", 0) or 0))
    return _angaben(dienst, antwort, aussteller)


def _einmalig(dienst: SessionAnmeldedienst, kennung: str, bis: int) -> None:
    """Jede Assertion nur einmal (Cache bis zum Ende ihrer Gültigkeit, mindestens ``VORGANG_DAUER``)."""
    dauer = max(VORGANG_DAUER, bis - int(time.time()) + SPIELRAUM) if bis else VORGANG_DAUER
    schluessel = "sso:saml:assertion:" + hashlib.sha256(f"{dienst.tenant_id}:{kennung}".encode()).hexdigest()
    if not kennung or not cache.add(schluessel, 1, dauer):
        raise AnmeldeError(UNGUELTIG, protokoll="SAML: Assertion schon verwendet")


def _werte(identitaet: dict[str, Any], *namen: str) -> list[str]:
    for name in namen:
        werte = identitaet.get(name)
        if werte:
            return [str(wert) for wert in (werte if isinstance(werte, list) else [werte])]
    return []


def _angaben(dienst: SessionAnmeldedienst, antwort: Any, aussteller: str) -> Angaben:
    identitaet = dict(antwort.get_identity() or {})
    name_id = antwort.name_id
    email = next(iter(_werte(identitaet, dienst.email_attribute or "email")), "")
    if not email and str(getattr(name_id, "format", "") or "") == EMAIL_FORMAT:
        email = str(name_id.text or "")
    kontexte = {str(eintrag[0]) for eintrag in (antwort.authn_info() or []) if eintrag and eintrag[0]}
    erlaubte = {str(wert) for wert in dienst.mfa_values}
    return Angaben(
        issuer=aussteller,
        subject=str(name_id.text).strip(),
        email=email.strip(),
        email_verified=None,
        vorname=next(iter(_werte(identitaet, *_VORNAME)), "")[:150],
        nachname=next(iter(_werte(identitaet, *_NACHNAME)), "")[:150],
        gruppen=tuple(_werte(identitaet, dienst.groups_attribute or "groups")),
        mfa=bool(kontexte & erlaubte),
        nachweis=f"AuthnContext={','.join(sorted(kontexte))[:150]}",
    )
