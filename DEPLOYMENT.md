# Deployment-Anleitung für mandari

## Übersicht

| Weg | Wann nutzen |
|-----|-------------|
| `install.sh` | Erstinstallation auf einem Server mit Docker Compose (siehe [README](README.md#installation)) |
| `update.sh` | Aktualisieren für Selbstbetreiber: Sicherung, Migration, Umschalten, Prüfung, Rückfall |
| `deploy/scripts/deploy.sh` | Nicht interaktiv (Betrieb, Cron, CI), gleiche Prüfung und gleicher Rückfall |
| `deploy/scripts/staging_update.sh` | Staging als Prüfstand: zieht per systemd-Timer den neuesten grünen `dev`-Stand nach ([unten](#staging-als-prüfstand)) |
| `install-k8s.sh` bzw. Helm | Kubernetes, siehe [`deploy/kubernetes/README.md`](deploy/kubernetes/README.md) |

Die Images baut `.github/workflows/release.yml` und legt sie in der GitHub Container Registry ab
(`ghcr.io/mandarioss/mandari`, `ghcr.io/mandarioss/ingestor`): `dev` → `:dev` und `:dev-<commit>`,
`main` → `:latest` und `:main-<commit>`, ein Release → `:<version>` (z. B. `:v0.12.0`), ab 0.13 dazu das Linien-Tag
(`:v0.13`) für die jüngste Patch-Version der Linie und `:latest` nur, wenn der Commit des Release der Kopf von
`main` ist. `latest` ist damit der jüngste Stand von `main` (Produktion), keine Zusage einer Version
([Release-Politik](docs/RELEASE_POLITIK.md), Abschnitt 1).
Die Website (`ghcr.io/mandarioss/website`) entsteht im Repository
[mandariOSS/marketing-website](https://github.com/mandariOSS/marketing-website); derselbe Workflow gibt ihr
jeweils dieselben Tags (Kopie des aktuellen Website-Stands), denn `docker-compose.yml` und das Helm-Chart
ziehen alle drei Images mit **einem** `IMAGE_TAG`. Danach prüft er ohne Anmeldung, dass jedes Tag für alle
drei Images abrufbar ist (`scripts/check_image_tags.py`, auch von Hand nutzbar:
`python scripts/check_image_tags.py v0.11.0 latest dev`).
Commit-Tags im Paket `website` haben zwei Quellen: `dev-<commit>`/`main-<commit>` aus diesem Workflow nennen einen
mandari-Commit, die gleichnamigen Tags aus dem Website-Repository einen Website-Commit. Welcher Website-Stand in
einem Image steckt, zeigt das Label `org.opencontainers.image.revision`. Beweglich sind nur `latest`, `dev` und die Linien-Tags
(`v0.13`); ein anderes Tag, das es schon mit anderem Inhalt gibt, überschreibt der Workflow nicht (Warnung im Lauf).

Ein Push deployt nichts; umgeschaltet wird auf dem Server mit `update.sh` oder `deploy/scripts/deploy.sh`.
Einzige Ausnahme ist eine Staging-Umgebung mit `deploy/scripts/staging_update.sh`: Sie holt sich neue
`dev`-Stände selbst, sobald CI und Release-Lauf grün sind ([Staging als Prüfstand](#staging-als-prüfstand)).
`install.sh --tag …` und `update.sh --tag …` prüfen vorab, ob es das Tag für alle drei Images gibt, und
brechen sonst mit einer Meldung ab, bevor sie etwas verändern.

### Installation ohne Rückfragen

`./install.sh --unattended` übernimmt Domain, Admin-Konto und weitere Werte aus Umgebungsvariablen
(Beispiel im [README](README.md#installation)) und ist für Automatisierung gedacht. Er richtet nur
eine **neue** Installation ein: Liegt im Verzeichnis bereits eine `.env`, bricht er mit Exit-Code 1
ab, ohne Container, Daten oder Konfiguration anzufassen. Eine bestehende Installation wird mit
`./update.sh` aktualisiert. Den Mailserver übernimmt er aus `EMAIL_HOST`, `EMAIL_PORT` (Standard 587; 465 = SSL,
sonst STARTTLS, abweichend über `EMAIL_USE_TLS`/`EMAIL_USE_SSL`), `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` und
`DEFAULT_FROM_EMAIL`; ohne `EMAIL_HOST` bleibt er für später offen. Benutzer und Passwort stehen in einfachen
Anführungszeichen in der `.env` und dürfen deshalb kein `'` enthalten und nicht auf `\` enden.

Soll eine Installation ohne Rückfragen verworfen und neu aufgesetzt werden (z. B. eine
Testumgebung), muss das ausdrücklich angegeben werden:

```bash
./backup.sh                                          # vorher sichern
./install.sh --unattended --reinstall-destroy-data
```

Das entfernt die Container und **alle Daten-Volumes** (Datenbank, Uploads, Dokument-Cache,
Suchindex, Zertifikate) und erzeugt neue Schlüssel. Die bisherige `.env` bleibt als
`.env.vor-neuinstallation-<Zeitstempel>` liegen: Sie enthält den alten `ENCRYPTION_MASTER_KEY`, ohne
den ältere Sicherungen nicht mehr lesbar sind. Die Datei nach Gebrauch sicher verwahren oder löschen.
Interaktiv (`./install.sh` ohne `--unattended`) fragt der Installer wie bisher nach.

`ADMIN_PASSWORD` braucht mindestens 12 Zeichen; ein kürzeres bricht den Lauf vor jeder Änderung ab. Die übrigen
Regeln der Passwortrichtlinie (häufige Passwörter, Ähnlichkeit zur Adresse, nur Ziffern) prüft der Installer mit
der Anwendung, bevor er das Konto anlegt; scheitert das, nennt er den Grund und legt kein Konto an. `ACME_EMAIL`
ist optional: Ohne Adresse holt Caddy die Zertifikate ohne Kontaktadresse. Platzhalter wie `admin@example.com`
übernimmt der Installer nicht, Let's Encrypt lehnt sie ab.

`./install.sh --help` zeigt alle Optionen.

### Ohne install.sh

Wer nur `docker-compose.yml`, `Caddyfile`, `scripts/init-website-db.sh`, `deploy/seccomp/anwendung.json` und eine `.env` herunterlädt (Kopf von
`docker-compose.yml`, „Download Only“), richtet die Datenbank selbst ein. Die Anwendung migriert beim Start
bewusst nicht (`mandari/docker-entrypoint.sh`, Abschnitt „Datenbank-Migration“): Worker und Ingestor
liefen sonst gegen ein leeres Schema. `scripts/init-website-db.sh` legt beim ersten Start von
PostgreSQL die Datenbank der Website an; fehlt die Datei, legt Docker an ihrer Stelle ein Verzeichnis an, und
PostgreSQL bricht die Einrichtung ab.

```bash
mkdir -p mandari/scripts mandari/deploy/seccomp && cd mandari
base=https://raw.githubusercontent.com/mandariOSS/mandari/main
curl -LO $base/docker-compose.yml
curl -LO $base/Caddyfile
curl -Lo scripts/init-website-db.sh $base/scripts/init-website-db.sh
curl -Lo deploy/seccomp/anwendung.json $base/deploy/seccomp/anwendung.json
curl -Lo .env $base/.env.example
chmod 600 .env
# .env bearbeiten: DOMAIN, POSTGRES_PASSWORD, SECRET_KEY, ENCRYPTION_MASTER_KEY, REDIS_PASSWORD
# (Befehle zum Erzeugen am Ende der Datei), optional ACME_EMAIL und EMAIL_*

docker compose up -d postgres redis elasticsearch
docker compose run --rm mandari python manage.py migrate --noinput
docker compose run --rm mandari python manage.py setup_roles
docker compose run --rm website python manage.py migrate --noinput
docker compose up -d
docker compose exec mandari python manage.py createsuperuser
(umask 077; openssl rand -base64 32 > .backup-passphrase)   # nur, wenn backup.sh dazukommt
```

`docker compose run` wartet, bis PostgreSQL, Redis und Elasticsearch gesund sind. Kommunen importiert
`docker compose exec mandari python manage.py import_oparl_sources` (alle inaktiv, im Admin einzeln aktivieren).
Für Aktualisierungen und Sicherungen braucht es `update.sh` und `backup.sh`; beide setzen das ganze Repository
voraus. Wer bei den Einzeldateien bleibt, aktualisiert wie unter „Datenbank-Migration“ beschrieben.

---

## 🚀 Aktualisieren

### Mit `update.sh`

```bash
./update.sh                # auf latest
./update.sh --tag v0.11.0  # bestimmte Version (https://github.com/mandariOSS/mandari/releases)
./update.sh --tag dev      # Entwicklungsstand (instabil)
./update.sh --dry-run      # nur prüfen, nichts ändern
./update.sh --rollback     # auf die vorherige Version zurück
```

**Welche Version?** Alle zwei Wochen erscheint eine Version, ohne Handarbeit einspielbar
(`./update.sh --tag <Version>`; `latest` folgt dem Stand von `main` und kann neuer sein als das jüngste
Release). Unterstützt wird nur die jüngste Version; Pflegeversionen und LTS gibt es nicht. Die
Übergangslinien 0.11 und 0.12 erhalten noch bis 31.01.2027 Sicherheitskorrekturen ab „mittel“ und
Korrekturen kritischer Fehler; wer eine davon betreibt, aktualisiert bis dahin auf die jüngste Version.
Patch-Versionen spielt man mit fester Version ein: `./update.sh --tag <Version>`. Das bewegliche Linien-Tag (etwa `v0.13`) zeigt, welche Patch-Version die jüngste ist; zum
Einspielen taugt es nicht, weil der automatische Rückfall ein bewegliches Tag (wie auch `latest`) nicht auf das
vorherige Image zurückführen kann.
Welche Versionen unterstützt werden, steht in [SECURITY.md](SECURITY.md#unterstützte-versionen),
die Regeln in der [Release-Politik](docs/RELEASE_POLITIK.md).

### Automatische Updates

`install.sh` richtet sie ein (Rückfrage, unbeaufsichtigt `AUTO_UPDATE`), auf einem bestehenden Server
`./update.sh --auto-einrichten`. Danach startet die Crontab jede Nacht zwischen 4 und 5 Uhr
`./update.sh --auto`:

1. `manage.py neue_version` fragt die öffentliche Liste der Releases bei GitHub ab
   (`api.github.com`, ohne Angaben zur Installation).
2. Eine neue **Patch-Version** derselben Linie (0.16.1 → 0.16.3) enthält nur Korrekturen und kommt von selbst:
   Sicherung, Migrationen, Umschalten, Anwendungsprüfung und Rückfall wie bei einem Update von Hand. Scheitert
   die Sicherung, bleibt alles, wie es ist.
3. Eine **neue Version** (0.17.0) bringt Funktionen und Migrationen mit. Sie wird einmal gemeldet, mit Hinweis, falls
   sie Sicherheitskorrekturen enthält; eingespielt wird sie mit `./update.sh --tag <Version>`.
4. Das Ergebnis geht per Mail an die Empfänger der Betriebsalarme (`INSIGHT_ALERT_EMAILS`, sonst die Superuser).
   Nach einem Rückfall versucht der Lauf dieselbe Version nicht noch einmal.

| `AUTO_UPDATE` in der `.env` | Wirkung |
|---|---|
| `patch` | Patch-Versionen einspielen, neue Versionen melden (Vorgabe von `install.sh`) |
| `alle` | auch neue Versionen einspielen, außer einer neuen Hauptversion |
| `aus` oder ohne Eintrag | nichts einspielen, nichts melden |

Aus `IMAGE_TAG=latest` oder `v0.16` wird beim ersten automatischen Update die feste Version, damit der Rückfall
greift. Entwicklungsstände (`dev`, Commit-Tags) bleiben unberührt. Liegt die Installation in einem Git-Checkout, spult
der Lauf ihn auf den Commit der Version vor; eigene Änderungen daran lässt er stehen und meldet es im Protokoll.
Die Uhrzeit steht in der Crontab (`crontab -e`), das Protokoll in `logs/auto-update.log`. Ob die Installation auf dem
Stand ist, zeigt `manage.py doctor` (Prüfung `aktualisierung`).

Das **Betriebssystem des Servers** und Docker aktualisiert der Betreiber, unter Debian und Ubuntu etwa mit
`unattended-upgrades`. Für Kubernetes siehe
[deploy/kubernetes/README.md](deploy/kubernetes/README.md#automatische-patch-updates).

### Mit Skript: Gesundheitsprüfung und automatischer Rückfall

`deploy/scripts/deploy.sh` ist nicht interaktiv (für Betrieb, Cron, CI) und macht aus
jedem Deploy einen geprüften Vorgang: Sicherung, `safemigrate`, Umschalten mit `--wait`,
dann **Anwendungsprüfung im Container** (`deploy/scripts/verify_deploy.py`: Readiness,
Anmeldeseite, Bürgerportal, OParl-System, optional angemeldete Demo-Seiten, jeweils mit
Inhaltsprüfung) und **Worker-Prüfung**: Beendet sich ein Container aus `WORKER_SERVICES` in den
ersten `WORKER_CHECK_SECONDS` (Standard 60) mit einem Exit-Code ungleich 0 (etwa in einer
Neustart-Schleife nach einem Startfehler), gilt der Deploy als gescheitert; Exit 0 ist planmäßig, weil die Worker nach jedem
Durchlauf enden und neu starten. Worker mit Healthcheck (`worker`, `worker-heavy`, `worker-live`: Heartbeat-Datei
von `events_worker`) müssen außerdem binnen `WORKER_HEALTH_SECONDS` (Standard 120) „healthy“ werden,
und die Anwendungsprüfung verlangt, dass lebende Worker alle Rollen bedienen, die die Installation
braucht (`VERIFY_WORKER_SECONDS`, Standard 90; Issue #574). Ein Stand ohne laufenden Worker fällt so
beim Deploy auf, nicht erst, wenn Erinnerungen ausbleiben. Scheitert eine der Prüfungen, schaltet das Skript **selbsttätig auf
das vorherige Image zurück** und meldet das per Mail. Jeder Lauf schreibt eine Zeile in `deploy-log.tsv`
(alt, neu, Ergebnis, Unterbrechung in Sekunden, Dauer), die Grundlage für die Kennzahl
„Ausfallzeit je Deploy“ aus dem Verfügbarkeitskonzept.

Nach bestandener Prüfung spielt das Skript mit `migrate` ein, was `safemigrate` vor dem Umschalten
zurückgehalten hat: Migrationen mit `Safe.after_deploy` und alle, die von ihnen abhängen, auch solche, die der
neue Code braucht. Danach prüft `migrate --check`, dass keine Migration offen ist. Scheitert das, bleibt der
neue Stand (ein Rückfall löste nichts), das Skript endet mit Fehler, meldet es per Mail und schreibt
`migration-nachher-offen` ins Protokoll; nachholen mit `deploy.sh migrate`. Jede Migration wartet höchstens
`MIGRATE_LOCK_TIMEOUT` (Standard `10s`) auf eine Tabellensperre und rollt danach zurück, das Skript versucht
es `MIGRATE_RETRIES`-mal (Standard 3). Ohne Grenze wartete etwa ein `DROP TABLE` hinter der nächtlichen
Sicherung, und alle Abfragen auf dieselbe Tabelle warteten hinter ihm. Die Grenze wirkt nur über die
Direktverbindung (`DB_DIRECT_URL`) bzw. ohne PgBouncer.

```bash
# Umgebung einmalig in einer Datei ablegen (Dienstnamen, Compose-Dateien, Empfänger)
set -a; . /opt/mandari/deploy.env; set +a
sh deploy/scripts/deploy.sh plan   v0.11.0   # Images ziehen, migrate --plan, check
sh deploy/scripts/deploy.sh apply  v0.11.0   # Sicherung, Migration, Umschalten, Prüfung, ggf. Rückfall
sh deploy/scripts/deploy.sh verify           # nur die Prüfungen (Seiten + Worker) gegen den laufenden Stand
sh deploy/scripts/deploy.sh rollback <tag>   # von Hand zurück auf ein früheres Tag
sh deploy/scripts/deploy.sh migrate         # zurückgehaltene Migrationen gegen den laufenden Stand nachholen
sh deploy/scripts/deploy.sh prune           # Vor-Deploy-Sicherungen auf Anzahl und Höchstalter kürzen
```

Die Sicherung vor jedem Deploy (`BACKUP_DIR`) bleibt höchstens `BACKUP_KEEP` Stück (Standard 5) und höchstens
`BACKUP_MAX_AGE_DAYS` Tage (Standard 30) liegen, wie die Offsite-Sicherungen (`docs/BACKUP.md`). Gelöschte Daten
verschwinden so mit der Zeit auch aus diesen Sicherungen. Damit die Grenze auch ohne Deploy greift, täglich
`deploy.sh prune` aufrufen, etwa per Cron:

```cron
15 4 * * * set -a; . /opt/mandari/deploy.env; set +a; cd /opt/mandari && sh deploy/scripts/deploy.sh prune
```

Alle Parameter (`MANDARI_DIR`, `COMPOSE_FILES`, `APP_SERVICE`, `WORKER_SERVICES`,
`WORKER_CHECK_SECONDS`, `DB_SERVICE`, `BACKUP_DIR`, `BACKUP_KEEP`, `BACKUP_MAX_AGE_DAYS`, `NOTIFY_EMAIL`,
`MIGRATE_LOCK_TIMEOUT`, `MIGRATE_RETRIES`, `MIGRATE_RETRY_SECONDS`, `VERIFY_*`) stehen im Kopf
des Skripts.
Migrationen müssen abwärtskompatibel sein: Der Rückfall rollt Code zurück, keine
Migrationen (`django-safemigrate` spielt nur verträgliche Migrationen vor dem Umschalten ein).
Das interaktive `update.sh` für Selbst-Hoster nutzt dieselbe Anwendungsprüfung und rollt
bei Fehlschlag ebenfalls zurück. Wie `deploy.sh` hält es die Worker (`WORKER_SERVICES`,
Standard `ingestor worker worker-heavy worker-live`) während aller Migrationen an und startet sie erst danach
mit dem neuen Image – auch bei Abbruch oder Rückfall werden sie wieder gestartet. Die Worker für
Ereignisse und Aufträge (`worker`, `worker-heavy`, `worker-live`) starten schon nach den Migrationen vor dem
Umschalten der Anwendung (**Reihenfolge Migration → Worker → Web**), damit Aufträge der neuen
Webprozesse sofort abgearbeitet werden. Sie wechseln nach den Migrationen immer auf das neue Image, auch
wenn ein eigenes `WORKER_SERVICES` sie nicht nennt; `--rollback` setzt sie ebenfalls zurück. Dienste, die
die Compose-Datei nicht kennt, überspringt das Skript.

Ohne Angabe nimmt `deploy.sh` die Dienste `worker`, `worker-heavy`
und `worker-live` (soweit die Compose-Datei sie kennt) und den Ingestor. Es startet alle `WORKER_SERVICES` nach der Migration **vor** der Anwendung
(Migration → Worker → Web) und prüft sie danach wie bisher.

### Staging als Prüfstand

Eine Staging-Umgebung kann sich selbst auf dem neuesten geprüften `dev`-Stand halten.
`deploy/scripts/staging_update.sh` läuft dafür alle fünf Minuten per systemd-Timer und arbeitet
**pull-basiert**: Der Server fragt die öffentliche GitHub-API, GitHub braucht keinen Zugang zum Server.

Ein Lauf

1. ermittelt das neueste Commit auf `dev`, für das der **Release-Lauf** (Images gebaut und veröffentlicht)
   **und die CI** erfolgreich waren. Als CI zählt der Lauf in der Merge-Queue für genau dieses Commit
   (ein Push auf `dev` startet keine CI, die Queue hat das Commit schon geprüft) oder ein Lauf direkt
   auf `dev` (von Hand oder der nächtliche Volllauf);
2. vergleicht dessen Tag `dev-<commit>` mit dem laufenden `IMAGE_TAG`. Gleich oder älter: nichts zu tun;
3. ruft sonst den vorhandenen Deploy-Weg auf: `deploy.sh plan <tag>` (Images ziehen, `migrate --plan`,
   `check`), dann `deploy.sh apply <tag>` mit Sicherung, Migration, Umschalten, Anwendungs- und
   Worker-Prüfung und automatischem Rückfall;
4. legt die gesamte Ausgabe als **Prüfprotokoll** ab (`<STATE_DIR>/protokolle/<zeit>-<tag>.log`, dazu die
   Zeile in `deploy-log.tsv` und der Status in `<STATE_DIR>/status`).

Damit zeigt Staging einen neuen Stand spätestens rund 30 Minuten nach grüner CI (fünf Minuten bis zur
nächsten Abfrage plus Deploy). Ein Tag, dessen `apply` gescheitert ist, versucht das Skript nicht noch
einmal; eine gescheiterte Vorbereitung (`plan`, etwa ein nicht abrufbares Image) höchstens dreimal. Der
nächste neuere Stand wird wieder versucht. Ein Commit, das an der Merge-Queue vorbei auf `dev` kommt,
hat keine geprüfte CI und wird deshalb erst nach dem nächsten Volllauf oder mit dem nächsten Commit
ausgerollt.

**Schutz vor Verwechslung:** Das Skript arbeitet nur in einem Verzeichnis, dessen `.env` die Zeile
`MANDARI_UMGEBUNG=staging` enthält, und bricht sonst ab, bevor es etwas verändert. Eine Produktion trägt
diese Zeile nie.

**Einrichtung** (als root auf dem Staging-Server; Voraussetzungen `curl` und `jq`):

1. Staging-Installation wie gewohnt in einem eigenen Verzeichnis, mit eigener Datenbank und eigener `.env`.
   In deren `.env` die Zeile `MANDARI_UMGEBUNG=staging` ergänzen.
2. Die Umgebung für `deploy.sh` (Dienstnamen, Compose-Dateien, `BACKUP_DIR`, `NOTIFY_EMAIL`, `VERIFY_*`)
   in `<staging>/deploy.env` ablegen, wie oben unter [Mit Skript](#mit-skript-gesundheitsprüfung-und-automatischer-rückfall).
3. `deploy.sh`, `verify_deploy.py` und `staging_update.sh` aus `deploy/scripts/` gemeinsam in ein
   Verzeichnis kopieren, z. B. `<staging>/deploy/`.
4. `deploy/systemd/staging-update.env.example` als `/etc/mandari/staging-update.env` (Rechte 600)
   ablegen und `MANDARI_DIR`, `UPDATE_SKRIPT` und `DEPLOY_ENV` eintragen.
5. Probelauf ohne Änderung: `sudo sh -c 'set -a; . /etc/mandari/staging-update.env; set +a; sh "$UPDATE_SKRIPT" pruefen'`
   zeigt, welchen Stand ein Lauf ausrollen würde.
6. `deploy/systemd/mandari-staging-update.service` und `.timer` nach `/etc/systemd/system/` kopieren,
   dann `systemctl daemon-reload && systemctl enable --now mandari-staging-update.timer`.

**Im Betrieb:**

```bash
systemctl list-timers mandari-staging-update.timer      # nächster Lauf
journalctl -u mandari-staging-update.service -n 50      # letzte Läufe
systemctl start mandari-staging-update.service          # sofort prüfen und ggf. ausrollen
touch <STATE_DIR>/pause                                 # pausieren (z. B. für einen Test auf festem Stand)
rm <STATE_DIR>/pause                                    # fortsetzen
```

`<STATE_DIR>` ist `<staging>/staging-update`, wenn nicht anders gesetzt. Dort liegen auch das Log
(`staging-update.log`), die Liste gescheiterter Tags (`fehlgeschlagen`; eine Zeile entfernen erlaubt einen
neuen Versuch) und die Sperre gegen Doppelläufe. Ohne Token stellt ein Lauf drei Anfragen an die
GitHub-API (bei neuem Stand vier); das Limit von 60 Anfragen je Stunde reicht damit aus. Für mehr Spielraum
kann `GITHUB_TOKEN` ein Token ohne jede Berechtigung enthalten.

---

## 📋 Deployment Checkliste

### Vor der Installation

- [ ] Linux-Server mit mindestens 8 GB Arbeitsspeicher, 16 GB für mittlere Kommunen (siehe
  [README](README.md#installation) und [docs/LASTTESTS.md](docs/LASTTESTS.md)); die Speichergrenzen aller Dienste
  in `docker-compose.yml` ergeben zusammen rund 10,8 GB
- [ ] Domain, deren DNS auf den Server zeigt

### Nach der Installation

- [ ] `https://<domain>/health/ready/` meldet `"status": "ok"`
- [ ] `manage.py doctor` meldet keinen Fehler (Abschnitt „Konfiguration prüfen“)
- [ ] Tägliche Sicherung eingetragen (`crontab -l`), Probelauf mit `./backup.sh --verify`
- [ ] Passphrase für die Konfiguration in der Sicherung (`.backup-passphrase`, legt `install.sh` an) außerhalb
  des Servers verwahrt (Abschnitt „Sicherung“)
- [ ] Erster Login als Administrator mit Zwei-Faktor-Anmeldung (Pflicht, [docs/ACCOUNT_SECURITY.md](docs/ACCOUNT_SECURITY.md))
- [ ] Worker läuft (`docker compose ps worker` „healthy“), `python manage.py events_scheduler --list`
  zeigt die Zeitpläne (Abschnitt „Geplante Aufgaben“); in der Crontab nur Aufgaben des Betriebssystems
- [ ] Testmail aus den Systemeinstellungen: Message-ID endet auf die eigene Domain, nicht auf eine
  Container-ID (Abschnitt „Mailversand: Message-ID und EHLO“)
- [ ] Geheimnisse verschlüsselt ablegen: `sudo deploy/geheimnisse/geheimnisse.sh einrichten` (Abschnitt „Geheimnisse
  verschlüsselt ablegen“)
- [ ] Firewall des Servers: eingehend nur SSH, 80 und 443, ausgehend mit `sudo deploy/scripts/firewall.sh einrichten`
  (Abschnitt „Firewall des Servers“)
- [ ] Mailserver eingerichtet (Systemeinstellungen im Admin oder `EMAIL_*`), `doctor --nur smtp` meldet „Anmeldung
  angenommen“; ohne Mailserver gehen keine Einladungen und Passwort-Links hinaus
- [ ] Absender: Systemeinstellungen oder `DEFAULT_FROM_EMAIL` mit einer Adresse der eigenen Domain (SPF, DKIM)
- [ ] Objektspeicher nur, wenn gewollt: mit `OBJ_ENABLED=true` alle vier Zugangswerte, `doctor --nur objektspeicher`
- [ ] KI nur, wenn gewollt: Host in `KI_ERLAUBTE_HOSTS`, Anbieter, Modell und Schlüssel in den KI-Einstellungen,
  `doctor --nur ki` meldet die Modelle als angeboten ([docs/KI.md](docs/KI.md))

### Konfiguration prüfen: `manage.py doctor`

Der Befehl prüft, ob die Einstellungen im Prozess angekommen und die Dienste erreichbar sind. Er ändert nichts
(nur lesende Zugriffe, keine Testmail, kein Objekt im Objektspeicher) und gibt keine Passwörter, Schlüssel oder
Tokens aus.

```bash
docker compose exec mandari python manage.py doctor
# mit Abgleich der .env gegen den laufenden Prozess (die Datei liegt nicht im Container)
docker compose exec -T mandari python manage.py doctor --env-datei - < .env
# für Skripte; einzelne Prüfungen mit eigener Zeitgrenze je Prüfung (Standard 10 Sekunden)
docker compose exec mandari python manage.py doctor --json
docker compose exec mandari python manage.py doctor --nur smtp --nur objektspeicher --zeitgrenze 20
```

Jede Prüfung meldet `OK`, `WARNUNG`, `FEHLER` oder `ÜBERSPRUNGEN` (nicht eingestellt, kein Fehler), bei Bedarf mit
einem Hinweis zur Behebung. Der Exit-Code ist 1, sobald eine Prüfung einen Fehler meldet, sonst 0. Keine Prüfung
wartet länger als die Zeitgrenze. In den Diensten `worker`, `worker-heavy` und `worker-live` läuft der Befehl
ebenso und zeigt, was dort ankommt.

| Prüfung | Was sie feststellt |
|---------|--------------------|
| `umgebung` | `SECRET_KEY`, `ENCRYPTION_MASTER_KEY`, `DATABASE_URL`, `REDIS_URL` und `SITE_URL` sind gesetzt, keine trägt noch den Platzhalter aus `.env.example`, der Hauptschlüssel ist ein gültiger Schlüssel |
| `umgebung-datei` | nur mit `--env-datei`: Jede Zuweisung der `.env` ist im Prozess angekommen und hat dort denselben Wert. Abweichen dürfen nur Werte, die `docker-compose.yml` selbst setzt. Ein anderer Wert heißt meist: Die Dienste wurden nach der Änderung nicht neu erstellt (`docker compose up -d`, ein `restart` liest die Datei nicht neu). Gemeldet werden nur Namen |
| `csp` | die strenge Content-Security-Policy der Anwendung wird erzwungen (Vorgabe); mit `CSP_ERZWINGEN=false` eine Warnung |
| `aktualisierung` | mit `AUTO_UPDATE=patch` oder `alle`: Die Installation läuft mit der jüngsten Version; sonst eine Warnung mit der Version, die nachts kommt oder auf Freigabe wartet. Ohne automatische Updates übersprungen, ohne Anfrage nach außen |
| `nutzungsbedingungen` | geltende Fassung der Nutzungsbedingungen für Konten und die Adresse ihres Textes; ohne `NUTZUNGSBEDINGUNGEN_FASSUNG` übersprungen ([docs/ACCOUNT_SECURITY.md](docs/ACCOUNT_SECURITY.md)) |
| `datenbank` | Datenbank erreichbar |
| `tresor` | Schlüsseltresor für Personenschlüssel (Issue #1696): eigener Tresor eingerichtet und erreichbar, Vorrat gesicherter Schlüssel; ohne eigenen Tresor Warnung, mit `TRESOR_PFLICHT=an` Fehler |
| `cache` | Redis erreichbar (Leseprobe); ohne Redis übersprungen |
| `smtp` | Mailserver der Plattform (Systemeinstellungen, sonst `EMAIL_*`): Verbindung, Verschlüsselung und Anmeldung, ohne eine Mail zu senden; ohne Mailserver übersprungen |
| `objektspeicher` | mit `OBJ_ENABLED=true`: alle vier Zugangswerte gesetzt (sonst bleibt der Objektspeicher stillschweigend aus) und der Bucket antwortet auf `HeadBucket` |
| `suchindex` | Elasticsearch antwortet (`/_cluster/health`): grün und gelb (ein Knoten) sind ok, rot ein Fehler; ohne `ELASTICSEARCH_URL` übersprungen, mit `HEALTH_READY_OPTIONAL=elasticsearch` nur eine Warnung |
| `ingestor` | Lebenszeichen des Ingestor-Daemons in Redis; ohne aktive Quelle übersprungen (es gibt nichts abzurufen), mit aktiven Quellen ohne Lebenszeichen ein Fehler |
| `aufgaben` | das Backend der Aufträge lädt (`TASKS_BACKEND`), mit `journal` ist dessen Tabelle lesbar; `MAIL_QUEUE` ohne `journal` wirkt nicht |
| `worker` | laufende Worker bedienen alle Rollen und Warteschlangen, die die Installation braucht (wie `/health/ready/`) |
| `schalter` | keine Widersprüche zwischen den Schaltern der Datendrehscheibe: Abonnements ohne Ereignisse der Erzeuger (`SEARCH_INDEX_SUBSCRIPTION`, `GEOREF_SUBSCRIPTION`, `SUMMARY_SUBSCRIPTION` ohne `INGESTOR_EVENTS_ENABLED`), Änderungsfeed (`OPARL_CHANGES_ENABLED`) ganz ohne Ereignisse, `EVENTS_WORKER_REQUIRED=false` trotz Bedarf. Dieselbe Prüfung läuft in `manage.py check --deploy` (Warnung `mandari.W964`) |
| `ki` | KI-Anbieter der KI-Einstellungen: Host freigegeben, Schlüssel lesbar, Modellliste (`GET …/models`, ohne Kosten) nimmt den Schlüssel an und enthält die eingetragenen Modelle; mit Claude für die Zusammenfassungen auch deren Models API. Ohne Anbieter übersprungen. Einen Testaufruf je Modell macht `manage.py ki_anbieter pruefen` |
| `texterkennung` | `tesseract` und `pdftoppm` im Container, Sprachpaket `deu` installiert; fehlt etwas, ist das mit `TEXT_EXTRACTION_RUNNER=worker` ein Fehler, sonst eine Warnung |
| `texterkennung-extern` | Mistral-kompatible Texterkennung: mit `MISTRAL_API_KEY` auch `MISTRAL_BASE_URL` gesetzt und deren Host in `KI_ERLAUBTE_HOSTS`, Modellliste nimmt den Schlüssel an; ohne Schlüssel übersprungen |
| `geodienste` | nur mit Bürgerportal: Photon (mit `GEOREF_ENABLED`), Nominatim und die Kartenkacheln von OpenStreetMap antworten, abgefragt mit der Kennung von mandari und im Takt je Host; ein Ausfall ist eine Warnung |

Dieselben Prüfungen zeigt der Admin unter **System › Integrationen** (nur für Superuser) auf Knopfdruck, mit
Verweisen auf die Dokumentation und die Testknöpfe (Testmail in den Systemeinstellungen, Verbindungsprüfung in den
KI-Einstellungen); der Abgleich mit der `.env` fehlt dort, weil die Datei nicht im Container liegt. `install.sh` und
`update.sh` rufen den Befehl am Ende mit `--env-datei` auf und zeigen das Ergebnis; ein Fehler bricht weder die
Installation noch das Update ab.

---

## 🔄 Typische Workflows

### Rollback

```bash
./update.sh --rollback                        # vorherige Version
sh deploy/scripts/deploy.sh rollback v0.11.0  # bestimmte Version
./backup.sh --restore <Sicherungsdatei>       # Daten aus einer Sicherung zurückspielen
```

**Rückfall gesperrt** (`manage.py rueckfall_pruefen`): Manche Daten liest ein älteres Image falsch. Direkt vor jedem
Rückfall halten `deploy.sh` (automatisch nach einer gescheiterten Prüfung und bei `rollback <tag>`) und `update.sh`
(automatisch und bei `--rollback`) die Anwendung an, damit währenddessen nichts Neues entsteht, und fragen das laufende
Image, welche Migrationen ein Image kennen muss, um die vorhandenen Daten richtig zu lesen (Ausgabe
`BRAUCHT <app> <migration>`, Exit 3), und das Ziel-Image mit `showmigrations`, ob es sie kennt. Lässt sich das laufende
Image nicht fragen (es startet etwa nicht), fällt das Skript nur zurück, wenn das Ziel jede eingespielte Migration
seiner Apps kennt. Sonst fällt es **nicht** zurück: Die Anwendung startet wieder mit dem laufenden Stand (auch einem
ungeprüften neuen), `deploy.sh` schreibt `rollback-gesperrt` ins Protokoll und meldet es an `NOTIFY_EMAIL`, beide
enden mit Exit 1. Nicht geprüft wird ein „Update“ auf eine ältere Version (`deploy.sh apply <älterer tag>`,
`./update.sh --tag <ältere Version>`): Zurück immer mit `rollback` bzw. `--rollback`. Ist ein Rückfall gesperrt:

1. Den laufenden Stand prüfen (`sh deploy/scripts/deploy.sh verify`, Logs). Lässt sich der Fehler beheben, etwa mit
   einem korrigierten Image, ist das der bessere Weg.
2. Muss es doch das ältere Image sein: die gemeldeten Daten mit dem **laufenden** Image bereinigen (siehe die
   Abschnitte unten je Migration), `docker compose run --rm --no-deps mandari python manage.py rueckfall_pruefen` muss
   danach mit Exit 0 enden, dann `sh deploy/scripts/deploy.sh rollback <tag>` bzw. `./update.sh --rollback`.
3. Nur bewusst und mit dem Wissen, dass das ältere Image die Daten falsch liest:
   `RUECKFALL_TROTZDEM=1 sh deploy/scripts/deploy.sh rollback <tag>` bzw. `RUECKFALL_TROTZDEM=1 ./update.sh --rollback`.
   `deploy.sh` protokolliert das als `rollback-manuell-trotz-sperre`.

Neue Sperren meldet eine App in `<app>/rueckfall.py` an (`apps.common.rueckfall.sperre`: Migration, Beschreibung ohne
Personendaten, Zählung).

Zurück auf ein Image vor `insight_core.0086` (Neuerkennung kaputter Texte, Stadtteilflächen, Issue #940): Das ältere
Image kennt die Tabellen nicht, ihre Fremdschlüssel ließen das harte Löschen von Dateien und Kommunen scheitern. Beide
lassen sich neu erzeugen (`texte_pruefen`, `import_stadtteile`); **vorher** mit dem laufenden Image leeren:
`docker compose run --rm --no-deps mandari python manage.py shell -c "from insight_core.models import
TextNeuerkennung, Stadtteilflaeche; TextNeuerkennung.objects.all().delete(); Stadtteilflaeche.objects.all().delete()"`.
Ohne das Protokoll fordert ein späteres `texte_pruefen` dieselben Inhalte höchstens noch einmal an.

Zurück auf ein Image vor der Dokumentkette (Migration `insight_core.0059`, Issue #919): **vorher** mit dem
laufenden Image `docker exec mandari python manage.py dokumentkette zuruecksetzen` ausführen (idempotent, nur
Zustandsspalten). Ein älteres Image kennt die Zustände `retry`, `fetching` und `refused` nicht; danach stehen sie
wieder als `none` bzw. `error` da (`docs/FILE_CACHE.md`, „Zustände des Abrufs“). Verdrängte Dokumente (`evicted`,
Obergrenze #961, Migration `insight_core.0056`) bleiben verdrängt; ein Image mit `0056`, aber ohne `0059` kennt den
Zustand.

Zurück auf ein Image vor `common.0007`, etwa `v0.11.0` (Issue #604): **vorher** mit dem laufenden Image
`docker exec mandari python manage.py migrate common 0014` ausführen. Das legt die mit `common.0015` gelöschten Spalten
`site_name` und `site_description` mit ihren Standardwerten wieder an; ohne sie scheitert in diesen Images jeder Zugriff
auf die Systemeinstellungen. Der automatische Rückfall von `update.sh` macht das nicht von selbst. Images ab `common.0007`
brauchen die Spalten nicht. Derselbe Befehl nimmt auch `work.0134` und `accounts.0020` zurück und legt damit die Spalte
„Zielsitzung“ der Dokumente und zwei leere Tabellen der Konten wieder an, die diese alten Images ebenfalls erwarten
(Issue #481). Danach nichts weiter migrieren: `migrate work …` liefe wieder vorwärts und löschte die Spalten erneut.

Zurück auf ein Image ohne persönliche Freigaben und Koalitionen (Migration `work.0120`, Issue #582): Ältere Images
kennen die Spalte `OrganizationShare.person` nicht und behandeln eine persönliche Freigabe als Freigabe an die ganze
Organisation: Alle Mitglieder dort mit „Anträge anzeigen“ läsen mit. Solange es persönliche Freigaben gibt, sperren die
Skripte deshalb jeden Rückfall auf ein solches Image (siehe oben); auf ein Image ab `work.0120` bleibt der Rückfall
frei. Freigaben an Koalitionen bleiben in älteren Images wirkungslos und sperren nichts. Ist ein Rückfall unvermeidbar,
mit dem laufenden Image die persönlichen Freigaben beenden (`docker exec mandari python manage.py shell -c "from
apps.work.motions.models import OrganizationShare; OrganizationShare.objects.filter(person__isnull=False).delete()"`)
und die Betroffenen informieren. Eine Rückmigration (`migrate work 0119`) hilft nicht: Sie entfernt nur die Spalte, die
Zeilen blieben als Freigaben an die ganze Organisation stehen. Aus demselben Grund laufen alte und neue Images bei
diesem Update nicht nebeneinander: Docker Compose tauscht die Anwendung in einem Schritt; in Kubernetes
(`RollingUpdate`) erst nach abgeschlossenem Rollout persönlich teilen. Ein Rückfall in Kubernetes (`helm rollback`)
prüft nichts davon: vorher `rueckfall_pruefen` im laufenden Pod.

Zurück auf ein Image vor dem Rückbau der Protokollierung (Migration `common.0016`): Sie hat die Tabellen des früheren
Moduls `minutes` gelöscht und seine Einträge in `django_migrations` gestrichen. **Nach** dem Rückfall mit dem
älteren Image `docker exec mandari python manage.py migrate minutes` ausführen; das legt die Tabellen leer wieder an.
Ohne sie startet der Dienst `minutes-orchestrator` dieser Images nicht, und die Seiten des Moduls im Admin scheitern.

### Datenbank-Migration

Migrationen laufen beim Update, nicht im Entrypoint: verträgliche vor dem Umschalten
(`safemigrate`), `update.sh` spielt die übrigen danach ein. Ingestor und die drei Worker stehen dabei, damit
kein Durchlauf und kein Auftrag gegen ein Schema läuft, das sich gerade ändert; die Worker starten danach vor dem
Ingestor. Von Hand ebenso (Containername folgt
`COMPOSE_PROJECT_NAME`, Vorgabe `mandari`):

```bash
docker compose stop ingestor worker worker-heavy worker-live
docker exec mandari python manage.py migrate
docker compose up -d worker worker-heavy worker-live
docker compose up -d ingestor
```

**Rückbau der Protokollierung (`common.0016`):** Der Dienst `minutes-orchestrator` entfällt. `update.sh` entfernt
den Container vor den Post-Deploy-Migrationen (`docker rm -f <COMPOSE_PROJECT_NAME>-minutes-orchestrator`; fehlt er,
ist das kein Fehler). Von Hand vor dem Update stoppen und entfernen (`docker compose stop minutes-orchestrator`,
`docker compose rm -f minutes-orchestrator`; ohne den Dienst in der Compose-Datei `docker rm -f
mandari-minutes-orchestrator`, Name nach `COMPOSE_PROJECT_NAME`) und ihn aus einer eigenen Compose-Datei und aus
`WORKER_SERVICES` streichen. Liefe er weiter, bräche er nach dem Update ab, weil `common.0016` nach dem Umschalten
seine Tabellen löscht (`Safe.after_deploy`). `update.sh` spielt sie mit den übrigen Migrationen ein,
`deploy/scripts/deploy.sh` nach bestandener Prüfung ebenso. Wer mit `deploy.sh` bis 0.14.2 auf 0.14 umgestellt
hat, holt sie einmal nach (`docker exec mandari python manage.py migrate`): Das Skript spielte sie damals nicht
ein, und `common.0017` (KI-Credits und Modellstufen), die von `common.0016` abhängt, fehlte mit ihnen; jeder
Zugriff auf die KI-Einstellungen endete dann mit Fehler 500.

### Sicherung

`./backup.sh` schreibt ein Archiv nach `./backups/` (die letzten sieben bleiben); `install.sh`
richtet dafür einen täglichen Cron-Lauf ein (`./backup.sh --quiet`). `./backup.sh --help` zeigt
alle Optionen. Verschlüsselte Sicherung an zwei Standorten mit restic: [docs/BACKUP.md](docs/BACKUP.md).

| Inhalt | Im Archiv | Abschalten |
|---|---|---|
| Datenbanken mandari und Website | `postgres.sql`, `postgres_website.sql` (`pg_dump`) | – |
| Uploads (`/app/media`, Volume `mandari_media`) | `media.tar` | `--no-media` bzw. `BACKUP_NO_MEDIA=true` |
| Dokument-Cache (`/app/files`, Volume `mandari_files`) | `files.tar` | `--no-files` bzw. `BACKUP_NO_FILES=true` |
| Konfiguration (`.env`) | `config.env.enc`, nur verschlüsselt | ohne Passphrase ausgelassen |
| Suchindex, Redis, TLS-Zertifikate | nicht enthalten | Index wird bei der Wiederherstellung neu aufgebaut, Caddy holt neue Zertifikate |
| Vektoren der Suche (Tabelle `suche_abschnitt`, nur die Daten) | nicht enthalten | abgeleitet; nach der Wiederherstellung `vektorindex aufbauen` und `einbetten` („Vektorsuche“) |

Die Datei-Volumes liest ein kurzlebiger Container des Anwendungsdienstes (`docker compose run`),
also mit denselben Volumes bzw. Bind-Mounts wie im Betrieb. Der Dokument-Cache kann je Kommune
mehrere Gigabyte groß werden und lässt sich aus den Ratsinformationssystemen neu laden; bei sehr
großen Ablagen `BACKUP_NO_FILES=true` in die `.env` schreiben (gilt dann auch für Cron und
`update.sh`). Während der Sicherung braucht das Zielverzeichnis Platz für die unkomprimierten
Bestandteile und das Archiv.

Ein unvollständiger Lauf (Uploads nicht lesbar, Passphrase-Datei fehlt …) schreibt das Archiv
trotzdem, endet aber mit Exit-Code 1 und räumt dann keine alten Archive auf.

#### Konfiguration nur verschlüsselt

Die `.env` enthält alle Schlüssel, darunter den `ENCRYPTION_MASTER_KEY`, ohne den verschlüsselte
Inhalte unlesbar sind. `backup.sh` legt sie deshalb nur verschlüsselt ins Archiv
(`openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -md sha256`) und prüft das Ergebnis durch
Zurück-Entschlüsseln. Die Passphrase kommt aus `BACKUP_PASSPHRASE` (nur Umgebung) oder aus der
ersten Zeile der Datei `BACKUP_PASSPHRASE_FILE` (Umgebung oder `.env`, Vorgabe
`./.backup-passphrase`). Ohne Passphrase fehlt die Konfiguration im Archiv, und jeder Lauf warnt.

`install.sh` legt `./.backup-passphrase` bei der Installation an (eine vorhandene Datei bleibt). Für ältere
Installationen von Hand, damit auch der Cron-Lauf und `update.sh` die Passphrase finden:

```bash
(umask 077; openssl rand -base64 32 > .backup-passphrase)
./backup.sh --verify
```

Die Passphrase **zusätzlich außerhalb des Servers** verwahren (Passwort-Manager): Für eine
Wiederherstellung auf einem neuen Server wird sie gebraucht, und auf dem Server liegt sie neben der
`.env`. Ein Archiv, das den Server verlässt (z. B. über `S3_BACKUP_BUCKET`), enthält so keine
Geheimnisse im Klartext. Datenbank und Uploads darin sind weiterhin personenbezogene Daten; das
Archiv wird nur für den Eigentümer lesbar angelegt. Archive früherer Versionen enthalten die `.env`
im Klartext und gehören entsprechend geschützt oder gelöscht.

Von Hand entschlüsseln (fragt nach der Passphrase):

```bash
tar -xzf mandari_backup_<zeit>.tar.gz mandari_backup_<zeit>/config.env.enc
openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 \
  -in mandari_backup_<zeit>/config.env.enc -out env.aus-sicherung
```

#### Wiederherstellen

```bash
./backup.sh --restore backups/mandari_backup_<zeit>.tar.gz
# Passphrase aus ./.backup-passphrase oder z. B. BACKUP_PASSPHRASE_FILE=/pfad/zur/datei
```

Das Skript liest zuerst das ganze Archiv (Prüfsumme) und entschlüsselt die Konfiguration; scheitert
eins davon, bricht es ab, ohne etwas zu verändern. Nach Übersicht und Rückfrage:

1. Dienste stoppen und die Konfiguration aus der Sicherung einsetzen. Eine abweichende bisherige
   `.env` bleibt als `.env.vor-wiederherstellung-<zeit>` liegen; das Passwort der Datenbankrolle wird
   an die wiederhergestellte `.env` angeglichen.
2. Nur PostgreSQL starten, jede Datenbank in eine Zwischen-Datenbank einspielen und erst danach
   gegen die bestehende tauschen. Schlägt das Einspielen fehl, bleibt die bisherige Datenbank
   unverändert. Danach die Folgenummer der Ereignistechnik anheben (`events_after_restore --apply`),
   bevor der Worker startet; scheitert das, bleibt der Worker angehalten (`docs/BACKUP.md`, Abschnitt
   „Journal und Aufträge“).
3. Uploads und Dokument-Cache zurückspielen (gleichnamige Dateien werden überschrieben, später
   hinzugekommene bleiben liegen).
4. Alle Dienste starten, `migrate` ausführen und den Suchindex neu aufbauen
   (`setup_elasticsearch`, `reindex_elasticsearch --clear`).

**Neuer Server:** Docker installieren, Repository klonen, Archiv und Passphrase bereitstellen und direkt
`./backup.sh --restore …` aufrufen, ohne vorher `install.sh` auszuführen – die Konfiguration kommt
aus der Sicherung. Danach die tägliche Sicherung wieder eintragen:

```cron
0 2 * * * cd /opt/mandari && ./backup.sh --quiet >> /opt/mandari/logs/backup.log 2>&1
```

Enthält die Sicherung keine Konfiguration, vorher die `.env` der alten Installation (mit demselben
`ENCRYPTION_MASTER_KEY`) ins Verzeichnis legen. Eine Wiederherstellung regelmäßig in einer
Testumgebung durchspielen – erst sie zeigt, dass die Sicherung taugt.

---

## 🐘 PostgreSQL: Grundeinstellungen

PostgreSQL liefert Werte aus, die zu einem kleinen Rechner mit drehender
Festplatte passen. Für mandari trifft beides nicht zu: `shared_buffers=128MB`
gegen einen Datenbestand von mehreren Gigabyte bedeutet, dass eine einzige
größere Abfrage den gesamten Cache verdrängt. `random_page_cost=4` beschreibt
eine Festplatte und führt dazu, dass der Planer Indizes meidet und stattdessen
ganze Tabellen liest.

Die mitgelieferte `docker-compose.yml` setzt deshalb eigene Werte. **Jeder ist
per Umgebungsvariable übersteuerbar**, und eine Änderung wirkt erst nach einem
Neustart des Datenbankdienstes.

### Woher die Werte kommen

Alles leitet sich vom Arbeitsspeicher des **Datenbankdienstes** ab
(`POSTGRES_MEM_LIMIT`, Vorgabe `1g`) — nicht vom Arbeitsspeicher des Servers.

| Einstellung | Faustregel | Vorgabe bei 1 GB |
|---|---|---|
| `POSTGRES_SHARED_BUFFERS` | **ein Viertel** des Dienst-Speichers | `256MB` |
| `POSTGRES_EFFECTIVE_CACHE_SIZE` | **drei Viertel** — eine Schätzung, keine Belegung: was der Planer an Cache erwarten darf | `768MB` |
| `POSTGRES_WORK_MEM` | je Sortier- oder Gruppiervorgang, **nicht je Verbindung** | `8MB` |
| `POSTGRES_MAINTENANCE_WORK_MEM` | für `VACUUM` und Indexaufbau, etwa ein Achtel | `128MB` |
| `POSTGRES_RANDOM_PAGE_COST` | `1.1` für SSD/NVMe, `4` nur für drehende Platten | `1.1` |
| `POSTGRES_EFFECTIVE_IO_CONCURRENCY` | `200` für SSD/NVMe, `2` für drehende Platten | `200` |
| `POSTGRES_MAX_CONNECTIONS` | muss zur Summe aller Dienste passen | `100` |
| `POSTGRES_MAX_WAL_SIZE` | mehr bedeutet seltenere Checkpoints | `2GB` |
| `POSTGRES_TEMP_FILE_LIMIT` | Obergrenze für temporäre Dateien **je Sitzung**; deutlich unter dem freien Plattenplatz | `5GB` |
| `POSTGRES_SHARED_PRELOAD_LIBRARIES` | beim Start geladene Bibliotheken; ersetzt `postgresql.conf` und `ALTER SYSTEM`, leer = keine (siehe „Teuerste Abfragen“) | `pg_stat_statements` |

**Die Falle bei `work_mem`:** Der Wert gilt je Sortiervorgang, und eine einzelne
Abfrage kann mehrere davon haben. Im Extremfall belegt die Datenbank
`max_connections × work_mem` zusätzlich zu `shared_buffers`. Bei 100 Verbindungen
und 8 MB sind das rechnerisch 800 MB — deshalb sind `mem_limit`,
`max_connections` und `work_mem` nur gemeinsam zu ändern.

**Warum `temp_file_limit`:** Sortier- und Gruppiervorgänge, die nicht in `work_mem`
passen, schreibt PostgreSQL in temporäre Dateien. Ohne Grenze kann eine einzige
entgleiste Abfrage die Platte füllen, etwa ein Zähl-Join mit Kreuzprodukt. Mit Grenze bricht nur diese Abfrage ab. Der
Wert lässt sich ohne Neustart setzen: `ALTER SYSTEM SET temp_file_limit = '5GB';
SELECT pg_reload_conf();`

Größenempfehlungen je Größenklasse (klein, mittel, groß) mit Mengengerüst,
Verbindungsbudget und den Ergebnissen der Lasttests: [docs/LASTTESTS.md](docs/LASTTESTS.md).
Kurzfassung (Rechenweg und Annahmen dort, Abschnitt 6):

| Klasse | Gleichzeitige Nutzer | vCPU | RAM | Anwendungsprozesse | PostgreSQL `mem_limit` |
|---|---:|---:|---:|---:|---:|
| klein (rund 20.000 Einwohner) | 20 | 2 | 8 GB | 1 | 1 GB |
| mittel (rund 100.000 Einwohner) | 100 | 4 | 16 GB | 2 | 4 GB |
| groß (500.000+ Einwohner, Bezirksvertretungen) | 400 | 12 | 32 GB | 8 | 8 GB |

Die mitgelieferte `docker-compose.yml` startet einen Anwendungsprozess; er trägt
rund 15 Anfragen je Sekunde (gemessen mit dem Bestand „klein“; beim Bestand „groß“ kostet
jede Anfrage doppelt so viel Rechenzeit, ein Prozess trägt dort also etwa die Hälfte, siehe
docs/LASTTESTS.md, Abschnitt 5.3). Für „mittel“ und „groß“ stellt `APP_PROCESSES` mehrere
Prozesse ein, siehe „Mehrere Anwendungsprozesse“.

### Für größere Installationen

Beispiel für eine größere Installation (Datenbankdienst mit 4 GB, gemeinsam genutzt von
mandari und weiteren Anwendungen):

```env
POSTGRES_MEM_LIMIT=4g
POSTGRES_SHARED_BUFFERS=1GB
POSTGRES_EFFECTIVE_CACHE_SIZE=3GB
POSTGRES_WORK_MEM=8MB
POSTGRES_MAINTENANCE_WORK_MEM=256MB
POSTGRES_MAX_CONNECTIONS=200
```

### Wirkung

Gemessen am eigenen Bestand (Köln, 42.247 Vorgänge), zusammen mit den Indizes
aus #256:

| Seite | vorher | nachher |
|---|---|---|
| Insight-Portal, extern gemessen | 204 ms | **46 ms** |
| Auswahlseite, serverseitig | 193 ms | **12 ms** |
| Kommunenseite Köln | 215 ms | **20 ms** |

Listen- und Detailseiten lagen vorher wie nachher bei 10–50 ms; sie sind durch
die Umstellung nicht langsamer geworden.

### Teuerste Abfragen (pg_stat_statements)

Welche SQL-Abfragen insgesamt die meiste Zeit kosten, zeigt die Erweiterung
`pg_stat_statements` (Issue #1024). Sie fasst gleichartige Abfragen zusammen (Werte
durch `$1`, `$2` ersetzt) und zählt je Abfrage Aufrufe, Gesamt- und Durchschnittszeit
und gelesene Blöcke, über alle Datenbanken des Servers.

- **Laden:** Die mitgelieferte `docker-compose.yml` startet PostgreSQL mit
  `-c shared_preload_libraries=pg_stat_statements` (Helm-Chart: `postgres.sharedPreloadLibraries`).
  Die Einstellung wirkt **erst nach einem Neustart des Datenbankdienstes**
  (`docker compose up -d postgres` legt den Container neu an, die Anwendung ist dabei
  einige Sekunden ohne Datenbank). `update.sh` startet die Datenbank nicht neu; ein
  `docker compose up -d` ohne Dienstnamen dagegen schon. Im Helm-Chart ändert schon das
  Upgrade die Pod-Vorlage, PostgreSQL startet dabei sofort neu; wer das zu diesem Zeitpunkt
  nicht will, setzt vorher `postgres.sharedPreloadLibraries: ""`.
- **Vorrang vor der Konfiguration:** Ein Wert auf der Kommandozeile (`-c`) hat Vorrang vor
  `postgresql.conf` und `ALTER SYSTEM`. Lädt der Server dort schon Bibliotheken (etwa
  `auto_explain` oder `pg_cron`), gehören sie mit in die Variable, kommagetrennt:
  `POSTGRES_SHARED_PRELOAD_LIBRARIES=pg_stat_statements,auto_explain`. Sonst fehlen sie nach
  dem Neustart. Das gilt ebenso für `postgres.sharedPreloadLibraries` im Helm-Chart. Deshalb
  **vor dem Neustart** nachsehen, was heute geladen ist (im Cluster entsprechend mit
  `kubectl exec`):

  ```bash
  docker compose exec postgres psql -U mandari -d mandari -c "SHOW shared_preload_libraries;"
  ```

- **Abschalten:** `POSTGRES_SHARED_PRELOAD_LIBRARIES=` (leer) in der `.env`, ebenfalls mit
  Neustart. Leer heißt hier wirklich keine Bibliothek: Auch was in `postgresql.conf` oder per
  `ALTER SYSTEM` eingetragen ist, wird nicht geladen. Im Helm-Chart entfällt bei
  `postgres.sharedPreloadLibraries: ""` das Argument ganz, dort gilt dann wieder die
  Konfiguration des Servers.
- **Anlegen:** Die Erweiterung legt `migrate` an (Migration `common.0012`), in der
  Datenbank von mandari. Fehlen der Datenbankrolle die Rechte (die Erweiterung braucht
  einen Superuser bzw. die Admin-Rolle eines verwalteten Dienstes) oder die Erweiterung
  selbst, steht eine Warnung im Protokoll, und die Migration läuft trotzdem durch. Dann
  von Hand: `CREATE EXTENSION IF NOT EXISTS pg_stat_statements;`
- **Verwaltete Datenbanken** (RDS, Azure, Google Cloud SQL usw.): `pg_stat_statements` in
  den Parametern des Dienstes einschalten (meist schon vorgeladen) und die Erweiterung mit
  der Admin-Rolle anlegen.
- **Sicherung ohne Superuser einspielen:** Ist die Erweiterung angelegt, enthält jeder
  `pg_dump` der Datenbank `CREATE EXTENSION IF NOT EXISTS pg_stat_statements` und
  `COMMENT ON EXTENSION pg_stat_statements`. Die Erweiterung ist nicht „trusted“: Spielt eine
  Rolle ohne Superuser-Rechte den Dump ein (etwa beim Umzug auf eine verwaltete Datenbank),
  scheitern beide Befehle. `psql -v ON_ERROR_STOP=1` bricht dort ab, `pg_restore` spielt den
  Rest ein und endet trotzdem mit einem Fehler. Dann die Erweiterung bei Bedarf vorher mit der
  Admin-Rolle anlegen und beide Befehle auslassen:

  ```bash
  # SQL-Dump (backup.sh: postgres.sql)
  grep -vE '^(CREATE EXTENSION IF NOT EXISTS|COMMENT ON EXTENSION) pg_stat_statements' postgres.sql \
    | psql -v ON_ERROR_STOP=1 -h <host> -U <rolle> -d mandari
  # Custom-Format (Backup-Stack: mandari.dump): Inhaltsliste ohne die Erweiterung
  pg_restore -l mandari.dump | grep -v pg_stat_statements > ohne-pgss.list
  pg_restore -L ohne-pgss.list -h <host> -U <rolle> -d mandari mandari.dump
  ```

  Mit Superuser (mitgelieferte `docker-compose.yml`, `./backup.sh --restore`,
  Wiederherstellungstest des Backup-Stacks) ist nichts zu tun.
- **Ohne die Bibliothek** läuft mandari unverändert. Nur die Abfrage der Statistik meldet
  dann `pg_stat_statements must be loaded via "shared_preload_libraries"`.

Auswerten (die zehn Abfragen mit der meisten Gesamtzeit in der eigenen Datenbank):

```bash
docker compose exec postgres psql -U mandari -d mandari -c "
SELECT round(total_exec_time::numeric / 1000, 1) AS gesamt_s,
       calls AS aufrufe,
       round(mean_exec_time::numeric, 2) AS mittel_ms,
       round(100 * total_exec_time / sum(total_exec_time) OVER (), 1) AS anteil_prozent,
       left(regexp_replace(query, '\s+', ' ', 'g'), 120) AS abfrage
FROM pg_stat_statements
WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
ORDER BY total_exec_time DESC
LIMIT 10;"
```

- `gesamt_s` und `anteil_prozent` zeigen, wo die Datenbank ihre Zeit verbringt. Eine
  billige Abfrage, die sehr oft läuft, kann mehr kosten als eine langsame seltene.
- `mittel_ms` zeigt einzelne langsame Abfragen; für die nächste Stufe `EXPLAIN (ANALYZE,
  BUFFERS)` mit echten Werten statt `$1` ausführen.
- `ORDER BY calls DESC` findet Abfragen, die zu oft laufen (etwa eine je Listeneintrag).
- Die Werte zählen seit dem Start des Servers bzw. dem letzten Zurücksetzen. Vor einer
  Messung (etwa vor und nach einem Deploy) zurücksetzen: `SELECT pg_stat_statements_reset();`
- Den Text fremder Abfragen sieht nur, wer Superuser ist oder die Rolle
  `pg_read_all_stats` hat; andere Rollen sehen dort `<insufficient privilege>`.
- Kosten: gering, ein Eintrag je Abfrageform im gemeinsamen Speicher (höchstens 5.000,
  `pg_stat_statements.max`; seltene fallen zuerst heraus).

Wiederholbar und ohne SQL von Hand (Issue #1113): `manage.py teure_abfragen` zeigt die Abfragen der
eigenen Datenbank als Tabelle, nur lesend, und setzt die Statistik nie zurück. Mit `--ablegen` als JSON
sichern und später mit `--vergleich` gegenüberstellen, etwa vor und nach einem Deploy, ohne zwischendurch
zurückzusetzen. Den Stand dafür unter `REPORTS_ROOT` ablegen (Vorgabe `/app/media/berichte`, im Medien-Volume):
Ein Pfad im Container selbst überlebt den Deploy nicht. Der Befehl läuft in einem eigenen Wegwerf-Container
(`run --rm`), nicht im laufenden Webcontainer, dessen Speichergrenze er sonst mit dem Webserver teilt.

```bash
docker compose run --rm --no-deps -T mandari python manage.py teure_abfragen --nach gesamt --anzahl 20
docker compose run --rm --no-deps -T mandari python manage.py teure_abfragen --nach mittel
docker compose run --rm --no-deps -T mandari python manage.py teure_abfragen --ablegen /app/media/berichte/abfragen-vorher.json
# … Deploy …
docker compose run --rm --no-deps -T mandari python manage.py teure_abfragen --vergleich /app/media/berichte/abfragen-vorher.json
```

Sortierung mit `--nach`: `gesamt` (Gesamtzeit), `mittel` (mittlere Zeit), `aufrufe` oder `gelesen`
(von der Platte gelesene Blöcke). Der Vergleich nennt je Abfrage Aufrufe und Zeit im Zeitraum und die
mittlere Zeit vorher und im Zeitraum; wurde die Statistik dazwischen zurückgesetzt, sagt er das.

## ✉️ Mailversand: Message-ID und EHLO

Jede Mail trägt eine Message-ID der Form `<…@domain>`, und beim Verbindungsaufbau meldet sich mandari
beim Mailserver mit einem Namen (EHLO). Django nähme dafür den Rechnernamen, in einem Container also die
Container-ID. Spamfilter werten eine Message-ID ohne vollständigen Domainnamen ab (rspamd
`MID_RHS_NOT_FQDN`). mandari setzt den Namen deshalb beim Start jedes Prozesses (Anwendung, Worker,
Verwaltungsbefehle) für alle Versandwege: Systemeinstellungen, `EMAIL_*`, eigenes SMTP einer Organisation.

| Einstellung | Bedeutung |
|---|---|
| `EMAIL_MESSAGE_ID_DOMAIN` | vollständiger Domainname für Message-ID und EHLO, z. B. `example.com`; leer (Standard) = Domain von `DEFAULT_FROM_EMAIL`, wenn gesetzt, sonst Host aus `SITE_URL` |
| `DEFAULT_FROM_EMAIL` | Absender, wenn die Systemeinstellungen keinen nennen; ohne Angabe `noreply@mandari.de`, der für Message-ID und EHLO nie zählt |

- `docker-compose.yml` reicht beide Werte aus der `.env` an Anwendung und Worker durch, das Helm-Chart über
  `mail.messageIdDomain` und `mail.fromEmail`. Ohne beide gilt der Host aus `SITE_URL`, mit Compose also
  `DOMAIN`.
- Weicht der Absender in den Systemeinstellungen von `DEFAULT_FROM_EMAIL` ab (ohne `DEFAULT_FROM_EMAIL`: vom
  Host aus `SITE_URL`), dessen Domain in `EMAIL_MESSAGE_ID_DOMAIN` eintragen. Gelesen wird der Wert beim Start;
  nach einer Änderung Anwendung und Worker neu starten.
- Ein ungültiger Wert (ohne Punkt, mit `@`, IP-Adresse) hält nichts an: mandari versendet mit dem Wert, der
  ohne die Einstellung gälte, und die Systemprüfung warnt bei jedem Verwaltungsbefehl (`common.W001`).
  Liefert auch der keinen vollständigen Domainnamen (etwa `SITE_URL` mit IP-Adresse), nimmt mandari eine
  IP-Adresse als Adressliteral nach RFC 5321 (`[192.0.2.10]`, `[IPv6:2001:db8::1]`), sonst `localhost`, und
  die Systemprüfung warnt ebenso (`common.W002`; nicht bei `SITE_URL` auf `localhost`). Prüfen mit
  `python manage.py check`.
- Prüfen: Testmail aus den Systemeinstellungen an ein eigenes Postfach senden und im Quelltext der Mail
  `Message-ID:` ansehen. Für die Zustellbarkeit insgesamt helfen ein Test bei mail-tester.com und Testmails
  an Gmail- und Microsoft-365-Postfächer (Kopfzeile `Authentication-Results`: SPF, DKIM und DMARC `pass`).
- DMARC: Mit `p=none` beginnen und Aggregatberichte (`rua=`) auswerten. Zeigen sie nur noch eigene,
  legitime Absender, auf `p=quarantine` und später `p=reject` umstellen.
- HTML-Mails verstecken nur den Vorschautext (Preheader) im Posteingang, und nur, wenn er Inhalt hat.

## Abrufe bei Ratsinformationssystemen

Ingestor und Anwendung rufen die Ratsinformationssysteme Ihrer Quellen von der Adresse Ihres Servers ab: mit der
Kennung `mandari-ingestor`, höchstens einer Anfrage je Sekunde und Server und nach den Regeln der robots.txt.
Takt, Änderungsfenster, Vollabgleich, Dokumentabrufe, Schonung bei Fehlern, die Einstellungen je Quelle
(`sync_config`) und die Umgebungsvariablen dazu stehen in [`docs/ABRUFREGELN.md`](docs/ABRUFREGELN.md).

- Setzen Sie `INGESTOR_USER_AGENT` auf eine Kennung mit Ihrer eigenen Kontaktadresse; ohne Angabe nennt der
  User-Agent unsere Infoseite und `support@mandari.de` ([Für Selbstbetreiber](docs/ABRUFREGELN.md#für-selbstbetreiber)).
  Die Variable gehört in den Abschnitt `environment` des Dienstes `ingestor` (Helm: `ingestor.extraEnv`); ein
  Eintrag nur in der `.env` wirkt nicht. Die Anwendung gleicht seit Issue #554 selbst nicht mehr ab; die
  Sync-Aktionen im Admin gehen nur an den Ingestor.
- Jede Quelle hat ihren eigenen Takt: werktags 07–19 Uhr im Grundtakt `INGESTOR_INTERVAL`, sonst stündlich, am
  Wochenende alle 2 Stunden, an Sitzungstagen und am Vortag alle 5 Minuten, nach Läufen ohne Änderung seltener.
  Vollabgleiche laufen je Quelle in ihrem Zeitfenster, sonst ab `INGESTOR_FULL_SYNC_HOUR` (5 Stunden lang).
  Höchstens `INGESTOR_SYNC_POOL_SIZE` Quellen (Standard 4) laufen gleichzeitig; Einzelheiten in
  [`docs/ABRUFREGELN.md`](docs/ABRUFREGELN.md#rhythmus).
- `docker-compose.yml` reicht dem Dienst `ingestor` nur die dort genannten Variablen durch (Abruf-Rhythmus über
  `INGESTOR_INTERVAL`, `INGESTOR_FULL_SYNC_HOUR`, `INGESTOR_CONCURRENT`, `INGESTOR_SYNC_POOL_SIZE`, Speichergrenze
  `INGESTOR_MEM_LIMIT`); weitere, etwa `INGESTOR_REQUEST_INTERVAL`, ergänzen Sie in seinem Abschnitt
  `environment`, im Helm-Chart über `ingestor.extraEnv`.

## Installationsprofile: Module abschalten

Issue #1594, [ADR Installationsprofile](docs/adr/20261128-installationsprofile.md). Jede Installation enthält
Session, Work und das Bürgerportal. Wer nur einen Teil braucht, schaltet die übrigen in der `.env` ab (Helm:
`module.session`, `module.work`, `module.portal`):

```bash
# nur Session (Sitzungsdienst der Verwaltung)
MODUL_WORK=aus
MODUL_PORTAL=aus
```

Erlaubt sind `an` und `aus` (auch `true`/`false`), Standard ist `an`; ein anderer Wert verhindert den Start.
Ein abgeschaltetes Modul hat

- keine Adressen: `/session/`, `/ladung/` und `/api/v1/session/` bei Session; `/work/`, `/nachweis/`,
  `/kalender/feed/` und `/api/public/v1/` bei Work; `/insight/`, `/public/`, die Sitemaps und den MCP-Server beim
  Bürgerportal antworten mit 404, ebenso seine WebSocket-Routen;
- keine Menüeinträge, auch nicht in der Seitenleiste des Admins, und keine Verweise aus anderen Modulen;
- keine Zeitpläne und keine Abonnements im Worker, keine Bereiche im Einstieg der Schnittstelle (`/api/`) und
  keine Befehle.

Seine Tabellen und Migrationen bleiben: `migrate` legt sie weiter an, Fremdschlüssel anderer Module zeigen auf sie.
Der Admin zeigt seine Modelle weiter, nur nicht in der Seitenleiste. Ohne Bürgerportal bleiben Dokumentvorschau und
Kartenkacheln unter `/insight/` erreichbar, weil die Recherche in Work sie nutzt. Die installierbare App (PWA)
startet ohne Work bei der Anmeldung, ohne Work und Session im Bürgerportal.

Prüfen, ob ein Profil läuft und kein abgeschaltetes Modul erreichbar ist:

```bash
docker compose exec mandari python manage.py installationsprofil_pruefen
```

Der Befehl prüft Adressen, WebSocket-Routen, Zeitpläne, Abonnements, ruft Probeseiten auf und meldet geladene
Einstiege abgeschalteter Module; Exit-Code 1 bei einem Befund. Die CI startet jedes Profil (Job
„Installationsprofile“).

## 🖧 Mehrere Server (Rollen data / web / worker)

Issues #55, #1107.

mandari läuft standardmäßig auf **einem** Server: `docker compose up -d` startet alle Dienste
aus `docker-compose.yml`. Für größere Installationen (oder um Datenhaltung, Web-Auslieferung
und Hintergrundarbeit zu trennen) lassen sich dieselben Images ohne Codeänderung auf mehrere
Server verteilen. Dafür gibt es drei Rollenprofile als Compose-Overrides unter `deploy/roles/`:

| Rolle    | Dienste                                        | Datei                     |
|----------|------------------------------------------------|---------------------------|
| `data`   | PostgreSQL, Redis, Elasticsearch, optional PgBouncer | `deploy/roles/data.yml`   |
| `web`    | Caddy, Anwendung (`mandari`), Website          | `deploy/roles/web.yml`    |
| `worker` | Ingestor (Quellen-Sync), Worker für Ereignisse, Aufträge und Zeitpläne (`worker`, `worker-heavy`, `worker-live`) | `deploy/roles/worker.yml` |

Die Basisdatei bleibt unverändert und profilfrei; die Rollen-Dateien schalten die jeweils
fremden Dienste über ein nie aktiviertes Profil `aus` ab und biegen die Verbindungs-URLs
auf den Datenserver um. `scripts/check_compose_roles.py` prüft in der CI, dass jeder Dienst
genau einer Rolle zugeordnet ist.

### Voraussetzungen

- **Privates Netz** zwischen den Servern (VLAN, WireGuard, Cloud-VPC). Die Datendienste
  werden ausschließlich an die private Adresse `DATA_BIND` gebunden. Niemals an eine
  öffentliche Adresse – PostgreSQL, Redis und Elasticsearch sind ohne TLS und mit einfachem
  Passwort- bzw. ohne Schutz konfiguriert.
- **Gemeinsame Ablagen** auf allen Servern mit `web`- oder `worker`-Rolle: Die Volumes
  `mandari_media` (Uploads) und `mandari_files` (Dokument-Cache, `docs/FILE_CACHE.md`) müssen
  dort denselben Inhalt zeigen, z. B. als NFS-Mount. Das gilt auch bei nur einem web-Server: Der
  Worker erzeugt Sitzungsmappen aus hochgeladenen Unterlagen und füllt Personenfotos und
  Dokument-Cache; ohne gemeinsame Ablage scheitern die Mappen, und die Anwendung sieht Fotos und
  Cache nicht.
- **Dieselbe `.env`-Basis** auf allen Servern: `POSTGRES_PASSWORD`, `REDIS_PASSWORD`,
  `SECRET_KEY`, `ENCRYPTION_MASTER_KEY`, `DOMAIN` müssen überall identisch sein.

### Einrichtung

Auf jedem Server das Repository-Verzeichnis wie bei der Ein-Server-Installation anlegen
(`install.sh` oder manuell, siehe oben), dann in der `.env` die Rolle wählen.
Compose liest `COMPOSE_FILE` aus der `.env`; `docker compose up -d`, `update.sh` und
`deploy/scripts/deploy.sh` funktionieren danach unverändert. Die Rollen-Dateien brauchen Docker
Compose ab 2.24.4 (`!reset`, `!override`).

**Datenserver:**

```ini
COMPOSE_FILE=docker-compose.yml:deploy/roles/data.yml
DATA_BIND=10.0.0.10              # private Adresse dieses Servers
# optional: Verbindungs-Pooler
# COMPOSE_PROFILES=pgbouncer
```

**Web-Server:**

```ini
COMPOSE_FILE=docker-compose.yml:deploy/roles/web.yml
DATA_HOST=10.0.0.10              # private Adresse des Datenservers
DATA_PG_PORT=5432                # 6432, wenn dort PgBouncer aktiv ist, dann auch:
# MANDARI_DB_PGBOUNCER=true      # Anwendung auf den Transaktionsmodus einstellen
```

**Worker-Server:**

```ini
COMPOSE_FILE=docker-compose.yml:deploy/roles/worker.yml
DATA_HOST=10.0.0.10              # alle Dienste dieser Rolle direkt auf Port 5432
```

Reihenfolge beim ersten Start: data → web → worker. Die Container migrieren beim Start nicht (siehe
[Ohne install.sh](#ohne-installsh)); auf dem Web-Server deshalb vor `docker compose up -d`:

```bash
docker compose run --rm mandari python manage.py migrate --noinput
docker compose run --rm mandari python manage.py setup_roles
docker compose run --rm website python manage.py migrate --noinput
```

Erst danach den Worker-Server starten. Prüfen mit
`docker compose config --services` (zeigt nur die Dienste der Rolle) und
`docker compose ps`.

### Kein Doppellauf zeitgesteuerter Jobs

Mehrere Server bedeuten die Gefahr, dass derselbe Job zweimal läuft – etwa wenn das
`worker`-Profil versehentlich auf zwei Servern aktiv ist oder auf einem web-Server noch ein alter
Cron-Eintrag steht. Drei Schutzmechanismen:

1. **Management-Commands** (Zeitpläne im Worker, „Geplante Aufgaben“ unten;
   je Termin plant genau ein Scheduler über seine Lease einen Auftrag) tragen zusätzlich die
   Singleton-Sperre `apps/common/einmalig.py`: `cache.add` in Redis vergibt den Zuschlag
   atomar an genau einen Aufrufer; die Sperre verfällt nach `sperre_ttl` Sekunden von
   selbst (Absturzschutz) und wird nach dem Lauf sofort freigegeben. Ein zweiter Aufruf
   meldet `läuft bereits auf <host:pid> – übersprungen` und endet mit Exit-Code 0.
   Geschützt: `send_session_reminders`, `send_question_reminders`,
   `send_task_due_reminders`, `cleanup_orphaned_accounts`,
   `check_source_health`, `check_service_levels`, `availability_report`,
   `build_meeting_packages`, `session_privacy_purge`, `cache_files`, `generate_alerts`,
   `send_digest` und die übrigen Befehle der Zeitpläne.
   `--ohne-sperre` erzwingt den Lauf (Notfall). Die Sperre ist das Sicherheitsnetz, die
   Lease des Schedulers das Konzept; Host-Cron für diese Befehle gibt es nicht mehr.
2. **Ingestor-Daemon** nutzt eine PostgreSQL-Advisory-Sperre (`pg_try_advisory_lock`),
   die an seine Datenbankverbindung gebunden ist: Nur eine Instanz synchronisiert, eine
   zweite wartet (`Andere Ingestor-Instanz aktiv … – warte`) und übernimmt automatisch,
   sobald die erste endet. Kein veralteter Schlüssel, kein Aufräumen nach Abstürzen.

Voraussetzung für 1 ist der gemeinsame Redis-Cache (`REDIS_URL`); mit dem lokalen
Speicher-Cache (Entwicklung) schützt die Sperre nur innerhalb eines Prozesses.

#### Nachweis: zwei worker-Profile erzeugen keine doppelten Läufe

```bash
# Auf dem Datenserver: wer hält die Ingestor-Sperre?
docker compose exec postgres psql -U mandari -c \
  "SELECT application_name, state FROM pg_stat_activity WHERE application_name LIKE 'ingestor-daemon %';"
# → genau eine Zeile, auch wenn zwei Ingestor-Container laufen

# Auf einem web-Server: denselben Befehl zweimal gleichzeitig von Hand starten
docker compose exec -T mandari python manage.py check_source_health --trotz-zeitplan & \
docker compose exec -T mandari python manage.py check_source_health --trotz-zeitplan
# → einer läuft, der andere meldet „läuft bereits auf … – übersprungen“
```

### Texterkennung auf einem eigenen Server

Die Texterkennung der RIS-Dateien (`TEXT_EXTRACTION_RUNNER=worker`, „Dokumentkette einschalten“ unten)
braucht vor allem Rechenzeit: die erste Stufe `text` (nur Textebene, Dienst `worker`) einen Kern je Platz, die
Erkennung aus dem Bild `ocr` (Dienst `worker-heavy`) zusätzlich Speicher für Tesseract. Beide lesen nur aus der
Dokumentablage oder dem Objektspeicher, nie bei der Quelle (Issues #919, #1107). Ein zusätzlicher Server übernimmt
deshalb einen Teil der Erkennung, ohne die Ablage des Anwendungsservers einzuhängen, wenn der Objektspeicher
eingeschaltet ist und der Bestand darin liegt (Voraussetzungen unten):

```ini
# .env des Erkennungsservers (dieselbe Basis wie auf den übrigen Servern)
COMPOSE_FILE=docker-compose.yml:deploy/roles/worker.yml
DATA_HOST=10.0.0.10
TASKS_BACKEND=journal
TEXT_EXTRACTION_RUNNER=worker
OBJ_ENABLED=true                 # dieselben OBJ_*-Werte wie Anwendung und Worker
OBJ_CACHE_MAX_GB=20              # lokaler Zwischenspeicher dieses Servers
FILE_STORE_SHARED=false          # sieht die Ablage des Anwendungsservers nicht
```

**Voraussetzungen.** Vor dem ersten Start ist der Bestand umgestellt und hochgeladen: `dokumentablage --umstellen`
und `dokumentablage --hochladen` (je mit `--trotz-zeitplan`, `docs/FILE_CACHE.md`, „Objektspeicher“) melden nichts
mehr offen. Prüfen im Container `mandari` des Anwendungsservers, beide Zahlen 0:

```bash
docker compose exec -T mandari python manage.py shell -c "
from insight_core.models import OParlFile, OParlFileBlob
print('nicht hochgeladen', OParlFileBlob.objects.filter(remote_at__isnull=True, ref_count__gt=0).count())
print('altes Layout', OParlFile.objects.filter(local_status='ok', blob__isnull=True).count())"
```

`FILE_STORE_SHARED=false` ist Pflicht. Damit bestätigt der Erkennungsserver nie, dass ein Inhalt fehlt: Was weder in
seinem Zwischenspeicher noch im Objektspeicher liegt, gilt als gestört. Der Auftrag gibt die Datei frei und versucht
es nach 15 Minuten erneut, ohne Abruf bei der Quelle; das Protokoll von `worker-heavy` warnt höchstens einmal je
Minute. Ohne die Einstellung hielte er solche Inhalte für verloren, setzte sie auf „nicht abgelegt“ zurück, und der
Abrufweg holte sie erneut bei der Quelle, auch bei Quellen, die unsere Abrufe sperren. Neue Inhalte lädt der Abruf
sofort in den Objektspeicher; scheitert das, holt das stündliche Hochladen sie nach. Bis dahin warten sie hier, oder
ein Worker des Anwendungsservers erkennt sie.

```bash
docker compose up -d worker-heavy        # nur die Erkennung, nicht die übrigen Dienste der Rolle
```

- **Keine doppelte Arbeit:** Mehrere `worker-heavy` (auf einem oder mehreren Servern) teilen sich die
  Warteschlange `ocr`. Jeder Runner holt einen Auftrag nur einmal (`SELECT … FOR UPDATE SKIP LOCKED`), und der
  Auftrag beansprucht seine Datei beim Start; ein zweiter Auftrag derselben Datei endet ohne Wirkung. Gespeichert
  wird nur, solange der Inhalt noch derselbe ist.
- **Die erste Stufe auslagern:** ebenso ein Dienst wie `worker-heavy` mit `--roles tasks --queues text
  --concurrency text=N` (N höchstens die Zahl der Kerne), etwa in einer eigenen Compose-Datei dieses Servers. Er teilt
  sich die Warteschlange mit dem Hauptworker; wer ihn dort entlasten will, nimmt `text` aus dessen `--queues`. Der
  Zeitplan füllt `text` nur, solange irgendein lebender Worker sie bedient.
- **Lokale Kopien begrenzen:** Inhalte aus dem Objektspeicher landen im Volume `mandari_files` dieses Servers. Das
  stündliche Aufräumen (`befehl:dokumentablage`) läuft nur im Worker mit Scheduler und sieht diese Platte nicht. Auf
  dem Erkennungsserver deshalb per Host-Cron stündlich, versetzt zum Zeitplan (:50):
  `docker compose exec -T worker-heavy python manage.py dokumentablage --aufraeumen --trotz-zeitplan`. Er verdrängt
  nur Kopien, die nach `HEAD` sicher im Objektspeicher liegen, und lässt Inhalte stehen, deren Text gerade erkannt
  wird oder darauf wartet; dieselbe Sperre in Redis verhindert zwei Läufe zugleich. Ohne diesen Lauf füllt sich die
  Platte bis `FILE_CACHE_MIN_FREE_GB`, danach stellt die Erkennung ihre Aufträge immer wieder zurück.
- **Ohne Objektspeicher** braucht der Erkennungsserver die gemeinsame Ablage `mandari_files` wie jeder Server mit
  `worker`-Rolle (Voraussetzungen oben), und `FILE_STORE_SHARED` bleibt `true`. Ohne gemeinsame Ablage findet die
  Erkennung keine Inhalte und gibt die Dateien an den Abruf zurück.
- **Updates:** `update.sh` startet alle Dienste der Rolle `worker`. Auf dem Erkennungsserver stattdessen
  `docker compose pull worker-heavy && docker compose up -d worker-heavy`, nach den Migrationen auf dem
  Anwendungsserver.

### Prozesslokale Zustände

Rate-Limits (Anmeldung), Alarm-Sperren, CSP-Report-Limit und die Singleton-Sperren liegen
im Django-Cache und damit in Redis. Prozesslokal bleiben nur unveränderliche, aus Settings
abgeleitete Werte (`lru_cache` für Netzlisten) und die Prometheus-Zähler je Prozess – die
Metriken sind je web-Server auszulesen (`docs/MONITORING.md`).

### PDF der Dokumente über Chromium (optional)

Mit dem Compose-Profil `pdf` startet Gotenberg (headless Chromium). Die PDFs der Work-Dokumente entstehen dann aus
derselben Satz-Kette wie die Seitenansicht des Editors; Zeilen und Seiten brechen gleich um (Issue #1584). In der
`.env`:

```bash
COMPOSE_PROFILES=pdf
GOTENBERG_URL=http://gotenberg:3000
# GOTENBERG_TIMEOUT=60      # Sekunden je PDF
# GOTENBERG_MEM_LIMIT=1g
```

Das Image enthält auch LibreOffice. Damit gibt der Sitzungsdienst Einladungen, Niederschriften und Beschlussauszüge
aus der eigenen Word-Vorlage der Verwaltung als PDF aus (Issue #1902, `docs/session/hausvorlagen.md`). LibreOffice
startet bei der ersten Umwandlung und endet nach zehn Minuten ohne Auftrag. Beide zusammen brauchten in der Messung
rund 250 MB. Mit dem kleineren Image `gotenberg/gotenberg:<Version>-chromium` bleiben diese PDFs im Layout von mandari.

Über LibreOffice laufen auch Office-Anlagen des Sitzungsdienstes, für die Ansicht im Browser und die Sitzungsmappe (Issue
#1774, `docs/session/office-anlagen.md`). Ohne den Dienst gibt es keine Ansicht, und die Mappe verweist auf das ZIP-Paket.
Den Text für die Suche liest mandari selbst; nur die alten Formate DOC, XLS, PPT und RTF brauchen auch dafür den Dienst.
**Einmal nach dem Update:** `python manage.py anlagen_text_nachholen --anwenden` liest den Text vorhandener Anlagen.

Der Dienst bekommt alle Dateien mit und lädt nichts von außen (`--chromium-allow-list` nur für die hochgeladenen
Dateien). Ohne `GOTENBERG_URL` oder bei einem Fehler entsteht das PDF wie bisher (xhtml2pdf). Bei mehreren Servern
läuft Gotenberg auf den web-Servern. Worker auf einem anderen Server erreichen ihn nur über eine Freigabe im privaten
Netz (etwa `ports: ["10.0.0.11:3000:3000"]` für gotenberg in einer eigenen Compose-Datei des web-Servers, nie an
eine öffentliche Adresse) und `GOTENBERG_URL=http://10.0.0.11:3000` in ihrer `.env`; sonst nehmen sie den bisherigen
Weg.

### PgBouncer bei mehreren Servern

`COMPOSE_PROFILES=pgbouncer` auf dem Datenserver startet PgBouncer im Transaktionsmodus (Port 6432 an
`DATA_BIND`). Über ihn geht nur die Anwendung auf den web-Servern: dort `DATA_PG_PORT=6432` **und**
`MANDARI_DB_PGBOUNCER=true`. Website, Ingestor und Worker verbinden sich direkt mit PostgreSQL
(Port 5432); für die Ereignistechnik setzt `worker.yml` dazu `EVENTS_DB_DIRECT_URL`
(`postgresql://mandari:…@<DATA_HOST>:5432/mandari`). Transaktionsmodus, Verbindungsrechnung, Einschalten und
Rückweg: „PgBouncer für die Webanwendung“ unten.

### Grenzen

- Kein automatisches Failover: Fällt der Datenserver aus, stehen alle Rollen. Backups
  laufen weiterhin auf dem Datenserver (`docs/BACKUP.md`).
- Die Kollaboration im Editor (WebSockets über Channels) braucht bei mehreren web-Servern
  den Redis-Channel-Layer (`REDIS_URL` gesetzt → Standard); der In-Memory-Layer gilt nur
  für Tests.
- Rollen auf Kubernetes: siehe `deploy/kubernetes/` (Helm); dort sind die Rollen ohnehin
  getrennte Deployments.

## ⚙️ Worker: Ereignisse, Aufträge und Zeitpläne

`manage.py events_worker` führt Sequenzierer, Zustellung, Aufträge und Zeitpläne in einem Prozess
aus (Grundlagen: `docs/adr/20260929-ereignistechnik-postgres.md`,
`docs/adr/20260929-auftraege-und-zeitplaene.md`). Jede Rolle läuft in einem eigenen Faden;
Leader-Rollen (Sequenzierer, Zeitpläne, je Abonnement die Zustellung) halten eine Lease in
`events_lease`, die nach 30 s ohne Erneuerung abläuft. Mehrere Worker teilen sich so die Arbeit
ohne Doppelläufe.

```bash
python manage.py events_worker                                    # alle Rollen, alle Warteschlangen
python manage.py events_worker --queues default,mail,index,ai,adapter
python manage.py events_worker --roles tasks --queues ocr,ai --max-memory-mb 800   # zweiter Worker
python manage.py events_worker --heartbeat-file /tmp/mandari-worker.heartbeat
```

| Option | Bedeutung |
|---|---|
| `--roles` | `sequencer`, `dispatch`, `tasks`, `scheduler` (Standard: alle; ohne PostgreSQL entfällt `sequencer`). Hätte eine ausdrücklich gewählte Rolle nichts zu tun (`dispatch` ohne passendes Abonnement, `tasks` ohne Warteschlange mit Parallelität), bricht der Start mit Fehler ab |
| `--queues` | Warteschlangen für Aufträge und Abonnements (Standard: alle) |
| `--subscription`, `--concurrency`, `--max-tasks`, `--max-memory-mb` | wie bei `events_dispatch` und `events_tasks` |
| `--heartbeat-file` | wird alle 5 s erneuert, solange **jede** Rolle arbeitet; Healthcheck: Änderungszeit jünger als 60 s |
| `--metrics-port`, `--metrics-addr` | `/metrics` und `/health` des Workers, Standard `0.0.0.0:9091`; `0` schaltet ab |
| `--stale-after` | ohne Lebenszeichen so lange gilt eine Rolle als hängend (Standard 300 s) |
| `--shutdown-timeout` | beim Beenden so lange auf laufende Aufträge warten (Standard 20 s) |
| `--no-restart` | statt eines Neustarts per `exec` mit Exit-Code 75 enden |

- **Beenden (SIGTERM/SIGINT):** Sequenzierer und Zustellung schreiben ihren laufenden Batch fest,
  die Zustellung samt Cursor; laufende Aufträge dürfen bis `--shutdown-timeout` zu Ende laufen,
  danach werden sie freigegeben und von einem anderen Runner erneut ausgeführt; alle Leases werden
  freigegeben. Ein zweites Signal gibt laufende Aufträge sofort frei. Danach haben alle Rollen
  zusammen noch 5 s, um zu enden; der Worker endet also spätestens nach `--shutdown-timeout` + 5 s,
  auch wenn mehrere Rollen hängen. Die Frist bis SIGKILL (`stop_grace_period` bzw.
  `terminationGracePeriodSeconds`) sollte darüber liegen, etwa 30 s.
- **Neustart:** Nach `TASKS_MAX_TASKS_PER_PROCESS` Aufträgen, oberhalb von `TASKS_MAX_MEMORY_MB`
  oder nach einer Zeitüberschreitung nimmt der Runner nichts Neues mehr an und wartet auf seine
  laufenden Aufträge; die anderen Rollen arbeiten währenddessen weiter. Danach ersetzt sich der
  Prozess per `exec` (gleiche Prozessnummer, kein Container-Neustart).
- **Ausfall:** Endet eine Rolle unerwartet, beendet sich der Worker mit Exit-Code 1; die
  Neustartregel des Containers startet ihn neu.
- **Lebenszeichen:** Hängt eine Rolle länger als `--stale-after`, erneuert der Worker weder die
  Heartbeat-Datei noch seinen Eintrag in `events_worker`; `/health` antwortet dann 503.
- **Speicher:** `TASKS_MAX_MEMORY_MB` (Compose und Helm: 650, ohne Angabe 400) unter das Speicherlimit
  des Containers (1,5 GB) legen, aber deutlich über den Grundbedarf des Workers (250 bis 400 MB).
  Zu knapp heißt: Er startet unter Last ständig neu, erkennbar an „Speichergrenze überschritten“ im
  Protokoll, und jeder Neustart verwirft den laufenden Stapel der Zustellung.
  Texterkennung und KI (`ocr`, `ai`) laufen in einem eigenen Worker (Dienst `worker-heavy`): Jeder
  Neustart des Runners wartet auf den längsten laufenden Auftrag seines Prozesses (`ocr` bis
  30 min); im selben Prozess stünden Mails und Suche so lange.

Die Einzelbefehle `events_sequencer`, `events_dispatch`, `events_tasks` und `events_scheduler`
bleiben für Fehlersuche und Handbetrieb (`--once`, `--list`, geparkte Ereignisse).

### Betrieb als Dienste `worker`, `worker-heavy` und `worker-live`

Jede Installationsart bringt die Worker als eigene Dienste aus dem Anwendungs-Image mit, mit
derselben Umgebung und denselben Volumes wie die Anwendung (auch Dokumentablage und `OBJ_*`):

| Dienst | Rollen und Warteschlangen | Speicherlimit |
|---|---|---|
| `worker` | alle Rollen; Aufträge und Abonnements aus `default`, `mail`, `index`, `adapter`, dazu `text` (erste Stufe der Texterkennung, nur Textebene, 3 Plätze, Issue #1107) | 1 GB (Runner-Neustart ab 400 MB; der Rest für die Verwaltungsbefehle der Zeitpläne und die Prozesse der Textebene, die als eigene Prozesse laufen, diese je höchstens `TEXT_LAYER_MEMORY_LIMIT_MB`) |
| `worker-heavy` | nur `tasks`; Aufträge aus `ocr` (Parallelität 1) und `ai` (Texterkennung, KI) | 3 GB, `WORKER_HEAVY_MEM_LIMIT` (Runner-Neustart ab 800 MB, dazu ein Tesseract-Unterprozess bis `WORKER_HEAVY_OCR_MEMORY_LIMIT_MB`, Standard 2048) |
| `worker-live` | nur `tasks`; Aufträge aus `live` (Live-Übertragungen, [LIVE_UEBERTRAGUNG.md](docs/LIVE_UEBERTRAGUNG.md)); wartet nur, solange `LIVE_UEBERTRAGUNG_AKTIV` aus ist | 512 MB (Runner-Neustart ab 400 MB) |

Getrennt sind sie, weil jeder Neustart eines Runners (Zahl der Aufträge, Speichergrenze) auf seinen
längsten laufenden Auftrag wartet, bei `ocr` bis zu 30 Minuten; Mails und Suchindex warten so nie
auf die Texterkennung. `worker-heavy` ist nicht der OCR-Worker aus dem Ingestor-Image. `worker-live` hält die
Leseaufträge laufender Übertragungen (je rund 50 Sekunden) frei von beidem. Im Helm-Chart ist er das
Deployment `mandari-worker-live` (`worker.live.enabled`, Standard an; aus: der Hauptworker bedient `live` mit).

| Installation | Wo | Lebenszeichen |
|---|---|---|
| Ein Server (Compose) | Dienste `worker`, `worker-heavy` und `worker-live` in `docker-compose.yml` | Healthcheck über die Heartbeat-Datei (jünger als 60 s); `restart-unhealthy.sh` startet sie neu (Label `mandari.autoheal`) |
| Mehrere Server | Rolle `worker` (`deploy/roles/worker.yml`, mit `worker`, `worker-heavy` und `worker-live`), `worker` mit `EVENTS_DB_DIRECT_URL` direkt zu PostgreSQL | wie oben |
| Kubernetes (Helm) | `templates/worker.yaml`, Werte unter `worker.*`, `worker.heavy.*` und `worker.live.*` (`worker.heavy.enabled: false`: ein Worker für alles, so in `values-minimal.yaml`) | Start- und Liveness-Probe auf `/health` (Port 9091) |

`install.sh` startet alle drei nach den Migrationen; `update.sh` und `deploy/scripts/deploy.sh` halten
sie während der Migrationen an und starten sie danach vor der Anwendung (Migration → Worker →
Web). Mit Helm läuft der Migrations-Job vor jedem Upgrade; Worker und Anwendung rollen danach
gemeinsam aus. Mit Helm und `persistence.accessMode: ReadWriteOnce` müssen Anwendung, Ingestor und
Worker auf einem Knoten laufen (`worker.affinity`); mehrere Knoten brauchen `ReadWriteMany`.

**Zeitpläne im Worker** (Issue #515): Wiederkehrende Arbeit läuft als Zeitplan (`schedules.py`
der Apps), nicht mehr in einem Faden im Webprozess. Der Scheduler legt je Termin genau einen
Auftrag an, auch mit mehreren Workern; ein verpasster Termin wird einmal nachgeholt.

| Zeitplan | Wann | Was |
|---|---|---|
| `insight_sync.schedules.haengende_syncs_bereinigen` | alle 5 min | Sync-Protokolle, die länger als 15 min laufen, als fehlgeschlagen markieren |
| `insight_core.schedules.verortung_automatisch` | alle `GEOREF_AUTO_INTERVAL_MINUTES` (15) min | begrenzter Verortungslauf (`GEOREF_AUTO_ENABLED`, `GEOREF_AUTO_LIMIT`) |
| `insight_core.schedules.sitemap_aufteilen` | alle 30 min | Aufteilung und Einträge der Sitemaps je gelistete Kommune vorberechnen, fehlende zuerst, sonst älter als 24 Stunden, höchstens 240 s je Lauf; Sitemap-Index und nummerierte Dateien lesen nur diese Werte (Issues #1259, #1934) |
| `insight_core.schedules.snapshots_pflegen` | stündlich | Snapshot-Dateien der offenen Schnittstelle nach drei Tagen entfernen, liegen gebliebene Anforderungen wieder einreihen (Issue #2007). Gebaut wird nur auf Abruf: `oparl_snapshots_bauen` als eigener Prozess, höchstens eine Stunde |
| `insight_core.schedules.oeffentliche_zahlen_fortschreiben` | alle 10 min | Zahlen je Kommune für `/api/stats/` und `/api/stats/bodies/` zählen und ablegen; die Abrufe lesen nur diesen Stand. Ohne Stand (er verfällt 30 min nach dem letzten Ablegen) zählt der nächste Abruf selbst, den nicht der Cache der Antwort bedient. Lässt sich der Stand nicht ablegen, scheitert der Lauf (Issue #1478) |
| `apps.work.schedules.fraktionserinnerungen_senden` | alle `FACTION_REMINDER_INTERVAL_MINUTES` (15) min | Erinnerungen an Fraktionssitzungen |
| `apps.work.schedules.fraktionseinladungen_senden` | alle `FACTION_INVITATION_INTERVAL_MINUTES` (15) min | automatische Einladungen (auch zum festen Zeitpunkt einer Reihe), Freigabe-Hinweise, Erinnerungen zum Eintragen von TOPs |
| `apps.work.schedules.fraktionssitzungen_erzeugen` | alle `FACTION_SCHEDULE_INTERVAL_MINUTES` (60) min | Sitzungen aus Sitzungsreihen |
| `apps.work.schedules.ris_verknuepfungen_abgleichen` | alle `WORK_RIS_RELINK_INTERVAL_MINUTES` (15) min | Work-Daten nach Neuveröffentlichung im RIS umhängen (`WORK_RIS_RELINK`, Standard aus) |
| `apps.work.schedules.fraktionsprotokolle_versenden` | alle `FACTION_PROTOCOL_INTERVAL_MINUTES` (15) min | automatischer Protokollversand, wenn die Organisation ihn eingeschaltet hat |
| `apps.work.schedules.terminumfragen_erinnern` | alle `WORK_POLL_REMINDER_INTERVAL_MINUTES` (60) min | Terminumfragen: Endet die Antwortfrist morgen oder heute, bekommen die Gefragten ohne Antwort eine Erinnerung, einmal je Umfrage (Issue #1489) |
| `apps.work.schedules.mitgliedschaften_auslaufen` | alle `WORK_MEMBER_EXPIRY_INTERVAL_MINUTES` (60) min | Mitgliedschaften „Nur Lesen, Löschung nach 30 Tagen“: Erinnerungen 7 und 3 Tage vorher, Löschung am Löschtag (Issue #1237) |
| `apps.work.schedules.verwaltung_rueckmeldungen_abrufen` | alle `WORK_VERWALTUNG_RUECKMELDUNG_INTERVAL_MINUTES` (15) min | Rückmeldestand von Einreichungen bei einer Verwaltung in einer anderen mandari-Installation über deren Session-API v1, mit Wartezeiten der Gegenstelle (Issue #542) |
| `apps.work.schedules.e2e_fruehere_sicherungen_loeschen` | alle `WORK_E2E_CLEANUP_INTERVAL_MINUTES` (360) min | Ende-zu-Ende-Verschlüsselung: frühere Schlüsselsicherung und früheren Tresor nach dem Neueinrichten nach 30 Tagen löschen (Issue #1697) |
| `apps.work.schedules.suchindex_aufraeumen` | täglich | Suchindex der eigenen Inhalte: Grabsteine löschen, die älter als zwei Tage und als der Schnappschuss ihrer Organisation sind; nur mit `WORK_SUCHE=aktiv` (Issue #1698, `docs/WORK.md` Abschnitt 4) |
| `apps.work.schedules.benachrichtigungen_buendeln` | jede Minute | fällige Benachrichtigungen je Person zu einer Mail zusammenfassen: gesammelt nach der ersten, nach der Ruhezeit, täglich oder wöchentlich (Issue #1987, `docs/WORK.md` Abschnitt 5) |
| `apps.work.schedules.push_geraete_aufraeumen` | täglich | Geräte für Push-Mitteilungen löschen, deren Anmeldung abgelaufen oder beendet ist (Issue #1987) |
| `apps.events.schedules.idempotenzschluessel_aufraeumen` | täglich 03:40 | Idempotenzschlüssel nach `EVENTS_IDEMPOTENCY_RETENTION_DAYS` |
| `apps.events.schedules.auftraege_aufraeumen` | täglich 03:50 | beendete Aufträge: erledigte nach `EVENTS_TASKS_DONE_RETENTION_DAYS` (14), tote und fehlgeschlagene nach `EVENTS_TASKS_DEAD_RETENTION_DAYS` (90) Tagen |
| `befehl:events_purge` | täglich 04:10, nur mit `EVENTS_JOURNAL_PURGE_ENABLED` (Standard aus) | Journal nach `EVENTS_JOURNAL_RETENTION_DAYS` (90), nie über den kleinsten Cursor; `docs/MONITORING.md`, „Nachspielen und Aufräumen des Journals“ |

**Sitemaps nach dem Update (Issues #1259, #1934):** Ein neuer Zeitplan beginnt mit seinem nächsten Termin. Seit 0.16
hält die Vorberechnung auch die Einträge der Dateien; `sitemap_aufteilen` ergänzt sie nach dem Update von selbst. Bis zum
ersten Lauf von `sitemap_aufteilen` (höchstens 30 Minuten) ist die Vorberechnung leer: Der Sitemap-Index rechnet je
Abruf höchstens 5 s selbst, die nummerierten Dateien der übrigen Kommunen fehlen so lange. Sofort füllen lässt sie
sich einmal von Hand (höchstens 240 s, danach macht der Zeitplan weiter):
`docker exec mandari python manage.py shell -c "from insight_core.services.sitemaps import aufteilungen_erneuern; print(aufteilungen_erneuern())"`.
Die Grenzen von 5 s und 240 s prüft der Index bzw. der Zeitplan vor jeder Aufteilung; eine einzelne große Kommune
kann sie also um ihre eigene Rechenzeit überschreiten.

`python manage.py events_scheduler --list` zeigt alle Zeitpläne mit dem zuletzt geplanten Termin. Auch Sync
einer Quelle und Löschen einer Kommune aus dem Admin laufen als Auftrag im Worker (Warteschlange
`default`), unabhängig von `TASKS_BACKEND`.

**Rückfall und Auslauf „Nur Lesen“ (Issue #1237):** Ein älteres Image kennt den Zeitplan
`mitgliedschaften_auslaufen` nicht. Läuft es länger, holt der erste Lauf nach der Rückkehr alles nach:
Mitgliedschaften, deren Löschdatum inzwischen vorbei ist, werden sofort gelöscht, ohne weitere Erinnerung;
bei den übrigen geht nur die jüngste versäumte Erinnerung raus. Löschdaten, die das ältere Image durch Reaktivieren oder
Deaktivieren überholt hat, hebt der Lauf auf, statt zu löschen: Gelöscht wird nur, wenn der jüngste
Zugangswechsel in der Änderungshistorie das Setzen mit genau diesem Datum ist.

**Wann meldet die Anwendung ein Fehlen?** Wenn die Installation Worker braucht, und das ist wegen
der Zeitpläne der Standard: Dann melden `/health/` und `/health/ready/` `"degraded"` (Antwort
bleibt 200, die Anwendung bleibt in Betrieb), und Admin-Startseite und Betriebsmonitor zeigen den
Hinweis „Worker“. Gebraucht werden:

| Einstellung | Nötige Rollen |
|---|---|
| Standard (`EVENTS_WORKER_REQUIRED` leer) | `scheduler` und `tasks` für die Warteschlangen der Zeitpläne und der Admin-Aufträge (`default`) |
| `TASKS_BACKEND=journal` | zusätzlich `tasks` für **jede** Warteschlange (zusammen über alle Worker; ausgenommen Parallelität 0) |
| `INGESTOR_EVENTS_ENABLED=true` | zusätzlich `sequencer` |
| `SESSION_EVENTS=schatten` oder `aktiv` | zusätzlich `sequencer` |
| `EVENTS_WORKER_REQUIRED=true` | alle Rollen, mit `tasks` wie oben |
| `EVENTS_WORKER_REQUIRED=false` | keine (Meldung aus; ohne Worker laufen dann auch keine Zeitpläne, etwa auf einer Vorführinstanz) |

Fällt etwa nur `worker-heavy` aus, lautet der Hinweis „kein Worker für tasks (Warteschlangen ai,
ocr)“. Die Zustellung an Abonnements (`dispatch`) prüft die Meldung nur mit
`EVENTS_WORKER_REQUIRED=true`; ihren Rückstand zeigt `mandari_events_lag_seconds`
(`docs/MONITORING.md`). Als laufend gilt ein Worker, dessen Rollen alle arbeiten und der sich in
der letzten Minute in `events_worker` gemeldet hat.

**Umschalten der Aufträge** auf die Worker: erst prüfen, dass beide laufen
(`docker compose ps worker worker-heavy`, Admin-Hinweis), dann `TASKS_BACKEND=journal` in der
`.env` setzen und Anwendung und Worker neu starten.

### Mailversand als Auftrag

Alle Mails gehen über den Mail-Dienst `apps.common.mail` (Issue #528): eine Konfigurationsauflösung
(Systemeinstellungen, sonst `EMAIL_*`; für Organisationen mit eigenem SMTP deren Server mit Ersatzweg
über die Plattform) und die Metrik `mandari_mail_total{kind, route, result}`. Mit `MAIL_QUEUE`
verlassen Mails die Anfrage: Sie liegen verschlüsselt im Postausgang (`common_mail_outbox`, mit dem
Mandantenschlüssel der Organisation bzw. dem Hauptschlüssel), ein Auftrag der Warteschlange `mail`
versendet sie und wiederholt bei Fehlern mit wachsender Wartezeit. Nach dem Versand wird der Inhalt
gelöscht, die Zeile ohne Inhalt nach 14 Tagen (fehlgeschlagen nach 90 Tagen).

| Einstellung | Bedeutung |
|---|---|
| `MAIL_QUEUE` | kommagetrennte Muster über Mailarten, z. B. `work.*,konto.*` oder `*`; leer (Standard) = wie bisher sofort |
| `MAIL_QUEUE_MAX_BYTES` | größere Mails (Texte und Anhänge) gehen sofort raus, Standard 20 MB |

Voraussetzung ist `TASKS_BACKEND=journal` mit laufendem Worker für die Warteschlange `mail`; ohne
`journal` wirkt `MAIL_QUEUE` nicht. Mailarten: `konto.passwort`, `konto.sicherheit`, `konto.adresse`,
`work.zugang.<vorlage>` (Einladung, Gastzugang, Registrierung), `work.fraktion.einladung`,
`work.fraktion.erinnerung`, `work.fraktion.freigabe`, `work.benachrichtigung`, `session.zugang`,
`session.vorlage`, `session.rueckmeldung`, `session.erinnerung`, `session.frist`,
`plattform.einladung`, `plattform.demo_erinnerung`, `plattform.fehlermeldung`, `insight.*`, `betrieb.alarm`, `betrieb.quellen`.
Immer sofort, weil die Oberfläche bzw. der Vorgang das Ergebnis braucht: Testmails
(`betrieb.testmail`, `work.testmail`), die Einreichung per E-Mail (`work.antrag.einreichung`) und die
Ladung (`session.ladung`, Zustellung je Empfänger). Ebenfalls sofort gehen Mails über das eigene SMTP
einer Organisation, die keinen Ersatzweg über mandari erlaubt: Ihr Scheitern muss in der Oberfläche
sichtbar bleiben. Benachrichtigungsmails (`work.benachrichtigung`) entstehen in einem eigenen Auftrag;
passt ihre Art zu `MAIL_QUEUE`, legt er sie in den Postausgang (ein Schlüssel je Benachrichtigung, Issue
#529), sonst versendet er sie direkt. Mehrere kurz nacheinander, nach einer Ruhezeit oder als Zusammenfassung kommen
in einer Mail (Zeitplan `benachrichtigungen_buendeln`, `WORK_BENACHRICHTIGUNG_BUENDELN_MINUTEN`, `docs/WORK.md` Abschnitt 5,
Issue #1987). Push-Mitteilungen auf Geräten (`push_an_geraet`, `push_nach_ruhezeit`) laufen ebenfalls in der Warteschlange
`mail` und brauchen ausgehendes HTTPS zu den Pushdiensten der Browser (`WEB_PUSH`, Issue #1987). Vor jedem Versandversuch prüft der Postausgang, ob die Empfängerin noch
aktiv ist und den Bezug sehen darf; sonst verwirft er die Mail (`mandari_mail_total{result="dropped"}`). Vorübergehende SMTP-Antworten (4xx, etwa Greylisting) werden
wiederholt, nur dauerhafte (5xx) beenden den Versand sofort.

**Einschalten in Stufen**, jeweils Anwendung neu starten und `mandari_mail_total` sowie
`mandari_tasks_oldest_queued_seconds{queue="mail"}` beobachten:

1. `MAIL_QUEUE=work.fraktion.*,work.zugang.*` – die Mails mit Anhängen bzw. vielen Empfängern.
2. `MAIL_QUEUE=work.*,session.*,plattform.*,betrieb.*,insight.*`
3. `MAIL_QUEUE=*` – auch Konto-Mails (Passwort, Sicherheitshinweise).

**Rückweg:** `MAIL_QUEUE` leeren und die Anwendung neu starten; Mails gehen wieder sofort raus. Was schon
im Postausgang liegt, versendet der Worker trotzdem. Vor einem Rückfall auf ein Image ohne Mail-Dienst
erst den Postausgang leeren lassen (`mandari_tasks_queued{queue="mail"}` = 0), sonst kennt der ältere
Worker den Auftrag nicht. `python manage.py postausgang` zeigt Zeilen je Zustand und verwaiste Zeilen
(wartend ohne Auftrag); `--einreihen` reiht sie neu ein, `--verwerfen` gibt sie auf und löscht den Inhalt.

### Suchindex als Abonnement (Schattenbetrieb und Umschalten)

Bis zum Umschalten schreiben Django-Signale, der Ingestor und `reindex_elasticsearch` den Suchindex
(die alten Wege). Danach schreibt ihn nur das Abonnement `suchindex` aus den `ris.*`-Ereignissen der
Datendrehscheibe (Issue #526, Umschalten in #527). Vor dem Umschalten läuft es im Schattenbetrieb: Es
pflegt Schattenindizes `schatten-papers`, `schatten-meetings`, `schatten-persons`,
`schatten-organizations` und `schatten-files` mit derselben Abbildung wie der Live-Index, der
unverändert weiterläuft.

| Einstellung | Bedeutung |
|---|---|
| `SEARCH_INDEX_SUBSCRIPTION` | `aus` (Standard), `schatten`, `aktiv` (Tabelle unten); gilt für Anwendung, Worker und Ingestor |
| `SEARCH_INDEX_SHADOW_BODIES` | Kommunen des Schattenbetriebs (Kennungen, kommagetrennt; leer = alle) |
| `SEARCH_INDEX_SHADOW_MAX_DOCS` | ungefähre Obergrenze aller Schattendokumente (Standard 100000, 0 = keine) |

- Jedes Ereignis baut die betroffenen Dokumente aus dem **aktuellen** Bestand (Dokumentbauer wie
  `reindex_elasticsearch`) und schreibt sie mit externer Version gleich der Folgenummer: Ein älterer
  Stand verliert, wiederholte oder nachgespielte Ereignisse schaden nicht.
- Abhängige Dokumente: Eine Datei oder Beratung aktualisiert auch ihren Vorgang; ein Vorgang bzw.
  eine Sitzung aktualisiert die indexierbaren Dateien, die direkt an ihm bzw. ihr hängen. Den Kontext
  einer Datei (`meeting_name`, `meeting_date`, `organization_names`, `agenda_number`) ziehen Sitzung,
  Tagesordnungspunkt und Beratung für die Dateien der dort beratenen Vorgänge nach, aber nur, wenn
  sich ein Feld ändert, das in den Kontext eingeht (Sitzung: Name, Beginn, Gremien; Punkt: Nummer;
  Beratung: Sitzung, Punkt, Federführung). Ein neues Gremium aktualisiert die Vorgänge, die es nennen;
  ein umbenanntes zusätzlich seine Sitzungen und deren Dateien (selten, dann Tausende Dokumente).
- Personen und Gremien kommen über `ris.person.changed` und `ris.organization.changed`, erkannte
  Texte über `ris.file.text_extracted` (Ingestor und Auftrag `file.extract_text`, Issue #821).
- Jedes Ereignis ist nur Auslöser; die Dokumente entstehen aus dem RIS-Bestand. Ausgewertet werden
  öffentliche Ereignisse, die Texterkennung (laut Vertrag `intern`) und Tagesordnungspunkte auch
  `nichtoeffentlich` (die Quelle veröffentlicht sie mit Nummer, das Portal zeigt sie so).
- Ist Elasticsearch nicht erreichbar, wartet die Zustellung und stellt denselben Batch erneut zu;
  lehnt es ein Dokument ab, wird nur dessen Ereignis geparkt (Admin „Abonnements“).
- Ist die Obergrenze erreicht, werden vorhandene Dokumente weiter aktualisiert, aber keine neuen
  angelegt (Protokoll und `mandari_search_subscription_documents_total{result="skipped_limit"}`).
  Der Vollbau prüft vorab, wie viele Dokumente **danach** im Schattenindex liegen (auch die der
  schon gebauten Kommunen), und bricht sonst ab.
- Nachspielen, erneut Zustellen, Verwerfen und `loeschen` stehen wie die Eingriffe im Admin im
  Sicherheitsprotokoll (Ereignis „Eingriff in den Betrieb“, Quelle `kommandozeile`).

**Abweichungen im Vergleich lesen:** Weicht ein Feld ab, prüft der Vergleich die Stichprobe gegen den
aktuellen Bestand. „Schatten entspricht dem Bestand (Live-Index veraltet)“ ist erwartet; „Schatten
weicht vom Bestand ab“ ist ein Befund vor dem Umschalten (#527), außer bei offenem Rückstand des
Abonnements (Zeile „Abonnement …“ oben).

**Erwartete, erklärbare Abweichungen** (Issue #821; der Live-Index ist hier der veraltete Teil):

- Kontext von Dateien (`meeting_name`, `meeting_date`, `organization_names`, `agenda_number`) und
  `organization_names` von Vorgängen und Sitzungen: Im Live-Index schreibt sie nur Django beim
  Speichern oder `reindex_elasticsearch`; der Ingestor lässt sie bei seinem Teil-Update aus. Ändert
  der Abgleich eine Sitzung, einen Tagesordnungspunkt, eine Beratung oder ein Gremium, zieht nur das
  Abonnement nach.
- Seit #821 ist der Dateikontext eindeutig: Hat ein Vorgang mehrere gleichrangige Beratungen,
  entscheidet die Kennung der Quelle (vorher die Reihenfolge der Datenbank), und von mandari Session
  zurückgenommene Beratungen, Sitzungen und Punkte zählen nicht mehr. Live-Dokumente aus der Zeit
  davor weichen ab, bis sie neu gebaut werden (`reindex_elasticsearch --body <Kennung> --index files`).
- Felder, die der Ingestor im Live-Index mit eigenem Dokumentbauer anders schreibt, etwa fehlende
  `access_url`, `paper_name`, `paper_reference` bei Dateien, die nur er angelegt hat.
- Bewusst ohne Nachzug: Erscheint ein Gremium erst nach seinen Sitzungen im Bestand, ordnet der
  Ingestor es ihnen erst beim nächsten Abgleich der Sitzung zu (dann `ris.meeting.changed`). Bis dahin
  ist der Name der Sitzung in beiden Indizes gleich alt.

Alles andere ist ein Befund vor dem Umschalten (#527).

```bash
python manage.py suchindex_schatten status                   # Schalter, Cursor, Rückstand, Größe, Heap
python manage.py suchindex_schatten aufbauen --trocken       # zählen, was der Vollbau schreiben würde
python manage.py suchindex_schatten aufbauen                 # Vollbau der gewählten Kommunen
python manage.py suchindex_schatten vergleichen [--json]     # Bestand, live, Schatten je Index und Kommune
python manage.py events_dispatch --replay suchindex --from-seq 1   # ältere Ereignisse nachholen
python manage.py suchindex_schatten loeschen --ja [--abonnement]   # Rückfall: Schattenindizes entfernen
```

**Einschalten (Compose):** erst eine Kommune, dann messen, dann erweitern.

1. Vorher messen: `docker compose exec mandari python manage.py suchindex_schatten status`
   (Heap von Elasticsearch) und `docker stats --no-stream` (Speicher von `elasticsearch` und `worker`).
2. In der `.env` `SEARCH_INDEX_SUBSCRIPTION=schatten` und `SEARCH_INDEX_SHADOW_BODIES=<Kennung>`
   setzen, dann `docker compose up -d worker mandari` (Worker und Anwendung lesen die Einstellung).
3. `docker compose run --rm --no-deps mandari python manage.py suchindex_schatten aufbauen --trocken`,
   dann ohne `--trocken` (eigener Container, nicht im Worker).
4. Nach einem Tag `suchindex_schatten vergleichen` und erneut messen wie in Schritt 1. Fehlende
   Dokumente nennen Kennungen; abweichende Felder zeigen, welcher Weg welches Feld anders schreibt.
5. Erweitern, indem weitere Kennungen in `SEARCH_INDEX_SHADOW_BODIES` kommen, Worker neu starten und
   `aufbauen --kommune <neue Kennung> --trocken`, dann ohne `--trocken` ausführen. Die Ausgabe nennt,
   wie viele Dokumente danach im Schattenindex liegen; über der Obergrenze bricht der Vollbau ab.

Idempotenzprobe nach dem Vollbau (optional): `events_dispatch --replay suchindex --from-seq 1`. Weil
der Vollbau neuer ist, bleiben `indexed` und `deleted` der Kennzahl bei 0 (außer für Dateien, deren
Text erst nach dem Vollbau erkannt wurde); es wachsen nur `stale`, `skipped_body` und `absent`
(Löschen eines Objekts, das nicht im Index steht, etwa eine Datei ohne erkannten Text).

**Wer schreibt den Live-Index?** Ein Schalter für alle drei Wege (Issue #527):

| `SEARCH_INDEX_SUBSCRIPTION` | Signale (`insight_core/signals.py`) | Ingestor | `reindex_elasticsearch` | Abonnement `suchindex` |
|---|---|---|---|---|
| `aus` | schreiben (`ELASTICSEARCH_AUTO_INDEX`) | schreibt (`ELASTICSEARCH_INDEXING_ENABLED`) | schreibt selbst | nicht registriert |
| `schatten` | schreiben | schreibt | schreibt selbst | nur Schattenindex |
| `aktiv` | schreiben nichts, bauen keine Dokumente | schreibt nicht | baut über das Abonnement (Version = Folgenummer) | Live-Index |

Mit `aktiv` ist die Kennzahl K2a im Betrieb 1 (`docs/DATENDREHSCHEIBE.md`, Abschnitt 5, Einzelheit
`bei_aktiv`). Steht das Abonnement in der Datenbank dann noch auf `schatten`, pflegte den Live-Index
niemand: Die Zustellung hält an (Protokoll „wartet auf den Zustand aktiv“, Rückstand
`mandari_events_lag_seconds{subscription="suchindex"}` wächst, `suchindex_schatten status` warnt) und
holt die Ereignisse in den Live-Index nach, sobald das Abonnement auf `aktiv` steht.
`reindex_elasticsearch --clear` gibt es mit `aktiv` nicht; einen leeren Index legt
`setup_elasticsearch --reset` an, danach `reindex_elasticsearch`.

**Umschalten (Compose):** in einem Zeitfenster ohne Sitzungen und Vollabgleich, nach dem Vergleich
ohne unerklärte Abweichung (Checkliste in Issue #527). Vorher in den Betriebskalender.

1. Admin („Ereignistechnik → Abonnements“): `suchindex` **pausieren**. Der Cursor bleibt stehen; die
   alten Wege schreiben weiter den Live-Index.
2. In der `.env` `SEARCH_INDEX_SUBSCRIPTION=aktiv` setzen, dann
   `docker compose up -d mandari worker worker-heavy worker-live ingestor`. Ab dem Neustart schweigen
   Signale und Ingestor; das pausierte Abonnement sammelt die Ereignisse.
3. Admin: `suchindex` **„Fortsetzen (aktiv)“**. Die Zustellung holt alles seit Schritt 1 in den
   Live-Index nach (`suchindex_schatten status`: Rückstand geht gegen 0).
4. Live-Index einmal aus dem Bestand bauen, außerhalb der Hauptlast und als eigener Prozess:
   `docker compose run --rm --no-deps mandari python manage.py reindex_elasticsearch` (mit `aktiv` über das
   Abonnement, Version = höchste Folgenummer vor dem Lesen; je Kommune mit `--body <Kennung>`). Das
   gleicht Felder an, die die alten Wege anders schrieben, und schließt Lücken aus dem Neustart.
5. Nach 1 h und 24 h prüfen: Rückstand unter 5 min, keine geparkten oder toten Ereignisse,
   `mandari_search_subscription_documents_total{target="live"}` wächst, Stichproben in der Suche.

**Rückfall (Probe und Ernstfall):** zurück auf die alten Wege, ohne den Live-Index zu verlieren.

1. In der `.env` `SEARCH_INDEX_SUBSCRIPTION=schatten` setzen (das Abonnement schreibt wieder nur den
   Schattenindex) oder `aus` (es ruht ganz). Erst `docker compose up -d mandari ingestor`, dann
   `docker compose up -d worker worker-heavy worker-live`: So schreiben die alten Wege wieder, bevor das
   Abonnement den Live-Index loslässt.
2. Änderungen aus der Zeit des Neustarts holt ein `reindex_elasticsearch --body <Kennung>` (jetzt der alte
   Weg) für die betroffenen Kommunen nach; der nächste Abgleich des Ingestors schreibt nur, was sich seit
   seinem letzten Lauf geändert hat.
3. Der Zustand in der Datenbank bleibt `aktiv`. Mit `schatten` als Schalter schreibt das Abonnement
   trotzdem nur den Schattenindex; wieder umschalten heißt dann nur Schritt 2 und 4 des Umschaltens
   (Schalter `aktiv`, Neustart, Neuaufbau).

Die Schattenindizes und das Abonnement entfernt: `SEARCH_INDEX_SUBSCRIPTION=aus`, Worker neu starten,
dann `python manage.py suchindex_schatten loeschen --ja --abonnement`. Der Live-Index ist dabei nie
betroffen. `loeschen` verweigert sich, solange das Abonnement noch in den Schattenindex schreibt oder
dafür bereitsteht (Schalter `schatten` oder Zustand `schatten`); `--abonnement` zusätzlich, solange es
überhaupt zugestellt wird.

**Löschabgleich (Issue #527):** Der Löschabgleich (`manage.py loeschabgleich`,
`insight_core/services/file_reconcile.py`) meldet jede Änderung, die Ausgabe oder Index betrifft (sperren,
entsperren, neuer Inhalt, neue Prüfsumme, Löschen nach Frist), als `ris.file.changed` mit `change: enriched`
(seit #1229), in derselben Transaktion wie die Änderung. Die Abonnements `suchindex` und `vektorindex` bauen
daraus die Datei und ihren Vorgang neu, dessen übrige Dateien nur, wenn der Text der Datei jetzt Angaben zu
Privatpersonen nennt oder wegfällt (#1560). Eine gesperrte Datei fällt aus Suche und
Vektorindex, eine entsperrte kommt zurück, ein ersetzter Inhalt verlässt den Index sofort, der neu erkannte
kommt mit `ris.file.text_extracted`. Ein eigenes internes Ereignis gibt es dafür nicht: Es löste dieselben
Neubauten ein zweites Mal aus. Die zwei überzähligen Dateien im Vergleich vom 27.11.2026 stammen aus der Zeit
vor #1229 (Sperre ohne Ereignis) und liegen nur im Schattenindex; den Live-Index haben die Signale bereinigt. Ein
Vollbau (`suchindex_schatten aufbauen`, `reindex_elasticsearch`) überschreibt nur und löscht nichts. Solche Reste
verschwinden mit dem Ereignis beim Löschen nach Frist oder mit einem frischen Schattenindex
(`suchindex_schatten loeschen --ja`, dann `aufbauen`). Bleibt ein Ereignis des Löschabgleichs geparkt oder tot,
steht die Datei ebenso weiter im Index, bis die Zustellung es nachholt oder ein späteres Ereignis sie neu baut.
Voraussetzung ist `INGESTOR_EVENTS_ENABLED=true` im Container, der `loeschabgleich` ausführt (Worker mit
Zeitplänen bzw. Host-Cron), nicht nur im Ingestor: Ohne meldet der Löschabgleich nichts
(`manage.py doctor`, Prüfung `schalter`).

### RIS-Projektor für Session-Mandanten (Schattenbetrieb)

Heute übernehmen der Ingestor (Abruf der eigenen Session-Schnittstelle) bzw. `sync_session_insight` und
Direktschreiber in Session die Daten der Session-Mandanten in den RIS-Bestand. Künftig schreibt ihn nur das
Abonnement `ris.session_projektor` aus den Ereignissen von mandari Session (Issue #536, Umschalten in #537).
Vor dem Umschalten läuft es im Schattenbetrieb: Es schreibt dieselben Zeilen in eine **Schatten-Quelle** neben
dem RIS-Bestand (eigene Tabelle). Bürgerportal, Suche, Sitemaps, OParl-Schnittstelle, Änderungsfeed, Snapshot,
Work und die Aufträge des Bestands lesen sie nicht; der Projektor meldet im Schatten keine Ereignisse.

| Einstellung | Bedeutung |
|---|---|
| `RIS_SESSION_PROJECTOR` | `aus` (Standard) oder `schatten`; `aktiv` erst mit dem Umschalten (#537) |
| `RIS_SESSION_PROJECTOR_TENANTS` | Session-Mandanten des Schattenbetriebs (Kennungen, kommagetrennt; leer = alle) |

- Jedes Ereignis ist nur Auslöser: Das Objekt entsteht aus dem aktuellen Stand in Session mit derselben
  Abbildung und Auswahl des Öffentlichen wie die Session-Schnittstelle, die Zeilen mit denselben Spalten wie
  beim Spiegel (`hub.ris.uebernahme`). Nichtöffentliches gelangt nicht in die Schatten-Quelle;
  Zurückgenommenes bleibt als Zeile mit Grund, ohne Inhalte.
- Projiziert werden nur Mandanten, die im Bürgerportal veröffentlichen (wie die Quelle des Spiegels).
- Voraussetzung sind Session-Ereignisse für den Mandanten (`SESSION_EVENTS=schatten` oder das Feld
  „Ereignisse an die Datendrehscheibe“ am Mandanten) und der Worker (Rolle `dispatch`, Warteschlange
  `default`). Ohne Session-Ereignisse bleibt die Schatten-Quelle auf dem Stand des Vollbaus.
- Session meldet alle Typen, die der Projektor schreibt, auch Körperschaft, Wahlperioden, Gremien, Personen und
  Mitgliedschaften (#860). Ausnahme sind Änderungen im Django-Admin außer den Stammdaten des Mandanten und
  Änderungen per Shell: Sie erscheinen im Vergleich als Abweichung, bis ein neuer Vollbau sie übernimmt.

```bash
python manage.py ris_projektor_schatten status                      # Schalter, Cursor, Rückstand, Zeilen
python manage.py ris_projektor_schatten aufbauen --mandant <uuid> --trocken
python manage.py ris_projektor_schatten aufbauen --mandant <uuid>  # Vollbau aus Session
python manage.py ris_projektor_schatten vergleichen --json          # je Typ: fehlt, überzählig, abweichend
python manage.py ris_projektor_schatten loeschen --ja [--abonnement]  # Rückweg
```

**Einschalten (Compose), gestuft:** erst ein Mandant, dann messen, dann erweitern.

1. Vorher messen: `ris_projektor_schatten status` und `docker stats --no-stream` (Speicher von `worker`).
2. Session-Ereignisse für den Mandanten einschalten (Feld am Mandanten auf `schatten`), sofern noch aus.
3. In der `.env` `RIS_SESSION_PROJECTOR=schatten` und `RIS_SESSION_PROJECTOR_TENANTS=<Kennung>` setzen,
   dann `docker compose up -d worker mandari`. Das Abonnement legt der Worker beim Start an (Zustand
   `schatten`, Beginn am Ende des Journals).
4. Erst danach den Vollbau: `docker compose run --rm --no-deps mandari python manage.py
   ris_projektor_schatten aufbauen --mandant <Kennung> --trocken`, dann ohne `--trocken` (eigener Container,
   nicht im Worker). Läuft der Vollbau vor dem Abonnement, fehlt, was dazwischen geschieht.
5. Vergleich frühestens nach dem nächsten Abgleich des Ingestors (sonst ist der Bestand der ältere Teil).

**Messung (Akzeptanz #536: 0 Abweichungen über 14 Tage):** täglich nach dem Abgleich des Ingestors
`ris_projektor_schatten vergleichen --mandant <Kennung> --json > vergleich-<Datum>.json` und das Ergebnis
(`abweichungen`, je Typ `fehlt`, `ueberzaehlig`, `abweichend`, `felder`) im Issue festhalten. Ausgegeben
werden nur Zahlen, Feldnamen und Kennungen des Bestands. Dazu `mandari_events_lag_seconds{subscription=
"ris.session_projektor"}`, geparkte Ereignisse (Admin „Abonnements“) und
`mandari_ris_projector_events_total{result}` / `mandari_ris_projector_rows_total{type,result}`.

**Abweichungen lesen:** Zeitstempel der Quelle und Rohdaten zählen nicht; leerer Text gilt wie ein fehlender
Wert. Ein Datum und ein Zeitpunkt um Mitternacht desselben Tages gelten als gleich: In bestehenden
Installationen sind die Datumsspalten des Bestands Zeitpunkte (`start_date` einer Mitgliedschaft, `date` einer
Vorlage). Erwartet und erklärbar sind:

- zeitlicher Versatz: Der Ingestor gleicht periodisch ab, der Projektor sofort. Zwischen Änderung in Session
  und nächstem Abgleich ist der Bestand der ältere Teil; der nächste Vergleich nach dem Abgleich zeigt das.
- Änderungen im Django-Admin oder per Shell (außer den Stammdaten des Mandanten), die Session nicht meldet.
- Felder, die der Ingestor anders schreibt als der Spiegel (`hub.ris.uebernahme`): Befund für #537, denn mit
  dem Umschalten schreibt der Projektor sie wie der Spiegel.

Jede andere Abweichung ist ein Befund vor dem Umschalten (fehlendes Ereignis in Session oder Fehler im
Projektor): Kennung aus `beispiele` nehmen, in Session und im Bestand nachsehen.

**Rückweg:** `RIS_SESSION_PROJECTOR=aus`, `docker compose up -d worker mandari`, dann
`python manage.py ris_projektor_schatten loeschen --ja --abonnement`. Der RIS-Bestand ist nie betroffen;
`loeschen` verweigert sich, solange das Abonnement zugestellt wird. Der Eingriff steht im
Sicherheitsprotokoll.

### Abfrage der Volltextsuche (`SEARCH_RANKING`)

Insight und Work suchen mit derselben Abfrage. `v2` (Standard) verlangt alle Wörter, behandelt Straßen
(„Str.“, „Straße“, „Hafenstraße“ und „Hafen-Straße“) gleich, sucht unscharf nur, wenn fast nichts gefunden
wird, und gibt neueren Treffern einen begrenzten Bonus. `v1` ist die bisherige Abfrage.

| Einstellung | Bedeutung |
|---|---|
| `SEARCH_RANKING` | `v2` (Standard) oder `v1` (Rückfall) |
| `SEARCH_RECENCY_WEIGHT` | Aktualitätsbonus: neue Treffer zählen höchstens (1 + Wert)-fach, Standard `1.0`, `0` = aus |
| `SEARCH_MIN_RELEVANCE` | Treffer unter diesem Anteil des besten Werts ihres Index entfallen, Standard `0.05`, `0` = aus |
| `INSIGHT_SEARCH_ABSICHT` | Absicht der Eingabe im Bürgerportal (Gremium, Art, Jahr, Stadtteil), Standard `true`, `false` = aus |

Es gibt keinen neuen Index und keine Neuindizierung. Abbildung, Schattenindizes und Abonnement bleiben
unberührt. **Rückfall:** `SEARCH_RANKING=v1` in der `.env`, dann `docker compose up -d mandari worker`.
**Messen** (nur lesend, gibt nur Zahlen und Aktenzeichen aus):
`docker exec mandari python manage.py suchqualitaet messen --ranking v1 --ranking v2`.

**Komposita und Absicht der Eingabe (Issue #940)** wirken nur zur Suchzeit; Abbildung und Analyzer bleiben, es gibt
nichts neu zu indizieren. Die gepflegte Liste `insight_search/komposita.py` ergänzt Lesarten mit geringerem Gewicht
(„Rad weg“ → „radweg“, „Radweg“ → „Radwegenetz“, „Kreisel“ ↔ „Kreisverkehr“). Im Bürgerportal erkennt
`insight_core/services/search_absicht.py` Gremium und Art als Filter, Jahr und Stadtteil als Gewichtung, sichtbar
über der Liste und einzeln abwählbar (Gremien und Ortsteile aus der eigenen Datenbank, eine Stunde im Cache).
**Rückfall:** `INSIGHT_SEARCH_ABSICHT=false`, dann `docker compose up -d mandari`. **Messen ohne Betrieb:**
Workflow „Suchqualität messen“ (`.github/workflows/suchqualitaet-messung.yml`, von Hand oder per Push auf
`messung/suchqualitaet*`) ruft eine Stichprobe über die öffentliche OParl-Schnittstelle ab, indiziert sie in ein
leeres Elasticsearch und misst den Bewertungssatz mit dem Code von `dev` und dem des Zweigs, dazu Varianten der
Gewichte (`--setze search_ranking.PRAEFIX_BOOST=0.3`). Ab der Abbildung 3 zerlegt zusätzlich der Analyzer die
Komposita der Liste beim Indexieren (nächster Abschnitt); die Lesarten zur Suchzeit bleiben.

### Suchindex in der Abbildung 3: Umbau über Aliasse (Issue #940)

Die Abbildung 3 bringt neue Felder: Zeit, Stand des Vorgangs, Gremium (Kennung und Name), Ort und Stadtteil als
`keyword`, dazu `quelle`, `oeffentlich`, `dokumentart`, `mandant_id` und `wahlperiode` für Inhalte aus Session. Komposita
aus der eigenen Liste zerlegt der Analyzer beim Indexieren („Radwege“ steht dann auch als „Rad“ und „Weg“ im Index);
die Suche selbst zerlegt nicht. Die Abbildung liegt in eigenen Indizes `<index>_v3`, gelesen und geschrieben wird über
einen Alias mit dem bisherigen Namen (`papers` → `papers_v3`). Bis zur Umstellung bleibt alles wie bisher: Die
Live-Indizes heißen `papers` usw. (Abbildung 2), Facetten und erweiterte Absicht sind aus. Nichtöffentliche Inhalte
kommen nie in den Index: Ein Dokument mit `oeffentlich: false` löscht das Abonnement, statt es zu schreiben.

| Einstellung | Bedeutung |
|---|---|
| `SEARCH_INDEX_ABBILDUNG` | Abbildung, die `setup_elasticsearch` für **fehlende** Indizes anlegt: `2` (Standard) oder `3` (dann `<index>_v3` mit Alias). Bestehende Indizes behalten ihre Abbildung |
| `INSIGHT_SEARCH_FACETTEN` | Facetten „Stand“ und „Gremium“ mit Zählern im Bürgerportal, „Stand“ auch in der Recherche von Work; Standard `false`. Wirkt erst, wenn hinter `papers` die Abbildung 3 liegt (eine Minute zwischengespeichert) |
| `INSIGHT_SEARCH_ORTSBAND_FLAECHEN` | Ortsband über Flächen: ohne eindeutige Straße ein Stadtteil aus der Eingabe mit den neuesten Vorgängen, die ihn im Feld `orte` tragen, und „Stadtteil … zuerst“ auch über dieses Feld; Standard `false`. Wirkt erst mit der Abbildung 3 und mit Flächen aus `import_stadtteile` |
| `INSIGHT_SEARCH_ABSICHT_ERWEITERT` | Die Absicht der Eingabe erkennt zusätzlich einen Zeitraum („seit 2024“, „März 2025“, „letztes Jahr“; Filter) und eine Person (Vor- und Nachname mit laufendem Amt; Gewichtung), beides sichtbar und einzeln abwählbar; Standard `false`. Braucht die Abbildung 3 nicht |

Voraussetzung ist `SEARCH_INDEX_SUBSCRIPTION=aktiv`: Nur dann hält das Abonnement `suchindex` den neuen Index nach der
Umstellung aktuell. Sonst verweigert `umstellen` (`--ohne-abonnement` nur für Instanzen, deren Index ohnehin niemand
fortschreibt).

```bash
python manage.py suchindex_umbau status [--json]                # Belegung je Name, weitere Indizes, Größe, Platz, Heap, Bedarf
python manage.py suchindex_umbau aufbauen [--index papers]       # <index>_v3 aus dem Bestand; --kommune <Kennung> zur Probe, --neu
python manage.py suchindex_umbau nachholen                       # Ereignisse seit dem Aufbau, nur in die neuen Indizes
python manage.py suchindex_umbau vergleichen [--json] [--streng] # Zahlen je Index und Kommune, Stichprobe (200) mit Feldern
python manage.py suchindex_umbau umstellen --ja                  # Namen auf v3 in einem _aliases-Aufruf, davor und danach nachholen
python manage.py suchindex_umbau zurueck --ja                    # Namen zurück auf v2, nachholen, was dort seit dem Wechsel fehlt
python manage.py suchindex_umbau loeschen --version 2 --ja       # Indizes einer Abbildung entfernen (nie die live gestellten)
```

`umstellen`, `zurueck` und `loeschen` stehen vor dem Eingriff im Sicherheitsprotokoll (`suchindex_umbau_*`).

**Was während des Umbaus geschrieben wird, geht nicht verloren.** Der Aufbau merkt sich die höchste Folgenummer vor
dem Lesen (`_meta.stand` im neuen Index). `nachholen` stellt die Ereignisse danach noch einmal zu, nur in die neuen
Indizes und mit `external_gte`. Das Abonnement schreibt währenddessen weiter nur die Live-Indizes und hängt an keinem
zweiten Ziel: Ein Fehler im neuen Index hält die Live-Suche nicht an. Das Journal hält die Ereignisse 90 Tage. Steht der
Stand eines Aufbaus nicht mehr darin, brechen `nachholen` und `umstellen` ab, und es braucht einen neuen Aufbau
(`aufbauen --neu`). Lehnt Elasticsearch Dokumente ab (Log „Suchindex: Dokument abgelehnt“), bleibt der Stand stehen:
Ein Aufbau gilt dann als unvollständig und lässt sich nicht umstellen (Ursache beheben, `aufbauen --neu`), `nachholen`
bricht ab und stellt beim nächsten Aufruf dieselben Ereignisse noch einmal zu. Aufbauen, Umstellen, Rückweg und Löschen
legen Indizes nie gleichzeitig an oder um (Sperre in PostgreSQL); ein zweiter Aufruf bricht ab und lässt sich danach
wiederholen. Einen Index, der gerade aufgebaut wird (`aufbau=laeuft` in `status`), ersetzen `aufbauen --neu` und
`loeschen` nicht. Bleibt er nach einem abgebrochenen Lauf auf „laeuft“ stehen, geht es mit `--abgebrochen` weiter.

**Ablauf in Produktion** (Eintrag im Betriebskalender, außerhalb der Hauptlast):

1. Speicher messen: `docker compose exec mandari python manage.py suchindex_umbau status`. Der Bedarf ist die Größe der
   heutigen Indizes mal 1,3 (neue Felder, Komposita); während des Umbaus liegen alte und neue Indizes nebeneinander,
   nach der ersten Umstellung dazu der Klon des alten Index (harte Links, wächst erst mit Änderungen). Der Befehl warnt,
   wenn der Bedarf über 80 % des freien Platzes liegt. Dann vorher die Grenzen von Elasticsearch anheben: Platte bzw.
   Volume (die Wasserzeichen `cluster.routing.allocation.disk.watermark.*` sperren ab 85/90/95 % Belegung), Heap
   (`ES_JAVA_OPTS`, höchstens die Hälfte des Speichers des Containers) und die Speichergrenze des Containers.
2. Image mit dieser Version ausrollen. `setup_elasticsearch` beim Start lässt die bestehenden Indizes in Abbildung 2.
3. Wer Stadtteile über Flächen will (Feld `orte`, Ortsband über Flächen): vorher je Kommune
   `docker compose exec mandari python manage.py import_stadtteile --body <slug>` (zuerst mit `--probelauf`; fragt
   Overpass, mit `--all` fünf Sekunden Pause je Kommune). Ohne Flächen bleibt das Feld bei den Stadtteilen aus Titel
   und Bezirksgremium. Kommen Flächen erst nach der Umstellung, bekommen die Vorgänge sie mit ihrer nächsten Änderung
   oder mit `reindex_elasticsearch --index papers`. Danach aufbauen, als eigener Prozess:
   `docker compose run --rm --no-deps mandari python manage.py suchindex_umbau aufbauen`.
   Zur Probe zuerst eine Kommune (`aufbauen --kommune <Kennung>`); ein Teilaufbau lässt sich nicht umstellen, danach
   `aufbauen --neu`.
4. `nachholen`, dann `vergleichen`. Erwartet: gleiche Zahlen je Index und Kommune, in der Stichprobe nichts fehlend und
   nichts abweichend (Felder, die nur die Abbildung 3 kennt, und Zeitstempel der Quelle zählen nicht). „älter“ heißt:
   Der neue Index hinkt hinterher, noch einmal `nachholen`.
5. `suchindex_umbau umstellen --ja`. Beim ersten Mal heißt der alte Index wie der Alias: Er wird schreibgesperrt (das
   Abonnement wartet, die Suche liest weiter), nach `<index>_v2` geklont und im selben `_aliases`-Aufruf entfernt
   (`remove_index`), in dem der Alias entsteht (`add`). Danach holt der Befehl nach, was das Abonnement um den Wechsel
   herum schrieb. Das Abonnement erkennt die neue Abbildung ab dem nächsten Batch, die Suche nach höchstens einer
   Minute. Scheitert der Aufruf, bleibt alles wie vorher (Sperre gelöst, Klon entfernt); dann wiederholen. Scheitert
   erst das Nachholen danach, gilt der Wechsel schon: `status` nennt den ausstehenden Nachlauf (`_meta.nachlauf_ab`),
   ein erneutes `umstellen` oder `nachholen` schließt ihn ab.
6. Prüfen: Stichproben in der Suche (etwa „Radwege“ findet auch Vorgänge, in denen nur „Radweg“ steht),
   `vergleichen` (jetzt gegen `<index>_v2`), Rückstand des Abonnements. Dann `INSIGHT_SEARCH_FACETTEN=true` und
   `INSIGHT_SEARCH_ABSICHT_ERWEITERT=true` in die `.env` (mit Flächen auch `INSIGHT_SEARCH_ORTSBAND_FLAECHEN=true`),
   `docker compose up -d mandari`. Für Neuinstallationen `SEARCH_INDEX_ABBILDUNG=3`.
7. Nach einer Woche ohne Rückweg: `suchindex_umbau loeschen --version 2 --ja`.

**Rückweg:** `suchindex_umbau zurueck --ja` legt die Namen wieder auf `<index>_v2` und holt nach, was dort seit dem
Wechsel fehlt (ab `_meta.abgeloest_bei`, dem Cursor des Abonnements beim Wechsel), nur auf einen ganzen, fertigen
Bestand (kein Teilaufbau mit `--kommune`); einen ausstehenden Nachlauf schließt ein erneuter Aufruf ab. Die Facetten
schalten sich mit der Abbildung 2 selbst ab; `INSIGHT_SEARCH_FACETTEN` trotzdem auf `false` setzen. Ein späteres
`umstellen` holt in `<index>_v3` ab dem Rückweg nach. **Messen ohne Betrieb:** Der Workflow „Suchqualität messen“
baut den Zweig in beiden Abbildungen (`<index>_v2` und `<index>_v3` hinter dem Alias) und misst den Bewertungssatz
sowie Anfragen nach Komposita (`komposita_gefunden_prozent`).

### Vektorsuche und hybride Suche (`VEKTORSUCHE`, `SUCHE_HYBRID`)

Die Suche findet neben Wörtern auch die Bedeutung: „Radwege an Schulen“ findet „Sichere Schulwege für den
Fahrradverkehr“. Vorgänge, Sitzungen, öffentliche Tagesordnungspunkte (je Punkt ein Abschnitt mit Sitzung, Gremium
und Vorlage) und der Text der Texterkennung der Dateien (vollständig) stehen in Abschnitten mit je einem Vektor in
PostgreSQL (pgvector); Bürgerportal und Recherche in Work mischen die Treffer nach Bedeutung per Rangfusion zu den
Wörtern (ein Tagesordnungspunkt zeigt seine Sitzung und springt zu ihm), an Vorgängen stehen „Ähnliche Vorgänge“
(dazu ähnliche Tagesordnungspunkte ohne Vorlage), der KI-Assistent hat die Werkzeuge
`fundstellen_nach_bedeutung` und `aehnliche_vorgaenge`. Entscheidung und Messung:
[docs/adr/20261203-vektorsuche.md](docs/adr/20261203-vektorsuche.md).

| Einstellung | Bedeutung |
|---|---|
| `POSTGRES_IMAGE` | `ghcr.io/mandarioss/mandari-postgres:16-pgvector0.8.7`: dasselbe PostgreSQL 16 auf Alpine mit pgvector (`deploy/postgres`); Standard bleibt `postgres:16-alpine` |
| `VEKTORSUCHE` | `aus` (Standard) oder `aktiv`: Abonnement `vektorindex` hält Abschnitte und Vektoren aktuell |
| `SUCHE_HYBRID` | `aus` (Standard) oder `aktiv`: Suche nach Bedeutung in Bürgerportal, Work und KI-Assistent. Für die Kommune eines freigeschalteten Kommunenportals entscheidet dessen Schalter ([docs/KOMMUNENPORTAL.md](docs/KOMMUNENPORTAL.md), Abschnitt 5) |
| `VEKTOR_LOKAL_URL` | eigener Einbettungsdienst, etwa `http://einbettung:80/v1` (Profil `vektor`); bettet die Suchanfragen ein |
| `VEKTOR_DOKUMENTE` | `lokal` (Standard) oder `anbieter`: Dokumente über den KI-Anbieter des Bürgerportals (nur öffentliche Daten) |
| `VEKTOR_ANBIETER_MODELL` | Kennung des Einbettungsmodells beim Anbieter wie auf Hugging Face, Standard `BAAI/bge-m3` (Hetzner lehnt `bge-m3` mit 401 ab) |
| `VEKTOR_MODELL`, `VEKTOR_DIMENSIONEN` | Modell der gespeicherten Vektoren (`bge-m3`, `1024`); ein Wechsel bettet alles neu ein |
| `SUCHE_HYBRID_GEWICHT` | Gewicht der Bedeutung in der Rangfusion, Standard `1.0` |
| `COMPOSE_PROFILES=vektor` | startet den Dienst `einbettung` (text-embeddings-inference mit bge-m3 auf dem Prozessor) |

Suchanfragen verlassen den Betrieb nie: Sie bettet nur der eigene Dienst ein. Dokumente des Ratsinformationssystems
sind öffentlich und dürfen über den KI-Anbieter laufen (`VEKTOR_DOKUMENTE=anbieter`: Schlüssel und Adresse aus den
KI-Einstellungen, Host in `KI_ERLAUBTE_HOSTS`); für die Erstbefüllung ist das Stunden statt Monate. Die Schalter „KI in
Work“ und „KI im Bürgerportal“ gelten nur den Funktionen für Menschen und dürfen dafür aus bleiben.

**Platz und Speicher:** je Abschnitt rund 3,4 KB auf der Platte (Vektor als `halfvec`, Vorzeichen-Bits, HNSW-Index
über die Bits), ein Abschnitt je rund 1.000 Zeichen Text. Vorher schätzen:
`SELECT sum(least(length(text_content), 5000000)) / 1000 AS abschnitte FROM oparl_files WHERE NOT deleted AND
text_extraction_status = 'completed' AND text_content IS NOT NULL;` (ohne die letzte Bedingung zählt `least` leere
Texte mit 5 Mio. Zeichen; dazu ein Abschnitt je Vorgang, Sitzung und öffentlichem Tagesordnungspunkt:
`SELECT count(*) FROM oparl_agenda_items WHERE public AND NOT deleted;`). Der Index über die Bits
(rund 0,4 KB je Abschnitt) sollte in den Arbeitsspeicher von PostgreSQL passen. Der Dienst `einbettung` braucht
rund 2,6 GB Arbeitsspeicher (`EINBETTUNG_MEM_LIMIT`, Standard 4g) und 2 Kerne (`EINBETTUNG_CPUS`). Der Speicher hängt
an der Stapelgröße `EINBETTUNG_MAX_BATCH_TOKENS` (Standard 2048): Mit 16384 überschritt der Dienst in Produktion
4 GB und wurde beendet (OOM).

**Einschalten:**

1. Image wechseln: `POSTGRES_IMAGE=ghcr.io/mandarioss/mandari-postgres:16-pgvector0.8.7` in die `.env`,
   `docker compose up -d postgres` (startet nur die Datenbank neu, Sekunden; Datenverzeichnis und Sortierung
   bleiben, weil beide Images Alpine sind), dann `docker compose run --rm mandari python manage.py vektorindex
   einrichten` (Erweiterung, Spalten, Index; dasselbe macht die Migration, wenn pgvector beim Migrieren schon da ist).
2. Einbettungsdienst: `COMPOSE_PROFILES=vektor` (mit anderen Profilen kommagetrennt) und
   `VEKTOR_LOKAL_URL=http://einbettung:80/v1`, `docker compose up -d einbettung` (lädt beim ersten Start das Modell,
   2,3 GB), danach `manage.py vektorindex pruefen`. Für die Dokumente optional `VEKTOR_DOKUMENTE=anbieter`.
3. `VEKTORSUCHE=aktiv`, Anwendung und Worker neu starten. Das Abonnement beginnt am Ende des Journals. Es gleicht
   erst ab (Abschnitte schreiben und löschen) und bettet dann ein; ist der Dienst gerade nicht erreichbar, wartet die
   Zustellung, fehlt er oder lehnt er ab, bleiben Abschnitte ausstehend, und der Zeitplan `vektorindex_nachholen`
   (alle 15 Minuten, höchstens 200 Objekte) holt sie nach.
4. Bestand: als eigener Prozess (nicht im Worker) `manage.py vektorindex aufbauen` (schreibt nur Abschnitte, ohne
   Einbettung; Vorgänge, Sitzungen, Tagesordnungspunkte `tops`, Dateien) und danach `manage.py vektorindex einbetten
   --parallel 4`. Beides lässt sich abbrechen und neu starten; `vektorindex status` zeigt Fortschritt und Platz.
   Meldet der Anbieter seine Ratengrenze (429), wartet `einbetten` und versucht den Stapel erneut; mehr Stränge
   bringen dann nichts (Hetzner: mit vier Strängen rund 130 Abschnitte je Sekunde).
   Eine Instanz, die Abschnitte vor den eigenen Abschnitten der Tagesordnungspunkte gebaut hat (Test, Staging):
   `vektorindex aufbauen --index meetings --index tops`, dann `einbetten` (die Sitzungen verlieren ihre alten
   Abschnitte mit der Tagesordnung, ihre Kopfzeile behält den Vektor). `aufbauen --index tops` entfernt auch
   Abschnitte von Punkten, die inzwischen nichtöffentlich, gelöscht oder ohne Namen sind.
5. Messen: `manage.py suchqualitaet bedeutung` (Pflichtfälle, nur Wörter gegen hybrid, unabhängig vom Schalter)
   und `manage.py suchqualitaet messen` (wörtlicher Satz). Erst wenn hybrid bei den Pflichtfällen deutlich vorn
   liegt und der wörtliche Satz nicht schlechter wird: `SUCHE_HYBRID=aktiv`, Anwendung neu starten.

**Eigener Index für eine Kommune:** `manage.py vektorindex einrichten --kommune <BODY-UUID>` legt einen Teilindex nur über
ihre Abschnitte an, im laufenden Betrieb (`CREATE INDEX CONCURRENTLY`). Er lohnt sich für Kommunen mit gebuchtem Portal,
sobald sie einige tausend Abschnitte haben: Eine Suche in ihrem Bestand liest dann nicht mehr alle ihre Abschnitte und
geht auch nicht durch die der anderen. PostgreSQL wählt ihn selbst; Platz rund 0,4 KB je Abschnitt. Der Befehl nennt den
Namen, `DROP INDEX CONCURRENTLY <Name>` entfernt ihn.

**Rückweg:** `SUCHE_HYBRID=aus` und Neustart (Suche wie vorher, sofort). Freigeschaltete Kommunenportale folgen dem nicht:
Im Admin unter „Kommunenportale“ bei jedem zusätzlich „Suche nach Bedeutung“ ausschalten; das wirkt mit dem Speichern. Ganz
zurück: `VEKTORSUCHE=aus`, Abonnement im Admin entfernen, `TRUNCATE suche_abschnitt` gibt den Platz frei; das Image kann bleiben (pgvector schadet nicht)
oder mit `POSTGRES_IMAGE=postgres:16-alpine` zurück, nachdem die Spalten mit `ALTER TABLE suche_abschnitt DROP COLUMN
bits, DROP COLUMN vektor` und `DROP EXTENSION vector` entfernt sind.

**Sicherung:** Die tägliche Sicherung und die Sicherung vor jedem Deploy (`deploy.sh`) lassen die Daten von
`suche_abschnitt` aus (abgeleitet, sonst einige Gigabyte je Dump); nach einer Wiederherstellung Schritt 4. Der Backup-Stack braucht dann dasselbe Image wie die Datenbank
(`BACKUP_POSTGRES_IMAGE` in `deploy/backup/.env`), sonst scheitert der Wiederherstellungstest an der Erweiterung.

### Standardtexte je Kommune (Issue #1824)

Vorlagen einer Stadt folgen festen Formularen („Beschlussvorschlag“, „Auskunft erteilt“, „Relevanz für
Querschnittsthemen: Demographie, Gleichstellung, Inklusion, Klimaschutz, Migration“, die Unterschrift des
Oberbürgermeisters). Diese Zeilen machen jedes Dokument zum Treffer für „Klimaschutz“ oder den Namen des
Oberbürgermeisters. Für eine Kommune gelernt, fallen sie vor dem Suchindex (Volltext, Vorschau des Vorgangs), den
Abschnitten der Vektorsuche und den Fundstellen der KI-Recherche aus dem Text, in der Anwendung wie im Ingestor
(`mandari_dokumente.standardtexte`, Tabelle `suche_standardtext`). Ohne gelernte Zeilen bleibt alles wie bisher.

```bash
# Erst ansehen, was gelernt würde (neueste 5000 Dokumente, Zeilen in ≥ 5 % und ≥ 30 Dokumenten)
docker compose run --rm web python manage.py standardtexte lernen --kommune <BODY-UUID> --trocken
# Speichern, danach den Index der Kommune neu aufbauen
docker compose run --rm web python manage.py standardtexte lernen --kommune <BODY-UUID>
docker compose run --rm web python manage.py reindex_elasticsearch --body <BODY-UUID>
docker compose run --rm web python manage.py vektorindex aufbauen --kommune <BODY-UUID>   # nur mit Vektorsuche
# Übersicht und Rücknahme (danach ebenfalls neu aufbauen)
docker compose run --rm web python manage.py standardtexte zeigen [--kommune <BODY-UUID>]
docker compose run --rm web python manage.py standardtexte vergessen --kommune <BODY-UUID>
```

Nie gelernt werden Zeilen, die eine Fraktion, Partei oder Gruppe nennen (auch „Ratsfraktion“, „Wählergruppe“): Wer
einen Antrag stellt, bleibt auffindbar. Ebenso Zeilen mit einem Wert, etwa Abstimmungsergebnisse („einstimmig
angenommen“), Beträge („Gesamtkosten: 1.250.000 €“) und Bezüge auf andere Vorlagen. Die Prüfung auf Angaben zu
Privatpersonen (Issue #1560) sieht den Text vor dem Entfernen. Laufende Prozesse laden die Zeilen einer Kommune
spätestens nach fünf Minuten neu. Prüfung an 1.496 Münster-Dokumenten: 68 Zeilen, 1,8 % des Texts; „Klimaschutz“ trifft 103 statt 206 Dokumente, „Beschlussvorschlag“
62 statt 484, Fachbegriffe wie „Radverkehr“ oder „Kita“ unverändert.

### Benachrichtigungen als Abonnement

Benachrichtigungen entstehen künftig aus Ereignissen der Datendrehscheibe statt in der Anfrage
(Issue #529). Umgestellt sind Aufgaben (`work.task.assigned`, `work.task.completed`,
`work.task.commented`), Dokumente (`work.document.commented`, `work.document.assigned`,
`work.document.approval_requested`, `work.document.approval_decided`, `work.document.shared`), Beitritte
(`work.membership.joined`: Hinweis an die Freigebenden) und Support-Tickets
(`work.support_ticket.status_changed`, `work.support_ticket.replied`, auch aus dem Admin). Die Zugangs-Mail an
die neue Person geht weiter aus der Anfrage, ebenso der automatische Abschluss gelöster Tickets (ohnehin ein
Auftrag).

Dazu kommen die Fraktionssitzungen: Einladung und aktualisierte Einladung aus „Einladen“ bzw. der Freigabe nach dem
geplanten Versandzeitpunkt (`work.factionmeeting.invited`), „Offene erinnern“ (`work.factionmeeting.rsvp_reminded`),
Änderungen durch die Sitzungsreihe (`work.factionmeeting.rescheduled`), das genehmigte Protokoll
(`work.factionmeeting.protocol_approved`) und TOP-Vorschläge (`work.factionagendaitem.proposed`,
`work.factionagendaitem.proposal_decided`). Einladung und Erinnerung reiht das Abonnement als eigenen Auftrag ein
(`fraktionssitzung_einladen_task`, `fraktionssitzung_offene_erinnern_task`, Warteschlange `default`); er versendet
wie bisher je Person (mit Tagesordnung und Kalenderdatei) und vermerkt das Ergebnis an der Teilnahme. Die
Oberfläche meldet dann „Die Einladungen werden jetzt versendet“ bzw. nach der Freigabe „Versand gestartet“, das
Ergebnis steht kurz danach im Versandergebnis. Jede Teilnahme merkt sich die Fassung der Einladung (ICS-SEQUENCE der
Sitzung), die zuletzt an sie ging (Feld `invitation_mailed_sequence`): Wer die aktuelle Fassung schon hat, bekommt
sie nicht noch einmal; eine neuere, noch nicht zugestellte Fassung geht immer raus, auch wenn der Auftrag einer
früheren Aktualisierung die Person erst nach der späteren Änderung anschreibt. Teilnahmen, die ihre Einladung vor
diesem Feld bekamen, zählen wie bisher nach dem Zeitpunkt des Versands. Jede Mail trägt einen Idempotenzschlüssel je
Teilnahme und Fassung; die Wiederholung eines Auftrags nach einer Aktualisierung verschickt also die neue Fassung,
statt sie im Postausgang als schon verschickt zu übergehen. Vertretungen bekommen den Hinweis zur Einladung und zum genehmigten Protokoll wie
bisher als Mail „[Vertretung] …“, einmal je Ereignis. Ändert die Reihe Tag oder Beginn einer Sitzung, bittet der
Hinweis immer, die Zu- oder Absage zu prüfen. Die Testmail der Einladung bleibt in der
Anfrage (`sofort`), der geplante Einladungslauf und die Erinnerungen vor der Sitzung sind ohnehin Aufträge.
Im Schatten schreibt die Anfrage das Ereignis der Fraktionssitzungen erst nach dem bisherigen Weg, mit dem
Zeitpunkt davor: Ein Worker, der beim Umschalten schon `aktiv` liest, findet die Mails in derselben Fassung und die
Hinweise als seit dem Ereignis versendet und schickt nichts doppelt, auch nicht an Vertretungen. Im Schatten selbst
geht keine Mail aus dem Abonnement raus. Scheitert der Auftrag als Ganzes (etwa die Tagesordnung als PDF), steht der
Grund im Versandergebnis je Person; der Auftrag wird wie jeder andere wiederholt. Die Anmeldung im Opt-out-Modus
macht beim Erstversand erst der Auftrag; bis dahin steht an der Sitzung der Merker
`invitation_registration_pending`. Scheitert der Auftrag und lädt danach jemand erneut ein (die Sitzung steht schon auf
„eingeladen“, also als Aktualisierung), holt diese die Anmeldung nach, wie sie der Erstversand gemacht hätte, auch
nach dem Rückweg auf `aus`; gespeicherte Zu- und Absagen bleiben. Lief der Erstversand im Opt-in-Modus oder ohne Zu-
und Absagen, steht kein Merker, und ein späterer Wechsel meldet niemanden an.

**Update einer Installation, die schon auf `aktiv` steht:** Die neuen Ereignistypen kennt erst der neue Worker;
ein alter Worker überspringt sie, und die Einladungen dazu gingen nicht raus. Deshalb beim Update mit diesen
Ereignissen **erst den Worker, dann die Anwendung** neu starten. Mit `aus` oder `schatten` ist die Reihenfolge
egal (im Schatten fehlen sonst nur Vergleiche).

Das
Abonnement `benachrichtigung` (Worker, Rolle `dispatch`, Warteschlange `default`) legt daraus die
Benachrichtigungen an – eine je Ereignis und Empfänger – und reiht die Mail mit demselben
Idempotenzschlüssel als Auftrag ein (Warteschlange `mail`). Passt `work.benachrichtigung` zu `MAIL_QUEUE`,
legt dieser Auftrag die Mail in den Postausgang (siehe „Mailversand als Auftrag“), sonst versendet er sie
selbst. Ein Schalter gilt für alle umgestellten Ereignisse.

| `WORK_NOTIFICATION_SUBSCRIPTION` | Bedeutung |
|---|---|
| `aus` (Standard) | wie bisher: Benachrichtigung und Mail entstehen in der Anfrage, keine Ereignisse |
| `schatten` | zusätzlich Ereignisse; das Abonnement legt nichts an, sondern vergleicht mit dem bisherigen Weg (`mandari_notification_subscription_total{result="gleich"\|"fehlt"}`) |
| `aktiv` | nur noch über das Abonnement; Änderung und Ereignis sind atomar |

**Einschalten in Stufen:** Zuerst müssen Aufträge im Worker laufen: Steht `TASKS_BACKEND` noch auf dem
Standard (`immediate`), erst wie unter „Umschalten der Aufträge“ auf `journal` umstellen und einige Tage
beobachten. Dann `schatten` setzen, Anwendung und Worker neu starten, einige Tage beobachten
(`result="fehlt"` bleibt bei null, `mandari_events_lag_seconds{subscription="benachrichtigung"}` klein).
Dann umschalten: im Admin („Ereignistechnik → Abonnements“) `benachrichtigung` pausieren und
„Fortsetzen (aktiv)“ (der Schalter allein ändert den Zustand in der Datenbank nicht), danach
`WORK_NOTIFICATION_SUBSCRIPTION=aktiv` setzen und **erst den Worker, dann die Anwendung** neu starten
(`docker compose up -d worker` vor `docker compose up -d mandari`). Doppelte Benachrichtigungen entstehen
dabei nicht: Das aktive Abonnement überspringt, was der bisherige Weg kurz zuvor schon angelegt hat. Liest
der Worker schon `aktiv`, arbeitet er auch dann wie aktiv, wenn das Abonnement in der Datenbank noch auf
`schatten` steht. Eine Lücke entsteht nur, wenn die Anwendung schon `aktiv` liest (kein Weg in der
Anfrage mehr), der Worker aber noch `schatten` – daher die Reihenfolge der Neustarts.

Voraussetzung: Sequenzierer und Zustellung laufen (Worker) und `TASKS_BACKEND=journal`; ohne startet die
Anwendung mit `schatten` oder `aktiv` nicht (sonst liefe der Mailversand in der Transaktion der Zustellung).

**Rückweg:** `aus` und Neustart; Benachrichtigungen entstehen wieder in der Anfrage. Ereignisse, die das
Abonnement noch nicht zugestellt hat, bleiben im Journal liegen (ohne Benachrichtigung); vor dem
Umschalten deshalb warten, bis der Rückstand des Abonnements null ist.

### Mails von Session und Bürgerportal als Abonnement (Issue #529)

Zwei weitere Schalter nach demselben Muster, je für sich umschaltbar. Die Fachfunktion meldet ein Ereignis mit
Kennungen (nie Namen, Adressen oder Texte), das Abonnement (Worker, Rolle `dispatch`, Warteschlange `default`)
reiht je Ereignis einen Auftrag ein (Warteschlange `mail`), der den Stand frisch lädt und die Mail versendet; jede
Mail trägt einen Idempotenzschlüssel für den Postausgang (`MAIL_QUEUE`). Ablauf im Code:
`apps/common/mail/ereignisse.py`.

| Schalter | Abonnement | Mails |
|---|---|---|
| `SESSION_NOTIFICATION_SUBSCRIPTION` | `session.benachrichtigung` | Vorlagen-Freigabelauf: zur Freigabe vorgelegt, zurückgewiesen (Freigabelauf oder Mitzeichnungsstation) |
| `INSIGHT_NOTIFICATION_SUBSCRIPTION` | `insight.benachrichtigung` | Ratsfragen (Bitte um Bestätigung, Moderation, freigeschaltet, Antwort, Erinnerung aus dem Admin), Bestätigung der Insight- und Beschluss-Abos, neuer Umsetzungsstand an die Abos; das Kontaktformular als Auftrag ohne Ereignis |

| Stand | Bedeutung |
|---|---|
| `aus` (Standard) | wie bisher: die Mail geht aus der Anfrage, keine Ereignisse, das Abonnement ist nicht registriert |
| `schatten` | die Mail wie bisher aus der Anfrage, dazu das Ereignis mit dem Vermerk `sent_in_request`; das Abonnement prüft nur, ob es den Bezug findet (`mandari_mail_subscription_total{result="gleich"\|"fehlt"}`), und versendet nichts |
| `aktiv` | nur das Ereignis, in derselben Transaktion wie die Änderung; die Mail aus dem Abonnement |

Bewusst weiter in der Anfrage: die Ladung samt Erinnerungen und die Einladung in den Sitzungsdienst (Session).

**Ohne Doppel und ohne Lücke:** Ob die Anfrage schon versendet hat, steht im Ereignis selbst (`sent_in_request`),
nicht im Schalter des Workers: Was die Anwendung mit `aktiv` meldet, versendet das Abonnement auch, wenn der
Worker noch `schatten` liest; was sie mit `schatten` meldet, nie. Solange der Worker das Abonnement noch nicht
angelegt hat (Zeile in „Ereignistechnik → Abonnements“) oder solange es dort pausiert ist, versendet die
Anwendung trotz `aktiv` selbst und meldet das Ereignis mit Vermerk; ein neues Abonnement beginnt am Ende des
Journals. Lässt sich das Ereignis nicht schreiben, versendet die Anfrage ebenfalls selbst (Log-Eintrag „nicht
geschrieben, Versand aus der Anfrage“). Je Ereignis entsteht höchstens ein Auftrag. Ist eine Adresse gerade nicht
zu entschlüsseln (Tresor), scheitert der Auftrag und wird wiederholt (höchstens acht Versuche, dann „tot“ im Admin
„Aufträge“); im Schatten zählt der Vergleich das nur (`result="unlesbar"`).

**Einschalten:** Voraussetzungen `TASKS_BACKEND=journal` (sonst startet die Anwendung mit `schatten` oder `aktiv`
nicht) und für `aktiv` ein `MAIL_QUEUE`, das die Mailarten des Moduls abdeckt (Session `session.vorlage`,
Bürgerportal `insight.fragen`, `insight.abo`, `insight.beschluss`, `insight.kontakt`; etwa `session.*,insight.*`
oder `*`), sonst startet die Anwendung mit `aktiv` nicht: Erst der Postausgang nimmt eine Mail bei einer
Wiederholung des Auftrags nur einmal an. `schatten` setzen, Worker und Anwendung neu starten, einige Tage
beobachten (`result="fehlt"` und `result="unlesbar"` bleiben klein,
`mandari_events_lag_seconds{subscription="session.benachrichtigung"}` bzw.
`{subscription="insight.benachrichtigung"}` klein). Dann `aktiv` setzen und **erst den Worker, dann die
Anwendung** neu starten. Doppel oder verlorene Mails entstehen in keiner Reihenfolge; steht aber die Anwendung
schon auf `aktiv`, während ein Worker mit `aus` läuft und die Zeile des Abonnements von früher noch steht, bleiben
die Mails bis zum Neustart des Workers liegen. Dasselbe gilt beim Wiedereinschalten nach einem Rückweg.

**Rückweg:** zuerst die Anwendung auf `schatten` (oder `aus`) stellen und neu starten. Den Worker weiterlaufen lassen,
bis das Abonnement alles zugestellt hat, dann erst ihn umstellen. Dazu einige Minuten warten: Der Rückstand
(`mandari_events_lag_seconds`) zählt nur Ereignisse, die der Sequenzierer schon nummeriert hat, die zuletzt
gemeldeten noch nicht. Danach muss der Rückstand von `session.benachrichtigung` bzw. `insight.benachrichtigung` null
sein, und `python manage.py events_dispatch --list` darf für das Abonnement keine wiederholten, blockierten oder
toten Ereignisse zeigen (geparkte sieht der Rückstand nicht, die Zustellung ist über sie schon hinweg): geparkte mit
`events_dispatch --retry-parked <ID>` zustellen und erneut prüfen, nur bewusst mit `--discard-parked <ID>` verwerfen
(dann fehlt diese Mail). Mit `aus` ist das Abonnement nicht registriert; noch nicht zugestellte oder geparkte
Ereignisse blieben sonst bis zum nächsten Einschalten liegen. Schon eingereihte Aufträge (Warteschlange `mail`)
laufen auch danach weiter.

### Nachfolger der Texterkennung

Neuer Text einer Anlage (`ris.file.text_extracted`, vom OCR-Worker des Ingestors oder vom Auftrag
`file.extract_text`) erreicht seine Nachfolger über Abonnements der Datendrehscheibe (Issue #919, ADR
Dokumentkette, Abschnitt 9). Beide laufen im Worker (Rolle `dispatch`, Warteschlange `default`), transaktional und
ohne Aufrufe nach außen.

| Schalter | Abonnement | `aktiv` |
|---|---|---|
| `GEOREF_SUBSCRIPTION` | `insight.verortung` | Der Vorgang geht zurück auf `pending`, sofern ihn der automatische Lauf verortet hat (nie bei Ergebnissen der KI), und mit `TASKS_BACKEND=journal` reiht es den Auftrag `verortung_vorgang` ein. Ohne Journal verortet der Zeitplan `verortung_automatisch` beim nächsten Lauf. |
| `SUMMARY_SUBSCRIPTION` | `insight.zusammenfassung` | Die KI-Zusammenfassung des Vorgangs wird verworfen, nicht neu erzeugt; eine neue entsteht wie bisher erst auf Abruf. |

`aus` (Standard) registriert nichts, `schatten` zählt nur (`mandari_georef_subscription_total`,
`mandari_summary_subscription_total`). **Einschalten:** `schatten` setzen, Worker neu starten
(`docker compose up -d worker`), einige Tage die Zähler und `mandari_events_lag_seconds` ansehen. Dann im Admin
(„Ereignistechnik → Abonnements“) das Abonnement pausieren und „Fortsetzen (aktiv)“, danach `aktiv` setzen und den
Worker neu starten. Ein neues Abonnement beginnt am Ende des Journals; älterer Text bleibt beim Zeitplan.
**Rückweg:** `aus` und Neustart des Workers; Verortung und Zusammenfassung arbeiten dann wie vorher.

Die Zusammenfassung selbst lädt keine Dokumente mehr und erkennt keinen Text. Fehlt der Text, weil die Erkennung
einer Anlage aussteht, zeigt die Vorgangsseite einen Hinweis; mit `TASKS_BACKEND=journal` und
`TEXT_EXTRACTION_RUNNER=worker` reiht sie dafür bis zu drei Aufträge `file.extract_text` mit Vorrang ein, und zwar
für Anlagen mit abgelegtem Inhalt (der Auftrag liest nur aus der Ablage; die übrigen holt zuerst der Abruf).

### Antragstellende Fraktionen (Issue #1138)

Das Abonnement `insight.urheber` ermittelt nach jeder neuen oder geänderten Vorlage und nach neuem Text ihrer Anlagen,
welche Fraktion(en) sie gestellt haben (`URHEBER_SUBSCRIPTION`, Standard `aktiv`; `schatten` zählt nur, `aus`
registriert nichts). Es schreibt nur die eigenen Tabellen `insight_vorgang_urheber` und `insight_vorgang_urheber_stand`.
Ein neues Abonnement beginnt am Ende des Journals; den Bestand bearbeitet einmalig nach dem Deploy:

```bash
# Probe ohne Speichern (zählt je Weg)
docker compose exec -T mandari python manage.py vorgang_urheber_ermitteln --probe --kommune <slug>
# Bestandslauf, gedrosselt, setzt nach Abbruch fort
docker compose exec -d mandari python manage.py vorgang_urheber_ermitteln --stapel 500 --pause 1
```

Kommunen ohne Fraktionsmitgliedschaften in OParl bekommen eine gepflegte Liste (Admin „Fraktionszugehörigkeiten“ oder
`manage.py fraktionszugehoerigkeiten_import <csv>`; Startdaten Münster unter `mandari/insight_core/fraktionslisten/`). Danach die
Kommune neu ermitteln: `vorgang_urheber_ermitteln --kommune <slug> --alle`.

### Bearbeitungsstand der Ratsanträge (Issue #2024)

Das Abonnement `insight.bearbeitungsstand` liest den Bericht der Verwaltung zum Bearbeitungsstand der Ratsanträge,
sobald sein Text erkannt ist, und schreibt nur die eigene Tabelle `insight_bearbeitungsstand`. Einen Schalter gibt es
nicht; ohne solche Berichte bleibt es ohne Wirkung. Berichte, die vor dem Update vorlagen, liest einmalig:

```bash
docker compose exec -T mandari python manage.py bearbeitungsstand_einlesen --probe   # nur zählen
docker compose exec -T mandari python manage.py bearbeitungsstand_einlesen
```

Der Lauf dauert Sekunden und lässt sich wiederholen, etwa nach einer Änderung der Leseregel. Was der Bericht liefert
und welche Kommunen lesbar sind, steht in [docs/INSIGHT.md](docs/INSIGHT.md), Abschnitt 6.

### Ergebnisse aus Beschlussdateien (Issue #2041)

Quellen mit more! rubin (`*.gremien.info`, etwa Darmstadt, dazu der Regionalverband Ruhr) nennen das Ergebnis eines
Tagesordnungspunkts nur in der Beschlussdatei, Herzogenrath (ALLRIS) teils nur im Beschlusstext. Der Ingestor liest es bei jedem Abgleich mit, einen Schalter gibt es nicht. Was vor dem Update schon im
Bestand lag, trägt einmalig nach, ohne einen Abruf bei der Kommune:

```bash
docker compose exec -T mandari python manage.py ergebnisse_aus_beschlussdateien --kommune <Kennung> --nur-zaehlen
docker compose exec -T mandari python manage.py ergebnisse_aus_beschlussdateien --kommune <Kennung>
```

Ohne `--kommune` geht der Befehl alle Tagesordnungspunkte durch. Er schreibt nur, was sich ändert, und lässt sich
wiederholen, etwa nach einer Änderung der Regeln. Suche und Änderungsfeed folgen über das Ereignis
`ris.agendaitem.changed`. Hintergrund: [docs/SCRAPER_SOURCES.md](docs/SCRAPER_SOURCES.md), Abschnitt 6.

### Work-Daten nach Neuveröffentlichung im RIS

Veröffentlicht ein RIS eine Tagesordnung oder Vorlage neu (Löschmarkierung und Neuanlage, neue Adressen,
Umnummerierung bei Quellen mit Nummer in der Adresse), hängt der Zeitplan `ris_verknuepfungen_abgleichen`
(Worker, alle `WORK_RIS_RELINK_INTERVAL_MINUTES`, Standard 15 Minuten) Notizen, Positionen, Redebeiträge,
Dokumente, Aufgaben und Kommentare an den Nachfolger in derselben Sitzung bzw. Kommune um (Issue #547). Nur
eindeutige Fälle; sonst zeigt die Vorbereitung „Nicht zugeordnet“. Datensätze, deren Gegenstück am Ziel schon
steht oder die nach der letzten Bestätigung eines Punkts angelegt wurden, dessen Zeile noch auf der
Tagesordnung steht (sie können deren neuen Inhalt meinen), bleiben am alten Punkt (mit Hinweis) und ziehen nie
wieder automatisch um. Jeder Umzug steht mit den Kennungen der Datensätze in der Tabelle
`work_risneuzuordnung`.

| `WORK_RIS_RELINK` | Bedeutung |
|---|---|
| `aus` (Standard) | kein Abgleich, keine Anker (die Migration legt nur zwei leere Tabellen an) |
| `probe` | Anker pflegen, nur melden (Log `apps.work.ris.verknuepfungen`), nichts umhängen |
| `aktiv` | Anker pflegen, eindeutige Fälle umhängen |

**Einschalten in Stufen:** Der erste Lauf legt die Anker mit dem heutigen Stand an, prüft jede Sitzung mit
Work-Daten und hängt auch Bezüge um, die schon vor dem Einschalten verloren waren (Punkte, die heute gelöscht
neben ihrem Nachfolger unter derselben Nummer stehen). Deshalb zuerst ansehen,
was geschähe: `docker exec mandari python manage.py ris_verknuepfungen_abgleichen --dry-run --alle` (legt Anker
an, hängt nichts um) und die Liste stichprobenartig gegen die Tagesordnungen prüfen. Optional `probe` setzen,
Worker neu starten und einige Tage das Log beobachten. Dann `aktiv` setzen und den Worker neu starten
(`docker compose up -d worker`); die Anwendung braucht den Schalter nur für das Signal beim Verknüpfen und
sollte denselben Wert lesen.

**Rückweg:** `WORK_RIS_RELINK=aus` (oder `probe`) und Worker neu starten; danach erfolgte Umzüge zurückdrehen:
`docker exec mandari python manage.py ris_neuzuordnung_zurueckdrehen --seit <Zeitpunkt des Einschaltens> --dry-run`,
dann ohne `--dry-run` (einzelne Umzüge mit `--eintrag <Kennung>`). Zurückgedrehte Datensätze hängen wieder am
früheren Punkt bzw. an der früheren Vorlage und ziehen von dort nie wieder automatisch um. Ein älteres Image läuft
ohne Rückbau der Migration (zwei neue Tabellen).

### Beschluss-Tracking aus dem RIS-Bestand

Die Beschlusskontrolle in Work (Recherche › Beschlüsse) und der Reiter „Umsetzung“ der Beschlüsse im Bürgerportal
lesen mit `RIS_DECISION_TRACKING=bestand` über die Lese-Fassade aus dem RIS-Bestand (`hub.ris.selectors`, kanonisches
Modell; Issue #538) statt aus den Session-Tabellen. Keine Migration, kein Zeitplan; der Schalter wirkt nach dem
Neustart der Anwendung.

| `RIS_DECISION_TRACKING` | Bedeutung |
|---|---|
| `session` (Standard) | wie bisher: Beschlüsse der Session-Mandanten, die mit der Kommune verknüpft sind |
| `bestand` | Beschlüsse jeder Kommune, deren RIS Abstimmungsergebnisse liefert (Erweiterungen `mandari:vote` und `mandari:implementation`), auch ohne mandari Session |

**Was sich mit `bestand` ändert:**

- Für Kommunen mit aktivem Session-Mandanten kommen Zuständigkeit, interner Erledigungsvermerk und der noch nicht
  veröffentlichte Umsetzungsstand über zwei Abfragen der Datendrehscheibe aus Session dazu
  (`session.implementation.states`, `session.implementation.details`, Vertrag `hub/contracts/beschlussstand.py`, kein
  Import von Session in Work). Liste, Filter, Zahlen und Detailseite zeigen dann dasselbe wie mit `session`; Work
  speichert davon nichts. Ohne verknüpften Mandanten oder mit `MODUL_SESSION=aus` zeigt Work nur den veröffentlichten
  Stand mit der öffentlichen Statusmeldung („kein Stand veröffentlicht“, wenn keiner freigegeben ist), ohne Fehler. Das
  Bürgerportal zeigt immer nur Öffentliches.
- Beschlüsse eines Session-Mandanten erscheinen erst, wenn sie im Bestand angekommen sind: Der Spiegel übernimmt sie
  nur bei freigeschalteter OParl-Schnittstelle des Mandanten und mit dem nächsten Abruf (später der RIS-Projektor,
  #537).
- Im Bürgerportal heißt die Detailseite eines Beschlusses nach dem Tagesordnungspunkt im Bestand. Adressen mit der
  Kennung des Session-Beschlusses (Abo-Mails, Lesezeichen) zeigen weiter den Beschluss. Abos und ihre Mails bleiben an
  den Session-Beschluss gebunden; Beschlüsse aus fremden Quellen haben kein Abo. Archiv, Pause und Rücknahme folgen
  dem Stand der Kommune (`publication`), nicht mehr den Feldern am Session-Mandanten.
- Der Gremienfilter nennt die Gremien des Bestands; gespeicherte Filteradressen mit einer Gremienkennung aus Session
  ergeben eine leere Liste.

**Einschalten:** Vorher prüfen, ob für jede Organisation mit verknüpftem Session-Mandanten dieselben Beschlüsse mit
denselben Angaben erscheinen. Der Befehl liest nur, vergleicht beide Wege unabhängig vom Schalter und gibt nur Zahlen
aus (mit `--kennungen` die Kennungen der betroffenen Session-Tagesordnungspunkte):

```bash
docker exec mandari python manage.py beschlusskontrolle_vergleich
```

Je Organisation muss `fehlen 0, zusätzlich 0, abweichend 0` stehen; die Zahlen im Bestand dürfen höher sein, wenn
die Kommune Beschlüsse aus weiteren Quellen hat. Fehlen Beschlüsse, ist meist die OParl-Schnittstelle des Mandanten
nicht freigeschaltet oder der Spiegel noch nicht gelaufen; stehen welche nur im Bestand, hat der Spiegel eine
Vertagung, Absetzung oder Löschung noch nicht übernommen. Erst umschalten, wenn beides behoben ist. Dann `RIS_DECISION_TRACKING=bestand`
setzen, die Anwendung neu starten und den Befehl erneut laufen lassen sowie Liste und Detailseite in Work stichprobenhaft
mit den Zahlen von vorher vergleichen. **Rückweg:** `RIS_DECISION_TRACKING=session` und neu starten; nichts wird geschrieben, Adressen mit
Bestandskennung führen dann wieder auf 404.

### KI-Anbieter: eine Konfiguration, nur freigegebene Endpunkte

Jeder KI-Aufruf (Schreibhilfe und Co-Editor in Work, Zusammenfassung, KI-Assistent und KI-Verortung im
Bürgerportal) nutzt eine Konfiguration (Issue #950): Anbieter (Vorlage oder eigener OpenAI-kompatibler
Endpunkt), Basis-URL, Modell und Schlüssel stehen im Admin unter „KI-Einstellungen“, getrennt schaltbar für
Work und das Bürgerportal; Organisationen können für Work einen eigenen Schlüssel und Anbieter eintragen. Ohne
Anbieter bleibt die KI aus; einen fest eingebauten Anbieter oder einen Rückfall gibt es nicht.

Technische Sperre ist die Positivliste `KI_ERLAUBTE_HOSTS` (kommagetrennte Hostnamen, in Anwendung und
Ingestor gleich setzen). Sie hat keinen Standard: Leer ist nichts erlaubt, jeder KI-Aufruf bleibt gesperrt,
auch die externe Texterkennung über `MISTRAL_BASE_URL` (fail-closed, `shared/mandari_dokumente/ki_hosts.py`).
Die Vorlagen im Admin (Hetzner Inference API, STACKIT, IONOS, Scaleway, OVHcloud, DeutschlandGPT, Nebius Token
Factory) geben keinen
Host frei; sie füllen nur Anzeigename, Verarbeitungsort und Basis-URL vor und sind als „nicht freigegeben“
gekennzeichnet, solange ihr Host fehlt. Die Nebius-Vorlage nennt als Ort „je nach Modell innerhalb und außerhalb
der EU, auch in den USA“ (Unterauftragsverarbeiterliste der Token Factory); zeigt die Oberfläche des Anbieters für
das gewählte Modell einen festen Ort, kann ihn das Feld „Verarbeitungsort“ genauer nennen. Verglichen wird der
Host exakt, nur `https`, ohne Zugangsdaten in der Adresse, Port nur 443. Jede Adresse wird bei jedem Aufruf neu
geprüft, auch wenn sie direkt in der Datenbank steht; ein nicht freigegebener Host ergibt „KI aus“ mit Warnung im
Protokoll (ohne Schlüssel).

Solange kein Anbieter vertraglich freigegeben ist, bleibt `KI_ERLAUBTE_HOSTS` leer und die KI überall aus
(Work, Bürgerportal, externe Texterkennung). Einschalten ist reine Konfiguration: Host in `KI_ERLAUBTE_HOSTS`
aufnehmen (Anwendung, Worker und Ingestor neu starten), dann im Admin oder mit dem Befehl `ki_anbieter` (unten)
Vorlage bzw. Basis-URL, Modell und Schlüssel eintragen und die Schalter für Work und Bürgerportal setzen. Die
Einwilligung im KI-Assistenten nennt Anbieter und Verarbeitungsort aus dieser Konfiguration und gilt nur für den
Anbieter, dem zugestimmt wurde. An den Host der DeutschlandGPT-Vorlage geht die Antwortlänge zusätzlich als
`max_completion_tokens`, weil die Schnittstelle `max_tokens` nicht beachtet. An die Hosts der Vorlagen Scaleway und
Hetzner geht jede Anfrage mit `reasoning_effort: low`: Die denkenden Modelle (GLM 5.3, DeepSeek) verbrauchen sonst
die ganze Antwortlänge fürs Denken und antworten leer. Ausnahme ist Kolibri 1 bei Hetzner: Es denkt schon auf
„low“ Hunderte Token lang und bekommt deshalb `reasoning_effort: none` (GLM kennt „none“ nicht und dächte damit auf
„max“). Das gilt je Modell, also auch für das Ausweichmodell und die Verbindungsprüfung. Hetzner meldet einen unbekannten Modellnamen mit HTTP 401;
die Verbindungsprüfung nennt deshalb bei 401 „Schlüssel abgelehnt … oder Modellname beim Anbieter unbekannt“.

Ein gespeicherter Schlüssel gehört zu seinem Anbieter: Wer im Admin den Anbieter wechselt (anderer Host oder
bisher kein Anbieter gewählt), muss den Schlüssel des neuen Anbieters eintragen. Einen Schlüssel ohne Anbieter
nimmt der Admin nicht an; „API Key löschen“ (KI-Einstellungen) bzw. „Eigenen KI API Key löschen“ (Organisation)
entfernt ihn. Eine Vorlage gilt nur für ihren eigenen Host; für einen anderen Host „Eigener Endpunkt“ mit
Anzeigename und Verarbeitungsort wählen.

**Anbieter wechseln in drei Schritten** (Befehl `ki_anbieter`, Issue #1046; ohne Aktion zeigt er die Vorlagen
mit Host und Freigabe und die Einrichtung ohne Schlüssel, nur „Schlüssel gesetzt: ja/nein“):

1. Host freigeben: den Host des Anbieters in der `.env` unter `KI_ERLAUBTE_HOSTS` eintragen und Anwendung,
   Worker und Ingestor neu anlegen (`docker compose up -d`). Der Befehl und der Admin geben keinen Host frei.
   Den Host des bisherigen Anbieters danach ebenso entfernen, sobald ihn nichts mehr nutzt (Organisationen mit
   eigenem Anbieter, `MISTRAL_BASE_URL`; `ki_anbieter` nennt die Zahl der Organisationen mit eigenem Schlüssel).
   Solange er in der Liste steht, bleibt er freigegeben.
2. Einrichten in einem Schritt. Der Schlüssel kommt nur aus einer benannten Umgebungsvariable, nie von der
   Kommandozeile, und erscheint in keiner Ausgabe:

   ```bash
   read -rs KI_SCHLUESSEL && export KI_SCHLUESSEL   # Eingabe bleibt unsichtbar
   docker exec -e KI_SCHLUESSEL mandari python manage.py ki_anbieter einrichten --vorlage <vorlage> \
     --modell <modell> --schluessel-aus-umgebung KI_SCHLUESSEL --work --buergerportal
   unset KI_SCHLUESSEL
   ```

   Ohne Vorlage statt `--vorlage`: `--basis-url https://<host>/v1 --name "<Anbieter>" --ort "<Verarbeitungsort>"`.
   Eigene Modelle fürs Bürgerportal und als Ausweichmodell mit `--modell-buergerportal` und `--ausweichmodell`,
   die Modellstufen in Work (#1641) mit `--modell-hoch` (Antwortentwürfe, Stichpunkte ausformulieren),
   `--modell-mittel` (Fragen an die Ratsdaten, Text verbessern) und `--modell-niedrig` (Titel, Kurzfassungen);
   eine leere Stufe nimmt das Modell aus `--modell`. Vorlagen mit Vorschlägen für die Stufen (Hetzner, Scaleway)
   setzen Modelle und Listenpreise aller drei Stufen in einem Schritt. Mit `--vorlage` und ohne `--modell` gilt
   dann das Modell der Stufe „mittel“ auch für Work; ohne `--vorlage` (eingerichtete Vorlage) bleibt das Modell für
   Work stehen. Einzelne `--modell-<stufe>` sind dabei ausgeschlossen:

   ```bash
   docker exec -e KI_SCHLUESSEL mandari python manage.py ki_anbieter einrichten --vorlage hetzner \
     --stufen-der-vorlage --schluessel-aus-umgebung KI_SCHLUESSEL --work --buergerportal --pruefen
   ```

   Bei Hetzner sind das GLM 5.3 (hoch), GLM 5.3 Flash (mittel) und Kolibri 1 von Aleph Alpha (niedrig). Bei Hetzner
   außerdem in der Console das Kostenlimit des Inference-Tokens anheben (Standard 10 € im Monat; danach lehnt
   Hetzner Anfragen ab) und das Ratenlimit (100 Anfragen je Minute, Modell und Token) im Blick behalten.
   Bei einem Wechsel zu einem anderen Host leert der Befehl
   Bürgerportal-, Ausweich- und Stufenmodelle des bisherigen Anbieters. Die Preise der Stufen (Grundlage der
   KI-Credits) bleiben dabei stehen, ohne `--stufen-der-vorlage` weist der Befehl darauf hin. Er prüft mit dem
   Formular des Admins und bricht ab, wenn der Host nicht in `KI_ERLAUBTE_HOSTS` steht oder die Variable leer
   ist; mit denselben Angaben wiederholt, ändert er nichts.
3. Prüfen: `docker exec mandari python manage.py ki_anbieter pruefen` stellt je eingetragenem Modell einen
   Testaufruf mit höchstens einem Token Antwort (Zeitgrenze 15 s, auch wenn die Schalter aus sind) und meldet nur
   Erfolg oder die Fehlerart, etwa „Schlüssel abgelehnt“, „Modell oder Schnittstelle nicht gefunden“, „Keine
   Antwort“, einen TLS-Fehler oder unzulässige Zeichen im Schlüssel. Im Admin tut „Speichern und Verbindung
   prüfen“ in den KI-Einstellungen dasselbe, nach dem Speichern.

**KI-Credits in Work (#1641):** Work zählt den KI-Verbrauch je Organisation in KI-Credits, nicht in Token. In den
KI-Einstellungen stehen die freien Credits je Monat (Standard 10.000), der Einkaufswert von 1.000 Credits in Euro
(Standard 0,86) und je Modellstufe die Preise des Anbieters in Euro je 1 Mio. Token für Eingabe und Ausgabe. Nach
einem Anbieterwechsel die Preise dort anpassen, sonst stimmt die Umrechnung nicht. Eine abweichende Monatsmenge für
eine Organisation steht im Admin unter Organisation › „KI-Credits pro Monat“ (0: keine freien Credits). Zugekaufte
Credits bucht das Kundenportal über `POST /api/provisioning/v2/work/<ref>/ai-credits` (`docs/SCHNITTSTELLE.md`), von
Hand der Admin unter „KI-Guthaben-Buchungen“. Mit `KI_CREDITS_KAUFEN_URL` (https) zeigt Work unter Einstellungen ›
Organisation › KI-Credits den Knopf „Credits nachkaufen“. Organisationen mit eigenem KI-Schlüssel verbrauchen keine
Credits.

**Eingang per Weiterleitung für „Anfrage beantworten“ (Issue #1488, Schritt 5):** Mitglieder leiten Bürger- und
Presseanfragen an eine Adresse ihrer Organisation weiter; Work holt sie per IMAP ab. Dafür braucht es ein Postfach mit
Unteradressen (`lokal+kennung@domain`, bei Stalwart Standard) und diese Variablen:

| Variable | Bedeutung |
|---|---|
| `WORK_ANFRAGEN_ADRESSE` | Adresse des Postfachs, etwa `anfragen@mandari.de`; Organisationen bekommen `anfragen+<kennung>@mandari.de` |
| `WORK_ANFRAGEN_IMAP_HOST`, `WORK_ANFRAGEN_IMAP_PORT` | IMAP-Server, nur über TLS (Standard 993), Zertifikat wird geprüft |
| `WORK_ANFRAGEN_IMAP_BENUTZER`, `WORK_ANFRAGEN_IMAP_PASSWORT` | Zugang zum Postfach (Geheimnis, nur in der Umgebung) |
| `WORK_ANFRAGEN_IMAP_ORDNER` | Ordner im Postfach, Standard `INBOX` |
| `WORK_ANFRAGEN_PRUEFER` | Kennung (authserv-id) des eigenen Mailservers in `Authentication-Results`, etwa `mail.mandari.de` |

Fehlt eine Angabe, gibt es keinen Eingang, und die Seite zeigt ihn nicht. **Das Postfach dient nur diesem Zweck:** Der
Zeitplan `befehl:anfragen_abholen` holt alle fünf Minuten jede noch nicht gelöschte Nachricht, legt angenommene
verschlüsselt ab und löscht jede bearbeitete im Postfach, auch abgelehnte (Nachrichten über 2 MB ungelesen; eine
Nachricht ohne Größenangabe oder Inhalt oder eine, deren Verarbeitung scheitert, bleibt für höchstens drei Versuche
liegen). Bei jedem Lauf löscht er außerdem Anfragen, die älter als 30 Tage sind. Angenommen wird nur, was von der
Anmeldeadresse eines aktiven Mitglieds an die eingeschaltete Adresse der Organisation geht und laut
`Authentication-Results` des eigenen Servers (`WORK_ANFRAGEN_PRUEFER`) DMARC für die Absenderdomain bestanden oder
eine gültige DKIM-Signatur der Absenderdomain hat; höchstens 50 je Organisation und 20 je Person und Tag. Es zählt
nur die oberste dieser Kopfzeilen: Der Mailserver muss sie für jede eingehende Nachricht oben setzen (Stalwart tut
das) und sollte mitgeschickte Kopfzeilen mit seiner Kennung entfernen. Work antwortet nie auf Nachrichten. Ohne Postfach läuft der Zeitplan nur täglich um 04:35
und löscht alte Anfragen.

**Zusammenfassungen mit der Claude API (Anthropic, Issue #1208):** Nur die Zusammenfassungen im Bürgerportal
können statt des Endpunkts oben die Claude API nutzen (Standardmodell `claude-haiku-5-5`). KI-Assistent und
KI-Verortung bleiben beim Endpunkt oben. Anthropic verarbeitet auch außerhalb der EU (USA). Deshalb eignet sich der
Weg nur für öffentliche Dokumente, und unter jeder damit erstellten Zusammenfassung stehen Anbieter, Modell und
Verarbeitungsort. Die Datenschutzerklärung des Betreibers sollte Anthropic als Empfänger nennen.

1. Host freigeben: `api.anthropic.com` zusätzlich in `KI_ERLAUBTE_HOSTS` eintragen und Anwendung, Worker und
   Ingestor neu anlegen. Ohne diesen Eintrag lehnen Admin und Befehl die Auswahl ab, und es geht keine Anfrage hinaus.
   Der Eintrag gilt nur für die Zusammenfassungen: KI-Assistent, KI-Verortung, Organisationen und OCR lehnen den
   Claude-Host weiter ab.
2. Einrichten. Der Schlüssel kommt nur aus einer benannten Umgebungsvariable:

   ```bash
   read -rs CLAUDE_SCHLUESSEL && export CLAUDE_SCHLUESSEL
   docker exec -e CLAUDE_SCHLUESSEL mandari python manage.py ki_anbieter zusammenfassung --claude \
     --schluessel-aus-umgebung CLAUDE_SCHLUESSEL --pruefen
   unset CLAUDE_SCHLUESSEL
   ```

   Optional sind `--modell` (Standard `claude-haiku-5-5`), `--budget` (USD je Monat, Standard 100) und
   `--ohne-batch` (`--batch-tage` wirkt seit dem Tagesbatch nicht mehr). Die Prüfung ruft nur das Modell über die Models API ab und
   kostet nichts. Zurück zum Endpunkt oben:
   `ki_anbieter zusammenfassung --wie-buergerportal`. Im Admin stehen dieselben Felder unter „KI-Einstellungen →
   Zusammenfassungen“.
3. Tagesbatch (#1220): Die Zeitpläne `zusammenfassungen_nacharbeiten` (täglich 20:00 Uhr),
   `zusammenfassungen_texterkennung` (stündlich um :50), `zusammenfassungen_einreichen` (täglich 06:30 Uhr) und
   `zusammenfassungen_abholen` (alle 10 Minuten) laufen im
   Worker mit der Rolle `scheduler` (`TASKS_BACKEND=journal`). Eingereicht werden nur Vorgänge der ausgewählten
   Kommunen ab ihrem Stichtag, ohne Auswahl nichts:

   ```bash
   docker exec mandari python manage.py tagesbatch kommune "<Kommune>" --ab <JJJJ-MM-TT>
   docker exec mandari python manage.py tagesbatch liste
   ```

   Ein Vorgang kommt erst, wenn der Text aller aktuellen Anlagen erkannt ist (Texterkennung ist Pflicht); am Abruf
   gescheiterte Anlagen dieser Kommunen macht der Lauf um 20:00 Uhr wieder fällig, auch nach 404/410 oder 401/403
   (ein Versuch am Tag, 30 Tage nach der Erfassung), und ihre Erkennung bekommt Vorrang (stündlich nach dem Lauf des
   Dokument-Caches, mit `TEXT_EXTRACTION_RUNNER=worker`). `tagesbatch liste` zeigt je Kommune, worauf die Vorgänge
   warten (`texterkennung`, `abruf`, `abruf_auf_anforderung` bei `file_downloads = "bei_bedarf"`, `verortung`) und
   wie viele Anlagen am Abruf gescheitert sind. Mit Prüfung der Verortung (Standard,
   `--ohne-verortung` schaltet sie ab, #1222) prüft Claude in derselben Anfrage die gefundenen Orte; Fehltreffer
   verschwinden von der Karte und stehen im Admin unter „Verortungen“, Filter „KI-Prüfung“. Neueste zuerst,
   höchstens 500 je Batch und nur ein Batch zur Zeit. Kommunen mit pausierter oder zurückgenommener Veröffentlichung
   fallen heraus. Ein Batch, dessen
   Ergebnisse nicht mehr abrufbar sind (HTTP 404 oder älter als 29 Tage), wird als „verloren“ abgeschlossen; seine
   Schätzung zählt dann als Verbrauch. Abschalten lässt sich der Batch mit dem Häkchen in den KI-Einstellungen oder
   mit `EVENTS_SCHEDULES_DISABLED`.
4. Veraltete Zusammenfassungen (#1257): Jede Zusammenfassung merkt sich den Beratungsstand, den sie kannte. Kommt
   danach ein Ergebnis (beschlossen, abgelehnt, vertagt …), zeigt die Vorgangsseite einen Hinweis mit „Neu
   zusammenfassen“, und der Tagesbatch erzeugt sie für seine Kommunen ab dem Stichtag nach den neuen Vorgängen neu.
   Den übrigen Bestand zieht ein Befehl nach, ein Batch je Lauf, nie neben einem offenen Batch und im Monatsbudget.
   Ohne `--ausfuehren` zählt und schätzt er nur:

   **Finanzcheck (#1513):** Für dieselben Kommunen erstellt der Zeitplan `finanzcheck_nachziehen` stündlich in der Warteschlange `ai` (Worker `worker-heavy`, `--queues ocr,ai`) höchstens sechs Finanzchecks mit demselben Modell und Monatsbudget; er hört auf, wenn weniger als 30 % des Budgets übrig sind. Texte ohne Geldbeträge gehen nicht an die KI. Einzelne Vorgänge: `docker exec mandari python manage.py finanzcheck --vorgang <Vorlagen-Nr.> --kommune <Kommune>` (`--trocken` zeigt das Ergebnis, ohne zu speichern; `--neu` ersetzt einen vorhandenen).

   ```bash
   docker exec mandari python manage.py zusammenfassungen_nachziehen --limit 100
   docker exec mandari python manage.py zusammenfassungen_nachziehen --limit 100 --hoechstens-usd 2 --ausfuehren
   ```

   `--kommune` (mehrfach) und `--ab JJJJ-MM-TT` grenzen ein, höchstens 500 Vorgänge je Lauf. Zusammenfassungen von
   vor #1257 kennen keinen Stand und gelten als veraltet, sobald der Vorgang ein Ergebnis hat.

   **Überholte Aussagen (#2028):** Bis Prompt-Fassung 2 nannte ein Text auch angesetzte Beratungen („am 15.12.2026
   angesetzt“). Seit Fassung 3 steht nichts Offenes mehr im Text, denn der Stand steht auf der Seite darüber. Ältere
   Texte mit einer solchen Aussage erkennt mandari, sobald der Termin vorbei ist, und zeigt den Hinweis „Neu
   zusammenfassen“. Der Tagesbatch erzeugt sie nicht von selbst neu, weil das für den ganzen Bestand Kosten
   verursacht. Zählen, schätzen und mit `--ausfuehren` nachziehen:

   ```bash
   docker exec mandari python manage.py zusammenfassungen_nachziehen --ueberholt --limit 500
   ```
5. Mechanische Prüfung und Prompt-Fassung (#1271): Jede neue Zusammenfassung (Klick und Batch) wird vor dem Speichern
   gegen das Material ihres Prompts geprüft; Verworfene stehen im Admin unter „Verworfene KI-Zusammenfassungen“ und
   gehen mit derselben Prompt-Fassung nicht erneut in den Tagesbatch. Bestehende Zusammenfassungen bleiben stehen,
   nichts wird deswegen neu erzeugt. Beim Klick auf „Zusammenfassen“ bekommt das Modell nach einem verworfenen Text
   einen zweiten Versuch mit dem Grund (#2028), wenn der erste höchstens 60 Sekunden gebraucht hat; beide Versuche zählen
   als Verbrauch. Der Tagesbatch versucht es nicht erneut. Vor einer neuen Prompt-Fassung (`PROMPT_FASSUNG` in
   `insight_ai/services/prompts.py`) einen Prüfbogen ziehen; ohne `--ausfuehren` mit den vorhandenen
   Zusammenfassungen und ohne KI-Aufruf, mit `--ausfuehren` 30 Einzelaufrufe zum vollen Preis (nur nach Freigabe):

   ```bash
   docker exec mandari python manage.py zusammenfassung_stichprobe --kommune "<Kommune>" --bis 2026-11-01        --ausgabe /tmp/stichprobe.tsv
   docker exec mandari python manage.py zusammenfassung_stichprobe --auswerten /tmp/stichprobe.tsv
   ```

   Migrationen `insight_core/0071` (eine Spalte mit Datenbank-Standardwert, im Ingestor als Anreicherungsspalte
   eingetragen) und `insight_ai/0003` (nur eine neue Tabelle).
6. Kosten: Jede Antwort wird mit ihren Token verbucht. Das Monatsbudget (Standard 100 USD je Kalendermonat)
   reserviert offene Batches mit ihrer Schätzung. Ist es erreicht, ruht der Batch, und „Zusammenfassen“ meldet
   „derzeit nicht verfügbar“. Stand im Admin unter „KI-Verbrauch (Claude)“. Das Ausgabenlimit in der Konsole von
   Anthropic sollte zusätzlich gesetzt sein.

**Nebius nach `common/0011` weiter nutzen:** Die Migration setzt den Anbieter auf „nicht eingerichtet“. Der
Schlüssel stand bisher in `NEBIUS_API_KEY`; die Anwendung liest ihn nicht mehr (Compose reicht ihn nicht weiter).

1. Vor `./update.sh` in der `.env` ergänzen: `KI_ERLAUBTE_HOSTS=api.tokenfactory.nebius.com`.
   `NEBIUS_API_KEY` bleibt bis zur Übertragung stehen.
2. Nach dem Update im Installationsverzeichnis den Schlüssel aus der `.env` übertragen und prüfen. Die erste
   Zeile nimmt den letzten Eintrag und entfernt Anführungszeichen und einen Kommentar hinter dem
   Wert. Nur die Bereiche einschalten, die bisher KI nutzten; ein bisheriges `NEBIUS_FALLBACK_MODEL` mit
   `--ausweichmodell` übernehmen:

   ```bash
   export NEBIUS_API_KEY="$(grep '^NEBIUS_API_KEY=' .env | tail -n 1 | cut -d= -f2- | tr -d '\r' \
     | sed -e 's/[[:space:]]#.*$//' -e 's/[[:space:]]*$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/")"
   docker exec -e NEBIUS_API_KEY mandari python manage.py ki_anbieter einrichten --vorlage nebius \
     --modell <modell> --schluessel-aus-umgebung NEBIUS_API_KEY --work --buergerportal --pruefen
   unset NEBIUS_API_KEY
   ```

3. Erst wenn die Prüfung „OK“ meldet, `NEBIUS_API_KEY` aus der `.env` entfernen. Der Schlüssel liegt dann
   verschlüsselt in den KI-Einstellungen.

**Rückfall auf ein älteres Image:** Die neuen Spalten haben Datenbank-Standardwerte; ein älteres Image läuft
ohne Rückbau der Migrationen `common/0011` und `tenants/0027` weiter. Die Migrationen setzen frühere Anbieter
auf „nicht eingerichtet“ bzw. „Plattform-Einstellung“ und leeren den früheren Nebius-Schlüssel der
Systemeinstellungen. Die KI bleibt nach einem Rückfall auf ein Image vor #950 aber **nicht** von selbst aus:
Ein solches Image kennt weder die Positivliste noch die neuen Vorlagen.

- Eine Organisation mit eigenem Schlüssel, deren Anbieter leer ist (nach `tenants/0027`) oder eine Vorlage
  ohne eingetragene Basis-URL (etwa STACKIT, Scaleway oder DeutschlandGPT), schickt Schlüssel und Inhalte an
  Nebius, auch ohne `NEBIUS_API_KEY`.
- Eine eingetragene Basis-URL (Organisation oder KI-Einstellungen) nutzt es ohne Prüfung gegen
  `KI_ERLAUBTE_HOSTS`.
- KI-Assistent und Zusammenfassung im Bürgerportal nutzen Nebius, sobald `NEBIUS_API_KEY` in der Umgebung
  steht.

Deshalb:

1. Beim Deploy dieser Version zählen, wie viele Organisationen einen eigenen Schlüssel haben (gibt nur die
   Zahl aus): `docker exec mandari python manage.py shell -c "from apps.tenants.models import Organization;
   print(Organization.objects.filter(ai_api_key_encrypted__isnull=False).count())"`; dieselbe Zahl nennt
   `ki_anbieter`. Bei mehr als null trifft jeder Rückfall auf ein Image vor #950 diese Organisationen.
2. Wer Nebius nicht weiter nutzt: `NEBIUS_API_KEY` **vor** `./update.sh` aus der `.env` entfernen. `update.sh`
   sichert die `.env` als `.env.pre-update` und kopiert sie beim automatischen Rückfall und bei `--rollback`
   zurück; ein erst danach entfernter Eintrag stünde nach dem Rückfall wieder in der Umgebung. Wer Nebius weiter
   nutzt (oben), lässt ihn bis zur Übertragung stehen: Ein Rückfall schickt die Anfragen des Bürgerportals dann
   an denselben Anbieter wie die neue Version.
3. Vor einem Rückfall auf ein Image vor #950 die eigenen KI-Schlüssel der Organisationen („Eigenen KI API Key
   löschen“) und, falls er nicht für Nebius ist, den Plattformschlüssel („API Key löschen“ in den
   KI-Einstellungen) löschen.
4. Wer Nebius nicht weiter nutzt: den Nebius-Schlüssel beim Anbieter widerrufen. Der Widerruf ist der
   eigentliche Schutz: Sicherungen der `.env` können den Eintrag zurückbringen, und ein automatischer Rückfall
   lässt keine Zeit für Schritt 3. Ist ein Image vor #950 mit eigenen Schlüsseln gelaufen, diese Schlüssel beim
   jeweiligen Anbieter widerrufen und neu ausstellen.

### Texterkennung: OCR-Worker des Ingestors oder Aufträge `file.extract_text`

Den Text der RIS-Dateien erkennt eine Implementierung, die Bibliothek `mandari_dokumente` in `shared/`
(`docs/adr/20261004-texterkennung-shared.md`): pypdf, optional Mistral, sonst Tesseract. Tesseract läuft
Seite für Seite als eigener Unterprozess mit Grenzen (Issue #817); eine zu große Seite beendet nur diese
Seite, nicht den Prozess. Wer sie ausführt, wählt `TEXT_EXTRACTION_RUNNER` – **in Anwendung und Ingestor
gleich setzen**, sonst arbeiten beide oder keiner:

- `ingestor` (Standard): der OCR-Worker des Ingestors (`python -m src.main extract-daemon`, Ingestor-Image).
  Die Textebene eines PDFs liest er wie die erste Stufe der Aufträge in einem eigenen Prozess mit Speicher- und
  Zeitgrenze, nie im Prozess des Syncs; endet dieser Prozess an einer Grenze, erkennt der Ingestor die Datei aus dem
  Bild. Höchstens `TEXT_LAYER_CONCURRENCY` solcher Prozesse laufen zugleich. Anzahl × `TEXT_LAYER_MEMORY_LIMIT_MB`
  plus rund 200 MB Grundbedarf unter dem Speicherlimit des Containers halten, wo der Speicherwächter den ganzen
  Container beendet (Kubernetes mit cgroup v2; Helm: 1 GiB, 2 × 384 MB). Docker beendet bei Speichermangel zuerst
  diese Prozesse (`oom_score_adj`). In Compose heißen die Variablen `INGESTOR_TEXT_LAYER_MEMORY_LIMIT_MB`,
  `INGESTOR_TEXT_LAYER_TIMEOUT` und `INGESTOR_TEXT_LAYER_CONCURRENCY`, damit ein Wert für die Anwendung den Ingestor
  nicht mit trifft.
- `worker`: Aufträge in zwei Stufen (Issue #1107); der OCR-Worker des Ingestors ruht dann.
  `file.read_text_layer` (Warteschlange `text`, Dienst `worker`) liest nur die Textebene, in einem eigenen Prozess
  mit Speicher- und Zeitgrenze; reicht sie, ist die Datei fertig (rund 90 % der Dateien). Sonst geht sie an
  `file.extract_text` (Warteschlange `ocr`, Dienst `worker-heavy` bzw. jeder Worker, der `ocr` bedient). Der
  Zeitplan `texterkennung_einplanen` reiht alle zwei Minuten Dateien mit abgelegtem Inhalt ein, für die noch kein
  Auftrag wartet, reihum über die Quellen: in `text` bis höchstens `TEXT_LAYER_QUEUE_DEPTH` (Standard 300), in
  `ocr` nur Dateien mit unzureichender Textebene bis höchstens `TEXT_EXTRACTION_QUEUE_DEPTH` (Standard 20)
  wartende oder laufende Aufträge. Bedient kein Worker `text`, plant er alles in `ocr` ein (vollständige Kette wie
  vor #1107). Beansprucht wird erst beim Start des Auftrags; bis dahin bleibt die Datei `pending` (steht die Warteschlange, melden das die Prüfungen `rueckstau`
  und `dokumenttext`). Die Aufträge lesen nur aus Ablage und Objektspeicher und rufen nie bei der Quelle ab
  (Dokumentkette, Issue #919, `docs/FILE_CACHE.md`, „Texterkennung aus der Ablage“; Einschalten im nächsten
  Abschnitt). Schonung und robots.txt einer Quelle betreffen deshalb nur den Abruf, nicht die Erkennung. Die
  Speichergrenze des Containers muss `OCR_MEMORY_LIMIT_MB` und den Worker selbst tragen: `worker-heavy` hat
  3 GB und eine eigene Seitengrenze (`WORKER_HEAVY_OCR_MEMORY_LIMIT_MB`, Standard 2048), Anwendung und `worker`
  (1 und 1,5 GB) haben `512`.

Je Datei speichern beide Wege höchstens 5.000.000 Zeichen Text (feste Grenze `MAX_TEXT_CHARS` in
`shared/mandari_dokumente`); was darüber hinausgeht, wird verworfen und in `text_extraction_error` vermerkt.
Dokumentzeilen der Vorgangs- und Sitzungsseiten zeigen davon nur den Anfang.

Ältere, längere Texte (vor der Grenze gespeichert) findet `python manage.py texte_begrenzen`: Ohne Schalter zählt er
nur und nennt jede betroffene Datei mit Kennung und Länge, getrennt nach `oparl_files` und `session_files`.
`--ausfuehren` kürzt sie in Stapeln (`--stapel`, Standard 10 Dateien je Transaktion) auf die Grenze; die Bedingung
„länger als die Grenze“ steht im `UPDATE` selbst. RIS-Dateien bekommen denselben Vermerk wie bei der Texterkennung
und werden danach vom Befehl selbst neu in den Suchindex geschrieben (Signal der Texterkennung, eine Datei nach der
anderen); Anlagen in Session stehen nicht im Suchindex. Erst zählen, dann nach Freigabe ausführen; ein zweiter Lauf
findet nichts mehr.

Grenzen und Regeln (gleiche Variablen in Anwendung und Ingestor):

| Variable | Standard | Wirkung |
|---|---|---|
| `OCR_MAX_MEGAPIXELS` | `8` | Bildpunkte je Seite (Mio.); große Seiten (Pläne) werden mit kleinerer Auflösung gerendert, A4 bleibt bei `OCR_DPI` |
| `OCR_DPI` | `200` | Grundauflösung |
| `OCR_MEMORY_LIMIT_MB` | `1024` | Adressraum je Unterprozess (`pdftoppm`, `tesseract`); darüber ein zweiter Versuch mit halber Auflösung, danach wird die Seite übersprungen. Unter dem Speicherlimit des Containers halten; im Compose-Dienst `ingestor` (512 MB, erkennt den Text im Sync selbst) ist `384` vorgegeben, in `worker-heavy` (3 GB) gilt `WORKER_HEAVY_OCR_MEMORY_LIMIT_MB` (2048) |
| `OCR_PAGE_TIMEOUT` | `120` | Sekunden je Seite und Schritt |
| `OCR_FILE_BUDGET_SECONDS` | `1200` | Zeitbudget je Datei; danach gilt der bis dahin erkannte Text |
| `OCR_MAX_PAGES` | `100` | höchstens so viele Seiten je Datei |
| `TEXT_LAYER_MEMORY_LIMIT_MB` | `512` (Anwendung), `384` (Ingestor, Compose: `INGESTOR_TEXT_LAYER_MEMORY_LIMIT_MB`) | Adressraum je Prozess, der die Textebene (pypdf) liest; darüber geht die Datei an die Erkennung aus dem Bild. Unter dem Speicherlimit des Containers halten. Die Textebene liefert höchstens 3000 Seiten und 5 Mio. Zeichen Text |
| `TEXT_LAYER_TIMEOUT` | `120` | nur Ingestor (Compose: `INGESTOR_TEXT_LAYER_TIMEOUT`): Sekunden je Prozess der Textebene |
| `TEXT_LAYER_CONCURRENCY` | `2` | nur Ingestor (Compose: `INGESTOR_TEXT_LAYER_CONCURRENCY`): Prozesse der Textebene zugleich, über alle Quellen und Plätze |
| `TEXT_EXTRACTION_STALE_MINUTES` | `60` | Dateien, die länger in `processing` stehen, gelten als abgebrochen (Worker beendet) und werden zurückgestellt; auch in der Anwendung setzen (Prüfung `texterkennung`) |
| `TEXT_EXTRACTION_MAX_ATTEMPTS` | `3` | nach so vielen Abbrüchen wird die Datei `failed` mit dem Grund „Speichergrenze“ statt erneut zu laufen |
| `TEXT_EXTRACTION_MAX_SIZE_MB` | `50` | größere Dateien werden übersprungen |
| `TEXT_EXTRACTION_BACKLOG_ALERT_HOURS` | `24` | nur Anwendung, nur mit `worker`: Prüfung `dokumenttext` in `/health/worker/` wird rot, sobald ein abgelegtes Dokument länger auf seinen Text wartet (Issue #919, `docs/FILE_CACHE.md`, „Texterkennung aus der Ablage“) |
| `MISTRAL_API_KEY`, `MISTRAL_BASE_URL`, `MISTRAL_OCR_MODEL`, `MISTRAL_OCR_RATE_LIMIT` | leer, leer, `pixtral-12b-2409`, `60` | Externe Texterkennung vor Tesseract, nur für öffentliche RIS-Dateien und nur mit Basis-URL, deren Host in `KI_ERLAUBTE_HOSTS` steht (siehe „KI-Anbieter“); Anfragen je Minute und Prozess |

Beansprucht wird in kleinen Portionen direkt vor der Bearbeitung (höchstens zwei Dateien je Platz von
`TEXT_EXTRACTION_CONCURRENCY`); `TEXT_EXTRACTION_BATCH_SIZE` begrenzt nur die Dateien je Kommune und Runde.
Eine beanspruchte Datei wartet so nie hinter einem ganzen Stapel und gilt nicht als abgebrochen, solange der
Worker lebt. Im OCR-Worker (`extract-daemon`), der die Kommunen nacheinander bearbeitet, laufen Dateien mit
einem Abbruch danach einzeln und zuletzt. Erkennt der Sync- oder Scraper-Lauf den Text selbst
(`TEXT_EXTRACTION_ENABLED`), gilt das nur je Kommune, weil dort mehrere Kommunen parallel laufen; hängende
Dateien löst auch er höchstens einmal je Minute und Lauf auf. Hängende und aufgegebene Dateien meldet die
Prüfung `texterkennung` in `/health/worker/` (`docs/MONITORING.md`) und der Betriebsmonitor unter
„Handlungsbedarf“. Wird eine aufgegebene Datei wieder auf `pending` gesetzt, bekommt sie genau einen
weiteren Versuch; gelingt er, beginnt der Zähler von vorn.

**Umstellen auf Aufträge:** als Teil der Dokumentkette, Ablauf im folgenden Abschnitt (Schritte 2 und 3).

### Dokumentkette einschalten (Issue #919)

Grundlage: `docs/adr/20261007-dokumentkette.md`. Abruf, Ablage und Texterkennung sind
getrennte Schritte. Den Text erkennen nur noch Aufträge in zwei Stufen (Issue #1107): `file.read_text_layer` liest
im Dienst `worker` nur die Textebene, `file.extract_text` erkennt im Dienst `worker-heavy` den Text aus dem Bild,
nur für Dateien, deren Textebene nicht reicht. Beide lesen ausschließlich aus der Dokumentablage bzw. dem
Objektspeicher und rufen nie bei der Quelle ab. Ein Abruffehler ändert den Zustand der Texterkennung nicht mehr,
Wiederholungen des Abrufs sind geregelt. Etappe 1 (ein Abrufweg, eigene Zustände, Befehle `dokumentkette …`) wirkt
mit dem Update ohne weiteres Zutun. Etappe 2, die Erkennung im Worker, wird in den folgenden Schritten eingeschaltet;
jeder Schritt ist ohne Deploy umkehrbar.

**Voraussetzungen**

- `worker` und `worker-heavy` laufen (`docker compose ps worker worker-heavy` zeigt `healthy`), bei
  Live-Übertragungen auch `worker-live`. `worker` bedient zusätzlich die Warteschlange `text` (Compose:
  `--queues default,mail,index,adapter,text --concurrency text=3`, Helm: `worker.queues`, `worker.concurrency`);
  eigene Compose-Dateien brauchen das ebenso. Fehlt es, plant die Anwendung alles wie bisher in `ocr` ein, und
  `/health/worker/?pruefung=lebenszeichen` meldet „kein Worker für tasks (Warteschlangen text)“. Kein anderer
  Worker bedient `ocr`: Ein Worker ohne `--queues` bedient alle Warteschlangen und trüge die Texterkennung dann mit
  1,5 GB.
- Die Dokumentablage (`mandari_files` unter `OPARL_FILES_ROOT`) ist in Anwendung, `worker` und `worker-heavy`
  eingehängt, mit Objektspeicher haben alle drei dieselben `OBJ_*`-Werte. Compose erledigt beides über die
  gemeinsame Umgebung; eigene Compose-Dateien oder Umgebungsdateien müssen sie auch `worker-heavy` geben. Laufen
  die Worker auf einem eigenen Server (`deploy/roles/worker.yml`, „Mehrere Server“), sehen sie die
  Ablage des Anwendungsservers nur über eine gemeinsame Ablage oder den Objektspeicher (`OBJ_ENABLED=true`);
  sonst findet die Erkennung keine Inhalte und gibt die Dateien an den Abruf zurück. Nur über den Objektspeicher
  brauchen sie `FILE_STORE_SHARED=false` und einen vollständig hochgeladenen Bestand („Mehrere Server“,
  „Texterkennung auf einem eigenen Server“). Fehlen einem Worker nur die
  `OBJ_*`, gelten Inhalte, die laut Datenbank im Objektspeicher liegen, als gestört: Die Erkennung wartet, ohne bei
  der Quelle abzurufen, und das Protokoll des Workers warnt höchstens einmal je Minute (Issue #990,
  `docs/FILE_CACHE.md`, „Objektspeicher“).
- Speicher: `worker-heavy` bis 3 GB (`WORKER_HEAVY_MEM_LIMIT`), davon ein Tesseract-Unterprozess bis
  `WORKER_HEAVY_OCR_MEMORY_LIMIT_MB` (2048). Ein OCR-Worker aus dem Ingestor-Image wird mit Schritt 3
  überflüssig und gibt seinen Speicher frei. Auf kleinen Servern (4 GB) z. B. `2g` und `1024`; große Seiten
  werden dann mit kleinerer Auflösung erkannt oder übersprungen (Issue #817). Mit Helm: `worker.heavy` (3Gi,
  `worker.heavy.ocrMemoryLimitMb`), `TASKS_BACKEND` über `app.extraEnv`, `TEXT_EXTRACTION_RUNNER` über
  `files.textExtractionRunner` (erreicht auch den Ingestor). Die erste Stufe läuft im Dienst `worker` (1,5 GB) in
  eigenen Prozessen mit je höchstens `TEXT_LAYER_MEMORY_LIMIT_MB` (512) Adressraum, meist unter 150 MB, mit
  niedriger Priorität (`nice`). Reicht der Speicher des Containers nicht, beendet der Speicherwächter zuerst einen
  dieser Prozesse, nicht den Worker; die Datei geht dann an `ocr`.
- Platz: Mit Schritt 3 legt die Ablage die neuen Dokumente aller Quellen mit erlaubtem Abruf ab und wächst
  entsprechend. Mit Objektspeicher ist die Platte nur Zwischenspeicher (`OBJ_CACHE_MAX_GB`); ohne begrenzt
  `FILE_CACHE_MAX_TOTAL_GB` die Gesamtgröße (Abschnitt „Obergrenze des Dokument-Caches“ unten,
  `docs/FILE_CACHE.md`): `cache_files` lädt dann nur bis zur Grenze, das stündliche Aufräumen verdrängt die am
  wenigsten gebrauchten Dokumente; Dokumente, deren Text erkannt wird oder darauf wartet, und laufende Abrufe
  bleiben. Die Grenze so wählen, dass die neuen Dokumente eines Tages samt Rückstand der Erkennung darunter passen.
- Externe Texterkennung: Mit Schritt 3 erkennt `worker-heavy` den Text statt des Ingestors. Eine externe
  Erkennung (`MISTRAL_*`) gilt dort wie bisher nur für öffentliche RIS-Dateien und nur mit Basis-URL, deren Host in
  `KI_ERLAUBTE_HOSTS` steht (Abschnitt „KI-Anbieter“); ohne Freigabe bleibt es bei pypdf und Tesseract.
  `worker-heavy` braucht dafür dieselben Werte wie Anwendung und Ingestor (Compose: gemeinsame Umgebung; Helm:
  `app.extraEnv` bzw. `app.extraEnvFromSecret`, die auch die Worker erreichen).
- Eine Sicherung unmittelbar vorher (Abschnitt „Sicherung“).

**Schritt 1: Aufträge im Worker.** Steht `TASKS_BACKEND` noch auf `immediate`, in der `.env`
`TASKS_BACKEND=journal` setzen und erst die Worker, dann die Anwendung neu starten:

```bash
docker compose up -d worker worker-heavy worker-live
docker compose up -d mandari
```

Prüfen: `/health/worker/?pruefung=lebenszeichen` antwortet 200, der Admin zeigt keinen Hinweis „kein Worker für
tasks“, `mandari_tasks_oldest_queued_seconds` bleibt klein, `mandari_tasks_dead` bei 0. Erst weiter, wenn das
einige Stunden ohne Befund läuft.

**Schritt 2: Stichtag setzen.** `docker compose exec mandari python manage.py dokumentkette umschalten
--probelauf` zeigt, was geschähe; ohne `--probelauf` setzt der Befehl je Quelle den Stichtag
`sync_config["document_since"]`: Quellen ohne gelistete Kommune und ohne Stichtag bekommen den Zeitpunkt jetzt
(vor dem Ende ihres ersten vollständigen Syncs `ausstehend`), Quellen mit gelisteter Kommune (bisher schon
abgelegt) behalten einen leeren Stichtag, also ihren ganzen Bestand. Dateien vor dem Stichtag sind Altbestand und
werden nur mit Freigabe je Quelle abgerufen (unten). Der Befehl ist wiederholbar. Immer **vor** Schritt 3: Ohne
ihn trägt erst der nächste Lauf von `cache_files` (stündlich) die Stichtage nach, und Dokumente aus der Zeit
dazwischen gälten als Altbestand; sie bekämen ohne Freigabe weder Ablage noch Text.

**Schritt 3: Erkennung im Worker.** In der `.env` `TEXT_EXTRACTION_RUNNER=worker` setzen. Compose reicht den
Wert an Anwendung, Worker und Ingestor weiter; ein eigener OCR-Worker aus dem Ingestor-Image braucht ihn ebenso
oder wird angehalten. Dann neu starten, zuerst den Dienst, der die Aufträge ausführt:

```bash
docker compose up -d worker-heavy
docker compose up -d worker worker-live
docker compose up -d mandari ingestor
```

Ohne `TASKS_BACKEND=journal` startet die Anwendung mit `worker` nicht. Ab jetzt reiht der Zeitplan
`texterkennung_einplanen` alle zwei Minuten Aufträge ein, reihum über die Quellen: zuerst `file.read_text_layer`
in `text` (höchstens `TEXT_LAYER_QUEUE_DEPTH` wartende und laufende), `file.extract_text` in `ocr` nur für
Dateien, deren Textebene nicht reicht (höchstens `TEXT_EXTRACTION_QUEUE_DEPTH`). Sync und OCR-Worker des
Ingestors laden keine Dateien mehr, und abgelegt werden die neuen
Dokumente aller Quellen mit erlaubtem Abruf (`sync_config["file_downloads"]` nicht `false`, keine Schonung,
robots.txt).
Dateien, die ein angehaltener OCR-Worker gerade bearbeitet hat, gibt die Zeitgrenze
(`TEXT_EXTRACTION_STALE_MINUTES`) wieder frei.

**Parallelität und Durchsatz** (Issue #1107). Rund 90 % der Dateien brauchen nur die erste Stufe. Ihre Plätze
(`--concurrency text=3` im Dienst `worker`) sind echte Prozesse, je einer je Platz und CPU-Kern; mehr Plätze nur
mit freien Kernen. Weil der Zeitplan nur alle zwei Minuten nachfüllt, begrenzt `TEXT_LAYER_QUEUE_DEPTH` den
Durchsatz (höchstens so viele Dateien je zwei Minuten); für einen großen Rückstand, etwa neue Kommunen mit
Altbestand, den Wert erhöhen statt die Plätze. In `ocr` läuft eine Erkennung zugleich (`--concurrency ocr=1`),
weil `WORKER_HEAVY_MEM_LIMIT` auf einen Tesseract-Unterprozess ausgelegt ist. Mehr Plätze (`ocr=N`) brauchen
etwa 1 GB plus N × `WORKER_HEAVY_OCR_MEMORY_LIMIT_MB`, oder ein zweiter Container wie `worker-heavy`, auch auf
einem eigenen Server über den Objektspeicher („Mehrere Server“, „Texterkennung auf einem eigenen
Server“). Zwei Worker auf derselben Warteschlange bearbeiten keine Datei doppelt: Der Auftrag beansprucht die
Datei beim Start, der zweite endet ohne Wirkung. Die Plätze gehen reihum an die Quellen, zuerst an die mit den
wenigsten Aufträgen in der Warteschlange; eine große Quelle hält die kleinen nicht auf.

**Schritt 4: Nacharbeit, nur nach Freigabe.** Dateien, die früher an einem Abruffehler gescheitert sind
(Fehlertext beginnt mit „Download“), haben keinen Text, obwohl der Inhalt oft schon in der Ablage liegt.
`docker compose exec mandari python manage.py dokumentkette nacharbeiten` zeigt im Probelauf (Standard) je
Quelle, was geschähe: Liegt der Inhalt in der Ablage (`local_status = ok`), geht die Datei zurück in die
Erkennung, sonst zusätzlich in den Abruf; nicht freigegebener Altbestand ohne Inhalt und von der Obergrenze
verdrängte Dokumente (`evicted`, eigene Zeile im Probelauf) bleiben unverändert. Verdrängte holt nur ein
ausdrücklicher Abruf (`cache_files --verdraengte` bzw. die Vorschau); danach erfasst sie ein erneuter Lauf der
Nacharbeit.
Ausführen mit `--ausfuehren` erst, wenn Schritt 3 läuft (ohne `TEXT_EXTRACTION_RUNNER=worker` verweigert der
Befehl, sonst lüde der Ingestor erneut bei der Quelle). Es ändern sich nur Zustandsspalten; der Befehl ist
wiederholbar.

**Neuerkennung kaputter Texte, nur nach Freigabe (Issue #940).** `texte_pruefen` sucht im Bestand Texte, die
erkennbar nicht stimmen (Regeln in `mandari_dokumente.textpruefung`): fast leer bei einer PDF mit Seiten
(`fast_leer`), falsch dekodiert wie „Ã¤“ statt „ä“ (`kodierung`) oder Zeichensalat aus einer kaputten Textebene
(`zeichensalat`). Eine gefundene Datei bekommt die Version „0“ und geht damit als Neuerkennung in die Kette, nach den
wartenden Dateien ihrer Quelle; jede Datei höchstens einmal je Inhalt (Tabelle `insight_text_neuerkennung`). Den
neuen Text meldet die Kette wie jeden anderen (`ris.file.text_extracted`, `ris.file.changed` mit `enriched`), das
Abonnement `suchindex` baut Datei und Vorgang neu.

Falsche Kodierung und Zeichensalat behebt die Neuerkennung nur mit `TEXT_EXTRACTION_BEREINIGEN=true` (Standard
`false`) in der `.env` von Worker und `worker-heavy`: Dann repariert die Erkennung falsch dekodierte Zeichen, löst
Ligaturen auf und entfernt unsichtbare Zeichen. Eine unlesbare Textebene gilt dann als fehlend, die Seiten gehen an die
Erkennung aus dem Bild (`ocr`), und das Ergebnis gilt nur, wenn es besser ist als die Textebene. Ohne den Schalter
fordert der Befehl nur fast leere PDF-Texte an, die übrigen zählt der Probelauf unter „ohne Wirkung“.

```bash
docker compose exec mandari python manage.py texte_pruefen                                # Probelauf je Grund
docker compose exec mandari python manage.py texte_pruefen --ausfuehren --offen 200       # höchstens 200 ausstehend
docker compose exec mandari python manage.py texte_pruefen --body <uuid> --grund fast_leer --ausfuehren
```

`--pruefen` begrenzt die Dateien je Lauf (Standard `TEXT_NEUERKENNUNG_PRUEFEN`, 20.000); ein gespeicherter Stand
setzt beim nächsten Lauf fort (`--von-vorn` beginnt neu). `--offen` zählt alle ausstehenden Neuerkennungen; so
belastet die Nacharbeit die laufende Erkennung höchstens um diese Zahl. Wie die Nacharbeit verweigert `--ausfuehren`
ohne `TEXT_EXTRACTION_RUNNER=worker`. Dauerhaft: `TEXT_NEUERKENNUNG_OFFEN=200` (Standard `0`, aus) lässt den Zeitplan
`texte_pruefen` jede Nacht um 2:20 Uhr prüfen und anfordern; der Worker braucht dafür einen Neustart.

**Altbestand je Quelle.** Dateien vor dem Stichtag einer Quelle werden nur abgerufen, wenn an der Quelle
`sync_config["document_backfill"] = true` steht (Admin, Quelle, Feld „Sync config“). Das belastet das
Ratsinformationssystem der Quelle: je Quelle einzeln und nach Freigabe, nicht zu Sitzungszeiten und erst, wenn
neue Dateien ohne Rückstau durchlaufen. Ohne Freigabe behalten diese Dateien ihren vorhandenen Text; wer keinen
hat, bekommt ohne Freigabe weder Ablage noch Text, denn mit `worker` erkennt der Ingestor nicht mehr. Eine neue
Quelle bekommt den Stichtag nach dem Ende ihres ersten vollständigen Syncs; bis dahin ruft die Kette für sie
nichts ab. Ihr erster Bestand ist damit Altbestand: Neue Quellen brauchen `document_backfill`, damit ihre
Dokumente Text bekommen (`docs/FILE_CACHE.md`, „Ablage für alle Quellen“).

**Prüfen** nach einer Stunde und nach 24 Stunden (Kennzahlen in `docs/MONITORING.md`, „Dokumentkette“):

| Was | Erwartung |
|---|---|
| `worker-heavy` | `healthy`; Speicher laut `docker stats --no-stream` dauerhaft unter 80 % des Limits; `docker inspect -f '{{.State.OOMKilled}} {{.RestartCount}}' mandari-worker-heavy` ohne Speicherabbruch |
| Erkennung | `mandari_tasks_running{queue="text"}` bis 3 und `mandari_tasks_running{queue="ocr"}` 1, solange Arbeit ansteht; `mandari_files_awaiting_ocr` (wartet auf `ocr`) deutlich kleiner als `mandari_files_stored_without_text`, beide sinken bzw. bleiben klein; `/health/worker/?pruefung=texterkennung` und (nach 24 Stunden) `?pruefung=dokumenttext` 200; `mandari_tasks_dead` für `text` und `ocr` 0 |
| Abruf | `mandari_files_fetch_errors_total` je Quelle nicht häufiger als vor dem Umschalten; `mandari_files_fetch_retry_due` wird abgearbeitet; `/health/worker/?pruefung=dokumentabruf` 200 |
| Ingestor | lädt keine Dateien mehr (Protokoll: „TEXT_EXTRACTION_RUNNER=worker“, Erkennung ruht) |
| Ablage | mit `FILE_CACHE_MAX_TOTAL_GB`: `cache_files` meldet nicht dauerhaft `limit` (Protokoll des Workers, „Obergrenze erreicht“), sonst warten neue Dokumente auf Platz und bekommen so lange keinen Text; dann die Grenze anheben. `cache_files --stats` zeigt Belegung und verdrängte Dokumente |
| Stichprobe | Vorgänge mit neuen Dokumenten zeigen Text, Vorschau liefert |

Die Prüfung `rueckstau` misst den ältesten fälligen Auftrag je Warteschlange (höchstens 15 Minuten), `ocr`
gesondert (Issue #953): Dort wartet jeder Auftrag hinter den vorigen (Parallelität 1, bis zu
`TEXT_EXTRACTION_QUEUE_DEPTH` Aufträge, bis 30 Minuten je Datei). Bei vielen gescannten Dateien, etwa nach der
Nacharbeit oder beim Altbestand einer Quelle, warten Aufträge dort deshalb oft länger als 15 Minuten, obwohl die
Erkennung arbeitet. `rueckstau` bleibt dann grün, solange in `ocr` ein Auftrag läuft, und wird erst rot, wenn
fällige Aufträge länger als 15 Minuten warten und keiner läuft (Text: `ocr <Sekunden> s (<n> laufend)`; der
Auftrag eines abgestürzten Runners zählt nicht als laufend). Dann `worker-heavy` prüfen (`healthy`, bedient er
`ocr`, Speicherabbrüche). Ob die Erkennung nachkommt, zeigen `dokumenttext` und
`mandari_files_stored_without_text`. `TEXT_EXTRACTION_QUEUE_DEPTH` zu senken, um `rueckstau` grün zu halten, ist
nicht mehr nötig. Die erste Stufe `text` zählt ebenso gesondert (Issue #1107): Der Zeitplan füllt sie bewusst mit
`TEXT_LAYER_QUEUE_DEPTH` Aufträgen im Voraus; steht sie (fällige Aufträge, keiner läuft), den Dienst `worker`
prüfen (`healthy`, bedient er `text`). Die Beispielalarme in `deploy/monitoring/prometheus-alerts.example.yml`
messen `text` und `ocr` ebenso gesondert (`MandariTexterkennungSteht`: Aufträge warten, keiner läuft) statt mit
„Auftragsrückstand“.

**Abbruchkriterien** (ADR, Abschnitt 10; Vorgehen wie in `docs/DATENDREHSCHEIBE.md#4-umstellung-eines-weges`, Abschnitt 3). Eines
genügt, dann den Rückweg gehen:

- Der Abruf scheitert je Quelle häufiger als vor dem Umschalten, oder eine Quelle bremst uns (429, Schonung).
- Eine Datei wird mehr als einmal bei der Quelle abgerufen (außer im Löschabgleich), etwa weil der Ingestor
  noch lädt.
- Der Rückstau wächst über Stunden: `mandari_files_stored_without_text` oder `mandari_files_fetch_retry_due`
  steigen (außer direkt nach der Nacharbeit), oder in `text` bzw. `ocr` läuft nichts, obwohl Aufträge warten.
- `worker-heavy` wird vom Speicherlimit beendet oder liegt dauerhaft über 80 % davon.
- Nutzer sehen Fehler: Dokumente ohne Text, die vorher einen hatten, oder eine Vorschau, die nicht liefert.

**Rückweg**

- Nur die erste Stufe zurück (Issue #1107): `text` aus `--queues` des Dienstes `worker` nehmen und ihn neu starten;
  die Anwendung plant dann wie vorher alles in `ocr` ein (vollständige Kette). Dateien mit wartendem Auftrag in
  `text` gehen dabei mit nach `ocr`; diese Aufträge schließt der Zeitplan, sobald sie 15 Minuten fällig sind
  (Ergebniscode `ohne_worker`), danach ist `rueckstau` für `text` wieder grün (`lebenszeichen` meldet weiter den
  fehlenden Worker für `text`). Dasselbe gilt, wenn der Worker für `text` länger ausfällt. Eingescannte Seiten
  getippter PDFs nicht mehr erkennen: `TEXT_EXTRACTION_OCR_MIXED_PAGES=false` (bisherige Schwelle: jeder Text
  reicht).
- Erkennung zurück zum Ingestor: `TEXT_EXTRACTION_RUNNER=ingestor` (bzw. Zeile entfernen), dieselben Dienste
  wie in Schritt 3 neu starten, einen angehaltenen OCR-Worker wieder starten. Eingereihte Aufträge erledigen
  sich noch oder finden ihre Datei bereits bearbeitet. Stichtage bleiben stehen und stören den Ingestor nicht.
- Aufträge zurück: erst danach `TASKS_BACKEND=immediate` (bzw. Zeile entfernen), Anwendung und Worker neu
  starten.
- **Vor einem Rückfall auf ein Image ohne Dokumentkette** (`update.sh --tag`, `deploy/scripts/deploy.sh
  rollback`): erst die Erkennung zurückschalten, warten, bis `mandari_tasks_queued{queue="ocr"}` 0 ist, dann
  mit dem noch laufenden Image `docker compose exec mandari python manage.py dokumentkette zuruecksetzen`. Der
  Befehl ist wiederholbar; er setzt die neuen Zustände des Abrufs zurück (`retry` und `fetching` auf `none`,
  `refused` auf `error` mit dem früheren Fehlertext), damit das ältere Image die Dateien wiederfindet. Texte,
  Inhalte und Stichtage bleiben, von der Obergrenze verdrängte Dokumente (`evicted`, ab Migration
  `insight_core.0056`) bleiben verdrängt. Das gilt auch, wenn die Schritte oben nie ausgeführt wurden, denn schon das
  Update auf Etappe 1 stellt Fehlerzustände auf `refused` um.

## ⏰ Geplante Aufgaben (Zeitpläne im Worker)

Wiederkehrende Verwaltungsbefehle laufen als **Zeitpläne im Worker** (Issue #516,
`apps/common/schedules.py`), nicht mehr per Host-Cron. Sie sind damit in jeder Installationsart
gleich (Compose, mehrere Server, Helm), versioniert und überwacht: Ein gescheiterter Lauf erscheint
in `mandari_tasks_dead` und im Admin unter „Aufträge“. Jeder Lauf startet den Befehl wie früher
der Cron-Eintrag als eigenen Prozess (im Worker-Container), mit derselben Singleton-Sperre in
Redis und einer festen Zeitgrenze; ein Fehlschlag wird nicht wiederholt, der nächste Termin ist
die Wiederholung. Zeiten in `TIME_ZONE`, ein verpasster Termin wird einmal nachgeholt. Die
Ausgabe steht im Protokoll des Workers (`docker compose logs worker`).

| Zeitplan | Wann | Befehl |
|---|---|---|
| `befehl:send_session_reminders` | täglich 07:00 | Fristen-Erinnerungen des Sitzungsdienstes |
| `befehl:send_task_due_reminders` | täglich 07:15 | fällige Aufgaben |
| `befehl:send_question_reminders` | täglich 07:30 | Ratsfragen (ohne Wirkung, solange pausiert) |
| `befehl:sync_plan_boundaries` | täglich 04:50 | Umringe von Bebauungsplänen (Issue #598, `docs/INSIGHT_GEO.md`) |
| `befehl:cleanup_orphaned_accounts` | täglich 03:45 | verwaiste Konten nach Frist löschen (Issue #238) |
| `befehl:sitzungen_aufraeumen` | täglich 04:25 | abgelaufene Sitzungen in Blöcken löschen (Issue #1091) |
| `befehl:chat_nutzung_aufraeumen` | täglich 04:35 | Nutzung des KI-Assistenten im Bürgerportal nach acht Tagen löschen, alte Fragetexte leeren (Issue #1767) |
| `befehl:anfragen_abholen` | alle 5 Minuten, ohne Postfach täglich 04:35 | weitergeleitete Anfragen aus dem Postfach holen (`WORK_ANFRAGEN_*`, Issue #1488), Anfragen nach 30 Tagen und Zeilen der Auswertung nach 13 Monaten löschen |
| `befehl:demo_ablauf` | stündlich :05 | Demo-Organisationen nach ihrer Laufzeit sperren (Daten bleiben, Issue #1406), mit `DEMO_LOESCHFRIST_TAGE` (leer = nie löschen) die Administratoren 7 Tage und 24 Stunden vor der Löschung erinnern und nicht verlängerte Demos nach der Frist endgültig löschen (höchstens 5 je Lauf, Issue #1575). Hinweis „Demozeit abgelaufen“: Adresse `DEMO_KONTAKT_EMAIL` (leer: Absender der Plattform), Buchungslink `DEMO_VERLAENGERN_URL` (leer: kein Knopf) |
| `befehl:cache_files` | stündlich :40 | Dokument-Cache: `--limit 400`, liegen gebliebene Abrufe freigeben, fällige Wiederholungen und neueste fehlende Dateien zuerst, je Quelle höchstens `DOCUMENT_FETCH_MAX_QUEUED` (`docs/FILE_CACHE.md`) |
| `befehl:tresor_abgleich` | stündlich :17 | `--nur-vernichten --apply`: vorgemerkte Vernichtungen von Personenschlüsseln nachholen, falls der Schlüsseltresor beim Löschen nicht erreichbar war (Issue #1696, `docs/BACKUP.md`) |
| `befehl:finanzverfahren_abgleich` | täglich 06:20 | Zahlstand aus SAP S/4HANA abgleichen: ausgeglichene Kreditorenbelege übergebener Entschädigungen gelten als ausgezahlt; ohne eingeschaltete Anbindung ohne Wirkung (Issue #593) |
| `befehl:ablage_feed_aufraeumen` | täglich 04:45 | Änderungsfeed der Ablage: Einträge älter als zwölf Monate löschen; ein älterer Cursor bekommt 410 und liest die Akten neu (Issue #154) |
| `befehl:loeschabgleich` | stündlich :15 | Löschabgleich der Dokumente mit den Quellen (Issue #787, `docs/FILE_CACHE.md`; vor dem ersten Lauf `loeschabgleich --robots` ansehen) |
| `befehl:dokumentablage` | stündlich :50 | Dokumentablage: `--aufraeumen`, mit Objektspeicher `--hochladen --aufraeumen` (Issue #788); hält mit `FILE_CACHE_MAX_TOTAL_GB` auch die Obergrenze des Dokument-Caches ein (Issue #961) |
| `befehl:generate_alerts` | täglich 07:45 | Benachrichtigungen der Abos zu Themen und Orten; nur mit `INSIGHT_SUBSCRIPTIONS_ENABLED` |
| `befehl:send_digest` | montags 08:00 | Wochenmail der Abos; nur mit `INSIGHT_SUBSCRIPTIONS_ENABLED` |
| `befehl:check_source_health` | stündlich :15 | Zustand der Quellen (Issue #231, `docs/MONITORING.md`) |
| `befehl:check_service_levels` | täglich 06:30 | Service-Level |
| `befehl:datenabgleich` | täglich 06:05 | Datenabgleich mit den Schnittstellen der Kommunen: interne Konsistenz je Kommune, Ampel im Betriebsmonitor (Issue #1525, `docs/MONITORING.md`) |
| `befehl:availability_report` | am 1. um 00:15 | Verfügbarkeitsbericht des Vormonats nach `REPORTS_ROOT`; nur mit `GATUS_URL` |
| `befehl:verify_audit_chain` | täglich 04:20 | Hash-Ketten prüfen (Issue #221; ein Befund lässt den Lauf scheitern) |
| `befehl:purge_login_attempts` | täglich 04:35 | Anmeldeversuche der Drosselung nach `LOGIN_ATTEMPT_RETENTION_DAYS` (30 Tage, Issue #366) |
| `befehl:purge_security_audit_log` | täglich 04:40 | Sicherheitsprotokoll nach Frist |
| `befehl:session_privacy_purge` | am 1. um 05:00 | DSGVO-Löschlauf mit Archivpaket |
| `befehl:session_mandatsrechte` | täglich 00:10 | Beginn und Ende der Mandatsrechte ins Prüfprotokoll und als Ereignis (`docs/session/mandatsrechte.md`) |
| `befehl:einreichung_aufraeumen` | stündlich :25 | nicht eingereichte Anlagen des Profils Einreichung nach ihrem Ablauf löschen (Issue #1228) |
| `befehl:build_meeting_packages` | jede Minute | Sitzungsmappen (Issue #218): `--limit 5 --max-seconds 240` |

Dazu die Zeitpläne aus dem Abschnitt „Worker“ (Fraktionssitzungen, Verortung, Aufräumen) und täglich um 07:15 die
E-Mails bei Neuem zu einem Vorgang (nur mit `INSIGHT_VORGANG_MAILS_ENABLED`, `docs/INSIGHT.md`, Abschnitt 7).
`python manage.py events_scheduler --list` zeigt alle mit dem zuletzt geplanten Termin; von Hand
läuft ein Befehl weiter mit `docker compose exec worker python manage.py <befehl> --trotz-zeitplan`.
Aufrufe, die nur lesen oder berichten, laufen immer: `--dry-run`, `check_source_health --report`, `datenabgleich --report`,
`check_service_levels --report`, `cache_files --stats`, `loeschabgleich --robots`, `dokumentablage`
ohne Schritt (Kennzahlen) und `availability_report` ohne `--out`.

**Auf dem Host** bleiben nur Aufgaben des Betriebssystems: die Datensicherung (`./backup.sh`,
Abschnitt „Backup“), der Journal-Alarm (`deploy/logging/journal-alert.sh`) und der Neustart
ungesunder Container (`deploy/scripts/restart-unhealthy.sh`, Abschnitt „Automatischer Neustart“).

`REPORTS_ROOT` (Vorgabe `<MEDIA_ROOT>/berichte`) liegt im Medien-Volume und damit in der Sicherung
und ist nie über `/media/` abrufbar. `check_service_levels` braucht `INSIGHT_ALERT_EMAILS` als
Empfänger und erreicht die Metriken der Anwendung über `METRICS_URL` (Compose-Vorgabe
`http://mandari:8000/metrics/`, der Dienstname der Anwendung; auf einem getrennten Worker-Server die
Adresse des Web-Servers im privaten Netz). Diese Einstellungen braucht jetzt der **Worker**; in
eigenen Compose-Dateien also auch in seiner `environment`.

### Umstellung von Host-Cron (Upgrade-Hinweis)

Bestehende Installationen hatten die Befehle oben in der Crontab des Hosts (auch `cache_files`,
`loeschabgleich` und `dokumentablage --aufraeumen` aus `docs/FILE_CACHE.md` und, bei eingeschalteten
Abos, `generate_alerts`/`send_digest`). Die Umstellung
läuft ohne Doppelläufe und ohne Lücke:

1. **Worker zuerst:** `docker compose ps worker` zeigt `healthy`, `/health/` meldet
   `"worker": "ok"`. Ohne laufenden Worker gibt es keine Zeitpläne. Im Rollenbetrieb
   („Mehrere Server“) vorher die gemeinsame Ablage für Medien und Dokument-Cache auf
   dem worker-Server einrichten – Sitzungsmappen, Personenfotos und `cache_files` laufen dort.
2. **Update einspielen.** Ab jetzt planen die Zeitpläne. Ein noch vorhandener Cron-Eintrag ruft den
   Befehl weiter auf; der erkennt, dass ein Worker seinen Zeitplan bedient (Scheduler und Runner
   für `default` leben), und endet mit dem Hinweis „läuft als Zeitplan im Worker – Aufruf
   übersprungen“ (Exit-Code 0, in seiner Logdatei). Läuft kein Worker, arbeitet der Cron-Eintrag
   wie bisher. Kontrolle nach einem Tag:

   ```bash
   grep -h "Aufruf übersprungen" /var/log/mandari-*.log | tail
   docker compose logs --since 24h worker | grep "Zeitplan befehl:"
   ```

3. **Crontab bereinigen**, wenn die Zeitpläne laufen. Erst sichern, dann die Zeilen der Befehle oben
   entfernen. Übrig bleiben nur Aufgaben des Betriebssystems (Datensicherung, Journal-Alarm, Neustart
   ungesunder Container); steht danach noch ein `manage.py`-Aufruf in der Crontab, gehört er als
   Zeitplan in den Code (`apps/common/schedules.py`):

   ```bash
   crontab -l > ~/crontab-vor-zeitplaenen-$(date +%Y%m%d).txt
   crontab -l | grep -v -E 'manage\.py (send_session_reminders|send_task_due_reminders|send_question_reminders|sync_plan_boundaries|cleanup_orphaned_accounts|sitzungen_aufraeumen|chat_nutzung_aufraeumen|demo_ablauf|anfragen_abholen|cache_files|loeschabgleich|dokumentablage|generate_alerts|send_digest|check_source_health|check_service_levels|datenabgleich|availability_report|verify_audit_chain|purge_login_attempts|purge_security_audit_log|session_privacy_purge|session_mandatsrechte|oidc_zugriffe_aufraeumen|einreichung_aufraeumen|build_meeting_packages|tresor_abgleich|finanzverfahren_abgleich|ablage_feed_aufraeumen)' | crontab -
   crontab -l | grep 'manage\.py' || echo "keine Verwaltungsbefehle mehr in der Crontab"
   ```

4. **Rückweg:** einzelne Zeitpläne abschalten mit `EVENTS_SCHEDULES_DISABLED=befehl:<name>`
   (kommagetrennt) in der `.env` und `docker compose up -d worker mandari`; ihre Termine
   verstreichen dann ohne Auftrag, und ein noch vorhandener (oder aus der Sicherung
   zurückgespielter) Cron-Eintrag läuft wieder. Beim Wiedereinschalten wird nichts nachgeholt.
   Insgesamt zurück geht es mit dem vorherigen Image (`deploy.sh rollback <tag>`) und der gesicherten
   Crontab. Beim späteren erneuten Update holt jeder Zeitplan seinen letzten verpassten Termin einmal
   nach, auch wenn ihn in der Zwischenzeit der Cron-Eintrag erledigt hat. Die Befehle sind weitgehend
   wiederholbar (Erinnerungen und Benachrichtigungen je Objekt und Frist einmal); ein Service-Level-
   oder Quellenalarm kann dabei ein zweites Mal kommen.

Nach dem Update mit der Hash-Kette (Issue #221) einmal den Altbestand verketten; bis dahin
schreiben betroffene Mandanten unverkettet weiter. Der Befehl ist wiederholbar und arbeitet in
kurzen Transaktionen:

```bash
docker compose exec mandari python manage.py audit_chain_backfill
```

Nach dem Update mit der öffentlichen Niederschrift (Issue #318) einmal die öffentliche Fassung für
bereits veröffentlichte Niederschriften erzeugen (OParl `resultsProtocol`, Bürgerportal). Der Befehl
ist wiederholbar, erzeugt nur Fehlendes und kennt `--dry-run` und `--tenant <slug>`:

```bash
docker compose exec mandari python manage.py session_publish_protocols
```

**Obergrenze des Dokument-Caches** (Issue #961, `docs/FILE_CACHE.md`, „Obergrenze der Gesamtgröße“): Standard
unbegrenzt, das Update ändert nichts (Migration `insight_core/0056`, nur eine neue Spalte). Wer die Ablage
begrenzen will, baut einen großen Bestand zuerst von Hand ab und setzt danach die Grenze; ab dann hält das
stündliche Aufräumen sie ein. `--dry-run` zeigt vorher Modus, Anzahl, Größe und Kommunen; der Lauf arbeitet in
kurzen Stapeln und ist jederzeit abbrechbar und wiederholbar. Im Container `worker` ausführen: Er hat dieselben
`OBJ_*` und dieselbe Ablage wie die Anwendung und ist direkt mit PostgreSQL verbunden. Mit PgBouncer lüde der
Container `mandari` die Ergebnisse ganz in den Speicher („PgBouncer für die Webanwendung“). Die erste Zeile muss
den erwarteten Modus nennen:

```bash
docker compose exec worker python manage.py prune_file_cache --max-gb 10 --dry-run
# mit Objektspeicher: Stichprobe per HEAD, ob die Inhalte dort liegen (fehlen welche: erst --hochladen)
docker compose exec worker python manage.py prune_file_cache --max-gb 10 --dry-run --pruefe-objektspeicher --stichprobe 500
docker compose exec worker python manage.py prune_file_cache --max-gb 10
# danach in der .env (Anwendung und Worker lesen sie über docker-compose.yml) und Neustart:
# FILE_CACHE_MAX_TOTAL_GB=10
```

Mit Objektspeicher löscht der Abbau (wie das stündliche Aufräumen) nur lokale Kopien, und nur nach erfolgreicher
Prüfung per `HEAD` (Dokumentkette #919: fehlt der Inhalt, bleibt die Kopie; ist der Objektspeicher gestört, endet der
Lauf); ohne Objektspeicher holt die Vorschau verdrängte Dokumente bei Bedarf über den Abrufweg von der Quelle,
`cache_files` lädt sie nur mit `--verdraengte`. Liegen Inhalte laut Datenbank im
Objektspeicher, ist er im Container aber nicht konfiguriert, bricht der Abbau ab und das stündliche Aufräumen setzt
die Grenze aus („Obergrenze ausgesetzt“ im Protokoll des Workers): dann `OBJ_*` prüfen. Eigene Compose-Dateien
brauchen `FILE_CACHE_MAX_TOTAL_GB` in der `environment` von Anwendung und Worker. Zurück: Variable entfernen bzw.
auf `0` setzen und neu starten; ohne Objektspeicher lädt `cache_files --verdraengte` verdrängte Dokumente wieder
nach.

Archivpakete vor der fristgerechten Löschung landen in `AUDIT_ARCHIVE_ROOT` (Vorgabe
`<MEDIA_ROOT>/audit_archive`, also im persistenten Medien-Volume und in der Sicherung; nie per
URL abrufbar) oder in einem Speicher aus `STORAGES`, dessen Alias `AUDIT_ARCHIVE_STORAGE` nennt.
`AUDIT_EXPORT_MAX_ROWS` (Vorgabe 100000) begrenzt Exporte aus der Oberfläche, größere Zeiträume
exportiert `export_audit_log`; `SECURITY_AUDIT_RETENTION_DAYS` (Vorgabe 365) ist die Frist des
Sicherheitsprotokolls, `SECURITY_AUDIT_ARCHIVE_RETENTION_DAYS` (Vorgabe 0 = keine Löschung) die Frist seiner
Archivpakete ab Ablage, `LOGIN_ATTEMPT_RETENTION_DAYS` (Vorgabe 30;
0 = keine Löschung) die der Anmeldeversuche für die Drosselung. Die Frist der Archivpakete eines Session-Mandanten
steht in dessen Datenschutz-Einstellungen (`session_privacy_purge` wendet sie an).

Die Sitzungsmappen (Gesamt-PDF und ZIP-Paket, Issue #218) erzeugt der Zeitplan
`befehl:build_meeting_packages`; die Oberfläche legt nur Anforderungen an, ohne Worker bleibt eine
Mappe bei „wird erstellt“. Im Leerlauf schreibt der Lauf nichts. Er läuft als eigener Prozess im Worker-Container (1,5 GB);
`SESSION_PACKAGE_MAX_EMBED_MB` (Vorgabe 200) und `SESSION_PACKAGE_MAX_PAGES` (Vorgabe 3000) begrenzen,
wie viele PDF- und Office-Anlagen je Mappe in das Gesamt-PDF eingebunden werden – weitere erscheinen dort als
Verweisseite und bleiben im ZIP-Paket vollständig.

**Abos zu Themen und Orten im Bürgerportal** (`/insight/benachrichtigungen/`) sind standardmäßig
abgeschaltet (`INSIGHT_SUBSCRIPTIONS_ENABLED=false`): keine Links im Portal, die Abo-Seiten antworten
mit 404, `generate_alerts` und `send_digest` brechen mit Hinweis ab. Abmelden über bereits versandte
Links bleibt möglich; Beschluss-Abos sind nicht betroffen. Eingeschaltet laufen beide Befehle als
Zeitpläne im Worker (`generate_alerts` täglich 07:45, `send_digest` montags 08:00, Abschnitt
„Geplante Aufgaben“).

**Ratsfragen im Bürgerportal** (`/insight/fragen/`) sind standardmäßig pausiert
(`INSIGHT_QUESTIONS_ENABLED=false`, docs/INSIGHT.md#3-ratsfragen): Die bisherigen Fragen und Antworten bleiben
unter ihren Adressen lesbar, mit Hinweis und ohne Antwortquoten je Person und Fraktion. Stellen, Bestätigen
und Antworten antworten mit 404, es gehen keine Mails hinaus; `send_question_reminders` endet mit Hinweis
und ohne Wirkung, der Zeitplan kann bleiben.

`availability_report` braucht `GATUS_URL` (Statusseite); ohne erreichbare Statusseite endet der
Lauf mit Exit-Code 1 (im Zeitplan: gescheiterter Auftrag).

Vor dem ersten Scharfschalten von `cleanup_orphaned_accounts` lohnt ein Probelauf mit
`--dry-run`; die Kriterien stehen in `docs/DATENSCHUTZ.md` (Abschnitt 3.2). Die Ausgaben aller
Läufe enthalten nur Zahlen, keine personenbezogenen Daten.

## 🔌 Datenbankverbindungen: Budget

Alle Dienste teilen sich **eine** PostgreSQL-Instanz. Ist deren `max_connections`
erschöpft, bekommt *jeder* Dienst `FATAL: sorry, too many clients already` — auch
einer ganz ohne eigene Last. Das passiert zum Beispiel, wenn ein Schwachstellen-Scanner
mit vielen Anfragen je Minute die Verbindungszahl über die Obergrenze treibt.

Deshalb hat jeder Dienst eine feste Obergrenze, und die Summe bleibt unter der
Obergrenze der Datenbank.

| Dienst | Obergrenze | Woher |
|---|---|---|
| mandari (Daphne, ein Prozess) | **10** | `DB_POOL_MAX` je Prozess; höchstens `DB_POOL_MAX_WAITING` Anfragen warten, der Rest bekommt 503. Mit `APP_PROCESSES` Prozessen das Vielfache, siehe „Mehrere Anwendungsprozesse“ |
| Ingestor | 30 | SQLAlchemy `pool_size=10` + `max_overflow=20` |
| Worker (Dienst `worker`, alle Rollen ohne `ocr`/`ai`) | 22 | Pool 21 ohne Abonnements (mit drei Plätzen in `text`, Issue #1107), dazu die Direktverbindung des Weckrufs; Rechnung unten |
| Worker für Texterkennung und KI (Dienst `worker-heavy`) | 7 | nur Rolle `tasks` mit `ocr` und `ai`; Rechnung unten |
| Worker für Live-Übertragungen (Dienst `worker-live`) | 7 | nur Rolle `tasks` mit `live=2`; Rechnung unten |
| Verwaltungsbefehle der Zeitpläne (eigene Prozesse im Dienst `worker`) | 8 | höchstens 4 gleichzeitig (Parallelität von `default`), je Prozess 1–2 Verbindungen; früher als Host-Cron im Anwendungscontainer |
| OCR-Worker (optional) | 30 | gleiches Image wie der Ingestor |
| Website (Wagtail) | 10 | eigener Container, eigene Datenbank |
| Weitere Anwendungen am selben Datenbankdienst | je nach Pool | eigene Container, eigene Datenbanken |
| Sicherung (`pg_dump`) | 2 | nur während des Laufs |
| Reserve für Superuser | 3 | `superuser_reserved_connections`, Postgres-Vorgabe |

Die mitgelieferte `docker-compose.yml` hat keinen OCR-Worker; dort ergeben die Zeilen
zusammen 99, davon 3 nur mit `TEXT_EXTRACTION_RUNNER=worker` (Plätze in `text`), sonst 96. Ihre Vorgabe
`POSTGRES_MAX_CONNECTIONS=100` reicht also nur knapp. Wer mehrere Anwendungsprozesse oder größere Pools
einschaltet, erhöht `POSTGRES_MAX_CONNECTIONS` (etwa auf 150) und
zieht `POSTGRES_MEM_LIMIT` mit (Abschnitt „PostgreSQL: Grundeinstellungen“, „Die Falle bei `work_mem`“).

Wer einen Dienst hinzufügt, trägt ihn hier ein **und** prüft die Summe. Mit PgBouncer vor der Anwendung ändert sich nur deren Zeile, siehe
„PgBouncer für die Webanwendung“ unten.

### Worker

Der Worker (`manage.py events_worker`) braucht so viele Verbindungen, wie seine Fäden gleichzeitig
arbeiten können. Er vergrößert seinen Pool beim Start selbst auf diese Zahl (ein höheres
`DB_POOL_MAX` bleibt) und nennt sie in seiner Startzeile („bis zu … Datenbankverbindungen“):

| Teil | Verbindungen |
|---|---|
| Hauptfaden (Lebenszeichen in `events_worker`) und Reserve | 1 + 2 |
| Rolle `sequencer` | 1 |
| Rolle `dispatch` | 1 je Abonnement |
| Rolle `tasks` | 1 (Koordinator) + Summe der Parallelität der gewählten Warteschlangen (Standard: `default` 4, `mail` 2, `index` 2, `text` 3 (nur mit `TEXT_EXTRACTION_RUNNER=worker`, sonst 0), `ocr` 1, `ai` 1, `adapter` 2, zusammen 15) |
| Rolle `scheduler` | 1 |
| Selbstprüfung des Weckrufs (mit `sequencer` oder `dispatch`) | 1 |
| Abruf von `/metrics` (außer mit `--metrics-port 0`) | 1 |
| Lauschverbindung des Weckrufs, am Pool vorbei | +1 in der Datenbank |

Mit allen Rollen und allen Standard-Warteschlangen ohne Abonnements sind das 23 aus dem Pool und
24 in der Datenbank; jedes Abonnement kommt mit einer hinzu. Der Dienst `worker` ohne `ocr` und
`ai`, mit `text=3`, braucht 21 aus dem Pool und 22 in der Datenbank, `worker-heavy`
(`--roles tasks --queues ocr,ai`) 7, ebenso `worker-live` (`--roles tasks --queues live`, `live=2`).
Die Worker verbinden sich auch dann direkt mit PostgreSQL, wenn PgBouncer vor der Anwendung läuft.

### Einstellungen der Anwendung

| Variable | Vorgabe | Bedeutung |
|---|---|---|
| `DB_POOL` | `true` | Pool an- oder abschalten. Bei SQLite ohne Wirkung |
| `DB_POOL_MIN` | `2` | Vorgehaltene Verbindungen, damit die erste Anfrage nicht wartet |
| `DB_POOL_MAX` | `10` | Obergrenze je Prozess (`MANDARI_DB_POOL_MAX`); jeder der `APP_PROCESSES` Prozesse hat einen eigenen Pool |
| `DB_POOL_MAX_WAITING` | `20` | So viele Anfragen dürfen auf eine Verbindung warten; jede weitere bekommt sofort 503. `0` = unbegrenzt |
| `DB_POOL_TIMEOUT` | `5` | Sekunden warten bei erschöpftem Pool, danach 503 |
| `DB_POOL_MAX_LIFETIME` | `1800` | Verbindungen nach dieser Zeit erneuern |

Bei eingeschaltetem Pool setzt die Anwendung `CONN_MAX_AGE` selbsttätig auf `0` —
Django verlangt das, weil sonst zwei Mechanismen dieselbe Verbindung verwalten
würden.

### Wenn der Pool leerläuft (Issue #344)

**Anzeichen:** Im Protokoll der Anwendung häufen sich `PoolTimeout: couldn't get a connection`
oder Antworten mit 503, die Datenbank selbst hat aber reichlich freie Verbindungen (Abfrage
unten). Seiten, die ganz aus dem Cache kommen, funktionieren weiter — das täuscht.

**Ursache:** Unter ASGI bekommt jede Anfrage ihren
*eigenen* Thread; eine Anfragespitze stellt also beliebig viele Threads vor die zehn
Verbindungen. Legt ein Client auf, bricht asgiref die Aufgabe ab, und Django verschickt bei
einem Teil dieser Anfragen nie `request_finished` — die Verbindung blieb dann für immer
ausgeliehen. Ein Schwachstellen-Scanner, der Dutzende Anfragen pro Sekunde schickt und sofort
auflegt, konnte so den Pool binnen Sekunden leeren, bis zum nächsten Neustart.

**Was heute dagegen schützt:**

| Schutz | Wo |
|---|---|
| Verbindung wird im Thread der View zurückgegeben, auch nach einem Abbruch | `ReleaseDatabaseConnectionsMiddleware`, ganz vorn in `MIDDLEWARE` |
| Fehlerseiten geben ihre Verbindung zurück (Django rendert sie unter ASGI in Executor-Threads, die nie eine Anfrage abschließen) | Dekorator an `handler_400/403/404/500` in `mandari/urls.py` |
| Eigene Threads geben ihre Verbindung zurück | Dekorator `releases_db_connections` (Readiness-Prüfung); Hintergrundarbeit läuft nicht mehr in Fäden des Webprozesses, sondern als Auftrag oder Zeitplan im Worker (Issue #515) |
| Eine Welle prallt schnell ab, statt Threads zu stapeln | `DB_POOL_MAX_WAITING`, `DB_POOL_TIMEOUT` |
| Leerer Pool liefert 503 mit `Retry-After`, ohne selbst die Datenbank zu brauchen | `DatabaseErrorMiddleware`, `handler_500` |
| Festgefahrener Pool wird erkannt | `/health/live/` antwortet 503, wenn eine Minute lang keine Verbindung zurückkam, die Datenbank aber erreichbar ist |
| Offensichtliche Scanner-Pfade erreichen die Anwendung gar nicht | Block `@scanner` im `Caddyfile` |

Wer eigene Hintergrund-Threads schreibt, die die Datenbank benutzen, versieht die
Thread-Funktion mit `@releases_db_connections` (aus `apps.common.db_connections`). Ein
Thread, der seine Verbindung nicht selbst schließt, nimmt sie mit ins Grab.

Den Zustand des Pools zeigt der Metriken-Endpunkt (`mandari_db_pool_connections`).

### Automatischer Neustart

Kubernetes startet einen Pod mit roter Liveness von selbst neu. **Docker Compose tut das
nicht** — ein ungesunder Container läuft einfach weiter. Dafür liegt
`deploy/scripts/restart-unhealthy.sh` bei: Es startet jeden Container mit dem Label
`mandari.autoheal=true` neu, den Docker als `unhealthy` meldet, höchstens einmal je fünf
Minuten, und schreibt jeden Neustart ins Systemprotokoll (Kennung `mandari-autoheal`).
Einrichtung, z. B. per Cron:

```
* * * * * root sh /opt/mandari/deploy/scripts/restart-unhealthy.sh >> /var/log/mandari-autoheal.log 2>&1
```

Ein Neustart ist die Notbremse, keine Lösung. Taucht `mandari-autoheal` im Protokoll auf,
lohnt der Blick, *warum* der Pool festgefahren war.

### Prüfen, was tatsächlich offen ist

```bash
docker exec mandari-postgres psql -U mandari -d postgres -c "
select datname, count(*) as verbindungen, count(*) filter (where state='idle') as idle
from pg_stat_activity where backend_type='client backend' group by 1 order by 2 desc;"
```


### Wenn der Ingestor der Engpass wird

Der Ingestor darf mit 30 Verbindungen mehr als die Anwendung. Das ist historisch
und nicht gemessen — wer hier Luft braucht, kürzt zuerst dort
(`ingestor/src/storage/database.py`, `pool_size` und `max_overflow`).

## PgBouncer für die Webanwendung (optional, Issue #1060)

Ohne Pooler hält jede Anfrage eine PostgreSQL-Verbindung für ihre ganze Dauer, auch während das
Template gerendert wird. PgBouncer im Transaktionsmodus gibt die Serververbindung nach jeder
Transaktion zurück. Die Anwendung kann dann mehr Verbindungen zu PgBouncer halten, PostgreSQL sieht
davon nur so viele, wie gerade Anweisungen laufen, höchstens `DEFAULT_POOL_SIZE`.

**Wann es sich lohnt:**

- mehrere Anwendungsprozesse (`APP_PROCESSES`, „Mehrere Anwendungsprozesse“ unten) oder mehrere
  web-Server: Ohne Pooler wächst die Summe ihrer Pools gegen `max_connections`;
- Lastspitzen, bei denen der Pool der Anwendung (10 Verbindungen) leerläuft, obwohl PostgreSQL
  Luft hätte (etwa bei Schwachstellen-Scannern).

Ein einzelner Prozess bei normaler Last braucht es nicht. Ohne Profil und Schalter ändert sich nichts.

**Was über PgBouncer geht:**

| Dienst | Verbindung | Grund |
|---|---|---|
| `mandari` (Webanwendung) | über PgBouncer | `DB_PGBOUNCER=true` stellt sie auf den Transaktionsmodus ein |
| Migrationen (`migrate`, `safemigrate`) | direkt über `DB_DIRECT_URL` | auch im Container `mandari` (`update.sh`, `install.sh`, `deploy.sh`, von Hand) |
| `events_after_restore` | direkt über `DB_DIRECT_URL` | `backup.sh` startet es bei der Wiederherstellung, wenn nur `postgres` läuft |
| Vollbauten der Suche (`reindex_elasticsearch`, `suchindex_schatten`, `vektorindex`) | direkt über `DB_DIRECT_URL` | lesen ganze Tabellen mit `.iterator()`; über PgBouncer ohne serverseitige Cursor läge jede Abfrage ganz im Speicher |
| `worker`, `worker-heavy`, `worker-live` | direkt | Weckruf per `LISTEN`, lange Aufträge mit `.iterator()` |
| `ingestor` | direkt | sitzungsgebundene Advisory-Sperre |
| `website` | direkt | nicht auf den Transaktionsmodus eingestellt |

Die Worker erben die Umgebung der Anwendung über den Anker `x-app-environment`; die Verbindung zu
PgBouncer setzt nur der Dienst `mandari` selbst, die Worker behalten `DATABASE_URL` zu `postgres`.

**Was `DB_PGBOUNCER=true` in der Anwendung ändert:**

- `DISABLE_SERVER_SIDE_CURSORS`: `.iterator()` holt das Ergebnis auf einmal statt blockweise über
  einen Cursor. Der Cursor läge auf einer Serververbindung, die der nächste Block nicht mehr bekommt
  (`cursor … does not exist`). Große Ergebnisse, etwa der Export des Prüfprotokolls oder die
  Sitemaps, brauchen dafür mehr Speicher im Webprozess. Das gilt auch für Verwaltungsbefehle, die
  von Hand im Container `mandari` laufen (etwa `backfill_paper_locations`, `prune_file_cache`): Sie
  laden die Ergebnisse von `.iterator()` ganz in den Speicher des Containers (1 GB). Große
  Wartungsbefehle deshalb im Container `worker` starten, der direkt verbunden ist:
  `docker compose exec worker python manage.py …`.
- `prepare_threshold = None`: keine vorbereiteten Anweisungen. Django bindet Parameter ohnehin auf
  der Clientseite, PgBouncer braucht deshalb kein `max_prepared_statements`.
- Startparameter: Die Anwendung schickt nur `user`, `database` und `client_encoding`, die PgBouncer
  alle kennt; `ignore_startup_parameters` bleibt bei der Vorgabe des Images.
- Der Pool der Anwendung bleibt an und darf größer werden (`MANDARI_DB_POOL_MAX`).

### Einschalten (ein Server)

1. Verbindungsrechnung prüfen (unten).
2. In der `.env` ergänzen. Die ersten drei Zeilen gehören zusammen: Zeigt die Anwendung ohne den
   Schalter auf PgBouncer, scheitern Seiten mit `.iterator()` unter Last.
   ```
   COMPOSE_PROFILES=pgbouncer
   MANDARI_DB_HOST=pgbouncer
   MANDARI_DB_PGBOUNCER=true
   MANDARI_DB_POOL_MAX=30
   ```
3. PgBouncer starten und auf `healthy` warten:
   `docker compose up -d pgbouncer && docker compose ps pgbouncer`
4. Anwendung neu erstellen: `docker compose up -d mandari`. Ihr Start wartet bis etwa eine Minute,
   bis die Datenbank über PgBouncer erreichbar ist; PgBouncer startet sie nicht mit.
5. Prüfen: `/health/ready/` antwortet mit `ok`, und
   ```bash
   docker compose exec mandari python manage.py shell -c \
     "from django.db import connection as c; print(c.settings_dict['HOST'], c.settings_dict['DISABLE_SERVER_SIDE_CURSORS'])"
   # → pgbouncer True
   ```

`update.sh` tauscht nur die Anwendungs-Images und lässt den laufenden PgBouncer stehen; seine
Migrationen laufen über `DB_DIRECT_URL` direkt. Erst einschalten, wenn ein Image mit Issue #1060
läuft: Ältere Images kennen `DB_PGBOUNCER` nicht.

**Docker Compose:** Für einen Server genügt dieselbe Version wie bisher; die Basisdatei nutzt für
PgBouncer nur Profile. Die Rollen unter `deploy/roles/` brauchen Docker Compose ab 2.24.4
(`!reset`, `!override`).

**Mehrere Server:** Auf dem Datenserver `COMPOSE_PROFILES=pgbouncer` (Port 6432 an `DATA_BIND`),
auf den web-Servern `DATA_PG_PORT=6432` und `MANDARI_DB_PGBOUNCER=true`. `deploy/roles/web.yml`
setzt `DB_DIRECT_URL` auf Port 5432 des Datenservers und verbindet die Website direkt; alle Dienste
der Rolle worker verbinden sich direkt („Mehrere Server“).

**Kubernetes (Helm):** Das Chart bringt keinen PgBouncer mit, und `DATABASE_URL` kommt dort aus
einem Secret für Anwendung, Worker, Ingestor und Migrations-Job zugleich. Einen Pooler nur vor den
Anwendungs-Pods deckt es nicht ab.

**Server-Compose außerhalb des Repos:** Wer eine eigene Compose-Datei pflegt, übernimmt dieselben
Punkte von Hand: den Dienst `pgbouncer` (nur im internen Netz), im Dienst `mandari` `DATABASE_URL`
auf PgBouncer, `DB_PGBOUNCER=true`, `DB_DIRECT_URL` direkt zu PostgreSQL und gegebenenfalls
`DB_POOL_MAX`; Worker, Ingestor und Website behalten ihre Direktverbindung, auch wenn
sie Umgebung von der Anwendung erben (YAML-Anker, `extends`).

### Verbindungsrechnung

Zwei Seiten, jede mit eigener Grenze:

1. **Anwendung → PgBouncer:** `MANDARI_DB_POOL_MAX` je Prozess × Prozesse, dazu ein bis zwei je
   Verwaltungsbefehl per `docker compose exec`, ≤ `MAX_CLIENT_CONN` (`PGBOUNCER_MAX_CLIENT_CONN`,
   Vorgabe 200).
2. **PgBouncer → PostgreSQL:** `DEFAULT_POOL_SIZE` (`PGBOUNCER_DEFAULT_POOL_SIZE`, Vorgabe 20) +
   Worker + Ingestor + übrige Dienste + Reserve ≤ `max_connections`. `DEFAULT_POOL_SIZE` gilt je
   Datenbank und Benutzer; im Einzelserver lässt PgBouncer nur die Datenbank der Anwendung durch.

Beispiel: Einzelserver mit der mitgelieferten `docker-compose.yml` (ohne OCR-Worker und weitere Anwendungen)
und `max_connections` 200:

| | ohne PgBouncer | mit PgBouncer |
|---|---|---|
| Anwendung zu PostgreSQL | 10 (`DB_POOL_MAX`) | 20 (`DEFAULT_POOL_SIZE`) |
| übrige Dienste (Budget oben ohne Anwendung, OCR-Worker und weitere Anwendungen) | 91 | 91 |
| **Summe in PostgreSQL** | **101** | **111** |
| Reserve bis 200 | 99 | 89 |
| Anwendung zu PgBouncer | – | 30 (`MANDARI_DB_POOL_MAX`) von 200 (`MAX_CLIENT_CONN`) |

Mit PgBouncer bedient die Anwendung also dreimal so viele Anfragen mit Datenbankzugriff zugleich
und belegt in PostgreSQL höchstens 20 Verbindungen. Wer PostgreSQL nicht stärker belasten will als
bisher, setzt `PGBOUNCER_DEFAULT_POOL_SIZE=10`; dann warten Anweisungen bei Spitzen kurz in
PgBouncer. Mehrere Anwendungsprozesse (#718) teilen sich dieselben 20: Bei vier Prozessen mit je 30
sind es 120 Verbindungen zu PgBouncer, in PostgreSQL bleibt es bei 20.

### Überwachen

- Docker-Healthcheck des Dienstes `pgbouncer` (`pg_isready` gegen PgBouncer selbst):
  `docker compose ps pgbouncer`.
- Den Weg Anwendung → PgBouncer → PostgreSQL prüft `/health/ready/` (Prüfung `database`). Fällt
  PgBouncer aus, wird die Readiness rot; ein Endpunkt der Statusseite (Gatus) auf `/health/ready/`
  deckt PgBouncer also mit ab. PgBouncer selbst hat keinen Port nach außen.
- Auslastung, lesend über die Konsole (`STATS_USERS`), ohne das Passwort anzuzeigen:
  ```bash
  docker exec mandari-pgbouncer sh -c \
    'PGPASSWORD="$DB_PASSWORD" psql -h 127.0.0.1 -U "$DB_USER" pgbouncer -c "SHOW POOLS;"'
  ```
  `cl_waiting` über längere Zeit größer als 0 heißt: `DEFAULT_POOL_SIZE` ist zu klein.

### Rückweg

Nichts in der Datenbank hängt an PgBouncer; der Wechsel geht jederzeit zurück.

**Vor einem Rückfall auf ein Image vor Issue #1060** (`update.sh --tag`, Rückfall in `deploy.sh`)
PgBouncer zuerst abschalten: Ein älteres Image kennt `DB_PGBOUNCER` nicht und nutzt serverseitige
Cursor über den Pooler.

1. In der `.env` `MANDARI_DB_HOST`, `MANDARI_DB_PGBOUNCER` und `MANDARI_DB_POOL_MAX` entfernen.
2. `docker compose up -d mandari`: Die Anwendung verbindet sich wieder direkt mit `postgres`.
3. `docker compose stop pgbouncer && docker compose rm -f pgbouncer`, danach `pgbouncer` aus
   `COMPOSE_PROFILES` streichen.

Erst die Anwendung umstellen, dann PgBouncer anhalten; sonst findet sie bis zum Neustart keine
Datenbank.

## Mehrere Anwendungsprozesse (Issue #718)

Ein Anwendungsprozess (Daphne) trägt rund 15 Anfragen je Sekunde innerhalb der Zielwerte, sättigt bei rund
20 und nutzt dabei höchstens etwa anderthalb Kerne (`docs/LASTTESTS.md`, Abschnitt 5). Weitere Kerne nutzt
die Anwendung nur mit weiteren Prozessen. `APP_PROCESSES` stellt ihre Zahl im Dienst `mandari` ein,
Vorgabe 1. Empfehlung nach Größenklasse (`docs/LASTTESTS.md`, Abschnitt 6): klein 1, mittel 2, groß 8.

### Einschalten

1. Verbindungsbudget und Speicher prüfen (unten).
2. In der `.env` ergänzen, z. B. für vier Prozesse:
   ```
   APP_PROCESSES=4
   MANDARI_MEM_LIMIT=4g
   ```
3. Anwendung neu erstellen: `docker compose up -d mandari`.
4. Prüfen: Die Startzeile (`docker compose logs mandari | grep app_processes`) nennt Prozesse, Prüfports
   und Verbindungen. Jeden Prozess einzeln über seinen Prüfport:
   ```bash
   docker compose exec mandari sh -c 'for p in $(seq 8101 $((8100 + APP_PROCESSES))); do
     curl -s -o /dev/null -w "$p %{http_code}\n" http://localhost:$p/health/live/; done'
   ```

**Rückweg:** die Zeilen aus der `.env` entfernen und `docker compose up -d mandari`. Mit einem Prozess
startet der Container Daphne genau wie vor #718.

### Wie es arbeitet

`mandari/docker-entrypoint.sh` startet `python -m mandari.app_processes` (Einzelheiten im Modul).

| | ein Prozess (Vorgabe) | mehrere Prozesse |
|---|---|---|
| Start | ersetzt sich per `exec` durch `daphne --bind 0.0.0.0 --port 8000 …` wie bisher | startet die Daphne-Prozesse und bleibt als Hauptprozess des Containers |
| Port 8000 | Daphne | jeder Prozess hat einen eigenen Socket (`SO_REUSEPORT`), der Kernel verteilt neue Verbindungen gleichmäßig |
| Caddy, Docker-Healthcheck, `METRICS_URL` | unverändert | unverändert, alle an Port 8000 |
| Prüfung | Docker-Healthcheck (`/health/live/`) | dazu je Prozess `/health/live/` über `127.0.0.1:8101`, `8102`, … alle 10 s; nach drei Fehlschlägen in Folge (festgefahrener Pool, #344) wird nur dieser Prozess neu gestartet |
| Absturz | der Container endet, Docker startet ihn neu | nur dieser Prozess wird neu gestartet; endet er in den ersten 30 s nach seinem Start (Startfehler), endet der Container |
| Herunterfahren | SIGTERM an Daphne | SIGTERM an alle Prozesse, wer nach 8 s noch läuft, bekommt SIGKILL |
| `/metrics/` | Werte des Prozesses | Zähler und Histogramme über alle Prozesse summiert (`PROMETHEUS_MULTIPROC_DIR`); `mandari_db_pool_*` gilt für den Prozess, der den Abruf beantwortet; `process_*` und `python_*` entfallen |
| WebSocket | Channel-Layer in Redis | ebenso: Verbindungen zu derselben Sitzung oder demselben Dokument in verschiedenen Prozessen erreichen sich über Redis. Ist `REDIS_URL` leer, startet die Anwendung mit mehreren Prozessen nicht |

Der Docker-Healthcheck erreicht einen beliebigen Prozess; jeden einzelnen prüft `mandari.app_processes`.
Endet ein Prozess, nehmen die übrigen seine neuen Verbindungen an. Sein Nachfolger bekommt den Socket schon
beim Start: Verbindungen, die bis zu seiner Bereitschaft auf ihn fallen, warten einige Sekunden.

### Speicher

`mem_limit` gilt für alle Prozesse des Containers zusammen. Unter Last belegt ein Prozess 300 bis 480 MB
(`docs/LASTTESTS.md`); wir empfehlen 1 GB je Prozess, also `MANDARI_MEM_LIMIT` = `APP_PROCESSES` × 1 GB
(Vorgabe `1g`). Liegt die Grenze unter 512 MB je Prozess, warnt die Startzeile. Reicht der Speicher nicht,
beendet der Kernel einen Prozess; er wird neu gestartet, die übrigen laufen weiter. Verwaltungsbefehle per
`docker compose exec mandari …` laufen im selben Speicher; große Wartungsbefehle deshalb im Container `worker`.

### Verbindungsbudget

Jeder Prozess hat einen eigenen Pool mit `DB_POOL_MAX` Verbindungen (`MANDARI_DB_POOL_MAX`, Vorgabe 10).
Die Anwendung belegt also bis zu `APP_PROCESSES` × `DB_POOL_MAX`:

| | ohne PgBouncer | mit PgBouncer |
|---|---|---|
| Anwendung zu PostgreSQL | `APP_PROCESSES` × `DB_POOL_MAX`, bei vier Prozessen 40 | höchstens `PGBOUNCER_DEFAULT_POOL_SIZE` (Vorgabe 20), gleich wie viele Prozesse |
| Anwendung zu PgBouncer | – | `APP_PROCESSES` × `MANDARI_DB_POOL_MAX`, bei vier Prozessen mit je 30 also 120, höchstens `PGBOUNCER_MAX_CLIENT_CONN` (Vorgabe 200) |
| `max_connections` | um (`APP_PROCESSES` − 1) × `DB_POOL_MAX` erhöhen (`POSTGRES_MAX_CONNECTIONS`) | bleibt |

Die Dienste der `docker-compose.yml` brauchen nach dem Budget oben schon mit einem Prozess fast alle
100 Verbindungen der Vorgabe `POSTGRES_MAX_CONNECTIONS`. Ohne PgBouncer gehört die Erhöhung deshalb zu
jedem zusätzlichen Prozess; ab zwei Prozessen empfehlen wir PgBouncer („PgBouncer für die Webanwendung“).
Die Startzeile nennt die Rechnung („je Prozess bis zu DB_POOL_MAX=… Datenbankverbindungen“).

**Mehrere Server:** `APP_PROCESSES` gilt je web-Server (`deploy/roles/web.yml`); im Budget zählen
Prozesse × Server. **Kubernetes (Helm):** Dort skaliert `app.replicas` die Pods, je Pod ein Prozess
(`APP_PROCESSES` bleibt ungesetzt).

## Eigene Prozessrolle für das Bürgerportal (Issue #1593)

Ein Image, mehrere Rollen: Neben der Anwendung (`mandari`, Rolle `web-app`) kann ein eigener Dienst `web-public`
die Seiten des Bürgerportals beantworten. Er hat einen eigenen Datenbank-Pool, eine eigene Zahl an Prozessen und
eine eigene Speichergrenze. So halten viele Besucher oder Crawler im Portal die Arbeitsbereiche von Work und
Session nicht auf, und umgekehrt. Ohne Einschalten bleibt alles wie bisher.

| | `mandari` (`web-app`) | `web-public` |
|---|---|---|
| Adressen | alle | nur die des Bürgerportals (`/insight/`, `/public/`, `/sitemap-insight-…`) und die Betriebsadressen (`/health/`, `/metrics/`, `/static/`, `/media/`); alles andere 404, auch bei direktem Zugriff |
| WebSocket | Work und Session | keine (das Portal hat keine) |
| Prozesse, Pool, Speicher | `APP_PROCESSES`, `MANDARI_DB_POOL_MAX`, `MANDARI_MEM_LIMIT` | `WEB_PUBLIC_PROCESSES`, `WEB_PUBLIC_DB_POOL_MAX`, `WEB_PUBLIC_MEM_LIMIT` (Vorgaben 1, 10, `1g`) |
| Datenbank, Cache, Sitzungen, Ablagen | gemeinsam | gemeinsam (über PgBouncer, wenn die Anwendung ihn nutzt) |

Die Rolle stellt die Umgebungsvariable `PROZESSROLLE` ein (`web-app` oder `web-public`, `apps/common/prozessrolle.py`);
die Systemprüfung meldet `web-public` ohne Bürgerportal (`MODUL_PORTAL=aus`). Anmeldung, Merkliste und Abos
funktionieren über beide Rollen hinweg, weil beide dieselbe Sitzung lesen; Anmelden selbst geht über `mandari`.

### Einschalten (Docker Compose)

1. Verbindungsbudget prüfen: `web-public` belegt zusätzlich `WEB_PUBLIC_PROCESSES` × `WEB_PUBLIC_DB_POOL_MAX`
   Verbindungen (Rechnung wie in „Mehrere Anwendungsprozesse“, „Verbindungsbudget“).
2. In der `.env` ergänzen (mehrere Profile mit Komma, etwa `COMPOSE_PROFILES=pgbouncer,web-public`):
   ```
   COMPOSE_PROFILES=web-public
   PORTAL_UPSTREAMS="web-public:8000 mandari:8000"
   ```
3. Dienst starten, dann Caddy mit der neuen Weiche: `docker compose up -d web-public` und, sobald er gesund ist
   (`docker compose ps web-public`), `docker compose up -d caddy`.
4. Prüfen: `docker compose ps web-public` zeigt `healthy`; Aufrufe von Seiten des Portals erscheinen in
   `docker compose logs web-public`, `/work/` weiter in denen von `mandari`. Direkt am Dienst antwortet
   `docker compose exec web-public curl -s -o /dev/null -w "%{http_code}" http://localhost:8000/work/` mit 404.

Caddy schickt die Adressen des Portals an das erste gesunde Ziel aus `PORTAL_UPSTREAMS` (`lb_policy first`, Prüfung
über `/health/`). Fällt `web-public` aus oder wird neu erstellt, beantwortet `mandari` das Portal, bis er wieder
gesund ist.

**Rückweg:** `web-public` aus `COMPOSE_PROFILES` nehmen (die Zeile entfernen, wenn es das einzige Profil war) und
`PORTAL_UPSTREAMS` entfernen, `docker compose up -d caddy`, dann `docker compose rm -sf web-public`.

**Updates:** `update.sh` und `deploy/scripts/deploy.sh` bringen `web-public` direkt nach der Anwendung auf den neuen
Stand und beim Rückfall mit ihr zurück, sobald Compose den Dienst kennt (Profil aktiv). Wird er nach dem Tausch nicht
gesund, läuft das Update weiter, und `mandari` beantwortet das Portal.

**Eigene Hosts (`PORTAL_HOSTS`):** Einen ganzen Host eines Portals nicht an `web-public` schicken, sondern wie im
mitgelieferten Caddyfile nur dessen Portal-Adressen: `/robots.txt`, `/feedback/` oder das Manifest beantwortet nur
`mandari`. Für eigene Domains der Kommunenportale (`PORTAL_DOMAINS`, `docs/KOMMUNENPORTAL.md`) macht das der
mitgelieferte Caddyfile schon so.

**Mehrere Server:** `web-public` läuft mit `deploy/roles/web.yml` auf den web-Servern, mit denselben Verbindungen
wie `mandari` (`DATA_HOST`, `DATA_PG_PORT`); auf data- und worker-Servern ist er aus. Im Verbindungsbudget zählen
seine Pools je web-Server.

**Kubernetes (Helm):** `webPublic.enabled=true` legt Deployment und Service `<release>-web-public` an (Pod wie die
Anwendung, mit Webserver davor), `webPublic.replicas`, `webPublic.resources` und `webPublic.dbPoolMax` stellen
Pods, Grenzen und Pool ein. Der Ingress schickt `/insight` und `/public` dorthin; die Sitemaps
(`/sitemap-insight-…`) beantwortet weiter die Anwendung, weil ein Ingress nur ganze Pfadabschnitte vergleicht.

## Protokolle

Container-Logs laufen auf Produktionshosts über `journald` (90 Tage, höchstens 8 GB,
überstehen die Neuerstellung von Containern), das Zugriffslog von Caddy 14 Tage, das
fachliche Audit-Log je Mandant in der Datenbank. Einrichtung:

```bash
sudo sh deploy/logging/install.sh mandari admin@example.org      # journald-Drop-in, logrotate, Überlaufwarnung
docker compose -f docker-compose.yml -f deploy/logging/docker-compose.journald.yml up -d
```

Das mitgelieferte `Caddyfile` hält das Zugriffslog bereits 14 Tage (`roll_keep_for 336h`); nur ein selbst
gepflegtes Caddyfile braucht die Angabe in jedem `log { output file … }`-Block, danach
`docker compose restart caddy`. `caddy reload` scheitert, solange das Caddyfile wie das mitgelieferte die
Admin-API abschaltet (`admin off`).

Fristen, Begründungen, Sicherung und Zugriffsschutz: [docs/PROTOKOLLIERUNG.md](docs/PROTOKOLLIERUNG.md)
(Übersicht und Abschnitt 12).

## 🚨 Troubleshooting

Container heißen nach `COMPOSE_PROJECT_NAME` (Vorgabe `mandari`, Dienst `mandari`).

### Deployment schlägt fehl

```bash
# 1. Logs prüfen
docker compose logs --tail=100 mandari

# 2. Container-Status
docker compose ps

# 3. Health-Check manuell
curl -s https://<domain>/health/ready/

# 4. Einstellungen und Dienste prüfen (Abschnitt „Konfiguration prüfen“)
docker compose exec mandari python manage.py doctor
```

### Container startet nicht

```bash
# Logs anschauen
docker logs mandari

# Container neu starten
docker compose restart mandari

# Alles neu starten
docker compose down && docker compose up -d
```

---

## 📊 Monitoring

```bash
docker compose ps                # Status aller Dienste
docker compose logs -f mandari   # Live-Logs der Anwendung
```

Health-Endpunkte (`/health/`, `/health/live/`, `/health/ready/`, `/health/worker/`), Metriken, Alarme und
Statusseite: [docs/MONITORING.md](docs/MONITORING.md), Abschnitte „Liveness und Readiness“ und „Metriken“.

---

## 🔒 Sicherheit

- TLS: Caddy holt und erneuert die Zertifikate selbst
- Alle Secrets in der `.env` (nie im Code!); `install.sh` erzeugt sie. Verschlüsselt ablegen lassen sie sich mit
  `deploy/geheimnisse` (Abschnitt „Geheimnisse verschlüsselt ablegen“)
- Daten verschlüsselt (AES-256-GCM)
- Härtung des Hosts (SSH nur mit Schlüssel, fail2ban) richtet der Installer nicht ein; sie liegt beim
  Betreiber. Für die Firewall gibt es unten eine Vorlage

### Container-Härtung

`docker-compose.yml` schränkt ein, was ein Angreifer nach einem Einbruch in einen Container noch könnte. Alles ist
standardmäßig an, einzurichten ist nichts.

| Maßnahme | Eigene Images (Anwendung, Worker, Ingestor) | Zusatzdienste |
|----------|---------------------------------------------|---------------|
| Dateisystem nur lesbar | ja; beschreibbar sind die Volumes und `/tmp` | Caddy, Valkey, PgBouncer |
| Kein Programmstart aus `/tmp` (`noexec`) | ja | PgBouncer |
| Rechte des Kernels (`cap_drop: ALL`) | keine | nur die nötigen, etwa Ports 80 und 443 für Caddy |
| Systemaufrufe (seccomp) | eigenes Profil, 251 statt 359 Aufrufe ([deploy/seccomp](deploy/seccomp/README.md)) | Standardprofil von Docker |
| Keine neuen Rechte (`no-new-privileges`) | ja | ja |

Der Code in den Images gehört root, die Anwendung kann ihn auch ohne nur lesbares Dateisystem nicht ändern.
Zwischendateien (Uploads, PDFs, Exporte) liegen auf der Platte in den Volumes `mandari_tmp` und `mandari_ingestor_tmp`
(`TMPDIR=/var/tmp`). Sie gehören in keine Sicherung; der Start der Anwendung löscht Reste, die älter als ein Tag sind.

**Beim ersten Update auf 0.17** legt `docker compose up -d` jeden Container einmal neu an, auch PostgreSQL und Valkey:
Das dauert unter einer Minute, in der die Anwendung nicht antwortet. `docker cp` in einen dieser Container geht danach
nicht mehr. Dateien kommen über die Standardeingabe hinein:

```bash
docker exec -i mandari python manage.py shell -c "import sys; exec(sys.stdin.buffer.read())" < skript.py
docker exec -i mandari sh -c 'cat > /var/tmp/daten.csv' < daten.csv
```

`docker exec -u root` hilft im Container nicht mehr weiter: Ohne die Rechte des Kernels darf auch root die Dateien der
Anwendung nicht ändern. Befehle deshalb ohne `-u root` ausführen, sie laufen dann als Benutzer der Anwendung.

**Rückweg**, falls eine Funktion mit `Read-only file system` oder `Operation not permitted` scheitert: in der `.env`
`CONTAINER_NUR_LESBAR=false` oder `SECCOMP_PROFIL=unconfined` setzen, dann `docker compose up -d`. Bitte melden, damit
die Ausnahme in die Vorlage kommt.

**Auch Volumes ohne Programmstart (empfohlen):** Docker kennt für Volumes kein `noexec`, der Server kann es aber für den
ganzen Ordner setzen. Aus einem hochgeladenen Dokument lässt sich dann auch über Umwege kein Programm und keine
Bibliothek laden. Eine Zeile in `/etc/fstab`, wirksam nach `mount -a` und einem Neustart der Container:

```text
/var/lib/docker/volumes /var/lib/docker/volumes none bind,noexec,nosuid,nodev,x-systemd.before=docker.service 0 0
```

Nicht auf einem Server, auf dem andere Projekte Programme aus Volumes starten (etwa `node_modules` in einem Volume).

### Firewall des Servers

**Eingehend** braucht mandari nur 80 und 443 (TCP), dazu SSH für die Verwaltung. Mit ufw:

```bash
sudo ufw default deny incoming
sudo ufw allow OpenSSH
sudo ufw allow 80,443/tcp
sudo ufw enable
```

Veröffentlichte Ports von Containern stellt Docker an ufw vorbei bereit. Von mandari sind das nur 80 und 443 (Caddy);
Datenbank, Cache und Suchindex veröffentlichen keinen Port.

**Ausgehend** erreichen die Container ohne weitere Regeln jedes Ziel. `deploy/scripts/firewall.sh` beschränkt sie auf
das, was mandari braucht: einander, DNS und öffentliche Adressen auf den Ports für HTTP(S), Mailversand und Postfach.
Private Netze, die Metadaten des Hosters (`169.254.169.254`) und alle anderen Ports sind danach gesperrt.

```bash
sudo deploy/scripts/firewall.sh einrichten   # setzt die Regeln und hält sie aktuell (systemd-Zeitgeber)
sudo deploy/scripts/firewall.sh status       # Regeln mit Zählern
journalctl -k -g mandari-aus                 # was abgewiesen wurde
sudo deploy/scripts/firewall.sh entfernen    # Rückweg
```

Steht etwas im eigenen Netz oder auf einem anderen Port, kommt es vorher in die `.env`; nach einer Änderung einmal
`sudo deploy/scripts/firewall.sh anwenden`:

| Variable | Beispiel | Wirkung |
|----------|----------|---------|
| `AUSGEHEND_ZIELE` | `10.20.0.15=443,10.30.0.0/24` | Adressen oder Netze, die erreichbar bleiben, wahlweise mit `=Port` (TCP): Ratsinformationssystem im Verwaltungsnetz, eigener Mailserver, Objektspeicher, Datenserver bei mehreren Servern |
| `AUSGEHEND_PORTS` | `80,443,587` | Ports zu öffentlichen Adressen (Vorgabe `80,443,25,465,587,2525,993`) |

Die Regeln hängen an `DOCKER-USER`, der Kette, die Docker für eigene Regeln vorsieht, und gelten nur für das Netz
dieser Installation. Den Weg vom Container zum Server selbst regelt `ufw default deny incoming`. Das Helm-Chart bringt
dieselbe Einschränkung als NetworkPolicy mit ([deploy/kubernetes/README.md](deploy/kubernetes/README.md),
„Ausgehende Verbindungen“).

### Geheimnisse verschlüsselt ablegen

In der `.env` stehen Schlüssel und Passwörter im Klartext, geschützt nur durch die Rechte der Datei, und Docker schreibt
sie noch einmal in die Konfiguration jedes Containers. `deploy/geheimnisse` legt sie stattdessen in eine Datei, die
`systemd-creds` verschlüsselt: mit dem Schlüssel des Servers und, wo es eines gibt, mit dem TPM. Entschlüsselt liegen
sie nur im Arbeitsspeicher unter `/run`, und jeder Dienst sieht nur seine eigenen. Voraussetzungen: mandari ab 0.16 und
systemd ab 250 (Debian 12, Ubuntu 24.04 oder neuer), eine Installation auf einem Server.

```bash
sudo deploy/geheimnisse/geheimnisse.sh einrichten   # verschlüsselt, leert die .env, richtet den Start ein
docker compose up -d --force-recreate               # Dienste lesen ab jetzt die Dateien (kurze Unterbrechung)
sudo deploy/geheimnisse/geheimnisse.sh status       # welche Geheimnisse verschlüsselt liegen (nur Namen)
docker compose exec -T mandari python manage.py doctor --env-datei - < .env
```

**Vorher** `ENCRYPTION_MASTER_KEY` und die Passphrase der Sicherung außerhalb des Servers verwahren: Die verschlüsselte
Datei `/etc/mandari/<projekt>-geheimnisse.cred` lässt sich nur auf diesem Server öffnen.

**Was sich danach ändert:**

- **Einen Wert ändern:** `NAME=neuer-wert` in die `.env` schreiben, `einrichten` noch einmal aufrufen und die Dienste neu
  erstellen. `NAME=` ohne Wert löscht das Geheimnis. Das Skript nimmt die Zeile aus der `.env` wieder heraus.
- **Sicherung und Updates:** `backup.sh` setzt die vollständige Konfiguration für das Archiv zusammen und braucht dafür
  root, ebenso `update.sh`, das vorher sichert. Die nächtlichen Aufrufe von beiden (`backup.sh`, `update.sh --auto`) aus
  der eigenen Crontab in die von root umziehen (`sudo crontab -e`), sonst bleiben Sicherung und automatische Updates
  aus. Das Git-Verzeichnis gehört danach weiter dem bisherigen Konto. Wer `deploy/backup` betreibt, bindet
  dort das entschlüsselte Verzeichnis ein ([docs/BACKUP.md](docs/BACKUP.md), „Was gesichert wird“); sonst fehlt der
  Sicherung der `ENCRYPTION_MASTER_KEY`.
- **Wiederherstellen:** Auf einem anderen Server entsteht wieder eine `.env` im Klartext; danach dort `einrichten`.
- **Neustart des Servers:** Der Dienst `<projekt>-geheimnisse` entschlüsselt die Dateien, bevor Docker startet. Fehlen
  sie, starten die Dienste nicht.
- **Alte Kopien:** Frühere Sicherungen des Servers, Snapshots und Kopien der `.env` enthalten die Werte weiter im
  Klartext. Wer sie nicht löschen kann, wechselt die Werte.
- **Rückweg:** `sudo deploy/geheimnisse/geheimnisse.sh zurueck` und die Dienste neu erstellen. Nötig auch vor dem
  Schritt zurück auf eine Version vor 0.16, die keine Dateien liest.

Ohne TPM liegt der Schlüssel des Servers (`/var/lib/systemd/credential.secret`) auf derselben Platte. Das schützt eine
kopierte `.env`, die Dateien von Docker und Sicherungen einzelner Verzeichnisse, nicht aber eine vollständige Kopie der
Platte; dagegen hilft ein TPM oder eine verschlüsselte Platte. Eigene Zugangsdaten haben weiterhin die Stapel
`deploy/backup` und `deploy/tresor` sowie `backup.sh` (`.backup-passphrase`).

**Eigener Secret-Store.** Anwendung und Ingestor lesen zu jedem Geheimnis auch `NAME_FILE`, den Pfad einer Datei mit dem
Wert (Liste: `shared/mandari_oparl/geheimnisse.py`). Wer OpenBao, SOPS oder Docker Swarm Secrets betreibt, legt die
Dateien damit an und bindet sie ein; `deploy/geheimnisse/compose.yml` zeigt, wie die übrigen Dienste an ihre Werte
kommen. In Kubernetes liest das Chart ein eigenes Secret
([deploy/kubernetes/README.md](deploy/kubernetes/README.md), „Zugangsdaten verschlüsselt ablegen“).

### Content-Security-Policy

Die Anwendung schickt auf jeder Seite eine strenge Content-Security-Policy und erzwingt sie ab Werk: Skripte nur vom
eigenen Ursprung oder mit Nonce, ohne `eval`. Das mitgelieferte `Caddyfile` und das Helm-Chart setzen eine eigene nur
für Antworten ohne eine solche. Wer einen anderen Proxy davor betreibt, lässt den Kopf `Content-Security-Policy` der
Anwendung unverändert durch: Ein überschriebener Kopf schwächt den Schutz, ein zusätzlicher ohne die Nonces blockiert
die Skripte. Lädt eine Seite danach nicht richtig, schaltet `CSP_ERZWINGEN=false` in der `.env` auf reines Melden
zurück; die Meldungen beschreibt [docs/MONITORING.md](docs/MONITORING.md) (Abschnitt „CSP-Verstoßmeldungen“).

### Ursprünge, Hosts und Cookies

Die Anwendung vertraut für Formulare (CSRF) und WebSockets nur dem eigenen Host und ausdrücklich
genannten Ursprüngen – nie pauschal allen Subdomains, denn dort können andere Anwendungen oder
Inhalte liegen (z. B. eine Demo-Instanz).

| Variable | Pflicht | Wirkung |
|----------|---------|---------|
| `SITE_URL` | ja | Öffentliche Adresse mit Schema (`https://mandari.example.com`). Gilt immer als vertrauenswürdiger Ursprung; mit `https://` und `DEBUG=false` tragen Sitzungs- und CSRF-Cookie das Präfix `__Host-`. |
| `ALLOWED_HOSTS` | ja | Hosts, die die Anwendung beantwortet; `docker-compose.yml` setzt `DOMAIN`, eine Zeile `ALLOWED_HOSTS=` in der `.env` ersetzt das (etwa für `PORTAL_HOSTS`). Der Host aus `SITE_URL` und dessen Subdomains (`.mandari.example.com`) kommen automatisch hinzu – nötig für die Weiterleitung von Organisations-Subdomains. Daraus folgt **kein** Vertrauen für Formulare oder WebSockets. |
| `CSRF_TRUSTED_ORIGINS` | nein | Weitere vertrauenswürdige Ursprünge, kommagetrennt mit Schema, **ohne Platzhalter** (`*`); mit `docker-compose.yml` aus der `.env`, sonst `https://${DOMAIN}`. Nur nötig, wenn Formulare von einem anderen Host an die Anwendung gesendet werden oder ein vorgeschalteter Dienst den `Origin` umschreibt. Organisations-Subdomains und `PORTAL_HOSTS` brauchen keinen Eintrag, weil Anfragen an den eigenen Host immer zulässig sind. |

Sitzungs- und CSRF-Cookie gelten nur für genau den Host, der sie gesetzt hat (kein `Domain`-Attribut).
Mit HTTPS heißen sie `__Host-sessionid` und `__Host-csrftoken`; Browser nehmen solche Cookies nur ohne
`Domain`, mit `Secure` und `Path=/` an, sodass keine Subdomain sie setzen oder überschreiben kann. Die
Umstellung auf diese Namen beendet beim ersten Deployment einmalig alle bestehenden Sitzungen; Werkzeuge,
die das Cookie beim Namen lesen (Lasttests, Überwachung mit Anmeldung), müssen den neuen Namen verwenden.
