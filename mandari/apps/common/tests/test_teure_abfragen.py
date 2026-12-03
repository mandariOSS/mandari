# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Auswertung der teuersten Abfragen aus ``pg_stat_statements`` (Issue #1113, Teil 3): ``manage.py teure_abfragen``.

Die Rechnungen (Tabelle, Vergleich zweier Stände) prüfen die Tests mit festen Zahlen; den Befehl mit echtem
PostgreSQL nur in der CI (lokal meist SQLite). Dort ist die Bibliothek nicht vorgeladen, der Befehl muss das
verständlich melden.
"""

from __future__ import annotations

from datetime import UTC, datetime
from io import StringIO
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection

from apps.common import teure_abfragen
from apps.common.teure_abfragen import Abfrage, Stand


def _abfrage(queryid: int, aufrufe: int, gesamt_ms: float, text: str = "SELECT 1", gelesen: int = 0) -> Abfrage:
    return Abfrage(
        queryid=queryid,
        aufrufe=aufrufe,
        gesamt_ms=gesamt_ms,
        mittel_ms=gesamt_ms / aufrufe,
        zeilen=aufrufe,
        bloecke_treffer=100,
        bloecke_gelesen=gelesen,
        text=text,
    )


def _stand(*abfragen: Abfrage, seit: str | None = "2026-12-01T00:00:00+00:00", zeit: str = "2026-12-03") -> Stand:
    return Stand(zeitpunkt=zeit, datenbank="mandari", seit=seit, abfragen=list(abfragen))


def test_zeile_wird_normalisiert() -> None:
    a = Abfrage.aus_zeile((7, 4, 40.0, 10.0, 8, 90, 10, 'SELECT "x"\n   FROM  "t"\n WHERE id = $1'))
    assert a.text == 'SELECT "x" FROM "t" WHERE id = $1'
    assert a.trefferquote == 90.0
    assert Abfrage.aus_zeile((7, 1, 1.0, 1.0, 0, 0, 0, "SELECT 1")).trefferquote is None


def test_tabelle_mit_anteil_und_begrenzt() -> None:
    stand = _stand(_abfrage(1, 10, 3000.0, "SELECT a | b"), _abfrage(2, 1, 1000.0), _abfrage(3, 1, 0.5))
    text = teure_abfragen.tabelle(stand, anzahl=2)
    zeilen = [z for z in text.splitlines() if z.startswith("| ")]
    assert len(zeilen) == 3  # Kopf und zwei Abfragen
    assert zeilen[1].startswith("| 1 | 3,0 | 75,0 | 10 | 300,00 |")
    # Senkrechte Striche in der Abfrage zerbrechen die Tabelle nicht
    assert "SELECT a ¦ b" in zeilen[1]
    assert "gezählt seit 2026-12-01" in text


def test_vergleich_zeigt_den_zuwachs_im_zeitraum() -> None:
    alt = _stand(_abfrage(1, 100, 1000.0), _abfrage(2, 10, 10.0), zeit="vorher")
    neu = _stand(_abfrage(1, 150, 6000.0), _abfrage(2, 20, 20.0), _abfrage(3, 5, 50.0), zeit="nachher")
    veraenderungen, zurueckgesetzt = teure_abfragen.vergleichen(alt, neu)
    assert not zurueckgesetzt
    erste = veraenderungen[0]
    assert (erste.abfrage.queryid, erste.aufrufe, erste.gesamt_ms) == (1, 50, 5000.0)
    # vorher 10 ms im Mittel, im Zeitraum 100 ms: die Abfrage ist langsamer geworden
    assert (erste.mittel_vorher_ms, erste.mittel_ms) == (10.0, 100.0)
    neu_dazu = next(v for v in veraenderungen if v.abfrage.queryid == 3)
    assert neu_dazu.mittel_vorher_ms is None and neu_dazu.aufrufe == 5
    text = teure_abfragen.vergleichstabelle(alt, neu, anzahl=5)
    assert "| 1 | 5,0 | 50 | 10,00 | 100,00 | 1 |" in text and "| neu |" in text


@pytest.mark.parametrize("seit_neu", ["2026-12-02T00:00:00+00:00", "2026-12-01T00:00:00+00:00"])
def test_vergleich_nach_zuruecksetzen_nimmt_den_neuen_stand_allein(seit_neu: str) -> None:
    alt = _stand(_abfrage(1, 100, 1000.0))
    # Neuer Zeitpunkt des Zurücksetzens oder (ohne Angabe von PostgreSQL) weniger Aufrufe als vorher
    neu = _stand(_abfrage(1, 3 if seit_neu == alt.seit else 300, 30.0), seit=seit_neu)
    veraenderungen, zurueckgesetzt = teure_abfragen.vergleichen(alt, neu)
    assert zurueckgesetzt
    assert veraenderungen[0].gesamt_ms == 30.0
    assert "zurückgesetzt" in teure_abfragen.vergleichstabelle(alt, neu, anzahl=5)


def test_stand_als_json_und_zurueck(tmp_path: Path) -> None:
    stand = _stand(_abfrage(1, 2, 4.0, "SELECT ä"), seit=None)
    pfad = tmp_path / "stand.json"
    pfad.write_text(stand.als_json(), encoding="utf-8")
    assert Stand.aus_json(pfad) == stand


def test_sortierung_nur_aus_der_festen_liste() -> None:
    """Die Spalte kommt in das SQL; sie darf nie aus der Eingabe stammen."""
    assert set(teure_abfragen.SORTIERUNG.values()) <= {
        "total_exec_time",
        "mean_exec_time",
        "calls",
        "shared_blks_read",
    }
    with pytest.raises(KeyError):
        teure_abfragen.lesen(connection, "calls; DROP TABLE x", datetime.now(tz=UTC))


@pytest.mark.django_db
def test_befehl_ohne_postgres_oder_ohne_bibliothek_meldet_verstaendlich() -> None:
    with pytest.raises(CommandError) as fehler:
        call_command("teure_abfragen", stdout=StringIO(), stderr=StringIO())
    meldung = str(fehler.value)
    if connection.vendor == "postgresql":
        # In der CI ist die Bibliothek nicht vorgeladen (wie ein Server ohne die Einstellung)
        assert "shared_preload_libraries" in meldung
    else:
        assert "nur mit PostgreSQL" in meldung


def test_befehl_lehnt_unlesbaren_stand_ab(tmp_path: Path) -> None:
    kaputt = tmp_path / "kaputt.json"
    kaputt.write_text("{", encoding="utf-8")
    if connection.vendor != "postgresql":
        pytest.skip("Vergleich prüft der Befehl erst mit PostgreSQL")
    with pytest.raises(CommandError, match="nicht lesbar"):
        call_command("teure_abfragen", "--vergleich", str(kaputt), stdout=StringIO())
