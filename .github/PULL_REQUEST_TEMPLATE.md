<!-- Pull Requests bitte gegen `dev` öffnen. Ablauf, Konventionen und Prüfungen stehen in CONTRIBUTING.md und docs/WEITERENTWICKLUNG.md.
     PRs gegen die Pflegelinien release/v0.11 und release/v0.12 (bis 31.01.2027): nur Rückportierungen (scripts/rueckportieren.py) und die Vorbereitung einer
     Patch-Version (Version, CHANGELOG), siehe docs/WEITERENTWICKLUNG.md, Abschnitt 9. -->

## Beschreibung

Was ändert dieser PR – und warum?

## Typ der Änderung

- [ ] Fehlerbehebung
- [ ] Neue Funktion
- [ ] Brechende Änderung
- [ ] Dokumentation

## Bezug zu Issue

<!-- „Closes #…“ nur, wenn dieser PR das Issue ganz erledigt; sonst „Teil von #…“.
     Sicherheitskorrekturen ohne öffentliches Issue. -->
Closes #(Nummer)

## Folgen

<!-- Kurz je Punkt, „keine“ ist eine gültige Antwort. Grundlage: sicherheit/README.md (Grundschutz++, TEST.2.2).
     Sicherheitskorrekturen hier neutral halten. -->
- Sicherheit (Rechte, Daten anderer Organisationen, neue Angriffsfläche):
- Daten und Migrationen (Rückweg, Laufzeit, Betriebsschritt):
- Schnittstellen und Bedienung (brechend? angekündigt?):
- Abhängigkeiten (neue, entfernte, Versionssprünge):
- Betrieb (Konfiguration, Schalter, Ressourcen):

## Checkliste

- [ ] Tests ergänzt oder angepasst
- [ ] CHANGELOG-Zeile unter `[Unreleased]` (bei Sicherheitskorrekturen neutral formuliert)
- [ ] Prüfungen lokal gelaufen ([Tests und Prüfungen](https://github.com/mandariOSS/mandari/blob/dev/CONTRIBUTING.md#tests-und-prüfungen))
- [ ] Dokumentation aktualisiert, falls nötig
- [ ] Neue Dateien haben einen SPDX-Kopf oder sind in `REUSE.toml` zugeordnet
- [ ] Keine Zugangsdaten und keine personenbezogenen Daten in Code, Tests oder Screenshots

## Rückportierung

<!-- „ja“ nur bei kritischen Fehlern (docs/RELEASE_POLITIK.md, Abschnitt 5), dazu Label „rueckportieren“.
     Sicherheitskorrekturen hier NICHT kennzeichnen: Ihre Rückportierung steht im privaten Advisory. -->
Rückportieren: nein

## Screenshots (falls UI-Änderung)

