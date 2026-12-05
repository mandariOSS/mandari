# SPDX-License-Identifier: AGPL-3.0-or-later
"""Admin-Listen sortieren nie nach Geheimtext (verschlüsselte Felder, #1695)."""

from __future__ import annotations

import pytest
from django.contrib import admin
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory

from apps.common.admin_mixins import GeheimtextSucheMixin, geheimer_suchpfad, sortierpfad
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


#: Admins mit eigener Suche in verschlüsselten Feldern (Konto: Blind-Index der Adresse, exakter Treffer)
EIGENE_SUCHE = {"UserAdmin"}


@pytest.mark.django_db
def test_keine_admin_suche_im_geheimtext() -> None:
    """Verschlüsselte Suchfelder (auch aus Bibliotheken, etwa ``user__email``) sucht nur der Speicher (#1695)."""
    anfrage = RequestFactory().get("/admin/")
    anfrage.user = AnonymousUser()
    funde = []
    for model, model_admin in admin.site._registry.items():
        geheim = [f for f in model_admin.get_search_fields(anfrage) or () if geheimer_suchpfad(model, f)]
        name = type(model_admin).__name__
        if geheim and not isinstance(model_admin, GeheimtextSucheMixin) and name not in EIGENE_SUCHE:
            funde.append(f"{name}: {geheim}")
    assert not funde, "GeheimtextSucheMixin einhängen: " + "; ".join(funde)


def test_suchpfade_mit_praefix_lookup_und_beziehung() -> None:
    from apps.accounts.models import User
    from insight_core.models import Bookmark

    assert geheimer_suchpfad(User, "email") == "email"
    assert geheimer_suchpfad(User, "^email") == "email"
    assert geheimer_suchpfad(User, "email__iexact") == "email"
    assert geheimer_suchpfad(Bookmark, "user__email") == "user__email"
    assert geheimer_suchpfad(Bookmark, "entity_id") is None
    assert geheimer_suchpfad(Bookmark, "user__gibt_es_nicht") is None


def test_pfade_ueber_beziehungen() -> None:
    from apps.tenants.models import Membership, Role

    assert pfad_verschluesselt(Role, "name")
    assert pfad_verschluesselt(Role, "-name")
    assert not pfad_verschluesselt(Role, "priority")
    assert not pfad_verschluesselt(Membership, "organization__slug")
    assert not pfad_verschluesselt(Role, "gibt_es_nicht")
