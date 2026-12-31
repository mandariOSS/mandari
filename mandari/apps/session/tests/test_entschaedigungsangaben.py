# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Angaben zur Entschädigung (Issue #152): Mandatstragende reichen Kilometer, Stunden und Belege ein; die Verwaltung
übernimmt sie nach den Regeln als Posten oder lehnt sie mit Begründung ab.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.common.tests.factories import UserFactory
from apps.session.models import (
    SessionAllowance,
    SessionAttendance,
    SessionEntschaedigungsangabe,
    SessionEntschaedigungsprofil,
    SessionEntschaedigungsregel,
    SessionFraktionssitzung,
    SessionFraktionssitzungTeilnahme,
    SessionMeeting,
    SessionOrganization,
    SessionPerson,
    SessionTenant,
)
from apps.session.services import entschaedigungsangaben as dienst
from apps.session.services import privacy_service
from apps.session.tests._niederschrift import client as verwaltungsclient
from apps.session.tests._niederschrift import nutzer

pytestmark = pytest.mark.django_db

BERLIN = ZoneInfo("Europe/Berlin")
PDF = b"%PDF-1.4\n1 0 obj <<>> endobj\ntrailer <<>>\n%%EOF\n"


@pytest.fixture
def stadt() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


@pytest.fixture
def ada(stadt: SessionTenant) -> SessionPerson:
    return _person(stadt, "Ada", "Ammer")


@pytest.fixture
def verwaltung(stadt: SessionTenant) -> Client:
    return verwaltungsclient(nutzer(stadt, "kasse", "manage_allowances", "view_dashboard"))


def _person(tenant: SessionTenant, vorname: str, nachname: str) -> SessionPerson:
    return SessionPerson.objects.create(
        tenant=tenant,
        given_name=vorname,
        family_name=nachname,
        account=cast(User, UserFactory()),  # type: ignore[no-untyped-call]
    )


def _regel(tenant: SessionTenant, art: str, betrag: str, **werte: Any) -> SessionEntschaedigungsregel:
    return SessionEntschaedigungsregel.objects.create(
        tenant=tenant,
        art=art,
        betrag=Decimal(betrag),
        gueltig_ab=werte.pop("gueltig_ab", timezone.localdate() - timedelta(days=900)),
        **werte,
    )


def _anwesend(person: SessionPerson, tage: int = 10, *, status: str = "present", stunden: int = 2) -> SessionAttendance:
    """Anwesenheit in einer Ratssitzung vor ``tage`` Tagen, 17 Uhr."""
    gremium, _neu = SessionOrganization.objects.get_or_create(tenant=person.tenant, name="Rat")
    beginn = datetime.combine(timezone.localdate() - timedelta(days=tage), time(17), tzinfo=BERLIN)
    sitzung = SessionMeeting.objects.create(
        tenant=person.tenant,
        name="Ratssitzung",
        organization=gremium,
        start=beginn,
        end=beginn + timedelta(hours=stunden),
    )
    return SessionAttendance.objects.create(meeting=sitzung, person=person, status=status)


def _fraktionssitzung(person: SessionPerson, status: str) -> SessionFraktionssitzungTeilnahme:
    fraktion = SessionOrganization.objects.create(tenant=person.tenant, name="Fraktion A", organization_type="faction")
    sitzung = SessionFraktionssitzung.objects.create(
        tenant=person.tenant,
        fraktion=fraktion,
        datum=timezone.localdate() - timedelta(days=5),
        beginn=time(18),
        ende=time(20),
        status=status,
    )
    return SessionFraktionssitzungTeilnahme.objects.create(sitzung=sitzung, person=person)


def _browser(person: SessionPerson) -> Client:
    browser = Client()
    browser.force_login(cast(User, person.account))
    return browser


def _einreichen(person: SessionPerson, **daten: Any) -> Any:
    ziel = reverse("session:mandate_claim", kwargs={"mandant": person.tenant.slug})
    return _browser(person).post(ziel, daten)


def _beleg(name: str = "fahrkarte.pdf", inhalt: bytes = PDF) -> SimpleUploadedFile:
    return SimpleUploadedFile(name, inhalt, content_type="application/pdf")


def _angabe(person: SessionPerson, **werte: Any) -> SessionEntschaedigungsangabe:
    return SessionEntschaedigungsangabe.objects.create(
        tenant=person.tenant, person=person, **{"datum": timezone.localdate(), **werte}
    )


def _beleg_angabe(
    person: SessionPerson, anwesenheit: SessionAttendance, betrag: str, beschreibung: str
) -> SessionEntschaedigungsangabe:
    return _angabe(person, art="auslage", attendance=anwesenheit, betrag=Decimal(betrag), beschreibung=beschreibung)


def _aktion(browser: Client, name: str, angabe: SessionEntschaedigungsangabe, **daten: str) -> list[str]:
    """Aktion der Verwaltung; die Meldungen der Folgeseite."""
    ziel = reverse(f"session:{name}", kwargs={"tenant_slug": angabe.tenant.slug, "claim_id": angabe.pk})
    antwort = browser.post(ziel, daten, follow=True)
    assert antwort.status_code == 200
    angabe.refresh_from_db()
    return [str(m) for m in antwort.context["messages"]]


# --- Einreichen -----------------------------------------------------------------------------------------------------


def test_kilometer_zu_einer_sitzung(ada: SessionPerson) -> None:
    _regel(ada.tenant, "fahrtkosten_km", "0.38")
    anwesenheit = _anwesend(ada)
    antwort = _einreichen(ada, art="fahrtkosten_km", anlass=f"sitzung:{anwesenheit.meeting_id}", menge="24,5")
    assert antwort.status_code == 302
    angabe = SessionEntschaedigungsangabe.objects.get()
    assert (angabe.person, angabe.attendance, angabe.menge, angabe.betrag) == (ada, anwesenheit, Decimal("24.50"), None)
    assert angabe.datum == timezone.localdate() - timedelta(days=10)
    assert not SessionAllowance.objects.exists()


def test_beleg_liegt_verschluesselt_und_ist_nur_fuer_person_und_verwaltung_lesbar(
    ada: SessionPerson, verwaltung: Client
) -> None:
    _regel(ada.tenant, "auslage", "0")
    heute = timezone.localdate().isoformat()
    antwort = _einreichen(
        ada, art="auslage", anlass="tag", datum=heute, betrag="18,90", beschreibung="Kopien", upload=_beleg()
    )
    assert antwort.status_code == 302
    angabe = SessionEntschaedigungsangabe.objects.get()
    assert (angabe.betrag, angabe.beschreibung, angabe.beleg_name) == (Decimal("18.90"), "Kopien", "fahrkarte.pdf")
    with angabe.beleg.storage.open(str(angabe.beleg.name)) as roh:
        assert not roh.read().startswith(b"%PDF")

    eigen = reverse("session:mandate_claim_receipt", kwargs={"mandant": ada.tenant.slug, "claim_id": angabe.pk})
    amt = reverse("session:allowance_claim_receipt", kwargs={"tenant_slug": ada.tenant.slug, "claim_id": angabe.pk})
    for browser, ziel in ((_browser(ada), eigen), (verwaltung, amt)):
        datei: Any = browser.get(ziel)
        assert b"".join(datei.streaming_content) == PDF
        assert datei["Content-Type"] == "application/pdf"
        assert "no-store" in datei["Cache-Control"]
    andere = _person(ada.tenant, "Bo", "Berg")
    assert _browser(andere).get(eigen).status_code == 404
    ohne_recht = verwaltungsclient(nutzer(ada.tenant, "ohne", "view_dashboard"))
    assert ohne_recht.get(amt).status_code == 403


@pytest.mark.parametrize(
    ("daten", "feld", "text"),
    [
        ({"art": "auslage", "betrag": "5", "beschreibung": "Kopien"}, "upload", "Beleg"),
        ({"art": "auslage", "betrag": "5"}, "beschreibung", "beschreiben"),
        ({"art": "auslage", "beschreibung": "Kopien"}, "betrag", "Betrag"),
        ({"art": "fahrtkosten_km", "beschreibung": "Fahrt"}, "menge", "Kilometer"),
        ({"art": "fahrtkosten_km", "beschreibung": "Fahrt", "menge": "4", "datum": "2020-01-01"}, "datum", "Jahr"),
    ],
)
def test_fehler_stehen_am_feld(ada: SessionPerson, daten: dict[str, str], feld: str, text: str) -> None:
    _regel(ada.tenant, "fahrtkosten_km", "0.38")
    _regel(ada.tenant, "auslage", "0")
    antwort = _einreichen(ada, **{"anlass": "tag", "datum": timezone.localdate().isoformat(), **daten})
    assert antwort.status_code == 200
    assert text in " ".join(antwort.context["felder"][feld].errors)
    assert not antwort.context["fehler"]
    assert not SessionEntschaedigungsangabe.objects.exists()


def test_falscher_dateityp_wird_abgelehnt(ada: SessionPerson) -> None:
    _regel(ada.tenant, "auslage", "0")
    antwort = _einreichen(
        ada,
        art="auslage",
        anlass="tag",
        datum=timezone.localdate().isoformat(),
        betrag="5",
        beschreibung="Kopien",
        upload=_beleg("beleg.html", b"<script>"),
    )
    assert antwort.status_code == 200
    assert antwort.context["felder"]["upload"].errors
    assert not SessionEntschaedigungsangabe.objects.exists()


def test_nur_eigene_anrechenbare_anlaesse(ada: SessionPerson) -> None:
    _regel(ada.tenant, "fahrtkosten_km", "0.38")
    andere = _person(ada.tenant, "Bo", "Berg")
    abwesend = _anwesend(ada, status="absent")
    alt = _anwesend(ada, tage=dienst.FRIST + 5)
    fremd = _anwesend(andere)
    for anwesenheit in (abwesend, alt, fremd):
        antwort = _einreichen(ada, art="fahrtkosten_km", anlass=f"sitzung:{anwesenheit.meeting_id}", menge="10")
        assert antwort.status_code == 200
        assert antwort.context["sitzungen"] == []
    assert not SessionEntschaedigungsangabe.objects.exists()


def test_ohne_regel_gibt_es_den_weg_nicht(ada: SessionPerson) -> None:
    _regel(ada.tenant, "sitzungsgeld", "20")
    _regel(
        ada.tenant,
        "auslage",
        "0",
        gueltig_ab=timezone.localdate() - timedelta(days=900),
        gueltig_bis=timezone.localdate() - timedelta(days=dienst.FRIST + 1),
    )
    browser = _browser(ada)
    seite = reverse("session:mandate_claim", kwargs={"mandant": ada.tenant.slug})
    assert browser.get(seite).status_code == 404
    uebersicht = browser.get(reverse("session:mandate_compensation", kwargs={"mandant": ada.tenant.slug}))
    assert "Angaben einreichen" not in uebersicht.content.decode()


def test_verdienstausfall_genuegt_eine_regel_seiner_postenarten(stadt: SessionTenant) -> None:
    _regel(stadt, "verdienstausfall_nachweis", "40")
    assert [(a.wert, a.einheit) for a in dienst.arten(stadt)] == [("verdienstausfall", "stunden")]


def test_regel_muss_am_tag_des_anlasses_gelten(ada: SessionPerson) -> None:
    _regel(ada.tenant, "fahrtkosten_km", "0.38", gueltig_ab=timezone.localdate() - timedelta(days=5))
    vorher, danach = _anwesend(ada, tage=10), _anwesend(ada, tage=3)
    antwort = _einreichen(ada, art="fahrtkosten_km", anlass=f"sitzung:{vorher.meeting_id}", menge="10")
    assert "an diesem Tag keine Regel" in " ".join(antwort.context["felder"]["art"].errors)
    assert _einreichen(ada, art="fahrtkosten_km", anlass=f"sitzung:{danach.meeting_id}", menge="10").status_code == 302


def test_weiterer_beleg_zu_abgerechnetem_posten_nennt_den_weg(ada: SessionPerson) -> None:
    _regel(ada.tenant, "auslage", "0")
    anwesenheit = _anwesend(ada)
    SessionAllowance.objects.create(attendance=anwesenheit, kind="auslage", amount=Decimal("5"), status="approved")
    daten = {"art": "auslage", "betrag": "7", "beschreibung": "Kopien"}
    antwort = _einreichen(ada, anlass=f"sitzung:{anwesenheit.meeting_id}", upload=_beleg(), **daten)
    assert "Anderer Tag" in " ".join(antwort.context["felder"]["anlass"].errors)
    tag = (timezone.localdate() - timedelta(days=10)).isoformat()
    assert _einreichen(ada, anlass="tag", datum=tag, upload=_beleg(), **daten).status_code == 302


def test_zweite_offene_angabe_zum_selben_anlass(ada: SessionPerson) -> None:
    _regel(ada.tenant, "fahrtkosten_km", "0.38")
    anlass = f"sitzung:{_anwesend(ada).meeting_id}"
    assert _einreichen(ada, art="fahrtkosten_km", anlass=anlass, menge="10").status_code == 302
    antwort = _einreichen(ada, art="fahrtkosten_km", anlass=anlass, menge="12")
    assert "schon eine offene Angabe" in antwort.context["fehler"]
    assert SessionEntschaedigungsangabe.objects.count() == 1


def test_zurueckziehen_loescht_angabe_und_beleg(ada: SessionPerson, django_capture_on_commit_callbacks: Any) -> None:
    _regel(ada.tenant, "auslage", "0")
    heute = timezone.localdate().isoformat()
    _einreichen(ada, art="auslage", anlass="tag", datum=heute, betrag="5", beschreibung="Kopien", upload=_beleg())
    angabe = SessionEntschaedigungsangabe.objects.get()
    name, speicher = str(angabe.beleg.name), angabe.beleg.storage
    ziel = reverse("session:mandate_claim_withdraw", kwargs={"mandant": ada.tenant.slug, "claim_id": angabe.pk})
    assert _browser(_person(ada.tenant, "Bo", "Berg")).post(ziel).status_code == 404
    with django_capture_on_commit_callbacks(execute=True):
        assert _browser(ada).post(ziel).status_code == 302
    assert not SessionEntschaedigungsangabe.objects.exists()
    assert not speicher.exists(name)


def test_entschiedenes_laesst_sich_nicht_zurueckziehen(ada: SessionPerson) -> None:
    angabe = _angabe(ada, art="auslage", betrag=Decimal("5"), status="abgelehnt", entschieden_am=timezone.now())
    ziel = reverse("session:mandate_claim_withdraw", kwargs={"mandant": ada.tenant.slug, "claim_id": angabe.pk})
    _browser(ada).post(ziel)
    assert SessionEntschaedigungsangabe.objects.filter(pk=angabe.pk).exists()


# --- Verwaltung -----------------------------------------------------------------------------------------------------


def test_uebernehmen_legt_einen_ausstehenden_posten_an(ada: SessionPerson, verwaltung: Client) -> None:
    regel = _regel(ada.tenant, "fahrtkosten_km", "0.38")
    anwesenheit = _anwesend(ada)
    angabe = _angabe(ada, art="fahrtkosten_km", attendance=anwesenheit, menge=Decimal("24"))
    seite = verwaltung.get(
        reverse("session:allowance_claims", kwargs={"tenant_slug": ada.tenant.slug})
    ).content.decode()
    assert "9,12" in seite
    assert "Rat: Ratssitzung" in seite
    assert "enc:v1" not in seite

    meldungen = _aktion(verwaltung, "allowance_claim_accept", angabe)
    assert "9,12" in meldungen[0]
    posten = SessionAllowance.objects.get()
    assert (posten.attendance, posten.kind, posten.regel, posten.status) == (
        anwesenheit,
        "fahrtkosten_km",
        regel,
        "pending",
    )
    assert (posten.menge, posten.einzelsatz, posten.amount) == (Decimal("24.00"), Decimal("0.38"), Decimal("9.12"))
    assert posten.created_by is not None
    assert (angabe.status, angabe.posten) == ("uebernommen", posten)

    # Ein zweites Mal entsteht nichts
    assert "schon entschieden" in _aktion(verwaltung, "allowance_claim_accept", angabe)[0]
    assert SessionAllowance.objects.count() == 1


def test_uebernehmen_mit_anderer_menge_und_hinweis(ada: SessionPerson, verwaltung: Client) -> None:
    _regel(ada.tenant, "fahrtkosten_km", "0.50")
    angabe = _angabe(ada, art="fahrtkosten_km", attendance=_anwesend(ada), menge=Decimal("24"))
    _aktion(verwaltung, "allowance_claim_accept", angabe, menge="18", anmerkung="Kürzeste Strecke")
    assert SessionAllowance.objects.get().amount == Decimal("9.00")
    assert angabe.begruendung == "Kürzeste Strecke"
    # Die Person liest den Hinweis; ohne Hinweis steht nur der Posten in der Übersicht
    seite = reverse("session:mandate_compensation", kwargs={"mandant": ada.tenant.slug})
    assert "Hinweis: Kürzeste Strecke" in _browser(ada).get(seite).content.decode()
    SessionEntschaedigungsangabe.objects.update(begruendung="")
    assert dienst.eigene(ada) == []


def test_beleg_wird_nachweis_und_regel_deckelt(ada: SessionPerson, verwaltung: Client) -> None:
    _regel(ada.tenant, "auslage", "0", hoechstbetrag=Decimal("15"), nachweis="beleg")
    heute = timezone.localdate().isoformat()
    _einreichen(ada, art="auslage", anlass="tag", datum=heute, betrag="18,90", beschreibung="Kopien", upload=_beleg())
    _aktion(verwaltung, "allowance_claim_accept", SessionEntschaedigungsangabe.objects.get())
    posten = SessionAllowance.objects.get()
    assert (posten.amount, posten.nachweis, posten.beschreibung) == (Decimal("15.00"), "liegt_vor", "Kopien")
    assert posten.datum == timezone.localdate()


def test_vorhandener_offener_posten_wird_geaendert(ada: SessionPerson, verwaltung: Client) -> None:
    _regel(ada.tenant, "fahrtkosten_km", "0.50")
    anwesenheit = _anwesend(ada)
    posten = SessionAllowance.objects.create(
        attendance=anwesenheit, kind="fahrtkosten_km", amount=Decimal("5"), menge=Decimal("10")
    )
    angabe = _angabe(ada, art="fahrtkosten_km", attendance=anwesenheit, menge=Decimal("24"))
    _aktion(verwaltung, "allowance_claim_accept", angabe)
    posten.refresh_from_db()
    assert (posten.amount, posten.menge) == (Decimal("12.00"), Decimal("24.00"))
    assert SessionAllowance.objects.count() == 1


def test_zweiter_beleg_kommt_zum_ersten_dazu(ada: SessionPerson, verwaltung: Client) -> None:
    _regel(ada.tenant, "auslage", "0", hoechstbetrag=Decimal("25"))
    anwesenheit = _anwesend(ada)
    _aktion(verwaltung, "allowance_claim_accept", _beleg_angabe(ada, anwesenheit, "10", "Kopien"))
    zweite = _beleg_angabe(ada, anwesenheit, "12.50", "Porto")
    pruefung = dienst.pruefen(ada.tenant, [zweite])[0]
    assert (pruefung.dazu, pruefung.betrag) == (True, Decimal("22.50"))
    seite = verwaltung.get(reverse("session:allowance_claims", kwargs={"tenant_slug": ada.tenant.slug}))
    assert "aus einem früheren Beleg" in seite.content.decode()
    _aktion(verwaltung, "allowance_claim_accept", zweite)
    posten = SessionAllowance.objects.get()
    assert (posten.amount, posten.beschreibung) == (Decimal("22.50"), "Kopien; Porto")
    # Zusammen gilt der Höchstbetrag der Regel
    _aktion(verwaltung, "allowance_claim_accept", _beleg_angabe(ada, anwesenheit, "9", "Papier"))
    posten.refresh_from_db()
    assert (posten.amount, posten.beschreibung) == (Decimal("25.00"), "Kopien; Porto; Papier")


def test_vorschlag_rechnet_mit_der_regel_am_posten(ada: SessionPerson, verwaltung: Client) -> None:
    allgemein = _regel(ada.tenant, "auslage", "0", hoechstbetrag=Decimal("10"))
    anwesenheit = _anwesend(ada)
    posten = SessionAllowance.objects.create(
        attendance=anwesenheit, kind="auslage", amount=Decimal("3"), regel=allgemein
    )
    _regel(ada.tenant, "auslage", "0", hoechstbetrag=Decimal("20"), organization=anwesenheit.meeting.organization)
    angabe = _beleg_angabe(ada, anwesenheit, "18", "Kopien")
    assert dienst.pruefen(ada.tenant, [angabe])[0].betrag == Decimal("10.00")
    _aktion(verwaltung, "allowance_claim_accept", angabe)
    posten.refresh_from_db()
    assert (posten.amount, posten.regel) == (Decimal("10.00"), allgemein)


def test_wer_uebernimmt_setzt_auch_bei_gleichen_zahlen_fest(ada: SessionPerson, verwaltung: Client) -> None:
    _regel(ada.tenant, "fahrtkosten_km", "0.50")
    anwesenheit = _anwesend(ada)
    andere = nutzer(ada.tenant, "andere", "manage_allowances")
    zahlen = {"amount": Decimal("5.00"), "menge": Decimal("10.00"), "einzelsatz": Decimal("0.50")}
    posten = SessionAllowance.objects.create(attendance=anwesenheit, kind="fahrtkosten_km", created_by=andere, **zahlen)
    angabe = _angabe(ada, art="fahrtkosten_km", attendance=anwesenheit, menge=Decimal("10"))
    _aktion(verwaltung, "allowance_claim_accept", angabe)
    posten.refresh_from_db()
    assert {feld: getattr(posten, feld) for feld in zahlen} == zahlen
    assert posten.created_by == angabe.entschieden_von != andere


def test_genehmigter_posten_bleibt_unberuehrt(ada: SessionPerson, verwaltung: Client) -> None:
    _regel(ada.tenant, "fahrtkosten_km", "0.50")
    anwesenheit = _anwesend(ada)
    posten = SessionAllowance.objects.create(
        attendance=anwesenheit, kind="fahrtkosten_km", amount=Decimal("5"), status="approved"
    )
    angabe = _angabe(ada, art="fahrtkosten_km", attendance=anwesenheit, menge=Decimal("24"))
    assert "nicht mehr offen" in " ".join(dienst.pruefen(ada.tenant, [angabe])[0].hinweise)
    assert "nicht mehr offen" in _aktion(verwaltung, "allowance_claim_accept", angabe)[0]
    posten.refresh_from_db()
    assert posten.amount == Decimal("5.00")
    assert angabe.offen


def test_ablehnen_braucht_eine_begruendung_die_die_person_liest(ada: SessionPerson, verwaltung: Client) -> None:
    angabe = _angabe(ada, art="auslage", betrag=Decimal("5"), beschreibung="Kopien")
    _aktion(verwaltung, "allowance_claim_reject", angabe)
    assert angabe.offen
    _aktion(verwaltung, "allowance_claim_reject", angabe, anmerkung="Der Beleg ist nicht lesbar.")
    assert (angabe.status, angabe.begruendung) == ("abgelehnt", "Der Beleg ist nicht lesbar.")
    seite = _browser(ada).get(reverse("session:mandate_compensation", kwargs={"mandant": ada.tenant.slug}))
    assert "Der Beleg ist nicht lesbar." in seite.content.decode()


def test_fraktionssitzung_muss_anerkannt_sein(ada: SessionPerson, verwaltung: Client) -> None:
    _regel(ada.tenant, "fahrtkosten_km", "0.50")
    teilnahme = _fraktionssitzung(ada, "gemeldet")
    anlass = f"fraktion:{teilnahme.sitzung_id}"
    assert _einreichen(ada, art="fahrtkosten_km", anlass=anlass, menge="10").status_code == 302
    angabe = SessionEntschaedigungsangabe.objects.get()
    assert "zuerst die Fraktionssitzung" in _aktion(verwaltung, "allowance_claim_accept", angabe)[0]
    SessionFraktionssitzung.objects.update(status="anerkannt")
    _aktion(verwaltung, "allowance_claim_accept", angabe)
    assert SessionAllowance.objects.get().fraktionsteilnahme == teilnahme


def test_ohne_recht_keine_entscheidung(ada: SessionPerson) -> None:
    angabe = _angabe(ada, art="auslage", betrag=Decimal("5"), beschreibung="Kopien")
    fremd = verwaltungsclient(nutzer(ada.tenant, "fremd", "view_dashboard"))
    for name in ("allowance_claim_accept", "allowance_claim_reject"):
        ziel = reverse(f"session:{name}", kwargs={"tenant_slug": ada.tenant.slug, "claim_id": angabe.pk})
        assert fremd.post(ziel, {"anmerkung": "x"}).status_code == 403
    angabe.refresh_from_db()
    assert angabe.offen


def test_sitzungsgelder_nennen_offene_angaben(ada: SessionPerson, verwaltung: Client) -> None:
    _angabe(ada, art="auslage", betrag=Decimal("5"), beschreibung="Kopien")
    seite = verwaltung.get(reverse("session:allowances", kwargs={"tenant_slug": ada.tenant.slug})).content.decode()
    assert "1 eingereichte Angabe" in seite


# --- Vorschlag ------------------------------------------------------------------------------------------------------


def _profil(person: SessionPerson, **werte: Any) -> SessionEntschaedigungsprofil:
    return SessionEntschaedigungsprofil.objects.create(tenant=person.tenant, person=person, **werte)


def test_stunden_hoechstens_nach_der_regel(ada: SessionPerson) -> None:
    _regel(ada.tenant, "verdienstausfall_regel", "20", hoechststunden_tag=Decimal("4"))
    angabe = _angabe(ada, art="verdienstausfall", attendance=_anwesend(ada, stunden=2), menge=Decimal("6"))
    pruefung = dienst.pruefen(ada.tenant, [angabe])[0]
    assert (pruefung.kind, pruefung.menge, pruefung.betrag) == ("verdienstausfall_regel", Decimal("4"), Decimal("80"))
    text = " ".join(pruefung.hinweise)
    assert "2 Stunden" in text
    assert "noch 4 Stunden frei" in text


def test_eigener_stundensatz_aus_dem_profil_oder_von_hand(ada: SessionPerson, verwaltung: Client) -> None:
    _regel(ada.tenant, "verdienstausfall_nachweis", "50")
    _profil(ada, verdienstausfall="nachweis")
    angabe = _angabe(ada, art="verdienstausfall", attendance=_anwesend(ada), menge=Decimal("2"))
    pruefung = dienst.pruefen(ada.tenant, [angabe])[0]
    assert (pruefung.kind, pruefung.betrag) == ("verdienstausfall_nachweis", None)
    assert "Betrag angeben" in _aktion(verwaltung, "allowance_claim_accept", angabe)[0]
    _aktion(verwaltung, "allowance_claim_accept", angabe, betrag="70")
    assert SessionAllowance.objects.get().amount == Decimal("70.00")


def test_wegepauschale_zum_selben_anlass_faellt_auf(ada: SessionPerson) -> None:
    _regel(ada.tenant, "fahrtkosten_km", "0.50")
    anwesenheit = _anwesend(ada)
    SessionAllowance.objects.create(attendance=anwesenheit, kind="wegepauschale", amount=Decimal("5"))
    angabe = _angabe(ada, art="fahrtkosten_km", attendance=anwesenheit, menge=Decimal("10"))
    assert any("Wegepauschale" in h for h in dienst.pruefen(ada.tenant, [angabe])[0].hinweise)


# --- Datenschutz ----------------------------------------------------------------------------------------------------


def test_auskunft_und_loeschen(ada: SessionPerson) -> None:
    _angabe(ada, art="auslage", betrag=Decimal("5"), beschreibung="Kopien", datum=date(2026, 3, 4))
    auskunft = privacy_service.subject_access_export(ada.tenant, ada)["entschaedigungsangaben"]
    assert [(a["datum"], a["betrag"], a["beschreibung"]) for a in auskunft] == [("2026-03-04", "5.00", "Kopien")]
    # Auch wenn sonst nichts mehr da ist, zählt der Probelauf die Person mit
    SessionPerson.objects.filter(pk=ada.pk).update(
        email="", account=None, is_active=False, end_date=timezone.localdate() - timedelta(days=4000)
    )
    ada.refresh_from_db()
    ada.tenant.settings = {"privacy": {"persons_years": 5}}
    assert privacy_service.run_privacy_purge(ada.tenant, dry_run=True)["persons_anonymized"] == 1
    assert "Eingereichte Angaben zur Entschädigung" in privacy_service._anonymize_person(ada)
    assert not SessionEntschaedigungsangabe.objects.exists()


def test_angabe_ueberlebt_die_korrektur_der_anwesenheit(ada: SessionPerson, verwaltung: Client) -> None:
    anwesenheit = _anwesend(ada)
    angabe = _angabe(ada, art="fahrtkosten_km", attendance=anwesenheit, menge=Decimal("10"), datum=date(2026, 3, 4))
    anwesenheit.delete()
    angabe.refresh_from_db()
    assert (angabe.attendance, angabe.datum) == (None, date(2026, 3, 4))
    seite = verwaltung.get(reverse("session:allowance_claims", kwargs={"tenant_slug": ada.tenant.slug}))
    assert seite.status_code == 200
