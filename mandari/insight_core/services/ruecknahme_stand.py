# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Stand der zurückgenommenen Datensätze, für zwischengespeicherte öffentliche Ausgaben.

Feeds und Kartenpunkte liegen einige Minuten im Cache. Ohne weiteres lieferte ein solcher Eintrag einen Datensatz
noch aus, nachdem der Herausgeber ihn zurückgenommen hat oder er in der Quelle entfallen ist. Der Stand hier geht
deshalb in den Schlüssel dieser Einträge ein; ändert er sich, entsteht die Ausgabe neu. Er besteht aus zwei Teilen:

- **Generation:** Rücknahmen in der Anwendung (``hub.ris.retraction.retract``, auch von Dateien) setzen sie neu
  (:func:`forget`). Der Stand ändert sich damit sofort, gleich was die Zählung ergibt. Der gezählte Teil liegt unter
  einem Schlüssel mit der Generation: Eine Ausgabe, die noch vor der Rücknahme gezählt hat, schreibt ihr Ergebnis unter
  die alte Generation und überdeckt den neuen Stand nicht.
- **Zählung:** je Art (Vorgänge, Sitzungen, Tagesordnungspunkte, Dateien, Beratungen) die Zahl der als gelöscht markierten
  Datensätze, der jüngste Zeitpunkt einer Markierung und die Summe aller Zeitpunkte. So fallen auch Markierungen des Ingestors auf (eigener
  Prozess, ohne :func:`forget`), spätestens nach ``SECONDS``; und ebenso der Fall, dass ein Datensatz
  wiederhergestellt und ein anderer zurückgenommen wird, auch in zwei Kommunen (gleiche Zahl, andere Summe).

Der Stand gilt für alle Kommunen zusammen. Je Kommune gezählt brauchte er Verknüpfungen (Tagesordnungspunkte hängen an
der Sitzung, Dateien und Beratungen teils nur am Vorgang) und in Produktion 410 ms vor jedem Feed (Issue #1934); über
alle Kommunen liest die Datenbank nur die wenigen markierten Zeilen. Dafür entstehen nach einer Markierung die Ausgaben
aller Kommunen neu. Das kommt an höchstens einigen Dutzend Minuten am Tag vor, und sie liegen ohnehin nur kurz im Cache.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime

from django.core.cache import cache
from django.db.models import Count, DurationField, ExpressionWrapper, F, Max, Sum, Value

#: So lange gilt eine Zählung, bevor neu gezählt wird
SECONDS = 60
#: So lange bleibt eine Generation stehen: länger als jede Ausgabe, deren Schlüssel sie trägt, im Cache liegt
GENERATION_SECONDS = 24 * 60 * 60

_PREFIX = "insight:ruecknahme-stand:v3:"
_GENERATION_KEY = f"{_PREFIX}generation"
#: Bezugspunkt der Summe: Zeitpunkte selbst lassen sich nicht addieren, Abstände schon
_BEZUG = datetime(2020, 1, 1, tzinfo=UTC)


def _generation() -> str:
    return str(cache.get(_GENERATION_KEY) or 0)


def _value_key(generation: str | None = None) -> str:
    return f"{_PREFIX}zaehlung:{_generation() if generation is None else generation}"


def _count() -> str:
    from insight_core.models import OParlAgendaItem, OParlConsultation, OParlFile, OParlMeeting, OParlPaper

    abstand = ExpressionWrapper(F("deleted_at") - Value(_BEZUG), output_field=DurationField())
    parts = []
    for model in (OParlPaper, OParlMeeting, OParlAgendaItem, OParlFile, OParlConsultation):
        found = model.objects.filter(deleted=True).aggregate(
            count=Count("pk"), latest=Max("deleted_at"), summe=Sum(abstand)
        )
        latest, summe = found["latest"], found["summe"]
        parts.append(
            f"{found['count']}@{int(latest.timestamp() * 1000) if latest else 0}"
            f"+{int(summe.total_seconds() * 1000) if summe else 0}"
        )
    return ".".join(parts)


def stand() -> str:
    """Kurzer Stand über alle Kommunen; die Zählung darin ist höchstens ``SECONDS`` alt."""
    generation = _generation()
    key = _value_key(generation)
    value = cache.get(key)
    if value is None:
        value = _count()
        cache.set(key, value, SECONDS)
    return f"{generation}:{value}"


def forget() -> None:
    """Stand neu setzen (siehe Moduldokumentation): Die nächste Ausgabe entsteht und zählt neu."""
    # Zeitstempel statt Zähler: eindeutig auch dann, wenn der Cache die bisherige Generation verloren hat
    cache.set(_GENERATION_KEY, time.time_ns(), GENERATION_SECONDS)
