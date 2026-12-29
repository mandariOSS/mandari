# SPDX-License-Identifier: AGPL-3.0-or-later
"""Kommunenportal: Bürgerportal, das eine Kommune für sich gebucht hat (Epic #2040).

Rückweg: Ein älteres Image lässt die Tabelle ungenutzt.
"""

import django.core.validators
import django.db.models.deletion
import insight_core.models_portal
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("insight_core", "0093_ergebnis_aus_beschlussdatei"),
    ]

    operations = [
        migrations.CreateModel(
            name="Kommunenportal",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "aktiv",
                    models.BooleanField(
                        default=False,
                        help_text="Erst nach der Freischaltung sehen Besucher:innen das eigene Erscheinungsbild. Vorher zeigt es der Vorschau-Link. Zum Freischalten müssen Impressum, Datenschutz und Barrierefreiheit eingetragen sein.",
                        verbose_name="Freigeschaltet",
                    ),
                ),
                (
                    "titel",
                    models.CharField(
                        blank=True,
                        default="",
                        help_text="Im Kopf und als Name der Website, z. B. „Ratsinformationssystem“. Leer: Name der Kommune.",
                        max_length=80,
                        verbose_name="Name des Portals",
                    ),
                ),
                (
                    "zeile",
                    models.CharField(
                        blank=True,
                        default="",
                        help_text="Leer: „Bürgerportal“, mit eigenem Namen des Portals der Name der Kommune.",
                        max_length=60,
                        verbose_name="Zeile unter dem Namen",
                    ),
                ),
                (
                    "startseite_titel",
                    models.CharField(
                        blank=True,
                        default="",
                        help_text="Leer: Name der Kommune mit „transparent“.",
                        max_length=100,
                        verbose_name="Überschrift der Startseite",
                    ),
                ),
                (
                    "farbe",
                    models.CharField(
                        blank=True,
                        default="",
                        help_text="Knöpfe, Links und Auszeichnungen. Die übrigen Stufen rechnet mandari daraus und hält die Kontraste nach WCAG ein. Leer: Akzentfarbe der Kommune.",
                        max_length=7,
                        validators=[
                            django.core.validators.RegexValidator(
                                "\\A#[0-9a-fA-F]{6}\\Z",
                                "Farbe im Format #rrggbb angeben, z. B. #1d4ed8.",
                            )
                        ],
                        verbose_name="Hauptfarbe",
                    ),
                ),
                (
                    "kopf_farbe",
                    models.CharField(
                        blank=True,
                        default="",
                        help_text="Leer: Weiß. Die Schriftfarbe darauf wählt mandari nach dem Kontrast.",
                        max_length=7,
                        validators=[
                            django.core.validators.RegexValidator(
                                "\\A#[0-9a-fA-F]{6}\\Z",
                                "Farbe im Format #rrggbb angeben, z. B. #1d4ed8.",
                            )
                        ],
                        verbose_name="Fläche des Kopfs",
                    ),
                ),
                (
                    "streifen_farbe",
                    models.CharField(
                        blank=True,
                        default="",
                        help_text="Schmale Linie in einer zweiten Farbe der Kommune. Leer: keine.",
                        max_length=7,
                        validators=[
                            django.core.validators.RegexValidator(
                                "\\A#[0-9a-fA-F]{6}\\Z",
                                "Farbe im Format #rrggbb angeben, z. B. #1d4ed8.",
                            )
                        ],
                        verbose_name="Streifen unter dem Kopf",
                    ),
                ),
                (
                    "fuss_farbe",
                    models.CharField(
                        blank=True,
                        default="",
                        help_text="Leer: Hellgrau.",
                        max_length=7,
                        validators=[
                            django.core.validators.RegexValidator(
                                "\\A#[0-9a-fA-F]{6}\\Z",
                                "Farbe im Format #rrggbb angeben, z. B. #1d4ed8.",
                            )
                        ],
                        verbose_name="Fläche des Fußes",
                    ),
                ),
                (
                    "aufbau",
                    models.CharField(
                        choices=[
                            ("leiste", "Seitenleiste links"),
                            ("kopf", "Kopfleiste oben, wie auf kommunalen Websites"),
                        ],
                        default="kopf",
                        max_length=10,
                        verbose_name="Aufbau",
                    ),
                ),
                (
                    "ecken",
                    models.CharField(
                        choices=[
                            ("eckig", "Eckig"),
                            ("leicht", "Leicht gerundet"),
                            ("rund", "Gerundet"),
                        ],
                        default="leicht",
                        max_length=10,
                        verbose_name="Ecken",
                    ),
                ),
                (
                    "dunkler_modus",
                    models.BooleanField(
                        default=True,
                        help_text="Ausgeschaltet bleibt das Portal immer hell, und der Schalter dafür fehlt.",
                        verbose_name="Dunkler Modus wählbar",
                    ),
                ),
                (
                    "schrift",
                    models.CharField(
                        choices=insight_core.models_portal.schrift_auswahl,
                        default="inter",
                        help_text="mandari liefert die Schriften selbst aus, ohne Anfrage an Dritte.",
                        max_length=40,
                        verbose_name="Schrift",
                    ),
                ),
                (
                    "schrift_ueberschriften",
                    models.CharField(
                        blank=True,
                        choices=insight_core.models_portal.schrift_auswahl,
                        default="",
                        help_text="Leer: wie der übrige Text.",
                        max_length=40,
                        verbose_name="Schrift der Überschriften",
                    ),
                ),
                (
                    "schrift_datei",
                    models.FileField(
                        blank=True,
                        help_text="WOFF2. Die Kommune braucht eine Lizenz, die das Einbetten auf dieser Website erlaubt.",
                        upload_to="bodies/portale/",
                        validators=[
                            django.core.validators.FileExtensionValidator(["woff2"])
                        ],
                        verbose_name="Eigene Schrift, normal",
                    ),
                ),
                (
                    "schrift_datei_fett",
                    models.FileField(
                        blank=True,
                        upload_to="bodies/portale/",
                        validators=[
                            django.core.validators.FileExtensionValidator(["woff2"])
                        ],
                        verbose_name="Eigene Schrift, fett",
                    ),
                ),
                (
                    "logo",
                    models.FileField(
                        blank=True,
                        help_text="Für helle Flächen, am besten SVG, auch im Querformat. Leer: Logo der Kommune.",
                        upload_to="bodies/portale/",
                        validators=[
                            django.core.validators.FileExtensionValidator(
                                ["svg", "png", "jpg", "jpeg", "webp"]
                            )
                        ],
                        verbose_name="Logo",
                    ),
                ),
                (
                    "logo_dunkel",
                    models.FileField(
                        blank=True,
                        help_text="Etwa die weiße Fassung. Ohne sie steht das Logo auf dunklen Flächen auf einem weißen Feld.",
                        upload_to="bodies/portale/",
                        validators=[
                            django.core.validators.FileExtensionValidator(
                                ["svg", "png", "jpg", "jpeg", "webp"]
                            )
                        ],
                        verbose_name="Logo für dunkle Flächen",
                    ),
                ),
                (
                    "logo_mit_namen",
                    models.BooleanField(
                        default=False,
                        help_text="Dann steht neben dem Logo nur der Name des Portals, der Name der Kommune nicht noch einmal.",
                        verbose_name="Logo enthält den Namen der Kommune",
                    ),
                ),
                (
                    "favicon",
                    models.FileField(
                        blank=True,
                        help_text="SVG oder PNG, quadratisch, mindestens 192 Pixel.",
                        upload_to="bodies/portale/",
                        validators=[
                            django.core.validators.FileExtensionValidator(
                                ["svg", "png", "ico"]
                            )
                        ],
                        verbose_name="Symbol im Browser-Reiter",
                    ),
                ),
                (
                    "vorschaubild",
                    models.FileField(
                        blank=True,
                        help_text="1200 × 630 Pixel; erscheint, wenn jemand eine Seite in einem Messenger oder Netzwerk teilt.",
                        upload_to="bodies/portale/",
                        validators=[
                            django.core.validators.FileExtensionValidator(
                                ["png", "jpg", "jpeg"]
                            )
                        ],
                        verbose_name="Bild beim Teilen",
                    ),
                ),
                (
                    "bereiche_aus",
                    models.JSONField(
                        blank=True,
                        default=list,
                        help_text="Die Seiten bleiben über Links erreichbar, etwa eine Person aus einer Sitzung heraus.",
                        verbose_name="In der Navigation ausblenden",
                    ),
                ),
                (
                    "startseite_aus",
                    models.JSONField(
                        blank=True,
                        default=list,
                        verbose_name="Auf der Startseite ausblenden",
                    ),
                ),
                (
                    "website_url",
                    models.URLField(
                        blank=True,
                        default="",
                        help_text="Rückweg aus dem Portal und Quelle für den Vorschlag. Leer: Website aus den OParl-Daten.",
                        max_length=500,
                        verbose_name="Website der Kommune",
                    ),
                ),
                (
                    "impressum_url",
                    models.URLField(
                        blank=True, default="", max_length=500, verbose_name="Impressum"
                    ),
                ),
                (
                    "datenschutz_url",
                    models.URLField(
                        blank=True,
                        default="",
                        max_length=500,
                        verbose_name="Datenschutz",
                    ),
                ),
                (
                    "barrierefreiheit_url",
                    models.URLField(
                        blank=True,
                        default="",
                        help_text="Erklärung zur Barrierefreiheit der Kommune für dieses Portal.",
                        max_length=500,
                        verbose_name="Barrierefreiheit",
                    ),
                ),
                (
                    "kontakt_url",
                    models.URLField(
                        blank=True, default="", max_length=500, verbose_name="Kontakt"
                    ),
                ),
                (
                    "leichte_sprache_url",
                    models.URLField(
                        blank=True,
                        default="",
                        max_length=500,
                        verbose_name="Leichte Sprache",
                    ),
                ),
                (
                    "gebaerdensprache_url",
                    models.URLField(
                        blank=True,
                        default="",
                        max_length=500,
                        verbose_name="Gebärdensprache",
                    ),
                ),
                (
                    "weitere_links",
                    models.TextField(
                        blank=True,
                        default="",
                        help_text="Je Zeile „Titel | https://…“, höchstens acht.",
                        validators=[insight_core.models_portal.verweise_pruefen],
                        verbose_name="Weitere Links im Fuß",
                    ),
                ),
                (
                    "eigene_regeln",
                    models.TextField(
                        blank=True,
                        default="",
                        help_text="Nur für Vorgaben, die sich oben nicht einstellen lassen. Regeln an Klassen der Vorlagen können nach einem Update ins Leere laufen; nach jeder Änderung die Barrierefreiheit prüfen.",
                        max_length=20000,
                        validators=[insight_core.models_portal.css_pruefen],
                        verbose_name="Eigene CSS-Regeln",
                    ),
                ),
                (
                    "vorschlag",
                    models.JSONField(
                        blank=True,
                        editable=False,
                        null=True,
                        verbose_name="Vorschlag aus der Website",
                    ),
                ),
                (
                    "vorschlag_am",
                    models.DateTimeField(
                        blank=True,
                        editable=False,
                        null=True,
                        verbose_name="Vorschlag vom",
                    ),
                ),
                (
                    "angelegt",
                    models.DateTimeField(auto_now_add=True, verbose_name="Angelegt"),
                ),
                (
                    "geaendert",
                    models.DateTimeField(auto_now=True, verbose_name="Geändert"),
                ),
                (
                    "body",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="kommunenportal",
                        to="insight_core.oparlbody",
                        verbose_name="Kommune",
                    ),
                ),
            ],
            options={
                "verbose_name": "Kommunenportal",
                "verbose_name_plural": "Kommunenportale",
                "db_table": "insight_kommunenportal",
                "ordering": ["body__name"],
            },
        ),
    ]
