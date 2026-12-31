#!/bin/bash
# =============================================================================
# Mandari - Zero-Downtime Update Script
# =============================================================================
# Updates Mandari ohne Ausfallzeit:
#   1. Images vorziehen (alter Container läuft weiter)
#   2. Worker (Ingestor) anhalten, Migrationen via temporären Container (vor dem Swap)
#   3. Worker für Ereignisse und Aufträge mit neuem Image, dann Container einzeln tauschen
#      (Reihenfolge Migration → Worker → Web; Caddy puffert Requests)
#   4. Health-Check + automatisches Rollback bei Fehler
#   5. Nach den Post-Deploy-Migrationen die übrigen Worker mit neuem Image starten
#
# Usage:
#   ./update.sh                # Update auf latest
#   ./update.sh --tag v0.11.0  # Bestimmte Version (https://github.com/mandariOSS/mandari/releases)
#   ./update.sh --tag dev      # Entwicklungsstand (Zweig dev, instabil)
#   ./update.sh v0.11.0        # Bestimmte Version (Rückwärtskompatibilität)
#   ./update.sh --no-backup    # Backup überspringen
#   ./update.sh --no-cleanup   # Image-Cleanup überspringen
#   ./update.sh --rollback     # Auf vorherige Version zurück (gesperrt, wenn sie vorhandene Daten falsch läse;
#                              #   bewusst trotzdem: RUECKFALL_TROTZDEM=1 ./update.sh --rollback)
#   ./update.sh --dry-run      # Nur prüfen, nichts ändern
#   ./update.sh --auto-einrichten  # Automatische Updates in der Nacht einrichten (Crontab, AUTO_UPDATE in .env)
#   ./update.sh --auto         # Neue Patch-Version einspielen, falls es eine gibt (so ruft es die Crontab auf)
# =============================================================================

set -euo pipefail

# Container-Namen folgen dem Compose-Projektnamen (siehe docker-compose.yml)
COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-mandari}"
export COMPOSE_PROJECT_NAME
APP_CONTAINER="${COMPOSE_PROJECT_NAME}"
DB_CONTAINER="${COMPOSE_PROJECT_NAME}-postgres"
WEBSITE_CONTAINER="${COMPOSE_PROJECT_NAME}-website"

# Dienste, die während der Migrationen stehen (wie WORKER_SERVICES in deploy/scripts/deploy.sh).
# Der Ingestor – und ein getrennter OCR-Worker, falls in einer eigenen Compose-Datei betrieben –
# schreiben in Tabellen, die Migrationen ändern; liefen sie weiter, bräche ein Durchlauf ab.
# Überschreibbar per Umgebung oder .env, z. B.
# WORKER_SERVICES="ingestor ocr-worker". Dienste, die Compose nicht kennt,
# werden übersprungen (bei der Vorgabe ohne Hinweis).
WORKER_SERVICES_DEFAULT="ingestor worker worker-heavy worker-live"

# Dienste mit dem Anwendungs-Image, die nach den Migrationen immer auf das neue Image wechseln
# (Issue #479) – auch wenn ein eigenes WORKER_SERVICES sie nicht nennt; dann laufen sie während
# der Migrationen weiter. Nicht definierte Dienste werden übersprungen.
APP_IMAGE_SERVICES="worker worker-heavy worker-live"

# Worker für Ereignisse, Aufträge und Zeitpläne (manage.py events_worker, Issue #509): stehen wie
# die übrigen Worker während der Migrationen, starten aber VOR dem Umschalten der Anwendung
# (Reihenfolge Migration → Worker → Web). So arbeitet der neue Stand Aufträge und Ereignisse der
# neuen Webprozesse von Anfang an ab. worker-heavy bedient nur ocr und ai, worker-live nur live
# (docker-compose.yml).
# Nicht definierte Dienste werden übersprungen.
EARLY_WORKER_SERVICES="worker worker-heavy worker-live"

# Weitere Webprozesse mit dem Anwendungs-Image (Prozessrolle web-public, Issue #1593): tauschen direkt nach der
# Anwendung und mit ihr zurück. Nur, wenn Compose den Dienst kennt (Profil web-public aktiv).
WEB_SERVICES="web-public"

# Anwendungs-Images mit IMAGE_TAG; nur falls "docker compose config --images" nichts liefert
APP_IMAGES_DEFAULT="ghcr.io/mandarioss/mandari ghcr.io/mandarioss/ingestor ghcr.io/mandarioss/website"
RELEASES_URL="https://github.com/mandariOSS/mandari/releases"

# =============================================================================
# Configuration
# =============================================================================
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
NC='\033[0m'

# State
ROLLBACK_IMAGES=()
UPDATE_FAILED=false
RUECKFALL_GESUND=false

# Log file
mkdir -p "$SCRIPT_DIR/logs"
UPDATE_LOG="$SCRIPT_DIR/logs/update.log"

# Automatische Updates (Issue #1949): Protokoll und Merker (zuletzt gemeldete Version, gescheiterte Version)
AUTO_LOG="$SCRIPT_DIR/logs/auto-update.log"
AUTO_GEMELDET="$SCRIPT_DIR/logs/.auto-update-gemeldet"
AUTO_GESCHEITERT="$SCRIPT_DIR/logs/.auto-update-gescheitert"
# Exit-Code eines Updates, das auf die vorherige Version zurückgefallen ist
EXIT_ZURUECKGESETZT=3

# =============================================================================
# Helper Functions
# =============================================================================
log() {
    echo -e "${GREEN}[MANDARI]${NC} $1"
}

warn() {
    echo -e "${YELLOW}[WARNING]${NC} $1"
}

error() {
    echo -e "${RED}[ERROR]${NC} $1"
    exit 1
}

info() {
    echo -e "${BLUE}[INFO]${NC} $1"
}

# Wie error, aber mit eigenem Exit-Code, wenn die vorherige Version wieder gesund läuft (für --auto)
zurueckgesetzt() {
    echo -e "${RED}[ERROR]${NC} $1"
    if [ "$RUECKFALL_GESUND" = true ]; then exit "$EXIT_ZURUECKGESETZT"; fi
    exit 1
}

# Sicheres Lesen einzelner Werte aus .env (kein source = keine Code-Injection)
get_env_var() {
    local key="$1"
    local default="${2:-}"
    local val
    val=$(grep -E "^${key}=" .env 2>/dev/null | head -1 | cut -d'=' -f2-)
    echo "${val:-$default}"
}

# git im Verzeichnis der Installation, auch mit sudo als dessen Eigentümer: Als root lehnt git ein fremdes Repository
# ab, und neue Dateien gehörten danach root
repo() {
    local besitzer=root
    if [ "$(id -u)" -eq 0 ]; then besitzer=$(stat -c %U .git); fi
    if [ "$besitzer" = root ]; then
        git "$@"
    else
        runuser -u "$besitzer" -- env HOME="$(getent passwd "$besitzer" | cut -d: -f6)" git "$@"
    fi
}

# Zeilen der .env, die die laufende Anwendung nicht mit diesem Wert kennt. Seit Anwendung und Worker die .env
# über env_file lesen (Issue #962), gelten auch Zeilen, die vorher wirkungslos dort standen (etwa
# ADMIN_ALLOWED_NETWORKS, EMAIL_*). Nur ein Hinweis vor dem Update; geändert wird nichts.
warn_newly_effective_env() {
    local laufend zeile key wert neu=""
    laufend=$(docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$APP_CONTAINER" 2>/dev/null) || return 0
    [ -n "$laufend" ] || return 0
    while IFS= read -r zeile; do
        key="${zeile%%=*}"
        wert="${zeile#*=}"
        case "$key" in
            # Liest nur Compose oder ein Skript, oder Compose setzt den Wert im Container selbst
            DOMAIN|ACME_EMAIL|TZ|IMAGE_TAG|AUTO_UPDATE|REDIS_PASSWORD|REDIS_MAXMEMORY|WORKER_SERVICES|S3_BACKUP_BUCKET) continue ;;
            DATABASE_URL|REDIS_URL|ELASTICSEARCH_URL|DEBUG|SITE_URL) continue ;;
            POSTGRES_*|WEBSITE_*|COMPOSE_*|INGESTOR_*|MANDARI_*|PGBOUNCER_*|WORKER_HEAVY_*|BACKUP_*|DATA_*|DEV_*) continue ;;
        esac
        # Werte mit Ersetzungen (${…}) lassen sich hier nicht vergleichen
        case "$wert" in *'$'*) continue ;; esac
        wert="${wert%\"}"; wert="${wert#\"}"; wert="${wert%\'}"; wert="${wert#\'}"
        grep -qxF -- "$key=$wert" <<< "$laufend" || neu="$neu $key"
    done < <(grep -E '^[A-Z][A-Z0-9_]*=' .env 2>/dev/null || true)
    if [ -n "$neu" ]; then
        warn "Diese Zeilen der .env gelten nach dem Update (bisher ohne Wirkung oder mit anderem Wert):"
        warn " $neu"
        warn "  Bitte vorher prüfen, z. B. sperrt ADMIN_ALLOWED_NETWORKS den Admin auf die genannten Netze."
    fi
    return 0
}

# Run a command with spinner, output goes to log file
# Usage: run_step "Description" command arg1 arg2 ...
run_step() {
    local description="$1"
    shift

    local spin_chars='⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏'
    local i=0

    # Start command in background, output to log
    "$@" >> "$UPDATE_LOG" 2>&1 &
    local pid=$!

    # Show spinner
    printf "  %-30s " "$description"
    while kill -0 "$pid" 2>/dev/null; do
        printf "\b${spin_chars:$i:1}"
        i=$(( (i + 1) % ${#spin_chars} ))
        sleep 0.1
    done

    # Check exit code
    wait "$pid"
    local exit_code=$?

    if [ $exit_code -eq 0 ]; then
        printf "\b${GREEN}✓${NC}\n"
    else
        printf "\b${RED}✗${NC}\n"
        warn "Fehlgeschlagen! Details: cat $UPDATE_LOG"
    fi

    return $exit_code
}

# Warte bis Container healthy ist (mit Spinner + Go-Template-Fix)
wait_for_healthy() {
    local container=$1
    local max_attempts=${2:-45}
    local attempt=0
    local spin_chars='⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏'
    local i=0

    while [ $attempt -lt $max_attempts ]; do
        local status
        status=$(docker inspect --format='{{if .State.Health}}{{.State.Health.Status}}{{else}}no-healthcheck{{end}}' "$container" 2>/dev/null || echo "unknown")

        if [ "$status" = "healthy" ]; then
            return 0
        fi

        if [ "$status" = "unhealthy" ]; then
            return 1
        fi

        # Container ohne Healthcheck gelten als OK wenn sie laufen
        if [ "$status" = "no-healthcheck" ]; then
            local running
            running=$(docker inspect --format='{{.State.Status}}' "$container" 2>/dev/null || echo "")
            if [ "$running" = "running" ]; then
                return 0
            fi
        fi

        attempt=$((attempt + 1))
        printf "\b${spin_chars:$i:1}"
        i=$(( (i + 1) % ${#spin_chars} ))
        sleep 2
    done

    return 1
}

# Aktuelles Image eines Containers speichern
get_current_image() {
    local container=$1
    docker inspect --format='{{.Config.Image}}' "$container" 2>/dev/null || echo ""
}

# Container-Swap: einzelnen Service mit neuem Image starten
swap_container() {
    local service=$1
    local container=$2
    local max_health_wait=${3:-45}

    local old_image
    old_image=$(get_current_image "$container")

    if [ -z "$old_image" ]; then
        warn "$container läuft nicht — starte neu"
        docker compose up -d --no-deps "$service" >> "$UPDATE_LOG" 2>&1
    else
        ROLLBACK_IMAGES+=("$service=$old_image")
        docker compose up -d --no-deps "$service" >> "$UPDATE_LOG" 2>&1
    fi

    printf "  %-30s " "$service"
    if wait_for_healthy "$container" "$max_health_wait"; then
        printf "\b${GREEN}✓ healthy${NC}\n"
        return 0
    else
        printf "\b${RED}✗ FAILED${NC}\n"
        return 1
    fi
}

# Gibt es das Image? 0 = vorhanden, 1 = fehlt, 2 = nicht prüfbar (Registry nicht erreichbar o. Ä.).
# "docker manifest inspect" lädt nichts herunter; ältere Docker-Versionen ohne den Befehl entscheiden
# per "docker pull".
image_status() {
    local ref="$1" ausgabe
    if ausgabe=$(docker manifest inspect "$ref" 2>&1); then
        return 0
    fi
    # Here-String statt Pipe: grep -q beendet früh, unter pipefail zählte sonst der Abbruch von printf (#695)
    if grep -qiE 'no such manifest|manifest unknown|manifest .*not found' <<< "$ausgabe"; then
        return 1
    fi
    if docker pull -q "$ref" >> "$UPDATE_LOG" 2>&1; then
        return 0
    fi
    if grep -qiE 'not found|manifest unknown' <<< "$ausgabe"; then
        return 1
    fi
    return 2
}

# Anwendungs-Images dieser Installation für das Tag $1 (aus der Compose-Konfiguration, eine Zeile je Image)
app_images() {
    local tag="$1" images
    images=$(IMAGE_TAG="$tag" docker compose config --images 2>/dev/null \
        | awk -v t=":$tag" 'length($0) > length(t) && substr($0, length($0) - length(t) + 1) == t' | sort -u || true)
    if [ -z "$images" ]; then
        images=$(for image in $APP_IMAGES_DEFAULT; do echo "$image:$tag"; done)
    fi
    echo "$images"
}

# Gibt es für die Zielversion alle Anwendungs-Images? Vor jeder Änderung prüfen (Issue #698): Sonst brach
# "docker compose pull" erst ab, nachdem die .env schon die neue Version nannte.
check_image_tag() {
    local tag="$1" ref rc fehlend="" unklar=""
    log "Images für Version „$tag“ prüfen..."
    for ref in $(app_images "$tag"); do
        rc=0
        image_status "$ref" || rc=$?
        case $rc in
            0) printf "  %-40s ${GREEN}✓${NC}\n" "${ref##*/}" ;;
            1) printf "  %-40s ${RED}fehlt${NC}\n" "${ref##*/}"; fehlend="$fehlend ${ref##*/}" ;;
            *) printf "  %-40s ${YELLOW}nicht abrufbar${NC}\n" "${ref##*/}"; unklar="$unklar ${ref##*/}" ;;
        esac
    done
    if [ -n "$fehlend" ]; then
        echo ""
        warn "Für die Version „$tag“ gibt es nicht alle Images (fehlt:$fehlend)."
        echo "  Mögliche Werte für --tag:"
        echo "    latest     jüngster Stand von main (Vorgabe; keine feste Version, kein automatischer Rückfall)"
        echo "    dev        Entwicklungsstand (Zweig dev, instabil, nicht für den Produktivbetrieb)"
        echo "    v0.11.0    eine veröffentlichte Version mit führendem „v“, siehe $RELEASES_URL"
        return 1
    fi
    if [ -n "$unklar" ]; then
        echo ""
        warn "Die Images für „$tag“ sind nicht abrufbar ($unklar)."
        echo "  Ist ghcr.io von diesem Server erreichbar? Test: docker pull ghcr.io/mandarioss/mandari:$tag"
        echo "  Details: cat $UPDATE_LOG"
        return 1
    fi
}

# IMAGE_TAG aus .env.pre-update (Stand vor dem Update), leer ohne Datei
vorheriger_tag() {
    local val=""
    if [ -f ".env.pre-update" ]; then
        val=$(grep -E "^IMAGE_TAG=" .env.pre-update 2>/dev/null | head -1 | cut -d'=' -f2- || true)
    fi
    echo "${val:-latest}"
}

# Darf das Image $2 (Ziel) nach dem laufenden Image $1 starten? Manche Daten liest ein älteres Image falsch, etwa
# persönliche Freigaben (Issue #582, work.0120) als Freigabe an die ganze Organisation. Das laufende Image nennt mit
# "manage.py rueckfall_pruefen" (Exit 3) je Datenart die Migration, die das Ziel kennen muss ("BRAUCHT <app>
# <migration>"), das Ziel-Image zeigt mit showmigrations, ob es sie kennt. 0 = erlaubt; sonst Begründung und 1. Lässt
# sich nichts prüfen: nur, wenn das Ziel jede eingespielte Migration seiner Apps kennt. Wie in deploy/scripts/deploy.sh.
rueckfall_erlaubt() {
    local laufend="$1" ziel="$2" pruefung migrationen rc=0 fehlt=0 app migration
    pruefung=$(mktemp)
    log "Rückfallprüfung ($laufend → $ziel)"
    IMAGE_TAG="$laufend" docker compose run --rm --no-deps -T mandari python manage.py rueckfall_pruefen \
        < /dev/null > "$pruefung" 2>&1 || rc=$?
    grep -vE '^\{"ts"' "$pruefung" | tail -20 | tee -a "$UPDATE_LOG" || true
    if [ "$rc" -eq 0 ]; then
        rm -f "$pruefung"
        return 0
    fi
    if grep -q "Unknown command: 'rueckfall_pruefen'" "$pruefung"; then
        # Ein Stand vor dieser Prüfung kennt auch die Daten nicht, die sie meldet: Er liest sie schon so wie das Ziel
        rm -f "$pruefung"
        return 0
    fi
    if [ "$rc" -ne 3 ]; then
        # Nicht prüfbar (etwa ein Image, das nicht startet): Kennt das Ziel jede eingespielte Migration seiner Apps,
        # gibt es keine Daten, die es falsch läse (sie bräuchten eine Migration, die es nicht kennt)
        warn "Rückfallprüfung mit $laufend nicht möglich (Exit $rc)"
        rm -f "$pruefung"
        ziel_kennt_alle_migrationen "$ziel"
        return
    fi
    if ! grep -q '^BRAUCHT ' "$pruefung"; then
        warn "Rückfallprüfung: Exit 3 ohne BRAUCHT-Zeile, nichts prüfbar"
        rm -f "$pruefung"
        return 1
    fi
    migrationen=$(mktemp)
    for app in $(awk '$1 == "BRAUCHT" { print $2 }' "$pruefung" | sort -u || true); do
        if ! IMAGE_TAG="$ziel" docker compose run --rm --no-deps -T mandari python manage.py showmigrations "$app" \
            < /dev/null > "$migrationen" 2>&1; then
            warn "Migrationen von $app in $ziel nicht lesbar"
            fehlt=1
            continue
        fi
        for migration in $(awk -v app="$app" '$1 == "BRAUCHT" && $2 == app { print $3 }' "$pruefung" || true); do
            if ! grep -Eq "\] $migration\$" "$migrationen"; then
                warn "$ziel kennt $app.$migration nicht"
                fehlt=1
            fi
        done
    done
    rm -f "$pruefung" "$migrationen"
    [ "$fehlt" -eq 0 ]
}

# Für "manage.py shell -c" im Ziel-Image: Zahl der eingespielten Migrationen seiner Apps, die es nicht kennt
UNBEKANNTE_MIGRATIONEN_PY='from django.db import connection; from django.db.migrations.loader import MigrationLoader; from django.db.migrations.recorder import MigrationRecorder; l = MigrationLoader(connection, ignore_no_migrations=True); bekannt = set(l.disk_migrations) | {r for m in l.disk_migrations.values() for r in m.replaces}; print("UNBEKANNTE_MIGRATIONEN", len({k for k in MigrationRecorder(connection).applied_migrations() if k[0] in l.migrated_apps} - bekannt))'

ziel_kennt_alle_migrationen() {
    local unbekannt
    unbekannt=$(mktemp)
    if IMAGE_TAG="$1" docker compose run --rm --no-deps -T mandari python manage.py shell -c "$UNBEKANNTE_MIGRATIONEN_PY" \
        < /dev/null > "$unbekannt" 2>&1 && grep -qx "UNBEKANNTE_MIGRATIONEN 0" "$unbekannt"; then
        rm -f "$unbekannt"
        return 0
    fi
    tail -20 "$unbekannt" >> "$UPDATE_LOG" 2>&1 || true
    warn "$1 kennt nicht alle eingespielten Migrationen oder ist nicht prüfbar"
    rm -f "$unbekannt"
    return 1
}

# Rückfall prüfen (rueckfall_erlaubt) bei angehaltener Anwendung: Während der Prüfung entstehen keine Daten mehr, die
# die vorherige Version falsch läse. Gesperrt: die Anwendung (laufende Version) wieder starten und abbrechen.
rueckfall_pruefen_oder_abbrechen() {
    local laufend ziel
    laufend=$(get_env_var IMAGE_TAG latest)
    ziel=$(vorheriger_tag)
    if ! docker compose stop mandari >> "$UPDATE_LOG" 2>&1; then
        # Läuft mandari weiter, könnten zwischen Prüfung und Rückfall noch Daten entstehen, die das Ziel falsch läse:
        # dann nur zurück, wenn das Ziel jede eingespielte Migration kennt (dann gibt es nichts, was es falsch läse)
        warn "mandari ließ sich nicht anhalten: Rückfall nur, wenn $ziel jede eingespielte Migration kennt"
        if ziel_kennt_alle_migrationen "$ziel"; then
            return 0
        fi
        docker compose up -d --no-deps mandari >> "$UPDATE_LOG" 2>&1 || true
        error "Rückfall auf $ziel gesperrt: mandari ließ sich nicht anhalten, und $ziel kennt nicht alle eingespielten Migrationen (Log: $UPDATE_LOG). $laufend läuft weiter. Bewusst trotzdem: RUECKFALL_TROTZDEM=1 ./update.sh --rollback"
    fi
    if rueckfall_erlaubt "$laufend" "$ziel"; then
        return 0
    fi
    docker compose up -d --no-deps mandari >> "$UPDATE_LOG" 2>&1 || true
    error "Rückfall auf $ziel gesperrt: $ziel würde vorhandene Daten falsch lesen, oder es ließ sich nicht prüfen (Log: $UPDATE_LOG). $laufend läuft weiter. Erst bereinigen (DEPLOYMENT.md, Abschnitt Rollback), dann erneut; bewusst trotzdem: RUECKFALL_TROTZDEM=1 ./update.sh --rollback"
}

# Rollback eines einzelnen Services auf vorheriges Image
rollback_service() {
    local service=$1
    local old_image=$2

    warn "Rollback: $service → $old_image"
    docker compose stop "$service" 2>/dev/null || true

    local container
    container=$(docker compose ps -q "$service" 2>/dev/null || echo "")
    if [ -n "$container" ]; then
        docker rm -f "$container" 2>/dev/null || true
    fi

    if [ -f ".env.pre-update" ]; then
        cp .env.pre-update .env
        docker compose up -d --no-deps "$service"
    fi
}

# Dienste aus der Liste $1, die Compose kennt – in der gegebenen Reihenfolge, ohne Doppelte.
# Mit $2 = warn wird jeder unbekannte Dienst gemeldet (Hinweise auf stderr, Ergebnis auf stdout).
defined_services() {
    local wanted="$1" mode="${2:-}" defined svc result=""
    wanted="${wanted//\"/}"
    wanted="${wanted//\'/}"
    defined=$(docker compose config --services 2>/dev/null || true)
    for svc in $wanted; do
        case " $result " in
            *" $svc "*) continue ;;
        esac
        # Ohne -q: grep liest die Liste zu Ende. Mit -q endet es beim ersten Treffer, printf bekommt beim
        # Weiterschreiben "Broken pipe", und unter pipefail gälte der Dienst als nicht definiert (#695).
        if printf '%s\n' "$defined" | grep -xF -- "$svc" > /dev/null; then
            result="$result $svc"
        elif [ "$mode" = "warn" ]; then
            warn "Dienst '$svc' aus WORKER_SERVICES ist nicht definiert – übersprungen." >&2
        fi
    done
    echo "${result# }"
}

# Worker, die während der Migrationen stehen: WORKER_SERVICES aus Umgebung oder .env,
# sonst die Vorgabe; beschränkt auf Dienste, die Compose kennt
resolve_workers() {
    local configured
    configured="${WORKER_SERVICES:-$(get_env_var WORKER_SERVICES "")}"
    if [ -n "$configured" ]; then
        defined_services "$configured" warn
    else
        defined_services "$WORKER_SERVICES_DEFAULT"
    fi
}

# Angehaltene Worker; start_workers startet sie (mit dem dann gültigen Image) wieder –
# auch beim Abbruch des Skripts (trap), damit kein Worker dauerhaft steht.
STOPPED_WORKERS=""
# Von start_workers bereits mit dem neuen Image gestartete Worker
STARTED_WORKERS=""

stop_workers() {
    local workers
    workers=$(resolve_workers)
    if [ -z "$workers" ]; then
        info "  Keine Worker anzuhalten"
        return 0
    fi
    STOPPED_WORKERS="$workers"
    # shellcheck disable=SC2086  # Dienstliste bewusst aufgeteilt
    run_step "Worker anhalten ($workers)" docker compose stop $workers || \
        error "Worker konnten nicht angehalten werden. Update abgebrochen, keine Migration eingespielt."
}

start_workers() {
    [ -n "$STOPPED_WORKERS" ] || return 0
    local workers="$STOPPED_WORKERS"
    STOPPED_WORKERS=""
    STARTED_WORKERS="$workers"
    # shellcheck disable=SC2086  # Dienstliste bewusst aufgeteilt
    if docker compose up -d --no-deps $workers >> "$UPDATE_LOG" 2>&1; then
        printf "  %-30s ${GREEN}✓${NC}\n" "$workers"
    else
        printf "  %-30s ${RED}✗${NC}\n" "$workers"
        warn "Worker nicht gestartet — von Hand: docker compose up -d --no-deps $workers"
    fi
}

# Vor der Anwendung gestartete Worker (EARLY_WORKER_SERVICES)
EARLY_STARTED=""

# Migration → Worker → Web: die Worker aus EARLY_WORKER_SERVICES mit dem neuen Image starten, bevor
# die Anwendung umschaltet. Sie bleiben in STOPPED_WORKERS: Bricht das Update ab, startet der trap
# sie mit der dann gültigen (zurückgesetzten) .env neu, sonst ist der Start in Phase 5 wirkungslos.
start_early_workers() {
    local svc container
    for svc in $(defined_services "$EARLY_WORKER_SERVICES"); do
        container="${COMPOSE_PROJECT_NAME}-${svc}"
        EARLY_STARTED="$EARLY_STARTED $svc"
        if ! docker compose up -d --no-deps "$svc" >> "$UPDATE_LOG" 2>&1; then
            printf "  %-30s ${RED}✗${NC}\n" "$svc"
            warn "$svc nicht gestartet — von Hand: docker compose up -d --no-deps $svc"
            continue
        fi
        printf "  %-30s " "$svc"
        if wait_for_healthy "$container" 45; then
            printf "\b${GREEN}✓ healthy${NC}\n"
        else
            printf "\b${YELLOW}⚠ ohne Lebenszeichen${NC}\n"
            warn "$svc meldet kein Lebenszeichen — prüfe: docker logs $container"
        fi
    done
}

# Weitere Webprozesse (WEB_SERVICES) wie die Anwendung tauschen. Wird einer nicht gesund, beantwortet die Anwendung
# das Portal (zweites Ziel in PORTAL_UPSTREAMS); das Update bricht deshalb nicht ab.
swap_web_services() {
    local svc
    for svc in $(defined_services "$WEB_SERVICES"); do
        if ! swap_container "$svc" "${COMPOSE_PROJECT_NAME}-$svc" 45; then
            warn "$svc nicht gesund — das Portal beantwortet mandari. Prüfe: docker logs ${COMPOSE_PROJECT_NAME}-$svc"
        fi
    done
}

# APP_IMAGE_SERVICES, die nicht schon als Worker gestartet wurden, auf das neue Image bringen
update_app_image_services() {
    local svc
    for svc in $(defined_services "$APP_IMAGE_SERVICES"); do
        case " $STARTED_WORKERS $EARLY_STARTED " in
            *" $svc "*) continue ;;
        esac
        if docker compose up -d --no-deps "$svc" >> "$UPDATE_LOG" 2>&1; then
            printf "  %-30s ${GREEN}✓${NC}\n" "$svc"
        else
            printf "  %-30s ${RED}✗${NC}\n" "$svc"
            warn "$svc nicht aktualisiert — von Hand: docker compose up -d --no-deps $svc"
        fi
    done
}

is_stopped_worker() {
    case " $STOPPED_WORKERS " in
        *" $1 "*) return 0 ;;
        *) return 1 ;;
    esac
}

trap start_workers EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Verifikation aller Container (wie install.sh)
verify_installation() {
    log "Verifikation..."
    echo ""

    local all_ok=true

    local containers="mandari-postgres mandari-redis mandari-elasticsearch mandari mandari-website mandari-caddy mandari-ingestor"
    # Worker nur prüfen, wenn die Installation sie definiert (ältere Compose-Dateien ohne sie)
    local svc
    for svc in $(defined_services "worker worker-heavy worker-live"); do
        containers="$containers mandari-$svc"
    done

    for container in $containers; do
        local status
        local health
        status=$(docker inspect --format='{{.State.Status}}' "$container" 2>/dev/null || echo "missing")
        health=$(docker inspect --format='{{if .State.Health}}{{.State.Health.Status}}{{else}}no-healthcheck{{end}}' "$container" 2>/dev/null || echo "no-healthcheck")

        local label
        case "$container" in
            mandari-postgres)    label="PostgreSQL" ;;
            mandari-redis)       label="Redis" ;;
            mandari-elasticsearch) label="Elasticsearch" ;;
            mandari)             label="Mandari" ;;
            mandari-website)     label="Website" ;;
            mandari-caddy)       label="Caddy" ;;
            mandari-ingestor)    label="Ingestor" ;;
            mandari-worker)      label="Worker" ;;
            mandari-worker-heavy) label="Worker OCR/KI" ;;
            mandari-worker-live) label="Worker Live" ;;
        esac

        printf "  %-14s " "$label"
        if [ "$status" = "running" ]; then
            if [ "$health" = "healthy" ]; then
                echo -e "${GREEN}✓ healthy${NC}"
            elif [ "$health" = "no-healthcheck" ] || [ -z "$health" ] || [ "$health" = "none" ]; then
                echo -e "${GREEN}✓ running${NC}"
            elif [ "$health" = "starting" ]; then
                echo -e "${YELLOW}⏳ starting${NC}"
            else
                echo -e "${YELLOW}⚠ $health${NC}"
                all_ok=false
            fi
        else
            echo -e "${RED}✗ $status${NC}"
            all_ok=false
        fi
    done

    echo ""

    # Check HTTPS access
    local domain
    domain=$(get_env_var DOMAIN localhost)
    if [ "$domain" != "localhost" ]; then
        printf "  %-14s " "HTTPS"
        if command -v curl &>/dev/null; then
            local http_code
            http_code=$(curl -sk -o /dev/null -w '%{http_code}' "https://${domain}/health/" 2>/dev/null || echo "000")
            if [ "$http_code" = "200" ]; then
                echo -e "${GREEN}✓ https://${domain} erreichbar${NC}"
            elif [ "$http_code" = "000" ]; then
                echo -e "${YELLOW}⚠ Nicht erreichbar${NC}"
            else
                echo -e "${YELLOW}⚠ HTTP $http_code${NC}"
            fi
        fi
        echo ""
    fi

    if [ "$all_ok" = "false" ]; then
        echo ""
        warn "Einige Services sind nicht healthy."
        echo ""
        echo "  Fehlerbehebung:"
        echo "    Logs ansehen:     docker compose logs -f <service>"
        echo "    Neustart:         docker compose restart <service>"
        echo "    Status prüfen:    docker compose ps"
        echo ""
    fi
}

# =============================================================================
# Automatische Updates (Issue #1949)
# =============================================================================
# Patch-Versionen enthalten nur Korrekturen (docs/RELEASE_POLITIK.md) und kommen ohne Freigabe. Neue Linien meldet der
# Lauf einmal an die Betreiber; mit AUTO_UPDATE=alle spielt er sie ebenfalls ein. Welche Versionen es gibt, fragt
# "manage.py neue_version" im laufenden Container.

auto_modus() {
    local modus
    modus=$(get_env_var AUTO_UPDATE aus | tr -d "\"' \r" | tr '[:upper:]' '[:lower:]')
    case "$modus" in patch|alle) echo "$modus" ;; *) echo aus ;; esac
}

# Mail an die Empfänger der Betriebsalarme (INSIGHT_ALERT_EMAILS, sonst Superuser)
auto_melden() {
    local betreff="$1" text="$2"
    log "Meldung: $betreff"
    printf '%s\n' "$text" | docker exec -i "$APP_CONTAINER" python manage.py betriebsmeldung --betreff "$betreff" \
        || warn "Meldung nicht versendet; sie steht nur in $AUTO_LOG."
}

auto_einrichten() {
    if ! grep -qE '^AUTO_UPDATE=' .env; then
        printf '\n# Automatische Updates: patch, alle oder aus (DEPLOYMENT.md, „Automatische Updates“)\nAUTO_UPDATE=patch\n' >> .env
        log "AUTO_UPDATE=patch in die .env eingetragen"
        info "manage.py doctor kennt den Wert nach dem nächsten Update oder: docker compose up -d"
    elif [ "$(auto_modus)" = aus ]; then
        warn "AUTO_UPDATE in der .env ist abgeschaltet. Einschalten: AUTO_UPDATE=patch"
    fi
    # Nach der Sicherung (2 Uhr), Minute zufällig: Nicht alle Installationen fragen zugleich
    local zeile="$((RANDOM % 60)) 4 * * * cd $SCRIPT_DIR && ./update.sh --auto >> $AUTO_LOG 2>&1"
    if ! command -v crontab &>/dev/null; then
        warn "crontab fehlt: bitte selbst einplanen (DEPLOYMENT.md, „Automatische Updates“):"
        echo "    $zeile"
        return 1
    fi
    # Ohne -q, damit grep die Eingabe zu Ende liest (pipefail)
    if { crontab -l 2>/dev/null || true; } | grep -F "cd $SCRIPT_DIR && ./update.sh --auto" > /dev/null; then
        info "Automatische Updates stehen schon in der Crontab"
    elif { crontab -l 2>/dev/null || true; echo "$zeile"; } | crontab -; then
        log "Automatische Updates eingerichtet (nachts zwischen 4 und 5 Uhr; Protokoll: $AUTO_LOG)"
    else
        warn "Crontab nicht geschrieben: bitte selbst einplanen:"
        echo "    $zeile"
        return 1
    fi
}

auto_update() {
    local modus tag ausgabe ziel neu sicherheit zusatz="" rc=0
    echo ""
    log "Automatisches Update, $(date '+%d.%m.%Y %H:%M')"
    modus=$(auto_modus)
    if [ "$modus" = aus ]; then
        log "Abgeschaltet (AUTO_UPDATE in der .env)."
        return 0
    fi
    tag=$(get_env_var IMAGE_TAG latest)
    if [[ ! "$tag" =~ ^(latest|v[0-9]+(\.[0-9]+){1,2})$ ]]; then
        log "IMAGE_TAG=$tag ist ein Entwicklungsstand: keine automatischen Updates."
        return 0
    fi

    ausgabe=$(docker exec "$APP_CONTAINER" python manage.py neue_version --modus "$modus") \
        || error "Versionen nicht abrufbar; nächster Versuch in der nächsten Nacht."
    ziel=$(sed -nE 's/^ZIEL (v[0-9]+\.[0-9]+\.[0-9]+)$/\1/p' <<< "$ausgabe")
    neu=$(sed -nE 's/^NEU (v[0-9]+\.[0-9]+\.[0-9]+)( sicherheit)?$/\1/p' <<< "$ausgabe")
    sicherheit=$(sed -nE 's/^NEU v[0-9.]+ (sicherheit)$/\1/p' <<< "$ausgabe")

    if [ -n "$neu" ] && ! grep -qxF "$neu" "$AUTO_GEMELDET" 2>/dev/null; then
        if [ -n "$sicherheit" ]; then zusatz=" Sie enthält Sicherheitskorrekturen, bitte zeitnah einspielen."; fi
        auto_melden "Neue Version $neu verfügbar" "mandari $neu ist erschienen.$zusatz

Neue Versionen bringen Funktionen und Änderungen an der Datenbank mit und warten deshalb auf Ihre Freigabe. Einspielen auf dem Server, im Verzeichnis $SCRIPT_DIR:

    ./update.sh --tag $neu

Was sich ändert: $RELEASES_URL/tag/$neu
Unterstützt wird nur die jüngste Version. Künftig ohne Freigabe: AUTO_UPDATE=alle in der .env."
        echo "$neu" > "$AUTO_GEMELDET"
    fi

    if [ -z "$ziel" ]; then
        log "Nichts einzuspielen ($(head -n 1 <<< "$ausgabe"))."
        return 0
    fi
    if grep -qxF "$ziel" "$AUTO_GESCHEITERT" 2>/dev/null; then
        log "$ziel ist hier schon einmal gescheitert: kein weiterer Versuch. Von Hand: ./update.sh --tag $ziel"
        return 0
    fi
    # Ein frisches Release hat seine Images erst nach einigen Minuten
    if ! check_image_tag "$ziel"; then
        log "Die Images für $ziel sind noch nicht vollständig; nächster Versuch in der nächsten Nacht."
        return 0
    fi

    bash "$SCRIPT_DIR/update.sh" --unbeaufsichtigt --tag "$ziel" || rc=$?
    case $rc in
        0)
            rm -f "$AUTO_GESCHEITERT"
            auto_melden "Update auf $ziel eingespielt" "mandari läuft jetzt mit $ziel (vorher: $tag). Alle Prüfungen nach dem Update sind bestanden.

Was sich geändert hat: $RELEASES_URL/tag/$ziel
Zurück zur vorherigen Version: ./update.sh --rollback"
            ;;
        "$EXIT_ZURUECKGESETZT")
            echo "$ziel" > "$AUTO_GESCHEITERT"
            auto_melden "Update auf $ziel gescheitert, vorherige Version läuft" "Das automatische Update auf $ziel hat die Prüfungen nicht bestanden. mandari läuft wieder mit der vorherigen Version ($tag).

$ziel wird nicht noch einmal von selbst versucht. Protokoll: $UPDATE_LOG
Erneut von Hand: ./update.sh --tag $ziel"
            ;;
        *)
            auto_melden "Update auf $ziel nicht abgeschlossen" "Das automatische Update auf $ziel ist abgebrochen (Exit-Code $rc). Bitte den Stand prüfen: docker compose ps

Protokolle: $AUTO_LOG und $UPDATE_LOG
Der nächste Versuch folgt in der nächsten Nacht."
            ;;
    esac
    return "$rc"
}

# Banner
show_banner() {
    echo -e "${CYAN}"
    cat << "EOF"
  __  __                 _            _
 |  \/  | __ _ _ __   __| | __ _ _ __(_)
 | |\/| |/ _` | '_ \ / _` |/ _` | '__| |
 | |  | | (_| | | | | (_| | (_| | |  | |
 |_|  |_|\__,_|_| |_|\__,_|\__,_|_|  |_|

 Zero-Downtime Update

EOF
    echo -e "${NC}"
}

# =============================================================================
# Parse Arguments
# =============================================================================
TARGET_VERSION=""
SKIP_BACKUP=false
SKIP_CLEANUP=false
DRY_RUN=false
DO_ROLLBACK=false
AUTO=""
UNBEAUFSICHTIGT=false

while [[ $# -gt 0 ]]; do
    case $1 in
        --tag)
            if [ -z "${2:-}" ]; then
                error "--tag benötigt einen Wert (z.B. --tag v0.11.0)"
            fi
            TARGET_VERSION="$2"
            shift 2
            ;;
        --tag=*)
            TARGET_VERSION="${1#--tag=}"
            shift
            ;;
        --no-backup)
            SKIP_BACKUP=true
            shift
            ;;
        --no-cleanup)
            SKIP_CLEANUP=true
            shift
            ;;
        --dry-run)
            DRY_RUN=true
            shift
            ;;
        --rollback)
            DO_ROLLBACK=true
            shift
            ;;
        --auto)
            AUTO=laufen
            shift
            ;;
        --auto-einrichten)
            AUTO=einrichten
            shift
            ;;
        --unbeaufsichtigt)
            # Ohne Rückfragen, mit Sicherung; so startet --auto das Update
            UNBEAUFSICHTIGT=true
            shift
            ;;
        --help|-h)
            echo "Usage: $0 [OPTIONS]"
            echo ""
            echo "Options:"
            echo "  --tag VERSION   Zielversion: latest (Vorgabe), dev oder eine Release-Version wie v0.11.0"
            echo "                  ($RELEASES_URL)"
            echo "  --no-backup     Backup überspringen"
            echo "  --no-cleanup    Image-Cleanup überspringen"
            echo "  --dry-run       Nur prüfen, nichts ändern"
            echo "  --rollback      Auf vorherige Version zurückrollen"
            echo "  --auto-einrichten  Automatische Updates in der Nacht einrichten (Crontab)"
            echo "  --auto          Neue Patch-Version einspielen, falls es eine gibt (für die Crontab)"
            echo "  --unbeaufsichtigt  Ohne Rückfragen; die Sicherung läuft immer"
            echo "  -h, --help      Diese Hilfe anzeigen"
            exit 0
            ;;
        -*)
            error "Unbekannte Option: $1\nUsage: $0 --help"
            ;;
        *)
            # Rückwärtskompatibilität: positionales Argument als Version
            TARGET_VERSION="$1"
            shift
            ;;
    esac
done

# =============================================================================
# Pre-flight Checks
# =============================================================================
[ -n "$AUTO" ] || show_banner

# .env vorhanden?
if [ ! -f ".env" ]; then
    error "Keine .env Datei gefunden. Ist Mandari installiert?"
fi

if [ "$AUTO" = einrichten ]; then
    auto_einrichten
    exit $?
fi

# Docker läuft?
if ! docker info &>/dev/null; then
    error "Docker Daemon läuft nicht"
fi

if [ "$AUTO" = laufen ]; then
    auto_update
    exit $?
fi

# Log-Datei initialisieren
echo "=== Mandari Update $(date) ===" > "$UPDATE_LOG"

# Aktuelle Version merken (sicheres Parsing, kein source)
CURRENT_VERSION=$(get_env_var IMAGE_TAG latest)
info "Aktuelle Version: ${CYAN}$CURRENT_VERSION${NC}"
# Ohne --tag aktualisiert das Skript auf latest
ZIEL_VERSION="${TARGET_VERSION:-latest}"

# =============================================================================
# Rollback Mode
# =============================================================================
if [ "$DO_ROLLBACK" = true ]; then
    if [ ! -f ".env.pre-update" ]; then
        error "Kein .env.pre-update gefunden. Kein Rollback möglich."
    fi

    warn "Rollback auf vorherige Version..."
    if [ "${RUECKFALL_TROTZDEM:-}" = 1 ]; then
        warn "RUECKFALL_TROTZDEM=1: Rückfallprüfung übergangen. $(vorheriger_tag) liest vorhandene Daten womöglich falsch (DEPLOYMENT.md, Abschnitt Rollback)."
    else
        rueckfall_pruefen_oder_abbrechen
    fi
    cp .env.pre-update .env
    ROLLBACK_VERSION=$(get_env_var IMAGE_TAG latest)
    info "Zielversion: ${CYAN}$ROLLBACK_VERSION${NC}"

    run_step "Images herunterladen" docker compose pull -q mandari website ingestor || true

    log "Container tauschen..."
    swap_container mandari mandari 45 || true
    swap_web_services
    swap_container website mandari-website 30 || true

    # Ingestor, Worker und übrige Dienste mit dem Anwendungs-Image ebenfalls zurück
    rollback_services=$(defined_services "ingestor $(resolve_workers) $APP_IMAGE_SERVICES")
    if [ -n "$rollback_services" ]; then
        # shellcheck disable=SC2086  # Dienstliste bewusst aufgeteilt
        docker compose up -d --no-deps $rollback_services >> "$UPDATE_LOG" 2>&1
        printf "  %-30s ${GREEN}✓${NC}\n" "$rollback_services"
    fi

    echo ""
    verify_installation

    echo -e "${GREEN}============================================${NC}"
    echo -e "${GREEN}  Rollback abgeschlossen!${NC}"
    echo -e "${GREEN}============================================${NC}"
    echo ""
    echo -e "  Version:   ${CYAN}$ROLLBACK_VERSION${NC}"
    echo "  Logs:      cat $UPDATE_LOG"
    echo ""
    exit 0
fi

# =============================================================================
# Dry Run
# =============================================================================
if [ "$DRY_RUN" = true ]; then
    info "Dry-Run Modus — keine Änderungen"
    echo ""

    if [ -n "$TARGET_VERSION" ]; then
        info "Zielversion: ${CYAN}$TARGET_VERSION${NC}"
    else
        info "Zielversion: ${CYAN}latest${NC}"
    fi

    dry_run_workers=$(resolve_workers)
    info "Während der Migrationen angehalten: ${CYAN}${dry_run_workers:-keine}${NC}"
    dry_run_early=$(defined_services "$EARLY_WORKER_SERVICES")
    info "Nach den Migrationen vor der Anwendung gestartet: ${CYAN}${dry_run_early:-keine}${NC}"
    dry_run_app_services=$(defined_services "$APP_IMAGE_SERVICES")
    info "Nach den Migrationen auf das neue Image: ${CYAN}${dry_run_app_services:-keine}${NC}"
    dry_run_web=$(defined_services "$WEB_SERVICES")
    info "Mit der Anwendung getauscht: ${CYAN}${dry_run_web:-keine}${NC}"

    echo ""
    dry_run_images=true
    check_image_tag "$ZIEL_VERSION" || dry_run_images=false

    echo ""
    verify_installation

    if [ "$dry_run_images" = false ]; then
        error "Dry-Run: Für „$ZIEL_VERSION“ fehlen Images – ein Update würde abbrechen. Keine Änderungen vorgenommen."
    fi
    log "Dry-Run abgeschlossen. Keine Änderungen vorgenommen."
    exit 0
fi

# =============================================================================
# Zielversion vorhanden? (vor Backup und vor jeder Änderung)
# =============================================================================
check_image_tag "$ZIEL_VERSION" || error "Update abgebrochen. Es wurde nichts verändert."
echo ""

# =============================================================================
# Backup
# =============================================================================
if [ "$SKIP_BACKUP" = false ]; then
    if [ "$UNBEAUFSICHTIGT" = true ]; then
        # Ohne Sicherung kein automatisches Update: Scheitert sie, endet das Skript hier (set -e)
        log "Erstelle Backup..."
        ./backup.sh --quiet
        echo ""
    elif [ -x "./backup.sh" ]; then
        warn "Backup wird empfohlen vor dem Update."
        read -p "Backup jetzt erstellen? [Y/n]: " do_backup
        if [[ ! "$do_backup" =~ ^[Nn]$ ]]; then
            log "Erstelle Backup..."
            ./backup.sh
            echo ""
        fi
    else
        warn "backup.sh nicht gefunden. Backup übersprungen."
    fi
else
    info "Backup übersprungen (--no-backup)"
fi

# Platzhalter aus früheren Installationen (install.sh schrieb ohne Eingabe noreply@example.com, Issue #962):
# Let's Encrypt lehnt solche Adressen ab
case "$(get_env_var ACME_EMAIL "" | tr '[:upper:]' '[:lower:]')" in
    *@example.com|*@example.org|*@example.net)
        warn "ACME_EMAIL in .env ist eine Platzhalteradresse, Let's Encrypt lehnt sie ab. Eine echte Adresse"
        warn "  eintragen oder die Zeile leeren (ACME_EMAIL=), danach: docker compose up -d --no-deps caddy"
        ;;
esac
warn_newly_effective_env

# =============================================================================
# Update-Konfiguration sichern
# =============================================================================
cp .env .env.pre-update

if [ -n "$TARGET_VERSION" ]; then
    info "Zielversion: ${CYAN}$TARGET_VERSION${NC}"
    if grep -q "^IMAGE_TAG=" .env; then
        sed -i.bak "s/^IMAGE_TAG=.*/IMAGE_TAG=$TARGET_VERSION/" .env
    else
        echo "IMAGE_TAG=$TARGET_VERSION" >> .env
    fi
    rm -f .env.bak
else
    info "Zielversion: ${CYAN}latest${NC}"
    if grep -q "^IMAGE_TAG=" .env; then
        sed -i.bak "s/^IMAGE_TAG=.*/IMAGE_TAG=latest/" .env
        rm -f .env.bak
    fi
fi

# =============================================================================
# Git Pull (wenn Repo vorhanden)
# =============================================================================
if [ -d ".git" ]; then
    log "Git-Repository aktualisieren..."
    repo fetch origin >> "$UPDATE_LOG" 2>&1 || warn "Git fetch fehlgeschlagen. Docker-Update läuft weiter."
    current_branch=$(repo rev-parse --abbrev-ref HEAD 2>/dev/null || echo "")
    if [ "$UNBEAUFSICHTIGT" = true ]; then
        # Nur bis zum Commit dieser Version: main kann schon Compose-Dateien der nächsten Linie enthalten
        { repo fetch origin tag "$TARGET_VERSION" --no-tags && repo merge --ff-only "$TARGET_VERSION"; } >> "$UPDATE_LOG" 2>&1 \
            || warn "Repository nicht auf $TARGET_VERSION vorgespult (eigene Änderungen?). Docker-Update läuft weiter."
    elif [ -n "$current_branch" ] && [ "$current_branch" != "HEAD" ]; then
        repo pull origin "$current_branch" >> "$UPDATE_LOG" 2>&1 || warn "Git pull fehlgeschlagen. Docker-Update läuft weiter."
    fi
fi

# =============================================================================
# Phase 1: Images vorziehen
# =============================================================================
echo ""
log "Phase 1: Images"
if ! run_step "Neue Images herunterladen" docker compose pull -q; then
    # Noch ist nichts umgeschaltet und kein Worker angehalten: Konfiguration zurück, dann abbrechen
    cp .env.pre-update .env
    error "Die Images für „$ZIEL_VERSION“ ließen sich nicht vollständig herunterladen. .env zurückgesetzt, nichts umgeschaltet. Details: cat $UPDATE_LOG"
fi

# =============================================================================
# Phase 2: Pre-Deploy Migrationen
# =============================================================================
echo ""
log "Phase 2: Pre-Deploy Migrationen"
info "  (Temporärer Container, alter bedient weiter Requests)"

# Worker stehen bis nach den Post-Deploy-Migrationen (Phase 4): Kein Sync-Zyklus läuft gegen
# ein Schema, das sich gerade ändert. Für Besucher unsichtbar.
stop_workers

run_step "Pre-Deploy Migrationen" docker compose run --rm --no-deps \
    mandari python manage.py safemigrate --noinput || \
    warn "  Pre-Deploy Migrationen fehlgeschlagen (möglicherweise bereits aktuell)"

# Eigener Schlüsseltresor (Issue #1696, deploy/tresor/README.md): eigene Datenbank, eigener Migrationslauf
if [[ "$(get_env_var TRESOR_DATABASE_URL)" =~ ^[\"\']?[a-z][a-z0-9+]*:// ]] || [ -n "$(get_env_var TRESOR_DATABASE_URL_FILE)" ]; then
    run_step "Tresor-Migrationen" docker compose run --rm --no-deps \
        mandari python manage.py migrate --database tresor --noinput || \
        warn "  Tresor-Migrationen fehlgeschlagen — ohne sie bekommen neue Personen keinen Schlüssel"
fi

run_step "Website-Migrationen" docker compose run --rm --no-deps \
    website python manage.py migrate --noinput || \
    warn "  Website-Migrationen fehlgeschlagen oder nicht nötig"

# =============================================================================
# Phase 3: Container-Swap (Caddy puffert ~3-5s pro Service)
# =============================================================================
echo ""
log "Phase 3: Container tauschen"
info "  (Caddy puffert Requests während des Swaps)"

# Migration → Worker → Web (Issue #509)
start_early_workers

# Mandari (Django Backend)
if ! swap_container mandari mandari 45; then
    UPDATE_FAILED=true
    warn "Mandari-Container unhealthy nach Swap!"
    warn "Versuche Rollback..."

    if [ -f ".env.pre-update" ]; then
        # Direkt vor dem Rückfall: Liest die vorherige Version vorhandene Daten falsch, startet sie nicht
        rueckfall_pruefen_oder_abbrechen
        cp .env.pre-update .env
        docker compose up -d --no-deps mandari >> "$UPDATE_LOG" 2>&1
        printf "  %-30s " "mandari (rollback)"
        if wait_for_healthy mandari 45; then
            RUECKFALL_GESUND=true
            printf "\b${GREEN}✓ restored${NC}\n"
        else
            printf "\b${RED}✗ FAILED${NC}\n"
        fi
    fi

    zurueckgesetzt "Update fehlgeschlagen. Mandari auf vorherige Version zurückgesetzt. Prüfe: docker logs $APP_CONTAINER"
fi

# Anwendungsprüfung (Issue #285): "healthy" heißt nur, dass der Prozess antwortet.
# Erst wenn Anmeldeseite, Portal und API mit Inhalt kommen, gilt das Update als gelungen;
# sonst Rollback wie oben.
if [ -f "$SCRIPT_DIR/deploy/scripts/verify_deploy.py" ]; then
    printf "  %-30s " "Anwendungsprüfung"
    # Über die Standardeingabe statt mit docker cp: Das scheitert an einem nur lesbaren Dateisystem des Containers
    if docker exec -i "$APP_CONTAINER" python manage.py shell -c "import sys; exec(sys.stdin.buffer.read())  # verify_deploy.py" \
        < "$SCRIPT_DIR/deploy/scripts/verify_deploy.py" >> "$UPDATE_LOG" 2>&1; then
        printf "${GREEN}✓ bestanden${NC}
"
    else
        printf "${RED}✗ FAILED${NC}
"
        UPDATE_FAILED=true
        warn "Anwendungsprüfung fehlgeschlagen (Details: $UPDATE_LOG). Versuche Rollback..."
        if [ -f ".env.pre-update" ]; then
            rueckfall_pruefen_oder_abbrechen
            cp .env.pre-update .env
            docker compose up -d --no-deps mandari >> "$UPDATE_LOG" 2>&1
            printf "  %-30s " "mandari (rollback)"
            if wait_for_healthy mandari 45; then
                RUECKFALL_GESUND=true
                printf "${GREEN}✓ restored${NC}
"
            else
                printf "${RED}✗ FAILED${NC}
"
            fi
        fi
        zurueckgesetzt "Update fehlgeschlagen. Mandari auf vorherige Version zurückgesetzt. Prüfe: $UPDATE_LOG"
    fi
fi

# Prozessrolle web-public (Issue #1593): erst nach bestandener Prüfung der Anwendung auf den neuen Stand
swap_web_services

# Website (Wagtail)
if ! swap_container website mandari-website 30; then
    warn "Website-Container unhealthy — prüfe Logs: docker logs $WEBSITE_CONTAINER"
fi

# Ingestor (kein User-Impact); als angehaltener Worker startet er erst nach Phase 4
if ! is_stopped_worker ingestor; then
    docker compose up -d --no-deps ingestor >> "$UPDATE_LOG" 2>&1
    printf "  %-30s ${GREEN}✓${NC}\n" "ingestor"
fi

# =============================================================================
# Phase 4: Post-Deploy Migrationen
# =============================================================================
echo ""
log "Phase 4: Post-Deploy Migrationen"

# Protokollierung zurückgebaut (common.0016 löscht ihre Tabellen): Der frühere Orchestrator ist nicht mehr in der
# Compose-Datei und liefe sonst weiter. Fehlt er, ist nichts zu tun.
docker rm -f "${COMPOSE_PROJECT_NAME}-minutes-orchestrator" >> "$UPDATE_LOG" 2>&1 || true

run_step "Post-Deploy Migrationen" docker exec "$APP_CONTAINER" python manage.py migrate --noinput || \
    warn "  Post-Deploy Migrationen fehlgeschlagen — prüfe: docker logs $APP_CONTAINER"

# =============================================================================
# Phase 5: Worker mit neuem Image starten (nach allen Migrationen)
# =============================================================================
echo ""
log "Phase 5: Worker starten"
start_workers
update_app_image_services

# =============================================================================
# Phase 6: Caddy reload (falls Caddyfile geändert)
# =============================================================================
echo ""
log "Phase 6: Caddy-Konfiguration"

run_step "Caddy reload" docker exec "${COMPOSE_PROJECT_NAME}-caddy" caddy reload --config /etc/caddy/Caddyfile || \
    info "  Caddy-Reload übersprungen (kein Reload nötig oder Caddy nicht verfügbar)"

# =============================================================================
# Phase 7: Verifikation
# =============================================================================
echo ""
log "Phase 7: Verifikation"
sleep 3

verify_installation

# Konfiguration und Integrationen (manage.py doctor, Issue #964): zeigt, was das Update an Einstellungen
# verlangt oder was seitdem ausgefallen ist. Ein Fehler setzt das Update nicht zurück.
echo ""
log "Konfiguration und Integrationen prüfen (manage.py doctor)"
if ! docker exec -i "$APP_CONTAINER" python manage.py doctor --zeitgrenze 15 --env-datei - < "$SCRIPT_DIR/.env" 2>&1 | tee -a "$UPDATE_LOG"; then
    warn "  doctor meldet Fehler oder lief nicht (oben, jeweils mit Hinweis); das Update bleibt bestehen."
fi

# =============================================================================
# Cleanup
# =============================================================================
if [ "$SKIP_CLEANUP" = false ]; then
    run_step "Alte Images aufräumen" docker image prune -f
fi

# =============================================================================
# Summary
# =============================================================================
echo ""
echo -e "${GREEN}============================================${NC}"
echo -e "${GREEN}  Update abgeschlossen!${NC}"
echo -e "${GREEN}============================================${NC}"
echo ""
echo -e "  Version:   ${CYAN}$(get_env_var IMAGE_TAG latest)${NC}"
echo "  Rollback:  ./update.sh --rollback"
echo "  Logs:      cat $UPDATE_LOG"
echo ""
