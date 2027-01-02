#!/bin/sh
# Deploy mit Gesundheitspruefung und automatischem Rueckfall (Issue #285).
#
#   sh deploy/scripts/deploy.sh plan     <tag>   Images ziehen, migrate --plan, check
#   sh deploy/scripts/deploy.sh apply    <tag>   Sicherung, Migration, Umschalten, Pruefung, bei Fehlschlag Rueckfall
#   sh deploy/scripts/deploy.sh verify           nur die Pruefung (Anwendung + Worker) gegen den laufenden Stand
#   sh deploy/scripts/deploy.sh rollback <tag>   von Hand auf einen frueheren Stand (gesperrt wie der automatische
#                                                Rueckfall, siehe unten; bewusst trotzdem: RUECKFALL_TROTZDEM=1)
#   sh deploy/scripts/deploy.sh migrate          zurueckgehaltene Migrationen gegen den laufenden Stand nachholen
#
# Nicht interaktiv, fuer Cron/CI/Betrieb. Alles Installationsspezifische kommt aus der
# Umgebung, damit auch handgepflegte Installationen mit eigenen Dienstnamen es nutzen:
#   MANDARI_DIR      Installationsverzeichnis mit .env und Compose-Dateien   (Standard /opt/mandari)
#   COMPOSE_FILES    Compose-Dateien, durch Leerzeichen getrennt              (Standard docker-compose.yml)
#   APP_SERVICE      Dienst der Django-Anwendung                              (Standard mandari)
#   WORKER_SERVICES  Dienste, die waehrend der Migration stehen sollen, nach   (Standard: worker,
#                    der Migration VOR der Anwendung starten und nach dem      worker-heavy, worker-live,
#                    Umschalten geprueft werden (Migration -> Worker -> Web)   falls definiert,
#                                                                              und ingestor)
#   WORKER_CHECK_SECONDS  so lange nach dem Start keine Worker-Beendigung      (Standard 60, 0 = aus)
#                    mit Exit-Code ungleich 0; Exit 0 ist planmaessig (Worker enden nach
#                    jedem Durchlauf und werden neu gestartet)
#   WORKER_HEALTH_SECONDS  so lange darauf warten, dass Worker mit Healthcheck   (Standard 120)
#                    (Heartbeat-Datei von events_worker) "healthy" werden
#   DB_SERVICE       PostgreSQL-Dienst fuer die Sicherung                      (Standard postgres)
#   BACKUP_DIR       Ablage der Pre-Deploy-Dumps                               (Standard $MANDARI_DIR/backups)
#   BACKUP_KEEP      wie viele Dumps behalten                                  (Standard 5)
#   BACKUP_MAX_AGE_DAYS  Dumps nach so vielen Tagen loeschen                   (Standard 30, 0 = aus)
#                    Geloeschte Daten verschwinden damit auch aus diesen Sicherungen,
#                    wie aus den Offsite-Backups (restic, 30 Tage). Ohne Deploy greift
#                    die Grenze ueber den taeglichen Aufruf "deploy.sh prune" (Cron).
#   VERIFY_*         siehe deploy/scripts/verify_deploy.py
#   NOTIFY_EMAIL     Empfaenger fuer Rueckfall-Meldungen (ueber den App-Container, Django send_mail)
#   DEPLOY_LOG       Protokoll je Deploy                                       (Standard $MANDARI_DIR/deploy-log.tsv)
#   MIGRATE_LOCK_TIMEOUT  so lange wartet eine Migration hoechstens auf eine    (Standard 10s, leer = unbegrenzt)
#                    Tabellensperre (PostgreSQL lock_timeout, nur ueber die Direktverbindung DB_DIRECT_URL
#                    bzw. ohne PgBouncer); danach rollt sie zurueck und das Skript versucht es erneut
#   MIGRATE_RETRIES  Versuche je Migrationsschritt                             (Standard 3)
#   MIGRATE_RETRY_SECONDS  Pause zwischen den Versuchen                        (Standard 15)
#
# Migrationen: Das Skript nutzt django-safemigrate (safemigrate), das vor dem Umschalten nur
# Migrationen einspielt, die mit dem alten Code vertraeglich sind. Ein Rueckfall rollt Code zurueck,
# keine Migrationen; deshalb muessen Migrationen abwaertskompatibel sein. Was safemigrate
# zurueckhaelt (Safe.after_deploy und alles, was davon abhaengt), spielt das Skript nach
# bestandener Pruefung mit "migrate" ein, wie update.sh und der Helm-Hook migrate-post; danach
# darf keine Migration offen sein. Ohne diesen Schritt fehlten in 0.14 die Spalten aus
# common.0017, die nur wegen ihrer Abhaengigkeit von common.0016 (after_deploy) zurueckgehalten
# wurden, und jeder Zugriff auf die KI-Einstellungen endete mit 500 (Betriebskalender Nr. 508, #1675).
#
# Rueckfall gesperrt: Manche Daten liest ein aelteres Image falsch, etwa persoenliche Freigaben (#582, work.0120) als
# Freigabe an die ganze Organisation. Direkt vor jedem Rueckfall fragt das Skript deshalb das laufende Image
# (manage.py rueckfall_pruefen), welche Migrationen das Ziel kennen muss, und das Ziel-Image (showmigrations), ob es
# sie kennt. Wenn nicht, oder wenn sich das nicht pruefen laesst, faellt es nicht zurueck: Der laufende Stand bleibt,
# Protokoll "rollback-gesperrt", Meldung an NOTIFY_EMAIL, Exit 1. Vorgehen: DEPLOYMENT.md, Abschnitt Rollback.
set -eu
# Alles, was das Skript anlegt (Datenbank-Sicherungen, die Zwischenkopie der .env), ist nur für das eigene Konto
# lesbar: Die Sicherung enthält die ganze Datenbank, die .env alle Schlüssel.
umask 077

MODE="${1:?plan|apply|verify|rollback|migrate|prune}"
NEW_TAG="${2:-}"
MANDARI_DIR="${MANDARI_DIR:-/opt/mandari}"
COMPOSE_FILES="${COMPOSE_FILES:-docker-compose.yml}"
APP_SERVICE="${APP_SERVICE:-mandari}"
WORKER_SERVICES="${WORKER_SERVICES:-}"
# Weitere Webprozesse mit dem Anwendungs-Image, die mit der Anwendung umschalten (Issue #1593); leer = die
# Prozessrolle web-public, wenn Compose sie kennt (Profil web-public aktiv)
WEB_SERVICES="${WEB_SERVICES:-}"
WORKER_CHECK_SECONDS="${WORKER_CHECK_SECONDS:-60}"
WORKER_HEALTH_SECONDS="${WORKER_HEALTH_SECONDS:-120}"
DB_SERVICE="${DB_SERVICE:-postgres}"
BACKUP_DIR="${BACKUP_DIR:-$MANDARI_DIR/backups}"
BACKUP_KEEP="${BACKUP_KEEP:-5}"
BACKUP_MAX_AGE_DAYS="${BACKUP_MAX_AGE_DAYS:-30}"
NOTIFY_EMAIL="${NOTIFY_EMAIL:-}"
DEPLOY_LOG="${DEPLOY_LOG:-$MANDARI_DIR/deploy-log.tsv}"
MIGRATE_LOCK_TIMEOUT="${MIGRATE_LOCK_TIMEOUT-10s}"
MIGRATE_RETRIES="${MIGRATE_RETRIES:-3}"
MIGRATE_RETRY_SECONDS="${MIGRATE_RETRY_SECONDS:-15}"
HIER=$(cd "$(dirname "$0")" && pwd)
VERIFY_PY="$HIER/verify_deploy.py"

cd "$MANDARI_DIR"
DC="docker compose"
for f in $COMPOSE_FILES; do DC="$DC -f $f"; done
if [ -z "$WORKER_SERVICES" ]; then
  # Vorgabe: die Worker fuer Ereignisse und Auftraege (manage.py events_worker: worker, worker-heavy,
  # worker-live),
  # soweit die Compose-Datei sie kennt, und der Ingestor. Aeltere, handgepflegte Dateien ohne diese
  # Dienste laufen so unveraendert weiter.
  DIENSTE=$($DC config --services < /dev/null 2>/dev/null || true)
  for svc in worker worker-heavy worker-live; do
    if printf '%s\n' "$DIENSTE" | grep -x "$svc" > /dev/null; then
      WORKER_SERVICES="$WORKER_SERVICES $svc"
    fi
  done
  WORKER_SERVICES="${WORKER_SERVICES# } ingestor"
  WORKER_SERVICES="${WORKER_SERVICES# }"
fi
if [ -z "$WEB_SERVICES" ]; then
  if $DC config --services < /dev/null 2>/dev/null | grep -x web-public > /dev/null; then
    WEB_SERVICES="web-public"
  fi
fi
OLD_TAG=$(grep -E '^IMAGE_TAG=' .env | cut -d= -f2)
[ -n "$OLD_TAG" ] || { echo "FEHLER: IMAGE_TAG fehlt in .env"; exit 1; }
REGISTRY=$(grep -E '^IMAGE_REGISTRY=' .env | cut -d= -f2)
REGISTRY="${REGISTRY:-ghcr.io/mandarioss}"

app_container() { $DC ps -q "$APP_SERVICE" | head -1; }

log() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }

# Vor-Deploy-Sicherungen begrenzen: hoechstens BACKUP_KEEP Stueck, keine aelter als BACKUP_MAX_AGE_DAYS Tage
alte_sicherungen_loeschen() {
  ls -1t "$BACKUP_DIR"/pre-deploy-*.dump 2>/dev/null | tail -n +$((BACKUP_KEEP + 1)) | xargs -r rm -f
  if [ "$BACKUP_MAX_AGE_DAYS" -gt 0 ] && [ -d "$BACKUP_DIR" ]; then
    find "$BACKUP_DIR" -maxdepth 1 -type f -name 'pre-deploy-*.dump' -mtime +$((BACKUP_MAX_AGE_DAYS - 1)) \
      -exec sh -c 'for f; do echo "Sicherung aelter als Hoechstalter geloescht: $f"; rm -f "$f"; done' sh {} +
  fi
}

run_manage() {
  # Einmalcontainer mit dem NEUEN Image, ohne Abhaengigkeiten hochzufahren
  # DB_MIGRATE_LOCK_TIMEOUT wirkt nur bei migrate und safemigrate (mandari/settings.py)
  logdatei="$1"; shift
  if ! IMAGE_TAG="$NEW_TAG" $DC run --rm --no-deps -T -e DB_MIGRATE_LOCK_TIMEOUT="$MIGRATE_LOCK_TIMEOUT" "$APP_SERVICE" python manage.py "$@" < /dev/null > "$logdatei" 2>&1; then
    grep -vE '^\{"ts"' "$logdatei" | tail -30
    echo "FEHLER: manage.py $*"
    return 1
  fi
  grep -vE '^\{"ts"' "$logdatei" | tail -30 || true
}

migrieren() {
  # Migrationsschritt mit Wiederholung: Scheitert eine Migration an der Sperrgrenze (etwa hinter der
  # naechtlichen Sicherung, die Lesesperren auf allen Tabellen haelt), ist sie zurueckgerollt und
  # laeuft beim naechsten Versuch erneut
  logdatei="$1"; shift
  versuch=1
  until run_manage "$logdatei" "$@"; do
    if [ "$versuch" -ge "$MIGRATE_RETRIES" ]; then
      return 1
    fi
    echo "Versuch $versuch von $MIGRATE_RETRIES gescheitert, neuer Versuch in $MIGRATE_RETRY_SECONDS s"
    versuch=$((versuch + 1))
    sleep "$MIGRATE_RETRY_SECONDS"
  done
}

# Eigener Schlüsseltresor (Issue #1696, deploy/tresor/README.md): Seine Tabellen liegen in einer eigenen
# Datenbank, "migrate" ohne --database erreicht sie nicht. Erkannt an einer URL in TRESOR_DATABASE_URL der .env oder
# an TRESOR_DATABASE_URL_FILE (deploy/geheimnisse).
tresor_eingerichtet() {
  grep -Eq '^TRESOR_DATABASE_URL(_FILE=.|=["'"'"']?[a-z][a-z0-9+]*://)' .env
}

tresor_migrieren() {
  # Vor dem Umschalten: Die Migrationen des Tresors legen nur an, der alte Stand kennt sie nicht
  tresor_eingerichtet || return 0
  echo "--- migrate --database tresor"
  migrieren /tmp/deploy_migrate_tresor.log migrate --database tresor --noinput || return 1
  run_manage /tmp/deploy_migrate_tresor_check.log migrate --database tresor --check
}

nachmigrieren() {
  # Nach bestandener Pruefung: zurueckgehaltene Migrationen (Safe.after_deploy und was davon
  # abhaengt) einspielen. Erst jetzt, weil ein Rueckfall auf den alten Stand danach nicht mehr
  # sicher waere. Danach darf keine Migration offen sein (migrate --check).
  tresor_migrieren || return 1
  echo "--- migrate (nach dem Umschalten)"
  migrieren /tmp/deploy_migrate_nach.log migrate --noinput || return 1
  echo "--- migrate --check"
  run_manage /tmp/deploy_migrate_check.log migrate --check
}

rueckfall_erlaubt() {
  # Darf das Image $2 (Ziel) nach dem laufenden Image $1 starten? Das laufende nennt mit rueckfall_pruefen (Exit 3) je
  # Datenart die Migration, die ein Image kennen muss, um sie richtig zu lesen ("BRAUCHT <app> <migration>"); das Ziel
  # muss alle kennen. 0 = erlaubt, sonst 1 mit Begruendung. Laesst sich nichts pruefen: nur, wenn das Ziel jede
  # eingespielte Migration seiner Apps kennt (ziel_kennt_alle_migrationen).
  laufend="$1"; ziel="$2"
  pruefung=/tmp/deploy_rueckfall.log
  echo "--- rueckfall_pruefen ($laufend -> $ziel)"
  rc=0
  IMAGE_TAG="$laufend" $DC run --rm --no-deps -T "$APP_SERVICE" python manage.py rueckfall_pruefen < /dev/null > "$pruefung" 2>&1 || rc=$?
  grep -vE '^\{"ts"' "$pruefung" | tail -20 || true
  [ "$rc" -ne 0 ] || return 0
  if grep -q "Unknown command: 'rueckfall_pruefen'" "$pruefung"; then
    # Ein Stand vor dieser Pruefung kennt auch die Daten nicht, die sie meldet: Er liest sie schon jetzt so wie das Ziel
    echo "  $laufend kennt rueckfall_pruefen nicht; nichts zu pruefen"
    return 0
  fi
  if [ "$rc" -ne 3 ]; then
    # Nicht pruefbar (etwa ein Image, das nicht startet): Kennt das Ziel jede eingespielte Migration seiner Apps, gibt
    # es keine Daten, die es falsch laese (sie braeuchten eine Migration, die es nicht kennt)
    echo "  Rueckfallpruefung mit $laufend nicht moeglich (Exit $rc, Log $pruefung)"
    ziel_kennt_alle_migrationen "$ziel"
    return
  fi
  if ! grep -q '^BRAUCHT ' "$pruefung"; then
    echo "  FEHLER: Exit 3 ohne BRAUCHT-Zeile, nichts pruefbar (Log $pruefung)"
    return 1
  fi
  fehlt=0
  for app in $(awk '$1 == "BRAUCHT" { print $2 }' "$pruefung" | sort -u); do
    migrationen=/tmp/deploy_rueckfall_ziel_$app.log
    if ! IMAGE_TAG="$ziel" $DC run --rm --no-deps -T "$APP_SERVICE" python manage.py showmigrations "$app" < /dev/null > "$migrationen" 2>&1; then
      echo "  FEHLER: Migrationen von $app in $ziel nicht lesbar (Log $migrationen)"
      fehlt=1
      continue
    fi
    for migration in $(awk -v app="$app" '$1 == "BRAUCHT" && $2 == app { print $3 }' "$pruefung"); do
      if grep -Eq "\] $migration\$" "$migrationen"; then
        echo "  OK   $ziel kennt $app.$migration"
      else
        echo "  FAIL $ziel kennt $app.$migration nicht"
        fehlt=1
      fi
    done
  done
  [ "$fehlt" -eq 0 ]
}

# Fuer "manage.py shell -c" im Ziel-Image: Zahl der eingespielten Migrationen seiner Apps, die es nicht kennt
UNBEKANNTE_MIGRATIONEN_PY='from django.db import connection; from django.db.migrations.loader import MigrationLoader; from django.db.migrations.recorder import MigrationRecorder; l = MigrationLoader(connection, ignore_no_migrations=True); bekannt = set(l.disk_migrations) | {r for m in l.disk_migrations.values() for r in m.replaces}; print("UNBEKANNTE_MIGRATIONEN", len({k for k in MigrationRecorder(connection).applied_migrations() if k[0] in l.migrated_apps} - bekannt))'

ziel_kennt_alle_migrationen() {
  unbekannt=/tmp/deploy_rueckfall_unbekannt.log
  if IMAGE_TAG="$1" $DC run --rm --no-deps -T "$APP_SERVICE" python manage.py shell -c "$UNBEKANNTE_MIGRATIONEN_PY" < /dev/null > "$unbekannt" 2>&1 \
    && grep -qx "UNBEKANNTE_MIGRATIONEN 0" "$unbekannt"; then
    echo "  OK   $1 kennt alle eingespielten Migrationen"
    return 0
  fi
  echo "  FAIL $1 kennt nicht alle eingespielten Migrationen oder ist nicht pruefbar (Log $unbekannt)"
  return 1
}

rueckfall_angehalten_pruefen() {
  # rueckfall_erlaubt bei angehaltener Anwendung: Waehrend der Pruefung entstehen keine Daten mehr, die das Ziel falsch
  # laese. Gesperrt: die Anwendung (Stand laut .env) wieder starten, 1. Laesst sie sich nicht anhalten, koennten
  # zwischen Pruefung und Umschalten noch solche Daten entstehen: dann nur zurueck, wenn das Ziel jede eingespielte
  # Migration kennt (dann gibt es nichts, was es falsch laese)
  if ! $DC stop "$APP_SERVICE" < /dev/null; then
    echo "  FAIL $APP_SERVICE liess sich nicht anhalten: Rueckfall nur, wenn $2 jede eingespielte Migration kennt"
    if ziel_kennt_alle_migrationen "$2"; then
      return 0
    fi
    echo "RUECKFALL GESPERRT: $APP_SERVICE laesst sich nicht anhalten, und $2 kennt nicht alle eingespielten Migrationen"
    $DC up -d --no-deps --wait "$APP_SERVICE" < /dev/null \
      || echo "WARNUNG: $APP_SERVICE nach der Rueckfallpruefung nicht gesund. Pruefen: $DC logs $APP_SERVICE"
    return 1
  fi
  if rueckfall_erlaubt "$1" "$2"; then
    return 0
  fi
  $DC up -d --no-deps --wait "$APP_SERVICE" < /dev/null \
    || echo "WARNUNG: $APP_SERVICE nach der Rueckfallpruefung nicht gesund. Pruefen: $DC logs $APP_SERVICE"
  return 1
}

verify() {
  # Anwendungspruefung im laufenden App-Container; Umgebung VERIFY_* durchreichen
  c=$(app_container)
  [ -n "$c" ] || { echo "FEHLER: App-Container nicht gefunden"; return 1; }
  env_args=""
  for v in VERIFY_HOST VERIFY_PATHS VERIFY_DEMO_PAGES VERIFY_MIN_BYTES; do
    eval wert="\${$v:-}"
    [ -n "$wert" ] && env_args="$env_args -e $v=$wert"
  done
  ausgabe=$(mktemp)
  # Skript ueber die Standardeingabe statt mit docker cp: Das scheitert an einem nur lesbaren Dateisystem
  # shellcheck disable=SC2086
  docker exec -i $env_args "$c" python manage.py shell -c "import sys; exec(sys.stdin.buffer.read())  # verify_deploy.py" \
    < "$VERIFY_PY" > "$ausgabe" 2>&1 || true
  grep -vE '^\{"ts"|objects imported' "$ausgabe" || true
  grep -q '^ERGEBNIS: alle' "$ausgabe"
  rc=$?
  rm -f "$ausgabe"
  return $rc
}

worker_container() {
  # Je Worker-Dienst eine Zeile "dienst container-id", auch fuer beendete Container;
  # "dienst -", wenn der Dienst keinen Container hat
  for s in $WORKER_SERVICES; do
    ids=$($DC ps -a -q "$s" < /dev/null 2>/dev/null || true)
    [ -n "$ids" ] || { echo "$s -"; continue; }
    for id in $ids; do echo "$s $id"; done
  done
}

gesundheit() {
  # Healthcheck-Zustand eines Containers (starting, healthy, unhealthy) oder leer ohne Healthcheck
  docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$1" 2>/dev/null || true
}

worker_beobachten() {
  # Zeichnet im Hintergrund jedes Beenden (Docker-Ereignis "die") der Worker-Container ab
  # Zeitpunkt $1 (Unix-Sekunden) auf, bis WORKER_CHECK_SECONDS nach diesem Aufruf. --since holt
  # Beendigungen zwischen Start und Aufruf aus dem Ereignispuffer nach. Laeuft parallel zur
  # Anwendungspruefung; worker_pruefen wartet auf das Ende und wertet aus.
  WORKER_EREIGNISSE=$(mktemp)
  WORKER_PID=""
  [ "$WORKER_CHECK_SECONDS" -gt 0 ] || return 0
  filter=""
  for id in $(worker_container | awk '$2 != "-" { print $2 }'); do
    filter="$filter --filter container=$id"
  done
  [ -n "$filter" ] || return 0
  # shellcheck disable=SC2086
  docker events --since "$1" --until "$(( $(date +%s) + WORKER_CHECK_SECONDS ))" \
    --filter type=container --filter event=die $filter \
    --format '{{.Actor.Attributes.name}} {{.Actor.Attributes.exitCode}}' > "$WORKER_EREIGNISSE" &
  WORKER_PID=$!
}

worker_pruefen() {
  # Die Worker (Ingestor, OCR-Worker, ...) beenden sich nach jedem Durchlauf planmaessig mit
  # Exit 0 und werden neu gestartet; Exit 0 ist daher kein Fehler, ebenso wenig die Zahl der
  # Neustarts. Fehlschlag: jede Beendigung mit Exit-Code ungleich 0 im Zeitfenster (z. B. ein
  # Image, das beim Start mit einem Importfehler abbricht und in einer Neustart-Schleife haengt),
  # ein Endzustand ausser "running" mit Exit-Code ungleich 0 und ein Dienst ohne Container.
  if [ "$WORKER_CHECK_SECONDS" -le 0 ]; then
    rm -f "$WORKER_EREIGNISSE"
    return 0
  fi
  echo "Pruefe Worker ($WORKER_SERVICES), ${WORKER_CHECK_SECONDS} s nach dem Start"
  if [ -n "$WORKER_PID" ] && ! wait "$WORKER_PID"; then
    echo "  WARNUNG Docker-Ereignisse nicht lesbar, pruefe nur den Endzustand"
  fi
  fehler=0
  while read -r name code; do
    [ -n "$name" ] || continue
    if [ "$code" = 0 ]; then
      echo "  OK   $name beendet mit Exit 0 (planmaessig)"
    else
      echo "  FAIL $name beendet mit Exit $code"
      fehler=1
    fi
  done < "$WORKER_EREIGNISSE"
  rm -f "$WORKER_EREIGNISSE"

  for zeile in $(worker_container | tr ' ' ':'); do
    dienst=${zeile%%:*}
    id=${zeile#*:}
    if [ "$id" = "-" ]; then
      echo "  FAIL $dienst: kein Container"
      fehler=1
      continue
    fi
    zustand=$(docker inspect -f '{{.Name}} {{.State.Status}} {{.State.ExitCode}} {{.RestartCount}}' "$id" 2>/dev/null || true)
    if [ -z "$zustand" ]; then
      echo "  FAIL $dienst: Zustand von Container $id nicht lesbar"
      fehler=1
      continue
    fi
    read -r cname status code neustarts <<EOF
$zustand
EOF
    cname=${cname#/}
    if [ "$status" = running ] || { [ "$code" = 0 ] && { [ "$status" = exited ] || [ "$status" = restarting ]; }; }; then
      echo "  OK   $cname: $status (Exit $code, Neustarts insgesamt $neustarts)"
    else
      echo "  FAIL $cname: $status, Exit $code (Neustarts insgesamt $neustarts)"
      fehler=1
    fi
  done
  # Gesundheitspruefung per Heartbeat (Issue #574): Container mit Healthcheck (die Worker fuer
  # Ereignisse, Auftraege und Zeitplaene erneuern eine Heartbeat-Datei, solange jede Rolle arbeitet)
  # muessen "healthy" werden. Container ohne Healthcheck (Ingestor) zaehlen nur mit dem Zustand oben.
  for zeile in $(worker_container | tr ' ' ':'); do
    dienst=${zeile%%:*}
    id=${zeile#*:}
    [ "$id" != "-" ] || continue
    gesund=$(gesundheit "$id")
    [ -n "$gesund" ] || continue
    gewartet=0
    while [ "$gesund" = starting ] && [ "$gewartet" -lt "$WORKER_HEALTH_SECONDS" ]; do
      sleep 5
      gewartet=$((gewartet + 5))
      gesund=$(gesundheit "$id")
    done
    if [ "$gesund" = healthy ]; then
      echo "  OK   $dienst: healthy (Heartbeat)"
    else
      echo "  FAIL $dienst: ${gesund:-unbekannt} (Heartbeat, nach ${gewartet} s)"
      fehler=1
    fi
  done
  echo "ERGEBNIS Worker: $([ "$fehler" -eq 0 ] && echo 'alle Pruefungen bestanden' || echo 'Pruefung fehlgeschlagen')"
  [ "$fehler" -eq 0 ]
}

notify() {
  betreff="$1"; text="$2"
  [ -n "$NOTIFY_EMAIL" ] || return 0
  c=$(app_container)
  [ -n "$c" ] || return 0
  docker exec "$c" python manage.py shell -c "
from django.core.mail import send_mail
send_mail('$betreff', '''$text''', None, ['$NOTIFY_EMAIL'])" >/dev/null 2>&1 || true
}

warte_auf_live() {
  # Sekunden ab Beginn der Umschaltung, bis /health/ im App-Container wieder 200 liefert
  # (Unterbrechung). Laeuft ueber compose exec, braucht keinen veroeffentlichten Port.
  # /health/ statt /health/live/, weil auch ein aelteres Rueckfall-Image es kennt.
  start="$1"
  i=0
  while [ $i -lt 300 ]; do
    if $DC exec -T "$APP_SERVICE" curl -sf -m 2 -o /dev/null "http://localhost:8000/health/" >/dev/null 2>&1; then
      echo $(( $(date +%s) - start )); return 0
    fi
    i=$((i + 1)); sleep 1
  done
  echo ">300"
}

switch_to() {
  # Reihenfolge Migration -> Worker -> Web: Die Worker laufen schon mit dem Stand $1, wenn die
  # Anwendung umschaltet; Auftraege und Ereignisse der neuen Webprozesse bleiben nicht liegen.
  tag="$1"
  # Die Zwischenkopie enthält alle Schlüssel: jedes Mal neu angelegt (mktemp, nur für das eigene Konto), nie eine
  # liegen gebliebene Datei mit anderen Rechten wiederverwendet
  neu=$(mktemp .env.neu.XXXXXX)
  if ! sed "s/^IMAGE_TAG=.*/IMAGE_TAG=$tag/" .env > "$neu"; then
    rm -f "$neu"
    echo "FEHLER: IMAGE_TAG in .env nicht umgestellt"
    return 1
  fi
  if ! cat "$neu" > .env; then
    # .env kann jetzt unvollständig sein: Die vollständige Kopie bleibt liegen (nur für das eigene Konto lesbar)
    echo "FEHLER: .env nicht geschrieben. Vollständige Kopie: $MANDARI_DIR/$neu"
    return 1
  fi
  rm -f "$neu"
  # shellcheck disable=SC2086
  $DC up -d --no-deps $WORKER_SERVICES < /dev/null
  $DC up -d --no-deps --wait "$APP_SERVICE" < /dev/null
  # Danach die Prozessrolle web-public (Issue #1593) auf denselben Stand, auch beim Rueckfall. Wird sie nicht
  # gesund, beantwortet die Anwendung das Portal (zweites Ziel in PORTAL_UPSTREAMS); das bricht nichts ab.
  if [ -n "$WEB_SERVICES" ]; then
    # shellcheck disable=SC2086
    $DC up -d --no-deps --wait $WEB_SERVICES < /dev/null \
      || echo "WARNUNG: $WEB_SERVICES nicht gesund – das Portal beantwortet $APP_SERVICE. Pruefen: $DC logs $WEB_SERVICES"
  fi
}

protokoll() {
  # Zeit, alt, neu, Ergebnis, Unterbrechung(s), Dauer(s)
  mkdir -p "$(dirname "$DEPLOY_LOG")"
  [ -f "$DEPLOY_LOG" ] || printf 'zeit\talt\tneu\tergebnis\tunterbrechung_s\tdauer_s\n' > "$DEPLOY_LOG"
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" "$2" "$3" "$4" "$5" >> "$DEPLOY_LOG"
}

case "$MODE" in
  prune)
    alte_sicherungen_loeschen
    ;;

  plan)
    [ -n "$NEW_TAG" ] || { echo "Tag fehlt"; exit 1; }
    log "Alt: $OLD_TAG  Neu: $NEW_TAG"
    docker pull -q "$REGISTRY/mandari:$NEW_TAG"
    docker pull -q "$REGISTRY/ingestor:$NEW_TAG" || echo "(kein Ingestor-Image mit diesem Tag)"
    echo "--- migrate --plan"; run_manage /tmp/deploy_plan.log migrate --plan
    if tresor_eingerichtet; then
      echo "--- migrate --database tresor --plan"; run_manage /tmp/deploy_plan_tresor.log migrate --database tresor --plan
    fi
    echo "--- check";          run_manage /tmp/deploy_check.log check
    df -h "$MANDARI_DIR" | tail -1
    ;;

  verify)
    worker_beobachten "$(date +%s)"
    GRUND=""
    verify || GRUND="die Anwendungspruefung"
    worker_pruefen || GRUND="${GRUND:+$GRUND und }die Worker-Pruefung"
    [ -z "$GRUND" ] || { log "Nicht bestanden: $GRUND ($OLD_TAG)"; exit 1; }
    log "Pruefung bestanden ($OLD_TAG)"
    ;;

  migrate)
    # Gegen den laufenden Stand: Einmalcontainer mit dessen Image
    NEW_TAG="$OLD_TAG"
    nachmigrieren || { log "FEHLER: Migrationen offen ($OLD_TAG)"; exit 1; }
    log "Migrationen eingespielt, keine offen ($OLD_TAG)"
    ;;

  rollback)
    [ -n "$NEW_TAG" ] || { echo "Tag fehlt"; exit 1; }
    log "Rueckfall $OLD_TAG -> $NEW_TAG"
    START=$(date +%s)
    ERGEBNIS=rollback-manuell
    if [ "${RUECKFALL_TROTZDEM:-}" = 1 ]; then
      log "WARNUNG: RUECKFALL_TROTZDEM=1, Rueckfallpruefung uebergangen. $NEW_TAG liest Daten von $OLD_TAG womoeglich falsch (DEPLOYMENT.md, Abschnitt Rollback)"
      ERGEBNIS=rollback-manuell-trotz-sperre
    elif ! rueckfall_angehalten_pruefen "$OLD_TAG" "$NEW_TAG"; then
      protokoll "$OLD_TAG" "$NEW_TAG" "rollback-gesperrt" "" "$(( $(date +%s) - START ))"
      log "RUECKFALL GESPERRT: $NEW_TAG wuerde vorhandene Daten falsch lesen oder liess sich nicht pruefen (Log /tmp/deploy_rueckfall*.log), $OLD_TAG laeuft weiter. Erst bereinigen (DEPLOYMENT.md, Abschnitt Rollback), dann erneut; bewusst trotzdem: RUECKFALL_TROTZDEM=1 sh $0 rollback $NEW_TAG"
      exit 1
    fi
    switch_to "$NEW_TAG"
    protokoll "$OLD_TAG" "$NEW_TAG" "$ERGEBNIS" "" "$(( $(date +%s) - START ))"
    verify || true
    ;;

  apply)
    [ -n "$NEW_TAG" ] || { echo "Tag fehlt"; exit 1; }
    START=$(date +%s)
    log "Deploy $OLD_TAG -> $NEW_TAG"

    mkdir -p "$BACKUP_DIR"
    # umask wirkt nur auf Neues: Verzeichnis und Sicherungen früherer Läufe ebenfalls schließen. Nur wenn das
    # Verzeichnis dem eigenen Konto gehört: Nach chmod 700 kann dann kein anderes Konto darin Dateien gegen
    # symbolische Links tauschen, während die Rechte geändert werden. Gehört es einem anderen Konto, bleiben
    # ältere Dateien unverändert.
    if [ -O "$BACKUP_DIR" ]; then
      chmod 700 "$BACKUP_DIR"
      for alt in "$BACKUP_DIR"/pre-deploy-*.dump; do
        # Nur gewöhnliche Dateien: Über einen symbolischen Link änderte chmod die Rechte der Zieldatei
        if [ -f "$alt" ] && [ ! -L "$alt" ]; then
          chmod 600 "$alt"
        fi
      done
    else
      echo "Hinweis: $BACKUP_DIR gehört einem anderen Konto, Rechte älterer Sicherungen bleiben unverändert"
    fi
    BACKUP="$BACKUP_DIR/pre-deploy-$NEW_TAG-$(date -u +%Y%m%d-%H%M).dump"
    # Ohne die Daten von suche_abschnitt (Vektorsuche, abgeleitet, mehrere GB kaum komprimierbar): wie die tägliche
    # Sicherung; nach einer Wiederherstellung `vektorindex aufbauen` und `einbetten` (DEPLOYMENT.md, „Vektorsuche“)
    $DC exec -T "$DB_SERVICE" sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc --exclude-table-data=public.suche_abschnitt' \
      < /dev/null > "$BACKUP"
    [ -s "$BACKUP" ] || { echo "FEHLER: Sicherung leer"; exit 1; }
    log "Sicherung $BACKUP ($(du -h "$BACKUP" | cut -f1))"
    # alte Dumps begrenzen (Anzahl und Hoechstalter)
    alte_sicherungen_loeschen

    # shellcheck disable=SC2086
    $DC stop $WORKER_SERVICES < /dev/null
    if ! tresor_migrieren; then
      MIGRATE_LOG=/tmp/deploy_migrate_tresor.log
    else
      echo "--- safemigrate"
      MIGRATE_LOG=/tmp/deploy_migrate.log
      migrieren "$MIGRATE_LOG" safemigrate --noinput && MIGRATE_LOG=""
    fi
    if [ -n "$MIGRATE_LOG" ]; then
      echo "Migration fehlgeschlagen – Code bleibt auf $OLD_TAG"
      # shellcheck disable=SC2086
      $DC up -d --no-deps $WORKER_SERVICES < /dev/null
      protokoll "$OLD_TAG" "$NEW_TAG" "migration-fehlgeschlagen" "" "$(( $(date +%s) - START ))"
      notify "[deploy] Migration fehlgeschlagen ($NEW_TAG)" "Migration auf $NEW_TAG fehlgeschlagen, Code bleibt auf $OLD_TAG. Log: $MIGRATE_LOG"
      exit 1
    fi

    T0=$(date +%s)
    switch_to "$NEW_TAG"
    # Worker-Beobachtung laeuft ab dem Umschalten parallel zur Anwendungspruefung
    worker_beobachten "$T0"
    UNTERBRECHUNG=$(warte_auf_live "$T0")
    log "Umgeschaltet, Unterbrechung ${UNTERBRECHUNG:-?} s"

    GRUND=""
    verify || GRUND="die Anwendungspruefung"
    worker_pruefen || GRUND="${GRUND:+$GRUND und }die Worker-Pruefung"
    if [ -z "$GRUND" ]; then
      if ! nachmigrieren; then
        # Der neue Stand bleibt: Ein Rueckfall loeste nichts, die zurueckgehaltenen Migrationen
        # gehoeren zu ihm. Bis sie eingespielt sind, kann er an fehlenden Spalten scheitern.
        protokoll "$OLD_TAG" "$NEW_TAG" "migration-nachher-offen" "$UNTERBRECHUNG" "$(( $(date +%s) - START ))"
        log "FEHLER: Migrationen nach dem Umschalten offen, $NEW_TAG laeuft. Nachholen: sh $0 migrate (Log /tmp/deploy_migrate_nach.log)"
        notify "[deploy] Migrationen offen ($NEW_TAG)" "Deploy $NEW_TAG ist umgeschaltet und geprueft, aber zurueckgehaltene Migrationen sind nicht eingespielt. Bitte sofort nachholen: sh $0 migrate. Log: /tmp/deploy_migrate_nach.log"
        exit 1
      fi
      protokoll "$OLD_TAG" "$NEW_TAG" "ok" "$UNTERBRECHUNG" "$(( $(date +%s) - START ))"
      log "Deploy $NEW_TAG bestanden. Rueckfall: sh $0 rollback $OLD_TAG  (Sicherung $BACKUP)"
    else
      log "PRUEFUNG FEHLGESCHLAGEN ($GRUND) – Rueckfall auf $OLD_TAG"
      # Direkt vor dem Umschalten, bei angehaltener Anwendung: Liest $OLD_TAG Daten falsch, die es inzwischen gibt
      # (etwa persoenliche Freigaben, #582), startet es nicht; der neue Stand laeuft weiter
      T1=$(date +%s)
      if ! rueckfall_angehalten_pruefen "$NEW_TAG" "$OLD_TAG"; then
        protokoll "$OLD_TAG" "$NEW_TAG" "rollback-gesperrt" "$UNTERBRECHUNG" "$(( $(date +%s) - START ))"
        log "RUECKFALL GESPERRT: $OLD_TAG wuerde vorhandene Daten falsch lesen oder liess sich nicht pruefen, $NEW_TAG laeuft weiter (ungeprueft). Vorgehen: DEPLOYMENT.md, Abschnitt Rollback"
        notify "[deploy] Rueckfall gesperrt ($NEW_TAG)" "Deploy $NEW_TAG hat $GRUND nicht bestanden. Der automatische Rueckfall auf $OLD_TAG ist gesperrt: $OLD_TAG wuerde vorhandene Daten falsch lesen, oder das liess sich nicht pruefen (Logs /tmp/deploy_rueckfall*.log). $NEW_TAG laeuft weiter und ist nicht geprueft. Bitte sofort pruefen und nach DEPLOYMENT.md, Abschnitt Rollback, vorgehen. Sicherung: $BACKUP"
        exit 1
      fi
      switch_to "$OLD_TAG"
      R=$(warte_auf_live "$T1")
      protokoll "$OLD_TAG" "$NEW_TAG" "rollback-automatisch" "$UNTERBRECHUNG+$R" "$(( $(date +%s) - START ))"
      notify "[deploy] Rueckfall auf $OLD_TAG" "Deploy $NEW_TAG hat $GRUND nicht bestanden und wurde automatisch auf $OLD_TAG zurueckgesetzt. Migrationen bleiben eingespielt (safemigrate). Sicherung: $BACKUP"
      verify || true
      exit 1
    fi
    ;;

  *) echo "Modus plan|apply|verify|rollback|migrate|prune"; exit 1 ;;
esac
