# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Umschalten des Suchindex auf das Abonnement ``suchindex`` (Issue #527).

Mit ``SEARCH_INDEX_SUBSCRIPTION=aktiv`` schreibt nur noch das Abonnement den Live-Index: Die Signale schreiben nichts
und bauen keine Dokumente, ``reindex_elasticsearch`` baut über das Abonnement mit der Folgenummer als Version, und der
Ingestor schreibt nicht (``ingestor/tests/test_suchindex_umschalten.py``). Steht das Abonnement in der Datenbank noch
auf ``schatten``, hält die Zustellung an, statt die Ereignisse in den Schattenindex zu verbrauchen.

Der Löschabgleich (``insight_core.services.file_reconcile``) meldet jede Änderung in der Transaktion der Änderung
(``ris.file.changed`` mit ``enriched``): Mit ``aktiv`` pflegen die Abonnements ``suchindex`` und ``vektorindex`` daraus
gesperrte, entsperrte und ersetzte Dateien, ohne dass die Signale helfen.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable
from io import BytesIO, StringIO
from typing import Any

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from apps.events import TargetUnavailableError
from apps.events.dispatch import deliver_batch, ensure_subscription
from apps.events.models import Event, ParkedEvent, Subscription, SubscriptionState
from apps.events.registry import Subscriber, get
from apps.events.tests.hilfen import nummeriert
from hub.ris import abruf, anreicherung
from hub.ris.text_extraction import report_text_extracted
from insight_core import signals
from insight_core.models import OParlBody, OParlFile, OParlMeeting, OParlOrganization, OParlPaper, OParlPerson
from insight_core.services import file_reconcile
from insight_search import abonnement, schatten, subscribers
from insight_search.indices import shadow_name
from insight_search.tests.fake_es import FakeElasticsearch
from insight_search.vektor import abonnement as vektor
from insight_search.vektor import einbettung, projektion, speicher

Kommune = Callable[[str], OParlBody]

#: Schreibwege des Suchindex (Kennzahl K2a, ``docs/DATENDREHSCHEIBE.md``), die ``SEARCH_INDEX_SUBSCRIPTION=aktiv``
#: abschaltet, mit dem Test, der es belegt. ``scripts/architektur_kennzahlen.py`` liest die Liste: Was in K2a steht und
#: hier fehlt, schreibt nach dem Umschalten weiter (Einzelheit ``bei_aktiv``, Ziel: nur das Abonnement).
ABGESCHALTET_BEI_AKTIV = {
    "mandari/insight_core/signals.py": (
        "insight_search/tests/test_suchindex_umschalten.py::test_signale_schreiben_mit_aktiv_nichts"
    ),
    "mandari/insight_search/management/commands/reindex_elasticsearch.py": (
        "insight_search/tests/test_suchindex_umschalten.py::test_neuaufbau_mit_aktiv_ueber_das_abonnement"
    ),
    "ingestor/src/indexing/elasticsearch.py": (
        "ingestor/tests/test_suchindex_umschalten.py::test_mit_aktiv_schreibt_der_ingestor_nicht"
    ),
}


def _vorgang(body: OParlBody, name: str = "Vorlage") -> OParlPaper:
    return OParlPaper.objects.create(external_id=f"https://ris.example/paper/{uuid.uuid4()}", body=body, name=name)


def _sitzung(body: OParlBody) -> OParlMeeting:
    return OParlMeeting.objects.create(
        external_id=f"https://ris.example/meeting/{uuid.uuid4()}", body=body, name="Rat", start=timezone.now()
    )


# --- Signale -------------------------------------------------------------------------------------


class _Client:
    """Elasticsearch-Client der Signale: merkt sich, was geschrieben würde."""

    def __init__(self) -> None:
        self.aufrufe: list[str] = []

    def index(self, *, index: str, id: str, document: dict[str, Any]) -> None:  # noqa: A002 – wie der Client
        self.aufrufe.append(f"index {index}/{id}")

    def delete(self, *, index: str, id: str, ignore: Any = None) -> None:  # noqa: A002 – wie der Client
        self.aufrufe.append(f"delete {index}/{id}")


def _bestand_aendern(body: OParlBody) -> None:
    """Was die Signale bisher in den Index trugen: Anlegen, Ändern, Sperren und Löschen."""
    vorgang = _vorgang(body)
    _sitzung(body)
    OParlOrganization.objects.create(external_id=f"https://ris.example/org/{uuid.uuid4()}", body=body, name="Rat")
    person = OParlPerson.objects.create(external_id=f"https://ris.example/person/{uuid.uuid4()}", body=body, name="X")
    datei = OParlFile.objects.create(
        external_id=f"https://ris.example/file/{uuid.uuid4()}",
        body=body,
        paper=vorgang,
        name="Anlage",
        text_content="Spielplatz an der Ringstraße",
        text_extraction_status="completed",
    )
    vorgang.name = "Vorlage, geändert"
    vorgang.save()
    signals.remove_file_from_index(datei)  # Löschabgleich (insight_core.services.file_reconcile)
    datei.delete()
    person.delete()


def _mitschreiben(
    name: str, bauen: Callable[[Any], dict[str, Any]], gebaut: list[str]
) -> Callable[[Any], dict[str, Any]]:
    """Dokumentbauer der Signale, der sich merkt, dass er gerufen wurde."""

    def bauen_und_merken(objekt: Any) -> dict[str, Any]:
        gebaut.append(name)
        return bauen(objekt)

    return bauen_und_merken


@pytest.mark.django_db
@pytest.mark.parametrize(("modus", "schreibt"), [("aktiv", False), ("schatten", True), ("aus", True)])
def test_signale_schreiben_mit_aktiv_nichts(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    kommune: Kommune,
    django_capture_on_commit_callbacks: Any,
    modus: str,
    schreibt: bool,
) -> None:
    settings.ELASTICSEARCH_AUTO_INDEX = True
    settings.SEARCH_INDEX_SUBSCRIPTION = modus
    client = _Client()
    monkeypatch.setattr(signals, "_get_elasticsearch_client", lambda: client)
    gebaut: list[str] = []
    for name in ("_paper_to_doc", "_meeting_to_doc", "_organization_to_doc", "_person_to_doc", "_file_to_doc"):
        monkeypatch.setattr(signals, name, _mitschreiben(name, getattr(signals, name), gebaut))

    with django_capture_on_commit_callbacks(execute=True):
        _bestand_aendern(kommune("Beispielstadt"))

    assert bool(client.aufrufe) is schreibt
    # Mit aktiv bauen die Signale auch keine Dokumente mehr (Abfragen ohne Nutzen)
    assert bool(gebaut) is schreibt
    assert signals.is_auto_indexing_enabled() is schreibt


# --- reindex_elasticsearch -----------------------------------------------------------------------


def _reindex(*argumente: str) -> str:
    ausgabe = StringIO()
    call_command("reindex_elasticsearch", *argumente, stdout=ausgabe)
    return ausgabe.getvalue()


@pytest.mark.django_db
def test_neuaufbau_mit_aktiv_ueber_das_abonnement(
    settings: Any, monkeypatch: pytest.MonkeyPatch, es: FakeElasticsearch, kommune: Kommune
) -> None:
    import elasticsearch

    def _eigener_client(*_: Any, **__: Any) -> None:
        raise AssertionError("reindex_elasticsearch schreibt mit aktiv nicht selbst")

    monkeypatch.setattr(elasticsearch, "Elasticsearch", _eigener_client)
    settings.SEARCH_INDEX_SUBSCRIPTION = "aktiv"
    body, andere = kommune("Gewählt"), kommune("Andere")
    vorgang, neuer, fremd = _vorgang(body), _vorgang(body), _vorgang(andere)
    letzte = nummeriert()
    assert letzte.seq is not None
    # Ein Ereignis nach dem Lesen des Neuaufbaus hat eine höhere Folgenummer und gewinnt
    es.ablegen("papers", {"id": str(neuer.pk), "name": "neuerer Stand"}, version=letzte.seq + 5)

    ausgabe = _reindex("--index", "papers", "--body", str(body.pk))

    assert f"Version (Folgenummer) {letzte.seq}" in ausgabe
    assert "papers: indexed 1, stale 1" in ausgabe
    docs = es.indizes["papers"].docs
    assert set(docs) == {str(vorgang.pk), str(neuer.pk)}  # nur die gewählte Kommune
    assert docs[str(vorgang.pk)].version == letzte.seq
    assert docs[str(neuer.pk)].source["name"] == "neuerer Stand"
    assert str(fremd.pk) not in docs
    assert shadow_name("papers") not in es.indizes

    with pytest.raises(CommandError, match="--clear"):
        _reindex("--clear")
    with pytest.raises(CommandError, match="Body not found"):
        _reindex("--body", "keine-kennung")


# --- Zustellung: Schalter aktiv, Zustand schatten -----------------------------------------------


def _abonnement_im_schatten(settings: Any) -> Subscriber:
    """Registriert wie im Schattenbetrieb; die Zeile in der Datenbank steht auf ``schatten``."""
    settings.SEARCH_INDEX_SUBSCRIPTION = "schatten"
    assert subscribers.register()
    spec = get(abonnement.NAME)
    ensure_subscription(spec)
    return spec


@pytest.mark.django_db
def test_aktiv_im_zustand_schatten_haelt_an_und_holt_dann_nach(
    settings: Any, leeres_register: dict[str, Subscriber], es: FakeElasticsearch, kommune: Kommune
) -> None:
    spec = _abonnement_im_schatten(settings)
    zeile = Subscription.objects.get(name=abonnement.NAME)
    assert zeile.state == SubscriptionState.SCHATTEN
    body = kommune("Beispielstadt")
    sitzung = _sitzung(body)
    ereignis = nummeriert(
        type="ris.meeting.changed",
        aggregate_type="Meeting",
        aggregate_id=sitzung.pk,
        tenant_ref=f"source:{uuid.uuid4()}",
        body_id=body.pk,
        visibility="oeffentlich",
        payload={},
    )
    settings.SEARCH_INDEX_SUBSCRIPTION = "aktiv"

    # Die alten Wege schweigen: Ein Schreiben in den Schatten verbrauchte das Ereignis für den Live-Index
    with pytest.raises(TargetUnavailableError):
        deliver_batch(spec)
    assert not es.indizes
    assert Subscription.objects.get(name=abonnement.NAME).cursor_seq == zeile.cursor_seq
    assert not ParkedEvent.objects.exists()

    # Steht das Abonnement auf aktiv (Admin: Pausieren, Fortsetzen (aktiv)), geht derselbe Batch in den Live-Index
    Subscription.objects.filter(name=abonnement.NAME).update(state=SubscriptionState.AKTIV)
    assert deliver_batch(spec).delivered == 1
    gespeichert = es.doc("meetings", sitzung.pk)
    assert gespeichert is not None and gespeichert.version == ereignis.seq
    assert shadow_name("meetings") not in es.indizes


@pytest.mark.django_db
def test_status_warnt_wenn_die_zustellung_anhaelt(settings: Any, es: FakeElasticsearch) -> None:
    Subscription.objects.create(name=abonnement.NAME, cursor_seq=0, state=SubscriptionState.SCHATTEN)
    settings.SEARCH_INDEX_SUBSCRIPTION = "aktiv"

    ausgabe = StringIO()
    call_command("suchindex_schatten", "status", stdout=ausgabe)

    assert "Die Zustellung hält an" in ausgabe.getvalue()

    Subscription.objects.filter(name=abonnement.NAME).update(state=SubscriptionState.AKTIV)
    ausgabe = StringIO()
    call_command("suchindex_schatten", "status", stdout=ausgabe)
    assert "hält an" not in ausgabe.getvalue()


# --- Löschabgleich (Issue #527) -----------------------------------------------------------------


def _nummerieren() -> list[Event]:
    """Gibt den Ereignissen ohne Folgenummer die nächsten, in ihrer Reihenfolge, wie es der Sequenzierer täte."""
    hoechste = Event.objects.aggregate(hoechste=Max("seq"))["hoechste"] or 0
    neu: list[Event] = []
    for ereignis in Event.objects.filter(seq__isnull=True).order_by("id"):
        hoechste += 1
        Event.objects.filter(pk=ereignis.pk).update(seq=hoechste)
        ereignis.seq = hoechste
        neu.append(ereignis)
    return neu


def _zustellen(spec: Subscriber) -> list[Event]:
    ereignisse = _nummerieren()
    assert ereignisse, "Der Schritt hat kein Ereignis gemeldet"
    assert deliver_batch(spec).delivered == len(ereignisse)
    return ereignisse


def _aktives_abonnement(settings: Any) -> Subscriber:
    settings.INGESTOR_EVENTS_ENABLED = True
    settings.SEARCH_INDEX_SUBSCRIPTION = "aktiv"
    assert subscribers.register()
    spec = get(abonnement.NAME)
    ensure_subscription(spec)
    Subscription.objects.filter(name=abonnement.NAME).update(state=SubscriptionState.AKTIV)
    return spec


def _datei(body: OParlBody, vorgang: OParlPaper, text: str | None, **felder: Any) -> OParlFile:
    werte: dict[str, Any] = {
        "external_id": f"https://ris.example/file/{uuid.uuid4()}",
        "body": body,
        "paper": vorgang,
        "name": "Anlage",
        "file_name": "anlage.pdf",
        "download_url": f"https://ris.example/download/{uuid.uuid4()}.pdf",
        "text_content": text,
        "text_extraction_status": "completed" if text else "pending",
    }
    werte.update(felder)
    return OParlFile.objects.create(**werte)


def _vorschau(es: FakeElasticsearch, vorgang: OParlPaper, index: str = "papers") -> str:
    papier = es.doc(index, vorgang.pk)
    assert papier is not None
    return str(papier.source["file_contents_preview"])


@pytest.mark.django_db
def test_loeschabgleich_mit_aktiv_sperrt_entsperrt_und_ersetzt_im_index(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    leeres_register: dict[str, Subscriber],
    es: FakeElasticsearch,
    kommune: Kommune,
) -> None:
    spec = _aktives_abonnement(settings)
    # Mit aktiv schweigen die Signale: Was im Index geschieht, kommt nur über das Abonnement
    monkeypatch.setattr(signals, "_get_elasticsearch_client", lambda: pytest.fail("Signale schreiben mit aktiv"))
    body = kommune("Beispielstadt")
    vorgang = _vorgang(body, "Spielplatz")
    datei = _datei(body, vorgang, "Spielplatz an der Ringstraße", sha256_hash="0" * 64)
    lageplan = _datei(body, vorgang, "Lageplan Hafenweg")
    jetzt = timezone.now()
    anreicherung.files([datei.pk, lageplan.pk])
    _zustellen(spec)
    assert es.doc("files", datei.pk) is not None
    assert "Ringstraße" in _vorschau(es, vorgang)

    # Gesperrt (404/410): Die Datei fällt aus dem Index, ihr Text aus der Vorschau des Vorgangs
    assert file_reconcile.mark_missing(datei, jetzt)
    gesperrt = _zustellen(spec)
    assert {(e.type, e.aggregate_id) for e in gesperrt} == {("ris.file.changed", datei.pk)}
    assert es.doc("files", datei.pk) is None
    assert "Ringstraße" not in _vorschau(es, vorgang)
    assert es.doc("files", lageplan.pk) is not None

    # Die Quelle liefert sie wieder: zurück im Index
    file_reconcile.mark_present(OParlFile.objects.get(pk=datei.pk), jetzt)
    _zustellen(spec)
    wieder = es.doc("files", datei.pk)
    assert wieder is not None and "Ringstraße" in wieder.source["text_content"]
    assert "Ringstraße" in _vorschau(es, vorgang)

    # Neuer Inhalt in der Quelle: Der alte Text verlässt den Index sofort, der neu erkannte kommt mit seiner Meldung
    monkeypatch.setattr(abruf, "stores_file", lambda _datei: False)
    neu = b"%PDF-1.7 neue Fassung"
    file_reconcile.replace_content(
        OParlFile.objects.get(pk=datei.pk), BytesIO(neu), hashlib.sha256(neu).hexdigest(), "application/pdf", jetzt
    )
    _zustellen(spec)
    assert es.doc("files", datei.pk) is None
    assert "Ringstraße" not in _vorschau(es, vorgang)
    OParlFile.objects.filter(pk=datei.pk).update(
        text_content="Spielplatz am Hafenbecken", text_extraction_status="completed"
    )
    with transaction.atomic():
        assert report_text_extracted(datei.pk, body.pk, method="pypdf", characters=25)
    _zustellen(spec)
    ersetzt = es.doc("files", datei.pk)
    assert ersetzt is not None and ersetzt.source["text_content"] == "Spielplatz am Hafenbecken"
    assert "Hafenbecken" in _vorschau(es, vorgang)


@pytest.mark.django_db
def test_loeschabgleich_sperre_nur_mit_ereignis(
    settings: Any, monkeypatch: pytest.MonkeyPatch, kommune: Kommune
) -> None:
    """Sperre und Meldung in einer Transaktion: Bricht der Schritt dazwischen ab, ist nichts gesperrt."""
    settings.INGESTOR_EVENTS_ENABLED = True
    body = kommune("Beispielstadt")
    datei = _datei(body, _vorgang(body), "Spielplatz an der Ringstraße")
    vergessen = file_reconcile._forget_summary

    def abbruch(_datei: Any) -> None:
        raise RuntimeError("Neustart mitten im Löschabgleich")

    monkeypatch.setattr(file_reconcile, "_forget_summary", abbruch)
    with pytest.raises(RuntimeError):
        file_reconcile.mark_missing(datei, timezone.now())
    assert OParlFile.objects.get(pk=datei.pk).source_missing_since is None
    assert not Event.objects.filter(aggregate_id=datei.pk).exists()

    # Der nächste Lauf sieht die Datei weiter als neu fehlend: gesperrt und gemeldet
    monkeypatch.setattr(file_reconcile, "_forget_summary", vergessen)
    assert file_reconcile.mark_missing(OParlFile.objects.get(pk=datei.pk), timezone.now())
    assert Event.objects.filter(aggregate_id=datei.pk, type="ris.file.changed").count() == 1


@pytest.mark.django_db
def test_neuer_text_mit_angaben_nimmt_den_uebrigen_dateien_den_volltext(
    settings: Any, leeres_register: dict[str, Subscriber], es: FakeElasticsearch, kommune: Kommune
) -> None:
    """
    Issue #1560: Nennt ein Dokument des Vorgangs Angaben zu Privatpersonen, tragen auch die übrigen keinen Volltext. Die
    Texterkennung meldet nur die Datei; ihre Geschwister baut das Abonnement über den Vorgang laut Bestand neu.
    """
    spec = _aktives_abonnement(settings)
    body = kommune("Beispielstadt")
    vorgang = _vorgang(body, "Bebauungsplan")
    lageplan = _datei(body, vorgang, "Lageplan Hafenweg")
    einwendung = _datei(body, vorgang, None)
    anreicherung.files([lageplan.pk])
    _zustellen(spec)
    vorher = es.doc("files", lageplan.pk)
    assert vorher is not None and vorher.source["text_content"] == "Lageplan Hafenweg"

    OParlFile.objects.filter(pk=einwendung.pk).update(
        text_content="Einwendung, wohnhaft Hafenweg 3", text_extraction_status="completed"
    )
    with transaction.atomic():
        assert report_text_extracted(einwendung.pk, body.pk, method="pypdf", characters=31)
    _zustellen(spec)

    nachher = es.doc("files", lageplan.pk)
    assert nachher is not None and nachher.source["text_content"] == ""


@pytest.mark.django_db
def test_geschwister_nur_bei_angaben_oder_verlorenem_text(settings: Any, kommune: Kommune) -> None:
    """
    Die übrigen Dateien des Vorgangs baut das Abonnement nur neu, wenn die gemeldete Datei jetzt Angaben zu
    Privatpersonen nennt oder keinen Text mehr trägt. Ein erkannter Text ohne Angaben kostet keinen Neubau des ganzen
    Vorgangs.
    """
    settings.INGESTOR_EVENTS_ENABLED = True
    body = kommune("Beispielstadt")
    vorgang = _vorgang(body, "Bebauungsplan")
    lageplan = _datei(body, vorgang, "Lageplan Hafenweg")
    einwendung = _datei(body, vorgang, "Einwendung, wohnhaft Hafenweg 3")
    verworfen = _datei(body, vorgang, None)
    _nummerieren()

    def dateien(datei: OParlFile) -> set[uuid.UUID]:
        with transaction.atomic():
            assert anreicherung.files([datei.pk]) == 1
        ziele, _ = abonnement.affected(_nummerieren())
        assert abonnement.Target("papers", vorgang.pk) in ziele
        return {ziel.id for ziel in ziele if ziel.index == "files"}

    assert dateien(lageplan) == {lageplan.pk}
    # Geschwister: die indexierbaren Dateien des Vorgangs (die verworfene hat keinen Text)
    assert dateien(einwendung) == {einwendung.pk, lageplan.pk}
    assert dateien(verworfen) == {verworfen.pk, lageplan.pk, einwendung.pk}


@pytest.mark.django_db
def test_loeschabgleich_im_vektorindex(settings: Any, monkeypatch: pytest.MonkeyPatch, kommune: Kommune) -> None:
    """Das Abonnement ``vektorindex`` wertet dieselbe Meldung aus: Die gesperrte Datei verliert ihre Abschnitte."""
    settings.INGESTOR_EVENTS_ENABLED = True
    body = kommune("Beispielstadt")
    vorgang = _vorgang(body, "Spielplatz")
    datei = _datei(body, vorgang, "Spielplatz an der Ringstraße")
    abgeglichen: dict[tuple[str, uuid.UUID], bool] = {}

    def abgleichen(index: str, eintraege: Any, bilanz: Any, *, lebenszeichen: Any = None) -> list[tuple[int, str]]:
        for kennung, dokument, _rohtext in eintraege:
            abgeglichen[(index, kennung)] = dokument is not None
        return []

    monkeypatch.setattr(speicher, "verfuegbar", lambda: True)
    monkeypatch.setattr(einbettung, "dienst_fuer_dokumente", lambda: None)
    monkeypatch.setattr(projektion, "abgleichen", abgleichen)

    class _Zustellung:
        shadow = False

        def alive(self) -> None:
            pass

    assert file_reconcile.mark_missing(datei, timezone.now())
    vektor.vektorindex(_nummerieren(), _Zustellung())  # type: ignore[arg-type]

    # Ohne Dokument löscht der Abgleich die Abschnitte; der Vorgang behält seine (ohne den Text der Datei)
    assert abgeglichen == {("files", datei.pk): False, ("papers", vorgang.pk): True}


class _SignaleInsFake:
    """Elasticsearch-Client der Signale (alter Weg), der in den Live-Index des Fakes schreibt."""

    def __init__(self, es: FakeElasticsearch) -> None:
        self.es = es

    def index(self, *, index: str, id: str, document: dict[str, Any]) -> None:  # noqa: A002 – wie der Client
        self.es.ablegen(index, {**document, "id": id})

    def delete(self, *, index: str, id: str, ignore: Any = None) -> None:  # noqa: A002 – wie der Client
        self.es.anlegen(index).docs.pop(id, None)


@pytest.mark.django_db
def test_schattenvergleich_nach_dem_loeschabgleich_ohne_ueberzaehlige(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    leeres_register: dict[str, Subscriber],
    es: FakeElasticsearch,
    kommune: Kommune,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """Im Schattenbetrieb nehmen alter Weg und Abonnement eine gesperrte Datei gleichermaßen heraus (Befund 27.11.)."""
    settings.INGESTOR_EVENTS_ENABLED = True
    settings.ELASTICSEARCH_AUTO_INDEX = True
    spec = _abonnement_im_schatten(settings)
    monkeypatch.setattr(signals, "_get_elasticsearch_client", lambda: _SignaleInsFake(es))
    body = kommune("Beispielstadt")
    vorgang = _vorgang(body, "Spielplatz")
    datei = _datei(body, vorgang, "Spielplatz an der Ringstraße")
    _datei(body, vorgang, "Lageplan Hafenweg")
    # Beide Indizes aus dem Bestand gebaut, vor dem ersten Ereignis (Version 0)
    for index in ("papers", "files"):
        abonnement.vollbau(es, index, [body.pk], 0, shadow=False)
        abonnement.vollbau(es, index, [body.pk], 0, shadow=True)

    with django_capture_on_commit_callbacks(execute=True):
        assert file_reconcile.mark_missing(datei, timezone.now())
    _zustellen(spec)

    for vergleich in schatten.compare(es, indizes=("papers", "files"), kommunen=[str(body.pk)], seed=1):
        (kommune_vergleich,) = vergleich.kommunen
        assert (kommune_vergleich.fehlt, kommune_vergleich.ueberzaehlig, kommune_vergleich.abweichend) == (0, 0, 0), (
            vergleich.index,
            kommune_vergleich.felder,
        )
    assert es.doc(shadow_name("files"), datei.pk) is None
    assert es.doc("files", datei.pk) is None
