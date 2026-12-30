# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gesamtexport über das Kundenkonto (Issue #1795): Provisioning-API v2 und befristeter Link auf das Paket."""

from django.urls import path, re_path

from . import bereitstellung

_BASIS = r"^api/provisioning/v2/(?P<bereich>work|session)/(?P<ref>[^/]+)/exports"

urlpatterns = [
    re_path(rf"{_BASIS}/?$", bereitstellung.ExportListeView.as_view(), name="provisioning_v2_exports"),
    re_path(
        rf"{_BASIS}/(?P<kennung>[0-9a-f]{{8}}(-[0-9a-f]{{4}}){{3}}-[0-9a-f]{{12}})/?$",
        bereitstellung.ExportDetailView.as_view(),
        name="provisioning_v2_export",
    ),
    path("exporte/<str:marke>/", bereitstellung.ExportAbrufView.as_view(), name="gesamtexport_abruf"),
]
