# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Prüfung des Ingestors für ``manage.py doctor`` (Issue #964): Läuft der Abruf der Ratsinformationssysteme, oder ist
er bewusst abgeschaltet?

Der Ingestor ist ein eigener Prozess. Ob sein Daemon lebt, zeigt sein Lebenszeichen in Redis
(``insight_sync.daemon.ingestor_activity``), sonst ein Sync-Protokoll der letzten 30 Minuten. Ohne aktive Quelle
hat er nichts abzurufen; dann ist ein fehlendes Lebenszeichen kein Fehler.
"""

from __future__ import annotations

from apps.common.doctor import Befund, Kontext, fehler, ok, pruefung, uebersprungen, warnung

from .daemon import ACTIVE_BY_HEARTBEAT, ingestor_activity

_WO = (
    "Läuft der Dienst ingestor (docker compose ps ingestor, Kubernetes: Deployment <release>-ingestor)? Protokoll: "
    "docker compose logs ingestor."
)


@pruefung("ingestor", "Ingestor (Abruf der RIS)", rang=56)
def pruefe_ingestor(kontext: Kontext) -> Befund:
    from insight_core.models import OParlSource

    try:
        quellen = OParlSource.objects.filter(is_active=True).count()
    except Exception as exc:  # noqa: BLE001 - etwa fehlende Tabelle vor der ersten Migration
        return fehler(
            f"Quellen nicht lesbar ({type(exc).__name__})", "Datenbank erreichbar und migriert? Siehe „Datenbank“."
        )
    aktivitaet = ingestor_activity()
    anzahl = f"{quellen} aktive Quelle{'' if quellen == 1 else 'n'}"
    if aktivitaet == ACTIVE_BY_HEARTBEAT:
        return ok(f"Daemon lebt (Lebenszeichen in Redis), {anzahl}")
    if aktivitaet is not None:
        return warnung(
            f"Sync-Protokoll der letzten 30 Minuten, aber kein Lebenszeichen in Redis, {anzahl}",
            "Älterer Ingestor ohne Lebenszeichen, oder Redis ist für ihn nicht erreichbar (REDIS_URL im Dienst "
            "ingestor).",
        )
    if quellen == 0:
        return uebersprungen(
            "kein Lebenszeichen, aber auch keine aktive Quelle: Es gibt nichts abzurufen",
            "Kommunen einrichten: docs.mandari.de, Betrieb, „Kommune hinzufügen“.",
        )
    return fehler(f"kein Lebenszeichen seit mindestens 3 Minuten, {anzahl}: Es wird nichts abgerufen", _WO)
