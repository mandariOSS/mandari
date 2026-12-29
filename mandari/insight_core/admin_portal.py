# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Admin der Kommunenportale (Epic #2040): Erscheinungsbild einrichten, Vorschlag aus der Website der Kommune holen,
Vorschau-Link weitergeben und das Portal freischalten.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.core.files.uploadedfile import UploadedFile
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.html import format_html, format_html_join
from unfold.admin import ModelAdmin, TabularInline
from unfold.decorators import action
from unfold.widgets import UnfoldAdminCheckboxSelectMultipleWidget

from apps.common.admin_mixins import confirm_before_change
from apps.common.uploads import IMAGES, MB, validate_upload

from . import gestaltung, kommunenportal
from .farbskala import hex_zu_rgb, kontrast, skala
from .models import Kommunenportal, PortalDomain
from .services import chat_nutzung, designvorschlag, portaldomain_pruefung

_SCHRIFTDATEI = frozenset({".woff2"})
_SYMBOL = IMAGES | {".ico"}
#: Womit eine Datei dieser Endung beginnt
_ANFANG: dict[str, tuple[bytes, ...]] = {
    ".png": (b"\x89PNG",),
    ".jpg": (b"\xff\xd8",),
    ".jpeg": (b"\xff\xd8",),
    ".gif": (b"GIF8",),
    ".webp": (b"RIFF",),
    ".ico": (b"\x00\x00\x01\x00",),
    ".woff2": (b"wOF2",),
}
#: Dateifelder mit Endungen und Obergrenze
_DATEIEN: dict[str, tuple[frozenset[str], int]] = {
    "logo": (IMAGES, 2 * MB),
    "logo_dunkel": (IMAGES, 2 * MB),
    "favicon": (_SYMBOL, MB),
    "vorschaubild": (IMAGES, 4 * MB),
    "schrift_datei": (_SCHRIFTDATEI, 2 * MB),
    "schrift_datei_fett": (_SCHRIFTDATEI, 2 * MB),
}


class KommunenportalForm(forms.ModelForm):  # type: ignore[type-arg]  # zur Laufzeit nicht parametrisierbar
    """Mehrfachauswahl für die ausgeblendeten Teile, Prüfung der Dateien wie bei allen Uploads."""

    bereiche_aus = forms.MultipleChoiceField(
        label="In der Navigation ausblenden",
        choices=Kommunenportal.Bereich.choices,
        required=False,
        widget=UnfoldAdminCheckboxSelectMultipleWidget,
        help_text="Die Seiten bleiben über Links erreichbar, etwa eine Person aus einer Sitzung heraus.",
    )
    startseite_aus = forms.MultipleChoiceField(
        label="Auf der Startseite ausblenden",
        choices=Kommunenportal.Baustein.choices,
        required=False,
        widget=UnfoldAdminCheckboxSelectMultipleWidget,
    )

    class Meta:
        model = Kommunenportal
        fields = "__all__"

    def clean(self) -> dict[str, Any]:
        daten = super().clean() or self.cleaned_data
        for feld, (endungen, groesse) in _DATEIEN.items():
            datei = daten.get(feld)
            if feld not in self.changed_data or not datei:
                continue
            try:
                _datei_pruefen(datei, endungen, groesse)
            except forms.ValidationError as fehler:
                self.add_error(feld, fehler)
        return daten


def _datei_pruefen(datei: UploadedFile[Any], endungen: frozenset[str], groesse: int) -> None:
    """
    Endung, Größe und Anfang der Datei prüfen. SVG gehört nicht zu ``uploads.IMAGES``, weil es Skript tragen kann;
    Logos der Kommunen liegen aber meist so vor. Angenommen wird deshalb nur eines ohne aktive Inhalte.
    """
    endung = PurePosixPath(str(datei.name)).suffix.lower()
    if endung == ".svg" and endungen >= IMAGES:
        if datei.size and datei.size > groesse:
            raise forms.ValidationError(f"Die Datei darf höchstens {groesse // MB} MB groß sein.")
        if designvorschlag.svg_ist_aktiv(_lesen(datei)):
            raise forms.ValidationError("Das SVG enthält Skripte oder lädt fremde Inhalte. Bitte als Grafik speichern.")
        return
    validate_upload(datei, allowed=endungen, max_bytes=groesse)
    if not _lesen(datei, 16).startswith(_ANFANG[endung]):
        raise forms.ValidationError(f"Der Inhalt passt nicht zur Endung {endung}.")


def _lesen(datei: UploadedFile[Any], anzahl: int = -1) -> bytes:
    datei.seek(0)
    inhalt = bytes(datei.read(anzahl))
    datei.seek(0)
    return inhalt


class PortalDomainInline(TabularInline):  # type: ignore[misc]  # unfold ist nicht typisiert
    """Eigene Domains mit dem Stand der Prüfung."""

    model = PortalDomain
    extra = 0
    fields = ["host", "haupt", "stand", "hinweis", "geprueft_am"]
    readonly_fields = ["stand", "hinweis", "geprueft_am"]

    @admin.display(description="Stand")
    def stand(self, obj: PortalDomain) -> str:
        return obj.stand if obj.pk else ""


@admin.register(Kommunenportal)
class KommunenportalAdmin(ModelAdmin):  # type: ignore[misc]  # unfold ist nicht typisiert
    form = KommunenportalForm
    list_display = ["body", "titel", "aktiv", "aufbau", "farbprobe", "geaendert"]
    list_filter = ["aktiv", "aufbau"]
    list_select_related = ["body"]
    search_fields = ["body__name", "body__display_name", "titel"]
    autocomplete_fields = ["body"]
    readonly_fields = [
        "dns_angabe",
        "farbprobe",
        "ki_stand",
        "suche_stand",
        "vorschau_link",
        "vorschlag_anzeige",
        "vorschlag_am",
        "angelegt",
        "geaendert",
    ]
    inlines = [PortalDomainInline]
    actions_detail = ["vorschau_oeffnen", "vorschlag_holen", "vorschlag_uebernehmen", "domains_pruefen"]
    fieldsets = (
        (None, {"fields": ("body", "aktiv", "vorschau_link")}),
        ("Texte", {"fields": ("titel", "zeile", "startseite_titel")}),
        (
            "Vorschlag aus der Website der Kommune",
            {
                "fields": ("website_url", "vorschlag_anzeige", "vorschlag_am"),
                "description": (
                    "„Vorschlag holen“ liest Farben, Schrift, Logo und Pflichtlinks aus der Startseite. Übernommen wird "
                    "erst mit „Vorschlag übernehmen“, und nur vor der Freischaltung."
                ),
            },
        ),
        (
            "Farben und Aufbau",
            {
                "fields": (
                    "farbprobe",
                    ("farbe", "streifen_farbe"),
                    ("kopf_farbe", "fuss_farbe"),
                    ("aufbau", "ecken"),
                    "dunkler_modus",
                )
            },
        ),
        ("Schrift", {"fields": (("schrift", "schrift_ueberschriften"), ("schrift_datei", "schrift_datei_fett"))}),
        ("Bilder", {"fields": (("logo", "logo_dunkel"), "logo_mit_namen", ("favicon", "vorschaubild"))}),
        ("Navigation und Startseite", {"fields": ("bereiche_aus", "startseite_aus")}),
        (
            "Links der Kommune",
            {
                "fields": (
                    "impressum_url",
                    "datenschutz_url",
                    "barrierefreiheit_url",
                    "kontakt_url",
                    "leichte_sprache_url",
                    "gebaerdensprache_url",
                    "weitere_links",
                )
            },
        ),
        (
            "KI-Assistent und Suche",
            {"fields": ("ki_recherche", "ki_antworten_am_tag", "ki_stand", "suche_bedeutung", "suche_stand")},
        ),
        (
            "Eigene Domains",
            {
                "fields": ("dns_angabe",),
                "description": (
                    "Die Domains stehen unten in der Tabelle. mandari prüft neue alle fünf Minuten; sobald das DNS "
                    "stimmt, folgt das Zertifikat von selbst."
                ),
            },
        ),
        ("Eigene CSS-Regeln", {"fields": ("eigene_regeln",), "classes": ("collapse",)}),
        ("Zeitstempel", {"fields": ("angelegt", "geaendert"), "classes": ("collapse",)}),
    )

    def _zurueck(self, portal_id: Any) -> str:
        return reverse("admin:insight_core_kommunenportal_change", args=[portal_id])

    @admin.display(description="Farben")
    def farbprobe(self, obj: Kommunenportal) -> str:
        """Farbfelder mit dem Kontrast der Schrift darauf; die Hauptfarbe so, wie sie auf Knöpfen erscheint."""
        proben = []
        haupt = gestaltung.farbe(obj.farbe)
        if haupt:
            kanaele = dict(skala(haupt))[600].split()
            knopf = "#{:02x}{:02x}{:02x}".format(*(int(k) for k in kanaele))
            proben.append(("Knöpfe", knopf, "" if knopf == haupt else f"aus {haupt} abgedunkelt"))
        for name, wert in (("Kopf", obj.kopf_farbe), ("Fuß", obj.fuss_farbe), ("Streifen", obj.streifen_farbe)):
            if gestaltung.farbe(wert):
                proben.append((name, wert, ""))
        if not proben:
            return "Vorgaben von mandari"
        return format_html_join(
            " ",
            '<span style="display:inline-block;padding:4px 10px;border-radius:4px;background:{};color:{}">{} {} ({}:1)</span>',
            (
                (
                    farbe,
                    schrift := gestaltung.schrift_auf(farbe),
                    name,
                    zusatz or farbe,
                    f"{kontrast(hex_zu_rgb(schrift), hex_zu_rgb(farbe)):.1f}",
                )
                for name, farbe, zusatz in proben
            ),
        )

    @admin.display(description="KI-Anbieter")
    def ki_stand(self, obj: Kommunenportal) -> str:
        """Wer die Fragen beantwortet und wie viele Antworten es heute waren."""
        from apps.common.ki_anbieter import endpunkt_fuer_insight

        endpunkt = endpunkt_fuer_insight()
        if endpunkt is None:
            return "Noch keiner. Ohne Anbieter in den KI-Einstellungen beantwortet der Assistent keine Fragen."
        hinweis = endpunkt.hinweis()
        heute = chat_nutzung.antworten_heute(obj.pk) if obj.pk else 0
        return f"{hinweis.anzeigename}, {hinweis.verarbeitungsort}. Antworten heute: {heute}."

    @admin.display(description="Stand der Suche")
    def suche_stand(self, obj: Kommunenportal) -> str:
        """Ob die Suche nach Bedeutung für diese Kommune schon Daten hat."""
        from insight_search.vektor import speicher
        from insight_search.vektor import suche as vektorsuche

        if not vektorsuche.verfuegbar():
            return "pgvector ist nicht eingerichtet; gesucht wird nur nach Wörtern."
        if not obj.body_id:
            return "Erscheint nach dem Speichern."
        gesamt, offen = speicher.stand_der_kommune(obj.body_id)
        if not gesamt:
            return "Noch keine Abschnitte; gesucht wird nur nach Wörtern."
        zahlen = f"{gesamt:,} Abschnitte, {offen:,} noch ohne Vektor".replace(",", ".")
        return zahlen if settings.VEKTORSUCHE == "aktiv" else f"{zahlen}. Neues fehlt, solange VEKTORSUCHE aus ist."

    @admin.display(description="Eintrag im DNS der Kommune")
    def dns_angabe(self, obj: Kommunenportal) -> str:
        """Was die Kommune in ihrem DNS einträgt, zum Weitergeben."""
        ziele = portaldomain_pruefung.ziele()
        if not ziele:
            return "Dafür braucht die Installation SITE_URL oder PORTAL_DOMAIN_ZIEL."
        return format_html(
            "<code>ris.musterstadt.de. CNAME {}.</code><br>Statt „ris.musterstadt.de“ der Name aus der Tabelle. Ein CAA-"
            "Eintrag der Kommune muss Let’s Encrypt zulassen.",
            ziele[0],
        )

    @admin.display(description="Vorschau-Link")
    def vorschau_link(self, obj: Kommunenportal) -> str:
        from .seo import get_site_url

        pfad = kommunenportal.vorschau_pfad(obj.body) if obj.pk and obj.body_id else ""
        if not pfad:
            return "Erscheint nach dem Speichern; die Kommune braucht einen Slug."
        url = f"{get_site_url().rstrip('/')}{pfad}"
        return format_html(
            '<a href="{}">{}</a><br>Zum Weitergeben an die Kommune, {} Tage gültig.',
            url,
            url,
            kommunenportal.VORSCHAU_TAGE,
        )

    @admin.display(description="Vorschlag")
    def vorschlag_anzeige(self, obj: Kommunenportal) -> str:
        if not obj.vorschlag:
            return "Noch keiner"
        felder = {feld.name: str(feld.verbose_name) for feld in Kommunenportal._meta.fields}
        zeilen = [(felder.get(feld, feld), wert) for feld, wert in obj.vorschlag.get("felder", {}).items()]
        zeilen += [("Hinweis", hinweis) for hinweis in obj.vorschlag.get("hinweise", [])]
        return format_html_join("", "<div><strong>{}:</strong> {}</div>", zeilen) or "Nichts erkannt"

    @action(description="Vorschau öffnen", url_path="vorschau", permissions=["view"])  # type: ignore[untyped-decorator]
    def vorschau_oeffnen(self, request: HttpRequest, object_id: str) -> HttpResponse:
        portal = get_object_or_404(Kommunenportal.objects.select_related("body"), pk=object_id)
        pfad = kommunenportal.vorschau_pfad(portal.body)
        if not pfad:
            messages.error(request, "Ohne Slug hat die Kommune keinen Einstieg. Bitte erst an der Kommune eintragen.")
            return redirect(self._zurueck(object_id))
        return redirect(pfad)

    @action(description="Vorschlag holen", url_path="vorschlag-holen", permissions=["change"])  # type: ignore[untyped-decorator]
    def vorschlag_holen(self, request: HttpRequest, object_id: str) -> HttpResponse:
        from apps.events.tasks_backend import journal_backend

        from .background_tasks import designvorschlag_erstellen

        portal = get_object_or_404(Kommunenportal.objects.select_related("body"), pk=object_id)
        website = portal.website_url or portal.body.website
        if not website:
            messages.error(request, "Bitte zuerst die Website der Kommune eintragen.")
            return redirect(self._zurueck(object_id))
        bestaetigung = confirm_before_change(
            self,
            request,
            title="Vorschlag aus der Website holen",
            text=f"mandari ruft {website} mit ihren Stylesheets und dem Logo ab. Am Portal ändert sich noch nichts.",
            back_url=self._zurueck(object_id),
        )
        if bestaetigung is not None:
            return bestaetigung
        journal_backend().enqueue(designvorschlag_erstellen, [str(portal.pk)], {})
        messages.success(
            request, "Der Vorschlag entsteht im Hintergrund. In etwa einer Minute steht er auf dieser Seite."
        )
        return redirect(self._zurueck(object_id))

    @action(description="Vorschlag übernehmen", url_path="vorschlag-uebernehmen", permissions=["change"])  # type: ignore[untyped-decorator]
    def vorschlag_uebernehmen(self, request: HttpRequest, object_id: str) -> HttpResponse:
        portal = get_object_or_404(Kommunenportal.objects.select_related("body"), pk=object_id)
        zurueck = self._zurueck(object_id)
        if portal.aktiv:
            messages.error(request, "Das Portal ist freigeschaltet. Bitte Werte einzeln eintragen.")
            return redirect(zurueck)
        if not (portal.vorschlag or {}).get("felder"):
            messages.error(request, "Es gibt noch keinen Vorschlag mit Werten.")
            return redirect(zurueck)
        bestaetigung = confirm_before_change(
            self,
            request,
            title="Vorschlag übernehmen",
            text="Farben, Ecken und Schrift werden ersetzt. Logo, Symbol und Links nur, wo noch nichts eingetragen ist.",
            back_url=zurueck,
        )
        if bestaetigung is not None:
            return bestaetigung
        try:
            geaendert = designvorschlag.uebernehmen(portal)
        except (ValueError, forms.ValidationError):
            messages.error(
                request,
                "Nicht übernommen: Das Portal ist inzwischen freigeschaltet, oder der Vorschlag passt nicht mehr.",
            )
            return redirect(zurueck)
        messages.success(request, f"{len(geaendert)} Angaben übernommen. Die Vorschau zeigt das Ergebnis.")
        return redirect(zurueck)

    @action(description="Domains prüfen", url_path="domains-pruefen", permissions=["change"])  # type: ignore[untyped-decorator]
    def domains_pruefen(self, request: HttpRequest, object_id: str) -> HttpResponse:
        from apps.events.tasks_backend import journal_backend

        from .background_tasks import portaldomain_pruefen

        portal = get_object_or_404(Kommunenportal, pk=object_id)
        if not portal.domains.exists():
            messages.error(request, "Bitte zuerst unten eine Domain eintragen und speichern.")
            return redirect(self._zurueck(object_id))
        journal_backend().enqueue(portaldomain_pruefen, [str(portal.pk)], {})
        messages.success(request, "mandari prüft die Domains im Hintergrund. Das Ergebnis steht gleich in der Tabelle.")
        return redirect(self._zurueck(object_id))
