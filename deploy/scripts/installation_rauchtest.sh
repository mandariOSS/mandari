#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# =============================================================================
# Rauchtest einer frischen Installation mit Docker Compose (Issue #962)
# =============================================================================
# Installiert mandari mit ./install.sh --unattended auf einem leeren Rechner (in der CI: dem Runner) und prüft:
#   - alle Dienste laufen und sind gesund (wie install.sh selbst sie prüft)
#   - /health/ready/ der Anwendung grün, Bürgerportal und Anmeldung über Caddy erreichbar
#   - Caddy sperrt Scanner-Pfade (/wp-login.php → 404)
#   - Admin-Konto angelegt, manage.py doctor ohne Fehler, jede Variable der .env kommt an
# Danach ./update.sh auf denselben Stand (zweiter Weg: Migrationen in zwei Phasen, Worker-Wechsel) und dieselben
# Prüfungen noch einmal. Zuletzt mit eingeschränkten ausgehenden Verbindungen (deploy/scripts/firewall.sh, Issue #1950).
#
# Nur auf einem Rechner ohne bestehende mandari-Installation starten: Das Skript legt Container, Volumes und eine
# .env im Wurzelverzeichnis des Repositorys an und lässt sie stehen.
#
#   deploy/scripts/installation_rauchtest.sh [--tag dev] [--ohne-update]
# =============================================================================

set -euo pipefail

WURZEL="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TAG="dev"
UPDATE=true
while [ $# -gt 0 ]; do
    case "$1" in
        --tag) TAG="${2:?--tag braucht einen Wert}"; shift ;;
        --ohne-update) UPDATE=false ;;
        *) echo "Unbekanntes Argument: $1" >&2; exit 2 ;;
    esac
    shift
done

schritt() { echo ""; echo "=== $*"; }
fehler() { echo "FEHLER: $*" >&2; exit 1; }

diagnose() {
    local status=$?
    [ "$status" -eq 0 ] && return
    echo ""
    echo "################ Diagnose (Exit $status) ################"
    (cd "$WURZEL" && docker compose ps -a) || true
    local dienst
    for dienst in $(cd "$WURZEL" && docker compose ps -a --services 2>/dev/null); do
        echo ""
        echo "---------------- $dienst"
        (cd "$WURZEL" && docker compose logs --tail 60 "$dienst") || true
    done
    [ -f "$WURZEL/logs/install.log" ] && { echo "---------------- install.log"; tail -80 "$WURZEL/logs/install.log"; }
    exit "$status"
}
trap diagnose EXIT

cd "$WURZEL"
[ ! -f .env ] || fehler "Es gibt schon eine .env: kein leerer Rechner."

export DOMAIN=localhost
export ADMIN_EMAIL="rauchtest@example.org"
ADMIN_PASSWORD="$(head -c 24 /dev/urandom | base64 | tr -d '/+=' | head -c 24)"
export ADMIN_PASSWORD

pruefen() {
    schritt "Dienste ($1)"
    docker compose ps
    local dienst status gesund container ungesund=""
    # Alle Dienste der Konfiguration (ohne Profile wie pgbouncer und pdf), auch solche ohne Container
    for dienst in $(docker compose config --services); do
        container=$(docker compose ps -a -q "$dienst")
        if [ -z "$container" ]; then
            echo "  $dienst: kein Container"
            ungesund="$ungesund $dienst"
            continue
        fi
        status=$(docker inspect --format '{{.State.Status}}' "$container")
        gesund=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}ohne{{end}}' "$container")
        # Gesundheitsprüfungen brauchen nach einem Neustart einige Sekunden, die Website beim ersten Start Minuten:
        # bis zu fünf Minuten auf „healthy“ warten
        local versuch
        for versuch in $(seq 1 60); do
            [ "$gesund" = "starting" ] || [ "$gesund" = "unhealthy" ] || break
            sleep 5
            gesund=$(docker inspect --format '{{.State.Health.Status}}' "$container")
        done
        echo "  $dienst: $status, $gesund"
        if [ "$status" != "running" ] || { [ "$gesund" != "healthy" ] && [ "$gesund" != "ohne" ]; }; then
            ungesund="$ungesund $dienst"
        fi
    done
    [ -z "$ungesund" ] || fehler "Nicht gesund:$ungesund"

    schritt "Seiten ($1)"
    docker exec mandari curl -fsS -H "Host: localhost" http://localhost:8000/health/ready/ || fehler "/health/ready/ nicht grün"
    echo ""
    local code
    for pfad in /insight/ /accounts/login/; do
        # Caddy liefert localhost je nach Version über https mit eigener Zertifizierungsstelle: -k, Weiterleitungen folgen
        code=$(curl -sk -L -o /dev/null -w '%{http_code}' "http://localhost$pfad")
        echo "  $pfad: $code"
        [ "$code" = "200" ] || fehler "$pfad über Caddy: HTTP $code"
    done
    code=$(curl -sk -L -o /dev/null -w '%{http_code}' "http://localhost/wp-login.php")
    echo "  /wp-login.php: $code"
    [ "$code" = "404" ] || fehler "Scanner-Pfad nicht gesperrt (HTTP $code)"

    schritt "Admin-Konto ($1)"
    docker exec mandari python manage.py shell -c \
        "from django.contrib.auth import get_user_model; import sys; sys.exit(0 if get_user_model().objects.mit_email('$ADMIN_EMAIL').filter(is_superuser=True).exists() else 1)" \
        || fehler "Admin-Konto fehlt"
    echo "vorhanden"

    schritt "manage.py doctor mit Abgleich der .env ($1)"
    docker exec -i mandari python manage.py doctor --env-datei - < .env || fehler "manage.py doctor meldet Fehler"
}

schritt "install.sh --unattended --tag $TAG"
./install.sh --unattended --tag "$TAG"
pruefen "Installation"

if [ "$UPDATE" = true ]; then
    schritt "update.sh --tag $TAG"
    ./update.sh --tag "$TAG" --no-backup --no-cleanup
    pruefen "Update"
fi

schritt "Ausgehende Verbindungen (deploy/scripts/firewall.sh)"
# offen: Verbindung kommt zustande; gesperrt: sofort abgewiesen (RST der Regel), nicht nur unerreichbar
verbindung() {
    docker exec mandari python -c '
import socket, sys
try:
    socket.create_connection((sys.argv[1], int(sys.argv[2])), 10).close()
    print("offen")
except ConnectionRefusedError:
    print("gesperrt")
except OSError as fehler:
    print(type(fehler).__name__)
' "$1" "$2"
}
erwarte() {
    local ist
    ist=$(verbindung "$1" "$2")
    echo "  $1:$2: $ist"
    [ "$ist" = "$3" ] || fehler "$1:$2 ist $ist, erwartet: $3"
}
sudo deploy/scripts/firewall.sh einrichten
# Ein zweiter Lauf ersetzt die Regeln, statt sie zu verdoppeln
sudo deploy/scripts/firewall.sh anwenden
[ "$(sudo iptables -S DOCKER-USER | grep -c -- '-j MANDARI-')" = 1 ] || fehler "Sprung in die Kette fehlt oder ist doppelt"
erwarte ghcr.io 443 offen
erwarte postgres 5432 offen
erwarte 1.1.1.1 853 gesperrt
erwarte 169.254.169.254 80 gesperrt
erwarte 10.255.255.1 443 gesperrt
pruefen "mit Firewall"
sudo deploy/scripts/firewall.sh status
sudo deploy/scripts/firewall.sh entfernen
if sudo deploy/scripts/firewall.sh status; then fehler "Regeln nach „entfernen“ noch da"; fi

schritt "Rauchtest bestanden"
