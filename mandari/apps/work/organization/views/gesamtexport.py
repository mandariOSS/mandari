# SPDX-License-Identifier: AGPL-3.0-or-later
"""Einstellungen › Organisation › Gesamtexport (Issue #1795); Ablauf in ``hub/export/seite.py``."""

from __future__ import annotations

from typing import Any

from django.urls import reverse

from apps.common.mixins import WorkViewMixin
from apps.work import echtzeit
from apps.work.befehle import ausfuehren
from apps.work.befehle import gesamtexport as befehle
from hub.export.seite import GesamtexportDownload, GesamtexportSeite

from .. import gesamtexport
from ..models import Gesamtexport


class _Organisation:
    regeln = gesamtexport
    organization: Any
    membership: Any

    @property
    def mandant(self) -> Any:
        return self.organization

    def darf(self) -> bool:
        return gesamtexport.darf(self.membership)


class OrganizationFullExportView(_Organisation, WorkViewMixin, GesamtexportSeite):
    template_name = "work/organization/neu/gesamtexport.html"
    permission_required = befehle.RECHT
    anstossen = befehle.ANSTOSSEN
    loeschen = befehle.LOESCHEN
    nicht_erlaubt = befehle.NICHT_ERLAUBT

    def senden(self, befehl: str, inhalt: dict[str, Any]) -> Any:
        return ausfuehren(self.request, befehl, inhalt)

    def thema(self) -> str:
        return echtzeit.gesamtexport(self.organization.pk)

    def download_url(self, export: Any) -> str:
        kennungen = {"org_slug": self.organization.slug, "export_id": export.pk}
        return reverse("work:organization_full_export_download", kwargs=kennungen)


class OrganizationFullExportDownloadView(_Organisation, WorkViewMixin, GesamtexportDownload):
    permission_required = befehle.RECHT
    modell = Gesamtexport
