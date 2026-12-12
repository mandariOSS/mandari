# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Suchindex der eigenen Inhalte einer Organisation (Issue #1698), verschlüsselt mit dem Mandantenschlüssel.

Je durchsuchbarem Objekt eine Zeile mit zwei verschlüsselten Teilen: dem **Suchteil** (Stämme mit Häufigkeit,
Titel, Angaben für die Anzeige, Vektoren; ``kern.verpacken``) und dem **Text** (für Ausschnitte und Phrasen;
``kern.text_verpacken``). Lesbar sind nur Art, Kennung und Zeitpunkt der Änderung. Ein gelöschtes Objekt hinterlässt
eine leere Zeile (Grabstein), damit Prozesse mit einem geladenen Bestand es beim Abgleich entfernen; ``work_suchindex
aufraeumen`` löscht alte Grabsteine.

``SuchStand`` hält je Organisation die Generation des Index (ein Neuaufbau erhöht sie, Prozesse laden dann alles neu)
und den Stand des Aufbaus.
"""

from __future__ import annotations

from typing import Any

from django.db import models
from django.db.models.functions import Now

from apps.common.encryption import EncryptionMixin

#: Arten der Einträge (Schlüssel und Bezeichnung); was sie bedeuten und wie sie geprüft werden: ``arten``
ARTEN: tuple[tuple[str, str], ...] = (
    ("dokument", "Dokument"),
    ("datei", "Datei"),
    ("dokument_kommentar", "Kommentar zu einem Dokument"),
    ("aufgabe", "Aufgabe"),
    ("aufgabe_kommentar", "Kommentar zu einer Aufgabe"),
    ("vorlagen_kommentar", "Kommentar zu einer Vorlage"),
    ("vorbereitung", "Notiz zur Sitzungsvorbereitung"),
    ("top_notiz", "Notiz zu einem Tagesordnungspunkt"),
    ("private_notiz", "Private Notiz"),
    ("redebeitrag", "Redebeitrag"),
    ("position", "Position"),
    ("fraktionssitzung", "Fraktionssitzung"),
    ("fraktions_top", "Tagesordnungspunkt einer Fraktionssitzung"),
    ("protokoll", "Protokolleintrag"),
    ("beschluss", "Beschluss"),
    ("termin", "Termin"),
    ("terminumfrage", "Terminumfrage"),
)


class SuchEintrag(EncryptionMixin, models.Model):
    """Ein Objekt im Suchindex einer Organisation; Inhalt nur verschlüsselt."""

    organization = models.ForeignKey(
        "tenants.Organization", on_delete=models.CASCADE, related_name="+", verbose_name="Organisation"
    )
    art = models.CharField("Art", max_length=32, choices=ARTEN)
    objekt = models.UUIDField("Objekt")
    such_encrypted = models.BinaryField("Suchteil (verschlüsselt)", blank=True, default=b"")
    text_encrypted = models.BinaryField("Text (verschlüsselt)", blank=True, default=b"")
    #: Zeitpunkt, zu dem die Quelle für diesen Eintrag gelesen wurde: Ein älterer Stand überschreibt keinen jüngeren
    quelle_stand = models.DateTimeField("Stand der Quelle", null=True, blank=True)
    #: Zeitpunkt des Schreibens, unmittelbar vor dem Festschreiben gesetzt: Prozesse laden ab hier nach
    geaendert = models.DateTimeField("Geändert", db_default=Now())

    class Meta:
        app_label = "work"
        verbose_name = "Eintrag im Suchindex"
        verbose_name_plural = "Einträge im Suchindex"
        constraints = [
            models.UniqueConstraint(fields=["organization", "art", "objekt"], name="work_sucheintrag_eindeutig"),
        ]
        indexes = [models.Index(fields=["organization", "geaendert"], name="work_sucheintrag_stand")]

    def __str__(self) -> str:
        return f"{self.art}:{self.objekt}"

    @property
    def geloescht(self) -> bool:
        return not self.such_encrypted

    def get_encryption_organization(self) -> Any:
        return self.organization


class SuchStand(models.Model):
    """Generation und Aufbau des Suchindex einer Organisation."""

    organization = models.OneToOneField(
        "tenants.Organization", on_delete=models.CASCADE, related_name="+", verbose_name="Organisation"
    )
    #: Ein Neuaufbau erhöht die Generation; Prozesse mit älterer Generation laden den Bestand neu
    generation = models.PositiveIntegerField("Generation", default=1)
    #: Wann der letzte vollständige Aufbau begann und endete (leer: noch nie aufgebaut bzw. läuft)
    aufbau_begonnen = models.DateTimeField("Aufbau begonnen", null=True, blank=True)
    aufgebaut = models.DateTimeField("Aufgebaut", null=True, blank=True)

    class Meta:
        app_label = "work"
        verbose_name = "Stand des Suchindex"
        verbose_name_plural = "Stände des Suchindex"

    def __str__(self) -> str:
        return f"Suchindex {self.organization_id} (Generation {self.generation})"


class SuchSchnappschuss(EncryptionMixin, models.Model):
    """Teil eines Schnappschusses des ganzen Index einer Organisation (``kern.Bestand.schnappschuss``), verschlüsselt.

    Ein Prozess, der den Bestand neu lädt, nimmt den Schnappschuss und lädt nur die Einträge nach, die seit ``stand``
    geändert wurden; das spart den Aufbau des Index Wort für Wort. Große Schnappschüsse liegen in Teilen (``teil``),
    jeder für sich verschlüsselt (so wechselt ``rotate_encryption`` auch hier den Schlüssel Zeile für Zeile).
    """

    organization = models.ForeignKey(
        "tenants.Organization", on_delete=models.CASCADE, related_name="+", verbose_name="Organisation"
    )
    #: Generation des Index (``SuchStand``), aus der er stammt; eine andere Generation macht ihn ungültig
    generation = models.PositiveIntegerField("Generation")
    teil = models.PositiveIntegerField("Teil")
    #: Jüngste Änderung der Einträge, die er enthält
    stand = models.DateTimeField("Stand")
    daten_encrypted = models.BinaryField("Daten (verschlüsselt)", blank=True, default=b"")

    class Meta:
        app_label = "work"
        verbose_name = "Schnappschuss des Suchindex"
        verbose_name_plural = "Schnappschüsse des Suchindex"
        constraints = [
            models.UniqueConstraint(fields=["organization", "teil"], name="work_suchschnappschuss_eindeutig"),
        ]

    def __str__(self) -> str:
        return f"Schnappschuss {self.organization_id} Teil {self.teil}"

    def get_encryption_organization(self) -> Any:
        return self.organization
