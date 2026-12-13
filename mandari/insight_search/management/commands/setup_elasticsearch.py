# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Django Management Command: setup_elasticsearch

Konfiguriert die Elasticsearch-Indizes mit optimalen Einstellungen:
- Deutsche Analyse (Stemming, Stoppwörter)
- Typo-Toleranz (Fuzzy Search)
- Deutsche Kommunal-Synonyme
- Index-Mappings mit optimalen Feldtypen

Versionen der Abbildung (Issue #940): Liegt unter einem Namen ein Alias (``papers`` → ``papers_v3``), pflegt der Befehl
den Index dahinter mit dessen Abbildung (``_meta.abbildung``) und lässt ``_meta`` stehen (Stand des Umbaus). Auf einem
leeren Cluster legt er die Abbildung aus ``SEARCH_INDEX_ABBILDUNG`` an, mit 3 als ``<index>_v3`` samt Alias. Umgestellt
wird nur mit ``manage.py suchindex_umbau``.
"""

import contextlib
import logging
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from insight_search.indices import ABBILDUNG_NEU, analysis_settings, belegung, index_configs, physical_name

logger = logging.getLogger(__name__)


def _als_text(wert: Any) -> Any:
    """Werte so, wie Elasticsearch sie in ``get_settings`` zurückgibt: Zahlen und Wahrheitswerte als Text."""
    if isinstance(wert, dict):
        return {schluessel: _als_text(inhalt) for schluessel, inhalt in wert.items()}
    if isinstance(wert, list | tuple):
        return [_als_text(inhalt) for inhalt in wert]
    if isinstance(wert, bool):
        return "true" if wert else "false"
    return str(wert)


def analyse_unveraendert(client: Any, index_name: str, gewuenscht: dict[str, Any]) -> bool:
    """
    Stimmen die Analyse-Einstellungen des Index schon mit ``gewuenscht`` überein?

    Nur dann darf der Index offen bleiben. Geschlossen lehnt er jedes Schreiben ab (``index_closed_exception``): Der
    Entrypoint ruft diesen Befehl bei jedem Start der Anwendung auf, und mit ``SEARCH_INDEX_SUBSCRIPTION=aktiv``
    schreibt das Abonnement ``suchindex`` ständig. Am 12.12.2026 lehnte der Index so 200 Dokumente eines laufenden
    ``reindex_elasticsearch`` ab (Issue #527). Im Zweifel (keine Antwort, anderer Aufbau) gilt die Analyse als
    geändert, wie bisher.
    """
    try:
        antwort = client.indices.get_settings(index=index_name)
        vorhanden = antwort[index_name]["settings"]["index"].get("analysis", {})
    except Exception:
        return False
    return bool(_als_text(vorhanden) == _als_text(gewuenscht))


class Command(BaseCommand):
    help = "Konfiguriert Elasticsearch-Indizes für optimale Suche"

    def add_arguments(self, parser):
        parser.add_argument(
            "--reset",
            action="store_true",
            help="Löscht alle Indizes und erstellt sie neu",
        )
        parser.add_argument(
            "--index",
            type=str,
            help="Nur einen spezifischen Index konfigurieren",
        )
        parser.add_argument(
            "--no-synonyms",
            action="store_true",
            help="Synonyme nicht konfigurieren",
        )

    def handle(self, *args, **options):
        try:
            from elasticsearch import Elasticsearch
        except ImportError:
            raise CommandError(
                "elasticsearch nicht installiert. Bitte 'pip install elasticsearch' ausführen."
            ) from None

        url = getattr(settings, "ELASTICSEARCH_URL", "http://localhost:9200")
        self.stdout.write(f"Verbinde mit Elasticsearch: {url}")

        try:
            client = Elasticsearch(url)
            if not client.ping():
                raise CommandError("Elasticsearch nicht verfügbar")
            info = client.info()
            self.stdout.write(self.style.SUCCESS(f"Elasticsearch {info['version']['number']} verbunden"))
        except Exception as e:
            raise CommandError(f"Elasticsearch Verbindungsfehler: {e}") from e

        # Synonyme laden
        synonym_list = []
        if not options.get("no_synonyms"):
            try:
                from insight_search.synonyms import get_elasticsearch_synonyms

                synonym_list = get_elasticsearch_synonyms()
                self.stdout.write(f"  {len(synonym_list)} Synonym-Regeln geladen")
            except ImportError:
                self.stdout.write(self.style.WARNING("  Synonyme-Modul nicht gefunden"))

        # Index-Konfigurationen
        namen = list(self._get_index_configs(synonym_list))

        # Optionaler Filter auf einen Index
        if options.get("index"):
            index_name = options["index"]
            if index_name not in namen:
                raise CommandError(f"Unbekannter Index: {index_name}. Verfügbar: {namen}")
            namen = [index_name]

        # Welcher Index liegt hinter jedem Namen, mit welcher Abbildung (fehlt: SEARCH_INDEX_ABBILDUNG)
        belegt = belegung(client, tuple(namen))
        configs = {
            version: index_configs(synonym_list, version)
            for version in {eintrag.abbildung for eintrag in belegt.values()}
        }

        # Indizes verarbeiten
        for index_name in namen:
            eintrag = belegt[index_name]
            self.stdout.write(f"\nKonfiguriere Index: {index_name} (Abbildung {eintrag.abbildung})")
            physisch = eintrag.physisch
            mit_alias = eintrag.alias or eintrag.abbildung >= ABBILDUNG_NEU
            anlegen_als = physical_name(index_name, eintrag.abbildung) if mit_alias else index_name

            if options.get("reset"):
                self._reset_index(client, physisch or index_name)
                self._neu_nach_reset(
                    client, index_name, configs[eintrag.abbildung][index_name], anlegen_als, eintrag.abbildung
                )
                continue

            self._configure_index(
                client,
                index_name,
                configs[eintrag.abbildung][index_name],
                physisch=physisch,
                anlegen_als=anlegen_als,
            )

        self.stdout.write(self.style.SUCCESS("\nAlle Indizes konfiguriert!"))

    def _get_analysis_settings(self, synonym_list: list[str]) -> dict:
        """Gibt die Analyse-Einstellungen für deutsche Suche zurück."""
        return analysis_settings(synonym_list)

    def _get_index_configs(self, synonym_list: list[str]) -> dict:
        """Gibt die Konfigurationen für alle Indizes zurück (auch Grundlage der Schattenindizes)."""
        return index_configs(synonym_list)

    def _reset_index(self, client, index_name: str):
        """Löscht und erstellt einen Index neu."""
        self.stdout.write(f"  Lösche Index: {index_name}")
        with contextlib.suppress(Exception):
            client.indices.delete(index=index_name, ignore=[404])

    def _neu_nach_reset(self, client: Any, name: str, config: dict[str, Any], anlegen_als: str, abbildung: int) -> None:
        """
        Nach dem Löschen neu anlegen, mit der bisherigen Abbildung. Schreibt das Abonnement in der Lücke an den Namen,
        legt Elasticsearch ihn selbst als Index an (erratene Feldtypen, ohne ``_meta.abbildung``, beim Alias sogar an
        seiner Stelle). Den löschen und noch einmal anlegen; erfolgreich erst, wenn der Name auf den neuen Index zeigt.
        """
        body: dict[str, Any] = {"settings": config["settings"], "mappings": config["mappings"]}
        if anlegen_als != name:
            body["aliases"] = {name: {}}
        for _versuch in range(3):
            dazwischen = belegung(client, (name,))[name].physisch
            if dazwischen is not None:
                self.stdout.write(self.style.WARNING(f"  {dazwischen} während des Resets angelegt, wird gelöscht"))
                client.indices.delete(index=dazwischen)
            self.stdout.write(f"  Erstelle Index: {anlegen_als}")
            try:
                client.indices.create(index=anlegen_als, body=body)
            except Exception as exc:
                self.stdout.write(self.style.WARNING(f"  Anlegen von {anlegen_als} gescheitert: {exc}"))
                continue
            jetzt = belegung(client, (name,))[name]
            if jetzt.physisch == anlegen_als and jetzt.abbildung == abbildung:
                self.stdout.write(self.style.SUCCESS(f"  {anlegen_als} konfiguriert"))
                return
        raise CommandError(
            f"{name} zeigt nach dem Reset nicht auf {anlegen_als} (Abbildung {abbildung}); Abonnement anhalten, wiederholen"
        )

    def _configure_index(
        self,
        client,
        name: str,
        config: dict,
        *,
        physisch: str | None = None,
        anlegen_als: str | None = None,
    ):
        """
        Erstellt oder aktualisiert einen Index.

        ``name``: Name der Suche (Alias oder Index), ``physisch``: Index dahinter (Standard: der Name selbst; ein Alias
        wird nie geschlossen, sondern sein Index), ``anlegen_als``: Name eines neuen Index (``papers_v3``, dann mit Alias
        ``name``).
        """
        index_name = physisch or name
        try:
            if client.indices.exists(index=index_name):
                # Index existiert — dynamische Settings aktualisieren
                # Statische Settings (number_of_shards) können nicht geändert werden
                dynamic_settings = {k: v for k, v in config["settings"].items() if k not in ("number_of_shards",)}
                if "analysis" in dynamic_settings and not analyse_unveraendert(
                    client, index_name, dynamic_settings["analysis"]
                ):
                    # Analysis-Settings erfordern close/open
                    self.stdout.write("  Index existiert, schließe für Settings-Update...")
                    client.indices.close(index=index_name)
                    try:
                        client.indices.put_settings(
                            index=index_name,
                            body=dynamic_settings,
                        )
                        self.stdout.write("  Settings aktualisiert")
                    finally:
                        client.indices.open(index=index_name)
                else:
                    # Analyse unverändert (der Normalfall bei jedem Start der Anwendung): Index bleibt offen
                    self.stdout.write("  Index existiert, aktualisiere Settings...")
                    client.indices.put_settings(
                        index=index_name,
                        body={k: v for k, v in dynamic_settings.items() if k != "analysis"},
                    )
                    self.stdout.write("  Settings aktualisiert")

                # Mappings können nur erweitert, nicht geändert werden. ``_meta`` bleibt (Stand des Umbaus, #940)
                client.indices.put_mapping(
                    index=index_name,
                    body={schluessel: wert for schluessel, wert in config["mappings"].items() if schluessel != "_meta"},
                )
                self.stdout.write("  Mappings aktualisiert")
            else:
                # Neuen Index erstellen (mit versioniertem Namen samt Alias)
                index_name = anlegen_als or name
                self.stdout.write(f"  Erstelle Index: {index_name}")
                body = {"settings": config["settings"], "mappings": config["mappings"]}
                if index_name != name:
                    body["aliases"] = {name: {}}
                client.indices.create(index=index_name, body=body)

            self.stdout.write(self.style.SUCCESS(f"  {index_name} konfiguriert"))
        except Exception as e:
            self.stdout.write(self.style.ERROR(f"  Fehler bei {index_name}: {e}"))
