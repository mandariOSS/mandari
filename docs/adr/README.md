# Architekturentscheidungen (ADR)

Jede Entscheidung mit Wirkung auf Architektur, Werkzeuge oder Konventionen wird hier im
[MADR-Format](https://adr.github.io/madr/) festgehalten: Kontext, Optionen, Entscheidung, Folgen.
Dateiname `JJJJMMTT-kurztitel.md`. Status: vorgeschlagen, angenommen, abgelöst.

| ADR | Titel | Status |
|-----|-------|--------|
| [20260909-frontend-komponenten-und-build.md](20260909-frontend-komponenten-und-build.md) | Frontend: Komponentenbibliothek, Build-Pipeline, CSP in Stufen | angenommen |
| [20260909-qualitaetsgates-ci.md](20260909-qualitaetsgates-ci.md) | Qualitätsgates in der CI und Ratchet-Prinzip | angenommen |
| [20260909-schema-contract-django-ingestor.md](20260909-schema-contract-django-ingestor.md) | Schema-Contract zwischen Django und Ingestor | angenommen |
| [20260917-kein-scraping-sternberg-regisafe-komuna.md](20260917-kein-scraping-sternberg-regisafe-komuna.md) | Kein Scraping für gehostetes Sternberg RIM, regisafe und komuna; Kooperationspfad | angenommen |
| [20260929-schichtenmodell.md](20260929-schichtenmodell.md) | Datendrehscheibe A1: Vier Schichten mit durchgesetzten Abhängigkeitsregeln | angenommen |
| [20260929-ereignistechnik-postgres.md](20260929-ereignistechnik-postgres.md) | Datendrehscheibe A2: Ereignistechnik in PostgreSQL: Outbox-Journal und Worker, kein Broker | angenommen |
| [20260929-sequenzierer.md](20260929-sequenzierer.md) | Datendrehscheibe A3: Folgenummer nach dem Commit: Sequenzierer mit `pg_snapshot_xmin` | angenommen |
| [20260929-auftraege-und-zeitplaene.md](20260929-auftraege-und-zeitplaene.md) | Datendrehscheibe A4: Aufträge und Zeitpläne: eigenes Django-Tasks-Backend auf PostgreSQL | angenommen |
| [20260929-ereignisvertraege.md](20260929-ereignisvertraege.md) | Datendrehscheibe A5: Verträge für Ereignisse und Befehle: JSON Schema, nur additive Änderungen | angenommen |
| [20260929-befehle-synchron.md](20260929-befehle-synchron.md) | Datendrehscheibe A6: Befehle laufen synchron: In-Process- und HTTP-Client, Idempotenzschlüssel, RFC 9457 | angenommen |
| [20260929-kanonisches-modell.md](20260929-kanonisches-modell.md) | Datendrehscheibe A7: Kanonisches RIS-Modell: OParl-Kern mit Erweiterungen, stabile uuid5-Kennungen, Löschsemantik | angenommen |
| [20260929-fremdschluessel-ris-bestand.md](20260929-fremdschluessel-ris-bestand.md) | Datendrehscheibe A8: Fremdschlüssel auf den RIS-Bestand: nie CASCADE | angenommen |
| [20260929-adapter-rahmen.md](20260929-adapter-rahmen.md) | Datendrehscheibe A9: Adapter-Rahmen: übersetzen ohne Geschäftsregeln, Zustellprotokoll, dünne Webhooks mit HMAC | angenommen |
| [20260929-aenderungsfeed-format.md](20260929-aenderungsfeed-format.md) | Datendrehscheibe A10: Änderungsfeed: Cursor, upsert/delete/redact, Snapshot-Übergabe, 410 | angenommen |
| [20260929-portal-modul.md](20260929-portal-modul.md) | Datendrehscheibe A11: Bürgerportal als eigenes Fachmodul; `insight_core` wird reiner RIS-Bestand | vorgeschlagen |
| [20260930-pdf-seitenanalyse-bibliothek.md](20260930-pdf-seitenanalyse-bibliothek.md) | PDF-Seitenanalyse mit pypdfium2 und pypdf statt PyMuPDF (Lizenz) | angenommen |
| [20261002-koerperschaften-im-mandanten.md](20261002-koerperschaften-im-mandanten.md) | Körperschaften im Mandanten: Der Mandant ist die Verwaltung, die Körperschaft die rechtliche Einheit | angenommen |
| [20261003-rechte-mit-geltungsbereich.md](20261003-rechte-mit-geltungsbereich.md) | Rechte mit Geltungsbereich in Session: Objektart und Aktion, Zuweisung für Bereich und Zeitraum | angenommen |
| [20261004-texterkennung-shared.md](20261004-texterkennung-shared.md) | Texterkennung als eine Bibliothek in `shared/` und als Auftrag `file.extract_text` | angenommen, teilweise abgelöst |
| [20261007-live-uebertragung.md](20261007-live-uebertragung.md) | Live-Übertragungen: Anbieter-Adapter, Einblendungsprofile als Daten, keine Bild- und Tonspeicherung | angenommen |
| [20261007-dokumentkette.md](20261007-dokumentkette.md) | Dokumentkette: Abruf, Ablage und Texterkennung als Aufträge über Ereignisse | angenommen |
| [20261105-eine-schnittstelle-api-first.md](20261105-eine-schnittstelle-api-first.md) | Eine Schnittstelle: API-first auf OParl, kommParl und OpenAPI | angenommen |
| [20261128-installationsprofile.md](20261128-installationsprofile.md) | Installationsprofile: Module schaltbar, Kriterien für eigene Dienste | vorgeschlagen |
| [20261128-api-first-ohne-ausnahme.md](20261128-api-first-ohne-ausnahme.md) | API-first ohne Ausnahme: Jede Datenänderung ist ein Befehl, die Oberfläche ein Client | angenommen |
| [20261202-personenschluessel-tresor.md](20261202-personenschluessel-tresor.md) | Schlüssel je Person in einem eigenen Tresor: Löschen wirkt auch in den Sicherungen | angenommen |
| [20261202-ende-zu-ende-verschluesselung.md](20261202-ende-zu-ende-verschluesselung.md) | Ende-zu-Ende-Verschlüsselung in Organisationen: Olm/Megolm aus der Matrix-Krypto, MLS als späterer Weg | angenommen |
| [20261203-work-suche-verschluesselt.md](20261203-work-suche-verschluesselt.md) | Suche über die eigenen Inhalte einer Organisation: Index verschlüsselt je Organisation, Suche im Speicher, Rechte zur Suchzeit | angenommen |
| [20261203-freigabe-an-organisationen.md](20261203-freigabe-an-organisationen.md) | Freigabe an andere Organisationen: Autorisierung beim Eigentümer, Schlüssel bleibt bei der Eigentümerin | angenommen |
| [20261203-vektorsuche.md](20261203-vektorsuche.md) | Vektorsuche: pgvector in PostgreSQL, bge-m3, Rangfusion mit den Wörtern | angenommen |
| [20261209-session-entschaedigung-vorlagen-ablage.md](20261209-session-entschaedigung-vorlagen-ablage.md) | Session-Ausbau: Entschädigung mit Finanzverfahren, Vorlageneditor mit Hausvorlagen, Ablage mit DMS-Schnittstelle | angenommen |

Die Einträge „Datendrehscheibe A1–A11“ gehören zusammen (Epic #476); die Reihenfolge der Nummern entspricht den Abhängigkeiten.

Nachträge vom 11.11.2026 (#1341) gleichen A1, A4, A5, A6, A9, A10, die Dokumentkette und „Eine Schnittstelle“
mit dem Code ab. Überholte Stellen tragen einen datierten Vermerk; Entscheidungen und Status bleiben.
