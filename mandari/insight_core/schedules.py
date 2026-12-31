# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zeitpläne des Bürgerportals (``apps.events.schedule``, Issue #515).

- ``verortung_automatisch``: alle ``GEOREF_AUTO_INTERVAL_MINUTES`` (Standard 15) Minuten ein begrenzter
  Verortungslauf (Regex/Gazetteer, ``GEOREF_AUTO_LIMIT`` Vorlagen, abschaltbar mit
  ``GEOREF_AUTO_ENABLED=false``). Bis Issue #515 lief er in einem Faden im Webprozess.
- ``rueckmeldungen_aufraeumen``: täglich um 03:50 Uhr (``TIME_ZONE``) Rückmeldungen zu Seiten
  nach zwölf Monaten löschen (``INSIGHT_FEEDBACK_RETENTION_DAYS``). Idempotent; ein verpasster Termin
  wird einmal nachgeholt.
- ``kommunenverzeichnis_abgleichen``: stündlich die gelisteten Kommunen ins Kommunenverzeichnis übernehmen, soweit
  sie dort fehlen (Issue #783). Nach dem Deploy und nach dem Listen einer Kommune ist der Kommunenwechsel so ohne
  Handgriff vollständig; der Import der CSV-Datei bleibt ein eigener Schritt (docs/INSIGHT.md#1-kommunenwechsel-und-kommunenverzeichnis).
- ``texterkennung_einplanen``: alle zwei Minuten, nur mit ``TEXT_EXTRACTION_RUNNER=worker`` (Issues #530, #919,
  #1107): liegen gebliebene Beanspruchungen freigeben und je Datei mit abgelegtem Inhalt, deren Erkennung wartet oder
  veraltet ist, einen Auftrag einreihen, ohne zu beanspruchen (``hub.ris.erkennung.einplanen``): zuerst
  ``file.read_text_layer`` in ``text`` (nur Textebene), ``file.extract_text`` in ``ocr`` nur für Dateien, deren
  Textebene nicht reicht; ohne Worker für ``text`` alles in ``ocr``. Reihum über die Quellen. Mit dem Standard
  ``ingestor`` erkennt der OCR-Worker des Ingestors den Text.
- ``texte_pruefen``: nachts um 2:20, nur mit ``TEXT_EXTRACTION_RUNNER=worker`` und ``TEXT_NEUERKENNUNG_OFFEN`` > 0
  (Issue #940): bis zu ``TEXT_NEUERKENNUNG_PRUEFEN`` erledigte Texte auf erkennbare Fehler prüfen (Zeichensalat,
  falsche Kodierung, fast leer) und ihre Neuerkennung anfordern, solange weniger als ``TEXT_NEUERKENNUNG_OFFEN``
  ausstehen (``hub.ris.neuerkennung``). Die Neuerkennung plant ``texterkennung_einplanen`` nach den wartenden ein.
- ``sitemap_aufteilen``: alle 30 Minuten Aufteilung und Einträge der Sitemaps vorberechnen (Issues #1259, #1934), je
  gelistete Kommune und Art, fehlende zuerst, sonst die älter als 24 Stunden
  (``services.sitemaps.aufteilungen_erneuern``). Sitemap-Index und nummerierte Dateien lesen nur diese Werte und
  antworten so auch ohne Cache schnell.
- ``oeffentliche_zahlen_fortschreiben``: alle zehn Minuten die Zahlen je Kommune für ``/api/stats/`` und
  ``/api/stats/bodies/`` zählen und ablegen (Issue #1478, ``services.portal_stats.api_stand``). Die Abrufe lesen nur
  diesen Stand; ohne Stand zählt der erste Abruf einmal selbst.
- ``snapshots_pflegen``: stündlich abgelaufene Snapshot-Dateien der offenen Schnittstelle entfernen und liegen
  gebliebene Anforderungen wieder einreihen (Issue #2007, ``hub.api.snapshot_ablage``). Gebaut wird nur auf Abruf, vom
  Befehl ``oparl_snapshots_bauen`` in einem eigenen Prozess.
- ``vorgang_abos_versenden``: täglich um 07:15 Uhr die E-Mails bei Neuem zu einem Vorgang (Issue #2025,
  ``services.vorgang_abo``), nur mit ``INSIGHT_VORGANG_MAILS_ENABLED``; unbestätigte Anmeldungen löscht er immer.
- ``stadtteile_zuordnen``: stündlich die Vorgänge der letzten 24 Monate den Stadtteilen zuordnen (Issue #2030,
  ``services.stadtteilseiten``), je gelistete Kommune mit Flächen. Seiten, Feeds und Einstiege lesen diesen Stand.
- ``themen_zuordnen``: stündlich dieselben Vorgänge den Themen zuordnen (Issue #2032, ``services.themenseiten``), je
  gelistete Kommune.
- ``fragestunden_zaehlen``: alle sechs Stunden zählen, in welchen Gremien die Einwohnerfragestunde üblich ist (Issue
  #2034, ``services.mitreden``), je gelistete Kommune.
- ``anfragen_zaehlen``: alle sechs Stunden Eingänge, Antworten und Dauer der Anfragen aus den Ratsdaten ableiten (Issue
  #1769, ``services.anfragenzahlen``), je gelistete Kommune.
- ``portal_domains_pruefen``: alle fünf Minuten die eigenen Domains der Kommunenportale prüfen, die noch nicht erreichbar
  oder gestört sind, die übrigen einmal am Tag (Epic #2040, ``services.portaldomain_pruefung``).
"""

from __future__ import annotations

from django.conf import settings
from django.tasks import task

from apps.events.schedule import Catchup, cron, every

from .services import anfragenzahlen, mitreden, stadtteilseiten, themenseiten, vorgang_abo
from .services.georef_runner import run_auto_georef_pass
from .services.kommunenverzeichnis_import import aus_koerperschaften
from .services.page_feedback import purge_expired
from .services.portal_stats import api_stand
from .services.portaldomain_pruefung import faellige_pruefen
from .services.sitemaps import aufteilungen_erneuern


@every(minutes=max(1, int(settings.GEOREF_AUTO_INTERVAL_MINUTES)))
@task
def verortung_automatisch() -> None:
    """Begrenzter automatischer Verortungslauf; eine Cache-Sperre verhindert parallele Läufe."""
    run_auto_georef_pass()


@cron("50 3 * * *")
@task
def rueckmeldungen_aufraeumen() -> int:
    """Löscht Rückmeldungen nach der Aufbewahrungsfrist; liefert ihre Anzahl."""
    return purge_expired()


@cron("15 7 * * *")
@task
def vorgang_abos_versenden() -> int:
    """E-Mails bei Neuem zu einem Vorgang, je Adresse höchstens eine am Tag; Rückgabe: Zahl der Mails."""
    vorgang_abo.aufraeumen()
    return vorgang_abo.versenden()


@every(hours=1)
@task
def kommunenverzeichnis_abgleichen() -> int:
    """Gelistete Kommunen ohne Verzeichniseintrag übernehmen (idempotent); Rückgabe: Zahl der neuen Einträge."""
    return aus_koerperschaften().neu


@every(hours=1)
@task
def stadtteile_zuordnen() -> int:
    """Vorgänge je Stadtteil neu zuordnen (Issue #2030); Rückgabe: Zahl der Kommunen mit Stadtteilen."""
    return stadtteilseiten.vorberechnen()


@every(hours=1)
@task
def themen_zuordnen() -> int:
    """Vorgänge je Thema neu zuordnen (Issue #2032); Rückgabe: Zahl der Kommunen."""
    return themenseiten.vorberechnen()


@every(hours=6)
@task
def fragestunden_zaehlen() -> int:
    """Gremien mit üblicher Einwohnerfragestunde neu zählen (Issue #2034); Rückgabe: Zahl der Kommunen."""
    return mitreden.vorberechnen()


@every(hours=6)
@task
def anfragen_zaehlen() -> int:
    """Zahlen zu Anfragen neu ableiten (Issue #1769); Rückgabe: Zahl der Kommunen."""
    return anfragenzahlen.vorberechnen()


@every(minutes=5)
@task
def portal_domains_pruefen() -> int:
    """DNS, Zertifikat und Erreichbarkeit eigener Domains prüfen (Epic #2040); Rückgabe: Zahl der geprüften."""
    return faellige_pruefen()


@every(minutes=30)
@task
def sitemap_aufteilen() -> int:
    """Aufteilung der Sitemaps vorberechnen (fehlende und veraltete); Rückgabe: Zahl der neu berechneten."""
    return aufteilungen_erneuern()


@every(minutes=10)
@task
def oeffentliche_zahlen_fortschreiben() -> int:
    """
    Zahlen für ``/api/stats/`` vorberechnen (Issue #1478); Rückgabe: Zahl der Kommunen mit Vorgängen.

    Lässt sich der Stand nicht ablegen, scheitert der Lauf (sichtbar in den Aufträgen), statt Erfolg zu melden.
    """
    return len(api_stand(refresh=True)["je_kommune"]["papers"])


@every(hours=1)
@task
def snapshots_pflegen() -> int:
    """Abgelaufene Snapshot-Dateien entfernen, offene Anforderungen einreihen; Rückgabe: Zahl der entfernten."""
    from hub.api import snapshot_ablage

    return snapshot_ablage.pflegen()


@task
def texterkennung_einplanen() -> int:
    """Aufträge der Texterkennung einreihen (nur mit TEXT_EXTRACTION_RUNNER=worker); Rückgabe: ihre Zahl."""
    from hub.ris.erkennung import einplanen

    return einplanen()


# Nur eingeplant, wenn die Aufträge den Text erkennen; sonst entstünde alle zwei Minuten ein leerer Lauf
if str(getattr(settings, "TEXT_EXTRACTION_RUNNER", "ingestor")) == "worker":
    texterkennung_einplanen = every(minutes=2)(texterkennung_einplanen)


@task
def texte_pruefen() -> int:
    """Kaputte Texte im Bestand finden und ihre Neuerkennung anfordern (Issue #940); Rückgabe: Anforderungen."""
    from hub.ris.neuerkennung import zeitplan

    return zeitplan()


# Nur eingeplant mit Aufträgen der Texterkennung und einer Obergrenze ausstehender Neuerkennungen (Standard 0 = aus)
if (
    str(getattr(settings, "TEXT_EXTRACTION_RUNNER", "ingestor")) == "worker"
    and int(getattr(settings, "TEXT_NEUERKENNUNG_OFFEN", 0)) > 0
):
    texte_pruefen = cron("20 2 * * *", catchup=Catchup.AUSLASSEN)(texte_pruefen)
