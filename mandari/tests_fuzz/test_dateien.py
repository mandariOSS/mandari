# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Hochgeladene und abgerufene Dateien mit Zufallsdaten (Issue #2076).

Jeder Leser hat genau eine vorgesehene Art abzulehnen (eigene Ausnahme mit Satz oder ``None``). Alles andere wäre für
die Nutzer:in ein Serverfehler.
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import date
from email import message_from_bytes, policy
from pathlib import Path
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from docx import Document
from hypothesis import given
from hypothesis import strategies as st
from zufallsdaten import json_werte, texte, veraenderte_datei, veraenderter_text

from apps.common import wordvorlage
from apps.common.csp import from_extension, parse_reports
from apps.common.wordvorlage import Platzhalter, Teil
from apps.session.services import kontoauszug, stammdaten_tabellen
from apps.session.services.vorlage_ausgabe import word_import
from apps.work.motions import import_text
from apps.work.ris import eingang
from apps.work.tasks.import_service import TaskImportError, normalize_row, parse_upload
from apps.work.termine import ics_lesen

# --- Kalender --------------------------------------------------------------------------------------------------------

TERMINE = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:1@example.org\r\nSUMMARY:Fraktion\\, Raum 2\r\n"
    "DTSTART;TZID=Europe/Berlin:20270112T180000\r\nDURATION:PT2H\r\nLOCATION:Rathaus\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n",
    "BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:2\nDTSTART;VALUE=DATE:20270112\nDTEND;VALUE=DATE:20270114\nEND:VEVENT\n"
    "END:VCALENDAR",
    "BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:3\nDTSTART:20270112T170000Z\nDTEND:20270112T190000Z\nEND:VEVENT\nEND:VCALENDAR",
)
ICS_BAUSTEINE = (
    "TZID=../../etc/passwd",
    "TZID=Europe",
    "TZID=\x00",
    "00010101T000000Z",
    "99991231T235959Z",
    "P99999999999W",
    "-PT1H",
    "RRULE:FREQ=DAILY",
    "BEGIN:VALARM\n",
    "END:VEVENT\n",
    "\n ",
    '"',
    "٢٠٢٧٠١١٢",
)


@given(text=veraenderter_text(TERMINE, ICS_BAUSTEINE))
def test_kalenderdatei(text: str) -> None:
    try:
        termin = ics_lesen.lesen(text.encode("utf-8", "surrogatepass"))
    except ics_lesen.TerminUnpassendError as grund:
        assert str(grund)
        return
    assert termin.uid and isinstance(termin.tag, date)


# --- Aufgabenimport --------------------------------------------------------------------------------------------------

AUFGABEN = (
    "Titel;Beschreibung;Fällig;Status;Labels;Zugewiesen\nAntrag prüfen;Text;31.01.2027;offen;Bau,Verkehr;a@example.org\n",
    '{"tasks": [{"id": "x", "title": "A", "labels": [{"name": "Bau"}], "checklist": [{"title": "1", "position": 0}],'
    ' "due_date": "2027-01-31", "tags": ["a"]}]}',
    '{"cards": [{"name": "K", "idList": "1", "idLabels": ["2"], "due": "2027-01-31T10:00:00Z", "checklists":'
    ' [{"checkItems": [{"name": "x", "state": "complete"}]}]}], "lists": [{"id": "1", "name": "Offen"}],'
    ' "labels": [{"id": "2", "name": "Bau"}]}',
    "<tasks><task><title>A</title><labels><label>Bau</label></labels><checklist><item completed='true'>1</item>"
    "</checklist><tags><tag>a</tag></tags></task></tasks>",
)
AUFGABEN_BAUSTEINE = (
    "null",
    "[]",
    "{}",
    "1",
    '"x"',
    "[1]",
    '"checklists": [1],',
    '"checkItems": [null],',
    '"labels": 5,',
    '"tags": {"a": 1},',
    "<!DOCTYPE a [<!ENTITY b 'c'>]>",
    "&b;",
    ";",
    '"',
    "\r",
    "x" * 140000,
    "[" * 2000,
)


def _einlesen(name: str, text: str) -> None:
    try:
        _format, zeilen = parse_upload(name, text.encode("utf-8", "surrogatepass"))
    except TaskImportError as grund:
        assert str(grund)
        return
    for zeile in zeilen:
        normalize_row(zeile, {})


@given(text=veraenderter_text(AUFGABEN, AUFGABEN_BAUSTEINE), endung=st.sampled_from(("csv", "json", "xml", "")))
def test_aufgabenimport(text: str, endung: str) -> None:
    _einlesen(f"aufgaben.{endung}", text)


AUFGABENFELDER = [
    "id",
    "title",
    "description",
    "status",
    "priority",
    "labels",
    "checklist",
    "tags",
    "due_date",
    "is_completed",
    "assigned_to",
    "visibility",
    "name",
    "desc",
    "idList",
    "idLabels",
    "due",
    "dueComplete",
    "closed",
    "checklists",
]


@given(
    art=st.sampled_from(("tasks", "cards")),
    zeilen=st.lists(
        st.one_of(json_werte(3), st.dictionaries(st.sampled_from(AUFGABENFELDER), json_werte(6), max_size=6)),
        max_size=3,
    ),
    listen=json_werte(8),
)
def test_aufgabenimport_json(art: str, zeilen: list[Any], listen: Any) -> None:
    """Gültiges JSON mit unerwarteten Werten: So kommt die Eingabe an der Prüfung des Formats vorbei."""
    daten = {art: zeilen, "lists": listen, "labels": listen}
    _einlesen("export.json", json.dumps(daten).encode("utf-8", "replace").decode("utf-8"))


# --- Word-Vorlagen ---------------------------------------------------------------------------------------------------

KATALOG = (
    Platzhalter("titel", "Titel", pflicht=True),
    Platzhalter("teil", "Teil", je_punkt=True),
    Platzhalter("top_nummer", "Nummer", je_punkt=True),
    Platzhalter("top_betreff", "Betreff", je_punkt=True, pflicht=True),
)


def _word(*absaetze: str, zellen: tuple[str, ...] = ("{top_nummer}", "{top_betreff}")) -> bytes:
    doc = Document()
    for absatz in absaetze:
        doc.add_paragraph(absatz)
    tabelle = doc.add_table(rows=2, cols=len(zellen))
    for zelle, text in zip(tabelle.rows[1].cells, zellen, strict=True):
        zelle.text = text
    ausgabe = io.BytesIO()
    doc.save(ausgabe)
    return ausgabe.getvalue()


WORDDATEI = _word("{titel}")
PUNKTE = [{"teil": "Öffentlich", "top_nummer": "1", "top_betreff": "Radweg & <Plan>"}]


def _fuellen_wenn_gueltig(datei: bytes) -> None:
    befund = wordvorlage.pruefen(datei, KATALOG)
    assert all(isinstance(satz, str) and satz for satz in befund.fehler)
    if befund.fehler:
        return
    sauber = wordvorlage.bereinigen(datei)
    teil = Teil({"titel": "Einladung"}, PUNKTE)
    ergebnis = wordvorlage.fuellen(sauber, KATALOG, (teil,), titel="Einladung", verfasser="Stadt")
    Document(io.BytesIO(ergebnis))


@given(
    datei=veraenderte_datei((WORDDATEI,), (b"PK\x03\x04", b"PK\x05\x06", b"[Content_Types].xml", b"word/document.xml"))
)
def test_wordvorlage_beschaedigt(datei: bytes) -> None:
    _fuellen_wenn_gueltig(datei)


_xml_text = st.text(st.characters(codec="utf-8", exclude_categories=("Cc", "Cs"), exclude_characters="\ufffe\uffff"))


@given(
    absaetze=st.lists(
        st.lists(
            st.one_of(
                st.sampled_from(
                    ("{titel}", "{je_top}", "{ende_top}", "{top_betreff}", "{teil}", "{", "}", "{{titel}}", "{}", "\n")
                ),
                _xml_text,
            ),
            max_size=4,
        ).map("".join),
        max_size=6,
    )
)
def test_wordvorlage_inhalt(absaetze: list[str]) -> None:
    _fuellen_wenn_gueltig(_word("{titel}", *absaetze))


TABELLEN = (
    "Name;Partei;Beginn\nErika Muster;SPD;01.11.2025\n",
    '"Name","Partei"\n"Muster, Erika","CDU"\n',
)
BLATT = (
    f'<worksheet xmlns="{stammdaten_tabellen._NS["m"]}"><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c>'
    '<c r="B1" t="inlineStr"><is><t>Partei</t></is></c></row><row r="2"><c r="A2"><v>46000</v></c>'
    '<c r="B2" t="b"><v>1</v></c></row></sheetData></worksheet>',
)


def _xlsx(blatt: str) -> bytes:
    m, r = stammdaten_tabellen._NS["m"], stammdaten_tabellen._REL_NS
    ausgabe = io.BytesIO()
    with zipfile.ZipFile(ausgabe, "w") as archiv:
        archiv.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{m}" xmlns:r="{r}"><sheets><sheet name="A" sheetId="1" r:id="r1"/></sheets></workbook>',
        )
        archiv.writestr(
            "xl/_rels/workbook.xml.rels",
            f'<Relationships xmlns="{stammdaten_tabellen._PKG_REL_NS["r"]}"><Relationship Id="r1" '
            'Target="worksheets/sheet1.xml"/></Relationships>',
        )
        archiv.writestr("xl/sharedStrings.xml", f'<sst xmlns="{m}"><si><t>Name</t></si></sst>')
        archiv.writestr("xl/worksheets/sheet1.xml", blatt.encode("utf-8", "replace"))
    return ausgabe.getvalue()


def _tabelle_lesen(ordner: Path, name: str, inhalt: bytes) -> None:
    datei = ordner / name
    datei.write_bytes(inhalt)
    try:
        tabelle = stammdaten_tabellen.read_table(datei)
    except stammdaten_tabellen.TableError as grund:
        assert str(grund)
        return
    assert all(isinstance(zelle, str) for _nummer, zeile in tabelle.rows for zelle in zeile)


@pytest.fixture(scope="module")
def ordner(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("tabellen")


@given(text=veraenderter_text(TABELLEN, AUFGABEN_BAUSTEINE))
def test_stammdaten_csv(ordner: Path, text: str) -> None:
    _tabelle_lesen(ordner, "a.csv", text.encode("utf-8", "surrogatepass"))


@given(datei=veraenderte_datei((_xlsx(BLATT[0]),), (b"PK\x03\x04", b"PK\x01\x02", b"PK\x05\x06", b"<!DOCTYPE a>")))
def test_stammdaten_xlsx_beschaedigt(ordner: Path, datei: bytes) -> None:
    _tabelle_lesen(ordner, "a.xlsx", datei)


@given(blatt=veraenderter_text(BLATT, ('r="ZZZ1"', 'r="0"', 't="s"', "<v>1e999</v>", "<v>NaN</v>", "<!DOCTYPE a>")))
def test_stammdaten_xlsx_inhalt(ordner: Path, blatt: str) -> None:
    _tabelle_lesen(ordner, "b.xlsx", _xlsx(blatt))


@given(datei=veraenderte_datei((WORDDATEI,), (b"PK\x03\x04", b"PK\x05\x06", b"word/document.xml")))
def test_wordimport(datei: bytes) -> None:
    """Unlesbar heißt ``ValueError`` mit Satz (``word_import``); eine unzulässige Datei lehnt die Prüfung vorher ab."""
    try:
        ergebnis = word_import(SimpleUploadedFile("a.docx", datei), ())
    except (ValidationError, ValueError) as grund:
        assert str(grund)
        return
    assert isinstance(ergebnis["rest"], str)


# --- Kontoauszug -----------------------------------------------------------------------------------------------------

KONTO = "DE02100100100006820101"
KONTOAUSZUEGE = tuple(
    f'<?xml version="1.0" encoding="UTF-8"?><Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.{fassung}">'
    f"<BkToCstmrStmt><Stmt><Acct><Id><IBAN>{KONTO}</IBAN></Id></Acct>{umsatz}</Stmt></BkToCstmrStmt></Document>"
    for fassung, umsatz in (
        (
            "02",
            '<Ntry><Amt Ccy="EUR">25.00</Amt><CdtDbtInd>DBIT</CdtDbtInd><Sts>BOOK</Sts><BookgDt><Dt>2026-12-03</Dt></BookgDt>'
            "<NtryDtls><TxDtls><Refs><EndToEndId>SG-2026-0004-0001</EndToEndId></Refs></TxDtls></NtryDtls></Ntry>",
        ),
        (
            "08",
            '<Ntry><Amt Ccy="EUR">55.00</Amt><CdtDbtInd>CRDT</CdtDbtInd><Sts><Cd>BOOK</Cd></Sts><ValDt><DtTm>'
            "2026-12-04T08:00:00</DtTm></ValDt><NtryDtls><Btch><PmtInfId>SG-2026-0004</PmtInfId></Btch><TxDtls><RtrInf>"
            "<Rsn><Cd>AC04</Cd></Rsn></RtrInf><RmtInf><Ustrd>SG-2026-0004-0002</Ustrd></RmtInf></TxDtls></NtryDtls></Ntry>",
        ),
    )
)
KONTOAUSZUG_BAUSTEINE = (
    "1e999",
    "NaN",
    "Infinity",
    "-0.001",
    "99999999999.99",
    "SG-٢٠٢٦-٠٠٠٤-٠٠٠١",
    "0001-01-01",
    "9999-12-31",
    "<RvslInd>true</RvslInd>",
    "<BkToCstmrAcctRpt/>",
    "<!DOCTYPE a [<!ENTITY b 'c'>]>",
    "&b;",
    "<TxDtls/>",
    'encoding="utf-7"',
)


def _kontoauszug_lesen(datei: bytes) -> None:
    try:
        auszug = kontoauszug.lesen(datei, konto=KONTO)
    except kontoauszug.KontoauszugError as grund:
        assert str(grund)
        return
    for buchung in auszug.buchungen:
        assert buchung.kennung or buchung.referenz
        assert (buchung.kennung + buchung.referenz).isascii()
        assert 0 <= buchung.betrag < 10**10 and buchung.betrag.as_tuple().exponent == -2


@given(text=veraenderter_text(KONTOAUSZUEGE, KONTOAUSZUG_BAUSTEINE))
def test_kontoauszug(text: str) -> None:
    _kontoauszug_lesen(text.encode("utf-8", "surrogatepass"))


def _gepackt(verfahren: int) -> bytes:
    ausgabe = io.BytesIO()
    with zipfile.ZipFile(ausgabe, "w", verfahren) as archiv:
        archiv.writestr("auszug.xml", KONTOAUSZUEGE[0])
    return ausgabe.getvalue()


@given(
    datei=veraenderte_datei(
        tuple(_gepackt(v) for v in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA)),
        (b"PK\x03\x04", b"PK\x01\x02", b"PK\x05\x06", b".xml"),
    )
)
def test_kontoauszug_gepackt(datei: bytes) -> None:
    _kontoauszug_lesen(datei)


# --- PDF -------------------------------------------------------------------------------------------------------------


@given(zeilen=st.lists(st.lists(texte(), max_size=8), max_size=4))
def test_absaetze_aus_zeilen(zeilen: list[list[str]]) -> None:
    absaetze = import_text.paragraphs_from_lines(zeilen)
    html = import_text.paragraphs_to_html(absaetze)
    assert html.count("<") == html.count(">")


@given(einfach=texte(400), layout=texte(400))
def test_zeilen_zusammenfuehren(einfach: str, layout: str) -> None:
    import_text.merge_layout_lines(einfach, layout)


# --- Mails -----------------------------------------------------------------------------------------------------------

MAILS = (
    b"From: Erika Muster <erika@example.org>\r\nTo: anfragen+x@example.org\r\nSubject: =?utf-8?q?Fwd=3A_Radweg?=\r\n"
    b"Authentication-Results: mx.example.org; dmarc=pass header.from=example.org\r\n"
    b"Content-Type: multipart/alternative; boundary=b\r\n\r\n--b\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n"
    b"---------- Forwarded message ---------\r\nVon: Max <max@example.org>\r\n\r\nGuten Tag, Musterstr. 12, 0251 123456\r\n"
    b"--b\r\nContent-Type: text/html\r\n\r\n<p>Guten Tag</p>\r\n--b--\r\n",
)
MAIL_BAUSTEINE = (
    b"From: <a@b>@c\r\n",
    b"From: a@b, c@d\r\n",
    b"charset=unbekannt",
    b"charset=utf-16",
    b"Content-Transfer-Encoding: base64\r\n",
    b"Content-Transfer-Encoding: uuencode\r\n",
    b"=?utf-8?b?//8=?=",
    b"=?x?y?z?=",
    b"\r\n\r\n",
    b"\x80\xff",
    b"--b\r\n",
    b"((((((",
    b'"',
    b"Content-Type: message/rfc822\r\n",
)


@given(roh=veraenderte_datei(MAILS, MAIL_BAUSTEINE))
def test_weitergeleitete_nachricht(roh: bytes) -> None:
    """Eine Nachricht, die sich nicht lesen lässt, darf den Abruf des Postfachs nicht anhalten."""
    nachricht = message_from_bytes(roh, policy=policy.default)
    absender = eingang._absender(nachricht)
    assert not absender or absender.count("@") == 1
    eingang._empfaenger(nachricht)
    eingang.echt(nachricht, absender or "a@example.org")
    assert isinstance(eingang.bereinigen(eingang._text(nachricht)), str)


# --- Meldungen des Browsers -------------------------------------------------------------------------------------------


@given(
    koerper=st.one_of(
        st.binary(max_size=200),
        json_werte(20).map(lambda wert: json.dumps(wert).encode("utf-8")),
        st.dictionaries(
            st.sampled_from(("blocked-uri", "source-file", "line-number", "blockedURL")), json_werte(3)
        ).map(lambda bericht: json.dumps({"csp-report": bericht}).encode("utf-8")),
    ),
    art=st.sampled_from(("application/csp-report", "application/reports+json", "")),
)
def test_csp_meldung(koerper: bytes, art: str) -> None:
    for meldung in parse_reports(koerper, art):
        from_extension(meldung)
        json.dumps(meldung, ensure_ascii=False).encode("utf-8")
