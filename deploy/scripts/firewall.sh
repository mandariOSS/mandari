#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# =============================================================================
# Ausgehende Verbindungen der Container einschränken (Issue #1950)
# =============================================================================
# Die Container von mandari erreichen danach nur noch
#   - einander
#   - DNS (Port 53)
#   - öffentliche Adressen auf den Ports für HTTP(S), Mail und Postfach (AUSGEHEND_PORTS)
#   - ausdrücklich genannte Ziele (AUSGEHEND_ZIELE), etwa ein Ratsinformationssystem im eigenen Netz
# Gesperrt sind damit private Netze, die Metadaten des Hosters (169.254.169.254) und alle übrigen Ports. Eingehend ändert
# sich nichts: Von außen erreichbar sind nur die Ports, die Compose veröffentlicht (80 und 443, Caddy); alles Übrige
# regelt die Firewall des Servers (DEPLOYMENT.md, „Firewall des Servers“).
#
#   sudo deploy/scripts/firewall.sh einrichten   Regeln setzen und bei jedem Start sowie alle 5 Minuten erneuern (systemd)
#   sudo deploy/scripts/firewall.sh anwenden     Regeln einmal setzen (bis zum nächsten Neustart)
#   sudo deploy/scripts/firewall.sh status       Regeln mit Zählern
#   sudo deploy/scripts/firewall.sh entfernen    Regeln und Einrichtung zurücknehmen
#
# Die Regeln hängen an DOCKER-USER, der Kette, die Docker für eigene Regeln vorsieht und nie überschreibt. Abgewiesene
# Verbindungen stehen im Kernel-Protokoll: journalctl -k -g mandari-aus
# =============================================================================

set -euo pipefail

WURZEL="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# Dieselben Werte wie im Helm-Chart (networkPolicy.egress; Test: apps/common/tests/test_firewall_skript.py)
PORTS_VORGABE="80,443,25,465,587,2525,993"
GESPERRT_V4="10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 169.254.0.0/16 100.64.0.0/10 127.0.0.0/8"
GESPERRT_V6="fc00::/7 fe80::/10"
EINHEIT="/etc/systemd/system"

fehler() { echo "FEHLER: $*" >&2; exit 1; }

# Wert aus der .env, ohne sie auszuführen; die letzte Zeile gilt wie bei Compose
env_wert() {
    local wert=""
    [ -f "$WURZEL/.env" ] && wert=$(sed -n "s/^$1=//p" "$WURZEL/.env" | tail -n 1 | tr -d '\r')
    wert="${wert%\"}"; wert="${wert#\"}"; wert="${wert%\'}"; wert="${wert#\'}"
    printf '%s' "${wert:-$2}"
}

PROJEKT=$(env_wert COMPOSE_PROJECT_NAME mandari)
PORTS=$(env_wert AUSGEHEND_PORTS "$PORTS_VORGABE")
ZIELE=$(env_wert AUSGEHEND_ZIELE "")
[[ "$PROJEKT" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || fehler "COMPOSE_PROJECT_NAME ist kein gültiger Projektname."
[[ "$PORTS" =~ ^[0-9]+(,[0-9]+){0,14}$ ]] || fehler "AUSGEHEND_PORTS: höchstens 15 Ports, durch Kommas getrennt."
# Je Installation eine Kette; Namen von Ketten sind auf 28 Zeichen begrenzt
KETTE="MANDARI-$(printf '%s' "$PROJEKT" | cksum | cut -d ' ' -f 1)"
DIENST="$PROJEKT-firewall"

subnetze() {
    local netze
    netze=$(docker network ls -q --filter "label=com.docker.compose.project=$PROJEKT" \
        --filter "label=com.docker.compose.network=mandari")
    [ -n "$netze" ] || return 0
    # shellcheck disable=SC2086  # je Netz ein Argument
    docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}}{{"\n"}}{{end}}' $netze | sed '/^$/d'
}

# Bestehende Sprünge in die Kette als Löschbefehle für iptables-restore
alte_spruenge() {
    "$1" -w -S DOCKER-USER 2>/dev/null | sed -n "s/^-A \(DOCKER-USER .*-j $KETTE\)\$/-D \1/p"
}

# regeln iptables|ip6tables <subnetz…>: vollständige Kette für iptables-restore
regeln() {
    local befehl="$1" gesperrt ziel adresse port netz
    shift
    if [ "$befehl" = iptables ]; then gesperrt="$GESPERRT_V4"; else gesperrt="$GESPERRT_V6"; fi
    echo "*filter"
    echo ":$KETTE - [0:0]"
    echo ":$KETTE-X - [0:0]"
    echo "-A $KETTE -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN"
    # Untereinander, auch der Aufruf der eigenen öffentlichen Adresse (Docker leitet ihn an Caddy um)
    for netz in "$@"; do echo "-A $KETTE -d $netz -j RETURN"; done
    echo "-A $KETTE -p udp --dport 53 -j RETURN"
    echo "-A $KETTE -p tcp --dport 53 -j RETURN"
    # Eigene Ziele: Adresse oder Netz, dahinter wahlweise =Port (10.20.0.15=443)
    for ziel in ${ZIELE//,/ }; do
        adresse="${ziel%%=*}"
        port=""
        [ "$ziel" = "$adresse" ] || port="${ziel#*=}"
        [[ "$adresse" =~ ^[0-9a-fA-F.:]+(/[0-9]+)?$ && "$port" =~ ^[0-9]*$ ]] \
            || fehler "AUSGEHEND_ZIELE: „$ziel“ ist weder Adresse noch Netz (Beispiel: 10.20.0.15=443,10.30.0.0/24)."
        if [[ "$adresse" == *:* ]]; then [ "$befehl" = ip6tables ] || continue; else [ "$befehl" = iptables ] || continue; fi
        echo "-A $KETTE -d $adresse${port:+ -p tcp --dport $port} -j RETURN"
    done
    for netz in $gesperrt; do echo "-A $KETTE -d $netz -j $KETTE-X"; done
    echo "-A $KETTE -p tcp -m multiport --dports $PORTS -j RETURN"
    echo "-A $KETTE -j $KETTE-X"
    # Abweisen statt Verwerfen: Die Anwendung bemerkt es sofort, statt auf ein Zeitlimit zu warten
    echo "-A $KETTE-X -m limit --limit 6/min --limit-burst 10 -j LOG --log-prefix \"mandari-aus: \""
    echo "-A $KETTE-X -p tcp -j REJECT --reject-with tcp-reset"
    echo "-A $KETTE-X -j REJECT"
    alte_spruenge "$befehl"
    for netz in "$@"; do echo "-I DOCKER-USER 1 -s $netz -j $KETTE"; done
    echo "COMMIT"
}

# Alles in einem Schritt: Bei einem Fehler bleiben die bisherigen Regeln
setzen() {
    local befehl="$1" text
    shift
    "$befehl" -w -n -L DOCKER-USER > /dev/null 2>&1 || fehler "Die Kette DOCKER-USER fehlt ($befehl). Läuft Docker mit iptables?"
    text=$(regeln "$befehl" "$@")
    "$befehl-restore" -w --noflush <<< "$text"
}

anwenden() {
    local netz v4=() v6=()
    while read -r netz; do
        case "$netz" in "") ;; *:*) v6+=("$netz") ;; *) v4+=("$netz") ;; esac
    done <<< "$(subnetze)"
    [ $(( ${#v4[@]} + ${#v6[@]} )) -gt 0 ] || fehler "Kein Netz der Installation „$PROJEKT“ gefunden. Erst starten: docker compose up -d"
    if [ ${#v4[@]} -gt 0 ]; then setzen iptables "${v4[@]}"; fi
    if [ ${#v6[@]} -gt 0 ]; then setzen ip6tables "${v6[@]}"; fi
    echo "Ausgehende Verbindungen von „$PROJEKT“ eingeschränkt (Ports $PORTS${ZIELE:+; eigene Ziele $ZIELE})."
}

entfernen() {
    local befehl regel
    if [ -f "$EINHEIT/$DIENST.timer" ]; then
        systemctl disable --now "$DIENST.timer" "$DIENST.service" > /dev/null 2>&1 || true
        rm -f "$EINHEIT/$DIENST.timer" "$EINHEIT/$DIENST.service"
        systemctl daemon-reload
    fi
    for befehl in iptables ip6tables; do
        command -v "$befehl" > /dev/null || continue
        "$befehl" -w -n -L "$KETTE" > /dev/null 2>&1 || continue
        {
            echo "*filter"
            alte_spruenge "$befehl"
            for regel in -F -X; do echo "$regel $KETTE"; echo "$regel $KETTE-X"; done
            echo "COMMIT"
        } | "$befehl-restore" -w --noflush
    done
    echo "Einschränkung ausgehender Verbindungen von „$PROJEKT“ entfernt."
}

einrichten() {
    command -v systemctl > /dev/null || fehler "Ohne systemd: „$0 anwenden“ nach jedem Start selbst aufrufen."
    anwenden
    # Der Zeitgeber fängt auch ein neu angelegtes Netz auf (docker compose down, danach up)
    cat > "$EINHEIT/$DIENST.service" <<EINHEIT_DIENST
[Unit]
Description=mandari ($PROJEKT): ausgehende Verbindungen der Container einschränken
After=docker.service
Requires=docker.service

[Service]
Type=oneshot
ExecStart=/usr/bin/env bash "$WURZEL/deploy/scripts/firewall.sh" anwenden
EINHEIT_DIENST
    cat > "$EINHEIT/$DIENST.timer" <<EINHEIT_ZEIT
[Unit]
Description=mandari ($PROJEKT): Firewall-Regeln beim Start und alle 5 Minuten setzen

[Timer]
OnBootSec=15s
OnCalendar=*:0/5

[Install]
WantedBy=timers.target
EINHEIT_ZEIT
    systemctl daemon-reload
    systemctl enable --now "$DIENST.timer"
    echo "Eingerichtet: $DIENST.timer"
}

status() {
    local befehl
    for befehl in iptables ip6tables; do
        "$befehl" -w -n -L "$KETTE" > /dev/null 2>&1 || continue
        echo "== $befehl"
        "$befehl" -w -n -v -L DOCKER-USER | grep -- "$KETTE" || echo "ohne Wirkung: kein Sprung aus DOCKER-USER"
        "$befehl" -w -n -v -L "$KETTE"
        "$befehl" -w -n -v -L "$KETTE-X"
        gefunden=ja
    done
    [ -n "${gefunden:-}" ] || { echo "Keine Einschränkung aktiv."; return 1; }
}

case "${1:-}" in
    anwenden | einrichten | entfernen | status)
        [ "$(id -u)" -eq 0 ] || fehler "Bitte mit sudo aufrufen."
        # Nie zwei Läufe zugleich (Zeitgeber und Aufruf von Hand): Der zweite löschte sonst Regeln, die es nicht mehr gibt
        exec 9> "/run/lock/$DIENST.lock"
        flock -w 60 9 || fehler "Ein anderer Lauf ist nach einer Minute noch nicht fertig."
        "$1"
        ;;
    *)
        sed -n '5,23s/^# \{0,1\}//p' "$0"
        exit 2
        ;;
esac
