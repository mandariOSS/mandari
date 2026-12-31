# VEX für mandari

Erzeugt vom Workflow `.github/workflows/vex.yml` (Issue #1942), nicht von Hand ändern.

- `main.cdx.json`: Stand von main, `v<Version>.cdx.json`: veröffentlichte Versionen (CycloneDX 1.6)
- `stand.json`: erstes Auftreten je Befund (`analysis.firstIssued`)

Umfang: die ausgelieferten Abhängigkeiten aus `scripts/build_sbom.sh` (Anwendung, Ingestor, Frontend).
Bewertungen: `sicherheit/vex-bewertungen.toml` und `mandari/pip-audit-ausnahmen.json` des jeweiligen Stands.
