# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Der Durchlauf einer Vorlage durch die Gremien (Issue #1839): Zuständigkeit, Rede, mitwandernde Position und Ergebnis.

Je Ablauf: was von selbst entsteht, was ein Mensch entscheidet, dass eine Wiederholung nichts ändert, dass Eingaben
stehen bleiben, der Schalter, die Mandantengrenze und die Sichtbarkeit nichtöffentlicher Punkte.
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.common.tests.factories import OrganizationFactory
from apps.work.durchlauf import SCHALTER, abgleich, ergebnis, position, rede, zustaendigkeit
from apps.work.faction import ris_vorschlaege
from apps.work.faction.models import FactionAgendaItem, FactionDecision, FactionMeeting
from apps.work.faction.services import AgendaProposalService
from apps.work.faction.tests.ratsinfo import Ratsinfo
from apps.work.meetings.models import AgendaItemPosition, AgendaSpeechNote
from apps.work.meetings.services import save_position
from apps.work.notifications.models import Notification
from apps.work.tasks.models import Task
from apps.work.tests.befehlshilfen import api
from insight_core.models import OParlAgendaItem, OParlFile, OParlMeeting

pytestmark = pytest.mark.django_db

RECHTE = ["faction.view_public", "meetings.view", "meetings.prepare", "tasks.view"]
SPEICHERN = "work.agenda_item_position.save"
UEBERNEHMEN = "work.agenda_item_position.adopt_previous"
VERWERFEN = "work.agenda_item_position.dismiss_previous"
BESTAETIGEN = "work.agenda_item_position.acknowledge_outcome"


@pytest.fixture
def welt(org: Any, make_member: Any) -> SimpleNamespace:
    """Umweltausschuss in sieben und Rat in 20 Tagen; Fraktionssitzung in drei Tagen, zwei Mitglieder im Ausschuss."""
    ris = Ratsinfo("a")
    org.body = ris.body
    org.save(update_fields=["body"])
    umwelt, rat = ris.gremium("Umweltausschuss"), ris.gremium("Rat", "Rat")
    vorsitz = make_member(org, [*RECHTE, "agenda.approve", "faction.manage", "faction.invite"], email="v@example.org")
    anna, bela = make_member(org, RECHTE, email="anna@example.org"), make_member(org, RECHTE, email="bela@example.org")
    for mitglied in (anna, bela):
        mitglied.oparl_committees.add(umwelt)
    vorsitz.oparl_committees.add(rat)
    return SimpleNamespace(
        org=org,
        ris=ris,
        umwelt=umwelt,
        vorsitz=vorsitz,
        anna=anna,
        bela=bela,
        fraktion=_fraktionssitzung(org, 3),
        ausschuss=ris.sitzung(umwelt, 7),
        rat=ris.sitzung(rat, 20),
    )


def _fraktionssitzung(org: Any, tage: float) -> FactionMeeting:
    return FactionMeeting.objects.create(
        organization=org, title="Fraktionssitzung", start=timezone.now() + timedelta(days=tage), status="planned"
    )


def _aus(org: Any, schalter: str) -> None:
    org.settings = {"faction": {schalter: False}}
    org.save(update_fields=["settings"])


def _vereidigt(member: Any) -> Any:
    from apps.tenants.models import Permission

    member.roles.get().permissions.add(Permission.objects.get_or_create(codename="faction.view_non_public")[0])
    member.is_sworn_in = True
    member.save(update_fields=["is_sworn_in"])
    return type(member).objects.get(pk=member.pk)


def _position(welt: SimpleNamespace, punkt: OParlAgendaItem, person: Any = None, **angaben: Any) -> AgendaItemPosition:
    save_position(welt.org, punkt.meeting, punkt, person or welt.vorsitz, angaben)
    return AgendaItemPosition.objects.get(organization=welt.org, agenda_item=punkt)


def _vorbei(sitzung: OParlMeeting, tage: float = 1) -> None:
    """Die Sitzung liegt nun ``tage`` zurück."""
    sitzung.start = timezone.now() - timedelta(days=tage)
    sitzung.save(update_fields=["start"])


def _setze(punkt: OParlAgendaItem, **felder: Any) -> None:
    OParlAgendaItem.objects.filter(pk=punkt.pk).update(**felder)


# ---- Zuständigkeit -------------------------------------------------------------------------------------------------


def _annehmen(welt: SimpleNamespace, rueckrufe: Any, *namen: str, oeffentlich: bool = True) -> list[FactionAgendaItem]:
    for name in namen:
        welt.ris.beraten(welt.ris.vorlage(name), welt.ausschuss, oeffentlich=oeffentlich)
    items = ris_vorschlaege.abgleichen(welt.org).vorgeschlagen
    with rueckrufe(execute=True):
        assert cast(Any, AgendaProposalService).decide_many(welt.fraktion, items, welt.vorsitz, accepted=True)
    return items


def test_annahme_gibt_dem_gremium_die_aufgabe(welt: SimpleNamespace, django_capture_on_commit_callbacks: Any) -> None:
    (item,) = _annehmen(welt, django_capture_on_commit_callbacks, "Radweg Hauptstraße")
    task = Task.objects.get(organization=welt.org)
    assert task.title == "Position vorschlagen: Radweg Hauptstraße"
    assert task.anlass == Task.ANLASS_POSITION and task.created_by is None
    assert task.assigned_to == welt.anna and list(task.weitere_zustaendige.all()) == [welt.bela]
    assert task.due_date == timezone.localdate(welt.fraktion.start) - timedelta(days=1)
    assert task.related_faction_agenda_item == item and task.related_agenda_item_id == item.related_agenda_item_id
    assert "Umweltausschuss" in task.description
    assert Notification.objects.filter(recipient=welt.anna, notification_type="task_assigned").count() == 1
    # Noch einmal: nichts
    assert zustaendigkeit.aufgaben_anlegen(welt.org, [item.pk]) == []


def test_mehrere_vorlagen_verteilen_sich_mit_einer_nachricht(
    welt: SimpleNamespace, django_capture_on_commit_callbacks: Any
) -> None:
    _annehmen(welt, django_capture_on_commit_callbacks, "Radweg", "Spielplatz", "Brücke", "Kita")
    federfuehrend = list(Task.objects.filter(organization=welt.org).values_list("assigned_to", flat=True))
    assert sorted(federfuehrend.count(m.pk) for m in (welt.anna, welt.bela)) == [2, 2]
    (hinweis,) = Notification.objects.filter(recipient=welt.anna)
    assert "4 Aufgaben" in hinweis.message


def test_ohne_mitglied_im_gremium_uebernimmt_der_vorstand(
    welt: SimpleNamespace, django_capture_on_commit_callbacks: Any
) -> None:
    for mitglied in (welt.vorsitz, welt.anna, welt.bela):
        mitglied.oparl_committees.clear()
    _annehmen(welt, django_capture_on_commit_callbacks, "Radweg")
    assert Task.objects.get(organization=welt.org).assigned_to == welt.vorsitz


def test_nichtoeffentliche_vorlage_nur_an_vereidigte(
    welt: SimpleNamespace, django_capture_on_commit_callbacks: Any
) -> None:
    bela = _vereidigt(welt.bela)
    _annehmen(welt, django_capture_on_commit_callbacks, "Grundstück Flurstück 7", oeffentlich=False)
    task = Task.objects.get(organization=welt.org)
    assert task.assigned_to == bela and not task.weitere_zustaendige.exists()
    assert "Flurstück" not in Notification.objects.get(recipient=bela).message


def test_schalter_und_eigene_tops_ohne_aufgabe(welt: SimpleNamespace, django_capture_on_commit_callbacks: Any) -> None:
    eigener = FactionAgendaItem.objects.create(meeting=welt.fraktion, title="Eigenes", proposal_status="proposed")
    with django_capture_on_commit_callbacks(execute=True):
        cast(Any, AgendaProposalService).accept_proposal(eigener, welt.vorsitz)
    _aus(welt.org, "auto_position_tasks")
    _annehmen(welt, django_capture_on_commit_callbacks, "Radweg")
    assert not Task.objects.exists()


def test_position_beschluss_und_wegfall_erledigen_die_aufgabe(
    welt: SimpleNamespace, django_capture_on_commit_callbacks: Any
) -> None:
    radweg, spielplatz, bruecke = _annehmen(welt, django_capture_on_commit_callbacks, "Radweg", "Spielplatz", "Brücke")
    je_top = {t.related_faction_agenda_item_id: t for t in Task.objects.all()}
    punkt = radweg.related_agenda_item
    assert punkt is not None
    _position(welt, punkt, reasoning="Noch unklar")  # Begründung allein ist keine Position
    je_top[radweg.pk].refresh_from_db()
    assert not je_top[radweg.pk].is_completed
    _position(welt, punkt, position="for")
    FactionDecision.objects.create(agenda_item=spielplatz, result="accepted", recorded_by=welt.vorsitz)
    aufgabe_bruecke = je_top[bruecke.pk].pk
    bruecke.delete()
    assert all(Task.objects.get(pk=t.pk).is_completed for t in (je_top[radweg.pk], je_top[spielplatz.pk]))
    assert Task.objects.get(pk=aufgabe_bruecke).is_completed


# ---- Rede ----------------------------------------------------------------------------------------------------------


def _rede(welt: SimpleNamespace) -> Task:
    return Task.objects.get(organization=welt.org, anlass=Task.ANLASS_REDE)


def test_wer_redet_bekommt_die_aufgabe_und_sie_wandert_mit(welt: SimpleNamespace) -> None:
    punkt = welt.ris.beraten(welt.ris.vorlage("Radweg"), welt.ausschuss)
    antwort = api(welt.vorsitz.user, welt.org, SPEICHERN, {"agenda_item": str(punkt.pk), "speaker": str(welt.anna.pk)})
    assert antwort.status_code == 201, antwort.content
    task = _rede(welt)
    assert (task.title, task.assigned_to) == ("Rede vorbereiten: Radweg", welt.anna)
    assert task.due_date == timezone.localdate(welt.ausschuss.start) - timedelta(days=1)
    _position(welt, punkt, speaker=str(welt.bela.pk))
    assert _rede(welt).assigned_to == welt.bela
    _position(welt, punkt, speaker=None)
    assert _rede(welt).is_completed
    _position(welt, punkt, speaker=str(welt.bela.pk))
    assert not _rede(welt).is_completed


def test_absage_und_wegfall_schliessen_die_rede(welt: SimpleNamespace) -> None:
    punkt = welt.ris.beraten(welt.ris.vorlage("Radweg"), welt.ausschuss)
    _position(welt, punkt, speaker=str(welt.anna.pk))
    rede.alle_abgleichen(welt.org)
    assert not _rede(welt).is_completed
    OParlMeeting.objects.filter(pk=welt.ausschuss.pk).update(cancelled=True)
    rede.alle_abgleichen(welt.org)
    assert _rede(welt).is_completed


def test_von_hand_weitergegebene_rede_bleibt(welt: SimpleNamespace) -> None:
    punkt = welt.ris.beraten(welt.ris.vorlage("Radweg"), welt.ausschuss)
    _position(welt, punkt, speaker=str(welt.anna.pk))
    Task.objects.update(assigned_to=welt.bela)
    rede.alle_abgleichen(welt.org)
    assert _rede(welt).assigned_to == welt.bela
    Task.objects.all().delete()
    rede.alle_abgleichen(welt.org)
    assert not Task.objects.exists()


def test_rede_nur_fuer_mitglieder_der_organisation(welt: SimpleNamespace, make_member: Any) -> None:
    punkt = welt.ris.beraten(welt.ris.vorlage("Radweg"), welt.ausschuss)
    fremd = make_member(cast(Any, OrganizationFactory)(name="Andere", slug="andere"), RECHTE, email="f@example.org")
    antwort = api(welt.vorsitz.user, welt.org, SPEICHERN, {"agenda_item": str(punkt.pk), "speaker": str(fremd.pk)})
    assert antwort.status_code == 422
    assert not AgendaItemPosition.objects.exists() and not Task.objects.exists()


# ---- Position ------------------------------------------------------------------------------------------------------


def _im_rat(welt: SimpleNamespace, **angaben: Any) -> SimpleNamespace:
    """Vorlage „Radweg“: im Ausschuss beraten (gestern, mit Position), nun auf der Tagesordnung des Rates."""
    vorlage = welt.ris.vorlage("Radweg")
    vorher = welt.ris.beraten(vorlage, welt.ausschuss)
    nachher = welt.ris.beraten(vorlage, welt.rat)
    quelle = _position(welt, vorher, **{"position": "for", "reasoning": "Der Radweg fehlt.", **angaben})
    _vorbei(welt.ausschuss)
    return SimpleNamespace(vorlage=vorlage, vorher=vorher, nachher=nachher, quelle=quelle)


def _im_naechsten_gremium(welt: SimpleNamespace, weg: SimpleNamespace) -> AgendaItemPosition | None:
    return AgendaItemPosition.objects.filter(organization=welt.org, agenda_item=weg.nachher).first()


def test_position_wird_im_naechsten_gremium_vorgeschlagen_und_uebernommen(
    welt: SimpleNamespace, client_for: Any
) -> None:
    weg = _im_rat(welt, is_final=True)
    AgendaSpeechNote.objects.create(
        organization=welt.org, author=welt.anna, agenda_item=weg.vorher, title="Rede", content_encrypted=None
    )
    notiz = AgendaSpeechNote.objects.get(author=welt.anna)
    cast(Any, notiz).set_content_encrypted("<p>Meine Damen und Herren</p>")
    notiz.save()
    abgleich.abgleichen(welt.org)
    vorschlag = _im_naechsten_gremium(welt, weg)
    assert vorschlag is not None
    assert (vorschlag.position, vorschlag.carry_state, vorschlag.carried_from) == ("open", "open", weg.quelle)
    assert position.abgleichen(welt.org, jetzt=timezone.now()) == 0  # Wiederholung ändert nichts

    url = reverse(
        "work:meeting_position_entscheidung",
        kwargs={
            "org_slug": welt.org.slug,
            "meeting_id": welt.rat.pk,
            "item_id": weg.nachher.pk,
            "aktion": "uebernehmen",
        },
    )
    antwort = client_for(welt.vorsitz.user).post(url)
    assert antwort.status_code == 200, antwort.content
    daten = antwort.json()
    assert (daten["position"], daten["reasoning"], daten["carried"]) == ("for", "Der Radweg fehlt.", None)
    vorschlag.refresh_from_db()
    assert (vorschlag.position, vorschlag.is_final, vorschlag.carry_state) == ("for", True, "adopted")
    kopie = AgendaSpeechNote.objects.get(author=welt.anna, agenda_item=weg.nachher)
    assert "Meine Damen" in str(cast(Any, kopie).get_content_decrypted())
    # Ein zweites Mal gibt es nichts mehr zu entscheiden
    assert client_for(welt.vorsitz.user).post(url).status_code in (400, 422)


def test_verworfen_kommt_nicht_wieder_und_eigene_eingabe_geht_vor(welt: SimpleNamespace) -> None:
    weg = _im_rat(welt)
    abgleich.abgleichen(welt.org)
    antwort = api(welt.anna.user, welt.org, VERWERFEN, {"agenda_item": str(weg.nachher.pk)})
    assert antwort.status_code == 201, antwort.content
    abgleich.abgleichen(welt.org)
    vorschlag = _im_naechsten_gremium(welt, weg)
    assert vorschlag is not None and (vorschlag.position, vorschlag.carry_state) == ("open", "dismissed")


def test_eigene_position_bleibt(welt: SimpleNamespace) -> None:
    weg = _im_rat(welt)
    _position(welt, weg.nachher, position="against")
    abgleich.abgleichen(welt.org)
    eigene = _im_naechsten_gremium(welt, weg)
    assert eigene is not None and (eigene.position, eigene.carry_state) == ("against", "")
    assert api(welt.anna.user, welt.org, UEBERNEHMEN, {"agenda_item": str(weg.nachher.pk)}).status_code == 422


def _neue_datei(vorlage: Any, name: str) -> None:
    OParlFile.objects.create(
        external_id=f"{vorlage.external_id}/file/{name}",
        body=vorlage.body,
        paper=vorlage,
        name=name,
        file_date=timezone.localdate(),
    )


@pytest.mark.parametrize("grund", ["fassung", "ergebnis"])
def test_neue_fassung_oder_anderes_ergebnis_geht_zurueck_in_die_fraktion(welt: SimpleNamespace, grund: str) -> None:
    weg = _im_rat(welt)
    alter_top = FactionAgendaItem.objects.create(
        meeting=_fraktionssitzung(welt.org, -5), title="Radweg", related_agenda_item=weg.vorher
    )
    alter_top.related_papers.add(weg.vorlage)
    abgleich.abgleichen(welt.org)
    assert ris_vorschlaege.abgleichen(welt.org).vorgeschlagen == []
    if grund == "fassung":
        _neue_datei(weg.vorlage, "Beschlussauszug Umweltausschuss")
        assert not position.neu_zu_beraten(welt.org, jetzt=timezone.now())
        _neue_datei(weg.vorlage, "Änderungsantrag der Fraktion B")
        OParlMeeting.objects.filter(pk=welt.ausschuss.pk).update(start=timezone.now() - timedelta(days=2))
    else:
        _setze(weg.vorher, result="abgelehnt")
    abgleich.abgleichen(welt.org)
    ohne = _im_naechsten_gremium(welt, weg)
    assert ohne is not None and (ohne.carry_state, ohne.carried_from) == ("", None)
    (item,) = ris_vorschlaege.abgleichen(welt.org).vorgeschlagen
    beschreibung = str(cast(Any, item).get_description_decrypted())
    assert beschreibung.startswith("Erneute Beratung") and item.meeting == welt.fraktion
    assert ("Änderungsantrag der Fraktion B" in beschreibung) == (grund == "fassung")
    assert ris_vorschlaege.abgleichen(welt.org).vorgeschlagen == []


def test_nichtoeffentliches_ergebnis_steht_nicht_im_grund(welt: SimpleNamespace) -> None:
    weg = _im_rat(welt)
    _setze(weg.vorher, result="abgelehnt", public=False)
    abgleich.abgleichen(welt.org)
    (text,) = position.neu_zu_beraten(welt.org, jetzt=timezone.now()).values()
    assert "Abgelehnt" not in text and "Umweltausschuss" not in text


# ---- Ergebnis ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("felder", "erwartet"),
    [
        ({"result": "einstimmig beschlossen"}, "accepted"),
        ({"result": "abgelehnt"}, "rejected"),
        ({"result": "vertagt"}, "deferred"),
        ({"result": "zur Kenntnis genommen"}, "noted"),
        ({"vote_result": "withdrawn", "result": "beschlossen"}, "withdrawn"),
        ({"vote_result_derived": "approved"}, "accepted"),
        ({"result": "siehe Niederschrift"}, ""),
    ],
)
def test_ergebnis_aus_ris(felder: dict[str, str], erwartet: str) -> None:
    assert ergebnis.ergebnis_aus_ris(OParlAgendaItem(**felder)) == erwartet


def test_ergebnis_kommt_an_die_position_und_folgt_dem_ris(welt: SimpleNamespace) -> None:
    weg = _im_rat(welt)
    _setze(weg.vorher, result="einstimmig beschlossen")
    abgleich.aus_dem_ris([SimpleNamespace(body_id=welt.ris.body.pk)])
    weg.quelle.refresh_from_db()
    assert (weg.quelle.outcome, weg.quelle.outcome_source, weg.quelle.deviation) == ("accepted", "ris", "")
    assert not Notification.objects.exists()
    _setze(weg.vorher, result="vertagt")
    abgleich.alle_abgleichen()
    weg.quelle.refresh_from_db()
    assert weg.quelle.outcome == "deferred"


def test_eingetragenes_ergebnis_bleibt(welt: SimpleNamespace) -> None:
    weg = _im_rat(welt, outcome="deferred")
    _setze(weg.vorher, result="abgelehnt")
    abgleich.abgleichen(welt.org)
    weg.quelle.refresh_from_db()
    assert (weg.quelle.outcome, weg.quelle.outcome_source, weg.quelle.deviation) == ("deferred", "", "")


def test_abweichung_meldet_einmal_und_laesst_sich_bestaetigen(welt: SimpleNamespace) -> None:
    weg = _im_rat(welt, speaker=str(welt.anna.pk))
    Notification.objects.all().delete()
    _setze(weg.vorher, result="mehrheitlich abgelehnt")
    for _ in range(2):
        abgleich.abgleichen(welt.org)
    weg.quelle.refresh_from_db()
    assert (weg.quelle.outcome, weg.quelle.deviation) == ("rejected", "open")
    assert set(Notification.objects.values_list("recipient", flat=True)) == {welt.anna.pk, welt.vorsitz.pk}
    assert Notification.objects.count() == 2
    hinweis = Notification.objects.get(recipient=welt.anna)
    assert "Radweg" in hinweis.message and f"#top-{weg.vorher.pk}" in hinweis.link
    antwort = api(welt.anna.user, welt.org, BESTAETIGEN, {"agenda_item": str(weg.vorher.pk)})
    assert antwort.status_code == 201, antwort.content
    abgleich.abgleichen(welt.org)
    weg.quelle.refresh_from_db()
    assert weg.quelle.deviation == "acknowledged" and Notification.objects.count() == 2


def test_abweichung_nichtoeffentlich_nur_an_vereidigte_ohne_titel(welt: SimpleNamespace) -> None:
    anna = _vereidigt(welt.anna)
    weg = _im_rat(welt, speaker=str(anna.pk))
    Notification.objects.all().delete()
    _setze(weg.vorher, result="abgelehnt", public=False)
    abgleich.abgleichen(welt.org)
    (hinweis,) = Notification.objects.all()
    assert hinweis.recipient == anna and "Radweg" not in hinweis.message


def test_alte_sitzungen_ohne_hinweis(welt: SimpleNamespace) -> None:
    weg = _im_rat(welt)
    _vorbei(welt.ausschuss, 200)
    _setze(weg.vorher, result="abgelehnt")
    abgleich.abgleichen(welt.org)
    weg.quelle.refresh_from_db()
    assert (weg.quelle.outcome, weg.quelle.deviation) == ("rejected", "")
    assert not Notification.objects.exists()


# ---- Schalter und Mandanten ----------------------------------------------------------------------------------------


def test_alle_schalter_aus(welt: SimpleNamespace) -> None:
    welt.org.settings = {"faction": dict.fromkeys(SCHALTER, False)}
    welt.org.save(update_fields=["settings"])
    weg = _im_rat(welt, speaker=str(welt.anna.pk))
    _setze(weg.vorher, result="abgelehnt")
    abgleich.abgleichen(welt.org)
    weg.quelle.refresh_from_db()
    assert weg.quelle.outcome == "" and _im_naechsten_gremium(welt, weg) is None
    assert not Task.objects.exists()


def test_doppelte_zustellung_meldet_einmal(welt: SimpleNamespace) -> None:
    weg = _im_rat(welt)
    _setze(weg.vorher, result="beschlossen")
    ereignis = SimpleNamespace(body_id=welt.ris.body.pk)
    abgleich.aus_dem_ris([ereignis])
    stand = _im_naechsten_gremium(welt, weg)
    hinweise = Notification.objects.count()
    assert stand is not None
    abgleich.aus_dem_ris([ereignis, ereignis])
    nochmal = _im_naechsten_gremium(welt, weg)
    assert nochmal is not None and nochmal.pk == stand.pk and nochmal.updated_at == stand.updated_at
    assert Notification.objects.count() == hinweise


def test_andere_organisation_derselben_kommune_bleibt_unberuehrt(welt: SimpleNamespace, make_member: Any) -> None:
    andere = cast(Any, OrganizationFactory)(name="Andere", slug="andere", body=welt.ris.body)
    fremd = make_member(andere, RECHTE, email="fremd@example.org")
    weg = _im_rat(welt)
    save_position(andere, welt.ausschuss, weg.vorher, fremd, {"reasoning": "Eigene Überlegung"})
    _setze(weg.vorher, result="beschlossen")
    abgleich.alle_abgleichen()
    assert not AgendaItemPosition.objects.filter(organization=andere, agenda_item=weg.nachher).exists()
    eigene = AgendaItemPosition.objects.get(organization=andere, agenda_item=weg.vorher)
    assert (eigene.position, eigene.outcome) == ("open", "accepted")
    assert api(fremd.user, andere, UEBERNEHMEN, {"agenda_item": str(weg.nachher.pk)}).status_code == 422


def test_schalter_ueber_den_befehl(welt: SimpleNamespace) -> None:
    name = "work.organization.configure_faction_meetings"
    antwort = api(welt.vorsitz.user, welt.org, name, {"carry_positions": False, "fields": ["carry_positions"]})
    assert antwort.status_code == 201, antwort.content
    welt.org.refresh_from_db()
    assert welt.org.settings["faction"] == {"carry_positions": False}
