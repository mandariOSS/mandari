# Mitwirken bei mandari

Danke für das Interesse. Beiträge sind willkommen — Fehlermeldungen, Dokumentation,
Übersetzungen und Code gleichermaßen.

Mit der Teilnahme gilt der [Verhaltenskodex](CODE_OF_CONDUCT.md).

## Wo anfangen

| Anliegen | Weg |
|----------|-----|
| Fehler gefunden | Zuerst die [Issues](https://github.com/mandariOSS/mandari/issues) durchsehen, dann ein neues mit der Vorlage „Bug Report“ anlegen |
| Funktion vorschlagen | Erst in den [Diskussionen](https://github.com/mandariOSS/mandari/discussions) ansprechen, dann Issue mit der Vorlage „Feature Request“ |
| Sicherheitslücke | **Nicht** öffentlich: siehe [SECURITY.md](SECURITY.md) |
| Frage | [Diskussionen](https://github.com/mandariOSS/mandari/discussions) |
| Erster Beitrag | Issues mit der Markierung [`good first issue`](https://github.com/mandariOSS/mandari/labels/good%20first%20issue) |

Wie wir planen, priorisieren und ausliefern (Release etwa alle zwei Wochen, Meilensteine, Prioritäten, Rückportierung in
die Übergangslinien 0.11 und 0.12 bis 31.01.2027), steht verbindlich in [docs/WEITERENTWICKLUNG.md](docs/WEITERENTWICKLUNG.md).

Jede Arbeit beginnt mit einem Issue (Ausnahmen: Sicherheitslücken, siehe [SECURITY.md](SECURITY.md),
sowie Abhängigkeits-Updates und Rückportierungen). Größere Vorhaben vorher in den Diskussionen
ansprechen; das erspart Arbeit, die am Ende nicht zum Projekt passt.

## Entwicklungsumgebung

Voraussetzungen: Python 3.12 bis 3.14, Node.js 22 oder neuer (CI und Image nutzen Node.js 26),
Docker (für PostgreSQL, Redis und Elasticsearch), [uv](https://github.com/astral-sh/uv).

```bash
git clone https://github.com/mandariOSS/mandari.git
cd mandari

# Konfiguration im Wurzelverzeichnis: Compose und die Anwendung lesen beide diese Datei
cp .env.example .env
# In .env: POSTGRES_PASSWORD, REDIS_PASSWORD, SECRET_KEY und ENCRYPTION_MASTER_KEY eintragen
# (Befehle zum Erzeugen am Ende der Datei) und im Block „DEVELOPMENT SETTINGS“ DEBUG, DATABASE_URL,
# REDIS_URL und ELASTICSEARCH_URL einkommentieren

# Datenbank, Cache und Suche starten, Ports nur auf 127.0.0.1 (docker-compose.dev.yml)
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d postgres redis elasticsearch

cd mandari
uv sync --extra dev              # Python-Abhängigkeiten aus uv.lock, mit Test- und Lint-Werkzeugen
npm ci && npm run build          # Frontend bauen

uv run python manage.py migrate
uv run python manage.py setup_roles
uv run python manage.py createsuperuser
uv run python manage.py runserver
```

Die Anwendung läuft dann unter <http://localhost:8000>.

Die Werte im Block „DEVELOPMENT SETTINGS“ setzen die Verbindungen aus `POSTGRES_*` und `REDIS_PASSWORD`
zusammen, passend zu den Diensten aus `docker-compose.yml`; die Vorgaben der Anwendung (`postgres:postgres`,
Redis ohne Passwort) passen dazu nicht. In den Containern setzt Compose diese Variablen selbst. Belegt ein
anderer Dienst einen der Ports 5432, 6379 oder 9200, setzt `DEV_POSTGRES_PORT` usw. in der `.env` einen anderen;
die Adressen `DATABASE_URL`, `REDIS_URL` und `ELASTICSEARCH_URL` im selben Block dann von Hand anpassen. `docker-compose.dev.yml` heißt bewusst nicht
`docker-compose.override.yml`: Diese Datei läse Compose sonst auch bei `install.sh` und `update.sh` mit. Die
Tests brauchen das alles nicht: `pytest` läuft mit SQLite, solange `DATABASE_URL` nicht in der Umgebung des
Prozesses steht (`mandari/settings_test.py`; die Zeile in der `.env` zählt dafür nicht).

Für die Frontend-Entwicklung mit Hot Reload:

```bash
npm run watch                    # Tailwind-Watch und Vite-Dev-Server
DJANGO_VITE_DEV_MODE=1 uv run python manage.py runserver
```

Ohne laufenden Dev-Server genügt `npm run build`; Django lädt die Dateien dann über das
Vite-Manifest.

### Vollständiger Stack

Wer die Installation als Ganzes braucht (mit Caddy, Website, Ingestor und Workern), nutzt den
Installer in einem eigenen Klon:

```bash
COMPOSE_PROJECT_NAME=mandari-dev ./install.sh
```

Der Projektname trennt nur die Container. Die Volumes heißen fest `mandari_*_data`; neben einer
anderen Installation auf demselben Rechner teilten sich beide die Daten (Issue #443).

### Python-Abhängigkeiten ändern

Die direkten Abhängigkeiten stehen in `pyproject.toml` (Django-Anwendung: `mandari/`, Ingestor:
`ingestor/`), die gesperrten Versionen in der `uv.lock` daneben. Image, CI, pip-audit und SBOM
lesen ausschließlich die Lock-Datei.

```bash
cd mandari                       # bzw. ingestor
# Abhängigkeit in pyproject.toml eintragen oder Grenze ändern, dann:
uv lock                          # nur das Nötige ändert sich, alles andere bleibt gesperrt
uv lock --upgrade-package django # eine gesperrte Version gezielt anheben
uv sync --extra dev              # lokale Umgebung nachziehen
```

`pyproject.toml` und `uv.lock` gehören in denselben Commit; die CI prüft mit `uv lock --check`,
dass beide zusammenpassen. Dependabot pflegt beide Dateien selbst.

Die Images installieren kein Paket ohne Hash-Prüfung. Das gilt auch für das Build-Backend der
lokalen Pakete `shared/` und `ingestor/` (`[build-system] requires`, derzeit `hatchling`): Es steht
in der Abhängigkeitsgruppe `build-backend` beider `pyproject.toml`, wird mit Hashes aus der
`uv.lock` installiert, und die lokalen Pakete entstehen danach ohne Netz. Gesperrte Abhängigkeiten
kommen nur als fertige Wheels ins Image, und uv baut in den Builder-Stages nichts aus Quelltext
(`ENV UV_NO_BUILD=1`). Wer das Build-Backend wechselt oder eine Abhängigkeit aufnimmt, die es nur
als Quelltext gibt, passt Gruppe bzw. Dockerfile an; `python scripts/check_image_hashes.py` prüft
das (auch in der CI und vor jedem Release-Bau). Das Skript liest jedes Dockerfile im Repository
außer `docs/examples`; ein neues Image, das pip oder uv aufruft, gehört in seine Liste `IMAGES`.
Heredocs (`RUN <<EOF`) und Installer außerhalb von `RUN` lassen sich dort nicht prüfen und sind
deshalb in diesen Dockerfiles nicht erlaubt.

## Tests und Prüfungen

Alle Prüfungen laufen auch in der CI und müssen grün sein.

Im Pull Request und in der Merge-Queue startet die CI nur die Jobs, deren Bereich die Änderung
berührt (Job „Geänderte Bereiche“ in `.github/workflows/pr-check.yml`; eine reine Ingestor-Änderung
braucht zum Beispiel keine Django-Testsuite). Maßgeblich ist der Job **„CI-Ergebnis“**: Er ist grün,
wenn jeder nötige Job bestanden hat. Änderungen an `.github/` oder an Abhängigkeitsdateien, jeder
Pull Request gegen `main` und jeder Push auf `main` lassen alle Jobs laufen. Wer einen neuen Job
anlegt, trägt ihn unter `needs` von `ci-ergebnis` ein (ein Test prüft das).

Ein Push auf `dev` startet keine CI: Auf `dev` landet genau das Commit, das die Merge-Queue geprüft
hat. Den Volllauf auf `dev` startet jede Nacht `.github/workflows/nachtlauf.yml`.

Die Django-Testsuite läuft in sechs parallelen Teilen (Job „Test“, Issues #935, #1113):

- **Aufteilung:** `--teil=N/6` verteilt ganze Testdateien nach den gemessenen Laufzeiten in
  `mandari/testdauern.json` (`apps/common/tests/testlauf.py`). Neue Dateien zählen mit der mittleren
  Dauer je Test. Wird ein Teil merklich länger als die anderen, `testdauern.json` durch die Datei aus
  dem Artefakt `test-ergebnis` eines aktuellen Laufs ersetzen.
- **Testdatenbank:** Jeder Job migriert einmal eine Vorlage (`scripts/testdb_vorlage.py`); jeder
  xdist-Worker bekommt eine Kopie (`CREATE DATABASE … TEMPLATE`, Variable `MANDARI_TEST_DB_VORLAGE`)
  statt alle Migrationen selbst abzuspielen.
- **Migrationstests:** Tests, die Migrationen zurück- und wieder vorspielen (`….migrate(...)` oder
  `call_command("migrate", ...)` im Test), bekommen automatisch das Kennzeichen `migrationen` und
  laufen im eigenen Job „Migrationstests“: im Pull Request und in der Merge-Queue nur, wenn
  Migrationen oder Migrationstests geändert sind, sonst bei jedem Volllauf (Push auf `main`, Nacht-
  und Wochenlauf, manueller Start). Migriert ein Test über eine Hilfsfunktion, erkennt die Automatik
  ihn nicht, und er scheitert mit einem Hinweis; dann `@pytest.mark.migrationen` setzen.
- **Alte Migrationstests nur im Nachtlauf** (Issue #1113): Ein Migrationstest ist alt, wenn er nur
  Migrationen prüft, die schon im letzten Release stecken (Stand von `main`). Im Pull Request und in
  der Merge-Queue gegen `dev` lässt der Job sie aus (Modus `neue`, meist ein Teil); es laufen die
  Tests für neuere Migrationen, die Tests in Dateien, die der Pull Request ändert, und der Rundlauf
  `apps/common/tests/test_migrationen_rundlauf.py` (alle Migrationen seit dem Release zurück und
  wieder vor). Alle laufen im Nachtlauf, bei jedem anderen Volllauf, im Pull Request gegen `main`
  oder `release/v*` und wenn ein Pull Request eine Migration des Releases ändert (Modus `alle`, vier
  Teile). Welche Migration ein Test prüft, liest die CI aus seinem Modul: Jede Migration, die er
  vorwärts einspielt, muss dort als Zeichenkette stehen (`NACHHER = ("work", "0075_…")`, der
  Modulpfad `apps.work.migrations.0075_…` oder bei einer Suche mit `endswith` die Endung
  `"_sitzungsansicht"`); sonst scheitert er mit einem Hinweis. Nimmt er Migrationen zurück, muss er
  danach mindestens einmal ausdrücklich auf eine genannte vorwärts migrieren, nicht nur mit
  `graph.leaf_nodes()` zurückkehren. Migrationen in Fixtures sieht der Wächter nicht: dort nur
  aufräumen (Rückkehr zum neuesten Stand). Ein Teil der Sicherheit liegt damit im
  Nachtlauf: Bricht eine neue Migration einen alten Test (etwa weil sein Rückweg Daten braucht, die
  nur dieser Test anlegt), fällt das am nächsten Morgen auf, nicht im Pull Request.
- **Ergebnis:** Der Job „Test-Ergebnis“ führt die Coverage aller Teile zusammen, prüft die
  Coverage-Grenze und belegt, dass jeder gesammelte Test genau einmal lief (Tabelle „Tests je Teil“
  in der Zusammenfassung des Laufs).

Zwei Grenzen des Filters: Die E2E-Tests laufen im Pull Request nur bei Templates, Frontend, Settings,
Anmeldung, Editor und den Views der Seiten, die sie aufrufen. Ändert ein PR etwa einen Service, der
den Kontext einer solchen Seite liefert, fällt ein Fehler im Browser erst in der Merge-Queue auf:
Dort laufen die E2E-Tests bei jeder Änderung am Anwendungscode.
Wer eine E2E-Seite mittelbar ändert, startet den Lauf deshalb besser von Hand (Actions → CI →
„Run workflow“ auf dem eigenen Branch, das startet alle Jobs). Und sobald CodeQL im Workflow statt
im Default-Setup läuft, analysiert es je PR nur die betroffenen Sprachen; Code Scanning weist dann
womöglich darauf hin, dass Analysen des Basiszweigs (etwa `/language:actions`) fehlen. Das ist
erwartet und blockiert nichts.

```bash
cd mandari
uv run pytest                                    # über 13.000 Tests, auch die Migrationstests
uv run pytest -n auto -m "not migrationen"       # wie ein Teil der CI: parallel, ohne Migrationstests
uv run pytest apps/work/tasks -q                 # einzelne App
# Migrationstests wie im Pull Request: nur die neuen samt Rundlauf seit dem letzten Release
python ../scripts/ci_migrationsauswahl.py --ereignis pull_request --basis origin/dev --release origin/main \
  --ausgabe /tmp/migrationsauswahl.json
uv run pytest -n auto -m migrationen --migrationsauswahl=/tmp/migrationsauswahl.json
```

**End-to-End im Browser** (Playwright mit axe-core für Barrierefreiheit):

```bash
uv run playwright install chromium               # pytest-playwright kommt mit `uv sync --extra dev`
npm run build
MANDARI_E2E=1 uv run pytest tests_e2e -q
```

Ohne `MANDARI_E2E=1` werden diese Tests übersprungen. Screenshots landen unter
`tests_e2e/screenshots/`, in der CI als Artefakt.

Die Kollaborationstests (`tests_e2e/test_editor_kollaboration.py`) starten einen eigenen
ASGI-Testserver (Daphne im Thread, In-Memory-Channel-Layer, kein Redis) und öffnen zwei
Browserkontexte. Sie brauchen kein zusätzliches Setup, dauern aber je rund eine Minute.

**E-Mail-Vorlagen** werden gegen Snapshots geprüft. Nach einer gewollten Änderung:

```bash
UPDATE_SNAPSHOTS=1 uv run pytest apps/common/tests/test_emails.py
```

**Statische Prüfungen:**

Die Prüfwerkzeuge (ruff, djlint, import-linter, mypy, vulture, jscpd) kommen mit `uv sync --extra dev` in den
Versionen der CI; die Skripte unter `scripts/` laufen mit derselben Umgebung.

```bash
cd mandari
uv run ruff check . && uv run ruff format --check .   # Python
uv run djlint templates --lint                        # Django-Templates
npm run typecheck && npm run lint                     # TypeScript und Biome
uv run lint-imports                                   # Schichtregeln (import-linter==2.15)

cd ..
uv run --project mandari python scripts/check_import_linter_ratchet.py  # Schichtverträge nur strenger
uv run --project mandari python scripts/mypy_allowlist.py               # Typen (strict, schrumpfende Ausnahmeliste)
uv run --project mandari python scripts/check_frontend_ratchet.py       # Inline-Code und Template-Größe
uv run --project mandari python scripts/check_view_orm_ratio.py         # Datenbankzugriffe in Views
uv run --project mandari python scripts/check_dead_code_ratchet.py      # toter Code (vulture==2.16), --verbose listet alles
uv run --project mandari python scripts/check_duplicate_code_ratchet.py # doppelter Code (jscpd==5.4.2)
uv run --project mandari python scripts/check_schema_contract.py        # Anwendung gegen Ingestor-Schema
uv run --project mandari python scripts/check_schnittstelle.py          # Befehlsparität der Schnittstelle (docs/SCHNITTSTELLE.md)
```

Wer einen Endpunkt der Schnittstelle ändert, schreibt die eingecheckte OpenAPI-Beschreibung neu und committet sie mit:
`cd mandari && python manage.py schnittstelle_beschreibung` (sonst scheitert `hub/api/tests/test_schnittstelle.py`).

Am bequemsten übernimmt das pre-commit:

```bash
pip install pre-commit && pre-commit install
```

Die Coverage-Schwelle der CI liegt bei 38 Prozent; erreicht sind rund 87 Prozent (Stand 09/2026).
Sie wird mit wachsender Testbasis angehoben, nie gesenkt.

**Verweise in der Dokumentation** prüft der Job „Verweise (Link-Prüfung)“ mit
[lychee](https://github.com/lycheeverse/lychee): bei jeder Änderung an einer Markdown-Datei die
internen Verweise und Anker aller Markdown-Dateien, im Pull Request und im Wochenlauf zusätzlich die
externen Verweise der Dateien des öffentlichen Auftritts (README, diese Datei, `SECURITY.md`,
Issue- und PR-Vorlagen und weitere). Einstellungen und Ausnahmen stehen in `lychee.toml`. Lokal:

```bash
lychee --offline --include-fragments '**/*.md'   # interne Verweise und Anker, ohne Netz
lychee README.md CONTRIBUTING.md SECURITY.md     # externe Verweise
```

## Konventionen

Verbindlich sind [`docs/ENGINEERING_STANDARDS.md`](docs/ENGINEERING_STANDARDS.md) (Schichten, Typisierung,
Tests, Sicherheit, Frontend, Barrierefreiheit, API, Betrieb) und die Architekturentscheidungen unter
[`docs/adr/`](docs/adr/). Kommentare, Commit-Nachrichten und Dokumentation sind deutsch; die Regel für
Bezeichner steht in den Engineering-Standards, Abschnitt 2.

Rollen, Regeln für Geheimnisse und Veröffentlichungen, das Vorgehen bei Notfalländerungen und den
Sicherheitsplan nach BSI Grundschutz++ beschreibt [`sicherheit/README.md`](sicherheit/README.md). Wer
an Sicherheit, Lieferkette oder Konfiguration etwas ändert, passt dort `grundschutz.toml` mit an.

## Commits und Pull Requests

Wir folgen [Conventional Commits](https://www.conventionalcommits.org/):

```
<typ>(<bereich>): <beschreibung>

<optionaler Fließtext>
```

Typen: `feat`, `fix`, `docs`, `style`, `refactor`, `test`, `chore`.

```
feat(session): Vorlagen als PDF exportieren
fix(work): Anmeldung bei aktiver Zwei-Faktor-Prüfung repariert
docs: Installationsanleitung für Kubernetes ergänzt
```

Für einen Pull Request:

1. Repository abspalten, Branch von `dev` anlegen (`git checkout -b feat/mein-thema`)
2. Änderungen mit Tests versehen
3. Alle Prüfungen lokal laufen lassen
4. Pull Request gegen `dev` öffnen und beschreiben, **was** sich ändert und **warum**
5. Bezug zum Issue herstellen: `Fixes #123` (bzw. `Closes`/`Resolves`), wenn der Pull Request das
   Issue erledigt, sonst `Teil von #123`. Das Issue schließt sich, sobald der Stand auf `main` ankommt
   (Workflow „Issues schließen“, `scripts/issues_schliessen.py`): Der Squash-Commit der Merge-Queue
   trägt nur den Titel, deshalb liest der Workflow die Schlüsselwörter aus dem PR-Text.

Gemergt wird über die **Merge-Queue** von `dev`, nicht direkt. Wer mergen darf, reiht einen
Pull Request mit

```bash
gh pr merge <nummer> --squash --auto
```

ein; er kommt in die Queue, sobald seine Prüfungen grün sind. Die Queue setzt ihn auf den
aktuellen Stand von `dev` und alle Pull Requests vor ihm, prüft diesen kombinierten Stand mit
allen Jobs der CI und merged erst, wenn „CI-Ergebnis“ grün ist. Scheitert die Prüfung, nimmt
sie den Pull Request wieder heraus; er bleibt offen. So landet auf `dev` nur, was zusammen mit
allem davor geprüft ist. Nach dem Merge holt sich die Staging-Umgebung den neuen Stand selbst
(siehe [DEPLOYMENT.md](DEPLOYMENT.md#staging-als-prüfstand)). An der Queue vorbei mergen
nur Administratoren im Notfall.

Entwicklung findet auf `dev` statt; `main` ist der Produktionsstand. Ist ein Meilenstein fertig, erscheint
aus `main` eine Version, etwa alle zwei Wochen. Unterstützt wird nur die jüngste; ältere Versionen erhalten keine Korrekturen, die
Übergangslinien 0.11 und 0.12 noch bis 31.01.2027. Deren Korrekturen entstehen nie direkt auf ihrem Zweig,
sondern zuerst in `dev` und werden dann zurückportiert ([Weiterentwicklung, Abschnitt 9](docs/WEITERENTWICKLUNG.md#9-rückportierung-in-pflegelinien)).

## Lizenz und Urheberrecht

mandari steht unter [AGPL-3.0-or-later](LICENSE).

Beiträge Dritter nehmen wir erst an, nachdem eine Beitragsvereinbarung (Contributor License
Agreement) geschlossen wurde. Die Vereinbarung wird derzeit finalisiert. Bis sie vorliegt: bitte
vor einem Pull Request ein Issue öffnen, damit wir das Vorgehen abstimmen können. Beiträge bleiben
in jedem Fall unter der AGPL frei verfügbar.

Für Organisationen, deren Beschäftigte beitragen, gibt es eine eigene Fassung.

Im Pull Request prüft der Check „Beitragsvereinbarung“, ob für alle Beteiligten eine Zustimmung
vorliegt; Projektkonten und Bots wie Dependabot sind ausgenommen. Stand, Ablauf und die dabei
verarbeiteten Daten stehen in [docs/cla/README.md](docs/cla/README.md).

Neue Dateien brauchen einen SPDX-Kopf, damit das Repository
[REUSE](https://reuse.software)-konform bleibt:

```python
# SPDX-License-Identifier: AGPL-3.0-or-later
```

Dateien ohne Kopf (Bilder, Daten) werden in `REUSE.toml` zugeordnet. Prüfen mit
`reuse lint` (`pip install reuse`); in der CI läuft die Prüfung im Workflow „REUSE“.

### Urheberangaben

Urheber von mandari ist Sven Konopka. Die Urheberangabe steht an einer Stelle, in `REUSE.toml`, und
gilt von dort für jede Datei des Projekts; ausgenommen sind nur die dort eigens zugeordneten
Fremdbibliotheken. Dateiköpfe tragen deshalb nur die Lizenzkennung. Abweichende Sammelangaben
(etwa „Copyright (C) … Contributors“) gehören weder in Dateiköpfe noch in Paketmetadaten wie
`pyproject.toml`; ein Test in `apps/common/tests/test_lizenzangaben.py` prüft das.

Beitragende, deren Beiträge übernommen werden, nennen wir künftig zusätzlich zur zentralen Angabe,
nicht an ihrer Stelle:

- im Kopf jeder Datei, die sie wesentlich mitgestaltet haben, mit einer eigenen Zeile über der
  Lizenzkennung. REUSE führt diese Zeile mit der Angabe aus `REUSE.toml` zusammen.

  ```python
  # SPDX-FileCopyrightText: 2027 Erika Mustermann
  # SPDX-License-Identifier: AGPL-3.0-or-later
  ```

- über die Commits in der Liste der
  [Mitwirkenden](https://github.com/mandariOSS/mandari/graphs/contributors), auf die auch die
  README verweist.

Bitte keine Zeile für reine Formatierungen, Umbenennungen oder automatisch erzeugte Änderungen.

## Fragen

[Diskussionen](https://github.com/mandariOSS/mandari/discussions) für alles Allgemeine,
[Issues](https://github.com/mandariOSS/mandari/issues) für Fehler und Vorschläge.
