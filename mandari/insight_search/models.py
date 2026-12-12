# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abschnitte für die Vektorsuche (Issue #1694, ``docs/adr/20261203-vektorsuche.md``).

Je Abschnitt eine Zeile: woher er stammt (Art und Kennung des Objekts, Nummer), wo er im Quelltext steht
(``anfang``/``ende``, Zeichen), wer ihn sehen darf (``sichtbarkeit``, ``organisation_id``) und eine Prüfsumme des
eingebetteten Texts. Der Vektor steht in der Spalte ``vektor`` (``halfvec``, pgvector). Sie gehört nicht zum Modell:
Die Migration legt sie nur an, wenn PostgreSQL die Erweiterung ``vector`` hat (``insight_search.vektor.speicher``);
ohne sie bleibt die Suche bei Wörtern. Ein leeres ``modell`` heißt: Einbettung steht aus.

Keine Fremdschlüssel in den RIS-Bestand (Schichtenmodell): Die Zeilen entstehen aus den Ereignissen der Drehscheibe
(Abonnement ``vektorindex``) und verschwinden mit dem Objekt. Die Spur „Suche in Work“ (#1698) nutzt dieselbe Tabelle
für eigene Inhalte mit ``sichtbarkeit = organisation`` und ``organisation_id``.
"""

from __future__ import annotations

from django.db import models
from django.db.models import Q


class Abschnitt(models.Model):
    """Ein Abschnitt eines Vorgangs, einer Sitzung, eines Tagesordnungspunkts oder einer Datei (Suche nach Bedeutung)."""

    class Art(models.TextChoices):
        VORGANG = "vorgang", "Vorgang"
        SITZUNG = "sitzung", "Sitzung"
        TOP = "top", "Tagesordnungspunkt"
        DATEI = "datei", "Datei"

    class Sichtbarkeit(models.TextChoices):
        OEFFENTLICH = "oeffentlich", "öffentlich"
        ORGANISATION = "organisation", "nur die Organisation"

    id = models.BigAutoField(primary_key=True)
    art = models.CharField("Art", max_length=16)
    objekt_id = models.UUIDField("Objekt")
    nummer = models.PositiveIntegerField("Nummer im Objekt")
    vorgang_id = models.UUIDField("Vorgang", blank=True, null=True)
    sitzung_id = models.UUIDField("Sitzung", blank=True, null=True)
    body_id = models.UUIDField("Kommune", blank=True, null=True)
    organisation_id = models.UUIDField("Organisation", blank=True, null=True)
    sichtbarkeit = models.CharField(
        "Sichtbarkeit", max_length=16, choices=Sichtbarkeit.choices, default=Sichtbarkeit.OEFFENTLICH
    )
    anfang = models.PositiveIntegerField("Anfang im Quelltext", default=0)
    ende = models.PositiveIntegerField("Ende im Quelltext", default=0)
    datum = models.DateField("Datum", blank=True, null=True)
    pruefsumme = models.BinaryField("Prüfsumme", max_length=16)
    modell = models.CharField("Einbettungsmodell", max_length=64, blank=True, default="")
    aktualisiert = models.DateTimeField("Aktualisiert", auto_now=True)

    class Meta:
        db_table = "suche_abschnitt"
        verbose_name = "Abschnitt der Vektorsuche"
        verbose_name_plural = "Abschnitte der Vektorsuche"
        constraints = [
            models.UniqueConstraint(fields=["art", "objekt_id", "nummer"], name="suche_abschnitt_eindeutig"),
        ]
        indexes = [
            models.Index(fields=["vorgang_id"], name="suche_abschnitt_vorgang"),
            models.Index(fields=["body_id", "sichtbarkeit"], name="suche_abschnitt_kommune"),
            models.Index(fields=["organisation_id"], name="suche_abschnitt_organisation"),
            models.Index(fields=["id"], condition=Q(modell=""), name="suche_abschnitt_ausstehend"),
        ]

    def __str__(self) -> str:
        return f"{self.art} {self.objekt_id} #{self.nummer}"


class Standardtext(models.Model):
    """
    Eine Standardzeile einer Kommune (Issue #1824): Formulartext, der in vielen ihrer Dokumente gleich steht und vor
    dem Suchindex und der KI-Recherche aus dem Text fällt (``mandari_dokumente.standardtexte``).

    ``zeile`` ist die Vergleichsform (Kleinbuchstaben, Zahlen als ``#``, ohne Satzzeichen). Angelegt nur über
    ``manage.py standardtexte lernen``; ohne Zeilen einer Kommune bleibt ihr Text unverändert. Kein Fremdschlüssel in
    den RIS-Bestand (Schichtenmodell); der Ingestor liest die Tabelle mit derselben Vergleichsform.
    """

    id = models.BigAutoField(primary_key=True)
    body_id = models.UUIDField("Kommune")
    zeile = models.CharField("Zeile (Vergleichsform)", max_length=300)
    dokumente = models.PositiveIntegerField("Zahl der Dokumente", default=0)
    anteil = models.FloatField("Anteil der Dokumente", default=0)
    gelernt = models.DateTimeField("Gelernt", auto_now_add=True)

    class Meta:
        db_table = "suche_standardtext"
        verbose_name = "Standardtext einer Kommune"
        verbose_name_plural = "Standardtexte der Kommunen"
        constraints = [models.UniqueConstraint(fields=["body_id", "zeile"], name="suche_standardtext_eindeutig")]

    def __str__(self) -> str:
        return self.zeile
