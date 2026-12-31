# mandari in Kubernetes

Für einen einzelnen Server ist Docker Compose einfacher (`./install.sh` im Wurzelverzeichnis).
Kubernetes lohnt sich, wenn Sie ohnehin einen Cluster betreiben, mehrere Repliken brauchen
oder Datenbank und Cache als verwaltete Dienste nutzen wollen.

## Voraussetzungen

- Kubernetes 1.27 oder neuer, `kubectl` mit Zugriff auf den Cluster
- Eine Speicherklasse (`kubectl get storageclass`)
- Für den Zugriff aus dem Internet: ein Ingress-Controller und cert-manager. Den
  Ingress-Controller erkennt der Installer (auf k3s das mitgelieferte Traefik, sonst die
  Standardklasse des Clusters, `--ingress-class` gibt sie vor); er installiert selbst keinen.
  cert-manager bietet er an, falls er fehlt.
- Helm 3 — wird bei Bedarf vom Installer nachinstalliert

Bedarf: etwa 4 GB Arbeitsspeicher mit Elasticsearch, rund 2 GB ohne.

## Schnellstart

```bash
git clone https://github.com/mandariOSS/mandari.git
cd mandari
./install-k8s.sh
```

Der Installer fragt Domain, Namespace, Speicherklasse und Admin-Konto ab, installiert das
Chart und wartet, bis die Anwendung läuft. Ohne Rückfragen:

```bash
./install-k8s.sh --unattended \
  --domain ris.meine-kommune.de \
  --namespace mandari \
  --tag latest
```

Weitere Schalter: `--minimal` (ohne Elasticsearch), `--with-website`, `--website-host`,
`--ingress-class`, `--values <datei>` (eigene Werte, mehrfach möglich; Schalter wie `--domain` gehen vor),
`--dry-run` (zeigt nur die Manifeste), `--storage-class`, `--uninstall`.

**Geprüft:** Jede Nacht und in jedem Pull Request, der Chart oder Installer ändert, installiert die CI
mandari mit `./install-k8s.sh --unattended --minimal --tag dev` in einen frischen k3d-Cluster (k3s mit
Traefik), aktualisiert die Installation ein zweites Mal und prüft Pods, Neustarts, `/health/ready/`,
Worker, Ingestor, Webserver, Sicherung und `manage.py doctor` (`deploy/kubernetes/rauchtest.sh`, Job
„Kubernetes-Rauchtest“). Der statische Teil (`helm lint`, `helm template`, kubeconform, Gleichstand von
Roh-Manifesten und Compose-Diensten mit dem Chart) läuft bei jeder Änderung an Chart, Compose oder Dockerfiles.

## Mit Helm direkt

```bash
helm upgrade --install mandari deploy/kubernetes/helm/mandari \
  --namespace mandari --create-namespace \
  --set domain=ris.meine-kommune.de \
  --set adminUser.email=admin@meine-kommune.de \
  --set adminUser.password='EinLangesPasswort' \
  --wait --wait-for-jobs
```

## Migrationen

Wie `update.sh` in zwei Schritten:

| Wann | Job | Inhalt |
|---|---|---|
| Installation | `mandari-migrate` (gewöhnlicher Job, nach einem Tag entfernt) | `migrate`, Rollen, Suchindex, Admin-Konto, Website-Migrationen |
| Upgrade, vorher | `mandari-migrate-pre` (Hook `pre-upgrade`) | `safemigrate`, Website-Migrationen |
| Upgrade, nachher | `mandari-migrate-post` (Hook `post-upgrade`) | `migrate` (auch `Safe.after_deploy`), Rollen, Suchindex, Admin-Konto |

Anwendung, Worker und Ingestor warten im initContainer `wait-for-schema`, bis alle Migrationen
eingespielt sind, die vor dem Ausrollen laufen dürfen; die Website wartet ebenso auf ihre eigenen.
So startet nichts gegen ein zu altes Schema, auch nicht bei der Erstinstallation mit `--wait`.

## Ohne Helm

```bash
kubectl create namespace mandari
# In deploy/kubernetes/manifests/mandari.yaml alle Werte "BITTE-ERSETZEN-*" und die
# Domain anpassen (Werte unter data: sind Base64-kodiert; encryption-key zum Beispiel
# mit: openssl rand -base64 32 | tr -d '\n' | base64), dann:
kubectl kustomize deploy/kubernetes/manifests | kubectl apply -f -
kubectl -n mandari apply -f deploy/kubernetes/manifests/job-migrate.yaml
```

Die Manifeste sind aus dem Chart erzeugt (`python deploy/kubernetes/manifeste_erzeugen.py`; die
PR-Prüfung vergleicht sie mit dem Chart). Für Updates ist Helm deutlich bequemer.

## Wichtige Werte

| Wert | Vorgabe | Bedeutung |
|------|---------|-----------|
| `domain` | – | Adresse der Installation, Pflichtangabe |
| `image.tag` | `latest` | Version aller drei Images; in Produktion fest setzen |
| `app.replicas` | `1` | Mehr als eine Replik braucht `persistence.accessMode: ReadWriteMany` |
| `webPublic.enabled`, `webPublic.replicas`, `webPublic.dbPoolMax` | `false`, `1`, `""` | Bürgerportal als eigene Prozessrolle `web-public`: eigene Pods (wie die Anwendung, `PROZESSROLLE=web-public`) mit eigenen Grenzen (`webPublic.resources`) und eigenem Pool (`DB_POOL_MAX`); der Ingress schickt `/insight` und `/public` dorthin ([DEPLOYMENT.md](../../DEPLOYMENT.md#eigene-prozessrolle-für-das-bürgerportal-issue-1593)) |
| `postgres.enabled` | `true` | Auf `false` bei verwalteter Datenbank, dann `externalDatabase.url` setzen |
| `redis.enabled` | `true` | Analog mit `externalRedis.url` |
| `elasticsearch.enabled` | `true` | Aus: Suche läuft über die Datenbank, spart etwa 2 GB Arbeitsspeicher |
| `postgres.settings` | wie Compose | Grundeinstellungen der mitgelieferten Datenbank (`shared_buffers`, `work_mem`, `max_connections`, `temp_file_limit` …), je Eintrag `-c name=wert`; ausgelegt auf 1 GB, Anpassung wie in [DEPLOYMENT.md](../../DEPLOYMENT.md#-postgresql-grundeinstellungen). Eine Änderung startet die Datenbank neu |
| `readOnlyRootFilesystem` | `true` | Anwendung, Worker, Ingestor und Migrations-Schritte laufen mit nur lesbarem Dateisystem; beschreibbar sind die Volumes und `/tmp`. Alle Dienste laufen dazu ohne nicht benötigte Rechte des Kernels und mit dem Seccomp-Profil der Container-Laufzeit |
| `tmp.sizeLimit` | leer | Obergrenze für `/tmp` dieser Pods auf der Platte des Knotens (Zwischendateien von PDF-Erzeugung und Texterkennung), z. B. `10Gi` |
| `proxy.enabled` | `true` | Webserver (Caddy) im Pod der Anwendung wie der Dienst `caddy` in Compose: sperrt Scanner-Pfade (`/.env`, `*.php`, `/wp-*` …) mit 404, setzt Sicherheits-Header (`Permissions-Policy`, Ersatz-CSP, HSTS bei TLS), komprimiert. Unabhängig vom Ingress-Controller |
| `proxy.fileAccel` | `false` | Dokumente aus der Ablage liefert der Webserver aus (`FILE_ACCEL_REDIRECT`, [`docs/FILE_CACHE.md`](../../docs/FILE_CACHE.md)) |
| `gotenberg.enabled` | `false` | PDF der Dokumente über Gotenberg wie das Compose-Profil `pdf` (`GOTENBERG_URL`, DEPLOYMENT.md, „PDF der Dokumente über Chromium“) |
| `backup.enabled`, `backup.time`, `backup.keepDays` | `true`, `02:15` (UTC), `7` | Tägliche Sicherung der Datenbank (siehe „Sicherung“) |
| `website.enabled` | `false` | Marketing-Website (Wagtail) mitinstallieren |
| `website.host` | `""` | Eigener Hostname der Website; leer = nur clusterintern erreichbar |
| `ingress.className` | `""` | Leer = Standard-Ingress-Klasse des Clusters (k3s: `traefik`) |
| `ingestor.syncInterval` | `15` | Grundtakt werktags 07–19 Uhr in Minuten (`daemon --interval`); sonst stündlich, am Wochenende alle 2 Stunden ([`ABRUFREGELN.md`](../../docs/ABRUFREGELN.md#rhythmus)) |
| `ingestor.fullSyncHour`, `ingestor.concurrent` | `3`, `10` | Beginn des Standardfensters für Vollabgleiche (5 Stunden), gleichzeitige Anfragen je Lauf |
| `ingestor.extraEnv`, `ingestor.extraArgs` | – | Nur für den Ingestor, etwa `INGESTOR_SYNC_POOL_SIZE` (Quellen gleichzeitig, Standard 4) |
| `files.*` | – | Dokumentablage und Texterkennung (`FILE_STORE_LAYOUT`, `INGESTOR_STORES_FILES`, `FILE_CACHE_MIN_FREE_GB`, `TEXT_EXTRACTION_RUNNER`, `OCR_MEMORY_LIMIT_MB`) wie in `docker-compose.yml` |
| `worker.live.enabled` | `true` | Eigenes Deployment `mandari-worker-live` für die Warteschlange `live`; aus = der Hauptworker bedient sie mit |
| `liveStreams.enabled` | `false` | Live-Übertragungen (`LIVE_UEBERTRAGUNG_AKTIV`) |
| `module.session`, `module.work`, `module.portal` | `true` | Installationsprofil: Module einzeln abschalten (`MODUL_SESSION`, `MODUL_WORK`, `MODUL_PORTAL`, [DEPLOYMENT.md](../../DEPLOYMENT.md#installationsprofile-module-abschalten)) |
| `worker.enabled` | `true` | Worker für Ereignisse, Aufträge und Zeitpläne (`manage.py events_worker`), gleiches Image und dieselbe Umgebung wie die Anwendung |
| `worker.replicas` | `1` | Mehrere Worker teilen sich die Arbeit (Leader-Leases, Aufträge per `SKIP LOCKED`) |
| `worker.maxMemoryMb` | `650` | Speichergrenze des Runners (`TASKS_MAX_MEMORY_MB`), unter `worker.resources.limits.memory` (1536Mi; den Rest brauchen die Verwaltungsbefehle der Zeitpläne als eigene Prozesse) halten |
| `worker.queues` | `default,mail,index,adapter,text` | Warteschlangen des Hauptworkers, solange `worker.heavy.enabled`; sonst bedient er alle. `text` ist die erste Stufe der Texterkennung (nur Textebene, Issue #1107); fehlt sie, plant die Anwendung alles in `ocr` ein |
| `worker.concurrency` | `text=3` | Plätze der ersten Stufe (je Auftrag ein eigener Prozess bis `TEXT_LAYER_MEMORY_LIMIT_MB`); nur, wenn der Hauptworker `text` bedient |
| `worker.heavy.enabled` | `true` | Eigenes Deployment `mandari-worker-heavy` für Texterkennung und KI (`worker.heavy.queues`: `ocr,ai`, 3Gi, Runner-Neustart ab `worker.heavy.maxMemoryMb` 800). Ein Neustart des Runners wartet auf den längsten Auftrag (`ocr` bis 30 min); getrennt warten Mails und Suche nicht darauf. Mit `TEXT_EXTRACTION_RUNNER=worker` erkennt er den Text aus Ablage und Objektspeicher (`DEPLOYMENT.md`, „Dokumentkette einschalten“) |
| `worker.heavy.ocrMemoryLimitMb` | `2048` | Nur für `worker-heavy`: Adressraum je Tesseract-Unterprozess (`OCR_MEMORY_LIMIT_MB` statt `files.ocrMemoryLimitMb`), höchstens Limit minus 1 GB |
| `files.textExtractionRunner` | `ingestor` | Wer den Text der RIS-Dateien erkennt (`TEXT_EXTRACTION_RUNNER` für Anwendung, Worker und Ingestor): `worker` = Aufträge im Hauptworker (Textebene, `text`) und im `worker-heavy` (Erkennung aus dem Bild, `ocr`), braucht `TASKS_BACKEND=journal` (`app.extraEnv`); Ablauf in `DEPLOYMENT.md`, „Dokumentkette einschalten“ |
| `worker.extraArgs`, `worker.extraEnv` | – | z. B. `["--stale-after", "600"]` bzw. `EVENTS_DB_DIRECT_URL` hinter PgBouncer |
| `worker.affinity` | `{}` | Für beide Worker, z. B. `podAffinity` zur Anwendung bei `ReadWriteOnce` (siehe „Skalieren“) |
| `persistence.files.size` | `50Gi` | Heruntergeladene RIS-Dokumente – wächst mit der Zahl der Kommunen |
| `secrets.existingSecret` | `""` | Eigenes Secret statt erzeugter Schlüssel |
| `adminUser.email` / `.password` | `""` | Legt beim ersten Lauf ein Administrationskonto an |
| `mail.fromEmail` | `""` | Absender, wenn die Systemeinstellungen keinen nennen (`DEFAULT_FROM_EMAIL`) |
| `mail.messageIdDomain` | `""` | Domain für Message-ID und EHLO (`EMAIL_MESSAGE_ID_DOMAIN`); leer = Domain von `mail.fromEmail`, sonst `domain`. Setzen, wenn der Absender in den Systemeinstellungen eine andere Domain hat (DEPLOYMENT.md, „Mailversand: Message-ID und EHLO“) |
| `logging.format` | `json` | `json` oder `text` |
| `tracing.otlpEndpoint` | `""` | Gesetzt: OpenTelemetry aktiv |
| `networkPolicy.enabled` | `true` | Datenbank, Cache und Suchindex nehmen nur Verbindungen aus dieser Installation an (braucht ein Netz-Plugin, das NetworkPolicy durchsetzt; weitere Richtlinien im Namespace wirken additiv und dürfen diese Pods nicht für fremde Pods öffnen) |
| `networkPolicy.egress.enabled` | `true` | Ausgehende Verbindungen einschränken: nur diese Installation, DNS und öffentliche Adressen auf `networkPolicy.egress.ports`; Datenbank, Cache und Suchindex bauen gar keine auf (siehe „Ausgehende Verbindungen“) |
| `networkPolicy.egress.ports` | `[80, 443, 25, 465, 587, 2525, 993]` | Ports für HTTP(S), Mailversand und Postfach (IMAPS) |
| `networkPolicy.egress.extra` | `[]` | Weitere Ziele als Egress-Regeln, etwa ein Ratsinformationssystem, ein Mailserver oder ein Objektspeicher im eigenen Netz |

Vollständige Liste: `deploy/kubernetes/helm/mandari/values.yaml`. Vorlagen für kleine und
große Installationen: `values-minimal.yaml`, `values-production.yaml`.

### Ausgehende Verbindungen

Das Chart lässt ausgehend nur zu, was mandari braucht (ab Chart 1.3, Netz-Plugin mit NetworkPolicy vorausgesetzt).
Private Netze, Link-Local und die Metadaten des Hosters (`169.254.169.254`) sind gesperrt, auch auf den erlaubten
Ports. Ausgenommen sind die eigenen Pods, der Ingress-Controller (`networkPolicy.egress.ingressControllers`) und die
Ports von `externalDatabase`, `externalRedis`, `externalElasticsearch` und `tracing`.

**Beim Update auf dieses Chart** steht alles, was sonst im eigenen Netz liegt oder einen anderen Port hat, in
`networkPolicy.egress.extra`, sonst erreicht mandari es nicht mehr:

```yaml
networkPolicy:
  egress:
    extra:
      # Ratsinformationssystem im Verwaltungsnetz
      - to: [{ipBlock: {cidr: 10.20.0.15/32}}]
        ports: [{protocol: TCP, port: 443}]
      # Objektspeicher MinIO im Namespace minio
      - to: [{namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: minio}}}]
        ports: [{protocol: TCP, port: 9000}]
```

`helm upgrade … --set networkPolicy.egress.enabled=false` nimmt nur diese Einschränkung zurück.

## Zugangsdaten sichern

Beim ersten Installieren erzeugt das Chart Schlüssel und Passwörter. Sie bleiben bei
Upgrades erhalten, weil das Chart das vorhandene Secret ausliest.

```bash
kubectl -n mandari get secret mandari-secrets -o yaml > mandari-secrets-backup.yaml
```

Der Eintrag `encryption-key` verschlüsselt Fachdaten (Protokolle, Anträge, personenbezogene
Felder). Geht er verloren, sind diese Daten unwiederbringlich unlesbar. Die Sicherung gehört
in einen Passwortspeicher, nicht in die Versionsverwaltung.

**Format des `encryption-key`:** Base64 von genau 32 zufälligen Bytes, also 44 Zeichen, erzeugt
mit `openssl rand -base64 32`. Ein beliebiges Passwort oder 32 Buchstaben und Ziffern genügen
nicht: Dekodiert ergeben sie weniger als 32 Byte, und die Anwendung kann damit nichts
verschlüsseln. Das Chart prüft das und bricht mit einem Hinweis ab, sowohl für
`secrets.encryptionKey` als auch für einen im vorhandenen Secret gefundenen Wert.

> **Installationen mit einem älteren Chart:** Bis September 2026 erzeugte das Chart den
> Schlüssel aus 32 Buchstaben und Ziffern und damit ungültig. Die Feldverschlüsselung war
> dort nicht nutzbar, ein `helm upgrade` bricht jetzt mit obigem Hinweis ab. Abhilfe: einen
> gültigen Schlüssel erzeugen, sicher hinterlegen und setzen, zum Beispiel
> `helm upgrade … --reset-then-reuse-values --set secrets.encryptionKey="$(openssl rand -base64 32)"`.
> Bereits eingerichtete zweite Faktoren sind danach nicht mehr lesbar; die betroffenen Konten
> richten sie neu ein (`python manage.py reset_two_factor <E-Mail> --reason "…"`).

Eigene Schlüssel vorgeben statt erzeugen lassen:

```bash
kubectl -n mandari create secret generic mandari-eigene-schluessel \
  --from-literal=secret-key="$(openssl rand -base64 48)" \
  --from-literal=encryption-key="$(openssl rand -base64 32)" \
  --from-literal=website-secret-key="$(openssl rand -base64 48)" \
  --from-literal=postgres-password="$(openssl rand -base64 24)" \
  --from-literal=redis-password="$(openssl rand -base64 24)" \
  --from-literal=database-url="postgresql://..." \
  --from-literal=website-database-url="postgresql://..." \
  --from-literal=redis-url="redis://..."
helm upgrade --install mandari deploy/kubernetes/helm/mandari -n mandari \
  --set secrets.existingSecret=mandari-eigene-schluessel --set domain=…
```

### Zugangsdaten verschlüsselt ablegen

Kubernetes legt Secrets nur Base64-kodiert in etcd ab, das ist keine Verschlüsselung. Zwei Schritte gehören dazu:

1. **etcd verschlüsseln.** Bei verwalteten Clustern meist eine Einstellung des Anbieters, bei k3s
   `--secrets-encryption`, sonst eine `EncryptionConfiguration` des API-Servers
   ([Kubernetes: Encrypting Confidential Data at Rest](https://kubernetes.io/docs/tasks/administer-cluster/encrypt-data/)).
2. **Secret aus einem Secret-Store oder verschlüsselt aus Git.** `secrets.existingSecret` nimmt jedes Secret mit den
   Einträgen oben, auch eines, das ein Operator pflegt: der
   [External Secrets Operator](https://external-secrets.io/) aus OpenBao oder dem Dienst des Cloud-Anbieters,
   [Sealed Secrets](https://github.com/bitnami-labs/sealed-secrets) oder Flux mit [SOPS](https://getsops.io/) aus dem
   Git-Repository. So stehen die Werte weder in Git noch in den Werten des Helm-Releases.

Ändert sich ein Wert, die Pods neu starten: `kubectl -n mandari rollout restart deployment`.

## Betrieb

<a id="automatische-patch-updates"></a>
**Automatische Patch-Updates.** In Kubernetes gehört das Release dem Betreiber, das Chart aktualisiert sich nicht
selbst und braucht dafür auch keine Rechte im Cluster. Wer mit GitOps arbeitet, lässt Flux (Image Automation) oder
Renovate `image.tag` innerhalb einer Linie anheben (Bereich `0.16.x`, nur Patch-Versionen) und behält die Freigabe
für neue Versionen. Patch-Versionen enthalten nur Korrekturen
([Release-Politik](../../docs/RELEASE_POLITIK.md)). Ein bewegliches Tag wie `v0.16` ersetzt das nicht: Kubernetes
bemerkt ein neues Image hinter demselben Tag nicht, und die Hooks für Migrationen liefen nicht.

**Aktualisieren.** Migrationen laufen automatisch vor und nach dem Ausrollen (siehe „Migrationen“).
`image.tag` gilt für alle drei Images (mandari, ingestor, website): eine veröffentlichte Version
(siehe https://github.com/mandariOSS/mandari/releases), `latest` oder `dev`.

```bash
helm upgrade mandari deploy/kubernetes/helm/mandari -n mandari \
  --reset-then-reuse-values --set image.tag=v0.11.0 --wait --wait-for-jobs
# --reset-then-reuse-values (Helm ≥ 3.14) übernimmt neue Standardwerte des Charts und behält eigene Werte.
```

**Logs.**

```bash
kubectl -n mandari logs -f deploy/mandari -c mandari
kubectl -n mandari logs -f deploy/mandari -c proxy       # Webserver vor der Anwendung
kubectl -n mandari logs -f deploy/mandari-ingestor
kubectl -n mandari logs -f deploy/mandari-worker
kubectl -n mandari logs -f deploy/mandari-worker-heavy
kubectl -n mandari logs -f deploy/mandari-worker-live
kubectl -n mandari logs job/mandari-migrate --all-containers        # Installation
kubectl -n mandari logs job/mandari-migrate-pre --all-containers    # Upgrade (bleibt nur bei Fehlern)
```

**Verwaltungsbefehle.**

```bash
kubectl -n mandari exec -it deploy/mandari -- python manage.py createsuperuser
kubectl -n mandari exec -it deploy/mandari-ingestor -- python -m src.main sync --all --full
```

**Abgleich mit Compose.** `python deploy/kubernetes/dienste_abgleichen.py` prüft, dass jeder Dienst aus
`docker-compose.yml` im Chart eine Entsprechung hat und die Worker dieselben Warteschlangen bedienen. Bewusst
ohne Entsprechung: PgBouncer (in Compose nur für die Webanwendung auf einem Server). Im Cluster bringt eine
verwaltete Datenbank meist einen eigenen Pooler mit; sonst einen eigenen PgBouncer betreiben und
`externalDatabase.url` darauf zeigen lassen.

**Skalieren.** Mehr Repliken der Anwendung brauchen eine Speicherklasse mit `ReadWriteMany`
(NFS, CephFS, Longhorn, EFS). Der Ingestor bleibt bewusst bei einer Instanz, damit Quellen
nicht doppelt abgefragt werden. Die Worker binden `media` und `files` ein wie die Anwendung: Mit
`ReadWriteOnce` (Standard) müssen auf einem Cluster mit mehreren Knoten Anwendung, Ingestor und
Worker auf demselben Knoten laufen, sonst bleibt ein Pod mit „Multi-Attach“ hängen. Dafür
`worker.affinity` (und `app.affinity`) auf denselben Knoten legen, etwa per `podAffinity` zur
Anwendung (Beispiel in `values.yaml`), oder `ReadWriteMany` verwenden – Voraussetzung auch für
`worker.replicas` > 1 auf verschiedenen Knoten.

### Sicherung

**Datenbank.** Das Deployment `mandari-backup` sichert die Datenbank jeden Tag um `backup.time` (UTC) mit
`pg_dump` (Format custom) in das Volume `mandari-backup` und löscht Sicherungen, die älter als
`backup.keepDays` sind; mit Website auch deren Datenbank. Das gilt auch für eine externe Datenbank
(`externalDatabase.url`); dort muss `backup.image` mindestens die Version des Servers haben. Ein Deployment
statt eines CronJobs, weil viele Speicherklassen ein Volume erst binden, wenn ein Pod es einhängt; sonst
bliebe `helm install --wait` am ungebundenen Volume hängen. Von Hand sichern und ansehen:

```bash
kubectl -n mandari exec deploy/mandari-backup -- sh /skripte/sichern.sh
kubectl -n mandari exec deploy/mandari-backup -- ls -lh /backup
kubectl -n mandari logs deploy/mandari-backup          # Protokoll der täglichen Läufe
```

Das Volume liegt im Cluster. Es schützt vor Fehlern in der Anwendung, nicht vor dem Verlust des Knotens:
Es gehört in die Sicherung des Clusters (z. B. Velero) oder wird regelmäßig nach außen kopiert.

Zurückspielen: Anwendung, Worker und Ingestor anhalten, damit niemand schreibt; der Pod der Sicherung hat
`pg_restore` und das Volume:

```bash
kubectl -n mandari scale deploy mandari mandari-worker mandari-worker-heavy mandari-worker-live mandari-ingestor --replicas=0
kubectl -n mandari exec -it deploy/mandari-backup -- sh -c \
  'pg_restore --clean --if-exists --no-owner -d "$DATABASE_URL" /backup/mandari-<zeitpunkt>.dump'
# danach die Repliken aus den Werten des Charts wiederherstellen:
helm upgrade mandari deploy/kubernetes/helm/mandari -n mandari --reset-then-reuse-values
```

**Dateien.** Die PersistentVolumeClaims `mandari-media` (Logos, Uploads) und `mandari-files`
(RIS-Dokumente, lassen sich neu abrufen) über die Sicherungslösung des Clusters einbeziehen (z. B.
Velero) oder aus einem Pod heraus kopieren:

```bash
kubectl -n mandari cp mandari-<pod>:/app/media ./media-backup -c mandari
```

**Schlüssel.** Ohne das Secret `mandari-secrets` sind verschlüsselte Daten auch aus einer Sicherung nicht
lesbar (siehe „Zugangsdaten sichern“).

### Ereignistechnik einschalten

Die Schalter stehen unter `events.*` und gelten für Anwendung, Worker und Ingestor gemeinsam:
`events.producers` (Ereignisse zum RIS-Bestand, `INGESTOR_EVENTS_ENABLED`), danach
`events.changesFeed` (Änderungsfeed und Snapshot, `OPARL_CHANGES_ENABLED`). Erst einschalten, wenn
der Worker läuft (`kubectl get pods -l app.kubernetes.io/component=worker`, `/health/worker/`).
`events.workerPushUrl` meldet „Worker lebt“ an einen externen Endpunkt der Statusseite
(`docs/MONITORING.md`, „Worker“).

## Deinstallieren

```bash
./install-k8s.sh --uninstall --namespace mandari
```

Daten (PersistentVolumeClaims) und das Secret bleiben absichtlich erhalten. Vollständig
entfernen — nicht umkehrbar:

```bash
kubectl delete namespace mandari
```

## Fehlersuche

| Beobachtung | Ursache und Abhilfe |
|---|---|
| Pods bleiben `Pending` | Keine passende Speicherklasse oder zu wenig Ressourcen: `kubectl -n mandari describe pod <name>` |
| Migrations-Job schlägt fehl | Datenbank nicht erreichbar oder Zugangsdaten passen nicht: `kubectl -n mandari logs job/mandari-migrate --all-containers` |
| Pods bleiben in `Init:0/1` | Sie warten auf das Schema: `kubectl -n mandari logs <pod> -c wait-for-schema`, dann den Migrations-Job prüfen |
| Website-Migration scheitert („database … does not exist“) | Der mitgelieferte Postgres legt `mandari_website` nur beim ersten Start an. Nachträglich: `kubectl -n mandari exec statefulset/mandari-postgres -- createdb -U mandari mandari_website` |
| Anwendung startet nicht (`CrashLoopBackOff`) | Meist die Datenbankverbindung: `kubectl -n mandari logs deploy/mandari` |
| Kein Zertifikat | cert-manager oder ClusterIssuer fehlt: `kubectl describe certificate -n mandari` |
| 502 vom Ingress | Anwendung noch nicht bereit: `kubectl -n mandari get pods` |
| Elasticsearch startet nicht | Zu wenig Arbeitsspeicher; `elasticsearch.javaOpts` senken oder `elasticsearch.enabled=false` |

Ohne Ingress lässt sich die Installation direkt erreichen:

```bash
kubectl -n mandari port-forward svc/mandari 8080:80
```

Weitere Dokumentation: <https://docs.mandari.de>
