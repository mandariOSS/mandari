#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# =============================================================================
# Geheimnisse einer Installation mit Docker Compose verschlüsselt ablegen (Issue #1950)
# =============================================================================
# Schlüssel und Passwörter ziehen aus der .env in eine Datei um, die systemd-creds verschlüsselt: mit dem Schlüssel des
# Servers und, wo vorhanden, dem TPM. Entschlüsselt liegen sie nur im Arbeitsspeicher (/run), je Dienst in einem eigenen
# Verzeichnis. In der .env, in "docker inspect" und in den Dateien von Docker stehen danach keine Geheimnisse mehr.
#
#   sudo deploy/geheimnisse/geheimnisse.sh einrichten   Geheimnisse der .env verschlüsseln und aus ihr entfernen. Auch
#                                                       zum Ändern: NAME=neuer-wert in die .env, dann noch einmal
#                                                       aufrufen (NAME= ohne Wert löscht das Geheimnis)
#   sudo deploy/geheimnisse/geheimnisse.sh status       zeigt die Namen, nie Werte
#   sudo deploy/geheimnisse/geheimnisse.sh env          die vollständige .env mit allen Werten (für die Sicherung)
#   sudo deploy/geheimnisse/geheimnisse.sh zurueck      alles wieder in die .env schreiben
#   (oeffnen                                            entschlüsselt nach /run; ruft systemd bei jedem Start auf)
#
# "einrichten --ja" überspringt die Rückfrage. Anleitung: DEPLOYMENT.md, „Geheimnisse verschlüsselt ablegen“.
# =============================================================================

set -euo pipefail
# Ein Fehler in $(…) bricht ab, statt mit halbem Ergebnis weiterzumachen
shopt -s inherit_errexit
umask 077

WURZEL="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
UMGEBUNG="$WURZEL/.env"
ERGAENZUNG="deploy/geheimnisse/compose.yml"
# Verzeichnisse, für die Tests überschreibbar
ABLAGE="${GEHEIMNISSE_ABLAGE:-/etc/mandari}"
LAUFZEIT="${GEHEIMNISSE_LAUFZEIT:-/run/mandari}"
EINHEITEN="${GEHEIMNISSE_EINHEITEN:-/etc/systemd/system}"

# Wie GEHEIMNISSE in shared/mandari_oparl/geheimnisse.py; Anwendung und Worker lesen sie über NAME_FILE. Ohne
# DATABASE_URL, DB_DIRECT_URL und REDIS_URL: Die setzt docker-compose.yml, das Passwort kommt aus der Datei dazu
NAMEN_ANWENDUNG="SECRET_KEY ENCRYPTION_MASTER_KEY ENCRYPTION_MASTER_KEY_PREVIOUS POSTGRES_PASSWORD REDIS_PASSWORD
EVENTS_DB_DIRECT_URL TRESOR_DATABASE_URL EMAIL_HOST_PASSWORD WORK_ANFRAGEN_IMAP_PASSWORT MISTRAL_API_KEY OBJ_KEY
OBJ_SECRET PROVISIONING_API_KEY PROVISIONING_V2_API_KEY METRICS_TOKEN WORKER_PUSH_TOKEN"
# Liest nur die Website
NAMEN_WEBSITE="WEBSITE_SECRET_KEY"
NAMEN_INGESTOR="POSTGRES_PASSWORD REDIS_PASSWORD MISTRAL_API_KEY"
PFLICHT="SECRET_KEY ENCRYPTION_MASTER_KEY POSTGRES_PASSWORD REDIS_PASSWORD"
KOMMENTAR="# Geheimnisse liegen verschlüsselt unter $ABLAGE (deploy/geheimnisse/geheimnisse.sh). Nicht von Hand ändern:"

declare -A WERTE=()

fehler() { echo "FEHLER: $*" >&2; exit 1; }

# -----------------------------------------------------------------------------
# .env lesen, ohne sie auszuführen
# -----------------------------------------------------------------------------
# wert_aus NAME DATEI: Wert der letzten Zeile NAME=…, wie Compose ihn liest. Was Compose umformen würde ($ und \), lehnt
# das Skript ab, statt einen anderen Wert zu verschlüsseln, als bisher galt.
wert_aus() {
    local name="$1" datei="$2" wert
    wert=$(sed -n "s/^$name=//p" "$datei" | tail -n 1 | tr -d '\r')
    if [[ "$wert" =~ ^\'([^\']*)\'[[:space:]]*(#.*)?$ ]]; then
        printf '%s' "${BASH_REMATCH[1]}"
        return
    fi
    if [[ "$wert" =~ ^\"([^\"]*)\"[[:space:]]*(#.*)?$ ]]; then
        wert="${BASH_REMATCH[1]}"
    else
        # Kommentar hinter dem Wert und Leerzeichen am Rand gehören nicht dazu
        wert=$(sed -E 's/[[:space:]]+#.*$//; s/^#.*$//; s/^[[:space:]]+//; s/[[:space:]]+$//' <<< "$wert")
        [[ "$wert" != [\'\"]* ]] || fehler "$name in der .env: Anführungszeichen ohne Ende."
    fi
    case "$wert" in
        *\$* | *\\*) fehler "$name in der .env enthält \$ oder \\: bitte in einfache Anführungszeichen setzen." ;;
    esac
    printf '%s' "$wert"
}

# Einstellung mit Vorgabe
einstellung() {
    local wert
    wert=$(wert_aus "$1" "$UMGEBUNG")
    printf '%s' "${wert:-$2}"
}

hat_zeile() { grep -q "^$1=" "$2"; }

# Für eine Verbindungsadresse kodiert
kodiert() {
    local LC_ALL=C text="$1" i zeichen
    for ((i = 0; i < ${#text}; i++)); do
        zeichen="${text:i:1}"
        case "$zeichen" in
            [a-zA-Z0-9._~-]) printf '%s' "$zeichen" ;;
            *) printf '%%%02X' "$(($(printf '%d' "'$zeichen") & 255))" ;;
        esac
    done
}

# -----------------------------------------------------------------------------
# Verschlüsselte Datei: je Zeile NAME=Wert
# -----------------------------------------------------------------------------
entschluesseln() { systemd-creds decrypt --name="$PROJEKT-geheimnisse" "$1" -; }

# laden [DATEI]
laden() {
    local datei="${1:-$DATEI}" text zeile
    text=$(entschluesseln "$datei") || fehler "$datei lässt sich nicht entschlüsseln (anderer Server oder TPM?)."
    while IFS= read -r zeile; do
        # Nicht mit IFS='=' trennen: read ließe ein „=“ am Ende weg, und so endet ein Schlüssel in Base64
        if [[ "$zeile" == *=* ]]; then WERTE["${zeile%%=*}"]="${zeile#*=}"; fi
    done <<< "$text"
    [ -n "${WERTE[ENCRYPTION_MASTER_KEY]:-}" ] || fehler "$datei enthält keinen ENCRYPTION_MASTER_KEY."
}

als_text() {
    local name
    for name in $NAMEN_ANWENDUNG $NAMEN_WEBSITE; do
        if [ -n "${WERTE[$name]:-}" ]; then printf '%s=%s\n' "$name" "${WERTE[$name]}"; fi
    done
}

speichern() {
    mkdir -p "$ABLAGE"
    chmod 700 "$ABLAGE"
    # Ohne Bindung an den Startzustand (PCR): Eine neue Firmware oder Secure-Boot-Liste sperrte sonst die Installation aus
    als_text | systemd-creds encrypt --name="$PROJEKT-geheimnisse" --tpm2-pcrs="" - "$DATEI.neu"
    # Erst nach der Gegenprobe gilt die neue Datei; vorher bleibt auch die .env unverändert. Gelesen wird wie nach einem
    # Neustart des Servers
    [ "$(WERTE=(); laden "$DATEI.neu"; als_text)" = "$(als_text)" ] || fehler "Gegenprobe nach dem Verschlüsseln gescheitert, nichts geändert."
    mv -f "$DATEI.neu" "$DATEI"
}

# -----------------------------------------------------------------------------
# Entschlüsselte Dateien im Arbeitsspeicher
# -----------------------------------------------------------------------------
# ablegen DIENST NAME WERT: Datei im Verzeichnis des Dienstes, die Container binden das Verzeichnis ein
ablegen() {
    local ziel="$OFFEN/$1/$2"
    printf '%s' "$3" > "$ziel.neu"
    # Lesbar für den Benutzer im Container; auf dem Server lässt schon das Verzeichnis darüber (0700) nur root hinein
    chmod 444 "$ziel.neu"
    mv -f "$ziel.neu" "$ziel"
    ABGELEGT="$ABGELEGT $1/$2 "
}

dateien_schreiben() {
    local dienst name datei adresse passwort
    ABGELEGT=""
    mkdir -p "$OFFEN"
    chmod 700 "$OFFEN"
    for dienst in anwendung ingestor website postgres redis; do
        mkdir -p "$OFFEN/$dienst"
        chmod 755 "$OFFEN/$dienst"
    done
    for name in $NAMEN_ANWENDUNG; do
        if [ -n "${WERTE[$name]:-}" ]; then ablegen anwendung "$name" "${WERTE[$name]}"; fi
    done
    for name in $NAMEN_INGESTOR; do
        if [ -n "${WERTE[$name]:-}" ]; then ablegen ingestor "$name" "${WERTE[$name]}"; fi
    done
    ablegen postgres POSTGRES_PASSWORD "${WERTE[POSTGRES_PASSWORD]}"
    ablegen redis REDIS_PASSWORD "${WERTE[REDIS_PASSWORD]}"
    passwort="${WERTE[REDIS_PASSWORD]//\\/\\\\}"
    ablegen redis valkey.conf "requirepass \"${passwort//\"/\\\"}\"
"
    # Wie im Dienst website: ohne eigenen Schlüssel der der Anwendung
    ablegen website WEBSITE_SECRET_KEY "${WERTE[WEBSITE_SECRET_KEY]:-${WERTE[SECRET_KEY]}}"
    adresse="$(einstellung POSTGRES_USER mandari):$(kodiert "${WERTE[POSTGRES_PASSWORD]}")@postgres:5432"
    ablegen website WEBSITE_DATABASE_URL "postgresql://$adresse/$(einstellung WEBSITE_DB mandari_website)"
    # Was nicht mehr dazugehört, verschwindet
    for datei in "$OFFEN"/*/*; do
        name="${datei#"$OFFEN"/}"
        [[ "$ABGELEGT" == *" $name "* ]] || rm -f "$datei"
    done
}

# -----------------------------------------------------------------------------
# .env umschreiben
# -----------------------------------------------------------------------------
# ersetzen DATEI FUNKTION: Die Funktion liefert den neuen Inhalt aus dem bisherigen. Erst wenn er vollständig vorliegt,
# tritt er an die Stelle der Datei; Eigentümer und Rechte bleiben.
ersetzen() {
    local neu text
    text=$("$2" "$1")
    neu=$(mktemp "$1.neu.XXXXXX")
    printf '%s\n' "$text" > "$neu"
    chmod --reference="$1" "$neu"
    chown --reference="$1" "$neu"
    mv -f "$neu" "$1"
}

# Zeilen einer .env ohne Geheimnisse und ohne die Zeilen dieses Skripts
uebrige_zeilen() {
    local name muster="GEHEIMNISSE_DIR|COMPOSE_FILE"
    for name in $NAMEN_ANWENDUNG; do muster="$muster|${name}_FILE"; done
    for name in "${!WERTE[@]}"; do muster="$muster|$name"; done
    sed -E "/^($muster)=/d" "$1" | { grep -vxF "$KOMMENTAR" || [ $? -eq 1 ]; }
}

# COMPOSE_FILE ohne die Ergänzung
compose_dateien() {
    local dateien
    dateien=$(wert_aus COMPOSE_FILE "$1")
    if [ -z "$dateien" ]; then
        dateien="docker-compose.yml"
        # Diese Datei nähme Compose ohne COMPOSE_FILE von selbst dazu
        if [ -f "$WURZEL/docker-compose.override.yml" ]; then dateien="$dateien:docker-compose.override.yml"; fi
    fi
    dateien=":$dateien:"
    dateien="${dateien//:$ERGAENZUNG:/:}"
    dateien="${dateien#:}"
    printf '%s' "${dateien%:}"
}

ohne_geheimnisse() {
    local name dateien
    dateien=$(compose_dateien "$1")
    uebrige_zeilen "$1"
    echo "$KOMMENTAR"
    echo "GEHEIMNISSE_DIR=$OFFEN"
    echo "COMPOSE_FILE=$dateien:$ERGAENZUNG"
    for name in $NAMEN_ANWENDUNG; do
        if [ -n "${WERTE[$name]:-}" ]; then echo "${name}_FILE=/run/geheimnisse/$name"; fi
    done
}

vollstaendig() {
    local name dateien
    dateien=$(compose_dateien "$1")
    uebrige_zeilen "$1"
    case "$dateien" in
        docker-compose.yml | docker-compose.yml:docker-compose.override.yml) ;;
        *) echo "COMPOSE_FILE=$dateien" ;;
    esac
    for name in $NAMEN_ANWENDUNG $NAMEN_WEBSITE; do
        [ -n "${WERTE[$name]:-}" ] || continue
        case "${WERTE[$name]}" in
            # In einfachen Anführungszeichen gilt der Wert Zeichen für Zeichen
            *[!a-zA-Z0-9._~+/=:@%?\&-]*) echo "$name='${WERTE[$name]}'" ;;
            *) echo "$name=${WERTE[$name]}" ;;
        esac
    done
}

# -----------------------------------------------------------------------------
# Befehle
# -----------------------------------------------------------------------------
einrichten() {
    local name wert neu="" kopie dateien
    command -v systemd-creds > /dev/null || fehler "systemd-creds fehlt (systemd ab 250: Debian 12, Ubuntu 24.04 oder neuer)."
    dateien=$(einstellung COMPOSE_FILE "")
    case "$dateien" in
        *deploy/roles/*) fehler "Mehrere Server (deploy/roles) unterstützt das Skript noch nicht." ;;
    esac
    # Eine wiederhergestellte .env nennt GEHEIMNISSE_DIR nicht: Dann gelten allein ihre Werte
    if hat_zeile GEHEIMNISSE_DIR "$UMGEBUNG"; then laden; fi

    for name in $NAMEN_ANWENDUNG $NAMEN_WEBSITE; do
        hat_zeile "$name" "$UMGEBUNG" || continue
        wert=$(wert_aus "$name" "$UMGEBUNG")
        case "$wert" in
            CHANGE_ME*) fehler "$name in der .env ist noch der Platzhalter aus .env.example." ;;
            *\'*) fehler "$name enthält ein einfaches Anführungszeichen, das kann die .env nicht zurücknehmen. Bitte einen anderen Wert wählen." ;;
        esac
        if [ -n "$wert" ]; then
            neu="$neu $name"
            WERTE["$name"]="$wert"
        elif [ -n "${WERTE[$name]:-}" ]; then
            neu="$neu $name(gelöscht)"
            WERTE["$name"]=""
        fi
    done
    for name in $PFLICHT; do
        [ -n "${WERTE[$name]:-}" ] || fehler "$name fehlt."
    done

    if ! hat_zeile GEHEIMNISSE_DIR "$UMGEBUNG"; then
        # Ältere Images kennen NAME_FILE nicht und starteten ohne Schlüssel
        (cd "$WURZEL" && docker compose run --rm --no-deps -T --entrypoint python mandari \
            -c "import mandari_oparl.geheimnisse" > /dev/null 2>&1) \
            || fehler "Das eingestellte Image liest Geheimnisse noch nicht aus Dateien (ab mandari 0.16). Erst aktualisieren: ./update.sh"
        bestaetigen
    fi

    speichern
    dateien_schreiben
    ersetzen "$UMGEBUNG" ohne_geheimnisse
    # Damit geht ./update.sh --rollback zurück
    if [ -f "$UMGEBUNG.pre-update" ]; then ersetzen "$UMGEBUNG.pre-update" ohne_geheimnisse; fi
    dienst_einrichten

    echo "Verschlüsselt: $DATEI"
    echo "Übernommen:${neu:- nichts Neues}"
    for kopie in "$UMGEBUNG".*; do
        case "$kopie" in "$UMGEBUNG.example" | "$UMGEBUNG.pre-update" | *"*") continue ;; esac
        if grep -qE '^(SECRET_KEY|ENCRYPTION_MASTER_KEY)=.' "$kopie"; then
            echo "WARNUNG: $kopie enthält noch Geheimnisse im Klartext. Bitte prüfen und löschen."
        fi
    done
    echo ""
    echo "Jetzt die Dienste neu erstellen:  docker compose up -d --force-recreate"
    echo "Danach laufen ./backup.sh und ./update.sh nur noch mit sudo. Die nächtlichen Aufrufe deshalb umziehen: Zeilen mit"
    echo "„$WURZEL“ aus der eigenen Crontab (crontab -e) in die von root (sudo crontab -e)."
    echo "Sicherung mit deploy/backup: $OFFEN dort einbinden, sonst fehlt ihr der ENCRYPTION_MASTER_KEY (docs/BACKUP.md)."
}

bestaetigen() {
    local antwort=""
    [ "$JA" != true ] || return 0
    echo "Die Geheimnisse sind danach an diesen Server gebunden. Geht er verloren, kommt der ENCRYPTION_MASTER_KEY nur"
    echo "noch aus der Sicherung (./backup.sh mit Passphrase, künftig mit sudo) oder aus Ihrem Passwortspeicher."
    read -r -p "ENCRYPTION_MASTER_KEY und Backup-Passphrase liegen außerhalb dieses Servers? [ja/nein] " antwort || true
    [ "$antwort" = ja ] || fehler "Abgebrochen, nichts geändert."
}

dienst_einrichten() {
    cat > "$EINHEITEN/$DIENST" <<EINHEIT
[Unit]
Description=mandari ($PROJEKT): Geheimnisse für die Container entschlüsseln
Before=docker.service
RequiresMountsFor=$WURZEL

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/bin/env bash "$WURZEL/deploy/geheimnisse/geheimnisse.sh" oeffnen

[Install]
WantedBy=multi-user.target docker.service
EINHEIT
    chmod 644 "$EINHEITEN/$DIENST"
    systemctl daemon-reload
    systemctl enable "$DIENST"
}

zurueck() {
    laden
    ersetzen "$UMGEBUNG" vollstaendig
    if [ -f "$UMGEBUNG.pre-update" ]; then ersetzen "$UMGEBUNG.pre-update" vollstaendig; fi
    systemctl disable "$DIENST" || true
    rm -f "$EINHEITEN/$DIENST"
    systemctl daemon-reload
    mv -f "$DATEI" "$DATEI.zurueckgenommen"
    echo "Die Geheimnisse stehen wieder in der .env. Dienste neu erstellen: docker compose up -d --force-recreate"
    echo "Danach löschen: $DATEI.zurueckgenommen und $OFFEN"
}

status() {
    local name
    hat_zeile GEHEIMNISSE_DIR "$UMGEBUNG" || { echo "Nicht eingerichtet: Die Geheimnisse stehen in der .env."; return 1; }
    laden
    echo "Verschlüsselt in $DATEI:"
    for name in $NAMEN_ANWENDUNG $NAMEN_WEBSITE; do
        if [ -n "${WERTE[$name]:-}" ]; then echo "  $name"; fi
        if [ -n "$(wert_aus "$name" "$UMGEBUNG")" ]; then
            echo "  WARNUNG: $name steht zusätzlich in der .env. „einrichten“ übernimmt den Wert von dort."
        fi
    done
    [ -f "$OFFEN/anwendung/SECRET_KEY" ] || { echo "WARNUNG: $OFFEN fehlt. Entschlüsseln: systemctl restart $DIENST"; return 1; }
}

BEFEHL="${1:-}"
JA=false
case "$BEFEHL ${2:-}" in
    "einrichten --ja") JA=true ;;
    "einrichten " | "oeffnen " | "status " | "env " | "zurueck ") ;;
    *)
        sed -n '5,19s/^# \{0,1\}//p' "$0"
        exit 2
        ;;
esac
[ "$(id -u)" -eq 0 ] || [ -n "${GEHEIMNISSE_ABLAGE:-}" ] || fehler "Bitte mit sudo aufrufen."
[ -f "$UMGEBUNG" ] || fehler "$UMGEBUNG fehlt."
PROJEKT=$(einstellung COMPOSE_PROJECT_NAME mandari)
[[ "$PROJEKT" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || fehler "COMPOSE_PROJECT_NAME ist kein gültiger Projektname."
DATEI="$ABLAGE/$PROJEKT-geheimnisse.cred"
OFFEN="$LAUFZEIT/$PROJEKT/geheimnisse"
DIENST="$PROJEKT-geheimnisse.service"

case "$BEFEHL" in
    einrichten) einrichten ;;
    oeffnen) laden; dateien_schreiben ;;
    status) status ;;
    env) laden; vollstaendig "$UMGEBUNG" ;;
    zurueck) zurueck ;;
esac
