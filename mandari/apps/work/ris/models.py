# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fachliche Anker der Work-Verknüpfungen mit dem RIS-Bestand (Issues #547, #868).

Notizen, Positionen, Redebeiträge, Dokumente und Aufgaben hängen an einem Tagesordnungspunkt, Kommentare und
Dokumente an einer Vorlage, Vorbereitung, Redebeiträge, Aufgaben und Fraktionssitzungen an einer Sitzung, Anmerkungen
und Verweise an einer Datei. Veröffentlicht ein RIS einen Stand neu, kann derselbe fachliche Punkt eine andere Zeile
im Bestand werden. Der Anker hält fest, welcher Punkt bzw. welche Vorlage gemeint war (``kennung``, Beschreibung
aus ``hub.ris.neuveroeffentlichung``); der Abgleich (``apps.work.ris.verknuepfungen``) findet sie nach einer
Neuveröffentlichung wieder und hängt die Daten um.

Anker und Protokoll gehören je einer Organisation: Jede hält fest, was sie beim Verknüpfen meinte, und wird für
sich umgehängt und angezeigt – keine Organisation erfährt, ob eine andere am selben Punkt arbeitet. Sie enthalten
nur Angaben aus dem RIS-Bestand und Kennungen, keine Inhalte. Die Kennung des RIS-Objekts ist bewusst kein
Fremdschlüssel: Der Anker soll das harte Aufräumen des Bestands nicht blockieren; ohne Verknüpfung räumt der
Abgleich ihn selbst weg.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from django.db import models

from apps.common.encryption import EncryptedTextField, EncryptionMixin
from apps.common.feldverschluesselung import Mandantenbezug, VerschluesseltesJSONFeld, VerschluesseltesTextfeld


class RisAnker(Mandantenbezug, models.Model):
    """Was eine Verknüpfung aus Work fachlich meinte: ein Tagesordnungspunkt, eine Vorlage, Sitzung oder Datei."""

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "organization"

    ART_TOP = "top"
    ART_VORLAGE = "vorlage"
    ART_SITZUNG = "sitzung"
    ART_DATEI = "datei"
    ART_CHOICES = [
        (ART_TOP, "Tagesordnungspunkt"),
        (ART_VORLAGE, "Vorlage"),
        (ART_SITZUNG, "Sitzung"),
        (ART_DATEI, "Datei"),
    ]

    AKTUELL = "aktuell"
    NICHT_ZUGEORDNET = "nicht_zugeordnet"
    ENTFALLEN = "entfallen"
    MEHRDEUTIG = "mehrdeutig"
    STATUS_CHOICES = [
        (AKTUELL, "Aktuell"),
        (NICHT_ZUGEORDNET, "Nicht zugeordnet (anderer Punkt unter derselben Kennung)"),
        (ENTFALLEN, "Entfallen (gelöscht oder nicht mehr auf der Tagesordnung)"),
        (MEHRDEUTIG, "Mehrdeutig (mehrere mögliche Nachfolger)"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "tenants.Organization", on_delete=models.CASCADE, related_name="ris_anker", verbose_name="Organisation"
    )
    art = models.CharField("Art", max_length=10, choices=ART_CHOICES)
    objekt = models.UUIDField("RIS-Objekt", help_text="Kennung im RIS-Bestand, an der die Work-Daten heute hängen")
    kennung = models.JSONField(
        "Fachliche Kennung", default=dict, blank=True, help_text="Leer, bis der Abgleich sie erstmals erfasst"
    )
    status = models.CharField("Status", max_length=20, choices=STATUS_CHOICES, default=AKTUELL)
    geprueft_am = models.DateTimeField("Zuletzt geprüft", blank=True, null=True)
    bestaetigt_am = models.DateTimeField(
        "Zuletzt bestätigt",
        blank=True,
        null=True,
        help_text="Bis hierhin beschrieb die Kennung das Objekt; später angelegte Datensätze wandern nicht mit",
    )
    status_seit = models.DateTimeField("Status seit", blank=True, null=True)
    #: je Verknüpfung die Kennungen der Datensätze, die von einem früheren Stand stammen und deshalb nie
    #: automatisch umziehen (Gegenstück am Ziel, nach der letzten Bestätigung an einer noch gelisteten Zeile
    #: angelegt, von Hand zurückgedreht)
    zurueckgelassen = VerschluesseltesJSONFeld("Zurückgelassen", default=dict, blank=True)
    frueherer_titel = VerschluesseltesTextfeld(
        "Früherer Titel",
        max_length=300,
        blank=True,
        help_text="Titel des Stands, von dem Zurückgelassenes stammt",
        einzeilig=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "RIS-Anker"
        verbose_name_plural = "RIS-Anker"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "art", "objekt"], name="work_risanker_org_art_objekt_eindeutig"
            )
        ]
        indexes = [models.Index(fields=["art", "objekt"], name="work_risanker_objekt_idx")]

    def __str__(self) -> str:
        return f"{self.get_art_display()} {self.objekt} ({self.status})"


class RisNeuzuordnung(models.Model):
    """Protokoll: Work-Daten wurden nach einer Neuveröffentlichung umgehängt oder sind nicht zuzuordnen."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "tenants.Organization", on_delete=models.CASCADE, related_name="ris_neuzuordnungen", verbose_name="Organisation"
    )
    art = models.CharField("Art", max_length=10, choices=RisAnker.ART_CHOICES)
    von = models.UUIDField("Bisheriges RIS-Objekt")
    nach = models.UUIDField("Neues RIS-Objekt", blank=True, null=True)
    ergebnis = models.CharField("Ergebnis", max_length=20)
    #: je Modell die Kennungen der umgehängten Datensätze (für Nachvollziehbarkeit und Rückweg von Hand)
    verschoben = models.JSONField("Umgehängt", default=dict, blank=True)
    #: je Modell die Kennungen der Datensätze, die wegen eines Gegenstücks am Ziel bleiben mussten
    konflikte = models.JSONField("Nicht umgehängt", default=dict, blank=True)
    #: je Modell die Kennungen der Datensätze, die nach der letzten Bestätigung an einer noch gelisteten Zeile
    #: angelegt wurden und bleiben
    juenger = models.JSONField("Nicht umgehängt (jünger)", default=dict, blank=True)
    erfolgt_am = models.DateTimeField("Erfolgt am", auto_now_add=True)
    zurueckgedreht_am = models.DateTimeField("Zurückgedreht am", blank=True, null=True)

    class Meta:
        verbose_name = "RIS-Neuzuordnung"
        verbose_name_plural = "RIS-Neuzuordnungen"
        ordering = ["-erfolgt_am"]
        indexes = [models.Index(fields=["von"], name="work_risneuzuord_von_idx")]

    def __str__(self) -> str:
        return f"{self.art} {self.von} → {self.nach or '–'} ({self.ergebnis})"


class AnfrageStatistik(EncryptionMixin, models.Model):
    """
    Auswertung der Antwortentwürfe (Issue #1488, Schritt 6): je Organisation, Monat und Art der Anfrage die Zahl der
    Entwürfe, wie viele davon offene Punkte hatten, und Schlagworte, ohne Bezug zu einzelnen Personen.

    Bewusst ohne Anfrage, Entwurf, Anrede, Person, Zeitpunkt und ohne die offenen Punkte selbst (Sätze aus einer Anfrage
    können Namen tragen): Eine Zeile sammelt alle Entwürfe eines Monats. Die Schlagworte nennt das Modell (Zeile
    ``THEMEN:``), nur aus dem festen Katalog (``apps.work.ris.auswertung.THEMEN_KATALOG``); sie liegen verschlüsselt
    wie jeder Inhalt der Organisation (#1695). Zeilen älter als 13 Monate löschen jede Erfassung und der Zeitplan
    ``befehl:anfragen_abholen``.
    """

    ARTEN = (("buerger", "Bürgeranfrage"), ("presse", "Presseanfrage"))

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "tenants.Organization", on_delete=models.CASCADE, related_name="anfrage_statistik", verbose_name="Organisation"
    )
    monat = models.DateField("Monat", help_text="Erster Tag des Monats")
    art = models.CharField("Art der Anfrage", max_length=20, choices=ARTEN)
    anzahl = models.PositiveIntegerField("Entwürfe", default=0)
    mit_offenen_punkten = models.PositiveIntegerField("Entwürfe mit offenen Punkten", default=0)
    #: Schlagwort → Zahl der Entwürfe, als JSON (``zaehler("themen")``)
    themen_encrypted = EncryptedTextField(blank=True, null=True, verbose_name="Themen")
    #: Schlagwort → Zahl der Entwürfe mit offenen Punkten (wozu die Ratsdaten nicht reichten)
    themen_offen_encrypted = EncryptedTextField(blank=True, null=True, verbose_name="Themen mit offenen Punkten")

    class Meta:
        verbose_name = "Auswertung der Anfragen"
        verbose_name_plural = "Auswertungen der Anfragen"
        ordering = ["-monat", "art"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "monat", "art"], name="work_anfragestatistik_eine_je_monat")
        ]

    def __str__(self) -> str:
        return f"{self.monat:%m/%Y} {self.art}: {self.anzahl}"

    def get_encryption_organization(self) -> Any:
        return self.organization

    def zaehler(self, feld: str) -> dict[str, int]:
        """Schlagwort → Zahl aus ``themen`` oder ``themen_offen``; Unlesbares gilt als leer."""
        roh = getattr(self, f"get_{feld}_decrypted")() or ""
        try:
            daten = json.loads(roh) if roh else {}
        except ValueError:
            return {}
        if not isinstance(daten, dict):
            return {}
        return {str(k): int(v) for k, v in daten.items() if isinstance(v, int)}

    def zaehler_setzen(self, feld: str, werte: dict[str, int]) -> None:
        getattr(self, f"set_{feld}_encrypted")(json.dumps(werte, ensure_ascii=False, sort_keys=True))


class AnfrageEingang(models.Model):
    """
    Adresse der Organisation für weitergeleitete Anfragen (Issue #1488, Schritt 5): ``<lokal>+<kennung>@<domain>`` zu
    ``WORK_ANFRAGEN_ADRESSE``. Die Kennung ist zufällig (UUID, in der Adresse als 32 Hexziffern) und lässt sich erneuern,
    wenn die Adresse in falsche Hände geraten ist; die alte gilt dann nicht mehr.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.OneToOneField(
        "tenants.Organization", on_delete=models.CASCADE, related_name="anfrage_eingang", verbose_name="Organisation"
    )
    kennung = models.UUIDField("Kennung", default=uuid.uuid4, unique=True)
    aktiv = models.BooleanField("Aktiv", default=True)
    angelegt_am = models.DateTimeField("Angelegt am", auto_now_add=True)

    class Meta:
        verbose_name = "Eingang für Anfragen"
        verbose_name_plural = "Eingänge für Anfragen"

    def __str__(self) -> str:
        return f"Eingang {self.organization_id} ({'aktiv' if self.aktiv else 'aus'})"


class EingegangeneAnfrage(EncryptionMixin, models.Model):
    """
    Eine weitergeleitete Anfrage, bis die Person, die sie weitergeleitet hat, daraus einen Entwurf erstellt oder sie
    verwirft (Issue #1488, Schritt 5). Betreff und Text liegen verschlüsselt; Absender der ursprünglichen Mail und
    Anhänge speichert Work nicht. Spätestens nach ``eingang.AUFBEWAHRUNG_TAGE`` Tagen löscht der Abruf sie.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="eingegangene_anfragen",
        verbose_name="Organisation",
    )
    weitergeleitet_von = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.CASCADE,
        related_name="weitergeleitete_anfragen",
        verbose_name="Weitergeleitet von",
    )
    betreff_encrypted = EncryptedTextField(verbose_name="Betreff")
    text_encrypted = EncryptedTextField(verbose_name="Text")
    #: Prüfsumme der Message-ID (die ersten 128 Bit von SHA-256): Dieselbe Nachricht entsteht nur einmal, auch wenn der
    #: Abruf sie zweimal sieht
    nachricht = models.UUIDField("Nachricht")
    eingegangen_am = models.DateTimeField("Eingegangen am", auto_now_add=True)

    class Meta:
        verbose_name = "Eingegangene Anfrage"
        verbose_name_plural = "Eingegangene Anfragen"
        ordering = ["-eingegangen_am"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "nachricht"], name="work_eingeganganfrage_einmal"),
        ]

    def __str__(self) -> str:
        return f"Anfrage vom {self.eingegangen_am:%d.%m.%Y}"

    def get_encryption_organization(self) -> Any:
        return self.organization
