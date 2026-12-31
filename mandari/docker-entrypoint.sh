#!/bin/bash
set -e

# =============================================================================
# Mandari - Docker Entrypoint
# =============================================================================
# Optimiert für schnellen Startup (Zero-Downtime Updates):
#   - collectstatic nur wenn nötig
#   - Elasticsearch-Setup im Hintergrund
#   - Daphne (ASGI) für HTTP + WebSocket (Echtzeit-Collaboration)
#   - APP_PROCESSES Daphne-Prozesse an Port 8000 (Vorgabe 1, Issue #718)
# =============================================================================

# Function to wait for database
wait_for_db() {
    echo "Waiting for database to be ready..."
    local max_attempts=30
    local attempt=1

    while [ $attempt -le $max_attempts ]; do
        if python -c "
import os
import sys
try:
    import psycopg
    from mandari_oparl.geheimnisse import laden
    laden()
    # Parse DATABASE_URL
    url = os.environ.get('DATABASE_URL', '')
    # Convert asyncpg URL to psycopg format
    url = url.replace('postgresql+asyncpg://', 'postgresql://')
    conn = psycopg.connect(url, connect_timeout=5)
    conn.close()
    sys.exit(0)
except Exception as e:
    print(f'Database not ready: {e}')
    sys.exit(1)
" 2>/dev/null; then
            echo "Database is ready!"
            return 0
        fi

        echo "Attempt $attempt/$max_attempts: Database not ready, waiting 2 seconds..."
        sleep 2
        attempt=$((attempt + 1))
    done

    echo "ERROR: Database not ready after $max_attempts attempts"
    return 1
}

# Liegengebliebene Zwischendateien (Prozess beendet, etwa vom Speicherwächter): Sie liegen im Volume mandari_tmp und
# überleben anders als früher einen neuen Container. Älter als ein Tag ist kein laufender Auftrag.
if [ -n "${TMPDIR:-}" ] && [ -d "$TMPDIR" ] && [ "$TMPDIR" != "/" ]; then
    find "$TMPDIR" -mindepth 1 -maxdepth 1 -user "$(id -u)" -mmin +1440 -exec rm -rf -- {} + 2>/dev/null || true
fi

# Static Files: nur wenn Verzeichnis leer (im Docker-Image bereits vorhanden)
if [ -z "$(ls -A /app/staticfiles/ 2>/dev/null)" ]; then
    echo "Collecting static files..."
    python manage.py collectstatic --noinput
else
    echo "Static files already present, skipping collectstatic."
fi

# Wait for database
wait_for_db

# NOTE: Migrationen laufen NICHT im Entrypoint! Zero-Downtime-Workflow:
#   update.sh Phase 2: safemigrate (pre-deploy, vor Container-Swap)
#   update.sh Phase 4: migrate (post-deploy, nach Container-Swap)
# Erststart: install.sh führt migrate nach dem Start separat aus.

# Elasticsearch im Hintergrund konfigurieren (blockiert nicht den Start)
(python manage.py setup_elasticsearch 2>&1 || echo "Elasticsearch setup skipped (not available)") &

# Start Daphne (ASGI) — HTTP + WebSocket auf demselben Port
# Daphne ist der offizielle ASGI-Server von Django Channels und unterstützt
# sowohl HTTP als auch WebSocket-Verbindungen (nötig für Echtzeit-Collaboration).
# Gunicorn (WSGI) kann KEINE WebSocket-Verbindungen handhaben.
#
# Anwendungsprozesse (Issue #718): APP_PROCESSES, Vorgabe 1. Mit 1 ersetzt sich
# mandari.app_processes per exec durch genau den bisherigen Aufruf
# (daphne --bind 0.0.0.0 --port 8000 und die Argumente nach "--"). Mit mehr
# teilen sich die Prozesse Port 8000; Prüfung je Prozess, Neustart und
# Herunterfahren übernimmt das Modul (mandari/app_processes.py, DEPLOYMENT.md,
# „Mehrere Anwendungsprozesse“).
#
# WebSocket-Nachrichten bis 16 MB: Daphne nimmt ohne Angabe höchstens 1 MB an und schließt bei mehr die Verbindung.
# Der Editor sichert über die Verbindung den ganzen Stand samt HTML; ein Dokument mit Bildern oder ein langes
# Protokoll liegt schnell darüber und blieb ungesichert. Passt zu MAX_NACHRICHT_BYTES in
# frontend/editor/collaboration.ts. Größere Nachrichten senden nur Angemeldete: Die Consumer lehnen Verbindungen
# ohne Anmeldung ab, bevor sie zustande kommen.
echo "Starting daphne (ASGI), APP_PROCESSES=${APP_PROCESSES:-1}..."
exec python -m mandari.app_processes --bind 0.0.0.0 --port 8000 -- \
    --verbosity 1 \
    --websocket-max-message-size 16777216 \
    --websocket-max-frame-size 16777216 \
    --access-log - \
    --proxy-headers \
    mandari.asgi:application
