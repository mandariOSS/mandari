# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Wiederkehrende Verwaltungsbefehle als Zeitpläne im Worker (Issue #516) – die frühere Host-Crontab.

Jeder Eintrag ruft ``manage.py <befehl>`` zu denselben Zeiten wie die bisherige Beispiel-Crontab in
``DEPLOYMENT.md`` (und in ``docs/FILE_CACHE.md``), als eigenen Prozess im Worker
(``apps.events.verwaltungsbefehle``). Zeiten in ``TIME_ZONE``. Ein verpasster Termin wird einmal
nachgeholt. Abschalten je Befehl: ``EVENTS_SCHEDULES_DISABLED=befehl:<name>``.

Die Liste steht an einer Stelle, damit sie sich mit einer bestehenden Crontab vergleichen lässt; die
Befehle selbst gehören den Fachmodulen. Auf dem Host bleiben nur Aufgaben des Betriebssystems
(Datensicherung, Journal-Alarm, Neustart ungesunder Container).

Dazu ``postausgang_aufraeumen``: täglich um 03:55 Uhr Zeilen des Postausgangs des Mail-Dienstes nach
ihrer Frist löschen (``apps.common.mail.outbox.purge``, Issue #528).
"""

from __future__ import annotations

from django.conf import settings
from django.tasks import task

from apps.events.schedule import ScheduleRegistry, cron
from apps.events.verwaltungsbefehle import befehl_als_zeitplan


def registrieren(ziel: ScheduleRegistry | None = None) -> None:
    """Registriert die Zeitpläne nach den aktuellen Einstellungen (ohne ``ziel``: Register des Prozesses)."""
    # Erinnerungen und Pflege
    befehl_als_zeitplan("send_session_reminders", crontab="0 7 * * *", zeitgrenze=1800, ziel=ziel)
    befehl_als_zeitplan("send_task_due_reminders", crontab="15 7 * * *", zeitgrenze=1800, ziel=ziel)
    befehl_als_zeitplan("send_question_reminders", crontab="30 7 * * *", zeitgrenze=1800, ziel=ziel)
    # Amtliche Umringe von Bebauungsplänen abrufen und Vorlagen zuordnen (Issue #598)
    befehl_als_zeitplan("sync_plan_boundaries", crontab="50 4 * * *", zeitgrenze=3000, ziel=ziel)
    # Verwaiste Konten nach Frist löschen (Issue #238)
    befehl_als_zeitplan("cleanup_orphaned_accounts", crontab="45 3 * * *", zeitgrenze=1800, ziel=ziel)
    # Abgelaufene Sitzungen löschen (Issue #1091): Django räumt django_session nicht selbst auf
    befehl_als_zeitplan("sitzungen_aufraeumen", crontab="25 4 * * *", zeitgrenze=1800, ziel=ziel)
    # Nutzung des KI-Assistenten nach acht Tagen löschen, keine Fragetexte (Issue #1767)
    befehl_als_zeitplan("chat_nutzung_aufraeumen", crontab="35 4 * * *", zeitgrenze=1800, ziel=ziel)
    # Demo-Organisationen nach ihrer Laufzeit sperren, Daten bleiben (Issue #1406)
    befehl_als_zeitplan("demo_ablauf", crontab="5 * * * *", zeitgrenze=600, ziel=ziel)
    # Vorgemerkte Vernichtungen von Personenschlüsseln nachholen, falls der Schlüsseltresor beim Löschen nicht
    # erreichbar war (Issue #1696, docs/BACKUP.md)
    befehl_als_zeitplan(
        "tresor_abgleich", crontab="17 * * * *", argumente=["--nur-vernichten", "--apply"], zeitgrenze=600, ziel=ziel
    )
    # Änderungsfeed der Ablage nach zwölf Monaten aufräumen; ältere Cursor gelten nicht mehr (Issue #154)
    befehl_als_zeitplan("ablage_feed_aufraeumen", crontab="45 4 * * *", zeitgrenze=1800, ziel=ziel)
    # Rechte aus dem Mandat: begonnene und abgelaufene Besetzungen kurz nach Mitternacht festhalten (Issue #761). Die
    # Rechte selbst folgen bei jedem Abruf aus der Besetzung und brauchen diesen Lauf nicht.
    befehl_als_zeitplan("session_mandatsrechte", crontab="10 0 * * *", zeitgrenze=1800, ziel=ziel)
    # Zahlstand aus dem Finanzverfahren (SAP S/4HANA) zurückmelden: ausgeglichene Belege gelten als ausgezahlt (#593)
    befehl_als_zeitplan("finanzverfahren_abgleich", crontab="20 6 * * *", zeitgrenze=1800, ziel=ziel)
    # Weitergeleitete Anfragen abholen (Issue #1488, Schritt 5); ohne Postfach räumt er nur täglich auf. Die Plattform
    # importiert Work nicht: Der Takt hängt am Postfach-Host, den vollständigen Eingang prüft der Befehl selbst.
    takt = "*/5 * * * *" if getattr(settings, "WORK_ANFRAGEN_IMAP_HOST", "") else "35 4 * * *"
    befehl_als_zeitplan("anfragen_abholen", crontab=takt, zeitgrenze=240, ziel=ziel)

    # Dokument-Cache (docs/FILE_CACHE.md): stündlich die neuesten fehlenden Dateien nachladen. Die
    # Zeitgrenze liegt unter dem Abstand, damit ein abgebrochener Lauf den nächsten nicht sperrt.
    befehl_als_zeitplan("cache_files", crontab="40 * * * *", argumente=["--limit", "400"], zeitgrenze=3000, ziel=ziel)
    # Löschabgleich mit den Quellen (Issue #787): stündlich; Zeitgrenze und Sperre wie bei cache_files
    befehl_als_zeitplan("loeschabgleich", crontab="15 * * * *", zeitgrenze=3000, ziel=ziel)
    # Dokumentablage (Issue #788): verwaiste Inhalte löschen, Zwischenspeicher begrenzen, mit
    # FILE_CACHE_MAX_TOTAL_GB die Obergrenze des Dokument-Caches einhalten (#961). Mit Objektspeicher
    # (und Ablage nach SHA-256) vorher hochladen; den Zwischenspeicher verlassen nur hochgeladene Inhalte.
    ablage = ["--aufraeumen"]
    layout = str(getattr(settings, "FILE_STORE_LAYOUT", "") or "").strip().lower()
    if getattr(settings, "OBJ_ENABLED", False) and layout != "kommune":
        ablage.insert(0, "--hochladen")
    befehl_als_zeitplan("dokumentablage", crontab="50 * * * *", argumente=ablage, zeitgrenze=3000, ziel=ziel)

    # Abos zu Themen und Orten im Bürgerportal (Issue #460): nur, wenn sie eingeschaltet sind. Beide
    # Befehle sind wiederholbar (Benachrichtigung je Abonnent und Vorgang einmal).
    if getattr(settings, "INSIGHT_SUBSCRIPTIONS_ENABLED", False):
        befehl_als_zeitplan("generate_alerts", crontab="45 7 * * *", zeitgrenze=1800, ziel=ziel)
        befehl_als_zeitplan("send_digest", crontab="0 8 * * 1", zeitgrenze=1800, ziel=ziel)

    # Betrieb (Issue #231): Quellen stündlich, Service-Level täglich
    befehl_als_zeitplan("check_source_health", crontab="15 * * * *", zeitgrenze=600, ziel=ziel)
    befehl_als_zeitplan("check_service_levels", crontab="30 6 * * *", zeitgrenze=600, ziel=ziel)
    # Datenabgleich mit den Schnittstellen der Kommunen (Issue #1525): täglich vor dem Prüflauf um 06:15, der die
    # Quellen danach bewertet und alarmiert
    befehl_als_zeitplan("datenabgleich", crontab="5 6 * * *", zeitgrenze=1800, ziel=ziel)
    # Verfügbarkeitsbericht des Vormonats nach REPORTS_ROOT; nur mit Statusseite, sonst endete jeder
    # Lauf mit Fehler
    if getattr(settings, "GATUS_URL", ""):
        befehl_als_zeitplan(
            "availability_report",
            crontab="15 0 1 * *",
            argumente=["--out", f"{settings.REPORTS_ROOT}/"],
            zeitgrenze=600,
            ziel=ziel,
        )

    # Protokollierung (Issue #221): Hash-Ketten täglich prüfen (ein Befund lässt den Auftrag scheitern
    # und erscheint in mandari_tasks_dead), Sicherheitsprotokoll nach Frist löschen, DSGVO-Löschlauf
    befehl_als_zeitplan("verify_audit_chain", crontab="20 4 * * *", zeitgrenze=3000, ziel=ziel)
    befehl_als_zeitplan("purge_security_audit_log", crontab="40 4 * * *", zeitgrenze=1800, ziel=ziel)
    # Anmeldeversuche der Drosselung nach LOGIN_ATTEMPT_RETENTION_DAYS löschen (Issue #366)
    befehl_als_zeitplan("purge_login_attempts", crontab="35 4 * * *", zeitgrenze=1800, ziel=ziel)
    befehl_als_zeitplan("session_privacy_purge", crontab="0 5 1 * *", zeitgrenze=3000, ziel=ziel)
    # OpenID-Connect-Anbieter (Issue #1206): abgelaufene Tokens, widerrufene Refresh-Tokens nach ihrer Frist und
    # abgelaufene Codes löschen (Befehl der Bibliothek django-oauth-toolkit); nur bei eingeschaltetem Anbieter
    if getattr(settings, "OIDC_PROVIDER_ENABLED", False):
        befehl_als_zeitplan("cleartokens", crontab="15 4 * * *", zeitgrenze=1800, ziel=ziel)
    # Prüfprotokoll je Token (Issue #1591) nach Frist löschen; immer, damit nach dem Abschalten nichts liegen bleibt
    befehl_als_zeitplan("oidc_zugriffe_aufraeumen", crontab="17 4 * * *", zeitgrenze=1800, ziel=ziel)
    # Profil Einreichung (Issue #1228): nicht eingereichte Anlagen nach ihrem Ablauf löschen, in allen Mandanten.
    # Immer, damit nach dem Abschalten des Anbieters nichts liegen bleibt.
    befehl_als_zeitplan("einreichung_aufraeumen", crontab="25 * * * *", zeitgrenze=1500, ziel=ziel)

    # Sitzungsmappen (Issue #218): Anforderungen aus der Oberfläche minütlich abarbeiten
    befehl_als_zeitplan(
        "build_meeting_packages",
        minuten=1,
        argumente=["--limit", "5", "--max-seconds", "240"],
        zeitgrenze=300,
        ziel=ziel,
    )


registrieren()


@cron("55 3 * * *")
@task
def postausgang_aufraeumen() -> int:
    """Löscht Zeilen des Postausgangs nach ihrer Frist (versendet 14, fehlgeschlagen 90 Tage)."""
    from apps.common.mail.outbox import purge

    return purge()
