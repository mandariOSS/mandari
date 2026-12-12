# SPDX-License-Identifier: AGPL-3.0-or-later
"""
„Freigegeben“ setzt nur, wer „Anträge freigeben“ (``motions.approve``) hat.

Die Einreichung liest „Freigegeben“ und „Eingereicht“ als Freigabe (``ris_submission``). Ohne das Recht bringt
deshalb kein Statuswechsel ein Dokument in einen dieser Status, auch nicht über den Umweg „Bei der Verwaltung“ →
„Eingereicht“. Zwischen „Freigegeben“ und „Eingereicht“ bleibt der Wechsel frei, und das Menü „Ablauf“ bietet den
Schritt „Freigeben“ nur mit dem Recht an.
"""

from __future__ import annotations

from typing import Any

import pytest

from apps.work.befehle import antraege
from apps.work.motions import ablauf
from apps.work.motions.models import Motion

pytestmark = pytest.mark.django_db

OHNE_FREIGABE = ["motions.view", "motions.view_drafts", "motions.edit", "motions.edit_all", "motions.submit_to_ris"]


@pytest.fixture
def geschaeftsfuehrung(org: Any, make_member: Any) -> Any:
    return make_member(org, OHNE_FREIGABE, email="gf@example.org")


@pytest.fixture
def vorsitz(org: Any, make_member: Any) -> Any:
    return make_member(org, [*OHNE_FREIGABE, "motions.approve"], email="vorsitz@example.org")


def _dokument(org: Any, autor: Any, status: str) -> Motion:
    return Motion.objects.create(
        organization=org, author=autor, title="Radweg Hauptstraße", visibility="organization", status=status
    )


def _status(client: Any, motion: Motion, status: str) -> Any:
    return client.post(
        f"/work/{motion.organization.slug}/documents/{motion.id}/status/",
        {"status": status},
        headers={"x-requested-with": "XMLHttpRequest"},
    )


@pytest.mark.parametrize(("vorher", "ziel"), [("internal_review", "approved"), ("at_admin", "submitted")])
def test_ohne_freigaberecht_kein_freigegebener_status(
    org: Any, geschaeftsfuehrung: Any, client_for: Any, vorher: str, ziel: str
) -> None:
    motion = _dokument(org, geschaeftsfuehrung, vorher)

    antwort = _status(client_for(geschaeftsfuehrung.user), motion, ziel)

    assert antwort.status_code == 403
    assert antwort.json()["error"] == antraege.FREIGEBEN_NUR_MIT_RECHT
    motion.refresh_from_db()
    assert motion.status == vorher


def test_mit_freigaberecht_und_nach_der_freigabe_erlaubt(
    org: Any, geschaeftsfuehrung: Any, vorsitz: Any, client_for: Any
) -> None:
    motion = _dokument(org, geschaeftsfuehrung, "internal_review")

    assert _status(client_for(vorsitz.user), motion, "approved").status_code == 200
    # Nach der Freigabe reicht auch ein Mitglied ohne das Recht ein
    assert _status(client_for(geschaeftsfuehrung.user), motion, "submitted").status_code == 200
    motion.refresh_from_db()
    assert motion.status == "submitted"


def test_ungueltiger_uebergang_bleibt_ein_fehler_der_matrix(org: Any, geschaeftsfuehrung: Any, client_for: Any) -> None:
    motion = _dokument(org, geschaeftsfuehrung, "draft")

    antwort = _status(client_for(geschaeftsfuehrung.user), motion, "approved")

    assert antwort.status_code == 400


def test_ablauf_bietet_freigeben_nur_mit_recht(org: Any, geschaeftsfuehrung: Any) -> None:
    motion = _dokument(org, geschaeftsfuehrung, "internal_review")

    ohne = ablauf.ablauf_fuer(motion, approvals=[], offene_kommentare=0, darf_steuern=True, darf_freigeben=False)
    mit = ablauf.ablauf_fuer(motion, approvals=[], offene_kommentare=0, darf_steuern=True, darf_freigeben=True)

    assert ohne.aktion == ""
    assert mit.aktion == "freigeben"
