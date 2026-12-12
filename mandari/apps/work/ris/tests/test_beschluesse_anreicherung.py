# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Beschlusskontrolle aus dem RIS-Bestand mit den Angaben der Verwaltung (Issue #538, Entscheidung vom 07.12.2026).

Die Kommune hat eine Verwaltung in mandari Session, deren Beschlüsse über den Spiegel im RIS-Bestand stehen. Mit
``RIS_DECISION_TRACKING=bestand`` liest Work die Beschlüsse aus dem Bestand; Zuständigkeit, interner Erledigungsvermerk
und der noch nicht veröffentlichte Umsetzungsstand kommen über die Abfragen der Drehscheibe aus Session dazu. Geprüft
wird auf denselben Daten gegen den bisherigen Weg (``session``): dieselben Angaben in Liste, Filtern, Zahlen und
Detailseite, in beiden Erscheinungsbildern. Ohne Verknüpfung oder ohne Session bleibt es bei den öffentlichen
Angaben, ohne Fehler; Nichtöffentliches und fremde Kommunen erscheinen nie.
"""

from __future__ import annotations

import io
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, cast

import pytest
from django.core.management import CommandError, call_command
from django.urls import reverse
from django.utils import timezone

from apps.common.tests.factories import OrganizationFactory
from apps.session.models import SessionAgendaItem, SessionTenant
from apps.session.tests import test_drehscheibe_beschluesse as drehscheibe
from apps.session.tests.test_beschlussfassung_ris_bestand import _api
from apps.session.tests.test_drehscheibe_beschluesse import BASIS, Welt
from apps.tenants.models import Organization
from hub import abfragen as drehscheibe_abfragen
from hub.contracts import beschlussstand
from insight_core.models import OParlAgendaItem, OParlBody, OParlMeeting, OParlSource
from insight_sync.session_mirror import SessionMirror

pytestmark = pytest.mark.django_db

#: Mandant „nord“ mit Rat und öffentlicher Sitzung (gemeinsame Welt der Beschluss-Tests von Session)
welt = drehscheibe.welt

VERMERK_RADWEG = "Vermerk der Verwaltung zum Radweg"
VERMERK_SPIELPLATZ = "Wartet auf Fördermittel"
GEHEIM = ("Grundstücksgeschäft", "Liegenschaftsamt", "Geheimer Vermerk")


@dataclass
class Aufbau:
    welt: Welt
    org: Organization
    leser: Any
    radweg: SessionAgendaItem
    spielplatz: SessionAgendaItem
    sitzung: OParlMeeting

    def punkt(self, top: SessionAgendaItem) -> OParlAgendaItem:
        """Der Punkt im Bestand, den der Spiegel aus dem Session-TOP geschrieben hat."""
        return OParlAgendaItem.objects.get(external_id=f"{BASIS}agendaitem/{top.pk}/")


def _spiegeln(welt: Welt) -> OParlMeeting:
    """Gremium und Sitzung samt Tagesordnung so in den Bestand schreiben, wie der Spiegel es tut."""
    source = OParlSource.objects.get(sync_config__session_tenant=welt.tenant.slug)
    body = welt.tenant.oparl_body
    assert body is not None
    # Wie in apps/session/tests/test_beschlussfassung_ris_bestand.py: Der Spiegel ist nicht typisiert
    mirror = cast(Any, SessionMirror)(source, fetch=lambda url: {})
    mirror._upsert_organization(body, _api(f"organization/{welt.rat.pk}/"))
    return cast(OParlMeeting, mirror._upsert_meeting(body, _api(f"meeting/{welt.sitzung.pk}/")))


@pytest.fixture
def aufbau(welt: Welt, org: Organization, make_member: Any) -> Aufbau:
    welt.beschlusskontrolle_veroeffentlichen()
    heute = timezone.localdate()
    jetzt = timezone.now().replace(microsecond=0)
    radweg = welt.top(
        1,
        name="Radweg Hafenstraße",
        vote_result="approved",
        resolution_number="B/2026/1",
        resolution_text="Der Rat beschließt den Radweg.",
        implementation_status="in_progress",
        implementation_deadline=heute + timedelta(days=90),
        implementation_note=VERMERK_RADWEG,
        implementation_public_note="Die Ausschreibung läuft.",
        implementation_recipient="Tiefbauamt",
        implementation_updated_at=jetzt - timedelta(days=2),
    )
    # Angenommen, überfällig, Umsetzungsstand nicht freigegeben: im Bestand ohne Stand
    spielplatz = welt.top(
        2,
        name="Spielplatz Nord",
        vote_result="approved",
        implementation_status="open",
        implementation_deadline=heute - timedelta(days=10),
        implementation_note=VERMERK_SPIELPLATZ,
        implementation_recipient="Grünflächenamt",
        implementation_public=False,
        implementation_updated_at=jetzt - timedelta(days=1),
    )
    welt.top(3, name="Abgelehnter Antrag", vote_result="rejected")
    welt.top(
        4,
        name=GEHEIM[0],
        vote_result="approved",
        is_public=False,
        implementation_recipient=GEHEIM[1],
        implementation_note=GEHEIM[2],
    )
    sitzung = _spiegeln(welt)
    assert sitzung.body_id == welt.tenant.oparl_body_id
    # Im Bestand steht nur Öffentliches: der freigegebene Stand des Radwegs, beim Spielplatz keiner
    gespiegelt = {p.name: p for p in OParlAgendaItem.objects.filter(meeting=sitzung)}
    assert set(gespiegelt) == {"Radweg Hafenstraße", "Spielplatz Nord", "Abgelehnter Antrag"}
    assert gespiegelt["Radweg Hafenstraße"].implementation_status == "in_progress"
    assert gespiegelt["Spielplatz Nord"].implementation_status is None
    org.body_id = welt.tenant.oparl_body_id
    org.save(update_fields=["body"])
    leser = make_member(org, ["ris.view"], email="leser-anreicherung@example.org")
    return Aufbau(welt, org, leser, radweg, spielplatz, sitzung)


def _seite(aufbau: Aufbau, client_for: Any, name: str, anfrage: dict[str, str] | None = None, **kw: Any) -> Any:
    adresse = reverse(name, kwargs={"org_slug": aufbau.org.slug, **kw})
    antwort = client_for(aufbau.leser.user).get(adresse, anfrage or {})
    assert antwort.status_code == 200, antwort.status_code
    return antwort


def _angaben(item: Any) -> tuple[Any, ...]:
    """Was die Seiten je Beschluss zeigen; Umsetzung (Stand, Frist) nur bei angenommenen."""
    angenommen = item.vote_result == "approved"
    return (
        item.name,
        item.resolution_number or "",
        item.vote_result,
        item.gremium,
        item.implementation_status if angenommen else None,
        item.implementation_deadline if angenommen else None,
        item.implementation_overdue if angenommen else None,
        item.vermerk,
        item.stand,
        item.zustaendig,
    )


ANFRAGEN: list[dict[str, str]] = [
    {},
    {"status": "open"},
    {"status": "in_progress"},
    {"overdue": "1"},
    {"q": "grünflächen"},
    {"q": "radweg"},
    {"q": "geheim"},
    # Nur in der veröffentlichten Meldung, die neben dem Vermerk der Verwaltung nicht erscheint: auf beiden Wegen nichts
    {"q": "ausschreibung"},
]


@pytest.mark.parametrize("neu", [True, False], ids=["neues-design", "bisheriges-design"])
def test_liste_filter_und_zahlen_wie_auf_dem_bisherigen_weg(
    aufbau: Aufbau, client_for: Any, settings: Any, neu: bool
) -> None:
    Organization.objects.filter(pk=aufbau.org.pk).update(work_new_design=neu)

    for anfrage in ANFRAGEN:
        settings.RIS_DECISION_TRACKING = "session"
        bisher = _seite(aufbau, client_for, "work:ris_decisions", anfrage)
        settings.RIS_DECISION_TRACKING = "bestand"
        jetzt = _seite(aufbau, client_for, "work:ris_decisions", anfrage)

        assert [_angaben(i) for i in jetzt.context["items"]] == [_angaben(i) for i in bisher.context["items"]], anfrage
        assert jetzt.context["tracking_stats"] == bisher.context["tracking_stats"], anfrage
        assert jetzt.context["zustaendigkeit"] is True

    settings.RIS_DECISION_TRACKING = "bestand"
    alle = _seite(aufbau, client_for, "work:ris_decisions")
    assert [i.name for i in alle.context["items"]] == ["Radweg Hafenstraße", "Spielplatz Nord", "Abgelehnter Antrag"]
    assert alle.context["tracking_stats"] == {
        "open": 1,
        "in_progress": 1,
        "done": 0,
        "deferred": 0,
        "overdue": 1,
        "total": 3,
    }
    html = alle.content.decode()
    for text in ("Tiefbauamt", "Grünflächenamt", VERMERK_RADWEG, VERMERK_SPIELPLATZ, "Zuständig"):
        assert text in html
    assert "kein Stand veröffentlicht" not in html
    for text in GEHEIM:
        assert text not in html


@pytest.mark.parametrize("neu", [True, False], ids=["neues-design", "bisheriges-design"])
def test_detailseite_wie_auf_dem_bisherigen_weg(aufbau: Aufbau, client_for: Any, settings: Any, neu: bool) -> None:
    Organization.objects.filter(pk=aufbau.org.pk).update(work_new_design=neu)

    for top in (aufbau.radweg, aufbau.spielplatz):
        settings.RIS_DECISION_TRACKING = "session"
        bisher = _seite(aufbau, client_for, "work:ris_decision_detail", item_id=top.pk)
        settings.RIS_DECISION_TRACKING = "bestand"
        jetzt = _seite(aufbau, client_for, "work:ris_decision_detail", item_id=aufbau.punkt(top).pk)

        assert _angaben(jetzt.context["item"]) == _angaben(bisher.context["item"])
        assert jetzt.context["zustaendigkeit"] is True
        html = jetzt.content.decode()
        assert "Zuständig" in html and top.implementation_recipient in html and top.implementation_note in html
    # Adressen aus der Zeit vor der Umstellung (Kennung des Session-Beschlusses) zeigen weiter den Beschluss
    alt = _seite(aufbau, client_for, "work:ris_decision_detail", item_id=aufbau.spielplatz.pk)
    assert alt.context["item"].pk == aufbau.spielplatz.pk


def test_ohne_session_nur_die_oeffentlichen_angaben(
    aufbau: Aufbau, client_for: Any, settings: Any, monkeypatch: Any
) -> None:
    """``MODUL_SESSION=aus``: Die Abfragen sind nicht angemeldet (501); Work zeigt den Bestand ohne Fehler."""
    settings.RIS_DECISION_TRACKING = "bestand"
    for name in (beschlussstand.STATES, beschlussstand.DETAILS):
        monkeypatch.delitem(drehscheibe_abfragen._handler, name)

    _nur_oeffentlich(aufbau, client_for)


def test_ohne_verknuepfung_nur_die_oeffentlichen_angaben(aufbau: Aufbau, client_for: Any, settings: Any) -> None:
    settings.RIS_DECISION_TRACKING = "bestand"
    SessionTenant.objects.filter(pk=aufbau.welt.tenant.pk).update(is_active=False)

    _nur_oeffentlich(aufbau, client_for)


def _nur_oeffentlich(aufbau: Aufbau, client_for: Any) -> None:
    liste = _seite(aufbau, client_for, "work:ris_decisions")
    html = liste.content.decode()

    assert liste.context["zustaendigkeit"] is False
    assert [i.name for i in liste.context["items"]] == ["Radweg Hafenstraße", "Spielplatz Nord", "Abgelehnter Antrag"]
    assert liste.context["tracking_stats"] == {
        "open": 0,
        "in_progress": 1,
        "done": 0,
        "deferred": 0,
        "overdue": 0,
        "total": 3,
    }
    assert "Die Ausschreibung läuft." in html and "kein Stand veröffentlicht" in html
    for text in ("Tiefbauamt", "Grünflächenamt", VERMERK_RADWEG, VERMERK_SPIELPLATZ, *GEHEIM):
        assert text not in html
    detail = _seite(aufbau, client_for, "work:ris_decision_detail", item_id=aufbau.punkt(aufbau.spielplatz).pk)
    assert detail.context["zustaendigkeit"] is False
    assert "Zuständig" not in detail.content.decode()
    assert VERMERK_SPIELPLATZ not in detail.content.decode()


def test_fremde_organisation_sieht_nichts(aufbau: Aufbau, client_for: Any, make_member: Any, settings: Any) -> None:
    """Eine Organisation einer anderen Kommune sieht weder die Beschlüsse noch die Angaben der Verwaltung."""
    settings.RIS_DECISION_TRACKING = "bestand"
    quelle = OParlSource.objects.create(name="Fremd-RIS", url="https://ris.anderswo.example/oparl")
    andere = OParlBody.objects.create(external_id=f"{quelle.url}/body/{uuid.uuid4()}", source=quelle, name="Anderswo")
    fremd = cast(Any, OrganizationFactory)(name="Fraktion Anderswo", slug="fraktion-anderswo", body=andere)
    leser = make_member(fremd, ["ris.view"], email="leser-anderswo@example.org")
    client = client_for(leser.user)

    liste = client.get(reverse("work:ris_decisions", kwargs={"org_slug": fremd.slug}))
    detail = client.get(
        reverse("work:ris_decision_detail", kwargs={"org_slug": fremd.slug, "item_id": aufbau.punkt(aufbau.radweg).pk})
    )

    assert liste.status_code == 200 and list(liste.context["items"]) == []
    assert liste.context["zustaendigkeit"] is False
    assert detail.status_code == 404
    for text in ("Radweg Hafenstraße", "Tiefbauamt", VERMERK_RADWEG):
        assert text not in liste.content.decode()


def test_vergleichsbefehl_vor_dem_umschalten(aufbau: Aufbau) -> None:
    """``beschlusskontrolle_vergleich``: gleiche Angaben auf beiden Wegen; was im Bestand fehlt, meldet er als Fehler."""
    ausgabe = io.StringIO()
    call_command("beschlusskontrolle_vergleich", organisation=aufbau.org.slug, stdout=ausgabe)
    zeile = ausgabe.getvalue()

    assert "bisher 3, Bestand 3 (mit Angaben der Verwaltung 3), fehlen 0, zusätzlich 0, abweichend 0" in zeile
    assert "Zahlen bisher 1/1/0/0/1/3, Bestand 1/1/0/0/1/3" in zeile

    # Noch nicht gespiegelt (oder Schnittstelle nicht freigeschaltet): fehlt nach dem Umschalten in Work
    aufbau.punkt(aufbau.spielplatz).delete()
    ausgabe = io.StringIO()
    with pytest.raises(CommandError, match="1 Beschlüsse fehlen"):
        call_command("beschlusskontrolle_vergleich", organisation=aufbau.org.slug, kennungen=True, stdout=ausgabe)
    zeile = ausgabe.getvalue()
    assert "fehlen 1, zusätzlich 0, abweichend 0" in zeile
    assert f"fehlt: {aufbau.spielplatz.pk}" in zeile

    # Im Bestand, auf dem bisherigen Weg nicht (etwa vertagt, der Spiegel hinkt nach): nach dem Umschalten ohne Angaben
    SessionAgendaItem.objects.filter(pk=aufbau.radweg.pk).update(vote_result="postponed")
    ausgabe = io.StringIO()
    with pytest.raises(CommandError, match="2 Beschlüsse fehlen"):
        call_command("beschlusskontrolle_vergleich", organisation=aufbau.org.slug, kennungen=True, stdout=ausgabe)
    zeile = ausgabe.getvalue()
    assert "fehlen 1, zusätzlich 1, abweichend 0" in zeile
    assert f"zusätzlich: {aufbau.radweg.pk}" in zeile
    # Nur Zahlen und Kennungen, keine Inhalte
    for text in ("Radweg", "Spielplatz", "Tiefbauamt", "Grünflächenamt", VERMERK_RADWEG, VERMERK_SPIELPLATZ, *GEHEIM):
        assert text not in zeile
