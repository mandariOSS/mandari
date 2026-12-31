#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# =============================================================================
# Gebaute Images prüfen: Die Anwendung kann ihren eigenen Code nicht ändern (#2076)
# =============================================================================
# Startet die Images mit nur lesbarem Dateisystem, ohne Rechte des Kernels und ohne Netz und prüft:
#   - Benutzer ohne Verwaltungsrechte; außerhalb der Volumes ist kein Verzeichnis beschreibbar (auch ohne --read-only)
#   - statische Dateien liegen fertig im Image, der Start sammelt sie nicht erst ein
#   - neue Volumes gehören dem Benutzer der Anwendung
#   - Django, Texterkennung, PDF, Word-Datei, Verschlüsselung und Unterprozesse laufen so, auch mit dem Profil der
#     Systemaufrufe (deploy/seccomp/anwendung.json)
#
#   deploy/scripts/images_pruefen.sh <image mandari> <image ingestor>
# =============================================================================

set -euo pipefail

MANDARI="${1:?Image der Anwendung fehlt}"
INGESTOR="${2:?Image des Ingestors fehlt}"

PROFIL="$(cd "$(dirname "${BASH_SOURCE[0]}")/../seccomp" && pwd)/anwendung.json"

fehler() { echo "FEHLER: $*" >&2; exit 1; }

# Was der Benutzer der Anwendung im Image ändern dürfte: nichts außer Heimatverzeichnis, Volumes und Zwischenablagen
beschreibbar() {
    docker run --rm --network none --entrypoint sh "$1" -c '
        find / -xdev \( -path /proc -o -path /sys -o -path /dev -o -path /tmp -o -path /var/tmp -o -path "$HOME" \
            -o -path /run/lock -o -path /app/media -o -path /app/files -o -path /app/data \) -prune \
            -o ! -type l -writable -print 2>/dev/null | head -20'
}

gehaertet() {
    local image="$1"
    shift
    # Wie x-haertung in docker-compose.yml
    docker run --rm -i --network none --read-only --cap-drop ALL --security-opt no-new-privileges:true \
        --security-opt "seccomp=$PROFIL" --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m -v /var/tmp \
        -e TMPDIR=/var/tmp -e XDG_CACHE_HOME=/tmp/cache --entrypoint "$1" "$image" "${@:2}"
}

for image in "$MANDARI" "$INGESTOR"; do
    echo "=== $image"
    nummer=$(docker run --rm --network none --entrypoint id "$image" -u)
    [ "$nummer" != "0" ] || fehler "$image läuft als root"
    gefunden=$(beschreibbar "$image")
    [ -z "$gefunden" ] || fehler "$image: für die Anwendung beschreibbar:
$gefunden"
    echo "Code nur lesbar (Benutzer $nummer)"
    gehaertet "$image" sh -c 'printf "#!/bin/sh\necho gestartet\n" > /tmp/fremd && chmod +x /tmp/fremd && ! /tmp/fremd 2>/dev/null' \
        || fehler "$image: Programm aus /tmp ließ sich starten"
    gehaertet "$image" tesseract --list-langs | grep -qx deu || fehler "$image: Texterkennung ohne deutsche Sprachdaten"
done

echo "=== Neue Volumes"
rechte() {
    docker run --rm --network none -v "$2" --entrypoint sh "$1" -c "touch '$2/probe' && rm '$2/probe'" \
        || fehler "$1: neues Volume $2 nicht beschreibbar"
}
rechte "$MANDARI" /app/media
rechte "$MANDARI" /app/files
rechte "$INGESTOR" /app/data
rechte "$INGESTOR" /app/files
echo "beschreibbar"

echo "=== Anwendung mit nur lesbarem Dateisystem"
gehaertet "$MANDARI" sh -c '
    [ -f staticfiles/staticfiles.json ] || { echo "Statische Dateien fehlen im Image"; exit 1; }
    ls staticfiles | wc -l
    SECRET_KEY=nur-fuer-die-pruefung DEBUG=false python manage.py check' < /dev/null || fehler "manage.py check scheitert"
gehaertet "$MANDARI" sh -c 'SECRET_KEY=nur-fuer-die-pruefung DEBUG=false python -' \
    < "$(dirname "$PROFIL")/funktionen_pruefen.py" || fehler "Funktion scheitert mit der Härtung"
gehaertet "$INGESTOR" python -m src.main --help < /dev/null > /dev/null || fehler "Ingestor startet nicht"
echo "In Ordnung"
