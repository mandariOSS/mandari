#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# =============================================================================
# Überwachung der Backups (stündlich per Cron auf dem Host, als root)
# =============================================================================
# Meldet per Mail über den mandari-Container (SMTP aus den Systemeinstellungen):
#   - Backup-Container läuft nicht
#   - letzte Sicherung endete mit Fehler
#   - letzte erfolgreiche Sicherung älter als BACKUP_MAX_AGE_HOURS
#   - Integritätsprüfung oder Wiederherstellungstest fehlgeschlagen
#   - mit BACKUP_PITR=1: WAL-Empfang steht, Slot staut WAL, Basissicherung älter als
#     BACKUP_PITR_BASE_MAX_AGE_HOURS, WAL-Übertragung überfällig (WAL-Archiv steht; mit
#     BACKUP_PITR_ZIEL=s3 schon nach 30 Minuten), WAL-Kette unterbrochen
# Solange ein Problem besteht, höchstens eine Mail je 6 Stunden.
#
#   scripts/backup-watchdog.sh          # prüfen (Exit 1 bei Problemen)
#   scripts/backup-watchdog.sh --test   # Testmail senden
# =============================================================================
set -uo pipefail

BACKUP_DIR="${BACKUP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"

env_value() {
    grep -E "^$1=" "$BACKUP_DIR/.env" 2>/dev/null | head -1 | cut -d= -f2- | sed -E 's/^"(.*)"$/\1/'
}

STATUS_DIR="$(env_value BACKUP_STATUS_DIR)"
STATUS_DIR="${STATUS_DIR:-./status}"
case "$STATUS_DIR" in
    /*) ;;
    *) STATUS_DIR="$BACKUP_DIR/${STATUS_DIR#./}" ;;
esac
MAX_AGE_HOURS="$(env_value BACKUP_MAX_AGE_HOURS)"; MAX_AGE_HOURS="${MAX_AGE_HOURS:-26}"
ALERT_TO="$(env_value BACKUP_ALERT_TO)"
MAIL_CONTAINER="$(env_value BACKUP_MAIL_CONTAINER)"; MAIL_CONTAINER="${MAIL_CONTAINER:-mandari}"
BACKUP_CONTAINER="$(env_value BACKUP_COMPOSE_PROJECT)"; BACKUP_CONTAINER="${BACKUP_CONTAINER:-mandari-backup}"
HOST_LABEL="$(env_value BACKUP_HOSTNAME)"; HOST_LABEL="${HOST_LABEL:-$(hostname)}"
ALERT_STAMP="$STATUS_DIR/.alert-sent"

mkdir -p "$STATUS_DIR"

send_mail() {
    local subject="$1" body="$2"
    if [ -z "$ALERT_TO" ]; then
        echo "BACKUP_ALERT_TO ist nicht gesetzt – keine Mail versendet" >&2
        return 1
    fi
    docker exec -e ALERT_SUBJECT="$subject" -e ALERT_BODY="$body" -e ALERT_TO="$ALERT_TO" "$MAIL_CONTAINER" \
        python manage.py shell -c "import os
from django.core.mail import send_mail
send_mail(os.environ['ALERT_SUBJECT'], os.environ['ALERT_BODY'], None,
          [a.strip() for a in os.environ['ALERT_TO'].split(',') if a.strip()])" >/dev/null 2>&1
}

if [ "${1:-}" = "--test" ]; then
    if send_mail "[$HOST_LABEL] Backup-Überwachung: Testmail" \
        "Die Backup-Überwachung auf $HOST_LABEL kann Mails versenden. Es ist keine Aktion nötig."; then
        echo "Testmail an $ALERT_TO versendet"
        exit 0
    fi
    echo "Testmail fehlgeschlagen" >&2
    exit 1
fi

now=$(date +%s)
problems=()

running=$(docker inspect -f '{{.State.Running}}' "$BACKUP_CONTAINER" 2>/dev/null || echo "nicht vorhanden")
[ "$running" = "true" ] || problems+=("Der Backup-Container $BACKUP_CONTAINER läuft nicht (Status: $running).")

if [ -f "$STATUS_DIR/last_success" ]; then
    age=$(( (now - $(stat -c %Y "$STATUS_DIR/last_success")) / 3600 ))
    if [ "$age" -ge "$MAX_AGE_HOURS" ]; then
        problems+=("Die letzte erfolgreiche Sicherung ist $age Stunden alt ($(cat "$STATUS_DIR/last_success")).")
    fi
else
    [ -f "$STATUS_DIR/.installed" ] || touch "$STATUS_DIR/.installed"
    age=$(( (now - $(stat -c %Y "$STATUS_DIR/.installed")) / 3600 ))
    if [ "$age" -ge "$MAX_AGE_HOURS" ]; then
        problems+=("Seit der Einrichtung vor $age Stunden gab es keine erfolgreiche Sicherung.")
    fi
fi

if [ -s "$STATUS_DIR/last_error" ] &&
    { [ ! -f "$STATUS_DIR/last_success" ] || [ "$STATUS_DIR/last_error" -nt "$STATUS_DIR/last_success" ]; }; then
    problems+=("Die letzte Sicherung endete mit einem Fehler: $(head -c 1500 "$STATUS_DIR/last_error")")
fi

for marker in check_failed restore_test_failed; do
    if [ -s "$STATUS_DIR/$marker" ]; then
        case "$marker" in
            check_failed) what="Die letzte Integritätsprüfung ist fehlgeschlagen" ;;
            *) what="Der letzte Wiederherstellungstest ist fehlgeschlagen" ;;
        esac
        problems+=("$what: $(head -c 1500 "$STATUS_DIR/$marker")")
    fi
done

# Wiederherstellung auf einen Zeitpunkt (nur mit BACKUP_PITR=1): WAL-Empfang, Slot,
# Basissicherung und WAL-Übertragung. Den Zustand von Empfang und Slot schreibt der
# Container mit jeder WAL-Übertragung in die Statusdateien.
if [ "$(env_value BACKUP_PITR)" = 1 ]; then
    base_max_hours="$(env_value BACKUP_PITR_BASE_MAX_AGE_HOURS)"; base_max_hours="${base_max_hours:-26}"
    # Mit S3 wird jede Minute übertragen, unabhängig von den restic-Läufen
    if [ "$(env_value BACKUP_PITR_ZIEL)" = s3 ]; then
        wal_target="nach S3"
        wal_max_minutes="$(env_value BACKUP_PITR_WAL_MAX_AGE_MINUTES)"; wal_max_minutes="${wal_max_minutes:-30}"
    else
        wal_target="in die Repositorys"
        wal_max_minutes="$(env_value BACKUP_PITR_WAL_MAX_AGE_MINUTES)"; wal_max_minutes="${wal_max_minutes:-90}"
    fi
    [ -f "$STATUS_DIR/.pitr-installed" ] || touch "$STATUS_DIR/.pitr-installed"

    # Alter in Minuten; ohne die Datei zählt die Zeit seit dem Einschalten
    pitr_age() {
        local file="$STATUS_DIR/$1"
        [ -f "$file" ] || file="$STATUS_DIR/.pitr-installed"
        echo $(( (now - $(stat -c %Y "$file")) / 60 ))
    }
    pitr_error_after() {
        [ -s "$STATUS_DIR/$1" ] && { [ ! -f "$STATUS_DIR/$2" ] || [ "$STATUS_DIR/$1" -nt "$STATUS_DIR/$2" ]; }
    }

    if [ -s "$STATUS_DIR/pitr_empfang_failed" ]; then
        problems+=("PITR: $(head -c 1500 "$STATUS_DIR/pitr_empfang_failed")")
    elif [ "$(pitr_age pitr_empfang_ok)" -ge "$wal_max_minutes" ]; then
        problems+=("PITR: Der Zustand des WAL-Empfangs wurde seit $(pitr_age pitr_empfang_ok) Minuten nicht geprüft (läuft der Zeitplan im Container? Prüfen: docker exec $BACKUP_CONTAINER mandari-backup pitr-status).")
    fi

    age=$(pitr_age pitr_basis_last_success)
    if [ "$age" -ge $((base_max_hours * 60)) ]; then
        if [ -f "$STATUS_DIR/pitr_basis_last_success" ]; then
            problems+=("PITR: Die jüngste Basissicherung ist $((age / 60)) Stunden alt ($(cat "$STATUS_DIR/pitr_basis_last_success")).")
        else
            problems+=("PITR: Seit dem Einschalten vor $((age / 60)) Stunden gab es keine Basissicherung.")
        fi
    fi
    if pitr_error_after pitr_basis_last_error pitr_basis_last_success; then
        problems+=("PITR: Die letzte Basissicherung endete mit einem Fehler: $(head -c 1500 "$STATUS_DIR/pitr_basis_last_error")")
    fi

    age=$(pitr_age pitr_wal_last_success)
    if [ "$age" -ge "$wal_max_minutes" ]; then
        problems+=("PITR: Das WAL-Archiv steht: Das WAL wurde seit $age Minuten nicht $wal_target übertragen.")
    fi
    if pitr_error_after pitr_wal_last_error pitr_wal_last_success; then
        problems+=("PITR: Die letzte WAL-Übertragung endete mit einem Fehler: $(head -c 1500 "$STATUS_DIR/pitr_wal_last_error")")
    fi

    # Eine unterbrochene WAL-Kette lässt sich nicht beheben, nur wissen: einen Tag lang melden
    if [ -s "$STATUS_DIR/pitr_kette_unterbrochen" ] && [ "$(pitr_age pitr_kette_unterbrochen)" -lt 1440 ]; then
        problems+=("PITR: $(head -c 1500 "$STATUS_DIR/pitr_kette_unterbrochen")")
    fi
fi

if [ ${#problems[@]} -eq 0 ]; then
    rm -f "$ALERT_STAMP"
    exit 0
fi

printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${problems[@]}"

if [ -f "$ALERT_STAMP" ] && [ $(( now - $(stat -c %Y "$ALERT_STAMP") )) -lt 21600 ]; then
    exit 1
fi

body="$(printf '%s\n\n' "${problems[@]}")
Prüfen:
  docker logs --tail 200 $BACKUP_CONTAINER
  docker exec $BACKUP_CONTAINER mandari-backup snapshots
  ls -la $STATUS_DIR

Anleitung: docs/BACKUP.md im mandari-Repository."

if send_mail "[$HOST_LABEL] Backup-Warnung" "$body"; then
    touch "$ALERT_STAMP"
else
    echo "Mailversand fehlgeschlagen" >&2
fi
exit 1
