# Sicherheitsnachweise

Dieser Ordner hält fest, wie das Projekt mandari mit Sicherheit umgeht, und liefert die Nachweise
dazu in maschinenlesbarer Form:

| Datei | Inhalt |
|---|---|
| [`grundschutz.toml`](grundschutz.toml) | Umsetzungsstand je Anforderung aus BSI Grundschutz++ (Entwicklung, Änderungen und Tests, Informationen und Assets, Konfiguration). Quelle für den Sicherheitsplan |
| [`../SystemSecurityPlan.json`](../SystemSecurityPlan.json) | System Security Plan im Format OSCAL 1.1.3, erzeugt aus `grundschutz.toml` mit `scripts/ssp_erzeugen.py` |
| [`vex-bewertungen.toml`](vex-bewertungen.toml) | Bewertungen von Schwachstellen in Abhängigkeiten für den VEX-Nachweis |
| [`allowed_signers`](allowed_signers) | Öffentliche Schlüssel für signierte Commits und Release-Tags |
| [`../security-insights.yml`](../security-insights.yml) | Sicherheitsangaben nach OpenSSF Security Insights 2.0 |

Wie Sicherheitslücken gemeldet und behoben werden, steht in [`SECURITY.md`](../SECURITY.md),
Fristen und Supportzeitraum in der [Release-Politik](../docs/RELEASE_POLITIK.md).

## Geltungsbereich

Der Sicherheitsplan gilt für **die Software mandari**: den Quellcode im Repository
`mandariOSS/mandari` (mit Spiegel auf openCode), den Prozess für Entwicklung, Test, Freigabe und
Auslieferung, die veröffentlichten Artefakte (Container-Images, SBOM, VEX) und die
Sicherheitsvoreinstellungen der ausgelieferten Container und der Anwendung.

Nicht dazu gehört der **Betrieb einer Instanz**: Server, Netze, Basisdienste wie DNS und Mail,
Endgeräte und Räume. Dafür ist der jeweilige Betreiber zuständig, auch für die Instanzen, die das
mandari-Team selbst betreibt. Hinweise für Betreiber stehen in [`DEPLOYMENT.md`](../DEPLOYMENT.md)
und in `SECURITY.md`, Abschnitt „Für Betreiber“.

Die Arbeitsplätze der Mitwirkenden gehören ebenfalls nicht zum Geltungsbereich. In die Zweige
`dev` und `main` gelangt nur, was über einen Pull Request, die Pflichtprüfungen der CI und die
Merge-Queue geht; Release-Tags werden signiert.

## Rollen und Aufgaben

| Rolle | Aufgaben |
|---|---|
| **Projektleitung** (Maintainer mit Schreibrecht) | verantwortet die Regelungen in diesem Ordner, `CONTRIBUTING.md` und `docs/WEITERENTWICKLUNG.md`; gibt Releases frei und setzt die Tags; bearbeitet Sicherheitsmeldungen und Advisories; verwaltet Zugänge, Geheimnisse der CI und Signaturschlüssel; prüft den Sicherheitsplan |
| **Mitwirkende** | ändern ausschließlich über Pull Requests nach `CONTRIBUTING.md`; legen keine Zugangsdaten und keine personenbezogenen Daten in Code, Tests oder Screenshots ab; melden Sicherheitslücken nur über den Weg in `SECURITY.md` |
| **Automatische Prüfungen** | CI (Tests, CodeQL, pip-audit, npm audit, REUSE, Mandantentrennung), Merge-Queue, Dependabot, nächtlicher VEX-Lauf, automatisches Review |
| **Betreiber** (außerhalb des Projekts) | installieren, konfigurieren und aktualisieren eine Instanz; sichern Daten und Schlüssel |

Neue Mitwirkende finden die Regeln über `CONTRIBUTING.md`, das bei jedem Pull Request verlinkt ist.

## Informationen und Assets

| Information oder Asset | Ort | Schutzbedarf | Zuständig |
|---|---|---|---|
| Quellcode, Dokumentation, Konfiguration als Code | GitHub `mandariOSS/mandari`, Spiegel `gitlab.opencode.de/mandari/mandari` | öffentlich (Integrität hoch) | Projektleitung |
| Issues, Pull Requests, Diskussionen | GitHub | öffentlich | Projektleitung |
| Releases, Container-Images, SBOM, VEX | GitHub Releases, `ghcr.io/mandarioss`, Zweig `vex` | öffentlich (Integrität hoch) | Projektleitung |
| Gemeldete Sicherheitslücken, Advisories vor der Veröffentlichung | GitHub Security Advisories (privat), `security@mandari.de` | vertraulich | Projektleitung |
| Geheimnisse der CI (Deploy-Schlüssel für openCode, Tokens) | GitHub Actions Secrets | streng vertraulich | Projektleitung |
| Private Signaturschlüssel | nur auf den Rechnern der Projektleitung | streng vertraulich | Projektleitung |

Die Klassen bedeuten: **öffentlich** darf jeder sehen; **intern** nur Mitwirkende im Projekt;
**vertraulich** nur die, die es für ihre Aufgabe brauchen; **streng vertraulich** nur die
Projektleitung, und nie im Klartext außerhalb des vorgesehenen Speichers.

Für die **Daten in der Anwendung** gelten der Schutzbedarf je Datenart im
[Kryptokonzept](../docs/KRYPTOKONZEPT.md), Abschnitt 1, und das Löschkonzept in
[`docs/DATENSCHUTZ.md`](../docs/DATENSCHUTZ.md). Abhängigkeiten mit Version, Herkunft und Lizenz
stehen in den Lockfiles und in der SBOM jedes Releases.

## Regeln für den Umgang

- **Geheimnisse** gehören nie ins Repository, in Issues, Pull Requests, Logs oder Screenshots.
  Die CI liest sie nur in den Workflows, die sie brauchen; Workflows starten mit Leserechten
  oder ganz ohne Rechte und erhalten weitere nur je Job.
- **Weitergabe nur bei Bedarf:** Einzelheiten zu Sicherheitslücken stehen nur im privaten Advisory
  und gehen nur an die Beteiligten. Öffentliche Issues enthalten keine Angaben zu Zugängen,
  Servern oder Netzaufbau.
- **Veröffentlichen** (Release, Images, Advisory) darf nur die Projektleitung. Images baut und
  veröffentlicht ausschließlich die CI: Release-Images aus einem getaggten Commit (Tags mit der
  Version), dazu bei jedem Push auf `main` die Images `latest` und `main-<Commit>` und auf `dev`
  die Images `dev` und `dev-<Commit>` aus diesem Stand. Die Spiegelung nach openCode läuft automatisch aus `main`.
- **Kennzeichnung:** Jede Datei trägt Lizenz und Urheber nach REUSE (Prüfung in der CI).
  Bezeichnungen von Zweigen, Images und Artefakten enthalten keine vertraulichen Angaben.
- **Neue Abhängigkeiten und Werkzeuge** kommen nur über einen geprüften Pull Request: Pakete aus
  PyPI und npm über die Lockfiles, Actions mit Commit-SHA.

## Konfigurationsmanagement

Die Konfiguration der ausgelieferten Software steht versioniert im Repository: Dockerfiles,
`docker-compose.yml`, Helm-Chart unter `deploy/kubernetes/`, `Caddyfile` und `.env.example` mit
allen Einstellungen. Änderungen daran laufen wie jede Änderung über Pull Requests. Die
Konfiguration einer Instanz legt `install.sh` als `.env` mit Dateirechten 600 an; `manage.py
doctor` gleicht sie mit dem laufenden Prozess ab und läuft bei jeder Aktualisierung mit `update.sh`.

**Voreinstellungen und Zugangsdaten:** Die Software kennt keine Default-Zugangsdaten. `install.sh`
erzeugt alle Geheimnisse zufällig, ohne `DEBUG` startet die Anwendung nicht mit dem eingebauten
Rückfallwert für `SECRET_KEY` (fehlt die Variable ganz, gilt dieser Wert), und das erste
Admin-Konto legt der Betreiber mit einem Passwort an, das die Passwortregeln der Anwendung
erfüllt. Den Platzhalter aus `.env.example` meldet `manage.py doctor` (Prüfung `umgebung`), er
sperrt den Start aber nicht: Wer die Datei von Hand übernimmt, muss den Schlüssel ersetzen, wie es
`DEPLOYMENT.md` verlangt.

## Notfalländerungen

Eine Notfalländerung ist vor allem die Korrektur einer Sicherheitslücke oder eines Fehlers, der
Datenverlust oder Ausfall verursacht.

- **Zuständig:** die Projektleitung.
- **Vorgehen:** Sicherheitslücken im privaten Advisory nach `SECURITY.md`; die Korrektur entsteht
  wie jede Änderung über `dev`, im öffentlichen Pull Request neutral formuliert, und kommt mit
  einem Release-PR nach `main`. Hotfixes an `dev` vorbei gibt es nicht.
- **Mindestprüfung:** alle Pflichtprüfungen der CI und die Merge-Queue, ohne Ausnahme.
- **Fristen:** nach Schweregrad laut Release-Politik, Abschnitt 4 (kritisch 72 Stunden, hoch
  7 Tage, mittel 30 Tage). Geht das nicht, folgt eine Übergangsmaßnahme mit Termin.
- **Mittel:** private Advisories mit temporärem Fork bei GitHub, die CI, `update.sh` mit
  automatischem Rückfall.

## Verlust von Schlüsseln, Zugängen und Geräten

Geht ein Gerät mit Zugang zum Projekt verloren, oder ist ein Schlüssel oder Token bekannt
geworden:

1. Zugang sperren: betroffene Tokens und Deploy-Schlüssel bei GitHub bzw. openCode widerrufen,
   Signaturschlüssel im GitHub-Konto entfernen.
2. Ersetzen: neue Schlüssel und Geheimnisse anlegen und in den Secrets der CI eintragen.
3. Den alten Signaturschlüssel in [`revoked_signers`](revoked_signers) eintragen. Ein Datum mit
   `valid-before` in `allowed_signers` reicht nicht, weil sich das Datum eines Tags zurückdatieren
   lässt. Der Widerruf macht auch ältere Signaturen dieses Schlüssels ungültig: Die vor dem
   Verlust veröffentlichten Tags mit ihrem Commit hier vermerken und mit dem neuen Schlüssel neu
   signieren.
4. Prüfen, ob in der Zeit seit dem Verlust etwas mit dem Zugang verändert wurde (Commits, Releases,
   Workflow-Läufe).

Ein wieder aufgetauchtes Gerät wird neu aufgesetzt, bevor es wieder Zugang erhält; widerrufene
Schlüssel werden nicht wieder verwendet. Für die Schlüssel der Anwendung gilt der Notfallwechsel
im Kryptokonzept, Abschnitt 5.5.

## Signaturen prüfen

Alle Release-Tags und die Commits der Projektleitung sind mit dem SSH-Schlüssel aus diesem Ordner
signiert. Tags vor Version 0.15.6 haben wir am 31.12.2026 nachträglich signiert: Sie zeigen auf
denselben Commit wie bei der Veröffentlichung, der Vermerk steht in der Nachricht des Tags. Wer das
Repository vorher geklont hat, holt sie einmal neu: `git fetch --tags --force`. Commits, die GitHub selbst erzeugt (Merge-Queue, Zusammenführen im
Browser), signiert GitHub mit seinem eigenen Schlüssel. GitHub zeigt beides als „Verified“.
Commits anderer Mitwirkender tragen deren eigene Signatur oder keine; eine Signatur ist für
Beiträge keine Bedingung, sie kommen über Review und Merge-Queue.

Unabhängig von GitHub prüft Git die Tags mit dem Schlüssel aus diesem Ordner:

```bash
git clone https://github.com/mandariOSS/mandari.git && cd mandari
git config gpg.ssh.allowedSignersFile sicherheit/allowed_signers
git config gpg.ssh.revocationFile sicherheit/revoked_signers
git verify-tag v0.16.0
```

Die Ausgabe muss `Good "git" signature for mandariSoftware` enthalten.

Ab Version 0.16 trägt jeder Release-Tag eine **Freigabeerklärung**: Version und Commit, das Ergebnis der
Pflichtprüfungen, seit wann der Stand in Produktion läuft, Datum und Name. Sie steht in der Nachricht des Tags
(`git show v0.16.0`) und ist damit von derselben Signatur gedeckt. Signatur und Erklärung zusammen prüft
`python scripts/freigabe.py pruefen v0.16.0`; dieselbe Prüfung läuft im Release-Workflow, bevor Images entstehen.

### Images

An den Images `mandari` und `ingestor` jedes Releases ab 0.16 hängen signierte Nachweise
(Attestierungen). Der Job „Attestierungen“ in `.github/workflows/release.yml` erzeugt sie direkt nach
dem Bau und signiert über [Sigstore](https://www.sigstore.dev/): Einen Schlüssel, der verloren gehen
könnte, gibt es nicht; das Zertifikat nennt Workflow und Tag, und jede Signatur steht im öffentlichen
Protokoll Rekor.

| Nachweis | Typ (`--type`) |
|---|---|
| Stückliste des Images, bei `mandari` dazu die des Frontends (CycloneDX) | `cyclonedx` |
| Bekannte Schwachstellen mit Bewertung am Tag des Releases (CycloneDX VEX) | `https://cyclonedx.org/vex` |
| Build-Herkunft: Repository, Commit, Workflow und Lauf (SLSA 1.0) | `slsaprovenance1` |
| Prüfergebnis von Trivy (SARIF) | `https://www.schemastore.org/schemas/json/sarif-2.1.0.json` |

Mit [Cosign](https://docs.sigstore.dev/cosign/system_config/installation/) prüfen, dass ein Image aus
dem Release-Workflow dieses Repositorys stammt:

```bash
VERSION=v0.16.0
cosign verify-attestation --type slsaprovenance1 \
  --certificate-identity "https://github.com/mandariOSS/mandari/.github/workflows/release.yml@refs/tags/$VERSION" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  "ghcr.io/mandarioss/mandari:$VERSION" | jq -r '.payload | @base64d | fromjson | .predicate'
```

Schlägt die Prüfung fehl, das Image nicht einspielen und `security@mandari.de` informieren. Andere Typen aus
der Tabelle geben die übrigen Nachweise aus. Das Image `website` entsteht in einem eigenen Repository und trägt
diese Nachweise nicht.

### Images nachbauen

Die Images `mandari` und `ingestor` jedes Releases ab 0.16 lassen sich aus dem Quellcode **bitgleich** nachbauen
(reproducible builds). Wer es nachrechnet, muss weder GitHub noch uns glauben, dass im Image nur steckt, was im
Repository steht. Nötig sind Linux, Python ab 3.12, Git, Docker mit buildx und rund 10 GB Platz:

```bash
git clone https://github.com/mandariOSS/mandari.git && cd mandari
docker buildx create --use                              # einmalig: Treiber docker-container
python3 scripts/nachbau.py release v0.16.0 --image mandari
```

Die Ausgabe endet mit `Bitgleich: sha256:…`, sonst nennt sie die Dateien, die sich unterscheiden. So ist die
Build-Umgebung festgelegt:

| Bestandteil | Festgelegt durch |
|---|---|
| Quellcode | Commit des Release-Tags, im Image als Label `org.opencontainers.image.revision` |
| Basis-Images (Python, Node, uv) | Prüfsumme in jedem `FROM` der Dockerfiles |
| Pakete aus PyPI und npm | `uv.lock` und `package-lock.json` mit Prüfsummen, nur fertige Wheels |
| Pakete von Debian | Paketstand eines Zeitpunkts aus snapshot.debian.org, im Image als Label `dev.mandari.debian-stand` (`deploy/images/debian-pakete.sh`) |
| Zeitstempel | Zeitpunkt des Commits (`SOURCE_DATE_EPOCH`), auch für alle Dateien im Image |
| Bytecode der Python-Pakete | ohne Zeitstempel, an den Inhalt der Quelldatei gebunden |
| Protokolle und Zwischenspeicher des Baus | werden entfernt |

Verglichen wird die Kennung der Image-Konfiguration mit den Prüfsummen aller Schichten. Die Komprimierung zählt
nicht mit, sie hängt von der Version von BuildKit ab. Der Release-Workflow baut jedes Release gleich nach dem
Veröffentlichen nach, der Workflow `.github/workflows/nachbau.yml` das jüngste jede Woche, und er baut `dev`
zweimal auf getrennten Rechnern. Images der Zweige `main` und `dev` haben keinen festen Paketstand und sind davon
ausgenommen.

Die Stücklisten der Quellen (Anwendung, Ingestor, Frontend) hängen zusätzlich als Dateien am
GitHub-Release, nicht im openCode-Spiegel, der nur Zweige und Tags erhält.

## Schwachstellen-Nachweis (VEX)

Der Workflow `.github/workflows/vex.yml` prüft jede Nacht die Stückliste von `main` und dem
jüngsten Release mit Trivy und legt das Ergebnis als CycloneDX-VEX im Zweig `vex` ab
(`main.cdx.json`, `v<Version>.cdx.json`). Jede Schwachstelle trägt das Datum, an dem sie zuerst
gefunden wurde, und den Stand der Bewertung. Bewertungen (etwa „nicht betroffen, weil der Code
nicht erreichbar ist“) stehen in [`vex-bewertungen.toml`](vex-bewertungen.toml). Für jeden Stand
gelten nur die Bewertungen aus diesem Stand: Eine neue Bewertung entlastet `main` und die
Versionen erst, wenn sie mit dem Release dort ankommt.

Das VEX im Zweig deckt die Pakete aus PyPI und npm ab und ist immer aktuell. Das VEX am Image
(Abschnitt „Images“) enthält zusätzlich die Pakete von Debian aus dem Basis-Image und hält den Stand am
Tag des Releases fest. Gibt es für ein Debian-Paket noch keine Korrektur, steht dort die Einschätzung
der Distribution; der Befund bleibt offen, bis wir ihn selbst bewertet haben.

## Sicherheitsplan nach Grundschutz++

`grundschutz.toml` führt jede Anforderung der Praktiken Entwicklung (DEV), Änderungen und Tests
(TEST), Informationen und Assets (ASST) und Konfiguration (KONF) aus dem
[Grundschutz++-Katalog](https://github.com/BSI-Bund/Stand-der-Technik-Bibliothek) mit Status,
Begründung und Nachweisen. Der Status folgt OSCAL:

| Status | Bedeutung |
|---|---|
| `implemented` | umgesetzt, Nachweise verlinkt |
| `partial` | teilweise umgesetzt; was fehlt, steht in der Begründung |
| `planned` | nicht umgesetzt |
| `not-applicable` | gehört nicht zum Geltungsbereich oder passt nicht auf die Software; die Begründung sagt, warum |

Nach jeder Änderung an `grundschutz.toml`:

```bash
python scripts/ssp_erzeugen.py            # schreibt SystemSecurityPlan.json
python scripts/ssp_erzeugen.py --pruefen  # prüft, ob die Datei aktuell ist (läuft in der CI)
```

Beide Läufe prüfen auch, dass `grundschutz.toml` genau die Anforderungen des Katalogauszugs
[`grundschutz-katalog.tsv`](grundschutz-katalog.tsv) mit Modalverb und Stufe enthält. Bei einer
neuen Fassung von Grundschutz++ erst `grundschutz.toml` anpassen (auch `katalog_stand`), dann mit
`python scripts/ssp_erzeugen.py --katalog <aufgelöster Katalog als JSON>` gegen den BSI-Katalog
abgleichen; das schreibt auch den Auszug neu.

Die Kennungen im Plan heißen wie im BSI-Katalog (`DEV.1.1`), weil die Badge-Auswertung von openCode
sie daran erkennt. Ob das noch stimmt, steht im Badge-Bericht: „Alle 0 Kontrollen sind implementiert“
heißt, dass openCode keine Anforderung gefunden hat und das Badge nichts aussagt.

## Überprüfung

Die Projektleitung prüft die Regelungen in diesem Ordner, den Sicherheitsplan und
`security-insights.yml` **mindestens halbjährlich** und zusätzlich bei einem Sicherheitsvorfall,
einer neuen Fassung von Grundschutz++ oder einer wesentlichen Änderung der Architektur. Das Datum
der letzten Prüfung steht in `grundschutz.toml` (`geprueft_am`) und in `security-insights.yml`
(`last-reviewed`). Liegt die Prüfung mehr als sechs Monate zurück, warnt die CI.
