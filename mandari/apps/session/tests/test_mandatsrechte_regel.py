# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rechte aus dem Mandat (Issue #761, ``rechte.mandat``), je Zeile der Vorgabe Niedersachsen.

Geprüft wird gegen die zentrale Sicht (``visibility.sicht_fuer_mandat``) und die zentrale Prüfung der Oberfläche
(``rechte.pruefung``), nicht gegen eine Seite: „Meine Gremien“ (#1903) und die nichtöffentliche Ausgabe (#565) lesen
dieselbe Sicht. Jede Prüfung vergleicht Listenfilter und geladene Objekte.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, cast

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.session.models import (
    SessionAgendaItem,
    SessionAttendance,
    SessionConfidentialAccess,
    SessionConsultation,
    SessionFile,
    SessionInvitationDispatch,
    SessionInvitationRecipient,
    SessionMandateAccess,
    SessionMeeting,
    SessionOrganization,
    SessionPaper,
    SessionPerson,
    SessionRole,
    SessionTenant,
    SessionUser,
    SessionVote,
)
from apps.session.rechte import mandat
from apps.session.rechte.pruefung import zugriff_fuer
from apps.session.visibility import Sicht, sicht_fuer_mandat, sicht_fuer_person

from ._mandat import Bestand, stadt

pytestmark = pytest.mark.django_db

AUSSCHUESSE = {"haupt", "bau", "umwelt"}


@pytest.fixture
def b() -> Bestand:
    return stadt()


def _unterlagen(b: Bestand, sicht: Sicht) -> set[str]:
    """Namen der Sitzungen, deren TOP, Vorlage und Anlage die Sicht vollständig zeigt; Listen und Objekte gleich."""
    kennungen = {
        "tops": set(SessionAgendaItem.objects.filter(sicht.top_noe_q()).values_list("pk", flat=True)),
        "vorlagen": set(SessionPaper.objects.filter(sicht.paper_q()).values_list("pk", flat=True)),
        "dateien": set(SessionFile.objects.filter(sicht.file_q()).values_list("pk", flat=True)),
        "sitzungen": set(SessionMeeting.objects.filter(sicht.sitzung_noe_q()).values_list("pk", flat=True)),
    }
    listen = {art: {n for n, o in getattr(b, art).items() if o.pk in pks} for art, pks in kennungen.items()}
    pruefen = {"tops": sicht.top_noe, "vorlagen": sicht.vorlage_noe, "dateien": sicht.anlage_noe}
    for art, pruefung in {**pruefen, "sitzungen": sicht.sitzung_noe}.items():
        modell = {
            "tops": SessionAgendaItem,
            "vorlagen": SessionPaper,
            "dateien": SessionFile,
            "sitzungen": SessionMeeting,
        }[art]
        objekte = {n: modell._default_manager.get(pk=o.pk) for n, o in getattr(b, art).items()}
        assert {n for n, o in objekte.items() if pruefung(o)} == listen[art], art
    assert listen["tops"] == listen["vorlagen"] == listen["dateien"] == listen["sitzungen"]
    return listen["tops"]


def _tagesordnung(b: Bestand, sicht: Sicht) -> set[str]:
    """Namen der Sitzungen, von denen die Sicht nur Ladung und Tagesordnung zeigt; Listen und Objekte gleich."""
    sitzungen = set(SessionMeeting.objects.filter(sicht.meeting_q()).values_list("pk", flat=True))
    tops = set(SessionAgendaItem.objects.filter(sicht.agenda_item_q()).values_list("pk", flat=True))
    voll = _unterlagen(b, sicht)
    nur = {n for n, s in b.sitzungen.items() if s.pk in sitzungen} - voll
    assert nur == {n for n, t in b.tops.items() if t.pk in tops} - voll
    assert nur == {n for n, s in b.sitzungen.items() if sicht.tagesordnung(SessionMeeting.objects.get(pk=s.pk))}
    assert nur == {n for n, t in b.tops.items() if sicht.top_gelistet(SessionAgendaItem.objects.get(pk=t.pk))}
    return nur


def _sieht(b: Bestand, person: SessionPerson, tag: date | None = None) -> tuple[set[str], set[str]]:
    sicht = sicht_fuer_mandat(SessionPerson.objects.select_related("tenant__state_profile").get(pk=person.pk), tag=tag)
    return _unterlagen(b, sicht), _tagesordnung(b, sicht)


# --------------------------------------------------------------------------------------------------------------------
# Zeilen der Vorgabe
# --------------------------------------------------------------------------------------------------------------------


def test_mitglied_eines_ausschusses_sieht_nur_ihn(b: Bestand) -> None:
    assert _sieht(b, b.person(bau="member")) == ({"bau"}, set())


def test_mitglied_der_vertretung(b: Bestand) -> None:
    """Vertretung, Hauptausschuss und Ausschüsse mit Unterlagen, § 73 nur Tagesordnung, sonst nichts."""
    assert _sieht(b, b.person(rat="member")) == ({"rat", *AUSSCHUESSE}, {"jugend"})


def test_nie_eine_andere_koerperschaft(b: Bestand) -> None:
    assert _sieht(b, b.person(rat2="member")) == ({"rat2", "bau2"}, set())


@pytest.mark.parametrize("rolle", ["advisor", "basic_mandate"])
def test_beratende_wie_mitglied_einstellbar(b: Bestand, rolle: str) -> None:
    person = b.person(bau=rolle)
    assert _sieht(b, person) == ({"bau"}, set())
    b.koerperschaft(mandate_advisory_non_public=False)
    assert _sieht(b, person) == (set(), {"bau"})


@pytest.mark.parametrize("rolle", ["co_opted", "expert_citizen"])
def test_hinzugewaehlte_nur_der_eigene_ausschuss(b: Bestand, rolle: str) -> None:
    b.koerperschaft(mandate_advisory_non_public=False)
    assert _sieht(b, b.person(jugend=rolle)) == ({"jugend"}, set())


def test_gast_sieht_nichts_nichtoeffentliches(b: Bestand) -> None:
    assert _sieht(b, b.person(bau="guest", rat="guest")) == (set(), set())


def test_hauptverwaltungsbeamter_sieht_seine_koerperschaft(b: Bestand) -> None:
    person = b.person(rat="hvb")
    assert _sieht(b, person) == ({"rat", *AUSSCHUESSE, "jugend", "ortsrat", "beirat"}, set())
    haupt = next(g for g in mandat.fuer_person(person).gremien if g.organization_id == str(b.gremien["haupt"].pk))
    assert {mandat.FREIGABE, mandat.BENEHMEN, mandat.UNTERZEICHNUNG} <= haupt.aufgaben


def test_vorsitz_hat_die_stationen(b: Bestand) -> None:
    def aufgaben(rolle: str) -> set[str]:
        return mandat.fuer_person(b.person(bau=rolle)).gremien[0].aufgaben

    assert aufgaben("chair") - aufgaben("member") == {mandat.BENEHMEN, mandat.UNTERZEICHNUNG}


def test_fraktionsvorsitz_sieht_gremien_mit_eigenen_mitgliedern(b: Bestand) -> None:
    vorsitz = b.person(fraktion="chair")
    b.person(fraktion="member", jugend="member", ortsrat="guest")
    assert _sieht(b, vorsitz) == ({"fraktion", "jugend"}, set())
    b.koerperschaft(mandate_faction_chair=False)
    assert _sieht(b, vorsitz) == ({"fraktion"}, set())
    b.koerperschaft(mandate_faction_chair=None)
    assert _sieht(b, b.person(fraktion="member")) == ({"fraktion"}, set())


def test_fraktionssitzungen_sieht_kein_anderes_mitglied_der_vertretung(b: Bestand) -> None:
    unterlagen, tagesordnung = _sieht(b, b.person(rat="chair"))
    assert "fraktion" not in unterlagen | tagesordnung


@pytest.mark.parametrize("rolle", ["local_mayor", "member"])
def test_ortschaft_sieht_ihre_angelegenheiten(b: Bestand, rolle: str) -> None:
    person = b.person(ortsrat=rolle)
    assert _sieht(b, person) == ({"ortsrat"}, set())
    b.vorlagen["bau"].local_councils.add(b.gremien["ortsrat"])
    sicht = sicht_fuer_mandat(person)
    assert sicht.vorlage_noe(b.vorlagen["bau"]) and sicht.anlage_noe(b.dateien["bau"])
    assert SessionPaper.objects.filter(sicht.paper_q()).filter(pk=b.vorlagen["bau"].pk).exists()
    # Nur die Unterlage, nicht die Sitzung des Ausschusses
    assert not sicht.sitzung_noe(b.sitzungen["bau"])


def test_ortsvorsteher_in_der_vertretung_sieht_dort_nichts(b: Bestand) -> None:
    assert _sieht(b, b.person(rat="local_mayor")) == (set(), set())


def test_ortschaft_erst_mit_der_ladung(b: Bestand) -> None:
    person = b.person(ortsrat="local_mayor")
    b.vorlagen["bau"].local_councils.add(b.gremien["ortsrat"])
    SessionMeeting.objects.filter(pk=b.sitzungen["bau"].pk).update(invitation_sent_at=None)
    assert not sicht_fuer_mandat(person).vorlage_noe(b.vorlagen["bau"])


# --------------------------------------------------------------------------------------------------------------------
# Vertretungsfall
# --------------------------------------------------------------------------------------------------------------------


def _anfrage(b: Bestand, vertreten: SessionPerson, stellvertretung: SessionPerson, sitzung: str) -> SessionAttendance:
    """Absage mit Vertretungswunsch und Anfrage an die Stellvertretung."""
    absage = SessionAttendance.objects.create(
        meeting=b.sitzungen[sitzung], person=vertreten, status="declined", substitute_requested=True
    )
    versand = SessionInvitationDispatch.objects.create(
        meeting=b.sitzungen[sitzung], dispatch_type="substitution", subject="Vertretung"
    )
    SessionInvitationRecipient.objects.create(
        dispatch=versand, person=stellvertretung, name="x", substitute_for=vertreten
    )
    return absage


def test_stellvertretung_nur_im_vertretungsfall(b: Bestand) -> None:
    b.sitzung("bau_spaeter", "bau", timezone.localdate() + timedelta(days=60))
    mitglied, stellvertretung = b.person(bau="member"), b.person()
    b.besetzen(stellvertretung, "bau", substitute_for=mitglied)
    assert _sieht(b, stellvertretung) == (set(), set())

    absage = _anfrage(b, mitglied, stellvertretung, "bau")
    assert _sieht(b, stellvertretung) == ({"bau"}, set())
    # Bis 14 Tage nach der Sitzung, dann nicht mehr
    tag = timezone.localdate() + timedelta(days=5)
    assert _sieht(b, stellvertretung, tag + timedelta(days=14)) == ({"bau"}, set())
    assert _sieht(b, stellvertretung, tag + timedelta(days=15)) == (set(), set())
    b.koerperschaft(mandate_substitute_days=0)
    assert _sieht(b, stellvertretung, tag + timedelta(days=1)) == (set(), set())

    # Nimmt das Mitglied doch teil, endet der Vertretungsfall
    absage.substitute_requested = False
    absage.status = "confirmed"
    absage.save()
    assert _sieht(b, stellvertretung) == (set(), set())


def test_stellvertretung_die_teilnimmt(b: Bestand) -> None:
    mitglied, stellvertretung = b.person(bau="member"), b.person()
    b.besetzen(stellvertretung, "bau", substitute_for=mitglied)
    zeile = SessionAttendance.objects.create(meeting=b.sitzungen["bau"], person=stellvertretung, status="invited")
    assert _sieht(b, stellvertretung) == (set(), set())
    zeile.status = "present"
    zeile.save()
    assert _sieht(b, stellvertretung) == ({"bau"}, set())


def test_anfrage_an_andere_oeffnet_nichts(b: Bestand) -> None:
    mitglied, angefragt, andere = b.person(bau="member"), b.person(), b.person()
    b.besetzen(angefragt, "bau", substitute_for=mitglied)
    b.besetzen(andere, "bau", substitute_for=mitglied)
    _anfrage(b, mitglied, angefragt, "bau")
    assert _sieht(b, andere) == (set(), set())


def test_stellvertretung_mit_ratsmandat_hat_die_rechte_der_vertretung(b: Bestand) -> None:
    mitglied, stellvertretung = b.person(bau="member"), b.person(rat="member")
    b.besetzen(stellvertretung, "bau", substitute_for=mitglied)
    assert _sieht(b, stellvertretung) == ({"rat", *AUSSCHUESSE}, {"jugend"})


# --------------------------------------------------------------------------------------------------------------------
# Einstellungen
# --------------------------------------------------------------------------------------------------------------------


def test_je_koerperschaft_einstellbar(b: Bestand) -> None:
    person = b.person(rat="member")
    b.koerperschaft(
        mandate_committees="agenda", mandate_special_committees="documents", mandate_local_councils="agenda"
    )
    assert _sieht(b, person) == ({"rat", "jugend"}, {*AUSSCHUESSE, "ortsrat"})


def test_je_gremium_einstellbar_und_nie_fuer_eigene_mitglieder(b: Bestand) -> None:
    SessionOrganization.objects.filter(pk=b.gremien["bau"].pk).update(mandate_access="none")
    SessionOrganization.objects.filter(pk=b.gremien["beirat"].pk).update(mandate_access="agenda")
    assert _sieht(b, b.person(rat="member")) == ({"rat", "haupt", "umwelt"}, {"jugend", "beirat"})
    assert _sieht(b, b.person(bau="member")) == ({"bau"}, set())
    # Dieselbe Grenze gilt für den Fraktionsvorsitz
    vorsitz = b.person(fraktion="chair")
    b.person(fraktion="member", bau="member")
    assert _sieht(b, vorsitz) == ({"fraktion"}, set())


def test_ohne_vorgabe_des_landes_nur_eigene_gremien(b: Bestand) -> None:
    SessionTenant.objects.filter(pk=b.tenant.pk).update(state_profile=None)
    assert _sieht(b, b.person(rat="member")) == ({"rat"}, set())
    b.koerperschaft(mandate_committees="documents")
    assert _sieht(b, b.person(rat="member")) == ({"rat", *AUSSCHUESSE}, set())


# --------------------------------------------------------------------------------------------------------------------
# Beginn, Ende, Nachlauf
# --------------------------------------------------------------------------------------------------------------------


def test_endet_die_besetzung_endet_das_recht_am_selben_tag(b: Bestand) -> None:
    heute = timezone.localdate()
    person = b.person()
    b.besetzen(person, "bau", start_date=heute, end_date=heute + timedelta(days=9))
    assert _sieht(b, person, heute - timedelta(days=1)) == (set(), set())
    assert _sieht(b, person, heute) == ({"bau"}, set())
    assert _sieht(b, person, heute + timedelta(days=9)) == ({"bau"}, set())
    assert _sieht(b, person, heute + timedelta(days=10)) == (set(), set())


def test_nachlauf_nur_fuer_sitzungen_bis_zum_ende(b: Bestand) -> None:
    heute = timezone.localdate()
    b.koerperschaft(mandate_grace_days=30)
    b.sitzung("bau_frueher", "bau", heute - timedelta(days=20))
    person = b.person()
    b.besetzen(person, "bau", end_date=heute - timedelta(days=10))
    assert _sieht(b, person) == ({"bau_frueher"}, set())
    assert _sieht(b, person, heute + timedelta(days=20)) == ({"bau_frueher"}, set())
    assert _sieht(b, person, heute + timedelta(days=21)) == (set(), set())


def test_inaktive_person_sieht_nichts(b: Bestand) -> None:
    person = b.person(rat="member")
    person.is_active = False
    person.save()
    assert _sieht(b, person) == (set(), set())


def test_erst_mit_der_ladung(b: Bestand) -> None:
    person = b.person(rat="member")
    SessionMeeting.objects.filter(pk__in=[b.sitzungen["bau"].pk, b.sitzungen["jugend"].pk]).update(
        invitation_sent_at=None
    )
    assert _sieht(b, person) == ({"rat", "haupt", "umwelt"}, set())
    SessionMeeting.objects.filter(pk=b.sitzungen["bau"].pk).update(meeting_state="completed")
    assert "bau" in _sieht(b, person)[0]


def test_vorlage_in_der_beratungsfolge_ohne_top(b: Bestand) -> None:
    person = b.person(bau="member")
    vorlage = SessionPaper.objects.create(
        tenant=b.tenant, reference="V/f", name="Folge", status="approved", is_public=False
    )
    station = SessionConsultation.objects.create(paper=vorlage, organization=b.gremien["bau"], role="preliminary")
    assert not sicht_fuer_mandat(person).vorlage_noe(vorlage)
    station.meeting = b.sitzungen["bau"]
    station.save()
    assert sicht_fuer_mandat(person).vorlage_noe(vorlage)
    vorlage.status = "review"
    vorlage.save()
    assert not sicht_fuer_mandat(person).vorlage_noe(vorlage)


# --------------------------------------------------------------------------------------------------------------------
# Rangfolge: Vertrauliches und Mitwirkungsverbot
# --------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("rolle", ["member", "hvb"])
def test_vertrauliches_nur_fuer_den_kreis(b: Bestand, rolle: str) -> None:
    person = b.person(rat=rolle)
    b.vorlagen["bau"].is_confidential = True
    b.vorlagen["bau"].save()
    SessionAgendaItem.objects.filter(pk=b.tops["bau"].pk).update(is_confidential=True)

    def offen(wer: SessionPerson) -> tuple[bool, bool, bool]:
        sicht = sicht_fuer_mandat(wer)
        vorlage, top = (
            SessionPaper.objects.get(pk=b.vorlagen["bau"].pk),
            SessionAgendaItem.objects.get(pk=b.tops["bau"].pk),
        )
        return sicht.vorlage_noe(vorlage), sicht.top_noe(top), sicht.top_gelistet(top)

    assert offen(person) == (False, False, False)
    # Benannt ist nur das Gremium mit seinen Mitgliedern, nicht die ganze Vertretung
    SessionConfidentialAccess.objects.create(tenant=b.tenant, paper=b.vorlagen["bau"], organization=b.gremien["bau"])
    assert offen(person) == (False, False, False)
    assert offen(b.person(bau="member")) == (True, True, False)


def test_mitwirkungsverbot_geht_vor(b: Bestand) -> None:
    person = b.person(rat="member")
    SessionVote.objects.create(agenda_item=b.tops["bau"], person=person, vote="excluded")
    SessionVote.objects.create(agenda_item=b.tops["jugend"], person=person, vote="excluded")
    sicht = sicht_fuer_mandat(person)
    assert not sicht.top_noe(b.tops["bau"]) and not sicht.vorlage_noe(b.vorlagen["bau"])
    assert not sicht.anlage_noe(b.dateien["bau"])
    assert not sicht.top_gelistet(b.tops["jugend"])
    assert not SessionAgendaItem.objects.filter(sicht.agenda_item_q()).filter(pk=b.tops["jugend"].pk).exists()
    assert sicht.top_noe(b.tops["haupt"])


# --------------------------------------------------------------------------------------------------------------------
# Ausdrücklich zugewiesene Einsicht
# --------------------------------------------------------------------------------------------------------------------


def _zuweisen(b: Bestand, person: SessionPerson, *gremien: str, **werte: Any) -> SessionMandateAccess:
    heute = timezone.localdate()
    werte = {
        "valid_from": heute,
        "valid_until": heute + timedelta(days=30),
        "obligation_date": heute - timedelta(days=1),
        "obligation_evidence": "Akte",
        **werte,
    }
    zuweisung = SessionMandateAccess.objects.create(tenant=b.tenant, person=person, **werte)
    zuweisung.organizations.set([b.gremien[name] for name in gremien])
    return zuweisung


def test_mitarbeitende_nur_mit_befristeter_zuweisung(b: Bestand) -> None:
    person = b.person()
    assert _sieht(b, person) == (set(), set())
    zuweisung = _zuweisen(b, person, "bau", "haupt")
    assert _sieht(b, person) == ({"bau", "haupt"}, set())
    assert _sieht(b, person, zuweisung.valid_until + timedelta(days=1)) == (set(), set())
    zuweisung.revoked_at = timezone.now()
    zuweisung.save()
    assert _sieht(b, person) == (set(), set())


def test_ohne_verpflichtung_vor_beginn_keine_zuweisung(b: Bestand) -> None:
    heute = timezone.localdate()
    with pytest.raises(IntegrityError), transaction.atomic():
        _zuweisen(b, b.person(), "bau", obligation_date=heute + timedelta(days=1))
    with pytest.raises(IntegrityError), transaction.atomic():
        _zuweisen(b, b.person(), "bau", valid_until=heute - timedelta(days=1))


# --------------------------------------------------------------------------------------------------------------------
# Personen mit Zugang zum Sitzungsdienst
# --------------------------------------------------------------------------------------------------------------------


def _zugang(b: Bestand, person: SessionPerson, *rechte: str) -> SessionUser:
    haekchen = [f.name for f in SessionRole._meta.concrete_fields if f.name.startswith("can_")]
    rolle = SessionRole.objects.create(tenant=b.tenant, name="r", **{h: h[4:] in rechte for h in haekchen})
    konto = SessionUser.objects.create(user=cast(Any, person.account), tenant=b.tenant)
    konto.roles.set([rolle])
    return konto


def test_lesender_zugang_sieht_sein_mandat_auch_in_der_oberflaeche(b: Bestand) -> None:
    konto = _zugang(b, b.person(bau="member"), "view_meetings", "view_papers", "view_protocols")
    zugriff = zugriff_fuer(konto)
    assert {n for n, s in b.sitzungen.items() if zugriff.sieht_sitzung(s)} == {"bau"}
    assert {n for n, t in b.tops.items() if zugriff.sieht_top(t)} == {"bau"}
    assert {n for n, v in b.vorlagen.items() if zugriff.sieht_vorlage(v)} == {"bau"}
    assert {n for n, d in b.dateien.items() if zugriff.sieht_anlage(d)} == {"bau"}
    assert zugriff.sieht_noe_niederschrift(b.sitzungen["bau"])
    assert set(SessionMeeting.objects.visible_to(zugriff)) == {b.sitzungen["bau"]}
    assert set(SessionAgendaItem.objects.visible_to(zugriff)) == {b.tops["bau"]}
    assert set(SessionPaper.objects.visible_to(zugriff)) == {b.vorlagen["bau"]}
    assert set(SessionFile.objects.visible_to(zugriff)) == {b.dateien["bau"]}


def test_wer_schreibt_bekommt_nichtoeffentliches_nur_ueber_die_rolle(b: Bestand) -> None:
    """Kein Schreibweg über das Mandat: Die Oberfläche filtert mit denselben Listen auch Änderungen."""
    konto = _zugang(b, b.person(bau="member"), "view_meetings", "view_papers", "edit_papers", "edit_meetings")
    zugriff = zugriff_fuer(konto)
    assert not zugriff.sieht_sitzung(b.sitzungen["bau"]) and not zugriff.sieht_vorlage(b.vorlagen["bau"])
    # Die lesende Sicht der Schnittstelle zeigt das Mandat trotzdem
    assert _unterlagen(b, sicht_fuer_person(konto)) == {"bau"}


def test_ohne_grundrecht_oeffnet_das_mandat_den_sitzungsdienst_nicht(b: Bestand) -> None:
    zugriff = zugriff_fuer(_zugang(b, b.person(bau="member")))
    assert not zugriff.irgendwo("sitzung.sehen") and not zugriff.irgendwo("vorlage.sehen")
    assert not SessionFile.objects.visible_to(zugriff).exists()
