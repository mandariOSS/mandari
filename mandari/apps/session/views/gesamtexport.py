# SPDX-License-Identifier: AGPL-3.0-or-later
"""Einstellungen › Datenschutz und Zugänge › Gesamtexport (Issue #1795); Ablauf in ``hub/export/seite.py``."""

from __future__ import annotations

from typing import Any

from django.urls import reverse

from hub.export.seite import GesamtexportDownload, GesamtexportSeite

from .. import echtzeit
from ..befehle import ausfuehren
from ..befehle import gesamtexport as befehle
from ..models import SessionGesamtexport
from ..permissions import SessionPermissionChecker, SessionViewMixin
from ..services import gesamtexport_service


class _Mandant:
    regeln = gesamtexport_service
    session_tenant: Any
    session_user: Any

    @property
    def mandant(self) -> Any:
        return self.session_tenant

    @property
    def rechte(self) -> Any:
        return SessionPermissionChecker(self.session_user).permissions

    def darf(self) -> bool:
        return gesamtexport_service.darf(self.session_user, self.rechte)

    def alles_erlaubt(self, export: Any) -> bool:
        return not export.includes_audit_log or gesamtexport_service.mit_pruefprotokoll(self.rechte)


class FullExportView(_Mandant, SessionViewMixin, GesamtexportSeite):
    template_name = "session/neu/einstellungen/gesamtexport.html"
    permission_required = befehle.RECHT
    anstossen = befehle.ANSTOSSEN
    loeschen = befehle.LOESCHEN
    nicht_erlaubt = befehle.NICHT_ERLAUBT

    def senden(self, befehl: str, inhalt: dict[str, Any]) -> Any:
        return ausfuehren(self.request, befehl, inhalt)

    def thema(self) -> str:
        return echtzeit.gesamtexport(self.session_tenant.pk)

    def download_url(self, export: Any) -> str:
        kennungen = {"tenant_slug": self.session_tenant.slug, "export_id": export.pk}
        return reverse("session:full_export_download", kwargs=kennungen)

    def ohne_pruefprotokoll(self) -> bool:
        return not gesamtexport_service.mit_pruefprotokoll(self.rechte)


class FullExportDownloadView(_Mandant, SessionViewMixin, GesamtexportDownload):
    permission_required = befehle.RECHT
    modell = SessionGesamtexport
