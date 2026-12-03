#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# =============================================================================
# Rundlauf des Schlüsseltresors (CI, Issue #1696)
# =============================================================================
# Startet den Stack aus docker-compose.yml mit zwei lokalen restic-Repositorys und prüft:
#   - tresor-db läuft ohne WAL-Archiv und ohne Replikation (wal_level=minimal)
#   - fehlt das Verzeichnis des eigenen Datenträgers, startet tresor-db nicht (kein leerer Tresor)
#   - ein Lauf sichert in beide Repositorys, markiert nur Schlüssel, die mindestens 5 Minuten vor dem Dump
#     erzeugt wurden, und lässt keinen Dump im Arbeitsverzeichnis zurück
#   - scheitert ein Repository, wird nichts markiert, der Fehler steht in der Statusdatei, der Dump ist weg
#   - die Frist entfernt ältere Stände aus beiden Repositorys
#   - Zurückspielen: Ein vernichteter Schlüssel steckt im neuesten Stand nicht mehr, im älteren noch
#   - Cron-Betrieb: crond als Prozess 1, Zeitpläne gesetzt, Jobs finden die Umgebung ohne Container-Umgebung
#
# Braucht Docker mit Compose und sudo (Dateien der Container gehören root bzw. postgres).
# Angelegt und am Ende entfernt werden nur Container, Netz und Dateien mit dem Namen tresorci sowie
# deploy/tresor/.env; mit vorhandener .env bricht der Lauf ab.
# =============================================================================
set -euo pipefail

STACK=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
NET=tresorci
PROJECT=tresorci
DB="$PROJECT-db"
T=$(mktemp -d)

step() { printf '\n=== %s\n' "$*"; }
fail() {
    printf '\nFEHLER: %s\n' "$*" >&2
    exit 1
}

dc() { docker compose --project-directory "$STACK" -f "$STACK/docker-compose.yml" -f "$T/ci.yml" "$@"; }
sicherung() { dc run --rm -T tresor-sicherung "$@"; }
sql() { docker exec -i "$DB" psql -X -v ON_ERROR_STOP=1 -U tresor -d tresor -Atc "$1"; }
# Anzahl der Stände mit Tag tresor (wahlweise nur mit diesem Pfad)
snapshots() { sicherung_sh "restic -r /repos/$1 snapshots --tag tresor ${2:+--path $2} --json | grep -o '\"short_id\"' | wc -l"; }
sicherung_sh() { dc run --rm -T --entrypoint sh tresor-sicherung -c "$1"; }

wait_for() {
    local limit="$1" what="$2" waited=0
    shift 2
    until "$@" >/dev/null 2>&1; do
        waited=$((waited + 1))
        [ "$waited" -lt "$limit" ] || fail "Zeit abgelaufen ($limit s): $what"
        sleep 1
    done
}

cleanup() {
    local rc=$?
    if [ "$rc" -ne 0 ]; then
        echo "----- Protokolle"
        dc logs --no-color --tail 100 2>/dev/null || true
        echo "----- Statusdateien"
        sudo sh -c "tail -n +1 '$T'/status/* 2>/dev/null" || true
    fi
    dc down --volumes --remove-orphans >/dev/null 2>&1 || true
    docker network rm "$NET" >/dev/null 2>&1 || true
    rm -f "$STACK/.env"
    sudo rm -rf "$T"
    exit "$rc"
}

[ ! -e "$STACK/.env" ] || fail "$STACK/.env ist vorhanden – dieser Lauf gehört nicht in eine eingerichtete Installation"
trap cleanup EXIT

# -----------------------------------------------------------------------------
step "Umgebung: Stack mit lokalen Repositorys"
mkdir -p "$T"/ssh "$T"/secrets "$T"/status "$T"/repos "$T"/platte
openssl rand -hex 24 > "$T/secrets/restic_password"
cat > "$STACK/.env" <<EOF
TRESOR_COMPOSE_PROJECT=$PROJECT
MANDARI_NETZWERK=$NET
TRESOR_PG_USER=tresor
TRESOR_PG_PASSWORD=$(openssl rand -hex 24)
TRESOR_PG_DB=tresor
TRESOR_DATEN_DIR=$T/platte/daten
TRESOR_ARBEIT_DIR=$T/platte/arbeit
TRESOR_RESTIC_REPO_1=/repos/eins
TRESOR_RESTIC_REPO_2=/repos/zwei
TRESOR_CRON="0 0 1 1 *"
TRESOR_CHECK_CRON="0 0 1 1 *"
TRESOR_TZ=Europe/Berlin
TRESOR_KEEP_WITHIN=7d
TRESOR_SSH_DIR=$T/ssh
TRESOR_PASSWORD_FILE=$T/secrets/restic_password
TRESOR_STATUS_DIR=$T/status
EOF
cat > "$T/ci.yml" <<EOF
services:
  tresor-sicherung:
    volumes:
      - $T/repos:/repos
EOF
docker network create "$NET" >/dev/null
dc build --quiet

# -----------------------------------------------------------------------------
step "Ohne eingehängten Datenträger startet tresor-db nicht"
if dc up -d tresor-db >/dev/null 2>&1; then
    fail "tresor-db startete ohne das Verzeichnis des Datenträgers"
fi
[ ! -e "$T/platte/daten" ] || fail "Compose hat das Datenverzeichnis angelegt"
echo "  abgelehnt, nichts angelegt"
dc down >/dev/null 2>&1 || true
mkdir -p "$T/platte/daten" "$T/platte/arbeit"

# -----------------------------------------------------------------------------
step "tresor-db ohne WAL-Archiv"
dc up -d tresor-db
wait_for 90 "tresor-db bereit" docker exec "$DB" pg_isready -h 127.0.0.1 -U tresor -d tresor
[ "$(sql 'show wal_level')" = minimal ] || fail "wal_level ist nicht minimal"
[ "$(sql 'show archive_mode')" = off ] || fail "archive_mode ist nicht off"
[ "$(sql 'show max_wal_senders')" = 0 ] || fail "max_wal_senders ist nicht 0"
echo "  wal_level=minimal, archive_mode=off, max_wal_senders=0"

# Tabelle wie apps/tresor/migrations/0001_tresor.py (nur die Spalten, die die Sicherung nutzt)
sql "create table tresor_personenschluessel (
        id uuid primary key, eingepackt bytea not null, erzeugt_am timestamptz not null,
        gesichert boolean not null default false, vergeben_am timestamptz null);
     insert into tresor_personenschluessel (id, eingepackt, erzeugt_am) values
        ('00000000-0000-0000-0000-00000000000a', 'alt', now() - interval '1 hour'),
        ('00000000-0000-0000-0000-00000000000b', 'neu', now())" >/dev/null

sicherung init
[ "$(sicherung init | grep -c "besteht schon")" = 2 ] || fail "init ist nicht wiederholbar"

# -----------------------------------------------------------------------------
step "Lauf: beide Repositorys, Markierung mit Abstand, kein Dump bleibt liegen"
sicherung run
[ "$(snapshots eins)" = 1 ] || fail "Repository eins: kein Stand"
[ "$(snapshots zwei)" = 1 ] || fail "Repository zwei: kein Stand"
[ "$(sql "select string_agg(right(id::text, 1) || '=' || gesichert, ',' order by id) from tresor_personenschluessel")" \
    = "a=true,b=false" ] || fail "Markierung falsch: $(sql 'select id, gesichert from tresor_personenschluessel')"
[ -z "$(sudo ls -A "$T/platte/arbeit" | grep -v '^\.lock$' || true)" ] || fail "Im Arbeitsverzeichnis liegt noch etwas"
sudo test -s "$T/status/last_success" || fail "last_success fehlt"
echo "  gesichert, nur der ältere Schlüssel markiert, Arbeitsverzeichnis leer"

# -----------------------------------------------------------------------------
step "Ein Repository scheitert: nichts markiert, Fehler vermerkt, Dump weg"
sql "insert into tresor_personenschluessel (id, eingepackt, erzeugt_am) values
        ('00000000-0000-0000-0000-00000000000c', 'mittel', now() - interval '1 hour')" >/dev/null
if dc run --rm -T -e RESTIC_REPO_2=/repos/fehlt tresor-sicherung run; then
    fail "Lauf mit fehlendem Repository meldete Erfolg"
fi
[ "$(sql "select gesichert from tresor_personenschluessel where id::text like '%c'")" = f ] ||
    fail "Schlüssel trotz gescheiterter Sicherung markiert"
sudo test -s "$T/status/last_error" || fail "last_error fehlt"
[ -z "$(sudo ls -A "$T/platte/arbeit" | grep -v '^\.lock$' || true)" ] || fail "Dump nach Fehler liegen geblieben"
# Repository eins kam vor dem Fehler dran und hat den Stand; markiert wird erst, wenn alle ihn haben
[ "$(snapshots eins)" = 2 ] && [ "$(snapshots zwei)" = 1 ] || fail "Stände nach dem Fehler: $(snapshots eins)/$(snapshots zwei)"
echo "  nichts markiert, Fehler vermerkt, Arbeitsverzeichnis leer"

# -----------------------------------------------------------------------------
step "Frist: ältere Stände verschwinden aus beiden Repositorys"
for repo in eins zwei; do
    sicherung_sh "echo alt > /tmp/alt && restic -r /repos/$repo backup --quiet --tag tresor --host tresor \
        --time '$(date -u -d '-30 days' '+%Y-%m-%d %H:%M:%S')' /tmp/alt"
done
[ "$(snapshots eins /tmp/alt)" = 1 ] && [ "$(snapshots zwei /tmp/alt)" = 1 ] || fail "alter Stand nicht angelegt"
sql "delete from tresor_personenschluessel where id::text like '%a'" >/dev/null # Schlüssel a vernichtet
sicherung run
for repo in eins zwei; do
    [ "$(snapshots $repo /tmp/alt)" = 0 ] || fail "Repository $repo: der 30 Tage alte Stand ist noch da"
done
[ "$(snapshots eins)" = 3 ] && [ "$(snapshots zwei)" = 2 ] || fail "Stände nach der Frist: $(snapshots eins)/$(snapshots zwei)"
sudo test ! -e "$T/status/last_error" || fail "last_error nach erfolgreichem Lauf nicht entfernt"
echo "  der 30 Tage alte Stand ist weg, die jüngeren bleiben"

# -----------------------------------------------------------------------------
step "Zurückspielen: neuester Stand ohne den vernichteten Schlüssel, älterer mit"
zurueckspielen() {
    sicherung_sh "set -e; rm -rf /work/zurueck; restic -r /repos/$1 restore $2 --tag tresor --target /work/zurueck --quiet
        pg_restore --clean --if-exists --no-owner -d tresor /work/zurueck/work/tresor.dump; rm -rf /work/zurueck"
}
zurueckspielen zwei latest
[ "$(sql "select string_agg(right(id::text, 1), ',' order by id) from tresor_personenschluessel")" = "b,c" ] ||
    fail "neuester Stand: $(sql 'select id from tresor_personenschluessel')"
erster=$(sicherung_sh "restic -r /repos/eins snapshots --tag tresor --path /work/tresor.dump --json" |
    grep -o '"short_id":"[0-9a-f]*"' | sed -n 1p | cut -d'"' -f4)
[ -n "$erster" ] || fail "erster Stand nicht gefunden"
zurueckspielen eins "$erster"
[ "$(sql "select string_agg(right(id::text, 1), ',' order by id) from tresor_personenschluessel")" = "a,b" ] ||
    fail "erster Stand: $(sql 'select id from tresor_personenschluessel')"
echo "  neuester Stand: b,c (a vernichtet); erster Stand: a,b"

# -----------------------------------------------------------------------------
step "Bremse: geschrumpfter Tresor wird gesichert, aber ohne Frist und Markierung"
# Beim letzten Erfolg waren es 2 Schlüssel; ein leerer Tresor ist verdächtig
sql "delete from tresor_personenschluessel" >/dev/null
vorher_eins=$(snapshots eins)
if sicherung run; then
    fail "Lauf mit leerem Tresor meldete Erfolg"
fi
sudo grep -q "geschrumpft" "$T/status/last_error" || fail "Bremse nicht vermerkt"
[ "$(snapshots eins)" = $((vorher_eins + 1)) ] || fail "Der geschrumpfte Stand wurde nicht gesichert"
dc run --rm -T -e TRESOR_RUECKGANG_ERLAUBT=1 tresor-sicherung run || fail "Gewollter Rückgang nicht durchgelassen"
[ "$(sudo cat "$T/status/last_count")" = 0 ] || fail "last_count nicht nachgeführt"
echo "  gebremst, gesichert, mit TRESOR_RUECKGANG_ERLAUBT=1 durchgelassen"

# -----------------------------------------------------------------------------
step "Cron-Betrieb"
dc up -d tresor-sicherung
wait_for 30 "crond als Prozess 1" dc exec -T tresor-sicherung sh -c 'grep -q crond /proc/1/cmdline'
zeitplan=$(dc exec -T tresor-sicherung cat /etc/crontabs/root)
[[ "$zeitplan" == *"tresor-sicherung run"* ]] || fail "Zeitplan fehlt: $zeitplan"
# Wie ein Cron-Job: ohne die Umgebung des Containers
stand=$(dc exec -T tresor-sicherung env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    /usr/local/bin/tresor-sicherung status)
[[ "$stand" == *"Vorrat"* ]] || fail "status findet die Umgebung nicht: $stand"
echo "  crond läuft, Zeitpläne gesetzt, Jobs finden die Umgebung"

# -----------------------------------------------------------------------------
step "Wächter"
waechter() { sudo env TRESOR_DIR="$STACK" bash "$STACK/scripts/tresor-waechter.sh"; }
waechter || fail "Wächter meldet Probleme bei gesundem Tresor"
dc stop tresor-sicherung >/dev/null
if waechter; then
    fail "Wächter übersieht den stehenden Container"
fi
echo "  gesund: still; Container steht: gemeldet"

step "Rundlauf bestanden"
