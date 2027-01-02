# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Django Admin Konfiguration für OParl-Models.

Verwendet Django Unfold für modernes Admin-Interface.
"""

import shlex
from datetime import datetime
from typing import Any, Final

from django import forms
from django.contrib import admin, messages
from django.db import transaction
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from unfold.admin import ModelAdmin, TabularInline
from unfold.decorators import action

from apps.common import module
from apps.common.admin_mixins import (
    GeheimtextNichtSortierbarMixin,
    GeheimtextSucheMixin,
    NoAddAdminMixin,
    ReadOnlyAdminMixin,
    confirm_before_change,
    confirm_selected,
    status_text,
)

from .models import (
    ChatUsage,
    DigestLog,
    InsightSubscriber,
    OParlAgendaItem,
    OParlBody,
    OParlBodyGeoSuggestion,
    OParlConsultation,
    OParlFile,
    OParlLegislativeTerm,
    OParlLocation,
    OParlMeeting,
    OParlMembership,
    OParlOrganization,
    OParlPaper,
    OParlPerson,
    OParlSource,
    SubscriptionAlert,
    abgeleitete_geodaten,
)
from .portal import forget_slugs, tenant_slug_conflict


def _reference_protection(label: str, references: list[Any]) -> list[str]:
    """Einträge für die Liste „geschützte Objekte“ der Lösch-Bestätigung (Issue #421).

    Django zeigt sie an und bietet dann keinen Lösch-Knopf an; der POST wird ebenfalls abgewiesen.
    """
    if not references:
        return []
    return [
        f"{label} wird nicht gelöscht: Arbeitsdaten bzw. Verknüpfungen anderer Module oder Abos und Ratsfragen "
        "des Bürgerportals verweisen noch auf die RIS-Daten. Bitte diese zuerst entfernen oder die Verknüpfung lösen:",
        *(f"{label} – {reference}" for reference in references),
    ]


#: Ergebnisse von ``request_source_sync``
SYNC_AN_INGESTOR: Final = "ingestor"
SYNC_KEIN_INGESTOR: Final = "kein_ingestor"
SYNC_QUELLE_INAKTIV: Final = "inaktiv"

#: Fehlermeldung, wenn kein Ingestor den Auslöser annimmt (kein Rückfall auf den Worker, Issue #554)
KEIN_INGESTOR: Final = (
    "Kein Ingestor erreichbar (kein Lebenszeichen in Redis oder niemand hört auf den Auslöser). Bitte den Dienst "
    "ingestor und Redis prüfen."
)


def request_source_sync(source: OParlSource, full: bool = False) -> str:
    """Sync einer Quelle beim Ingestor anstoßen; abgeglichen wird nur dort (Issue #554).

    Über den Daemon gilt der Takt je Quelle (Issue #1026): höchstens ein Lauf je Quelle zugleich, die Schonung bei
    Fehlern geht vor. Einen Rückfall auf den Worker der Anwendung gibt es nicht mehr. Inaktive Quellen bekommen keinen
    Auslöser: Eine neue Quelle wird erst nach der Prüfung aktiv (Issue #555). Liefert ``SYNC_AN_INGESTOR``,
    ``SYNC_KEIN_INGESTOR`` (kein Lebenszeichen oder kein Empfänger) oder ``SYNC_QUELLE_INAKTIV``.
    """
    from insight_sync import daemon

    if not source.is_active:
        return SYNC_QUELLE_INAKTIV
    if daemon.is_ingestor_active() and daemon.trigger_sync(full=full, source=source):
        return SYNC_AN_INGESTOR
    return SYNC_KEIN_INGESTOR


def manual_sync_command(source: OParlSource, full: bool = False) -> str:
    """Abgleich von Hand im Container ``ingestor`` (``python -m src.main sync --source``), z. B. als Probelauf."""
    befehl = f"python -m src.main sync --source {shlex.quote(source.url)}"
    return f"{befehl} --full" if full else befehl


def _sync_art(full: bool) -> str:
    return "Vollständiger" if full else "Inkrementeller"


def _report_source_sync(request: HttpRequest, source: OParlSource, full: bool, ergebnis: str) -> None:
    """Rückmeldung im Admin zu ``request_source_sync`` für eine Quelle."""
    if ergebnis == SYNC_AN_INGESTOR:
        messages.success(
            request,
            f"{_sync_art(full)} Sync für '{source.name}' an den Ingestor gesendet. Er beginnt, sobald ein Platz frei "
            "ist; eine Quelle in Schonung bleibt in Ruhe.",
        )
    elif ergebnis == SYNC_QUELLE_INAKTIV:
        messages.warning(request, _inactive_message(source, full))
    else:
        messages.error(request, f"{_sync_art(full)} Sync für '{source.name}' nicht gestartet: {KEIN_INGESTOR}")


def _inactive_message(source: OParlSource, full: bool) -> str:
    return (
        f"'{source.name}' ist inaktiv und wird nicht abgeglichen: Inaktive Quellen gleicht der Ingestor nicht ab. "
        "Für einen Probelauf, wenn klar ist, warum die Quelle inaktiv ist, im Container ingestor: "
        f"{manual_sync_command(source, full)}"
    )


def _report_bulk_sync(request: HttpRequest, sources: list[OParlSource], full: bool, ergebnisse: list[str]) -> None:
    """Rückmeldung im Admin zu ``request_source_sync`` für mehrere Quellen."""
    gesendet = ergebnisse.count(SYNC_AN_INGESTOR)
    if gesendet:
        messages.success(request, f"{_sync_art(full)} Sync für {gesendet} Quellen an den Ingestor gesendet.")
    ohne_ingestor = [s.name for s, e in zip(sources, ergebnisse, strict=True) if e == SYNC_KEIN_INGESTOR]
    if ohne_ingestor:
        messages.error(
            request,
            f"{_sync_art(full)} Sync für {len(ohne_ingestor)} Quellen nicht gestartet ({', '.join(ohne_ingestor)}): "
            f"{KEIN_INGESTOR}",
        )
    for source, ergebnis in zip(sources, ergebnisse, strict=True):
        if ergebnis == SYNC_QUELLE_INAKTIV:
            messages.warning(request, _inactive_message(source, full))


class SourceTypeListFilter(admin.SimpleListFilter):
    """Filter nach Quellen-Art (sync_config["source_type"], JSONB-Lookup)."""

    title = "Quellen-Art"
    parameter_name = "source_type"

    def lookups(self, request, model_admin):
        return [
            ("oparl", "OParl-API"),
            ("bridge", "OParl-Bridge (z. B. ALLRIS)"),
            ("scraper", "Scraper (z. B. SessionNet, ALLRIS 3)"),
        ]

    def queryset(self, request, queryset):
        value = self.value()
        if value == "oparl":
            # Default: kein source_type-Schlüssel oder explizit "oparl"
            return queryset.exclude(sync_config__source_type__startswith="scraper:").exclude(
                sync_config__source_type__startswith="bridge:"
            )
        if value == "bridge":
            return queryset.filter(sync_config__source_type__startswith="bridge:")
        if value == "scraper":
            return queryset.filter(sync_config__source_type__startswith="scraper:")
        return queryset


class SourceVerbindungListFilter(admin.SimpleListFilter):
    """Filter nach Verschlüsselung der Adresse (Issue #1950)."""

    title = "Verbindung"
    parameter_name = "verbindung"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return [("https", "HTTPS"), ("http", "nur HTTP")]

    def queryset(self, request: HttpRequest, queryset: QuerySet[OParlSource]) -> QuerySet[OParlSource]:
        if self.value() == "http":
            return queryset.filter(url__istartswith="http://")
        if self.value() == "https":
            return queryset.exclude(url__istartswith="http://")
        return queryset


class SourceHealthListFilter(admin.SimpleListFilter):
    """Filter nach Bewertung des Betriebsmonitors (ok / Warnung / kritisch …)."""

    title = "Gesundheit"
    parameter_name = "health"

    def lookups(self, request, model_admin):
        return [
            ("ok", "OK"),
            ("warning", "Warnung"),
            ("critical", "Kritisch"),
            ("never", "Noch kein Sync"),
            ("inactive", "Inaktiv"),
        ]

    def queryset(self, request, queryset):
        if not self.value():
            return queryset
        from .services.source_health import evaluate_source

        ids = [s.id for s in queryset if evaluate_source(s)["status"] == self.value()]
        return queryset.filter(id__in=ids)


@admin.register(OParlSource)
class OParlSourceAdmin(ModelAdmin):
    list_display = [
        "name",
        "url",
        "source_type_display",
        "verbindung_display",
        "is_active",
        "health_display",
        "sync_status_display",
        "last_sync_ago",
        "last_successful_sync_ago",
        "body_count",
    ]
    list_filter = ["is_active", SourceHealthListFilter, SourceTypeListFilter, SourceVerbindungListFilter]
    search_fields = ["name", "url"]
    readonly_fields = [
        "id",
        "created_at",
        "updated_at",
        "last_sync",
        "last_full_sync",
        "last_successful_sync",
        "last_successful_full_sync",
        "oparl_version",
        "scraper_status_display",
        "last_error",
        "last_error_at",
        "last_error_kind",
        "consecutive_failures",
        "health_alert_sent_at",
        "datenabgleich_alert_sent_at",
    ]
    actions_detail = ["sync_incremental_action", "sync_full_action"]
    actions = ["sync_all_incremental", "sync_all_full", "reset_health"]

    def get_changeform_initial_data(self, request: HttpRequest) -> dict[str, Any]:
        """Beim Hinzufügen ist „Aktiv“ nicht vorbelegt: Aktiv wird eine Quelle erst nach der Prüfung (Issue #555)."""
        return {"is_active": False, **super().get_changeform_initial_data(request)}

    def get_deleted_objects(self, objs, request):
        # Eine Quelle nimmt per Kaskade ihre Kommunen mit – dieselbe Prüfung wie beim Löschen einer
        # Kommune, bevor Django alle abhängigen Objekte einsammelt (Issue #421).
        from .services.external_references import external_references

        protected = []
        for source in objs:
            references = external_references(OParlSource.objects.filter(pk=source.pk))
            protected += _reference_protection(f"Quelle „{source.name}“", references)
            # Abgeleitete Geodaten zeigen mit PROTECT auf die Kommunen (Issue #524). Die Löschung einer Kommune
            # entfernt sie mit, im Hintergrund und speicherschonend; Django würde hier jede Zeile einzeln auflisten.
            geodaten = sum(rows.count() for rows in abgeleitete_geodaten(OParlSource.objects.filter(pk=source.pk)))
            if geodaten:
                protected.append(
                    f"Quelle „{source.name}“ wird nicht gelöscht: An ihren Kommunen hängen {geodaten} abgeleitete "
                    "Geodaten (Straßen, Adressen, Verortungen, Umringe). Bitte zuerst die Kommunen löschen; das "
                    "entfernt die Geodaten mit."
                )
        if protected:
            return [], {}, set(), protected
        return super().get_deleted_objects(objs, request)

    @admin.display(description="Gesundheit")
    def health_display(self, obj):
        from .services.source_health import evaluate_source

        item = evaluate_source(obj)
        colors = {"green": "#16a34a", "amber": "#d97706", "red": "#dc2626", "gray": "#64748b"}
        title = "; ".join(item["reasons"])
        return format_html(
            '<span title="{}" style="color: {}; font-weight: 600;">{}</span>',
            title,
            colors[item["color"]],
            item["label"],
        )

    @admin.action(description="Fehlerzähler und Alarm zurücksetzen", permissions=["change"])
    def reset_health(self, request, queryset):
        count = queryset.update(
            last_error=None,
            last_error_at=None,
            last_error_kind=None,
            consecutive_failures=0,
            health_alert_sent_at=None,
            datenabgleich_alert_sent_at=None,
        )
        messages.success(request, f"Gesundheitsstatus von {count} Quelle(n) zurückgesetzt.")

    @admin.display(description="Art")
    def source_type_display(self, obj):
        source_type = obj.source_type
        if source_type.startswith("scraper:"):
            color, label = "#9333ea", source_type
        elif source_type.startswith("bridge:"):
            color, label = "#0891b2", source_type
        else:
            color, label = "#16a34a", "oparl"
        return status_text(color, f"{label} über {obj.fetch_via}" if obj.fetch_via else label)

    @admin.display(description="Verbindung")
    def verbindung_display(self, obj: OParlSource) -> str:
        """HTTPS oder „nur HTTP“: Eine Quelle ohne HTTPS bleibt anbindbar, ist hier aber gekennzeichnet."""
        return status_text("#d97706", "nur HTTP") if obj.nur_http else "HTTPS"

    @admin.display(description="Scraper-Status")
    def scraper_status_display(self, obj: OParlSource) -> str:
        """
        Zustand einer Scraper-Quelle (aus sync_config["scraper_state"]):
        letzter Lauf, Parse-Quote, robots.txt-Sperre; dazu Lücken des Laufs und eine
        greifende Bremse des Löschabgleichs (Issue #556).
        Anlage einer Scraper-Quelle: siehe docs/SCRAPER_SOURCES.md.
        """
        from .services.source_health import incomplete_types, tombstone_braked

        if not obj.is_scraper_source:
            return "— (keine Scraper-Quelle)"
        state = (obj.sync_config or {}).get("scraper_state") or {}
        if state.get("robots_disallowed"):
            return mark_safe(
                '<span style="color: #dc2626;">robots.txt verbietet Crawl — Quelle wird übersprungen</span>'
            )
        last_run = state.get("last_run") or {}
        if not last_run:
            return "Noch kein Lauf"
        quota = last_run.get("parse_quota")
        quota_str = f"{quota:.0%}" if isinstance(quota, (int, float)) else "?"
        text = (
            f"Letzter Lauf: {last_run.get('at', '?')} | "
            f"Parse-Quote: {quota_str} | "
            f"gespeichert: {last_run.get('entities_stored', '?')} | "
            f"unverändert: {last_run.get('unchanged_skipped', '?')} | "
            f"Seiten: {last_run.get('pages_fetched', '?')}"
        )
        hinweise = []
        if luecken := incomplete_types(last_run):
            hinweise.append(f"unvollständig: {luecken}")
        if gebremst := tombstone_braked(last_run):
            hinweise.append(f"Löschabgleich gebremst: {gebremst}")
        if not hinweise:
            return text
        return format_html("{} | {}", text, status_text("#d97706", " | ".join(hinweise)))

    @admin.display(description="Sync-Status")
    def sync_status_display(self, obj):
        if not obj.last_sync:
            return mark_safe('<span style="color: #dc2626;">Nie synchronisiert</span>')

        age = timezone.now() - obj.last_sync
        hours = age.total_seconds() / 3600

        if hours < 0.5:
            return mark_safe('<span style="color: #16a34a;">Aktuell</span>')
        # Nachts und am Wochenende gleicht der Ingestor bis zu alle 2 Stunden ab (Takt je Quelle, Issue #1026)
        if hours < 3:
            return mark_safe('<span style="color: #65a30d;">OK</span>')
        if hours < 24:
            return mark_safe('<span style="color: #ca8a04;">Veraltet</span>')
        return mark_safe('<span style="color: #dc2626;">Sehr alt</span>')

    @staticmethod
    def _ago(moment: datetime) -> str:
        age = timezone.now() - moment
        if age.days > 0:
            return f"vor {age.days} Tag(en)"
        hours = int(age.total_seconds() / 3600)
        if hours > 0:
            return f"vor {hours} Std."
        minutes = int(age.total_seconds() / 60)
        return f"vor {minutes} Min."

    @admin.display(description="Letzter Sync")
    def last_sync_ago(self, obj):
        if not obj.last_sync:
            return "-"
        return self._ago(obj.last_sync)

    @admin.display(description="Vollständig abgeglichen", ordering="last_successful_sync")
    def last_successful_sync_ago(self, obj: OParlSource) -> str:
        """
        Aktualität der Quelle (Issue #556): letzter Abgleich ohne Lücke. Hatten spätere Abgleiche Lücken
        (eine Liste brach ab, eine Seite war gesperrt), steht das daneben.
        """
        if not obj.last_successful_sync:
            return status_text("#d97706", "noch nie") if obj.last_sync else "-"
        text = self._ago(obj.last_successful_sync)
        if obj.last_sync and obj.last_sync > obj.last_successful_sync:
            return status_text("#d97706", f"{text}, seither mit Lücken")
        return text

    @admin.display(description="Bodies")
    def body_count(self, obj):
        return obj.bodies.count()

    def _sync_action(self, request, object_id, *, full: bool):
        obj = get_object_or_404(self.model, pk=object_id)
        zurueck = reverse("admin:insight_core_oparlsource_change", args=[obj.pk])
        art = "Vollständigen" if full else "Inkrementellen"
        bestaetigung = confirm_before_change(
            self,
            request,
            title=f"{art} Sync starten",
            text=f"{art} Sync für „{obj.name}“ vormerken?",
            back_url=zurueck,
        )
        if bestaetigung is not None:
            return bestaetigung
        _report_source_sync(request, obj, full, request_source_sync(obj, full=full))
        return redirect(zurueck)

    @action(description="Inkrementeller Sync", url_path="sync-incremental", permissions=["change"])
    def sync_incremental_action(self, request, object_id):
        return self._sync_action(request, object_id, full=False)

    @action(description="Vollständiger Sync", url_path="sync-full", permissions=["change"])
    def sync_full_action(self, request, object_id):
        return self._sync_action(request, object_id, full=True)

    @admin.action(description="Inkrementeller Sync (ausgewählte)", permissions=["change"])
    def sync_all_incremental(self, request, queryset):
        sources = list(queryset)
        _report_bulk_sync(request, sources, False, [request_source_sync(s, full=False) for s in sources])

    @admin.action(description="Vollständiger Sync (ausgewählte)", permissions=["change"])
    def sync_all_full(self, request, queryset):
        sources = list(queryset)
        _report_bulk_sync(request, sources, True, [request_source_sync(s, full=True) for s in sources])


class GeoCoverageListFilter(admin.SimpleListFilter):
    """Kommunen ohne OSM-Zuordnung (Relation-ID/AGS) bzw. ohne Straßenverzeichnis finden."""

    title = "Geo-Zuordnung"
    parameter_name = "geo"

    def lookups(self, request, model_admin):
        return [
            ("ohne_osm", "ohne OSM-Relation oder AGS"),
            ("ohne_relation", "ohne OSM-Relation-ID"),
            ("ohne_ags", "ohne AGS"),
            ("ohne_strassen", "ohne Straßenverzeichnis"),
            ("vollstaendig", "vollständig"),
            ("mit_vorschlag", "mit Geo-Vorschlag"),
            ("ohne_gebiet", "keine Gebietskörperschaft"),
        ]

    def queryset(self, request, queryset):
        from django.db.models import Q

        from .services.geo_coverage import bodies_without_osm_filter

        value = self.value()
        if value == "ohne_osm":
            return queryset.filter(bodies_without_osm_filter())
        if value == "ohne_relation":
            return queryset.filter(osm_relation_id__isnull=True)
        if value == "ohne_ags":
            return queryset.filter(Q(ags__isnull=True) | Q(ags=""))
        if value == "ohne_strassen":
            return queryset.filter(streets__isnull=True)
        if value == "vollstaendig":
            return queryset.exclude(bodies_without_osm_filter()).filter(streets__isnull=False).distinct()
        if value == "mit_vorschlag":
            return queryset.filter(geo_suggestions__isnull=False).distinct()
        if value == "ohne_gebiet":
            return queryset.filter(is_non_territorial=True)
        return queryset


def _osm_relation_link(relation_id: int | None) -> str:
    """Link auf die Relation bei openstreetmap.org (neuer Tab)."""
    if not relation_id:
        return "—"
    return format_html(
        '<a href="https://www.openstreetmap.org/relation/{}" target="_blank" rel="noopener">{}</a>',
        relation_id,
        relation_id,
    )


class GeoSuggestionInline(NoAddAdminMixin, TabularInline):
    """Offene Geo-Vorschläge einer Kommune (übernehmen über den Änderungslink, Issue #351)."""

    model = OParlBodyGeoSuggestion
    extra = 0
    show_change_link = True
    fields = ["name", "admin_level", "ags", "rgs", "osm_link", "reason"]
    readonly_fields = fields
    verbose_name = "Geo-Vorschlag"
    verbose_name_plural = "Geo-Vorschläge (übernehmen über den Änderungslink)"

    @admin.display(description="OSM")
    def osm_link(self, obj: OParlBodyGeoSuggestion) -> str:
        return _osm_relation_link(obj.osm_relation_id)


class OParlBodyAdminForm(forms.ModelForm):
    """Slug wie bei ``set_body_slugs`` prüfen: Er darf den Einstieg eines Session-Mandanten nicht verdecken."""

    class Meta:
        model = OParlBody
        fields = "__all__"

    def clean_slug(self) -> str | None:
        slug = self.cleaned_data.get("slug")
        # Nur ein neuer Slug wird geprüft: Ein schon bestehender Konflikt (etwa ein später angelegter Mandant
        # mit diesem Slug) soll andere Änderungen an der Kommune nicht blockieren.
        if slug and slug != self.initial.get("slug"):
            tenant = tenant_slug_conflict(slug, self.instance.pk)
            if tenant is not None:
                raise forms.ValidationError(
                    f"„{slug}“ ist der Slug des Session-Mandanten „{tenant.name}“ und führt zu dessen "
                    "Bürgerportal. Bitte einen anderen Slug wählen.",
                    code="tenant_slug",
                )
        return slug

    def clean(self) -> dict[str, Any]:
        """Eine Lizenz laut Erklärung der Kommune gilt nur mit Nachweis (Issue #104)."""
        daten = super().clean()
        if (daten.get("license_declared") or "").strip() and not daten.get("license_declared_source"):
            self.add_error(
                "license_declared_source",
                forms.ValidationError(
                    "Bitte die Seite angeben, auf der die Kommune die Lizenz erklärt.", code="lizenz_nachweis"
                ),
            )
        return daten


@admin.register(OParlBody)
class OParlBodyAdmin(ModelAdmin):
    form = OParlBodyAdminForm

    # -------------------------------------------------------------------------
    # Löschen: Djangos Standard-Delete sammelt ALLE abhängigen Objekte im RAM
    # (bei einer Kommune hunderttausende Zeilen) und OOM-killt den Container.
    # Stattdessen: leichte Zusammenfassung auf der Bestätigungsseite und
    # Batch-Löschung im Hintergrund-Task.
    # Verweisen Daten anderer Module (Work, Mandanten, Session) auf die RIS-Daten
    # der Kommune, meldet die Bestätigungsseite sie als geschützt und Django löscht
    # nicht (Issue #421). Django ruft get_deleted_objects auch beim bestätigenden
    # POST auf; delete_body_data prüft zusätzlich selbst.
    # -------------------------------------------------------------------------

    def get_deleted_objects(self, objs, request):
        from .services.body_deletion import body_references

        summaries = []
        model_count = {}
        protected = []
        for body in objs:
            protected += _reference_protection(f"Kommune „{body.name}“", body_references(str(body.pk)))
            n_meetings = body.meetings.count()
            n_papers = body.papers.count()
            n_files = body.files.count()
            summaries.append(
                f"Kommune „{body.name}“ mit allen RIS-Daten "
                f"({n_meetings} Sitzungen, {n_papers} Vorlagen, {n_files} Dateien) — "
                "Löschung läuft nach Bestätigung im Hintergrund"
            )
            model_count["Sitzungen"] = model_count.get("Sitzungen", 0) + n_meetings
            model_count["Vorlagen"] = model_count.get("Vorlagen", 0) + n_papers
            model_count["Dateien"] = model_count.get("Dateien", 0) + n_files
        # (to_delete, model_count, perms_needed, protected)
        return summaries, model_count, set(), protected

    def delete_model(self, request, obj):
        # Auftrag im Worker (Issue #515), immer im Journal: Das sofort ausführende Backend würde
        # synchron im Request laufen und den Proxy-Timeout reißen.
        from django.core.cache import cache

        from apps.events.tasks_backend import journal_backend

        from .background_tasks import DELETION_LOCK_TTL, deletion_lock_key, kommune_loeschen

        body_id = str(obj.id)

        # Doppelklick-Schutz: pro Body nur eine laufende Löschung
        # (cache.add ist atomar; Lock verfällt nach 2h von selbst, der Auftrag gibt ihn am Ende frei)
        if not cache.add(deletion_lock_key(body_id), "running", timeout=DELETION_LOCK_TTL):
            messages.warning(request, f"Löschung von „{obj.name}“ läuft bereits.")
            return

        journal_backend().enqueue(kommune_loeschen, [body_id], {})
        messages.info(
            request,
            f"Löschung von „{obj.name}“ läuft im Hintergrund. Je nach Datenmenge kann das einige Minuten dauern.",
        )

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            self.delete_model(request, obj)

    list_display = [
        "get_display_name",
        "name",
        "short_name",
        "display_name",
        "slug",
        "has_logo",
        "has_geo_data",
        "has_osm_relation",
        "ags",
        "is_listed",
        "source",
    ]
    list_filter = ["is_listed", GeoCoverageListFilter, "source", "classification", "deleted"]
    search_fields = ["name", "short_name", "display_name", "slug"]
    autocomplete_fields = ["territory_parent"]
    inlines = [GeoSuggestionInline]
    readonly_fields = [
        "id",
        "external_id",
        "created_at",
        "updated_at",
        "oparl_created",
        "oparl_modified",
        "file_cache_dir",
        "license",
    ]
    list_editable = ["display_name"]  # Direkt in der Liste bearbeitbar

    fieldsets = (
        (
            "Anzeige im Frontend",
            {
                "fields": (
                    "display_name",
                    "slug",
                    "is_listed",
                    "description",
                    "portal_notice",
                    "logo",
                    "hero_image",
                    "hero_image_credit",
                ),
                "description": (
                    "Diese Felder bestimmen, wie die Kommune im Frontend angezeigt wird. Mit Slug hat die "
                    "Kommune ein eigenes Bürgerportal unter /insight/k/<slug>/ und eine eigene Sitemap; "
                    "gesammelt setzen: python manage.py set_body_slugs. Der Hinweis im Bürgerportal erscheint "
                    "auf Einstieg und Listenseiten der Kommune."
                ),
            },
        ),
        (
            "Personenfotos",
            {
                "fields": ("person_photo_url_template", "person_photo_id_pattern"),
                "description": (
                    "Konfiguration für externe Personenbilder. "
                    "Das ID-Pattern extrahiert per Regex die Person-ID aus der OParl external_id. "
                    "Das URL-Template setzt die ID in die Bild-URL ein. "
                    "Beispiel Münster: Pattern '/people/(\\d+)$', "
                    "Template 'https://www.stadt-muenster.de/sessionnet/sessionnetbi/im/pe{id}.jpg'"
                ),
            },
        ),
        (
            "OParl-Daten",
            {
                "fields": ("name", "short_name", "classification", "website"),
            },
        ),
        (
            "Offene Daten (DCAT-Katalog)",
            {
                "fields": ("license", "license_declared", "license_declared_source"),
                "description": (
                    "Der Katalog unter /data/dcat/ bietet eine Kommune nur mit offener Lizenz an. Maßgeblich ist die "
                    "Angabe ihrer OParl-Schnittstelle (Lizenz, aus dem Abgleich). Nennt sie keine, gilt eine Lizenz, "
                    "die die Kommune selbst erklärt hat, etwa mit dem Eintrag ihrer Schnittstelle bei Open.NRW oder "
                    "GovData, mit dieser Seite als Nachweis. Lizenzen für Daten der Kommune vergibt nie mandari."
                ),
            },
        ),
        (
            "Geografische Daten (für Karte)",
            {
                "fields": (
                    ("latitude", "longitude"),
                    ("bbox_north", "bbox_south"),
                    ("bbox_east", "bbox_west"),
                    "osm_relation_id",
                    ("ags", "rgs"),
                    ("is_non_territorial", "territory_parent"),
                    "territory_set_manually",
                ),
                "description": (
                    "Zentrum und Bounding Box der Kommune für die Kartenanzeige. Zuordnen und laden "
                    "übernimmt „resolve_body_geodata --body <ID>“ (OSM-Grenze per AGS oder Name, danach "
                    "Kartenausschnitt, Straßen und Adressen); mehrdeutige Treffer stehen unten als Geo-Vorschlag. "
                    "Von Hand: Relation-ID aus der URL der Grenze auf https://www.openstreetmap.org/ kopieren."
                ),
            },
        ),
        (
            "Quelle",
            {
                "fields": ("source", "external_id", "file_cache_dir"),
            },
        ),
        (
            "Zeitstempel",
            {
                "fields": ("oparl_created", "oparl_modified", "created_at", "updated_at"),
                "classes": ("collapse",),
            },
        ),
        (
            "Rohdaten",
            {
                "fields": ("raw_json",),
                "classes": ("collapse",),
            },
        ),
    )

    def save_model(self, request: HttpRequest, obj: OParlBody, form: Any, change: bool) -> None:
        # Gebietsangabe von Hand: resolve_body_geodata ändert sie danach nicht mehr (Issue #351)
        territory_fields = {"is_non_territorial", "territory_parent"}
        if territory_fields & set(form.changed_data) and "territory_set_manually" not in form.changed_data:
            obj.territory_set_manually = True
        super().save_model(request, obj, form, change)
        if "slug" in form.changed_data:
            # Sonst führt der alte Slug bis zu fünf Minuten weiter auf die Kommune (Portal-Cache)
            forget_slugs(form.initial.get("slug"), obj.slug)

    @admin.display(boolean=True, description="Geo")
    def has_geo_data(self, obj):
        return bool(obj.latitude and obj.longitude and obj.bbox_north)

    @admin.display(boolean=True, description="OSM")
    def has_osm_relation(self, obj):
        """Ohne OSM-Relation-ID gibt es weder Straßen- noch Adressimport (siehe check_body_geodata)."""
        return bool(obj.osm_relation_id)

    @admin.display(description="Anzeigename")
    def get_display_name(self, obj):
        return obj.get_display_name()

    @admin.display(boolean=True, description="Logo")
    def has_logo(self, obj):
        return bool(obj.logo)


@admin.register(OParlBodyGeoSuggestion)
class OParlBodyGeoSuggestionAdmin(NoAddAdminMixin, ModelAdmin):
    """
    Geo-Vorschläge aus ``resolve_body_geodata`` bestätigen (Issue #351).

    Die Namenssuche übernimmt nur eindeutige Treffer. Mehrdeutige oder ungefähre Treffer landen
    hier; „Vorschlag übernehmen“ setzt Relation und fehlende Schlüssel an der Kommune und verwirft
    deren übrige Vorschläge. Kartenausschnitt, Straßen und Adressen lädt danach
    ``resolve_body_geodata --body <ID>``.
    """

    list_display = ["body", "name", "admin_level", "ags", "rgs", "osm_link", "reason", "created_at"]
    list_filter = ["body__source", "admin_level"]
    list_select_related = ["body"]
    search_fields = ["name", "body__name"]
    readonly_fields = ["body", "osm_relation_id", "name", "admin_level", "ags", "rgs", "reason", "created_at"]
    ordering = ["body__name", "name"]
    actions = ["apply_selected"]
    actions_row = ["apply_row"]
    actions_detail = ["apply_detail"]

    @admin.display(description="OSM")
    def osm_link(self, obj: OParlBodyGeoSuggestion) -> str:
        return _osm_relation_link(obj.osm_relation_id)

    def _apply(self, request: HttpRequest, suggestion: OParlBodyGeoSuggestion) -> OParlBody:
        from .services.body_geo_resolver import apply_suggestion

        body = apply_suggestion(suggestion)
        messages.success(
            request,
            f"„{body.name}“: Relation {body.osm_relation_id} übernommen. Kartenausschnitt, Straßen und "
            f"Adressen laden: python manage.py resolve_body_geodata --body {body.id}",
        )
        return body

    @admin.action(description="Ausgewählte Vorschläge übernehmen", permissions=["change"])
    def apply_selected(self, request: HttpRequest, queryset: QuerySet[OParlBodyGeoSuggestion]) -> None:
        per_body: dict[Any, list[OParlBodyGeoSuggestion]] = {}
        for suggestion in queryset.select_related("body"):
            per_body.setdefault(suggestion.body_id, []).append(suggestion)
        for suggestions in per_body.values():
            if len(suggestions) > 1:
                messages.error(
                    request,
                    f"„{suggestions[0].body.name}“: {len(suggestions)} Vorschläge gewählt – bitte genau einen.",
                )
                continue
            self._apply(request, suggestions[0])

    def _confirm_apply(
        self, request: HttpRequest, object_id: str, back_url: str
    ) -> tuple[OParlBodyGeoSuggestion, HttpResponse | None]:
        suggestion = get_object_or_404(OParlBodyGeoSuggestion.objects.select_related("body"), pk=object_id)
        bestaetigung = confirm_before_change(
            self,
            request,
            title="Vorschlag übernehmen",
            text=f"Diesen Vorschlag für „{suggestion.body.name}“ übernehmen? Die übrigen Vorschläge gelten als erledigt.",
            back_url=back_url,
        )
        return suggestion, bestaetigung

    @action(description="Übernehmen", url_path="uebernehmen", permissions=["change"])
    def apply_row(self, request: HttpRequest, object_id: str) -> HttpResponse:
        zurueck = reverse("admin:insight_core_oparlbodygeosuggestion_changelist")
        suggestion, bestaetigung = self._confirm_apply(request, object_id, zurueck)
        if bestaetigung is not None:
            return bestaetigung
        self._apply(request, suggestion)
        return redirect(zurueck)

    @action(description="Vorschlag übernehmen", url_path="detail-uebernehmen", permissions=["change"])
    def apply_detail(self, request: HttpRequest, object_id: str) -> HttpResponse:
        zurueck = reverse("admin:insight_core_oparlbodygeosuggestion_change", args=[object_id])
        suggestion, bestaetigung = self._confirm_apply(request, object_id, zurueck)
        if bestaetigung is not None:
            return bestaetigung
        body = self._apply(request, suggestion)
        return redirect(reverse("admin:insight_core_oparlbody_change", args=[body.pk]))


#: Ergebnis der dauerhaften Rücknahme eines Objekts (``_withdraw_for_good``)
_WITHDRAWN: Final = "zurueckgenommen"
_RAISED: Final = "war_markiert"
_REPORTED: Final = "nachgemeldet"
_FROM_SESSION: Final = "session"
_UNCHANGED: Final = "unveraendert"


def _withdraw_for_good(obj: Any) -> str:
    """
    Ein Objekt des RIS-Bestands dauerhaft aus der Veröffentlichung nehmen (Aktion ``RetractAdminMixin``).

    - Ein unmarkiertes Objekt wird markiert und im Änderungsfeed gemeldet (``retraction.retract``).
    - Ein schon markiertes Objekt behält seine Markierung. Gemeldet wird es trotzdem: War es nur als in der Quelle
      gelöscht markiert, blieb es mit Hinweis öffentlich, und Abnehmer, die das genauso halten, erführen sonst nie
      von der Rücknahme. War es von Hand zurückgenommen, gab es dazu noch gar keine Meldung.
    - In beiden Fällen trägt die Zeile danach den Grund „aus Datenschutzgründen entfernt“. Nur diese Markierung lässt
      der Abgleich mit der Quelle stehen (Ingestor, ``keeps_withdrawal``); jede andere hebt er auf, sobald die Quelle
      das Objekt wieder liefert. Gespeichert wird über ``save``: Erst das Signal der Person löscht ihr Foto.
    - Gemeldet wird mit demselben Grund, den die Zeile trägt: Der Änderungsfeed nennt die Rücknahme als ``redact``
      (``retraction.operation_for``), nicht als gewöhnliches ``delete``. Abnehmer entfernen das Objekt dann auch aus
      Kopien und Weitergaben; ein ``delete`` verlangte das nicht, obwohl die Rücknahme hier endgültig ist.
    - Trägt die Zeile diesen Grund schon, ohne dass der Feed eine solche Meldung kennt (im Formular von Hand
      markiert, oder zurückgenommen, als dafür noch ``delete`` gemeldet wurde), holt die Aktion nur die Meldung nach.
    - Ein Objekt aus dem Spiegel von mandari Session bleibt unverändert. Session nimmt selbst zurück und
      veröffentlicht wieder; mit dem dauerhaften Grund bliebe ein dort wieder veröffentlichtes Objekt hier für
      immer zurückgenommen.
    """
    from hub.ris import retraction

    from .models import REASON_PRIVACY, SESSION_OPARL_MARKERS
    from .services import ruecknahme_stand

    external_id = getattr(obj, "external_id", "") or ""
    if all(marker in external_id for marker in SESSION_OPARL_MARKERS):
        return _FROM_SESSION
    with transaction.atomic():
        # Neu Markiertes: Markierung mit dem dauerhaften Grund, Meldung, Foto, Zusammenfassung und Abo-Hinweise in
        # einem Zug (``mark_deleted`` speichert über ``save``)
        if retraction.retract(obj, reason=retraction.REASON_PRIVACY):
            return _WITHDRAWN
        row = type(obj)._default_manager.select_for_update(no_key=True).filter(pk=obj.pk, deleted=True).first()
        if row is None:
            return _UNCHANGED  # inzwischen gelöscht
        if row.deletion_reason == REASON_PRIVACY:
            # Schon dauerhaft zurückgenommen: An der Zeile ändert sich nichts. Nur die Meldung fehlt womöglich noch
            if retraction.redaction_reported(row):
                return _UNCHANGED
            reported = retraction.report_withdrawal(row, reason=retraction.REASON_PRIVACY, when=timezone.now())
            return _REPORTED if reported else _UNCHANGED
        retraction.report_withdrawal(row, reason=retraction.REASON_PRIVACY, when=timezone.now())
        row.deletion_reason = REASON_PRIVACY
        row.save(update_fields=["deletion_reason", "updated_at"])
        # Was ``retract`` für neu Markiertes selbst erledigt
        row._forget_summaries()
        row._forget_alerts()
        transaction.on_commit(ruecknahme_stand.forget, robust=True)
    return _RAISED


class RetractAdminMixin:
    """
    Aktion „Dauerhaft aus der Veröffentlichung zurücknehmen“ für Objekte des RIS-Bestands aus fremden Quellen.

    Danach antworten die Seiten der Objekte ohne Inhalt; andere Seiten, Suche, Schnittstelle und Digest nennen sie
    nicht mehr, und der Änderungsfeed meldet die Rücknahme. Die Anlagen eines Vorgangs oder einer Sitzung gehen mit,
    das Foto einer Person wird gelöscht. Die Rücknahme bleibt bestehen, auch wenn die Quelle das Objekt weiter
    liefert (``_withdraw_for_good``); eine Aktion, die sie aufhebt, gibt es nicht. Deshalb führt erst die bestätigte
    Zwischenseite aus (``confirm_selected``).

    Das Häkchen „In Quelle gelöscht“ allein leistet das nicht: Ohne Grund der Rücknahme bleibt ein Objekt mit Hinweis
    sichtbar, und Abnehmer des Feeds erfahren nichts.
    """

    model: Any

    @admin.action(
        description="Dauerhaft aus der Veröffentlichung zurücknehmen (mit Anlagen, bei Personen mit Foto)",
        permissions=["change"],
    )
    def retract_selected(self, request: HttpRequest, queryset: QuerySet[Any]) -> HttpResponse | None:
        from hub.ris import retraction

        bestaetigung = confirm_selected(
            self,
            request,
            queryset,
            action="retract_selected",
            title="Dauerhaft aus der Veröffentlichung zurücknehmen",
            text=(
                "Die folgenden Objekte verlassen die Veröffentlichung dauerhaft, Vorgänge und Sitzungen samt ihren "
                "Anlagen: Ihre Seiten antworten ohne Inhalt, und Suche, Schnittstelle und Digest nennen sie nicht "
                "mehr. Der Abgleich mit der Quelle stellt sie nicht wieder her, und die Verwaltung bietet keine "
                "Aktion, die das aufhebt. Fotos von Personen, Zusammenfassungen und offene Abo-Hinweise werden "
                "sofort gelöscht. Objekte aus mandari Session bleiben unverändert; sie werden in Session "
                "zurückgenommen."
            ),
        )
        if bestaetigung is not None:
            return bestaetigung

        counts = dict.fromkeys((_WITHDRAWN, _RAISED, _REPORTED, _FROM_SESSION, _UNCHANGED), 0)
        attachments = 0
        for obj in queryset:
            outcome = _withdraw_for_good(obj)
            counts[outcome] += 1
            # Vorgang und Sitzung: Anlagen tragen keine eigene Markierung und blieben sonst im Suchindex; schon
            # markierte Anlagen bekommen den dauerhaften Grund, sonst kämen sie mit dem nächsten Abgleich zurück
            if outcome != _FROM_SESSION and isinstance(obj, OParlPaper | OParlMeeting):
                for attachment in obj.files.all():
                    if _withdraw_for_good(attachment) in (_WITHDRAWN, _RAISED):
                        attachments += 1

        parts = []
        if counts[_WITHDRAWN]:
            parts.append(f"{counts[_WITHDRAWN]} zurückgenommen")
        if counts[_RAISED]:
            parts.append(f"{counts[_RAISED]} waren schon markiert und sind jetzt dauerhaft zurückgenommen")
        if attachments:
            parts.append(f"{attachments} Anlagen mitgenommen")
        if parts:
            fotos = " Die Fotos dieser Personen sind gelöscht." if self.model is OParlPerson else ""
            messages.success(
                request,
                "Dauerhaft aus der Veröffentlichung genommen: "
                + ", ".join(parts)
                + f". Der Abgleich mit der Quelle stellt diese Objekte nicht wieder her.{fotos}",
            )
        if counts[_REPORTED]:
            messages.success(
                request,
                f"{counts[_REPORTED]} waren schon dauerhaft zurückgenommen; der Änderungsfeed nennt die Rücknahme "
                "jetzt.",
            )
        if counts[_UNCHANGED]:
            messages.info(request, f"{counts[_UNCHANGED]} waren schon dauerhaft zurückgenommen (unverändert).")
        if counts[_FROM_SESSION]:
            messages.warning(
                request,
                f"{counts[_FROM_SESSION]} stammen aus mandari Session und bleiben unverändert: Solche Objekte "
                "werden in Session zurückgenommen (nichtöffentlich stellen oder löschen), das Bürgerportal folgt.",
            )
        if parts and not retraction.events_enabled():
            messages.warning(
                request,
                "Diese Installation schreibt keine Ereignisse zum RIS-Bestand (INGESTOR_EVENTS_ENABLED): "
                "Der Änderungsfeed nennt die Rücknahme nicht.",
            )
        return None


@admin.register(OParlOrganization)
class OParlOrganizationAdmin(RetractAdminMixin, ModelAdmin):
    list_display = [
        "name",
        "short_name",
        "organization_type",
        "start_date",
        "end_date",
        "is_active",
    ]
    list_filter = ["body", "organization_type", "deleted"]
    search_fields = ["name", "short_name"]
    readonly_fields = ["id", "external_id", "created_at", "updated_at"]
    actions = ["retract_selected"]


@admin.register(OParlPerson)
class OParlPersonAdmin(RetractAdminMixin, ModelAdmin):
    list_display = ["display_name", "email", "body", "photo_status", "created_at"]
    list_filter = ["body", "deleted", "photo_status"]
    search_fields = ["name", "family_name", "given_name", "email"]
    readonly_fields = ["id", "external_id", "photo_fetched_at", "photo_error", "created_at", "updated_at"]
    actions = ["refetch_photos", "retract_selected"]

    def save_model(self, request, obj, form, change):
        # Manuell hochgeladene Fotos nie durch den RIS-Abruf überschreiben
        if "photo" in form.changed_data and obj.photo:
            obj.photo_status = "manual"
            obj.photo_error = ""
        super().save_model(request, obj, form, change)

    @admin.action(description="Fotos aus dem RIS neu laden", permissions=["change"])
    def refetch_photos(self, request, queryset):
        from .services.person_photos import fetch_person_photo

        results = {}
        for person in queryset.select_related("body"):
            status = fetch_person_photo(person)
            results[status] = results.get(status, 0) + 1
        summary = ", ".join(f"{k}: {v}" for k, v in sorted(results.items()))
        messages.success(request, f"Foto-Abruf abgeschlossen ({summary}).")


@admin.register(OParlMeeting)
class OParlMeetingAdmin(RetractAdminMixin, ModelAdmin):
    list_display = ["name", "start", "location_name", "cancelled", "body"]
    list_filter = ["body", "cancelled", "meeting_state", "deleted"]
    search_fields = ["name", "location_name"]
    date_hierarchy = "start"
    readonly_fields = ["id", "external_id", "created_at", "updated_at"]
    actions = ["retract_selected"]


from .models import Municipality, MunicipalityTerm


class MunicipalityTermInline(ReadOnlyAdminMixin, TabularInline):
    model = MunicipalityTerm
    fields = ["kind", "label", "normalized"]
    extra = 0


@admin.register(Municipality)
class MunicipalityAdmin(ReadOnlyAdminMixin, ModelAdmin):
    """Kommunenverzeichnis für den Kommunenwechsel (Issue #783), nur lesen.

    Gefüllt per ``manage.py kommunenverzeichnis_importieren``; wählbar ist ein Eintrag, wenn eine gelistete
    Kommune denselben Regionalschlüssel oder AGS trägt.
    """

    list_display = ["name", "kind", "district", "state_key", "key", "ags"]
    list_filter = ["state_key", "is_association", "imported"]
    search_fields = ["name", "key", "ags", "district", "terms__normalized"]
    inlines = [MunicipalityTermInline]


from .models import PaperLocation


class PaperLocationInline(NoAddAdminMixin, TabularInline):
    """Verortungen eines Vorgangs mit Herkunft und Prüfstatus (Korrektur über den Änderungslink)."""

    model = PaperLocation
    extra = 0
    can_delete = False
    show_change_link = True
    fields = ["name", "source", "status", "latitude", "longitude", "reviewed_at"]
    readonly_fields = fields
    verbose_name = "Verortung"
    verbose_name_plural = "Verortungen (Herkunft und Prüfstatus; bestätigen/entfernen über den Änderungslink)"


@admin.register(OParlPaper)
class OParlPaperAdmin(RetractAdminMixin, ModelAdmin):
    list_display = ["reference", "name", "paper_type", "date", "georef_status_display", "body"]
    list_filter = ["body", "paper_type", "georef_status", "deleted"]
    search_fields = ["name", "reference"]
    date_hierarchy = "date"
    inlines = [PaperLocationInline]
    actions = ["rebuild_paper_locations", "retract_selected"]
    readonly_fields = [
        "id",
        "external_id",
        "created_at",
        "updated_at",
        "georef_extracted_at",
    ]

    fieldsets = (
        (
            None,
            {
                "fields": ("name", "reference", "paper_type", "date", "body"),
            },
        ),
        (
            "Georeferenzierung",
            {
                "fields": (
                    "georef_status",
                    "georef_method",
                    "georef_extracted_at",
                    "georef_error",
                    "locations",
                ),
                "classes": ("collapse",),
            },
        ),
        (
            "KI-Felder",
            {
                "fields": ("summary",),
                "classes": ("collapse",),
            },
        ),
        (
            "OParl-Daten",
            {
                "fields": ("external_id", "oparl_created", "oparl_modified", "raw_json"),
                "classes": ("collapse",),
            },
        ),
        (
            "Zeitstempel",
            {
                "fields": ("created_at", "updated_at"),
                "classes": ("collapse",),
            },
        ),
    )

    @admin.display(description="Georef")
    def georef_status_display(self, obj):
        colors = {
            "pending": "#64748b",
            "processing": "#2563eb",
            "completed": "#16a34a",
            "ai_needed": "#f59e0b",
            "no_locations": "#64748b",
            "failed": "#dc2626",
            "skipped": "#64748b",
        }
        return status_text(colors.get(obj.georef_status, "#64748b"), obj.get_georef_status_display())

    @admin.action(description="Verortungen aus dem JSON neu aufbauen (Tabelle abgleichen)", permissions=["change"])
    def rebuild_paper_locations(self, request, queryset):
        from .services.paper_locations import sync_paper_locations

        changed = sum(1 for paper in queryset if sync_paper_locations(paper).changed)
        messages.success(request, f"Verortungen abgeglichen: {changed} von {queryset.count()} Vorgängen geändert.")


@admin.register(OParlAgendaItem)
class OParlAgendaItemAdmin(ModelAdmin):
    list_display = ["number", "name", "meeting", "public"]
    list_filter = ["public", "meeting__body", "deleted"]
    search_fields = ["name", "number"]
    readonly_fields = ["id", "external_id", "created_at", "updated_at"]


@admin.register(OParlFile)
class OParlFileAdmin(RetractAdminMixin, ModelAdmin):
    list_display = ["name", "file_name", "mime_type", "size_human", "local_status", "paper"]
    list_filter = ["local_status", "mime_type", "deleted"]
    search_fields = ["name", "file_name"]
    readonly_fields = [
        "id",
        "external_id",
        "local_path",
        "local_status",
        "local_cached_at",
        "local_error",
        "fetch_attempts",
        "fetch_next_at",
        "fetch_error",
        "sha256_hash",
        "created_at",
        "updated_at",
    ]
    actions = ["cache_locally", "retract_selected"]

    @admin.action(description="Lokal zwischenspeichern (max. 50)", permissions=["change"])
    def cache_locally(self, request, queryset):
        from .services.file_cache import fetch_and_cache

        results = {}
        for file_obj in queryset.select_related("body", "body__source")[:50]:
            # Von Hand wie bisher jede Datei ohne Kopie, auch nicht fällige oder verweigerte Abrufe (Issue #919)
            status = fetch_and_cache(file_obj, force=True)
            results[status] = results.get(status, 0) + 1
        summary = ", ".join(f"{k}: {v}" for k, v in sorted(results.items()))
        messages.success(request, f"Dokument-Cache: {summary}.")


@admin.register(OParlMembership)
class OParlMembershipAdmin(ModelAdmin):
    list_display = ["person", "organization", "role", "start_date", "end_date", "is_active"]
    list_filter = ["organization__body", "role", "voting_right", "deleted"]
    search_fields = ["person__name", "organization__name", "role"]
    readonly_fields = ["id", "external_id", "created_at", "updated_at"]


@admin.register(OParlLocation)
class OParlLocationAdmin(ModelAdmin):
    list_display = ["description", "room", "street_address", "locality", "body"]
    list_filter = ["body", "locality", "deleted"]
    search_fields = ["description", "room", "street_address", "locality"]
    readonly_fields = ["id", "external_id", "created_at", "updated_at"]


@admin.register(OParlConsultation)
class OParlConsultationAdmin(ModelAdmin):
    list_display = ["paper", "role", "authoritative", "meeting_external_id", "body"]
    list_filter = ["body", "authoritative", "deleted"]
    search_fields = ["role", "paper__name", "paper__reference"]
    readonly_fields = ["id", "external_id", "created_at", "updated_at"]


@admin.register(OParlLegislativeTerm)
class OParlLegislativeTermAdmin(ModelAdmin):
    list_display = ["name", "start_date", "end_date", "is_current", "body"]
    list_filter = ["body", "deleted"]
    search_fields = ["name"]
    readonly_fields = ["id", "external_id", "created_at", "updated_at"]


# =============================================================================
# Location Mapping Admin
# =============================================================================

from .models import LocationMapping, TileCache


@admin.register(TileCache)
class TileCacheAdmin(ReadOnlyAdminMixin, ModelAdmin):
    list_display = ["tile_coords", "content_type", "fetched_from", "created_at", "updated_at"]
    list_filter = ["z", "fetched_from"]
    search_fields = ["z", "x", "y"]
    readonly_fields = [
        "z",
        "x",
        "y",
        "tile_data",
        "content_type",
        "fetched_from",
        "created_at",
        "updated_at",
    ]
    ordering = ["-updated_at"]

    @admin.display(description="Tile")
    def tile_coords(self, obj):
        return f"{obj.z}/{obj.x}/{obj.y}"


from .models import Address, Street


@admin.register(Street)
class StreetAdmin(ModelAdmin):
    """Straßenverzeichnis (Gazetteer) — importiert via import_streets."""

    list_display = ["name", "body", "osm_id", "latitude", "longitude"]
    list_filter = ["body"]
    search_fields = ["name", "normalized_name"]
    readonly_fields = ["created_at", "updated_at"]
    autocomplete_fields = ["body"]


@admin.register(Address)
class AddressAdmin(ModelAdmin):
    """Hausnummern-Punkte aus OSM — importiert via import_streets --with-addresses."""

    list_display = ["street", "house_number", "postal_code", "body", "osm_type", "osm_id"]
    list_filter = ["body", "osm_type"]
    search_fields = ["street", "normalized_street", "house_number"]
    readonly_fields = ["created_at", "updated_at"]
    autocomplete_fields = ["body"]


@admin.register(PaperLocation)
class PaperLocationAdmin(ModelAdmin):
    """
    Korrektur-Workflow für Verortungen (Issue #54): Herkunft sichtbar,
    „Bestätigen“ / „Entfernen“ als Zeilen-, Detail- und Sammelaktion.
    Entfernte Verortungen legt der automatische Lauf nicht wieder an.
    """

    list_display = [
        "name",
        "source",
        "status_display",
        "ki_urteil",
        "paper_reference",
        "body",
        "latitude",
        "longitude",
        "reviewed_at",
    ]
    # KI-Prüfung (#1222): „Passt nicht“ blendet Orte aus (Status „Entfernt“ ohne „Geprüft am“); „Bestätigen“ holt
    # einen zu Unrecht ausgeblendeten Ort zurück
    list_filter = ["status", "ki_urteil", "source", "body"]
    list_select_related = ["paper", "body"]
    search_fields = ["name", "paper__reference", "paper__name"]
    raw_id_fields = ["paper"]
    readonly_fields = [
        "body",
        "reviewed_at",
        "ki_urteil",
        "ki_begruendung",
        "ki_geprueft_am",
        "vorher",
        "created_at",
        "updated_at",
    ]
    ordering = ["-updated_at"]
    actions = ["confirm_selected", "remove_selected_locations"]
    actions_row = ["confirm_row", "remove_row"]
    actions_detail = ["confirm_detail", "remove_detail"]

    @admin.display(description="Status")
    def status_display(self, obj):
        colors = {
            PaperLocation.STATUS_AUTO: "#64748b",
            PaperLocation.STATUS_CONFIRMED: "#16a34a",
            PaperLocation.STATUS_REMOVED: "#dc2626",
            PaperLocation.STATUS_HIDDEN: "#b45309",
        }
        return status_text(colors.get(obj.status, "#64748b"), obj.get_status_display())

    @admin.display(description="Vorgang")
    def paper_reference(self, obj):
        return str(obj.paper)

    def save_model(self, request, obj, form, change):
        """Statusänderung im Formular ebenfalls ins JSON des Vorgangs übernehmen."""
        from .services.paper_locations import sync_paper_locations

        if obj.body_id is None:
            obj.body_id = obj.paper.body_id
        if "status" in form.changed_data:
            obj.reviewed_at = timezone.now()
        super().save_model(request, obj, form, change)
        sync_paper_locations(obj.paper)

    # --- Sammelaktionen (Liste) ---

    @admin.action(description="Ausgewählte Verortungen bestätigen", permissions=["change"])
    def confirm_selected(self, request, queryset):
        from .services.paper_locations import confirm_location

        for location in queryset.select_related("paper"):
            confirm_location(location)
        messages.success(request, f"{queryset.count()} Verortung(en) bestätigt.")

    @admin.action(description="Ausgewählte Verortungen entfernen (Sperre)", permissions=["change"])
    def remove_selected_locations(self, request, queryset):
        from .services.paper_locations import remove_location

        for location in queryset.select_related("paper"):
            remove_location(location)
        messages.success(request, f"{queryset.count()} Verortung(en) entfernt und gesperrt.")

    # --- Zeilen- und Detailaktionen (ein Klick je Verortung) ---

    def _confirm(self, request, object_id, back_url):
        from .services.paper_locations import confirm_location

        location = get_object_or_404(PaperLocation, pk=object_id)
        bestaetigung = confirm_before_change(
            self,
            request,
            title="Verortung bestätigen",
            text=f"Verortung „{location.name or location.pk}“ bestätigen? Sie erscheint damit auf der Karte.",
            back_url=back_url,
        )
        if bestaetigung is not None:
            return bestaetigung
        confirm_location(location)
        messages.success(request, f"Verortung „{location.name or location.pk}“ bestätigt.")
        return redirect(back_url)

    def _remove(self, request, object_id, back_url):
        from .services.paper_locations import remove_location

        location = get_object_or_404(PaperLocation, pk=object_id)
        bestaetigung = confirm_before_change(
            self,
            request,
            title="Verortung entfernen",
            text=f"Verortung „{location.name or location.pk}“ entfernen und sperren?",
            back_url=back_url,
        )
        if bestaetigung is not None:
            return bestaetigung
        remove_location(location)
        messages.success(request, f"Verortung „{location.name or location.pk}“ entfernt und gesperrt.")
        return redirect(back_url)

    @action(description="Bestätigen", url_path="bestaetigen", permissions=["change"])
    def confirm_row(self, request, object_id):
        return self._confirm(request, object_id, reverse("admin:insight_core_paperlocation_changelist"))

    @action(description="Entfernen", url_path="entfernen", permissions=["change"])
    def remove_row(self, request, object_id):
        return self._remove(request, object_id, reverse("admin:insight_core_paperlocation_changelist"))

    @action(description="Bestätigen", url_path="detail-bestaetigen", permissions=["change"])
    def confirm_detail(self, request, object_id):
        return self._confirm(request, object_id, reverse("admin:insight_core_paperlocation_change", args=[object_id]))

    @action(description="Entfernen", url_path="detail-entfernen", permissions=["change"])
    def remove_detail(self, request, object_id):
        return self._remove(request, object_id, reverse("admin:insight_core_paperlocation_change", args=[object_id]))


from .models import PaperPlanReference, PlanBoundary, PlanBoundarySource


@admin.register(PlanBoundarySource)
class PlanBoundarySourceAdmin(ModelAdmin):
    """Geodienste mit amtlichen Umringen von Bebauungsplänen je Kommune (Issue #598).

    Abgerufen wird nur von ``sync_plan_boundaries`` (täglich, Cron), nie aus dem Admin heraus.
    """

    list_display = [
        "name",
        "body",
        "kind",
        "plan_status",
        "priority",
        "is_active",
        "feature_count",
        "last_success_at",
        "error_display",
    ]
    list_filter = ["is_active", "kind", "plan_status", "body"]
    list_select_related = ["body"]
    search_fields = ["name", "url", "body__name"]
    autocomplete_fields = ["body"]
    readonly_fields = ["last_attempt_at", "last_success_at", "last_error", "feature_count", "created_at", "updated_at"]
    fieldsets = [
        (None, {"fields": ["body", "name", "is_active", "priority", "plan_status"]}),
        (
            "Dienst",
            {"fields": ["kind", "url", "layer", "query_params", "property_filter"]},
        ),
        (
            "Eigenschaften der Objekte",
            {"fields": ["number_property", "title_property", "link_property"]},
        ),
        ("Quellenangabe", {"fields": ["attribution", "license_url"]}),
        (
            "Betrieb",
            {
                "fields": [
                    "feature_count",
                    "last_attempt_at",
                    "last_success_at",
                    "last_error",
                    "created_at",
                    "updated_at",
                ]
            },
        ),
    ]

    @admin.display(description="Fehler")
    def error_display(self, obj: PlanBoundarySource) -> str:
        return obj.last_error or "–"


@admin.register(PlanBoundary)
class PlanBoundaryAdmin(ReadOnlyAdminMixin, ModelAdmin):
    """Zwischengespeicherte Umringe; sie entstehen nur beim Abruf der Quelle."""

    list_display = ["__str__", "title", "plan_status", "body", "source", "area_m2", "fetched_at"]
    list_filter = ["plan_status", "source", "body"]
    list_select_related = ["body", "source"]
    search_fields = ["plan_number", "number_key", "title"]
    exclude = ["geometry"]


@admin.register(PaperPlanReference)
class PaperPlanReferenceAdmin(ReadOnlyAdminMixin, ModelAdmin):
    """Bebauungspläne aus Vorlagentiteln; Filter „Kein Umring gefunden“ zeigt die Lücken."""

    list_display = ["__str__", "match", "paper_reference", "paper_date", "body", "matched_at"]
    list_filter = ["match", "body"]
    list_select_related = ["paper", "body"]
    search_fields = ["number_label", "number_key", "paper__reference", "paper__name"]
    raw_id_fields = ["paper"]
    exclude = ["boundaries"]

    @admin.display(description="Vorgang")
    def paper_reference(self, obj: PaperPlanReference) -> str:
        return str(obj.paper)

    @admin.display(description="Datum", ordering="paper__date")
    def paper_date(self, obj: PaperPlanReference) -> Any:
        return obj.paper.date


@admin.register(LocationMapping)
class LocationMappingAdmin(ModelAdmin):
    list_display = ["location_name", "body", "latitude", "longitude", "address"]
    list_filter = ["body"]
    search_fields = ["location_name", "address", "description"]
    readonly_fields = ["id", "created_at", "updated_at"]
    autocomplete_fields = ["body"]

    fieldsets = (
        (None, {"fields": ("body", "location_name")}),
        (
            "Koordinaten",
            {
                "fields": ("latitude", "longitude"),
                "description": "Koordinaten im Dezimalformat (z.B. 51.9617867, 7.6281645)",
            },
        ),
        ("Zusatzinformationen", {"fields": ("address", "description"), "classes": ("collapse",)}),
        ("Metadaten", {"fields": ("id", "created_at", "updated_at"), "classes": ("collapse",)}),
    )


# =============================================================================
# Contact Requests Admin
# =============================================================================

from .models import ContactRequest


@admin.register(ContactRequest)
class ContactRequestAdmin(GeheimtextSucheMixin, GeheimtextNichtSortierbarMixin, ModelAdmin):
    """
    Admin for public contact form submissions. Kontaktdaten und Nachricht sind je Anfrage verschlüsselt (Issue
    #1696): Die Suche vergleicht sie nach dem Entschlüsseln im Speicher (``GeheimtextSucheMixin``), Spalten mit
    ihnen sind nicht sortierbar.
    """

    list_display = [
        "created_at",
        "name",
        "email",
        "subject_display",
        "status_display",
        "email_status",
    ]
    list_filter = ["status", "subject", "notification_sent", "confirmation_sent", "created_at"]
    search_fields = ["name", "email", "organization_name", "message"]  # alle verschlüsselt: Suche im Speicher

    readonly_fields = [
        "id",
        "created_at",
        "updated_at",
        "ip_address",
        "user_agent",
        "notification_sent",
        "confirmation_sent",
        "ticket_in_work",
    ]
    date_hierarchy = "created_at"
    ordering = ["-created_at"]
    list_per_page = 25

    actions = ["mark_as_read", "mark_as_replied", "mark_as_closed"]

    fieldsets = (
        (
            "Kontaktdaten",
            {
                "fields": ("name", "email", "organization_name"),
            },
        ),
        (
            "Anfrage",
            {
                "fields": ("subject", "message"),
            },
        ),
        (
            "Status",
            {
                "fields": ("status", "admin_notes", "linked_ticket", "ticket_in_work"),
            },
        ),
        (
            "E-Mail-Status",
            {
                "fields": ("notification_sent", "confirmation_sent"),
                "classes": ("collapse",),
            },
        ),
        (
            "Metadaten",
            {
                "fields": ("id", "ip_address", "user_agent", "created_at", "updated_at"),
                "classes": ("collapse",),
            },
        ),
    )

    @admin.display(description="Betreff")
    def subject_display(self, obj):
        icons = {
            "demo": "🎯",
            "preise": "💰",
            "support": "🛠️",
            "datenschutz": "🔒",
            "sonstiges": "💬",
        }
        return f"{icons.get(obj.subject, '💬')} {obj.get_subject_display()}"

    @admin.display(description="Status")
    def status_display(self, obj):
        colors = {
            "new": "#dc2626",  # red
            "read": "#ca8a04",  # yellow
            "in_progress": "#2563eb",  # blue
            "replied": "#16a34a",  # green
            "converted": "#8b5cf6",  # purple
            "closed": "#64748b",  # gray
        }
        return status_text(colors.get(obj.status, "#64748b"), obj.get_status_display())

    @admin.display(description="E-Mails")
    def email_status(self, obj):
        parts = []
        if obj.notification_sent:
            parts.append('<span title="Benachrichtigung gesendet">📨</span>')
        if obj.confirmation_sent:
            parts.append('<span title="Bestätigung gesendet">✅</span>')
        return mark_safe(" ".join(parts)) if parts else "-"

    @admin.display(description="Ticket in Work")
    def ticket_in_work(self, obj: ContactRequest | None) -> str:
        """Verweis auf die Ticketseite im Admin, über den Namen der Seite statt über ein Modell von Work (#1594)."""
        if obj is None or not obj.linked_ticket:
            return "–"
        if not module.aktiv(module.WORK):
            return f"{obj.linked_ticket} (Work ist abgeschaltet)"
        try:
            adresse = reverse("admin:work_supportticket_change", args=[obj.linked_ticket])
        except NoReverseMatch:
            return str(obj.linked_ticket)
        return format_html('<a href="{}">Ticket öffnen</a>', adresse)

    @admin.action(description="Als gelesen markieren", permissions=["change"])
    def mark_as_read(self, request, queryset):
        updated = queryset.filter(status="new").update(status="read")
        messages.success(request, f"{updated} Anfrage(n) als gelesen markiert.")

    @admin.action(description="Als beantwortet markieren", permissions=["change"])
    def mark_as_replied(self, request, queryset):
        updated = queryset.exclude(status__in=["closed", "converted"]).update(status="replied")
        messages.success(request, f"{updated} Anfrage(n) als beantwortet markiert.")

    @admin.action(description="Als geschlossen markieren", permissions=["change"])
    def mark_as_closed(self, request, queryset):
        updated = queryset.update(status="closed")
        messages.success(request, f"{updated} Anfrage(n) geschlossen.")


# =============================================================================
# Public Questions Admin (Ratsfragen)
# =============================================================================

from .models import PublicQuestion


@admin.register(PublicQuestion)
class PublicQuestionAdmin(ModelAdmin):
    """Admin für öffentliche Ratsfragen mit Moderationsaktionen."""

    list_display = [
        "subject",
        "questioner_name",
        "recipient_display",
        "topic",
        "status_badge",
        "answer_status_badge",
        "created_at",
        "published_at",
    ]
    list_filter = ["status", "answer_status", "topic", "body", "created_at"]
    search_fields = ["subject", "question_text", "questioner_name", "questioner_email"]
    readonly_fields = [
        "id",
        "verification_token",
        "answer_token",
        "created_at",
        "updated_at",
        "moderated_at",
        "moderated_by",
        "published_at",
        "answered_at",
    ]
    date_hierarchy = "created_at"
    ordering = ["-created_at"]
    list_per_page = 25

    actions = ["approve_questions", "reject_questions", "approve_answers", "send_reminders"]

    fieldsets = (
        (
            "Frage",
            {
                "fields": ("recipient", "body", "topic", "subject", "question_text"),
            },
        ),
        (
            "Fragesteller:in",
            {
                "fields": ("questioner_name", "questioner_email", "questioner_city", "privacy_accepted"),
            },
        ),
        (
            "Moderation",
            {
                "fields": ("status", "rejection_reason", "moderated_by", "moderated_at", "published_at"),
            },
        ),
        (
            "Antwort",
            {
                "fields": ("answer_text", "answer_status", "answered_at"),
            },
        ),
        (
            "Tokens & Zeitstempel",
            {
                "fields": ("id", "verification_token", "answer_token", "reminder_sent_at", "created_at", "updated_at"),
                "classes": ("collapse",),
            },
        ),
    )

    @admin.display(description="Empfänger:in")
    def recipient_display(self, obj):
        return obj.recipient.display_name if obj.recipient else "-"

    @admin.display(description="Status")
    def status_badge(self, obj):
        colors = {
            "unverified": "#64748b",
            "pending": "#f59e0b",
            "published": "#16a34a",
            "rejected": "#dc2626",
        }
        return status_text(colors.get(obj.status, "#64748b"), obj.get_status_display())

    @admin.display(description="Antwort")
    def answer_status_badge(self, obj):
        colors = {
            "none": "#64748b",
            "pending": "#f59e0b",
            "published": "#16a34a",
        }
        return status_text(colors.get(obj.answer_status, "#64748b"), obj.get_answer_status_display())

    def _questions_paused(self, request) -> bool:
        """Pausiert (INSIGHT_QUESTIONS_ENABLED, Issue #734): eingefroren – nichts freischalten, keine Mails."""
        from .services.question_service import questions_enabled

        if questions_enabled():
            return False
        messages.warning(
            request,
            "Ratsfragen sind pausiert (INSIGHT_QUESTIONS_ENABLED) – nichts freigeschaltet, keine E-Mails versendet.",
        )
        return True

    @admin.action(description="Fragen freischalten", permissions=["change"])
    def approve_questions(self, request, queryset):
        from .services.question_service import publish_question

        if self._questions_paused(request):
            return
        count = sum(1 for q in queryset.filter(status="pending") if publish_question(q, request.user))
        messages.success(
            request, f"{count} Frage(n) freigeschaltet – Ratsmitglied und Fragesteller:in werden per E-Mail informiert."
        )

    @admin.action(description="Fragen ablehnen", permissions=["change"])
    def reject_questions(self, request, queryset):
        from .services.question_service import reject_question

        count = sum(1 for q in queryset.filter(status="pending") if reject_question(q, request.user))
        messages.success(request, f"{count} Frage(n) abgelehnt.")

    @admin.action(description="Antworten freischalten", permissions=["change"])
    def approve_answers(self, request, queryset):
        from .services.question_service import publish_answer

        if self._questions_paused(request):
            return
        count = sum(1 for q in queryset.filter(answer_status="pending") if publish_answer(q))
        messages.success(request, f"{count} Antwort(en) freigeschaltet.")

    @admin.action(description="Erinnerung senden", permissions=["change"])
    def send_reminders(self, request, queryset):
        from .services.question_service import erinnern

        if self._questions_paused(request):
            return
        count = sum(1 for q in queryset.filter(status="published", answer_status="none") if erinnern(q))
        # Mit dem Abonnement insight.benachrichtigung geht die Mail erst aus dem Worker raus (#529)
        messages.success(request, f"Erinnerung an {count} Ratsmitglied(er) angefordert – sie geht per E-Mail raus.")


# =============================================================================
# Chat Usage Admin
# =============================================================================


@admin.register(ChatUsage)
class ChatUsageAdmin(ReadOnlyAdminMixin, ModelAdmin):
    list_display = [
        "created_at",
        "ip_address",
        "filter_result",
        "tokens_used",
        "prompt_tokens",
        "completion_tokens",
        "rounds",
        "user",
    ]
    list_filter = ["filter_result", "created_at"]
    # Ohne Fragetext (Issue #1767): Der Assistent speichert ihn nicht mehr, alte Texte leert chat_nutzung_aufraeumen
    search_fields = ["ip_address", "session_key"]
    exclude = ["message"]
    readonly_fields = [
        "id",
        "session_key",
        "ip_address",
        "user",
        "filter_result",
        "tokens_used",
        "prompt_tokens",
        "completion_tokens",
        "rounds",
        "created_at",
    ]
    ordering = ["-created_at"]
    list_per_page = 50


# =============================================================================
# Bookmark Admin (Merkliste)
# =============================================================================

from .models import Bookmark


@admin.register(Bookmark)
class BookmarkAdmin(GeheimtextSucheMixin, NoAddAdminMixin, ModelAdmin):
    list_display = ["user", "entity_type", "entity_id", "created_at"]
    list_filter = ["entity_type", "created_at"]
    search_fields = ["entity_id", "user__email"]  # Adresse verschlüsselt (#1696): Suche nach ihr im Speicher
    readonly_fields = ["id", "created_at"]
    ordering = ["-created_at"]
    list_per_page = 50


# =============================================================================
# Insight Subscriptions Admin
# =============================================================================


@admin.register(InsightSubscriber)
class InsightSubscriberAdmin(ModelAdmin):
    list_display = [
        "email",
        "body",
        "confirmed",
        "active_types_display",
        "digest_frequency",
        "created_at",
    ]
    list_filter = ["confirmed", "body", "digest_frequency", "neighborhood_active", "keyword_active"]
    search_fields = ["email", "neighborhood_name", "keyword"]
    readonly_fields = ["id", "token", "created_at", "updated_at", "confirmed_at"]
    ordering = ["-created_at"]
    list_per_page = 50

    fieldsets = (
        (None, {"fields": ("email", "body", "token")}),
        ("Status", {"fields": ("confirmed", "confirmed_at", "unsubscribed_at", "digest_frequency")}),
        (
            "Nachbarschaft-Abo",
            {
                "fields": (
                    "neighborhood_active",
                    "neighborhood_name",
                    "neighborhood_lat",
                    "neighborhood_lon",
                    "neighborhood_radius",
                ),
            },
        ),
        ("Suchbegriff-Abo", {"fields": ("keyword_active", "keyword")}),
        ("Gemerkte Elemente", {"fields": ("bookmarks_active", "user")}),
        ("Zeitstempel", {"fields": ("id", "created_at", "updated_at"), "classes": ("collapse",)}),
    )

    @admin.display(description="Abo-Typen")
    def active_types_display(self, obj):
        types = []
        if obj.neighborhood_active:
            types.append("Nachbarschaft")
        if obj.keyword_active:
            types.append("Keyword")
        if obj.bookmarks_active:
            types.append("Merkliste")
        return ", ".join(types) if types else "-"


@admin.register(SubscriptionAlert)
class SubscriptionAlertAdmin(NoAddAdminMixin, ModelAdmin):
    list_display = ["subscriber", "alert_type", "entity_title", "created_at", "is_sent"]
    list_filter = ["alert_type", "created_at"]
    search_fields = ["entity_title", "subscriber__email"]
    readonly_fields = ["id", "created_at"]
    ordering = ["-created_at"]
    list_per_page = 50

    @admin.display(boolean=True, description="Gesendet")
    def is_sent(self, obj):
        return obj.sent_in_digest is not None


@admin.register(DigestLog)
class DigestLogAdmin(ReadOnlyAdminMixin, ModelAdmin):
    list_display = ["subscriber", "sent_at", "alert_count", "success"]
    list_filter = ["success", "sent_at"]
    search_fields = ["subscriber__email"]
    readonly_fields = ["id", "sent_at", "subscriber", "alert_count", "success", "error"]
    ordering = ["-sent_at"]
    list_per_page = 50


# =============================================================================
# Rückmeldungen zu Seiten („War diese Seite hilfreich?“), ohne IP-Adresse und Cookie
# =============================================================================

from .models import PageFeedback  # noqa: E402
from .services import page_feedback as page_feedback_service  # noqa: E402


@admin.register(PageFeedback)
class PageFeedbackAdmin(ReadOnlyAdminMixin, ModelAdmin):
    """Auswertung: Zählung je Seitentyp und Seite über der Liste, Freitexte mit ihrer Art in der Liste.

    Die Zählung folgt den gewählten Filtern (Kommune, Zeitraum, Seitentyp). Einträge löscht ein
    täglicher Auftrag nach zwölf Monaten (``insight_core/schedules.py``).
    """

    list_display = ["created_on", "page_label", "body", "helpful", "kind", "short_comment", "path"]
    list_filter = ["helpful", "kind", "page_type", "body", ("comment", admin.EmptyFieldListFilter), "created_on"]
    search_fields = ["comment", "path"]
    readonly_fields = ["created_on", "page_type", "path", "body", "helpful", "kind", "comment"]
    ordering = ["-created_on", "-id"]
    list_per_page = 50
    list_before_template = "admin/insight_core/pagefeedback/auswertung.html"

    @admin.display(description="Seitentyp", ordering="page_type")
    def page_label(self, obj: PageFeedback) -> str:
        return page_feedback_service.PAGE_TYPES.get(obj.page_type, obj.page_type)

    @admin.display(description="Ergänzung")
    def short_comment(self, obj: PageFeedback) -> str:
        return obj.comment if len(obj.comment) <= 80 else obj.comment[:80] + " …"

    def changelist_view(self, request: HttpRequest, extra_context: dict[str, Any] | None = None) -> HttpResponse:
        response = super().changelist_view(request, extra_context)
        context = getattr(response, "context_data", None)
        changelist = context.get("cl") if isinstance(context, dict) else None
        if changelist is not None:
            queryset = changelist.queryset
            by_type = page_feedback_service.summary(queryset)
            by_page = page_feedback_service.summary(queryset, by="path", limit=15)
            context["feedback_by_type"] = {
                "headers": ["Seitentyp", "Ja", "Nein", "Anteil Ja", "Mit Ergänzung"],
                "rows": [[r["label"], r["yes"], r["no"], f"{r['share']} %", r["comments"]] for r in by_type],
            }
            context["feedback_by_page"] = {
                "headers": ["Seite", "Ja", "Nein", "Mit Ergänzung"],
                "rows": [[r["label"], r["yes"], r["no"], r["comments"]] for r in by_page],
            }
        return response


from .models import ZusammenfassungBewertung


@admin.register(ZusammenfassungBewertung)
class ZusammenfassungBewertungAdmin(ReadOnlyAdminMixin, ModelAdmin):
    """Bewertungen der KI-Zusammenfassungen (Issue #1221): Liste und Anteil hilfreich je Modell, Kommune und Woche."""

    list_display = ["tag", "hilfreich", "modell", "body", "paper", "geaendert"]
    list_filter = ["hilfreich", "modell", "body", "tag"]
    list_select_related = ["body", "paper"]
    search_fields = ["paper__reference", "paper__name"]
    readonly_fields = ["tag", "geaendert", "hilfreich", "modell", "hinweis", "fassung", "body", "paper"]
    ordering = ["-tag", "-id"]
    list_per_page = 50
    list_before_template = "admin/insight_core/zusammenfassungbewertung/auswertung.html"

    def changelist_view(self, request: HttpRequest, extra_context: dict[str, Any] | None = None) -> HttpResponse:
        from .services import ki_bewertung

        tabellen = [
            (
                f"Je {gruppe} (12 Wochen)",
                {
                    "headers": [gruppe, "Bewertungen", "Hilfreich", "Anteil"],
                    "rows": [[z.gruppe, z.gesamt, z.hilfreich, f"{z.prozent} %"] for z in zeilen],
                },
            )
            for gruppe, zeilen in ki_bewertung.auswertung().items()
            if zeilen
        ]
        return super().changelist_view(request, {**(extra_context or {}), "ki_bewertung_tabellen": tabellen})


# =============================================================================
# Fraktionszuordnung ohne OParl-Fraktion (Issue #916)
# =============================================================================

from .models import PersonFraktion  # noqa: E402
from .services import fraktionen as fraktionen_service  # noqa: E402


class PersonFraktionForm(forms.ModelForm):
    """Pflege von Hand; die Körperschaft folgt ohne Angabe der Person."""

    class Meta:
        model = PersonFraktion
        fields = ["person", "body", "bezeichnung", "partei", "organisation", "gueltig_ab", "gueltig_bis"]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if "body" in self.fields:
            self.fields["body"].required = False
            self.fields["body"].help_text = "Leer lassen: die Körperschaft der Person."

    def clean(self) -> dict[str, Any]:
        daten = super().clean()
        person = daten.get("person")
        if person is not None and not daten.get("body"):
            daten["body"] = person.body
            self.instance.body = person.body
        return daten

    def validate_constraints(self) -> None:
        # Eine neue laufende Zuordnung beendet die bisherige (fraktionen.speichern), statt am Formular zu scheitern.
        # Den Zeitraum prüft PersonFraktion.clean.
        return None


@admin.register(PersonFraktion)
class PersonFraktionAdmin(ModelAdmin):
    """
    Fraktionen von Personen, die das RIS nicht über OParl liefert (Issue #916).

    Vorschläge aus der Einblendung der Live-Übertragung bestätigen oder ablehnen; „Bestätigen“ beendet die bisherige
    laufende Zuordnung der Person am Vortag. Von Hand angelegte oder inhaltlich geänderte Zuordnungen gelten als
    „von Hand gepflegt“ und werden von der automatischen Übernahme nie geändert.
    """

    form = PersonFraktionForm
    list_display = [
        "person",
        "bezeichnung",
        "body",
        "status_display",
        "quelle",
        "gueltig_ab",
        "gueltig_bis",
        "belege",
        "zuletzt_gesehen",
    ]
    list_filter = ["status", "quelle", "body"]
    list_select_related = ["person", "body"]
    search_fields = ["person__name", "person__family_name", "person__given_name", "bezeichnung", "partei"]
    raw_id_fields = ["person", "organisation"]
    readonly_fields = ["quelle", "status", "belege", "zuletzt_gesehen", "angelegt", "geaendert"]
    ordering = ["status", "-geaendert"]
    actions = ["bestaetigen_auswahl", "ablehnen_auswahl"]

    @admin.display(description="Status", ordering="status")
    def status_display(self, obj: PersonFraktion) -> str:
        farben = {
            PersonFraktion.STATUS_BESTAETIGT: "#16a34a",
            PersonFraktion.STATUS_VORSCHLAG: "#d97706",
            PersonFraktion.STATUS_ABGELEHNT: "#64748b",
        }
        return status_text(farben.get(obj.status, "#64748b"), obj.get_status_display())

    def save_model(self, request: HttpRequest, obj: PersonFraktion, form: Any, change: bool) -> None:
        if not change:
            obj.quelle = PersonFraktion.QUELLE_HAND
            obj.status = PersonFraktion.STATUS_BESTAETIGT
        elif {"bezeichnung", "partei", "organisation"} & set(form.changed_data):
            obj.quelle = PersonFraktion.QUELLE_HAND
        self._beendet_melden(request, fraktionen_service.speichern(obj))

    def _beendet_melden(self, request: HttpRequest, beendet: list[PersonFraktion]) -> None:
        for andere in beendet:
            messages.info(request, f"Bisherige Zuordnung „{andere}“ endet am {andere.gueltig_bis:%d.%m.%Y}.")

    @admin.action(description="Ausgewählte Zuordnungen bestätigen", permissions=["change"])
    def bestaetigen_auswahl(self, request: HttpRequest, queryset: QuerySet[PersonFraktion]) -> None:
        anzahl = 0
        for zuordnung in queryset.select_related("person").order_by("angelegt"):
            if zuordnung.status == PersonFraktion.STATUS_BESTAETIGT:
                continue
            self._beendet_melden(request, fraktionen_service.bestaetigen(zuordnung))
            anzahl += 1
        messages.success(request, f"{anzahl} Zuordnung(en) bestätigt.")

    @admin.action(description="Ausgewählte Zuordnungen ablehnen", permissions=["change"])
    def ablehnen_auswahl(self, request: HttpRequest, queryset: QuerySet[PersonFraktion]) -> None:
        anzahl = sum(fraktionen_service.ablehnen(zuordnung) for zuordnung in queryset)
        messages.success(request, f"{anzahl} Zuordnung(en) abgelehnt.")


# =============================================================================
# Antragstellende Fraktionen (Issue #1138)
# =============================================================================

from .models import Bearbeitungsstand, FraktionsBezeichnung, FraktionsZugehoerigkeit, VorgangUrheber  # noqa: E402


@admin.register(FraktionsZugehoerigkeit)
class FraktionsZugehoerigkeitAdmin(ModelAdmin):
    """
    Gepflegte Fraktionszugehörigkeiten für Kommunen ohne Fraktionsmitgliedschaften in OParl (Issue #1138).

    Gezählt wird die Fraktion bzw. Ratsgruppe, nicht die Partei der Wahl. Nachbesetzungen und Wechsel über
    „Gültig ab/bis“; eine leere Fraktion heißt „offen“. Import per ``manage.py fraktionszugehoerigkeiten_import``.
    Nach Änderungen die Vorgänge der Kommune neu ermitteln (``vorgang_urheber_ermitteln --kommune … --alle``).
    """

    list_display = ["nachname", "vorname", "fraktion", "kurzform", "art", "body", "gueltig_ab", "gueltig_bis"]
    list_filter = ["body", "art", "fraktion"]
    list_select_related = ["body"]
    search_fields = ["nachname", "vorname", "fraktion", "kurzform"]
    readonly_fields = ["angelegt", "geaendert"]
    ordering = ["body", "fraktion", "nachname"]


@admin.register(FraktionsBezeichnung)
class FraktionsBezeichnungAdmin(ModelAdmin):
    """Namen einer gepflegten Fraktion oder Ratsgruppe je Zeitraum (Umbenennung bei gleicher Besetzung, #1138)."""

    list_display = ["fraktion", "bezeichnung", "kurzform", "body", "gueltig_ab", "gueltig_bis"]
    list_filter = ["body"]
    list_select_related = ["body"]
    search_fields = ["fraktion", "bezeichnung", "kurzform"]
    readonly_fields = ["angelegt", "geaendert"]


@admin.register(Bearbeitungsstand)
class BearbeitungsstandAdmin(ModelAdmin):
    """Stände aus Berichten der Verwaltung (nur lesen; sie entstehen beim Einlesen eines Berichts neu)."""

    list_display = ["paper_id", "stand", "zeitpunkt", "berichtet_am", "seite", "angelegt"]
    list_filter = ["stand", "berichtet_am"]
    search_fields = ["=paper_id", "=bericht_id"]

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


@admin.register(VorgangUrheber)
class VorgangUrheberAdmin(ModelAdmin):
    """Ermittelte antragstellende Fraktionen (nur lesen; sie entstehen bei jedem Lauf neu)."""

    list_display = ["paper_id", "bezeichnung", "kurzform", "art", "herkunft", "angelegt"]
    list_filter = ["herkunft", "art"]
    search_fields = ["bezeichnung", "=paper_id"]

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


# Kommunenportale (Epic #2040): eigene Datei, registriert sich beim Import
from . import admin_portal as admin_portal  # noqa: E402
