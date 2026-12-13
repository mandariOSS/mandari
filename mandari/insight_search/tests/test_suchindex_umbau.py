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
from django.utils import timezone

from apps.events import TargetUnavailableError, pruning
from apps.events.dispatch import deliver_batch, ensure_subscription, head_seq
from apps.events.models import Event, ParkedEvent, Subscription, SubscriptionState
from apps.events.registry import Subscriber, get
from apps.events.tests.hilfen import nummeriert
from insight_core.models import OParlBody, OParlMeeting, OParlPaper
from insight_search import abonnement, subscribers, umbau
from insight_search.indices import INDEXES, STAND_OFFEN, belegung, index_configs, meta_setzen, synonyms
from insight_search.management.commands import suchindex_umbau as befehl
from insight_search.tests.fake_es import FakeElasticsearch, FakeError
from insight_search.tests.test_suchindex_abhaengigkeiten import _beratung, _punkt, _sitzung
from insight_search.tests.test_suchindex_abonnement import _datei, _ereignis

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
    stand = _meta(alt, "papers_v3")["stand"]
    assert umbau.journal_reicht(stand) and umbau.journal_reicht(0)
    # Die Aufbewahrung hat das erste Ereignis nach dem Stand gelöscht und das festgehalten; die Zeile davor blieb
    # stehen (etwa ein geparktes Ereignis) und belegt nichts
    Event.objects.filter(seq=stand + 1).delete()
    pruning.record(stand + 1, timezone.now())
    assert Event.objects.filter(seq__lte=stand).exists()

    assert not umbau.journal_reicht(stand) and not umbau.journal_reicht(0)
    with pytest.raises(umbau.JournalLueckeError):
        umbau.nachholen(alt)
    assert umbau.journal_reicht(stand + 1)


@pytest.mark.django_db
def test_nachholen_nur_der_dateien_fuehrt_ihren_stand_nach(
    spec: Subscriber, alt: FakeElasticsearch, kommune: Kommune
) -> None:
    # Nur ``files`` auf der Abbildung 3 (je Index umstellbar): Auch dann folgt ihr Stand der Absage der Sitzung
    body = kommune("Beispielstadt")
    sitzung = _sitzung(body)
    punkt = _punkt(sitzung, "5", result="beschlossen")
    vorgang = _vorgang(body, "Radweg")
    _beratung(body, vorgang, sitzung, agenda_item_external_id=punkt.external_id)
    anlage = _datei(body, vorgang)
    umbau.aufbauen(alt, indizes=["files"])
    assert alt.indizes["files_v3"].docs[str(anlage.pk)].source["stand"] == "beschlossen"
    OParlMeeting.objects.filter(pk=sitzung.pk).update(cancelled=True)
    _ereignis("ris.meeting.changed", sitzung, body, payload={"meeting": str(sitzung.pk), "changed": ["cancelled"]})

    umbau.nachholen(alt, indizes=["files"])

    assert alt.indizes["files_v3"].docs[str(anlage.pk)].source["stand"] == STAND_OFFEN


@pytest.mark.django_db
def test_aufbau_mit_abgelehnten_dokumenten_laesst_sich_nicht_umstellen(
    spec: Subscriber, alt: FakeElasticsearch, kommune: Kommune
) -> None:
    vorgang = _vorgang(kommune("Beispielstadt"), "Radweg")
    _gemeldet(vorgang)
    _zustellen(spec)
    alt.ablehnen[str(vorgang.pk)] = 400  # etwa ein Feldtyp, den die neue Abbildung nicht annimmt

    ergebnis = umbau.aufbauen(alt, indizes=["papers"])

    assert ergebnis["papers"]["rejected"] == 1 and not ergebnis["papers"]["vollstaendig"]
    assert _meta(alt, "papers_v3")["aufbau"] == "unvollstaendig"
    with pytest.raises(umbau.UmbauError, match="nicht fertig"):
        umbau.umstellen(alt, indizes=["papers"])
    with pytest.raises(CommandError, match="abgelehnt"):
        call_command("suchindex_umbau", "aufbauen", "--index", "papers", "--neu", stdout=StringIO())


@pytest.mark.django_db
def test_nachholen_mit_abgelehnten_dokumenten_haelt_den_stand(
    spec: Subscriber, alt: FakeElasticsearch, kommune: Kommune
) -> None:
    body = kommune("Beispielstadt")
    _gemeldet(_vorgang(body, "Radweg"))
    _zustellen(spec)
    umbau.aufbauen(alt)
    stand = _meta(alt, "papers_v3")["stand"]
    zweiter = _vorgang(body, "Spielplatz")
    _gemeldet(zweiter)
    _zustellen(spec)
    alt.ablehnen[str(zweiter.pk)] = 400

    with pytest.raises(umbau.UmbauError, match="abgelehnt"):
        umbau.nachholen(alt)

    # Der Stand bleibt: Nach der Korrektur stellt die Wiederholung dasselbe Ereignis noch einmal zu
    assert _meta(alt, "papers_v3")["stand"] == stand
    alt.ablehnen.clear()
    assert umbau.nachholen(alt)["von"] == stand
    assert _name(alt, "papers_v3", zweiter) == "Spielplatz"


@pytest.mark.django_db
def test_vergleichen_wertet_aeltere_treffer_als_abweichung(
    spec: Subscriber, alt: FakeElasticsearch, kommune: Kommune
) -> None:
    vorgang = _vorgang(kommune("Beispielstadt"), "Radweg")
    _gemeldet(vorgang)
    _zustellen(spec)
    umbau.aufbauen(alt, indizes=["papers"])
    vorgang.name = "Radweg (geändert)"
    vorgang.save()
    _gemeldet(vorgang)
    _zustellen(spec)

    (vergleich,) = umbau.vergleichen(alt, indizes=["papers"])

    assert (vergleich.alt_dokumente, vergleich.neu_dokumente, vergleich.fehlt, vergleich.abweichend) == (1, 1, 0, 0)
    assert vergleich.aelter == 1 and not vergleich.gleich
    with pytest.raises(SystemExit):
        call_command("suchindex_umbau", "vergleichen", "--index", "papers", "--streng", stdout=StringIO())
    umbau.nachholen(alt, indizes=["papers"])
    assert all(v.gleich for v in umbau.vergleichen(alt, indizes=["papers"]))


@pytest.mark.django_db
def test_klon_wird_auch_nach_fehler_beim_warten_entfernt(
    spec: Subscriber, alt: FakeElasticsearch, kommune: Kommune
) -> None:
    _gemeldet(_vorgang(kommune("Beispielstadt"), "Radweg"))
    _zustellen(spec)
    umbau.aufbauen(alt)

    def zeitueberschreitung(**_: Any) -> dict[str, Any]:
        raise FakeError(500, "Zeitüberschreitung")

    alt.cluster.health = zeitueberschreitung  # type: ignore[method-assign]

    with pytest.raises(FakeError):
        umbau.umstellen(alt)

    assert not [name for name in alt.indizes if name.endswith("_v2")]
    assert belegung(alt)["papers"].physisch == "papers" and not alt.indizes["papers"].schreibsperre
    del alt.cluster.health
    assert umbau.umstellen(alt).klone["papers"] == "papers_v2"


@pytest.mark.parametrize("wiederholung", ["umstellen", "nachholen"])
@pytest.mark.django_db
def test_nachlauf_nach_dem_wechsel_laesst_sich_abschliessen(
    spec: Subscriber, alt: FakeElasticsearch, kommune: Kommune, wiederholung: str
) -> None:
    body = kommune("Beispielstadt")
    _gemeldet(_vorgang(body, "Radweg"))
    _zustellen(spec)
    umbau.aufbauen(alt)
    dritter = _vorgang(body, "Lärmschutzwand Weseler Straße")
    umlegen = alt.indices.update_aliases

    def umlegen_dann_ablehnen(*, actions: list[dict[str, Any]]) -> dict[str, Any]:
        # Um den Wechsel herum kommt ein Ereignis an; danach lehnt Elasticsearch sein Dokument vorerst ab
        _gemeldet(dritter)
        ergebnis = umlegen(actions=actions)
        alt.ablehnen[str(dritter.pk)] = 400
        return ergebnis

    alt.indices.update_aliases = umlegen_dann_ablehnen  # type: ignore[method-assign]

    with pytest.raises(umbau.UmbauError, match="abgelehnt"):
        umbau.umstellen(alt)

    # Der Wechsel gilt, der Nachlauf steht aus, und der Status sagt es
    del alt.indices.update_aliases
    alt.ablehnen.clear()
    assert alt.alias_ziele("papers") == ["papers_v3"] and _name(alt, "papers_v3", dritter) is None
    assert isinstance(_meta(alt, "papers_v3")[umbau.NACHLAUF], int)
    assert next(z for z in umbau.stand(alt).indizes if z.index == "papers").nachlauf_ab is not None
    ausgabe = StringIO()
    call_command("suchindex_umbau", "status", stdout=ausgabe)
    assert "Nachlauf nach dem Wechsel steht ab" in ausgabe.getvalue()

    if wiederholung == "umstellen":
        wieder = umbau.umstellen(alt)
        assert not wieder.indizes and wieder.nachholen_nachher["bis"] == head_seq()
    else:
        assert umbau.nachholen(alt)["nachlauf"]["bis"] == head_seq()

    assert _name(alt, "papers_v3", dritter) == "Lärmschutzwand Weseler Straße"
    assert umbau.NACHLAUF not in _meta(alt, "papers_v3")
    with pytest.raises(umbau.UmbauError, match="schon auf der Abbildung"):
        umbau.umstellen(alt)


@pytest.mark.django_db
def test_zurueck_nur_auf_einen_ganzen_fertigen_bestand(
    spec: Subscriber, es: FakeElasticsearch, kommune: Kommune
) -> None:
    # Neuinstallation: Die Namen liegen schon hinter Aliassen auf der Abbildung 3
    for index in INDEXES:
        es.indices.create(
            index=f"{index}_v3", mappings=index_configs(synonyms(), 3)[index]["mappings"], aliases={index: {}}
        )
    body = kommune("Beispielstadt")
    _gemeldet(_vorgang(body, "Radweg"))
    _zustellen(spec)
    umbau.aufbauen(es, version=2, indizes=["papers"], kommunen=[body.pk])

    with pytest.raises(umbau.UmbauError, match="Teil der Kommunen"):
        umbau.zurueck(es, indizes=["papers"])
    meta_setzen(es, "papers_v2", kommunen=None, aufbau="unvollstaendig")
    with pytest.raises(umbau.UmbauError, match="nicht fertig"):
        umbau.zurueck(es, indizes=["papers"])

    assert es.alias_ziele("papers") == ["papers_v3"]


@pytest.mark.django_db
def test_umbauschritte_pruefen_und_aendern_unter_einer_sperre(
    spec: Subscriber, alt: FakeElasticsearch, kommune: Kommune, monkeypatch: pytest.MonkeyPatch
) -> None:
    _gemeldet(_vorgang(kommune("Beispielstadt"), "Radweg"))
    _zustellen(spec)
    umbau.aufbauen(alt)
    umbau.umstellen(alt)
    # Ein anderer Schritt hält die Sperre (etwa ``zurueck``, während ``loeschen --version 2`` prüft)
    monkeypatch.setattr(umbau, "_sperre_frei", lambda: False)

    for schritt in (
        lambda: umbau.loeschen(alt, version=2),
        lambda: umbau.zurueck(alt),
        lambda: umbau.aufbauen(alt, version=2, indizes=["papers"], ersetzen=True),
    ):
        with pytest.raises(umbau.UmbauError, match="anderer Umbauschritt"):
            schritt()

    assert alt.alias_ziele("papers") == ["papers_v3"] and "papers_v2" in alt.indizes


@pytest.mark.django_db
def test_umstellen_prueft_das_ziel_unter_der_sperre_erneut(
    spec: Subscriber, alt: FakeElasticsearch, kommune: Kommune, monkeypatch: pytest.MonkeyPatch
) -> None:
    _gemeldet(_vorgang(kommune("Beispielstadt"), "Radweg"))
    _zustellen(spec)
    umbau.aufbauen(alt, indizes=["papers"])
    nachholen = umbau._nachholen_in

    def mit_neuem_aufbau(es: Any, ziele: Any, **kwargs: Any) -> dict[str, Any]:
        # Nach der Prüfung, vor der Sperre: ein zweiter Betreiber baut das Ziel neu (aufbauen --neu), schon „fertig“
        ergebnis = nachholen(es, ziele, **kwargs)
        if "papers" in ziele:
            name, _ = umbau._neu_anlegen(es, "papers", 3, ersetzen=True)
            meta_setzen(es, name, aufbau="fertig", stand=1)
        return ergebnis

    monkeypatch.setattr(umbau, "_nachholen_in", mit_neuem_aufbau)

    with pytest.raises(umbau.UmbauError, match="neu aufgebaut oder ersetzt"):
        umbau.umstellen(alt, indizes=["papers"])

    assert belegung(alt, ("papers",))["papers"].physisch == "papers"


@pytest.mark.django_db
def test_zurueck_prueft_das_ziel_unter_der_sperre_erneut(
    spec: Subscriber, alt: FakeElasticsearch, kommune: Kommune, monkeypatch: pytest.MonkeyPatch
) -> None:
    _gemeldet(_vorgang(kommune("Beispielstadt"), "Radweg"))
    _zustellen(spec)
    umbau.aufbauen(alt, indizes=["papers"])
    umbau.umstellen(alt, indizes=["papers"])
    reicht = umbau.journal_reicht

    def mit_neuem_aufbau(von: int) -> bool:
        # Zwischen Prüfung und Sperre ersetzt ein Aufbau den Rückweg durch einen fertigen Teilaufbau ohne Kommunen
        name, _ = umbau._neu_anlegen(alt, "papers", 2, ersetzen=True)
        meta_setzen(alt, name, aufbau="fertig", stand=1)
        return reicht(von)

    monkeypatch.setattr(umbau, "journal_reicht", mit_neuem_aufbau)

    with pytest.raises(umbau.UmbauError, match="neu aufgebaut oder ersetzt"):
        umbau.zurueck(alt, indizes=["papers"])

    assert alt.alias_ziele("papers") == ["papers_v3"]


@pytest.mark.django_db
def test_abschluss_des_aufbaus_wartet_auf_die_sperre(
    spec: Subscriber, alt: FakeElasticsearch, kommune: Kommune, monkeypatch: pytest.MonkeyPatch
) -> None:
    _gemeldet(_vorgang(kommune("Beispielstadt"), "Radweg"))
    _zustellen(spec)
    # Anlegen bekommt die Sperre, beim Abschluss hält sie kurz ein anderer Schritt
    antworten = iter([True, False, False, True])
    monkeypatch.setattr(umbau, "_sperre_frei", lambda: next(antworten))
    monkeypatch.setattr("insight_search.umbau.time.sleep", lambda _sekunden: None)

    umbau.aufbauen(alt, indizes=["papers"])

    assert _meta(alt, "papers_v3")["aufbau"] == "fertig"


@pytest.mark.django_db
def test_aufbau_merkt_einen_waehrenddessen_geloeschten_index(
    spec: Subscriber, alt: FakeElasticsearch, kommune: Kommune, monkeypatch: pytest.MonkeyPatch
) -> None:
    _gemeldet(_vorgang(kommune("Beispielstadt"), "Radweg"))
    _zustellen(spec)
    vollbau = abonnement.vollbau

    def mit_loeschen(es: Any, index: str, *args: Any, **kwargs: Any) -> abonnement.Tally:
        # Ein zweiter Betreiber löscht den Index mitten im Aufbau; das nächste Schreiben legt ihn ohne Abbildung an
        es.indices.delete(index=kwargs["ziel"])
        return vollbau(es, index, *args, **kwargs)

    monkeypatch.setattr(abonnement, "vollbau", mit_loeschen)

    with pytest.raises(umbau.UmbauError, match="gelöscht oder ersetzt"):
        umbau.aufbauen(alt, indizes=["papers"])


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


@pytest.mark.django_db
def test_laufender_aufbau_wird_weder_ersetzt_noch_geloescht(
    spec: Subscriber, alt: FakeElasticsearch, kommune: Kommune
) -> None:
    _gemeldet(_vorgang(kommune("Beispielstadt"), "Radweg"))
    _zustellen(spec)
    umbau.aufbauen(alt, indizes=["papers"])
    # Ein zweiter Aufbau läuft noch (oder ist abgebrochen, das sieht man dem Index nicht an)
    meta_setzen(alt, "papers_v3", aufbau="laeuft")
    kennung = _meta(alt, "papers_v3")["aufbau_id"]

    with pytest.raises(umbau.UmbauError, match="gerade aufgebaut"):
        umbau.aufbauen(alt, indizes=["papers"], ersetzen=True)
    with pytest.raises(umbau.UmbauError, match="gerade aufgebaut"):
        umbau.loeschen(alt, version=3)
    with pytest.raises(CommandError, match="nur mit --neu"):
        call_command("suchindex_umbau", "aufbauen", "--index", "papers", "--abgebrochen")
    assert _meta(alt, "papers_v3")["aufbau_id"] == kennung

    # Weiß der Betreiber, dass der Lauf abgebrochen ist, ersetzt er den Index
    umbau.aufbauen(alt, indizes=["papers"], ersetzen=True, abgebrochen=True)
    assert _meta(alt, "papers_v3")["aufbau"] == "fertig" and _meta(alt, "papers_v3")["aufbau_id"] != kennung
    meta_setzen(alt, "papers_v3", aufbau="laeuft")
    assert umbau.loeschen(alt, version=3, indizes=["papers"], abgebrochen=True) == ["papers_v3"]


@pytest.mark.django_db
def test_zurueck_nimmt_den_hoeheren_bestaetigten_stand(
    spec: Subscriber, alt: FakeElasticsearch, kommune: Kommune
) -> None:
    body = kommune("Beispielstadt")
    _gemeldet(_vorgang(body, "Radweg"))
    _zustellen(spec)
    umbau.aufbauen(alt, indizes=["papers"])
    umbau.umstellen(alt, indizes=["papers"])
    abgeloest = _meta(alt, "papers_v2")["abgeloest_bei"]
    # Der alte Index war ein ganzer Aufbau mit Stand; ``nachholen --version 2`` führt ihn nach dem Wechsel weiter
    meta_setzen(alt, "papers_v2", stand=abgeloest)
    _gemeldet(_vorgang(body, "Spielplatz"))
    _gemeldet(_vorgang(body, "Haushalt"))
    _zustellen(spec, 2)
    umbau.nachholen(alt, version=2, indizes=["papers"])
    stand = _meta(alt, "papers_v2")["stand"]
    assert stand > abgeloest
    # Danach räumt die Aufbewahrung das Journal bis hinter den Wechsel auf, aber nicht bis zum Stand
    Event.objects.filter(seq=abgeloest + 1).delete()
    pruning.record(abgeloest + 1, timezone.now())
    assert not umbau.journal_reicht(abgeloest) and umbau.journal_reicht(stand)

    umbau.zurueck(alt, indizes=["papers"])

    assert alt.alias_ziele("papers") == ["papers_v2"]


@pytest.mark.django_db
def test_zurueck_prueft_das_journal_unter_der_sperre_erneut(
    spec: Subscriber, alt: FakeElasticsearch, kommune: Kommune, monkeypatch: pytest.MonkeyPatch
) -> None:
    _gemeldet(_vorgang(kommune("Beispielstadt"), "Radweg"))
    _zustellen(spec)
    umbau.aufbauen(alt, indizes=["papers"])
    umbau.umstellen(alt, indizes=["papers"])
    antworten = iter([True, False])
    # Die erste Prüfung (vor der Sperre) besteht; danach schiebt die Aufbewahrung die Grenze vor
    monkeypatch.setattr(umbau, "journal_reicht", lambda _von: next(antworten))

    with pytest.raises(umbau.JournalLueckeError):
        umbau.zurueck(alt, indizes=["papers"])

    assert alt.alias_ziele("papers") == ["papers_v3"]
