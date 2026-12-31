# SPDX-License-Identifier: AGPL-3.0-or-later
"""
„Meine Entschädigung“ (Issue #152): Mandatstragende sehen nur die eigenen Posten und laden Mitteilung und Bescheinigung
herunter; dieselbe Bescheinigung gibt es für die Verwaltung in der Jahresübersicht.
"""

from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.common.tests.factories import UserFactory
from apps.session.models import (
    POSTEN_STATUS,
    SessionAllowance,
    SessionAttendance,
    SessionMeeting,
    SessionMonthlyAllowance,
    SessionMonthlyRate,
    SessionOrganization,
    SessionPerson,
    SessionTenant,
)
from apps.session.services import meine_entschaedigung as dienst
from apps.session.tests._niederschrift import client as verwaltungsclient
from apps.session.tests._niederschrift import nutzer
from hub.abfragen import abfragen

pytestmark = pytest.mark.django_db

BERLIN = ZoneInfo("Europe/Berlin")
IBAN = "DE89370400440532013000"


@pytest.fixture
def stadt() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


@pytest.fixture
def ada(stadt: SessionTenant) -> SessionPerson:
    return _person(stadt, "Ada", "Ammer")


def _person(tenant: SessionTenant, vorname: str, nachname: str, konto: User | None = None) -> SessionPerson:
    person = SessionPerson.objects.create(
        tenant=tenant,
        given_name=vorname,
        family_name=nachname,
        account=konto or cast(User, UserFactory()),  # type: ignore[no-untyped-call]
    )
    cast(Any, person).set_bank_iban_encrypted(IBAN)
    person.save()
    return person


def _sitzungsgeld(
    person: SessionPerson, tag: date, betrag: str, status: str = "pending", *, bezahlt: date | None = None, **werte: Any
) -> SessionAllowance:
    gremium, _neu = SessionOrganization.objects.get_or_create(tenant=person.tenant, name="Rat")
    sitzung = SessionMeeting.objects.create(
        tenant=person.tenant,
        name=werte.pop("sitzung", "Ratssitzung"),
        organization=gremium,
        start=datetime.combine(tag, time(17), tzinfo=BERLIN),
        is_public=werte.pop("oeffentlich", True),
    )
    anwesenheit = SessionAttendance.objects.create(meeting=sitzung, person=person, status="present")
    return SessionAllowance.objects.create(
        attendance=anwesenheit, amount=Decimal(betrag), status=status, paid_at=_mittag(bezahlt), **werte
    )


def _auslage(
    person: SessionPerson, tag: date, betrag: str, status: str, bezahlt: date | None = None, **werte: Any
) -> SessionAllowance:
    return SessionAllowance.objects.create(
        tenant=person.tenant,
        person=person,
        datum=tag,
        amount=Decimal(betrag),
        status=status,
        paid_at=_mittag(bezahlt),
        **werte,
    )


def _pauschale(person: SessionPerson, monat: date, betrag: str, status: str, bezahlt: date | None = None) -> None:
    satz, _neu = SessionMonthlyRate.objects.get_or_create(
        tenant=person.tenant, name="Aufwandsentschädigung", defaults={"amount": Decimal(betrag)}
    )
    SessionMonthlyAllowance.objects.create(
        tenant=person.tenant,
        person=person,
        rate=satz,
        period=monat,
        amount=Decimal(betrag),
        status=status,
        paid_at=_mittag(bezahlt),
    )


def _mittag(tag: date | None) -> datetime | None:
    return datetime.combine(tag, time(12), tzinfo=BERLIN) if tag is not None else None


def _angemeldet(person: SessionPerson) -> Client:
    browser = Client()
    browser.force_login(cast(User, person.account))
    return browser


def _url(name: str, person: SessionPerson) -> str:
    return reverse(f"session:{name}", kwargs={"mandant": person.tenant.slug})


@pytest.fixture
def pdf(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """HTML der erzeugten PDFs."""
    html: list[str] = []

    def erzeugen(quelltext: str, *_: Any, **__: Any) -> bytes:
        html.append(quelltext)
        return b"%PDF-1.4"

    monkeypatch.setattr("apps.common.pdf.html_to_pdf", erzeugen)
    return html


def test_jeder_stand_hat_einen_text() -> None:
    assert set(dienst.STAENDE) == {stand for stand, _text in POSTEN_STATUS} - {"cancelled"}
    assert {stand for stand, _text in SessionMonthlyAllowance.STATUS_CHOICES} - {"cancelled"} == set(dienst.STAENDE)


def test_summen_und_posten_eines_jahres(ada: SessionPerson) -> None:
    _sitzungsgeld(ada, date(2025, 11, 4), "30.00", "paid", bezahlt=date(2026, 1, 9))
    _sitzungsgeld(ada, date(2026, 3, 3), "30.00", "paid", bezahlt=date(2026, 4, 2))
    _sitzungsgeld(ada, date(2026, 5, 5), "35.00", "transferred")
    _sitzungsgeld(ada, date(2026, 5, 19), "35.00", "returned")
    _sitzungsgeld(ada, date(2026, 6, 2), "35.00", "cancelled")
    _auslage(
        ada, date(2026, 5, 6), "80.00", "approved", kind="arbeitgeber_erstattung", zahlungsempfaenger="arbeitgeber"
    )
    _pauschale(ada, date(2026, 5, 1), "250.00", "pending")

    ergebnis = dienst.uebersicht(ada, 2026)

    assert [(m.erster, [p.betrag for p in m.posten]) for m in ergebnis.monate] == [
        (date(2026, 5, 1), [Decimal("35.00"), Decimal("80.00"), Decimal("35.00"), Decimal("250.00")]),
        (date(2026, 3, 1), [Decimal("30.00")]),
    ]
    assert (ergebnis.ausgezahlt, ergebnis.unterwegs, ergebnis.in_pruefung, ergebnis.zurueck, ergebnis.arbeitgeber) == (
        Decimal("30.00"),
        Decimal("35.00"),
        Decimal("250.00"),
        Decimal("35.00"),
        Decimal("80.00"),
    )
    assert dienst.jahre(ada)[-2:] == [2026, 2025]


def test_bescheinigung_zaehlt_nach_dem_tag_der_auszahlung(ada: SessionPerson) -> None:
    _sitzungsgeld(ada, date(2024, 12, 10), "30.00", "paid", bezahlt=date(2025, 1, 9))
    _sitzungsgeld(ada, date(2025, 11, 4), "40.00", "paid", bezahlt=date(2025, 12, 1))
    _sitzungsgeld(ada, date(2025, 12, 9), "50.00", "paid", bezahlt=date(2026, 1, 9))
    _auslage(
        ada,
        date(2025, 6, 1),
        "80.00",
        "paid",
        date(2025, 7, 1),
        kind="arbeitgeber_erstattung",
        zahlungsempfaenger="arbeitgeber",
    )
    _auslage(ada, date(2025, 6, 2), "25.00", "paid", date(2025, 7, 1), kind="auslage", steuer="steuerfrei")
    _pauschale(ada, date(2025, 6, 1), "250.00", "paid", date(2025, 6, 2))

    angaben = dienst.bescheinigung(ada, 2025)

    assert angaben.arten == [
        ("Auslage", 1, Decimal("25.00")),
        ("Monatspauschale", 1, Decimal("250.00")),
        ("Sitzungsgeld", 2, Decimal("70.00")),
    ]
    assert angaben.steuern == [("Aufwandsentschädigung", Decimal("320.00")), ("Steuerfreier Ersatz", Decimal("25.00"))]
    assert angaben.summe == Decimal("345.00")
    assert (angaben.arbeitgeber, angaben.vorlaeufig) == (Decimal("80.00"), False)


def test_seite_zeigt_nur_die_eigenen_posten(stadt: SessionTenant, ada: SessionPerson) -> None:
    bob = _person(stadt, "Bob", "Binder")
    _sitzungsgeld(ada, date(2026, 3, 3), "30.00", "paid", bezahlt=date(2026, 4, 2), sitzung="Haushaltsklausur")
    _sitzungsgeld(ada, date(2026, 3, 4), "31.00", "returned", sitzung="Vergabe Schulbau", oeffentlich=False)
    _sitzungsgeld(bob, date(2026, 3, 3), "77.00", "paid", bezahlt=date(2026, 4, 2), sitzung="Sitzung von Bob")

    antwort = _angemeldet(ada).get(_url("mandate_compensation", ada), {"jahr": "2026"})

    seite = antwort.content.decode()
    assert antwort.status_code == 200
    # Auch die eigene nichtöffentliche Sitzung steht mit Namen, die Bankverbindung nur mit den letzten vier Zeichen
    assert "Haushaltsklausur" in seite and "Vergabe Schulbau" in seite
    assert "Sitzung von Bob" not in seite and "77,00" not in seite
    assert "3000" in seite and IBAN not in seite
    assert 'data-testid="ruecklaeufer"' in seite
    assert "no-store" in antwort["Cache-Control"]


def test_ohne_verknuepfung_kein_zugang(stadt: SessionTenant, ada: SessionPerson) -> None:
    fremd = _person(SessionTenant.objects.create(name="Kreis Nord", slug="kreis-nord"), "Eva", "Erle")
    seiten = [_url(name, ada) for name in ("mandate_compensation", "mandate_statement", "mandate_certificate")]
    verwaltung = verwaltungsclient(nutzer(stadt, "kasse", "manage_allowances"))
    for seite in seiten:
        assert _angemeldet(fremd).get(seite).status_code == 404
        # Eine Rolle im Sitzungsdienst öffnet hier nichts
        assert verwaltung.get(seite).status_code == 404
        assert Client().get(seite).status_code == 302
        assert _angemeldet(ada).post(seite).status_code == 405
    browser = _angemeldet(ada)
    stadt.is_active = False
    stadt.save(update_fields=["is_active"])
    assert browser.get(seiten[0]).status_code == 404


def test_auch_nach_dem_mandatsende(ada: SessionPerson) -> None:
    ada.is_active = False
    ada.save(update_fields=["is_active"])
    assert _angemeldet(ada).get(_url("mandate_compensation", ada)).status_code == 200


def test_einstieg_je_zahl_der_mandate(ada: SessionPerson) -> None:
    start = reverse("session:mandate_start")
    assert Client().get(start).status_code == 302
    antwort = _angemeldet(ada).get(start)
    assert antwort["Location"] == _url("mandate_compensation", ada)

    kreis = _person(SessionTenant.objects.create(name="Kreis Nord", slug="kreis-nord"), "Ada", "Ammer", ada.account)
    seite = _angemeldet(ada).get(start).content.decode()
    assert _url("mandate_compensation", ada) in seite and _url("mandate_compensation", kreis) in seite

    ohne = Client()
    ohne.force_login(cast(User, UserFactory()))  # type: ignore[no-untyped-call]
    assert "Noch kein Mandat verknüpft" in ohne.get(start).content.decode()


@pytest.mark.parametrize("jahr", ["abc", "1", "99999", ""])
def test_unbrauchbares_jahr(ada: SessionPerson, jahr: str) -> None:
    antwort = _angemeldet(ada).get(_url("mandate_compensation", ada), {"jahr": jahr})
    assert antwort.status_code == 200
    assert antwort.context["jahr"] == dienst.jahre(ada)[0]


def test_mitteilung_fuer_monat_und_jahr(ada: SessionPerson, pdf: list[str]) -> None:
    _sitzungsgeld(ada, date(2026, 3, 3), "30.00", "paid", bezahlt=date(2026, 4, 2), sitzung="Haushaltsklausur")
    _sitzungsgeld(ada, date(2026, 5, 5), "35.00", sitzung="Maisitzung")
    _pauschale(ada, date(2026, 3, 1), "250.00", "paid", date(2026, 3, 2))
    browser = _angemeldet(ada)
    adresse = _url("mandate_statement", ada)

    monat = browser.get(adresse, {"monat": "2026-03"})
    assert monat["Content-Disposition"] == 'attachment; filename="abrechnungsmitteilung-2026-03.pdf"'
    assert "Haushaltsklausur" in pdf[0] and "Aufwandsentschädigung" in pdf[0] and "Maisitzung" not in pdf[0]
    assert "280,00 EUR" in pdf[0] and IBAN not in pdf[0]

    assert browser.get(adresse, {"jahr": "2026"}).status_code == 200
    assert "Maisitzung" in pdf[1] and "315,00 EUR" in pdf[1]

    for angabe in ({"monat": "2026-04"}, {"monat": "2026-13"}, {"monat": "../x"}, {"jahr": "2020"}):
        antwort = browser.get(adresse, angabe)
        assert antwort.status_code == 302 and antwort["Location"].startswith(_url("mandate_compensation", ada))
    assert len(pdf) == 2


def test_bescheinigung_fuer_person_und_verwaltung(stadt: SessionTenant, ada: SessionPerson, pdf: list[str]) -> None:
    _sitzungsgeld(ada, date(2025, 3, 3), "30.00", "paid", bezahlt=date(2025, 4, 2))
    selbst = _angemeldet(ada).get(_url("mandate_certificate", ada), {"jahr": "2025"})
    verwaltung = verwaltungsclient(nutzer(stadt, "kasse", "manage_allowances"))
    adresse = reverse("session:allowance_certificate", kwargs={"tenant_slug": stadt.slug, "person_id": ada.pk})
    antwort = verwaltung.get(adresse, {"year": "2025"})

    assert selbst["Content-Type"] == antwort["Content-Type"] == "application/pdf"
    assert "Bescheinigung über Entschädigungen 2025" in pdf[0] and "30,00 EUR" in pdf[0]
    assert "Zwischenstand" not in pdf[0]
    # Dasselbe Dokument, bis auf den Zeitpunkt in der Fußzeile
    assert pdf[0].split("erstellt am")[0] == pdf[1].split("erstellt am")[0]

    assert (
        adresse
        in verwaltung.get(
            reverse("session:allowance_year", kwargs={"tenant_slug": stadt.slug}), {"year": "2025"}
        ).content.decode()
    )
    assert verwaltung.get(adresse, {"year": "2024"}).status_code == 302
    assert verwaltung.get(adresse).status_code == 400
    ohne_recht = verwaltungsclient(nutzer(stadt, "schrift", "view_meetings"))
    assert ohne_recht.get(adresse, {"year": "2025"}).status_code == 403
    fremd = _person(SessionTenant.objects.create(name="Kreis Nord", slug="kreis-nord"), "Eva", "Erle")
    fremde_adresse = reverse("session:allowance_certificate", kwargs={"tenant_slug": stadt.slug, "person_id": fremd.pk})
    assert verwaltung.get(fremde_adresse, {"year": "2025"}).status_code == 404


def test_abfrage_und_einstieg_aus_work(ada: SessionPerson) -> None:
    konto = cast(User, ada.account)
    ziel = _url("mandate_compensation", ada)
    assert abfragen("session.mandate.own", akteur=f"user:{konto.pk}") == {
        "start_url": reverse("session:mandate_start"),
        "mandates": [{"name": "Stadt Musterstadt", "compensation_url": ziel}],
    }
    ohne = cast(User, UserFactory())  # type: ignore[no-untyped-call]
    for akteur in (None, "system:worker", f"user:{ohne.pk}"):
        assert abfragen("session.mandate.own", akteur=akteur) == {"start_url": "", "mandates": []}
    # Mandatskonto ohne Fraktion in Work und ohne Zugang zum Sitzungsdienst: nach der Anmeldung zum eigenen Mandat
    browser = _angemeldet(ada)
    assert browser.get(reverse("work:root"))["Location"] == reverse("session:mandate_start")
    assert browser.get(reverse("accounts:login"))["Location"] == reverse("session:mandate_start")
    ada.tenant.is_active = False
    ada.tenant.save(update_fields=["is_active"])
    assert browser.get(reverse("accounts:login"))["Location"] == "/"


def test_profil_in_work_nennt_die_mandate(ada: SessionPerson, org: Any, make_member: Any) -> None:
    mitglied = make_member(org, ["dashboard.view"])
    profil = reverse("work:profile", kwargs={"org_slug": org.slug})
    browser = Client()
    browser.force_login(mitglied.user)
    assert "Meine Entschädigung" not in browser.get(profil).content.decode()

    SessionPerson.objects.filter(pk=ada.pk).update(account=mitglied.user)
    seite = browser.get(profil).content.decode()
    assert _url("mandate_compensation", ada) in seite and "Stadt Musterstadt" in seite
