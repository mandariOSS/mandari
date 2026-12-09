# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Finanzverfahren (Issue #593): Anbindung, Übergabe als Zahlungsaufträge, Buchung in SAP S/4HANA über den
Ausgangsadapter der Drehscheibe, Rückmeldungen und Abgleich.

SAP ist mit ``httpx.MockTransport`` nachgebildet (Journal Entry – Post, Belegposten, Kreditoren im Buchungskreis).
"""

from __future__ import annotations

import re
import uuid
from datetime import date, time
from decimal import Decimal
from typing import Any
from urllib.parse import unquote

import httpx
import pytest
from django.core.management import call_command

from apps.events.models import Event, IdempotencyKey
from apps.events.registry import Delivery
from apps.session.befehle import finanzverfahren as f
from apps.session.models import (
    SessionAllowance,
    SessionAttendance,
    SessionEntschaedigungsprofil,
    SessionPerson,
    SessionRole,
    SessionTenant,
    SessionZahlungsauftrag,
)
from apps.session.rueckfall import entschaedigungsposten_im_finanzverfahren
from apps.session.services import allowance_service, zahlungsauftrag_service
from apps.session.tests import test_entschaedigung
from apps.session.tests.test_entschaedigung import (
    BIS,
    DIENSTAG,
    IBAN_KASSE,
    VON,
    ZEITRAUM,
    Stadt,
    _adresse,
    _seite,
    api,
)
from hub.abfragen import abfragen
from hub.adapters import anbindungen, ausgang, verbindung
from hub.adapters.ausgang import ZustellError
from hub.adapters.finanzverfahren import sap_s4
from hub.adapters.models import Anbindung, Zustellstatus, Zustellung
from hub.commands import CommandError
from hub.commands.clients import InProcessClient
from hub.commands.types import Command

pytestmark = pytest.mark.django_db

#: Fixture der Musterstadt aus den Tests der Entschädigung
stadt = test_entschaedigung.stadt

ADRESSE = "https://sap.example.org"
SYSTEM = "system:adapter.finanzverfahren.sap_s4"
KENNWORT = "geheimes-kennwort"
ZEITRAUM_BEFEHL = {"period_start": VON.isoformat(), "period_end": BIS.isoformat()}
BESTAETIGUNG = """<?xml version="1.0" encoding="utf-8"?>
<soap-env:Envelope xmlns:soap-env="http://schemas.xmlsoap.org/soap/envelope/"><soap-env:Body>
<n0:JournalEntryBulkCreateConfirmation xmlns:n0="http://sap.com/xi/SAPSCORE/SFIN">
<JournalEntryCreateConfirmation><JournalEntryCreateConfirmation>
<AccountingDocument>{nummer}</AccountingDocument><CompanyCode>1010</CompanyCode><FiscalYear>2026</FiscalYear>
</JournalEntryCreateConfirmation><Log><MaximumLogItemSeverityCode>{schwere}</MaximumLogItemSeverityCode>
<Item><Note>Beleg {nummer} für Maria Muster</Note></Item></Log></JournalEntryCreateConfirmation>
</n0:JournalEntryBulkCreateConfirmation></soap-env:Body></soap-env:Envelope>"""


class Sap:
    """Nachgebildetes SAP S/4HANA: bucht Belege, kennt Kreditoren, liefert Kreditorposten mit Ausgleich."""

    def __init__(self) -> None:
        self.kreditoren: dict[str, dict[str, Any]] = {"4711": {"Supplier": "4711"}, "4712": {"Supplier": "4712"}}
        self.belege: list[dict[str, Any]] = []
        self.buchungen: list[str] = []
        self.ablehnen = False
        #: fester HTTP-Status für jede Anfrage (Ausfall, Anmeldung abgelehnt)
        self.status: int | None = None
        self.anmeldungen: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.anmeldungen.append(request.headers.get("authorization", ""))
        if self.status is not None:
            return httpx.Response(self.status)
        pfad = request.url.path
        if pfad.endswith("/A_OperationalAcctgDocItemCube"):
            filter_ = request.url.params.get("$filter", "")
            if "DocumentReferenceID" not in filter_:
                return httpx.Response(200, json={"d": {"results": self.belege[:1]}})
            zeilen = [b for b in self.belege if f"'{b['DocumentReferenceID']}'" in filter_]
            return httpx.Response(200, json={"d": {"results": zeilen}})
        if "A_SupplierCompany" in pfad:
            treffer = re.search(r"Supplier='([^']*)'", unquote(pfad))
            eintrag = self.kreditoren.get(treffer.group(1) if treffer else "")
            return httpx.Response(404) if eintrag is None else httpx.Response(200, json={"d": eintrag})
        if pfad.endswith("/journalentrycreaterequestconfi"):
            inhalt = request.content.decode("utf-8")
            self.buchungen.append(inhalt)
            if self.ablehnen:
                return httpx.Response(200, content=BESTAETIGUNG.format(nummer="0000000000", schwere=3).encode())
            referenz = re.search(r"<DocumentReferenceID>([^<]*)<", inhalt)
            nummer = f"51{len(self.buchungen):08d}"
            self.belege.append(
                {
                    "CompanyCode": "1010",
                    "FiscalYear": "2026",
                    "AccountingDocument": nummer,
                    "DocumentReferenceID": referenz.group(1) if referenz else "",
                    "ClearingAccountingDocument": "",
                    "ClearingDate": None,
                }
            )
            return httpx.Response(200, content=BESTAETIGUNG.format(nummer=nummer, schwere=1).encode())
        return httpx.Response(404)

    def ausgleichen(self, referenz: str) -> None:
        for beleg in self.belege:
            if beleg["DocumentReferenceID"] == referenz:
                beleg["ClearingAccountingDocument"] = "1500000001"
                beleg["ClearingDate"] = "/Date(1765756800000)/"  # 15.12.2025


@pytest.fixture
def sap(monkeypatch: pytest.MonkeyPatch, settings: Any) -> Sap:
    settings.ADAPTER_ERLAUBTE_HOSTS = ["sap.example.org"]
    nachbildung = Sap()
    original = verbindung.client
    monkeypatch.setattr(
        verbindung,
        "client",
        lambda adresse, **kwargs: original(adresse, transport=httpx.MockTransport(nachbildung), **kwargs),
    )
    return nachbildung


def anbinden(tenant: SessionTenant, **einstellungen: str) -> Anbindung:
    return anbindungen.speichern(
        zahlungsauftrag_service.mandant_ref(tenant),
        zahlungsauftrag_service.ADAPTER,
        aktiv=True,
        adresse=ADRESSE,
        einstellungen={"buchungskreis": "1010", "sachkonto": "61200000", "benutzer": "MANDARI", **einstellungen},
        zugang={"passwort": KENNWORT},
    )


def genehmigt(stadt: Stadt, name: str, *, kreditor: str = "") -> SessionPerson:
    """Person mit genehmigtem Sitzungsgeld (30 €) am Dienstag, auf Wunsch mit Kreditornummer im Profil."""
    person = stadt.person(name)
    if kreditor:
        SessionEntschaedigungsprofil.objects.create(tenant=stadt.tenant, person=person, kreditornummer=kreditor)
    sitzung = stadt.sitzung(DIENSTAG, time(17), time(19))
    anwesenheit = SessionAttendance.objects.create(meeting=sitzung, person=person, status="present")
    SessionAllowance.objects.create(
        tenant=stadt.tenant,
        person=person,
        attendance=anwesenheit,
        amount=Decimal("30.00"),
        status="approved",
        created_by=stadt.sachbearbeitung[1],
        approved_by=stadt.pruefung[1],
    )
    return person


def einstellungsrecht(stadt: Stadt) -> None:
    rolle = SessionRole.objects.create(tenant=stadt.tenant, name="Einstellungen", can_manage_settings=True)
    stadt.sachbearbeitung[1].roles.add(rolle)


def system(befehl: str, tenant: SessionTenant, inhalt: dict[str, Any], *, akteur: str = SYSTEM) -> Any:
    return InProcessClient().send(
        Command(
            name=befehl,
            body=inhalt,
            idempotency_key=str(uuid.uuid4()),
            tenant_ref=zahlungsauftrag_service.mandant_ref(tenant),
            actor_ref=akteur,
        )
    )


def uebergeben(stadt: Stadt) -> dict[str, Any]:
    antwort = api(stadt.sachbearbeitung[0], stadt.tenant, f.UEBERGEBEN, ZEITRAUM_BEFEHL)
    assert antwort.status_code == 201, antwort.content
    daten: dict[str, Any] = antwort.json()["data"]
    return daten


def zustellen(*ereignisse: Event) -> None:
    adapter = ausgang.adapter(sap_s4.NAME)
    assert adapter is not None
    adapter.verarbeiten(list(ereignisse), Delivery(subscription=adapter.abonnement, shadow=False))


def auftraege() -> list[Event]:
    """Ereignisse ``session.payment.ordered`` in der Reihenfolge ihres Entstehens."""
    return list(Event.objects.filter(type=f.ANGEORDNET).order_by("id"))


# =============================================================================
# Übergabe
# =============================================================================


def test_uebergabe_buendelt_je_person_mit_referenz_und_ereignis(stadt: Stadt) -> None:
    anbinden(stadt.tenant)
    rabe = genehmigt(stadt, "Rabe", kreditor="4711")
    genehmigt(stadt, "Ohnekreditor")
    kauz = genehmigt(stadt, "Kauz", kreditor="4712")
    SessionAllowance.objects.filter(person=kauz).update(zahlungsempfaenger="arbeitgeber")

    daten = uebergeben(stadt)

    assert (daten["auftraege"], daten["posten"], daten["summe"], daten["an_arbeitgeber"]) == (1, 1, "30.00", 1)
    assert len(daten["ohne_kreditor"]) == 1
    auftrag = SessionZahlungsauftrag.objects.get()
    assert (auftrag.person, auftrag.betrag, auftrag.anzahl, auftrag.status) == (
        rabe,
        Decimal("30.00"),
        1,
        SessionZahlungsauftrag.ANGEORDNET,
    )
    assert re.fullmatch(r"SG-\d{4}-\d{4}", auftrag.referenz)
    posten = SessionAllowance.objects.get(person=rabe)
    assert (posten.status, posten.export_reference, posten.zahlungsauftrag) == ("approved", auftrag.referenz, auftrag)
    (ereignis,) = auftraege()
    assert ereignis.payload == {"payment_order": str(auftrag.pk), "reference": auftrag.referenz}
    assert ereignis.aggregate_id == auftrag.pk

    # Ein zweiter Aufruf findet nichts mehr; die SEPA-Datei übernimmt nur die offenen Posten
    assert uebergeben(stadt)["auftraege"] == 0
    export = allowance_service.export_sepa(
        stadt.tenant,
        SessionAllowance.objects.filter(tenant=stadt.tenant),
        kind=allowance_service.KIND_SESSION,
        debtor_name="Stadtkasse",
        debtor_iban=IBAN_KASSE,
    )
    assert [p.person.family_name for p in export.positions] == ["Ohnekreditor"]  # Arbeitgeber ohne IBAN
    posten.refresh_from_db()
    assert (posten.export_reference, posten.status) == (auftrag.referenz, "approved")


def test_uebergabe_ohne_anbindung_409(stadt: Stadt) -> None:
    genehmigt(stadt, "Rabe", kreditor="4711")
    antwort = api(stadt.sachbearbeitung[0], stadt.tenant, f.UEBERGEBEN, ZEITRAUM_BEFEHL)
    assert antwort.status_code == 409, antwort.content
    assert not SessionZahlungsauftrag.objects.exists()


# =============================================================================
# Adapter: Buchung in SAP
# =============================================================================


def test_buchung_in_sap_und_rueckmeldung_gebucht(stadt: Stadt, sap: Sap) -> None:
    anbinden(stadt.tenant, **{"sachkonto.sitzungsgeld": "61210000", "kostenstelle": "1000100"})
    person = genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    auftrag = SessionZahlungsauftrag.objects.get()

    zustellen(*auftraege())

    (buchung,) = sap.buchungen
    assert f"<DocumentReferenceID>{auftrag.referenz}</DocumentReferenceID>" in buchung
    assert "<CompanyCode>1010</CompanyCode>" in buchung and "<GLAccount>61210000</GLAccount>" in buchung
    assert "<CostCenter>1000100</CostCenter>" in buchung and "<Creditor>4711</Creditor>" in buchung
    assert '<AmountInTransactionCurrency currencyCode="EUR">-30.00</AmountInTransactionCurrency>' in buchung
    assert "Rabe" not in buchung  # keine Namen im Beleg
    assert sap.anmeldungen and all(anmeldung.startswith("Basic ") for anmeldung in sap.anmeldungen)
    auftrag.refresh_from_db()
    assert (auftrag.status, auftrag.belegnummer) == (SessionZahlungsauftrag.UEBERGEBEN, "1010/2026/5100000001")
    assert SessionAllowance.objects.get(person=person).status == "transferred"
    zeile = Zustellung.objects.get(adapter=sap_s4.NAME)
    assert (zeile.status, zeile.referenz) == (Zustellstatus.ZUGESTELLT, "1010/2026/5100000001")
    werte = " ".join(str(wert) for wert in Zustellung.objects.values().get().values())
    assert "4711" not in werte and "30.00" not in werte and KENNWORT not in werte


def test_doppelte_zustellung_bucht_einmal(stadt: Stadt, sap: Sap) -> None:
    """Nachgespielt oder nach einem Ausfall zwischen Buchung und Rückmeldung: kein zweiter Beleg in SAP."""
    anbinden(stadt.tenant)
    genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    (ereignis,) = auftraege()
    zustellen(ereignis)
    zustellen(ereignis)
    assert len(sap.buchungen) == 1

    # Ausfall nach der Buchung: Protokoll, Stand und Rückmeldung fehlen, der Beleg steht in SAP
    auftrag = SessionZahlungsauftrag.objects.get()
    Zustellung.objects.all().delete()
    IdempotencyKey.objects.filter(key__startswith=str(auftrag.pk)).delete()
    SessionZahlungsauftrag.objects.update(status=SessionZahlungsauftrag.ANGEORDNET, belegnummer="")
    zustellen(ereignis)
    assert len(sap.buchungen) == 1
    auftrag.refresh_from_db()
    assert (auftrag.status, auftrag.belegnummer) == (SessionZahlungsauftrag.UEBERGEBEN, "1010/2026/5100000001")


@pytest.mark.parametrize(
    ("vorbereiten", "code"),
    [
        (lambda sap: sap.kreditoren.clear(), "kreditor_unbekannt"),
        (lambda sap: sap.kreditoren["4711"].update(SupplierIsBlockedForPosting=True), "kreditor_gesperrt"),
        (lambda sap: setattr(sap, "ablehnen", True), "sap_abgelehnt"),
    ],
)
def test_ablehnung_gibt_die_posten_wieder_frei(stadt: Stadt, sap: Sap, vorbereiten: Any, code: str) -> None:
    anbinden(stadt.tenant)
    person = genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    vorbereiten(sap)

    zustellen(*auftraege())

    auftrag = SessionZahlungsauftrag.objects.get()
    assert (auftrag.status, auftrag.fehlercode) == (SessionZahlungsauftrag.ABGELEHNT, code)
    posten = SessionAllowance.objects.get(person=person)
    assert (posten.status, posten.export_reference, posten.zahlungsauftrag) == ("approved", "", None)
    letzte = zahlungsauftrag_service.letzte_uebergabe(stadt.tenant)
    assert letzte is not None and letzte["abgelehnt"] == 1
    assert letzte["gruende"] == [(zahlungsauftrag_service.grund(code), 1)]
    # Nach der Korrektur lässt sich neu übergeben (neuer Auftrag, neue Referenz)
    assert uebergeben(stadt)["auftraege"] == 1


def test_fehlende_kontierung_und_ausgeschaltete_anbindung(stadt: Stadt, sap: Sap) -> None:
    anbinden(stadt.tenant, sachkonto="")
    genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    zustellen(*auftraege())
    assert SessionZahlungsauftrag.objects.get().fehlercode == "kontierung_fehlt"
    assert not sap.buchungen

    anbinden(stadt.tenant)
    uebergeben(stadt)
    Anbindung.objects.update(aktiv=False)
    zustellen(auftraege()[-1])
    assert SessionZahlungsauftrag.objects.filter(fehlercode="ausgeschaltet").count() == 1
    assert not sap.buchungen


def test_voruebergehender_fehler_wird_wiederholt(stadt: Stadt, sap: Sap) -> None:
    anbinden(stadt.tenant)
    genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    sap.status = 503
    with pytest.raises(ZustellError):
        zustellen(*auftraege())
    assert SessionZahlungsauftrag.objects.get().status == SessionZahlungsauftrag.ANGEORDNET
    zeile = Zustellung.objects.get()
    assert (zeile.status, zeile.code) == (Zustellstatus.WIEDERHOLEN, "dienstfehler")

    sap.status = None
    zustellen(*auftraege())
    assert SessionZahlungsauftrag.objects.get().status == SessionZahlungsauftrag.UEBERGEBEN


def test_abgleich_meldet_ausgeglichene_belege(stadt: Stadt, sap: Sap) -> None:
    anbinden(stadt.tenant)
    rabe = genehmigt(stadt, "Rabe", kreditor="4711")
    kauz = genehmigt(stadt, "Kauz", kreditor="4712")
    uebergeben(stadt)
    zustellen(*auftraege())
    auftrag_rabe = SessionZahlungsauftrag.objects.get(person=rabe)
    sap.ausgleichen(auftrag_rabe.referenz)

    call_command("finanzverfahren_abgleich")

    auftrag_rabe.refresh_from_db()
    assert (auftrag_rabe.status, auftrag_rabe.ausgezahlt_am) == (SessionZahlungsauftrag.AUSGEZAHLT, date(2025, 12, 15))
    assert SessionAllowance.objects.get(person=rabe).status == "paid"
    assert SessionAllowance.objects.get(person=kauz).status == "transferred"


def test_verbindung_pruefen(stadt: Stadt, sap: Sap) -> None:
    anbinden(stadt.tenant)
    einstellungsrecht(stadt)
    user = stadt.sachbearbeitung[0]
    antwort = api(user, stadt.tenant, f.PRUEFEN, {})
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"] == {"ergebnis": "ok"}
    assert not sap.buchungen

    sap.status = 401
    assert api(user, stadt.tenant, f.PRUEFEN, {}).json()["data"] == {"ergebnis": "anmeldung"}
    assert Anbindung.objects.get().pruefergebnis == "anmeldung"


# =============================================================================
# Rückmeldungen als Befehle, Abfrage für den Adapter
# =============================================================================


def test_rueckmeldungen_vom_adapter_oder_mit_recht(stadt: Stadt) -> None:
    anbinden(stadt.tenant)
    person = genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    kennung = str(SessionZahlungsauftrag.objects.get().pk)
    gebucht = {"payment_order": kennung, "document": "1010/2026/1"}

    with pytest.raises(CommandError) as fremd:
        system(f.GEBUCHT, stadt.tenant, gebucht, akteur="system:adapter.fremd")
    assert fremd.value.problem.status in (401, 403)

    assert dict(system(f.GEBUCHT, stadt.tenant, gebucht).data) == {"stand": "uebergeben", "geaendert": True}
    assert system(f.GEBUCHT, stadt.tenant, gebucht).data["geaendert"] is False
    with pytest.raises(CommandError) as falsch:
        system(f.ABGELEHNT, stadt.tenant, {"payment_order": kennung, "code": "kreditor_unbekannt"})
    assert falsch.value.problem.status == 409

    # Integrationsplattform der Kommune über die Schnittstelle (Recht „Sitzungsgeld verwalten“)
    antwort = api(stadt.pruefung[0], stadt.tenant, f.AUSGEZAHLT, {"payment_order": kennung, "paid_on": "2026-12-15"})
    assert antwort.status_code == 201, antwort.content
    posten = SessionAllowance.objects.get(person=person)
    assert posten.status == "paid"

    # Rückläufer: Posten „Rückläufer“; ändert sich das Konto, gehen sie zurück in die Genehmigung
    system(f.ZURUECK, stadt.tenant, {"payment_order": kennung, "code": "konto_aufgeloest"})
    posten.refresh_from_db()
    assert (posten.status, posten.paid_at) == ("returned", None)
    assert entschaedigungsposten_im_finanzverfahren() == 1
    assert allowance_service.reset_approvals_after_account_change(person) == 1
    posten.refresh_from_db()
    assert (posten.status, posten.export_reference, posten.zahlungsauftrag) == ("pending", "", None)


def test_abfrage_nur_fuer_den_adapter(stadt: Stadt) -> None:
    anbinden(stadt.tenant)
    genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    auftrag = SessionZahlungsauftrag.objects.get()
    mandant = zahlungsauftrag_service.mandant_ref(stadt.tenant)
    parameter = {"payment_order": str(auftrag.pk)}

    inhalt = abfragen(sap_s4.EXPORT, parameter, mandant=mandant, akteur=SYSTEM)
    assert (inhalt["creditor"], inhalt["amount"], inhalt["reference"]) == ("4711", "30.00", auftrag.referenz)
    assert inhalt["positions"] == [{"kind": "sitzungsgeld", "tax": "", "amount": "30.00", "count": 1}]
    assert "Rabe" not in str(inhalt)
    with pytest.raises(CommandError) as fremd:
        abfragen(sap_s4.EXPORT, parameter, mandant=mandant, akteur=f"user:{stadt.sachbearbeitung[0].pk}")
    assert fremd.value.problem.status == 403


# =============================================================================
# Anbindung einrichten, Oberfläche, Mandant löschen
# =============================================================================


def test_anbindung_einrichten_ohne_kennwort_in_ausgaben(stadt: Stadt, settings: Any) -> None:
    settings.ADAPTER_ERLAUBTE_HOSTS = ["sap.example.org"]
    einstellungsrecht(stadt)
    user = stadt.sachbearbeitung[0]
    inhalt: dict[str, Any] = {
        "enabled": True,
        "base_url": ADRESSE,
        "company_code": "1010",
        "gl_account": "61200000",
        "user": "MANDARI",
    }
    assert api(user, stadt.tenant, f.EINRICHTEN, inhalt).status_code == 422  # ohne Kennwort nicht einschaltbar

    inhalt |= {"password": KENNWORT, "accounts": {"fahrtkosten_km": {"gl_account": "61210000"}}}
    antwort = api(user, stadt.tenant, f.EINRICHTEN, inhalt)
    assert antwort.status_code == 201, antwort.content
    assert KENNWORT not in antwort.content.decode()
    anbindung = Anbindung.objects.get()
    assert anbindung.daten()["einstellungen"]["sachkonto.fahrtkosten_km"] == "61210000"
    assert anbindung.daten()["zugang"] == {"passwort": KENNWORT}
    assert KENNWORT.encode() not in bytes(anbindung.daten_verschluesselt or b"")

    # Ohne Kennwort bleibt das gespeicherte
    inhalt.pop("password")
    assert api(user, stadt.tenant, f.EINRICHTEN, inhalt).status_code == 201
    anbindung.refresh_from_db()
    assert anbindung.daten()["zugang"] == {"passwort": KENNWORT}


def test_seiten_einstellungen_und_sitzungsgelder(stadt: Stadt, settings: Any) -> None:
    settings.ADAPTER_ERLAUBTE_HOSTS = ["sap.example.org"]
    einstellungsrecht(stadt)
    client = _seite(stadt)
    seite = _adresse(stadt, "settings_finanzverfahren")
    assert client.get(seite).status_code == 200
    antwort = client.post(
        seite,
        {
            "aktion": "speichern",
            "enabled": "on",
            "base_url": ADRESSE,
            "company_code": "1010",
            "gl_account": "61200000",
            "user": "MANDARI",
            "password": KENNWORT,
            "sachkonto_fahrtkosten_km": "61210000",
        },
        follow=True,
    )
    assert antwort.status_code == 200
    text = antwort.content.decode()
    assert "Die Anbindung an das Finanzverfahren ist gespeichert." in text
    assert KENNWORT not in text and "61210000" in text

    genehmigt(stadt, "Rabe", kreditor="4711")
    liste = client.get(_adresse(stadt, "allowances"), ZEITRAUM).content.decode()
    assert "An das Finanzverfahren übergeben" in liste
    uebergabe = client.post(_adresse(stadt, "allowance_transfer"), ZEITRAUM, follow=True)
    assert "1 Posten über 30,00 € gehen als 1 Beleg(e) an das Finanzverfahren" in uebergabe.content.decode()
    assert SessionZahlungsauftrag.objects.count() == 1


def test_mandant_loeschen_entfernt_anbindung_und_auftraege(stadt: Stadt) -> None:
    anbinden(stadt.tenant)
    genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    stadt.tenant.delete()
    assert not Anbindung.objects.exists()
    assert not SessionZahlungsauftrag.objects.exists()
