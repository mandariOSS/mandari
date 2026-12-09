# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Finanzverfahren (Issue #593): Anbindung, Übergabe als Zahlungsaufträge, Buchung in SAP S/4HANA über den
Ausgangsadapter der Drehscheibe, Rückmeldungen und Abgleich.

SAP ist mit ``httpx.MockTransport`` nachgebildet (Journal Entry – Post, Belegposten, Kreditoren im Buchungskreis).
"""

from __future__ import annotations

import json
import re
import threading
import time as uhr
import uuid
from datetime import date, time
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
import pytest
from django.core.management import call_command
from django.core.management.base import CommandError as BefehlFehler
from django.db import connection, transaction
from django.urls import reverse

from apps.events.models import Event, IdempotencyKey
from apps.events.registry import Delivery
from apps.session.befehle import entschaedigung as e
from apps.session.befehle import finanzverfahren as f
from apps.session.models import (
    ABLEHNUNGSCODES,
    RUECKLAEUFERCODES,
    SessionAllowance,
    SessionAttendance,
    SessionEntschaedigungsprofil,
    SessionOrganization,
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
    konto,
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
        #: Beleg entsteht, die Antwort darauf ist aber unklar (unklarer Ausgang): Inhalt der Antwort
        self.unklar: bytes | None = None
        #: fester HTTP-Status für jede Anfrage (Ausfall, Anmeldung abgelehnt)
        self.status: int | None = None
        self.anmeldungen: list[str] = []
        #: Seitengröße des Servers: kürzere Seiten mit Fortsetzung (``__next`` mit ``$skiptoken``), wie bei SAP
        self.seitengroesse: int | None = None
        #: wird nach jeder gelieferten Seite der Belegposten aufgerufen (Bestand ändert sich während der Suche)
        self.nach_seite: Any = None
        self.fortsetzungen = 0
        #: feste Fortsetzung für die Suche nach Belegen (leere Seite), etwa zu einem fremden Rechner
        self.fortsetzung: str | None = None
        #: alle angefragten Adressen
        self.adressen: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.anmeldungen.append(request.headers.get("authorization", ""))
        self.adressen.append(str(request.url))
        if self.status is not None:
            return httpx.Response(self.status)
        pfad = request.url.path
        if pfad.endswith("/A_OperationalAcctgDocItemCube"):
            filter_ = request.url.params.get("$filter", "")
            if "DocumentReferenceID" not in filter_:
                return httpx.Response(200, json={"d": {"results": self.belege[:1]}})
            if self.fortsetzung is not None:
                return httpx.Response(200, json={"d": {"results": [], "__next": self.fortsetzung}})
            zeilen = [b for b in self.belege if f"'{b['DocumentReferenceID']}'" in filter_]
            if request.url.params.get("$orderby"):
                zeilen.sort(key=lambda b: (b["FiscalYear"], b["AccountingDocument"]))
            marke = request.url.params.get("$skiptoken")
            if marke is not None:  # Fortsetzung des Servers: nach dem zuletzt gelieferten Beleg
                self.fortsetzungen += 1
                zeilen = [b for b in zeilen if b["AccountingDocument"] > marke]
                anfang = 0
            else:
                anfang = int(request.url.params.get("$skip", "0"))
            ende = anfang + int(request.url.params.get("$top", str(len(zeilen))))
            if self.seitengroesse is not None:
                ende = min(ende, anfang + self.seitengroesse)
            seite: dict[str, Any] = {"results": zeilen[anfang:ende]}
            if self.seitengroesse is not None and ende < len(zeilen):
                letzter = zeilen[ende - 1]["AccountingDocument"]
                seite["__next"] = str(request.url.copy_set_param("$skiptoken", letzter))
            if self.nach_seite is not None:
                self.nach_seite()
            return httpx.Response(200, json={"d": seite})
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
            kreditor = re.search(r"<Creditor>([^<]*)</Creditor>", inhalt)
            betrag = re.search(r"<CreditorItem>.*<AmountInTransactionCurrency[^>]*>([^<]*)<", inhalt, re.S)
            nummer = f"51{len(self.buchungen):08d}"
            self.beleg(
                referenz.group(1) if referenz else "",
                kreditor.group(1) if kreditor else "",
                betrag.group(1) if betrag else "",
                nummer,
            )
            if self.unklar is not None:
                return httpx.Response(200, content=self.unklar)
            return httpx.Response(200, content=BESTAETIGUNG.format(nummer=nummer, schwere=1).encode())
        return httpx.Response(404)

    def beleg(self, referenz: str, kreditor: str, betrag: str, nummer: str) -> None:
        """Kreditorposten wie in SAP (Kreditor mit führenden Nullen, Betrag im Haben negativ)."""
        self.belege.append(
            {
                "CompanyCode": "1010",
                "FiscalYear": "2026",
                "AccountingDocument": nummer,
                "DocumentReferenceID": referenz,
                "Supplier": kreditor.zfill(10),
                "AmountInTransactionCurrency": betrag,
                "ClearingAccountingDocument": "",
                "ClearingDate": None,
            }
        )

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
    assert "<CreatedByUser>MANDARI</CreatedByUser><CompanyCode>" in buchung  # Pflichtfeld, vor dem Buchungskreis
    assert '<AmountInTransactionCurrency currencyCode="EUR">-30.00</AmountInTransactionCurrency>' in buchung
    assert "Rabe" not in buchung  # keine Namen im Beleg
    assert sap.anmeldungen and all(anmeldung.startswith("Basic ") for anmeldung in sap.anmeldungen)
    auftrag.refresh_from_db()
    assert (auftrag.status, auftrag.belegnummer) == (SessionZahlungsauftrag.UEBERGEBEN, "1010/2026/5100000001")
    assert SessionAllowance.objects.get(person=person).status == "transferred"
    zeile = Zustellung.objects.get(adapter=sap_s4.NAME)
    assert (zeile.status, zeile.referenz) == (Zustellstatus.ZUGESTELLT, "1010/2026/5100000001")
    # Das Protokoll trägt Schlüssel, Code und Belegnummer, nie Kreditor, Betrag oder Kennwort
    texte = Zustellung.objects.values_list("schluessel", "code", "referenz", "event_type", "tenant_ref").get()
    assert texte == (
        f"auftrag:{auftrag.pk}",
        "ok",
        "1010/2026/5100000001",
        "session.payment.ordered",
        zahlungsauftrag_service.mandant_ref(stadt.tenant),
    )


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
    assert entschaedigungsposten_im_finanzverfahren() == 2  # Posten „Rückläufer“ und der Auftrag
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


# =============================================================================
# Korrekturen aus dem Review von PR #1869
# =============================================================================


def _zurueck_auf_angeordnet(auftrag: SessionZahlungsauftrag, rueckmeldung: str) -> None:
    """Stand wie nach einer Rückmeldung, die nicht ankam: Auftrag angeordnet, Posten gebunden, Schlüssel frei."""
    SessionZahlungsauftrag.objects.filter(pk=auftrag.pk).update(
        status=SessionZahlungsauftrag.ANGEORDNET, belegnummer="", fehlercode=""
    )
    SessionAllowance.objects.filter(person=auftrag.person).update(
        status="approved", export_reference=auftrag.referenz, zahlungsauftrag=auftrag
    )
    IdempotencyKey.objects.filter(key__startswith=f"{auftrag.pk}:{rueckmeldung}").delete()


def test_rueckfall_gesperrt_solange_auftraege_uebergeben_werden(stadt: Stadt, sap: Sap) -> None:
    anbinden(stadt.tenant)
    genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    assert entschaedigungsposten_im_finanzverfahren() == 1  # Auftrag angeordnet, Posten noch „genehmigt“
    sap.ablehnen = True
    zustellen(*auftraege())
    # Abgelehnt sind die Posten wieder offen, der Auftrag bleibt (das Modell älterer Images kennt ihn nicht)
    assert entschaedigungsposten_im_finanzverfahren() == 1
    SessionZahlungsauftrag.objects.all().delete()
    assert entschaedigungsposten_im_finanzverfahren() == 0


def test_neue_kreditornummer_braucht_neue_genehmigung(stadt: Stadt) -> None:
    anbinden(stadt.tenant)
    person = genehmigt(stadt, "Rabe", kreditor="4711")
    monat = SessionAllowance.objects.get(person=person)
    pruefung = stadt.pruefung[0]

    antwort = api(pruefung, stadt.tenant, e.PROFIL_SETZEN, {"person": str(person.pk), "kreditornummer": "4712"})
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"]["genehmigungen_zurueckgesetzt"] == 1
    monat.refresh_from_db()
    assert (monat.status, monat.approved_by, monat.created_by) == ("pending", None, stadt.pruefung[1])
    assert uebergeben(stadt)["auftraege"] == 0

    # Während einer Übergabe bleibt die Kreditornummer gesperrt (der Adapter liest sie beim Buchen)
    SessionAllowance.objects.filter(pk=monat.pk).update(status="approved", approved_by=stadt.sachbearbeitung[1])
    assert uebergeben(stadt)["auftraege"] == 1
    antwort = api(pruefung, stadt.tenant, e.PROFIL_SETZEN, {"person": str(person.pk), "kreditornummer": "4713"})
    assert antwort.status_code == 409, antwort.content
    assert SessionEntschaedigungsprofil.objects.get(person=person).kreditornummer == "4712"
    assert SessionAllowance.objects.get(pk=monat.pk).status == "approved"


def test_seiten_nur_mit_recht_und_nur_im_eigenen_mandanten(stadt: Stadt, settings: Any) -> None:
    settings.ADAPTER_ERLAUBTE_HOSTS = ["sap.example.org"]
    formular = {
        "aktion": "speichern",
        "enabled": "on",
        "base_url": ADRESSE,
        "company_code": "1010",
        "gl_account": "61200000",
        "user": "MANDARI",
        "password": KENNWORT,
    }
    genehmigt(stadt, "Rabe", kreditor="4711")

    # Ohne Recht „Einstellungen verwalten“ keine Anbindung, ohne „Sitzungsgeld verwalten“ keine Übergabe
    ohne_recht = konto(stadt.tenant)
    ohne_recht[1].roles.clear()
    client = _seite(stadt, ohne_recht)
    assert client.get(_adresse(stadt, "settings_finanzverfahren")).status_code in (302, 403)
    assert client.post(_adresse(stadt, "settings_finanzverfahren"), formular).status_code in (302, 403)
    assert not Anbindung.objects.exists()
    anbinden(stadt.tenant)
    assert client.post(_adresse(stadt, "allowance_transfer"), ZEITRAUM).status_code in (302, 403)
    assert not SessionZahlungsauftrag.objects.exists()

    # Mit allen Rechten in der Musterstadt, aber nicht Mitglied der Nachbarstadt; dort sind Anbindung und ein
    # übergabefähiger Posten vorhanden
    einstellungsrecht(stadt)
    nachbar = _nachbarstadt()
    SessionTenant.objects.filter(pk=nachbar.tenant.pk).update(session_new_design=True)
    anbinden(nachbar.tenant, buchungskreis="2020")
    genehmigt(nachbar, "Elster", kreditor="4712")
    vorher = Anbindung.objects.get(tenant_ref=zahlungsauftrag_service.mandant_ref(nachbar.tenant))
    client = _seite(stadt)
    seite = reverse("session:settings_finanzverfahren", kwargs={"tenant_slug": nachbar.tenant.slug})
    uebergabe = reverse("session:allowance_transfer", kwargs={"tenant_slug": nachbar.tenant.slug})
    assert client.get(seite).status_code in (302, 403, 404)
    client.post(seite, formular | {"company_code": "3030", "enabled": ""})
    client.post(uebergabe, ZEITRAUM)
    nachher = Anbindung.objects.get(pk=vorher.pk)
    assert (nachher.aktiv, nachher.daten(), nachher.geaendert_am) == (True, vorher.daten(), vorher.geaendert_am)
    assert not SessionZahlungsauftrag.objects.exists()
    assert SessionAllowance.objects.get(tenant=nachbar.tenant).export_reference == ""
    # Gegenprobe: in der eigenen Stadt wirkt derselbe Weg
    client.post(_adresse(stadt, "allowance_transfer"), ZEITRAUM)
    assert SessionZahlungsauftrag.objects.filter(tenant=stadt.tenant).count() == 1


def test_ein_buchungskreis_gehoert_einem_mandanten(stadt: Stadt, settings: Any) -> None:
    settings.ADAPTER_ERLAUBTE_HOSTS = ["sap.example.org"]
    anbinden(stadt.tenant)
    nachbar = SessionTenant.objects.create(name="Nachbarstadt", slug="nachbarstadt")
    mandant = zahlungsauftrag_service.mandant_ref(nachbar)

    def speichern(adresse: str, buchungskreis: str, *, aktiv: bool = True) -> Anbindung:
        return anbindungen.speichern(
            mandant,
            zahlungsauftrag_service.ADAPTER,
            aktiv=aktiv,
            adresse=adresse,
            einstellungen={"buchungskreis": buchungskreis, "sachkonto": "61200000", "benutzer": "NACHBAR"},
            zugang={"passwort": KENNWORT},
        )

    for adresse in (ADRESSE, "https://SAP.example.org:443/"):
        with pytest.raises(anbindungen.AnbindungError) as belegt:
            speichern(adresse, " 1010")
        assert belegt.value.meldung == anbindungen.ZIEL_BELEGT
    with pytest.raises(anbindungen.AnbindungError):
        speichern(ADRESSE, "1010", aktiv=False)  # auch ausgeschaltet nicht
    assert not Anbindung.objects.filter(tenant_ref=mandant).exists()
    assert not speichern(ADRESSE, "", aktiv=False).aktiv  # Entwurf ohne Buchungskreis geht
    assert speichern(ADRESSE, "2020").aktiv  # anderer Buchungskreis

    # Schaltet die Musterstadt aus, bleibt ihr Buchungskreis ihr zugeordnet (ihre Belege tragen ihre Referenzen)
    eigene = Anbindung.objects.get(tenant_ref=zahlungsauftrag_service.mandant_ref(stadt.tenant))
    Anbindung.objects.filter(pk=eigene.pk).update(aktiv=False)
    with pytest.raises(anbindungen.AnbindungError):
        speichern(ADRESSE, "1010")

    # Über den Befehl: Meldung am Feld der Adresse
    nutzer = konto(nachbar)
    rolle = SessionRole.objects.create(tenant=nachbar, name="Einstellungen", can_manage_settings=True)
    nutzer[1].roles.add(rolle)
    inhalt = {"enabled": True, "base_url": ADRESSE, "company_code": "1010", "gl_account": "1", "user": "N"}
    antwort = api(nutzer[0], nachbar, f.EINRICHTEN, inhalt)
    assert antwort.status_code == 422, antwort.content
    assert Anbindung.objects.get(tenant_ref=mandant).daten()["einstellungen"]["buchungskreis"] == "2020"


@pytest.mark.parametrize(
    "antwort",
    [
        b"<soap-env:Envelope",
        b'<soap-env:Envelope xmlns:soap-env="http://schemas.xmlsoap.org/soap/envelope/"><soap-env:Body/></soap-env:Envelope>',
        BESTAETIGUNG.format(nummer="0000000000", schwere=2).encode(),
    ],
    ids=["unlesbar", "ohne-beleg", "nur-warnung"],
)
def test_unklare_antwort_gibt_die_posten_nicht_frei(stadt: Stadt, sap: Sap, antwort: bytes) -> None:
    anbinden(stadt.tenant)
    person = genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    sap.unklar = antwort

    with pytest.raises(ZustellError):
        zustellen(*auftraege())

    auftrag = SessionZahlungsauftrag.objects.get()
    assert auftrag.status == SessionZahlungsauftrag.ANGEORDNET
    posten = SessionAllowance.objects.get(person=person)
    assert (posten.export_reference, posten.zahlungsauftrag) == (auftrag.referenz, auftrag)
    zeile = Zustellung.objects.get()
    assert (zeile.status, zeile.code) == (Zustellstatus.WIEDERHOLEN, "antwort_unlesbar")

    # Der nächste Versuch findet den entstandenen Beleg und bucht nicht noch einmal
    sap.unklar = None
    zustellen(*auftraege())
    assert len(sap.buchungen) == 1
    auftrag.refresh_from_db()
    assert (auftrag.status, auftrag.belegnummer) == (SessionZahlungsauftrag.UEBERGEBEN, "1010/2026/5100000001")


def test_abgleich_holt_ausstehende_rueckmeldungen_nach(stadt: Stadt, sap: Sap) -> None:
    anbinden(stadt.tenant)
    rabe = genehmigt(stadt, "Rabe", kreditor="4711")
    kauz = genehmigt(stadt, "Kauz", kreditor="4799")  # in SAP unbekannt
    uebergeben(stadt)
    zustellen(*auftraege())
    gebucht = SessionZahlungsauftrag.objects.get(person=rabe)
    abgelehnt = SessionZahlungsauftrag.objects.get(person=kauz)
    assert (gebucht.status, abgelehnt.status) == (SessionZahlungsauftrag.UEBERGEBEN, SessionZahlungsauftrag.ABGELEHNT)

    # Zustellung abgeschlossen, Rückmeldungen an Session aber nicht angekommen
    _zurueck_auf_angeordnet(gebucht, "gebucht")
    _zurueck_auf_angeordnet(abgelehnt, "abgelehnt")
    zustellen(*auftraege())  # die Zustellung überspringt abgeschlossene Aufträge
    assert SessionZahlungsauftrag.objects.filter(status=SessionZahlungsauftrag.ANGEORDNET).count() == 2

    call_command("finanzverfahren_abgleich")

    gebucht.refresh_from_db()
    abgelehnt.refresh_from_db()
    assert (gebucht.status, gebucht.belegnummer) == (SessionZahlungsauftrag.UEBERGEBEN, "1010/2026/5100000001")
    assert (abgelehnt.status, abgelehnt.fehlercode) == (SessionZahlungsauftrag.ABGELEHNT, "kreditor_unbekannt")
    posten = SessionAllowance.objects.get(person=kauz)
    assert (posten.status, posten.export_reference, posten.zahlungsauftrag) == ("approved", "", None)
    assert len(sap.buchungen) == 1  # nur die erste Buchung


def test_abgleich_bestaetigt_beleg_ohne_protokoll(stadt: Stadt, sap: Sap) -> None:
    """Beleg in SAP, Protokoll und Rückmeldung fehlen (Ausfall direkt nach der Buchung): gebucht und ausgezahlt."""
    anbinden(stadt.tenant)
    person = genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    zustellen(*auftraege())
    auftrag = SessionZahlungsauftrag.objects.get()
    Zustellung.objects.all().delete()
    _zurueck_auf_angeordnet(auftrag, "gebucht")
    sap.ausgleichen(auftrag.referenz)

    call_command("finanzverfahren_abgleich")

    auftrag.refresh_from_db()
    assert (auftrag.status, auftrag.belegnummer) == (SessionZahlungsauftrag.AUSGEZAHLT, "1010/2026/5100000001")
    assert SessionAllowance.objects.get(person=person).status == "paid"
    assert len(sap.buchungen) == 1


def test_abgleich_laeuft_ueber_alle_seiten(stadt: Stadt, sap: Sap, monkeypatch: pytest.MonkeyPatch) -> None:
    anbinden(stadt.tenant)
    personen = [genehmigt(stadt, name, kreditor="4711") for name in ("Rabe", "Kauz", "Uhu")]
    uebergeben(stadt)
    zustellen(*auftraege())
    mandant = zahlungsauftrag_service.mandant_ref(stadt.tenant)
    nummern = sorted(int(a.referenz.rsplit("-", 1)[1]) for a in SessionZahlungsauftrag.objects.all())
    assert nummern == list(range(nummern[0], nummern[0] + 3))  # ein Block aus dem Zähler
    erste = abfragen(sap_s4.OFFENE, {"limit": 2}, mandant=mandant, akteur=SYSTEM)
    zweite = abfragen(sap_s4.OFFENE, {"limit": 2, "after": erste["next"]}, mandant=mandant, akteur=SYSTEM)
    assert (len(erste["orders"]), len(zweite["orders"]), "next" in zweite) == (2, 1, False)
    assert {a["status"] for a in erste["orders"] + zweite["orders"]} == {"uebergeben"}
    with pytest.raises(CommandError) as falsch:
        abfragen(sap_s4.OFFENE, {"after": "kein-cursor"}, mandant=mandant, akteur=SYSTEM)
    assert falsch.value.problem.status == 422

    # Nur der Auftrag auf der letzten Seite ist ausgeglichen; die Seiten davor bleiben offen
    monkeypatch.setattr(sap_s4, "SEITE", 1)
    letzter = SessionZahlungsauftrag.objects.order_by("pk").last()
    assert letzter is not None
    sap.ausgleichen(letzter.referenz)
    call_command("finanzverfahren_abgleich")
    stand = {a.person_id: a.status for a in SessionZahlungsauftrag.objects.all()}
    assert sorted(stand.values()) == ["ausgezahlt", "uebergeben", "uebergeben"]
    assert stand[letzter.person_id] == SessionZahlungsauftrag.AUSGEZAHLT
    assert len(personen) == 3


def test_gescheiterter_abgleich_endet_mit_fehler(stadt: Stadt, sap: Sap) -> None:
    anbinden(stadt.tenant)
    genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    zustellen(*auftraege())
    sap.status = 503
    with pytest.raises(BefehlFehler):
        call_command("finanzverfahren_abgleich")


def test_rueckmeldecodes_sind_feste_auswahlwerte(stadt: Stadt) -> None:
    schemas = Path(sap_s4.__file__).resolve().parents[2] / "contracts" / "schemas"
    for vertrag, codes in ((f.ABGELEHNT, ABLEHNUNGSCODES), (f.ZURUECK, RUECKLAEUFERCODES)):
        schema = json.loads((schemas / vertrag / "v1.json").read_text(encoding="utf-8"))
        assert schema["properties"]["code"]["enum"] == [code for code, _ in codes]

    anbinden(stadt.tenant)
    genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    kennung = str(SessionZahlungsauftrag.objects.get().pk)
    for befehl, code in ((f.ABGELEHNT, "max_mustermann"), (f.ZURUECK, "max_mustermann"), (f.ABGELEHNT, "zeitgrenze")):
        with pytest.raises(CommandError) as unbekannt:
            system(befehl, stadt.tenant, {"payment_order": kennung, "code": code})
        assert unbekannt.value.problem.status == 422
    assert "antwort_unlesbar" not in dict(ABLEHNUNGSCODES)  # unklarer Ausgang: Beleg kann entstanden sein
    assert SessionZahlungsauftrag.objects.get().fehlercode == ""


def _nachbarstadt() -> Stadt:
    """Zweiter Mandant mit eigenen Gremien und Konten (wie die Musterstadt)."""
    tenant = SessionTenant.objects.create(name="Nachbarstadt", slug="nachbarstadt")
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


def test_fremder_beleg_mit_gleicher_referenz_zaehlt_nicht(stadt: Stadt, sap: Sap) -> None:
    """Gleiche Referenz, anderer Kreditor oder Betrag: kein eigener Beleg, weder beim Buchen noch beim Abgleich."""
    anbinden(stadt.tenant)
    genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    auftrag = SessionZahlungsauftrag.objects.get()
    sap.beleg(auftrag.referenz, "9999", "-30.00", "5199999998")
    sap.beleg(auftrag.referenz, "4711", "-99.00", "5199999999")
    sap.ausgleichen(auftrag.referenz)  # beide fremden Belege sind ausgeglichen

    zustellen(*auftraege())

    assert len(sap.buchungen) == 1
    auftrag.refresh_from_db()
    assert (auftrag.status, auftrag.belegnummer) == (SessionZahlungsauftrag.UEBERGEBEN, "1010/2026/5100000001")
    call_command("finanzverfahren_abgleich")
    auftrag.refresh_from_db()
    assert auftrag.status == SessionZahlungsauftrag.UEBERGEBEN  # der eigene Beleg ist noch offen


def _anbindung_aendern(tenant: SessionTenant, *, aktiv: bool = True, **einstellungen: str) -> Anbindung:
    """Anbindung ändern wie im Formular (Kennwort leer: das gespeicherte bleibt)."""
    return anbindungen.speichern(
        zahlungsauftrag_service.mandant_ref(tenant),
        zahlungsauftrag_service.ADAPTER,
        aktiv=aktiv,
        adresse=ADRESSE,
        einstellungen={"buchungskreis": "1010", "sachkonto": "61200000", "benutzer": "MANDARI", **einstellungen},
        zugang={"passwort": ""},
    )


def test_aenderung_der_anbindung_macht_unklaren_ausgang_nicht_zur_ablehnung(stadt: Stadt, sap: Sap) -> None:
    """
    SAP hat gebucht, die Antwort war unlesbar. Ausschalten gibt die Posten nicht frei, der Auftrag wartet; System und
    Buchungskreis bleiben fest, bis die Buchung geklärt ist. Zugangsdaten und Kontierung lassen sich ändern.
    """
    anbinden(stadt.tenant)
    person = genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    sap.unklar = b"<soap-env:Envelope"
    with pytest.raises(ZustellError):
        zustellen(*auftraege())
    sap.unklar = None

    _anbindung_aendern(stadt.tenant, aktiv=False)
    with pytest.raises(ZustellError) as fehler:
        zustellen(*auftraege())
    assert (fehler.value.code, fehler.value.dauerhaft) == ("ausgeschaltet", False)
    auftrag = SessionZahlungsauftrag.objects.get()
    assert auftrag.status == SessionZahlungsauftrag.ANGEORDNET
    assert SessionAllowance.objects.get(person=person).zahlungsauftrag == auftrag
    assert Zustellung.objects.get().status == Zustellstatus.WIEDERHOLEN

    for aenderung in ({"buchungskreis": "2020"}, {"buchungskreis": "2020", "aktiv": True}):
        with pytest.raises(anbindungen.AnbindungError) as gesperrt:
            _anbindung_aendern(stadt.tenant, **aenderung)
        assert gesperrt.value.meldung == anbindungen.ZIEL_UNGEKLAERT
    _anbindung_aendern(stadt.tenant, sachkonto="61299999")  # Kontierung geht, eingeschaltet wieder
    zustellen(*auftraege())  # findet den Beleg im bisherigen Buchungskreis
    assert len(sap.buchungen) == 1
    auftrag.refresh_from_db()
    assert (auftrag.status, auftrag.belegnummer) == (SessionZahlungsauftrag.UEBERGEBEN, "1010/2026/5100000001")
    # Gebucht, aber nicht ausgezahlt: Der Abgleich sucht die Zahlung im bisherigen Buchungskreis
    with pytest.raises(anbindungen.AnbindungError):
        _anbindung_aendern(stadt.tenant, buchungskreis="2020")
    sap.ausgleichen(auftrag.referenz)
    call_command("finanzverfahren_abgleich")
    assert _anbindung_aendern(stadt.tenant, buchungskreis="2020").aktiv  # jetzt abgeschlossen


def test_geklaerter_auftrag_gibt_den_wechsel_frei(stadt: Stadt, sap: Sap) -> None:
    """Hat jemand mit Recht den Auftrag nach Prüfung in SAP abgelehnt, ist der Wechsel des Ziels wieder möglich."""
    anbinden(stadt.tenant)
    genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    sap.status = 503
    with pytest.raises(ZustellError):
        zustellen(*auftraege())
    with pytest.raises(anbindungen.AnbindungError):
        _anbindung_aendern(stadt.tenant, buchungskreis="2020")
    auftrag = SessionZahlungsauftrag.objects.get()
    antwort = api(
        stadt.sachbearbeitung[0], stadt.tenant, f.ABGELEHNT, {"payment_order": str(auftrag.pk), "code": "sap_abgelehnt"}
    )
    assert antwort.status_code == 201, antwort.content
    assert _anbindung_aendern(stadt.tenant, buchungskreis="2020").aktiv


@pytest.mark.django_db(transaction=True)
def test_zielwechsel_waehrend_eine_zustellung_beginnt(stadt: Stadt, sap: Sap) -> None:
    """
    Ein Versuch steht im Protokoll und hat die bisherige Anbindung gelesen (unter ihrer Sperre). Ein gleichzeitiger
    Wechsel des Buchungskreises wartet darauf und wird dann abgelehnt, statt die Wiederholung umzulenken.
    """
    if connection.vendor != "postgresql":
        pytest.skip("Zeilensperren prüft nur PostgreSQL (CI)")
    anbinden(stadt.tenant)
    genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    (ereignis,) = auftraege()
    adapter = ausgang.adapter(sap_s4.NAME)
    assert adapter is not None
    mandant = zahlungsauftrag_service.mandant_ref(stadt.tenant)
    gelesen: list[dict[str, Any] | None] = []

    def zustellung_beginnt() -> None:
        ausgang._versuch_beginnen(sap_s4.NAME, adapter.idempotency_key(ereignis), ereignis, mandant)
        gelesen.append(anbindungen.lesen_zum_zustellen(mandant, sap_s4.NAME))

    def wechseln() -> None:
        _anbindung_aendern(stadt.tenant, buchungskreis="2020")

    (fehler,) = _nebenlaeufig(zustellung_beginnt, wechseln)
    assert isinstance(fehler, anbindungen.AnbindungError) and fehler.meldung == anbindungen.ZIEL_UNGEKLAERT
    (daten,) = gelesen
    assert daten is not None and daten["einstellungen"]["buchungskreis"] == "1010"
    assert Anbindung.objects.get(tenant_ref=mandant).daten()["einstellungen"]["buchungskreis"] == "1010"


def test_gebucht_ohne_rueckmeldung_haelt_den_buchungskreis(stadt: Stadt, sap: Sap) -> None:
    """Zugestellt, die Rückmeldung an Session fehlt noch: Der Beleg liegt im bisherigen Buchungskreis, er bleibt fest."""
    anbinden(stadt.tenant)
    genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    zustellen(*auftraege())
    _zurueck_auf_angeordnet(SessionZahlungsauftrag.objects.get(), "gebucht")
    assert Zustellung.objects.get().status == Zustellstatus.ZUGESTELLT

    with pytest.raises(anbindungen.AnbindungError) as gesperrt:
        _anbindung_aendern(stadt.tenant, buchungskreis="2020")
    assert gesperrt.value.meldung == anbindungen.ZIEL_UNGEKLAERT
    assert not _anbindung_aendern(stadt.tenant, aktiv=False).aktiv  # Notschalter
    assert _anbindung_aendern(stadt.tenant, sachkonto="61299999").aktiv


def test_frueher_benutzter_buchungskreis_bleibt_zugeordnet(stadt: Stadt, sap: Sap) -> None:
    """Nach einem Wechsel liegen die Belege des Mandanten im bisherigen Buchungskreis; kein anderer bekommt ihn."""
    anbinden(stadt.tenant)
    genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    zustellen(*auftraege())
    sap.ausgleichen(SessionZahlungsauftrag.objects.get().referenz)
    call_command("finanzverfahren_abgleich")
    eigene = _anbindung_aendern(stadt.tenant, buchungskreis="2020")
    assert eigene.daten()["ziele"] == ["sap.example.org:443|1010"]
    assert "ziele" not in anbindungen.ansicht(eigene)

    nachbar = SessionTenant.objects.create(name="Nachbarstadt", slug="nachbarstadt")
    with pytest.raises(anbindungen.AnbindungError) as belegt:
        anbinden(nachbar)  # Buchungskreis 1010
    assert belegt.value.meldung == anbindungen.ZIEL_BELEGT
    assert anbinden(nachbar, buchungskreis="3030").aktiv
    # Ohne Zustellung bleibt nichts hängen: ein vertippter Buchungskreis ist nach dem Wechsel wieder frei
    _anbindung_aendern(nachbar, buchungskreis="3031")
    assert Anbindung.objects.get(tenant_ref=zahlungsauftrag_service.mandant_ref(nachbar)).daten()["ziele"] == []
    _anbindung_aendern(stadt.tenant, buchungskreis="3030")
    # Die Musterstadt darf zu ihrem früheren Buchungskreis zurück
    assert _anbindung_aendern(stadt.tenant, buchungskreis="1010").aktiv


@pytest.mark.parametrize(
    ("adresse", "buchungskreis"),
    [(ADRESSE, ""), ("", "1010"), ("", "")],
    ids=["ohne-buchungskreis", "ohne-adresse", "leer"],
)
def test_ausschalten_ohne_ziel_gibt_den_buchungskreis_nicht_frei(
    stadt: Stadt, sap: Sap, adresse: str, buchungskreis: str
) -> None:
    """Wer beim Ausschalten Adresse oder Buchungskreis leert, behält das benutzte Ziel; kein anderer bekommt es."""
    anbinden(stadt.tenant)
    genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    zustellen(*auftraege())

    def ausschalten() -> Anbindung:
        return anbindungen.speichern(
            zahlungsauftrag_service.mandant_ref(stadt.tenant),
            zahlungsauftrag_service.ADAPTER,
            aktiv=False,
            adresse=adresse,
            einstellungen={"buchungskreis": buchungskreis, "sachkonto": "61200000", "benutzer": "MANDARI"},
        )

    # Solange der gebuchte Beleg nicht ausgezahlt ist, nur mit stehenden Angaben (Notschalter)
    with pytest.raises(anbindungen.AnbindungError) as offen:
        ausschalten()
    assert offen.value.meldung == anbindungen.ZIEL_UNGEKLAERT
    assert not _anbindung_aendern(stadt.tenant, aktiv=False).aktiv
    _anbindung_aendern(stadt.tenant)
    sap.ausgleichen(SessionZahlungsauftrag.objects.get().referenz)
    call_command("finanzverfahren_abgleich")
    eigene = ausschalten()
    assert eigene.daten()["ziele"] == ["sap.example.org:443|1010"]
    nachbar = SessionTenant.objects.create(name="Nachbarstadt", slug="nachbarstadt")
    with pytest.raises(anbindungen.AnbindungError) as belegt:
        anbinden(nachbar)
    assert belegt.value.meldung == anbindungen.ZIEL_BELEGT


@pytest.mark.parametrize(("eigene_seite", "server_seite"), [(2, None), (100, 2)], ids=["skip", "server-next"])
def test_dublettenpruefung_liest_alle_seiten(
    stadt: Stadt, sap: Sap, monkeypatch: pytest.MonkeyPatch, eigene_seite: int, server_seite: int | None
) -> None:
    """
    Fremde Belege mit derselben Referenz füllen die ersten Seiten: Der eigene wird trotzdem gefunden, auch wenn SAP
    kürzere Seiten mit Fortsetzung (``__next``) liefert, als angefragt.
    """
    monkeypatch.setattr(sap_s4, "POSTEN_SEITE", eigene_seite)
    sap.seitengroesse = server_seite
    anbinden(stadt.tenant)
    genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    referenz = SessionZahlungsauftrag.objects.get().referenz
    for nummer in range(5):
        sap.beleg(referenz, "9999", "-30.00", f"500000000{nummer}")  # sortieren vor dem eigenen Beleg
    sap.unklar = b"<soap-env:Envelope"
    with pytest.raises(ZustellError):
        zustellen(*auftraege())
    sap.unklar = None

    zustellen(*auftraege())

    assert len(sap.buchungen) == 1
    assert SessionZahlungsauftrag.objects.get().belegnummer == "1010/2026/5100000001"
    monkeypatch.setattr(sap_s4, "POSTEN_SEITEN", 2)
    _zurueck_auf_angeordnet(SessionZahlungsauftrag.objects.get(), "gebucht")
    Zustellung.objects.all().delete()
    with pytest.raises(ZustellError) as zu_viele:
        zustellen(*auftraege())
    assert zu_viele.value.code == "zu_viele_treffer" and not zu_viele.value.dauerhaft
    assert len(sap.buchungen) == 1


def test_dublettenpruefung_folgt_der_fortsetzung_des_servers(stadt: Stadt, sap: Sap) -> None:
    """
    Ändert sich der Bestand zwischen zwei Seiten (hier fallen die schon gelesenen fremden Belege heraus), überspränge
    ``$skip`` den eigenen Beleg; die Fortsetzung des Servers setzt nach dem zuletzt gelieferten fort und findet ihn.
    """
    anbinden(stadt.tenant)
    genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    referenz = SessionZahlungsauftrag.objects.get().referenz
    sap.beleg(referenz, "9999", "-30.00", "5000000001")
    sap.beleg(referenz, "9999", "-30.00", "5000000002")
    sap.unklar = b"<soap-env:Envelope"
    with pytest.raises(ZustellError):
        zustellen(*auftraege())
    sap.unklar = None
    sap.seitengroesse = 2

    def fremde_fallen_heraus() -> None:
        sap.belege[:] = [b for b in sap.belege if not b["AccountingDocument"].startswith("50")]
        sap.nach_seite = None

    sap.nach_seite = fremde_fallen_heraus
    zustellen(*auftraege())

    assert sap.fortsetzungen == 1
    assert len(sap.buchungen) == 1
    assert SessionZahlungsauftrag.objects.get().belegnummer == "1010/2026/5100000001"


@pytest.mark.parametrize(
    "fortsetzung",
    [
        "https://andere.example.org/sap/opu/odata/sap/API_OPLACCTGDOCITEMCUBE_SRV/A_OperationalAcctgDocItemCube?$skiptoken=1",
        "/anderer/pfad?$skiptoken=1",
    ],
    ids=["anderer-rechner", "anderer-pfad"],
)
def test_fortsetzung_nur_zum_selben_dienst(stadt: Stadt, sap: Sap, fortsetzung: str) -> None:
    """Eine Fortsetzung zu einem anderen Rechner oder Pfad fragt der Adapter nicht an; er bucht auch nicht."""
    anbinden(stadt.tenant)
    genehmigt(stadt, "Rabe", kreditor="4711")
    uebergeben(stadt)
    sap.fortsetzung = fortsetzung
    with pytest.raises(ZustellError) as fehler:
        zustellen(*auftraege())
    assert (fehler.value.code, fehler.value.dauerhaft) == ("antwort_unlesbar", False)
    assert not sap.buchungen
    assert all(adresse.startswith(ADRESSE + "/sap/") for adresse in sap.adressen)
    assert not any("anderer" in adresse or "andere." in adresse for adresse in sap.adressen)


def test_posten_in_fremdwaehrung_bleiben_offen(stadt: Stadt, sap: Sap) -> None:
    anbinden(stadt.tenant)
    rabe = genehmigt(stadt, "Rabe", kreditor="4711")
    kauz = genehmigt(stadt, "Kauz", kreditor="4712")
    SessionAllowance.objects.filter(person=kauz).update(currency="CHF")

    daten = uebergeben(stadt)

    assert (daten["auftraege"], daten["posten"], daten["andere_waehrung"]) == (1, 1, 1)
    assert SessionZahlungsauftrag.objects.get().person == rabe
    posten = SessionAllowance.objects.get(person=kauz)
    assert (posten.status, posten.export_reference, posten.zahlungsauftrag) == ("approved", "", None)


def test_abgleich_mit_gescheiterter_rueckmeldung_endet_mit_fehler(
    stadt: Stadt, sap: Sap, monkeypatch: pytest.MonkeyPatch
) -> None:
    anbinden(stadt.tenant)
    rabe = genehmigt(stadt, "Rabe", kreditor="4711")
    kauz = genehmigt(stadt, "Kauz", kreditor="4712")
    uebergeben(stadt)
    zustellen(*auftraege())
    for auftrag in SessionZahlungsauftrag.objects.all():
        sap.ausgleichen(auftrag.referenz)
    gescheitert = str(SessionZahlungsauftrag.objects.get(person=rabe).pk)
    original = sap_s4.SapS4Adapter._melden

    def melden(self: Any, befehl: str, mandant: str, inhalt: dict[str, Any], schluessel: str) -> bool:
        if inhalt["payment_order"] == gescheitert:
            return False  # etwa ein Datenbankfehler in Session
        return original(self, befehl, mandant, inhalt, schluessel)

    monkeypatch.setattr(sap_s4.SapS4Adapter, "_melden", melden)
    with pytest.raises(BefehlFehler):
        call_command("finanzverfahren_abgleich")
    stand = {a.person_id: a.status for a in SessionZahlungsauftrag.objects.all()}
    assert stand == {rabe.pk: SessionZahlungsauftrag.UEBERGEBEN, kauz.pk: SessionZahlungsauftrag.AUSGEZAHLT}


# =============================================================================
# Gleichzeitige Genehmigung und Kreditoränderung (nur PostgreSQL)
# =============================================================================

FRIST = 60.0


def _blockiert(erster: int, zweiter: int) -> bool:
    """Wartet die Verbindung ``zweiter`` auf eine Sperre der Verbindung ``erster`` (Backend-PIDs)?"""
    with connection.cursor() as cursor:
        cursor.execute("SELECT %s = ANY(pg_blocking_pids(%s))", [erster, zweiter])
        zeile = cursor.fetchone()
    return bool(zeile and zeile[0])


def _pid() -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        zeile = cursor.fetchone()
    assert zeile is not None
    return int(zeile[0])


def _nebenlaeufig(erster: Any, zweiter: Any) -> list[BaseException]:
    """``erster`` läuft in einer Transaktion und hält seine Sperren, bis ``zweiter`` nachweislich darauf wartet."""
    erster_fertig = threading.Event()
    zweiter_bereit = threading.Event()
    freigeben = threading.Event()
    fehler: list[BaseException] = []
    pids: dict[str, int] = {}

    def lauf_erster() -> None:
        try:
            pids["erster"] = _pid()
            with transaction.atomic():
                erster()
                erster_fertig.set()
                freigeben.wait(FRIST)
        except BaseException as exc:  # noqa: BLE001 – im Hauptthread geprüft
            fehler.append(exc)
        finally:
            connection.close()

    def lauf_zweiter() -> None:
        try:
            pids["zweiter"] = _pid()
            zweiter_bereit.set()
            with transaction.atomic():
                zweiter()
        except BaseException as exc:  # noqa: BLE001 – im Hauptthread geprüft
            fehler.append(exc)
        finally:
            connection.close()

    t1 = threading.Thread(target=lauf_erster, name="erster")
    t2 = threading.Thread(target=lauf_zweiter, name="zweiter")
    t1.start()
    try:
        assert erster_fertig.wait(FRIST)
        t2.start()
        assert zweiter_bereit.wait(FRIST)
        ende = uhr.monotonic() + FRIST
        while not _blockiert(pids["erster"], pids["zweiter"]) and uhr.monotonic() < ende:
            uhr.sleep(0.01)
        assert _blockiert(pids["erster"], pids["zweiter"]), "Der zweite Vorgang wartet nicht auf den ersten."
    finally:
        freigeben.set()
        t1.join(FRIST)
        if t2.ident is not None:
            t2.join(FRIST)
    return fehler


def _kreditor_setzen(person: SessionPerson, kreditor: str) -> None:
    profil = SessionEntschaedigungsprofil.objects.get(person=person)
    profil.kreditornummer = kreditor
    profil.save()


def _ausstehend(stadt: Stadt, kreditor: str) -> tuple[SessionPerson, SessionAllowance]:
    person = genehmigt(stadt, "Rabe", kreditor=kreditor)
    posten = SessionAllowance.objects.get(person=person)
    SessionAllowance.objects.filter(pk=posten.pk).update(status="pending", approved_by=None, approved_at=None)
    posten.refresh_from_db()
    return person, posten


@pytest.mark.django_db(transaction=True)
def test_genehmigung_waehrend_kreditoraenderung_wartet(stadt: Stadt) -> None:
    """
    Die Kreditoränderung sperrt zuerst die ausstehenden Posten: Eine gleichzeitige Genehmigung wartet, bis die neue
    Kreditornummer festgeschrieben ist, und beruht damit auf ihr (nicht auf der überholten).
    """
    if connection.vendor != "postgresql":
        pytest.skip("Zeilensperren prüft nur PostgreSQL (CI)")
    person, posten = _ausstehend(stadt, "4711")
    ergebnis: dict[str, Any] = {}
    gesehen: list[str] = []

    def aendern() -> None:
        _kreditor_setzen(person, "4712")
        allowance_service.reset_approvals_after_account_change(
            person, stadt.sachbearbeitung[1], payee="person", nur_posten=True
        )

    def genehmigen() -> None:
        ergebnis.update(
            allowance_service.approve_allowances([SessionAllowance.objects.get(pk=posten.pk)], stadt.pruefung[1])
        )
        gesehen.append(SessionEntschaedigungsprofil.objects.get(person=person).kreditornummer)

    assert _nebenlaeufig(aendern, genehmigen) == []
    assert (ergebnis["approved"], gesehen) == (1, ["4712"])
    posten.refresh_from_db()
    assert (posten.status, posten.approved_by_id) == ("approved", stadt.pruefung[1].pk)


@pytest.mark.django_db(transaction=True)
def test_kreditoraenderung_waehrend_genehmigung_setzt_sie_zurueck(stadt: Stadt) -> None:
    """Läuft die Genehmigung schon, wartet die Kreditoränderung und setzt sie danach zurück."""
    if connection.vendor != "postgresql":
        pytest.skip("Zeilensperren prüft nur PostgreSQL (CI)")
    person, posten = _ausstehend(stadt, "4711")
    zurueckgesetzt: list[int] = []

    def genehmigen() -> None:
        allowance_service.approve_allowances([SessionAllowance.objects.get(pk=posten.pk)], stadt.sachbearbeitung[1])

    def aendern() -> None:
        _kreditor_setzen(person, "4712")
        zurueckgesetzt.append(
            allowance_service.reset_approvals_after_account_change(
                person, stadt.pruefung[1], payee="person", nur_posten=True
            )
        )

    posten.created_by = stadt.pruefung[1]
    posten.save(update_fields=["created_by"])
    assert _nebenlaeufig(genehmigen, aendern) == []
    assert zurueckgesetzt == [1]
    posten.refresh_from_db()
    assert (posten.status, posten.approved_by_id, posten.created_by_id) == ("pending", None, stadt.pruefung[1].pk)
