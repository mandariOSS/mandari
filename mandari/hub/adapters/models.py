# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anbindungen und Zustellprotokoll der Ausgangsadapter (``docs/adr/20260929-adapter-rahmen.md``, Abschnitt „Ausgang“).

**Anbindung** (``hub_adapter_anbindung``): je Mandant und Adapter Adresse, Einstellungen und Zugangsdaten des
Fremdsystems, zusammen in einer Spalte mit dem Hauptschlüssel verschlüsselt (Plattform-Verschlüsselung laut A9,
``apps.common.crypto_registry``). Die Anbindung liegt bei der Drehscheibe, nicht im Fachmodul: Zugangsdaten verlassen
sie nie, der Betrieb sieht alle Anbindungen an einer Stelle, und die Drehscheibe hängt nicht an den Tabellen eines
Fachmoduls (``tenant_ref`` statt Fremdschlüssel). Das Fachmodul legt sie über seinen Befehl an und ruft dafür
``hub.adapters.anbindungen`` auf; wird ein Mandant gelöscht, entfernt es seine Anbindungen dort mit.

**Zustellung** (``hub_delivery``): Je Adapter und Idempotenzschlüssel eine Zeile: Status, Zahl der Versuche, fester
Fehlercode, HTTP-Status der letzten Antwort und die Kennung, unter der das Fremdsystem die Nachricht führt (Belegnummer, Dokumentkennung im DMS).
**Keine Inhalte:** weder Nutzlast noch Antworttext, auch nicht im Fehlerfall.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from django.db import models

from apps.common.encryption import decrypt_key, encrypt_key


class Zustellstatus(models.TextChoices):
    LAEUFT = "laeuft", "wird zugestellt"
    ZUGESTELLT = "zugestellt", "zugestellt"
    WIEDERHOLEN = "wiederholen", "wird wiederholt"
    ABGELEHNT = "abgelehnt", "abgelehnt"
    PROBE = "probe", "Probelauf"


#: Endzustände: Ein weiterer Versuch mit demselben Schlüssel stellt nichts mehr zu
ABGESCHLOSSEN = (Zustellstatus.ZUGESTELLT, Zustellstatus.ABGELEHNT)


class Zustellung(models.Model):
    """Eine Zustellung eines Ausgangsadapters an ein Fremdsystem (ohne Inhalte)."""

    id = models.BigAutoField(primary_key=True)
    adapter = models.CharField("Adapter", max_length=80, help_text="z. B. finanzverfahren.sap_s4")
    schluessel = models.CharField("Idempotenzschlüssel", max_length=200)
    tenant_ref = models.TextField("Mandant", help_text="session:<uuid>, org:<uuid> oder source:<uuid>")
    event_id = models.UUIDField("Ereignis-ID", null=True, blank=True)
    event_type = models.TextField("Ereignistyp", blank=True)
    aggregate_id = models.UUIDField("Objekt-ID", null=True, blank=True)
    status = models.CharField("Status", max_length=20, choices=Zustellstatus.choices, default=Zustellstatus.LAEUFT)
    versuche = models.PositiveIntegerField("Versuche", default=0)
    code = models.CharField("Ergebnis", max_length=40, blank=True, help_text="fester Code, z. B. ok oder anmeldung")
    antwortcode = models.PositiveSmallIntegerField("HTTP-Status", null=True, blank=True)
    referenz = models.CharField(
        "Kennung im Fremdsystem", max_length=200, blank=True, help_text="Belegnummer, Dokumentkennung o. Ä."
    )
    erster_versuch = models.DateTimeField("erster Versuch", auto_now_add=True)
    letzter_versuch = models.DateTimeField("letzter Versuch", null=True, blank=True)
    zugestellt_am = models.DateTimeField("zugestellt am", null=True, blank=True)

    class Meta:
        db_table = "hub_delivery"
        verbose_name = "Zustellung"
        verbose_name_plural = "Zustellprotokoll"
        constraints = [models.UniqueConstraint(fields=["adapter", "schluessel"], name="hub_delivery_schluessel")]
        indexes = [
            models.Index(fields=["tenant_ref", "adapter", "-letzter_versuch"], name="hub_delivery_mandant"),
            models.Index(fields=["adapter", "status"], name="hub_delivery_status"),
            models.Index(fields=["aggregate_id"], name="hub_delivery_objekt"),
        ]

    def __str__(self) -> str:
        return f"{self.adapter} {self.schluessel} ({self.status})"


class Anbindung(models.Model):
    """Anbindung eines Mandanten an ein Fremdsystem über einen Ausgangsadapter (verschlüsselt, ohne Inhalte)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant_ref = models.TextField("Mandant", help_text="session:<uuid> oder org:<uuid>")
    adapter = models.CharField("Adapter", max_length=80, help_text="z. B. finanzverfahren.sap_s4")
    aktiv = models.BooleanField("eingeschaltet", default=False)
    #: Adresse, Einstellungen und Zugangsdaten als JSON, mit dem Hauptschlüssel verschlüsselt (AES-256-GCM)
    daten_verschluesselt = models.BinaryField(
        "Adresse, Einstellungen und Zugang (verschlüsselt)", null=True, blank=True
    )
    geprueft_am = models.DateTimeField("zuletzt geprüft", null=True, blank=True)
    pruefergebnis = models.CharField("Ergebnis der Prüfung", max_length=40, blank=True)
    erstellt_am = models.DateTimeField("angelegt am", auto_now_add=True)
    geaendert_am = models.DateTimeField("geändert am", auto_now=True)

    class Meta:
        db_table = "hub_adapter_anbindung"
        verbose_name = "Anbindung"
        verbose_name_plural = "Anbindungen"
        constraints = [models.UniqueConstraint(fields=["tenant_ref", "adapter"], name="hub_anbindung_eindeutig")]

    def __str__(self) -> str:
        return f"{self.adapter} ({self.tenant_ref})"

    def daten(self) -> dict[str, Any]:
        """
        Entschlüsselt: ``adresse`` (Text), ``einstellungen`` und ``zugang`` (je Wörterbuch), ``ziele`` (früher benutzte
        Ziele des Adapters, ``OutboundAdapter.ziel``; Liste, fehlt bei Anbindungen ohne).
        """
        roh = self.daten_verschluesselt
        if not roh:
            return {"adresse": "", "einstellungen": {}, "zugang": {}, "ziele": []}
        werte: dict[str, Any] = json.loads(decrypt_key(bytes(roh)).decode("utf-8"))
        werte.setdefault("ziele", [])
        return werte

    def daten_setzen(
        self,
        *,
        adresse: str,
        einstellungen: dict[str, str],
        zugang: dict[str, str],
        ziele: list[str] | None = None,
    ) -> None:
        werte: dict[str, Any] = {"adresse": adresse, "einstellungen": einstellungen, "zugang": zugang}
        if ziele:
            werte["ziele"] = sorted(set(ziele))
        klartext = json.dumps(werte, sort_keys=True)
        self.daten_verschluesselt = encrypt_key(klartext.encode("utf-8"))

    @property
    def adresse(self) -> str:
        return str(self.daten().get("adresse") or "")

    @property
    def einstellungen(self) -> dict[str, str]:
        return dict(self.daten().get("einstellungen") or {})

    @property
    def zugang(self) -> dict[str, str]:
        return dict(self.daten().get("zugang") or {})

    @property
    def bereit(self) -> bool:
        """Eingeschaltet und mit Adresse: nur dann stellt der Adapter zu."""
        return bool(self.aktiv and self.adresse)
