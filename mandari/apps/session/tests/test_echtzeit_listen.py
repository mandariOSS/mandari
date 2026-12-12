# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Listen und Sitzungsmappe in Echtzeit (Issue #1821, Lücken aus Stufe 3).

- ``gremiensitzungen.<mandant>`` und ``vorlagen.<mandant>``: Listen der Sitzungen und Vorlagen, gemeldet nur für
  öffentliche; ``gremiensitzungen_noe`` und ``vorlagen_noe`` für nichtöffentliche, nur mit mandantenweitem NÖ-Recht.
  Wer Nichtöffentliches nur in einzelnen Gremien sieht, bekommt diese Themen nicht; nie mandantenübergreifend.
- ``sitzungsmappe.<sitzung>``: Anfordern, Übernehmen, Fertigstellen und Scheitern einer Fassung (die Statuswechsel im
  Hintergrund per ``QuerySet.update`` melden selbst); Abo wie bei der Sitzung.
- Die Seiten tragen ihre Themen in beiden Erscheinungsbildern.
"""

from __future__ import annotations

from collections.abc import Callable
from html.parser import HTMLParser
from typing import Any

import pytest
from django.utils import timezone

from apps.common.echtzeit import hinweise, themen
from apps.session import echtzeit as session_echtzeit
from apps.session import rahmen
from apps.session.models import (
    SessionMeeting,
    SessionMeetingPackage,
    SessionOrganization,
    SessionPaper,
    SessionTenant,
)
from apps.session.services import meeting_package_service
from apps.session.tests._niederschrift import client, nutzer

pytestmark = pytest.mark.django_db

Gemeldet = Callable[[Callable[[], Any]], set[str]]


def _welt(slug: str = "liste") -> tuple[SessionTenant, SessionOrganization, SessionMeeting, SessionPaper]:
    tenant = SessionTenant.objects.create(name=f"Stadt {slug}", slug=slug)
    rat = SessionOrganization.objects.create(tenant=tenant, name="Rat")
    sitzung = SessionMeeting.objects.create(
        tenant=tenant, name="Rat", organization=rat, start=timezone.now(), is_public=True
    )
    vorlage = SessionPaper.objects.create(
        tenant=tenant, name="Radweg", reference="V/2026/001", status="approved", main_organization=rat
    )
    return tenant, rat, sitzung, vorlage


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


# ---- Abos ---------------------------------------------------------------------------------------------------------


def test_listen_nur_mit_sichtrecht_nichtoeffentliche_nur_mandantenweit() -> None:
    tenant, _rat, _sitzung, _vorlage = _welt()
    sitzungen = session_echtzeit.sitzungsliste(tenant.pk)
    sitzungen_noe = session_echtzeit.sitzungsliste(tenant.pk, oeffentlich=False)
    vorlagen = session_echtzeit.vorlagenliste(tenant.pk)
    vorlagen_noe = session_echtzeit.vorlagenliste(tenant.pk, oeffentlich=False)
    alle = [sitzungen, sitzungen_noe, vorlagen, vorlagen_noe]

    leser = nutzer(tenant, "leser", "view_meetings", "view_papers")
    noe = nutzer(tenant, "noe", "view_meetings", "view_papers", "view_non_public_meetings", "view_non_public_papers")
    ohne = nutzer(tenant, "ohne", "view_meetings")
    ohne.roles.update(can_view_meetings=False, can_view_papers=False)
    fremd = nutzer(_welt("fremd")[0], "fremd", "view_meetings", "view_papers", "view_non_public_meetings")

    assert themen.erlaubte(leser.user, alle) == {sitzungen, vorlagen}
    assert themen.erlaubte(noe.user, alle) == set(alle)
    assert themen.erlaubte(ohne.user, alle) == set(), "ohne Sichtrecht"
    assert themen.erlaubte(fremd.user, alle) == set(), "anderer Mandant"


def test_sitzungsmappe_nur_wer_die_sitzung_sieht() -> None:
    tenant, rat, sitzung, _vorlage = _welt()
    geheim = SessionMeeting.objects.create(
        tenant=tenant, name="Haupt", organization=rat, start=timezone.now(), is_public=False
    )
    offen, noe_mappe = session_echtzeit.sitzungsmappe(sitzung.pk), session_echtzeit.sitzungsmappe(geheim.pk)
    leser = nutzer(tenant, "leser", "view_meetings")
    noe = nutzer(tenant, "noe", "view_meetings", "view_non_public_meetings")
    fremd = nutzer(_welt("fremd")[0], "fremd", "view_meetings", "view_non_public_meetings")

    assert themen.erlaubte(leser.user, [offen, noe_mappe]) == {offen}
    assert themen.erlaubte(noe.user, [offen, noe_mappe]) == {offen, noe_mappe}
    assert themen.erlaubte(fremd.user, [offen, noe_mappe]) == set()


# ---- Quellen ------------------------------------------------------------------------------------------------------


def test_sitzung_meldet_ihre_liste_je_sichtbarkeit(gemeldet: Gemeldet) -> None:
    tenant, rat, sitzung, _vorlage = _welt()
    oeffentlich = session_echtzeit.sitzungsliste(tenant.pk)
    noe = session_echtzeit.sitzungsliste(tenant.pk, oeffentlich=False)

    def umbenennen() -> None:
        neu = SessionMeeting.objects.get(pk=sitzung.pk)
        neu.name = "Ratssitzung"
        neu.save()

    assert oeffentlich in gemeldet(umbenennen)
    assert noe not in gemeldet(umbenennen), "eine öffentliche Sitzung meldet die NÖ-Liste nicht"

    geheim: list[SessionMeeting] = []
    gemeldet_neu = gemeldet(
        lambda: geheim.append(
            SessionMeeting.objects.create(
                tenant=tenant, name="Haupt", organization=rat, start=timezone.now(), is_public=False
            )
        )
    )
    assert noe in gemeldet_neu
    assert oeffentlich not in gemeldet_neu, "Nichtöffentliches erreicht die öffentliche Liste nicht"

    def nichtoeffentlich_machen() -> None:
        neu = SessionMeeting.objects.get(pk=sitzung.pk)
        neu.is_public = False
        neu.save(update_fields=["is_public", "updated_at"])

    assert {oeffentlich, noe} <= gemeldet(nichtoeffentlich_machen), "Wechsel: aus der einen, in die andere Liste"

    def unterbrechen() -> None:
        neu = SessionMeeting.objects.get(pk=geheim[0].pk)
        neu.interrupted_at = timezone.now()
        neu.save(update_fields=["interrupted_at", "updated_at"])

    assert noe not in gemeldet(unterbrechen), "die Unterbrechung zeigt keine Liste"
    assert noe in gemeldet(geheim[0].delete)


def test_vorlage_meldet_ihre_liste_je_sichtbarkeit(gemeldet: Gemeldet) -> None:
    tenant, _rat, _sitzung, vorlage = _welt()
    oeffentlich = session_echtzeit.vorlagenliste(tenant.pk)
    noe = session_echtzeit.vorlagenliste(tenant.pk, oeffentlich=False)

    def status() -> None:
        neu = SessionPaper.objects.get(pk=vorlage.pk)
        neu.status = "decided"
        neu.save(update_fields=["status"])

    assert oeffentlich in gemeldet(status)
    assert noe not in gemeldet(status)
    geheim = gemeldet(
        lambda: SessionPaper.objects.create(tenant=tenant, name="Grundstück", reference="V/2026/9", is_public=False)
    )
    assert noe in geheim and oeffentlich not in geheim

    def zeitstempel() -> None:
        neu = SessionPaper.objects.get(pk=vorlage.pk)
        neu.save(update_fields=["updated_at"])

    assert gemeldet(zeitstempel) == set(), "technische Felder melden nichts"


def test_sitzungsmappe_meldet_anfordern_und_statuswechsel(gemeldet: Gemeldet, monkeypatch: pytest.MonkeyPatch) -> None:
    tenant, _rat, sitzung, _vorlage = _welt()
    thema = session_echtzeit.sitzungsmappe(sitzung.pk)
    fassung: list[SessionMeetingPackage] = []

    assert thema in gemeldet(
        lambda: fassung.append(
            SessionMeetingPackage.objects.create(tenant=tenant, meeting=sitzung, variant="public", version=1)
        )
    )
    assert thema in gemeldet(lambda: meeting_package_service.claim(fassung[0].pk)), "übernommen (QuerySet.update)"

    def scheitern(paket: Any) -> bool:
        raise RuntimeError("kaputt")

    monkeypatch.setattr(meeting_package_service, "_build", scheitern)
    assert thema in gemeldet(lambda: meeting_package_service.build_package(fassung[0])), "gescheitert"
    assert gemeldet(lambda: session_echtzeit.sitzung_melden(sitzung.pk)) == {
        session_echtzeit.gremiensitzung(sitzung.pk)
    }, "Hinweise zur Sitzung laden die Mappe nicht"


# ---- Seiten -------------------------------------------------------------------------------------------------------


class _Bereiche(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.bereiche: dict[str, dict[str, str | None]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        werte = dict(attrs)
        if werte.get("id"):
            self.bereiche[str(werte["id"])] = werte


def _bereiche(html: str) -> dict[str, dict[str, str | None]]:
    leser = _Bereiche()
    leser.feed(html)
    return leser.bereiche


@pytest.mark.parametrize("neu", [True, False])
def test_listen_tragen_ihre_themen(neu: bool) -> None:
    tenant, _rat, _sitzung, _vorlage = _welt()
    rahmen.setzen(tenant, neu)
    leser = nutzer(tenant, "leser", "view_meetings", "view_papers")
    noe = nutzer(tenant, "noe", "view_meetings", "view_papers", "view_non_public_meetings", "view_non_public_papers")
    sitzungen = session_echtzeit.sitzungsliste(tenant.pk)
    sitzungen_noe = session_echtzeit.sitzungsliste(tenant.pk, oeffentlich=False)
    vorlagen = session_echtzeit.vorlagenliste(tenant.pk)
    vorlagen_noe = session_echtzeit.vorlagenliste(tenant.pk, oeffentlich=False)
    kennungen = {
        "meetings": ["sitzungen-kopf", "sitzungen-liste"] if neu else ["sitzungen-liste-alt"],
        "papers": ["vorlagen-kopf", "vorlagen-liste"] if neu else ["vorlagen-liste-alt"],
    }

    for pfad, erwartet_leser, erwartet_noe in (
        ("meetings", sitzungen, f"{sitzungen} {sitzungen_noe}"),
        ("papers", vorlagen, f"{vorlagen} {vorlagen_noe}"),
    ):
        for person, erwartet in ((leser, erwartet_leser), (noe, erwartet_noe)):
            antwort = client(person).get(f"/session/{tenant.slug}/{pfad}/")
            assert antwort.status_code == 200
            bereiche = _bereiche(antwort.content.decode())
            for kennung in kennungen[pfad]:
                assert bereiche[kennung].get("data-echtzeit") == erwartet, (pfad, kennung)
                assert bereiche[kennung].get("data-echtzeit-seite") == "1"


@pytest.mark.parametrize("neu", [True, False])
def test_sitzungsmappe_laedt_ihren_teil(neu: bool) -> None:
    tenant, _rat, sitzung, _vorlage = _welt()
    rahmen.setzen(tenant, neu)
    leser = nutzer(tenant, "leser", "view_meetings", "view_papers")

    antwort = client(leser).get(f"/session/{tenant.slug}/meetings/{sitzung.pk}/mappe/")

    assert antwort.status_code == 200
    mappe = _bereiche(antwort.content.decode())["meeting-package"]
    assert mappe.get("data-echtzeit") == session_echtzeit.sitzungsmappe(sitzung.pk)
    assert mappe.get("data-echtzeit-url") == f"/session/{tenant.slug}/meetings/{sitzung.pk}/mappe/"
