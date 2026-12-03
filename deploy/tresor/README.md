# Schlüsseltresor für Personenschlüssel

Personenbezogene Angaben (Konto, in Session erfasste Personen) sind zusätzlich mit einem Schlüssel je Person
verschlüsselt. Gelöscht wird eine Person, indem ihr Schlüssel vernichtet wird – auch in den Sicherungen, solange die
Schlüssel **nur** im Tresor und seiner eigenen, kurzen Sicherung liegen. Entscheidung und Begründung:
[ADR Personenschlüssel](../../docs/adr/20261202-personenschluessel-tresor.md), Issue #1696.

| Teil | Was | Frist |
|------|-----|-------|
| `tresor-db` | eigener PostgreSQL-Server, ohne WAL-Archiv und Replikation (`wal_level=minimal`) | – |
| eigener Datenträger | 1–2 GB, von VM-Sicherungen ausgenommen (Proxmox `backup=0`), unter `/srv/tresor` | – |
| `tresor-sicherung` | alle 15 Minuten `pg_dump` in zwei eigene restic-Repositorys | 7 Tage |

Die allgemeine Sicherung (`deploy/backup`) erfasst den Tresor nicht: Sie sichert nur den Haupt-Server, und die Marke
`.nobackup` in diesem Verzeichnis hält `.env`, Passwort und Arbeitsdateien des Tresors aus ihr heraus.

## Voraussetzungen

**Datenträger (Proxmox).** Eine eigene kleine Platte an der VM, von Sicherungen ausgenommen:

```sh
qm set <vmid> --scsi<n> <storage>:2,backup=0,discard=on
```

In der VM formatieren und einhängen; die Verzeichnisse erst **nach** dem Einhängen anlegen. Fehlt die Platte, fehlen
dann auch die Verzeichnisse, und `tresor-db` startet nicht (statt einen leeren Tresor auf der Systemplatte anzulegen):

```sh
mkfs.ext4 -L tresor /dev/<platte>
mkdir -p /srv/tresor
echo 'LABEL=tresor /srv/tresor ext4 defaults,nofail 0 2' >> /etc/fstab
mount /srv/tresor
mkdir -m 700 /srv/tresor/daten /srv/tresor/arbeit
```

Snapshots der VM erfassen alle Platten, auch die mit `backup=0`: Snapshots nach spätestens 7 Tagen löschen.

**restic-Ziele.** Zwei Standorte wie bei der allgemeinen Sicherung, aber eigene Pfade und ein eigenes Passwort.
Automatische Snapshots des Ziels (etwa einer Storage Box) dürfen den Pfad nicht länger als 7 Tage halten – sonst
lebt ein vernichteter Schlüssel dort weiter.

## Einrichten

```sh
cd <checkout>/deploy/tresor
cp .env.example .env && chmod 600 .env          # TRESOR_PG_PASSWORD: openssl rand -hex 32, Ziele eintragen
mkdir -m 700 -p secrets ssh status
openssl rand -base64 33 > secrets/restic_password && chmod 600 secrets/restic_password
# ssh/: eigener Schlüssel (ssh-keygen -t ed25519 -N '' -f ssh/id_ed25519), known_hosts, ggf. config
docker compose build
docker compose up -d tresor-db
docker compose run --rm -T tresor-sicherung init
```

Das restic-Passwort zusätzlich außerhalb des Servers verwahren (Passwortverwalter, Notfallumschlag). Ohne es ist die
Sicherung des Tresors nicht lesbar – und ein verlorener Tresor samt Sicherung bedeutet den Verlust aller
personenbezogenen Angaben.

In der `.env` der Anwendung:

```sh
TRESOR_DATABASE_URL=postgresql://tresor:<TRESOR_PG_PASSWORD>@tresor-db:5432/tresor
TRESOR_PFLICHT=an
```

**Neu, vor dem ersten Stand mit Tresor-App (0.15):** `.env` ergänzen, dann wie immer deployen. `deploy.sh` (und
`update.sh`) erkennen `TRESOR_DATABASE_URL` und führen vor dem Umschalten `migrate --database tresor` aus. Es gibt
nichts umzuziehen.

**Schon mit Schlüsseln in der Hauptdatenbank** (Tresor-App lief bisher ohne `TRESOR_DATABASE_URL`): in einem ruhigen
Moment

```sh
cd /opt/mandari                                   # Installationsverzeichnis
# .env ergänzen (siehe oben), dann
sh deploy/scripts/deploy.sh migrate               # legt die Tabellen im Tresor an
docker compose up -d                              # Anwendung und Worker lesen die neue .env
docker compose run --rm --no-deps -T mandari python manage.py tresor_umzug < /dev/null           # zählen
docker compose run --rm --no-deps -T mandari python manage.py tresor_umzug --apply < /dev/null   # umziehen
docker compose run --rm --no-deps -T mandari python manage.py doctor < /dev/null
```

Zwischen Neustart und Umzug zeigen Felder mit Personenschlüssel leer an; Speichern behält den Geheimtext. Die
Sicherungen der Hauptdatenbank enthalten die Schlüssel aus der Zeit davor bis zum Ende ihrer Frist (30 Tage).

**Erst danach die Sicherung starten** (vorher fehlen die Tabellen, und jeder Lauf endete mit Fehler):

```sh
cd /opt/mandari/deploy/tresor && docker compose up -d
docker compose run --rm -T tresor-sicherung run && docker compose run --rm -T tresor-sicherung status
```

**Cron auf dem Host:** vorgemerkte Vernichtungen nachholen (falls der Tresor beim Löschen nicht erreichbar war) und
die Sicherung überwachen:

```cron
17 * * * * cd /opt/mandari && docker compose run --rm --no-deps -T mandari python manage.py tresor_abgleich --nur-vernichten --apply < /dev/null >> /var/log/mandari-tresor-abgleich.log 2>&1
*/20 * * * * /opt/mandari/deploy/tresor/scripts/tresor-waechter.sh > /dev/null
```

Einmal `scripts/tresor-waechter.sh --test` ausführen (Testmail an `TRESOR_ALERT_TO`).

## Überwachung

- **Wächter** (`scripts/tresor-waechter.sh`, Cron siehe oben): Mail über den mandari-Container, wenn ein Container
  steht, die letzte Sicherung mit Fehler endete, die letzte erfolgreiche älter als `TRESOR_MAX_ALTER_MIN` (60) Minuten
  oder die letzte Prüfung älter als 8 Tage ist; höchstens eine Mail je 6 Stunden.
- `docker compose run --rm -T tresor-sicherung status`: letzte Sicherung, letzter Fehler, Anzahl vergebener und
  vorrätiger Schlüssel. Die Statusdateien liegen in `status/` (`last_success`, `last_error`, `last_count`, `check_ok`).
- **Bremse:** Hat der Tresor weniger als halb so viele Schlüssel wie beim letzten Erfolg (falsche oder leere Platte,
  leere Datenbank), sichert der Lauf ihn, wendet aber die Frist nicht an und markiert nichts; der Wächter meldet es.
  So verschwinden die guten Stände nicht nach 7 Tagen. Ist der Rückgang gewollt (viele Löschungen auf einmal):
  `docker compose run --rm -T -e TRESOR_RUECKGANG_ERLAUBT=1 tresor-sicherung run`.
- Scheitert ein Repository, sichert der Lauf trotzdem ins andere, markiert aber nichts und meldet den Fehler. Solange
  ein Repository nicht erreichbar ist, läuft dort auch keine Frist ab: Der Wächter muss das zeitnah melden.
- `manage.py doctor` meldet einen fehlenden oder nicht erreichbaren Tresor und einen Vorrat ohne gesicherte
  Schlüssel. Neue Personen bekommen bevorzugt Schlüssel, die schon in einer Sicherung stecken; die Sicherung markiert
  sie (nur nach Erfolg in **allen** Repositorys und nur, was mindestens 5 Minuten vor dem Dump erzeugt wurde).
- Wöchentlich prüft `restic check` ein zufälliges Viertel der Daten beider Repositorys.

## Wiederherstellen

Reihenfolge: **erst der Tresor, dann die Hauptdatenbank, dann der Abgleich.** Anwendung, Worker, Sicherung des
Tresors und der Cron für `tresor_abgleich` stehen dabei.

```sh
cd /opt/mandari && docker compose stop mandari worker worker-heavy worker-live ingestor
# Cron-Zeile für tresor_abgleich auskommentieren
cd deploy/tresor && docker compose stop tresor-sicherung
# Platte ersetzt? Einhängen, /srv/tresor/daten und /srv/tresor/arbeit anlegen, dann:
docker compose up -d tresor-db
docker compose run --rm -T --entrypoint sh tresor-sicherung -c 'restic -r "$RESTIC_REPO_1" snapshots --tag tresor'
docker compose run --rm -T --entrypoint sh tresor-sicherung -c '
    set -e; trap "rm -rf /work/zurueck" EXIT
    restic -r "$RESTIC_REPO_1" restore latest --tag tresor --target /work/zurueck   # oder eine Kennung statt latest
    pg_restore --clean --if-exists --no-owner -d "$TRESOR_PG_DB" /work/zurueck/work/tresor.dump'
```

Ist das erste Repository nicht erreichbar, `RESTIC_REPO_2` nehmen. Danach gegebenenfalls die Hauptdatenbank
zurückspielen (`docs/BACKUP.md`), Anwendung starten und abgleichen:

```sh
cd /opt/mandari && docker compose up -d
docker compose run --rm --no-deps -T mandari python manage.py tresor_abgleich < /dev/null          # zählen
docker compose run --rm --no-deps -T mandari python manage.py tresor_abgleich --apply < /dev/null  # abgleichen
cd deploy/tresor && docker compose up -d     # Sicherung wieder an; Cron-Zeile wieder einkommentieren
```

Der Abgleich vernichtet Schlüssel erneut, deren Vernichtung das Sicherheitsprotokoll der Hauptdatenbank nennt, trägt
Schlüssel als vergeben nach, die ein Inhaber trägt, und löscht Konten und Personen erneut, deren Schlüssel laut Tresor
vernichtet ist. So bleibt eine Löschung bestehen, gleich welche Seite älter ist.

## Rückweg: Schlüssel wieder in der Hauptdatenbank

Nur wenn der eigene Tresor aufgegeben werden soll. Danach wirkt eine Löschung in den Sicherungen erst nach deren Frist.
Jeder Schritt bricht bei einem Fehler ab; dann nicht weitermachen, der Tresor bleibt unverändert.

```sh
cd /opt/mandari
# 1. TRESOR_DATABASE_URL leeren und TRESOR_PFLICHT=aus in der .env; Anwendung und Worker anhalten (sonst vergibt der
#    laufende Stand weiter Schlüssel im Tresor)
docker compose stop mandari worker worker-heavy worker-live ingestor
# 2. Tabellen in der Hauptdatenbank: Gibt es sie noch nicht (Ausgabe leer), hat Django die Migration dort trotzdem
#    als angewandt vermerkt – Vermerk zurücknehmen und anlegen
docker compose exec -T postgres sh -c 'psql -X -At -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "select to_regclass('"'"'tresor_personenschluessel'"'"')"'
docker compose run --rm --no-deps -T mandari python manage.py migrate tresor zero --fake < /dev/null   # nur wenn leer
docker compose run --rm --no-deps -T mandari python manage.py migrate tresor < /dev/null
# 3. Inhalt übertragen, ohne Zwischendatei (die Tabellen in der Hauptdatenbank sind leer)
docker compose -f deploy/tresor/docker-compose.yml --project-directory deploy/tresor exec -T tresor-db \
    pg_dump -U tresor -d tresor --data-only -t tresor_personenschluessel -t tresor_vernichtung \
  | docker compose exec -T postgres sh -c 'psql -X -v ON_ERROR_STOP=1 --single-transaction -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
# 4. Anwendung und Worker mit der neuen .env starten, prüfen
docker compose up -d
docker compose run --rm --no-deps -T mandari python manage.py doctor < /dev/null
```

Den Tresor-Stack erst abbauen, wenn `doctor` in der Hauptdatenbank dieselben Anzahlen zeigt wie
`tresor-sicherung status`: `docker compose down` in `deploy/tresor`, dann `/srv/tresor` und die beiden
Tresor-Repositorys löschen. Ohne Läufe wendet niemand mehr die Frist an; Löschungen wirkten dort sonst nie.

## Prüfung

`tests/rundlauf.sh` (CI-Job „Sicherung“) startet den Stack mit zwei lokalen Repositorys und prüft: kein WAL-Archiv,
kein Start ohne Datenträger, Sicherung in beide Repositorys, Markierung mit Abstand, kein Dump bleibt liegen, nichts
markiert bei einem gescheiterten Repository, Frist über alle Stände, Zurückspielen (ein vernichteter Schlüssel steckt im
neuesten Stand nicht mehr), die Bremse bei geschrumpftem Tresor, den Cron-Betrieb und den Wächter.
