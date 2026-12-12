# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Wer Angaben ergänzt, die die Schnittstelle ausgibt, meldet sie (``hub.ris.anreicherung``, Issue #1229).

Das Profil Änderungsfeed von kommParl verlangt für jede Änderung eines öffentlichen Objekts einen Eintrag. Hier: die
KI-Zusammenfassung (speichern, verwerfen), die Antragsteller einer Vorlage, die Sperre eines Dokuments im
Löschabgleich, und ``modified`` von Zeilen ohne Zeitstempel der Quelle (``manage.py modified_festschreiben``).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command
from django.utils import timezone

from apps.events.models import Event
from hub.ris import anreicherung
from hub.ris.mapping import bestand as bestand_mapping
from insight_core.models import OParlBody, OParlFile, OParlPaper, OParlSource, VorgangUrheber
from insight_core.services import file_reconcile, summary_store, vorgang_urheber
from insight_core.services.urheber_erkennung import Ergebnis, Fraktion

pytestmark = pytest.mark.django_db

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
    return {"body": body, "vorlage": vorlage, "datei": datei}


def _meldungen() -> list[tuple[str, uuid.UUID, Any]]:
    return [
        (e.type, e.aggregate_id, e.payload.get("changed") or e.payload.get("change"))
        for e in Event.objects.filter(visibility="oeffentlich").order_by("occurred_at", "id")
    ]


# =============================================================================
# KI-Zusammenfassung
# =============================================================================


def test_zusammenfassung_speichern_meldet_nur_eine_aenderung(bestand: dict[str, Any]) -> None:
    vorlage = bestand["vorlage"]
    seit = timezone.now() - timedelta(minutes=1)

    assert summary_store.speichern(vorlage.pk, "Kurz gesagt", "", seit=seit)
    assert _meldungen() == [("ris.paper.changed", vorlage.pk, sorted(anreicherung.SUMMARY_FIELDS))]

    # Eine ersetzte Zusammenfassung mit demselben Text ändert die Ausgabe nicht
    OParlPaper.objects.filter(pk=vorlage.pk).update(summary_stand="alt")
    assert summary_store.speichern(vorlage.pk, "Kurz gesagt", "", seit=seit, ersetzt="alt")
    assert len(_meldungen()) == 1


def test_zusammenfassung_verwerfen_meldet_die_vorlage(bestand: dict[str, Any]) -> None:
    vorlage, datei = bestand["vorlage"], bestand["datei"]
    OParlPaper.objects.filter(pk=vorlage.pk).update(summary="Kurz gesagt")

    assert summary_store.discard_for_files([datei.pk]) == 1

    assert _meldungen() == [("ris.paper.changed", vorlage.pk, sorted(anreicherung.SUMMARY_FIELDS))]
    # Nur der Finanzcheck (nicht in der Ausgabe): keine Meldung
    OParlPaper.objects.filter(pk=vorlage.pk).update(finanzcheck={"stand": "x"})
    assert summary_store.discard_for_files([datei.pk]) == 1
    assert len(_meldungen()) == 1


def test_gesperrtes_dokument_meldet_datei_und_zusammenfassung(bestand: dict[str, Any]) -> None:
    """Sperre im Löschabgleich: kein Text mehr in der Ausgabe, die Zusammenfassung des Vorgangs entfällt."""
    vorlage, datei = bestand["vorlage"], bestand["datei"]
    OParlPaper.objects.filter(pk=vorlage.pk).update(summary="Kurz gesagt")
    jetzt = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)

    assert file_reconcile.mark_missing(datei, jetzt)
    assert sorted(_meldungen(), key=str) == sorted(
        [
            ("ris.paper.changed", vorlage.pk, sorted(anreicherung.SUMMARY_FIELDS)),
            ("ris.file.changed", datei.pk, anreicherung.ENRICHED),
        ],
        key=str,
    )
    # Schon gesperrt: nichts Neues
    assert not file_reconcile.mark_missing(datei, jetzt)
    assert len(_meldungen()) == 2

    # Die Quelle liefert es wieder: entsperrt, der Text steht wieder in der Ausgabe
    file_reconcile.mark_present(OParlFile.objects.get(pk=datei.pk), jetzt)
    assert _meldungen()[-1] == ("ris.file.changed", datei.pk, anreicherung.ENRICHED)


# =============================================================================
# Antragsteller
# =============================================================================


def _ergebnis(*namen: str) -> Ergebnis:
    return Ergebnis(herkunft="text", fraktionen=tuple(Fraktion(bezeichnung=name, kurzform=name) for name in namen))


def test_antragsteller_nur_bei_einer_aenderung(bestand: dict[str, Any]) -> None:
    vorlage, body = bestand["vorlage"], bestand["body"]
    koerperschaft = {vorlage.pk: body.pk}

    vorgang_urheber._speichern({vorlage.pk: _ergebnis("SPD", "Grüne")}, koerperschaft)
    assert _meldungen() == [("ris.paper.changed", vorlage.pk, sorted(anreicherung.ORIGINATOR_FIELDS))]
    assert VorgangUrheber.objects.filter(paper_id=vorlage.pk).count() == 2

    # Dasselbe Ergebnis in anderer Reihenfolge: keine Meldung
    vorgang_urheber._speichern({vorlage.pk: _ergebnis("Grüne", "SPD")}, koerperschaft)
    assert len(_meldungen()) == 1

    # Keine Fraktion mehr: die Ausgabe nennt keine
    vorgang_urheber._speichern({vorlage.pk: Ergebnis()}, koerperschaft)
    assert len(_meldungen()) == 2 and not VorgangUrheber.objects.filter(paper_id=vorlage.pk).exists()


def test_abonnement_uebergeht_meldungen_eigener_angaben(bestand: dict[str, Any]) -> None:
    """Die eigene Meldung (Zusammenfassung, Antragsteller) löst keine neue Erkennung aus; eine Änderung der Quelle schon."""
    vorlage = bestand["vorlage"]
    anreicherung.papers([vorlage.pk], anreicherung.ORIGINATOR_FIELDS)
    anreicherung.papers([vorlage.pk], anreicherung.SUMMARY_FIELDS)
    eigene = list(Event.objects.all())
    assert vorgang_urheber._vorgaenge(eigene) == set()

    quelle = Event(type="ris.paper.changed", aggregate_type="Paper", aggregate_id=vorlage.pk)
    quelle.payload = {"paper": str(vorlage.pk), "changed": ["name", "mandari_summary"]}
    assert vorgang_urheber._vorgaenge([*eigene, quelle]) == {vorlage.pk}


# =============================================================================
# modified ohne Zeitstempel der Quelle
# =============================================================================


def test_modified_festschreiben(bestand: dict[str, Any]) -> None:
    datei, vorlage = bestand["datei"], bestand["vorlage"]
    stempel = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
    quelle = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)
    OParlFile.objects.filter(pk=datei.pk).update(oparl_modified=None, public_modified_at=None, updated_at=stempel)
    OParlPaper.objects.filter(pk=vorlage.pk).update(oparl_modified=quelle, public_modified_at=None, updated_at=stempel)

    ausgabe = StringIO()
    call_command("modified_festschreiben", stdout=ausgabe)
    assert "oparl_files: 1 Zeilen ohne Zeitstempel" in ausgabe.getvalue()
    # Mit Zeitstempel der Quelle zählt die Vorlage nicht
    assert "oparl_papers: 0 Zeilen ohne Zeitstempel" in ausgabe.getvalue()
    assert OParlFile.objects.get(pk=datei.pk).public_modified_at is None, "Probelauf ändert nichts"

    call_command("modified_festschreiben", "--ausfuehren", "--stapel", "1", "--pause", "0", stdout=StringIO())
    geschrieben = OParlFile.objects.get(pk=datei.pk)
    assert (geschrieben.public_modified_at, geschrieben.oparl_modified) == (stempel, None)
    assert OParlPaper.objects.get(pk=vorlage.pk).public_modified_at is None
    # Die Ausgabe nennt dasselbe modified wie vorher; spätere Arbeiten an der Zeile verschieben es nicht mehr
    assert bestand_mapping._timestamps(geschrieben)["modified"] == "2026-11-01T12:00:00+00:00"
    OParlFile.objects.filter(pk=datei.pk).update(updated_at=stempel + timedelta(days=1))
    assert bestand_mapping._timestamps(OParlFile.objects.get(pk=datei.pk))["modified"] == "2026-11-01T12:00:00+00:00"
    assert bestand_mapping._timestamps(OParlPaper.objects.get(pk=vorlage.pk))["modified"] == "2026-10-01T12:00:00+00:00"


def test_suchindex_uebergeht_meldungen_eigener_angaben(bestand: dict[str, Any]) -> None:
    """Zusammenfassung und Antragsteller stehen in keinem Dokument des Suchindex: kein Neubau (Last)."""
    from insight_search import abonnement

    vorlage = bestand["vorlage"]

    def meldung(*felder: str) -> Event:
        return Event(
            type="ris.paper.changed",
            aggregate_type="Paper",
            aggregate_id=vorlage.pk,
            visibility="oeffentlich",
            payload={"paper": str(vorlage.pk), "changed": list(felder)},
        )

    assert not abonnement.relevant(meldung(*anreicherung.SUMMARY_FIELDS))
    assert not abonnement.relevant(meldung(*anreicherung.ORIGINATOR_FIELDS))
    assert abonnement.relevant(meldung("name", "mandari_summary"))
