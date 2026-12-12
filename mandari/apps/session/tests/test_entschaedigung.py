# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Entschädigung 2.0 (Issue #152): Regeln, Personengruppen, Fraktionssitzungen, Posten aller Arten.

Rechenkern (``entschaedigung_service``) und Abrechnungslauf (``allowance_service.generate_allowances``) direkt, die
Befehle (``apps/session/befehle/entschaedigung.py``) über die gemeinsame Schnittstelle. Dass ohne Regeln alles wie
vorher bleibt, prüfen die bisherigen Tests der Abrechnung unverändert.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.common.tests.factories import UserFactory
from apps.session import befehle
from apps.session.befehle import entschaedigung as e
from apps.session.models import (
    SessionAllowance,
    SessionAllowanceRate,
    SessionAttendance,
    SessionEntschaedigungsprofil,
    SessionEntschaedigungsregel,
    SessionFraktionssitzung,
    SessionFraktionssitzungTeilnahme,
    SessionMeeting,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPerson,
    SessionRole,
    SessionTenant,
    SessionUser,
)
from apps.session.services import allowance_service, entschaedigung_service
from hub.commands import get_dispatcher

pytestmark = pytest.mark.django_db

BERLIN = ZoneInfo("Europe/Berlin")
IBAN = "DE89370400440532013000"
IBAN_ARBEITGEBER = "DE75512108001245126199"
IBAN_KASSE = "DE02120300000000202051"
#: Ein Dienstag und ein Donnerstag derselben Woche (feste Tage: nichts beim Import rechnen)
DIENSTAG = date(2026, 11, 17)
DONNERSTAG = date(2026, 11, 19)
SONNTAG = date(2026, 11, 22)
VON, BIS = date(2026, 11, 1), date(2026, 11, 30)


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def konto(tenant: SessionTenant) -> tuple[User, SessionUser]:
    user = cast(User, UserFactory())  # type: ignore[no-untyped-call]
    session_user = SessionUser.objects.create(user=user, tenant=tenant, is_active=True)
    rolle = SessionRole.objects.create(tenant=tenant, name=f"Rolle {uuid.uuid4().hex[:8]}", can_manage_allowances=True)
    session_user.roles.add(rolle)
    return user, session_user


def api(user: User, tenant: SessionTenant, befehl: str, inhalt: dict[str, Any]) -> Any:
    client = Client()
    client.force_login(user)
    return client.post(
        f"/api/mandari/v1/session/{tenant.slug}/befehle/{befehl}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )


@dataclass
class Stadt:
    tenant: SessionTenant
    rat: SessionOrganization
    bauausschuss: SessionOrganization
    fraktion: SessionOrganization
    sachbearbeitung: tuple[User, SessionUser]
    pruefung: tuple[User, SessionUser]

    def person(self, name: str, *, rolle: str = "member", gremium: SessionOrganization | None = None) -> SessionPerson:
        person = SessionPerson.objects.create(tenant=self.tenant, given_name="P", family_name=name)
        cast(Any, person).set_bank_iban_encrypted(IBAN)
        person.save()
        SessionOrganizationMembership.objects.create(
            organization=gremium or self.bauausschuss, person=person, role=rolle
        )
        return person

    def sitzung(self, tag: date, beginn: time, ende: time | None, gremium: SessionOrganization | None = None) -> Any:
        return SessionMeeting.objects.create(
            tenant=self.tenant,
            name=f"Sitzung {tag}",
            organization=gremium or self.bauausschuss,
            start=datetime.combine(tag, beginn, tzinfo=BERLIN),
            end=datetime.combine(tag, ende, tzinfo=BERLIN) if ende else None,
        )

    def regel(self, art: str, betrag: str, **werte: Any) -> SessionEntschaedigungsregel:
        werte.setdefault("gueltig_ab", date(2026, 1, 1))
        return SessionEntschaedigungsregel.objects.create(tenant=self.tenant, art=art, betrag=Decimal(betrag), **werte)

    def lauf(self) -> dict[str, Any]:
        return allowance_service.generate_allowances(self.tenant, VON, BIS, created_by=self.sachbearbeitung[1])

    def posten(self, person: SessionPerson) -> dict[str, SessionAllowance]:
        return {p.kind: p for p in SessionAllowance.objects.filter(person=person).exclude(status="cancelled")}


@pytest.fixture
def stadt() -> Stadt:
    tenant = SessionTenant.objects.create(
        name="Stadt Musterstadt",
        slug="musterstadt",
        settings={"allowances": {"debtor_name": "Stadtkasse", "debtor_iban": IBAN_KASSE}},
    )
    return Stadt(
        tenant=tenant,
        rat=SessionOrganization.objects.create(tenant=tenant, name="Rat", organization_type="council"),
        bauausschuss=SessionOrganization.objects.create(
            tenant=tenant, name="Bauausschuss", organization_type="committee", allowance_amount=Decimal("30.00")
        ),
        fraktion=SessionOrganization.objects.create(tenant=tenant, name="Fraktion A", organization_type="faction"),
        sachbearbeitung=konto(tenant),
        pruefung=konto(tenant),
    )


# =============================================================================
# Personengruppe und Regeln
# =============================================================================


@pytest.mark.parametrize(
    ("mitgliedschaften", "gruppe"),
    [
        ([("expert_citizen", "committee")], "sachkundig_buerger"),
        ([("expert_citizen", "committee"), ("member", "council")], "ratsmitglied"),
        ([("member", "local_council")], "bezirksvertretung"),
        ([("co_opted", "committee")], "hinzugewaehlt"),
        ([("member", "advisory")], "beirat"),
        ([("hvb", "council"), ("guest", "committee")], "sonstige"),
        ([], "sonstige"),
    ],
)
def test_personengruppe_aus_mitgliedschaften(mitgliedschaften: list[tuple[str, str]], gruppe: str) -> None:
    assert entschaedigung_service.gruppe_aus(mitgliedschaften) == gruppe


def test_personengruppe_im_profil_schlaegt_mitgliedschaft(stadt: Stadt) -> None:
    person = stadt.person("Ammer", rolle="expert_citizen")
    assert (
        entschaedigung_service.personengruppen(stadt.tenant, [person.pk], VON, BIS)[person.pk] == "sachkundig_buerger"
    )
    profil = SessionEntschaedigungsprofil.objects.create(
        tenant=stadt.tenant, person=person, personengruppe="sachkundig_einwohner"
    )
    gruppen = entschaedigung_service.personengruppen(stadt.tenant, [person.pk], VON, BIS, {person.pk: profil})
    assert gruppen[person.pk] == "sachkundig_einwohner"


def test_genaueste_regel_gilt_und_fassung_nach_tag(stadt: Stadt) -> None:
    allgemein = stadt.regel("sitzungsgeld", "20.00")
    gruppe = stadt.regel("sitzungsgeld", "25.00", personengruppe="sachkundig_buerger")
    gremium = stadt.regel("sitzungsgeld", "40.00", organization=stadt.bauausschuss)
    alt = stadt.regel("wegepauschale", "3.00", gueltig_ab=date(2025, 1, 1), gueltig_bis=date(2026, 11, 18))
    neu = stadt.regel("wegepauschale", "4.00", gueltig_ab=date(2026, 11, 19))
    regeln = [allgemein, gruppe, gremium, alt, neu]

    def regel(art: str, gruppe_: str, gremium_: Any, tag: date) -> Any:
        return entschaedigung_service.regel_fuer(
            regeln, art, gruppe=gruppe_, anlass="gremium", gremium=gremium_, tag=tag
        )

    assert regel("sitzungsgeld", "ratsmitglied", stadt.rat, DIENSTAG) == allgemein
    assert regel("sitzungsgeld", "sachkundig_buerger", stadt.rat, DIENSTAG) == gruppe
    assert regel("sitzungsgeld", "sachkundig_buerger", stadt.bauausschuss, DIENSTAG) == gremium
    assert regel("wegepauschale", "ratsmitglied", stadt.rat, DIENSTAG) == alt
    assert regel("wegepauschale", "ratsmitglied", stadt.rat, DONNERSTAG) == neu
    assert regel("verdienstausfall_regel", "ratsmitglied", stadt.rat, DIENSTAG) is None


@pytest.mark.parametrize(("roh", "gerundet"), [("1.1", "1.5"), ("2.5", "2.5"), ("2.51", "3.0"), ("0", "0")])
def test_halbe_stunde_aufgerundet(roh: str, gerundet: str) -> None:
    assert entschaedigung_service.halbe_stunde_auf(Decimal(roh)) == Decimal(gerundet)


# =============================================================================
# Abrechnungslauf
# =============================================================================


def test_lauf_mit_fahrtkosten_und_verdienstausfall(stadt: Stadt) -> None:
    stadt.regel("fahrtkosten_km", "0.30", steuer="steuerfrei")
    stadt.regel("wegepauschale", "5.00", steuer="steuerfrei")
    stadt.regel(
        "verdienstausfall_regel",
        "11.00",
        zeitfenster_von=time(8),
        zeitfenster_bis=time(19),
        zuschlag_stunden=Decimal("1.0"),
        nur_werktags=True,
        hoechststunden_tag=Decimal("8.0"),
        steuer="steuerpflichtig",
    )
    autofahrerin = stadt.person("Buchfink", rolle="expert_citizen")
    SessionEntschaedigungsprofil.objects.create(
        tenant=stadt.tenant, person=autofahrerin, verkehrsmittel="kfz", entfernung_km="12,5", verdienstausfall="regel"
    )
    radfahrer = stadt.person("Dohle")
    sitzung = stadt.sitzung(DIENSTAG, time(16), time(20))
    SessionAttendance.objects.create(meeting=sitzung, person=autofahrerin, status="present")
    SessionAttendance.objects.create(meeting=sitzung, person=radfahrer, status="present")

    stats = stadt.lauf()

    assert stats["created"] == 5
    posten = stadt.posten(autofahrerin)
    assert set(posten) == {"sitzungsgeld", "fahrtkosten_km", "verdienstausfall_regel"}
    assert posten["sitzungsgeld"].amount == Decimal("30.00")
    assert (posten["fahrtkosten_km"].menge, posten["fahrtkosten_km"].amount) == (Decimal("25.00"), Decimal("7.50"))
    # 16 bis 19 Uhr im Zeitfenster (3 Stunden) plus eine Stunde Wegezeit
    verdienst = posten["verdienstausfall_regel"]
    assert (verdienst.menge, verdienst.einzelsatz, verdienst.amount) == (
        Decimal("4.0"),
        Decimal("11.00"),
        Decimal("44.00"),
    )
    assert verdienst.steuer == "steuerpflichtig"
    # Ohne Profil: Sitzungsgeld und Wegepauschale
    assert {k: p.amount for k, p in stadt.posten(radfahrer).items()} == {
        "sitzungsgeld": Decimal("30.00"),
        "wegepauschale": Decimal("5.00"),
    }
    # Idempotent: zweiter Lauf legt nichts an
    assert stadt.lauf()["created"] == 0


def test_verdienstausfall_mit_ankunft_sonntag_und_ohne_ende(stadt: Stadt) -> None:
    stadt.regel("verdienstausfall_regel", "10.00", zeitfenster_von=time(8), zeitfenster_bis=time(19), nur_werktags=True)
    person = stadt.person("Elster")
    SessionEntschaedigungsprofil.objects.create(tenant=stadt.tenant, person=person, verdienstausfall="regel")
    werktag = stadt.sitzung(DIENSTAG, time(9), time(12))
    SessionAttendance.objects.create(meeting=werktag, person=person, status="joined_late", arrival_time=time(10, 10))
    sonntag = stadt.sitzung(SONNTAG, time(9), time(12))
    SessionAttendance.objects.create(meeting=sonntag, person=person, status="present")
    offen = stadt.sitzung(DONNERSTAG, time(9), None)
    SessionAttendance.objects.create(meeting=offen, person=person, status="present")

    stats = stadt.lauf()

    verdienst = SessionAllowance.objects.get(person=person, kind="verdienstausfall_regel")
    assert verdienst.attendance is not None and verdienst.attendance.meeting == werktag
    assert verdienst.menge == Decimal("2.0")  # 10:10 bis 12:00, aufgerundet
    assert stats["without_duration"] == 1


def test_hoechststunden_je_tag_ueber_zwei_sitzungen(stadt: Stadt) -> None:
    stadt.regel("verdienstausfall_regel", "10.00", hoechststunden_tag=Decimal("5.0"))
    person = stadt.person("Fink")
    SessionEntschaedigungsprofil.objects.create(tenant=stadt.tenant, person=person, verdienstausfall="regel")
    for beginn, ende in ((time(9), time(12)), (time(13), time(17))):
        SessionAttendance.objects.create(meeting=stadt.sitzung(DIENSTAG, beginn, ende), person=person, status="present")

    stadt.lauf()

    posten = SessionAllowance.objects.filter(person=person, kind="verdienstausfall_regel")
    stunden = sorted(cast(Decimal, p.menge) for p in posten)
    assert stunden == [Decimal("2.0"), Decimal("3.0")]


def test_satz_je_funktion_geht_der_regel_vor_ohne_regeln_wie_bisher(stadt: Stadt) -> None:
    vorsitz = stadt.person("Gans", rolle="chair")
    mitglied = stadt.person("Habicht")
    sitzung = stadt.sitzung(DIENSTAG, time(17), time(19))
    SessionAttendance.objects.create(meeting=sitzung, person=vorsitz, status="present", role="chair")
    SessionAttendance.objects.create(meeting=sitzung, person=mitglied, status="present")
    SessionAllowanceRate.objects.create(organization=stadt.bauausschuss, role="chair", amount=Decimal("60.00"))

    stadt.lauf()
    assert stadt.posten(vorsitz)["sitzungsgeld"].amount == Decimal("60.00")
    assert stadt.posten(mitglied)["sitzungsgeld"].amount == Decimal("30.00")
    assert set(stadt.posten(mitglied)) == {"sitzungsgeld"}


def test_nachweis_fehlt_sperrt_genehmigung(stadt: Stadt) -> None:
    stadt.regel("verdienstausfall_nachweis", "40.00", nachweis="bescheinigung")
    person = stadt.person("Ibis")
    profil = SessionEntschaedigungsprofil.objects.create(
        tenant=stadt.tenant,
        person=person,
        verdienstausfall="nachweis",
        stundensatz="52,00",
        nachweis_bis="2026-06-30",
    )
    SessionAttendance.objects.create(
        meeting=stadt.sitzung(DIENSTAG, time(9), time(11)), person=person, status="present"
    )

    stadt.lauf()
    posten = stadt.posten(person)["verdienstausfall_nachweis"]
    assert (posten.einzelsatz, posten.amount, posten.nachweis) == (Decimal("40.00"), Decimal("80.00"), "fehlt")
    assert posten.pk in entschaedigung_service.pruefhinweise([posten])

    stats = allowance_service.approve_allowances(
        SessionAllowance.objects.filter(person=person), stadt.pruefung[1], four_eyes=True
    )
    assert stats["blocked_evidence"] == 1 and stats["approved"] == 1  # Sitzungsgeld ja, Verdienstausfall nein

    antwort = api(
        stadt.pruefung[0], stadt.tenant, e.POSTEN_AENDERN, {"allowance": str(posten.pk), "nachweis": "liegt_vor"}
    )
    assert antwort.status_code == 201, antwort.content
    posten.refresh_from_db()
    assert allowance_service.approve_allowances([posten], stadt.pruefung[1], four_eyes=True)["approved"] == 1
    profil.refresh_from_db()


def test_erstattung_an_arbeitgeber_geht_auf_dessen_konto(stadt: Stadt) -> None:
    stadt.regel("arbeitgeber_erstattung", "60.00", steuer="arbeitgeber")
    person = stadt.person("Kauz")
    SessionEntschaedigungsprofil.objects.create(
        tenant=stadt.tenant,
        person=person,
        verdienstausfall="arbeitgeber",
        stundensatz="35",
        arbeitgeber_name="Stadtwerke GmbH",
        arbeitgeber_iban=IBAN_ARBEITGEBER,
    )
    SessionAttendance.objects.create(
        meeting=stadt.sitzung(DIENSTAG, time(9), time(11)), person=person, status="present"
    )
    stadt.lauf()
    for posten in SessionAllowance.objects.filter(person=person):
        posten.status = "approved"
        posten.nachweis = ""
        posten.save()

    export = allowance_service.export_sepa(
        stadt.tenant,
        allowance_service.period_allowances(stadt.tenant, VON, BIS),
        kind=allowance_service.KIND_SESSION,
        debtor_name="Stadtkasse",
        debtor_iban=IBAN_KASSE,
    )

    assert export.transaction_count == 2
    xml = export.xml.decode()
    assert IBAN_ARBEITGEBER in xml and IBAN in xml
    assert "Erstattung Verdienstausfall" in xml and "Stadtwerke GmbH" in xml
    assert stadt.posten(person)["arbeitgeber_erstattung"].amount == Decimal("70.00")


# =============================================================================
# Fraktionssitzungen
# =============================================================================


def _melden(stadt: Stadt, *personen: SessionPerson, tag: date = DONNERSTAG) -> Any:
    antwort = api(
        stadt.sachbearbeitung[0],
        stadt.tenant,
        e.FRAKTION_MELDEN,
        {
            "faction": str(stadt.fraktion.pk),
            "datum": tag.isoformat(),
            "beginn": "18:00",
            "ende": "20:30",
            "art": "arbeitskreis",
            "bezeichnung": "AK Umwelt",
            "teilnehmende": [{"person": str(p.pk)} for p in personen],
        },
    )
    assert antwort.status_code == 201, antwort.content
    return SessionFraktionssitzung.objects.get(pk=antwort.json()["reference"])


def test_fraktionssitzung_melden_anerkennen_abrechnen(stadt: Stadt) -> None:
    stadt.regel("sitzungsgeld", "25.00", anlass="fraktion", hoechstzahl_jahr=1)
    buerger = stadt.person("Lerche", rolle="expert_citizen")
    sitzung = _melden(stadt, buerger)
    zweite = _melden(stadt, buerger, tag=DIENSTAG)
    assert sitzung.status == "gemeldet" and sitzung.teilnahmen.count() == 1

    # Gemeldet zählt noch nicht
    assert stadt.lauf()["created"] == 0
    for fs in (sitzung, zweite):
        antwort = api(stadt.pruefung[0], stadt.tenant, e.FRAKTION_ANERKENNEN, {"faction_meeting": str(fs.pk)})
        assert antwort.status_code == 201, antwort.content

    stats = stadt.lauf()
    assert (stats["created"], stats["skipped_limit"]) == (1, 1)  # höchstens eine im Jahr
    posten = SessionAllowance.objects.get(person=buerger, kind="sitzungsgeld")
    assert posten.fraktionsteilnahme is not None
    assert posten.fraktionsteilnahme.sitzung == zweite  # die frühere Sitzung zuerst
    assert posten.gremium == stadt.fraktion and posten.anlass_text == "Arbeitskreis: AK Umwelt"
    assert allowance_service.period_allowances(stadt.tenant, VON, BIS, stadt.fraktion).count() == 1

    # Ablehnen storniert den offenen Posten; Löschen geht mit Posten nicht
    abgelehnt = api(
        stadt.pruefung[0],
        stadt.tenant,
        e.FRAKTION_ABLEHNEN,
        {"faction_meeting": str(zweite.pk), "anmerkung": "Doppelt"},
    )
    assert abgelehnt.status_code == 201 and abgelehnt.json()["data"]["storniert"] == 1
    geloescht = api(stadt.pruefung[0], stadt.tenant, e.FRAKTION_LOESCHEN, {"faction_meeting": str(zweite.pk)})
    assert geloescht.status_code == 409


def test_fraktionssitzung_nur_fuer_fraktionen(stadt: Stadt) -> None:
    person = stadt.person("Meise")
    antwort = api(
        stadt.sachbearbeitung[0],
        stadt.tenant,
        e.FRAKTION_MELDEN,
        {
            "faction": str(stadt.bauausschuss.pk),
            "datum": DONNERSTAG.isoformat(),
            "beginn": "18:00",
            "ende": "20:00",
            "teilnehmende": [{"person": str(person.pk)}],
        },
    )
    assert antwort.status_code == 422


# =============================================================================
# Befehle: Regeln, Profil, Posten von Hand
# =============================================================================


NEUE_BEFEHLE = [
    e.REGEL_SETZEN,
    e.REGEL_LOESCHEN,
    e.PROFIL_SETZEN,
    e.FRAKTION_MELDEN,
    e.FRAKTION_AENDERN,
    e.FRAKTION_ANERKENNEN,
    e.FRAKTION_ABLEHNEN,
    e.FRAKTION_LOESCHEN,
    e.POSTEN_ANLEGEN,
    e.POSTEN_AENDERN,
]


@pytest.mark.parametrize("name", NEUE_BEFEHLE)
def test_befehle_registriert_und_freigegeben(name: str) -> None:
    assert (name, 1) in get_dispatcher().handlers
    assert get_dispatcher().exposure(name, 1) == befehle.FREIGABE


def test_regel_nach_abrechnung_nur_noch_beenden(stadt: Stadt) -> None:
    angelegt = api(
        stadt.sachbearbeitung[0],
        stadt.tenant,
        e.REGEL_SETZEN,
        {"art": "wegepauschale", "betrag": "5,00", "steuer": "steuerfrei", "gueltig_ab": "2026-01-01"},
    )
    assert angelegt.status_code == 201, angelegt.content
    regel_id = angelegt.json()["reference"]
    person = stadt.person("Nachtigall")
    SessionAttendance.objects.create(
        meeting=stadt.sitzung(DIENSTAG, time(17), time(19)), person=person, status="present"
    )
    stadt.lauf()
    assert stadt.posten(person)["wegepauschale"].regel_id == uuid.UUID(regel_id)

    inhalt = {
        "rule": regel_id,
        "art": "wegepauschale",
        "betrag": "6,00",
        "steuer": "steuerfrei",
        "gueltig_ab": "2026-01-01",
    }
    assert api(stadt.sachbearbeitung[0], stadt.tenant, e.REGEL_SETZEN, inhalt).status_code == 409
    beenden = {**inhalt, "betrag": "5,00", "gueltig_bis": "2026-12-31"}
    assert api(stadt.sachbearbeitung[0], stadt.tenant, e.REGEL_SETZEN, beenden).status_code == 201
    assert api(stadt.sachbearbeitung[0], stadt.tenant, e.REGEL_LOESCHEN, {"rule": regel_id}).status_code == 409
    assert SessionEntschaedigungsregel.objects.get(pk=regel_id).gueltig_bis == date(2026, 12, 31)


def test_profil_speichern_prueft_iban_und_setzt_genehmigung_zurueck(stadt: Stadt) -> None:
    stadt.regel("arbeitgeber_erstattung", "60.00", steuer="arbeitgeber")
    person = stadt.person("Pirol")
    falsch = api(
        stadt.sachbearbeitung[0],
        stadt.tenant,
        e.PROFIL_SETZEN,
        {"person": str(person.pk), "arbeitgeber_iban": "DE00123"},
    )
    assert falsch.status_code == 422
    inhalt = {
        "person": str(person.pk),
        "verdienstausfall": "arbeitgeber",
        "stundensatz": "30",
        "arbeitgeber_name": "Firma",
        "arbeitgeber_iban": IBAN_ARBEITGEBER,
    }
    assert api(stadt.sachbearbeitung[0], stadt.tenant, e.PROFIL_SETZEN, inhalt).status_code == 201
    SessionAttendance.objects.create(
        meeting=stadt.sitzung(DIENSTAG, time(9), time(10)), person=person, status="present"
    )
    stadt.lauf()
    posten = stadt.posten(person)["arbeitgeber_erstattung"]
    posten.status = "approved"
    posten.save()

    antwort = api(
        stadt.pruefung[0], stadt.tenant, e.PROFIL_SETZEN, {"person": str(person.pk), "arbeitgeber_iban": IBAN}
    )
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"]["genehmigungen_zurueckgesetzt"] == 1
    posten.refresh_from_db()
    assert posten.status == "pending" and posten.created_by == stadt.pruefung[1]
    assert stadt.posten(person)["sitzungsgeld"].status == "pending"  # nie genehmigt, unverändert


def test_posten_von_hand_mit_nachweis_und_doppelt(stadt: Stadt) -> None:
    person = stadt.person("Rabe")
    sitzung = stadt.sitzung(DIENSTAG, time(17), time(19))
    SessionAttendance.objects.create(meeting=sitzung, person=person, status="present")
    inhalt = {
        "person": str(person.pk),
        "kind": "fahrtkosten_beleg",
        "meeting": str(sitzung.pk),
        "betrag": "7,40",
        "beschreibung": "Fahrkarte VRR",
    }
    antwort = api(stadt.sachbearbeitung[0], stadt.tenant, e.POSTEN_ANLEGEN, inhalt)
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"] == {"betrag": "7,40", "nachweis": "fehlt"}
    posten = SessionAllowance.objects.get(pk=antwort.json()["reference"])
    assert (posten.steuer, posten.anlass_datum, posten.created_by) == ("steuerfrei", DIENSTAG, stadt.sachbearbeitung[1])
    assert api(stadt.sachbearbeitung[0], stadt.tenant, e.POSTEN_ANLEGEN, inhalt).status_code == 409

    auslage = api(
        stadt.sachbearbeitung[0],
        stadt.tenant,
        e.POSTEN_ANLEGEN,
        {
            "person": str(person.pk),
            "kind": "auslage",
            "datum": "2026-11-20",
            "betrag": "12",
            "nachweis_liegt_vor": True,
        },
    )
    assert auslage.status_code == 201, auslage.content
    ohne_sitzung = SessionAllowance.objects.get(pk=auslage.json()["reference"])
    assert (ohne_sitzung.nachweis, ohne_sitzung.anlass_datum, ohne_sitzung.gremium) == (
        "liegt_vor",
        date(2026, 11, 20),
        None,
    )
    assert allowance_service.period_allowances(stadt.tenant, VON, BIS).filter(pk=ohne_sitzung.pk).exists()
    # Lauf storniert Posten ohne Sitzung nicht
    stadt.lauf()
    ohne_sitzung.refresh_from_db()
    assert ohne_sitzung.status == "pending"


def test_jahresuebersicht_nach_steuer(stadt: Stadt) -> None:
    stadt.regel("wegepauschale", "5.00", steuer="steuerfrei")
    person = stadt.person("Specht")
    SessionAttendance.objects.create(
        meeting=stadt.sitzung(DIENSTAG, time(17), time(19)), person=person, status="present"
    )
    stadt.lauf()
    zeile = allowance_service.year_summary(stadt.tenant, 2026)[0]
    assert zeile["tax"]["aufwand"] == Decimal("30.00") and zeile["tax"]["steuerfrei"] == Decimal("5.00")
    csv = allowance_service.year_summary_csv([zeile], 2026)
    assert csv.splitlines()[0].endswith("Aufwandsentschaedigung;Steuerfrei;Steuerpflichtig;An Arbeitgeber")


# =============================================================================
# Oberfläche im neuen Rahmen
# =============================================================================


def _seite(stadt: Stadt, konto_: tuple[User, SessionUser] | None = None) -> Client:
    """Angemeldeter Client der Sachbearbeitung; der Mandant nutzt den neuen Rahmen."""
    SessionTenant.objects.filter(pk=stadt.tenant.pk).update(session_new_design=True)
    client = Client()
    client.force_login((konto_ or stadt.sachbearbeitung)[0])
    return client


def _adresse(stadt: Stadt, name: str, **kw: Any) -> str:
    return reverse(f"session:{name}", kwargs={"tenant_slug": stadt.tenant.slug, **kw})


ZEITRAUM = {"from": VON.isoformat(), "to": BIS.isoformat()}


def test_seite_zeigt_regeln_arten_und_pruefhinweise(stadt: Stadt) -> None:
    stadt.regel("wegepauschale", "4.50", personengruppe="sachkundig_buerger", nachweis="angabe")
    person = stadt.person("Ammer", rolle="expert_citizen")
    SessionAllowance.objects.create(
        tenant=stadt.tenant,
        person=person,
        kind="fahrtkosten_beleg",
        datum=DIENSTAG,
        amount=Decimal("8.40"),
        nachweis="fehlt",
        beschreibung="Fahrkarte",
        status="pending",
    )
    antwort = _seite(stadt).get(_adresse(stadt, "allowances"), ZEITRAUM)
    assert antwort.status_code == 200
    html = antwort.content.decode()
    assert "session/neu/sitzungsgelder.html" in {t.name for t in antwort.templates}
    assert "Wegepauschale" in html and "Sachkundige/r Bürger/in" in html and "4,50 €" in html
    assert "Fahrtkosten Bus und Bahn" in html and "Fahrkarte" in html
    assert 'data-testid="pruefhinweis">Nachweis fehlt<' in html
    assert "1 mit Prüfhinweis." in html
    assert _adresse(stadt, "allowance_faction_meetings") in html
    assert "Posten hinzufügen" in html and "Regel anlegen" in html


def test_regel_ueber_formular_anlegen_beenden_und_loeschen(stadt: Stadt) -> None:
    client = _seite(stadt)
    antwort = client.post(
        _adresse(stadt, "allowance_rule_save"),
        {
            **ZEITRAUM,
            "art": "fahrtkosten_km",
            "betrag": "0,30",
            "gueltig_ab": "2026-01-01",
            "personengruppe": "",
            "anlass": "gremium",
            "organization": "",
            "nachweis": "keiner",
            "zeitfenster_von": "",
            "hoechstzahl_tag": "",
            "hoechstzahl_jahr": "2",
            "nur_werktags": "on",
        },
    )
    assert antwort.status_code == 302 and antwort["Location"].endswith("#regeln-titel")
    regel = SessionEntschaedigungsregel.objects.get(tenant=stadt.tenant)
    assert (regel.betrag, regel.anlass, regel.hoechstzahl_jahr, regel.nur_werktags) == (
        Decimal("0.30"),
        "gremium",
        2,
        True,
    )

    # Nach einer Abrechnung: beenden ja, löschen nein
    person = stadt.person("Brandt")
    SessionAllowance.objects.create(
        tenant=stadt.tenant, person=person, kind="fahrtkosten_km", datum=DIENSTAG, regel=regel, amount=Decimal("6")
    )
    client.post(_adresse(stadt, "allowance_rule_end", rule_id=regel.pk), {**ZEITRAUM, "gueltig_bis": "2026-12-31"})
    regel.refresh_from_db()
    assert regel.gueltig_bis == date(2026, 12, 31)
    antwort = client.post(_adresse(stadt, "allowance_rule_delete", rule_id=regel.pk), ZEITRAUM, follow=True)
    assert SessionEntschaedigungsregel.objects.filter(pk=regel.pk).exists()
    assert "schon abgerechnet" in antwort.content.decode()

    frei = stadt.regel("auslage", "50.00")
    client.post(_adresse(stadt, "allowance_rule_delete", rule_id=frei.pk), ZEITRAUM)
    assert not SessionEntschaedigungsregel.objects.filter(pk=frei.pk).exists()


def test_regel_formular_meldet_ungueltige_hoechstzahl(stadt: Stadt) -> None:
    antwort = _seite(stadt).post(
        _adresse(stadt, "allowance_rule_save"),
        {**ZEITRAUM, "art": "sitzungsgeld", "betrag": "20", "gueltig_ab": "2026-01-01", "hoechstzahl_tag": "x"},
        follow=True,
    )
    assert "ganze Zahl von 1 bis 366" in antwort.content.decode()
    assert not SessionEntschaedigungsregel.objects.exists()


def test_fraktionssitzung_ueber_die_seite(stadt: Stadt) -> None:
    ammer = stadt.person("Ammer", rolle="expert_citizen")
    SessionOrganizationMembership.objects.create(organization=stadt.fraktion, person=ammer, role="member")
    client = _seite(stadt)
    seite = client.get(_adresse(stadt, "allowance_faction_meetings"), ZEITRAUM)
    assert seite.status_code == 200
    assert f'value="{ammer.pk}"' in seite.content.decode()

    client.post(
        _adresse(stadt, "allowance_faction_meeting_report"),
        {
            **ZEITRAUM,
            "faction": str(stadt.fraktion.pk),
            "datum": DONNERSTAG.isoformat(),
            "beginn": "18:00",
            "ende": "20:00",
            "art": "gesamt",
            "bezeichnung": "",
            "teilnehmende": [str(ammer.pk), str(ammer.pk)],
        },
    )
    sitzung = SessionFraktionssitzung.objects.get(tenant=stadt.tenant)
    assert [t.person_id for t in sitzung.teilnahmen.all()] == [ammer.pk]
    assert sitzung.status == "gemeldet"

    client.post(_adresse(stadt, "allowance_faction_meeting_recognize", faction_meeting_id=sitzung.pk), ZEITRAUM)
    sitzung.refresh_from_db()
    assert sitzung.status == "anerkannt"
    html = client.get(_adresse(stadt, "allowance_faction_meetings"), ZEITRAUM).content.decode()
    assert "1 anerkannt" in html and "P Ammer" in html

    # Ohne Begründung keine Ablehnung, mit Begründung schon
    client.post(_adresse(stadt, "allowance_faction_meeting_reject", faction_meeting_id=sitzung.pk), ZEITRAUM)
    sitzung.refresh_from_db()
    assert sitzung.status == "anerkannt"
    client.post(
        _adresse(stadt, "allowance_faction_meeting_reject", faction_meeting_id=sitzung.pk),
        {**ZEITRAUM, "anmerkung": "Doppelt gemeldet"},
    )
    sitzung.refresh_from_db()
    assert (sitzung.status, sitzung.anmerkung) == ("abgelehnt", "Doppelt gemeldet")

    client.post(_adresse(stadt, "allowance_faction_meeting_delete", faction_meeting_id=sitzung.pk), ZEITRAUM)
    assert not SessionFraktionssitzung.objects.filter(pk=sitzung.pk).exists()


def test_posten_von_hand_und_nachweis_ueber_die_seite(stadt: Stadt) -> None:
    person = stadt.person("Ammer")
    client = _seite(stadt)
    antwort = client.post(
        _adresse(stadt, "allowance_item_add"),
        {
            **ZEITRAUM,
            "person": str(person.pk),
            "kind": "fahrtkosten_beleg",
            "anlass": "",
            "datum": DIENSTAG.isoformat(),
            "betrag": "8,40",
            "beschreibung": "Fahrkarte",
        },
        follow=True,
    )
    posten = SessionAllowance.objects.get(person=person)
    assert (posten.amount, posten.nachweis, posten.status) == (Decimal("8.40"), "fehlt", "pending")
    assert "Der Nachweis fehlt noch" in antwort.content.decode()

    client.post(_adresse(stadt, "allowance_item_evidence", allowance_id=posten.pk), ZEITRAUM)
    posten.refresh_from_db()
    assert posten.nachweis == "liegt_vor"

    # Zu einer Sitzung ohne Anwesenheit der Person: Meldung statt Posten
    sitzung = stadt.sitzung(DIENSTAG, time(17), time(19))
    antwort = client.post(
        _adresse(stadt, "allowance_item_add"),
        {**ZEITRAUM, "person": str(person.pk), "kind": "auslage", "anlass": f"sitzung:{sitzung.pk}", "betrag": "5"},
        follow=True,
    )
    assert "keine Anwesenheit" in antwort.content.decode()
    assert SessionAllowance.objects.filter(person=person).count() == 1


def test_profil_auf_der_personenseite(stadt: Stadt) -> None:
    person = stadt.person("Ammer", rolle="expert_citizen")
    client = _seite(stadt)
    html = client.get(_adresse(stadt, "person_detail", person_id=person.pk)).content.decode()
    assert 'data-testid="entschaedigung"' in html
    assert "Sachkundige/r Bürger/in" in html and "(aus den Mitgliedschaften)" in html

    antwort = client.post(
        _adresse(stadt, "allowance_profile_save", person_id=person.pk),
        {
            "personengruppe": "",
            "kreditornummer": "70001234",
            "verdienstausfall": "arbeitgeber",
            "stundensatz": "32,50",
            "nachweis_gueltig_bis": "",
            "arbeitgeber_name": "Muster GmbH",
            "arbeitgeber_iban": IBAN_ARBEITGEBER,
            "arbeitgeber_bic": "",
            "entfernung_km": "12",
            "verkehrsmittel": "kfz",
        },
    )
    assert antwort.status_code == 302 and antwort["Location"].endswith("#entschaedigung-titel")
    profil = SessionEntschaedigungsprofil.objects.get(person=person)
    assert (profil.kreditornummer, profil.stundensatz_betrag, profil.arbeitgeber_iban, profil.entfernung) == (
        "70001234",
        Decimal("32.50"),
        IBAN_ARBEITGEBER,
        Decimal("12"),
    )
    assert profil.haushaltsfuehrung is False
    html = client.get(_adresse(stadt, "person_detail", person_id=person.pk)).content.decode()
    assert "Muster GmbH" in html and "Erstattung an den Arbeitgeber" in html and "12 km einfach" in html


def test_entschaedigung_nur_mit_recht(stadt: Stadt) -> None:
    user = cast(User, UserFactory())  # type: ignore[no-untyped-call]
    SessionUser.objects.create(user=user, tenant=stadt.tenant, is_active=True)
    person = stadt.person("Ammer")
    client = _seite(stadt, (user, SessionUser.objects.get(user=user)))
    assert client.get(_adresse(stadt, "allowance_faction_meetings")).status_code in (302, 403)
    antwort = client.post(
        _adresse(stadt, "allowance_rule_save"), {"art": "sitzungsgeld", "betrag": "20", "gueltig_ab": "2026-01-01"}
    )
    assert antwort.status_code in (302, 403)
    assert not SessionEntschaedigungsregel.objects.exists()
    client.post(_adresse(stadt, "allowance_profile_save", person_id=person.pk), {"kreditornummer": "1"})
    assert not SessionEntschaedigungsprofil.objects.exists()


# =============================================================================
# Korrekturen aus dem Review von PR #1860
# =============================================================================


def test_ankunft_nach_mitternacht_gehoert_zum_folgetag(stadt: Stadt) -> None:
    person = stadt.person("Uhu")
    sitzung = SessionFraktionssitzung(
        tenant=stadt.tenant, fraktion=stadt.fraktion, datum=DIENSTAG, beginn=time(23), ende=time(2)
    )
    spaet = entschaedigung_service.anlass_aus_teilnahme(
        SessionFraktionssitzungTeilnahme(sitzung=sitzung, person=person, ankunft=time(0, 30), abgang=time(1))
    )
    mittwoch = date(2026, 11, 18)
    assert (spaet.beginn, spaet.ende) == (
        datetime.combine(mittwoch, time(0, 30), tzinfo=BERLIN),
        datetime.combine(mittwoch, time(1), tzinfo=BERLIN),
    )
    frueh = entschaedigung_service.anlass_aus_teilnahme(
        SessionFraktionssitzungTeilnahme(sitzung=sitzung, person=person, ankunft=time(23, 30), abgang=time(1))
    )
    assert frueh.beginn == datetime.combine(DIENSTAG, time(23, 30), tzinfo=BERLIN)
    assert frueh.ende == datetime.combine(mittwoch, time(1), tzinfo=BERLIN)
    # Ohne Mitternacht bleibt eine frühe Ankunft beim Beginn der Sitzung
    abend = SessionFraktionssitzung(
        tenant=stadt.tenant, fraktion=stadt.fraktion, datum=DIENSTAG, beginn=time(18), ende=time(20)
    )
    vorher = entschaedigung_service.anlass_aus_teilnahme(
        SessionFraktionssitzungTeilnahme(sitzung=abend, person=person, ankunft=time(17, 30))
    )
    assert vorher.beginn == datetime.combine(DIENSTAG, time(18), tzinfo=BERLIN)


def test_sitzungsgeld_aus_regel_mit_hoechstbetrag_und_nachweis(stadt: Stadt) -> None:
    stadt.regel("sitzungsgeld", "100.00", hoechstbetrag=Decimal("50.00"), nachweis="beleg")
    person = stadt.person("Star")
    SessionAttendance.objects.create(
        meeting=stadt.sitzung(DIENSTAG, time(17), time(19)), person=person, status="present"
    )
    stadt.lauf()
    posten = stadt.posten(person)["sitzungsgeld"]
    assert (posten.amount, posten.nachweis) == (Decimal("50.00"), "fehlt")


@pytest.mark.parametrize(("verlangt", "stand"), [("beleg", "fehlt"), ("bescheinigung", "liegt_vor")])
def test_profil_ersetzt_keinen_beleg(stadt: Stadt, verlangt: str, stand: str) -> None:
    stadt.regel("verdienstausfall_nachweis", "40.00", nachweis=verlangt)
    person = stadt.person("Wiedehopf")
    SessionEntschaedigungsprofil.objects.create(
        tenant=stadt.tenant,
        person=person,
        verdienstausfall="nachweis",
        stundensatz="30",
        nachweis_bis="2027-06-30",
    )
    SessionAttendance.objects.create(
        meeting=stadt.sitzung(DIENSTAG, time(9), time(11)), person=person, status="present"
    )
    stadt.lauf()
    assert stadt.posten(person)["verdienstausfall_nachweis"].nachweis == stand


def test_betrag_ueber_der_speichergrenze_wird_gemeldet(stadt: Stadt) -> None:
    regel = stadt.regel("fahrtkosten_km", "1000.00")
    person = stadt.person("Zaunkoenig")
    SessionEntschaedigungsprofil.objects.create(
        tenant=stadt.tenant, person=person, entfernung_km="500", verkehrsmittel="kfz"
    )
    SessionAttendance.objects.create(
        meeting=stadt.sitzung(DIENSTAG, time(17), time(19)), person=person, status="present"
    )
    stats = stadt.lauf()
    assert stats["too_high"] == [("fahrtkosten_km", DIENSTAG, regel)]
    assert set(stadt.posten(person)) == {"sitzungsgeld"}  # der Rest des Laufs bleibt


def test_personengruppe_am_tag_des_anlasses(stadt: Stadt) -> None:
    stadt.regel("sitzungsgeld", "50.00", personengruppe="ratsmitglied")
    person = stadt.person("Zeisig", rolle="expert_citizen")
    SessionOrganizationMembership.objects.create(
        organization=stadt.rat, person=person, role="member", start_date=DONNERSTAG
    )
    vorher = stadt.sitzung(DIENSTAG, time(17), time(19))
    nachher = stadt.sitzung(DONNERSTAG, time(17), time(19))
    for sitzung in (vorher, nachher):
        SessionAttendance.objects.create(meeting=sitzung, person=person, status="present")
    stadt.lauf()
    betraege = dict(
        SessionAllowance.objects.filter(person=person, kind="sitzungsgeld").values_list(
            "attendance__meeting_id", "amount"
        )
    )
    assert betraege == {vorher.pk: Decimal("30.00"), nachher.pk: Decimal("50.00")}


def test_posten_von_hand_nach_profilgruppe(stadt: Stadt) -> None:
    stadt.regel("betreuung", "20.00")
    stadt.regel("betreuung", "20.00", personengruppe="ratsmitglied", nachweis="beleg")
    person = stadt.person("Specht")
    SessionEntschaedigungsprofil.objects.create(tenant=stadt.tenant, person=person, personengruppe="ratsmitglied")
    antwort = api(
        stadt.sachbearbeitung[0],
        stadt.tenant,
        e.POSTEN_ANLEGEN,
        {"person": str(person.pk), "kind": "betreuung", "datum": DIENSTAG.isoformat(), "betrag": "18"},
    )
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"]["nachweis"] == "fehlt"


def test_posten_aendern_haelt_nachweispflicht_und_betragsgrenze(stadt: Stadt) -> None:
    person = stadt.person("Taucher")
    zu_hoch = api(
        stadt.sachbearbeitung[0],
        stadt.tenant,
        e.POSTEN_ANLEGEN,
        {
            "person": str(person.pk),
            "kind": "auslage",
            "datum": DIENSTAG.isoformat(),
            "menge": "9999",
            "einzelsatz": "999999,99",
        },
    )
    assert zu_hoch.status_code == 422, zu_hoch.content
    antwort = api(
        stadt.sachbearbeitung[0],
        stadt.tenant,
        e.POSTEN_ANLEGEN,
        {"person": str(person.pk), "kind": "auslage", "datum": DIENSTAG.isoformat(), "betrag": "12"},
    )
    posten = antwort.json()["reference"]

    def aendern(**inhalt: Any) -> Any:
        return api(stadt.pruefung[0], stadt.tenant, e.POSTEN_AENDERN, {"allowance": posten, **inhalt})

    assert aendern(nachweis="").status_code == 422
    assert aendern(menge="9999", einzelsatz="999999,99").status_code == 422
    assert aendern(nachweis="liegt_vor").status_code == 201
    assert SessionAllowance.objects.get(pk=posten).nachweis == "liegt_vor"


def test_storniert_belegposten_lebt_mit_der_anwesenheit_wieder_auf(stadt: Stadt) -> None:
    person = stadt.person("Kiebitz")
    sitzung = stadt.sitzung(DIENSTAG, time(17), time(19))
    anwesenheit = SessionAttendance.objects.create(meeting=sitzung, person=person, status="present")
    antwort = api(
        stadt.sachbearbeitung[0],
        stadt.tenant,
        e.POSTEN_ANLEGEN,
        {
            "person": str(person.pk),
            "kind": "fahrtkosten_beleg",
            "meeting": str(sitzung.pk),
            "betrag": "7,40",
            "nachweis_liegt_vor": True,
        },
    )
    beleg = SessionAllowance.objects.get(pk=antwort.json()["reference"])
    stadt.lauf()

    anwesenheit.status = "absent"
    anwesenheit.save()
    stadt.lauf()
    beleg.refresh_from_db()
    assert beleg.status == "cancelled"

    anwesenheit.status = "present"
    anwesenheit.save()
    stats = stadt.lauf()
    beleg.refresh_from_db()
    assert stats["reactivated"] == 2  # Sitzungsgeld und Beleg
    assert (beleg.status, beleg.amount, beleg.nachweis, beleg.approved_by) == (
        "pending",
        Decimal("7.40"),
        "liegt_vor",
        None,
    )


def test_mandant_mit_regelposten_und_fraktionsposten_loeschbar(stadt: Stadt) -> None:
    stadt.regel("sitzungsgeld", "25.00", anlass="fraktion")
    buerger = stadt.person("Pirol", rolle="expert_citizen")
    sitzung = _melden(stadt, buerger)
    anerkannt = api(stadt.pruefung[0], stadt.tenant, e.FRAKTION_ANERKENNEN, {"faction_meeting": str(sitzung.pk)})
    assert anerkannt.status_code == 201, anerkannt.content
    stadt.lauf()
    assert SessionAllowance.objects.filter(person=buerger, regel__isnull=False, fraktionsteilnahme__isnull=False)

    stadt.tenant.delete()
    assert not SessionAllowance.objects.filter(person_id=buerger.pk).exists()


def test_teilnahme_mit_posten_nicht_entfernbar(stadt: Stadt) -> None:
    eins, zwei = stadt.person("Ammer"), stadt.person("Drossel")
    sitzung = _melden(stadt, eins, zwei)
    angelegt = api(
        stadt.sachbearbeitung[0],
        stadt.tenant,
        e.POSTEN_ANLEGEN,
        {"person": str(zwei.pk), "kind": "auslage", "faction_meeting": str(sitzung.pk), "betrag": "5"},
    )
    assert angelegt.status_code == 201, angelegt.content
    antwort = api(
        stadt.sachbearbeitung[0],
        stadt.tenant,
        e.FRAKTION_AENDERN,
        {"faction_meeting": str(sitzung.pk), "teilnehmende": [{"person": str(eins.pk)}]},
    )
    assert antwort.status_code == 409, antwort.content


def test_bericht_zaehlt_nur_sitzungen_und_auskunft_nennt_zeiten(stadt: Stadt) -> None:
    from apps.session.services import privacy_service, report_service

    stadt.regel("wegepauschale", "4.50")
    person = stadt.person("Fink", rolle="expert_citizen")
    SessionAttendance.objects.create(
        meeting=stadt.sitzung(DIENSTAG, time(17), time(19)), person=person, status="present"
    )
    stadt.lauf()
    zeilen, summen = report_service.allowance_stats(stadt.tenant, 2026)  # type: ignore[no-untyped-call]
    assert (zeilen[0]["count"], zeilen[0]["amount"], summen["count"]) == (1, Decimal("34.50"), 1)

    sitzung = _melden(stadt, person)
    teilnahme = sitzung.teilnahmen.get()
    teilnahme.ankunft, teilnahme.abgang = time(18, 15), time(19, 30)
    teilnahme.save()
    auskunft = privacy_service.subject_access_export(stadt.tenant, person)["fraktionssitzungen"][0]
    assert (auskunft["beginn"], auskunft["ende"], auskunft["ankunft"], auskunft["abgang"]) == (
        "18:00",
        "20:30",
        "18:15",
        "19:30",
    )


def test_profil_ist_vollstaendig_mit_dem_personenschluessel_verschluesselt(stadt: Stadt) -> None:
    from django.db import models
    from django.db.models.functions import Cast

    from apps.common.feldverschluesselung import ART_PERSON, PRAEFIX

    person = stadt.person("Gimpel")
    profil = SessionEntschaedigungsprofil(
        tenant=stadt.tenant, person=person, personengruppe="sachkundig_buerger", verdienstausfall="selbststaendig"
    )
    profil.nachweis_gueltig_bis = date(2027, 3, 31)
    profil.haushaltsfuehrung = True
    profil.verkehrsmittel = "oepnv"
    profil.save()
    for feld in ("personengruppe", "verdienstausfall", "nachweis_bis", "haushalt", "verkehrsmittel"):
        roh = (
            SessionEntschaedigungsprofil._base_manager.filter(pk=profil.pk)
            .annotate(_roh=Cast(feld, output_field=models.TextField()))
            .values_list("_roh", flat=True)
            .get()
        )
        assert str(roh).startswith(f"{PRAEFIX}{ART_PERSON}:"), feld
    geladen = SessionEntschaedigungsprofil.objects.get(pk=profil.pk)
    assert (geladen.nachweis_gueltig_bis, geladen.haushaltsfuehrung, geladen.get_verkehrsmittel_display()) == (
        date(2027, 3, 31),
        True,
        "Bus und Bahn",
    )


def test_rueckfall_gesperrt_bei_posten_neuer_art(stadt: Stadt) -> None:
    from io import StringIO

    from django.core.management import call_command
    from django.core.management.base import CommandError

    person = stadt.person("Girlitz")
    SessionAttendance.objects.create(
        meeting=stadt.sitzung(DIENSTAG, time(17), time(19)), person=person, status="present"
    )
    stadt.lauf()
    call_command("rueckfall_pruefen", stdout=StringIO())  # nur Sitzungsgeld: ältere Images lesen es richtig

    stadt.regel("wegepauschale", "4.50")
    stadt.lauf()
    ausgabe = StringIO()
    with pytest.raises(CommandError):
        call_command("rueckfall_pruefen", stdout=ausgabe)
    assert "BRAUCHT session 0086_entschaedigung_regeln_profile_fraktionssitzungen" in ausgabe.getvalue().splitlines()


def test_aelteres_image_legt_posten_ohne_mandant_und_person_an(stadt: Stadt) -> None:
    """Der Trigger aus ``session.0088`` füllt beide Spalten aus der Anwesenheit (nur PostgreSQL)."""
    from django.db import connection

    if connection.vendor != "postgresql":
        pytest.skip("Trigger nur auf PostgreSQL")
    person = stadt.person("Hänfling")
    anwesenheit = SessionAttendance.objects.create(
        meeting=stadt.sitzung(DIENSTAG, time(17), time(19)), person=person, status="present"
    )
    kennung = uuid.uuid4()
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO session_allowances (id, attendance_id, amount, currency, status, export_reference, notes, "
            "created_at, updated_at) VALUES (%s, %s, 30, 'EUR', 'pending', '', '', now(), now())",
            [kennung, anwesenheit.pk],
        )
    posten = SessionAllowance.objects.get(pk=kennung)
    assert (posten.tenant_id, posten.person_id, posten.kind, posten.steuer) == (
        stadt.tenant.pk,
        person.pk,
        "sitzungsgeld",
        "",
    )


def test_profil_nicht_lesbar_lauf_legt_nichts_an_und_befehle_warten(stadt: Stadt) -> None:
    from apps.tresor import dienst
    from apps.tresor.models import Personenschluessel

    stadt.regel("sitzungsgeld", "50.00", personengruppe="ratsmitglied")
    person = stadt.person("Kauz")
    andere = stadt.person("Eule")
    SessionEntschaedigungsprofil.objects.create(tenant=stadt.tenant, person=person, personengruppe="ratsmitglied")
    sitzung = stadt.sitzung(DIENSTAG, time(17), time(19))
    for teilnehmer in (person, andere):
        SessionAttendance.objects.create(meeting=sitzung, person=teilnehmer, status="present")
    Personenschluessel.objects.filter(pk=person.personenschluessel).delete()  # fehlt ohne Vernichtung
    dienst.cache_leeren()

    stats = stadt.lauf()
    assert stats["profile_unreadable"] == 1
    assert not SessionAllowance.objects.filter(person=person).exists()  # nicht als Sachkundige mit 30 € angelegt
    assert set(stadt.posten(andere)) == {"sitzungsgeld"}
    assert entschaedigung_service.personengruppe(SessionPerson.objects.get(pk=person.pk)) == ("", False)

    anlegen = api(
        stadt.sachbearbeitung[0],
        stadt.tenant,
        e.POSTEN_ANLEGEN,
        {"person": str(person.pk), "kind": "sitzungsgeld", "meeting": str(sitzung.pk), "betrag": "30"},
    )
    assert anlegen.status_code == 503, anlegen.content
    speichern = api(stadt.sachbearbeitung[0], stadt.tenant, e.PROFIL_SETZEN, {"person": str(person.pk)})
    assert speichern.status_code == 409, speichern.content
    assert not SessionAllowance.objects.filter(person=person).exists()


def test_posten_von_hand_nutzt_bescheinigung_aus_dem_profil(stadt: Stadt) -> None:
    stadt.regel("haushaltsfuehrung", "15.00", nachweis="erklaerung")
    person = stadt.person("Ammer")
    profil = SessionEntschaedigungsprofil(tenant=stadt.tenant, person=person)
    profil.haushaltsfuehrung = True
    profil.nachweis_gueltig_bis = date(2027, 6, 30)
    profil.save()
    antwort = api(
        stadt.sachbearbeitung[0],
        stadt.tenant,
        e.POSTEN_ANLEGEN,
        {"person": str(person.pk), "kind": "haushaltsfuehrung", "datum": DIENSTAG.isoformat(), "betrag": "15"},
    )
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"]["nachweis"] == "liegt_vor"
