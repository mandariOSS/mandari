# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Nutzungsbedingungen für das Konto: Fassung, Zustimmung und Nachweis (Issue #1953).

Sie regeln das Konto selbst (Nutzung, Missbrauch, Sperre, Löschung) zwischen der Person und dem Betreiber. Die AGB
richten sich an die buchende Organisation und stehen hier nicht. Ebenso wenig ist das eine Einwilligung in die
Datenverarbeitung: Über sie informiert der Hinweis auf die Datenschutzerklärung, ohne Häkchen.

``NUTZUNGSBEDINGUNGEN_FASSUNG`` nennt das Datum, ab dem eine Fassung gilt; ohne Angabe fragt mandari niemanden. Ab diesem
Tag

- entsteht ein Konto auf den drei Seiten zur Kontoanlage nur mit Zustimmung,
- führt der nächste Seitenaufruf aller anderen Konten auf die Seite zur Zustimmung (``NutzungsbedingungenMiddleware``):
  Bestand, Anmeldedienst, Bereitstellung, Anlage durch die Administration.

Ein späteres Datum löst die Abfrage erneut aus. Fassung und Zeitpunkt stehen am Konto (``User.terms_version``,
``User.terms_accepted_at``), jede Zustimmung zusätzlich im Sicherheitsprotokoll.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Final

from django import forms
from django.conf import settings
from django.http import HttpRequest
from django.utils import timezone

from . import security_audit
from .two_factor_policy import demo_zugang

#: Name des Häkchens in den Formularen
FELD: Final = "terms"
FEHLT: Final = "Ohne Zustimmung zu den Nutzungsbedingungen entsteht kein Konto."


def fassung() -> date | None:
    """Geltende Fassung; ``None``, solange keine eingerichtet ist oder ihr Tag noch bevorsteht."""
    gilt: date | None = settings.NUTZUNGSBEDINGUNGEN_FASSUNG
    return gilt if gilt is not None and gilt <= timezone.localdate() else None


def offen(user: Any) -> bool:
    """Muss dieses Konto der geltenden Fassung noch zustimmen? Gemeinsame Demo-Zugänge nie."""
    gilt = fassung()
    if gilt is None or not getattr(user, "is_authenticated", False) or demo_zugang(user):
        return False
    bisher: date | None = user.terms_version
    return bisher is None or bisher < gilt


def angaben() -> dict[str, Any]:
    """Felder eines neuen Kontos, das im Formular zugestimmt hat; leer, solange keine Fassung gilt."""
    gilt = fassung()
    return {} if gilt is None else {"terms_version": gilt, "terms_accepted_at": timezone.now()}


def zustimmen(user: Any, request: HttpRequest) -> None:
    """Zustimmung eines vorhandenen Kontos festhalten; ein zweiter Aufruf ändert den Zeitpunkt nicht."""
    if not offen(user):
        return
    werte = angaben()
    for feld, wert in werte.items():
        setattr(user, feld, wert)
    user.save(update_fields=list(werte))
    festhalten(user, request)


def festhalten(user: Any, request: HttpRequest) -> None:
    """Eintrag im Sicherheitsprotokoll zur Fassung, der das Konto gerade zugestimmt hat."""
    if user.terms_version is not None:
        security_audit.record_terms(request, user, user.terms_version)


class ZustimmungMixin(forms.Form):
    """Pflicht-Häkchen für Formulare, die ein Konto anlegen; ohne geltende Fassung fehlt das Feld."""

    def zustimmung_verlangen(self) -> None:
        """In ``__init__`` nach den eigenen Feldern aufrufen."""
        if fassung() is not None:
            self.fields[FELD] = forms.BooleanField(
                label="Nutzungsbedingungen", error_messages={"required": FEHLT}, widget=forms.CheckboxInput()
            )
