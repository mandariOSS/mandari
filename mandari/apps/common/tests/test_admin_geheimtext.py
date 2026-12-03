# SPDX-License-Identifier: AGPL-3.0-or-later
"""Admin-Listen sortieren nie nach Geheimtext (verschlüsselte Felder, #1695)."""

from __future__ import annotations

import pytest
from django.contrib import admin
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory

from apps.common.admin_mixins import sortierpfad
from apps.common.feldverschluesselung import pfad_verschluesselt


@pytest.mark.django_db
def test_keine_admin_liste_sortiert_nach_geheimtext() -> None:
    anfrage = RequestFactory().get("/admin/")
    anfrage.user = AnonymousUser()
    funde = []
    for model, model_admin in admin.site._registry.items():
        for spalte in model_admin.get_sortable_by(anfrage):
            pfad = sortierpfad(model_admin, spalte)
            if pfad and pfad_verschluesselt(model, pfad):
                funde.append(f"{type(model_admin).__name__}: Spalte {spalte}")
        for ordnung in model_admin.get_ordering(anfrage) or ():
            if isinstance(ordnung, str) and pfad_verschluesselt(model, ordnung):
                funde.append(f"{type(model_admin).__name__}: ordering {ordnung}")
    assert not funde, "GeheimtextNichtSortierbarMixin bzw. ordering anpassen: " + "; ".join(funde)


def test_pfade_ueber_beziehungen() -> None:
    from apps.tenants.models import Membership, Role

    assert pfad_verschluesselt(Role, "name")
    assert pfad_verschluesselt(Role, "-name")
    assert not pfad_verschluesselt(Role, "priority")
    assert not pfad_verschluesselt(Membership, "organization__slug")
    assert not pfad_verschluesselt(Role, "gibt_es_nicht")
