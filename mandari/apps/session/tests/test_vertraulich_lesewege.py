# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vertrauliches auf keinem Leseweg (Issue #774): Ruft **jede** lesbare Adresse von Session auf, in die eine Vorlage, ein
TOP, eine Sitzung oder eine Anlage passt, einmal als Administration mit allen Rechten, aber ohne Benennung, einmal als
benannte Person mit denselben Rechten.

- Ohne Benennung steht in keiner Antwort (HTML, JSON, CSV, PDF, ZIP) etwas aus der vertraulichen Unterlage.
- Gegenprobe: Die benannte Person findet sie auf den Seiten in ``ZEIGT``. Fehlte dort der Inhalt, wäre der erste Teil
  ohne Aussage.

Eine neue Seite ist damit ohne weiteres Zutun geprüft. Schreibwege und Mails prüfen die Tests ihrer Dienste.
"""

from __future__ import annotations

import io
import re
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import pytest
from django.core.files.base import ContentFile
from django.http import HttpResponse
from django.test import Client
from django.urls import NoReverseMatch, URLPattern, URLResolver, get_resolver, reverse
from django.utils import timezone
from pypdf import PdfReader

from apps.session.models import (
    SessionAgendaItem,
    SessionConsultation,
    SessionCosignature,
    SessionFile,
    SessionMeeting,
    SessionOrganization,
    SessionPaper,
    SessionProtocol,
    SessionRole,
    SessionTenant,
    SessionTenantGroup,
    SessionTenantGroupMembership,
    SessionTenantGroupTenant,
    SessionUser,
)
from apps.session.services import vertraulichkeit
from apps.session.tests._niederschrift import client, nutzer

pytestmark = pytest.mark.django_db

ALLE_RECHTE = [f.name[4:] for f in SessionRole._meta.concrete_fields if f.name.startswith("can_")]
#: Steht in jedem Text der vertraulichen Unterlagen
KENNWORT = "QUITTENGELEE"

#: Hier findet die benannte Person die Unterlage
ZEIGT = {
    "ablage",
    "agenda_item_edit",
    "api_papers",
    "dashboard",
    "file_download",
    "file_versions",
    "leitstelle_search",
    "meeting_agenda_pdf",
    "meeting_cockpit",
    "meeting_cockpit_state",
    "meeting_detail",
    "meeting_protocol",
    "meeting_protocol_edit",
    "meeting_protocol_pdf",
    "my_cosignatures",
    "organization_detail",
    "paper_confidential",
    "paper_detail",
    "paper_editor",
    "paper_versions",
    "papers",
    "papers_review",
    "resolution_extract_pdf",
    "resolutions",
    "resolutions_export_csv",
    "resolutions_meeting_pdf",
    "search",
    "voting_capture",
}
#: Angaben, mit denen eine Seite alles zeigt, was sie kann
ANGABEN = {
    "search": {"q": KENNWORT},
    "leitstelle_search": {"q": KENNWORT},
    "meeting_protocol_pdf": {"fassung": "intern"},
}


@dataclass
class Welt:
    tenant: SessionTenant
    sitzung: SessionMeeting
    vorlage: SessionPaper
    top: SessionAgendaItem
    unterpunkt: SessionAgendaItem
    anlage: SessionFile
    administration: SessionUser
    benannt: SessionUser
    werte: dict[str, Any] = field(default_factory=dict)


@pytest.fixture
def welt(settings: Any, tmp_path: Any) -> Welt:
    settings.MEDIA_ROOT = str(tmp_path)
    tenant = SessionTenant.objects.create(
        name="Stadt Musterstadt", slug="musterstadt", oparl_public_since=timezone.now()
    )
    rat = SessionOrganization.objects.create(tenant=tenant, name="Rat")
    amt = SessionOrganization.objects.create(tenant=tenant, name="Liegenschaftsamt", organization_type="department")
    administration = nutzer(tenant, "administration", *ALLE_RECHTE)
    benannt = nutzer(tenant, "benannt", *ALLE_RECHTE)
    SessionRole.objects.filter(tenant=tenant).update(is_admin=True)
    for konto in (administration, benannt):
        konto.departments.add(amt)
    # Leitstelle über mehrere Mandanten (Issue #317): beide gehören dazu
    gruppe = SessionTenantGroup.objects.create(name="Kreis", slug="kreis")
    SessionTenantGroupTenant.objects.create(group=gruppe, tenant=tenant)
    for konto in (administration, benannt):
        SessionTenantGroupMembership.objects.create(group=gruppe, user=konto.user)
    sitzung = SessionMeeting.objects.create(
        tenant=tenant, name="Ratssitzung", organization=rat, start=timezone.now() - timedelta(days=1), is_public=True
    )
    vorlage = SessionPaper.objects.create(
        tenant=tenant,
        reference="V/2026/7",
        name=f"{KENNWORT} Grundstück",
        main_text=f"{KENNWORT} Sachverhalt",
        resolution_text=f"{KENNWORT} Beschlussvorschlag",
        status="review",
        is_public=False,
        is_confidential=True,
        main_organization=rat,
        lead_department=amt,
    )
    vertraulichkeit.gespeichert(vorlage, vorher=False, von=benannt)
    top = SessionAgendaItem.objects.create(
        meeting=sitzung,
        number="N1",
        order=1,
        name=f"{KENNWORT} Tagesordnungspunkt",
        is_public=False,
        is_confidential=True,
        paper=vorlage,
        resolution_text=f"{KENNWORT} Beschluss",
        protocol_note=f"{KENNWORT} Niederschrift",
        vote_result="approved",
        votes_yes=3,
    )
    unterpunkt = SessionAgendaItem.objects.create(
        meeting=sitzung,
        number="N1.1",
        order=2,
        name=f"{KENNWORT} Unterpunkt",
        is_public=False,
        is_confidential=True,
        parent=top,
        resolution_text=f"{KENNWORT} Unterbeschluss",
        vote_result="approved",
    )
    SessionAgendaItem.objects.create(meeting=sitzung, number="1", order=1, name="Eröffnung")
    SessionConsultation.objects.create(
        paper=vorlage, organization=rat, meeting=sitzung, agenda_item=top, role="decision", order=1
    )
    SessionCosignature.objects.create(paper=vorlage, department=amt, order=1)
    SessionProtocol.objects.create(meeting=sitzung, status="draft")
    anlage = SessionFile.objects.create(tenant=tenant, paper=vorlage, name=f"{KENNWORT}.txt", is_public=False)
    anlage.file.save("anlage.txt", ContentFile(f"{KENNWORT} Anlage".encode()))
    return Welt(tenant, sitzung, vorlage, top, unterpunkt, anlage, administration, benannt)


def _adressen(welt: Welt) -> dict[str, str]:
    """Alle Adressen von Session, deren Platzhalter diese Welt füllen kann, je Name."""
    werte: dict[str, Any] = {
        "tenant_slug": welt.tenant.slug,
        "group_slug": "kreis",
        "paper_id": welt.vorlage.pk,
        "meeting_id": welt.sitzung.pk,
        "item_id": welt.top.pk,
        "file_id": welt.anlage.pk,
        "organization_id": welt.vorlage.main_organization_id,
        "year": timezone.localdate().year,
        "month": timezone.localdate().month,
    }
    adressen = {}

    def sammeln(muster: list[Any]) -> None:
        for eintrag in muster:
            if isinstance(eintrag, URLResolver):
                sammeln(eintrag.url_patterns)
            elif isinstance(eintrag, URLPattern) and eintrag.name:
                namen = set(eintrag.pattern.converters) | set(re.compile(eintrag.pattern.regex.pattern).groupindex)
                hier = {**werte, "pk": welt.anlage.pk}
                if namen <= set(hier):
                    try:
                        adressen[eintrag.name] = reverse(
                            f"session:{eintrag.name}", kwargs={name: hier[name] for name in namen}
                        )
                    except NoReverseMatch:
                        continue

    sammeln(list(get_resolver("apps.session.urls").url_patterns))
    return adressen


def _text(antwort: HttpResponse) -> str:
    """Alles Lesbare einer Antwort: Text, PDF-Text, Inhalte eines ZIP."""
    roh = b"".join(antwort.streaming_content) if antwort.streaming else antwort.content  # type: ignore[attr-defined]
    return _lesen(roh)


def _lesen(roh: bytes) -> str:
    if roh.startswith(b"%PDF"):
        return "\n".join(seite.extract_text() for seite in PdfReader(io.BytesIO(roh)).pages)
    if roh.startswith(b"PK"):
        with zipfile.ZipFile(io.BytesIO(roh)) as archiv:
            return "\n".join([*archiv.namelist(), *(_lesen(archiv.read(name)) for name in archiv.namelist())])
    return roh.decode("utf-8", errors="replace")


def _treffer(konto: SessionUser, adressen: dict[str, str]) -> tuple[set[str], dict[str, int]]:
    """Seiten, deren Antwort das Kennwort enthält, und der Status je Seite."""
    browser: Client = client(konto)
    browser.raise_request_exception = True
    treffer, status = set(), {}
    for name, adresse in adressen.items():
        antwort: Any = browser.get(adresse, ANGABEN.get(name, {}))
        status[name] = antwort.status_code
        if antwort.status_code == 200 and KENNWORT.lower() in _ohne_suchwort(name, _text(antwort)).lower():
            treffer.add(name)
    return treffer, status


def _ohne_suchwort(name: str, text: str) -> str:
    """Die Suche wiederholt das eingegebene Wort im Suchfeld und in der Überschrift; das ist kein Treffer."""
    if name not in ("search", "leitstelle_search"):
        return text
    return re.sub(rf"{KENNWORT}(?! (Grundstück|Tagesordnungspunkt|Unterpunkt))", "", text)


def test_kein_leseweg_zeigt_vertrauliches_ausserhalb_des_kreises(welt: Welt) -> None:
    adressen = _adressen(welt)
    assert len(adressen) > 80, sorted(adressen)
    treffer, _ = _treffer(welt.administration, adressen)
    assert treffer == set()


def test_gegenprobe_die_benannte_person_findet_es(welt: Welt) -> None:
    treffer, status = _treffer(welt.benannt, _adressen(welt))
    assert {name: status.get(name) for name in ZEIGT - treffer} == {}


def test_eigene_adressen_gibt_es_ausserhalb_des_kreises_nicht(welt: Welt) -> None:
    """Seiten der Unterlage selbst antworten wie bei einer unbekannten Kennung."""
    adressen = _adressen(welt)
    _, status = _treffer(welt.administration, {n: a for n, a in adressen.items() if str(welt.vorlage.pk) in a})
    assert {code for code in status.values() if code not in (404, 405)} == set(), status
    unbekannt = client(welt.administration).get(
        reverse("session:paper_detail", kwargs={"tenant_slug": welt.tenant.slug, "paper_id": uuid.uuid4()})
    )
    assert unbekannt.status_code == 404
