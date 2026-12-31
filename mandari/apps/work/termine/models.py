# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Eigener Termin der Organisation (Issue #1489, Schritt 1).

Sitzungen der Gremien kommen aus dem Ratsinformationssystem, Fraktionssitzungen haben Tagesordnung und Protokoll.
Alles andere, was eine Fraktion im Kalender braucht (Ortstermin, Pressegespräch, Klausur, Sprechstunde), ist ein
Termin: Titel, Zeit, Ort, Beschreibung, ein Link zur Videokonferenz, wer ihn sieht und wer eingeladen ist. Eingeladene
Mitglieder sagen zu, ab oder „vielleicht“ (``TerminTeilnahme``). Ein Termin kann auf eine Fraktionssitzung verweisen,
etwa das Vorgespräch zur Sitzung. Tagesordnung und Protokoll bleiben Sache der Fraktionssitzung, die Abstimmung eines
Termins ist die Terminumfrage (``Terminumfrage`` mit Vorschlägen und Antworten, weiter unten).

Die Beschreibung liegt wie die übrigen Inhalte von Work mit dem Schlüssel der Organisation verschlüsselt; Titel, Zeit
und Ort stehen wie bei Fraktionssitzungen und Aufgaben im Klartext (sie erscheinen im Kalender).
"""

from __future__ import annotations

import uuid
from typing import Any

from django.core.validators import URLValidator
from django.db import models

from apps.common.encryption import EncryptedTextField, EncryptionMixin
from apps.common.feldverschluesselung import VerschluesseltesTextfeld


class Termin(EncryptionMixin, models.Model):
    """Termin im Kalender der Organisation."""

    ALLE = "organization"
    ART = "meeting_type"
    PRIVAT = "private"
    SICHTBARKEIT = [
        (ALLE, "Alle Mitglieder"),
        (ART, "Teilnehmende einer Sitzungsart"),
        (PRIVAT, "Nur ich und die Eingeladenen"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "tenants.Organization", on_delete=models.CASCADE, related_name="termine", verbose_name="Organisation"
    )
    title = VerschluesseltesTextfeld(max_length=200, verbose_name="Titel", einzeilig=True)
    start = models.DateTimeField(verbose_name="Beginn")
    end = models.DateTimeField(blank=True, null=True, verbose_name="Ende")
    all_day = models.BooleanField(default=False, verbose_name="Ganztägig")
    location = VerschluesseltesTextfeld(max_length=500, blank=True, verbose_name="Ort", einzeilig=True)
    description_encrypted = EncryptedTextField(blank=True, null=True, verbose_name="Beschreibung")
    video_url = VerschluesseltesTextfeld(
        max_length=500, blank=True, verbose_name="Link zur Videokonferenz", einzeilig=True, validators=[URLValidator()]
    )
    # Bezug zu einer Fraktionssitzung (etwa das Vorgespräch); der Termin bleibt, wenn die Sitzung gelöscht wird
    faction_meeting = models.ForeignKey(
        "work.FactionMeeting",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="termine",
        verbose_name="Fraktionssitzung",
    )

    visibility = models.CharField(max_length=20, choices=SICHTBARKEIT, default=ALLE, verbose_name="Sichtbarkeit")
    # Gruppe für die Sichtbarkeit „Teilnehmende einer Sitzungsart“ (etwa ein Arbeitskreis). Fällt die Art weg, sieht
    # den Termin nur noch, wer ihn angelegt hat oder alle Termine verwalten darf (apps.work.termine.termine).
    meeting_type = models.ForeignKey(
        "work.FactionMeetingType",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="termine",
        verbose_name="Sitzungsart",
    )

    created_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="angelegte_termine",
        verbose_name="Angelegt von",
    )
    # Abgleich über CalDAV (Issue #1489, Schritt 3): Kennung (UID) und Name der Datei, die ein Kalenderprogramm für einen
    # dort angelegten Termin gewählt hat. Verschlüsselt wie alle Inhalte; leer bei Terminen aus Work.
    ical_uid_encrypted = EncryptedTextField(blank=True, null=True, verbose_name="Kennung im Kalenderprogramm")
    ical_name_encrypted = EncryptedTextField(blank=True, null=True, verbose_name="Dateiname im Kalenderprogramm")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Termin"
        verbose_name_plural = "Termine"
        ordering = ["start"]
        indexes = [models.Index(fields=["organization", "start"], name="work_termin_org_start")]

    def __str__(self) -> str:
        return str(self.title)

    def get_encryption_organization(self) -> Any:
        return self.organization


class TerminTeilnahme(models.Model):
    """Einladung eines Mitglieds zu einem Termin mit seiner Antwort."""

    #: Weg zum Mandanten (apps/common/mandanten.py)
    mandanten_pfad = "termin__organization"

    OFFEN = "offen"
    ZUGESAGT = "zugesagt"
    VIELLEICHT = "vielleicht"
    ABGESAGT = "abgesagt"
    STATUS = [
        (OFFEN, "Noch keine Antwort"),
        (ZUGESAGT, "Zugesagt"),
        (VIELLEICHT, "Vielleicht"),
        (ABGESAGT, "Abgesagt"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    termin = models.ForeignKey(Termin, on_delete=models.CASCADE, related_name="teilnahmen", verbose_name="Termin")
    membership = models.ForeignKey(
        "tenants.Membership", on_delete=models.CASCADE, related_name="termin_teilnahmen", verbose_name="Mitglied"
    )
    status = models.CharField(max_length=12, choices=STATUS, default=OFFEN, verbose_name="Antwort")
    geantwortet_am = models.DateTimeField(blank=True, null=True, verbose_name="Geantwortet am")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Einladung zu einem Termin"
        verbose_name_plural = "Einladungen zu Terminen"
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(fields=["termin", "membership"], name="work_terminteilnahme_einmal"),
        ]

    def __str__(self) -> str:
        return f"{self.termin}: {self.get_status_display()}"


class Terminumfrage(EncryptionMixin, models.Model):
    """
    Umfrage, an welchem der vorgeschlagenen Zeitpunkte ein Termin stattfindet (Issue #1489, Schritt 4).

    Die Gefragten (``UmfrageTeilnahme``) antworten je Vorschlag (``VorschlagAntwort``). Wird ein Vorschlag
    festgelegt, entsteht daraus ein ``Termin`` und die Umfrage ist abgeschlossen (``abgeschlossen_am``).
    """

    #: Wann die Antworten der anderen sichtbar sind (für wer die Umfrage ändern darf, immer)
    ERGEBNIS_IMMER = "immer"
    ERGEBNIS_NACH_ANTWORT = "nach_antwort"
    ERGEBNIS_NACH_FRIST = "nach_frist"
    ERGEBNIS = [
        (ERGEBNIS_IMMER, "Immer"),
        (ERGEBNIS_NACH_ANTWORT, "Erst nach der eigenen Antwort"),
        (ERGEBNIS_NACH_FRIST, "Erst nach der Antwortfrist"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "tenants.Organization", on_delete=models.CASCADE, related_name="terminumfragen", verbose_name="Organisation"
    )
    title = VerschluesseltesTextfeld(max_length=200, verbose_name="Titel", einzeilig=True)
    location = VerschluesseltesTextfeld(max_length=500, blank=True, verbose_name="Ort", einzeilig=True)
    description_encrypted = EncryptedTextField(blank=True, null=True, verbose_name="Beschreibung")
    antwort_bis = models.DateField(blank=True, null=True, verbose_name="Antwort bis")
    abgeschlossen_am = models.DateTimeField(blank=True, null=True, verbose_name="Abgeschlossen am")
    ergebnis_sichtbar = models.CharField(
        max_length=20,
        choices=ERGEBNIS,
        default=ERGEBNIS_IMMER,
        db_default=ERGEBNIS_IMMER,
        verbose_name="Antworten der anderen sichtbar",
    )
    # Link für Gäste ohne Konto (Issue #1489): signiert mit SECRET_KEY über Kennung und Version (apps.work.termine.
    # gaeste), keine Token-Spalte. ``gast_link_seit`` leer = kein Link. Ein neuer Link erhöht die Version (der alte gilt
    # nicht mehr), der Widerruf leert ``gast_link_seit`` und erhöht sie ebenfalls.
    gast_link_version = models.PositiveIntegerField(default=0, db_default=0, editable=False)
    gast_link_seit = models.DateTimeField(blank=True, null=True, editable=False, verbose_name="Link für Gäste seit")
    # Erinnerung vor der Antwortfrist verschickt (einmal je Umfrage, ``umfrage.erinnern``)
    erinnert_am = models.DateTimeField(blank=True, null=True, editable=False, verbose_name="Erinnert am")
    # Der Termin, der aus der Umfrage entstanden ist; die Umfrage bleibt abgeschlossen, wenn er gelöscht wird
    termin = models.ForeignKey(
        Termin, on_delete=models.SET_NULL, blank=True, null=True, related_name="umfragen", verbose_name="Termin"
    )
    # Statt eines Termins kann eine interne Sitzung entstehen (mit Tagesordnung und Protokoll)
    faction_meeting = models.ForeignKey(
        "work.FactionMeeting",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="terminumfragen",
        verbose_name="Interne Sitzung",
    )
    created_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="angelegte_terminumfragen",
        verbose_name="Angelegt von",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Terminumfrage"
        verbose_name_plural = "Terminumfragen"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["organization", "abgeschlossen_am"], name="work_umfrage_org_offen")]

    def __str__(self) -> str:
        return str(self.title)

    def get_encryption_organization(self) -> Any:
        return self.organization


class Terminvorschlag(models.Model):
    """Ein vorgeschlagener Zeitpunkt einer Terminumfrage."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    umfrage = models.ForeignKey(
        Terminumfrage, on_delete=models.CASCADE, related_name="vorschlaege", verbose_name="Terminumfrage"
    )
    start = models.DateTimeField(verbose_name="Beginn")
    end = models.DateTimeField(blank=True, null=True, verbose_name="Ende")
    festgelegt = models.BooleanField(default=False, verbose_name="Festgelegt")

    class Meta:
        verbose_name = "Terminvorschlag"
        verbose_name_plural = "Terminvorschläge"
        ordering = ["start"]

    def __str__(self) -> str:
        return f"{self.umfrage}: {self.start:%d.%m.%Y %H:%M}"


class UmfrageTeilnahme(models.Model):
    """Ein Mitglied, das in einer Terminumfrage gefragt ist."""

    #: Weg zum Mandanten (apps/common/mandanten.py)
    mandanten_pfad = "umfrage__organization"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    umfrage = models.ForeignKey(
        Terminumfrage, on_delete=models.CASCADE, related_name="teilnahmen", verbose_name="Terminumfrage"
    )
    membership = models.ForeignKey(
        "tenants.Membership", on_delete=models.CASCADE, related_name="umfrage_teilnahmen", verbose_name="Mitglied"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Gefragtes Mitglied einer Terminumfrage"
        verbose_name_plural = "Gefragte Mitglieder von Terminumfragen"
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(fields=["umfrage", "membership"], name="work_umfrageteilnahme_einmal"),
        ]

    def __str__(self) -> str:
        return f"{self.umfrage}: {self.membership_id}"


class VorschlagAntwort(models.Model):
    """Antwort eines Mitglieds auf einen Vorschlag."""

    JA = "ja"
    NOTFALLS = "notfalls"
    NEIN = "nein"
    WAHL = [(JA, "Ja"), (NOTFALLS, "Wenn nötig"), (NEIN, "Nein")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    vorschlag = models.ForeignKey(
        Terminvorschlag, on_delete=models.CASCADE, related_name="antworten", verbose_name="Vorschlag"
    )
    membership = models.ForeignKey(
        "tenants.Membership", on_delete=models.CASCADE, related_name="vorschlag_antworten", verbose_name="Mitglied"
    )
    wahl = models.CharField(max_length=10, choices=WAHL, verbose_name="Antwort")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Antwort auf einen Terminvorschlag"
        verbose_name_plural = "Antworten auf Terminvorschläge"
        constraints = [
            models.UniqueConstraint(fields=["vorschlag", "membership"], name="work_vorschlagantwort_einmal"),
        ]

    def __str__(self) -> str:
        return f"{self.vorschlag}: {self.get_wahl_display()}"


class UmfrageGast(EncryptionMixin, models.Model):
    """
    Gast ohne Konto, der über den Link einer Terminumfrage antwortet (Issue #1489).

    Der Gast nennt nur einen Namen (verschlüsselt mit dem Schlüssel der Organisation). Mit seinem eigenen Link
    (signiert über seine Kennung, ``gaeste.eigener_link``) ändert er die Antwort bis zur Frist. Gäste sehen nur die
    Umfrage, nie andere Inhalte der Organisation, und nie die Namen der Mitglieder.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    umfrage = models.ForeignKey(
        Terminumfrage, on_delete=models.CASCADE, related_name="gaeste", verbose_name="Terminumfrage"
    )
    name_encrypted = EncryptedTextField(verbose_name="Name")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Gast einer Terminumfrage"
        verbose_name_plural = "Gäste von Terminumfragen"
        ordering = ["created_at"]

    def __str__(self) -> str:
        return f"Gast {self.pk}"

    def get_encryption_organization(self) -> Any:
        return self.umfrage.organization


class UmfrageGastAntwort(models.Model):
    """Antwort eines Gastes auf einen Vorschlag."""

    #: Weg zum Mandanten (apps/common/mandanten.py)
    mandanten_pfad = "gast__umfrage__organization"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    gast = models.ForeignKey(UmfrageGast, on_delete=models.CASCADE, related_name="antworten", verbose_name="Gast")
    vorschlag = models.ForeignKey(
        Terminvorschlag, on_delete=models.CASCADE, related_name="gast_antworten", verbose_name="Vorschlag"
    )
    wahl = models.CharField(max_length=10, choices=VorschlagAntwort.WAHL, verbose_name="Antwort")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Antwort eines Gastes"
        verbose_name_plural = "Antworten von Gästen"
        constraints = [
            models.UniqueConstraint(fields=["gast", "vorschlag"], name="work_gastantwort_einmal"),
        ]

    def __str__(self) -> str:
        return f"{self.vorschlag}: {self.get_wahl_display()}"


class KalenderGeraet(EncryptionMixin, models.Model):
    """
    Zugang eines Kalenderprogramms für den Abgleich über CalDAV (Issue #1489, Schritt 3).

    Je Gerät ein eigener Zugang: Benutzername ist die E-Mail-Adresse, das Passwort ist mit ``SECRET_KEY`` über die
    Kennung des Zugangs signiert (``apps.work.termine.caldav_zugang``), es wird nicht gespeichert. Entfernen beendet
    den Zugang sofort. Der Name (etwa „iPhone“) liegt verschlüsselt.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    membership = models.ForeignKey(
        "tenants.Membership", on_delete=models.CASCADE, related_name="kalender_geraete", verbose_name="Mitglied"
    )
    name_encrypted = EncryptedTextField(verbose_name="Name")
    created_at = models.DateTimeField(auto_now_add=True)
    zuletzt_genutzt = models.DateTimeField(blank=True, null=True, verbose_name="Zuletzt genutzt")

    class Meta:
        verbose_name = "Kalenderprogramm (CalDAV)"
        verbose_name_plural = "Kalenderprogramme (CalDAV)"
        ordering = ["created_at"]

    def __str__(self) -> str:
        return f"Kalenderprogramm {self.pk}"

    def get_encryption_organization(self) -> Any:
        return self.membership.organization
