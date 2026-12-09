# SPDX-License-Identifier: AGPL-3.0-or-later
"""Anbindungen und Zustellprotokoll der Ausgangsadapter im Admin: nur lesen, Zugangsdaten nie sichtbar."""

from __future__ import annotations

from typing import Any

from django.contrib import admin
from django.http import HttpRequest
from unfold.admin import ModelAdmin

from .models import Anbindung, Zustellung


class _NurLesen(ModelAdmin):  # type: ignore[misc]
    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


@admin.register(Anbindung)
class AnbindungAdmin(_NurLesen):
    list_display = ("adapter", "tenant_ref", "aktiv", "geprueft_am", "pruefergebnis", "geaendert_am")
    list_filter = ("adapter", "aktiv", "pruefergebnis")
    search_fields = ("tenant_ref",)
    # Adresse, Einstellungen und Zugangsdaten bleiben verschlüsselt und erscheinen hier nicht
    exclude = ("daten_verschluesselt",)


@admin.register(Zustellung)
class ZustellungAdmin(_NurLesen):
    list_display = ("adapter", "tenant_ref", "event_type", "status", "versuche", "code", "referenz", "letzter_versuch")
    list_filter = ("adapter", "status")
    search_fields = ("schluessel", "referenz", "tenant_ref")
    ordering = ("-letzter_versuch",)
