# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vorlagen in Echtzeit (Issue #1821): Thema ``vorlage.<vorlage>``.

- Abonnieren nur mit Sichtrecht für Vorlagen, Nichtöffentliches nur mit dem NÖ-Recht, nie mandantenübergreifend.
- Die Vorlage, ihre Beratungsstationen, TOPs, Anlagen und Mitzeichnungen melden die Vorlage; Unternummern auch die
  Bezugsvorlage; wechselt ein TOP die Vorlage, erfährt es auch die bisherige. Erkannter Text einer Anlage meldet nichts.
- Die Vorlagenseite trägt das Thema an Kopfband und Inhalt; aufgeklappte Bearbeitungen halten den Austausch an.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import time
from html.parser import HTMLParser
from typing import Any

import pytest
from django.utils import timezone

from apps.common.echtzeit import hinweise, themen
from apps.session import echtzeit as session_echtzeit
from apps.session import rahmen
from apps.session.models import (
    SessionAgendaItem,
    SessionConsultation,
    SessionCosignature,
    SessionFile,
    SessionMeeting,
    SessionOrganization,
    SessionPaper,
    SessionTenant,
)
from apps.session.tests._niederschrift import client, nutzer

pytestmark = pytest.mark.django_db

Gemeldet = Callable[[Callable[[], Any]], set[str]]


def _welt(slug: str = "vorlage") -> tuple[SessionTenant, SessionOrganization, SessionPaper]:
    tenant = SessionTenant.objects.create(name=f"Stadt {slug}", slug=slug)
    rat = SessionOrganization.objects.create(tenant=tenant, name="Rat")
    vorlage = SessionPaper.objects.create(
        tenant=tenant, name="Radweg", reference="V/2026/001", status="approved", main_organization=rat
    )
    return tenant, rat, vorlage


@pytest.fixture
def gemeldet(monkeypatch: pytest.MonkeyPatch, django_capture_on_commit_callbacks: Any) -> Gemeldet:
    """Themen, die ``aktion`` nach dem Commit meldet."""

    def erfassen(aktion: Callable[[], Any]) -> set[str]:
        aufrufe: list[str] = []
        monkeypatch.setattr(
            hinweise, "senden", lambda eintraege, tab="": aufrufe.extend(thema for _, thema in eintraege)
        )
        with django_capture_on_commit_callbacks(execute=True):
            aktion()
        return set(aufrufe)

    return erfassen


def test_abo_nur_mit_sichtrecht() -> None:
    tenant, _rat, vorlage = _welt()
    geheim = SessionPaper.objects.create(
        tenant=tenant, name="Grundstück", reference="V/2026/002", status="approved", is_public=False
    )
    oeffentlich, nichtoeffentlich = session_echtzeit.vorlage(vorlage.pk), session_echtzeit.vorlage(geheim.pk)
    leser = nutzer(tenant, "leser", "view_papers")
    noe = nutzer(tenant, "noe", "view_papers", "view_non_public_papers")
    ohne = nutzer(tenant, "ohne", "view_meetings")
    ohne.roles.update(can_view_papers=False)  # Vorlagen sehen ist sonst Standard
    fremd = nutzer(_welt("fremd")[0], "fremd", "view_papers")

    assert themen.erlaubte(leser.user, [oeffentlich, nichtoeffentlich]) == {oeffentlich}
    assert themen.erlaubte(noe.user, [oeffentlich, nichtoeffentlich]) == {oeffentlich, nichtoeffentlich}
    assert themen.erlaubte(ohne.user, [oeffentlich]) == set(), "ohne Sichtrecht für Vorlagen"
    assert themen.erlaubte(fremd.user, [oeffentlich]) == set(), "anderer Mandant"


def test_vorlage_und_ihre_teile_melden_die_vorlage(gemeldet: Gemeldet) -> None:
    tenant, rat, vorlage = _welt()
    thema = session_echtzeit.vorlage(vorlage.pk)

    def status() -> None:
        vorlage.status = "decided"
        vorlage.save(update_fields=["status"])

    assert gemeldet(status) == {thema, session_echtzeit.vorlagenliste(tenant.pk)}, "Stand steht auch in der Liste"
    station: list[SessionConsultation] = []
    assert gemeldet(lambda: station.append(SessionConsultation.objects.create(paper=vorlage, organization=rat))) == {
        thema
    }
    assert gemeldet(station[0].delete) == {thema}, "Station entfernt"
    assert gemeldet(lambda: SessionCosignature.objects.create(paper=vorlage, department=rat, order=1)) == {thema}
    anlage: list[SessionFile] = []
    assert gemeldet(lambda: anlage.append(SessionFile.objects.create(tenant=tenant, paper=vorlage, name="Plan"))) == {
        thema
    }

    def erkannt() -> None:
        anlage[0].text_content = "erkannter Text"
        anlage[0].save(update_fields=["text_content", "updated_at"])

    assert gemeldet(erkannt) == set(), "Texterkennung ändert die Seite nicht"
    assert gemeldet(lambda: SessionFile.objects.create(tenant=tenant, name="ohne Vorlage")) == set()


def test_unternummer_und_top_wechsel_melden_auch_die_bisherige(gemeldet: Gemeldet) -> None:
    tenant, rat, vorlage = _welt()
    andere = SessionPaper.objects.create(tenant=tenant, name="Andere", reference="V/2026/003", status="approved")
    meeting = SessionMeeting.objects.create(tenant=tenant, name="Rat", organization=rat, start=timezone.now())
    unternummern: list[SessionPaper] = []

    def ergaenzen() -> None:
        unternummern.append(
            SessionPaper.objects.create(
                tenant=tenant, name="Ergänzung", parent_paper=vorlage, relation_type="supplement", sub_number=1
            )
        )

    assert gemeldet(ergaenzen) >= {session_echtzeit.vorlage(vorlage.pk)}, "Bezugsvorlage zeigt die Unternummer"
    top = SessionAgendaItem.objects.create(meeting=meeting, number="1", name="Radweg", order=1, paper=vorlage)

    def umhaengen() -> None:
        neu = SessionAgendaItem.objects.get(pk=top.pk)
        neu.paper = andere
        neu.save()

    assert gemeldet(umhaengen) >= {session_echtzeit.vorlage(vorlage.pk), session_echtzeit.vorlage(andere.pk)}

    def zeit() -> None:
        neu = SessionAgendaItem.objects.get(pk=top.pk)
        neu.start_time = time(18, 0)
        neu.save(update_fields=["start_time"])

    assert session_echtzeit.vorlage(andere.pk) not in gemeldet(zeit), "TOP-Zeiten stehen nicht in der Historie"


class _Bereiche(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.bereiche: dict[str, dict[str, str | None]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        werte = dict(attrs)
        if werte.get("id"):
            self.bereiche[str(werte["id"])] = werte


def test_vorlagenseite_traegt_das_thema_und_haelt_bei_offener_bearbeitung() -> None:
    tenant, rat, vorlage = _welt()
    rahmen.setzen(tenant, True)
    SessionConsultation.objects.create(paper=vorlage, organization=rat)
    SessionFile.objects.create(tenant=tenant, paper=vorlage, name="Plan")
    dienst = nutzer(tenant, "dienst", "view_papers", "edit_papers", "edit_meetings")

    html = client(dienst).get(f"/session/{tenant.slug}/papers/{vorlage.pk}/").content.decode()

    leser = _Bereiche()
    leser.feed(html)
    thema = session_echtzeit.vorlage(vorlage.pk)
    for kennung in ("vorlage-kopf", "vorlage-inhalt"):
        assert leser.bereiche[kennung].get("data-echtzeit") == thema
        assert leser.bereiche[kennung].get("data-echtzeit-seite") == "1"
    assert ':data-echtzeit-halt="neu && true"' in html, "Station hinzufügen hält an, sobald es aufgeklappt ist"
    assert ':data-echtzeit-halt="bearbeiten"' in html
    assert ':data-echtzeit-halt="ersetzen"' in html
