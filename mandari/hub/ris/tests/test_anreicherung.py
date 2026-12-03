# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Von mandari ergänzte Angaben des RIS-Bestands melden (``hub.ris.anreicherung``, Issue #1229).

Text, Seitenzahl, Größe und Prüfsumme einer Datei, die KI-Zusammenfassung und die Antragsteller einer Vorlage gibt
die Schnittstelle aus. Ändern sie sich, verlangt das Profil Änderungsfeed einen Eintrag: Die Meldung ist öffentlich,
nennt nur Kennungen und trägt die Quelle als Mandanten, damit der Aggregator sie liest.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.db import transaction
from django.test import Client, override_settings

from apps.events.models import Event
from hub.api.tests.ereignisse import naechste_nummer
from hub.contracts import Envelope, get_registry
from hub.ris import anreicherung
from insight_core.models import OParlBody, OParlFile, OParlPaper, OParlSource

pytestmark = pytest.mark.django_db

SITE = "https://mandari.example"
RIS = "https://ris.example/oparl"


@pytest.fixture(autouse=True)
def _eingeschaltet(settings: Any) -> None:
    settings.INGESTOR_EVENTS_ENABLED = True


@pytest.fixture
def bestand() -> dict[str, Any]:
    quelle = OParlSource.objects.create(name="RIS", url=f"{RIS}/system")
    body = OParlBody.objects.create(external_id=f"{RIS}/body/1", source=quelle, name="Musterstadt")
    vorlage = OParlPaper.objects.create(external_id=f"{RIS}/paper/1", body=body, name="Radweg")
    datei = OParlFile.objects.create(external_id=f"{RIS}/file/1", body=body, paper=vorlage, name="Begründung")
    return {"quelle": quelle, "body": body, "vorlage": vorlage, "datei": datei}


def _vertragsgemaess(event: Event) -> None:
    get_registry().validate_event(
        Envelope(
            type=event.type,
            version=event.version,
            aggregate_type=event.aggregate_type,
            aggregate_id=event.aggregate_id,
            tenant_ref=event.tenant_ref,
            body_id=event.body_id,
            visibility=event.visibility,
            operation=event.operation,
            payload=event.payload,
        )
    )


def test_datei_oeffentlich_nur_mit_kennung(bestand: dict[str, Any]) -> None:
    datei, body = bestand["datei"], bestand["body"]

    with transaction.atomic():
        assert anreicherung.files([datei.pk, str(datei.pk), None, "keine-kennung"]) == 1

    (event,) = Event.objects.all()
    assert (event.type, event.aggregate_type, event.aggregate_id) == ("ris.file.changed", "File", datei.pk)
    assert (event.visibility, event.operation, event.body_id) == ("oeffentlich", "upsert", body.pk)
    assert event.tenant_ref == f"source:{bestand['quelle'].pk}"
    assert event.payload == {"file": str(datei.pk), "change": "enriched"}
    _vertragsgemaess(event)


def test_vorlage_mit_den_geaenderten_feldern(bestand: dict[str, Any]) -> None:
    vorlage = bestand["vorlage"]

    anreicherung.papers([vorlage.pk], (*anreicherung.SUMMARY_FIELDS, "mandari_summary"))

    (event,) = Event.objects.all()
    assert (event.type, event.aggregate_id, event.visibility) == ("ris.paper.changed", vorlage.pk, "oeffentlich")
    assert event.payload == {"paper": str(vorlage.pk), "changed": ["mandari_summary", "mandari_summaryAiGenerated"]}
    _vertragsgemaess(event)
    anreicherung.papers([vorlage.pk], anreicherung.ORIGINATOR_FIELDS)
    for event in Event.objects.all():
        _vertragsgemaess(event)


def test_nichts_ohne_schalter_ohne_quelle_und_fuer_geloeschtes(bestand: dict[str, Any], settings: Any) -> None:
    datei, vorlage, quelle = bestand["datei"], bestand["vorlage"], bestand["quelle"]

    settings.INGESTOR_EVENTS_ENABLED = False
    assert anreicherung.files([datei.pk]) == 0
    settings.INGESTOR_EVENTS_ENABLED = True
    # Gelöschtes ist ein gekürztes Objekt ohne diese Angaben
    OParlFile.objects.filter(pk=datei.pk).update(deleted=True)
    assert anreicherung.files([datei.pk]) == 0
    assert anreicherung.papers([vorlage.pk], ()) == 0
    # Quelle von den Ereignissen ausgenommen
    quelle.sync_config = {"events_enabled": False}
    quelle.save(update_fields=["sync_config"])
    assert anreicherung.papers([vorlage.pk], anreicherung.SUMMARY_FIELDS) == 0
    assert not Event.objects.exists()


def test_gescheitertes_ereignis_laesst_die_aenderung_stehen(
    bestand: dict[str, Any], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    datei = bestand["datei"]

    def scheitern(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("Inhalt der Zeile")

    monkeypatch.setattr(anreicherung, "publish", scheitern)
    with transaction.atomic(), caplog.at_level(logging.ERROR, logger="hub.ris.anreicherung"):
        OParlFile.objects.filter(pk=datei.pk).update(page_count=3)
        assert anreicherung.files([datei.pk]) == 0
    assert OParlFile.objects.get(pk=datei.pk).page_count == 3
    # Nur die Fehlerklasse im Protokoll, nie die Meldung
    assert "RuntimeError" in caplog.text and "Inhalt der Zeile" not in caplog.text


def test_der_feed_des_aggregators_nennt_datei_und_vorlage(bestand: dict[str, Any]) -> None:
    """Profil Änderungsfeed: Die Ergänzung einer Datei ergibt Einträge für die Datei und die Vorlage, die sie einbettet."""
    datei, vorlage, body = bestand["datei"], bestand["vorlage"], bestand["body"]
    with transaction.atomic():
        anreicherung.files([datei.pk])
    for event in Event.objects.filter(seq__isnull=True).order_by("id"):
        Event.objects.filter(pk=event.pk).update(seq=naechste_nummer())

    cache.clear()
    with override_settings(
        SITE_URL=SITE,
        OPARL_BASE_URL=f"{SITE}/oparl",
        OPARL_API_RATE_LIMIT=0,
        OPARL_API_CACHE_SECONDS=0,
        OPARL_CHANGES_ENABLED=True,
    ):
        antwort = Client().get(f"/oparl/v1/body/{body.pk}/kommparl/changes")
    cache.clear()

    assert antwort.status_code == 200, antwort.content[:500]
    eintraege = cast(dict[str, Any], antwort.json())["data"]
    assert [(e["operation"], e["id"]) for e in eintraege] == [
        ("upsert", f"{SITE}/oparl/v1/file/{datei.pk}"),
        ("upsert", f"{SITE}/oparl/v1/paper/{vorlage.pk}"),
    ]


def test_unbekannte_kennungen_ergeben_nichts() -> None:
    assert anreicherung.files([uuid.uuid4()]) == 0
    assert anreicherung.papers([uuid.uuid4()], anreicherung.SUMMARY_FIELDS) == 0


def test_modified_rueckt_mit_der_meldung_vor(bestand: dict[str, Any]) -> None:
    """Ohne Zeitstempel der Quelle rückt ``modified`` (``public_modified_at``) mit dem Ereignis vor, sonst nicht."""
    from datetime import UTC, datetime

    datei, vorlage = bestand["datei"], bestand["vorlage"]
    frueher = datetime(2026, 10, 1, tzinfo=UTC)
    OParlFile.objects.filter(pk=datei.pk).update(oparl_modified=None, public_modified_at=frueher)
    OParlPaper.objects.filter(pk=vorlage.pk).update(oparl_modified=frueher, public_modified_at=frueher)

    anreicherung.files([datei.pk])
    anreicherung.papers([vorlage.pk], anreicherung.SUMMARY_FIELDS)

    vorgerueckt = OParlFile.objects.get(pk=datei.pk).public_modified_at
    assert vorgerueckt is not None and vorgerueckt > frueher
    assert OParlPaper.objects.get(pk=vorlage.pk).public_modified_at == frueher
