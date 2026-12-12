# SPDX-License-Identifier: AGPL-3.0-or-later
"""App-Konfiguration der Adapter der Datendrehscheibe (Zustellprotokoll ``hub_delivery`` der Ausgangsadapter)."""

from django.apps import AppConfig


class AdaptersConfig(AppConfig):
    name = "hub.adapters"
    label = "hub_adapters"
    verbose_name = "Adapter der Datendrehscheibe"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        # Adapter auch im Webprozess anmelden (Anbindungen speichern und prüfen), nicht erst im Worker
        from . import subscribers  # noqa: F401
