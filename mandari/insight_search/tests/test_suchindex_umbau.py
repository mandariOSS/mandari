# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Umbau der Suchindizes auf die Abbildung 3 (Issue #940): versionierte Indizes hinter Aliassen.

- ``aufbauen`` baut ``<index>_v3`` neben dem Live-Index; die Suche und das Abonnement merken nichts.
- ``nachholen`` stellt die Ereignisse seit dem Aufbau aus dem Journal nur in die neuen Indizes zu.
- ``umstellen`` sperrt den alten Index ohne Alias, klont ihn nach ``<index>_v2`` und legt den Namen in **einem**
  Aufruf von ``_aliases`` um (``remove_index`` und ``add``); was das Abonnement um den Wechsel schrieb, holt es nach.
- ``zurueck`` legt den Namen wieder auf ``<index>_v2`` und holt nach, was der seit dem Wechsel verpasst hat.

Die Ereignisse laufen über die echte Zustellung; Elasticsearch ist ein Ersatz im Speicher (``fake_es``).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.events import TargetUnavailableError
from apps.events.dispatch import deliver_batch, ensure_subscription, head_seq
from apps.events.models import Event, ParkedEvent, Subscription, SubscriptionState
from apps.events.registry import Subscriber, get
from apps.events.tests.hilfen import nummeriert
from insight_core.models import OParlBody, OParlPaper
from insight_search import abonnement, subscribers, umbau
from insight_search.indices import INDEXES, belegung, index_configs, synonyms
from insight_search.management.commands import suchindex_umbau as befehl
from insight_search.tests.fake_es import FakeElasticsearch, FakeError

Kommune = Callable[[str], OParlBody]


@pytest.fixture
def spec(settings: Any, leeres_register: dict[str, Subscriber]) -> Subscriber:
    """Abonnement ``suchindex`` aktiv: Es schreibt in die Live-Indizes (``papers`` …)."""
    settings.INGESTOR_EVENTS_ENABLED = True
    settings.SEARCH_INDEX_SUBSCRIPTION = "aktiv"
    assert subscribers.register()
    eintrag = get(abonnement.NAME)
    ensure_subscription(eintrag)
    Subscription.objects.filter(name=abonnement.NAME).update(state=SubscriptionState.AKTIV)
    return eintrag


@pytest.fixture
def alt(es: FakeElasticsearch) -> FakeElasticsearch:
    """Die Live-Indizes wie bisher: Indizes ohne Alias in der Abbildung 2."""
    for index in INDEXES:
        es.indices.create(index=index, mappings=index_configs(synonyms(), 2)[index]["mappings"])
    return es


def _vorgang(body: OParlBody, name: str) -> OParlPaper:
    return OParlPaper.objects.create(external_id=f"https://ris.example/paper/{uuid.uuid4()}", body=body, name=name)


def _gemeldet(vorgang: OParlPaper) -> Event:
    return nummeriert(
        type="ris.paper.changed",
        aggregate_type="Paper",
        aggregate_id=vorgang.pk,
        tenant_ref=f"source:{uuid.uuid4()}",
        body_id=vorgang.body_id,
        visibility="oeffentlich",
        payload={},
    )


def _zustellen(spec: Subscriber, anzahl: int = 1) -> None:
    assert deliver_batch(spec).delivered == anzahl


def _name(es: FakeElasticsearch, index: str, vorgang: OParlPaper) -> str | None:
    doc = es.doc(index, vorgang.pk)
    return None if doc is None else doc.source["name"]


def _meta(es: FakeElasticsearch, name: str) -> dict[str, Any]:
    return dict(es.indizes[name].mappings.get("_meta") or {})


# --- Aufbauen -------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_aufbau_neben_dem_live_index(spec: Subscriber, alt: FakeElasticsearch, kommune: Kommune) -> None:
    body = kommune("Beispielstadt")
    vorgang = _vorgang(body, "Radweg an der Ringstraße")
    _gemeldet(vorgang)
    _zustellen(spec)

    ergebnis = umbau.aufbauen(alt)

    assert ergebnis["papers"]["name"] == "papers_v3" and ergebnis["papers"]["vollstaendig"]
    neu = alt.doc("papers_v3", vorgang.pk)
    assert neu is not None and neu.source["stand"] == "offen" and neu.source["quelle"] == "ris"
    assert neu.version == head_seq()
    # Live unverändert: Name ohne Alias, Dokument ohne die Felder der Abbildung 3
    live = alt.doc("papers", vorgang.pk)
    assert live is not None and "stand" not in live.source
    assert alt.alias_ziele("papers") == [] and belegung(alt)["papers"].physisch == "papers"
    meta = _meta(alt, "papers_v3")
    assert meta["abbildung"] == 3 and meta["aufbau"] == "fertig" and meta["stand"] == head_seq()
    assert alt.indizes["papers_v3"].settings["refresh_interval"] is None
    # Der Analyzer zerlegt Komposita aus der eigenen Liste
    analyse = alt.indizes["papers_v3"].settings["analysis"]
    assert "komposita_zerlegung" in analyse["analyzer"]["german_index"]["filter"]
    assert "komposita_zerlegung" not in analyse["analyzer"]["german_custom"]["filter"]
    assert "komposita_zerlegung" not in analyse["analyzer"]["german_search"]["filter"]

    with pytest.raises(umbau.UmbauError, match="existiert schon"):
        umbau.aufbauen(alt, indizes=["papers"])
    assert umbau.aufbauen(alt, indizes=["papers"], ersetzen=True)["papers"]["vollstaendig"]


@pytest.mark.django_db
def test_nichtoeffentliches_dokument_wird_geloescht_statt_geschrieben() -> None:
    operation = abonnement._veroeffentlicht("papers_v3", "a", 7, {"id": "a", "oeffentlich": False}, "external_gte")

    assert operation.document is None and operation.version == 7
    assert abonnement._veroeffentlicht("papers_v3", "a", 7, {"id": "a", "oeffentlich": True}).document is not None


# --- Ganzer Ablauf --------------------------------------------------------------------------------


@pytest.mark.django_db
def test_ganzer_ablauf_ohne_verlust(spec: Subscriber, alt: FakeElasticsearch, kommune: Kommune, settings: Any) -> None:
    es = alt
    body = kommune("Beispielstadt")
    erster = _vorgang(body, "Radweg an der Ringstraße")
    _gemeldet(erster)
    _zustellen(spec)
    umbau.aufbauen(es)

    # Während des Aufbaus schreibt das Abonnement weiter nur in den alten Index
    zweiter = _vorgang(body, "Spielplatz Kanalstraße")
    _gemeldet(zweiter)
    _zustellen(spec)
    assert _name(es, "papers_v3", zweiter) is None

    (vergleich,) = umbau.vergleichen(es, indizes=["papers"])
    assert (vergleich.alt, vergleich.neu) == ("papers", "papers_v3")
    assert (vergleich.alt_dokumente, vergleich.neu_dokumente) == (2, 1)
    assert vergleich.fehlt == 1 and vergleich.beispiele_fehlt == [str(zweiter.pk)] and not vergleich.gleich

    nachgeholt = umbau.nachholen(es)
    assert nachgeholt["bis"] == head_seq() and _name(es, "papers_v3", zweiter) == "Spielplatz Kanalstraße"
    assert all(v.gleich for v in umbau.vergleichen(es)), umbau.vergleichen(es)

    # Ein Ereignis, das das Abonnement erst nach dem Wechsel zustellt
    dritter = _vorgang(body, "Lärmschutzwand Weseler Straße")
    _gemeldet(dritter)
    cursor = umbau.cursor()

    wechsel = umbau.umstellen(es)

    assert wechsel.cursor == cursor
    assert wechsel.klone == {index: f"{index}_v2" for index in INDEXES}
    assert es.alias_ziele("papers") == ["papers_v3"] and "papers" not in es.indizes
    # Ein Aufruf für alle Namen: alten Index entfernen und Alias anlegen
    (aktionen,) = es.alias_aufrufe
    assert {"remove_index": {"index": "papers"}} in aktionen
    assert {"add": {"index": "papers_v3", "alias": "papers"}} in aktionen
    assert len(aktionen) == 2 * len(INDEXES)
    # Rückweg: Klon ohne Sperre, mit dem Stand des Wechsels
    assert not es.indizes["papers_v2"].schreibsperre
    assert _meta(es, "papers_v2")["abgeloest_bei"] == cursor and _meta(es, "papers_v2")["abbildung"] == 2
    assert _name(es, "papers_v2", zweiter) == "Spielplatz Kanalstraße"
    assert _name(es, "papers_v3", dritter) == "Lärmschutzwand Weseler Straße"

    # Das Abonnement stellt nach dem Wechsel zu: über den Alias in die neue Abbildung
    _zustellen(spec)
    erster.name = "Radweg an der Ringstraße (geändert)"
    erster.save()
    _gemeldet(erster)
    _zustellen(spec)
    live = es.doc("papers", erster.pk)
    assert live is not None and live.source["name"].endswith("(geändert)") and "stand" in live.source
    assert _name(es, "papers_v2", erster) == "Radweg an der Ringstraße"

    # Zurück: Der alte Index holt nach, was er seit dem Wechsel verpasst hat
    zurueck = umbau.zurueck(es)

    assert es.alias_ziele("papers") == ["papers_v2"]
    assert zurueck.nachholen_nachher["von"] == cursor
    assert _name(es, "papers_v2", erster) == "Radweg an der Ringstraße (geändert)"
    assert _name(es, "papers_v2", dritter) == "Lärmschutzwand Weseler Straße"
    assert "stand" not in es.doc("papers", erster.pk).source  # type: ignore[union-attr]
    assert _meta(es, "papers_v3")["abgeloest_bei"] == zurueck.cursor

    # Noch einmal umstellen: nachgeholt wird ab dem Rückweg, nicht ab dem ersten Aufbau
    vierter = _vorgang(body, "Haushaltssatzung 2027")
    _gemeldet(vierter)
    _zustellen(spec)
    wieder = umbau.umstellen(es)

    assert wieder.nachholen_vorher["von"] == zurueck.cursor and not wieder.klone
    assert es.alias_ziele("papers") == ["papers_v3"]
    assert {"remove": {"index": "papers_v2", "alias": "papers"}} in es.alias_aufrufe[-1]
    assert _name(es, "papers_v3", vierter) == "Haushaltssatzung 2027"

    # Live nicht löschen, den Rest schon
    with pytest.raises(umbau.UmbauError, match="live"):
        umbau.loeschen(es, version=3)
    assert umbau.loeschen(es, version=2, indizes=["papers"]) == ["papers_v2"]


@pytest.mark.django_db
def test_schreibsperre_haelt_das_abonnement_an_statt_zu_parken(
    spec: Subscriber, alt: FakeElasticsearch, kommune: Kommune
) -> None:
    vorgang = _vorgang(kommune("Beispielstadt"), "Radweg")
    _gemeldet(vorgang)
    alt.indices.put_settings(index="papers", settings={"index": {"blocks": {"write": True}}})
    vorher = umbau.cursor()

    with pytest.raises(TargetUnavailableError):
        deliver_batch(spec)

    assert umbau.cursor() == vorher and not ParkedEvent.objects.exists()
    alt.indices.put_settings(index="papers", settings={"index": {"blocks": {"write": None}}})
    _zustellen(spec)
    assert _name(alt, "papers", vorgang) == "Radweg"


@pytest.mark.django_db
def test_gescheiterter_wechsel_laesst_alles_wie_vorher(
    spec: Subscriber, alt: FakeElasticsearch, kommune: Kommune
) -> None:
    _gemeldet(_vorgang(kommune("Beispielstadt"), "Radweg"))
    _zustellen(spec)
    umbau.aufbauen(alt)
    alt.fehler_aliase = FakeError(500, "Zeitüberschreitung")

    with pytest.raises(FakeError):
        umbau.umstellen(alt)

    assert belegung(alt)["papers"].physisch == "papers"
    assert not alt.indizes["papers"].schreibsperre and "papers_v2" not in alt.indizes
    # Die Wiederholung gelingt
    assert umbau.umstellen(alt).klone["papers"] == "papers_v2"


@pytest.mark.django_db
def test_umstellen_nur_mit_ganzem_aufbau_und_aktivem_abonnement(
    spec: Subscriber, alt: FakeElasticsearch, kommune: Kommune, settings: Any
) -> None:
    body = kommune("Beispielstadt")
    _gemeldet(_vorgang(body, "Radweg"))
    _zustellen(spec)

    with pytest.raises(umbau.UmbauError, match="fehlt"):
        umbau.umstellen(alt)
    umbau.aufbauen(alt, kommunen=[body.pk])
    with pytest.raises(umbau.UmbauError, match="Teil der Kommunen"):
        umbau.umstellen(alt)

    umbau.aufbauen(alt, ersetzen=True)
    settings.SEARCH_INDEX_SUBSCRIPTION = "schatten"
    with pytest.raises(umbau.UmbauError, match="ohne-abonnement"):
        umbau.umstellen(alt)
    assert umbau.umstellen(alt, ohne_abonnement=True).version == 3


@pytest.mark.django_db
def test_journal_luecke_verlangt_neuen_aufbau(spec: Subscriber, alt: FakeElasticsearch, kommune: Kommune) -> None:
    body = kommune("Beispielstadt")
    _gemeldet(_vorgang(body, "Radweg"))
    _zustellen(spec)
    umbau.aufbauen(alt)
    _gemeldet(_vorgang(body, "Spielplatz"))
    _gemeldet(_vorgang(body, "Haushalt"))
    # Die Aufbewahrung hat alles bis zum Stand des Aufbaus und eines danach gelöscht
    stand = _meta(alt, "papers_v3")["stand"]
    Event.objects.filter(seq__lte=stand + 1).delete()

    assert not umbau.journal_reicht(stand)
    with pytest.raises(umbau.JournalLueckeError):
        umbau.nachholen(alt)
    # Vorsichtig: Erst wenn ein Ereignis bis zum Stand im Journal steht, fehlt sicher keines danach
    assert not umbau.journal_reicht(stand + 1)
    assert umbau.journal_reicht(stand + 2) and umbau.journal_reicht(0)


@pytest.mark.django_db
def test_status_nennt_belegung_groessen_und_bedarf(spec: Subscriber, alt: FakeElasticsearch, kommune: Kommune) -> None:
    _gemeldet(_vorgang(kommune("Beispielstadt"), "Radweg"))
    _zustellen(spec)
    umbau.aufbauen(alt, indizes=["papers"])

    stand = umbau.stand(alt)

    assert stand.fehler is None and stand.cursor == head_seq()
    papers = next(zeile for zeile in stand.indizes if zeile.index == "papers")
    assert papers.live == "papers" and not papers.alias and papers.abbildung_live == 2 and papers.live_dokumente == 1
    (weiterer,) = papers.weitere
    assert weiterer["name"] == "papers_v3" and weiterer["meta"]["aufbau"] == "fertig"
    assert stand.bedarf_bytes == int(papers.live_bytes * umbau.ZUSCHLAG)
    assert stand.knoten[0]["platte_frei_bytes"] == 60 * 2**30


# --- Befehl ---------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_befehl_verlangt_ja_und_protokolliert_vor_dem_eingriff(
    spec: Subscriber,
    alt: FakeElasticsearch,
    kommune: Kommune,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _gemeldet(_vorgang(kommune("Beispielstadt"), "Radweg"))
    _zustellen(spec)
    protokoll: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        befehl, "record_command", lambda command, action, **details: protokoll.append((action, details))
    )
    ausgabe = StringIO()

    call_command("suchindex_umbau", "aufbauen", stdout=ausgabe)
    with pytest.raises(CommandError, match="--ja"):
        call_command("suchindex_umbau", "umstellen", stdout=ausgabe)
    call_command("suchindex_umbau", "vergleichen", "--streng", stdout=ausgabe)
    call_command("suchindex_umbau", "umstellen", "--ja", stdout=ausgabe)

    # Protokolliert werden die Eingriffe in die Live-Suche, vor dem Eingriff
    assert [aktion for aktion, _ in protokoll] == ["suchindex_umbau_umstellen"]
    assert alt.alias_ziele("papers") == ["papers_v3"]
    call_command("suchindex_umbau", "status", "--json", stdout=ausgabe)
    assert '"live": "papers_v3"' in ausgabe.getvalue()

    with pytest.raises(CommandError, match="live"):
        call_command("suchindex_umbau", "loeschen", "--version", "3", "--ja", stdout=ausgabe)


@pytest.mark.django_db
def test_vergleichen_streng_scheitert_bei_abweichung(
    spec: Subscriber, alt: FakeElasticsearch, kommune: Kommune
) -> None:
    body = kommune("Beispielstadt")
    _gemeldet(_vorgang(body, "Radweg"))
    _zustellen(spec)
    call_command("suchindex_umbau", "aufbauen", stdout=StringIO())
    _gemeldet(_vorgang(body, "Spielplatz"))
    _zustellen(spec)

    with pytest.raises(SystemExit):
        call_command("suchindex_umbau", "vergleichen", "--streng", stdout=StringIO())
