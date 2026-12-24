# SPDX-License-Identifier: AGPL-3.0-or-later
"""
RIS-Seiten von Work im neuen Erscheinungsbild (Issues #852, #853).

Hinter dem Schalter ``Organization.work_new_design`` zeigen Übersicht, Sitzungen der Gremien (Liste und Sitzung),
Vorgänge (Liste und Vorgang), Gremien und Personen die Bausteine von Insight (Stand-Satz, Zeitstrahl, Dokumentzeile)
und „Für die Fraktion“: Positionen mit Begründung und Ergebnis, Notizen, Dokumente, eigene Gremien, Mitglieder der
Organisation. Ohne Schalter bleiben die bisherigen Seiten. Keine RIS-Funktion entfällt (Wege der bisherigen Seiten
stehen weiter auf der Seite); Positionen, Notizen und Mitglieder nur mit den Rechten, mit denen sie auch sonst
sichtbar sind, und nie aus einer anderen Organisation.

Die Seiten nutzen dieselben Bausteine wie Insight statt eigener Nachbauten: Listen und Seitenwahl (c-liste.*, Ziele in
Work), Kopfband und Band (c-rahmen.*, dicht), Zusammenfassung, Niederschrift, Übertragung, Sitzungsdateien und die
Fraktion an Personen (Issue #853).
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, cast

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.common.tests import factories
from apps.tenants.models import Membership, Organization
from apps.work.meetings.models import AgendaItemNote, AgendaItemPosition
from apps.work.motions.models import Motion
from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlFile,
    OParlMeeting,
    OParlMembership,
    OParlOrganization,
    OParlPaper,
    OParlPerson,
    OParlSource,
    PersonFraktion,
)

pytestmark = pytest.mark.django_db

RIS = "https://ris.neu.example/oparl"
LESER_RECHTE = ["ris.view"]


def _kennung(art: str) -> str:
    return f"{RIS}/{art}/{uuid.uuid4()}"


@dataclass
class Welt:
    org: Organization
    vorsitz: Membership
    leser: Membership
    body: OParlBody
    ausschuss: OParlOrganization
    rat: OParlOrganization
    sitzung: OParlMeeting
    ratssitzung: OParlMeeting
    top_a: OParlAgendaItem
    top_b: OParlAgendaItem
    top_rat: OParlAgendaItem
    vorlage: OParlPaper
    zweite: OParlPaper
    person: OParlPerson


def _beratung(sitzung: OParlMeeting, top: OParlAgendaItem, vorlage: OParlPaper, **felder: Any) -> None:
    OParlConsultation.objects.create(
        external_id=_kennung("consultations"),
        body=vorlage.body,
        paper=vorlage,
        paper_external_id=vorlage.external_id,
        meeting_external_id=sitzung.external_id,
        agenda_item_external_id=top.external_id,
        **felder,
    )


def _position(org: Organization, top: OParlAgendaItem, position: str, **felder: Any) -> AgendaItemPosition:
    begruendung = felder.pop("begruendung", "")
    eintrag = AgendaItemPosition(organization=org, agenda_item=top, position=position, **felder)
    if begruendung:
        cast(Any, eintrag).set_reasoning_encrypted(begruendung)
    eintrag.save()
    return eintrag


@pytest.fixture
def welt(org: Organization, make_member: Any) -> Welt:
    source = OParlSource.objects.create(name="Neu-RIS", url=f"{RIS}/system")
    body = OParlBody.objects.create(external_id=_kennung("bodies"), source=source, name="Musterstadt")
    org.body = body
    org.work_new_design = True
    org.save(update_fields=["body", "work_new_design"])
    ausschuss = OParlOrganization.objects.create(external_id=_kennung("org"), body=body, name="Hauptausschuss")
    rat = OParlOrganization.objects.create(external_id=_kennung("org"), body=body, name="Rat")
    jetzt = timezone.now()
    sitzung = OParlMeeting.objects.create(
        external_id=_kennung("meetings"),
        body=body,
        name="Sitzung",
        start=jetzt - timedelta(days=10),
        location_name="Rathaus, Saal 2",
    )
    sitzung.organizations.add(ausschuss)
    ratssitzung = OParlMeeting.objects.create(
        external_id=_kennung("meetings"), body=body, name="Sitzung", start=jetzt + timedelta(days=5)
    )
    ratssitzung.organizations.add(rat)
    top_a = OParlAgendaItem.objects.create(
        external_id=_kennung("items"), meeting=sitzung, number="10", order=2, name="Feuerwehr", result="vertagt"
    )
    top_b = OParlAgendaItem.objects.create(
        external_id=_kennung("items"), meeting=sitzung, number="2", order=1, name="Radwege"
    )
    top_rat = OParlAgendaItem.objects.create(
        external_id=_kennung("items"), meeting=ratssitzung, number="4", order=1, name="Feuerwehr im Rat"
    )
    vorlage = OParlPaper.objects.create(
        external_id=_kennung("papers"),
        body=body,
        name="Feuerwehrbedarfsplan",
        reference="V/1",
        paper_type="Beschlussvorlage",
        date=date.today() - timedelta(days=20),
        locations=[{"lat": 51.9, "lon": 7.6, "name": "Feuerwache Nord"}],
    )
    zweite = OParlPaper.objects.create(
        external_id=_kennung("papers"), body=body, name="Radwegekonzept", reference="V/2", date=date.today()
    )
    _beratung(sitzung, top_a, vorlage, role="Vorberatung")
    _beratung(ratssitzung, top_rat, vorlage, role="Entscheidung", authoritative=True)
    _beratung(sitzung, top_b, zweite)
    _beratung(sitzung, top_a, zweite)  # zwei Vorlagen unter einem Punkt
    OParlFile.objects.create(
        external_id=_kennung("files"),
        body=body,
        paper=vorlage,
        name="Anlage Bedarfsplan",
        access_url="https://ris.neu.example/datei.pdf",
        mime_type="application/pdf",
    )
    person = OParlPerson.objects.create(external_id=_kennung("persons"), body=body, name="Erika Beispiel")
    OParlMembership.objects.create(
        external_id=_kennung("memberships"), person=person, organization=ausschuss, role="Vorsitz"
    )
    vorsitz = make_member(org, [], email="vorsitz-neu@example.org", is_admin=True)
    vorsitz.followed_organizations.add(ausschuss)
    vorsitz.oparl_person = person
    vorsitz.save(update_fields=["oparl_person"])
    leser = make_member(org, LESER_RECHTE, email="leser-neu@example.org")
    return Welt(
        org, vorsitz, leser, body, ausschuss, rat, sitzung, ratssitzung, top_a, top_b, top_rat, vorlage, zweite, person
    )


def _seite(client_for: Any, mitglied: Membership, name: str, query: dict[str, str] | None = None, **kwargs: Any) -> Any:
    url = reverse(name, kwargs={"org_slug": mitglied.organization.slug, **kwargs})
    antwort = client_for(mitglied.user).get(url, query or {})
    assert antwort.status_code == 200
    return antwort


SEITEN = [
    # Die Übersicht ist der Leerzustand der Suche (Issue #1823)
    ("work:ris_search", {}, "work/ris/partials/suche_start.html", "work/ris/search.html"),
    ("work:ris_meetings", {}, "work/ris/neu/sitzungen.html", "work/ris/meetings.html"),
    ("work:ris_meeting_detail", {"meeting_id": "sitzung"}, "work/ris/neu/sitzung.html", "work/ris/meeting_detail.html"),
    ("work:ris_papers", {}, "work/ris/neu/vorgaenge.html", "work/ris/papers.html"),
    ("work:ris_paper_detail", {"paper_id": "vorlage"}, "work/ris/neu/vorgang.html", "work/ris/paper_detail.html"),
    ("work:ris_organizations", {}, "work/ris/neu/gremien.html", "work/ris/organizations.html"),
    (
        "work:ris_organization_detail",
        {"org_id": "ausschuss"},
        "work/ris/neu/gremium.html",
        "work/ris/organization_detail.html",
    ),
    ("work:ris_persons", {}, "work/ris/neu/personen.html", "work/ris/persons.html"),
    ("work:ris_person_detail", {"person_id": "person"}, "work/ris/neu/person.html", "work/ris/person_detail.html"),
]


@pytest.mark.parametrize("neu", [True, False], ids=["neu", "bisher"])
@pytest.mark.parametrize(("name", "kwargs", "neue_vorlage", "alte_vorlage"), SEITEN, ids=[s[0] for s in SEITEN])
def test_vorlage_folgt_dem_schalter(
    welt: Welt, client_for: Any, name: str, kwargs: dict[str, str], neue_vorlage: str, alte_vorlage: str, neu: bool
) -> None:
    welt.org.work_new_design = neu
    welt.org.save(update_fields=["work_new_design"])
    werte: dict[str, Any] = {schluessel: getattr(welt, wert).pk for schluessel, wert in kwargs.items()}

    for mitglied in (welt.vorsitz, welt.leser):
        vorlagen = [t.name for t in _seite(client_for, mitglied, name, **werte).templates]
        assert (neue_vorlage if neu else alte_vorlage) in vorlagen
        assert (alte_vorlage if neu else neue_vorlage) not in vorlagen


def test_vorgang_mit_stand_verlauf_dokumentzeile_und_fuer_die_fraktion(welt: Welt, client_for: Any) -> None:
    _position(welt.org, welt.top_a, "amended", is_final=True, outcome="deferred", begruendung="Erst Kosten klären")
    _position(welt.org, welt.top_rat, "for")
    AgendaItemNote.objects.create(organization=welt.org, agenda_item=welt.top_a, author=welt.vorsitz)
    Motion.objects.create(
        organization=welt.org,
        author=welt.vorsitz,
        title="Änderungsantrag Feuerwache",
        status="draft",
        parent_paper=welt.vorlage,
    )

    html = _seite(client_for, welt.vorsitz, "work:ris_paper_detail", paper_id=welt.vorlage.pk).content.decode()

    # Stand-Satz und Zeitstrahl wie in Insight, Verlauf verlinkt die Sitzungen in Work
    assert "Stand:</span> Am " in html and "vertagt" in html and "Nächste Beratung am" in html
    assert 'data-testid="vorgang-verlauf"' in html
    assert (
        reverse("work:ris_meeting_detail", kwargs={"org_slug": welt.org.slug, "meeting_id": welt.ratssitzung.pk})
        in html
    )
    # Dokumentzeile von Insight: Ansehen und Herunterladen über den Dateiabruf von mandari
    assert 'x-data="documentText"' in html and "Anlage Bedarfsplan" in html and "?download=1" in html
    # Für die Fraktion: Positionen je Beratung mit Ergebnis und Begründung, Notiz, Dokument, Vorbereitung
    assert "Mit Änderungsantrag" in html and "endgültig" in html and "Ergebnis: Vertagt" in html
    assert "Erst Kosten klären" in html and "Zustimmung" in html
    assert "1 Notiz zu den Tagesordnungspunkten" in html
    assert "Änderungsantrag Feuerwache" in html and "Änderungsantrag zu dieser Vorlage" in html
    assert (
        reverse("work:meeting_prepare", kwargs={"org_slug": welt.org.slug, "meeting_id": welt.ratssitzung.pk}) in html
    )
    # Bisherige Wege bleiben: Karte für die Orte, neues Dokument, Angaben aus dem RIS
    assert "Feuerwache Nord" in html and reverse("work:ris_map", kwargs={"org_slug": welt.org.slug}) in html
    assert reverse("work:document_create", kwargs={"org_slug": welt.org.slug}) in html
    assert "Vorlagen-Nr." in html and "Beschlussvorlage" in html


def test_vorgang_mit_geplanter_beratung_und_voraussichtlicher_sitzung(welt: Welt, client_for: Any) -> None:
    """
    Die Quelle nennt für den Rat nur Gremium und Rolle. Die Ratssitzung mit veröffentlichter Tagesordnung ist es nicht,
    voraussichtlich ist die nächste ohne Tagesordnung; der Eintrag verlinkt keine Sitzung.
    """
    termin = timezone.now() + timedelta(days=12)
    naechste = OParlMeeting.objects.create(
        external_id=_kennung("meetings"), body=welt.body, name="Sitzung", start=termin
    )
    naechste.organizations.add(welt.rat)
    OParlConsultation.objects.create(
        external_id=_kennung("consultations"),
        body=welt.body,
        paper=welt.zweite,
        role="Entscheidung",
        raw_json={"organization": [welt.rat.external_id]},
    )

    html = _seite(client_for, welt.vorsitz, "work:ris_paper_detail", paper_id=welt.zweite.pk).content.decode()

    anfang = html.index('data-testid="vorgang-verlauf"')
    verlauf = html[anfang : html.index("</ol>", anfang)]
    assert ">voraussichtlich<" in verlauf and timezone.localtime(termin).strftime("%d.%m.%Y") in verlauf
    assert "Entscheidung, noch nicht auf der Tagesordnung." in verlauf
    assert verlauf.index("Hauptausschuss") < verlauf.index(">voraussichtlich<")
    for sitzung in (welt.ratssitzung, naechste):
        ziel = reverse("work:ris_meeting_detail", kwargs={"org_slug": welt.org.slug, "meeting_id": sitzung.pk})
        assert ziel not in verlauf


def test_vorgang_ohne_vorbereitungsrecht_ohne_positionen_und_notizen(welt: Welt, client_for: Any) -> None:
    _position(welt.org, welt.top_a, "against", begruendung="Vertraulich in der Fraktion")

    html = _seite(client_for, welt.leser, "work:ris_paper_detail", paper_id=welt.vorlage.pk).content.decode()

    assert "Stand:</span>" in html and "Für die Fraktion" in html
    assert "Vertraulich in der Fraktion" not in html and "Ablehnung" not in html
    assert (
        reverse("work:meeting_prepare", kwargs={"org_slug": welt.org.slug, "meeting_id": welt.ratssitzung.pk})
        not in html
    )


def test_positionen_anderer_organisationen_bleiben_fremd(welt: Welt, client_for: Any) -> None:
    andere = cast(Organization, cast(Any, factories.OrganizationFactory)(name="Andere Fraktion"))
    _position(andere, welt.top_a, "against", begruendung="Fremde Begründung")

    seiten: list[tuple[str, dict[str, Any]]] = [
        ("work:ris_paper_detail", {"paper_id": welt.vorlage.pk}),
        ("work:ris_meeting_detail", {"meeting_id": welt.sitzung.pk}),
        ("work:ris_papers", {}),
    ]
    for name, kwargs in seiten:
        html = _seite(client_for, welt.vorsitz, name, **kwargs).content.decode()
        assert "Fremde Begründung" not in html and "Ablehnung" not in html


def test_sitzung_mit_allen_vorlagen_je_punkt_und_position(welt: Welt, client_for: Any) -> None:
    _position(welt.org, welt.top_a, "for", is_final=True)
    AgendaItemNote.objects.create(organization=welt.org, agenda_item=welt.top_a, author=welt.vorsitz)
    AgendaItemNote.objects.create(organization=welt.org, agenda_item=welt.top_a, author=welt.vorsitz)

    html = _seite(client_for, welt.vorsitz, "work:ris_meeting_detail", meeting_id=welt.sitzung.pk).content.decode()

    # Natürliche Reihenfolge (2 vor 10), beide Vorlagen unter TOP 10
    assert html.index("Radwege") < html.index("Feuerwehr")
    assert (
        html.count(reverse("work:ris_paper_detail", kwargs={"org_slug": welt.org.slug, "paper_id": welt.zweite.pk}))
        >= 2
    )
    assert "Ergebnis: vertagt" in html
    assert "Für die Fraktion: " in html and "Zustimmung" in html and "2 Notizen" in html
    assert "Positionen zu 1 von 2 Vorlagen" in html
    # Bisherige Wege: Vorbereitung, Kalender, Gremien, Stand der Quelle
    assert reverse("work:meeting_prepare", kwargs={"org_slug": welt.org.slug, "meeting_id": welt.sitzung.pk}) in html
    assert reverse("work:meetings_calendar", kwargs={"org_slug": welt.org.slug}) in html
    assert (
        reverse("work:ris_organization_detail", kwargs={"org_slug": welt.org.slug, "org_id": welt.ausschuss.pk}) in html
    )
    assert "Rathaus, Saal 2" in html


def test_sitzung_ohne_geloeschte_und_zurueckgenommene_punkte_wie_insight(welt: Welt, client_for: Any) -> None:
    # Von mandari Session zurückgenommen (etwa nachträglich nichtöffentlich gestellt) und in der Quelle gelöscht
    session = "https://mandari.example/session/stadt/api/oparl"
    zurueckgenommen = OParlAgendaItem.objects.create(
        external_id=f"{session}/agendaitem/{uuid.uuid4()}",
        meeting=welt.sitzung,
        number="3",
        name="Grundstücksangelegenheit Nordviertel",
        deleted=True,
    )
    OParlAgendaItem.objects.create(
        external_id=_kennung("items"), meeting=welt.sitzung, number="4", name="Gestrichener Punkt", deleted=True
    )
    _position(welt.org, zurueckgenommen, "against")

    html = _seite(client_for, welt.vorsitz, "work:ris_meeting_detail", meeting_id=welt.sitzung.pk).content.decode()

    tagesordnung = html[html.index('data-testid="tagesordnung"') :]
    tagesordnung = tagesordnung[: tagesordnung.index("</ol>")]
    assert "Radwege" in tagesordnung and "Feuerwehr" in tagesordnung
    assert "Grundstücksangelegenheit" not in html and "Gestrichener Punkt" not in html
    assert "2 Punkte" in html
    # Die Vorbereitung zeigt weiter alle Punkte, die Position der Organisation bleibt dort erreichbar
    vorbereitung = reverse("work:meeting_prepare", kwargs={"org_slug": welt.org.slug, "meeting_id": welt.sitzung.pk})
    assert vorbereitung in html
    assert str(zurueckgenommen.pk) in client_for(welt.vorsitz.user).get(vorbereitung).content.decode()


def test_listen_mit_stand_und_fuer_die_fraktion(welt: Welt, client_for: Any) -> None:
    _position(welt.org, welt.top_rat, "abstain")
    Motion.objects.create(
        organization=welt.org,
        author=welt.vorsitz,
        title="Antrag Radwege",
        status="submitted",
        related_paper=welt.zweite,
    )

    vorgaenge = _seite(client_for, welt.vorsitz, "work:ris_papers").content.decode()
    assert "Enthaltung" in vorgaenge and "Antrag Radwege" in vorgaenge
    assert "Nächste Beratung am" in vorgaenge  # Stand-Satz je Vorgang

    sitzungen = _seite(client_for, welt.vorsitz, "work:ris_meetings", {"view": "past"}).content.decode()
    assert "Positionen zu 0 von 2 Vorlagen" in sitzungen
    assert (
        reverse("work:meeting_prepare", kwargs={"org_slug": welt.org.slug, "meeting_id": welt.sitzung.pk}) in sitzungen
    )
    assert "view=upcoming" in sitzungen and "view=all" in sitzungen

    gremien = _seite(client_for, welt.vorsitz, "work:ris_organizations", {"tab": "all"}).content.decode()
    assert "Ihr Gremium" in gremien

    personen = _seite(client_for, welt.vorsitz, "work:ris_persons").content.decode()
    assert "Ihre Organisation" in personen
    # Ohne Recht auf die Mitgliederliste kein Hinweis auf verknüpfte Konten
    assert "Ihre Organisation" not in _seite(client_for, welt.leser, "work:ris_persons").content.decode()

    uebersicht = _seite(client_for, welt.vorsitz, "work:ris_search").content.decode()
    assert "2 Vorgänge" in uebersicht and "Hauptausschuss" in uebersicht and "Antrag Radwege" in uebersicht


def test_gremium_und_person_zeigen_die_eigene_organisation(welt: Welt, client_for: Any) -> None:
    gremium = _seite(
        client_for, welt.vorsitz, "work:ris_organization_detail", org_id=welt.ausschuss.pk
    ).content.decode()
    assert "Eines Ihrer Gremien." in gremium and "Aus Ihrer Organisation:" in gremium
    assert "Erika Beispiel" in gremium and "Vorsitz" in gremium

    person = _seite(client_for, welt.vorsitz, "work:ris_person_detail", person_id=welt.person.pk).content.decode()
    assert "Mitglied Ihrer Organisation" in person and "Hauptausschuss" in person

    leser_gremium = _seite(client_for, welt.leser, "work:ris_organization_detail", org_id=welt.ausschuss.pk)
    assert "Aus Ihrer Organisation:" not in leser_gremium.content.decode()


def test_vorgangsliste_ohne_abfrage_je_vorgang(welt: Welt, client_for: Any, django_assert_max_num_queries: Any) -> None:
    for nummer in range(20):
        vorgang = OParlPaper.objects.create(
            external_id=_kennung("papers"), body=welt.body, name=f"Vorgang {nummer}", date=date.today()
        )
        _beratung(welt.sitzung, welt.top_b, vorgang)
    client = client_for(welt.vorsitz.user)
    url = reverse("work:ris_papers", kwargs={"org_slug": welt.org.slug})
    client.get(url)  # Sitzung, Rahmen und Caches anwärmen

    with django_assert_max_num_queries(45):
        assert client.get(url).status_code == 200


# ---------------------------------------------------------------------------
# Gemeinsame Bausteine mit Insight (Issue #853)
# ---------------------------------------------------------------------------

#: Klassen der früheren Nachbauten für die RIS-Seiten (static/css/input.css), ersetzt durch die gemeinsamen Bausteine
EIGENE_KLASSEN = re.compile(
    r'class="[^"]*(\bwork-page-header\b|\bris-(h2|meta|link|titel|zeile|fraktion|feld|angaben)\b)'
)


@pytest.mark.parametrize(("name", "kwargs", "neue_vorlage", "alte_vorlage"), SEITEN, ids=[s[0] for s in SEITEN])
def test_kopfband_und_brotkrumen_aus_den_gemeinsamen_bausteinen(
    welt: Welt, client_for: Any, name: str, kwargs: dict[str, str], neue_vorlage: str, alte_vorlage: str
) -> None:
    werte: dict[str, Any] = {schluessel: getattr(welt, wert).pk for schluessel, wert in kwargs.items()}

    html = _seite(client_for, welt.vorsitz, name, **werte).content.decode()

    # Kopfband von Insight in der dichten Fassung (Titel 24 px), keine eigenen Klassen mehr
    assert re.search(r'<h1 (id="[^"]+" )?class="m-0 text-2xl font-semibold', html)
    assert not EIGENE_KLASSEN.search(html)
    # Die Brotkrumen enden auf jeder Seite mit der aktuellen Seite
    krumen = html[html.index('aria-label="Brotkrumen"') :]
    krumen = krumen[: krumen.index("</nav>")]
    assert krumen.count('aria-current="page"') == 1


def test_listen_sind_die_listen_von_insight_mit_zielen_in_work(welt: Welt, client_for: Any) -> None:
    slug = welt.org.slug
    PersonFraktion.objects.create(
        person=welt.person, body=welt.body, bezeichnung="Fraktion Mitte", quelle=PersonFraktion.QUELLE_EINBLENDUNG
    )
    _position(welt.org, welt.top_a, "for")  # ein Wert für die Spalte „Für die Fraktion“ der Vorgangsliste
    faelle = [
        ("work:ris_papers", {}, "vorgangsliste", "work:ris_paper_detail", {"paper_id": welt.vorlage.pk}),
        (
            "work:ris_meetings",
            {"view": "all"},
            "sitzungsliste",
            "work:ris_meeting_detail",
            {"meeting_id": welt.sitzung.pk},
        ),
        (
            "work:ris_organizations",
            {"tab": "all"},
            "gremienliste",
            "work:ris_organization_detail",
            {"org_id": welt.ausschuss.pk},
        ),
        ("work:ris_persons", {}, "personenliste", "work:ris_person_detail", {"person_id": welt.person.pk}),
    ]
    for name, query, testid, ziel, ziel_kwargs in faelle:
        html = _seite(client_for, welt.vorsitz, name, query).content.decode()
        liste = html[html.index(f'data-testid="{testid}"') :]
        liste = liste[: liste.index("</table>")]
        # Zeile wie in Insight (ganze Zeile klickbar), das Ziel liegt in Work, ohne Merkliste von Insight. Dokumente
        # öffnen wie auf der Vorgangsseite von Work über den gemeinsamen Dateiabruf (Issue #1103)
        assert f'data-href="{reverse(ziel, kwargs={"org_slug": slug, **ziel_kwargs})}"' in liste, name
        assert not re.search(r"/insight/(?!dokumente/)", liste) and "bookmarks" not in liste, name
        assert "Für die Fraktion</th>" in liste, name

    # Fraktion an Personen wie in Insight: auch aus der bestätigten Zuordnung, mit Quelle
    personen = _seite(client_for, welt.vorsitz, "work:ris_persons").content.decode()
    assert "Fraktion Mitte" in personen and "Live-Übertragung" not in personen
    person = _seite(client_for, welt.vorsitz, "work:ris_person_detail", person_id=welt.person.pk).content.decode()
    assert "Fraktion Mitte" in person and "Vorsitz, Hauptausschuss" in person
    gremium = _seite(client_for, welt.vorsitz, "work:ris_organization_detail", org_id=welt.ausschuss.pk)
    assert "Fraktion Mitte" in gremium.content.decode()


def test_vorgangsliste_und_uebersicht_mit_vorlage_und_anlagen_wie_die_vorgangsseite(
    welt: Welt, client_for: Any
) -> None:
    """Issue #1103: Hauptdokument und Anlagen unter dem Titel; zurückgenommene und gesperrte Anlagen fehlen."""
    haupt = OParlFile.objects.create(
        external_id=_kennung("files"),
        body=welt.body,
        paper=welt.vorlage,
        name="Vorlage Feuerwehrbedarfsplan",
        download_url="https://ris.neu.example/vorlage.pdf",
        mime_type="application/pdf",
        size=245760,
    )
    welt.vorlage.raw_json = {"mainFile": {"id": haupt.external_id}}
    welt.vorlage.save(update_fields=["raw_json"])
    OParlFile.objects.create(
        external_id="https://mandari.example/session/musterstadt/api/oparl/file/1",
        body=welt.body,
        paper=welt.vorlage,
        name="Zurückgenommene Anlage",
        download_url="https://mandari.example/datei.pdf",
        deleted=True,
    )
    OParlFile.objects.create(
        external_id=_kennung("files"),
        body=welt.body,
        paper=welt.vorlage,
        name="Entfernte Anlage",
        download_url="https://ris.neu.example/entfernt.pdf",
        source_missing_since=timezone.now(),
    )
    anlage = OParlFile.objects.get(name="Anlage Bedarfsplan")

    for name in ("work:ris_papers", "work:ris_search"):
        html = _seite(client_for, welt.leser, name).content.decode()
        zeile = html[html.index('data-testid="vorgang-dokumente"') :]
        zeile = zeile[: zeile.index("</details>")]
        assert f'href="/insight/dokumente/{haupt.pk}/preview/"' in zeile, name
        assert 'Vorlage<span class="sr-only"> V/1 öffnen,</span>' in zeile and "PDF, 240.0 KB" in zeile, name
        assert "1 Anlage" in zeile and f'href="/insight/dokumente/{anlage.pk}/preview/"' in zeile, name
        assert "Zurückgenommene Anlage" not in html and "Entfernte Anlage" not in html, name
        # Der zweite Vorgang hat keine Dokumente und keine Dokumentzeile
        assert html.count('data-testid="vorgang-dokumente"') == 1, name


def test_vorgangsliste_ohne_werte_fuer_die_fraktion_ohne_spalte(welt: Welt, client_for: Any) -> None:
    def kopf() -> str:
        html: str = _seite(client_for, welt.vorsitz, "work:ris_papers").content.decode()
        liste = html[html.index('data-testid="vorgangsliste"') :]
        return liste[: liste.index("</thead>")]

    # Keine Position und kein Dokument auf der Seite: die Spalte belegt keine Breite (Titel brechen nicht um)
    assert "Für die Fraktion" not in kopf()
    Motion.objects.create(
        organization=welt.org, author=welt.vorsitz, title="Antrag Radwege", status="draft", related_paper=welt.zweite
    )
    # Mit Wert erst ab 2xl als Spalte, darunter wie der Stand unter dem Titel (lange Titel brechen bei 1.280 px nicht um)
    assert 'max-2xl:hidden">Für die Fraktion</th>' in kopf()


def test_seitenwahl_von_insight_behaelt_die_filter(welt: Welt, client_for: Any) -> None:
    for nummer in range(30):
        OParlPaper.objects.create(
            external_id=_kennung("papers"), body=welt.body, name=f"Antrag {nummer}", paper_type="Antrag"
        )

    html = _seite(client_for, welt.vorsitz, "work:ris_papers", {"type": "Antrag"}).content.decode()

    assert 'aria-label="Seiten"' in html and 'aria-label="Nächste Seite"' in html
    assert "?type=Antrag&amp;page=2" in html and "min-w-8 h-8" in html


def test_sitzung_mit_niederschrift_uebertragung_und_sitzungsdateien_wie_insight(welt: Welt, client_for: Any) -> None:
    niederschrift = OParlFile.objects.create(
        external_id=_kennung("files"),
        body=welt.body,
        meeting=welt.sitzung,
        name="Niederschrift öffentlicher Teil",
        access_url="https://ris.neu.example/niederschrift.pdf",
        mime_type="application/pdf",
    )
    einladung = OParlFile.objects.create(
        external_id=_kennung("files"),
        body=welt.body,
        meeting=welt.sitzung,
        name="Einladung",
        access_url="https://ris.neu.example/einladung.pdf",
        mime_type="application/pdf",
        text_content="Einladung zur Sitzung",
    )
    OParlFile.objects.create(
        external_id=_kennung("files"), body=welt.body, meeting=welt.sitzung, name="Gelöschte Anlage", deleted=True
    )
    welt.sitzung.raw_json = {
        "resultsProtocol": niederschrift.external_id,
        "mandari:meetingFormat": "hybrid",
        "mandari:publicAccess": {"url": "https://stream.example/sitzung", "hint": "Ohne Anmeldung."},
    }
    welt.sitzung.save(update_fields=["raw_json"])

    html = _seite(client_for, welt.vorsitz, "work:ris_meeting_detail", meeting_id=welt.sitzung.pk).content.decode()

    # Niederschrift und Teilnahme der Öffentlichkeit aus denselben Bausteinen wie Insight
    assert 'data-testid="oeffentliche-niederschrift"' in html
    assert reverse("insight_core:insight:file_proxy", args=[niederschrift.pk]) in html
    assert (
        'data-testid="sitzungsformat"' in html
        and "Hybride Sitzung" in html
        and "https://stream.example/sitzung" in html
    )
    # Dichte Fassung: Abschnitte ohne Trennlinie, Textlinks statt weiterer Hauptaktionen neben
    # „Sitzung vorbereiten“ im Kopf
    seitenspalte = html[html.index('aria-label="Für die Fraktion, Unterlagen und Angaben"') :]
    seitenspalte = seitenspalte[: seitenspalte.index("</aside>")]
    assert seitenspalte.count("rounded-xl border") == 1, "nur „Für die Fraktion“ ist eine eigene Fläche"
    assert "bg-primary text-primary-foreground" not in seitenspalte
    for testid, link in (("oeffentliche-niederschrift", "Herunterladen"), ("sitzungsformat", "Zur Übertragung")):
        abschnitt = seitenspalte[seitenspalte.index(f'data-testid="{testid}"') :]
        abschnitt = abschnitt[: abschnitt.index("</section>")]
        assert link in abschnitt and "text-primary-700" in abschnitt and "border-b" not in abschnitt, testid
    insight = client_for(welt.vorsitz.user).get(f"/insight/termine/{welt.sitzung.pk}/").content.decode()
    karte = insight[insight.index('data-testid="oeffentliche-niederschrift"') :]
    assert "bg-primary text-primary-foreground" in karte[: karte.index("</section>")]
    # Übrige Sitzungsdateien als Dokumentzeilen; die Niederschrift steht nicht doppelt, Gelöschtes fehlt
    dateien = html[html.index('data-testid="sitzungsdateien"') :]
    dateien = dateien[: dateien.index("</ul>")]
    assert "Einladung" in dateien and reverse("insight_core:insight:file_proxy", args=[einladung.pk]) in dateien
    assert 'x-data="documentText"' in dateien and "Niederschrift öffentlicher Teil" not in dateien
    assert "Gelöschte Anlage" not in html


@pytest.mark.parametrize("neu", [True, False], ids=["neu", "bisher"])
def test_sitzung_verlinkt_die_live_seite(welt: Welt, client_for: Any, settings: Any, neu: bool) -> None:
    """Live-Übertragung auf der Sitzungsseite (Issue #951): nur mit Live-Seite, in neuem Fenster, beide Bilder."""
    from hub.live.models import Broadcast, BroadcastSource, BroadcastStatus

    welt.org.work_new_design = neu
    welt.org.save(update_fields=["work_new_design"])
    live = reverse("insight_core:insight:meeting_live", args=[welt.ratssitzung.pk])
    seite = "work:ris_meeting_detail"
    assert live not in _seite(client_for, welt.vorsitz, seite, meeting_id=welt.ratssitzung.pk).content.decode()

    settings.LIVE_UEBERTRAGUNG_AKTIV = True
    quelle = BroadcastSource.objects.create(
        body=welt.body, organization=welt.rat, provider="3q", identifier="x", active=True
    )
    html = _seite(client_for, welt.vorsitz, seite, meeting_id=welt.ratssitzung.pk).content.decode()
    link = re.search(r'<a [^>]*href="' + re.escape(live) + r'"[^>]*>(.*?)</a>', html, re.DOTALL)
    assert link is not None and 'target="_blank"' in link.group(0) and 'rel="noopener noreferrer"' in link.group(0)
    assert "Live-Übertragung" in link.group(1) and "läuft jetzt" not in link.group(1)
    assert "(öffnet in neuem Fenster)" in link.group(1)

    Broadcast.objects.create(source=quelle, meeting=welt.ratssitzung, status=BroadcastStatus.LIVE)
    html = _seite(client_for, welt.vorsitz, seite, meeting_id=welt.ratssitzung.pk).content.decode()
    assert "Live-Übertragung, läuft jetzt" in html
    # Sitzung eines anderen Gremiums ohne Quelle: kein Link
    andere = reverse("insight_core:insight:meeting_live", args=[welt.sitzung.pk])
    assert andere not in _seite(client_for, welt.vorsitz, seite, meeting_id=welt.sitzung.pk).content.decode()


def test_vorgang_mit_zusammenfassung_aus_dem_baustein_von_insight(welt: Welt, client_for: Any) -> None:
    welt.vorlage.summary = "Kurz gesagt: eine neue Feuerwache im Norden."
    welt.vorlage.save(update_fields=["summary"])

    html = _seite(client_for, welt.vorsitz, "work:ris_paper_detail", paper_id=welt.vorlage.pk).content.decode()

    zusammenfassung = html[html.index('data-testid="vorgang-zusammenfassung"') :]
    assert "Kurz gesagt: eine neue Feuerwache" in zusammenfassung
    assert "Sie kann Fehler enthalten." in zusammenfassung
    assert '<h2 class="text-base font-semibold' in zusammenfassung
    # Maschinenlesbar gekennzeichnet (EU AI Act Art. 50, Issue #938)
    ki_text = zusammenfassung[zusammenfassung.index('data-ai-generated="true"') :]
    assert ki_text.index("Kurz gesagt") < ki_text.index("</div>")


def test_vorgang_im_bisherigen_rahmen_kennzeichnet_die_ki_zusammenfassung(welt: Welt, client_for: Any) -> None:
    """EU AI Act Art. 50 (Issue #938): auch die bisherige Vorgangsseite nennt die KI, sichtbar und im HTML."""
    welt.org.work_new_design = False
    welt.org.save(update_fields=["work_new_design"])
    welt.vorlage.summary = "Kurz gesagt: eine neue Feuerwache im Norden."
    welt.vorlage.save(update_fields=["summary"])

    html = _seite(client_for, welt.vorsitz, "work:ris_paper_detail", paper_id=welt.vorlage.pk).content.decode()

    assert '<p class="text-gray-600 dark:text-gray-400" data-ai-generated="true">Kurz gesagt: eine neue' in html
    assert "Die Zusammenfassung wurde mit Hilfe von KI erstellt. Sie kann Fehler enthalten." in html


@pytest.mark.parametrize(
    ("name", "objekt", "kwarg", "vorgabe", "bekannt"),
    [
        ("work:ris_organization_detail", "ausschuss", "org_id", "members", "calendar"),
        ("work:ris_person_detail", "person", "person_id", "memberships", "info"),
    ],
)
def test_reiter_aus_der_adresse_nur_aus_der_festen_liste(
    welt: Welt, client_for: Any, name: str, objekt: str, kwarg: str, vorgabe: str, bekannt: str
) -> None:
    """Der Reiter (?tab=) steht in einem Alpine-Ausdruck: Unbekannte Werte fallen auf die Vorgabe zurück."""
    welt.org.work_new_design = False
    welt.org.save(update_fields=["work_new_design"])
    kwargs = {kwarg: getattr(welt, objekt).pk}

    fremd = _seite(client_for, welt.vorsitz, name, {"tab": "x'};window.kaputt=1;({a:'"}, **kwargs)
    assert fremd.context["active_tab"] == vorgabe
    html = fremd.content.decode()
    assert "window.kaputt" not in html
    assert f"x-data=\"{{ tab: '{vorgabe}' }}\"" in html

    gewaehlt = _seite(client_for, welt.vorsitz, name, {"tab": bekannt}, **kwargs)
    assert gewaehlt.context["active_tab"] == bekannt
    assert f"x-data=\"{{ tab: '{bekannt}' }}\"" in gewaehlt.content.decode()


@pytest.mark.parametrize("neu", [True, False], ids=["neu", "bisher"])
def test_aehnliche_vorgaenge_in_beiden_erscheinungsbildern(
    welt: Welt, client_for: Any, monkeypatch: pytest.MonkeyPatch, neu: bool
) -> None:
    """
    Issue #1694: inhaltlich verwandte Vorgänge der Kommunen der Fraktion, nur die, die es dort gibt; dazu ähnliche
    öffentliche Tagesordnungspunkte ohne Vorlage mit Sprung zum Punkt in seiner Sitzung.
    """
    from insight_search.vektor import suche as vektorsuche

    aufrufe: list[list[str] | None] = []
    geheim = OParlAgendaItem.objects.create(
        external_id=_kennung("items"), meeting=welt.sitzung, number="9", name="Personalangelegenheit", public=False
    )

    def aehnliche(vorgang_id: Any, body_ids: list[str] | None, limit: int = 5) -> vektorsuche.Aehnliche:
        aufrufe.append(body_ids)
        return vektorsuche.Aehnliche(
            vorgaenge=[str(welt.zweite.pk), str(uuid.uuid4())],
            tagesordnungspunkte=[str(welt.top_b.pk), str(geheim.pk), str(uuid.uuid4())],
        )

    monkeypatch.setattr(vektorsuche, "aehnliche", aehnliche)
    welt.org.work_new_design = neu
    welt.org.save(update_fields=["work_new_design"])

    html = _seite(client_for, welt.leser, "work:ris_paper_detail", paper_id=welt.vorlage.pk).content.decode()

    assert 'data-testid="aehnliche-vorgaenge"' in html
    ziel = reverse("work:ris_paper_detail", kwargs={"org_slug": welt.org.slug, "paper_id": welt.zweite.pk})
    assert ziel in html
    sitzung = reverse("work:ris_meeting_detail", kwargs={"org_slug": welt.org.slug, "meeting_id": welt.sitzung.pk})
    assert f"{sitzung}#top-{welt.top_b.pk}" in html and "TOP 2: Radwege" in html
    assert html.count('data-testid="aehnlicher-top"') == 1 and "Personalangelegenheit" not in html
    assert aufrufe and str(welt.vorlage.body_id) in (aufrufe[0] or [])


@pytest.mark.parametrize("neu", [True, False], ids=["neu", "bisher"])
def test_sprungmarke_je_tagesordnungspunkt_in_beiden_erscheinungsbildern(
    welt: Welt, client_for: Any, neu: bool
) -> None:
    """Treffer eines Tagesordnungspunkts (Suche, „Ähnliche Vorgänge“) springen zu ihm: Anker top-<Kennung>."""
    welt.org.work_new_design = neu
    welt.org.save(update_fields=["work_new_design"])

    html = _seite(client_for, welt.leser, "work:ris_meeting_detail", meeting_id=welt.sitzung.pk).content.decode()

    assert f'id="top-{welt.top_a.pk}"' in html and f'id="top-{welt.top_b.pk}"' in html
