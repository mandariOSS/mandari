# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vektorsuche gegen PostgreSQL mit pgvector (Issue #1694): Einrichtung, Schreiben, Suche mit Sichtbarkeit und Filtern.

Läuft nur, wenn die Datenbank die Erweiterung ``vector`` anbietet (CI-Job „Vektorsuche mit pgvector“ mit dem Image
``deploy/postgres``); sonst übersprungen.
"""

from __future__ import annotations

import math
import random
import uuid
from collections.abc import Sequence
from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command
from django.db import connection

from insight_search.models import Abschnitt
from insight_search.vektor import einbettung, projektion, speicher

KOMMUNE_A = uuid.uuid4()
KOMMUNE_B = uuid.uuid4()
ORGANISATION = uuid.uuid4()


def _pgvector() -> bool:
    if connection.vendor != "postgresql":
        return False
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'")
        return cursor.fetchone() is not None


pytestmark = [pytest.mark.django_db]


@pytest.fixture(autouse=True)
def nur_mit_pgvector(db: Any) -> None:
    if not _pgvector():
        pytest.skip("braucht PostgreSQL mit pgvector (CI-Job Vektorsuche mit pgvector)")
    speicher.vergessen()


def _vektor(seed: int, *, nahe: Sequence[float] | None = None, rauschen: float = 0.0) -> list[float]:
    zufall = random.Random(seed)
    werte = [zufall.gauss(0, 1) for _ in range(1024)]
    if nahe is not None:
        werte = [n + rauschen * w / 32 for n, w in zip(nahe, werte, strict=True)]  # Rauschen der Länge ~rauschen
    laenge = math.sqrt(sum(w * w for w in werte))
    return [w / laenge for w in werte]


def _abschnitt(art: str = "vorgang", **angaben: Any) -> Abschnitt:
    werte: dict[str, Any] = {
        "art": art,
        "objekt_id": uuid.uuid4(),
        "nummer": 0,
        "body_id": KOMMUNE_A,
        "pruefsumme": b"0" * 16,
        **angaben,
    }
    if art == "vorgang" and "vorgang_id" not in angaben:
        werte["vorgang_id"] = werte["objekt_id"]
    return Abschnitt.objects.create(**werte)


def test_migration_hat_eingerichtet_und_einrichten_ist_wiederholbar() -> None:
    assert speicher.verfuegbar()
    with connection.cursor() as cursor:
        assert speicher.einrichten(cursor) == []
        cursor.execute("SELECT indexdef FROM pg_indexes WHERE indexname = %s", [speicher.INDEX])
        assert "hnsw" in cursor.fetchone()[0]


def test_suche_filtert_sichtbarkeit_kommune_art_und_vorgang_in_derselben_abfrage() -> None:
    ziel = _vektor(1)
    treffer = _abschnitt()
    nachbar = _abschnitt()
    fremde_kommune = _abschnitt(body_id=KOMMUNE_B)
    nur_organisation = _abschnitt(sichtbarkeit="organisation", organisation_id=ORGANISATION)
    sitzung = _abschnitt(art="sitzung", sitzung_id=uuid.uuid4())
    ausstehend = _abschnitt()  # ohne Vektor des aktuellen Modells: nie ein Treffer
    speicher.setze_vektoren(
        [
            (treffer.pk, _vektor(2, nahe=ziel, rauschen=0.05)),
            (nachbar.pk, _vektor(3, nahe=ziel, rauschen=0.6)),
            (fremde_kommune.pk, _vektor(4, nahe=ziel, rauschen=0.01)),
            (nur_organisation.pk, _vektor(5, nahe=ziel, rauschen=0.01)),
            (sitzung.pk, _vektor(6, nahe=ziel, rauschen=0.02)),
        ],
        "bge-m3",
    )
    speicher.setze_vektoren([(ausstehend.pk, _vektor(7, nahe=ziel, rauschen=0.01))], "")

    funde = speicher.suche(ziel, body_ids=[str(KOMMUNE_A)], arten=["vorgang"])

    assert [f.id for f in funde] == [treffer.pk, nachbar.pk]
    assert funde[0].abstand < funde[1].abstand
    assert funde[0].vorgang_id == treffer.vorgang_id
    # Mit Organisation: deren eigene Abschnitte dazu
    mit_org = speicher.suche(ziel, body_ids=[str(KOMMUNE_A)], organisation_id=ORGANISATION, arten=["vorgang"])
    assert nur_organisation.pk in [f.id for f in mit_org]
    # Alle Kommunen und Arten, ohne den Vorgang des Treffers
    alle = speicher.suche(ziel, ohne_vorgang=treffer.vorgang_id)
    assert {f.id for f in alle} == {nachbar.pk, fremde_kommune.pk, sitzung.pk}
    # Schwelle des Abstands
    assert [f.id for f in speicher.suche(ziel, body_ids=[str(KOMMUNE_A)], arten=["vorgang"], max_abstand=0.1)] == [
        treffer.pk
    ]


@pytest.mark.django_db(transaction=True)
def test_eigener_index_einer_kommune() -> None:
    """``vektorindex einrichten --kommune`` legt ihn einmal an; die Suche in der Kommune kann ihn nutzen."""
    ziel = _vektor(1)
    eigene, fremde = _abschnitt(), _abschnitt(body_id=KOMMUNE_B)
    speicher.setze_vektoren(
        [(eigene.pk, _vektor(2, nahe=ziel, rauschen=0.3)), (fremde.pk, _vektor(3, nahe=ziel, rauschen=0.01))], "bge-m3"
    )
    name = speicher.indexname(KOMMUNE_A)
    ausgabe = StringIO()
    try:
        call_command("vektorindex", "einrichten", kommune=[str(KOMMUNE_A)], stdout=ausgabe)
        call_command("vektorindex", "einrichten", kommune=[str(KOMMUNE_A)], stdout=ausgabe)
        assert "angelegt in" in ausgabe.getvalue() and "schon vorhanden" in ausgabe.getvalue()

        assert [f.id for f in speicher.suche(ziel, body_ids=[str(KOMMUNE_A)])] == [eigene.pk]
        with connection.cursor() as cursor:
            cursor.execute("SELECT indexdef FROM pg_indexes WHERE indexname = %s", [name])
            assert "hnsw" in (definition := cursor.fetchone()[0]) and str(KOMMUNE_A) in definition
            # Ohne die anderen Wege bleibt dem Planer nur der Index der Kommune: Er passt zur Bedingung der Suche
            cursor.execute("SET enable_seqscan = off")
            cursor.execute("SET enable_bitmapscan = off")
            cursor.execute(f"DROP INDEX {speicher.INDEX}")
            cursor.execute(
                f"EXPLAIN SELECT id FROM {speicher.TABELLE} WHERE body_id = %s::uuid "
                f"ORDER BY bits <~> binary_quantize(%s::halfvec)::bit(1024) LIMIT 400",
                [str(KOMMUNE_A), speicher.als_text(ziel)],
            )
            assert name in "\n".join(zeile[0] for zeile in cursor.fetchall())
    finally:
        with connection.cursor() as cursor:
            cursor.execute("RESET enable_seqscan")
            cursor.execute("RESET enable_bitmapscan")
            cursor.execute(f"DROP INDEX IF EXISTS {name}")
            speicher.einrichten(cursor)


def test_vektor_nur_zum_text_mit_derselben_pruefsumme() -> None:
    gleich = _abschnitt(pruefsumme=b"a" * 16)
    geaendert = _abschnitt(pruefsumme=b"b" * 16)

    geschrieben = speicher.setze_vektoren(
        [(gleich.pk, _vektor(20)), (geaendert.pk, _vektor(21))],
        "bge-m3",
        pruefsummen={gleich.pk: b"a" * 16, geaendert.pk: b"alt-alt-alt-alt-"},
    )

    assert geschrieben == 1
    assert Abschnitt.objects.get(pk=gleich.pk).modell == "bge-m3"
    assert Abschnitt.objects.get(pk=geaendert.pk).modell == ""


def test_schwerpunkt_und_kennzahlen() -> None:
    vorgang = uuid.uuid4()
    a = _abschnitt(vorgang_id=vorgang)
    b = _abschnitt(art="datei", vorgang_id=vorgang)
    speicher.setze_vektoren([(a.pk, _vektor(10)), (b.pk, _vektor(11))], "bge-m3")

    schwerpunkt = speicher.schwerpunkt_des_vorgangs(vorgang)

    assert schwerpunkt is not None and len(schwerpunkt) == 1024
    assert abs(sum(w * w for w in schwerpunkt) - 1) < 1e-3
    assert speicher.schwerpunkt_des_vorgangs(uuid.uuid4()) is None
    zahlen = speicher.kennzahlen()
    assert zahlen["verfuegbar"] is True
    assert zahlen["arten"]["vorgang"]["abschnitte"] >= 1
    assert zahlen["mb_gesamt"] >= 0


class _Dienst(einbettung.Einbettungsdienst):
    def einbetten(self, texte: Sequence[str], *, timeout: float | None = None) -> list[list[float]]:
        return [_vektor(len(t)) for t in texte]


def test_projektion_schreibt_vektoren_und_findet_sie() -> None:
    kennung = uuid.uuid4()
    dokument = {
        "body_id": str(KOMMUNE_A),
        "name": "Sichere Schulwege für den Fahrradverkehr",
        "reference": "V/0001/2026",
        "paper_type": "Beschlussvorlage",
        "date": "2026-02-01",
    }
    dienst = _Dienst(name="test", base_url="http://einbettung.invalid/v1", modell="bge-m3")

    bilanz = projektion.aktualisieren("papers", [(kennung, dokument, None)], dienst)

    assert bilanz.eingebettet == 1
    abschnitt = Abschnitt.objects.get(objekt_id=kennung)
    text = projektion.quelle("papers", kennung, dokument).teile[0][3]
    funde = speicher.suche(_vektor(len(text)), body_ids=[str(KOMMUNE_A)])
    assert funde[0].id == abschnitt.pk and funde[0].abstand < 0.01
