#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# =============================================================================
# Sicherung des Schlüsseltresors (Issue #1696, docs/adr/20261202-personenschluessel-tresor.md)
# =============================================================================
#   tresor-sicherung cron      Zeitplan setzen, crond im Vordergrund (Standard des Containers)
#   tresor-sicherung init      restic-Repositorys anlegen
#   tresor-sicherung run       Dump, in alle Repositorys sichern, Schlüssel als gesichert markieren, Frist anwenden
#   tresor-sicherung check     restic check aller Repositorys (ein zufälliges Viertel der Daten)
#   tresor-sicherung status    letzte Sicherung und Fehler
#
# Ein Lauf markiert nur dann Schlüssel als „gesichert“, wenn der Dump in ALLEN Repositorys angekommen ist, und nur
# Schlüssel, die mindestens 5 Minuten vor Beginn des Dumps erzeugt wurden.
#
# Bremse: Hat der Tresor weniger als halb so viele Schlüssel wie beim letzten Erfolg (falsche oder leere Platte,
# leere Datenbank), wird er zwar gesichert, aber die Frist wird nicht angewandt und nichts markiert – die guten Stände
# bleiben, bis jemand nachsieht. Ist der Rückgang gewollt: einmal mit TRESOR_RUECKGANG_ERLAUBT=1 laufen lassen.
#
# Ausgegeben werden nur Anzahlen.
# =============================================================================
set -euo pipefail

# busybox-crond gibt die Container-Umgebung nicht an Jobs weiter: cmd_cron legt sie ab, hier wird sie geladen
ENV_DATEI=/run/tresor-sicherung.env
if [ -z "${RESTIC_REPO_1:-}" ] && [ -f "$ENV_DATEI" ]; then
    # shellcheck disable=SC1090
    . "$ENV_DATEI"
fi

STATUS_DIR="${TRESOR_STATUS_DIR:-/status}"
WORK_DIR="${TRESOR_WORK_DIR:-/work}"
KEEP_WITHIN="${TRESOR_KEEP_WITHIN:-7d}"
LOCK="$WORK_DIR/.lock"
DB="${TRESOR_PG_DB:-tresor}"

log() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }

repo_numbers() {
    local n
    for n in 1 2; do
        local var="RESTIC_REPO_$n"
        if [ -n "${!var:-}" ]; then echo "$n"; fi
    done
}

repo() {
    local n="$1"
    shift
    local var="RESTIC_REPO_$n"
    restic -r "${!var}" "$@"
}

fehler() {
    log "FEHLER: $*"
    printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" > "$STATUS_DIR/last_error"
    exit 1
}

sperren() {
    # Läufe und Prüfung schließen sich aus (restic sperrt das Repository sonst gegenseitig)
    mkdir -p "$STATUS_DIR" "$WORK_DIR"
    exec 9> "$LOCK"
    # busybox-flock kennt kein -w: bis zur Grenze in Schritten zu 5 Sekunden erneut versuchen
    local warten="${1:-0}" gewartet=0
    until flock -n 9; do
        if [ "$gewartet" -ge "$warten" ]; then
            log "Ein Lauf ist schon aktiv – übersprungen"
            exit 75
        fi
        sleep 5
        gewartet=$((gewartet + 5))
    done
}

cmd_cron() {
    (
        umask 077
        export -p | grep -E '^declare -x (RESTIC_|TRESOR_|PG|TZ=)' > "$ENV_DATEI"
    )
    cat > /etc/crontabs/root <<EOF
${TRESOR_CRON:-*/15 * * * *} /usr/local/bin/tresor-sicherung run > /proc/1/fd/1 2>&1
${TRESOR_CHECK_CRON:-52 6 * * 0} /usr/local/bin/tresor-sicherung check > /proc/1/fd/1 2>&1
EOF
    echo "tresor-sicherung: $(restic version | cut -d' ' -f1-2), $(pg_dump --version), Frist $KEEP_WITHIN"
    sed 's/^/  /' /etc/crontabs/root
    exec crond -f -l 8
}

cmd_init() {
    local n
    for n in $(repo_numbers); do
        if repo "$n" cat config > /dev/null 2>&1; then
            log "Repository $n besteht schon"
        else
            repo "$n" init
        fi
    done
}

cmd_run() {
    sperren 0
    [ -n "$(repo_numbers)" ] || fehler "Kein Repository eingestellt (RESTIC_REPO_1)"

    local beginn n anzahl vorher rueckgang="" gescheitert="" frist_gescheitert="" markiert=0
    beginn="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    dump="$WORK_DIR/tresor.dump"
    # Der Dump bleibt nie liegen, auch nicht nach einem Fehler
    trap 'rm -f "$dump" "$dump.neu"' EXIT
    pg_dump -Fc -d "$DB" -f "$dump.neu" || fehler "pg_dump gescheitert"
    mv "$dump.neu" "$dump"

    anzahl="$(psql -X -At -d "$DB" -c "SELECT count(*) FROM tresor_personenschluessel")" ||
        fehler "Zählen der Schlüssel gescheitert (Tabellen angelegt? migrate --database tresor)"
    vorher="$(cat "$STATUS_DIR/last_count" 2>/dev/null || echo 0)"
    if [ "$vorher" -gt 0 ] && [ $((anzahl * 2)) -lt "$vorher" ] && [ "${TRESOR_RUECKGANG_ERLAUBT:-0}" != 1 ]; then
        rueckgang=1
    fi

    # Alle Repositorys versuchen, auch wenn eines scheitert
    for n in $(repo_numbers); do
        repo "$n" backup --quiet --tag tresor --host tresor "$dump" || gescheitert="$gescheitert $n"
    done
    rm -f "$dump"

    # Erst wenn der Dump überall angekommen ist: Schlüssel bis 5 Minuten vor Beginn als gesichert markieren
    if [ -z "$gescheitert" ] && [ -z "$rueckgang" ]; then
        markiert="$(psql -X -At -d "$DB" -c "WITH m AS (UPDATE tresor_personenschluessel SET gesichert = true \
            WHERE NOT gesichert AND erzeugt_am <= TIMESTAMPTZ '$beginn' - INTERVAL '5 minutes' RETURNING 1) \
            SELECT count(*) FROM m")" || fehler "Markieren der gesicherten Schlüssel gescheitert"
    fi

    # Frist: über alle Stände des Repositorys (nicht je Pfad oder Host), ohne ungenutzte Reste
    if [ -z "$rueckgang" ]; then
        for n in $(repo_numbers); do
            case " $gescheitert " in *" $n "*) continue ;; esac
            repo "$n" forget --quiet --tag tresor --group-by '' --keep-within "$KEEP_WITHIN" \
                --prune --max-unused 0 || frist_gescheitert="$frist_gescheitert $n"
        done
    fi

    [ -z "$rueckgang" ] || fehler "Tresor geschrumpft ($vorher → $anzahl Schlüssel): gesichert, aber ohne Frist und \
ohne Markierung. Prüfen; ist der Rückgang gewollt, einmal mit TRESOR_RUECKGANG_ERLAUBT=1 laufen lassen."
    [ -z "$gescheitert" ] || fehler "Sicherung in Repository$gescheitert gescheitert, nichts markiert"
    [ -z "$frist_gescheitert" ] || fehler "Frist in Repository$frist_gescheitert gescheitert"

    echo "$anzahl" > "$STATUS_DIR/last_count"
    date -u +%Y-%m-%dT%H:%M:%SZ > "$STATUS_DIR/last_success"
    rm -f "$STATUS_DIR/last_error"
    log "Tresor gesichert (Beginn $beginn, $anzahl Schlüssel), als gesichert markiert: $markiert"
}

cmd_check() {
    sperren 900
    local n gescheitert=""
    for n in $(repo_numbers); do
        repo "$n" check --read-data-subset=25% || gescheitert="$gescheitert $n"
    done
    [ -z "$gescheitert" ] || fehler "Prüfung von Repository$gescheitert gescheitert"
    date -u +%Y-%m-%dT%H:%M:%SZ > "$STATUS_DIR/check_ok"
}

cmd_status() {
    echo "Letzte Sicherung: $(cat "$STATUS_DIR/last_success" 2>/dev/null || echo keine)"
    if [ -f "$STATUS_DIR/last_error" ]; then
        echo "Letzter Fehler:   $(cat "$STATUS_DIR/last_error")"
    fi
    psql -X -At -d "$DB" -c "SELECT 'vergeben ' || count(*) FILTER (WHERE vergeben_am IS NOT NULL) \
        || ', Vorrat ' || count(*) FILTER (WHERE vergeben_am IS NULL) \
        || ', davon gesichert ' || count(*) FILTER (WHERE vergeben_am IS NULL AND gesichert) \
        FROM tresor_personenschluessel" || true
}

case "${1:-cron}" in
    cron) cmd_cron ;;
    init) cmd_init ;;
    run) cmd_run ;;
    check) cmd_check ;;
    status) cmd_status ;;
    *)
        echo "Unbekannt: $1 (cron, init, run, check, status)" >&2
        exit 2
        ;;
esac
