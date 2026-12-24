# SPDX-License-Identifier: AGPL-3.0-or-later
"""
``manage.py doctor`` (Issue #964): prüft Konfiguration und Integrationen, ohne etwas zu ändern.

- ``kern``: Befund, Register, Lauf mit Zeitgrenze, zweites Netz gegen Geheimnisse in der Ausgabe.
- ``umgebung``: Pflichtvariablen, Abgleich mit der ``.env``, erzwungene Content-Security-Policy.
- ``version``: automatische Updates eingerichtet, Installation auf dem Stand.
- ``dienste``: Datenbank, Cache, Mailversand, Aufgaben-Backend, Worker.
- ``schalter``: Widersprüche zwischen den Umschaltern der Datendrehscheibe (auch als ``check --deploy``).
- ``ki``: KI-Anbieter (Modellliste, ohne Kosten).

Weitere Prüfungen bringt jede App in ihrem Modul ``doctor`` mit (``insight_core/doctor.py``: Objektspeicher,
Texterkennung, Geodienste; ``insight_search/doctor.py``: Suchindex; ``insight_sync/doctor.py``: Ingestor); das
Register lädt sie wie die Zeitpläne aus ``schedules.py``. So bleibt die Schichtung gewahrt: Die Plattform kennt
die Dokumentablage nicht. Eine neue Prüfung:

    from apps.common.doctor import Befund, Kontext, ok, pruefung, uebersprungen

    @pruefung("name", "Titel in der Ausgabe", rang=70)
    def pruefe_etwas(kontext: Kontext) -> Befund:
        ...

Regeln für jede Prüfung: nur lesen; was nicht eingestellt ist, ist ``uebersprungen``; Verbindungen bekommen
``kontext.zeitgrenze``; Meldungen sind feste Texte ohne den Text fremder Ausnahmen und ohne Zugangsdaten.
"""

from .kern import (
    ZEITGRENZE,
    Befund,
    Ergebnis,
    Kontext,
    Pruefung,
    Status,
    ausfuehren,
    fehler,
    gesamtstatus,
    ok,
    pruefung,
    registrierte,
    uebersprungen,
    warnung,
)

__all__ = [
    "ZEITGRENZE",
    "Befund",
    "Ergebnis",
    "Kontext",
    "Pruefung",
    "Status",
    "ausfuehren",
    "fehler",
    "gesamtstatus",
    "ok",
    "pruefung",
    "registrierte",
    "uebersprungen",
    "warnung",
]

# Die eigenen Prüfungen der Plattform; der Import trägt sie ins Register ein
from . import dienste, ki, schalter, umgebung, version  # noqa: E402, F401
