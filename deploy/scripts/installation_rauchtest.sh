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
# Prüfungen noch einmal. Dann die Härtung der Container (Issue #2076) und die beiden Härtungen aus Issue #1950:
# eingeschränkte ausgehende Verbindungen (deploy/scripts/firewall.sh) und verschlüsselt abgelegte Geheimnisse
# (deploy/geheimnisse), diese auch nach einem nachgestellten Neustart, in der Sicherung und zurück.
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
    # Auf den Rechnern von GitHub ist Port 443 beim Start von Caddy gelegentlich belegt: Hier steht, wovon
    echo "---------------- Ports 80 und 443 des Rechners"
    sudo ss -tanp '( sport = :80 or sport = :443 )' || true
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

schritt "Container-Härtung (DEPLOYMENT.md, „Container-Härtung“)"
# Im eigenen Container mit denselben Einstellungen: PDF, Texterkennung, Word, Verschlüsselung, gesperrte Aufrufe
docker compose run --rm -T mandari python - < deploy/seccomp/funktionen_pruefen.py || fehler "Funktion scheitert mit der Härtung"
for dienst in mandari worker worker-heavy worker-live ingestor caddy redis; do
    [ "$(docker inspect --format '{{.HostConfig.ReadonlyRootfs}}' "$(docker compose ps -q "$dienst")")" = true ] \
        || fehler "$dienst: Dateisystem beschreibbar"
done
for dienst in mandari worker worker-heavy worker-live ingestor; do
    docker compose exec -T "$dienst" sh -c 'grep -q "^Seccomp:.2" /proc/self/status && grep -q "^CapBnd:.0*$" /proc/self/status \
        && touch /var/tmp/probe && rm /var/tmp/probe && ! touch /app/probe 2>/dev/null' || fehler "$dienst: Härtung unvollständig"
    echo "  $dienst: nur lesbar, ohne Rechte des Kernels, eigenes Profil"
done
# Volumes ohne Programmstart: Zeile für /etc/fstab aus DEPLOYMENT.md, hier von Hand gesetzt und danach zurückgenommen
programm_aus_volume() {
    docker compose exec -T mandari sh -c 'printf "#!/bin/sh\necho gestartet\n" > /app/media/probe.sh && chmod +x /app/media/probe.sh
        /app/media/probe.sh 2>/dev/null || echo gesperrt; rm /app/media/probe.sh'
}
sudo mount -o bind,noexec,nosuid,nodev /var/lib/docker/volumes /var/lib/docker/volumes
docker compose up -d --force-recreate
pruefen "mit noexec für Volumes"
[ "$(programm_aus_volume)" = gesperrt ] || fehler "Programm aus einem Volume ließ sich starten"
echo "  Programm aus einem Volume: gesperrt"
docker compose down
sudo umount /var/lib/docker/volumes
docker compose up -d
pruefen "ohne noexec für Volumes"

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

schritt "Geheimnisse verschlüsselt ablegen (deploy/geheimnisse)"
geheimnisse() { sudo deploy/geheimnisse/geheimnisse.sh "$@"; }
# Kennt das veröffentlichte Image NAME_FILE noch nicht (Änderung noch nicht in dev), kommt der Stand von hier dazu
ergaenzt=false
for bild in mandari ingestor; do
    pakete=$(docker run --rm --entrypoint python "ghcr.io/mandarioss/$bild:$TAG" -c '
import importlib.util, pathlib
paket = pathlib.Path(importlib.util.find_spec("mandari_oparl").origin).parent
print("" if (paket / "geheimnisse.py").exists() else paket)')
    [ -n "$pakete" ] || continue
    ergaenzt=true
    echo "  $bild:$TAG liest noch keine Dateien, ergänzt um diesen Stand"
    if [ "$bild" = mandari ]; then
        eigene="COPY mandari/mandari/settings.py /app/mandari/
COPY --chmod=755 mandari/docker-entrypoint.sh /app/"
    else
        eigene="COPY ingestor/src/config.py /app/src/"
    fi
    docker build -q -t "ghcr.io/mandarioss/$bild:$TAG" -f - . <<DOCKERFILE
FROM ghcr.io/mandarioss/$bild:$TAG
COPY shared/mandari_oparl/geheimnisse.py $pakete/
$eigene
DOCKERFILE
done

vorher=$(mktemp)
cp .env "$vorher"
hashes=$(docker compose config --hash '*' | sort)
geheimnisse einrichten --ja
docker compose up -d --force-recreate
for name in SECRET_KEY ENCRYPTION_MASTER_KEY POSTGRES_PASSWORD REDIS_PASSWORD; do
    wert=$(sed -n "s/^$name=//p" "$vorher" | tr -d "\"'")
    [ -n "$wert" ] || fehler "$name fehlte schon in der .env"
    if grep -qF -- "$wert" .env; then fehler "$name steht noch in der .env"; fi
    # Was Docker je Container auf der Platte ablegt (dasselbe zeigt docker inspect)
    if sudo grep -rqF --include=config.v2.json -- "$wert" /var/lib/docker/containers; then
        fehler "$name steht in der Konfiguration eines Containers"
    fi
done
echo "  keine Geheimnisse in .env und Container-Konfiguration"

# Neustart des Servers nachstellen: /run ist leer, der Dienst entschlüsselt vor Docker
docker compose stop
sudo rm -rf /run/mandari
sudo systemctl restart mandari-geheimnisse.service
docker compose up -d
pruefen "Geheimnisse verschlüsselt"
geheimnisse status

# Ein Update holt die veröffentlichten Images; das geht erst, wenn sie NAME_FILE kennen
if [ "$UPDATE" = true ] && [ "$ergaenzt" = false ]; then
    sudo ./update.sh --tag "$TAG" --no-backup --no-cleanup
    pruefen "Update mit verschlüsselten Geheimnissen"
fi

sicherung=$(mktemp -d)
if ./backup.sh "$sicherung" --no-media --no-files > /dev/null; then fehler "Sicherung ohne root, obwohl ihr die Geheimnisse fehlen"; fi
sudo ./backup.sh "$sicherung" --no-media --no-files --verify | tee "$sicherung/ausgabe"
grep -q "Konfiguration (.env): verschlüsselt" "$sicherung/ausgabe" || fehler "Konfiguration fehlt in der Sicherung"

geheimnisse zurueck
[ "$(docker compose config --hash '*' | sort)" = "$hashes" ] || fehler "Nach „zurueck“ weicht die Konfiguration von vorher ab"
docker compose up -d --force-recreate
pruefen "Geheimnisse wieder in der .env"
rm -f "$vorher"

schritt "Rauchtest bestanden"
