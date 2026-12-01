# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Empfänger von Alarmen und Moderationshinweisen der Installation.

Wer Betriebsalarme bekommt (Service-Level, Betriebsmonitor der Quellen) und wer Hinweise zur Moderation (Ratsfragen
im Bürgerportal), regelt die Plattform an einer Stelle: zuerst die Einstellung, sonst die aktiven Superuser mit
Adresse. Drehscheibe und Fachmodule fragen hier nach, statt die Regel nachzubauen; so braucht die Plattform für ihre
eigenen Alarme keinen Import aus der Drehscheibe (Schichtenmodell).
"""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth import get_user_model


def moderation() -> list[str]:
    """Empfänger für Moderationshinweise: ``INSIGHT_MODERATION_EMAILS``, sonst aktive Superuser mit Adresse."""
    eingestellt = [adresse for adresse in getattr(settings, "INSIGHT_MODERATION_EMAILS", []) if adresse]
    if eingestellt:
        return eingestellt
    return list(
        get_user_model()
        ._default_manager.filter(is_superuser=True, is_active=True)
        .exclude(email="")
        .values_list("email", flat=True)
    )


def alarme() -> list[str]:
    """Empfänger für Betriebsalarme: ``INSIGHT_ALERT_EMAILS``, sonst die Empfänger der Moderationshinweise."""
    eingestellt = [adresse for adresse in getattr(settings, "INSIGHT_ALERT_EMAILS", []) if adresse]
    if eingestellt:
        return eingestellt
    return moderation()
