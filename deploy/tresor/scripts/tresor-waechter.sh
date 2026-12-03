#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# =============================================================================
# Überwachung des Schlüsseltresors (Issue #1696), per Cron auf dem Host (als root)
# =============================================================================
# Meldet per Mail über den mandari-Container (SMTP aus den Systemeinstellungen):
#   - tresor-db oder tresor-sicherung läuft nicht
#   - letzte Sicherung endete mit Fehler (auch die Bremse bei geschrumpftem Tresor)
#   - letzte erfolgreiche Sicherung älter als TRESOR_MAX_ALTER_MIN Minuten (Standard 60)
#   - letzte erfolgreiche Prüfung (restic check) älter als 8 Tage
# Solange ein Problem besteht, höchstens eine Mail je 6 Stunden.
#
#   scripts/tresor-waechter.sh          # prüfen (Exit 1 bei Problemen)
#   scripts/tresor-waechter.sh --test   # Testmail senden
# =============================================================================
set -uo pipefail
TRESOR_DIR="${TRESOR_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"

env_value() {
    grep -E "^$1=" "$TRESOR_DIR/.env" 2>/dev/null | sed -n 1p | cut -d= -f2- | sed -E 's/^"(.*)"$/\1/'
}

STATUS_DIR="$(env_value TRESOR_STATUS_DIR)"
STATUS_DIR="${STATUS_DIR:-./status}"
case "$STATUS_DIR" in
    /*) ;;
    *) STATUS_DIR="$TRESOR_DIR/${STATUS_DIR#./}" ;;
esac
MAX_ALTER_MIN="$(env_value TRESOR_MAX_ALTER_MIN)"
MAX_ALTER_MIN="${MAX_ALTER_MIN:-60}"
ALERT_TO="$(env_value TRESOR_ALERT_TO)"
MAIL_CONTAINER="$(env_value TRESOR_MAIL_CONTAINER)"
MAIL_CONTAINER="${MAIL_CONTAINER:-mandari}"
PROJEKT="$(env_value TRESOR_COMPOSE_PROJECT)"
PROJEKT="${PROJEKT:-mandari-tresor}"
HOST_LABEL="$(hostname)"
ALERT_STAMP="$STATUS_DIR/.alert-sent"
mkdir -p "$STATUS_DIR"

send_mail() {
    local subject="$1" body="$2"
    if [ -z "$ALERT_TO" ]; then
        echo "TRESOR_ALERT_TO ist nicht gesetzt – keine Mail versendet" >&2
        return 1
    fi
    docker exec -e ALERT_SUBJECT="$subject" -e ALERT_BODY="$body" -e ALERT_TO="$ALERT_TO" "$MAIL_CONTAINER" \
        python manage.py shell -c "import os
from django.core.mail import send_mail
send_mail(os.environ['ALERT_SUBJECT'], os.environ['ALERT_BODY'], None,
          [a.strip() for a in os.environ['ALERT_TO'].split(',') if a.strip()])" > /dev/null 2>&1
}

if [ "${1:-}" = "--test" ]; then
    if send_mail "[$HOST_LABEL] Tresor-Überwachung: Testmail" \
        "Die Überwachung des Schlüsseltresors auf $HOST_LABEL kann Mails versenden. Es ist keine Aktion nötig."; then
        echo "Testmail an $ALERT_TO versendet"
        exit 0
    fi
    echo "Testmail fehlgeschlagen" >&2
    exit 1
fi

alter_min() {
    # Minuten seit dem Zeitpunkt in der Datei, leer, wenn sie fehlt oder unlesbar ist
    local stand
    stand="$(cat "$1" 2>/dev/null)" || return 0
    stand="$(date -d "$stand" +%s 2>/dev/null)" || return 0
    echo $((($(date +%s) - stand) / 60))
}

probleme=()
for dienst in db sicherung; do
    if [ "$(docker inspect -f '{{.State.Running}}' "$PROJEKT-$dienst" 2>/dev/null)" != true ]; then
        probleme+=("Container $PROJEKT-$dienst läuft nicht")
    fi
done
if [ -s "$STATUS_DIR/last_error" ]; then
    probleme+=("Letzte Sicherung mit Fehler: $(cat "$STATUS_DIR/last_error")")
fi
alter="$(alter_min "$STATUS_DIR/last_success")"
if [ -z "$alter" ]; then
    probleme+=("Noch keine erfolgreiche Sicherung (status/last_success fehlt)")
elif [ "$alter" -gt "$MAX_ALTER_MIN" ]; then
    probleme+=("Letzte erfolgreiche Sicherung vor $alter Minuten (Grenze $MAX_ALTER_MIN)")
fi
alter="$(alter_min "$STATUS_DIR/check_ok")"
if [ -n "$alter" ] && [ "$alter" -gt $((8 * 24 * 60)) ]; then
    probleme+=("Letzte erfolgreiche Prüfung (restic check) vor $((alter / 60 / 24)) Tagen")
fi

if [ "${#probleme[@]}" -eq 0 ]; then
    rm -f "$ALERT_STAMP"
    echo "Tresor in Ordnung"
    exit 0
fi

text="$(printf -- '- %s\n' "${probleme[@]}")"
echo "$text"
if [ -z "$(find "$ALERT_STAMP" -mmin -360 2>/dev/null)" ]; then
    if send_mail "[$HOST_LABEL] Schlüsseltresor: ${#probleme[@]} Problem(e)" \
        "Überwachung des Schlüsseltresors auf $HOST_LABEL:

$text

Anleitung: deploy/tresor/README.md (Überwachung, Wiederherstellen)."; then
        touch "$ALERT_STAMP"
    fi
fi
exit 1
