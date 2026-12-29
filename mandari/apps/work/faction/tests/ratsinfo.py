# SPDX-License-Identifier: AGPL-3.0-or-later
"""Kleines Ratsinformationssystem für Tests: Gremien, Sitzungen, Vorlagen und Beratungen wie aus einer OParl-Quelle."""

from __future__ import annotations

from datetime import timedelta

from django.utils import timezone

from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlMeeting,
    OParlOrganization,
    OParlPaper,
    OParlSource,
)

RIS = "https://ris.example.org"


class Ratsinfo:
    """Eine Kommune mit Gremien, Sitzungen und Vorlagen; Beratungen wie in OParl über Adressen verknüpft."""

    def __init__(self, kennung: str) -> None:
        self.basis = f"{RIS}/{kennung}"
        quelle = OParlSource.objects.create(name=f"RIS {kennung}", url=f"{self.basis}/system")
        self.body = OParlBody.objects.create(external_id=f"{self.basis}/body", source=quelle, name=f"Stadt {kennung}")
        self.nr = 0

    def _adresse(self, art: str) -> str:
        self.nr += 1
        return f"{self.basis}/{art}/{self.nr}"

    def gremium(self, name: str, art: str = "Ausschuss") -> OParlOrganization:
        return OParlOrganization.objects.create(
            external_id=self._adresse("organization"), body=self.body, name=name, organization_type=art
        )

    def sitzung(self, gremium: OParlOrganization, tage: float) -> OParlMeeting:
        meeting = OParlMeeting.objects.create(
            external_id=self._adresse("meeting"),
            body=self.body,
            name=gremium.name,
            start=timezone.now() + timedelta(days=tage),
        )
        meeting.organizations.add(gremium)
        return meeting

    def vorlage(self, name: str) -> OParlPaper:
        adresse = self._adresse("paper")
        return OParlPaper.objects.create(
            external_id=adresse,
            body=self.body,
            name=name,
            reference=f"V/{self.nr}",
            paper_type="Beschlussvorlage",
            date=timezone.localdate(),
        )

    def beraten(
        self,
        vorlage: OParlPaper,
        sitzung: OParlMeeting | None = None,
        *,
        gremium: OParlOrganization | None = None,
        oeffentlich: bool = True,
        mit_punkt: bool = True,
    ) -> OParlAgendaItem | None:
        """Beratung anlegen: mit Tagesordnungspunkt, nur mit Sitzung oder nur mit Gremium."""
        punkt = None
        if sitzung is not None and mit_punkt:
            punkt = OParlAgendaItem.objects.create(
                external_id=self._adresse("agenda"),
                meeting=sitzung,
                number=str(self.nr),
                name=vorlage.name,
                order=self.nr,
                public=oeffentlich,
            )
        OParlConsultation.objects.create(
            external_id=self._adresse("consultation"),
            body=self.body,
            paper=vorlage,
            meeting_external_id=sitzung.external_id if sitzung else "",
            agenda_item_external_id=punkt.external_id if punkt else "",
            raw_json={"organization": [gremium.external_id]} if gremium else {},
        )
        return punkt
