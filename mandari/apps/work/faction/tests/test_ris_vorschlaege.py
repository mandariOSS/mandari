# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vorlagen aus dem Ratsinformationssystem als Vorschläge der Fraktionssitzung und der Weg des Beschlusses zurück in die
Vorbereitung der Ratssitzung (Issue #1826).

Abgleich: richtige Sitzung, eigene Gremien, keine Dubletten, abgelehnte nicht noch einmal, Umzug nach einer Absage,
Ratspunkt nachtragen, Schalter, Mandantengrenze. Entscheiden: gesammelt über Seite und Befehl, Rechte, Vereidigung,
Import übernimmt den Vorschlag. Rückfluss: Station im Beratungsverlauf mit der Sichtbarkeit des TOPs.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.common.feldverschluesselung import filtern
from apps.common.tests.factories import OrganizationFactory
from apps.work.faction import ratssitzung, ris_vorschlaege
from apps.work.faction.models import FactionAgendaItem, FactionDecision, FactionMeeting, FactionMeetingType
from apps.work.notifications.models import Notification
from apps.work.tests.befehlshilfen import api
from insight_core.models import OParlAgendaItem

from .ratsinfo import Ratsinfo

pytestmark = pytest.mark.django_db

ANNEHMEN = "work.factionmeeting.accept_proposals"
ABLEHNEN = "work.factionmeeting.reject_proposals"
VORSITZ = [
    "agenda.approve",
    "agenda.create",
    "faction.view_public",
    "faction.edit",
    "meetings.view",
    "meetings.prepare",
    "faction.manage",
]
MITGLIED = ["faction.view_public", "meetings.view", "meetings.prepare"]


def _organisation(**angaben: Any) -> Any:
    return cast(Any, OrganizationFactory)(**angaben)


def _fraktionssitzung(org: Any, tage: float, **felder: Any) -> FactionMeeting:
    return FactionMeeting.objects.create(
        organization=org,
        title="Fraktionssitzung",
        start=timezone.now() + timedelta(days=tage),
        **{"status": "planned", **felder},
    )


def _vorschlaege(org: Any) -> list[FactionAgendaItem]:
    return list(FactionAgendaItem.objects.filter(meeting__organization=org, proposal_source="ris").order_by("pk"))


@pytest.fixture
def welt(org: Any, make_member: Any) -> SimpleNamespace:
    """Kommune mit Umweltausschuss (zugeordnet) und Bauausschuss (nicht zugeordnet); Fraktionssitzung in drei Tagen."""
    ris = Ratsinfo("a")
    org.body = ris.body
    org.save(update_fields=["body"])
    umwelt, bau = ris.gremium("Umweltausschuss"), ris.gremium("Bauausschuss")
    vorsitz = make_member(org, VORSITZ, email="vorsitz@example.org")
    mitglied = make_member(org, MITGLIED, email="mitglied@example.org")
    mitglied.oparl_committees.add(umwelt)
    return SimpleNamespace(
        org=org,
        ris=ris,
        umwelt=umwelt,
        bau=bau,
        vorsitz=vorsitz,
        mitglied=mitglied,
        sitzung=_fraktionssitzung(org, 3),
        ausschuss=ris.sitzung(umwelt, 7),
    )


def _vereidigt(member: Any) -> Any:
    rolle = member.roles.get()
    from apps.tenants.models import Permission

    rolle.permissions.add(Permission.objects.get_or_create(codename="faction.view_non_public")[0])
    member.is_sworn_in = True
    member.save(update_fields=["is_sworn_in"])
    return type(member).objects.get(pk=member.pk)


# ---- Abgleich ------------------------------------------------------------------------------------------------------


def test_vorlage_wird_vorschlag_der_sitzung_davor(welt: SimpleNamespace) -> None:
    _fraktionssitzung(welt.org, 10)  # nach der Beratung
    vorlage = welt.ris.vorlage("Radweg Hauptstraße")
    punkt = welt.ris.beraten(vorlage, welt.ausschuss)

    ergebnis = ris_vorschlaege.abgleichen(welt.org)

    (item,) = ergebnis.vorgeschlagen
    item.refresh_from_db()
    assert (item.meeting_id, item.title, item.proposal_status) == (welt.sitzung.pk, vorlage.name, "proposed")
    assert item.related_agenda_item == punkt and list(item.related_papers.all()) == [vorlage]
    assert item.proposal_source == "ris" and item.proposed_by is None and item.visibility == "public"
    # Noch einmal: nichts Neues
    assert ris_vorschlaege.abgleichen(welt.org).vorgeschlagen == []
    assert len(_vorschlaege(welt.org)) == 1


def test_nur_eigene_gremien_ohne_zuordnung_alle(welt: SimpleNamespace) -> None:
    welt.ris.beraten(welt.ris.vorlage("Bebauungsplan"), welt.ris.sitzung(welt.bau, 6))
    assert ris_vorschlaege.abgleichen(welt.org).vorgeschlagen == []

    welt.mitglied.oparl_committees.clear()
    assert [i.title for i in ris_vorschlaege.abgleichen(welt.org).vorgeschlagen] == ["Bebauungsplan"]


def test_zugeordnete_fraktion_zaehlt_nicht_als_gremium(welt: SimpleNamespace) -> None:
    welt.mitglied.oparl_committees.set([welt.ris.gremium("Fraktion Test", art="Fraktion")])
    welt.ris.beraten(welt.ris.vorlage("Bebauungsplan"), welt.ris.sitzung(welt.bau, 6))
    assert len(ris_vorschlaege.abgleichen(welt.org).vorgeschlagen) == 1


def test_neue_vorlage_ohne_sitzung_und_ratspunkt_nachgetragen(welt: SimpleNamespace) -> None:
    vorlage = welt.ris.vorlage("Klimaschutzkonzept")
    welt.ris.beraten(vorlage, gremium=welt.umwelt)
    (item,) = ris_vorschlaege.abgleichen(welt.org).vorgeschlagen
    assert item.related_agenda_item_id is None

    punkt = welt.ris.beraten(vorlage, welt.ausschuss)
    ergebnis = ris_vorschlaege.abgleichen(welt.org)
    item.refresh_from_db()
    assert (ergebnis.verknuepft, ergebnis.vorgeschlagen) == (1, [])
    assert item.related_agenda_item == punkt


def test_nichtoeffentlicher_ratspunkt_nicht_an_oeffentlichen_top(welt: SimpleNamespace) -> None:
    vorlage = welt.ris.vorlage("Grundstück")
    item = FactionAgendaItem.objects.create(meeting=welt.sitzung, title="Grundstück", number="1")
    item.related_papers.add(vorlage)
    welt.ris.beraten(vorlage, welt.ausschuss, oeffentlich=False)
    ergebnis = ris_vorschlaege.abgleichen(welt.org)
    item.refresh_from_db()
    assert (ergebnis.verknuepft, ergebnis.vorgeschlagen, item.related_agenda_item_id) == (0, [], None)


def test_abgelehnte_und_schon_beratene_kommen_nicht_wieder(welt: SimpleNamespace) -> None:
    abgelehnt, beraten = welt.ris.vorlage("Abgelehnt"), welt.ris.vorlage("Schon beraten")
    welt.ris.beraten(abgelehnt, welt.ausschuss)
    welt.ris.beraten(beraten, welt.ausschuss)
    frueher = _fraktionssitzung(welt.org, -7, status="completed")
    for vorlage, stand in ((abgelehnt, "rejected"), (beraten, "active")):
        item = FactionAgendaItem.objects.create(meeting=frueher, title=vorlage.name, proposal_status=stand)
        item.related_papers.add(vorlage)
    assert ris_vorschlaege.abgleichen(welt.org).vorgeschlagen == []


def test_offener_vorschlag_zieht_nach_absage_um(welt: SimpleNamespace) -> None:
    welt.ris.beraten(welt.ris.vorlage("Radweg"), welt.ausschuss)
    (item,) = ris_vorschlaege.abgleichen(welt.org).vorgeschlagen
    FactionMeeting.objects.filter(pk=welt.sitzung.pk).update(status="cancelled")
    assert ris_vorschlaege.abgleichen(welt.org).umgezogen == 0  # noch keine andere Sitzung davor

    naechste = _fraktionssitzung(welt.org, 5)
    assert ris_vorschlaege.abgleichen(welt.org).umgezogen == 1
    item.refresh_from_db()
    assert item.meeting_id == naechste.pk and item.proposal_status == "proposed"


def test_ohne_sitzung_davor_wartet_die_vorlage(welt: SimpleNamespace) -> None:
    FactionMeeting.objects.filter(pk=welt.sitzung.pk).update(start=timezone.now() + timedelta(days=9))
    welt.ris.beraten(welt.ris.vorlage("Radweg"), welt.ausschuss)
    assert ris_vorschlaege.abgleichen(welt.org).vorgeschlagen == []
    davor = _fraktionssitzung(welt.org, 2)
    assert [i.meeting_id for i in ris_vorschlaege.abgleichen(welt.org).vorgeschlagen] == [davor.pk]


def test_nichtoeffentliche_vorlage_nur_mit_nichtoeffentlichem_teil(welt: SimpleNamespace) -> None:
    welt.ris.beraten(welt.ris.vorlage("Grundstück"), welt.ausschuss, oeffentlich=False)
    FactionMeetingType.objects.filter(pk=welt.sitzung.meeting_type_id).update(non_public_enabled=False)
    assert ris_vorschlaege.abgleichen(welt.org).vorgeschlagen == []
    FactionMeetingType.objects.filter(pk=welt.sitzung.meeting_type_id).update(non_public_enabled=True)
    assert [i.visibility for i in ris_vorschlaege.abgleichen(welt.org).vorgeschlagen] == ["internal"]


def test_schalter_aus_und_mandantengrenze(welt: SimpleNamespace) -> None:
    fremd_ris = Ratsinfo("b")
    fremd = _organisation(name="Andere Fraktion", slug="andere-fraktion", body=fremd_ris.body)
    _fraktionssitzung(fremd, 3)
    welt.ris.beraten(welt.ris.vorlage("Radweg"), welt.ausschuss)
    assert ris_vorschlaege.abgleichen(fremd).vorgeschlagen == []

    welt.org.settings = {"faction": {"ris_proposals": False}}
    welt.org.save(update_fields=["settings"])
    assert ris_vorschlaege.abgleichen(welt.org).vorgeschlagen == []


def test_ereignis_gleicht_nur_betroffene_kommunen_ab(welt: SimpleNamespace) -> None:
    fremd_ris = Ratsinfo("b")
    welt.ris.beraten(welt.ris.vorlage("Radweg"), welt.ausschuss)
    ris_vorschlaege.aus_dem_ris([SimpleNamespace(body_id=fremd_ris.body.pk), SimpleNamespace(body_id=None)])
    assert _vorschlaege(welt.org) == []
    ereignis = SimpleNamespace(body_id=welt.ris.body.pk)
    ris_vorschlaege.aus_dem_ris([ereignis, ereignis])
    ris_vorschlaege.aus_dem_ris([ereignis])
    assert len(_vorschlaege(welt.org)) == 1


def test_doppelte_zustellung_schlaegt_einmal_vor(welt: SimpleNamespace) -> None:
    welt.ris.beraten(welt.ris.vorlage("Radweg"), welt.ausschuss)
    ereignis = SimpleNamespace(body_id=welt.ris.body.pk)
    ris_vorschlaege.aus_dem_ris([ereignis])
    erster = [punkt.pk for punkt in _vorschlaege(welt.org)]
    ris_vorschlaege.aus_dem_ris([ereignis])
    assert len(erster) == 1
    assert [punkt.pk for punkt in _vorschlaege(welt.org)] == erster


def test_stuendlicher_lauf_und_neue_sitzung(welt: SimpleNamespace, django_capture_on_commit_callbacks: Any) -> None:
    FactionMeeting.objects.filter(pk=welt.sitzung.pk).delete()
    welt.ris.beraten(welt.ris.vorlage("Radweg"), welt.ausschuss)
    assert ris_vorschlaege.alle_abgleichen() == 0
    with django_capture_on_commit_callbacks(execute=True):
        sitzung = _fraktionssitzung(welt.org, 4)
    if not _vorschlaege(welt.org):  # Aufgaben laufen im Test nicht sofort
        assert ris_vorschlaege.alle_abgleichen() == 1
    assert [i.meeting_id for i in _vorschlaege(welt.org)] == [sitzung.pk]


def test_ein_hinweis_je_sitzung(welt: SimpleNamespace, django_capture_on_commit_callbacks: Any) -> None:
    for name in ("Radweg", "Spielplatz"):
        welt.ris.beraten(welt.ris.vorlage(name), welt.ausschuss)
    with django_capture_on_commit_callbacks(execute=True):
        ris_vorschlaege.abgleichen(welt.org)
    (hinweis,) = Notification.objects.filter(recipient=welt.vorsitz)
    assert "2 Vorlagen" in hinweis.message and str(welt.sitzung.pk) in hinweis.link
    assert not Notification.objects.filter(recipient=welt.mitglied).exists()
    # Kommt später eine dritte dazu, solange der erste Hinweis ungelesen ist: kein weiterer
    welt.ris.beraten(welt.ris.vorlage("Brücke"), welt.ausschuss)
    with django_capture_on_commit_callbacks(execute=True):
        ris_vorschlaege.abgleichen(welt.org)
    assert Notification.objects.filter(recipient=welt.vorsitz).count() == 1


# ---- Entscheiden ---------------------------------------------------------------------------------------------------


def _seite(welt: SimpleNamespace, client_for: Any, member: Any) -> str:
    url = reverse("work:faction_detail", kwargs={"org_slug": welt.org.slug, "meeting_id": welt.sitzung.pk})
    antwort = client_for(member.user).get(url)
    assert antwort.status_code == 200
    return str(antwort.content.decode())


def _senden(welt: SimpleNamespace, client_for: Any, member: Any, aktion: str, items: list[Any]) -> Any:
    url = reverse("work:faction_action", kwargs={"org_slug": welt.org.slug, "meeting_id": welt.sitzung.pk})
    return client_for(member.user).post(url, {"action": aktion, "item_ids": [str(i.pk) for i in items]})


def _drei(welt: SimpleNamespace) -> list[FactionAgendaItem]:
    for name in ("Radweg", "Spielplatz", "Brücke"):
        welt.ris.beraten(welt.ris.vorlage(name), welt.ausschuss)
    je_titel = {i.title: i for i in ris_vorschlaege.abgleichen(welt.org).vorgeschlagen}
    return [je_titel[name] for name in ("Radweg", "Spielplatz", "Brücke")]


def test_seite_zeigt_vorschlaege_nur_genehmigenden(welt: SimpleNamespace, client_for: Any) -> None:
    _drei(welt)
    html = _seite(welt, client_for, welt.vorsitz)
    block = html.split('data-testid="fs-vorschlaege-ris"', 1)[1].split("</section>", 1)[0]
    assert "Umweltausschuss" in block and "Radweg" in block and block.count('name="item_ids"') == 3
    assert 'value="accept_proposals"' in block and 'value="reject_proposals"' in block
    # Nicht noch einmal unter den Vorschlägen der Mitglieder
    assert 'data-testid="fs-vorschlaege"' not in html
    assert "fs-vorschlaege-ris" not in _seite(welt, client_for, welt.mitglied)


def test_gesammelt_aufnehmen_und_ablehnen(welt: SimpleNamespace, client_for: Any) -> None:
    radweg, spielplatz, bruecke = _drei(welt)
    FactionAgendaItem.objects.create(meeting=welt.sitzung, title="Begrüßung", number="1", order=1)
    assert _senden(welt, client_for, welt.vorsitz, "accept_proposals", [radweg, bruecke]).status_code == 302
    assert _senden(welt, client_for, welt.vorsitz, "reject_proposals", [spielplatz]).status_code == 302
    for item in (radweg, spielplatz, bruecke):
        item.refresh_from_db()
    assert [i.proposal_status for i in (radweg, spielplatz, bruecke)] == ["active", "rejected", "active"]
    assert [i.number for i in (radweg, bruecke)] == ["2", "3"]
    assert radweg.reviewed_by == welt.vorsitz
    assert ris_vorschlaege.abgleichen(welt.org).vorgeschlagen == []


def test_ohne_recht_wird_nichts_entschieden(welt: SimpleNamespace, client_for: Any) -> None:
    radweg, *_ = _drei(welt)
    _senden(welt, client_for, welt.mitglied, "accept_proposals", [radweg])
    antwort = api(welt.mitglied.user, welt.org, ANNEHMEN, {"meeting": str(welt.sitzung.pk), "items": [str(radweg.pk)]})
    assert antwort.status_code == 403
    radweg.refresh_from_db()
    assert radweg.proposal_status == "proposed"


def test_befehl_entscheidet_mehrere(welt: SimpleNamespace) -> None:
    radweg, spielplatz, bruecke = _drei(welt)
    fremd = _organisation(name="Andere Fraktion", slug="andere-fraktion")
    fremder = FactionAgendaItem.objects.create(
        meeting=_fraktionssitzung(fremd, 3), title="Fremd", proposal_status="proposed", proposal_source="ris"
    )
    inhalt = {"meeting": str(welt.sitzung.pk), "items": [str(i.pk) for i in (bruecke, radweg, fremder)]}
    antwort = api(welt.vorsitz.user, welt.org, ANNEHMEN, inhalt)
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"]["entschieden"] == 2
    antwort = api(
        welt.vorsitz.user, welt.org, ABLEHNEN, {"meeting": str(welt.sitzung.pk), "items": [str(spielplatz.pk)]}
    )
    assert antwort.status_code == 201, antwort.content
    for item in (radweg, spielplatz, bruecke, fremder):
        item.refresh_from_db()
    assert (bruecke.number, radweg.number) == ("1", "2")  # in der Reihenfolge der Auswahl
    assert (spielplatz.proposal_status, fremder.proposal_status) == ("rejected", "proposed")


def test_nichtoeffentliche_vorschlaege_nur_fuer_vereidigte(welt: SimpleNamespace, client_for: Any) -> None:
    welt.ris.beraten(welt.ris.vorlage("Grundstück Flurstück 7"), welt.ausschuss, oeffentlich=False)
    (item,) = ris_vorschlaege.abgleichen(welt.org).vorgeschlagen
    inhalt = {"meeting": str(welt.sitzung.pk), "items": [str(item.pk)]}
    assert "Flurstück 7" not in _seite(welt, client_for, welt.vorsitz)
    assert api(welt.vorsitz.user, welt.org, ANNEHMEN, inhalt).status_code == 403
    vorsitz = _vereidigt(welt.vorsitz)
    assert "Flurstück 7" in _seite(welt, client_for, vorsitz)
    assert api(vorsitz.user, welt.org, ANNEHMEN, inhalt).status_code == 201
    item.refresh_from_db()
    assert (item.proposal_status, item.visibility) == ("active", "internal")


def test_import_uebernimmt_den_vorschlag(welt: SimpleNamespace) -> None:
    vorlage = welt.ris.vorlage("Radweg")
    punkt = welt.ris.beraten(vorlage, welt.ausschuss)
    (item,) = ris_vorschlaege.abgleichen(welt.org).vorgeschlagen
    ergebnis = ratssitzung.importieren(welt.sitzung, welt.vorsitz, punkte=[str(punkt.pk)])
    assert [top.pk for top in ergebnis.tops] == [item.pk]
    item.refresh_from_db()
    assert (item.proposal_status, item.number) == ("active", "1")
    assert filtern(FactionAgendaItem.objects.filter(meeting=welt.sitzung), title="Radweg").count() == 1


def test_schalter_in_den_einstellungen(welt: SimpleNamespace, client_for: Any) -> None:
    name = "work.organization.configure_faction_meetings"
    antwort = api(welt.vorsitz.user, welt.org, name, {"ris_proposals": False, "fields": ["ris_proposals"]})
    assert antwort.status_code == 201, antwort.content
    welt.org.refresh_from_db()
    assert not ris_vorschlaege.eingeschaltet(welt.org)
    antwort = api(welt.vorsitz.user, welt.org, name, {"ris_proposals": True, "fields": ["ris_proposals"]})
    assert antwort.status_code == 201, antwort.content
    welt.org.refresh_from_db()
    assert ris_vorschlaege.eingeschaltet(welt.org)


# ---- Rückfluss in den Beratungsverlauf -----------------------------------------------------------------------------


def _verlauf(welt: SimpleNamespace, client_for: Any, member: Any, punkt: OParlAgendaItem) -> list[dict[str, Any]]:
    url = reverse(
        "work:meeting_verlauf_api",
        kwargs={"org_slug": welt.org.slug, "meeting_id": punkt.meeting_id, "item_id": punkt.pk},
    )
    antwort = client_for(member.user).get(url)
    assert antwort.status_code == 200
    return list(antwort.json()["stationen"])


@pytest.fixture
def beschlossen(welt: SimpleNamespace) -> SimpleNamespace:
    """TOP der Fraktionssitzung zur Vorlage, angenommen, mit Notizen; im Ausschuss steht sie in sieben Tagen."""
    vorlage = welt.ris.vorlage("Radweg")
    welt.punkt = welt.ris.beraten(vorlage, welt.ausschuss)
    welt.top = FactionAgendaItem.objects.create(meeting=welt.sitzung, title="Radweg", number="4")
    welt.top.related_papers.add(vorlage)
    cast(Any, welt.top).set_notes_encrypted("<p>Breite <b>prüfen</b></p>")
    welt.top.save()
    FactionDecision.objects.create(agenda_item=welt.top, votes_yes=5, result="accepted", decision_text="Zustimmen")
    return welt


def test_beschluss_steht_im_beratungsverlauf(beschlossen: SimpleNamespace, client_for: Any) -> None:
    stationen = _verlauf(beschlossen, client_for, beschlossen.mitglied, beschlossen.punkt)
    assert [bool(s["fraktion"]) for s in stationen] == [True, False]  # die Fraktion berät vor dem Ausschuss
    station = stationen[0]
    assert station["fraktion"] == {
        "beschluss": "Angenommen",
        "beschlusstext": "Zustimmen",
        "notiz": "Breite prüfen",
        "position": "for",
    }
    assert station["detail"] == "TOP 4" and station["vorbereitungUrl"].endswith(f"?top={beschlossen.top.pk}")


def test_beschluss_folgt_der_sichtbarkeit_des_tops(
    beschlossen: SimpleNamespace, client_for: Any, make_member: Any
) -> None:
    ohne_recht = make_member(beschlossen.org, ["meetings.view", "meetings.prepare"], email="ohne@example.org")
    assert not any(s["fraktion"] for s in _verlauf(beschlossen, client_for, ohne_recht, beschlossen.punkt))

    FactionAgendaItem.objects.filter(pk=beschlossen.top.pk).update(visibility="internal")
    assert not any(s["fraktion"] for s in _verlauf(beschlossen, client_for, beschlossen.mitglied, beschlossen.punkt))
    vereidigt = _vereidigt(beschlossen.vorsitz)
    station = _verlauf(beschlossen, client_for, vereidigt, beschlossen.punkt)[0]
    assert station["fraktion"]["beschluss"] == "Angenommen" and station["oeffentlich"] is False


def test_verlauf_ohne_abgesagte_vorgeschlagene_und_fremde(beschlossen: SimpleNamespace, client_for: Any) -> None:
    fremd = _organisation(name="Andere Fraktion", slug="andere-fraktion", body=beschlossen.ris.body)
    vorlage = beschlossen.top.related_papers.get()
    for meeting, stand in (
        (_fraktionssitzung(fremd, 2), "active"),
        (_fraktionssitzung(beschlossen.org, 2), "proposed"),
        (_fraktionssitzung(beschlossen.org, 1, status="cancelled"), "active"),
    ):
        FactionAgendaItem.objects.create(meeting=meeting, title="Radweg", proposal_status=stand).related_papers.add(
            vorlage
        )
    stationen = _verlauf(beschlossen, client_for, beschlossen.mitglied, beschlossen.punkt)
    assert sum(bool(s["fraktion"]) for s in stationen) == 1


def test_einsortieren_ohne_termin_ans_ende() -> None:
    from apps.work.faction.rueckfluss import Fraktionsberatung
    from apps.work.meetings import verlauf

    jetzt = timezone.now()

    def beratung(wann: datetime) -> Fraktionsberatung:
        return Fraktionsberatung(wann, "Fraktionssitzung", "1", False, "", "", "", "", "/")

    zeiten = [verlauf._zeitpunkt(jetzt - timedelta(days=5)), verlauf._zeitpunkt(timezone.localdate(jetzt)), None]
    stationen: list[dict[str, Any]] = [{"gremium": "A"}, {"gremium": "B"}, {"gremium": "C"}]
    folge = verlauf._einsortieren(stationen, zeiten, [beratung(jetzt), beratung(jetzt + timedelta(days=3))])
    assert [s["gremium"] for s in folge] == ["A", "Fraktionssitzung", "B", "Fraktionssitzung", "C"]
