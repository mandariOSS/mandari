# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Nutzung des KI-Assistenten im Bürgerportal (``views/chat.py``): je Anfrage ein Eintrag für Kontingent und Auswertung.

Betriebsdaten wie Anmeldeversuche, keine Fachdaten; sie laufen nicht über die Befehlsschicht, werden aber nur hier
geschrieben, nie in der View (Kennzahl K9).

Datensparsamkeit (Issue #1767): Der Text der Frage wird nicht gespeichert. Sitzung, Adresse, Konto und Verbrauch
braucht nur die Nutzungsgrenze; die Wochengrenze zählt ab Montag, also höchstens sieben Tage zurück. Ältere Einträge
löscht ``aufraeumen`` (täglich, Befehl ``chat_nutzung_aufraeumen``).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from django.utils import timezone

from ..models import ChatUsage

#: So lange bleibt ein Eintrag: sieben Tage Wochengrenze und ein Tag Spielraum für Zeitzone und Zeitplan
AUFBEWAHRUNG = timedelta(days=8)


def erfassen(**felder: Any) -> ChatUsage:
    """Eintrag mit den Feldern von ``ChatUsage`` (Sitzung, Adresse, Person, Filter, Tokens), ohne Fragetext."""
    felder.pop("message", None)
    return ChatUsage.objects.create(message="", **felder)


def antworten_heute(portal_id: Any) -> int:
    """
    Heutige Antworten eines gebuchten Portals (Epic #2040), die mindestens einen Modellaufruf gekostet haben: Daran
    misst sich sein Tageskontingent (``Kommunenportal.ki_antworten_am_tag``).
    """
    beginn = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    return ChatUsage.objects.filter(kommunenportal=portal_id, created_at__gte=beginn, rounds__gt=0).count()


def aufraeumen(jetzt: datetime | None = None) -> tuple[int, int]:
    """
    Löscht Einträge älter als ``AUFBEWAHRUNG`` und leert Fragetexte aus der Zeit vor Issue #1767.

    Rückgabe: (gelöschte Einträge, geleerte Fragetexte).
    """
    grenze = (jetzt or timezone.now()) - AUFBEWAHRUNG
    geloescht, _ = ChatUsage.objects.filter(created_at__lt=grenze).delete()
    geleert = ChatUsage.objects.exclude(message="").update(message="")
    return geloescht, geleert
