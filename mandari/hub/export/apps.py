# SPDX-License-Identifier: AGPL-3.0-or-later
"""App-Konfiguration des Gesamtexports (Issue #1795): Hintergrundauftrag und Zeitplan, ohne eigene Modelle."""

from django.apps import AppConfig


class ExportConfig(AppConfig):
    name = "hub.export"
    label = "hub_export"
    verbose_name = "Gesamtexport"
