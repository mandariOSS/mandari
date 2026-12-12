# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Schlüsseltresor (Issue #1696): Personenschlüssel und Vernichtungsprotokoll.

Die Tabellen liegen in der Datenbank ``settings.TRESOR_DATENBANK`` – im eigenen Betrieb ein eigener PostgreSQL-Server
ohne WAL-Archiv, mit eigener Sicherung (7 Tage), damit ein vernichteter Schlüssel nicht in Dump, WAL-Archiv oder
restic-Sicherung der Hauptdatenbank weiterlebt (``docs/adr/20261202-personenschluessel-tresor.md``). Ohne
``TRESOR_DATABASE_URL`` liegen sie in der Hauptdatenbank; dann wirkt eine Löschung in den Sicherungen erst nach deren
Frist.

Die Hauptdatenbank kennt nur Kennungen von Schlüsseln (im Geheimtext ``enc:v1:p:<kennung>:…`` und am Inhaber,
etwa ``accounts.User.personenschluessel``), nie Schlüssel.
"""

from __future__ import annotations

import uuid

from django.db import models
from django.utils import timezone


class Personenschluessel(models.Model):
    """Ein zufälliger 256-Bit-Schlüssel je Person, eingepackt mit dem Hauptschlüssel."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    #: AES-256-GCM mit dem Hauptschlüssel (``apps.common.encryption.encrypt_key``)
    eingepackt = models.BinaryField(verbose_name="Schlüssel (eingepackt)")
    erzeugt_am = models.DateTimeField(default=timezone.now, db_index=True, verbose_name="Erzeugt am")
    #: in einer Sicherung des Tresors enthalten (``manage.py tresor_sicherung_bestaetigen``)
    gesichert = models.BooleanField(default=False, verbose_name="Gesichert")
    #: leer: Vorrat; gesetzt: einer Person zugeordnet
    vergeben_am = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name="Vergeben am")

    class Meta:
        verbose_name = "Personenschlüssel"
        verbose_name_plural = "Personenschlüssel"

    def __str__(self) -> str:
        return f"Personenschlüssel {self.id}"


class Vernichtung(models.Model):
    """Vernichtungsprotokoll: welche Schlüsselkennung wann und aus welchem Anlass vernichtet wurde – ohne Personendaten."""

    class Anlass(models.TextChoices):
        KONTO_GELOESCHT = "konto_geloescht", "Konto gelöscht"
        PERSON_GELOESCHT = "person_geloescht", "Person gelöscht"
        LOESCHFRIST = "loeschfrist", "Löschfrist abgelaufen"
        BUERGERDATEN_GELOESCHT = "buergerdaten_geloescht", "Bürgerdaten gelöscht"
        ABGLEICH = "abgleich", "Abgleich nach Wiederherstellung"

    schluessel_id = models.UUIDField(primary_key=True, verbose_name="Schlüsselkennung")
    vernichtet_am = models.DateTimeField(default=timezone.now, verbose_name="Vernichtet am")
    anlass = models.CharField(max_length=40, choices=Anlass.choices, verbose_name="Anlass")

    class Meta:
        verbose_name = "Vernichteter Schlüssel"
        verbose_name_plural = "Vernichtete Schlüssel"

    def __str__(self) -> str:
        return f"Vernichtet {self.schluessel_id}"
