# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zufallsdaten für das Fuzzing (Issue #2076, Grundschutz++ TEST.3.1.9).

Gemeinsame Bausteine der Prüfungen in ``mandari/tests_fuzz`` und ``ingestor/tests_fuzz``. Zwei Arten von Eingaben:

- **Veränderte Vorlagen:** eine echte Datei (Seite eines Ratsinformationssystems, PDF, Word-Datei), an zufälligen
  Stellen gekürzt, vertauscht, verdoppelt oder mit störenden Bausteinen durchsetzt. Damit kommt die Eingabe tief in den
  Leser hinein; reine Zufallszeichen scheitern schon an der ersten Prüfung.
- **Zufällige Werte:** beliebige Texte und JSON-Werte an Stellen, an denen ein Leser einen bestimmten Typ erwartet.

Umfang über die Umgebung: ``FUZZ_BEISPIELE`` (Eingaben je Prüfung, Standard 200) und ``FUZZ_SEKUNDEN`` (Obergrenze je
Eingabe, Standard 5; darüber gilt die Eingabe als Fehler, weil sie einen Prozess blockieren könnte).
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from datetime import timedelta
from typing import Any, TypeVar

from hypothesis import HealthCheck, settings
from hypothesis import strategies as st

T = TypeVar("T", str, bytes)

#: Höchstens so viele Eingriffe je Vorlage; mehr zerstören die Struktur, dann prüft nur noch der erste Schritt
MAX_EINGRIFFE = 12

#: Zeichen und Zahlen, an denen Leser gern scheitern: leere und riesige Werte, Steuerzeichen, Ziffern anderer
#: Schriften (``str.isdigit`` ist dafür wahr, ``int`` nicht immer), Schreibrichtung, Sonderzeichen in Mustern
STOERTEXTE: tuple[str, ...] = (
    "",
    " ",
    "\x00",
    "\x1b[31m",
    "\ufeff",
    "\u202e",
    "\u00a0",
    "²",
    "٣",
    "𝟙",
    "-1",
    "0",
    "00.00.0000",
    "31.02.2026",
    "99:99",
    "9" * 400,
    "1e999",
    "NaN",
    "null",
    "%00",
    "%ZZ",
    "../" * 8,
    "((((((((((",
    "A" * 5000,
    " " * 5000,
    "\n" * 500,
)


def profil_laden() -> None:
    """Einstellungen für einen Lauf aus der Umgebung setzen (in ``conftest.py`` aufrufen)."""
    settings.register_profile(
        "mandari",
        max_examples=int(os.environ.get("FUZZ_BEISPIELE", "200")),
        deadline=timedelta(seconds=float(os.environ.get("FUZZ_SEKUNDEN", "5"))),
        # Große Vorlagen sind gewollt; ob eine Eingabe zu langsam ist, entscheidet ``deadline``
        suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large, HealthCheck.large_base_example],
        print_blob=True,
    )
    settings.load_profile("mandari")


@st.composite
def _veraendert(draw: st.DrawFn, vorlagen: Sequence[T], bausteine: Sequence[T], zufall: st.SearchStrategy[T]) -> T:
    daten = draw(st.sampled_from(vorlagen))
    for _ in range(draw(st.integers(0, MAX_EINGRIFFE))):
        von = draw(st.integers(0, len(daten)))
        bis = min(len(daten), von + draw(st.sampled_from((0, 1, 2, 5, 20, 100, 1000, 10000))))
        stueck = daten[von:bis]
        art = draw(st.sampled_from(("entfernen", "baustein", "zufall", "verdoppeln", "abschneiden", "versetzen")))
        if art == "entfernen":
            daten = daten[:von] + daten[bis:]
        elif art == "baustein":
            daten = daten[:von] + draw(st.sampled_from(bausteine)) + daten[bis:]
        elif art == "zufall":
            daten = daten[:von] + draw(zufall) + daten[bis:]
        elif art == "verdoppeln":
            daten = daten[:bis] + stueck * draw(st.integers(1, 5)) + daten[bis:]
        elif art == "abschneiden":
            daten = daten[:von]
        else:
            ziel = draw(st.integers(0, len(daten)))
            daten = daten[:ziel] + stueck + daten[ziel:]
    return daten


def veraenderter_text(vorlagen: Sequence[str], bausteine: Sequence[str] = ()) -> st.SearchStrategy[str]:
    """Eine der Vorlagen mit zufälligen Eingriffen; ``bausteine`` sind Stücke, die der Leser besonders behandelt."""
    return _veraendert(tuple(vorlagen), (*bausteine, *STOERTEXTE), st.text(max_size=40))


def veraenderte_datei(vorlagen: Sequence[bytes], bausteine: Sequence[bytes] = ()) -> st.SearchStrategy[bytes]:
    """Wie ``veraenderter_text`` für Dateien."""
    stoerung = (b"", b"\x00" * 16, b"\xff" * 16, b"9" * 400, b"\n" * 100)
    return _veraendert(tuple(vorlagen), (*bausteine, *stoerung), st.binary(max_size=40))


def texte(max_size: int = 60) -> st.SearchStrategy[str]:
    """Beliebiger Text, oft einer der störenden."""
    return st.one_of(st.sampled_from(STOERTEXTE), st.text(max_size=max_size))


def adressen() -> st.SearchStrategy[str]:
    """Webadressen, auch unzulässige (offene Klammer, Port ohne Zahl, fehlender Host)."""
    vorlagen = (
        "https://ris.example.org/oparl/v1/meeting/17?page=2&modified_since=2026-01-01T00%3A00%3A00Z#anfang",
        "http://[2001:db8::1]:8080/si0040.php?__cjahr=2026",
        "https://nutzer:geheim@ris.example.org:443/bi/to010.asp?SILFDNR=1",
        "/relativ/si0057.php?__ksinr=12",
    )
    bausteine = ("[", "]", "[::", ":", ":99999", ":x", "@", "//", "://", "?", "#", "&", "\\", "xn--", "ß.de", "\r\n")
    return veraenderter_text(vorlagen, bausteine)


def json_werte(max_leaves: int = 8) -> st.SearchStrategy[Any]:
    """Beliebiger Wert, wie ihn ``json.loads`` liefern kann (auch ``NaN``, das Python annimmt)."""
    einfach = st.one_of(st.none(), st.booleans(), st.integers(), st.floats(), texte())
    return st.recursive(
        einfach,
        lambda kinder: st.one_of(st.lists(kinder, max_size=4), st.dictionaries(texte(10), kinder, max_size=4)),
        max_leaves=max_leaves,
    )
