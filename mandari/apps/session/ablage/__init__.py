# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ablage des Sitzungsdienstes mit DMS-Schnittstelle (Issue #154, ADR 20261209, Teil C: Phasenmodell).

Bis zum Abschluss eines Vorgangs führt mandari: Entwurf, Beratung, Sitzungsmappe und Veröffentlichung laufen über die
Ablage in Session mit einem Rechtemodell. Mit dem Abschluss (Vorlage freigegeben, Niederschrift genehmigt, Beschluss
gefasst) geht das Original samt Metadaten an die E-Akte im DMS; in mandari bleibt eine schreibgeschützte, verknüpfte
Kopie. Ohne DMS bleibt mandari führend.

- ``akten``: Akten entstehen automatisch (Vorgangsakte je Vorlage, Sitzungsakte je Sitzung, Gremienakte je Gremium),
  dazu freie Ordner. Aktenzeichen nach dem Aktenplan des Mandanten und seinen Zuordnungsregeln, Aufbewahrungsfrist,
  Dokumentart, Status und Vertraulichkeit je Dokument, Sichtbarkeit nach der zentralen Prüfung.
- ``fuehrung``: Führungsstatus je Dokument (mandari führt, Übergabe läuft, Original im DMS) und der Schreibschutz der
  Kopie.
- ``einstellungen``: Fachregeln der Ablage je Mandant (Zielsystem, Zeitpunkte der Übergabe je Dokumentart,
  Löschfrist der Kopie). Adresse und Zugang des DMS liegen bei der Anbindung des Ausgangsadapters in der
  Datendrehscheibe (``hub.adapters``), nicht in Session.
- ``aenderungen``: Änderungsprotokoll für den Änderungsfeed der Schnittstelle.
- ``api``: Bereich ``ablage`` der gemeinsamen Schnittstelle (``/api/mandari/v1/ablage/{tenant_slug}/``) zum Abholen
  durch das DMS.

Geschrieben wird nur über die Befehle in ``apps.session.befehle.ablage``.
"""
