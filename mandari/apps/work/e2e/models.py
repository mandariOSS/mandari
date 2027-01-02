# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Schlüsseldienst der Ende-zu-Ende-Verschlüsselung (Issue #1697): nur öffentliche Schlüssel und Chiffrat.

Alles gehört einer Mitgliedschaft (Identität je Mitgliedschaft) und fällt mit ihr weg (``CASCADE``). Die Organisation
steht zusätzlich an jeder Zeile, damit jede Abfrage nach dem Mandanten filtert. Keine Zeile enthält einen privaten
Schlüssel oder Klartext: Geräteschlüssel, Einmalschlüssel und Cross-Signing-Schlüssel sind öffentlich, Nachrichten an
Geräte sind Olm-Chiffrat (oder Verifizierungsschritte ohne Geheimnis), Sicherung und Tresor sind im Browser
verschlüsselt.
"""

from __future__ import annotations

import uuid

from django.db import models

#: Server-Teil aller Kennungen im Matrix-Format; nie aufgelöst, nur Namensraum
SERVER: str = "e2e.mandari"


def matrix_kennung(membership_id: uuid.UUID | str) -> str:
    """Kennung der Identität einer Mitgliedschaft (``@<uuid>:e2e.mandari``)."""
    return f"@{membership_id}:{SERVER}"


def raum_kennung(organization_id: uuid.UUID | str) -> str:
    """Kennung der Gruppe einer Organisation für Kommentare."""
    return f"!kommentare-{organization_id}:{SERVER}"


def mitgliedschaft_aus(kennung: str) -> uuid.UUID | None:
    """Mitgliedschaft aus ``@<uuid>:e2e.mandari``; ``None`` bei jeder anderen Form."""
    if not isinstance(kennung, str) or not kennung.startswith("@") or not kennung.endswith(f":{SERVER}"):
        return None
    try:
        return uuid.UUID(kennung[1 : -len(SERVER) - 1])
    except ValueError:
        return None


class E2ERaum(models.Model):
    """Ende-zu-Ende-Verschlüsselung der Kommentare einer Organisation: an oder aus (Standard: kein Eintrag = aus)."""

    organization = models.OneToOneField(
        "tenants.Organization", on_delete=models.CASCADE, related_name="e2e_raum", verbose_name="Organisation"
    )
    aktiv = models.BooleanField(default=False, verbose_name="Kommentare Ende-zu-Ende verschlüsseln")
    geaendert_am = models.DateTimeField(auto_now=True, verbose_name="Geändert am")

    class Meta:
        verbose_name = "Ende-zu-Ende-Verschlüsselung"
        verbose_name_plural = "Ende-zu-Ende-Verschlüsselung"

    def __str__(self) -> str:
        return f"{self.organization_id}: {'an' if self.aktiv else 'aus'}"


class E2EGeraet(models.Model):
    """Gerät (Browser-Profil) einer Identität mit seinen öffentlichen Geräteschlüsseln."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey("tenants.Organization", on_delete=models.CASCADE, related_name="+")
    membership = models.ForeignKey(
        "tenants.Membership", on_delete=models.CASCADE, related_name="e2e_geraete", verbose_name="Mitgliedschaft"
    )
    device_id = models.CharField(max_length=64, verbose_name="Gerätekennung")
    #: Signierte Geräteschlüssel im Matrix-Format (``device_keys``), öffentlich
    schluessel = models.JSONField(default=dict, blank=True, verbose_name="Geräteschlüssel")
    bezeichnung = models.CharField(max_length=100, blank=True, verbose_name="Bezeichnung")
    angelegt_am = models.DateTimeField(auto_now_add=True)
    zuletzt_am = models.DateTimeField(auto_now=True, verbose_name="Zuletzt gesehen")

    class Meta:
        verbose_name = "Gerät (Ende-zu-Ende)"
        verbose_name_plural = "Geräte (Ende-zu-Ende)"
        constraints = [models.UniqueConstraint(fields=["membership", "device_id"], name="e2e_geraet_eindeutig")]
        indexes = [models.Index(fields=["organization", "membership"])]

    def __str__(self) -> str:
        return f"{self.membership_id}/{self.device_id}"


class E2EEinmalschluessel(models.Model):
    """Einmalschlüssel (``signed_curve25519``) oder Ersatzschlüssel eines Geräts; öffentlich."""

    geraet = models.ForeignKey(E2EGeraet, on_delete=models.CASCADE, related_name="einmalschluessel")
    key_id = models.CharField(max_length=100)
    schluessel = models.JSONField()
    #: Ersatzschlüssel (``fallback_keys``): wird abgegeben, wenn keine Einmalschlüssel mehr da sind, und bleibt
    ersatz = models.BooleanField(default=False)
    benutzt = models.BooleanField(default=False)
    angelegt_am = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Einmalschlüssel (Ende-zu-Ende)"
        verbose_name_plural = "Einmalschlüssel (Ende-zu-Ende)"
        constraints = [
            models.UniqueConstraint(fields=["geraet", "key_id", "ersatz"], name="e2e_einmalschluessel_eindeutig")
        ]


class E2ESignierschluessel(models.Model):
    """Öffentlicher Cross-Signing-Schlüssel einer Identität (Haupt-, Selbst- oder Nutzer-Signierschlüssel)."""

    ARTEN = [("master", "Hauptschlüssel"), ("self_signing", "Selbst-Signierschlüssel"), ("user_signing", "Nutzer")]

    organization = models.ForeignKey("tenants.Organization", on_delete=models.CASCADE, related_name="+")
    membership = models.ForeignKey("tenants.Membership", on_delete=models.CASCADE, related_name="e2e_signierschluessel")
    art = models.CharField(max_length=20, choices=ARTEN)
    schluessel = models.JSONField()
    geaendert_am = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Signierschlüssel (Ende-zu-Ende)"
        verbose_name_plural = "Signierschlüssel (Ende-zu-Ende)"
        constraints = [models.UniqueConstraint(fields=["membership", "art"], name="e2e_signierschluessel_eindeutig")]


class E2EGeraeteNachricht(models.Model):
    """Nachricht an ein Gerät (``to-device``), bis das Gerät den Empfang bestätigt."""

    id = models.BigAutoField(primary_key=True)
    organization = models.ForeignKey("tenants.Organization", on_delete=models.CASCADE, related_name="+")
    empfaenger = models.ForeignKey(E2EGeraet, on_delete=models.CASCADE, related_name="nachrichten")
    absender = models.CharField(max_length=255)
    typ = models.CharField(max_length=100)
    #: Olm-Chiffrat (``m.room.encrypted``) oder ein Schritt der Verifizierung ohne Geheimnis
    inhalt = models.JSONField()
    angelegt_am = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Nachricht an ein Gerät (Ende-zu-Ende)"
        verbose_name_plural = "Nachrichten an Geräte (Ende-zu-Ende)"
        indexes = [models.Index(fields=["empfaenger", "id"])]


class E2EAenderung(models.Model):
    """Änderung an den Schlüsseln einer Identität, damit die übrigen Geräte neu abfragen (``device_lists``)."""

    ARTEN = [("changed", "geändert"), ("left", "ausgeschieden")]

    id = models.BigAutoField(primary_key=True)
    organization = models.ForeignKey("tenants.Organization", on_delete=models.CASCADE, related_name="+")
    kennung = models.CharField(max_length=255)
    art = models.CharField(max_length=10, choices=ARTEN, default="changed")
    angelegt_am = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Schlüsseländerung (Ende-zu-Ende)"
        verbose_name_plural = "Schlüsseländerungen (Ende-zu-Ende)"
        indexes = [models.Index(fields=["organization", "id"])]


class E2ESicherung(models.Model):
    """
    Version der Schlüsselsicherung einer Identität. Verfahren ``de.mandari.megolm_backup.v1.a256gcm.curve25519-aes-sha2``
    (Paket der Bibliothek in einer Hülle aus AES-256-GCM, Issue #1940); Sicherungen aus der Zeit davor tragen
    ``m.megolm_backup.v1.curve25519-aes-sha2``, bis der Browser sie umstellt.
    """

    organization = models.ForeignKey("tenants.Organization", on_delete=models.CASCADE, related_name="+")
    membership = models.ForeignKey("tenants.Membership", on_delete=models.CASCADE, related_name="e2e_sicherungen")
    version = models.PositiveIntegerField()
    algorithmus = models.CharField(max_length=100)
    #: Öffentlicher Sicherungsschlüssel samt Signaturen
    auth_data = models.JSONField()
    etag = models.PositiveIntegerField(default=0)
    angelegt_am = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Schlüsselsicherung (Ende-zu-Ende)"
        verbose_name_plural = "Schlüsselsicherungen (Ende-zu-Ende)"
        constraints = [models.UniqueConstraint(fields=["membership", "version"], name="e2e_sicherung_eindeutig")]


class E2ESicherungsSitzung(models.Model):
    """
    Eine Megolm-Sitzung in der Sicherung, eingepackt mit dem öffentlichen Sicherungsschlüssel und zusätzlich mit der
    Hülle aus der Wiederherstellungs-Passphrase (``daten["session_data"]["huelle"]``).
    """

    sicherung = models.ForeignKey(E2ESicherung, on_delete=models.CASCADE, related_name="sitzungen")
    raum = models.CharField(max_length=255)
    sitzung = models.CharField(max_length=255)
    daten = models.JSONField()

    class Meta:
        verbose_name = "Gesicherte Sitzung (Ende-zu-Ende)"
        verbose_name_plural = "Gesicherte Sitzungen (Ende-zu-Ende)"
        constraints = [
            models.UniqueConstraint(fields=["sicherung", "raum", "sitzung"], name="e2e_sicherungssitzung_eindeutig")
        ]


class E2ETresor(models.Model):
    """
    Tresor einer Identität: privater Sicherungsschlüssel und private Cross-Signing-Schlüssel, im Browser mit
    AES-256-GCM verschlüsselt (Schlüssel per HKDF aus der Wiederherstellungs-Passphrase). Der Server kennt die
    Passphrase nie.
    """

    organization = models.ForeignKey("tenants.Organization", on_delete=models.CASCADE, related_name="+")
    membership = models.OneToOneField("tenants.Membership", on_delete=models.CASCADE, related_name="e2e_tresor")
    inhalt = models.JSONField()
    #: Der Tresor vor dem letzten Neueinrichten (mit der früheren Passphrase), bis ``vorher_bis`` oder bis die Person
    #: ihn verwirft: Mit ihm liest sie die frühere Schlüsselsicherung ein, falls das Neueinrichten ein Versehen war
    vorher = models.JSONField(null=True, blank=True, default=None)
    vorher_bis = models.DateTimeField(null=True, blank=True)
    geaendert_am = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Tresor (Ende-zu-Ende)"
        verbose_name_plural = "Tresore (Ende-zu-Ende)"
