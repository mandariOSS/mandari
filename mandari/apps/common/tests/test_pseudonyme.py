# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pseudonyme vor der Weitergabe an einen KI-Dienst (apps/common/pseudonyme.py, Issue #2076, ASST.3.7)."""

from __future__ import annotations

import time

import pytest

from apps.common.pseudonyme import Pseudonyme


def _hin_und_zurueck(text: str, *namen: str, anreden: bool = True) -> str:
    pseudonyme = Pseudonyme(namen, anreden=anreden)
    verborgen = pseudonyme.verbergen([text])[0]
    assert pseudonyme.einsetzen(verborgen) == text, "die Antwort muss die ursprünglichen Angaben zurückbekommen"
    return verborgen


@pytest.mark.parametrize(
    ("text", "erwartet"),
    [
        ("Mail an anna.beispiel@example.org bitte.", "Mail an [E-Mail 1] bitte."),
        ("Tel. 0251 492-0123, mobil +49 170 1234567.", "Tel. [Telefon 1], mobil [Telefon 2]."),
        ("IBAN DE89 3704 0044 0532 0130 00.", "IBAN [IBAN 1]."),
        ("wohnhaft Lange Gasse 12a, 48143 Münster", "wohnhaft [Anschrift 1]"),
        ("Frau Dr. Anna Beispiel sagt", "Frau Dr. [Name 1] [Name 2] sagt"),
        ("Herrn Oberbürgermeister Beispiel bitten", "Herrn Oberbürgermeister [Name 1] bitten"),
        ("Hallo, mein Name ist Ömer Şahin-Beispiel.", "Hallo, mein Name ist [Name 1] [Name 2]."),
        ("Mit freundlichen Grüßen\nAnna Beispiel", "Mit freundlichen Grüßen\n[Name 1] [Name 2]"),
        ("Viele Grüße aus Hiltrup\n\nAnna Beispiel\n", "Viele Grüße aus Hiltrup\n\n[Name 1] [Name 2]\n"),
        ("gez. Beispiel", "gez. [Name 1]"),
        # einmal erkannt, überall verborgen, auch im Genitiv
        (
            "Frau Beispiel schrieb. Beispiels Hund, Beispiel selbst",
            "Frau [Name 1] schrieb. [Name 1]s Hund, [Name 1] selbst",
        ),
    ],
)
def test_erkannte_angaben_werden_platzhalter(text: str, erwartet: str) -> None:
    assert _hin_und_zurueck(text) == erwartet


@pytest.mark.parametrize(
    "text",
    [
        "Die Ampel an der Hammer Straße 120 kostet 1.250.000 Euro, also 10000000000 Cent.",
        "Vorlage V/0123/2026 vom 01.02.2026, Aktenzeichen 0123/2026, 48143 Münster",
        "Sehr geehrte Damen und Herren, liebe Kolleginnen und Kollegen",
        "Der Rat beauftragt die Verwaltung, § 12 Abs. 3 GO NRW zu beachten.",
        "Herr und Frau",
    ],
)
def test_sachangaben_bleiben_stehen(text: str) -> None:
    assert _hin_und_zurueck(text) == text


def test_bekannte_namen_und_gleiche_platzhalter_in_allen_nachrichten() -> None:
    pseudonyme = Pseudonyme(["Anna Beispiel", "Ben Muster", "Solo"])
    assert pseudonyme.verbergen(["Anna Beispiel fehlt.", "Was meint Beispiel?", "Ben kommt."]) == [
        "[Name 1] [Name 2] fehlt.",
        "Was meint [Name 2]?",
        "Ben kommt.",  # der volle Name „Ben Muster“ kommt nicht vor, „Ben“ allein sagt nichts
    ]


def test_ohne_anreden_bleibt_der_gegenstand_der_frage() -> None:
    text = "Was hat Herr Muster beantragt?\nViele Grüße\nAnna Beispiel"
    assert _hin_und_zurueck(text, anreden=False) == ("Was hat Herr Muster beantragt?\nViele Grüße\n[Name 1] [Name 2]")


def test_antwort_mit_veraenderten_und_erfundenen_platzhaltern() -> None:
    pseudonyme = Pseudonyme()
    assert not pseudonyme
    pseudonyme.verbergen(["Frau Beispiel"])
    assert pseudonyme
    assert pseudonyme.einsetzen("[name 1], [ Name  1 ] und [Name 7]") == "Beispiel, Beispiel und [Name 7]"


def test_platzhalter_die_schon_im_text_stehen_bleiben_unberuehrt() -> None:
    text = "Vorlage: [Name 1] einsetzen. Frau Beispiel"
    assert _hin_und_zurueck(text) == "Vorlage: [Name 1] einsetzen. Frau [Name 2]"


def test_lange_texte_bleiben_schnell() -> None:
    # Reguläre Ausdrücke geben die GIL nicht ab: Kein Muster darf mit der Länge entgleisen
    for baustein in ("A", "Aa ", "0", "0 ", "Grüße ", "Frau ", "a.", "DE12 ", "Herr Rat ", "x@", "12345 "):
        beginn = time.perf_counter()
        Pseudonyme(["Anna Beispiel"]).verbergen([baustein * (40_000 // len(baustein))])
        assert time.perf_counter() - beginn < 2, baustein
