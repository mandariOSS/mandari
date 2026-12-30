# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Reiter „Beratungsverlauf“ der Sitzungsvorbereitung (Issue #1855, ``AgendaVerlaufAPIView``).

Der Weg der Vorlage eines TOPs: Stand-Satz, Einbringung, jede Beratung mit Gremium, Datum, Zustand, Ergebnis und der
Position der eigenen Organisation (nie der einer anderen), die Station dieser Sitzung gekennzeichnet, die übrigen mit
dem Weg in ihre Vorbereitung. TOP ohne Vorlage: kein Verlauf. Recht „Sitzungen vorbereiten“, Mandantengrenze.

Sonderwege (``apps.work.ris.weg``): vertagt, verwiesen, abgesetzt, zurückgezogen, mehrere Gremien am selben Tag, neue
Fassung, nichtöffentliche Beratung, Kommune ohne Beratungsfolge. Recherche und Fraktionssitzung nennen denselben Stand.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, cast

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.common.tests.factories import OrganizationFactory
from apps.work.meetings.models import AgendaItemPosition
from apps.work.meetings.serializers import set_encrypted
from apps.work.ris import weg as wege
from apps.work.tests.befehlshilfen import angemeldet
from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlFile,
    OParlMeeting,
    OParlOrganization,
    OParlPaper,
    OParlSource,
)

pytestmark = pytest.mark.django_db

RIS = "https://ris.example.org"
RECHTE = ["meetings.view", "meetings.prepare"]


def _koerperschaft(org: Any, kennung: str) -> OParlBody:
    quelle = OParlSource.objects.create(name=f"RIS {kennung}", url=f"{RIS}/{kennung}/system")
    body = OParlBody.objects.create(external_id=f"{RIS}/{kennung}/body", source=quelle, name=f"Stadt {kennung}")
    org.body = body
    org.save(update_fields=["body"])
    return body


def _sitzung(body: OParlBody, nr: int, gremium: str, tage: int) -> OParlMeeting:
    meeting = OParlMeeting.objects.create(
        external_id=f"{RIS}/a/meeting/{nr}", body=body, name=gremium, start=timezone.now() + timedelta(days=tage)
    )
    meeting.organizations.add(
        OParlOrganization.objects.create(external_id=f"{RIS}/a/org/{nr}", body=body, name=gremium)
    )
    return meeting


@pytest.fixture
def weg(org: Any) -> dict[str, Any]:
    """Vorlage, im Ausschuss vor zehn Tagen beraten (Ergebnis zugestimmt), in fünf Tagen im Rat zur Entscheidung."""
    body = _koerperschaft(org, "a")
    ausschuss = _sitzung(body, 1, "Ausschuss für Umwelt", -10)
    rat = _sitzung(body, 2, "Rat", 5)
    top_ausschuss = OParlAgendaItem.objects.create(
        external_id=f"{RIS}/a/agenda/1", meeting=ausschuss, number="4", name="Radweg", order=4, result="zugestimmt"
    )
    top_rat = OParlAgendaItem.objects.create(
        external_id=f"{RIS}/a/agenda/2", meeting=rat, number="7", name="Radweg", order=7
    )
    ohne_vorlage = OParlAgendaItem.objects.create(
        external_id=f"{RIS}/a/agenda/3", meeting=rat, number="8", name="Mitteilungen", order=8
    )
    vorlage = OParlPaper.objects.create(
        external_id=f"{RIS}/a/paper/1",
        body=body,
        name="Radweg Hauptstraße",
        reference="V/2026/12",
        paper_type="Beschlussvorlage",
        date=date(2026, 9, 1),
    )
    for nr, (sitzung, top, entscheidet) in enumerate(((ausschuss, top_ausschuss, False), (rat, top_rat, True)), 1):
        OParlConsultation.objects.create(
            external_id=f"{RIS}/a/consultation/{nr}",
            body=body,
            paper=vorlage,
            meeting_external_id=sitzung.external_id,
            agenda_item_external_id=top.external_id,
            role="Entscheidung" if entscheidet else "Vorberatung",
            authoritative=entscheidet,
        )
    return {
        "ausschuss": ausschuss,
        "rat": rat,
        "top_ausschuss": top_ausschuss,
        "top_rat": top_rat,
        "ohne_vorlage": ohne_vorlage,
        "vorlage": vorlage,
    }


def _url(org: Any, top: OParlAgendaItem) -> str:
    return reverse(
        "work:meeting_verlauf_api", kwargs={"org_slug": org.slug, "meeting_id": top.meeting_id, "item_id": top.id}
    )


def _position(org: Any, top: OParlAgendaItem, code: str, begruendung: str = "", **felder: Any) -> AgendaItemPosition:
    position = AgendaItemPosition(organization=org, agenda_item=top, position=code, **felder)
    if begruendung:
        set_encrypted(position, "reasoning", begruendung)
    position.save()
    return position


def test_weg_der_vorlage_mit_stationen_und_positionen(org: Any, weg: dict[str, Any], make_member: Any) -> None:
    ich = make_member(org, RECHTE, email="verlauf@example.org")
    _position(org, weg["top_ausschuss"], "for", "Gut für den Radverkehr.", is_final=True)

    antwort = angemeldet(ich.user).get(_url(org, weg["top_rat"]))

    assert antwort.status_code == 200, antwort.content
    daten = antwort.json()
    assert daten["vorlage"] == {
        "name": "Radweg Hauptstraße",
        "reference": "V/2026/12",
        "paperType": "Beschlussvorlage",
        "url": reverse("work:ris_paper_detail", kwargs={"org_slug": org.slug, "paper_id": weg["vorlage"].pk}),
    }
    assert daten["stand"]
    assert daten["eingebracht"] == {
        "datum": "01.09.2026",
        "art": "Beschlussvorlage",
        "von": "",
        "dokument": None,
    }
    vorberatung, entscheidung = daten["stationen"]
    assert vorberatung["gremium"] == "Ausschuss für Umwelt"
    assert vorberatung["zustand"] == "latest" and vorberatung["zustandText"] == "zuletzt beraten"
    assert vorberatung["ergebnis"] == "zugestimmt"
    assert vorberatung["detail"] == "TOP 4, Vorberatung"
    assert vorberatung["hier"] is False and vorberatung["entscheidet"] is False
    assert vorberatung["vorbereitungUrl"] == (
        f"/work/{org.slug}/meetings/{weg['ausschuss'].id}/prepare/#top-{weg['top_ausschuss'].id}"
    )
    position = cast(dict[str, Any], vorberatung["position"])
    assert position["code"] == "for" and position["endgueltig"] is True
    assert position["label"] and position["begruendung"] == "Gut für den Radverkehr."
    # Die Station dieser Sitzung: gekennzeichnet, ohne Weg in die eigene Vorbereitung
    assert entscheidung["gremium"] == "Rat" and entscheidung["hier"] is True
    assert entscheidung["vorbereitungUrl"] == "" and entscheidung["entscheidet"] is True
    assert entscheidung["zustand"] == "upcoming" and entscheidung["position"] is None


def test_position_einer_anderen_organisation_bleibt_verborgen(org: Any, weg: dict[str, Any], make_member: Any) -> None:
    ich = make_member(org, RECHTE, email="verlauf@example.org")
    andere = cast(Any, OrganizationFactory)(name="Andere Fraktion", slug="andere-fraktion")
    andere.body = org.body
    andere.save(update_fields=["body"])
    _position(andere, weg["top_ausschuss"], "against", "Interne Begründung der anderen.")

    daten = angemeldet(ich.user).get(_url(org, weg["top_rat"])).json()

    assert [station["position"] for station in daten["stationen"]] == [None, None]
    assert "Interne Begründung" not in str(daten)


def test_top_ohne_vorlage_hat_keinen_verlauf(org: Any, weg: dict[str, Any], make_member: Any) -> None:
    ich = make_member(org, RECHTE, email="verlauf@example.org")

    daten = angemeldet(ich.user).get(_url(org, weg["ohne_vorlage"])).json()

    assert daten == {"vorlage": None, "stand": "", "eingebracht": None, "stationen": []}


def test_ohne_recht_zum_vorbereiten_kein_verlauf(org: Any, weg: dict[str, Any], make_member: Any) -> None:
    ich = make_member(org, ["meetings.view"], email="lesen@example.org")

    antwort = angemeldet(ich.user).get(_url(org, weg["top_rat"]))

    assert antwort.status_code in (302, 403)
    assert "Radweg Hauptstraße" not in antwort.content.decode()


def test_fremde_sitzung_404(org: Any, weg: dict[str, Any], make_member: Any) -> None:
    andere = cast(Any, OrganizationFactory)(name="Andere Fraktion", slug="andere-fraktion")
    _koerperschaft(andere, "b")
    fremd = make_member(andere, RECHTE, email="fremd@example.org")

    antwort = angemeldet(fremd.user).get(_url(andere, weg["top_rat"]))

    assert antwort.status_code == 404


# ---- Sonderwege ------------------------------------------------------------------------------------------------------


def _beratung(vorlage: OParlPaper, nr: int, gremium: str, tage: int, ergebnis: str = "", **felder: Any) -> Any:
    """Beratung der Vorlage in einem Gremium mit eigenem TOP; ``felder`` gehen an den Tagesordnungspunkt."""
    sitzung = _sitzung(vorlage.body, nr, gremium, tage)
    top = OParlAgendaItem.objects.create(
        external_id=f"{RIS}/a/agenda/{nr}", meeting=sitzung, number=str(nr), order=nr, result=ergebnis, **felder
    )
    OParlConsultation.objects.create(
        external_id=f"{RIS}/a/consultation/{nr}",
        body=vorlage.body,
        paper=vorlage,
        meeting_external_id=sitzung.external_id,
        agenda_item_external_id=top.external_id,
        role="Vorberatung",
    )
    return top


@pytest.fixture
def vorlage(org: Any) -> OParlPaper:
    body = _koerperschaft(org, "a")
    return OParlPaper.objects.create(
        external_id=f"{RIS}/a/paper/1",
        body=body,
        name="Radweg Hauptstraße",
        paper_type="Beschlussvorlage",
        date=timezone.localdate() - timedelta(days=60),
    )


@pytest.mark.parametrize(
    ("ergebnis", "sonderweg", "rest", "stand"),
    [
        ("vertagt", "vertagt", "", "Ein neuer Termin ist nicht bekannt."),
        ("einstimmig vertagt", "vertagt", "einstimmig vertagt", "Ein neuer Termin ist nicht bekannt."),
        ("von der Tagesordnung abgesetzt", "abgesetzt", "von der Tagesordnung abgesetzt", "Ein neuer Termin ist"),
        ("in den Hauptausschuss verwiesen", "verwiesen", "in den Hauptausschuss verwiesen", "noch nichts entschieden"),
        ("zurückgezogen", "zurückgezogen", "", "zurückgezogen."),
        ("einstimmig beschlossen", "", "einstimmig beschlossen", "einstimmig beschlossen."),
    ],
)
def test_sonderwege_als_wort_und_im_stand(
    org: Any, vorlage: OParlPaper, make_member: Any, ergebnis: str, sonderweg: str, rest: str, stand: str
) -> None:
    ich = make_member(org, RECHTE, email="verlauf@example.org")
    top = _beratung(vorlage, 1, "Verkehrsausschuss", -10, ergebnis)

    daten = angemeldet(ich.user).get(_url(org, top)).json()

    station = daten["stationen"][0]
    assert (station["sonderweg"], station["ergebnis"]) == (sonderweg, rest)
    assert station["zustandText"] == (sonderweg or "zuletzt beraten")
    assert stand in daten["stand"]
    # Offen geblieben: Die letzte Station sagt, dass kein Termin bekannt ist
    offen = sonderweg in ("vertagt", "abgesetzt", "verwiesen")
    assert [s["art"] for s in daten["stationen"]] == (["beratung", "luecke"] if offen else ["beratung"])


def test_vertagt_und_im_selben_gremium_wieder_angesetzt(org: Any, vorlage: OParlPaper, make_member: Any) -> None:
    ich = make_member(org, RECHTE, email="verlauf@example.org")
    _beratung(vorlage, 1, "Verkehrsausschuss", -10, "vertagt")
    wieder = _beratung(vorlage, 2, "Verkehrsausschuss", 10)

    daten = angemeldet(ich.user).get(_url(org, wieder)).json()

    assert [(s["gremium"], s["zustandText"], s["hier"]) for s in daten["stationen"]] == [
        ("Verkehrsausschuss", "vertagt", False),
        ("Verkehrsausschuss", "geplant", True),
    ]
    assert "vertagt. Nächste Beratung am" in daten["stand"] and "nicht bekannt" not in daten["stand"]


def test_mehrere_gremien_am_selben_tag(org: Any, vorlage: OParlPaper) -> None:
    for nr, bezirk in enumerate(("Nord", "Süd", "West"), 1):
        _beratung(vorlage, nr, f"Bezirksvertretung {bezirk}", -5, "empfohlen")
    beginn = timezone.localtime(timezone.now() - timedelta(days=5)).replace(hour=17, minute=0)
    for minute, sitzung in enumerate(OParlMeeting.objects.order_by("external_id")):
        OParlMeeting.objects.filter(pk=sitzung.pk).update(start=beginn + timedelta(minutes=minute))

    weg = wege.weg_der_vorlage(org, vorlage)
    assert "Bezirksvertretung West empfohlen. Am selben Tag auch in 2 weiteren Gremien beraten." in weg.stand

    # Entscheidet am selben Tag danach der Rat, genügt sein Wort
    OParlConsultation.objects.filter(external_id__endswith="/3").update(role="Entscheidung", authoritative=True)
    assert "Am selben Tag" not in wege.weg_der_vorlage(org, vorlage).stand


def test_neue_fassung_als_eigene_station(org: Any, vorlage: OParlPaper, make_member: Any) -> None:
    """Eine Ergänzungsvorlage und eine Austauschseite nach der Beratung; die Position gilt nicht ohne Weiteres weiter."""
    ich = make_member(org, RECHTE, email="verlauf@example.org")
    ausschuss = _beratung(vorlage, 1, "Verkehrsausschuss", -20, "empfohlen")
    rat = _beratung(vorlage, 2, "Rat", 10)
    _position(org, ausschuss, "for")
    heute = timezone.localdate()
    ergaenzung = OParlPaper.objects.create(
        external_id=f"{RIS}/a/paper/2",
        body=vorlage.body,
        name="Radweg Hauptstraße, 1. Ergänzung",
        reference="V/12/1",
        paper_type="Ergänzungsvorlage",
        date=heute - timedelta(days=8),
    )
    OParlPaper.objects.filter(pk=vorlage.pk).update(raw_json={"subordinatedPaper": [ergaenzung.external_id]})
    OParlFile.objects.create(
        external_id=f"{RIS}/a/file/1",
        body=vorlage.body,
        paper=vorlage,
        name="Austauschseite 3",
        file_date=heute - timedelta(days=4),
    )

    daten = angemeldet(ich.user).get(_url(org, rat)).json()

    arten = [(s["art"], s["gremium"]) for s in daten["stationen"]]
    assert arten == [
        ("beratung", "Verkehrsausschuss"),
        ("fassung", "Ergänzungsvorlage"),
        ("fassung", "Neue Fassung oder Ergänzung"),
        ("beratung", "Rat"),
    ]
    erste, zweite = daten["stationen"][1:3]
    tag = f"{heute - timedelta(days=20):%d.%m.%Y}"
    assert erste["hinweis"] == f"Die Position vom {tag} bezieht sich auf die frühere Fassung."
    assert erste["vorlageUrl"].endswith(f"/{ergaenzung.pk}/") and erste["vorbereitungUrl"] == ""
    assert zweite["detail"] == "Austauschseite 3" and zweite["hinweis"] == ""


def test_nichtoeffentliche_beratung(org: Any, vorlage: OParlPaper, make_member: Any) -> None:
    ich = make_member(org, RECHTE, email="verlauf@example.org")
    _beratung(vorlage, 1, "Vergabeausschuss", -10, public=False)
    rat = _beratung(vorlage, 2, "Rat", 10)

    daten = angemeldet(ich.user).get(_url(org, rat)).json()

    station = daten["stationen"][0]
    assert station["oeffentlich"] is False and station["detail"] == "TOP 1, Vorberatung, nichtöffentlich"
    assert "nichtöffentlich beraten." in daten["stand"]


def test_ohne_beratungsfolge_zaehlt_die_sitzung_des_punkts(org: Any, vorlage: OParlPaper, make_member: Any) -> None:
    """Manche Systeme nennen zur Beratung nur den Tagesordnungspunkt: Gremium und Termin kommen aus dessen Sitzung."""
    ich = make_member(org, RECHTE, email="verlauf@example.org")
    _beratung(vorlage, 1, "Verkehrsausschuss", -10, "empfohlen")
    rat = _beratung(vorlage, 2, "Rat", 10)
    OParlConsultation.objects.update(meeting_external_id=None, role=None)

    daten = angemeldet(ich.user).get(_url(org, rat)).json()

    assert [(s["gremium"], s["zustand"], s["hier"]) for s in daten["stationen"]] == [
        ("Verkehrsausschuss", "latest", False),
        ("Rat", "upcoming", True),
    ]
    assert "im Verkehrsausschuss empfohlen. Nächste Beratung am" in daten["stand"]


def test_punkt_nicht_mehr_auf_der_tagesordnung(org: Any, vorlage: OParlPaper) -> None:
    _beratung(vorlage, 1, "Verkehrsausschuss", 5, deleted=True)
    station = wege.weg_der_vorlage(org, vorlage).stationen[0]
    assert station.hinweis == "Der Punkt steht nicht mehr auf der Tagesordnung."


def test_abweichung_rede_und_eigener_antrag(org: Any, vorlage: OParlPaper, make_member: Any) -> None:
    from apps.work.motions.models import Motion

    ich = make_member(org, [*RECHTE, "motions.view"], email="verlauf@example.org")
    ausschuss = _beratung(vorlage, 1, "Verkehrsausschuss", -20, "abgelehnt")
    rat = _beratung(vorlage, 2, "Rat", 10)
    _position(org, ausschuss, "for", outcome="rejected", speaker=ich)
    Motion.objects.create(
        organization=org, author=ich, title="Radweg jetzt", related_paper=vorlage, visibility="organization"
    )

    daten = angemeldet(ich.user).get(_url(org, rat)).json()

    position = daten["stationen"][0]["position"]
    assert position["abweichend"] is True and position["rede"] == ich.user.get_display_name()
    assert daten["eingebracht"]["dokument"]["titel"] == "Radweg jetzt"


def test_recherche_und_vorbereitung_nennen_denselben_stand(org: Any, vorlage: OParlPaper, make_member: Any) -> None:
    ich = make_member(org, [*RECHTE, "ris.view"], email="verlauf@example.org")
    top = _beratung(vorlage, 1, "Verkehrsausschuss", -10, "in den Rat verwiesen")
    _position(org, top, "for", "Gut für den Radverkehr.")
    client = angemeldet(ich.user)

    stand = client.get(_url(org, top)).json()["stand"]
    html = client.get(
        reverse("work:ris_paper_detail", kwargs={"org_slug": org.slug, "paper_id": vorlage.pk})
    ).content.decode()

    assert stand in html and "Damit ist noch nichts entschieden." in stand
    assert "Beschlussvorlage eingebracht" in html and "Kein Termin bekannt" in html
    assert "Gut für den Radverkehr." in html


def test_zahl_der_abfragen_waechst_nicht_mit_den_beratungen(
    org: Any, vorlage: OParlPaper, django_assert_max_num_queries: Any
) -> None:
    for nr in range(1, 7):
        _beratung(vorlage, nr, f"Ausschuss {nr}", nr - 10, "empfohlen")
    with django_assert_max_num_queries(14):
        wege.weg_der_vorlage(org, vorlage)
