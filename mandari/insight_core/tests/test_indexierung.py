# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Indexierung des Bürgerportals durch Suchmaschinen (Issue #914).

- Sitemaps: alle öffentlichen Vorgänge und Sitzungen in nummerierten Dateien (höchstens ``EINTRAEGE_JE_DATEI``),
  im Index gelistet mit ``lastmod`` je Datei; Pfade mit dem Präfix ``/sitemap-insight-``; Stadtseite in der
  Grund-Sitemap; Personen nur mit laufender Mitgliedschaft.
- ``lastmod`` nur mit glaubhaftem Änderungszeitpunkt (Issue #939): keine Ersatzwerte der Quelle (1999-12-31), keine
  Zeitpunkte in der Zukunft, kein Rückfall auf den letzten Abgleich, auch nicht für Stadtseite und Grund-Sitemap.
- Aufteilung vorberechnet (Issue #1259): Der Index liest sie aus der Datenbank, auch ohne Cache, mit gleich vielen
  Abfragen für jede Zahl von Kommunen; der Zeitplan rechnet fehlende und veraltete neu, der Index nur in Grenzen.
- Personen ohne laufende Mitgliedschaft: ``noindex, follow``, Seite bleibt erreichbar.
- ``noindex`` für Suche, Listen mit Parametern, Teilansichten und Dateien; Beschlussseiten mit robots und Canonical.
- Crawlbare Wege: Brotkrume auf die Stadtseite ohne Weiterleitung, Umwege über die Wahl der Kommune mit ``nofollow``,
  Stadtseiten auf ``/insight/`` als Textzeile.
"""

from __future__ import annotations

import re
import uuid
import xml.etree.ElementTree as ET
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from insight_core import publication
from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlFile,
    OParlMeeting,
    OParlMembership,
    OParlOrganization,
    OParlPaper,
    OParlPerson,
    OParlSource,
    PublicQuestion,
    SitemapAufteilung,
    SitemapDatei,
    validate_body_slug,
)
from insight_core.services import body_deletion, file_cache, indexierung, safe_fetch, sitemaps

pytestmark = pytest.mark.django_db

NS = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
HEUTE = date(2026, 10, 7)
# Den Cache leert vor und nach jedem Test die Fixture in insight_core/tests/conftest.py


def _kommune(nummer: int, name: str, **felder: Any) -> OParlBody:
    source = OParlSource.objects.create(name=f"RIS {name}", url=f"https://ris{nummer}.example.org/system")
    return OParlBody.objects.create(
        external_id=f"https://ris{nummer}.example.org/body/1", source=source, name=name, **felder
    )


def _vorgang(body: OParlBody, nummer: int, **felder: Any) -> OParlPaper:
    # Aus den letzten zwei Jahren: Alte Vorgänge ohne Text fehlen in der Sitemap (TestNurSeitenMitInhalt)
    felder.setdefault("date", timezone.now())
    return OParlPaper.objects.create(
        external_id=f"{body.external_id}/paper/{nummer}", body=body, name=f"Vorgang {nummer}", **felder
    )


def _sitzung(body: OParlBody, nummer: int, **felder: Any) -> OParlMeeting:
    return OParlMeeting.objects.create(
        external_id=f"{body.external_id}/meeting/{nummer}", body=body, name=f"Sitzung {nummer}", **felder
    )


def _person(body: OParlBody, nummer: int, **felder: Any) -> OParlPerson:
    return OParlPerson.objects.create(
        external_id=f"{body.external_id}/person/{nummer}", body=body, name=f"Person {nummer}", **felder
    )


def _gremium(body: OParlBody, nummer: int, **felder: Any) -> OParlOrganization:
    felder.setdefault("name", f"Gremium {nummer}")
    return OParlOrganization.objects.create(
        external_id=f"{body.external_id}/organization/{nummer}", body=body, **felder
    )


def _mitgliedschaft(person: OParlPerson, gremium: OParlOrganization, **felder: Any) -> OParlMembership:
    return OParlMembership.objects.create(
        external_id=f"{person.external_id}/membership/{gremium.pk}/{uuid.uuid4()}",
        person=person,
        organization=gremium,
        **felder,
    )


def _xml(client: Client, url: str) -> ET.Element:
    antwort = client.get(url)
    assert antwort.status_code == 200, (url, antwort.status_code)
    assert antwort["Content-Type"].startswith("application/xml")
    assert antwort["Cache-Control"] == "public, max-age=86400"
    return ET.fromstring(antwort.content)


def _locs(wurzel: ET.Element) -> list[str]:
    return [loc.text or "" for loc in wurzel.iterfind(".//s:loc", NS)]


def _lastmods(wurzel: ET.Element) -> dict[str, str]:
    """``loc`` → ``lastmod`` je Eintrag eines Sitemap-Index."""
    return {
        eintrag.findtext("s:loc", "", NS): eintrag.findtext("s:lastmod", "", NS)
        for eintrag in wurzel.iterfind("s:sitemap", NS)
    }


def _robots(html: str) -> str | None:
    treffer = re.search(r'<meta name="robots" content="([^"]*)"', html)
    return treffer.group(1) if treffer else None


def _canonical(html: str) -> str | None:
    treffer = re.search(r'<link rel="canonical" href="([^"]*)"', html)
    return treffer.group(1) if treffer else None


# =============================================================================
# Sitemaps
# =============================================================================


@pytest.fixture
def klein(monkeypatch: pytest.MonkeyPatch) -> int:
    """Drei Einträge je Datei: Die Aufteilung lässt sich mit wenigen Objekten prüfen."""
    monkeypatch.setattr(sitemaps, "EINTRAEGE_JE_DATEI", 3)
    return 3


@pytest.fixture
def stadt(klein: int) -> dict[str, Any]:
    """Kommune mit Slug, sieben Vorgängen (einer gelöscht) und vier Sitzungen; Eingang in gemischter Reihenfolge."""
    body = _kommune(1, "Stadt Köln", display_name="Köln", slug="koeln", last_sync=timezone.now())
    vorgaenge = []
    for nummer in range(8):
        vorgaenge.append(
            _vorgang(
                body,
                nummer,
                deleted=nummer == 7,
                oparl_modified=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=10 * nummer),
            )
        )
    # Eingang rückwärts: Vorgang 0 kam zuletzt, die Aufteilung folgt dem Eingang, nicht der Nummer
    eingang = datetime(2025, 1, 1, tzinfo=UTC)
    for rang, vorgang in enumerate(reversed(vorgaenge)):
        OParlPaper.objects.filter(pk=vorgang.pk).update(created_at=eingang + timedelta(hours=rang))
    # Termin in den nächsten Wochen: Sitzungen ohne Inhalt und Termin fehlen in der Sitemap (TestNurSeitenMitInhalt)
    sitzungen = [_sitzung(body, nummer, start=timezone.now() + timedelta(days=7)) for nummer in range(4)]
    return {"body": body, "vorgaenge": vorgaenge, "sitzungen": sitzungen}


class TestSitemapIndex:
    def test_listet_grund_sitemap_und_nummerierte_dateien(self, client: Client, stadt: dict[str, Any]) -> None:
        site = settings.SITE_URL
        index = _xml(client, "/sitemap-insight-index.xml")

        assert _locs(index) == [
            f"{site}/sitemap-insight-koeln.xml",
            f"{site}/sitemap-insight-koeln-vorgaenge-1.xml",
            f"{site}/sitemap-insight-koeln-vorgaenge-2.xml",
            f"{site}/sitemap-insight-koeln-vorgaenge-3.xml",
            f"{site}/sitemap-insight-koeln-sitzungen-1.xml",
            f"{site}/sitemap-insight-koeln-sitzungen-2.xml",
        ]

    def test_alle_pfade_mit_dem_praefix_fuer_django(self, client: Client, stadt: dict[str, Any]) -> None:
        _kommune(2, "Stadt Darmstadt")  # ohne Slug: Kennung ist die ID
        for loc in _locs(_xml(client, "/sitemap-insight-index.xml")):
            assert loc.startswith(f"{settings.SITE_URL}/sitemap-insight-"), loc
            assert loc.endswith(".xml"), loc

    def test_lastmod_je_datei_ist_die_juengste_aenderung_ihrer_eintraege(
        self, client: Client, stadt: dict[str, Any]
    ) -> None:
        lastmods = _lastmods(_xml(client, "/sitemap-insight-index.xml"))
        site = settings.SITE_URL

        # Eingang rückwärts: Datei 1 = Vorgänge 6, 5, 4 (Vorgang 7 ist gelöscht), Datei 3 = Vorgang 0
        assert lastmods[f"{site}/sitemap-insight-koeln-vorgaenge-1.xml"] == "2026-03-02T00:00:00+00:00"
        assert lastmods[f"{site}/sitemap-insight-koeln-vorgaenge-2.xml"] == "2026-01-31T00:00:00+00:00"
        assert lastmods[f"{site}/sitemap-insight-koeln-vorgaenge-3.xml"] == "2026-01-01T00:00:00+00:00"
        # Grund-Sitemap: jüngste Änderung der Vorgänge und Sitzungen, nicht der letzte Abgleich (Issue #939)
        assert lastmods[f"{site}/sitemap-insight-koeln.xml"] == "2026-03-02T00:00:00+00:00"

    def test_abfragen_haengen_nicht_von_der_zahl_der_kommunen_und_eintraege_ab(
        self, client: Client, klein: int
    ) -> None:
        """Ohne Cache aus der Vorberechnung: eine Abfrage für alle Kommunen, keine Aufteilung beim Abruf."""
        body = _kommune(1, "Stadt Köln", slug="koeln")
        _vorgang(body, 0)
        sitemaps.aufteilungen_erneuern()
        client.get("/sitemap-insight-index.xml")  # Aufwärmen (Sitzung, Einstellungen)
        cache.clear()
        with CaptureQueriesContext(connection) as wenige:
            client.get("/sitemap-insight-index.xml")
        for nummer in range(1, 20):
            _vorgang(body, nummer)
            _sitzung(body, nummer, start=timezone.now())
        for nummer in range(2, 6):
            _vorgang(_kommune(nummer, f"Stadt {nummer}", slug=f"stadt-{nummer}"), 0)
        sitemaps.aufteilungen_erneuern(aelter_als=timedelta(0))
        cache.clear()
        with CaptureQueriesContext(connection) as viele:
            index = client.get("/sitemap-insight-index.xml").content.decode()
        assert "/sitemap-insight-koeln-vorgaenge-7.xml" in index
        assert "/sitemap-insight-stadt-5-vorgaenge-1.xml" in index
        assert len(viele) == len(wenige)
        assert not any('FROM "oparl_papers"' in abfrage["sql"] for abfrage in viele.captured_queries)

    def test_aufteilung_aus_der_vorberechnung(self, client: Client, stadt: dict[str, Any]) -> None:
        """Die Aufteilung liest den ganzen Bestand einer Kommune: Der Index rechnet sie nicht bei jedem Abruf neu."""

        def aufteilungen(erfasst: CaptureQueriesContext) -> int:
            tabellen = ('FROM "oparl_papers"', 'FROM "oparl_meetings"')
            return sum(any(name in abfrage["sql"] for name in tabellen) for abfrage in erfasst.captured_queries)

        with CaptureQueriesContext(connection) as erster:
            vorher = client.get("/sitemap-insight-index.xml").content
        cache.clear()
        with CaptureQueriesContext(connection) as zweiter:
            nachher = client.get("/sitemap-insight-index.xml").content
        assert aufteilungen(erster) == len(sitemaps.ARTEN), "noch nicht vorberechnet: der Index rechnet selbst"
        assert aufteilungen(zweiter) == 0, "danach gespeichert, auch ohne Cache"
        assert nachher == vorher

        # Neue Vorgänge erscheinen mit dem nächsten Lauf des Zeitplans, sobald die Aufteilung veraltet ist
        for nummer in range(10, 13):
            _vorgang(stadt["body"], nummer)
        assert "koeln-vorgaenge-4.xml" not in client.get("/sitemap-insight-index.xml").content.decode()
        assert sitemaps.aufteilungen_erneuern() == 0, "noch frisch"
        assert sitemaps.aufteilungen_erneuern(aelter_als=timedelta(0)) == len(sitemaps.ARTEN)
        assert "koeln-vorgaenge-4.xml" in client.get("/sitemap-insight-index.xml").content.decode()

    def test_datei_liest_nur_die_vorberechnung(self, client: Client, stadt: dict[str, Any]) -> None:
        """Der Abruf einer Datei durchsucht den Bestand nicht (Issue #1934); er nennt dieselben Seiten wie vorher."""
        sitemaps.aufteilungen_erneuern()
        with CaptureQueriesContext(connection) as erfasst:
            seiten = [_locs(_xml(client, f"/sitemap-insight-koeln-vorgaenge-{seite}.xml")) for seite in (1, 2, 3)]
        bestand = [a["sql"] for a in erfasst.captured_queries if 'FROM "oparl_papers"' in a["sql"]]
        assert len(bestand) == 3 and all('"deleted_at" >=' in sql for sql in bestand), "nur die Rücknahmen seither"
        vorgaenge = OParlPaper.objects.filter(body=stadt["body"], deleted=False).order_by("created_at", "id")
        assert [loc.rstrip("/").rsplit("/", 1)[1] for seite in seiten for loc in seite] == [
            str(vorgang.pk) for vorgang in vorgaenge
        ]
        assert client.get("/sitemap-insight-koeln-vorgaenge-4.xml").status_code == 404

    @pytest.mark.parametrize(("art", "modell"), [("vorgaenge", OParlPaper), ("sitzungen", OParlMeeting)])
    def test_zurueckgenommenes_fehlt_sofort(
        self, client: Client, stadt: dict[str, Any], art: str, modell: type[OParlPaper] | type[OParlMeeting]
    ) -> None:
        """Eine Rücknahme wirkt nicht erst mit der nächsten Berechnung, auch die des Ingestors nicht."""
        sitemaps.aufteilungen_erneuern()
        pfad = f"/sitemap-insight-koeln-{art}-1.xml"
        vorher = _locs(_xml(client, pfad))
        kennung = vorher[0].rstrip("/").rsplit("/", 1)[1]
        # Der Ingestor setzt den Zeitpunkt vor dem Schreiben: Er kann knapp vor der Berechnung liegen
        modell.objects.filter(pk=kennung).update(deleted=True, deleted_at=timezone.now() - timedelta(minutes=5))
        assert _locs(_xml(client, pfad)) == vorher[1:]

    def test_datei_eines_anderen_standes_gilt_nicht(self, client: Client, stadt: dict[str, Any]) -> None:
        """Nach einem Rückfall schreibt ein älteres Image nur die Aufteilung: Ihre Dateien rechnet mandari neu."""
        sitemaps.aufteilungen_erneuern()
        pfad = "/sitemap-insight-koeln-vorgaenge-1.xml"
        vorher = _locs(_xml(client, pfad))
        SitemapDatei.objects.filter(art="vorgaenge").update(eintraege=sitemaps._packen([]))
        SitemapAufteilung.objects.update(berechnet_am=timezone.now())
        assert _locs(_xml(client, pfad)) == vorher
        assert sitemaps.aufteilungen_erneuern() == 1, "die Sitzungen holt der Zeitplan nach"

    def test_loeschen_der_kommune_nimmt_die_vorberechnung_mit(self, stadt: dict[str, Any]) -> None:
        andere = _kommune(2, "Stadt Bleibt", slug="bleibt")
        _vorgang(andere, 90)
        sitemaps.aufteilungen_erneuern()
        body_deletion.delete_body_data(str(stadt["body"].pk))
        assert set(SitemapDatei.objects.values_list("body_id", flat=True)) == {andere.pk}
        assert set(SitemapAufteilung.objects.values_list("body_id", flat=True)) == {andere.pk}

    def test_unveraenderte_datei_wird_nicht_neu_geschrieben(self, stadt: dict[str, Any]) -> None:
        sitemaps.aufteilungen_erneuern()
        with CaptureQueriesContext(connection) as erfasst:
            sitemaps.aufteilungen_erneuern(aelter_als=timedelta(0))
        schreibend = [a["sql"] for a in erfasst.captured_queries if a["sql"].startswith(("INSERT", "UPDATE"))]
        dateien = [sql for sql in schreibend if '"insight_sitemap_datei"' in sql]
        assert dateien and not any('"eintraege"' in sql for sql in dateien), "nur der Zeitpunkt, nicht die Einträge"

        # Fällt ein Vorgang weg, schrumpft die letzte Datei; überzählige Dateien entfallen
        OParlPaper.objects.filter(body=stadt["body"]).update(deleted=True)
        sitemaps.aufteilungen_erneuern(aelter_als=timedelta(0))
        assert not SitemapDatei.objects.filter(art="vorgaenge").exists()
        assert SitemapDatei.objects.filter(art="sitzungen").exists()

    def test_datei_ohne_vorberechnung_rechnet_einmal(self, client: Client, stadt: dict[str, Any]) -> None:
        """Nach dem Update steht die Aufteilung schon, die Einträge noch nicht."""
        sitemaps.aufteilungen_erneuern()
        SitemapDatei.objects.all().delete()
        assert len(_locs(_xml(client, "/sitemap-insight-koeln-vorgaenge-1.xml"))) == sitemaps.EINTRAEGE_JE_DATEI
        assert SitemapDatei.objects.filter(art="vorgaenge").count() == 3
        # Den Rest (Sitzungen) holt der Zeitplan nach, obwohl die Aufteilung noch frisch ist
        assert sitemaps.aufteilungen_erneuern() == 1
        assert SitemapDatei.objects.filter(art="sitzungen").count() == 2
        assert sitemaps.aufteilungen_erneuern() == 0

    def test_vorberechnung_gilt_nur_fuer_die_gleiche_dateigroesse(
        self, client: Client, stadt: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert "koeln-vorgaenge-3.xml" in client.get("/sitemap-insight-index.xml").content.decode()
        monkeypatch.setattr(sitemaps, "EINTRAEGE_JE_DATEI", 10)
        index = client.get("/sitemap-insight-index.xml").content.decode()
        assert "koeln-vorgaenge-1.xml" in index and "koeln-vorgaenge-2.xml" not in index

    def test_index_rechnet_nur_in_seiner_rechenzeit(
        self, client: Client, stadt: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Ist die Rechenzeit des Index verbraucht, fehlen nicht vorberechnete Dateien bis zum Lauf des Zeitplans."""
        monkeypatch.setattr(sitemaps, "INDEX_RECHENZEIT_SEKUNDEN", 0)
        assert _locs(_xml(client, "/sitemap-insight-index.xml")) == [f"{settings.SITE_URL}/sitemap-insight-koeln.xml"]
        assert sitemaps.aufteilungen_erneuern() == len(sitemaps.ARTEN)
        assert len(_locs(_xml(client, "/sitemap-insight-index.xml"))) == 6

    def test_liegen_gebliebene_aufteilung_rechnet_der_index_neu(self, client: Client, stadt: dict[str, Any]) -> None:
        """Läuft kein Worker, rechnet der Index eine Aufteilung neu, die älter als ``HOECHSTENS_ALT`` ist."""
        sitemaps.aufteilungen_erneuern()
        for nummer in range(10, 13):
            _vorgang(stadt["body"], nummer)
        SitemapAufteilung.objects.update(berechnet_am=timezone.now() - sitemaps.HOECHSTENS_ALT - timedelta(minutes=1))
        assert "koeln-vorgaenge-4.xml" in client.get("/sitemap-insight-index.xml").content.decode()
        assert SitemapAufteilung.objects.filter(berechnet_am__gte=timezone.now() - timedelta(minutes=1)).count() == 2

    def test_zeitplan(self, stadt: dict[str, Any]) -> None:
        from apps.events.schedule import Catchup, Every, autodiscover, registry

        autodiscover()
        eintrag = registry.get("insight_core.schedules.sitemap_aufteilen")
        assert eintrag is not None, "Zeitplan im Worker registriert"
        assert eintrag.trigger == Every(timedelta(minutes=30)) and eintrag.catchup == Catchup.NACHHOLEN
        assert eintrag.task.queue_name == "default", "der Worker der Compose-Vorlage bedient default"

        _kommune(2, "Gemeinde Ungelistet", slug="ungelistet", is_listed=False)
        assert eintrag.task.call() == len(sitemaps.ARTEN), "nur gelistete Kommunen"
        assert eintrag.task.call() == 0, "frisch berechnet"
        koeln = stadt["body"].pk
        assert set(SitemapAufteilung.objects.values_list("body_id", "art")) == {
            (koeln, "vorgaenge"),
            (koeln, "sitzungen"),
        }

    def test_zeitplan_fehlende_zuerst_dann_die_aeltesten(
        self, stadt: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        aelter = _kommune(2, "Stadt Älter", slug="aelter")
        _vorgang(aelter, 0)
        sitemaps.aufteilungen_erneuern()
        jetzt = timezone.now()
        for modell in (SitemapAufteilung, SitemapDatei):
            modell.objects.filter(body_id=stadt["body"].pk).update(berechnet_am=jetzt - timedelta(hours=25))
            modell.objects.filter(body_id=aelter.pk).update(berechnet_am=jetzt - timedelta(hours=26))
        _kommune(3, "Stadt Neu", slug="neu")

        reihenfolge: list[tuple[str, str]] = []
        berechnen = sitemaps.aufteilen

        def aufteilen(art: sitemaps.Art, body_id: Any) -> list[sitemaps.Datei]:
            reihenfolge.append((OParlBody.objects.get(pk=body_id).slug or "", art.kennung))
            return berechnen(art, body_id)

        monkeypatch.setattr(sitemaps, "aufteilen", aufteilen)
        assert sitemaps.aufteilungen_erneuern() == 6
        assert [slug for slug, _ in reihenfolge] == ["neu", "neu", "aelter", "aelter", "koeln", "koeln"]

    def test_zeitplan_endet_nach_seiner_rechenzeit(self, stadt: dict[str, Any]) -> None:
        assert sitemaps.aufteilungen_erneuern(rechenzeit=0) == 0
        assert not SitemapAufteilung.objects.exists()

    def test_aufteilung_haelt_das_loeschen_einer_kommune_nicht_auf(self, stadt: dict[str, Any]) -> None:
        """Kein Fremdschlüssel auf den RIS-Bestand: Die Kommune lässt sich löschen, der Zeitplan räumt danach auf."""
        andere = _kommune(2, "Stadt Ungelistet", slug="ungelistet")
        sitemaps.aufteilungen_erneuern()
        assert SitemapAufteilung.objects.count() == 4
        stadt["body"].delete()
        OParlBody.objects.filter(pk=andere.pk).update(is_listed=False)
        sitemaps.aufteilungen_erneuern()
        assert not SitemapAufteilung.objects.exists()
        assert not SitemapDatei.objects.exists()

    def test_kommune_ohne_vorgaenge_hat_nur_die_grund_sitemap(self, client: Client) -> None:
        _kommune(1, "Stadt Leerheim", slug="leerheim")
        assert _locs(_xml(client, "/sitemap-insight-index.xml")) == [
            f"{settings.SITE_URL}/sitemap-insight-leerheim.xml"
        ]


class TestHead:
    """Suchmaschinen und Prüfwerkzeuge fragen robots.txt und Sitemaps auch per HEAD an (vorher 405)."""

    @pytest.mark.parametrize(
        "pfad",
        [
            "/robots.txt",
            "/sitemap-insight-index.xml",
            "/sitemap-insight-koeln.xml",
            "/sitemap-insight-koeln-vorgaenge-1.xml",
            "/sitemap-insight-koeln-sitzungen-1.xml",
        ],
    )
    def test_head_wie_get_ohne_inhalt(self, client: Client, stadt: dict[str, Any], pfad: str) -> None:
        antwort = client.head(pfad)

        assert antwort.status_code == 200
        assert antwort.content == b""
        assert antwort["Content-Type"] == client.get(pfad)["Content-Type"]

    def test_andere_methoden_bleiben_abgelehnt(self, client: Client, stadt: dict[str, Any]) -> None:
        assert client.post("/sitemap-insight-index.xml").status_code == 405


class TestNummerierteDateien:
    def test_alle_vorgaenge_genau_einmal_in_der_reihenfolge_des_eingangs(
        self, client: Client, stadt: dict[str, Any]
    ) -> None:
        dateien = [_locs(_xml(client, f"/sitemap-insight-koeln-vorgaenge-{n}.xml")) for n in (1, 2, 3)]
        ids = [str(v.pk) for v in stadt["vorgaenge"]]
        site = settings.SITE_URL

        assert [len(d) for d in dateien] == [3, 3, 1]
        alle = [loc for datei in dateien for loc in datei]
        assert alle == [f"{site}/insight/vorgaenge/{ids[n]}/" for n in (6, 5, 4, 3, 2, 1, 0)]
        assert f"/insight/vorgaenge/{ids[7]}/" not in "".join(alle), "gelöschte Vorgänge fehlen"

    def test_sitzungen(self, client: Client, stadt: dict[str, Any]) -> None:
        eins = _xml(client, "/sitemap-insight-koeln-sitzungen-1.xml")
        zwei = _xml(client, "/sitemap-insight-koeln-sitzungen-2.xml")
        alle = _locs(eins) + _locs(zwei)
        assert sorted(alle) == sorted(f"{settings.SITE_URL}/insight/termine/{s.pk}/" for s in stadt["sitzungen"])
        assert eins.findtext("s:url/s:changefreq", "", NS) == "weekly"
        assert eins.findtext("s:url/s:priority", "", NS) == "0.6"

    def test_eintrag_mit_lastmod(self, client: Client, stadt: dict[str, Any]) -> None:
        datei = _xml(client, "/sitemap-insight-koeln-vorgaenge-3.xml")
        assert datei.findtext("s:url/s:lastmod", "", NS) == "2026-01-01T00:00:00+00:00"
        assert datei.findtext("s:url/s:priority", "", NS) == "0.6"

    def test_aeltere_eintraege_mit_niedriger_prioritaet(self, client: Client, stadt: dict[str, Any]) -> None:
        # Stadtseite 1.0 vor Listen 0.8 vor aktuellen Einträgen 0.6; was über ein Jahr zurückliegt, 0.3 (yearly).
        # 500 Tage: älter als ein Jahr, aber jünger als zwei, sonst fiele der Vorgang ohne Text ganz heraus (#1145)
        alt = stadt["vorgaenge"][0]
        OParlPaper.objects.filter(pk=alt.pk).update(date=timezone.now().date() - timedelta(days=500))
        angaben = {
            url.findtext("s:loc", "", NS): (url.findtext("s:changefreq", "", NS), url.findtext("s:priority", "", NS))
            for n in (1, 2, 3)
            for url in _xml(client, f"/sitemap-insight-koeln-vorgaenge-{n}.xml").findall("s:url", NS)
        }

        assert angaben.pop(f"{settings.SITE_URL}/insight/vorgaenge/{alt.pk}/") == ("yearly", "0.3")
        assert set(angaben.values()) == {("monthly", "0.6")}

    def test_aktuell_nach_datum_oder_termin(self) -> None:
        jetzt = datetime(2026, 11, 20, 12, tzinfo=UTC)
        assert sitemaps.ist_aktuell(date(2026, 1, 1), jetzt)
        assert not sitemaps.ist_aktuell(date(2025, 1, 1), jetzt)
        assert sitemaps.ist_aktuell(datetime(2027, 3, 1, 18, tzinfo=UTC), jetzt)
        assert not sitemaps.ist_aktuell(datetime(2021, 9, 27, 12), jetzt)  # ohne Zeitzone: UTC
        assert not sitemaps.ist_aktuell(None, jetzt)

    def test_hoechstens_zehntausend_je_datei(self) -> None:
        assert sitemaps.EINTRAEGE_JE_DATEI == 10_000

    @pytest.mark.parametrize(
        "pfad",
        [
            "/sitemap-insight-koeln-vorgaenge-4.xml",  # hinter der letzten Datei
            "/sitemap-insight-koeln-vorgaenge-0.xml",
            "/sitemap-insight-koeln-vorgaenge-01.xml",
            "/sitemap-insight-koeln-beschluesse-1.xml",
            "/sitemap-insight-bonn-vorgaenge-1.xml",
        ],
    )
    def test_keine_datei(self, client: Client, stadt: dict[str, Any], pfad: str) -> None:
        assert client.get(pfad).status_code == 404

    def test_id_leitet_auf_den_slug_um(self, client: Client, stadt: dict[str, Any]) -> None:
        antwort = client.get(f"/sitemap-insight-{stadt['body'].pk}-vorgaenge-2.xml")
        assert antwort.status_code == 301
        assert antwort["Location"] == "/sitemap-insight-koeln-vorgaenge-2.xml"

    def test_kommune_ohne_slug_ueber_die_id(self, client: Client, klein: int) -> None:
        body = _kommune(2, "Stadt Darmstadt")
        vorgang = _vorgang(body, 1)
        assert (
            f"/sitemap-insight-{body.pk}-vorgaenge-1.xml</loc>"
            in client.get("/sitemap-insight-index.xml").content.decode()
        )
        assert (
            f"/insight/vorgaenge/{vorgang.pk}/"
            in client.get(f"/sitemap-insight-{body.pk}-vorgaenge-1.xml").content.decode()
        )

    def test_nicht_gelistete_kommune(self, client: Client, klein: int) -> None:
        body = _kommune(3, "Pilotstadt", slug="pilot", is_listed=False)
        _vorgang(body, 1)
        assert "pilot" not in client.get("/sitemap-insight-index.xml").content.decode()
        assert client.get("/sitemap-insight-pilot-vorgaenge-1.xml").status_code == 404

    def test_slug_mit_endung_der_nummerierten_dateien_ist_reserviert(self) -> None:
        for slug in ("koeln-vorgaenge-2", "bonn-sitzungen-10"):
            with pytest.raises(ValidationError, match="reserviert"):
                validate_body_slug(slug)
        validate_body_slug("vorgaenge-koeln")
        validate_body_slug("koeln-sitzungen")


class TestGrundSitemap:
    def test_stadtseite_mit_hoher_prioritaet(self, client: Client, stadt: dict[str, Any]) -> None:
        grund = _xml(client, "/sitemap-insight-koeln.xml")
        erster = grund.find("s:url", NS)
        assert erster is not None
        assert erster.findtext("s:loc", "", NS) == f"{settings.SITE_URL}/insight/k/koeln/"
        assert erster.findtext("s:priority", "", NS) == "1.0"
        assert erster.findtext("s:changefreq", "", NS) == "daily"

    def test_ohne_slug_keine_stadtseite(self, client: Client) -> None:
        body = _kommune(2, "Stadt Darmstadt")
        assert "/insight/k/" not in client.get(f"/sitemap-insight-{body.pk}.xml").content.decode()

    def test_vorgaenge_und_sitzungen_nur_in_den_nummerierten_dateien(
        self, client: Client, stadt: dict[str, Any]
    ) -> None:
        grund = client.get("/sitemap-insight-koeln.xml").content.decode()
        assert "/insight/vorgaenge/" not in grund and "/insight/termine/" not in grund

    def test_listen_je_kommune(self, client: Client, stadt: dict[str, Any]) -> None:
        # Erste Seite der Listen mit eigener Adresse (Issue #939, Beschlüsse seit #1270), direkt nach der Stadtseite
        locs = _locs(_xml(client, "/sitemap-insight-koeln.xml"))
        listen = [
            f"{settings.SITE_URL}/insight/k/koeln/{liste}/"
            for liste in ("termine", "vorgaenge", "beschluesse", "gremien", "personen")
        ]
        assert locs[1:6] == listen

    def test_ohne_slug_keine_listen(self, client: Client) -> None:
        body = _kommune(2, "Stadt Darmstadt")
        assert "/vorgaenge/" not in client.get(f"/sitemap-insight-{body.pk}.xml").content.decode()

    def test_personen_nur_mit_laufender_mitgliedschaft(self, client: Client) -> None:
        body = _kommune(1, "Stadt Köln", slug="koeln")
        rat = _gremium(body, 1)
        aufgeloest = _gremium(body, 2, deleted=True)
        heute = timezone.localdate()
        laufend = _person(body, 1)
        _mitgliedschaft(laufend, rat, end_date=None)
        endet_heute = _person(body, 2)
        _mitgliedschaft(endet_heute, rat, end_date=heute)
        ausgeschieden = _person(body, 3)
        _mitgliedschaft(ausgeschieden, rat, end_date=heute - timedelta(days=1))
        ohne = _person(body, 4)
        nur_geloescht = _person(body, 5)
        _mitgliedschaft(nur_geloescht, rat, deleted=True)
        nur_aufgeloest = _person(body, 6)
        _mitgliedschaft(nur_aufgeloest, aufgeloest)

        grund = client.get("/sitemap-insight-koeln.xml").content.decode()

        assert f"/insight/personen/{laufend.pk}/" in grund
        assert f"/insight/personen/{endet_heute.pk}/" in grund
        for person in (ausgeschieden, ohne, nur_geloescht, nur_aufgeloest):
            assert f"/insight/personen/{person.pk}/" not in grund, person.name
        assert f"/insight/gremien/{rat.pk}/" in grund

    def test_personen_ohne_n_plus_1(self, client: Client) -> None:
        body = _kommune(1, "Stadt Köln", slug="koeln")
        rat = _gremium(body, 1)
        _mitgliedschaft(_person(body, 0), rat)
        client.get("/sitemap-insight-koeln.xml")
        with CaptureQueriesContext(connection) as wenige:
            client.get("/sitemap-insight-koeln.xml")
        for nummer in range(1, 15):
            _mitgliedschaft(_person(body, nummer), rat)
        with CaptureQueriesContext(connection) as viele:
            antwort = client.get("/sitemap-insight-koeln.xml")
        assert antwort.content.decode().count("/insight/personen/") == 15
        assert len(viele) == len(wenige)

    def test_mit_laufender_mitgliedschaft_eine_abfrage(self) -> None:
        body = _kommune(1, "Stadt Köln", slug="koeln")
        rat = _gremium(body, 1)
        for nummer in range(5):
            _mitgliedschaft(_person(body, nummer), rat, end_date=HEUTE if nummer % 2 else HEUTE - timedelta(days=1))
        with CaptureQueriesContext(connection) as erfasst:
            namen = sorted(
                indexierung.mit_laufender_mitgliedschaft(OParlPerson.objects.all(), HEUTE).values_list(
                    "name", flat=True
                )
            )
        assert namen == ["Person 1", "Person 3"]
        assert len(erfasst) == 1


# =============================================================================
# lastmod nur mit glaubhaftem Änderungszeitpunkt (Issue #939)
# =============================================================================

#: Ersatzwert der Quelle statt eines echten Änderungszeitpunkts (Bonn: ``modified`` fast aller Vorgänge)
ERSATZWERT = datetime.fromisoformat("1999-12-31T00:00:00+01:00")
#: Bezugszeitpunkt der Prüfungen mit fester Uhr
JETZT = datetime(2026, 10, 9, 12, 0, tzinfo=UTC)


def _lastmod_je_loc(wurzel: ET.Element, eintrag: str = "url") -> dict[str, str | None]:
    """``loc`` → ``lastmod`` je Eintrag einer Sitemap (``url``) oder eines Index (``sitemap``); ``None`` ohne Element."""
    return {
        element.findtext("s:loc", "", NS): element.findtext("s:lastmod", None, NS)
        for element in wurzel.iterfind(f"s:{eintrag}", NS)
    }


class TestAenderungszeitpunkt:
    """Der zentrale Ausdruck: Änderung laut Quelle, sonst Anlage laut Quelle, jeweils nur glaubhaft, sonst nichts."""

    @pytest.mark.parametrize(
        ("geaendert", "angelegt", "erwartet"),
        [
            pytest.param(
                datetime(2026, 3, 1, 8, 30, tzinfo=UTC),
                datetime(2020, 1, 1, tzinfo=UTC),
                datetime(2026, 3, 1, 8, 30, tzinfo=UTC),
                id="normaler-wert-unveraendert",
            ),
            pytest.param(
                ERSATZWERT, datetime(2015, 5, 6, tzinfo=UTC), datetime(2015, 5, 6, tzinfo=UTC), id="ersatzwert-angelegt"
            ),
            pytest.param(ERSATZWERT, ERSATZWERT, None, id="nur-ersatzwerte"),
            pytest.param(ERSATZWERT, None, None, id="ersatzwert-ohne-anlage"),
            pytest.param(None, None, None, id="ohne-werte-kein-rueckfall-auf-updated-at"),
            pytest.param(None, datetime(2018, 2, 3, tzinfo=UTC), datetime(2018, 2, 3, tzinfo=UTC), id="nur-anlage"),
            pytest.param(
                datetime(2026, 11, 1, tzinfo=UTC),
                datetime(2026, 1, 2, tzinfo=UTC),
                datetime(2026, 1, 2, tzinfo=UTC),
                id="zukunft-ignoriert",
            ),
            pytest.param(datetime(2026, 11, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC), None, id="nur-zukunft"),
            pytest.param(JETZT + timedelta(hours=23), None, JETZT + timedelta(hours=23), id="im-spielraum"),
            pytest.param(JETZT + timedelta(hours=25), None, None, id="hinter-dem-spielraum"),
            pytest.param(datetime(2000, 1, 1, tzinfo=UTC), None, datetime(2000, 1, 1, tzinfo=UTC), id="grenze"),
            pytest.param(datetime.fromisoformat("2000-01-01T00:00:00+01:00"), None, None, id="vor-der-grenze-in-utc"),
        ],
    )
    def test_glaubhafter_zeitpunkt(
        self, geaendert: datetime | None, angelegt: datetime | None, erwartet: datetime | None
    ) -> None:
        vorgang = _vorgang(_kommune(1, "Bundesstadt Bonn"), 1, oparl_modified=geaendert, oparl_created=angelegt)

        wert = (
            OParlPaper.objects.filter(pk=vorgang.pk)
            .values_list(sitemaps.aenderungszeitpunkt(jetzt=JETZT), flat=True)
            .get()
        )

        assert wert == erwartet

    def test_grenzen(self) -> None:
        assert datetime(2000, 1, 1, tzinfo=UTC) == sitemaps.FRUEHESTE_AENDERUNG
        assert timedelta(days=1) == sitemaps.ZUKUNFT_SPIELRAUM
        assert "updated_at" not in sitemaps.RIS_ZEITPUNKTE, "der Abgleich setzt updated_at bei jedem Lauf neu"


@pytest.fixture
def bonn(klein: int) -> dict[str, Any]:
    """
    Kommune mit Ersatzwerten wie Bonn: neun Vorgänge in drei Dateien (Eingang in Nummernfolge), zwei Sitzungen.

    Datei 1: nur Ersatzwerte, Ersatzwert mit Anlage, normaler Wert. Datei 2: Ersatzwerte oder gar keine Werte.
    Datei 3: Zukunft mit Anlage, Zukunft ohne Anlage, normaler Wert.
    """
    body = _kommune(1, "Bundesstadt Bonn", display_name="Bonn", slug="bonn", last_sync=timezone.now())
    zukunft = timezone.now() + timedelta(days=30)
    werte: list[tuple[datetime | None, datetime | None]] = [
        (ERSATZWERT, ERSATZWERT),
        (ERSATZWERT, datetime(2024, 5, 6, 7, 8, 9, tzinfo=UTC)),
        (datetime(2025, 2, 3, tzinfo=UTC), ERSATZWERT),
        (ERSATZWERT, None),
        (None, None),
        (ERSATZWERT, ERSATZWERT),
        (zukunft, datetime(2025, 7, 8, tzinfo=UTC)),
        (zukunft, None),
        (datetime(2025, 9, 1, tzinfo=UTC), datetime(2025, 8, 1, tzinfo=UTC)),
    ]
    eingang = datetime(2025, 1, 1, tzinfo=UTC)
    vorgaenge = []
    for nummer, (geaendert, angelegt) in enumerate(werte):
        vorgang = _vorgang(body, nummer, oparl_modified=geaendert, oparl_created=angelegt)
        OParlPaper.objects.filter(pk=vorgang.pk).update(created_at=eingang + timedelta(hours=nummer))
        vorgaenge.append(vorgang)
    sitzungen = [
        _sitzung(body, 1, start=zukunft, oparl_modified=ERSATZWERT, oparl_created=datetime(2023, 3, 4, tzinfo=UTC)),
        _sitzung(body, 2, start=zukunft, oparl_modified=ERSATZWERT, oparl_created=ERSATZWERT),
    ]
    return {"body": body, "vorgaenge": vorgaenge, "sitzungen": sitzungen}


class TestLastmodNurGlaubhaft:
    def test_vorgaenge(self, client: Client, bonn: dict[str, Any]) -> None:
        site = settings.SITE_URL
        lastmods: dict[str, str | None] = {}
        for seite in (1, 2, 3):
            lastmods |= _lastmod_je_loc(_xml(client, f"/sitemap-insight-bonn-vorgaenge-{seite}.xml"))

        erwartet = [
            None,
            "2024-05-06T07:08:09+00:00",  # Ersatzwert: Anlage laut Quelle
            "2025-02-03T00:00:00+00:00",  # normaler Wert unverändert
            None,
            None,  # ohne Werte der Quelle: kein Rückfall auf den letzten Abgleich
            None,
            "2025-07-08T00:00:00+00:00",  # Zukunft: Anlage laut Quelle
            None,
            "2025-09-01T00:00:00+00:00",
        ]
        assert lastmods == {
            f"{site}/insight/vorgaenge/{vorgang.pk}/": wert
            for vorgang, wert in zip(bonn["vorgaenge"], erwartet, strict=True)
        }

    def test_sitzungen(self, client: Client, bonn: dict[str, Any]) -> None:
        site = settings.SITE_URL
        mit_anlage, ohne = bonn["sitzungen"]
        assert _lastmod_je_loc(_xml(client, "/sitemap-insight-bonn-sitzungen-1.xml")) == {
            f"{site}/insight/termine/{mit_anlage.pk}/": "2023-03-04T00:00:00+00:00",
            f"{site}/insight/termine/{ohne.pk}/": None,
        }

    def test_index_je_datei(self, client: Client, bonn: dict[str, Any]) -> None:
        site = settings.SITE_URL
        lastmods = _lastmod_je_loc(_xml(client, "/sitemap-insight-index.xml"), "sitemap")

        assert lastmods[f"{site}/sitemap-insight-bonn-vorgaenge-1.xml"] == "2025-02-03T00:00:00+00:00"
        assert lastmods[f"{site}/sitemap-insight-bonn-vorgaenge-2.xml"] is None, "ohne glaubhaften Wert kein lastmod"
        assert lastmods[f"{site}/sitemap-insight-bonn-vorgaenge-3.xml"] == "2025-09-01T00:00:00+00:00", "ohne Zukunft"
        assert lastmods[f"{site}/sitemap-insight-bonn-sitzungen-1.xml"] == "2023-03-04T00:00:00+00:00"

    def test_grund_sitemap(self, client: Client, bonn: dict[str, Any]) -> None:
        body = bonn["body"]
        rat = _gremium(body, 1, oparl_modified=ERSATZWERT)
        ausschuss = _gremium(body, 2, oparl_modified=datetime(2025, 1, 2, tzinfo=UTC), oparl_created=ERSATZWERT)
        person = _person(body, 1, oparl_modified=ERSATZWERT, oparl_created=datetime(2021, 6, 7, tzinfo=UTC))
        _mitgliedschaft(person, rat)
        frage = PublicQuestion.objects.create(
            body=body,
            recipient=person,
            questioner_name="Frieda",
            questioner_email="frieda@example.org",
            subject="Radweg",
            question_text="Wann kommt der Radweg?",
            status="published",
            published_at=timezone.now(),
        )
        site = settings.SITE_URL

        lastmods = _lastmod_je_loc(_xml(client, "/sitemap-insight-bonn.xml"))

        assert lastmods[f"{site}/insight/gremien/{rat.pk}/"] is None
        assert lastmods[f"{site}/insight/gremien/{ausschuss.pk}/"] == "2025-01-02T00:00:00+00:00"
        assert lastmods[f"{site}/insight/personen/{person.pk}/"] == "2021-06-07T00:00:00+00:00"
        # Ratsfragen: updated_at ändert sich nur mit der Seite (Freischalten, Antwort)
        assert lastmods[f"{site}/insight/fragen/{frage.pk}/"] == frage.updated_at.astimezone(UTC).strftime(
            "%Y-%m-%dT%H:%M:%S+00:00"
        )

    def test_stadtseite_und_grund_sitemap_nicht_der_letzte_abgleich(self, client: Client, bonn: dict[str, Any]) -> None:
        """Jüngste glaubhafte Änderung der Vorgänge und Sitzungen: Der Abgleich läuft auch ohne neue Inhalte."""
        site = settings.SITE_URL
        abgleich = bonn["body"].last_sync.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S+00:00")
        # Vorgang 8 (2025-09-01) ist jünger als alle Sitzungen; die Zeitpunkte in der Zukunft zählen nicht
        erwartet = "2025-09-01T00:00:00+00:00"

        index = _lastmod_je_loc(_xml(client, "/sitemap-insight-index.xml"), "sitemap")
        grund = _lastmod_je_loc(_xml(client, "/sitemap-insight-bonn.xml"))

        assert index[f"{site}/sitemap-insight-bonn.xml"] == erwartet != abgleich
        assert grund[f"{site}/insight/k/bonn/"] == erwartet

    def test_stadtseite_folgt_der_juengsten_sitzung(self, client: Client, bonn: dict[str, Any]) -> None:
        OParlMeeting.objects.filter(pk=bonn["sitzungen"][0].pk).update(
            oparl_modified=datetime(2026, 4, 5, 6, 7, 8, tzinfo=UTC)
        )
        site = settings.SITE_URL

        grund = _lastmod_je_loc(_xml(client, "/sitemap-insight-bonn.xml"))
        index = _lastmod_je_loc(_xml(client, "/sitemap-insight-index.xml"), "sitemap")

        assert grund[f"{site}/insight/k/bonn/"] == "2026-04-05T06:07:08+00:00"
        assert index[f"{site}/sitemap-insight-bonn.xml"] == "2026-04-05T06:07:08+00:00"

    def test_ohne_glaubhaften_zeitpunkt_kein_lastmod_fuer_stadtseite_und_grund_sitemap(
        self, client: Client, klein: int
    ) -> None:
        body = _kommune(1, "Bundesstadt Bonn", slug="bonn", last_sync=timezone.now())
        _vorgang(body, 1, oparl_modified=ERSATZWERT, oparl_created=ERSATZWERT)
        _vorgang(body, 2)
        _sitzung(body, 1, start=timezone.now() + timedelta(days=7), oparl_modified=timezone.now() + timedelta(days=30))
        leer = _kommune(2, "Stadt Ohne Bestand", slug="ohne-bestand", last_sync=timezone.now())
        site = settings.SITE_URL

        index = _lastmod_je_loc(_xml(client, "/sitemap-insight-index.xml"), "sitemap")

        for kommune in (body, leer):
            assert index[f"{site}/sitemap-insight-{kommune.slug}.xml"] is None, kommune.name
            grund = _lastmod_je_loc(_xml(client, f"/sitemap-insight-{kommune.slug}.xml"))
            assert grund[f"{site}/insight/k/{kommune.slug}/"] is None, kommune.name

    def test_grund_sitemap_ohne_stadtseite_ohne_lastmod_im_index(self, client: Client, klein: int) -> None:
        """Ohne Slug gibt es keine Stadtseite: Die Grund-Sitemap ändert sich nicht mit Vorgängen und Sitzungen."""
        body = _kommune(1, "Stadt Darmstadt", last_sync=timezone.now())
        _vorgang(body, 1, oparl_modified=datetime(2026, 2, 3, tzinfo=UTC))
        site = settings.SITE_URL

        index = _lastmod_je_loc(_xml(client, "/sitemap-insight-index.xml"), "sitemap")

        assert index[f"{site}/sitemap-insight-{body.pk}.xml"] is None
        assert index[f"{site}/sitemap-insight-{body.pk}-vorgaenge-1.xml"] == "2026-02-03T00:00:00+00:00"

    def test_stadtseite_liest_die_vorberechnung(self, client: Client, bonn: dict[str, Any]) -> None:
        """Eine Abfrage auf die gespeicherte Aufteilung, kein Lauf über den Bestand der Vorgänge und Sitzungen."""
        sitemaps.aufteilungen_erneuern()
        with CaptureQueriesContext(connection) as erfasst:
            client.get("/sitemap-insight-bonn.xml")
        abfragen = [abfrage["sql"] for abfrage in erfasst.captured_queries]

        assert sum('"insight_sitemap_aufteilung"' in sql for sql in abfragen) == 1
        assert not any('"oparl_papers"' in sql or '"oparl_meetings"' in sql for sql in abfragen)

    def test_kein_ersatzwert_und_kein_leeres_element(self, client: Client, bonn: dict[str, Any]) -> None:
        for pfad in (
            "/sitemap-insight-index.xml",
            "/sitemap-insight-bonn.xml",
            *(f"/sitemap-insight-bonn-vorgaenge-{seite}.xml" for seite in (1, 2, 3)),
            "/sitemap-insight-bonn-sitzungen-1.xml",
        ):
            inhalt = client.get(pfad).content.decode()
            assert "<lastmod>1999-" not in inhalt, pfad
            assert "<lastmod></lastmod>" not in inhalt, pfad

    def test_eintraege_lesen_nur_kennung_und_zeitpunkt(self, client: Client, bonn: dict[str, Any]) -> None:
        """Speicher: Die Berechnung liest je Eintrag nur wenige Spalten, den Zeitpunkt prüft die Datenbank."""
        with CaptureQueriesContext(connection) as erfasst:
            client.get("/sitemap-insight-bonn-vorgaenge-1.xml")
        abfragen = [abfrage["sql"] for abfrage in erfasst.captured_queries if '"oparl_papers"' in abfrage["sql"]]

        assert len(abfragen) == 2, "die Berechnung und die Rücknahmen seither"
        assert abfragen[1].startswith('SELECT "oparl_papers"."id" AS "id" FROM')
        auswahl = abfragen[0].split(" FROM ")[0]
        assert "CASE WHEN" in auswahl
        assert "raw_json" not in auswahl and "text_content" not in auswahl


# =============================================================================
# Personen ohne laufende Mitgliedschaft
# =============================================================================


class TestPersonenseite:
    @pytest.fixture
    def rat(self) -> OParlOrganization:
        return _gremium(_kommune(1, "Stadt Köln", slug="koeln"), 1, name="Rat")

    def _seite(self, client: Client, person: OParlPerson) -> str:
        antwort = client.get(reverse("insight_core:insight:person_detail", args=[person.pk]))
        assert antwort.status_code == 200, "die Seite bleibt erreichbar"
        return antwort.content.decode()

    def test_mit_laufender_mitgliedschaft_im_index(self, client: Client, rat: OParlOrganization) -> None:
        person = _person(rat.body, 1)
        _mitgliedschaft(person, rat, role="Ratsmitglied")
        assert _robots(self._seite(client, person)) == "index, follow"

    def _status(self, client: Client, person: OParlPerson) -> int:
        return int(client.get(reverse("insight_core:insight:person_detail", args=[person.pk])).status_code)

    def test_ausgeschieden_keine_seite(self, client: Client, rat: OParlOrganization) -> None:
        # Ohne laufendes Amt gibt es die Seite nicht mehr (Issue #1560), bisher trug sie noindex
        person = _person(rat.body, 1)
        _mitgliedschaft(person, rat, end_date=timezone.localdate() - timedelta(days=1))
        assert self._status(client, person) in (404, 410)

    def test_ausgeschieden_auch_nach_mitternacht_ortszeit(
        self, client: Client, rat: OParlOrganization, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # 23:30 UTC = 01:30 Uhr in Berlin: Das UTC-Datum ist noch der Vortag. Die Mitgliedschaft endete
        # gestern (Ortszeit) und darf nicht mehr als laufend gelten – wie in der Sitemap.
        jetzt = datetime(2026, 10, 9, 23, 30, tzinfo=UTC)
        monkeypatch.setattr(timezone, "now", lambda: jetzt)
        assert timezone.localdate() == date(2026, 10, 10)
        person = _person(rat.body, 1)
        _mitgliedschaft(person, rat, end_date=date(2026, 10, 9))
        assert self._status(client, person) in (404, 410)

    def test_ohne_mitgliedschaft_keine_seite(self, client: Client, rat: OParlOrganization) -> None:
        assert self._status(client, _person(rat.body, 1)) in (404, 410)

    def test_keine_zusaetzliche_abfrage(
        self, client: Client, rat: OParlOrganization, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        person = _person(rat.body, 1)
        _mitgliedschaft(person, rat)
        self._seite(client, person)
        with CaptureQueriesContext(connection) as mit_robots:
            self._seite(client, person)
        # Gegenprobe ohne die robots-Entscheidung: Sie nutzt die schon geladenen Mitgliedschaften
        monkeypatch.setattr(indexierung, "robots_fuer_person", lambda seo, mitgliedschaften: seo)
        with CaptureQueriesContext(connection) as ohne_robots:
            self._seite(client, person)
        assert len(mit_robots) == len(ohne_robots)


# =============================================================================
# noindex: Suche, Listen, Teilansichten, Dateien
# =============================================================================


@pytest.fixture
def gewaehlt(client: Client) -> OParlBody:
    body = _kommune(1, "Stadt Köln", display_name="Köln", slug="koeln")
    _kommune(2, "Stadt Bonn", display_name="Bonn", slug="bonn")
    client.get(reverse("insight_core:insight:set_body", args=[body.id]))
    return body


@pytest.fixture
def _ohne_elasticsearch(monkeypatch: pytest.MonkeyPatch) -> None:
    def _nicht_erreichbar() -> Any:
        raise ConnectionError("kein Suchdienst im Test")

    monkeypatch.setattr("insight_core.services.search_service.get_search_service", _nicht_erreichbar)


@pytest.mark.usefixtures("_ohne_elasticsearch")
class TestSuche:
    def test_suchseite_immer_noindex(self, client: Client, gewaehlt: OParlBody) -> None:
        for parameter in ({}, {"q": "Radweg"}):
            antwort = client.get("/insight/suche/", parameter)
            assert antwort.status_code == 200
            assert _robots(antwort.content.decode()) == "noindex, follow", parameter
            assert antwort["X-Robots-Tag"] == "noindex"

    def test_htmx_ausschnitt_der_suche(self, client: Client, gewaehlt: OParlBody) -> None:
        antwort = client.get("/insight/suche/", {"q": "Radweg"}, headers={"HX-Request": "true"})
        assert antwort.status_code == 200 and antwort["X-Robots-Tag"] == "noindex"

    def test_ergebnis_teilansicht(self, client: Client, gewaehlt: OParlBody) -> None:
        antwort = client.get("/insight/suche/partials/results/", {"q": "Radweg"})
        assert antwort.status_code == 200 and antwort["X-Robots-Tag"] == "noindex"


class TestListen:
    LISTEN = (
        "/insight/vorgaenge/",
        "/insight/termine/",
        "/insight/gremien/",
        "/insight/personen/",
        "/insight/termine/jahresplan/",
        "/insight/termine/kalender/",
        "/insight/karte/",
        "/insight/nachbarschaft/",
    )
    #: Listen mit eigener Adresse je Kommune (Issue #939): Die ist kanonisch, auch für die Liste mit gewählter Kommune
    KANONISCH = {
        "/insight/vorgaenge/": "/insight/k/koeln/vorgaenge/",
        "/insight/termine/": "/insight/k/koeln/termine/",
        "/insight/gremien/": "/insight/k/koeln/gremien/",
        "/insight/personen/": "/insight/k/koeln/personen/",
    }

    @pytest.mark.parametrize("pfad", LISTEN)
    def test_ohne_parameter_bleibt_die_liste_wie_sie_ist(self, client: Client, gewaehlt: OParlBody, pfad: str) -> None:
        antwort = client.get(pfad)
        assert antwort.status_code == 200
        html = antwort.content.decode()
        assert _robots(html) == "index, follow"
        assert _canonical(html) == f"{settings.SITE_URL}{self.KANONISCH.get(pfad, pfad)}"
        assert "X-Robots-Tag" not in antwort

    @pytest.mark.parametrize("pfad", LISTEN)
    @pytest.mark.parametrize(
        "parameter", [{"page": "1"}, {"q": "Radweg"}, {"type": "Antrag"}, {"period": "past"}, {"sort": "name"}]
    )
    def test_mit_filter_seite_oder_sortierung_noindex(
        self, client: Client, gewaehlt: OParlBody, pfad: str, parameter: dict[str, str]
    ) -> None:
        antwort = client.get(pfad, parameter)
        assert antwort.status_code == 200
        html = antwort.content.decode()
        assert _robots(html) == "noindex, follow"
        # Kein Canonical neben noindex: Beides zusammen widerspricht sich (Search Console, 18.11.2026)
        assert _canonical(html) is None

    def test_weiterleitung_ohne_kommune_per_kopf(self, gewaehlt: OParlBody) -> None:
        """Ohne gewählte Kommune leiten Listen zur Auswahl weiter; mit Parametern trägt die Weiterleitung noindex."""
        antwort = Client().get("/insight/vorgaenge/", {"page": "2"})
        assert antwort.status_code == 302
        assert antwort["X-Robots-Tag"] == "noindex"
        assert "X-Robots-Tag" not in Client().get("/insight/vorgaenge/")

    def test_kampagnen_kennungen_zaehlen_nicht(self, client: Client, gewaehlt: OParlBody) -> None:
        antwort = client.get("/insight/vorgaenge/", {"utm_source": "newsletter", "fbclid": "x"})
        assert _robots(antwort.content.decode()) == "index, follow"

    def test_htmx_ausschnitt_per_kopf(self, client: Client, gewaehlt: OParlBody) -> None:
        _vorgang(gewaehlt, 1)
        antwort = client.get("/insight/vorgaenge/", {"page": "1"}, headers={"HX-Request": "true"})
        assert antwort.status_code == 200 and antwort["X-Robots-Tag"] == "noindex"

    def test_kommunenauswahl_und_merkliste_bleiben_noindex(self, client: Client, gewaehlt: OParlBody) -> None:
        assert _robots(client.get("/insight/kommunen/").content.decode()) == "noindex, follow"
        assert _robots(client.get("/insight/gespeichert/").content.decode()) == "noindex, follow"


class TestTeilansichtenUndDateien:
    def test_teilansichten_per_kopf(self, client: Client, gewaehlt: OParlBody) -> None:
        vorgang = _vorgang(gewaehlt, 1)
        for pfad in (
            f"/insight/vorgaenge/{vorgang.pk}/zusammenfassung/",
            "/insight/termine/partials/calendar-events/",
            "/insight/termine/kalender.ics",
            "/insight/karte/partials/markers/",
            "/insight/nachbarschaft/autocomplete/?q=H",
            "/insight/nachbarschaft/partials/results/",
            "/insight/kommunen/vorschlaege/?q=K",
            "/insight/kommunen/stoebern/",
            "/insight/merkliste/api/ids/",
        ):
            antwort = client.get(pfad)
            assert antwort.status_code == 200, pfad
            assert antwort["X-Robots-Tag"] == "noindex", pfad

    def test_detailseiten_ohne_kopf(self, client: Client, gewaehlt: OParlBody) -> None:
        vorgang = _vorgang(gewaehlt, 1)
        antwort = client.get(f"/insight/vorgaenge/{vorgang.pk}/")
        assert antwort.status_code == 200 and "X-Robots-Tag" not in antwort
        assert _robots(antwort.content.decode()) == "index, follow"

    @pytest.mark.parametrize("download", [False, True])
    def test_dateivorschau_und_download(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, download: bool) -> None:
        def antwort_der_quelle(self: Any, request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"%PDF-1.4 klein", headers={"content-type": "application/pdf"})

        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", antwort_der_quelle)
        monkeypatch.setattr(safe_fetch, "_resolve", lambda host: ["93.184.215.14"])
        monkeypatch.setattr(file_cache, "cache_root", lambda: tmp_path)
        source = OParlSource.objects.create(name="Fremd-RIS", url="https://ris.fremd.example/oparl/system")
        body = OParlBody.objects.create(
            external_id="https://ris.fremd.example/oparl/body/1", source=source, name="Beispielstadt"
        )
        datei = OParlFile.objects.create(
            external_id="https://ris.fremd.example/oparl/file/1",
            body=body,
            name="Vorlage",
            file_name="vorlage.pdf",
            mime_type="application/pdf",
            download_url="https://ris.fremd.example/files/vorlage.pdf",
        )

        antwort = Client().get(f"/insight/dokumente/{datei.id}/preview/" + ("?download=1" if download else ""))

        assert antwort.status_code == 200
        assert antwort["Content-Type"].startswith("application/pdf")
        assert antwort["X-Robots-Tag"] == "noindex"


# =============================================================================
# Beschlussseiten: robots und Canonical
# =============================================================================


@pytest.fixture
def beschluss() -> Any:
    from apps.session.models import SessionAgendaItem, SessionMeeting, SessionOrganization, SessionTenant

    tenant = SessionTenant.objects.create(
        name="Bezirk Nord",
        slug="nord",
        insight_publish=True,
        implementation_publish=True,
        oparl_public_since=timezone.now(),
    )
    source = OParlSource.objects.get(sync_config__session_tenant="nord")
    body = OParlBody.objects.create(external_id=f"{source.url}body/", source=source, name="Bezirk Nord", slug="nord")
    tenant.oparl_body = body
    tenant.save(update_fields=["oparl_body"])
    gremium = SessionOrganization.objects.create(tenant=tenant, name="Bauausschuss")
    sitzung = SessionMeeting.objects.create(
        tenant=tenant,
        name="Bauausschuss",
        organization=gremium,
        start=timezone.now() - timedelta(days=3),
        is_public=True,
    )
    return SessionAgendaItem.objects.create(
        meeting=sitzung,
        number="1",
        order=1,
        name="Radweg beschlossen",
        vote_result="approved",
        implementation_public=True,
    )


class TestBeschluesse:
    def test_liste_mit_robots_und_canonical(self, client: Client, beschluss: Any) -> None:
        client.get(reverse("insight_core:insight:set_body", args=[beschluss.meeting.tenant.oparl_body_id]))
        # Liste der Entscheidungen (Issue #1270): kanonisch ist die Adresse je Kommune
        html = client.get("/insight/beschluesse/").content.decode()
        assert _robots(html) == "index, follow"
        assert _canonical(html) == f"{settings.SITE_URL}/insight/k/nord/beschluesse/"
        gefiltert = client.get("/insight/beschluesse/", {"ergebnis": "abgelehnt"}).content.decode()
        assert _robots(gefiltert) == "noindex, follow"

        # Umsetzung als Reiter; Filter der Beschlusskontrolle führen dorthin
        assert client.get("/insight/beschluesse/", {"status": "open"})["Location"] == (
            "/insight/beschluesse/umsetzung/?status=open"
        )
        html = client.get("/insight/beschluesse/umsetzung/").content.decode()
        assert _robots(html) == "index, follow"
        assert _canonical(html) == f"{settings.SITE_URL}/insight/beschluesse/umsetzung/"
        gefiltert = client.get("/insight/beschluesse/umsetzung/", {"status": "open"}).content.decode()
        assert _robots(gefiltert) == "noindex, follow"
        assert _canonical(gefiltert) is None, "kein Canonical neben noindex"

    def test_detail_mit_robots_und_canonical(self, client: Client, beschluss: Any) -> None:
        antwort = client.get(f"/insight/beschluesse/{beschluss.pk}/")
        assert antwort.status_code == 200
        html = antwort.content.decode()
        assert _robots(html) == "index, follow"
        assert _canonical(html) == f"{settings.SITE_URL}/insight/beschluesse/{beschluss.pk}/"
        assert "Radweg beschlossen" in html


# =============================================================================
# Crawlbare Wege: Brotkrumen, nofollow, Stadtseiten auf /insight/
# =============================================================================


def _brotkrumen(html: str) -> str:
    treffer = re.search(r'<nav aria-label="Brotkrumen"[^>]*>(.*?)</nav>', html, re.S)
    assert treffer, "Brotkrumen in der Kopfzeile fehlen"
    return re.sub(r"\s+", " ", treffer.group(1))


def _link(html: str, text: str) -> str:
    """Öffnendes ``<a …>`` des Links mit diesem Text."""
    treffer = re.search(r"<a ([^>]*)>" + re.escape(text) + "</a>", html)
    assert treffer, text
    return treffer.group(1)


class TestBrotkrumen:
    def test_kommune_mit_slug_fuehrt_ohne_weiterleitung_auf_die_stadtseite(self, client: Client) -> None:
        body = _kommune(1, "Stadt Köln", display_name="Köln", slug="koeln")
        _kommune(2, "Stadt Bonn", slug="bonn")
        vorgang = _vorgang(body, 1)

        # Wie eine Suchmaschine: ohne Sitzung direkt auf den Vorgang
        krumen = _brotkrumen(client.get(f"/insight/vorgaenge/{vorgang.pk}/").content.decode())
        kommune = _link(krumen, "Köln")
        assert 'href="/insight/k/koeln/"' in kommune and "nofollow" not in kommune
        # Seit Issue #939 hat die Liste eine eigene Adresse je Kommune: ohne Umweg über die Wahl, ohne nofollow
        bereich = _link(krumen, "Vorgänge")
        assert 'href="/insight/k/koeln/vorgaenge/"' in bereich and "nofollow" not in bereich
        assert Client().get("/insight/k/koeln/vorgaenge/").status_code == 200

        stadtseite = Client().get("/insight/k/koeln/")
        assert stadtseite.status_code == 200, "kein Umweg: die Stadtseite antwortet direkt"

    @pytest.mark.parametrize("felder", [{}, {"slug": "pilot", "is_listed": False}])
    def test_ohne_stadtseite_bleibt_die_wahl_mit_nofollow(self, client: Client, felder: dict[str, Any]) -> None:
        body = _kommune(1, "Pilotstadt", **felder)
        _kommune(2, "Stadt Bonn", slug="bonn")
        sitzung = _sitzung(body, 1, start=timezone.now())

        html = client.get(f"/insight/termine/{sitzung.pk}/").content.decode()
        kommune = _link(_brotkrumen(html), "Pilotstadt")
        waehlen = reverse("insight_core:insight:set_body", args=[body.id])
        assert f'href="{waehlen}?weiter=/insight/"' in kommune and 'rel="nofollow"' in kommune
        assert "/insight/k/" not in _brotkrumen(html)

    def test_weg_zurueck_am_handy_ohne_umweg(self, client: Client) -> None:
        body = _kommune(1, "Stadt Köln", display_name="Köln", slug="koeln")
        _kommune(2, "Stadt Bonn", slug="bonn")
        vorgang = _vorgang(body, 1)
        html = client.get(f"/insight/vorgaenge/{vorgang.pk}/").content.decode()
        zurueck = re.search(r'<nav aria-label="Zurück"[^>]*>\s*<a ([^>]*)>', html)
        # Liste je Kommune (Issue #939) statt Umweg über die Wahl der Kommune
        assert zurueck and 'href="/insight/k/koeln/vorgaenge/"' in zurueck.group(1)
        assert "nofollow" not in zurueck.group(1)

    def test_weg_zurueck_am_handy_ohne_stadtseite_mit_nofollow(self, client: Client) -> None:
        body = _kommune(1, "Pilotstadt")
        _kommune(2, "Stadt Bonn", slug="bonn")
        vorgang = _vorgang(body, 1)
        html = client.get(f"/insight/vorgaenge/{vorgang.pk}/").content.decode()
        zurueck = re.search(r'<nav aria-label="Zurück"[^>]*>\s*<a ([^>]*)>', html)
        assert zurueck and "weiter=/insight/vorgaenge/" in zurueck.group(1) and 'rel="nofollow"' in zurueck.group(1)

    def test_eigene_kommune_ohne_nofollow(self, client: Client) -> None:
        body = _kommune(1, "Stadt Köln", display_name="Köln", slug="koeln")
        _kommune(2, "Stadt Bonn", slug="bonn")
        vorgang = _vorgang(body, 1)
        client.get(reverse("insight_core:insight:set_body", args=[body.id]))
        krumen = _brotkrumen(client.get(f"/insight/vorgaenge/{vorgang.pk}/").content.decode())
        assert 'href="/insight/"' in krumen and 'href="/insight/vorgaenge/"' in krumen
        assert "nofollow" not in krumen


class TestStadtseitenAufDerAuswahl:
    def _zeile(self, html: str) -> str:
        treffer = re.search(r"Direkt zu den Ratsinformationen:(.*?)</p>", html, re.S)
        assert treffer, "Textzeile mit den Stadtseiten fehlt"
        return treffer.group(1)

    def test_alphabetisch_nur_gelistete_mit_slug(self, client: Client) -> None:
        _kommune(1, "Stadt Münster", display_name="Münster", slug="muenster")
        _kommune(2, "Stadt Köln", display_name="Köln", slug="koeln")
        _kommune(3, "Bundesstadt Bonn", display_name="Bonn", slug="bonn")
        _kommune(4, "Stadt Krefeld", display_name="Krefeld", slug="krefeld")
        _kommune(5, "Stadt Darmstadt")  # ohne Slug
        _kommune(6, "Pilotstadt", slug="pilot", is_listed=False)
        abgeschaltet = _kommune(7, "Stadt Abgeschaltet", slug="abgeschaltet")
        publication.set_source_state(abgeschaltet.source, publication.PAUSED)

        antwort = client.get("/insight/")
        assert antwort.status_code == 200
        zeile = self._zeile(antwort.content.decode())

        namen = re.findall(r'<a href="(/insight/k/[a-z-]+/)"[^>]*>([^<]+)</a>', zeile)
        assert namen == [
            ("/insight/k/bonn/", "Bonn"),
            ("/insight/k/koeln/", "Köln"),
            ("/insight/k/krefeld/", "Krefeld"),
            ("/insight/k/muenster/", "Münster"),
        ]
        assert "nofollow" not in zeile
        for pfad, _name in namen:
            assert Client().get(pfad).status_code == 200, pfad

    def test_alle_kommunen_bis_zur_grenze(self, client: Client) -> None:
        """Die Liste ist alphabetisch: Eine zu kleine Grenze ließ Köln und Münster ohne internen Link (Issue #1145)."""
        for nummer in range(15):
            _kommune(nummer, f"Stadt {nummer:02d}", slug=f"stadt-{nummer:02d}")
        zeile = self._zeile(client.get("/insight/").content.decode())
        assert zeile.count("<a ") == 15
        assert "Stadt 14" in zeile
        assert [stadt.name for stadt in indexierung.stadtseiten(hoechstens=2)] == ["Stadt 00", "Stadt 01"]

    def test_ohne_kommunen_mit_slug_keine_zeile(self, client: Client) -> None:
        _kommune(1, "Stadt Darmstadt")
        _kommune(2, "Stadt Erbach")
        assert "Direkt zu den Ratsinformationen" not in client.get("/insight/").content.decode()


class TestNurSeitenMitInhalt:
    """Sitemap und Index nennen nur Seiten, für die sich der Abruf lohnt (Issue #1145)."""

    @pytest.fixture
    def body(self) -> OParlBody:
        return _kommune(1, "Stadt Köln", display_name="Köln", slug="koeln", last_sync=timezone.now())

    def _eintraege(self, art: str, body: OParlBody) -> set[Any]:
        return {kennung for kennung, *_ in sitemaps.eintraege(sitemaps.ARTEN[art], body.pk, 1)}

    def _datei(self, body: OParlBody, nummer: int, **felder: Any) -> OParlFile:
        return OParlFile.objects.create(
            external_id=f"{body.external_id}/file/{nummer}", body=body, name=f"Datei {nummer}", **felder
        )

    def test_vorgaenge(self, body: OParlBody) -> None:
        alt = timezone.now() - timedelta(days=3 * 365)
        neu_ohne_text = _vorgang(body, 1)
        alt_ohne_text = _vorgang(body, 2, date=alt)
        alt_mit_text = _vorgang(body, 3, date=alt)
        self._datei(body, 3, paper=alt_mit_text, text_extraction_status="completed")
        alt_mit_wartender_datei = _vorgang(body, 4, date=alt)
        self._datei(body, 4, paper=alt_mit_wartender_datei, text_extraction_status="pending")
        alt_mit_geloeschter_datei = _vorgang(body, 5, date=alt)
        self._datei(body, 5, paper=alt_mit_geloeschter_datei, text_extraction_status="completed", deleted=True)
        ohne_datum = _vorgang(body, 6, date=None)

        eintraege = self._eintraege("vorgaenge", body)

        assert eintraege == {neu_ohne_text.pk, alt_mit_text.pk}
        for raus in (alt_ohne_text, alt_mit_wartender_datei, alt_mit_geloeschter_datei, ohne_datum):
            assert raus.pk not in eintraege
        # Aus der Sitemap heißt nicht aus dem Index
        assert _robots(Client().get(f"/insight/vorgaenge/{alt_ohne_text.pk}/").content.decode()) == "index, follow"

    def test_ein_vorgang_mit_mehreren_dateien_steht_einmal_in_der_sitemap(self, body: OParlBody) -> None:
        vorgang = _vorgang(body, 1)
        self._datei(body, 1, paper=vorgang, text_extraction_status="completed")
        self._datei(body, 2, paper=vorgang, text_extraction_status="completed")

        assert [eintrag[:2] for eintrag in sitemaps.eintraege(sitemaps.ARTEN["vorgaenge"], body.pk, 1)] == [
            (vorgang.pk, None)
        ]
        assert [datei.eintraege for datei in sitemaps.aufteilen(sitemaps.ARTEN["vorgaenge"], body.pk)] == [1]

    def test_sitzungen(self, body: OParlBody) -> None:
        jetzt = timezone.now()
        vergangen_leer = _sitzung(body, 1, start=jetzt - timedelta(days=30))
        ohne_termin_leer = _sitzung(body, 2, start=None)
        fern_leer = _sitzung(body, 3, start=jetzt + timedelta(days=61))
        bald_leer = _sitzung(body, 4, start=jetzt + timedelta(days=30))
        mit_top = _sitzung(body, 5, start=jetzt - timedelta(days=30))
        OParlAgendaItem.objects.create(external_id=f"{mit_top.external_id}/top/1", meeting=mit_top, name="Punkt")
        nur_geloeschter_top = _sitzung(body, 6, start=jetzt - timedelta(days=30))
        OParlAgendaItem.objects.create(
            external_id=f"{nur_geloeschter_top.external_id}/top/1",
            meeting=nur_geloeschter_top,
            name="Weg",
            deleted=True,
        )
        niederschrift = self._datei(body, 7)
        mit_niederschrift = _sitzung(
            body, 7, start=jetzt - timedelta(days=30), raw_json={"resultsProtocol": niederschrift.external_id}
        )

        verweis_ohne_wert = _sitzung(body, 8, start=jetzt - timedelta(days=30), raw_json={"resultsProtocol": None})

        eintraege = self._eintraege("sitzungen", body)

        assert eintraege == {bald_leer.pk, mit_top.pk, mit_niederschrift.pk}
        for sitzung, erwartet in (
            (vergangen_leer, "noindex, follow"),
            (ohne_termin_leer, "noindex, follow"),
            (fern_leer, "noindex, follow"),
            (nur_geloeschter_top, "noindex, follow"),
            (verweis_ohne_wert, "noindex, follow"),
            (bald_leer, "index, follow"),
            (mit_top, "index, follow"),
            (mit_niederschrift, "index, follow"),
        ):
            html = Client().get(f"/insight/termine/{sitzung.pk}/").content.decode()
            assert _robots(html) == erwartet, sitzung.name


def test_sortierung_nach_din_5007() -> None:
    namen = ["Münster", "Mülheim an der Ruhr", "Köln", "Krefeld", "Aachen", "Österreich", "Offenbach"]
    sortiert = sorted(namen, key=indexierung._sortierschluessel)
    assert sortiert == ["Aachen", "Köln", "Krefeld", "Mülheim an der Ruhr", "Münster", "Offenbach", "Österreich"]


def test_stadtseite_url() -> None:
    assert indexierung.stadtseite_url(None) == ""
    body = _kommune(1, "Stadt Köln", slug="koeln")
    assert indexierung.stadtseite_url(body) == "/insight/k/koeln/"
    body.is_listed = False
    assert indexierung.stadtseite_url(body) == ""
    assert indexierung.stadtseite_url(cast(Any, _kommune(2, "Stadt Darmstadt"))) == ""
