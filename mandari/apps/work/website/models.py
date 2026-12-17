# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Verbindung einer Organisation mit ihrer Website (Issue #1961).

Alle Angaben liegen mit dem Mandantenschlüssel der Organisation verschlüsselt (Issue #1695): Domain, Adressen der
Schnittstelle und des MCP-Servers, Name und die Angaben aus ``GET /me`` (Schlüsselname, Kennung, Ablauf, Sprachen,
Stufen je Bereich). Der Schnittstellenschlüssel selbst steht in einem eigenen Binärfeld und wird nur über
``get_key`` gelesen, damit er nie mit dem Objekt in eine Seite oder ein Protokoll gerät.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any

from django.db import models
from django.utils import timezone

from apps.common.encryption import TenantEncryption
from apps.common.feldverschluesselung import (
    EindeutigVerschluesselt,
    Mandantenbezug,
    VerschluesseltesJSONFeld,
    VerschluesseltesTextfeld,
)

#: Stufen einer Website-Schnittstelle, aufsteigend (``x-required-scope.level`` und ``GET /me``)
LESEN = "read"
ENTWERFEN = "draft"
VEROEFFENTLICHEN = "publish"
STUFEN: tuple[str, ...] = (LESEN, ENTWERFEN, VEROEFFENTLICHEN)
STUFE_TEXT: dict[str, str] = {
    "": "kein Zugriff",
    LESEN: "lesen",
    ENTWERFEN: "entwerfen",
    VEROEFFENTLICHEN: "veröffentlichen",
}


def als_dict(wert: object) -> dict[str, Any]:
    """Ein Objekt aus der Antwort einer Website als ``dict``; alles andere (fehlt, Liste, Text) als leeres."""
    return dict(wert) if isinstance(wert, Mapping) else {}


def stufe_rang(stufe: str) -> int:
    """Rang einer Stufe (0 ohne Zugriff, 1 lesen, 2 entwerfen, 3 veröffentlichen); Unbekanntes zählt wie keine."""
    return STUFEN.index(stufe) + 1 if stufe in STUFEN else 0


class Website(EindeutigVerschluesselt, Mandantenbezug, models.Model):
    """Eine Website der Organisation mit Schnittstelle (Website-API v2); je Organisation mehrere möglich."""

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "organization"
    #: Eine Domain je Organisation nur einmal (verglichen nach dem Entschlüsseln)
    eindeutig_verschluesselt = (("organization", "domain"),)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "tenants.Organization", on_delete=models.CASCADE, related_name="websites", verbose_name="Organisation"
    )
    domain = VerschluesseltesTextfeld(max_length=253, verbose_name="Domain", einzeilig=True)
    api_url = VerschluesseltesTextfeld(max_length=300, verbose_name="Adresse der Schnittstelle", einzeilig=True)
    mcp_url = VerschluesseltesTextfeld(
        max_length=300, blank=True, verbose_name="Adresse des MCP-Servers", einzeilig=True
    )
    name = VerschluesseltesTextfeld(max_length=200, blank=True, verbose_name="Name der Website", einzeilig=True)
    #: Angaben aus ``GET /me``: ``key`` (name, prefix, expires_at, rate_limit_per_minute), ``author``, ``languages``,
    #: ``default_language``, ``scopes`` ([{area, label, level}]); beim Verbinden und bei jeder Prüfung erneuert
    angaben = VerschluesseltesJSONFeld(default=dict, blank=True, verbose_name="Angaben der Website")
    key_encrypted = models.BinaryField(blank=True, null=True, verbose_name="Schnittstellenschlüssel (verschlüsselt)")
    connected_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Verbunden von",
    )
    connected_at = models.DateTimeField(default=timezone.now, verbose_name="Verbunden am")
    checked_at = models.DateTimeField(null=True, blank=True, verbose_name="Zuletzt erreicht")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Website"
        verbose_name_plural = "Websites"
        ordering = ["created_at"]

    def __str__(self) -> str:
        return "Website"

    @property
    def audit_repr(self) -> str:
        """Beschreibung im Änderungsprotokoll: ohne Domain und Namen (verschlüsselte Angaben)."""
        return "Website"

    # -- Schlüssel ----------------------------------------------------------------------------------------------

    def set_key(self, schluessel: str) -> None:
        """Schnittstellenschlüssel mit dem Mandantenschlüssel der Organisation ablegen (nicht speichern)."""
        self.key_encrypted = TenantEncryption(self.organization).encrypt(schluessel) if schluessel else None

    def get_key(self) -> str:
        """Schnittstellenschlüssel im Klartext; leer ohne Schlüssel."""
        if not self.key_encrypted:
            return ""
        return TenantEncryption(self.organization).decrypt(bytes(self.key_encrypted))

    # -- Angaben aus GET /me ------------------------------------------------------------------------------------

    @property
    def anzeigename(self) -> str:
        return str(self.name or self.domain)

    @property
    def sprachen(self) -> list[str]:
        sprachen = self._angaben().get("languages") or []
        return [str(s) for s in sprachen if isinstance(s, str)]

    @property
    def standardsprache(self) -> str:
        return str(self._angaben().get("default_language") or (self.sprachen[0] if self.sprachen else ""))

    @property
    def schluessel_kennung(self) -> str:
        """Öffentliche Kennung des Schlüssels (Anfang, z. B. ``vapi_AbCd``), wie sie die Verwaltung der Website zeigt."""
        schluessel = self._angaben().get("key") or {}
        return str(schluessel.get("prefix") or "") if isinstance(schluessel, dict) else ""

    @property
    def schluessel_ablauf(self) -> str:
        schluessel = self._angaben().get("key") or {}
        return str(schluessel.get("expires_at") or "") if isinstance(schluessel, dict) else ""

    @property
    def autor(self) -> str:
        return str(self._angaben().get("author") or "")

    def stufen(self) -> dict[str, str]:
        """Wirksame Stufe je Bereich laut Website (``area`` → ``read``/``draft``/``publish`` oder leer)."""
        ergebnis: dict[str, str] = {}
        for eintrag in self._angaben().get("scopes") or []:
            if isinstance(eintrag, dict) and isinstance(eintrag.get("area"), str):
                ergebnis[eintrag["area"]] = str(eintrag.get("level") or "")
        return ergebnis

    def stufe(self, bereich: str) -> str:
        return self.stufen().get(bereich, "")

    def _angaben(self) -> dict[str, Any]:
        return self.angaben if isinstance(self.angaben, dict) else {}
