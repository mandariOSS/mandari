# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Bürgerportal, das eine Kommune für sich gebucht hat (Epic #2040).

Jede gelistete Kommune hat einen Einstieg im gemeinsamen Bürgerportal (``insight_core/portal.py``). Ein
``Kommunenportal`` macht daraus das Portal der Kommune: ihr Erscheinungsbild, ihre Pflichtlinks und die Leistungen, die
sie gebucht hat. Ohne Eintrag oder ohne ``aktiv`` bleibt alles beim gemeinsamen Portal; die Vorschau
(``insight_core/kommunenportal.py``) zeigt ein Portal vor der Freischaltung.

Eigene Tabelle statt Spalten an ``OParlBody``: Kommunen legt der Ingestor an, das Portal richtet der Betrieb ein.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator, MinValueValidator, RegexValidator, URLValidator
from django.db import models

from apps.common import schriften

#: Ablage aller Dateien des Portals; ``bodies/`` ist öffentlich (``mandari/media.py``)
ORDNER = "bodies/portale/"
#: Eigene Schrift der Kommune (Wert der Auswahl ``schrift``)
EIGENE_SCHRIFT = "eigene"
BILDFORMATE = ["svg", "png", "jpg", "jpeg", "webp"]

farbe_pruefen = RegexValidator(r"\A#[0-9a-fA-F]{6}\Z", "Farbe im Format #rrggbb angeben, z. B. #1d4ed8.")

#: In eigenen Regeln nicht erlaubt: aus dem ``<style>`` ausbrechen, Nachgeladenes von fremden Adressen, alte Skriptwege
_CSS_VERBOTEN = (
    (re.compile(r"<"), "das Zeichen <"),
    (re.compile(r"@import", re.IGNORECASE), "@import"),
    (re.compile(r"url\s*\(", re.IGNORECASE), "url(…)"),
    (re.compile(r"image-set\s*\(", re.IGNORECASE), "image-set(…)"),
    (re.compile(r"expression\s*\(|behavior\s*:|javascript:", re.IGNORECASE), "Skripte"),
    (re.compile(r"\\"), "den Rückstrich"),
)


def css_pruefen(wert: str) -> None:
    """Eigene CSS-Regeln: nur Gestaltung, nichts Nachgeladenes und keine offene Klammer."""
    for muster, name in _CSS_VERBOTEN:
        if muster.search(wert):
            raise ValidationError(f"Eigene CSS-Regeln dürfen {name} nicht enthalten.", code="css")
    ohne_kommentare = re.sub(r"/\*.*?\*/", "", wert, flags=re.DOTALL)
    if "/*" in ohne_kommentare or ohne_kommentare.count("{") != ohne_kommentare.count("}"):
        raise ValidationError("Eine Klammer oder ein Kommentar ist nicht geschlossen.", code="css")


@dataclass(frozen=True)
class Verweis:
    """Link der Kommune in Kopf oder Fuß ihres Portals."""

    titel: str
    url: str


def verweise_lesen(text: str) -> tuple[Verweis, ...]:
    """``Titel | https://…`` je Zeile; unvollständige Zeilen meldet ``verweise_pruefen``."""
    verweise = []
    for zeile in text.splitlines():
        titel, trenner, url = (teil.strip() for teil in zeile.partition("|"))
        if titel and trenner and url:
            verweise.append(Verweis(titel, url))
    return tuple(verweise)


def verweise_pruefen(wert: str) -> None:
    pruefen = URLValidator(schemes=["http", "https"])
    zeilen = [zeile for zeile in wert.splitlines() if zeile.strip()]
    if len(zeilen) > 8:
        raise ValidationError("Höchstens acht weitere Links.", code="anzahl")
    for zeile in zeilen:
        gelesen = verweise_lesen(zeile)
        if not gelesen:
            raise ValidationError(f"Je Zeile „Titel | https://…“ angeben, nicht „{zeile.strip()}“.", code="format")
        pruefen(gelesen[0].url)


_HOST = re.compile(r"\A(?=.{4,253}\Z)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]\Z")


def host_lesen(eingabe: str) -> str:
    """Hostname aus einer Eingabe („https://ris.musterstadt.de/“, „RIS.Müllheim.de“): klein, Umlaute als Punycode."""
    text = eingabe.strip().lower()
    if "://" in text:
        try:
            text = urlsplit(text).hostname or ""
        except ValueError:  # etwa eine einzelne eckige Klammer
            return ""
    text = text.rstrip("/.")
    try:
        return text.encode("idna").decode("ascii")
    except UnicodeError:
        return text


def schrift_auswahl() -> list[tuple[str, Any]]:
    """Mitgelieferte Schriften für die Oberfläche: Inter, die übrigen nach Art, zuletzt die eigene."""
    arten = {"serifenlos": "Serifenlos", "serif": "Mit Serifen"}
    gruppen: list[tuple[str, Any]] = [
        (name, [(s.schluessel, s.name) for s in schriften.SCHRIFTEN if s.art == art]) for art, name in arten.items()
    ]
    return [*gruppen, (EIGENE_SCHRIFT, "Eigene Schrift (unten hochladen)")]


class Kommunenportal(models.Model):
    """Eigenes Bürgerportal einer Kommune: Freischaltung, Erscheinungsbild und Pflichtlinks."""

    class Aufbau(models.TextChoices):
        LEISTE = "leiste", "Seitenleiste links"
        KOPF = "kopf", "Kopfleiste oben, wie auf kommunalen Websites"

    class Ecken(models.TextChoices):
        ECKIG = "eckig", "Eckig"
        LEICHT = "leicht", "Leicht gerundet"
        RUND = "rund", "Gerundet"

    class Bereich(models.TextChoices):
        """Bereiche, die eine Kommune aus der Navigation nehmen kann; Sitzungen und Vorgänge bleiben immer."""

        THEMEN = "themen", "Themen"
        STADTTEILE = "stadtteile", "Stadtteile"
        MITREDEN = "mitreden", "Mitreden"
        BESCHLUESSE = "beschluesse", "Beschlüsse"
        GREMIEN = "gremien", "Gremien"
        PERSONEN = "personen", "Personen"
        RATSFRAGEN = "ratsfragen", "Ratsfragen"
        KARTE = "karte", "Karte"

    class Baustein(models.TextChoices):
        """Abschnitte der Startseite unter der Suche."""

        SITZUNGEN = "sitzungen", "Nächste Sitzungen"
        VORGAENGE = "vorgaenge", "Neue Vorgänge"
        BESCHLUESSE = "beschluesse", "Zuletzt beschlossen"
        THEMEN = "themen", "Nach Thema"
        NAEHE = "naehe", "Was passiert in Ihrer Nähe?"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    body = models.OneToOneField(
        "insight_core.OParlBody", on_delete=models.PROTECT, related_name="kommunenportal", verbose_name="Kommune"
    )
    aktiv = models.BooleanField(
        "Freigeschaltet",
        default=False,
        help_text=(
            "Erst nach der Freischaltung sehen Besucher:innen das eigene Erscheinungsbild. Vorher zeigt es der "
            "Vorschau-Link. Zum Freischalten müssen Impressum, Datenschutz und Barrierefreiheit eingetragen sein."
        ),
    )

    # Texte
    titel = models.CharField(
        "Name des Portals",
        max_length=80,
        blank=True,
        default="",
        help_text="Im Kopf und als Name der Website, z. B. „Ratsinformationssystem“. Leer: Name der Kommune.",
    )
    zeile = models.CharField(
        "Zeile unter dem Namen",
        max_length=60,
        blank=True,
        default="",
        help_text="Leer: „Bürgerportal“, mit eigenem Namen des Portals der Name der Kommune.",
    )
    startseite_titel = models.CharField(
        "Überschrift der Startseite",
        max_length=100,
        blank=True,
        default="",
        help_text="Leer: Name der Kommune mit „transparent“.",
    )

    # Farben und Form
    farbe = models.CharField(
        "Hauptfarbe",
        max_length=7,
        blank=True,
        default="",
        validators=[farbe_pruefen],
        help_text=(
            "Knöpfe, Links und Auszeichnungen. Die übrigen Stufen rechnet mandari daraus und hält die Kontraste nach "
            "WCAG ein. Leer: Akzentfarbe der Kommune."
        ),
    )
    kopf_farbe = models.CharField(
        "Fläche des Kopfs",
        max_length=7,
        blank=True,
        default="",
        validators=[farbe_pruefen],
        help_text="Leer: Weiß. Die Schriftfarbe darauf wählt mandari nach dem Kontrast.",
    )
    streifen_farbe = models.CharField(
        "Streifen unter dem Kopf",
        max_length=7,
        blank=True,
        default="",
        validators=[farbe_pruefen],
        help_text="Schmale Linie in einer zweiten Farbe der Kommune. Leer: keine.",
    )
    fuss_farbe = models.CharField(
        "Fläche des Fußes",
        max_length=7,
        blank=True,
        default="",
        validators=[farbe_pruefen],
        help_text="Leer: Hellgrau.",
    )
    aufbau = models.CharField("Aufbau", max_length=10, choices=Aufbau.choices, default=Aufbau.KOPF)
    ecken = models.CharField("Ecken", max_length=10, choices=Ecken.choices, default=Ecken.LEICHT)
    dunkler_modus = models.BooleanField(
        "Dunkler Modus wählbar",
        default=True,
        help_text="Ausgeschaltet bleibt das Portal immer hell, und der Schalter dafür fehlt.",
    )

    # Schrift
    schrift = models.CharField(
        "Schrift",
        max_length=40,
        choices=schrift_auswahl,
        default="inter",
        help_text="mandari liefert die Schriften selbst aus, ohne Anfrage an Dritte.",
    )
    schrift_ueberschriften = models.CharField(
        "Schrift der Überschriften",
        max_length=40,
        choices=schrift_auswahl,
        blank=True,
        default="",
        help_text="Leer: wie der übrige Text.",
    )
    schrift_datei = models.FileField(
        "Eigene Schrift, normal",
        upload_to=ORDNER,
        blank=True,
        validators=[FileExtensionValidator(["woff2"])],
        help_text="WOFF2. Die Kommune braucht eine Lizenz, die das Einbetten auf dieser Website erlaubt.",
    )
    schrift_datei_fett = models.FileField(
        "Eigene Schrift, fett", upload_to=ORDNER, blank=True, validators=[FileExtensionValidator(["woff2"])]
    )

    # Bilder
    logo = models.FileField(
        "Logo",
        upload_to=ORDNER,
        blank=True,
        validators=[FileExtensionValidator(BILDFORMATE)],
        help_text="Für helle Flächen, am besten SVG, auch im Querformat. Leer: Logo der Kommune.",
    )
    logo_dunkel = models.FileField(
        "Logo für dunkle Flächen",
        upload_to=ORDNER,
        blank=True,
        validators=[FileExtensionValidator(BILDFORMATE)],
        help_text="Etwa die weiße Fassung. Ohne sie steht das Logo auf dunklen Flächen auf einem weißen Feld.",
    )
    logo_mit_namen = models.BooleanField(
        "Logo enthält den Namen der Kommune",
        default=False,
        help_text="Dann steht neben dem Logo nur der Name des Portals, der Name der Kommune nicht noch einmal.",
    )
    favicon = models.FileField(
        "Symbol im Browser-Reiter",
        upload_to=ORDNER,
        blank=True,
        validators=[FileExtensionValidator(["svg", "png", "ico"])],
        help_text="SVG oder PNG, quadratisch, mindestens 192 Pixel.",
    )
    vorschaubild = models.FileField(
        "Bild beim Teilen",
        upload_to=ORDNER,
        blank=True,
        validators=[FileExtensionValidator(["png", "jpg", "jpeg"])],
        help_text="1200 × 630 Pixel; erscheint, wenn jemand eine Seite in einem Messenger oder Netzwerk teilt.",
    )

    # Navigation und Startseite
    bereiche_aus = models.JSONField(
        "In der Navigation ausblenden",
        blank=True,
        default=list,
        help_text="Die Seiten bleiben über Links erreichbar, etwa eine Person aus einer Sitzung heraus.",
    )
    startseite_aus = models.JSONField("Auf der Startseite ausblenden", blank=True, default=list)

    # Links der Kommune
    website_url = models.URLField(
        "Website der Kommune",
        max_length=500,
        blank=True,
        default="",
        help_text="Rückweg aus dem Portal und Quelle für den Vorschlag. Leer: Website aus den OParl-Daten.",
    )
    impressum_url = models.URLField("Impressum", max_length=500, blank=True, default="")
    datenschutz_url = models.URLField("Datenschutz", max_length=500, blank=True, default="")
    barrierefreiheit_url = models.URLField(
        "Barrierefreiheit",
        max_length=500,
        blank=True,
        default="",
        help_text="Erklärung zur Barrierefreiheit der Kommune für dieses Portal.",
    )
    kontakt_url = models.URLField("Kontakt", max_length=500, blank=True, default="")
    leichte_sprache_url = models.URLField("Leichte Sprache", max_length=500, blank=True, default="")
    gebaerdensprache_url = models.URLField("Gebärdensprache", max_length=500, blank=True, default="")
    weitere_links = models.TextField(
        "Weitere Links im Fuß",
        blank=True,
        default="",
        validators=[verweise_pruefen],
        help_text="Je Zeile „Titel | https://…“, höchstens acht.",
    )

    eigene_regeln = models.TextField(
        "Eigene CSS-Regeln",
        max_length=20_000,
        blank=True,
        default="",
        validators=[css_pruefen],
        help_text=(
            "Nur für Vorgaben, die sich oben nicht einstellen lassen. Regeln an Klassen der Vorlagen können nach einem "
            "Update ins Leere laufen; nach jeder Änderung die Barrierefreiheit prüfen."
        ),
    )

    # KI-Assistent und Suche
    ki_recherche = models.BooleanField(
        "KI-Assistent",
        default=False,
        db_default=False,
        help_text=(
            "Besucher:innen stellen Fragen an die Ratsunterlagen der Kommune und bekommen Antworten mit Quellen. Der "
            "Anbieter steht in den KI-Einstellungen; die Kommune nennt ihn in ihrer Datenschutzerklärung."
        ),
    )
    ki_antworten_am_tag = models.PositiveIntegerField(
        "Antworten am Tag",
        default=200,
        db_default=200,
        validators=[MinValueValidator(1)],
        help_text="Für alle Besucher:innen dieses Portals zusammen, getrennt vom gemeinsamen Bürgerportal.",
    )
    suche_bedeutung = models.BooleanField(
        "Suche nach Bedeutung",
        default=True,
        db_default=True,
        help_text=(
            "Findet auch Vorgänge, die das Thema mit anderen Worten nennen, und zeigt ähnliche Vorgänge. Wirkt ab der "
            "Freischaltung, vorher in der Vorschau."
        ),
    )

    # Vorschlag aus der Website der Kommune (services/designvorschlag.py)
    vorschlag = models.JSONField("Vorschlag aus der Website", blank=True, null=True, editable=False)
    vorschlag_am = models.DateTimeField("Vorschlag vom", blank=True, null=True, editable=False)

    angelegt = models.DateTimeField("Angelegt", auto_now_add=True)
    geaendert = models.DateTimeField("Geändert", auto_now=True)

    class Meta:
        db_table = "insight_kommunenportal"
        verbose_name = "Kommunenportal"
        verbose_name_plural = "Kommunenportale"
        ordering = ["body__name"]

    #: Ohne diese Angaben lässt sich ein Portal nicht freischalten: Anbieter ist dann die Kommune
    PFLICHTLINKS = ("impressum_url", "datenschutz_url", "barrierefreiheit_url")

    def __str__(self) -> str:
        return f"Bürgerportal {self.body.get_display_name()}"

    def clean(self) -> None:
        super().clean()
        fehler: dict[str, str] = {}
        if self.aktiv:
            for feld in self.PFLICHTLINKS:
                if not getattr(self, feld):
                    fehler[feld] = "Zum Freischalten eintragen."
        if EIGENE_SCHRIFT in (self.schrift, self.schrift_ueberschriften) and not self.schrift_datei:
            fehler["schrift_datei"] = "Für die eigene Schrift eine WOFF2-Datei hochladen."
        if fehler:
            raise ValidationError(fehler)

    def save(self, *args: Any, **kwargs: Any) -> None:
        from . import portaldomains
        from .kommunenportal import vergessen

        # Wechselt das Portal die Kommune, gilt auch der Stand der bisherigen nicht mehr
        bisher = type(self).objects.filter(pk=self.pk).values_list("body_id", flat=True).first()
        super().save(*args, **kwargs)
        for body_id in {bisher, self.body_id} - {None}:
            vergessen(body_id)
        portaldomains.vergessen()

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        from . import portaldomains
        from .kommunenportal import vergessen

        body_id = self.body_id
        ergebnis = super().delete(*args, **kwargs)
        vergessen(body_id)
        portaldomains.vergessen()
        return ergebnis


class PortalDomain(models.Model):
    """
    Eigene Adresse eines Kommunenportals, z. B. ``ris.musterstadt.de``.

    Die Kommune zeigt mit ihrem DNS auf diese Installation; mandari prüft das (``services/portaldomain_pruefung.py``) und
    beantwortet die Adresse ab ``bestaetigt_am`` (``portaldomains.py``). Erst wenn sie mit gültigem Zertifikat antwortet
    (``erreichbar_am``), wird sie zur Adresse des Portals für Suchmaschinen, Feeds und Mails.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    portal = models.ForeignKey(
        Kommunenportal, on_delete=models.CASCADE, related_name="domains", verbose_name="Kommunenportal"
    )
    host = models.CharField(
        "Domain",
        max_length=253,
        unique=True,
        help_text="Nur der Name, z. B. ris.musterstadt.de. Umlaute sind erlaubt.",
    )
    haupt = models.BooleanField(
        "Hauptadresse",
        default=False,
        help_text="Weitere Domains des Portals leiten auf diese weiter.",
    )
    bestaetigt_am = models.DateTimeField("DNS bestätigt", blank=True, null=True, editable=False)
    erreichbar_am = models.DateTimeField("Erreichbar seit", blank=True, null=True, editable=False)
    geprueft_am = models.DateTimeField("Zuletzt geprüft", blank=True, null=True, editable=False)
    hinweis = models.TextField("Ergebnis der letzten Prüfung", blank=True, default="", editable=False)
    angelegt = models.DateTimeField("Angelegt", auto_now_add=True)

    class Meta:
        db_table = "insight_portaldomain"
        verbose_name = "Eigene Domain"
        verbose_name_plural = "Eigene Domains"
        ordering = ["-haupt", "angelegt"]

    def __str__(self) -> str:
        return self.host

    @property
    def stand(self) -> str:
        if self.erreichbar_am is not None:
            return "gestört" if self.hinweis else "erreichbar"
        return "DNS bestätigt" if self.bestaetigt_am is not None else "wartet auf das DNS"

    def clean(self) -> None:
        super().clean()
        self.host = host_lesen(self.host)
        if not _HOST.match(self.host):
            raise ValidationError({"host": "Bitte nur den Namen angeben, z. B. ris.musterstadt.de."})
        if self.host == (urlsplit(settings.SITE_URL).hostname or "") or self.host in settings.PORTAL_HOSTS:
            raise ValidationError({"host": "Diese Adresse nutzt die Installation schon selbst."})

    def save(self, *args: Any, **kwargs: Any) -> None:
        felder = kwargs.get("update_fields")
        if felder is None and not PortalDomain.objects.filter(pk=self.pk, host=self.host).exists():
            # Neuer Name: Was für den alten geprüft war, gilt nicht mehr
            self.bestaetigt_am = self.erreichbar_am = self.geprueft_am = None
            self.hinweis = ""
        if felder is None or "haupt" in felder:  # sonst entschiede ein veralteter Stand über die Hauptadresse
            geschwister = PortalDomain.objects.filter(portal_id=self.portal_id).exclude(pk=self.pk)
            if self.haupt:
                geschwister.filter(haupt=True).update(haupt=False)
            elif not geschwister.filter(haupt=True).exists():
                self.haupt = True
        super().save(*args, **kwargs)
        from .portaldomains import vergessen

        vergessen()

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        from .portaldomains import vergessen

        ergebnis = super().delete(*args, **kwargs)
        vergessen()
        return ergebnis
