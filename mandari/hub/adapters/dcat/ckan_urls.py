# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Routen der CKAN-kompatiblen Lese-Endpunkte (eingebunden unter ``/data/ckan/``, Namensraum ``ckan``,
``hub.adapters.dcat.ckan``): die Action-API mit und ohne Fassung in der Adresse, wie CKAN sie anbietet.
"""

from django.urls import path

from hub.adapters.dcat import ckan

app_name = "ckan"

urlpatterns = [
    path("api/3/action/<str:aktion>", ckan.action_view, name="action"),
    path("api/action/<str:aktion>", ckan.action_view, name="action_ohne_fassung"),
]
