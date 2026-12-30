# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bestand für die Tests der Mandatsrechte (Issue #761): eine Stadt mit Gremien aller Art und einer Mitgliedsgemeinde."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, cast

from django.utils import timezone

from apps.common.tests.factories import UserFactory
from apps.session.models import (
    SessionAgendaItem,
    SessionBody,
    SessionFile,
    SessionMeeting,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPaper,
    SessionPerson,
    SessionStateProfile,
    SessionTenant,
)

#: Gremien der Stadt: Name → (Typ, Ausschussart)
GREMIEN = {
    "rat": ("council", ""),
    "haupt": ("committee", "main"),
    "bau": ("committee", ""),
    "umwelt": ("committee", "ordinary"),
    "jugend": ("committee", "special"),
    "ortsrat": ("local_council", ""),
    "beirat": ("advisory", ""),
    "fraktion": ("faction", ""),
    "amt": ("department", ""),
    # Mitgliedsgemeinde im selben Mandanten
    "rat2": ("council", ""),
    "bau2": ("committee", ""),
}


@dataclass
class Bestand:
    """Je Gremium eine geladene Sitzung mit nichtöffentlichem TOP, Vorlage und Anlage."""

    tenant: SessionTenant
    gremien: dict[str, SessionOrganization] = field(default_factory=dict)
    sitzungen: dict[str, SessionMeeting] = field(default_factory=dict)
    tops: dict[str, SessionAgendaItem] = field(default_factory=dict)
    vorlagen: dict[str, SessionPaper] = field(default_factory=dict)
    dateien: dict[str, SessionFile] = field(default_factory=dict)

    def person(self, **besetzungen: str) -> SessionPerson:
        """Person mit Konto und den Funktionen je Gremium."""
        person = SessionPerson.objects.create(
            tenant=self.tenant, given_name="Ada", family_name=uuid.uuid4().hex[:6], account=cast(Any, UserFactory)()
        )
        for gremium, rolle in besetzungen.items():
            self.besetzen(person, gremium, rolle)
        return person

    def besetzen(self, person: SessionPerson, gremium: str, rolle: str = "member", **werte: Any) -> Any:
        werte.setdefault("start_date", timezone.localdate() - timedelta(days=400))
        return SessionOrganizationMembership.objects.create(
            organization=self.gremien[gremium], person=person, role=rolle, **werte
        )

    def koerperschaft(self, **werte: Any) -> None:
        SessionBody.objects.filter(tenant=self.tenant, is_default=True).update(**werte)

    def sitzung(self, name: str, gremium: str, tag: date, **werte: Any) -> None:
        werte.setdefault("is_public", False)
        werte.setdefault("invitation_sent_at", timezone.now() - timedelta(days=1))
        beginn = timezone.make_aware(datetime.combine(tag, time(18)))
        sitzung = SessionMeeting.objects.create(
            tenant=self.tenant, organization=self.gremien[gremium], name=name, start=beginn, **werte
        )
        vorlage = SessionPaper.objects.create(
            tenant=self.tenant,
            reference=f"V/{name}",
            name=f"Vorlage {name}",
            status="approved",
            is_public=False,
            body=self.gremien[gremium].body,
        )
        top = SessionAgendaItem.objects.create(
            meeting=sitzung, number="N 1", order=1, name=f"TOP {name}", is_public=False, paper=vorlage
        )
        self.sitzungen[name], self.tops[name], self.vorlagen[name] = sitzung, top, vorlage
        self.dateien[name] = SessionFile.objects.create(
            tenant=self.tenant, name=f"Anlage {name}", paper=vorlage, is_public=False, size=1
        )


def stadt() -> Bestand:
    """Stadt in Niedersachsen mit je einer geladenen Sitzung je Gremium."""
    profil, _ = SessionStateProfile.objects.get_or_create(
        code="NI", defaults={"name": "Niedersachsen", "as_of": timezone.localdate()}
    )
    tenant = SessionTenant.objects.create(name="Stadt Mandat", slug="stadt-mandat", state_profile=profil)
    bestand = Bestand(tenant=tenant)
    gemeinde = SessionBody.objects.create(tenant=tenant, name="Mitgliedsgemeinde", slug="gemeinde")
    for name, (typ, art) in GREMIEN.items():
        bestand.gremien[name] = SessionOrganization.objects.create(
            tenant=tenant,
            name=name,
            organization_type=typ,
            committee_kind=art,
            **({"body": gemeinde} if name.endswith("2") else {}),
        )
    for name in GREMIEN:
        if name != "amt":
            bestand.sitzung(name, name, timezone.localdate() + timedelta(days=5))
    return bestand
