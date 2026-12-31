# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fertige Snapshots großer Kommunen (Issue #2007, ``hub.api.snapshot_ablage``): Der erste Abruf stößt den Bau im Worker an,
alle weiteren bekommen dieselbe Datei; der Feed setzt ab ihrem Cursor fort; Zurückgenommenes verlässt die Ausgabe sofort.
"""

from __future__ import annotations

import gzip
import json
import os
import time
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from asgiref.sync import async_to_sync
from django.core.cache import cache
from django.core.management import call_command
from django.test import AsyncClient, Client, override_settings
from django.utils import timezone

from apps.events.models import Task as TaskRow
from hub.api import aggregator, snapshot, snapshot_ablage
from hub.api.tests.ereignisse import ereignis, ruecknahme
from hub.api.tests.konformitaet import pruefe_snapshot
from insight_core import publication
from insight_core.models import (
    DEPUBLISHED_REASONS,
    REASON_PRIVACY,
    REASON_WITHDRAWN,
    OParlAgendaItem,
    OParlBody,
    OParlLegislativeTerm,
    OParlMeeting,
    OParlMembership,
    OParlOrganization,
    OParlPaper,
    OParlPerson,
    OParlSource,
    SnapshotDatei,
)
from insight_core.schedules import snapshots_pflegen
from insight_core.services import body_deletion, file_cache

pytestmark = pytest.mark.django_db

SITE = "https://mandari.example"
RIS = "https://ris.example/oparl"
FORMEN = {snapshot_ablage.KOMMPARL: "kommparl/snapshot", snapshot_ablage.MANDARI: "snapshot"}


@pytest.fixture
def body(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[OParlBody]:
    cache.clear()
    monkeypatch.setattr(snapshot_ablage, "GROSS", 2)
    monkeypatch.setattr(snapshot_ablage, "queue_served", lambda queue: True)
    with override_settings(
        SITE_URL=SITE,
        OPARL_BASE_URL=f"{SITE}/oparl",
        OPARL_API_RATE_LIMIT=0,
        OPARL_API_CACHE_SECONDS=0,
        OPARL_CHANGES_ENABLED=True,
        OPARL_FILES_ROOT=str(tmp_path),
        FILE_CACHE_MIN_FREE_GB=0,
    ):
        source = OParlSource.objects.create(name="Musterstadt", url=f"{RIS}/system")
        kommune = OParlBody.objects.create(external_id=f"{RIS}/body/1", source=source, name="Musterstadt")
        for nummer in range(1, 4):
            OParlPaper.objects.create(external_id=f"{RIS}/paper/{nummer}", body=kommune, name=f"Vorlage {nummer}")
        sitzung = OParlMeeting.objects.create(external_id=f"{RIS}/meeting/1", body=kommune, name="Ratssitzung")
        OParlAgendaItem.objects.create(external_id=f"{RIS}/agendaitem/1", meeting=sitzung, name="Radweg", order=1)
        yield kommune
    cache.clear()


def _abruf(body: OParlBody, form: str = snapshot_ablage.KOMMPARL, methode: str = "get", **kopf: str) -> Any:
    headers = {"Accept-Encoding": "gzip, br", **{name.replace("_", "-"): wert for name, wert in kopf.items()}}
    return getattr(Client(), methode)(f"/oparl/v1/body/{body.pk}/{FORMEN[form]}", headers=headers)


def _zeilen(antwort: Any) -> list[dict[str, Any]]:
    assert antwort.status_code == 200, (antwort.status_code, antwort.content)
    inhalt = b"".join(cast(Any, antwort).streaming_content)
    if antwort.headers.get("Content-Encoding") == "gzip":
        assert len(inhalt) == int(antwort["Content-Length"])
        inhalt = gzip.decompress(inhalt)
    return [json.loads(zeile) for zeile in inhalt.decode("utf-8").splitlines()]


def _bauen() -> None:
    call_command("oparl_snapshots_bauen", "--trotz-zeitplan")


def _bereit(body: OParlBody, form: str = snapshot_ablage.KOMMPARL) -> SnapshotDatei:
    assert _abruf(body, form).status_code == 503
    _bauen()
    return SnapshotDatei.objects.get(body_id=body.pk, form=form)


def _dateien() -> list[str]:
    return sorted(pfad.name for pfad in snapshot_ablage.ordner().iterdir())


# =============================================================================
# Ablauf
# =============================================================================


@pytest.mark.parametrize("form", FORMEN)
def test_erster_abruf_stoesst_den_bau_an_danach_liegt_die_datei_bereit(
    body: OParlBody, form: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Feste Uhr: Zur vollen Minute läge der Auftrag sonst beim Vergleich schon in der Vergangenheit
    jetzt = timezone.now().replace(second=5, microsecond=0)
    with monkeypatch.context() as gesperrt:
        gesperrt.setattr(timezone, "now", lambda: jetzt)
        gesperrt.setattr(snapshot, "write", lambda *_: pytest.fail("die Anwendung baut nicht selbst"))
        erste = _abruf(body, form)
        assert erste.status_code == 503
        assert erste["Retry-After"] == str(snapshot_ablage.RETRY_AFTER)
        assert erste["Cache-Control"] == "no-store"
        # Weitere Abrufe reihen nichts mehr ein
        assert _abruf(body, form).status_code == 503
    (auftrag,) = TaskRow.objects.filter(args__args__0=snapshot_ablage.BEFEHL)
    assert auftrag.run_after == jetzt + timedelta(seconds=55), "zur nächsten vollen Minute"

    _bauen()

    with monkeypatch.context() as gesperrt:
        gesperrt.setattr(snapshot, "write", lambda *_: pytest.fail("die Datei liegt bereit"))
        zeilen = _zeilen(_abruf(body, form))
    with monkeypatch.context() as klein:
        klein.setattr(snapshot_ablage, "GROSS", 10_000)
        SnapshotDatei.objects.all().delete()
        sofort = _zeilen(_abruf(body, form))
    # Dieselben Zeilen wie in der Anfrage gebaut, bis auf Cursor und Zeitpunkt der Kopfzeile
    assert zeilen[1:] == sofort[1:]
    assert zeilen[0].keys() == sofort[0].keys()
    if form == snapshot_ablage.KOMMPARL:
        assert pruefe_snapshot(zeilen, body=f"{SITE}/oparl/v1/body/{body.pk}") == []


def test_abrufe_verschiedener_kommunen_teilen_sich_einen_auftrag(body: OParlBody) -> None:
    andere = OParlBody.objects.create(external_id=f"{RIS}/body/2", source=body.source, name="Nachbarstadt")
    for nummer in range(4, 7):
        OParlPaper.objects.create(external_id=f"{RIS}/paper/{nummer}", body=andere, name=f"Vorlage {nummer}")
    jetzt = timezone.now().replace(second=5)
    with pytest.MonkeyPatch.context() as uhr:
        uhr.setattr(timezone, "now", lambda: jetzt)
        assert {_abruf(kommune).status_code for kommune in (body, andere)} == {503}

    assert TaskRow.objects.filter(args__args__0=snapshot_ablage.BEFEHL).count() == 1
    _bauen()
    assert len(_dateien()) == 2


def test_kleine_kommunen_und_installationen_ohne_worker_bekommen_ihn_sofort(
    body: OParlBody, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(snapshot_ablage, "queue_served", lambda queue: False)
    assert len(_zeilen(_abruf(body))) > 3
    monkeypatch.setattr(snapshot_ablage, "queue_served", lambda queue: True)
    with override_settings(FILE_STORE_SHARED=False):
        assert len(_zeilen(_abruf(body))) > 3
    monkeypatch.setattr(snapshot_ablage, "GROSS", 4)
    assert len(_zeilen(_abruf(body))) > 3
    assert not SnapshotDatei.objects.exists()


def test_nach_einem_tag_wird_erneuert_und_solange_die_vorhandene_ausgeliefert(body: OParlBody) -> None:
    alt = _bereit(body)
    SnapshotDatei.objects.update(erstellt_at=timezone.now() - snapshot_ablage.FRISCH - timedelta(minutes=1))

    assert _zeilen(_abruf(body))
    assert SnapshotDatei.objects.get().angefordert_at is not None
    _bauen()

    neu = SnapshotDatei.objects.get()
    assert neu.angefordert_at is None
    assert neu.datei != alt.datei
    assert _dateien() == [neu.datei], "die bisherige Datei ist entfernt"


def test_zu_alte_datei_geht_nicht_mehr_hinaus(body: OParlBody) -> None:
    _bereit(body)
    SnapshotDatei.objects.update(erstellt_at=timezone.now() - snapshot_ablage.HOECHSTENS - timedelta(minutes=1))

    assert _abruf(body).status_code == 503


def test_fehlt_die_datei_wird_neu_gebaut(body: OParlBody) -> None:
    (snapshot_ablage.ordner() / _bereit(body).datei).unlink()

    assert _abruf(body).status_code == 503
    _bauen()
    assert _abruf(body).status_code == 200


# =============================================================================
# Stand, Rücknahme
# =============================================================================


def test_feed_setzt_ab_dem_cursor_der_datei_fort(body: OParlBody) -> None:
    vorlage = OParlPaper.objects.get(name="Vorlage 1")
    ereignis("ris.paper.changed", body.pk, vorlage.pk)
    _bereit(body)
    ereignis("ris.paper.changed", body.pk, vorlage.pk)

    antwort = _abruf(body)
    zeilen = _zeilen(antwort)

    assert antwort["Snapshot-Cursor"] == zeilen[0]["cursor"]
    feed = Client().get(f"/oparl/v1/body/{body.pk}/kommparl/changes", {"after": zeilen[0]["cursor"]}).json()
    assert [eintrag["id"] for eintrag in feed["data"]] == [f"{SITE}/oparl/v1/paper/{vorlage.pk}"]


@pytest.mark.parametrize("grund", sorted(DEPUBLISHED_REASONS))
def test_ruecknahme_im_journal_sperrt_die_datei(body: OParlBody, grund: str) -> None:
    _bereit(body)
    ruecknahme(body.pk, "Paper", OParlPaper.objects.get(name="Vorlage 1").pk, grund)

    assert _abruf(body).status_code == 503


@pytest.mark.parametrize("modell", [OParlPaper, OParlAgendaItem])
@pytest.mark.parametrize("grund", [REASON_WITHDRAWN, REASON_PRIVACY])
def test_ruecknahme_ohne_ereignis_sperrt_die_datei(body: OParlBody, modell: Any, grund: str) -> None:
    _bereit(body)
    modell.objects.first().mark_deleted(reason=grund)

    assert _abruf(body).status_code == 503
    _bauen()
    namen = {zeile.get("name") for zeile in _zeilen(_abruf(body)) if not zeile.get("deleted")}
    assert modell.objects.get(deleted=True).name not in namen


def test_spaet_festgeschriebene_ruecknahme_sperrt_die_datei(body: OParlBody) -> None:
    """Die Rücknahme setzt ihren Zeitpunkt vor dem Snapshot und wird erst nach dessen Lesen sichtbar."""
    zeile = _bereit(body)
    assert zeile.erstellt_at is not None
    OParlPaper.objects.filter(name="Vorlage 1").update(
        deleted=True, deleted_at=zeile.erstellt_at - timedelta(minutes=1), deletion_reason=REASON_PRIVACY
    )

    assert _abruf(body).status_code == 503


@pytest.mark.parametrize("person_hier", [True, False])
def test_ruecknahme_einer_mitgliedschaft_zweier_kommunen_sperrt_die_datei(body: OParlBody, person_hier: bool) -> None:
    andere = OParlBody.objects.create(external_id=f"{RIS}/body/2", source=body.source, name="Kreis")
    person = OParlPerson.objects.create(
        external_id=f"{RIS}/person/1", body=body if person_hier else andere, name="Ada Beispiel"
    )
    gremium = OParlOrganization.objects.create(
        external_id=f"{RIS}/organization/1", body=andere if person_hier else body, name="Kreistag"
    )
    mitgliedschaft = OParlMembership.objects.create(
        external_id=f"{RIS}/membership/1", person=person, organization=gremium
    )
    _bereit(body)
    mitgliedschaft.mark_deleted(reason=REASON_PRIVACY)

    assert _abruf(body).status_code == 503


def test_ruecknahme_einer_geteilten_wahlperiode_sperrt_die_datei(body: OParlBody) -> None:
    andere = OParlBody.objects.create(external_id=f"{RIS}/body/2", source=body.source, name="Kreis")
    periode = OParlLegislativeTerm.objects.create(external_id=f"{RIS}/term/1", body=andere, name="2025 bis 2030")
    periode.shared_bodies.add(body)
    _bereit(body)
    periode.mark_deleted(reason=REASON_WITHDRAWN)

    assert _abruf(body).status_code == 503


def test_loeschung_in_der_quelle_meldet_der_feed_die_datei_bleibt(body: OParlBody) -> None:
    _bereit(body)
    vorlage = OParlPaper.objects.get(name="Vorlage 1")
    vorlage.mark_deleted()
    ruecknahme(body.pk, "Paper", vorlage.pk, "quelle_geloescht")

    cursor = _zeilen(_abruf(body))[0]["cursor"]

    (eintrag,) = Client().get(f"/oparl/v1/body/{body.pk}/kommparl/changes", {"after": cursor}).json()["data"]
    assert (eintrag["operation"], eintrag["id"]) == ("delete", f"{SITE}/oparl/v1/paper/{vorlage.pk}")


def test_ruecknahme_einer_anderen_kommune_beruehrt_die_datei_nicht(body: OParlBody) -> None:
    _bereit(body)
    andere = OParlBody.objects.create(external_id=f"{RIS}/body/2", source=body.source, name="Nachbarstadt")
    fremd = OParlPaper.objects.create(external_id=f"{RIS}/paper/fremd", body=andere, name="Fremd")
    fremd.mark_deleted(reason=REASON_WITHDRAWN)
    ruecknahme(andere.pk, "Paper", fremd.pk, REASON_WITHDRAWN)

    assert _abruf(body).status_code == 200


def test_neuer_abschnitt_nach_der_ruecknahme_der_kommune(body: OParlBody, monkeypatch: pytest.MonkeyPatch) -> None:
    _bereit(body)
    monkeypatch.setattr(publication, "retracted_at", lambda config: "2026-12-26T12:00:00+00:00")

    assert _abruf(body).status_code == 503


def test_nicht_mehr_gelistete_kommune_wird_nicht_gebaut(body: OParlBody) -> None:
    _bereit(body)
    snapshot_ablage.anfordern(body.pk, snapshot_ablage.KOMMPARL)
    OParlBody.objects.filter(pk=body.pk).update(is_listed=False)

    _bauen()

    assert not SnapshotDatei.objects.exists()
    assert _dateien() == []


# =============================================================================
# Übertragung
# =============================================================================


def test_gepackt_nur_fuer_abnehmer_die_es_koennen(body: OParlBody) -> None:
    _bereit(body)
    gepackt, offen = _abruf(body), _abruf(body, Accept_Encoding="identity")
    abgelehnt = _abruf(body, Accept_Encoding="gzip;q=0, br")

    assert gepackt["Content-Encoding"] == "gzip"
    for antwort in (offen, abgelehnt):
        assert "Content-Encoding" not in antwort.headers
        assert "Content-Length" not in antwort.headers
        assert "Accept-Encoding" in antwort["Vary"]
    assert gepackt["ETag"] != offen["ETag"]
    assert _zeilen(gepackt) == _zeilen(offen) == _zeilen(abgelehnt)


def test_etag_und_304(body: OParlBody) -> None:
    _bereit(body)
    erste = _abruf(body)

    zweite = _abruf(body, If_None_Match=erste["ETag"])

    assert zweite.status_code == 304
    assert zweite["ETag"] == erste["ETag"]
    assert erste["Cache-Control"] == "no-cache"


def test_head_nennt_die_kopfzeilen_des_abrufs(body: OParlBody) -> None:
    ohne = _abruf(body, methode="head")
    assert ohne.status_code == 200
    assert ohne["Snapshot-Cursor"]
    _bauen()

    kopf, antwort = _abruf(body, methode="head"), _abruf(body)

    for name in ("Snapshot-Cursor", "ETag", "Content-Length", "Content-Encoding"):
        assert kopf[name] == antwort[name]
    assert kopf.content == b""


def test_unter_asgi(body: OParlBody) -> None:
    _bereit(body)

    async def laden() -> bytes:
        antwort = await AsyncClient().get(
            f"/oparl/v1/body/{body.pk}/kommparl/snapshot", headers={"Accept-Encoding": "gzip"}
        )
        assert antwort.status_code == 200
        return b"".join([block async for block in cast(Any, antwort).streaming_content])

    zeilen = gzip.decompress(async_to_sync(laden)()).splitlines()
    assert json.loads(zeilen[-1])["count"] == len(zeilen) - 2


# =============================================================================
# Bauen und Pflege
# =============================================================================


def test_gescheiterter_bau_bleibt_vorgemerkt_und_haelt_andere_nicht_auf(body: OParlBody) -> None:
    andere = OParlBody.objects.create(external_id=f"{RIS}/body/2", source=body.source, name="Nachbarstadt")
    snapshot_ablage.anfordern(andere.pk, snapshot_ablage.KOMMPARL)
    snapshot_ablage.anfordern(body.pk, snapshot_ablage.KOMMPARL)

    def quelle(pk: Any, form: str) -> Any:
        if pk == andere.pk:
            raise RuntimeError("Datenbank weg")
        return aggregator.snapshot_source(pk, form)

    ergebnis = snapshot_ablage.offene_bauen(quelle)

    assert ergebnis == {"gebaut": 1, "gescheitert": 1}
    assert SnapshotDatei.objects.get(body_id=andere.pk).angefordert_at is not None
    assert len(_dateien()) == 1


def test_ohne_platz_kein_bau(body: OParlBody, monkeypatch: pytest.MonkeyPatch) -> None:
    """Die Reserve der Dokumentablage gilt auch für Snapshots; die Anforderung bleibt bestehen."""
    snapshot_ablage.anfordern(body.pk, snapshot_ablage.KOMMPARL)
    monkeypatch.setattr(file_cache, "has_room_for", lambda groesse: False)

    assert snapshot_ablage.offene_bauen(aggregator.snapshot_source) == {"gescheitert": 1}
    assert not snapshot_ablage.ordner().exists()
    assert SnapshotDatei.objects.get().angefordert_at is not None


def test_kommune_waehrend_des_baus_geloescht(body: OParlBody) -> None:
    snapshot_ablage.anfordern(body.pk, snapshot_ablage.KOMMPARL)

    def quelle(pk: Any, form: str) -> Any:
        gefunden = aggregator.snapshot_source(pk, form)
        SnapshotDatei.objects.all().delete()
        return gefunden

    assert snapshot_ablage.bauen(SnapshotDatei.objects.get(), quelle) is False
    assert _dateien() == []


def test_loeschen_der_kommune_nimmt_den_snapshot_mit(body: OParlBody) -> None:
    kennung = body.pk
    datei = snapshot_ablage.ordner() / _bereit(body).datei
    assert datei.is_file()
    body_deletion.delete_body_data(str(kennung))
    assert not SnapshotDatei.objects.filter(body_id=kennung).exists()

    # Die Datei ist jetzt ein Rest und geht mit der nächsten Pflege nach der Zeitgrenze eines Laufs
    alt = time.time() - 3 * snapshot_ablage.ZEITGRENZE
    os.utime(datei, (alt, alt))
    assert snapshot_ablage.pflegen() == 1
    assert not datei.exists()


def test_pflege_entfernt_abgelaufene_auch_wenn_die_erneuerung_scheitert(body: OParlBody) -> None:
    _bereit(body)
    alt = timezone.now() - snapshot_ablage.HOECHSTENS - timedelta(minutes=1)
    SnapshotDatei.objects.update(erstellt_at=alt, angefordert_at=alt)
    TaskRow.objects.all().delete()

    assert snapshot_ablage.pflegen() == 1
    assert _dateien() == []
    assert SnapshotDatei.objects.get().angefordert_at == alt, "die Anforderung bleibt"
    assert TaskRow.objects.filter(args__args__0=snapshot_ablage.BEFEHL).count() == 1
    _bauen()
    assert _abruf(body).status_code == 200


def test_pflege_entfernt_abgelaufene_und_reste_und_reiht_offene_ein(body: OParlBody) -> None:
    _bereit(body)
    SnapshotDatei.objects.update(erstellt_at=timezone.now() - snapshot_ablage.HOECHSTENS - timedelta(minutes=1))
    rest, frisch = snapshot_ablage.ordner() / "rest.ndjson.gz.part", snapshot_ablage.ordner() / "frisch.ndjson.gz.part"
    for pfad in (rest, frisch):
        pfad.write_bytes(b"x")
    os.utime(rest, (0, 0))
    TaskRow.objects.all().delete()

    assert snapshots_pflegen.func() == 2
    assert _dateien() == [frisch.name]
    assert not SnapshotDatei.objects.exists()
    assert not TaskRow.objects.exists()

    snapshot_ablage.anfordern(body.pk, snapshot_ablage.KOMMPARL)
    TaskRow.objects.all().delete()
    snapshots_pflegen.func()
    assert TaskRow.objects.filter(args__args__0=snapshot_ablage.BEFEHL).count() == 1
