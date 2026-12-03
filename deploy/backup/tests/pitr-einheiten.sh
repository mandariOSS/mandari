#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# =============================================================================
# Einzelprüfungen der Wiederherstellung auf einen Zeitpunkt (Issue #1303)
# =============================================================================
# Läuft im Backup-Image, ohne Datenbank und ohne Repository: Zeitangaben und
# Zeitzone, Auswahl der Basissicherung, Aufbewahrung (Basissicherungen und WAL
# zusammen), Lückenprüfung und das Bereitstellen eines angefangenen Segments.
#
#   docker run --rm --entrypoint bash -v "$PWD/tests:/tests:ro" <image> /tests/pitr-einheiten.sh
# =============================================================================
set -uo pipefail

export TZ=Europe/Berlin RESTIC_REPO_1=eins RESTIC_REPO_1_LABEL=eins RESTIC_REPO_2=zwei RESTIC_REPO_2_LABEL=zwei
export BACKUP_PITR=1 BACKUP_PITR_KEEP_DAYS=7

# Eingebunden stellt das Skript nur seine Funktionen bereit
# shellcheck disable=SC1090
. "${MANDARI_BACKUP:-/usr/local/bin/mandari-backup}"

# Die Verzeichnisse des Skripts auf ein Wegwerf-Verzeichnis umlenken
# shellcheck disable=SC2034
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
# shellcheck disable=SC2034
STATUS_DIR="$TMP/status"
WORK_DIR="$TMP/work"
PITR_WAL_DIR="$TMP/pitr/wal"
PITR_RESTORE_DIR="$WORK_DIR/pitr-restore"
mkdir -p "$STATUS_DIR" "$WORK_DIR" "$PITR_WAL_DIR"

failed=0
eq() {
    if [ "$2" = "$3" ]; then
        echo "ok     $1"
    else
        echo "FEHLER $1: erhalten [$2], erwartet [$3]"
        failed=1
    fi
}
utc() { date -u -d "$1" +%s; }

echo "--- Zeitangaben (Zeitzone des Containers: $TZ)"
eq "Winterzeit ohne Zusatz" "$(pitr_parse_time '2026-11-10 16:54')" "$(utc '2026-11-10 15:54:00')"
eq "Sommerzeit ohne Zusatz" "$(pitr_parse_time '2026-07-01 12:00:30')" "$(utc '2026-07-01 10:00:30')"
eq "mit T" "$(pitr_parse_time '2026-11-10T16:54:00')" "$(utc '2026-11-10 15:54:00')"
eq "Z" "$(pitr_parse_time '2026-11-10 15:54:00Z')" "$(utc '2026-11-10 15:54:00')"
eq "+01" "$(pitr_parse_time '2026-11-10 16:54:00+01')" "$(utc '2026-11-10 15:54:00')"
eq "+0530" "$(pitr_parse_time '2026-11-10 21:24+0530')" "$(utc '2026-11-10 15:54:00')"
eq "-03:30" "$(pitr_parse_time '2026-11-10 12:24:00-03:30')" "$(utc '2026-11-10 15:54:00')"
eq "führende Nullen sind keine Oktalzahlen" "$(pitr_parse_time '2026-08-09 08:09:09+08:09')" \
    "$(( $(utc '2026-08-09 08:09:09') - 8 * 3600 - 9 * 60 ))"
for bad in '2026-02-31 10:00' '2026-03-29 02:30' 'gestern' '2026-11-10' '2026-11-10 16:54; id' '2026-11-10 16:54 CET'; do
    pitr_parse_time "$bad" >/dev/null
    eq "abgelehnt: $bad" "$?" 1
done

echo "--- Aufbewahrung als Rechnung"
day=86400
now=$(date +%s)
window=$((now - 7 * day))
list="a $((now - 9 * day)) k1 000000010000000000000010 gz /pitr/basis/a
b $((now - 8 * day)) k1 000000010000000000000020 gz /pitr/basis/b
c $((now - 6 * day)) k2 000000010000000000000005 gz /pitr/basis/c
d $((now - 1 * day)) k2 000000010000000000000030 gz /pitr/basis/d"
verdicts() { pitr_plan "$1" | awk '{printf "%s:%s ", $1, $2}'; }
eq "Anker ist die jüngste Basissicherung vor dem Fenster" "$(verdicts "$window" <<< "$list")" \
    "loeschen:a anker:b behalten:c behalten:d "
eq "alles im Fenster" "$(verdicts "$((now - 20 * day))" <<< "$list")" "behalten:a behalten:b behalten:c behalten:d "
eq "Fenster null: nur die neueste bleibt" "$(verdicts "$now" <<< "$list")" "loeschen:a loeschen:b loeschen:c anker:d "
eq "ohne Basissicherungen" "$(verdicts "$window" <<< "")" ""

echo "--- Aufbewahrung gegen zwei Repositorys (restic ersetzt)"
snapshot() {
    printf '{"id":"%s","time":"2026-01-01T00:00:00Z","hostname":"x-pitr","paths":["/pitr/basis/%s"],' "$1" "$1"
    printf '"tags":["pitr-basis","kette=%s","wal=%s","ende=%s","packung=gz"]}' "$3" "$4" "$2"
}
# Repository 1 hält alle vier, Repository 2 nur b und d; ein Stand ohne Angaben wird übergangen
{
    printf '['
    snapshot a "$((now - 9 * day))" k1 000000010000000000000010
    printf ','
    snapshot b "$((now - 8 * day))" k1 000000010000000000000020
    printf ','
    snapshot c "$((now - 6 * day))" k2 000000010000000000000005
    printf ','
    snapshot d "$((now - 1 * day))" k2 000000010000000000000030
    printf ',{"id":"fremd","time":"2026-01-01T00:00:00Z","paths":["/x"],"tags":["pitr-basis"]}]'
} > "$TMP/repo1.json"
{
    printf '['
    snapshot b "$((now - 8 * day))" k1 000000010000000000000020
    printf ','
    snapshot d "$((now - 1 * day))" k2 000000010000000000000030
    printf ']'
} > "$TMP/repo2.json"
repo() {
    local n="$1"
    shift
    echo "$n $*" >> "$TMP/aufrufe"
    case "$*" in
        *snapshots*pitr-basis*)
            [ -f "$TMP/repo$n.json" ] || return 1
            cat "$TMP/repo$n.json"
            ;;
    esac
}
fill_wal() {
    rm -rf "$PITR_WAL_DIR"
    mkdir -p "$PITR_WAL_DIR/k0" "$PITR_WAL_DIR/k1" "$PITR_WAL_DIR/k2"
    echo k2 > "$PITR_WAL_DIR/aktuell"
    : > "$PITR_WAL_DIR/k0/000000010000000000000001.gz"
    local seg
    for seg in 1E 1F 20 21; do : > "$PITR_WAL_DIR/k1/0000000100000000000000$seg.gz"; done
    : > "$PITR_WAL_DIR/k1/00000002.history.gz"
    for seg in 04 05 30 31; do : > "$PITR_WAL_DIR/k2/0000000100000000000000$seg.gz"; done
    : > "$PITR_WAL_DIR/k2/000000010000000000000032.gz.partial"
}
wal_files() { (cd "$PITR_WAL_DIR" && find k* -type f | sort | tr '\n' ' '); }

eq "Liste der Basissicherungen" "$(pitr_base_list 1 | awk '{printf "%s:%s:%s ", $1, $3, $6}')" \
    "a:k1:/pitr/basis/a b:k1:/pitr/basis/b c:k2:/pitr/basis/c d:k2:/pitr/basis/d "
eq "Auswahl: jüngste vor dem Zeitpunkt" "$(pitr_pick_base 1 "$((now - 5 * day))" | cut -d' ' -f1)" c
eq "Auswahl: genau am Ende der Basissicherung" "$(pitr_pick_base 1 "$((now - 6 * day))" | cut -d' ' -f1)" c
eq "Auswahl: ohne Zeitpunkt die neueste" "$(pitr_pick_base 1 "" | cut -d' ' -f1)" d
eq "Auswahl: anderes Repository" "$(pitr_pick_base 2 "$((now - 5 * day))" | cut -d' ' -f1)" b
pitr_pick_base 1 "$((now - 10 * day))" >/dev/null
eq "Auswahl: vor der ältesten Basissicherung gibt es nichts" "$?" 1

fill_wal
: > "$TMP/aufrufe"
pitr_retention >/dev/null
eq "Aufräumen meldet Erfolg" "$?" 0
eq "nur a wird entfernt, nur im Repository 1" "$(grep -c ' forget .*--quiet a$' "$TMP/aufrufe") $(grep -c ' forget --quiet [a-d]' "$TMP/aufrufe")" "1 1"
eq "WAL-Stände je Repository nach Regel" "$(grep -c 'forget --quiet --host .*-pitr --tag pitr-wal --keep-last 1 --keep-within-hourly 2d' "$TMP/aufrufe")" 2
# Der älteste Anker ist b (Kette k1 ab Segment 20): Davor darf weg, alles danach bleibt
eq "lokales WAL: nichts fehlt ab dem ältesten Anker" "$(wal_files)" \
    "k1/000000010000000000000020.gz k1/000000010000000000000021.gz k1/00000002.history.gz k2/000000010000000000000004.gz k2/000000010000000000000005.gz k2/000000010000000000000030.gz k2/000000010000000000000031.gz k2/000000010000000000000032.gz.partial "

fill_wal
before=$(wal_files)
mv "$TMP/repo2.json" "$TMP/repo2.weg"
pitr_retention >/dev/null
eq "Repository nicht lesbar: Fehler" "$?" 1
eq "Repository nicht lesbar: lokales WAL unberührt" "$(wal_files)" "$before"
echo '[]' > "$TMP/repo1.json"
echo 'null' > "$TMP/repo2.json"
pitr_retention >/dev/null
eq "ohne Basissicherung: kein Fehler" "$?" 0
eq "ohne Basissicherung: lokales WAL unberührt" "$(wal_files)" "$before"

echo "--- WAL-Ketten: wann eine neue beginnt (Datenbank ersetzt)"
IDENT="7000000000000000001 16777216"
SLOT=""
DB_UP=1
pitr_psql() {
    [ "$DB_UP" = 1 ] || return 2
    case "$*" in
        *pg_control_system*) echo "$IDENT" ;;
        *pg_replication_slots*) if [ -n "$SLOT" ]; then echo "$SLOT"; fi ;;
    esac
}
repl() { echo "$*" >> "$TMP/repl"; }
count() { grep -c -- "$1" "$2"; }
has() {
    case "$2" in
        *"$3"*) echo "ok     $1" ;;
        *)
            echo "FEHLER $1: [$2] enthält nicht [$3]"
            failed=1
            ;;
    esac
}
segment() { : > "$PITR_WAL_DIR/$(pitr_chain)/000000010000000000000001.gz"; }
# Erwartet, dass der nächste Start des Empfängers eine neue Kette beginnt; sie bekommt ein Segment
new_chain() {
    local before
    before=$(pitr_chain)
    : > "$TMP/repl"
    pitr_prepare_chain >/dev/null
    eq "$1: neue Kette" "$([ "$(pitr_chain)" != "$before" ] && [ -d "$PITR_WAL_DIR/$before" ] && echo ja)" ja
    has "$1: Unterbrechung gemeldet" "$(cat "$STATUS_DIR/pitr_kette_unterbrochen")" "WAL-Kette $before endet"
    segment
}

rm -rf "$PITR_WAL_DIR"
mkdir -p "$PITR_WAL_DIR"
: > "$TMP/repl"
pitr_prepare_chain >/dev/null
eq "erste Kette: angelegt" "$?" 0
first=$(pitr_chain)
eq "erste Kette: Kennung und Segmentgröße der Datenbank abgelegt" "$(cat "$PITR_WAL_DIR/$first/.kennung")" "$IDENT"
eq "erste Kette: keine Unterbrechung gemeldet" "$([ -e "$STATUS_DIR/pitr_kette_unterbrochen" ] || echo nein)" nein
eq "erste Kette: Slot angelegt, nichts verworfen" "$(count create-slot "$TMP/repl") $(count drop-slot "$TMP/repl")" "1 0"
SLOT=""
pitr_prepare_chain >/dev/null
eq "Slot fehlt, Kette noch leer: dieselbe Kette" "$(pitr_chain)" "$first"
segment
SLOT="f reserved 0"
pitr_prepare_chain >/dev/null
eq "Neustart des Empfängers: dieselbe Kette" "$(pitr_chain)" "$first"
SLOT=""
new_chain "Slot fehlt, Kette hat WAL"
eq "Slot fehlt: nichts zu verwerfen" "$(count drop-slot "$TMP/repl")" 0
SLOT="f lost 0"
new_chain "Slot hat WAL verloren"
eq "Slot hat WAL verloren: Slot verworfen und neu angelegt" "$(count drop-slot "$TMP/repl") $(count create-slot "$TMP/repl")" "1 1"
SLOT="f reserved 0"
IDENT="7000000000000000002 16777216"
new_chain "anderer Datenbank-Cluster"
: > "$PITR_WAL_DIR/.neue-kette"
new_chain "pitr-neue-kette"
eq "pitr-neue-kette: Anforderung erledigt" "$([ -e "$PITR_WAL_DIR/.neue-kette" ] || echo ja)" ja
last=$(pitr_chain)
DB_UP=0
pitr_prepare_chain >/dev/null
eq "Datenbank nicht erreichbar: Fehler" "$?" 1
eq "Datenbank nicht erreichbar: Kette unverändert" "$(pitr_chain)" "$last"
eq "keine Kette ging verloren" "$(find "$PITR_WAL_DIR" -name '*.gz' | wc -l)" 5

echo "--- Zustand von Empfänger und Slot (Statusdateien für den Watchdog)"
# Keine Wartezeit zwischen den Versuchen der Prüfung
# shellcheck disable=SC2034
PITR_RECHECK_SECONDS=0
DB_UP=1
receiver() {
    SLOT="$1"
    pitr_check_receiver >/dev/null
    echo "$? $(cat "$STATUS_DIR/pitr_empfang_failed" 2>/dev/null)"
}
has "Empfänger hängt am Slot" "$(receiver "t reserved 1048576")$(cat "$STATUS_DIR/pitr_empfang_ok")" "Rückstand 1 MB"
eq "gesund: kein Fehler, keine Fehlerdatei" "$(receiver "t reserved 0")" "0 "
eq "kein Empfänger am Slot: Fehler" "$(receiver "f reserved 314572800" | cut -c1)" 1
has "kein Empfänger am Slot: Meldung" "$(receiver "f reserved 314572800")" "WAL-Empfang steht: Am Slot mandari_pitr hängt kein Empfänger, 300 MB"
has "Slot staut WAL" "$(receiver "t extended 600000000")" "staut 572 MB WAL (Warnschwelle 512 MB)"
eq "unter der Warnschwelle" "$(receiver "t reserved 500000000")" "0 "
has "Slot verliert WAL" "$(receiver "t unreserved 0")" "verliert WAL (wal_status unreserved)"
has "Slot fehlt" "$(receiver "")" "Slot mandari_pitr fehlt"
DB_UP=0
has "Datenbank nicht erreichbar" "$(receiver "t reserved 0")" "nicht erreichbar, der WAL-Empfang steht"
DB_UP=1
eq "wieder gesund: Fehlerdatei entfernt" "$(receiver "t reserved 0")" "0 "

echo "--- Lücken im WAL"
gap="$TMP/luecke"
mkdir -p "$gap"
for seg in 0000000100000000000000FE 0000000100000000000000FF 000000010000000100000000 000000010000000100000001; do
    : > "$gap/$seg.gz"
done
: > "$gap/00000002.history.gz"
: > "$gap/000000010000000100000002.gz.partial"
eq "lückenlos über die Grenze FF/00" "$(pitr_wal_gap "$gap" 16777216)" ""
rm "$gap/000000010000000100000000.gz"
eq "Lücke wird benannt" "$(pitr_wal_gap "$gap" 16777216)" "0000000100000000000000FF"

echo "--- WAL bereitstellen, angefangenes Segment"
src="$TMP/quelle"
mkdir -p "$src" "$PITR_RESTORE_DIR/wal"
echo "7000000000000000001 1048576" > "$src/.kennung"
for seg in 000000010000000000000010 000000010000000000000011; do
    head -c 1000 /dev/urandom | gzip > "$src/$seg.gz"
done
# Ein gzip-Strom ohne Ende, wie ihn ein laufender oder abgebrochener Empfänger hinterlässt:
# Was vollständig ankam, muss zurückkommen.
head -c 300000 /dev/urandom > "$TMP/roh"
gzip -c "$TMP/roh" | head -c 290000 > "$src/000000010000000000000012.gz.partial"
pitr_stage_wal "$src" 000000010000000000000011 cp >/dev/null
eq "bereitgestellt ab dem ersten nötigen Segment" "$(cd "$PITR_RESTORE_DIR/wal" && echo *)" \
    "000000010000000000000011.gz 000000010000000000000012"
eq "angefangenes Segment auf Segmentgröße aufgefüllt" "$(stat -c %s "$PITR_RESTORE_DIR/wal/000000010000000000000012")" 1048576
eq "sein Anfang ist unverändert" "$(head -c 200000 "$PITR_RESTORE_DIR/wal/000000010000000000000012" | sha256sum)" \
    "$(head -c 200000 "$TMP/roh" | sha256sum)"
eq "Segmentgröße aus der Kennung" "$(pitr_segsize "$src")" 1048576
eq "Segmentgröße ohne Kennung" "$(pitr_segsize "$TMP/fehlt")" 16777216

echo "--- Kette ohne lokales WAL, aber mit Versand nach S3: Slot fehlt, neue Kette"
rm -rf "$PITR_WAL_DIR"
mkdir -p "$PITR_WAL_DIR"
IDENT="7000000000000000001 16777216"
SLOT=""
DB_UP=1
pitr_prepare_chain >/dev/null
versandt=$(pitr_chain)
echo 000000010000000000000007 > "$PITR_WAL_DIR/$versandt/.versendet"
pitr_prepare_chain >/dev/null
eq "alles versendet, Slot fehlt: neue Kette statt stiller Lücke" "$([ "$(pitr_chain)" != "$versandt" ] && echo ja)" ja

# =============================================================================
echo "--- Ablage in S3 (BACKUP_PITR_ZIEL=s3, WAL-G ersetzt)"
PITR_ZIEL=s3
eq "pitr_s3 erkennt die Einstellung" "$(pitr_s3 && echo ja)" ja
iso() { date -u -d "@$1" +%Y-%m-%dT%H:%M:%S; }
# Wie WAL-G backup-list --json --detail: Bruchteile von Sekunden und ein Abstand zu UTC
backups_json() {
    printf '['
    printf '{"backup_name":"base_000000010000000000000010","time":"%s.5Z","wal_file_name":"000000010000000000000010",' "$(iso $((now - 9 * day)))"
    printf '"finish_time":"%s.123456789Z","compressed_size":10485760,"system_identifier":7000000000000000001},' "$(iso $((now - 9 * day)))"
    printf '{"backup_name":"base_000000010000000000000020","wal_file_name":"000000010000000000000020",'
    printf '"finish_time":"%s+01:00"},' "$(iso $((now - 8 * day + 3600)))"
    printf '{"backup_name":"base_000000010000000000000030","wal_file_name":"000000010000000000000030",'
    printf '"finish_time":"%sZ"}]' "$(iso $((now - 1 * day)))"
}
backups_json > "$TMP/s3-db-111.json"
printf '[{"backup_name":"base_000000020000000000000005","wal_file_name":"000000020000000000000005","finish_time":"%sZ"}]' \
    "$(iso $((now - 3 * day)))" > "$TMP/s3-db-222.json"
# Ein Ordner, den dieser Server nicht kennt (anderer Server unter demselben Präfix)
printf '[{"backup_name":"base_000000010000000000000002","wal_file_name":"000000010000000000000002","finish_time":"%sZ"}]' \
    "$(iso $((now - 20 * day)))" > "$TMP/s3-db-999.json"
S3_FAIL=""
walg() {
    local cluster="$1"
    shift
    echo "${cluster:-/} $*" >> "$TMP/walg"
    case "$*" in
        "st ls")
            [ "$S3_FAIL" != ls ] || return 1
            printf 'type size last modified                  name\n'
            printf 'dir  0    0001-01-01 00:00:00 +0000 UTC db-111/  \n'
            printf 'dir  0    0001-01-01 00:00:00 +0000 UTC db-222/  \n'
            printf 'dir  0    0001-01-01 00:00:00 +0000 UTC db-999/  \n'
            printf 'obj  12   2026-12-01 10:00:00 +0000 UTC notiz.txt  \n'
            ;;
        "backup-list --json --detail") cat "$TMP/s3-$cluster.json" 2>/dev/null ;;
        wal-push*)
            if [ "$S3_FAIL" = "$(basename "$2")" ]; then
                echo "ERROR: upload failed"
                return 1
            fi
            echo "$cluster $(basename "$2") $(head -c 20 "$2")" >> "$TMP/gepusht"
            ;;
    esac
}
eq "Cluster aus st ls" "$(pitr_s3_clusters | tr '\n' ' ')" "db-111 db-222 db-999 "
eq "Basissicherungen aus backup-list" "$(pitr_s3_base_list | awk '{printf "%s:%s:%s ", $1, $3, $4}')" \
    "base_000000010000000000000010:db-111:000000010000000000000010 base_000000010000000000000020:db-111:000000010000000000000020 base_000000010000000000000030:db-111:000000010000000000000030 base_000000020000000000000005:db-222:000000020000000000000005 base_000000010000000000000002:db-999:000000010000000000000002 "
eq "Ende in Sekunden, Bruchteile abgeschnitten" "$(pitr_s3_base_list | awk 'NR == 1 {print $2}')" "$((now - 9 * day))"
eq "Ende mit Abstand zu UTC" "$(pitr_s3_base_list | awk 'NR == 2 {print $2}')" "$((now - 8 * day))"
eq "Auswahl in S3: jüngste vor dem Zeitpunkt über alle Cluster" "$(pitr_pick_base s3 "$((now - 2 * day))" | cut -d' ' -f1)" \
    base_000000020000000000000005
S3_FAIL="ls"
pitr_s3_base_list >/dev/null 2>&1
eq "Ablage nicht lesbar: Fehler" "$?" 1
S3_FAIL=""
# Ein unlesbarer Eintrag macht die Liste für das Aufräumen unbrauchbar (streng gelesen); sonst
# fehlt nur er
cp "$TMP/s3-db-111.json" "$TMP/s3-db-111.gut"
printf '[{"backup_name":"kaputt","wal_file_name":"x"},{"backup_name":"base_000000010000000000000040",' > "$TMP/s3-db-111.json"
printf '"wal_file_name":"000000010000000000000040","finish_time":"%sZ"}]' "$(iso $((now - day)))" >> "$TMP/s3-db-111.json"
pitr_s3_base_list db-111 >/dev/null 2>&1
eq "unlesbarer Eintrag, streng gelesen: Liste scheitert" "$?" 1
eq "unlesbarer Eintrag, sonst: nur der lesbare bleibt" "$(pitr_s3_base_list 2>/dev/null | grep -c base_000000010000000000000040)" 1
mv "$TMP/s3-db-111.gut" "$TMP/s3-db-111.json"

echo "--- Aufräumen in S3"
rm -rf "$PITR_WAL_DIR"
mkdir -p "$PITR_WAL_DIR/k1" "$PITR_WAL_DIR/k2"
echo k2 > "$PITR_WAL_DIR/aktuell"
echo "111 16777216" > "$PITR_WAL_DIR/k1/.kennung"
echo "222 16777216" > "$PITR_WAL_DIR/k2/.kennung"
# Die ältere Kette ist längst beendet: Nur der Ordner im Bucket hält sie noch
touch -d "10 days ago" "$PITR_WAL_DIR/k1/.kennung"
eq "bekannte Cluster aus den lokalen Ketten" "$(pitr_s3_known_clusters | tr '\n' ' ')" "db-111 db-222 "
: > "$TMP/walg"
pitr_s3_retention >/dev/null
eq "Aufräumen meldet Erfolg" "$?" 0
# Fenster 7 Tage: in db-111 fällt die Basissicherung von vor 9 Tagen, die von vor 8 Tagen bleibt
# als Anker; db-222 (der laufende Cluster) behält seine; db-999 gehört nicht zu diesem Server
eq "db-111: vor dem Anker löschen" "$(grep -c '^db-111 delete before base_000000010000000000000020 --confirm$' "$TMP/walg")" 1
eq "Reste aufräumen je Cluster mit behaltener Basissicherung" "$(grep -c ' delete garbage --confirm$' "$TMP/walg")" 2
eq "kein Cluster ganz gelöscht" "$(grep -c 'delete everything' "$TMP/walg")" 0
eq "nie im obersten Ordner gelöscht" "$(grep -c '^/ delete' "$TMP/walg")" 0
eq "fremder Ordner unberührt" "$(grep -c '^db-999 delete' "$TMP/walg")" 0
eq "Kette eines noch vorhandenen älteren Clusters bleibt lokal" "$([ -d "$PITR_WAL_DIR/k1" ] && echo da)" da
# Fenster null: In db-111 bleibt nichts, db-222 hält die neueste – der alte Cluster geht ganz
PITR_KEEP_DAYS=0
printf '[{"backup_name":"base_000000020000000000000005","wal_file_name":"000000020000000000000005","finish_time":"%sZ"}]' \
    "$(iso $((now - 60)))" > "$TMP/s3-db-222.json"
: > "$TMP/walg"
pitr_s3_retention >/dev/null
eq "älterer Cluster ohne behaltene Basissicherung: ganz entfernt" \
    "$(grep -c '^db-111 delete everything FORCE --confirm$' "$TMP/walg") $(grep -c '^db-222 delete everything' "$TMP/walg")" "1 0"
eq "fremder Ordner auch mit Fenster null unberührt" "$(grep -c '^db-999 delete' "$TMP/walg")" 0
eq "Kette des entfernten Clusters lokal aufgeräumt" "$([ -d "$PITR_WAL_DIR/k1" ] && echo da || echo weg)" weg
# Der laufende Cluster wird nie ganz gelöscht, auch ohne behaltene Basissicherung: db-111 läuft
# (k2), db-222 (bekannt über k3) hält die neueste Basissicherung, in db-111 bleibt keine
echo "111 16777216" > "$PITR_WAL_DIR/k2/.kennung"
mkdir -p "$PITR_WAL_DIR/k3"
echo "222 16777216" > "$PITR_WAL_DIR/k3/.kennung"
: > "$TMP/walg"
pitr_s3_retention >/dev/null
eq "laufender Cluster bleibt, auch ohne behaltene Basissicherung" \
    "$(grep -c '^db-111 delete everything' "$TMP/walg") $(grep -c '^db-111 delete garbage' "$TMP/walg")" "0 0"
# Ohne irgendeine behaltene Basissicherung wird nichts ganz gelöscht, auch keine bekannten Cluster
echo '[]' > "$TMP/s3-db-111.json"
echo '[]' > "$TMP/s3-db-222.json"
mkdir -p "$PITR_WAL_DIR/k1"
echo "111 16777216" > "$PITR_WAL_DIR/k1/.kennung"
echo "333 16777216" > "$PITR_WAL_DIR/k2/.kennung"
eq "db-111 und db-222 sind bekannt" "$(pitr_s3_known_clusters | tr '\n' ' ')" "db-111 db-222 db-333 "
: > "$TMP/walg"
pitr_s3_retention >/dev/null
eq "keine behaltene Basissicherung irgendwo: nichts ganz gelöscht" "$(grep -c 'delete everything' "$TMP/walg")" 0
# Ein unlesbarer Eintrag in einem bekannten Cluster bricht das Aufräumen ab, in einem fremden nicht
printf '[{"backup_name":"base_000000010000000000000040","wal_file_name":"000000010000000000000040"}]' \
    > "$TMP/s3-db-111.json"
: > "$TMP/walg"
pitr_s3_retention >/dev/null 2>&1
eq "unlesbarer Eintrag in bekanntem Cluster: Aufräumen scheitert, löscht nichts" \
    "$? $(grep -c ' delete' "$TMP/walg")" "1 0"
echo '[]' > "$TMP/s3-db-111.json"
printf '[{"backup_name":"base_000000010000000000000002","wal_file_name":"000000010000000000000002"}]' \
    > "$TMP/s3-db-999.json"
eq "unlesbarer Eintrag in fremdem Cluster: Liste ohne ihn" "$(pitr_s3_base_list 2>/dev/null | grep -c .)" 0
pitr_s3_retention >/dev/null 2>&1
eq "unlesbarer Eintrag in fremdem Cluster: Aufräumen läuft" "$?" 0
# shellcheck disable=SC2034  # gilt für die eingebundenen Funktionen
PITR_KEEP_DAYS=7

echo "--- Versand nach S3: Reihenfolge, löschen erst nach Erfolg, Stopp beim ersten Fehler"
rm -rf "$PITR_WAL_DIR"
mkdir -p "$PITR_WAL_DIR/k1" "$PITR_WAL_DIR/k2"
echo k2 > "$PITR_WAL_DIR/aktuell"
echo "111 16777216" > "$PITR_WAL_DIR/k1/.kennung"
echo "222 16777216" > "$PITR_WAL_DIR/k2/.kennung"
for seg in 000000010000000000000009 00000001000000000000000A; do echo "inhalt $seg" | gzip > "$PITR_WAL_DIR/k1/$seg.gz"; done
for seg in 000000010000000000000003 000000010000000000000004; do echo "inhalt $seg" | gzip > "$PITR_WAL_DIR/k2/$seg.gz"; done
echo "zeitlinie" > "$PITR_WAL_DIR/k2/00000002.history"
echo "angefangen" | gzip > "$PITR_WAL_DIR/k2/000000020000000000000005.gz.partial"
local_files() { (cd "$PITR_WAL_DIR" && find k* -type f ! -name '.*' | sort | tr '\n' ' '); }
: > "$TMP/gepusht"
S3_FAIL=000000010000000000000004
pitr_s3_push_all
eq "Fehler wird gemeldet" "$?" 1
has "Fehlermeldung nennt das Segment" "$PITR_SHIP_ERROR" "wal-push 000000010000000000000004"
eq "bis zum Fehler übertragen, entpackt und je Cluster" "$(cut -d' ' -f1-3 "$TMP/gepusht" | tr '\n' '|')" \
    "db-111 000000010000000000000009 inhalt|db-111 00000001000000000000000A inhalt|db-222 000000010000000000000003 inhalt|"
# Die beendete Kette k1 ist leer; in der laufenden bleibt das zuletzt versendete Segment liegen,
# damit pg_receivewal nach einem Neustart dahinter fortsetzt
eq "lokal: zuletzt versendetes Segment und der Rest" "$(local_files)" \
    "k2/000000010000000000000003.gz k2/000000010000000000000004.gz k2/00000002.history k2/000000020000000000000005.gz.partial "
eq "zuletzt versendet je Kette" "$(cat "$PITR_WAL_DIR/k1/.versendet") $(cat "$PITR_WAL_DIR/k2/.versendet")" \
    "00000001000000000000000A 000000010000000000000003"
eq "wartend: nur das nicht versendete Segment" "$(pitr_s3_pending "$PITR_WAL_DIR/k2" | xargs -n1 basename | tr '\n' ' ')" \
    "000000010000000000000004.gz "
has "Rückstand gezählt" "$(pitr_s3_backlog)" "1 Segmente"
S3_FAIL=""
: > "$TMP/gepusht"
pitr_s3_push_all
eq "nächster Lauf: Erfolg" "$?" 0
eq "der Rest folgt in Reihenfolge, Timeline-Datei unkomprimiert" "$(cut -d' ' -f2-3 "$TMP/gepusht" | tr '\n' '|')" \
    "000000010000000000000004 inhalt|00000002.history zeitlinie|"
eq "lokal: das zuletzt versendete und das angefangene Segment" "$(local_files)" \
    "k2/000000010000000000000004.gz k2/000000020000000000000005.gz.partial "
eq "Arbeitsverzeichnis des Versands entfernt" "$([ -e "$PITR_WAL_DIR/.versand" ] && echo da || echo weg)" weg
has "Rückstand gezählt" "$(pitr_s3_backlog)" "0 Segmente"
: > "$TMP/gepusht"
pitr_s3_push_all
eq "nichts doppelt versendet" "$(grep -c . "$TMP/gepusht")" 0
echo "inhalt" | gzip > "$PITR_WAL_DIR/k2/000000010000000000000006.gz"
pitr_s3_push_all
eq "neues Segment versendet, das vorige verschwindet" "$(local_files)" \
    "k2/000000010000000000000006.gz k2/000000020000000000000005.gz.partial "

echo "--- Umgebung für WAL-G"
# shellcheck disable=SC2034  # gilt für die eingebundenen Funktionen
BACKUP_PITR_S3_PREFIX="s3://eimer/pfad/"
# shellcheck disable=SC2034
BACKUP_PITR_S3_ENDPOINT="https://s3.example"
vars=$(pitr_walg_vars db-1 /schluessel)
has "Ordner des Clusters" "$vars" "WALG_S3_PREFIX=s3://eimer/pfad/db-1"
has "oberster Ordner ohne Cluster" "$(pitr_walg_vars "")" "WALG_S3_PREFIX=s3://eimer/pfad
"
has "Schlüssel als Hex aus der Datei" "$vars" "WALG_LIBSODIUM_KEY_PATH=/schluessel"
has "Überschreiben verhindert" "$vars" "WALG_PREVENT_WAL_OVERWRITE=true"
has "Endpunkt" "$vars" "AWS_ENDPOINT=https://s3.example"
eq "ohne Region keine Region" "$(grep -c '^AWS_REGION=' <<< "$vars")" 0
# shellcheck disable=SC2034
PITR_ZIEL=restic

if [ "$failed" -ne 0 ]; then
    echo "Einzelprüfungen fehlgeschlagen"
    exit 1
fi
echo "Alle Einzelprüfungen bestanden"
