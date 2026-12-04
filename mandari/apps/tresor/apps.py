# SPDX-License-Identifier: AGPL-3.0-or-later
"""Schlüsseltresor für Personenschlüssel (Issue #1696, docs/adr/20261202-personenschluessel-tresor.md)."""

from django.apps import AppConfig


class TresorConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.tresor"
    label = "tresor"
    verbose_name = "Schlüsseltresor"

    def ready(self) -> None:
        from .signals import verbinden

        verbinden()  # Vernichtung beim Löschen der Person
