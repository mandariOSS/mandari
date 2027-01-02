# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einrichtung des Anmeldedienstes eines Mandanten (Issue #95), aufgerufen vom Befehl ``session.sso.configure``.

Regeln beim Speichern:

- **Adressen** (Aussteller, Adresse der SAML-Metadaten) nur nach ``netz.adresse_pruefen``: https, öffentlicher Host
  oder vom Betrieb freigegeben.
- **Einschalten** nur vollständig: OpenID Connect mit Aussteller, Client-ID und Client-Secret, SAML mit gültigen
  Metadaten (abgerufen von der Adresse, wenn kein XML eingefügt ist), dazu mindestens eine erlaubte E-Mail-Domain
  und eine Rolle (aus einer Gruppe oder als Standardrolle). Beim Einschalten von OpenID Connect wird die Discovery
  einmal abgerufen.
- **Rollen** nur aus diesem Mandanten.
- **Client-Secret** verschlüsselt mit dem Schlüssel des Mandanten; ohne Angabe bleibt das gespeicherte, außer
  Aussteller oder Client-ID ändern sich: Dann gilt es nicht mehr (es ginge sonst an einen anderen Token-Endpunkt).
- **Bestätigte Domains** setzt nur der Betrieb (Admin von mandari), nie der Mandant: Erst sie öffnen den ersten Login.

Ergebnis ist die Liste der geänderten Felder fürs Prüfprotokoll, nie Werte von Geheimnissen.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

from django.core.exceptions import ValidationError

from ..models import SessionAnmeldedienst, SessionRole, SessionTenant
from . import AnmeldeError, netz

UNVOLLSTAENDIG_OIDC: Final = "Zum Einschalten braucht es Aussteller, Client-ID und Client-Secret."
UNVOLLSTAENDIG_SAML: Final = "Zum Einschalten braucht es die Metadaten des Identitätsdienstes."
OHNE_DOMAIN: Final = "Zum Einschalten braucht es mindestens eine erlaubte E-Mail-Domain."
OHNE_ROLLE: Final = "Zum Einschalten braucht es eine Rolle: aus einer Gruppe oder als Rolle ohne passende Gruppe."
ROLLE_UNBEKANNT: Final = "Eine der Rollen gibt es in diesem Mandanten nicht."
DOMAIN_UNGUELTIG: Final = "Bitte E-Mail-Domains ohne @ angeben, z. B. stadt-musterstadt.de."
NICHT_ERREICHBAR: Final = "Der Anmeldedienst ist unter dieser Adresse nicht erreichbar oder falsch eingerichtet."

_DOMAIN: Final = re.compile(r"^(?=.{3,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
#: Felder, die die Quittung bzw. das Protokoll bei Änderung nennt (Name im Modell)
FELDER: Final = (
    "enabled",
    "protocol",
    "display_name",
    "oidc_issuer",
    "oidc_client_id",
    "oidc_scopes",
    "saml_metadata_url",
    "email_attribute",
    "groups_attribute",
    "allowed_domains",
    "create_accounts",
    "group_roles",
    "default_role_id",
    "mfa_from_idp",
    "mfa_values",
    "max_session_hours",
)


def fuer_mandant(tenant: SessionTenant) -> SessionAnmeldedienst | None:
    return SessionAnmeldedienst.objects.filter(tenant=tenant).first()


def aktiv(tenant: SessionTenant) -> SessionAnmeldedienst | None:
    """Der eingeschaltete Anmeldedienst des Mandanten, sonst ``None``."""
    return SessionAnmeldedienst.objects.select_related("tenant").filter(tenant=tenant, enabled=True).first()


def client_secret(dienst: SessionAnmeldedienst) -> str:
    return str(dienst.get_oidc_client_secret_decrypted() or "")  # type: ignore[attr-defined]


def domains(werte: Sequence[Any]) -> list[str]:
    ergebnis: list[str] = []
    for wert in werte:
        domain = str(wert).strip().lower().lstrip("@").rstrip(".")
        if not domain:
            continue
        if not _DOMAIN.match(domain):
            raise ValidationError(DOMAIN_UNGUELTIG)
        if domain not in ergebnis:
            ergebnis.append(domain)
    return ergebnis


def _gruppenrollen(tenant: SessionTenant, eintraege: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    ergebnis = []
    kennungen = {str(eintrag.get("role", "")) for eintrag in eintraege}
    vorhanden = {
        str(pk)
        for pk in SessionRole.objects.filter(tenant=tenant, is_active=True, pk__in=kennungen).values_list(
            "pk", flat=True
        )
    }
    for eintrag in eintraege:
        gruppe, rolle = str(eintrag.get("group", "")).strip(), str(eintrag.get("role", ""))
        if not gruppe:
            continue
        if rolle not in vorhanden:
            raise ValidationError(ROLLE_UNBEKANNT)
        if {"gruppe": gruppe, "rolle": rolle} not in ergebnis:
            ergebnis.append({"gruppe": gruppe, "rolle": rolle})
    return ergebnis


def speichern(tenant: SessionTenant, inhalt: Mapping[str, Any]) -> tuple[SessionAnmeldedienst, list[str]]:
    """Einrichtung anlegen oder ändern (Regeln oben); ``ValidationError`` mit fester Meldung."""
    dienst = SessionAnmeldedienst.objects.select_for_update().filter(tenant=tenant).first() or SessionAnmeldedienst(
        tenant=tenant
    )
    vorher = {feld: getattr(dienst, feld) for feld in FELDER}
    dienst.enabled = bool(inhalt["enabled"])
    dienst.protocol = str(inhalt["protocol"])
    dienst.display_name = str(inhalt.get("display_name") or dienst.display_name).strip()[:100]
    dienst.oidc_issuer = netz.adresse_pruefen(str(inhalt["oidc_issuer"])) if inhalt.get("oidc_issuer") else ""
    dienst.oidc_client_id = str(inhalt.get("oidc_client_id", "")).strip()
    dienst.oidc_scopes = _scopes(str(inhalt.get("oidc_scopes") or dienst.oidc_scopes))
    dienst.saml_metadata_url = (
        netz.adresse_pruefen(str(inhalt["saml_metadata_url"])) if inhalt.get("saml_metadata_url") else ""
    )
    dienst.email_attribute = str(inhalt.get("email_attribute") or "email").strip()[:200]
    dienst.groups_attribute = str(inhalt.get("groups_attribute") or "groups").strip()[:200]
    dienst.allowed_domains = domains(inhalt.get("allowed_domains") or [])
    dienst.create_accounts = bool(inhalt.get("create_accounts", True))
    dienst.group_roles = _gruppenrollen(tenant, inhalt.get("group_roles") or [])
    standard = str(inhalt.get("default_role") or "")
    dienst.default_role = (
        SessionRole.objects.filter(tenant=tenant, is_active=True, pk=standard).first() if standard else None
    )
    if standard and dienst.default_role is None:
        raise ValidationError(ROLLE_UNBEKANNT)
    dienst.mfa_from_idp = bool(inhalt.get("mfa_from_idp", False))
    dienst.mfa_values = [str(wert).strip()[:300] for wert in inhalt.get("mfa_values") or [] if str(wert).strip()][:10]
    dienst.max_session_hours = int(inhalt.get("max_session_hours") or dienst.max_session_hours or 10)
    geheim_neu = str(inhalt.get("oidc_client_secret") or "").strip()
    if not geheim_neu and (
        dienst.oidc_issuer != vorher["oidc_issuer"] or dienst.oidc_client_id != vorher["oidc_client_id"]
    ):
        # Ein anderer Aussteller bekäme sonst beim nächsten Login das bisherige Secret
        geheim_entfernt = bool(dienst.oidc_client_secret_encrypted)
        dienst.oidc_client_secret_encrypted = None
    else:
        geheim_entfernt = False
    _saml_metadaten(dienst, str(inhalt.get("saml_metadata") or "").strip())
    if dienst.enabled:
        _vollstaendig(dienst, geheim_neu)
    dienst.save()
    geaendert = [feld for feld in FELDER if getattr(dienst, feld) != vorher[feld]]
    if geheim_neu:
        dienst.set_oidc_client_secret_encrypted(geheim_neu)  # type: ignore[attr-defined]
        dienst.save(update_fields=["oidc_client_secret_encrypted", "updated_at"])
    if geheim_neu or geheim_entfernt:
        geaendert.append("oidc_client_secret")
    return dienst, geaendert


def _scopes(wert: str) -> str:
    teile = [
        teil for teil in re.split(r"[\s,]+", wert) if teil and re.fullmatch(r"[\x21\x23-\x5b\x5d-\x7e]{1,100}", teil)
    ]
    if "openid" not in teile:
        teile.insert(0, "openid")
    return " ".join(dict.fromkeys(teile))[:300]


def _saml_metadaten(dienst: SessionAnmeldedienst, xml: str) -> None:
    """Eingefügte Metadaten übernehmen oder von der Adresse abrufen; Kennung des Identitätsdienstes daraus."""
    from . import saml

    if not xml and dienst.protocol == SessionAnmeldedienst.SAML and dienst.saml_metadata_url and dienst.enabled:
        try:
            xml = netz.holen(dienst.saml_metadata_url, accept="application/samlmetadata+xml, application/xml").decode(
                "utf-8"
            )
        except (netz.NetzError, UnicodeDecodeError):
            raise ValidationError(NICHT_ERREICHBAR) from None
    if not xml:
        return
    try:
        dienst.saml_idp_entity_id = saml.idp_kennung(xml)
    except ValueError as exc:
        raise ValidationError(str(exc)) from None
    dienst.saml_metadata = xml


def _vollstaendig(dienst: SessionAnmeldedienst, geheim_neu: str) -> None:
    if dienst.protocol == SessionAnmeldedienst.OIDC:
        if not (dienst.oidc_issuer and dienst.oidc_client_id and (geheim_neu or dienst.oidc_client_secret_encrypted)):
            raise ValidationError(UNVOLLSTAENDIG_OIDC)
        from . import oidc

        oidc.discovery_vergessen(dienst)
        try:
            oidc.discovery(dienst)
        except AnmeldeError:
            raise ValidationError(NICHT_ERREICHBAR) from None
    elif not (dienst.saml_metadata and dienst.saml_idp_entity_id):
        raise ValidationError(UNVOLLSTAENDIG_SAML)
    if not dienst.allowed_domains:
        raise ValidationError(OHNE_DOMAIN)
    if not dienst.group_roles and dienst.default_role is None:
        raise ValidationError(OHNE_ROLLE)
