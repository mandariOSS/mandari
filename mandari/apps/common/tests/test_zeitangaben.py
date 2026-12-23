# SPDX-License-Identifier: AGPL-3.0-or-later
"""Relative Zeitangaben auf Deutsch (#1789): Ersatz für ``naturaltime`` mit „1 Tage, 4 Stunden her“."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from django.template import Context, Template

from apps.common.templatetags.zeitangaben import relativzeit, relativzeit_text, zeitpunkt_kurz, zeitpunkt_kurz_text

JETZT = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def _text(abstand: timedelta) -> str:
    """Text für einen Zeitpunkt ``abstand`` vor ``JETZT``, mit normalen Leerzeichen zum Vergleichen."""
    return relativzeit_text(JETZT - abstand, JETZT).replace("\xa0", " ")


@pytest.mark.parametrize(
    ("abstand", "erwartet"),
    [
        (timedelta(seconds=0), "gerade eben"),
        (timedelta(seconds=59), "gerade eben"),
        (timedelta(minutes=1), "vor 1 Minute"),
        (timedelta(minutes=5, seconds=30), "vor 5 Minuten"),
        (timedelta(hours=1), "vor 1 Stunde"),
        (timedelta(hours=4, minutes=59), "vor 4 Stunden"),
        (timedelta(hours=23, minutes=59), "vor 23 Stunden"),
        (timedelta(days=1), "vor 1 Tag"),
        (timedelta(days=1, hours=4), "vor 1 Tag, 4 Stunden"),
        (timedelta(days=1, hours=1), "vor 1 Tag, 1 Stunde"),
        (timedelta(days=2, hours=4, minutes=30), "vor 2 Tagen, 4 Stunden"),
        (timedelta(days=7), "vor 1 Woche"),
        (timedelta(days=17), "vor 2 Wochen, 3 Tagen"),
        (timedelta(days=8, minutes=5), "vor 1 Woche, 1 Tag"),
        (timedelta(days=30), "vor 4 Wochen, 2 Tagen"),
        (timedelta(days=31), "vor 1 Monat"),
        (timedelta(days=75), "vor 2 Monaten, 2 Wochen"),
        (timedelta(days=364), "vor 11 Monaten, 4 Wochen"),
        (timedelta(days=365), "vor 1 Jahr"),
        (timedelta(days=365 + 5), "vor 1 Jahr"),
        (timedelta(days=727), "vor 1 Jahr, 11 Monaten"),
        (timedelta(days=2 * 365 + 61), "vor 2 Jahren, 2 Monaten"),
    ],
)
def test_vergangenheit_im_dativ(abstand: timedelta, erwartet: str) -> None:
    """Nach „vor“ immer Dativ, Singular bei 1; nie „her“, nie „1 Tage“, nur benachbarte Einheiten."""
    assert _text(abstand) == erwartet


def test_zweite_einheit_erreicht_nie_die_erste() -> None:
    """Nie „1 Jahr, 12 Monaten“ oder „1 Tag, 24 Stunden“: Der Rest bleibt unter der größeren Einheit."""
    for tage in range(1, 4 * 365):
        for stunden in (0, 23):
            text = _text(timedelta(days=tage, hours=stunden))
            assert "12 Monaten" not in text and "24 Stunden" not in text and "7 Tagen" not in text, text


@pytest.mark.parametrize(
    ("abstand", "erwartet"),
    [
        (timedelta(seconds=30), "gleich"),
        (timedelta(minutes=10), "in 10 Minuten"),
        (timedelta(hours=1), "in 1 Stunde"),
        (timedelta(days=2, hours=3), "in 2 Tagen, 3 Stunden"),
    ],
)
def test_zukunft(abstand: timedelta, erwartet: str) -> None:
    """Zeitpunkte nach ``jetzt`` stehen mit „in“."""
    assert relativzeit_text(JETZT + abstand, JETZT).replace("\xa0", " ") == erwartet


def test_zahl_und_einheit_brechen_nicht_um() -> None:
    """Zwischen Zahl und Einheit steht ein geschütztes Leerzeichen wie bei Djangos ``timesince``."""
    assert relativzeit_text(JETZT - timedelta(days=1, hours=4), JETZT) == "vor 1\xa0Tag, 4\xa0Stunden"


def test_naive_und_zeitzonenbewusste_werte_ohne_jetzt() -> None:
    """Ohne ``jetzt`` vergleicht der Filter mit der passenden Uhr, naive Werte also ohne Zeitzone."""
    assert relativzeit(datetime.now(UTC) - timedelta(hours=3)) == "vor 3\xa0Stunden"
    assert relativzeit(datetime.now() - timedelta(minutes=10)) == "vor 10\xa0Minuten"  # noqa: DTZ005


def test_andere_werte_bleiben() -> None:
    """Reine Daten gibt der Filter unverändert zurück, leere Werte als leeren Text."""
    tag = date(2026, 12, 3)
    assert relativzeit(tag) is tag
    assert relativzeit(None) == ""
    assert relativzeit("") == ""


def test_filter_in_vorlage() -> None:
    """``{% load zeitangaben %}`` stellt den Filter bereit."""
    vorlage = Template("{% load zeitangaben %}{{ wert|relativzeit }}")
    gerendert = vorlage.render(Context({"wert": datetime.now(UTC) - timedelta(days=1, hours=4, minutes=5)}))
    assert gerendert.replace("\xa0", " ") == "vor 1 Tag, 4 Stunden"


@pytest.mark.parametrize(
    ("abstand", "erwartet"),
    [
        (timedelta(minutes=12), "vor 12 Minuten"),
        # JETZT ist 13:00 Uhr in Deutschland; bis zu einem Tag zählt der Abstand, auch über Mitternacht
        (timedelta(hours=23), "vor 23 Stunden"),
        (timedelta(days=1, hours=2), "gestern, 11:00 Uhr"),
        (timedelta(days=2), "01.12., 13:00 Uhr"),
        (timedelta(days=400), "29.10.2025"),
    ],
)
def test_zeitpunkt_kurz(abstand: timedelta, erwartet: str) -> None:
    """In Listen steht ab einem Tag der Zeitpunkt statt eines Abstands (Issue #1987)."""
    assert zeitpunkt_kurz_text(JETZT - abstand, JETZT).replace("\xa0", " ") == erwartet


@pytest.mark.parametrize("tag", [datetime(2026, 10, 25, tzinfo=UTC), datetime(2026, 3, 29, tzinfo=UTC)])
def test_zeitpunkt_kurz_zaehlt_die_zeitumstellung_nicht_mit(tag: datetime) -> None:
    """Zwischen 00:30 und 01:30 Uhr UTC stellt Deutschland die Uhr um: vergangen ist trotzdem eine Stunde."""
    wert, jetzt = tag + timedelta(minutes=30), tag + timedelta(minutes=90)
    assert zeitpunkt_kurz_text(wert, jetzt) == "vor 1\xa0Stunde"


def test_zeitpunkt_kurz_ohne_wert() -> None:
    assert zeitpunkt_kurz(None) == ""
