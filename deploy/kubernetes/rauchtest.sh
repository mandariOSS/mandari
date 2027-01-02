#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# =============================================================================
# Rauchtest der Kubernetes-Installation (Issue #963)
# =============================================================================
# Installiert mandari mit install-k8s.sh in den aktuellen kubectl-Kontext, aktualisiert die
# Installation danach ein zweites Mal (Migrations-Hooks pre- und post-upgrade) und prüft
# jeweils:
#   - alle Pods der Installation bereit, kein Container neu gestartet
#   - /health/ready/ der Anwendung grün (über den Service, mit --ingress-port auch über den Ingress)
#   - der Webserver vor der Anwendung sperrt Scanner-Pfade und setzt die Sicherheits-Header
#   - der Worker meldet alle nötigen Rollen (/health/worker/?pruefung=lebenszeichen)
#   - der Ingestor-Daemon läuft (/health auf seinem Metrik-Port)
#   - das Admin-Konto aus dem Migrations-Job existiert
#   - manage.py doctor ohne Fehler
#   - Härtung: Dateisystem nur lesbar, keine Rechte des Kernels, Seccomp-Filter aktiv
#   - Netzwerkrichtlinien: nach außen nur öffentliche Adressen, nicht ins Netz des Clusters (k3s setzt sie durch)
#   - Gotenberg erreichbar, die Sicherung der Datenbank läuft durch (rauchtest-werte.yaml)
#
# Gedacht für einen frischen Cluster mit einem Knoten (k3d oder k3s; Ingress: Traefik), in der
# CI im Job „Kubernetes-Rauchtest“ (pr-check.yml). Nicht gegen einen Cluster im Betrieb starten:
# Das Skript legt den Namespace an und lässt ihn am Ende stehen.
#
#   deploy/kubernetes/rauchtest.sh [--tag dev] [--domain mandari.localhost] [--namespace mandari]
#                                  [--ingress-port 8081] [--ohne-upgrade]
#
# Bei einem Fehler zeigt das Skript Pods, Ereignisse und die letzten Logzeilen aller Container.
# =============================================================================

set -euo pipefail

HIER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WURZEL="$(cd "$HIER/../.." && pwd)"

TAG="${TAG:-dev}"
DOMAIN="${DOMAIN:-mandari.localhost}"
NAMESPACE="${NAMESPACE:-mandari}"
RELEASE="mandari"
INGRESS_PORT=""
UPGRADE=true
# Zeitgrenzen in Sekunden
BEREIT_FRIST="${BEREIT_FRIST:-600}"

while [ $# -gt 0 ]; do
    case "$1" in
        --tag) TAG="${2:?--tag braucht einen Wert}"; shift ;;
        --domain) DOMAIN="${2:?--domain braucht einen Wert}"; shift ;;
        --namespace) NAMESPACE="${2:?--namespace braucht einen Wert}"; shift ;;
        --ingress-port) INGRESS_PORT="${2:?--ingress-port braucht einen Wert}"; shift ;;
        --ohne-upgrade) UPGRADE=false ;;
        -h|--help) sed -n '2,25p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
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
    kubectl -n "$NAMESPACE" get pods,jobs,pvc -o wide || true
    echo ""
    kubectl -n "$NAMESPACE" get events --sort-by=.lastTimestamp | tail -60 || true
    local pod
    for pod in $(kubectl -n "$NAMESPACE" get pods -o name 2>/dev/null); do
        echo ""
        echo "---------------- $pod"
        kubectl -n "$NAMESPACE" describe "$pod" | sed -n '/^Init Containers:/,/^Conditions:/p' | grep -E '^  [a-z]|State|Reason|Exit Code|Restart Count' || true
        kubectl -n "$NAMESPACE" logs "$pod" --all-containers --prefix --tail=80 || true
        kubectl -n "$NAMESPACE" logs "$pod" --all-containers --prefix --previous --tail=40 2>/dev/null || true
    done
    exit "$status"
}
trap diagnose EXIT

# Admin-Konto für den Rauchtest: zufälliges Passwort, nur in dieser Umgebung
ADMIN_EMAIL="rauchtest@example.org"
ADMIN_PASSWORD="$(head -c 24 /dev/urandom | base64 | tr -d '/+=' | head -c 24)"
export ADMIN_EMAIL ADMIN_PASSWORD

installieren() {
    schritt "install-k8s.sh ($1)"
    "$WURZEL/install-k8s.sh" --unattended --minimal --tag "$TAG" --domain "$DOMAIN" --namespace "$NAMESPACE" \
        --values "$HIER/rauchtest-werte.yaml"
}

# Pods der Installation ohne die Migrations-Jobs (die enden mit „Completed“)
pods() {
    kubectl -n "$NAMESPACE" get pods -l "app.kubernetes.io/instance=$RELEASE,app.kubernetes.io/component!=migrate" "$@"
}

pruefen() {
    schritt "Pods bereit ($1)"
    # Nach einem Upgrade laufen alte Pods noch kurz aus: erst das Ausrollen abwarten
    local objekt
    for objekt in $(kubectl -n "$NAMESPACE" get deploy,statefulset -l "app.kubernetes.io/instance=$RELEASE" -o name); do
        kubectl -n "$NAMESPACE" rollout status "$objekt" --timeout="${BEREIT_FRIST}s"
    done
    pods -o wide
    # Je Pod die Bereitschaft seiner Container; auslaufende Pods eines Upgrades zählen nicht
    local nicht_bereit
    nicht_bereit=$(pods -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.metadata.deletionTimestamp}{" "}{range .status.containerStatuses[*]}{.ready}{" "}{end}{"\n"}{end}' \
        | awk '$2 !~ /^[0-9]/ && /false/ { print $1 }')
    [ -z "$nicht_bereit" ] || fehler "Nicht bereit: $nicht_bereit"

    schritt "Keine Neustarts ($1)"
    local neustarts
    neustarts=$(pods -o jsonpath='{range .items[*]}{.metadata.name}{" "}{range .status.containerStatuses[*]}{.restartCount}{" "}{end}{"\n"}{end}' \
        | awk '{ for (i = 2; i <= NF; i++) if ($i > 0) print $1 }' | sort -u)
    [ -z "$neustarts" ] || fehler "Container neu gestartet in: $neustarts"
    echo "keine"

    schritt "Gesundheitsprüfungen ($1)"
    # Über den Service (wie der Ingress) mit dem Host der Installation
    local weiterleitung
    kubectl -n "$NAMESPACE" port-forward "svc/$RELEASE" 18080:80 >/dev/null 2>&1 &
    weiterleitung=$!
    local versuch
    for versuch in $(seq 1 30); do
        curl -fsS -o /dev/null -H "Host: $DOMAIN" http://127.0.0.1:18080/health/live/ 2>/dev/null && break
        sleep 1
    done
    echo "/health/ready/:"
    curl -fsS -H "Host: $DOMAIN" http://127.0.0.1:18080/health/ready/ || { kill "$weiterleitung"; fehler "/health/ready/ nicht grün"; }
    echo ""
    # Webserver vor der Anwendung (proxy.enabled): Scanner-Pfade enden dort mit 404, Header wie in Compose
    local code kopf
    code=$(curl -s -o /dev/null -w '%{http_code}' -H "Host: $DOMAIN" http://127.0.0.1:18080/wp-login.php)
    echo "/wp-login.php: $code"
    [ "$code" = "404" ] || { kill "$weiterleitung"; fehler "Scanner-Pfad nicht gesperrt (HTTP $code)"; }
    kopf=$(curl -sS -D - -o /dev/null -H "Host: $DOMAIN" http://127.0.0.1:18080/accounts/login/ | tr -d '\r')
    echo "$kopf" | grep -iE '^(permissions-policy|x-content-type-options|content-security-policy):' || true
    echo "$kopf" | grep -qi '^permissions-policy: ' || { kill "$weiterleitung"; fehler "Permissions-Policy fehlt"; }
    echo "$kopf" | grep -qi '^server: ' && { kill "$weiterleitung"; fehler "Server-Kopf nicht entfernt"; }
    # Der Worker meldet sich beim Start; ein paar Sekunden Zeit für das erste Lebenszeichen
    local worker_ok=false
    for versuch in $(seq 1 24); do
        if curl -fsS -o /dev/null -H "Host: $DOMAIN" "http://127.0.0.1:18080/health/worker/?pruefung=lebenszeichen"; then
            worker_ok=true
            break
        fi
        sleep 5
    done
    echo "/health/worker/?pruefung=lebenszeichen:"
    curl -sS -H "Host: $DOMAIN" "http://127.0.0.1:18080/health/worker/?pruefung=lebenszeichen" || true
    echo ""
    kill "$weiterleitung" 2>/dev/null || true
    [ "$worker_ok" = true ] || fehler "Der Worker bedient nicht alle nötigen Rollen."

    if [ -n "$INGRESS_PORT" ]; then
        echo "Über den Ingress (Port $INGRESS_PORT):"
        for versuch in $(seq 1 30); do
            curl -fsS -o /dev/null -H "Host: $DOMAIN" "http://127.0.0.1:$INGRESS_PORT/health/ready/" 2>/dev/null && break
            sleep 2
        done
        curl -fsS -H "Host: $DOMAIN" "http://127.0.0.1:$INGRESS_PORT/health/ready/" || fehler "Ingress liefert /health/ready/ nicht"
        echo ""
    fi

    schritt "Gotenberg ($1)"
    kubectl -n "$NAMESPACE" exec "deploy/$RELEASE" -c mandari -- python -c \
        "import os, urllib.request; print(urllib.request.urlopen(os.environ['GOTENBERG_URL'] + '/health', timeout=10).status)" \
        || fehler "Gotenberg aus der Anwendung nicht erreichbar"

    schritt "Ingestor-Daemon ($1)"
    kubectl -n "$NAMESPACE" exec "deploy/$RELEASE-ingestor" -c ingestor -- python -c \
        "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:9090/health', timeout=5).status)" \
        || fehler "Ingestor antwortet nicht auf /health"

    schritt "Admin-Konto ($1)"
    kubectl -n "$NAMESPACE" exec "deploy/$RELEASE" -c mandari -- python manage.py shell -c \
        "from django.contrib.auth import get_user_model; import sys; sys.exit(0 if get_user_model().objects.mit_email('$ADMIN_EMAIL').filter(is_superuser=True).exists() else 1)" \
        || fehler "Admin-Konto fehlt"
    echo "vorhanden"

    schritt "manage.py doctor ($1)"
    kubectl -n "$NAMESPACE" exec "deploy/$RELEASE" -c mandari -- python manage.py doctor \
        || fehler "manage.py doctor meldet Fehler"

    schritt "Container-Härtung ($1)"
    haertung "$RELEASE" mandari /app/files
    haertung "$RELEASE-ingestor" ingestor /app/data
}

# Prozess 1 des Containers: nicht root, ohne Rechte des Kernels, mit Seccomp-Filter und ohne Rechteausweitung. Der
# Code ist nicht änderbar, /tmp und das Volume $3 sind beschreibbar.
haertung() {
    kubectl -n "$NAMESPACE" exec "deploy/$1" -c "$2" -- python -c '
import os, sys, tempfile
stand = dict(z.split(":\t", 1) for z in open("/proc/1/status").read().splitlines() if ":\t" in z)
maengel = []
if stand["Uid"].split()[0] == "0":
    maengel.append("läuft als root")
for menge in ("CapPrm", "CapEff", "CapBnd"):
    if int(stand[menge], 16):
        maengel.append(f"{menge} {stand[menge]} statt 0")
if stand["Seccomp"].strip() != "2":
    maengel.append("ohne Seccomp-Filter")
if stand["NoNewPrivs"].strip() != "1":
    maengel.append("Rechteausweitung möglich")
if not os.statvfs("/").f_flag & os.ST_RDONLY:
    maengel.append("Dateisystem beschreibbar")
for ordner in (tempfile.gettempdir(), sys.argv[1]):
    with tempfile.NamedTemporaryFile(dir=ordner) as datei:
        datei.write(b"x")
# Leerer Text wäre Exitcode 1
sys.exit("; ".join(maengel) or None)
' "$3" || fehler "$1 ist nicht gehärtet"
    echo "$1: nur lesbar, ohne Rechte, mit Seccomp-Filter"
}

kubectl cluster-info >/dev/null || fehler "Kein Cluster im aktuellen kubectl-Kontext."

installieren "Installation"
pruefen "Installation"

if [ "$UPGRADE" = true ]; then
    installieren "Upgrade"
    schritt "Release nach dem Upgrade"
    # Ein gescheiterter Hook (migrate-pre, migrate-post) ließe helm und damit install-k8s.sh scheitern
    helm -n "$NAMESPACE" history "$RELEASE" --max 2
    stand=$(helm -n "$NAMESPACE" status "$RELEASE" -o json \
        | python3 -c 'import json, sys; d = json.load(sys.stdin); print(d["version"], d["info"]["status"])')
    [ "$stand" = "2 deployed" ] || fehler "Nach dem Upgrade erwartet: Revision 2 im Zustand deployed, ist: $stand"
    pruefen "Upgrade"
fi

schritt "Ausgehende Verbindungen (NetworkPolicy)"
# Aus der Anwendung und dem Ingestor: eine öffentliche Adresse geht, die API des Clusters (private Adresse) nicht
verbinden() {
    kubectl -n "$NAMESPACE" exec "deploy/$1" -c "$2" -- python -c \
        "import os, socket, sys; h = sys.argv[1] or os.environ['KUBERNETES_SERVICE_HOST']; socket.create_connection((h, 443), 10)" \
        "$3" >/dev/null 2>&1
}
for ziel in "$RELEASE mandari" "$RELEASE-ingestor ingestor"; do
    read -r deployment container <<< "$ziel"
    verbinden "$deployment" "$container" ghcr.io || fehler "$deployment erreicht ghcr.io:443 nicht"
    if verbinden "$deployment" "$container" ""; then
        fehler "$deployment erreicht die API des Clusters: Die Netzwerkrichtlinie wirkt nicht"
    fi
    echo "$deployment: öffentlich erreichbar, Netz des Clusters gesperrt"
done
if kubectl -n "$NAMESPACE" exec "$RELEASE-postgres-0" -- nc -z -w 5 1.1.1.1 443 >/dev/null 2>&1; then
    fehler "Die Datenbank erreicht das Internet: Die Netzwerkrichtlinie wirkt nicht"
fi
echo "Datenbank: keine ausgehende Verbindung"

schritt "Sicherung der Datenbank"
sicherung=$(kubectl -n "$NAMESPACE" exec "deploy/$RELEASE-backup" -c backup -- sh /skripte/sichern.sh) \
    || fehler "Die Sicherung ist gescheitert."
echo "$sicherung"
echo "$sicherung" | grep -q "^gesichert: /backup/mandari-" || fehler "Keine Sicherungsdatei geschrieben."

schritt "Rauchtest bestanden"
