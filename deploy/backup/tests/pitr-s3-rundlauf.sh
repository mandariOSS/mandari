#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# =============================================================================
# Rundlauf der Wiederherstellung auf einen Zeitpunkt mit Ablage in S3 (CI, Issue #1303)
# =============================================================================
# Wie pitr-rundlauf.sh, aber mit BACKUP_PITR_ZIEL=s3: WAL-G schiebt WAL und
# Basissicherungen verschlüsselt in einen Bucket eines S3-kompatiblen Testservers
# (VersityGW; die Abbilder von MinIO werden seit Ende 2025 nicht mehr verteilt).
# Geprüft wird:
#   - Einrichtung: pitr-s3-pruefen erkennt fehlenden und falschen Schlüssel
#   - WAL-Empfang, Versand jedes Segments nach S3, lokal bleibt nur ein Puffer
#   - Basissicherung über das Replikationsprotokoll direkt in den Bucket
#   - Zeitpunkt-Probe mit zwei Markierungen (mandari-backup pitr und Wiederherstellungstest),
#     WAL nur aus S3 und aus Puffer plus S3
#   - Aufbewahrung: Basissicherungen und WAL zusammen, danach ist jeder Zeitpunkt ab der
#     ältesten behaltenen Basissicherung erreichbar
#   - Ausfall der Ablage: Puffer wächst, Warnung, danach lückenlos nachgeholt
#   - Watchdog: Archiv steht, alte Basissicherung
#   - Verschlüsselung: Mit falschem Schlüssel ist nichts lesbar
#   - Datenbank weg: Stand bis zur letzten Transaktion aus Puffer und S3
#   - neuer Datenbank-Cluster: eigener Ordner, der alte bleibt erreichbar, bis das Fenster
#     ihn nicht mehr braucht
#
# Braucht Docker mit Compose, jq, curl (mit --aws-sigv4) und sudo.
# Angelegt und am Ende entfernt werden nur Container, Netz und Dateien mit dem
# Namen pitrs3 sowie deploy/backup/.env; mit vorhandener .env bricht der Lauf ab.
# =============================================================================
set -euo pipefail

STACK=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
NET=pitrs3
DB=pitrs3-postgres
S3=pitrs3-s3
S3_IMAGE=versity/versitygw:v1.9.0@sha256:eb7f786fcd91e72194e48fcf1ac16302d686bf8e3a71434bdbc067a6efd3fdc7
S3_PORT=17070
BUCKET=mandari-pitr
PROJECT=pitrs3-backup
ROLE=mandari_pitr
T=$(mktemp -d)

step() { printf '\n=== %s\n' "$*"; }
fail() {
    printf '\nFEHLER: %s\n' "$*" >&2
    exit 1
}

dc() { docker compose --project-directory "$STACK" -f "$STACK/docker-compose.yml" -f "$T/ci.yml" "$@"; }
backup() { dc exec -T backup mandari-backup "$@"; }
db_sql() { docker exec -i "$DB" psql -X -v ON_ERROR_STOP=1 -U mandari -d "${2:-mandari}" -Atc "$1"; }
restored_sql() { dc exec -T backup psql -h /work/pitr-restore/run -p 55433 -U mandari -d mandari -Atc "$1"; }
watchdog() { BACKUP_DIR="$STACK" "$STACK/scripts/backup-watchdog.sh"; }
slot_active() { [ "$(db_sql "select active from pg_replication_slots where slot_name = '$ROLE'" postgres)" = t ]; }
chain() { dc exec -T backup cat /pitr/wal/aktuell; }
# WAL-G im Container mit der Umgebung des Skripts; $1 = Cluster-Ordner (leer = oberster)
walg() { dc exec -T backup bash -c '. /usr/local/bin/mandari-backup; walg "$@"' walg "$@"; }
base_names() { backup pitr-plan | sed -nE 's/.*Basissicherung fertig .*\((base_[0-9A-F]{24})\)$/\1/p'; }
# Segmente im Puffer, die noch nicht versendet sind (das zuletzt versendete bleibt liegen)
local_segments() { dc exec -T backup bash -c '. /usr/local/bin/mandari-backup; pitr_s3_backlog' | cut -d' ' -f1; }
utc() { date -u -d "@$1" '+%Y-%m-%d %H:%M:%S'; }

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
        echo "----- Protokoll des Backup-Containers"
        dc logs --no-color --tail 250 backup 2>/dev/null || true
        echo "----- Statusdateien"
        sudo sh -c "tail -n +1 '$T'/status/* 2>/dev/null" || true
        echo "----- Protokoll des S3-Testservers"
        docker logs --tail 30 "$S3" 2>&1 || true
    fi
    dc down --volumes --remove-orphans >/dev/null 2>&1 || true
    docker rm -f "$DB" "$S3" >/dev/null 2>&1 || true
    docker network rm "$NET" >/dev/null 2>&1 || true
    rm -f "$STACK/.env"
    sudo rm -rf "$T"
    exit "$rc"
}

[ ! -e "$STACK/.env" ] || fail "$STACK/.env ist vorhanden – dieser Lauf gehört nicht in eine eingerichtete Installation"
trap cleanup EXIT

# Zwei Markierungen mit dem Zielzeitpunkt dazwischen. Setzt ZIEL (Sekunden seit 1970),
# VORHER und NACHHER (Kennungen der Zeilen).
NUMMER=30000
markierungen() {
    NUMMER=$((NUMMER + 10))
    VORHER=$((NUMMER + 1))
    NACHHER=$((NUMMER + 2))
    db_sql "insert into rundlauf (id, marke) values ($VORHER, 'vorher')" >/dev/null
    sleep 2
    ZIEL=$(date +%s)
    sleep 2
    db_sql "insert into rundlauf (id, marke) values ($NACHHER, 'nachher')" >/dev/null
}
# Die Wegwerf-Instanz enthält die erste Markierung und die zweite nicht
erwarte_stand() {
    local found
    found=$(restored_sql "select coalesce(string_agg(marke, ',' order by id), 'keine') from rundlauf where id in ($VORHER, $NACHHER)")
    [ "$found" = vorher ] || fail "$1: Markierungen im wiederhergestellten Stand: $found (erwartet: vorher)"
    echo "  $1: erste Markierung da, zweite nicht"
    backup pitr-aufraeumen
}
# Zurück auf ZIEL in UTC; $1 = Beschreibung, weitere Argumente an mandari-backup pitr
zurueck() {
    local what="$1" out
    shift
    out=$(backup pitr --zeitpunkt "$(utc "$ZIEL")Z" --behalten "$@") || fail "$what: pitr endete mit Fehler"
    echo "$out"
    grep -q "Zeitpunkt erreicht" <<< "$out" || fail "$what: der Zeitpunkt wurde nicht erreicht"
    erwarte_stand "$what"
}

# -----------------------------------------------------------------------------
step "Umgebung: Datenbank, S3-Testserver mit Bucket, Backup-Stack mit Ablage in S3"
mkdir -p "$T"/src/config "$T"/src/media "$T"/src/files "$T"/src/caddy "$T"/src/journal \
    "$T"/ssh "$T"/secrets "$T"/status "$T"/work "$T"/pitr "$T"/repos "$T"/s3
echo "Konfiguration der Probe" > "$T/src/config/probe.txt"
openssl rand -hex 24 > "$T/secrets/restic_password"
DB_PASSWORD=$(openssl rand -hex 24)
S3_KEY=pitrs3$(openssl rand -hex 6)
S3_SECRET=$(openssl rand -hex 24)
cat > "$STACK/.env" <<EOF
BACKUP_COMPOSE_PROJECT=$PROJECT
BACKUP_HOSTNAME=pitrs3
RESTIC_REPO_1=/repos/eins
RESTIC_REPO_1_LABEL=eins
BACKUP_TZ=Europe/Berlin
BACKUP_CRON="0 0 1 1 *"
BACKUP_CHECK_CRON="0 0 1 1 *"
BACKUP_RESTORE_TEST_CRON="0 0 1 1 *"
BACKUP_DB_NETWORK=$NET
BACKUP_PG_HOST=$DB
BACKUP_PG_USER=mandari
BACKUP_PG_PASSWORD=$DB_PASSWORD
BACKUP_POSTGRES_IMAGE=postgres:16-alpine
BACKUP_SRC_CONFIG=$T/src/config
BACKUP_SRC_MEDIA=$T/src/media
BACKUP_SRC_FILES=$T/src/files
BACKUP_SRC_CADDY=$T/src/caddy
BACKUP_SRC_JOURNAL=$T/src/journal
BACKUP_SSH_DIR=$T/ssh
BACKUP_PASSWORD_FILE=$T/secrets/restic_password
BACKUP_SECRETS_DIR=$T/secrets
BACKUP_STATUS_DIR=$T/status
BACKUP_WORK_DIR=$T/work
BACKUP_PITR_DIR=$T/pitr
BACKUP_PITR=0
BACKUP_PITR_ZIEL=s3
BACKUP_PITR_S3_PREFIX=s3://$BUCKET/pitrs3
BACKUP_PITR_S3_ENDPOINT=http://$S3:7070
BACKUP_PITR_S3_REGION=us-east-1
BACKUP_PITR_S3_ACCESS_KEY=$S3_KEY
BACKUP_PITR_S3_SECRET_KEY=$S3_SECRET
BACKUP_PITR_REPL_USER=$ROLE
BACKUP_PITR_REPL_PASSWORD=$(openssl rand -hex 24)
BACKUP_PITR_SLOT=$ROLE
BACKUP_PITR_SLOT_MAX_WAL=1GB
BACKUP_PITR_WAL_CRON="0 0 1 1 *"
BACKUP_PITR_CHECKPOINT=fast
BACKUP_ALERT_TO=
EOF
# Lokales restic-Repository für die tägliche Sicherung; kurze Wartezeit der Empfangsprüfung.
# Der minütliche Versand bleibt eingeschaltet: Er läuft im Hintergrund wie im Betrieb.
cat > "$T/ci.yml" <<EOF
services:
  backup:
    environment:
      BACKUP_PITR_RECHECK_SECONDS: "2"
      # Hängt eine Wiederherstellung, soll der Lauf scheitern, nicht die Zeitgrenze des Jobs
      BACKUP_PITR_RESTORE_TIMEOUT: "300"
      WALG_S3_MAX_RETRIES: "3"
    volumes:
      - $T/repos:/repos
EOF

docker network create "$NET" >/dev/null
docker run -d --name "$DB" --network "$NET" -e POSTGRES_USER=mandari -e POSTGRES_PASSWORD="$DB_PASSWORD" \
    -e POSTGRES_DB=mandari postgres:16-alpine >/dev/null
docker run -d --name "$S3" --network "$NET" -p "127.0.0.1:$S3_PORT:7070" -v "$T/s3:/data" \
    -e ROOT_ACCESS_KEY="$S3_KEY" -e ROOT_SECRET_KEY="$S3_SECRET" "$S3_IMAGE" posix /data >/dev/null
wait_for 90 "Datenbank bereit" docker exec "$DB" pg_isready -h 127.0.0.1 -U mandari -d mandari
wait_for 60 "S3-Testserver bereit" curl -s -o /dev/null "http://127.0.0.1:$S3_PORT/"
curl -fsS --aws-sigv4 "aws:amz:us-east-1:s3" --user "$S3_KEY:$S3_SECRET" -X PUT \
    "http://127.0.0.1:$S3_PORT/$BUCKET" >/dev/null || fail "Bucket nicht anlegbar"
db_sql "create table rundlauf (id int primary key, marke text not null, zeit timestamptz not null default clock_timestamp());
        insert into rundlauf (id, marke) select g, 'grundbestand' from generate_series(1, 20000) g" >/dev/null
START_DB=$(db_sql "select pg_postmaster_start_time()")

dc build --quiet
dc run --rm -T --entrypoint wal-g backup --version

# -----------------------------------------------------------------------------
step "Einzelprüfungen im Image"
docker run --rm --entrypoint bash -v "$STACK/tests:/tests:ro" "$PROJECT:local" /tests/pitr-einheiten.sh

dc run --rm -T backup mandari-backup init

# -----------------------------------------------------------------------------
step "Ablage prüfen: ohne Schlüssel, mit falschem Format, dann bereit"
rc=0
dc run --rm -T backup mandari-backup pitr-s3-pruefen || rc=$?
[ "$rc" = 1 ] || fail "ohne Schlüssel muss die Prüfung scheitern, nicht mit $rc"
echo "kein-hex" > "$T/secrets/pitr_schluessel"
rc=0
out=$(dc run --rm -T backup mandari-backup pitr-s3-pruefen) || rc=$?
echo "$out"
if [ "$rc" != 1 ] || ! grep -q "64 Hex-Zeichen" <<< "$out"; then fail "ein falsch geformter Schlüssel muss erkannt werden"; fi
(umask 077; openssl rand -hex 32 > "$T/secrets/pitr_schluessel")
out=$(dc run --rm -T backup mandari-backup pitr-s3-pruefen)
echo "$out"
grep -q "Die Ablage ist bereit" <<< "$out" || fail "die Ablage muss nach der Einrichtung bereit sein"

step "Datenbank einrichten (Rolle mit pg_read_all_settings, pg_hba-Zeile, Schutzgrenze)"
BACKUP_DIR="$STACK" "$STACK/scripts/pitr-db-einrichten.sh"
second=$(BACKUP_DIR="$STACK" "$STACK/scripts/pitr-db-einrichten.sh")
if grep -Eq "angelegt|ergänzt|auf .* gesetzt|neu geladen" <<< "$second"; then fail "der zweite Aufruf darf nichts mehr ändern"; fi
[ "$(db_sql "select pg_has_role('$ROLE', 'pg_read_all_settings', 'member')" postgres)" = t ] ||
    fail "die Replikationsrolle braucht pg_read_all_settings"

# -----------------------------------------------------------------------------
step "PITR mit S3 einschalten: WAL-Empfang, erste Basissicherung direkt in den Bucket"
sed -i 's/^BACKUP_PITR=0$/BACKUP_PITR=1/' "$STACK/.env"
dc up -d
wait_for 60 "Slot aktiv" slot_active
wait_for 240 "erste Basissicherung" test -s "$T/status/pitr_basis_last_success"
cat "$T/status/pitr_basis_last_success"
grep -q "in S3" "$T/status/pitr_basis_last_success" || fail "die Basissicherung liegt nicht in S3"
[ "$(dc exec -T backup sh -c 'grep -c . /etc/crontabs/root')" = 5 ] || fail "mit S3 werden fünf Zeitpläne erwartet"
dc exec -T backup grep -q "pitr-versand" /etc/crontabs/root || fail "der minütliche Versand fehlt im Zeitplan"
[ "$(db_sql "select pg_postmaster_start_time()")" = "$START_DB" ] || fail "die Datenbank wurde neu gestartet"
KETTE=$(chain)
CLUSTER=db-$(db_sql "select system_identifier from pg_control_system()" postgres)
walg "" st ls | tee "$T/ls.txt"
grep -q "$CLUSTER/" "$T/ls.txt" || fail "der Ordner $CLUSTER fehlt in der Ablage"
[ -z "$(sudo find "$T/pitr" -path '*/basis*' -type f)" ] || fail "mit S3 entsteht keine lokale Zwischenablage der Basissicherung"
# Im Bucket liegt nichts lesbar: weder der Inhalt der Tabelle noch Kopfzeilen von PostgreSQL
if sudo grep -rqa "grundbestand" "$T/s3"; then fail "im Bucket liegt Klartext der Datenbank"; fi

step "Versand: Jedes fertige Segment geht nach S3, lokal bleibt nur ein Puffer"
db_sql "insert into rundlauf (id, marke) select g, 'last' from generate_series(20001, 25000) g" >/dev/null
backup pitr-wal
[ "$(local_segments)" = 0 ] || fail "nach dem Versand liegen noch fertige Segmente im Puffer"
grep -q "in S3 bis Segment" "$T/status/pitr_wal_last_success" || fail "die Statusdatei des Versands fehlt"
grep -q "aktiv" "$T/status/pitr_empfang_ok" || fail "die Prüfung des Empfangs fehlt"
dc exec -T backup test -s "/pitr/wal/$KETTE/.versendet" || fail "die Kette kennt ihr zuletzt versendetes Segment nicht"
# Der minütliche Zeitplan, wie crond ihn ausführt: still, ohne Fehler
zeile=$(dc exec -T backup sh -c "grep pitr-versand /etc/crontabs/root | cut -d' ' -f6-")
dc exec -T backup sh -c "$zeile"

# -----------------------------------------------------------------------------
step "Nächtlicher Lauf: tägliche Sicherung in restic, Basissicherung in S3, Wiederherstellungstest mit Probe aus S3"
backup run
[ "$(base_names | wc -l)" = 2 ] || fail "nach dem Lauf werden zwei Basissicherungen in S3 erwartet"
[ "$(backup restic 1 snapshots --json | jq length)" = 1 ] || fail "in restic liegt nur der tägliche Stand"
[ "$(backup restic 1 snapshots --host pitrs3-pitr --json | jq length)" = 0 ] || fail "mit S3 landet nichts von PITR in restic"
backup restore-test 1 mandari
grep -q "Zeitpunkt-Probe bestanden.*aus S3" "$T/status/restore_test_ok" || fail "die Statusdatei nennt die Zeitpunkt-Probe aus S3 nicht"
cat "$T/status/restore_test_ok"
watchdog || fail "der Watchdog meldet einen gesunden Stand als Problem"
backup pitr-status | tee "$T/status.txt"
grep -q "Basissicherung fertig" "$T/status.txt" || fail "pitr-status zeigt die Basissicherungen nicht"

# -----------------------------------------------------------------------------
step "mandari-backup pitr: Ortszeit, WAL aus Puffer und S3"
markierungen
ortszeit=$(TZ=Europe/Berlin date -d "@$ZIEL" '+%Y-%m-%d %H:%M:%S')
out=$(backup pitr --zeitpunkt "$ortszeit" --behalten)
echo "$out"
grep -q "Zeitpunkt erreicht" <<< "$out" || fail "der Zeitpunkt wurde nicht erreicht"
grep -q "wal-g backup-fetch" <<< "$out" || fail "die Basissicherung kam nicht aus S3"
grep -Eq "public\.rundlauf +2[0-9]{4}$" <<< "$out" || fail "die Zeilenzahl der Tabelle fehlt in der Ausgabe"
erwarte_stand "Ortszeit, Puffer und S3"

step "mandari-backup pitr: UTC, WAL nur aus S3"
backup pitr-wal
zurueck "UTC, nur S3" --wal ablage

for bad in "2099-01-01 00:00" "gestern"; do
    rc=0
    backup pitr --zeitpunkt "$bad" || rc=$?
    [ "$rc" = 64 ] || fail "Zeitpunkt \"$bad\" muss abgelehnt werden (64), nicht $rc"
done

# -----------------------------------------------------------------------------
step "Verschlüsselung: Mit einem anderen Schlüssel ist nichts lesbar"
# Nur für diesen Aufruf: Der minütliche Versand arbeitet weiter mit dem richtigen Schlüssel
(umask 077; openssl rand -hex 32 > "$T/secrets/falsch")
rc=0
out=$(dc exec -T -e BACKUP_PITR_S3_SCHLUESSEL_DATEI=/run/secrets/backup/falsch backup \
    mandari-backup pitr --zeitpunkt ende --wal ablage) || rc=$?
echo "$out" | tail -n 5
[ "$rc" = 1 ] || fail "mit falschem Schlüssel darf die Wiederherstellung nicht gelingen (Code $rc)"
grep -q "FEHLER: .*S3" <<< "$out" || fail "der Fehler beim Entschlüsseln wird nicht gemeldet"

# -----------------------------------------------------------------------------
step "Aufbewahrung: Plan mit vorgestellter Uhr, dann Aufräumen mit Fenster null"
plan=$(backup pitr-plan --jetzt "$(($(date +%s) + 7 * 86400 + 3600))")
echo "$plan"
[ "$(grep -c "anker" <<< "$plan")" = 1 ] && [ "$(grep -c "loeschen" <<< "$plan")" = 1 ] ||
    fail "in acht Tagen bleibt die jüngste als Anker, die ältere fällt weg"
OLDEST=$(base_names | head -n 1)
wal_before=$(walg "$CLUSTER" st ls wal_005/ | grep -c '^obj' || true)
markierungen
dc exec -T -e BACKUP_PITR_KEEP_DAYS=0 backup mandari-backup pitr-basis
names=$(base_names)
echo "$names"
[ "$(wc -l <<< "$names")" = 1 ] || fail "mit Fenster null bleibt genau die neueste Basissicherung"
grep -q "$OLDEST" <<< "$names" && fail "die älteste Basissicherung wurde nicht entfernt"
wal_after=$(walg "$CLUSTER" st ls wal_005/ | grep -c '^obj' || true)
echo "  WAL-Objekte in S3: vorher $wal_before, nachher $wal_after"
[ "$wal_after" -lt "$wal_before" ] || fail "das WAL vor der behaltenen Basissicherung wurde nicht entfernt"
# Von der behaltenen Basissicherung an ist jeder Zeitpunkt erreichbar
plan=$(backup pitr-plan)
oldest=$(sed -n 's/.*Basissicherung fertig \([0-9T:-]*Z\),.*/\1/p' <<< "$plan" | head -n 1)
markierungen
backup pitr-wal
out=$(backup pitr --zeitpunkt "${oldest/T/ }" --wal ablage)
grep -q "Zeitpunkt erreicht" <<< "$out" || fail "ab der behaltenen Basissicherung fehlt WAL in S3"
zurueck "nach dem Aufräumen, nur S3" --wal ablage

# -----------------------------------------------------------------------------
step "Ausfall der Ablage: Puffer wächst, Warnung, danach lückenlos nachgeholt"
docker stop "$S3" >/dev/null
db_sql "insert into rundlauf (id, marke) select g, 'ausfall' from generate_series(40001, 60000) g" >/dev/null
markierungen
rc=0
backup pitr-wal || rc=$?
[ "$rc" != 0 ] || fail "ohne Ablage muss der Versand scheitern"
grep -q "nach S3 fehlgeschlagen" "$T/status/pitr_wal_last_error" || fail "die Statusdatei nennt den Fehler nicht"
cat "$T/status/pitr_wal_last_error"
[ "$(local_segments)" -gt 0 ] || fail "während des Ausfalls bleiben die Segmente im Puffer"
out=$(watchdog) && fail "der Watchdog muss den Fehler beim Versand melden"
grep -q "PITR: Die letzte WAL-Übertragung endete mit einem Fehler" <<< "$out" || fail "Meldung zum Versand fehlt: $out"
docker start "$S3" >/dev/null
wait_for 60 "S3-Testserver wieder bereit" curl -s -o /dev/null "http://127.0.0.1:$S3_PORT/"
backup pitr-wal
[ "$(local_segments)" = 0 ] || fail "nach dem Ausfall ist der Puffer nicht leer"
watchdog || fail "nach dem Nachholen meldet der Watchdog weiter ein Problem"
zurueck "Zeitpunkt aus dem Ausfall, nur S3" --wal ablage

step "Watchdog: Archiv steht, alte Basissicherung"
# Zeitpläne anhalten: Der minütliche Versand würde die Statusdatei sofort erneuern; ein schon
# gestarteter Versand läuft noch zu Ende
dc exec -T backup pkill -STOP -x crond
wait_for 60 "kein Versand läuft" sh -c "! docker exec $PROJECT pgrep -f 'mandari-backup pitr-versand'"
sudo touch -d "40 minutes ago" "$T/status/pitr_wal_last_success"
out=$(watchdog) && fail "der Watchdog muss das stehende Archiv melden"
grep -q "PITR: Das WAL-Archiv steht: .* nach S3" <<< "$out" || fail "Meldung zum stehenden Archiv fehlt: $out"
dc exec -T backup pkill -CONT -x crond
backup pitr-wal
sudo touch -d "27 hours ago" "$T/status/pitr_basis_last_success"
out=$(watchdog) && fail "der Watchdog muss die alte Basissicherung melden"
grep -q "PITR: Die jüngste Basissicherung ist 27 Stunden alt" <<< "$out" || fail "Meldung zur alten Basissicherung fehlt: $out"
sudo touch "$T/status/pitr_basis_last_success"
watchdog || fail "der Watchdog meldet nach dem Zurücksetzen weiter ein Problem"

# -----------------------------------------------------------------------------
step "WAL-Empfänger: Neustart nach Abbruch, dieselbe Kette, keine Lücke"
dc exec -T backup pkill -KILL -x pg_receivewal
wait_for 30 "Abbruch bemerkt" sh -c "docker logs $PROJECT 2>&1 | grep -q 'WAL-Empfang endete mit Code'"
wait_for 60 "Empfänger läuft wieder" slot_active
[ "$(chain)" = "$KETTE" ] || fail "ein Neustart des Empfängers darf keine neue Kette beginnen"
markierungen
backup pitr-wal
zurueck "nach Neustart des Empfängers, nur S3" --wal ablage

# -----------------------------------------------------------------------------
step "Datenbank weg: Stand bis zur letzten Transaktion aus Puffer und S3"
db_sql "insert into rundlauf (id, marke) values (99999, 'zuletzt')" >/dev/null
sleep 3
docker stop "$DB" >/dev/null
out=$(backup pitr --zeitpunkt ende --behalten)
echo "$out"
grep -q "Angefangenes Segment" <<< "$out" || fail "das angefangene Segment wurde nicht einbezogen"
grep -q "Ende des WAL-Archivs erreicht" <<< "$out" || fail "das Ende des Archivs wurde nicht erreicht"
[ "$(restored_sql "select marke from rundlauf where id = 99999")" = zuletzt ] ||
    fail "die letzte Transaktion vor dem Ausfall fehlt"
backup pitr-aufraeumen

step "Watchdog: stehender WAL-Empfang"
rc=0
backup pitr-wal || rc=$?
[ "$rc" != 0 ] || fail "ohne Datenbank muss die Empfangsprüfung scheitern"
out=$(watchdog) && fail "der Watchdog muss den stehenden WAL-Empfang melden"
grep -q "PITR: .*WAL-Empfang steht" <<< "$out" || fail "Meldung zum stehenden WAL-Empfang fehlt: $out"
docker start "$DB" >/dev/null
wait_for 120 "Empfänger nach dem Neustart der Datenbank" slot_active
[ "$(chain)" = "$KETTE" ] || fail "ein Neustart der Datenbank darf keine neue Kette beginnen"
backup pitr-wal
watchdog || fail "nach dem Neustart der Datenbank meldet der Watchdog weiter ein Problem"

# -----------------------------------------------------------------------------
step "Neuer Datenbank-Cluster: eigener Ordner, der alte bleibt erreichbar, bis das Fenster ihn nicht mehr braucht"
markierungen
backup pitr-wal
ALT_ZIEL=$ZIEL ALT_VORHER=$VORHER ALT_NACHHER=$NACHHER
docker rm -f "$DB" >/dev/null
docker run -d --name "$DB" --network "$NET" -e POSTGRES_USER=mandari -e POSTGRES_PASSWORD="$DB_PASSWORD" \
    -e POSTGRES_DB=mandari postgres:16-alpine >/dev/null
wait_for 90 "neue Datenbank bereit" docker exec "$DB" pg_isready -h 127.0.0.1 -U mandari -d mandari
db_sql "create table rundlauf (id int primary key, marke text not null, zeit timestamptz not null default clock_timestamp())" >/dev/null
BACKUP_DIR="$STACK" "$STACK/scripts/pitr-db-einrichten.sh" >/dev/null
NEU_CLUSTER=db-$(db_sql "select system_identifier from pg_control_system()" postgres)
wait_for 120 "neue Kette" sh -c "[ \"\$(docker exec $PROJECT cat /pitr/wal/aktuell)\" != \"$KETTE\" ]"
wait_for 240 "Basissicherung des neuen Clusters" sh -c "grep -q '$NEU_CLUSTER' '$T/status/pitr_basis_last_success'"
walg "" st ls | grep -q "$NEU_CLUSTER/" || fail "der neue Cluster hat keinen eigenen Ordner"
sudo rm -f "$T/status/pitr_kette_unterbrochen"
# Ein Zeitpunkt im alten Cluster ist weiter erreichbar
ZIEL=$ALT_ZIEL VORHER=$ALT_VORHER NACHHER=$ALT_NACHHER
zurueck "Zeitpunkt im alten Cluster" --wal ablage
# Ein Ordner, den dieser Server nicht kennt (etwa ein anderer Server unter demselben Präfix)
echo "fremd" > "$T/fremd.txt"
dc cp "$T/fremd.txt" backup:/tmp/fremd.txt
walg "" st put /tmp/fremd.txt db-1/notiz.txt
# Mit Fenster null braucht niemand mehr den alten Cluster: Er verschwindet ganz, der fremde bleibt
dc exec -T -e BACKUP_PITR_KEEP_DAYS=0 backup mandari-backup pitr-basis
walg "" st ls | tee "$T/ls.txt"
grep -q "$CLUSTER/" "$T/ls.txt" && fail "der alte Cluster wurde nicht entfernt"
grep -q "$NEU_CLUSTER/" "$T/ls.txt" || fail "der neue Cluster fehlt"
grep -q "db-1/" "$T/ls.txt" || fail "das Aufräumen darf einen fremden Ordner nicht anfassen"
rc=0
backup pitr-s3-entfernen "$NEU_CLUSTER" --wirklich || rc=$?
[ "$rc" = 1 ] || fail "der laufende Cluster darf sich nicht entfernen lassen (Code $rc)"
backup pitr-s3-entfernen db-1 --wirklich
walg "" st ls | grep -q "db-1/" && fail "pitr-s3-entfernen hat den fremden Ordner nicht entfernt"
markierungen
backup pitr-wal
zurueck "Zeitpunkt im neuen Cluster, nur S3" --wal ablage

# -----------------------------------------------------------------------------
step "Sauberes Ende"
dc stop --timeout 20 backup
[ "$(docker inspect -f '{{.State.ExitCode}}' "$PROJECT")" = 0 ] || fail "der Container endet nicht mit 0"
docker logs "$PROJECT" 2>&1 | grep -q "=== WAL-Empfang beendet" || fail "der WAL-Empfänger wurde nicht sauber beendet"

step "Rundlauf mit S3 bestanden"
