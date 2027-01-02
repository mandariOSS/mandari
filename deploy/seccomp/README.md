# Systemaufrufe der Anwendung (seccomp)

`anwendung.json` legt fest, welche Systemaufrufe die eigenen Images nutzen dürfen: `mandari`, `web-public`, die drei
Worker und der Ingestor (`docker-compose.yml`, `x-haertung`). Alles andere lehnt der Kernel mit „nicht erlaubt“ ab, auch
wenn ein Angreifer im Container eigenen Code ausführt. Anforderung: Grundschutz++ KONF.7.12 und KONF.7.13 (#2076).

Ausgangspunkt ist das [Standardprofil von Docker](https://github.com/moby/profiles/blob/main/seccomp/default.json)
(Apache-2.0, Stand 31.12.2026) mit 359 frei erlaubten Aufrufen. Erlaubt bleiben 251. Weggefallen ist, was Python,
Tesseract, Poppler, GnuPG und xmlsec1 nicht brauchen:

| Gruppe | Beispiele | Grund |
|--------|-----------|-------|
| Andere Prozesse lesen oder steuern | `ptrace`, `process_vm_readv`, `kcmp` | Auslesen von Schlüsseln aus einem Nachbarprozess |
| Programme ohne Datei starten | `memfd_create`, `execveat` | umginge das nur lesbare Dateisystem und `noexec` |
| Gemeinsamer Speicher und Nachrichten nach System V und POSIX | `shmget`, `msgget`, `mq_open` | ungenutzt, häufige Fehlerquelle im Kernel |
| Asynchrone Ein- und Ausgabe des Kernels | `io_setup`, `io_submit` | ungenutzt (`io_uring` sperrt schon Docker) |
| Gerätedateien, Uhr, Ausführungsmodus | `mknod`, `adjtimex`, `personality` | ungenutzt |
| Seltene Netzarten | alle außer Unix, IPv4, IPv6 und Netlink | ungenutzt, etwa Bluetooth, CAN, AF_PACKET |
| 32-Bit-Aufrufe | `socketcall`, `mmap2` | die Images laufen nur mit 64 Bit |

Die Zusatzdienste (Caddy, PostgreSQL, Valkey, Elasticsearch, Gotenberg, PgBouncer) behalten das Standardprofil von
Docker. Es hängt an den Rechten des Kernels, und davon bekommt jeder Dienst nur die, die er braucht (`cap_drop: ALL`,
`cap_add`).

## Prüfen und ändern

- `deploy/scripts/images_pruefen.sh` startet die gebauten Images mit dem Profil und lässt darin PDF, Word-Datei,
  Texterkennung, Verschlüsselung und Unterprozesse laufen. `deploy/scripts/installation_rauchtest.sh` prüft den ganzen
  Stack. Beides läuft in der CI.
- Scheitert eine Funktion mit `Operation not permitted`, zeigt ein Lauf mit `SECCOMP_PROFIL=unconfined` in der `.env`,
  ob es am Profil liegt. Danach den fehlenden Aufruf hier ergänzen, nicht das Profil dauerhaft abschalten.
- `apps/common/tests/test_container_haertung.py` hält fest, welche Aufrufe nie zurückkommen sollen.
