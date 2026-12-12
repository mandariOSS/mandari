# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Emoji-Vergleich zweier Mitglieder im Browser (Issue #1697): SAS-Verifizierung der Matrix-Krypto, echte Kryptografie
der Bibliothek in zwei Browserkontexten.

Anna und Ben richten die Verschlüsselung ein und öffnen beide die Seite „Ende-zu-Ende-Verschlüsselung“.

1. Anna startet den Vergleich bei Ben, Ben nimmt an, beide sehen dieselben sieben Symbole. Ben wählt „Stimmen nicht
   überein“: Beide erfahren es, niemand ist bestätigt.
2. Zweiter Versuch: Beide bestätigen. Danach ist die Identität der jeweils anderen Person bestätigt, auch nach dem
   Neuladen (die Signatur mit dem eigenen Nutzer-Signierschlüssel liegt beim Schlüsseldienst).
"""

from __future__ import annotations

from typing import Any

import pytest
from playwright.sync_api import expect

from apps.work.e2e import dienste
from tests_e2e.conftest import wait_for_bundle
from tests_e2e.test_e2e_kommentare import PASSWORT, _einrichten, _mitglied, _seite

pytestmark = pytest.mark.django_db(transaction=True)

ANNA = "Anna Beispiel"
BEN = "Ben Beispiel"


def _stand(page: Any, name: str) -> Any:
    """Spalte „Stand“ der Zeile eines Mitglieds in „Wer mitlesen kann“."""
    return page.locator(f'[data-e2e-mitglied="{name}"] td').nth(1)


def _neu_laden(page: Any) -> None:
    page.reload()
    wait_for_bundle(page)
    expect(page.locator("[data-e2e-nummer]")).not_to_be_empty(timeout=30000)


def _anfragen_und_annehmen(seite_anna: Any, seite_ben: Any) -> list[str]:
    """Anna fragt an, Ben nimmt an; beide sehen dieselben Symbole (zurück: die Namen bei Anna)."""
    seite_anna.locator(f'[data-e2e-mitglied="{BEN}"]').get_by_role("button", name="Emojis vergleichen").click()
    expect(seite_anna.locator("[data-e2e-vergleich]")).to_contain_text(f"Warten auf {BEN}", timeout=60000)
    vergleich_ben = seite_ben.locator("[data-e2e-vergleich]")
    expect(vergleich_ben).to_contain_text(f"{ANNA} möchte Emojis mit Ihnen vergleichen", timeout=60000)
    vergleich_ben.get_by_role("button", name="Annehmen").click()
    namen_anna = seite_anna.locator("[data-e2e-symbole] [data-e2e-symbolname]")
    namen_ben = seite_ben.locator("[data-e2e-symbole] [data-e2e-symbolname]")
    expect(namen_anna).to_have_count(7, timeout=60000)
    expect(namen_ben).to_have_count(7, timeout=60000)
    symbole = namen_anna.all_inner_texts()
    assert symbole == namen_ben.all_inner_texts()
    assert all(symbole)
    return symbole


def test_emojis_vergleichen(new_context: Any, live_server: Any, org: Any, make_member: Any) -> None:
    dienste.setze_aktiv(org, True)
    anna = _mitglied(org, make_member, "Anna")
    ben = _mitglied(org, make_member, "Ben")
    seite_anna = _seite(new_context, live_server, anna.user.email, PASSWORT)
    _einrichten(seite_anna, live_server, org)
    seite_ben = _seite(new_context, live_server, ben.user.email, PASSWORT)
    _einrichten(seite_ben, live_server, org)
    # Ben hat sich nach Anna eingerichtet: Annas Seite kennt ihn erst nach dem Neuladen
    _neu_laden(seite_anna)
    expect(_stand(seite_anna, BEN)).to_have_text("nicht bestätigt", timeout=60000)
    expect(_stand(seite_ben, ANNA)).to_have_text("nicht bestätigt")

    # 1. Ben sieht andere Symbole: Beide erfahren es, niemand ist bestätigt
    _anfragen_und_annehmen(seite_anna, seite_ben)
    seite_ben.locator("[data-e2e-vergleich]").get_by_role("button", name="Stimmen nicht überein").click()
    expect(seite_ben.locator("[data-e2e-seite] > [role=alert]")).to_contain_text("Die Symbole stimmten nicht überein")
    expect(seite_anna.locator("[data-e2e-seite] > [role=alert]")).to_contain_text(
        "Die Symbole stimmten nicht überein", timeout=60000
    )
    expect(seite_anna.locator("[data-e2e-vergleich]")).to_have_count(0)
    expect(_stand(seite_anna, BEN)).to_have_text("nicht bestätigt")
    expect(_stand(seite_ben, ANNA)).to_have_text("nicht bestätigt")

    # 2. Dieselben Symbole, beide bestätigen
    _anfragen_und_annehmen(seite_anna, seite_ben)
    seite_anna.locator("[data-e2e-vergleich]").get_by_role("button", name="Stimmen überein").click()
    expect(seite_anna.locator("[data-e2e-vergleich]")).to_contain_text(f"Warten, bis {BEN} ebenfalls bestätigt")
    seite_ben.locator("[data-e2e-vergleich]").get_by_role("button", name="Stimmen überein").click()
    expect(seite_ben.locator("[data-e2e-seite] > [role=status]")).to_contain_text(
        f"{ANNA} ist bestätigt", timeout=60000
    )
    expect(seite_anna.locator("[data-e2e-seite] > [role=status]")).to_contain_text(
        f"{BEN} ist bestätigt", timeout=60000
    )
    expect(_stand(seite_anna, BEN)).to_have_text("bestätigt")
    expect(_stand(seite_ben, ANNA)).to_have_text("bestätigt")

    # Bleibt nach dem Neuladen: Die Signatur liegt beim Schlüsseldienst, nicht nur im Speicher der Seite
    for seite, name in ((seite_anna, BEN), (seite_ben, ANNA)):
        _neu_laden(seite)
        expect(_stand(seite, name)).to_have_text("bestätigt", timeout=60000)
