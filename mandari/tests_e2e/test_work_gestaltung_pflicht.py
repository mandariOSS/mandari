# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abnahme von #951 in der CI: Jede Work-Seite im neuen Rahmen steht im neuen Erscheinungsbild.

Entspricht ``scripts/pruefe_work_design.py --schalter an --gestaltung-pflicht`` gegen die Demo im Testserver: Vorsitz
und Gast melden sich an und erkunden alle Work-Seiten über die sichtbaren Links (der Vorsitz sieht jede Seite außer
den Gastansichten). Jede Seite im neuen Rahmen muss ``data-gestaltung="neu"`` tragen; eine neue Seite, die ihr
bisheriges Markup im neuen Rahmen zeigt, fällt damit vor dem Merge auf statt erst bei der Sichtung.

Kurz gehalten für die CI (Issue #1113): eine Breite (1.280 px), Schalter nur an. Leerflächen, Überlauf und die
Handybreite prüft ``test_work_design_pruefung.py`` an weniger Seiten in allen Rollen; hier zählen nur Seiten ohne neue
Gestaltung und Serverfehler.
"""

from __future__ import annotations

from typing import Any

import pytest

from apps.common.demo_daten import DEMO_ORG_SLUG, DEMO_USERS
from apps.tenants.models import Organization
from apps.work.rahmen import neues_design
from tests_e2e.test_work_design_pruefung import PASSWORT, demo, skript

pytestmark = pytest.mark.django_db(transaction=True)

__all__ = ["demo"]  # Fixture aus test_work_design_pruefung.py (Demo aufbauen, Passwörter setzen)

#: Höchstens so viele Seiten je Rolle; erreicht eine Rolle die Grenze, wäre die Prüfung nicht vollständig
MAX_SEITEN = 200


@pytest.mark.usefixtures("demo")
def test_jede_seite_im_neuen_rahmen_ist_neu_gestaltet(browser: Any, live_server: Any) -> None:
    assert neues_design(Organization.objects.get(slug=DEMO_ORG_SLUG)) is True, "Die Demo hat den Schalter an"
    zugaenge = [skript.Zugang(rolle, DEMO_USERS[rolle]["email"], PASSWORT) for rolle in ("vorsitz", "gast")]
    laeufe = skript.pruefen(
        live_server.url,
        DEMO_ORG_SLUG,
        zugaenge,
        breiten=(1280,),
        max_seiten=MAX_SEITEN,
        browser=browser,
        protokoll=lambda _: None,
    )

    text, _ = skript.zusammenfassen(laeufe, gestaltung_pflicht=True)
    for lauf in laeufe:
        assert lauf.erreichbar, f"{lauf.rolle} erreicht keine Seite\n{text}"
        assert len(lauf.erreichbar) < MAX_SEITEN, f"{lauf.rolle} erreicht mehr Seiten, als der Test prüft"
        assert not [b for b in lauf.befunde if b.art in ("Serverfehler", "Anmeldung")], text
    vorsitz = next(lauf for lauf in laeufe if lauf.rolle == "vorsitz")
    assert len(vorsitz.neu_gestaltet) > 40, f"Der Vorsitz erreicht zu wenige Seiten im neuen Rahmen\n{text}"
    # Wie --gestaltung-pflicht: jedes Adressmuster im neuen Rahmen ohne neue Gestaltung ist ein Fehler
    assert skript.ohne_neue_gestaltung(laeufe) == [], text
