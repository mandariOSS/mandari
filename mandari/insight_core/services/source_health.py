# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Betriebsmonitor: Gesundheit der OParl-Quellen und der Systemdienste.

Hintergrund: Die Bonner OParl-Quelle lieferte ab Februar 2026 nur noch HTTP 403
(Bot-Schutz). ``last_sync`` blieb stehen, aber niemand hat es bemerkt — es gab
weder eine sichtbare Bewertung im Admin noch eine Benachrichtigung. Dieses
Modul bewertet jede Quelle (ok / Warnung / kritisch), sammelt Systemchecks und
Handlungsbedarf und verschickt Alarme mit Entwarnung.
"""

import logging
from collections import Counter
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)

STATUS_ORDER = {"critical": 0, "warning": 1, "never": 2, "ok": 3, "inactive": 4}
STATUS_META = {
    "ok": {"label": "OK", "color": "green"},
    "warning": {"label": "Warnung", "color": "amber"},
    "critical": {"label": "Kritisch", "color": "red"},
    "never": {"label": "Noch kein Sync", "color": "gray"},
    "inactive": {"label": "Inaktiv", "color": "gray"},
}
ALERT_REPEAT_DAYS = 7

# Sperre und Störung (Issue #123): Grund und Handlungsempfehlung je Fehlerklasse.
# Der Ingestor setzt OParlSource.last_error_kind; die Statistik steht in last_error.
ERROR_KIND_INFO = {
    "ua_blocked": {
        "label": "User-Agent gesperrt",
        "reason": (
            "User-Agent gesperrt: Die Quelle antwortet auf unseren User-Agent mit HTTP 403, "
            "ein neutraler Client erhält eine normale Antwort"
        ),
        "recommendation": (
            "Betreiber der Quelle kontaktieren und um Freischaltung unseres User-Agents bitten "
            "(Textvorschlag in docs/MONITORING.md); ein mit dem Betreiber vereinbarter Wert kann im Feld "
            "„User-Agent“ der Quelle hinterlegt werden. Der Ingestor schont die Quelle bis dahin "
            "(frühestens stündlich) — keine Umgehung."
        ),
    },
    "robots_blocked": {
        "label": "robots.txt sperrt",
        "reason": (
            "robots.txt sperrt: Die robots.txt der Instanz verbietet unserem Ingestor den Abruf, "
            "die Quelle wird nicht abgerufen (keine Umgehung)"
        ),
        "recommendation": (
            "Betreiber der Quelle ansprechen: um eine Freigabe unseres User-Agents in der robots.txt "
            "oder um die OParl-Schnittstelle bitten (Textvorschlag in docs/MONITORING.md). Liegt eine "
            "Freigabe vor: manage.py robots_override mit Vermerk; Überblick: manage.py robots_report. Der "
            "Ingestor prüft die robots.txt täglich erneut; bis dahin bleiben die Daten dieser Kommune unverändert."
        ),
    },
    "server_error_series": {
        "label": "5xx-Serie",
        "reason": "5xx-Serie: Die Quelle liefert reihenweise Serverfehler, betroffene Objektlisten fehlen im Lauf",
        "recommendation": (
            "Statistik unter „Letzter Fehler“ prüfen (Anzahl, Zeitraum, Statuscodes, betroffene Listen). "
            "Hält die Serie länger als einen Tag an, Betreiber der Quelle mit diesen Angaben informieren. "
            "Der Ingestor probiert mit wachsendem Abstand (frühestens alle 30 Minuten) weiter."
        ),
    },
}


def thresholds() -> tuple[int, int]:
    """(Warnschwelle in Stunden, kritische Schwelle in Tagen)."""
    return (
        int(getattr(settings, "INSIGHT_SOURCE_STALE_WARNING_HOURS", 48)),
        int(getattr(settings, "INSIGHT_SOURCE_STALE_CRITICAL_DAYS", 7)),
    )


def scraper_quota_thresholds() -> tuple[float, float]:
    """(Warnschwelle, kritische Schwelle) für die Parse-Quote von Scraper-Quellen (Issue #53)."""
    return (
        float(getattr(settings, "INSIGHT_SCRAPER_QUOTA_WARN", 0.95)),
        float(getattr(settings, "INSIGHT_SCRAPER_QUOTA_CRITICAL", 0.80)),
    )


def scraper_run_findings(source) -> dict:
    """
    Befunde des letzten Scraper-Laufs (Issue #53): Parse-Quote und Entitäten-Zufluss aus
    ``sync_config["scraper_state"]["last_run"]``, wie der Ingestor sie nach jedem Lauf ablegt.
    Für OParl-Quellen leer.
    """
    leer = {"is_scraper": False, "status": "ok", "reasons": [], "parse_quota": None, "entities_stored": None, "at": ""}
    sync_config = source.sync_config if isinstance(source.sync_config, dict) else {}
    # Mit eigenem Abholweg läuft kein Scraper mehr, sein letzter Lauf sagt nichts über heute
    eigener_abholweg = str(sync_config.get("fetch_via") or "").strip()
    if not str(sync_config.get("source_type") or "").startswith("scraper:") or eigener_abholweg:
        return leer
    befund = dict(leer, is_scraper=True)
    last_run = (sync_config.get("scraper_state") or {}).get("last_run") or {}
    if not last_run:
        return befund
    warn, critical = scraper_quota_thresholds()
    quota = last_run.get("parse_quota")
    attempted = int(last_run.get("detail_pages_attempted") or 0)
    befund["parse_quota"] = quota
    befund["entities_stored"] = last_run.get("entities_stored")
    befund["at"] = str(last_run.get("at") or "")
    if quota is not None and attempted >= 5:
        if quota < critical:
            befund["status"] = "critical"
            befund["reasons"].append(
                f"Parse-Quote eingebrochen: {quota:.0%} (kritisch unter {critical:.0%}) – "
                "typisch für ein Frontend-Redesign der Instanz, Parser prüfen"
            )
        elif quota < warn:
            befund["status"] = "warning"
            befund["reasons"].append(f"Parse-Quote {quota:.0%} unter der Pilot-Schwelle von {warn:.0%}")
    if last_run.get("full") and not last_run.get("entities_stored") and not last_run.get("unchanged_skipped"):
        befund["status"] = "critical" if befund["status"] == "critical" else "warning"
        befund["reasons"].append("Voll-Lauf ohne Entitäten-Zufluss: keine Sitzungen/Vorlagen gespeichert oder erkannt")
    gebremst = tombstone_braked(last_run)
    if gebremst:
        # Issue #556: Solange die Bremse greift, ist der Löschabgleich dieses Typs ausgesetzt
        befund["status"] = "critical" if befund["status"] == "critical" else "warning"
        befund["reasons"].append(
            f"Löschabgleich gebremst: {gebremst} – mehr fehlende Objekte als erlaubt, es wird nichts markiert. "
            "Quelle prüfen; bei echter Massenlöschung SCRAPER_TOMBSTONE_MAX_MISSING vorübergehend anheben"
        )
    return befund


def tombstone_braked(last_run: dict) -> str:
    """Typen, deren Löschabgleich die Bremse im letzten Scraper-Lauf ausgesetzt hat (``""``: keiner)."""
    gebremst = last_run.get("tombstone_braked")
    if not isinstance(gebremst, dict):
        return ""
    return ", ".join(f"{typ} ({anzahl} fehlen)" for typ, anzahl in sorted(gebremst.items()))


def incomplete_types(last_run: dict) -> str:
    """Typen, deren Liste der letzte Scraper-Lauf nicht ganz gelesen hat, mit Grund (``""``: keiner)."""
    luecken = last_run.get("incomplete")
    if not isinstance(luecken, dict):
        return ""
    return ", ".join(f"{typ} ({grund})" for typ, grund in sorted(luecken.items()))


def _site_url() -> str:
    return getattr(settings, "SITE_URL", "http://localhost:8000")


# =============================================================================
# Quellen
# =============================================================================


def backoff_failures() -> int:
    from .file_cache import backoff_failures as _backoff

    return _backoff()


def evaluate_source(source, now=None) -> dict:
    """Bewertet eine Quelle anhand von letztem Erfolg, Fehlversuchen und Aktivität."""
    now = now or timezone.now()
    warning_hours, critical_days = thresholds()
    info = {
        "source": source,
        "status": "ok",
        "age_hours": None,
        "age_days": None,
        "last_error": source.last_error or "",
        "error_kind": source.last_error_kind or "",
        "error_kind_label": "",
        "recommendation": "",
        "consecutive_failures": source.consecutive_failures or 0,
        "paused": False,
        "reasons": [],
    }

    if not source.is_active:
        info["status"] = "inactive"
    elif source.last_sync is None:
        since_created = now - (source.created_at or now)
        if since_created > timedelta(days=critical_days):
            info["status"] = "critical"
            info["reasons"].append(f"Seit Anlage vor {since_created.days} Tagen nie erfolgreich synchronisiert")
        else:
            info["status"] = "never"
            info["reasons"].append("Noch kein erfolgreicher Sync")
    else:
        age = now - source.last_sync
        info["age_hours"] = round(age.total_seconds() / 3600, 1)
        info["age_days"] = age.days
        if age > timedelta(days=critical_days):
            info["status"] = "critical"
            info["reasons"].append(f"Letzter erfolgreicher Sync vor {age.days} Tagen")
        elif age > timedelta(hours=warning_hours):
            info["status"] = "warning"
            info["reasons"].append(f"Letzter erfolgreicher Sync vor {int(age.total_seconds() // 3600)} Stunden")

    if source.is_active:
        failures = info["consecutive_failures"]
        kind_info = ERROR_KIND_INFO.get(info["error_kind"])
        if kind_info:
            # Sperre oder Störung ist immer kritisch: Daten fehlen, ohne dass Abwarten hilft
            info["status"] = "critical"
            info["error_kind_label"] = kind_info["label"]
            info["recommendation"] = kind_info["recommendation"]
            info["reasons"].append(kind_info["reason"])
            info["paused"] = True
        if failures >= 3:
            info["status"] = "critical"
            info["reasons"].append(f"{failures} Fehlversuche in Folge")
            if failures >= backoff_failures():
                info["paused"] = True
                info["reasons"].append(
                    "Quellen-Schonung aktiv: Dokument-Cache und Datei-Proxy pausieren, "
                    "der Ingestor probiert mit wachsendem Abstand (höchstens alle 6 Stunden)"
                )
        elif kind_info:
            info["reasons"].append("Quellen-Schonung aktiv: der Ingestor probiert mit wachsendem Abstand")
        elif failures >= 1 and info["status"] in ("ok", "never"):
            info["status"] = "warning"
            info["reasons"].append("Letzter Sync-Versuch fehlgeschlagen")
        if info["last_error"]:
            when = f" ({source.last_error_at:%d.%m.%Y %H:%M})" if source.last_error_at else ""
            info["reasons"].append(f"Letzter Fehler{when}: {info['last_error']}")

    # Scraper-Quellen (Issue #53): Parse-Quote und Zufluss des letzten Laufs
    scraper = scraper_run_findings(source)
    info["scraper"] = scraper
    if source.is_active and scraper["reasons"]:
        info["reasons"].extend(scraper["reasons"])
        if scraper["status"] == "critical":
            info["status"] = "critical"
        elif info["status"] in ("ok", "never"):
            info["status"] = "warning"
        if not info["recommendation"]:
            info["recommendation"] = (
                "Stichprobe gegen die Quell-Website ziehen (Sitzungsliste, Vorlage). Bei Parser-Bruch die "
                "Golden-Fixtures der Instanz aktualisieren (docs/SCRAPER_SOURCES.md); bei fehlendem Zufluss "
                "robots.txt, Sperren und das Kalenderfenster prüfen."
            )

    # Zustand des Abrufs ohne Datenabgleich: Danach richtet sich der sofortige Alarm (send_health_alerts)
    info["betrieb_status"] = info["status"]

    # Datenabgleich mit der Schnittstelle der Kommune (Issue #1525): Lücken im Bestand trotz erfolgreicher Abgleiche
    from .datenabgleich import EMPFEHLUNG as DATENABGLEICH_EMPFEHLUNG
    from .datenabgleich import bewerte_quelle

    abgleich = bewerte_quelle(source, now)
    info["datenabgleich"] = abgleich
    if source.is_active and abgleich["reasons"]:
        info["reasons"].extend(abgleich["reasons"])
        if abgleich["status"] == "critical":
            info["status"] = "critical"
        elif info["status"] in ("ok", "never"):
            info["status"] = "warning"
        if not info["recommendation"]:
            info["recommendation"] = DATENABGLEICH_EMPFEHLUNG

    info.update(STATUS_META[info["status"]])
    return info


def collect_source_health(now=None) -> dict:
    """Alle Quellen bewertet, kritische zuerst; mit Zusammenfassung."""
    from ..models import OParlBody, OParlSource

    now = now or timezone.now()
    body_names: dict = {}
    for body in OParlBody.objects.filter(deleted=False).exclude(source__isnull=True).values("source_id", "name"):
        body_names.setdefault(body["source_id"], []).append(body["name"])

    # Deaktivierte Quellen (z. B. verworfene Duplikate) gehören nicht in den Monitor:
    # sie werden nicht synchronisiert und würden die Übersicht nur verwässern.
    items = []
    for source in OParlSource.objects.filter(is_active=True).order_by("name"):
        item = evaluate_source(source, now)
        item["bodies"] = body_names.get(source.id, [])
        items.append(item)
    items.sort(key=lambda i: (STATUS_ORDER[i["status"]], i["source"].name))

    counts = Counter(i["status"] for i in items)
    if counts["critical"]:
        overall = "critical"
    elif counts["warning"] or counts["never"]:
        overall = "warning"
    else:
        overall = "ok"
    return {
        "items": items,
        "problems": [i for i in items if i["status"] in ("critical", "warning", "never")],
        "counts": dict(counts),
        "inactive_count": OParlSource.objects.filter(is_active=False).count(),
        "overall": overall,
        "overall_meta": STATUS_META[overall],
    }


# =============================================================================
# Systemdienste
# =============================================================================


def _check(name: str, status: str, detail: str) -> dict:
    return {"name": name, "status": status, "detail": detail, **STATUS_META[status]}


def _vor(age: timedelta) -> str:
    """Alter als „vor 5 Minuten“ oder „vor 3 Stunden“."""
    minutes = max(0, int(age.total_seconds() // 60))
    if minutes < 120:
        return "vor 1 Minute" if minutes == 1 else f"vor {minutes} Minuten"
    return f"vor {minutes // 60} Stunden"


def _ingestor_checks() -> list[dict]:
    """
    Ingestor-Daemon und Sync-Läufe der letzten 24 Stunden.

    Der Daemon gilt als aktiv, solange sein Lebenszeichen in Redis steht (Issue #1026); der letzte Lauf steht daneben,
    nachts und am Wochenende liegt er bis zu 2 Stunden zurück. Seit #1026 schreibt jeder Lauf ein Protokoll je Quelle.
    Die Läufe bewertet der Monitor für den Ingestor als Ganzes: Kritisch erst, wenn in 24 Stunden keine Quelle
    erfolgreich abgeglichen wurde. Quellen, deren Läufe alle scheiterten, nennt er; bewertet werden sie je Quelle
    (Quellentabelle, Alarm), damit eine dauerhaft gestörte Quelle den Systemstatus nicht auf Warnung hält.

    Ein unvollständiger Vollabgleich (``partial``, Issue #1523) hat abgeglichen, aber nicht alle Listen ganz gelesen: Er
    zählt als Lauf mit Erfolg, nicht als Fehler; der Monitor nennt die Quellen, damit die Lücke sichtbar bleibt.
    """
    from django.db.models import Count, Max, Q

    from insight_sync import daemon
    from insight_sync.models import SyncLog

    checks = []
    now = timezone.now()
    last_log = SyncLog.objects.order_by("-started_at").first()
    last_run = f"letzter Lauf {_vor(now - last_log.started_at)}" if last_log is not None else "noch kein Lauf"
    activity = daemon.ingestor_activity()
    if activity == daemon.ACTIVE_BY_HEARTBEAT:
        checks.append(_check("Ingestor-Daemon", "ok", f"Daemon aktiv (Lebenszeichen), {last_run}"))
    elif activity is not None:
        checks.append(_check("Ingestor-Daemon", "ok", f"Daemon aktiv (Sync-Protokoll), {last_run}"))
    elif last_log is None:
        checks.append(_check("Ingestor-Daemon", "warning", "Noch kein Sync-Lauf protokolliert"))
    else:
        age = now - last_log.started_at
        status = "critical" if age > timedelta(hours=6) else "warning"
        checks.append(_check("Ingestor-Daemon", status, f"Kein Lebenszeichen, {last_run}"))

    runs = SyncLog.objects.filter(started_at__gte=now - timedelta(hours=24))
    total = runs.count()
    failed = runs.filter(status=SyncLog.Status.FAILED).count()
    if total == 0:
        checks.append(_check("Sync-Läufe (24 h)", "warning", "Keine Läufe in den letzten 24 Stunden"))
        return checks
    partial = _partial_note(runs)
    if failed == 0:
        checks.append(_check("Sync-Läufe (24 h)", "ok", f"{total} Läufe, keine Fehler{partial}"))
        return checks
    if not runs.filter(status__in=(SyncLog.Status.SUCCESS, SyncLog.Status.PARTIAL)).exists():
        detail = (
            f"Alle {total} Läufe fehlgeschlagen"
            if failed == total
            else f"{failed} von {total} Läufen fehlgeschlagen, keiner erfolgreich"
        )
        checks.append(_check("Sync-Läufe (24 h)", "critical", detail))
        return checks
    # Quellen, deren Läufe in 24 Stunden alle scheiterten (laufende zählen nicht)
    per_source = (
        runs.order_by()
        .values("source_id")
        .annotate(
            ok=Count("id", filter=Q(status__in=(SyncLog.Status.SUCCESS, SyncLog.Status.PARTIAL))),
            failed=Count("id", filter=Q(status=SyncLog.Status.FAILED)),
            name=Max("source__name"),
        )
        .filter(ok=0, failed__gt=0)
    )
    without_success = sorted(row["name"] or "ohne Quelle" for row in per_source)
    detail = f"{failed} von {total} Läufen fehlgeschlagen"
    if without_success:
        detail += f"; ohne Erfolg: {', '.join(without_success)} (Bewertung je Quelle)"
    checks.append(_check("Sync-Läufe (24 h)", "ok", detail + partial))
    return checks


def _partial_note(runs) -> str:
    """Zusatz für unvollständige Vollabgleiche (``partial``, Issue #1523): Anzahl und Quellen, sonst leer."""
    from insight_sync.models import SyncLog

    partial = runs.filter(status=SyncLog.Status.PARTIAL)
    count = partial.count()
    if not count:
        return ""
    names = sorted({name or "ohne Quelle" for name in partial.values_list("source__name", flat=True)})
    return f"; {count} Vollabgleich(e) unvollständig: {', '.join(names)}"


def collect_system_health(*, dokument_cache_neu: bool = False) -> list[dict]:
    """
    Datenbank, Cache, Elasticsearch, Dokument-Cache, Ingestor-Daemon, Sync-Läufe, Worker.

    ``dokument_cache_neu``: Statistik des Dokument-Caches neu ermitteln und ablegen (stündlicher Prüflauf); sonst
    zeigt der Check den abgelegten Stand (Issue #1409).
    """
    checks = []

    # Datenbank
    try:
        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        checks.append(_check("Datenbank", "ok", "PostgreSQL antwortet"))
    except Exception as exc:
        checks.append(_check("Datenbank", "critical", f"Keine Verbindung: {exc}"))

    # Datenbank-Verbindungen (Issue #86): pg_stat_activity gegen max_connections
    try:
        from django.db import connection

        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'client backend'")
                used = cursor.fetchone()[0]
                cursor.execute("SHOW max_connections")
                limit = int(cursor.fetchone()[0])
            ratio = used / limit if limit else 0
            status = "critical" if ratio >= 0.9 else "warning" if ratio >= 0.7 else "ok"
            checks.append(_check("DB-Verbindungen", status, f"{used} von {limit} belegt ({ratio:.0%})"))
        else:
            checks.append(_check("DB-Verbindungen", "inactive", "Nur für PostgreSQL"))
    except Exception as exc:
        checks.append(_check("DB-Verbindungen", "warning", f"Nicht ermittelbar: {exc}"))

    # Cache / Redis
    try:
        cache.set("monitoring-probe", "1", 10)
        if cache.get("monitoring-probe") == "1":
            checks.append(_check("Cache", "ok", "Schreiben/Lesen funktioniert"))
        else:
            checks.append(_check("Cache", "warning", "Wert nicht lesbar"))
    except Exception as exc:
        checks.append(_check("Cache", "critical", f"Fehler: {exc}"))

    # Elasticsearch
    es_url = getattr(settings, "ELASTICSEARCH_URL", "") or ""
    if es_url:
        try:
            import httpx

            response = httpx.get(es_url, timeout=2.0)
            if response.status_code == 200:
                checks.append(_check("Elasticsearch", "ok", "Erreichbar"))
            else:
                checks.append(_check("Elasticsearch", "warning", f"HTTP {response.status_code}"))
        except Exception as exc:
            checks.append(_check("Elasticsearch", "critical", f"Nicht erreichbar: {type(exc).__name__}"))
    else:
        checks.append(_check("Elasticsearch", "inactive", "Nicht konfiguriert"))

    # Dokument-Cache (Issue #87): Abdeckung + freier Speicher am Cache-Verzeichnis. Die Zahlen über alle Dokumente
    # schreibt der stündliche Prüflauf (Issue #1409, ``dokument_cache_neu``); Seitenaufrufe lesen nur dessen Stand.
    # Den freien Speicher misst jeder Aufruf selbst.
    try:
        from .file_cache import cache_stats_snapshot, disk_free_bytes, min_free_bytes

        stats = cache_stats_snapshot(refresh=dokument_cache_neu)
        free_gb = disk_free_bytes() / 1024**3
        if free_gb < 2:
            status = "critical"
        elif free_gb < min_free_bytes() // 1024**3:
            status = "warning"
        else:
            status = "ok"
        gb = 1024**3
        if stats is None:
            belegung = "Dokumentzahlen folgen mit dem nächsten stündlichen Prüflauf"
        elif stats.get("object_storage"):
            # Mit Objektspeicher liegt nur ein Teil lokal (#961): Platte und Objektspeicher getrennt
            belegung = (
                f"{stats['ok']} von {stats['total']} Dokumenten abgelegt ({stats['coverage']} %), "
                f"lokal {stats['local_bytes'] / gb:.2f} GB, im Objektspeicher {stats['remote_bytes'] / gb:.2f} GB"
            )
        else:
            belegung = (
                f"{stats['ok']} von {stats['total']} Dokumenten lokal ({stats['coverage']} %), "
                f"{stats['local_bytes'] / gb:.2f} GB belegt"
            )
        if stats and stats.get("ermittelt_am"):
            belegung += f" (Stand {timezone.localtime(stats['ermittelt_am']):%H:%M} Uhr)"
        checks.append(
            _check(
                "Dokument-Cache",
                status,
                f"{belegung}, {free_gb:.0f} GB frei"
                + (f", {stats['paused']} warten auf Quellen in Schonung" if stats and stats.get("paused") else ""),
            )
        )
    except Exception as exc:
        checks.append(_check("Dokument-Cache", "warning", f"Status nicht ermittelbar: {exc}"))

    # Ingestor-Daemon + Sync-Läufe
    try:
        checks.extend(_ingestor_checks())
    except Exception as exc:
        logger.warning("Ingestor-Status nicht ermittelbar: %s", type(exc).__name__)
        checks.append(_check("Ingestor-Daemon", "warning", f"Status nicht ermittelbar ({type(exc).__name__})"))

    checks.append(_worker_check())
    return checks


def _worker_check() -> dict[str, object]:
    """Worker (``manage.py events_worker``, Issue #509): Hinweis nur, wenn die Installation ihn braucht."""
    try:
        from apps.events.presence import worker_status

        stand = worker_status()
    except Exception as exc:  # noqa: BLE001 – z. B. Migration noch nicht eingespielt
        return _check("Worker", "warning", f"Status nicht ermittelbar ({type(exc).__name__})")
    rollen = ", ".join(sorted(stand.roles)) or "keine"
    if stand.degraded:
        fehlend = stand.missing_summary()
        return _check(
            "Worker",
            "critical",
            f"Kein Worker für {fehlend}: Aufträge bzw. Ereignisse bleiben liegen. Dienst worker starten "
            "(DEPLOYMENT.md, Abschnitt Worker).",
        )
    if stand.workers:
        return _check("Worker", "ok", f"{len(stand.workers)} Worker ({rollen})")
    return _check("Worker", "inactive", "Nicht erforderlich, keiner gemeldet")


# =============================================================================
# Handlungsbedarf
# =============================================================================


def collect_action_items() -> list[dict]:
    """Offene Aufgaben mit Zahl und Link in den Admin — nur belegte Einträge."""
    from django.urls import reverse

    from ..models import OParlFile, OParlPerson, PublicQuestion

    items = []

    def add(label, count, url, level="warning"):
        if count:
            items.append(
                {"label": label, "count": count, "url": url, "level": level, "color": STATUS_META[level]["color"]}
            )

    add(
        "Ratsfragen warten auf Freigabe",
        PublicQuestion.objects.filter(status="pending").count(),
        reverse("admin:insight_core_publicquestion_changelist") + "?status__exact=pending",
    )
    add(
        "Antworten warten auf Freigabe",
        PublicQuestion.objects.filter(answer_status="pending").count(),
        reverse("admin:insight_core_publicquestion_changelist") + "?answer_status__exact=pending",
    )
    add(
        "Ratsfragen seit über 14 Tagen unbeantwortet",
        PublicQuestion.objects.filter(
            status="published", answer_status="none", published_at__lt=timezone.now() - timedelta(days=14)
        ).count(),
        reverse("admin:insight_core_publicquestion_changelist") + "?status__exact=published&answer_status__exact=none",
        level="ok",
    )
    try:
        from apps.common.models import ProblemReport

        add(
            "Offene Problemmeldungen",
            ProblemReport.objects.filter(status="open").count(),
            reverse("admin:common_problemreport_changelist") + "?status__exact=open",
        )
    except Exception:  # App nicht installiert
        pass
    add(
        "Dateien mit fehlgeschlagener Textextraktion",
        OParlFile.objects.filter(text_extraction_status="failed").count(),
        reverse("admin:insight_core_oparlfile_changelist") + "?text_extraction_status__exact=failed",
        level="ok",
    )
    # Der OCR-Worker starb an diesen Dateien wiederholt (Speichergrenze) und hat sie aufgegeben (Issue #817)
    add(
        "Texterkennung nach wiederholtem Abbruch aufgegeben (Speichergrenze)",
        OParlFile.objects.filter(text_extraction_status="failed", text_extraction_attempts__gt=0).count(),
        reverse("admin:insight_core_oparlfile_changelist")
        + "?text_extraction_status__exact=failed&text_extraction_attempts__gt=0",
    )
    add(
        "Dokumente mit Cache-Fehler",
        OParlFile.objects.filter(deleted=False, local_status="error").count(),
        reverse("admin:insight_core_oparlfile_changelist") + "?local_status__exact=error",
        level="ok",
    )
    # Zustände des Abrufs (Issue #919, hub/ris/abruf.py): Wiederholungen laufen von selbst; verweigerte Abrufe
    # (robots.txt, Bot-Schutz) kommen erst nach einer Freigabe wieder dran
    add(
        "Dokumente, deren Abruf wiederholt wird (Cache-Fehler, vorübergehend)",
        OParlFile.objects.filter(deleted=False, local_status="retry").count(),
        reverse("admin:insight_core_oparlfile_changelist") + "?local_status__exact=retry",
        level="ok",
    )
    add(
        "Dokumente, deren Abruf die Quelle verweigert (robots.txt, Bot-Schutz)",
        OParlFile.objects.filter(deleted=False, local_status="refused").count(),
        reverse("admin:insight_core_oparlfile_changelist") + "?local_status__exact=refused",
        level="ok",
    )
    add(
        "Personenfotos mit Abruf-Fehler",
        OParlPerson.objects.filter(photo_status="error").count(),
        reverse("admin:insight_core_oparlperson_changelist") + "?photo_status__exact=error",
        level="ok",
    )
    return items


def collect_health(*, dokument_cache_neu: bool = False) -> dict:
    """Gesamtbild für Dashboard und Betriebsmonitor (``dokument_cache_neu`` siehe ``collect_system_health``)."""
    sources = collect_source_health()
    system = collect_system_health(dokument_cache_neu=dokument_cache_neu)
    system_statuses = [c["status"] for c in system]
    if sources["overall"] == "critical" or "critical" in system_statuses:
        overall = "critical"
    elif sources["overall"] == "warning" or "warning" in system_statuses:
        overall = "warning"
    else:
        overall = "ok"
    return {
        "sources": sources,
        "system": system,
        "actions": collect_action_items(),
        "overall": overall,
        "overall_meta": STATUS_META[overall],
        "thresholds": {"warning_hours": thresholds()[0], "critical_days": thresholds()[1]},
        "generated_at": timezone.now(),
    }


# =============================================================================
# Alarmierung
# =============================================================================


def get_alert_emails() -> list[str]:
    """Empfänger der Betriebsalarme: Einstellung, sonst die der Moderations-Hinweise (``apps.common.betriebsempfaenger``)."""
    from apps.common import betriebsempfaenger

    return betriebsempfaenger.alarme()


def _send_health_mail(kind: str, subject: str, context: dict) -> bool:
    from apps.common import mail

    recipients = get_alert_emails()
    if not recipients:
        logger.warning("Betriebsmonitor: keine Alarm-Empfänger konfiguriert.")
        return False
    context = {"kind": kind, "site_url": _site_url(), "monitoring_url": f"{_site_url()}/admin/monitoring/", **context}
    return mail.send_template(
        kind="betrieb.quellen",
        subject=subject,
        template_name="emails/monitoring/source_health",
        context=context,
        to=recipients,
        fail_silently=True,
    )


def datenabgleich_mail_hour() -> int:
    """Stunde (Ortszeit) des Prüflaufs, der Datenlücken meldet: nach dem Zeitplan ``befehl:datenabgleich`` um 06:05."""
    return int(getattr(settings, "INSIGHT_DATENABGLEICH_MAIL_HOUR", 7))


def ist_uebersichtslauf(now) -> bool:
    """Meldet dieser stündliche Lauf (``now``) auch die Datenlücken? Nur der in der Stunde ``datenabgleich_mail_hour``."""
    return timezone.localtime(now).hour == datenabgleich_mail_hour()


def _faellig(gesendet, now) -> bool:
    """
    Wiederholung nach ``ALERT_REPEAT_DAYS``, mit Spielraum: Ein Lauf beginnt nicht jedes Mal auf die Millisekunde gleich,
    ohne ihn rutschte die Wiederholung eine Stunde (Störung) bzw. einen Tag (Datenlücken) nach hinten.
    """
    return gesendet is None or gesendet <= now - timedelta(days=ALERT_REPEAT_DAYS) + timedelta(minutes=30)


def _je_anzahl(items: list[dict], einzeln: str, mehrere: str) -> str:
    return einzeln.format(name=items[0]["source"].name) if len(items) == 1 else mehrere.format(n=len(items))


def sammel_titel(stoerungen: list[dict], luecken: list[dict], entwarnungen: list[dict]) -> str:
    """Betreff der Sammelmail ohne Präfix, z. B. „2 Quellen gestört; Datenlücken in 16 Quellen“."""
    teile = []
    if stoerungen:
        teile.append(_je_anzahl(stoerungen, "Quelle gestört: {name}", "{n} Quellen gestört"))
    if luecken:
        teile.append(_je_anzahl(luecken, "Datenlücken: {name}", "Datenlücken in {n} Quellen"))
    if entwarnungen:
        teile.append(_je_anzahl(entwarnungen, "Entwarnung: {name}", "Entwarnung für {n} Quellen"))
    return "; ".join(teile)


def send_health_alerts(dry_run: bool = False, *, uebersicht: bool | None = None) -> dict:
    """
    Alarme und Entwarnungen der Quellen als **eine Sammelmail je Lauf** statt einer Mail je Quelle: Quellen, die im selben
    Lauf kritisch wurden, kamen sonst auch mit jeder Wiederholung alle in derselben Minute (28.11.2026: 17 Mails).

    - **Störung des Abrufs** (Sperre, Fehlversuche, veralteter Abgleich, Parser; ``betrieb_status``): sofort,
      Wiederholung nach 7 Tagen (``health_alert_sent_at``), Entwarnung, sobald der Abruf wieder in Ordnung ist.
    - **Datenlücken** (Datenabgleich, Issue #1525): Der Abruf läuft, im Bestand fehlt aber viel. Kein Ausfall, deshalb
      nur im täglichen Übersichtslauf (``INSIGHT_DATENABGLEICH_MAIL_HOUR``, Standard 7 Uhr), Wiederholung nach 7 Tagen
      (``datenabgleich_alert_sent_at``), Entwarnung, sobald keine Kommune der Quelle mehr kritisch ist. ``uebersicht``
      erzwingt (True) oder unterdrückt (False) diesen Teil unabhängig von der Uhrzeit.

    Dazu der Alarm bei stehendem Ingestor-Daemon (eigene Mail, höchstens einmal je 24 h).
    """
    now = timezone.now()
    if uebersicht is None:
        uebersicht = ist_uebersichtslauf(now)
    stoerungen: list[dict] = []
    erholt: list[dict] = []
    luecken: list[dict] = []
    geschlossen: list[dict] = []

    for item in collect_source_health(now)["items"]:
        source = item["source"]
        item["admin_url"] = f"{_site_url()}/admin/insight_core/oparlsource/{source.id}/change/"
        betrieb = item.get("betrieb_status", item["status"])
        if betrieb == "critical":
            if _faellig(source.health_alert_sent_at, now):
                stoerungen.append(item)
        elif betrieb == "ok" and source.health_alert_sent_at:
            erholt.append(item)
        # Bei einer Störung nennt deren Eintrag auch die Lücken; der Zeitstempel der Lücken bleibt für später stehen
        if uebersicht and betrieb != "critical":
            if (item.get("datenabgleich") or {}).get("status") == "critical":
                if _faellig(source.datenabgleich_alert_sent_at, now):
                    luecken.append(item)
            elif source.datenabgleich_alert_sent_at:
                geschlossen.append(item)

    result = {
        "alerts": [i["source"].name for i in stoerungen],
        "recoveries": [i["source"].name for i in erholt],
        "gaps": [i["source"].name for i in luecken],
        "gaps_closed": [i["source"].name for i in geschlossen],
        "mail": bool(stoerungen or erholt or luecken or geschlossen),
        "daemon_alert": False,
    }
    if result["mail"] and not dry_run:
        from .datenabgleich import EMPFEHLUNG as DATENABGLEICH_EMPFEHLUNG

        titel = sammel_titel(stoerungen, luecken, erholt + geschlossen)
        gesendet = _send_health_mail(
            "quellen",
            f"[mandari] {titel}",
            {
                "titel": titel,
                "stoerungen": stoerungen,
                "luecken": luecken,
                "erholt": erholt,
                "geschlossen": geschlossen,
                "datenabgleich_empfehlung": DATENABGLEICH_EMPFEHLUNG,
                "source": None,
                "admin_url": "",
            },
        )
        if not gesendet:
            # Zeitstempel bleiben stehen: Der nächste Lauf versucht es erneut, statt Alarme sieben Tage zu verschlucken
            logger.warning("Betriebsmonitor: Sammelmail nicht versendet (%s)", titel)
            result["mail"] = False
            return _daemon_alarm(result, dry_run)
        for item, feld, wert in (
            *((i, "health_alert_sent_at", now) for i in stoerungen),
            *((i, "health_alert_sent_at", None) for i in erholt),
            *((i, "datenabgleich_alert_sent_at", now) for i in luecken),
            *((i, "datenabgleich_alert_sent_at", None) for i in geschlossen),
        ):
            setattr(item["source"], feld, wert)
            item["source"].save(update_fields=[feld])
    return _daemon_alarm(result, dry_run)


def _daemon_alarm(result: dict, dry_run: bool) -> dict:
    """Alarm bei stehendem Ingestor-Daemon als eigene Mail, höchstens einmal je 24 h (``result["daemon_alert"]``)."""
    # Nur die Ingestor-Checks: die übrigen Systemchecks braucht der Alarm nicht (Issue #1409)
    try:
        ingestor = _ingestor_checks()
    except Exception as exc:  # noqa: BLE001 – wie in collect_system_health: kein Alarm ohne Befund
        logger.warning("Ingestor-Status nicht ermittelbar: %s", type(exc).__name__)
        ingestor = []
    daemon_check = next((c for c in ingestor if c["name"] == "Ingestor-Daemon"), None)
    if daemon_check and daemon_check["status"] == "critical":
        if dry_run:
            result["daemon_alert"] = True
        elif cache.add("health-alert-daemon", "1", 24 * 3600):
            result["daemon_alert"] = True
            _send_health_mail(
                "daemon",
                "[mandari] Ingestor-Daemon liefert keine Sync-Läufe mehr",
                {"item": daemon_check, "source": None, "admin_url": f"{_site_url()}/admin/monitoring/"},
            )
    return result
