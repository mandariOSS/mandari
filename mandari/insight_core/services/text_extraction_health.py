# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zustand der Texterkennung im OCR-Worker des Ingestors (Issue #817).

Stirbt der Worker mitten in einer Datei (meist durch den Speicherwächter des Kernels), bleibt sie in
``processing``. Der Worker zählt je Datei die begonnenen, nie beendeten Bearbeitungen
(``text_extraction_attempts``), stellt solche Dateien nach ``TEXT_EXTRACTION_STALE_MINUTES`` zurück und gibt sie
nach mehreren Abbrüchen als gescheitert auf (Grund „Speichergrenze“). Gemessen in der Datenbank:

- ``haengend``: Dateien länger als die Zeitgrenze (plus Spielraum) in ``processing`` – der Worker löst sie
  nicht auf, läuft also nicht oder hängt selbst. Mit ``TEXT_EXTRACTION_RUNNER=worker`` zählen Dateien, deren
  Auftrag noch wartet, nicht dazu (Issue #530): Sie warten auf einen Platz in der Warteschlange ``text`` bzw. ``ocr``
  (Issue #1107). Lange Wartezeiten sind dort normal, solange ein Auftrag läuft; warten fällige Aufträge länger als
  15 Minuten und läuft keiner, meldet das die Prüfung ``rueckstau`` (Issue #953). Ob die Erkennung nachkommt, misst
  ``dokumenttext``.
- ``abgebrochen``: Dateien mit mindestens einem Abbruch, die noch einmal laufen.
- ``aufgegeben``: in den letzten 24 Stunden nach wiederholten Abbrüchen aufgegebene Dateien. Maßgeblich ist der
  Zeitpunkt der Aufgabe (``text_extracted_at``, beim Aufgeben gesetzt), nicht ``updated_at``: Spätere Änderungen
  der Zeile (Dokumentablage, Abgleich, Sync) verlängern das Fenster sonst ohne neuen Abbruch.

Die Prüfung ``texterkennung`` in ``/health/worker/`` (Statusseite) scheitert bei hängenden Dateien und, sobald in
24 Stunden mindestens ``TEXT_EXTRACTION_GIVE_UP_ALERT`` Dateien (Standard 5) aufgegeben wurden. Einzelne aufgegebene
Dateien (meist übergroße Scans) sind erwartbar: Sie stehen im Detailtext und im Betriebsmonitor, ohne Alarm (#842).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from django.conf import settings
from django.db.models import Count, Q
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.events.status import Check

#: Spielraum über der Zeitgrenze des Workers: Er löst hängende Dateien höchstens einmal je Minute auf
STALE_MARGIN: Final = timedelta(minutes=15)
#: Zeitfenster für aufgegebene Dateien (wie ``gescheitert`` im Worker-Status)
GIVE_UP_WINDOW: Final = timedelta(hours=24)


@dataclass(frozen=True)
class ExtractionHealth:
    haengend: int
    abgebrochen: int
    aufgegeben: int


def stale_after() -> timedelta:
    return timedelta(minutes=int(getattr(settings, "TEXT_EXTRACTION_STALE_MINUTES", 60)))


def extraction_health(now: datetime | None = None) -> ExtractionHealth:
    """
    Zahlen aus einer Abfrage. Gezählt werden nur Dateien in Bearbeitung oder mit einem Versuch; genau die enthält der
    Teilindex ``oparl_files_extraktion_versucht`` (Migration ``insight_core.0084``, Issue #1113). Über den Index des
    Status allein las die Prüfung jede ``pending``-Datei, im Bestand die meisten.
    """
    from ..models import OParlFile
    from .text_extraction_job import queued_file_ids

    now = now or timezone.now()
    grenze = now - stale_after() - STALE_MARGIN
    haengend = Q(text_extraction_status="processing", beginn__lt=grenze)
    eingereiht = queued_file_ids()
    if eingereiht:
        haengend &= ~Q(pk__in=eingereiht)
    zahlen = (
        OParlFile.objects.filter(Q(text_extraction_attempts__gt=0) | Q(text_extraction_status="processing"))
        .filter(text_extraction_status__in=["pending", "processing", "failed"])
        .annotate(beginn=Coalesce("text_extraction_started_at", "updated_at"))
        .aggregate(
            haengend=Count("id", filter=haengend),
            abgebrochen=Count(
                "id",
                filter=Q(text_extraction_status__in=["pending", "processing"], text_extraction_attempts__gt=0),
            ),
            aufgegeben=Count(
                "id",
                filter=Q(
                    text_extraction_status="failed",
                    text_extraction_attempts__gt=0,
                    text_extracted_at__gte=now - GIVE_UP_WINDOW,
                ),
            ),
        )
    )
    return ExtractionHealth(
        haengend=int(zahlen["haengend"] or 0),
        abgebrochen=int(zahlen["abgebrochen"] or 0),
        aufgegeben=int(zahlen["aufgegeben"] or 0),
    )


def give_up_alert() -> int:
    """Ab so vielen aufgegebenen Dateien je 24 Stunden scheitert die Prüfung (mindestens 1)."""
    return max(1, int(getattr(settings, "TEXT_EXTRACTION_GIVE_UP_ALERT", 5)))


def check_text_extraction() -> Check:
    """Prüfung ``texterkennung`` für ``/health/worker/``; Text ohne Inhalte, nur Zahlen."""
    stand = extraction_health()
    return Check(
        stand.haengend == 0 and stand.aufgegeben < give_up_alert(),
        (
            f"{stand.haengend} Dateien hängen, {stand.abgebrochen} nach Abbruch erneut eingeplant, "
            f"{stand.aufgegeben} nach wiederholtem Abbruch aufgegeben (24 h)"
        ),
    )
