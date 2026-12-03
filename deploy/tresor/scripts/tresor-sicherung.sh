#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# =============================================================================
# Sicherung des Schlüsseltresors (Issue #1696, docs/adr/20261202-personenschluessel-tresor.md)
# =============================================================================
#   tresor-sicherung cron      Zeitplan setzen, crond im Vordergrund (Standard des Containers)
#   tresor-sicherung init      restic-Repositorys anlegen
#   tresor-sicherung run       Dump, in alle Repositorys sichern, Frist anwenden, Schlüssel als gesichert markieren
#   tresor-sicherung check     restic check aller Repositorys
#   tresor-sicherung status    letzte Sicherung und Fehler
#
# Ein Lauf markiert nur dann Schlüssel als „gesichert“, wenn der Dump in ALLEN Repositorys angekommen ist, und nur
# Schlüssel, die mindestens 5 Minuten vor Beginn des Dumps erzeugt wurden. Ausgegeben werden nur Anzahlen.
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

cmd_cron() {
    (
        umask 077
        export -p | grep -E '^declare -x (RESTIC_|TRESOR_|PG|TZ=)' > "$ENV_DATEI"
    )
    cat > /etc/crontabs/root <<EOF
${TRESOR_CRON:-*/15 * * * *} /usr/local/bin/tresor-sicherung run > /proc/1/fd/1 2>&1
${TRESOR_CHECK_CRON:-45 6 * * 0} /usr/local/bin/tresor-sicherung check > /proc/1/fd/1 2>&1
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
    mkdir -p "$STATUS_DIR" "$WORK_DIR"
    exec 9> "$LOCK"
    if ! flock -n 9; then
        log "Ein Lauf ist schon aktiv – übersprungen"
        exit 75
    fi
    [ -n "$(repo_numbers)" ] || fehler "Kein Repository eingestellt (RESTIC_REPO_1)"

    local beginn n
    beginn="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    dump="$WORK_DIR/tresor.dump"
    # Der Dump bleibt nie liegen, auch nicht nach einem Fehler
    trap 'rm -f "$dump" "$dump.neu"' EXIT
    pg_dump -Fc -d "$DB" -f "$dump.neu" || fehler "pg_dump gescheitert"
    mv "$dump.neu" "$dump"

    for n in $(repo_numbers); do
        repo "$n" backup --quiet --tag tresor --host tresor "$dump" || fehler "Sicherung in Repository $n gescheitert"
        repo "$n" forget --quiet --tag tresor --keep-within "$KEEP_WITHIN" --prune || fehler "Frist in Repository $n gescheitert"
    done
    rm -f "$dump"

    # Erst wenn der Dump überall angekommen ist: Schlüssel bis 5 Minuten vor Beginn als gesichert markieren
    local markiert
    markiert="$(psql -X -At -d "$DB" -c "WITH m AS (UPDATE tresor_personenschluessel SET gesichert = true \
        WHERE NOT gesichert AND erzeugt_am <= TIMESTAMPTZ '$beginn' - INTERVAL '5 minutes' RETURNING 1) \
        SELECT count(*) FROM m")" || fehler "Markieren der gesicherten Schlüssel gescheitert"
    date -u +%Y-%m-%dT%H:%M:%SZ > "$STATUS_DIR/last_success"
    rm -f "$STATUS_DIR/last_error"
    log "Tresor gesichert (Beginn $beginn), als gesichert markiert: $markiert"
}

cmd_check() {
    local n
    for n in $(repo_numbers); do
        if repo "$n" check --read-data-subset=1/4; then
            date -u +%Y-%m-%dT%H:%M:%SZ > "$STATUS_DIR/check_ok"
        else
            fehler "Prüfung von Repository $n gescheitert"
        fi
    done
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
