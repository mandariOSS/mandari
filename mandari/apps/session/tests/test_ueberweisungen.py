# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Überweisungen der SEPA-Dateien (Issue #593): „ausgezahlt“ erst nach dem Kontoauszug oder einer Bestätigung von Hand,
Rückläufer mit Grund und der Weg zurück in die Genehmigung.

Die Kontoauszüge folgen den Fassungen, die Banken liefern: camt.053.001.02 und .08, Einzelbuchung, Buchung der Datei in
einer Summe, Rückgabe mit Grund, mehrere Auszüge in einer ZIP-Datei.
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from apps.session.befehle import auszahlung
from apps.session.models import (
    SessionAuditLog,
    SessionEntschaedigungsprofil,
    SessionMonthlyAllowance,
    SessionUeberweisung,
)
from apps.session.services import allowance_service, kontoauszug, ueberweisung_service
from apps.session.tests._niederschrift import client, nutzer
from apps.session.tests.test_befehle_abrechnung import api
from apps.session.tests.test_sepa_export import DEBTOR, Kasse, _ref, _tag, _xml, kasse

pytestmark = pytest.mark.django_db

KONTO = str(DEBTOR["allowances"]["debtor_iban"])
FREMDE_IBAN = "DE75512108001245126199"


# =============================================================================
# Kontoauszug bauen
# =============================================================================


def umsatz(
    betrag: str,
    *,
    kennung: str = "",
    datei: str = "",
    eingang: bool = False,
    grund: str = "",
    tag: date | None = None,
    stand: str = "BOOK",
    fassung: str = "02",
    zweck: str = "",
) -> str:
    """Ein Umsatz: Einzelbuchung mit ``kennung`` oder Buchung der ganzen ``datei`` in einer Summe."""
    sts = f"<Sts><Cd>{stand}</Cd></Sts>" if fassung == "08" else f"<Sts>{stand}</Sts>"
    kopf = (
        f'<Ntry><Amt Ccy="EUR">{betrag}</Amt><CdtDbtInd>{"CRDT" if eingang else "DBIT"}</CdtDbtInd>{sts}'
        f"<BookgDt><Dt>{(tag or timezone.localdate()).isoformat()}</Dt></BookgDt><NtryDtls>"
    )
    if datei:
        return f"{kopf}<Btch><PmtInfId>{datei}</PmtInfId><NbOfTxs>2</NbOfTxs></Btch></NtryDtls></Ntry>"
    rueckgabe = f"<RtrInf><Rsn><Cd>{grund}</Cd></Rsn></RtrInf>" if grund else ""
    return (
        f"{kopf}<TxDtls><Refs><EndToEndId>{kennung or 'NOTPROVIDED'}</EndToEndId></Refs>"
        f'<AmtDtls><TxAmt><Amt Ccy="EUR">{betrag}</Amt></TxAmt></AmtDtls>'
        f"<RltdPties><Cdtr><Nm>Bauhof Fremd</Nm></Cdtr><CdtrAcct><Id><IBAN>{FREMDE_IBAN}</IBAN></Id></CdtrAcct></RltdPties>"
        f"<RmtInf><Ustrd>{zweck}</Ustrd></RmtInf>{rueckgabe}</TxDtls></NtryDtls></Ntry>"
    )


def auszug(*umsaetze: str, konto: str = KONTO, fassung: str = "02", art: str = "BkToCstmrStmt") -> bytes:
    bericht = "Rpt" if art == "BkToCstmrAcctRpt" else "Stmt"
    return (
        f'<?xml version="1.0" encoding="UTF-8"?><Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.{fassung}">'
        f"<{art}><GrpHdr><MsgId>1</MsgId></GrpHdr><{bericht}><Id>1</Id><Acct><Id><IBAN>{konto}</IBAN></Id></Acct>"
        f"{''.join(umsaetze)}</{bericht}></{art}></Document>"
    ).encode()


def _einlesen(k: Kasse, inhalt: bytes) -> str:
    """Kontoauszug über die Seite einlesen; die Meldungen als Text."""
    antwort = k.client.post(
        f"{k.base}/transfers/statement/",
        {"kontoauszug": SimpleUploadedFile("auszug.xml", inhalt, content_type="application/xml")},
    )
    assert antwort.status_code == 302
    return " ".join(str(m) for m in get_messages(antwort.wsgi_request))


def _stand(*objekte: Any) -> list[str]:
    for objekt in objekte:
        objekt.refresh_from_db()
    return [str(objekt.status) for objekt in objekte]


# =============================================================================
# Export und Bestätigung
# =============================================================================


def test_nach_dem_export_uebergeben_und_erst_nach_dem_kontoauszug_ausgezahlt() -> None:
    k = kasse()
    a, b = k.sitzungsgeld(k.person("Amsel"), "25.00"), k.sitzungsgeld(k.person("Buche"), "30.00")
    xml = _xml(k.export_sitzungsgeld())

    kennungen = [u.kennung for u in SessionUeberweisung.objects.order_by("position")]
    assert _tag(xml, "EndToEndId") == kennungen == [f"{_ref(1)}-0001", f"{_ref(1)}-0002"]
    assert _stand(a, b) == ["transferred", "transferred"]
    assert a.paid_at is None

    gestern = timezone.localdate() - timedelta(days=1)
    text = _einlesen(k, auszug(umsatz("25.00", kennung=kennungen[0], tag=gestern), umsatz("99.00")))
    assert "1 Überweisung als ausgezahlt bestätigt." in text
    assert _stand(a, b) == ["paid", "transferred"]
    assert a.paid_at is not None and timezone.localtime(a.paid_at).date() == gestern

    # Noch einmal eingelesen, ändert sich nichts
    text = _einlesen(k, auszug(umsatz("25.00", kennung=kennungen[0], tag=gestern)))
    assert "schon übernommen" in text
    assert _stand(a, b) == ["paid", "transferred"]


@pytest.mark.parametrize(("summe", "erwartet"), [("55.00", "paid"), ("54.00", "transferred")])
def test_datei_in_einer_summe_gebucht(summe: str, erwartet: str) -> None:
    k = kasse()
    a, b = k.sitzungsgeld(k.person("Amsel"), "25.00"), k.sitzungsgeld(k.person("Buche"), "30.00")
    k.export_sitzungsgeld()
    text = _einlesen(k, auszug(umsatz(summe, datei=_ref(1))))
    assert _stand(a, b) == [erwartet, erwartet]
    assert ("passt nicht" in text) == (erwartet == "transferred")


def test_falscher_betrag_und_unbekannte_kennung_aendern_nichts() -> None:
    k = kasse()
    a = k.sitzungsgeld(k.person("Amsel"), "25.00")
    k.export_sitzungsgeld()
    text = _einlesen(k, auszug(umsatz("24.00", kennung=f"{_ref(1)}-0001"), umsatz("10.00", kennung=f"{_ref(7)}-0001")))
    assert f"nichts geändert: {_ref(1)}-0001." in text
    assert f"{_ref(7)}-0001" in text
    assert _stand(a) == ["transferred"]


def test_bestaetigung_von_hand() -> None:
    k = kasse()
    a, b = k.sitzungsgeld(k.person("Amsel")), k.sitzungsgeld(k.person("Buche"))
    k.export_sitzungsgeld()
    morgen = (timezone.localdate() + timedelta(days=1)).isoformat()
    url, heute = f"{k.base}/transfers/confirm/", timezone.localdate().isoformat()
    k.client.post(url, {"reference": _ref(1), "paid_on": morgen})
    assert _stand(a, b) == ["transferred", "transferred"], "nicht in der Zukunft"
    k.client.post(url, {"reference": _ref(1), "paid_on": heute})
    assert _stand(a, b) == ["paid", "paid"]
    antwort = k.client.post(url, {"reference": _ref(1), "paid_on": heute})
    assert auszahlung.NICHTS_OFFEN in [str(m) for m in get_messages(antwort.wsgi_request)]


# =============================================================================
# Rückläufer
# =============================================================================


def test_ruecklaeufer_mit_neuem_konto_kommt_in_die_naechste_datei() -> None:
    k = kasse()
    person = k.person("Amsel")
    a, b = k.sitzungsgeld(person, "25.00"), k.sitzungsgeld(k.person("Buche"), "30.00")
    k.export_sitzungsgeld()
    kennung = f"{_ref(1)}-0001"
    kontoauszuege = auszug(umsatz("25.00", kennung=kennung, eingang=True, grund="AC04"), umsatz("55.00", datei=_ref(1)))
    text = _einlesen(k, kontoauszuege)
    assert "2 Überweisungen als ausgezahlt bestätigt." in text and "1 Überweisung zurückgekommen." in text
    assert _stand(a, b) == ["returned", "paid"]
    ueberweisung = SessionUeberweisung.objects.get(position=1)
    assert (ueberweisung.status, ueberweisung.fehlercode) == ("zurueck", "konto_aufgeloest")
    seite = k.client.get(f"{k.base}/transfers/").content.decode()
    assert "Konto aufgelöst" in seite and "Noch einmal auszahlen" in seite

    allowance_service.reset_approvals_after_account_change(person)
    assert _stand(a) == ["pending"]
    assert a.export_reference == ""
    a.status = "approved"
    a.save()
    assert _tag(_xml(k.export_sitzungsgeld()), "EndToEndId") == [f"{_ref(2)}-0001"]
    # Der alte Auszug, noch einmal eingelesen, trifft nur die alte Überweisung
    _einlesen(k, kontoauszuege)
    assert _stand(a) == ["transferred"]
    assert "Noch einmal auszahlen" not in k.client.get(f"{k.base}/transfers/").content.decode()


def test_ruecklaeufer_ohne_neues_konto_braucht_eine_neue_genehmigung() -> None:
    k = kasse()
    a = k.sitzungsgeld(k.person("Amsel"))
    k.export_sitzungsgeld()
    u = SessionUeberweisung.objects.get()
    k.client.post(
        f"{k.base}/transfers/{u.pk}/return/",
        {"returned_on": timezone.localdate().isoformat(), "code": "konto_gesperrt"},
    )
    assert _stand(a, u) == ["returned", "zurueck"]
    k.client.post(f"{k.base}/transfers/{u.pk}/reissue/")
    assert _stand(a, u) == ["pending", "zurueck"]
    assert (a.export_reference, a.approved_by_id) == ("", None)
    # Vier-Augen-Prinzip: Wer die neue Auszahlung veranlasst, genehmigt sie nicht selbst
    tag = k.heute.isoformat()
    k.client.post(f"{k.base}/approve/", {"from": tag, "to": tag})
    assert _stand(a) == ["pending"]
    client(nutzer(k.tenant, "zweite", "manage_allowances")).post(f"{k.base}/approve/", {"from": tag, "to": tag})
    assert _stand(a) == ["approved"]
    antwort = k.client.post(f"{k.base}/transfers/{u.pk}/reissue/")
    assert auszahlung.KEIN_RUECKLAEUFER in [str(m) for m in get_messages(antwort.wsgi_request)]


def test_monatspauschale_bestaetigt_und_zurueckgekommen() -> None:
    k = kasse()
    person = k.person("Amsel")
    p = k.pauschale(person)
    k.export_pauschalen()
    kennung = f"{_ref(1)}-0001"
    assert _stand(p) == ["transferred"]
    _einlesen(k, auszug(umsatz("322.50", kennung=kennung)))
    assert _stand(p) == ["paid"]
    _einlesen(k, auszug(umsatz("322.50", kennung=kennung, eingang=True, grund="MD07")))
    assert _stand(p) == ["returned"]
    allowance_service.reset_approvals_after_account_change(person)
    assert _stand(p) == ["pending"]
    assert SessionMonthlyAllowance.objects.get().export_reference == ""


def test_person_und_arbeitgeber_sind_zwei_ueberweisungen() -> None:
    k = kasse()
    person = k.person("Amsel")
    SessionEntschaedigungsprofil.objects.create(
        tenant=k.tenant, person=person, arbeitgeber_name="Werk", arbeitgeber_iban=FREMDE_IBAN
    )
    selbst = k.sitzungsgeld(person, "25.00")
    ausfall = k.sitzungsgeld(person, "80.00", kind="verdienstausfall", zahlungsempfaenger="arbeitgeber")
    k.export_sitzungsgeld()
    nummer = SessionUeberweisung.objects.get(zahlungsempfaenger="arbeitgeber").kennung
    _einlesen(k, auszug(umsatz("80.00", kennung=nummer)))
    assert _stand(selbst, ausfall) == ["transferred", "paid"]


# =============================================================================
# Kontoauszug lesen
# =============================================================================


def test_nur_eigene_endgueltige_buchungen_werden_gelesen() -> None:
    eigene, vorgemerkt = f"{_ref(1)}-0001", f"{_ref(1)}-0002"
    gelesen = kontoauszug.lesen(
        auszug(
            umsatz("25.00", kennung=eigene, fassung="08"),
            umsatz("30.00", kennung=vorgemerkt, stand="PDNG", fassung="08"),
            umsatz("1200.00", zweck="Rechnung 4711"),
            umsatz("12.00", eingang=True, grund="AM04", zweck=f"RETOURE {_ref(1)}-0003 VON"),
            fassung="08",
        ),
        konto=f"{KONTO[:4]} {KONTO[4:]}",
    )
    assert [(b.kennung, b.eingang, b.code) for b in gelesen.buchungen] == [
        (eigene, False, ""),
        (f"{_ref(1)}-0003", True, "sonstiger_grund"),
    ]
    assert gelesen.andere == 2
    assert gelesen.buchungen[0].betrag == Decimal("25.00")


def test_zip_mit_mehreren_auszuegen() -> None:
    puffer = io.BytesIO()
    with zipfile.ZipFile(puffer, "w") as archiv:
        archiv.writestr("a.xml", auszug(umsatz("25.00", kennung=f"{_ref(1)}-0001")))
        archiv.writestr("b.xml", auszug(umsatz("30.00", kennung=f"{_ref(1)}-0002"), konto=FREMDE_IBAN))
        archiv.writestr("liesmich.txt", "kein Auszug")
    assert [b.kennung for b in kontoauszug.lesen(puffer.getvalue(), konto=KONTO).buchungen] == [f"{_ref(1)}-0001"]


def _beschaedigtes_zip() -> bytes:
    puffer = io.BytesIO()
    with zipfile.ZipFile(puffer, "w", zipfile.ZIP_DEFLATED) as archiv:
        archiv.writestr("a.xml", auszug(umsatz("25.00", kennung=f"{_ref(1)}-0001")))
    inhalt = bytearray(puffer.getvalue())
    inhalt[40:80] = b"\xff" * 40
    return bytes(inhalt)


@pytest.mark.parametrize("betrag", ["9" * 400, "1e999", "NaN", "10000000000.00"])
def test_unmoeglicher_betrag_zaehlt_als_fremde_buchung(betrag: str) -> None:
    gelesen = kontoauszug.lesen(auszug(umsatz(betrag, kennung=f"{_ref(1)}-0001")), konto=KONTO)
    assert (gelesen.buchungen, gelesen.andere) == ([], 1)


BOMBE = b'<?xml version="1.0"?><!DOCTYPE d [<!ENTITY a "aaaa">]><Document><BkToCstmrStmt>&a;</BkToCstmrStmt></Document>'


@pytest.mark.parametrize(
    ("inhalt", "meldung"),
    [
        (lambda: b"kein XML", kontoauszug.NICHT_LESBAR),
        (lambda: b"PK\x03\x04kaputt", kontoauszug.NICHT_LESBAR),
        (_beschaedigtes_zip, kontoauszug.NICHT_LESBAR),
        (lambda: b"<Document><CstmrCdtTrfInitn/></Document>", kontoauszug.NICHT_LESBAR),
        (lambda: BOMBE, kontoauszug.NICHT_LESBAR),
        (lambda: auszug(umsatz("1.00"), art="BkToCstmrAcctRpt"), kontoauszug.TAGESUMSAETZE),
        (lambda: auszug(umsatz("1.00"), konto=FREMDE_IBAN), kontoauszug.ANDERES_KONTO),
        (lambda: b" " * (kontoauszug.MAX_BYTES + 1), "Die Kontoauszugsdatei darf höchstens 10 MB groß sein."),
    ],
    ids=["text", "zip", "zip_inhalt", "pain", "entitaet", "camt052", "konto", "gross"],
)
def test_unbrauchbare_dateien_nennen_den_grund(inhalt: Any, meldung: str) -> None:
    assert _einlesen(kasse(), inhalt()) == meldung


def test_fremde_zahlungen_stehen_nirgends() -> None:
    """Datensparsam: Namen und Bankverbindungen fremder Zahlungen gelangen weder in Meldungen noch ins Protokoll."""
    k = kasse()
    k.sitzungsgeld(k.person("Amsel"))
    k.export_sitzungsgeld()
    text = _einlesen(k, auszug(umsatz("25.00", kennung=f"{_ref(1)}-0001"), umsatz("70.00", zweck="Geheime Zahlung")))
    protokoll = json.dumps(list(SessionAuditLog.objects.values_list("changes", flat=True)), default=str)
    for inhalt in ("Bauhof Fremd", FREMDE_IBAN, "Geheime Zahlung"):
        assert inhalt not in text and inhalt not in protokoll


# =============================================================================
# Rechte, Mandanten, Schnittstelle
# =============================================================================


def test_nur_mit_recht_und_im_eigenen_mandanten() -> None:
    k, fremd = kasse(), kasse("fremd")
    a = k.sitzungsgeld(k.person("Amsel"))
    k.export_sitzungsgeld()
    u = SessionUeberweisung.objects.get()
    ohne = client(nutzer(k.tenant, "ohne", "view_meetings"))
    heute = timezone.localdate().isoformat()
    assert ohne.get(f"{k.base}/transfers/").status_code in (302, 403)
    ohne.post(f"{k.base}/transfers/confirm/", {"reference": _ref(1), "paid_on": heute})
    # Gleiche Referenz in einem anderen Mandanten: Weder Auszug noch Kennung treffen fremde Überweisungen
    _einlesen(fremd, auszug(umsatz("25.00", kennung=u.kennung)))
    antwort = fremd.client.post(
        f"{fremd.base}/transfers/{u.pk}/return/", {"returned_on": heute, "code": "konto_gesperrt"}
    )
    assert auszahlung.UEBERWEISUNG_UNBEKANNT in [str(m) for m in get_messages(antwort.wsgi_request)]
    assert _stand(a, u) == ["transferred", "uebergeben"]
    assert u.kennung not in fremd.client.get(f"{fremd.base}/transfers/").content.decode()


def test_schnittstelle_meldet_buchungen() -> None:
    k = kasse()
    a = k.sitzungsgeld(k.person("Amsel"))
    k.export_sitzungsgeld()
    konto = nutzer(k.tenant, "finanzverfahren", "manage_allowances", "access_api").user
    buchung = {"booked_on": timezone.localdate().isoformat(), "amount": "25.00", "direction": "debit"}

    def senden(**angaben: str) -> Any:
        return api(konto, k.tenant, auszahlung.KONTOAUSZUG, {"bookings": [buchung | angaben]})

    assert senden().status_code == 422
    antwort = senden(end_to_end_id=f"{_ref(1)}-0001")
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"]["ausgezahlt"] == 1
    assert _stand(a) == ["paid"]


def test_seite_zeigt_dateien_mit_wenigen_abfragen(django_assert_max_num_queries: Any) -> None:
    k = kasse()
    assert "Noch keine SEPA-Datei" in k.client.get(f"{k.base}/transfers/").content.decode()
    for name in ("Amsel", "Buche", "Dohle"):
        k.sitzungsgeld(k.person(name))
        k.export_sitzungsgeld()
    assert ueberweisung_service.dateien(k.tenant).count() == 3
    with django_assert_max_num_queries(40):
        seite = k.client.get(f"{k.base}/transfers/").content.decode()
    assert seite.count('data-testid="sepa-datei"') == 3
    assert "3 SEPA-Dateien warten auf die Bestätigung" in seite
