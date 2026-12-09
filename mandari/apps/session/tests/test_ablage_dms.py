# SPDX-License-Identifier: AGPL-3.0-or-later
"""
DMS-Anbindung über die Datendrehscheibe (Issue #154, Paket 5b; ADR 20261209, Teil C).

Abschluss → Übergabe (eingefrorene Dokumente, Schreibschutz) → Ereignis → Ausgangsadapter (CMIS 1.1 Browser Binding,
xdomea 4.0.0 über WebDAV, Datei mit Metadaten-XML über WebDAV) → Rückmeldung als Befehl. Das DMS ist mit
``httpx.MockTransport`` nachgebildet (ein CMIS-Repository mit Ordnern und Dokumenten, ein WebDAV-Server mit Ordnern und
Dateien). Dazu die Abfragen nur für die Adapter, die Rückmeldungen über die Schnittstelle (Abholen), der Feed mit
zwölf Monaten Aufbewahrung, die Oberfläche und das Aussonderungspaket.
"""

from __future__ import annotations

import email
import email.policy
import io
import uuid
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, quote, unquote
from xml.etree import ElementTree

import httpx
import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.utils import timezone

from apps.events.models import Event, IdempotencyKey
from apps.events.registry import Delivery
from apps.session import audit as session_audit
from apps.session.ablage import aenderungen, akten, einstellungen, uebergabe
from apps.session.befehle import dms
from apps.session.models import (
    FUEHRT_DMS,
    FUEHRT_MANDARI,
    IN_UEBERGABE,
    SessionAblageAenderung,
    SessionAblageUebergabe,
    SessionAgendaItem,
    SessionAuditLog,
    SessionFile,
    SessionFileBlob,
    SessionInvitationDispatch,
    SessionInvitationRecipient,
    SessionMeeting,
    SessionOrganization,
    SessionPaper,
    SessionPerson,
    SessionProtocol,
    SessionTenant,
)
from apps.session.rechte.pruefung import zugriff_fuer
from apps.session.rueckfall import ablage_uebergaben
from apps.session.services import file_version_service, invitation_service, protocol_service, resolution_service
from apps.session.views import ablage as ablage_views
from hub.abfragen import Datei, abfragen
from hub.adapters import anbindungen, ausgang, verbindung
from hub.adapters.ausgang import ZustellError
from hub.adapters.dms import cmis, datei, gemeinsam, webdav, xdomea, xdomea_paket
from hub.adapters.models import Zustellstatus, Zustellung
from hub.api import changes
from hub.commands import CommandError
from hub.commands.clients import InProcessClient
from hub.commands.types import Command

from .befehle_hilfen import angemeldet, api, formular, konto, pruefe_ablehnungen, pruefe_freigabe

pytestmark = pytest.mark.django_db

BASIS = "https://dms.example.org"
KENNWORT = "geheimes-dms-kennwort"
ADAPTER = {"cmis": cmis.NAME, "xdomea": xdomea.NAME, "datei": datei.NAME}
ADRESSE = {"cmis": f"{BASIS}/cmis/browser", "xdomea": f"{BASIS}/webdav", "datei": f"{BASIS}/webdav"}
WURZEL = "/cmis/browser/repo/root"
VERWALTUNG: dict[str, bool] = {
    "can_manage_settings": True,
    "can_edit_papers": True,
    "can_edit_meetings": True,
    "can_view_non_public_papers": True,
    "can_view_non_public_meetings": True,
}
ALLE = [
    (dms.EINRICHTEN, dms.einrichten),
    (dms.PRUEFEN, dms.pruefen),
    (dms.UEBERGEBEN, dms.uebergeben),
    (dms.BESTAETIGEN, dms.bestaetigen),
    (dms.ABLEHNEN, dms.ablehnen),
]


@pytest.fixture(autouse=True)
def _umgebung(settings: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    settings.MEDIA_ROOT = str(tmp_path)
    settings.ADAPTER_ERLAUBTE_HOSTS = ["dms.example.org"]
    cache.clear()
    # Eingefrorene Dokumente: die vorhandenen Erzeuger, hier ohne Rendern
    monkeypatch.setattr(protocol_service, "build_protocol_pdf", lambda *a, **k: b"%PDF-1.7 Niederschrift")
    monkeypatch.setattr(invitation_service, "build_agenda_pdf", lambda *a, **k: b"%PDF-1.7 Einladung")
    monkeypatch.setattr(resolution_service, "build_extract_pdf", lambda *a, **k: b"%PDF-1.7 Beschlussauszug")
    yield
    cache.clear()


# =============================================================================
# Nachgebildetes DMS
# =============================================================================


def _formular(request: httpx.Request) -> dict[str, Any]:
    """Felder eines Formulars (urlencoded oder multipart); Dateien als Bytes."""
    typ = request.headers.get("content-type", "")
    inhalt = request.content
    if not typ.startswith("multipart/"):
        return {schluessel: werte[0] for schluessel, werte in parse_qs(inhalt.decode()).items()}
    nachricht = email.message_from_bytes(
        b"Content-Type: " + typ.encode() + b"\r\n\r\n" + inhalt, policy=email.policy.HTTP
    )
    felder: dict[str, Any] = {}
    for teil in nachricht.iter_parts():
        name = str(teil.get_param("name", header="content-disposition"))
        daten = cast(bytes, teil.get_payload(decode=True))
        felder[name] = daten if teil.get_filename() else daten.decode()
    return felder


class Cmis:
    """CMIS-Repository ``repo``: Ordner nach Pfad, Dokumente mit Marke in ``cmis:description``."""

    def __init__(self) -> None:
        self.ordner: dict[str, str] = {"": "root", "Ratsinformation": "f-rats"}
        self.dokumente: dict[str, dict[str, Any]] = {}
        self.aktionen: list[str] = []
        self.anmeldungen: list[str] = []
        #: fester HTTP-Status für jede Anfrage (Ausfall, Anmeldung abgelehnt)
        self.status: int | None = None
        #: ``rootFolderUrl`` im Dienstdokument
        self.wurzel = BASIS + WURZEL
        #: Vorsatz neuer Dokumentkennungen (etwa eine zu lange ``objectId``)
        self.vorsatz = ""

    @staticmethod
    def _objekt(kennung: str, **weitere: str) -> dict[str, Any]:
        return {"succinctProperties": {"cmis:objectId": kennung, **weitere}}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.anmeldungen.append(request.headers.get("authorization", ""))
        if self.status is not None:
            return httpx.Response(self.status)
        pfad = unquote(request.url.path)
        if pfad == "/cmis/browser":
            return httpx.Response(200, json={"repo": {"repositoryId": "repo", "rootFolderUrl": self.wurzel}})
        if not pfad.startswith(WURZEL):
            return httpx.Response(404)
        parameter = dict(request.url.params)
        kennung = parameter.get("objectId")
        if request.method == "GET" and kennung is not None:
            if parameter.get("cmisselector") == "children":
                kinder = [
                    {"object": self._objekt(k, **{"cmis:description": d["marke"]})}
                    for k, d in self.dokumente.items()
                    if d["ordner"] == kennung
                ]
                return httpx.Response(200, json={"objects": kinder, "hasMoreItems": False})
            if kennung in self.ordner.values() or kennung in self.dokumente:
                return httpx.Response(200, json=self._objekt(kennung))
            return httpx.Response(404)
        if request.method == "GET":
            rel = pfad[len(WURZEL) :].strip("/")
            return (
                httpx.Response(200, json=self._objekt(self.ordner[rel])) if rel in self.ordner else httpx.Response(404)
            )
        felder = _formular(request)
        eigenschaften = {
            felder[f"propertyId[{n}]"]: felder[f"propertyValue[{n}]"] for n in range(3) if f"propertyId[{n}]" in felder
        }
        self.aktionen.append(felder["cmisaction"])
        if felder["cmisaction"] == "createFolder":
            eltern = next(p for p, k in self.ordner.items() if k == kennung)
            neu = f"f-{len(self.ordner)}"
            self.ordner[f"{eltern}/{eigenschaften['cmis:name']}".strip("/")] = neu
            return httpx.Response(201, json=self._objekt(neu))
        neu = f"{self.vorsatz}d-{len(self.dokumente) + 1}"
        self.dokumente[neu] = {
            "ordner": kennung,
            "name": eigenschaften["cmis:name"],
            "marke": eigenschaften["cmis:description"],
            "inhalt": felder["content"],
        }
        return httpx.Response(201, json=self._objekt(neu))


class Webdav:
    """WebDAV-Server unter ``/webdav`` mit dem Ordner ``Ratsinformation``."""

    def __init__(self) -> None:
        self.ordner: set[str] = {"/webdav", "/webdav/Ratsinformation"}
        self.dateien: dict[str, bytes] = {}
        self.puts: list[str] = []
        self.anmeldungen: list[str] = []
        self.status: int | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.anmeldungen.append(request.headers.get("authorization", ""))
        if self.status is not None:
            return httpx.Response(self.status)
        pfad = unquote(request.url.path).rstrip("/")
        eltern = pfad.rsplit("/", 1)[0]
        if request.method == "PROPFIND":
            return httpx.Response(207 if pfad in self.ordner else 404)
        if request.method == "MKCOL":
            if pfad in self.ordner:
                return httpx.Response(405)
            if eltern not in self.ordner:
                return httpx.Response(409)
            self.ordner.add(pfad)
            return httpx.Response(201)
        if request.method == "PUT":
            if eltern not in self.ordner:
                return httpx.Response(409)
            self.dateien[pfad] = request.content
            self.puts.append(pfad)
            return httpx.Response(201)
        return httpx.Response(405)


@dataclass
class Netz:
    cmis: Cmis
    webdav: Webdav


@pytest.fixture
def netz(monkeypatch: pytest.MonkeyPatch) -> Netz:
    nachbildung = Netz(Cmis(), Webdav())

    def weiche(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/cmis"):
            return nachbildung.cmis(request)
        return nachbildung.webdav(request)

    original = verbindung.client
    monkeypatch.setattr(
        verbindung,
        "client",
        lambda adresse, **kwargs: original(adresse, transport=httpx.MockTransport(weiche), **kwargs),
    )
    return nachbildung


# =============================================================================
# Musterstadt
# =============================================================================


class Welt:
    def __init__(self) -> None:
        self.tenant = SessionTenant.objects.create(
            name="Stadt Musterstadt", slug="musterstadt", session_new_design=True
        )
        self.fremd = SessionTenant.objects.create(name="Stadt Fremdstadt", slug="fremdstadt")
        self.gremium = SessionOrganization.objects.create(tenant=self.tenant, name="Bauausschuss")
        self.vorlage = SessionPaper.objects.create(
            tenant=self.tenant,
            name="Radweg Hauptstraße",
            reference="V/2026/001",
            paper_type="proposal",
            main_organization=self.gremium,
            status="approved",
        )
        self.sitzung = SessionMeeting.objects.create(
            tenant=self.tenant, name="Bauausschuss", organization=self.gremium, start=timezone.now(), is_public=True
        )
        self.verwaltung = konto(self.tenant, **VERWALTUNG)

    @property
    def mandant(self) -> str:
        return uebergabe.mandant_ref(self.tenant.pk)

    def einstellen(self, ziel: str, **zeitpunkte: str) -> None:
        einstellungen.speichern(self.tenant, {"ziel": ziel, **zeitpunkte})

    def anbinden(self, ziel: str, **werte: str) -> Any:
        return anbindungen.speichern(
            self.mandant,
            ADAPTER[ziel],
            aktiv=True,
            adresse=ADRESSE[ziel],
            einstellungen={"benutzer": "mandari", "ordner": "Ratsinformation", **werte},
            zugang={"passwort": KENNWORT},
        )

    def anlage(self, name: str = "gutachten.pdf", inhalt: bytes = b"%PDF-1.7 Gutachten", **ziel: Any) -> SessionFile:
        datei = SessionFile(
            tenant=self.tenant,
            name=name,
            mime_type="application/pdf",
            is_public=True,
            **(ziel or {"paper": self.vorlage}),
        )
        file_version_service.attach_upload(
            datei, SimpleUploadedFile(name, inhalt, content_type="application/pdf"), user=None
        )
        return datei

    def akte(self, objekt: Any) -> Any:
        return akten.anlegen_fuer(objekt)

    def url(self, pfad: str) -> str:
        return f"/session/{self.tenant.slug}{pfad}"


@pytest.fixture
def welt() -> Welt:
    return Welt()


def ereignisse() -> list[Event]:
    return list(Event.objects.filter(type=uebergabe.EREIGNIS).order_by("id"))


def zustellen(ziel: str, *auswahl: Event) -> None:
    adapter = ausgang.adapter(ADAPTER[ziel])
    assert adapter is not None
    adapter.verarbeiten(list(auswahl) or ereignisse(), Delivery(subscription=adapter.abonnement, shadow=False))


def system(befehl: str, welt: Welt, inhalt: dict[str, Any], *, akteur: str = "system:adapter.dms.cmis") -> Any:
    return InProcessClient().send(
        Command(
            name=befehl,
            body=inhalt,
            idempotency_key=str(uuid.uuid4()),
            tenant_ref=welt.mandant,
            actor_ref=akteur,
        )
    )


def _fehler(aufruf: Any) -> CommandError:
    with pytest.raises(CommandError) as fehler:
        aufruf()
    return fehler.value


def _ohne_inhalte(*werte: Any) -> str:
    """Alle Spalten der Zustellungen als Text (für „keine Inhalte im Protokoll“)."""
    return " ".join(str(wert) for zeile in Zustellung.objects.values() for wert in zeile.values()) + " ".join(
        str(wert) for wert in werte
    )


# =============================================================================
# Freigabe und gemeinsame Ablehnungen der Befehle
# =============================================================================


@pytest.mark.parametrize(("name", "fachfunktion"), ALLE)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: Any) -> None:
    pruefe_freigabe(name, fachfunktion)


@pytest.mark.parametrize("name", [name for name, _ in ALLE])
def test_ablehnungen_jedes_befehls(welt: Welt, name: str) -> None:
    pruefe_ablehnungen(welt.tenant, welt.fremd, name, is_admin=True)


# =============================================================================
# CMIS: Ablage, Rückmeldung, Doppelzustellung
# =============================================================================


def test_cmis_ablage_mit_rueckmeldung_und_schreibschutz(welt: Welt, netz: Netz) -> None:
    welt.einstellen("cmis")
    welt.anbinden("cmis", oeffnen="https://dms.example.org/dokument/{id}")
    gutachten = welt.anlage()
    karte = welt.anlage("karte.pdf", b"%PDF-1.7 Karte")
    akte = welt.akte(welt.vorlage)

    (neu,) = uebergabe.vorlage_freigegeben(welt.vorlage)
    assert (neu.akte_id, neu.anlass, neu.status, neu.ziel) == (akte.pk, "freigabe", "laeuft", "cmis")
    assert {d["file"] for d in neu.dokumente} == {str(gutachten.pk), str(karte.pk)}
    assert set(SessionFile.objects.values_list("fuehrung", flat=True)) == {IN_UEBERGABE}
    (ereignis,) = ereignisse()
    assert ereignis.payload == {"transfer": str(neu.pk), "record": str(akte.pk), "target": "cmis"}
    assert "Radweg" not in str(ereignis.payload)

    zustellen("cmis")

    neu.refresh_from_db()
    akte.refresh_from_db()
    ordner = netz.cmis.ordner["Ratsinformation/V 2026 001 Radweg Hauptstraße [" + str(akte.pk)[:8] + "]"]
    assert (neu.status, neu.dms_kennung, akte.dms_kennung) == ("uebergeben", ordner, ordner)
    assert sorted(d["inhalt"] for d in netz.cmis.dokumente.values()) == [b"%PDF-1.7 Gutachten", b"%PDF-1.7 Karte"]
    assert {d["marke"] for d in netz.cmis.dokumente.values()} == {
        f"mandari:{gutachten.pk}:1",
        f"mandari:{karte.pk}:1",
    }
    gutachten.refresh_from_db()
    assert gutachten.fuehrung == FUEHRT_DMS and gutachten.dms_kennung in netz.cmis.dokumente
    assert gutachten.dms_link == f"https://dms.example.org/dokument/{gutachten.dms_kennung}"
    assert netz.cmis.anmeldungen and all(a.startswith("Basic ") for a in netz.cmis.anmeldungen)

    zeile = Zustellung.objects.get(adapter=cmis.NAME)
    assert (zeile.status, zeile.referenz) == (Zustellstatus.ZUGESTELLT, ordner)
    protokoll = _ohne_inhalte()
    assert "Gutachten" not in protokoll and "gutachten" not in protokoll and KENNWORT not in protokoll

    # Nach der Rückmeldung läuft für die Akte keine Übergabe mehr
    assert uebergabe.laufende([akte.pk]) == {}


def test_cmis_doppelte_zustellung_legt_einmal_ab(welt: Welt, netz: Netz) -> None:
    """Nachgespielt oder nach einem Ausfall zwischen Ablage und Rückmeldung: kein zweites Dokument im DMS."""
    welt.einstellen("cmis")
    welt.anbinden("cmis")
    gutachten = welt.anlage()
    (neu,) = uebergabe.vorlage_freigegeben(welt.vorlage)
    (ereignis,) = ereignisse()
    zustellen("cmis", ereignis)
    zustellen("cmis", ereignis)
    assert netz.cmis.aktionen == ["createFolder", "createDocument"]

    # Ausfall nach der Ablage: Protokoll, Stand und Rückmeldung fehlen, das Dokument liegt im DMS
    Zustellung.objects.all().delete()
    IdempotencyKey.objects.filter(key__startswith=str(neu.pk)).delete()
    _ausfall_nach_der_ablage()
    zustellen("cmis", ereignis)
    assert netz.cmis.aktionen == ["createFolder", "createDocument"]
    gutachten.refresh_from_db()
    assert (gutachten.fuehrung, gutachten.dms_kennung) == (FUEHRT_DMS, "d-1")


def _ausfall_nach_der_ablage() -> None:
    """Stand vor der Rückmeldung wiederherstellen (verschlüsselte Felder über ``save``, nicht ``update``)."""
    for eintrag in SessionAblageUebergabe.objects.all():
        eintrag.status, eintrag.abgeschlossen_am, eintrag.dms_kennung = "laeuft", None, ""
        eintrag.save(update_fields=["status", "abgeschlossen_am", "dms_kennung"])
    for anlage in SessionFile.objects.all():
        anlage.fuehrung, anlage.dms_kennung = IN_UEBERGABE, ""
        anlage.save(update_fields=["fuehrung", "dms_kennung"])


def test_cmis_neue_fassung_kommt_dazu(welt: Welt, netz: Netz) -> None:
    welt.einstellen("cmis")
    welt.anbinden("cmis")
    gutachten = welt.anlage()
    uebergabe.vorlage_freigegeben(welt.vorlage)
    zustellen("cmis")
    akte = welt.akte(welt.vorlage)

    file_version_service.replace_content(
        gutachten,
        SimpleUploadedFile("gutachten.pdf", b"%PDF-1.7 Neu", content_type="application/pdf"),
        user=None,
        mime_type="application/pdf",
        text_content="",
    )
    from apps.session.ablage import fuehrung

    fuehrung.neue_fassung(gutachten)
    zweite = uebergabe.von_hand(akte)
    zustellen("cmis")
    zweite.refresh_from_db()
    assert zweite.status == "uebergeben"
    # derselbe Ordner der Akte (über ihre Kennung), daneben die zweite Fassung
    assert netz.cmis.aktionen == ["createFolder", "createDocument", "createDocument"]
    assert {d["marke"] for d in netz.cmis.dokumente.values()} == {
        f"mandari:{gutachten.pk}:1",
        f"mandari:{gutachten.pk}:2",
    }


# =============================================================================
# xdomea 0401 über WebDAV
# =============================================================================


def test_xdomea_abgabe_als_paket(welt: Welt, netz: Netz) -> None:
    welt.einstellen("xdomea")
    welt.anbinden("xdomea", empfaenger="Stadtarchiv DMS")
    gutachten = welt.anlage()
    (neu,) = uebergabe.vorlage_freigegeben(welt.vorlage)

    zustellen("xdomea")

    (pfad,) = netz.webdav.puts
    assert pfad == f"/webdav/Ratsinformation/{neu.pk}_Abgabe.Abgabe.0401.zip"
    with zipfile.ZipFile(io.BytesIO(netz.webdav.dateien[pfad])) as paket:
        namen = sorted(paket.namelist())
        xml = paket.read(f"{neu.pk}_Abgabe.Abgabe.0401.xml")
    assert len(namen) == 2 and any(name.endswith("_gutachten.pdf") for name in namen)
    wurzel = ElementTree.fromstring(xml)
    ns = {"x": xdomea_paket.XDOMEA_4.namensraum}
    assert wurzel.tag == f"{{{xdomea_paket.XDOMEA_4.namensraum}}}Abgabe.Abgabe.0401"
    assert wurzel.findtext("x:nachrichtenkopf/x:ProzessID", namespaces=ns) == str(neu.pk)
    assert wurzel.findtext("x:nachrichtenkopf/x:identifikation.nachricht/nachrichtentyp/code", namespaces=ns) == "0401"
    assert "Stadtarchiv DMS" in xml.decode()
    assert len(wurzel.findall(".//x:Dokument", ns)) == 1

    neu.refresh_from_db()
    gutachten.refresh_from_db()
    assert neu.status == "uebergeben"
    assert gutachten.fuehrung == FUEHRT_DMS and gutachten.dms_link == ""
    assert gutachten.dms_kennung == str(gutachten.pk)  # xdomeaUUID des Dokuments


def test_xdomea_doppelte_zustellung_legt_einmal_ab(welt: Welt, netz: Netz) -> None:
    """Dasselbe Paket unter demselben Namen: eine erneute Zustellung überschreibt es Byte für Byte."""
    welt.einstellen("xdomea")
    welt.anbinden("xdomea")
    welt.anlage()
    (neu,) = uebergabe.vorlage_freigegeben(welt.vorlage)
    (ereignis,) = ereignisse()
    # Stand vor der Bestätigung; sie schreibt ``updated_at`` von Akte und Dokumenten, die im Paket stehen
    akte = welt.akte(welt.vorlage)
    vorher = (akte.updated_at, dict(SessionFile.objects.values_list("pk", "updated_at")))
    zustellen("xdomea", ereignis)
    zustellen("xdomea", ereignis)
    assert len(netz.webdav.puts) == 1
    erstes = dict(netz.webdav.dateien)

    Zustellung.objects.all().delete()
    IdempotencyKey.objects.filter(key__startswith=str(neu.pk)).delete()
    SessionAblageUebergabe.objects.update(status="laeuft", abgeschlossen_am=None)
    SessionFile.objects.update(fuehrung=IN_UEBERGABE)
    # Wie nach einem Versuch, der nicht abgeschlossen wurde: keine Bestätigung dazwischen
    type(akte).objects.filter(pk=akte.pk).update(updated_at=vorher[0])
    for kennung, zeitpunkt in vorher[1].items():
        SessionFile.objects.filter(pk=kennung).update(updated_at=zeitpunkt)
    zustellen("xdomea", ereignis)
    assert netz.webdav.dateien == erstes
    assert SessionAblageUebergabe.objects.get().status == "uebergeben"


# =============================================================================
# Datei mit Metadaten-XML über WebDAV
# =============================================================================


def test_datei_doppelte_zustellung_legt_einmal_ab(welt: Welt, netz: Netz) -> None:
    welt.einstellen("datei")
    welt.anbinden("datei")
    gutachten = welt.anlage()
    akte = welt.akte(welt.vorlage)
    (neu,) = uebergabe.vorlage_freigegeben(welt.vorlage)
    (ereignis,) = ereignisse()
    zustellen("datei", ereignis)
    zustellen("datei", ereignis)

    ordner = f"/webdav/Ratsinformation/{akte.pk}"
    stamm = f"{ordner}/{gutachten.pk}_v1"
    assert set(netz.webdav.dateien) == {f"{ordner}/akte.xml", f"{stamm}.xml", f"{stamm}_gutachten.pdf"}
    assert len(netz.webdav.puts) == 3
    metadaten = ElementTree.fromstring(netz.webdav.dateien[f"{stamm}.xml"])
    ns = {"m": datei.NAMENSRAUM}
    assert metadaten.findtext("m:akte", namespaces=ns) == str(akte.pk)
    assert metadaten.findtext("m:fassung", namespaces=ns) == "1"
    assert metadaten.findtext("m:sha256", namespaces=ns) == gutachten.versions.get().blob.sha256
    gutachten.refresh_from_db()
    assert gutachten.dms_kennung == f"{akte.pk}/{gutachten.pk}_v1_gutachten.pdf"

    Zustellung.objects.all().delete()
    IdempotencyKey.objects.filter(key__startswith=str(neu.pk)).delete()
    SessionAblageUebergabe.objects.update(status="laeuft", abgeschlossen_am=None)
    SessionFile.objects.update(fuehrung=IN_UEBERGABE)
    zustellen("datei", ereignis)
    assert set(netz.webdav.dateien) == {f"{ordner}/akte.xml", f"{stamm}.xml", f"{stamm}_gutachten.pdf"}


# =============================================================================
# Ablehnung, neuer Versuch, vorübergehende Fehler
# =============================================================================


@pytest.mark.parametrize(
    ("ziel", "stoeren", "code"),
    [
        ("cmis", lambda netz: netz.cmis.ordner.pop("Ratsinformation"), "ordner_fehlt"),
        ("cmis", lambda netz: setattr(netz.cmis, "status", 401), "anmeldung"),
        # Wurzel auf einem anderen Ziel als die eingestellte Adresse: kein Folgeaufruf dorthin
        ("cmis", lambda netz: setattr(netz.cmis, "wurzel", "http://127.0.0.1:8000/intern"), "antwort_unlesbar"),
        ("xdomea", lambda netz: netz.webdav.ordner.discard("/webdav/Ratsinformation"), "abgelehnt"),
        ("datei", lambda netz: setattr(netz.webdav, "status", 403), "anmeldung"),
    ],
)
def test_ablehnung_und_neuer_versuch(welt: Welt, netz: Netz, ziel: str, stoeren: Any, code: str) -> None:
    welt.einstellen(ziel)
    welt.anbinden(ziel)
    gutachten = welt.anlage()
    akte = welt.akte(welt.vorlage)
    (erste,) = uebergabe.vorlage_freigegeben(welt.vorlage)
    zustand = (dict(netz.cmis.ordner), set(netz.webdav.ordner))
    stoeren(netz)

    zustellen(ziel)

    erste.refresh_from_db()
    gutachten.refresh_from_db()
    assert (erste.status, erste.fehlercode) == ("abgelehnt", code)
    assert (gutachten.fuehrung, gutachten.dms_kennung) == (FUEHRT_MANDARI, "")
    assert uebergabe.grund(code) != uebergabe.SONSTIGER_GRUND
    assert Zustellung.objects.get().status == Zustellstatus.ABGELEHNT

    # Behoben: „An das DMS übergeben“ ist eine neue Übergabe, die alte bleibt im Protokoll
    netz.cmis.ordner, netz.webdav.ordner = zustand
    netz.cmis.status = netz.webdav.status = None
    netz.cmis.wurzel = BASIS + WURZEL
    zweite = uebergabe.von_hand(akte)
    assert zweite.pk != erste.pk
    zustellen(ziel)
    zweite.refresh_from_db()
    assert zweite.status == "uebergeben"
    assert [u.status for u in uebergabe.protokoll(welt.tenant)] == ["uebergeben", "abgelehnt"]


def test_voruebergehender_fehler_wird_wiederholt(welt: Welt, netz: Netz) -> None:
    welt.einstellen("cmis")
    welt.anbinden("cmis")
    gutachten = welt.anlage()
    uebergabe.vorlage_freigegeben(welt.vorlage)
    netz.cmis.status = 503
    with pytest.raises(ZustellError):
        zustellen("cmis")
    zeile = Zustellung.objects.get()
    assert (zeile.status, zeile.code) == (Zustellstatus.WIEDERHOLEN, "dienstfehler")
    gutachten.refresh_from_db()
    assert gutachten.fuehrung == IN_UEBERGABE

    netz.cmis.status = None
    zustellen("cmis")
    assert SessionAblageUebergabe.objects.get().status == "uebergeben"


def test_lebenszeichen_je_dokument(welt: Welt, netz: Netz) -> None:
    """Eine lange Übergabe hält die Lease: ein Lebenszeichen je Ereignis und je Dokument."""
    welt.einstellen("cmis")
    welt.anbinden("cmis")
    welt.anlage()
    welt.anlage("plan.pdf", b"%PDF-1.7 Plan")
    uebergabe.vorlage_freigegeben(welt.vorlage)
    adapter = ausgang.adapter(ADAPTER["cmis"])
    assert adapter is not None
    zeichen: list[int] = []
    lauf = Delivery(subscription=adapter.abonnement, shadow=False, progress=lambda: zeichen.append(1))
    adapter.verarbeiten(ereignisse(), lauf)
    assert len(netz.cmis.dokumente) == 2
    assert len(zeichen) == 3


@pytest.mark.parametrize(
    "ausfall",
    [CommandError.of(503, "unavailable", "Session nicht erreichbar"), RuntimeError("Datenbank weg")],
    ids=["status_503", "ausnahme"],
)
def test_gescheiterte_rueckmeldung_wird_wiederholt(
    welt: Welt, netz: Netz, monkeypatch: pytest.MonkeyPatch, ausfall: Exception
) -> None:
    """Abgelegt, aber Session nimmt die Rückmeldung gerade nicht an: Zustellung wiederholen, nichts doppelt ablegen."""
    welt.einstellen("cmis")
    welt.anbinden("cmis")
    gutachten = welt.anlage()
    (laufend,) = uebergabe.vorlage_freigegeben(welt.vorlage)
    original = gemeinsam.DmsAdapter.rueckmelden

    def gestoert(self: Any, *args: Any, **kwargs: Any) -> Any:
        raise ausfall

    monkeypatch.setattr(gemeinsam.DmsAdapter, "rueckmelden", gestoert)
    with pytest.raises(ZustellError):
        zustellen("cmis")
    zeile = Zustellung.objects.get()
    assert (zeile.status, zeile.code) == (Zustellstatus.WIEDERHOLEN, "rueckmeldung")
    laufend.refresh_from_db()
    gutachten.refresh_from_db()
    assert (laufend.status, gutachten.fuehrung) == ("laeuft", IN_UEBERGABE)
    assert len(netz.cmis.dokumente) == 1

    monkeypatch.setattr(gemeinsam.DmsAdapter, "rueckmelden", original)
    zustellen("cmis")
    laufend.refresh_from_db()
    gutachten.refresh_from_db()
    assert laufend.status == "uebergeben"
    assert gutachten.dms_kennung == next(iter(netz.cmis.dokumente))
    assert netz.cmis.aktionen.count("createDocument") == 1
    assert Zustellung.objects.get().status == Zustellstatus.ZUGESTELLT


def test_gescheiterte_ablehnung_wird_wiederholt(welt: Welt, netz: Netz, monkeypatch: pytest.MonkeyPatch) -> None:
    """Auch die Ablehnung gehört zur Zustellung: ohne sie bliebe die Akte schreibgeschützt in der Übergabe."""
    welt.einstellen("cmis")
    welt.anbinden("cmis")
    welt.anlage()
    (laufend,) = uebergabe.vorlage_freigegeben(welt.vorlage)
    netz.cmis.status = 401
    original = gemeinsam.DmsAdapter.rueckmelden

    def gestoert(self: Any, *args: Any, **kwargs: Any) -> Any:
        raise CommandError.of(500, "internal", "Fehler")

    monkeypatch.setattr(gemeinsam.DmsAdapter, "rueckmelden", gestoert)
    with pytest.raises(ZustellError):
        zustellen("cmis")
    assert (Zustellung.objects.get().status, laufend.status) == (Zustellstatus.WIEDERHOLEN, "laeuft")

    monkeypatch.setattr(gemeinsam.DmsAdapter, "rueckmelden", original)
    zustellen("cmis")
    laufend.refresh_from_db()
    assert (laufend.status, laufend.fehlercode) == ("abgelehnt", "anmeldung")
    assert Zustellung.objects.get().status == Zustellstatus.ABGELEHNT


def test_ablageort_bleibt_bei_offener_zustellung(welt: Welt, netz: Netz) -> None:
    """Repository und Zielordner nicht wechseln, solange eine Übergabe wiederholt wird; Adresse und Zugang schon."""
    welt.einstellen("cmis")
    welt.anbinden("cmis")
    welt.anlage()
    (offen,) = uebergabe.vorlage_freigegeben(welt.vorlage)
    netz.cmis.status = 503
    with pytest.raises(ZustellError):
        zustellen("cmis")

    def aendern(**werte: str) -> Any:
        einstellungen = {"benutzer": "mandari", "ordner": "Ratsinformation", **werte}
        return anbindungen.speichern(
            welt.mandant, cmis.NAME, aktiv=True, adresse=ADRESSE["cmis"], einstellungen=einstellungen, zugang={}
        )

    with pytest.raises(anbindungen.AnbindungError) as fehler:
        aendern(ordner="Archiv")
    assert fehler.value.meldung == cmis.CmisAdapter.ungeklaert_meldung
    with pytest.raises(anbindungen.AnbindungError):
        aendern(repository="anderes")
    aendern(benutzer="neu")  # Zugang und übrige Angaben bleiben änderbar

    # Über die Schnittstelle zurückgemeldet: nichts mehr offen, der Wechsel geht
    system(dms.ABLEHNEN, welt, {"transfer": str(offen.pk), "code": "abgelehnt"})
    aendern(ordner="Archiv")


def test_abgelehnte_bestaetigung_endet_als_ablehnung(welt: Welt, netz: Netz) -> None:
    """Nimmt Session die Bestätigung nicht an (Kennung länger als im Vertrag), gilt die Übergabe als abgelehnt."""
    welt.einstellen("cmis")
    welt.anbinden("cmis")
    gutachten = welt.anlage()
    (laufend,) = uebergabe.vorlage_freigegeben(welt.vorlage)
    netz.cmis.vorsatz = "x" * 300
    zustellen("cmis")
    zeile = Zustellung.objects.get()
    assert (zeile.status, zeile.code, zeile.antwortcode) == (Zustellstatus.ABGELEHNT, "rueckmeldung_ungueltig", 422)
    laufend.refresh_from_db()
    gutachten.refresh_from_db()
    assert laufend.status == "abgelehnt" and gutachten.fuehrung == FUEHRT_MANDARI


def test_ausgeschaltete_anbindung_und_fehlender_inhalt(welt: Welt, netz: Netz) -> None:
    welt.einstellen("datei")
    anbindung = welt.anbinden("datei")
    gutachten = welt.anlage()
    (erste,) = uebergabe.vorlage_freigegeben(welt.vorlage)
    anbindung.delete()
    zustellen("datei")
    erste.refresh_from_db()
    assert (erste.status, erste.fehlercode) == ("abgelehnt", "ausgeschaltet")

    welt.anbinden("datei")
    zweite = uebergabe.von_hand(welt.akte(welt.vorlage))
    SessionFileBlob.objects.filter(file_versions__session_file=gutachten).update(purged_at=timezone.now())
    zustellen("datei")
    zweite.refresh_from_db()
    assert (zweite.status, zweite.fehlercode) == ("abgelehnt", "inhalt_fehlt")
    assert not netz.webdav.puts or all(not p.endswith(".pdf") for p in netz.webdav.puts)


# =============================================================================
# Abschlüsse und eingefrorene Dokumente
# =============================================================================


def test_grosse_akte_geht_in_mehreren_uebergaben(welt: Welt, netz: Netz, monkeypatch: pytest.MonkeyPatch) -> None:
    """Je Übergabe höchstens so viele Dokumente, wie die Rückmeldung annimmt (``maxItems`` 1.000, hier 2)."""
    monkeypatch.setattr(uebergabe, "MAX_DOKUMENTE", 2)
    welt.einstellen("cmis")
    welt.anbinden("cmis")
    for nummer in range(3):
        welt.anlage(f"teil{nummer}.pdf", f"%PDF-1.7 Teil {nummer}".encode())
    teile = uebergabe.vorlage_freigegeben(welt.vorlage)
    assert [len(teil.dokumente) for teil in teile] == [2, 1]
    assert len(ereignisse()) == 2
    zustellen("cmis")
    assert {u.status for u in SessionAblageUebergabe.objects.all()} == {"uebergeben"}
    assert set(SessionFile.objects.values_list("fuehrung", flat=True)) == {FUEHRT_DMS}


def test_ohne_dms_oder_mit_anderem_zeitpunkt_keine_uebergabe(welt: Welt) -> None:
    welt.anlage()
    assert uebergabe.vorlage_freigegeben(welt.vorlage) == []
    welt.einstellen("abholen", zeitpunkt_vorlage="beschluss")
    assert uebergabe.vorlage_freigegeben(welt.vorlage) == []
    assert not ereignisse() and not SessionAblageUebergabe.objects.exists()


def test_abholen_ohne_ereignis_mit_rueckmeldung_ueber_die_schnittstelle(welt: Welt) -> None:
    welt.einstellen("abholen")
    gutachten = welt.anlage()
    (neu,) = uebergabe.vorlage_freigegeben(welt.vorlage)
    assert not ereignisse()  # das DMS holt selbst ab
    assert uebergabe.laufende([neu.akte_id]) == {neu.akte_id: neu.pk}

    inhalt = {"transfer": str(neu.pk), "record_id": "E-AKTE-1", "documents": [{"file": str(gutachten.pk), "id": "D-1"}]}
    antwort = api(welt.verwaltung[0], welt.tenant, dms.BESTAETIGEN, inhalt)
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"] == {"stand": "uebergeben", "geaendert": True}
    gutachten.refresh_from_db()
    assert (gutachten.fuehrung, gutachten.dms_kennung, gutachten.dms_link) == (FUEHRT_DMS, "D-1", "")


def test_beschluss_friert_den_beschlussauszug_ein(welt: Welt) -> None:
    welt.einstellen("abholen", zeitpunkt_vorlage="beschluss", zeitpunkt_beschluss="beschluss")
    gutachten = welt.anlage()
    top = SessionAgendaItem.objects.create(
        meeting=welt.sitzung, number="1", order=1, name="Radweg", paper=welt.vorlage, vote_result="pending"
    )
    assert uebergabe.beschlossen(top) == []

    top.vote_result = "approved"
    top.save()
    (neu,) = uebergabe.beschlossen(top)
    auszug = SessionFile.objects.get(dokumentart="beschlussauszug", erzeugt_aus=top.pk)
    assert (auszug.akte_id, auszug.is_public, auszug.mime_type) == (
        welt.akte(welt.vorlage).pk,
        False,
        "application/pdf",
    )
    assert {d["file"] for d in neu.dokumente} == {str(gutachten.pk), str(auszug.pk)}
    assert uebergabe.inhalt(auszug) == b"%PDF-1.7 Beschlussauszug"
    # Der eingefrorene Auszug gehört zur Vorgangsakte
    assert auszug.pk in {d.pk for d in akten.alle_dokumente(welt.akte(welt.vorlage))}


def test_genehmigte_niederschrift_und_ladung(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    welt.einstellen("abholen", zeitpunkt_sitzung="ladung")
    karte = welt.anlage("karte.pdf", b"%PDF-1.7 Karte", meeting=welt.sitzung)
    assert ablage_uebergaben() == 0  # Rückfall auf ein älteres Image noch möglich
    (ladung,) = uebergabe.ladung_versandt(welt.sitzung, "invitation")
    assert ablage_uebergaben() == 2  # die Übergabe und die eingefrorene Einladung
    einladung = SessionFile.objects.get(dokumentart="einladung", erzeugt_aus=welt.sitzung.pk)
    assert {d["file"] for d in ladung.dokumente} == {str(einladung.pk), str(karte.pk)}
    assert uebergabe.ladung_versandt(welt.sitzung, "reminder") == []
    uebergabe.bestaetigen(ladung, akte_kennung="A", dokumente={str(einladung.pk): ("E", ""), str(karte.pk): ("K", "")})

    # Nachladung mit geänderter Tagesordnung: neue Fassung der Einladung, nur sie geht erneut
    monkeypatch.setattr(invitation_service, "build_agenda_pdf", lambda *a, **k: b"%PDF-1.7 Einladung neu")
    (nachladung,) = uebergabe.ladung_versandt(welt.sitzung, "supplementary")
    einladung.refresh_from_db()
    assert einladung.version == 2 and nachladung.dokumente == [{"file": str(einladung.pk), "version": 2}]

    protokoll = SessionProtocol.objects.create(meeting=welt.sitzung, status="approved")
    (genehmigt,) = uebergabe.niederschrift_genehmigt(protokoll)
    niederschrift = SessionFile.objects.get(dokumentart="niederschrift", erzeugt_aus=welt.sitzung.pk)
    assert genehmigt.dokumente == [{"file": str(niederschrift.pk), "version": 1}]
    assert genehmigt.akte_id == welt.akte(welt.sitzung).pk


def _versenden(welt: Welt, art: str) -> list[SessionAblageUebergabe]:
    """Ladung, die eine Person erreicht (Brief bereit), und der Abschluss danach wie in ``session.invitation.send``."""
    person, _ = SessionPerson.objects.get_or_create(tenant=welt.tenant, given_name="Rita", family_name="Rat")
    versand = SessionInvitationDispatch.objects.create(meeting=welt.sitzung, dispatch_type=art)
    SessionInvitationRecipient.objects.create(
        dispatch=versand, person=person, name="Rita Rat", channel="letter", status="letter_pending"
    )
    SessionMeeting.objects.filter(pk=welt.sitzung.pk).update(invitation_sent_at=timezone.now())
    welt.sitzung.refresh_from_db()
    return uebergabe.ladung_versandt(welt.sitzung, art)


def test_nachladung_waehrend_der_uebergabe_folgt_nach_der_bestaetigung(
    welt: Welt, monkeypatch: pytest.MonkeyPatch
) -> None:
    welt.einstellen("abholen", zeitpunkt_sitzung="ladung")
    (erste,) = _versenden(welt, "invitation")
    einladung = SessionFile.objects.get(dokumentart="einladung", erzeugt_aus=welt.sitzung.pk)
    assert not uebergabe.einladung_veraltet(welt.sitzung)

    # Nachladung, solange die Erstfassung in der Übergabe liegt: Die bleibt, wie sie ist
    monkeypatch.setattr(invitation_service, "build_agenda_pdf", lambda *a, **k: b"%PDF-1.7 Einladung neu")
    assert _versenden(welt, "supplementary") == []
    einladung.refresh_from_db()
    assert (einladung.version, einladung.fuehrung) == (1, IN_UEBERGABE)
    assert uebergabe.einladung_veraltet(welt.sitzung)
    SessionInvitationRecipient.objects.update(status="letter_sent")  # „Briefe versandt“
    assert uebergabe.einladung_veraltet(welt.sitzung)

    # Nach der Bestätigung entsteht die neue Fassung und geht an das DMS
    uebergabe.bestaetigen(erste, akte_kennung="A", dokumente={str(einladung.pk): ("E-1", "")})
    einladung.refresh_from_db()
    nachgeholt = SessionAblageUebergabe.objects.exclude(pk=erste.pk).get()
    assert einladung.version == 2 and nachgeholt.dokumente == [{"file": str(einladung.pk), "version": 2}]
    assert nachgeholt.anlass == uebergabe.LADUNG and not uebergabe.einladung_veraltet(welt.sitzung)


def test_gescheiterte_neue_einladungsfassung_holt_die_uebergabe_von_hand_nach(
    welt: Welt, monkeypatch: pytest.MonkeyPatch
) -> None:
    welt.einstellen("abholen", zeitpunkt_sitzung="ladung")
    (erste,) = _versenden(welt, "invitation")
    einladung = SessionFile.objects.get(dokumentart="einladung", erzeugt_aus=welt.sitzung.pk)
    uebergabe.bestaetigen(erste, akte_kennung="A", dokumente={str(einladung.pk): ("E-1", "")})

    def kaputt(*args: Any, **kwargs: Any) -> bytes:
        raise RuntimeError("Rendern gescheitert")

    # Die Nachladung gilt, ihre Fassung der Einladung ließ sich nicht erzeugen
    monkeypatch.setattr(invitation_service, "build_agenda_pdf", kaputt)
    assert _versenden(welt, "supplementary") == []
    einladung.refresh_from_db()
    assert einladung.version == 1 and uebergabe.einladung_veraltet(welt.sitzung)

    monkeypatch.setattr(invitation_service, "build_agenda_pdf", lambda *a, **k: b"%PDF-1.7 Einladung neu")
    von_hand = uebergabe.von_hand(welt.akte(welt.sitzung))
    einladung.refresh_from_db()
    assert von_hand.dokumente == [{"file": str(einladung.pk), "version": 2}]


def test_eingefrorene_dokumente_folgen_den_rechten_ihrer_sitzung(welt: Welt) -> None:
    """
    Niederschrift und Beschlussauszug hängen nur an der Akte. Sehen darf sie, wer das Nichtöffentliche ihrer Sitzung
    sieht, in Listen wie beim Abruf; das Nichtöffentliche aller Vorlagen genügt nicht.
    """
    welt.einstellen("abholen")
    uebergabe.niederschrift_genehmigt(SessionProtocol.objects.create(meeting=welt.sitzung, status="approved"))
    # Ein TOP einer weiteren Sitzung (die Tagesordnung der genehmigten ist gesperrt)
    weitere = SessionMeeting.objects.create(
        tenant=welt.tenant, name="Bauausschuss", organization=welt.gremium, start=timezone.now(), is_public=True
    )
    top = SessionAgendaItem.objects.create(meeting=weitere, number="2", order=2, name="Bericht", vote_result="noted")
    auszug = uebergabe.beschlussauszug(top)
    niederschrift = SessionFile.objects.get(dokumentart="niederschrift", erzeugt_aus=welt.sitzung.pk)
    assert auszug is not None and not (niederschrift.is_public or auszug.is_public)
    _, nur_vorlagen = konto(welt.tenant, can_view_papers=True, can_view_non_public_papers=True)
    _, sitzungsdienst = konto(welt.tenant, can_view_meetings=True, can_view_non_public_meetings=True)
    for person, sieht in ((nur_vorlagen, False), (sitzungsdienst, True)):
        zugriff = zugriff_fuer(person)
        for dokument in (niederschrift, auszug):
            assert zugriff.sieht_anlage(dokument) is sieht
        assert set(SessionFile.objects.filter(erzeugt_aus__isnull=False).visible_to(zugriff)) == (
            {niederschrift, auszug} if sieht else set()
        )

    # Ohne die Sitzung, aus der es entstand, sieht ein eingefrorenes Dokument niemand mehr
    top.delete()
    zugriff = zugriff_fuer(sitzungsdienst)
    assert not zugriff.sieht_anlage(SessionFile.objects.get(pk=auszug.pk))
    assert set(SessionFile.objects.filter(erzeugt_aus__isnull=False).visible_to(zugriff)) == {niederschrift}


def test_einfrieren_scheitert_ohne_den_fachlichen_schritt(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    welt.einstellen("abholen")  # Sitzung ohne Ladung: keine Einladung

    def kaputt(*args: Any, **kwargs: Any) -> bytes:
        raise RuntimeError("Renderer aus")

    monkeypatch.setattr(protocol_service, "build_protocol_pdf", kaputt)
    protokoll = SessionProtocol.objects.create(meeting=welt.sitzung, status="approved")
    assert uebergabe.niederschrift_genehmigt(protokoll) == []
    assert not SessionFile.objects.filter(dokumentart="niederschrift", erzeugt_aus__isnull=False).exists()

    # „An das DMS übergeben“ holt das Einfrieren nach, sobald es wieder geht
    monkeypatch.setattr(protocol_service, "build_protocol_pdf", lambda *a, **k: b"%PDF-1.7 Niederschrift")
    neu = uebergabe.von_hand(welt.akte(welt.sitzung))
    niederschrift = SessionFile.objects.get(dokumentart="niederschrift", erzeugt_aus=welt.sitzung.pk)
    assert neu.dokumente == [{"file": str(niederschrift.pk), "version": 1}]
    with pytest.raises(uebergabe.UebergabeError) as nichts:
        uebergabe.von_hand(welt.akte(welt.sitzung))
    assert nichts.value.meldung == uebergabe.NICHTS_ZU_UEBERGEBEN


def test_freigabe_ueber_den_befehl_loest_die_uebergabe_aus(welt: Welt) -> None:
    welt.einstellen("abholen")
    welt.anlage()
    SessionPaper.objects.filter(pk=welt.vorlage.pk).update(status="review")
    pruefung, _ = konto(welt.tenant, can_approve_papers=True, can_view_papers=True, can_edit_papers=True)
    antwort = api(pruefung, welt.tenant, "session.paper.approve", {"paper": str(welt.vorlage.pk)})
    assert antwort.status_code == 201, antwort.content
    assert SessionAblageUebergabe.objects.get().anlass == "freigabe"


# =============================================================================
# Rückmeldungen als Befehle, Abfragen für die Adapter
# =============================================================================


@pytest.mark.parametrize("akteur", [f"system:adapter.{name}" for name in ADAPTER.values()])
def test_rueckmeldungen_vom_adapter(welt: Welt, akteur: str) -> None:
    welt.einstellen("abholen")
    gutachten = welt.anlage()
    (neu,) = uebergabe.vorlage_freigegeben(welt.vorlage)
    kennung = str(neu.pk)
    bestaetigt = {"transfer": kennung, "documents": [{"file": str(gutachten.pk), "id": "D-1"}]}

    fremd = _fehler(lambda: system(dms.BESTAETIGEN, welt, bestaetigt, akteur="system:adapter.fremd"))
    assert fremd.problem.status in (401, 403)
    unvollstaendig = _fehler(
        lambda: system(dms.BESTAETIGEN, welt, {"transfer": kennung, "documents": []}, akteur=akteur)
    )
    assert unvollstaendig.problem.status == 422
    leer = {"transfer": kennung, "documents": [{"file": str(gutachten.pk), "id": "  "}]}
    nur_leerraum = _fehler(lambda: system(dms.BESTAETIGEN, welt, leer, akteur=akteur))
    assert (nur_leerraum.problem.status, nur_leerraum.problem.detail) == (422, dms.KENNUNG_LEER)

    assert dict(system(dms.BESTAETIGEN, welt, bestaetigt, akteur=akteur).data) == {
        "stand": "uebergeben",
        "geaendert": True,
    }
    assert system(dms.BESTAETIGEN, welt, bestaetigt, akteur=akteur).data["geaendert"] is False
    falsch = _fehler(lambda: system(dms.ABLEHNEN, welt, {"transfer": kennung, "code": "abgelehnt"}, akteur=akteur))
    assert falsch.problem.status == 409
    unbekannt = _fehler(lambda: system(dms.ABLEHNEN, welt, {"transfer": str(uuid.uuid4()), "code": "x"}, akteur=akteur))
    assert unbekannt.problem.status == 404


def test_ablehnen_ist_wiederholbar_und_bestaetigen_danach_409(welt: Welt) -> None:
    welt.einstellen("abholen")
    gutachten = welt.anlage()
    (neu,) = uebergabe.vorlage_freigegeben(welt.vorlage)
    abgelehnt = {"transfer": str(neu.pk), "code": "ordner_fehlt"}
    assert system(dms.ABLEHNEN, welt, abgelehnt).data["geaendert"] is True
    assert system(dms.ABLEHNEN, welt, abgelehnt).data["geaendert"] is False
    bestaetigt = {"transfer": str(neu.pk), "documents": [{"file": str(gutachten.pk), "id": "D-1"}]}
    assert _fehler(lambda: system(dms.BESTAETIGEN, welt, bestaetigt)).problem.status == 409
    eintraege = [e.changes for e in SessionAuditLog.objects.filter(object_id=neu.akte_id)]
    assert any(isinstance(e, dict) and e.get("dms_uebergabe", {}).get("code") == "ordner_fehlt" for e in eintraege)


def test_unbekannter_code_steht_als_sonstiges_im_protokoll(welt: Welt) -> None:
    """Der Code ist frei wählbar (Muster im Vertrag), gespeichert wird nur ein fester Wert."""
    welt.einstellen("abholen")
    welt.anlage()
    (neu,) = uebergabe.vorlage_freigegeben(welt.vorlage)
    system(dms.ABLEHNEN, welt, {"transfer": str(neu.pk), "code": "pruefung_im_dms"})
    neu.refresh_from_db()
    assert (neu.status, neu.fehlercode) == ("abgelehnt", "sonstiges")
    assert uebergabe.grund(neu.fehlercode) == uebergabe.SONSTIGER_GRUND


def test_abfragen_nur_fuer_die_adapter(welt: Welt) -> None:
    welt.einstellen("datei")
    welt.anbinden("datei")
    gutachten = welt.anlage()
    fremde = welt.anlage("fremd.pdf", b"%PDF-1.7 Fremd", meeting=welt.sitzung)
    (neu,) = uebergabe.vorlage_freigegeben(welt.vorlage)
    akteur = "system:adapter.dms.datei"
    parameter = {"transfer": str(neu.pk)}

    angaben = abfragen(gemeinsam.EXPORT, parameter, mandant=welt.mandant, akteur=akteur)
    assert (angaben["status"], angaben["target"], angaben["record"]["title"]) == (
        "laeuft",
        "datei",
        "V/2026/001 Radweg Hauptstraße",
    )
    (dokument,) = angaben["documents"]
    assert (dokument["file"], dokument["version"], dokument["sha256"]) == (
        str(gutachten.pk),
        1,
        gutachten.versions.get().blob.sha256,
    )
    assert "Gutachten" not in str(angaben)  # Metadaten, keine Inhalte

    inhalt = abfragen(gemeinsam.DATEI, {**parameter, "file": str(gutachten.pk)}, mandant=welt.mandant, akteur=akteur)
    assert isinstance(inhalt, Datei) and inhalt.inhalt == b"%PDF-1.7 Gutachten"

    def status(name: str, werte: dict[str, Any], wer: str = akteur) -> int:
        return _fehler(lambda: abfragen(name, werte, mandant=welt.mandant, akteur=wer)).problem.status

    assert status(gemeinsam.EXPORT, parameter, f"user:{welt.verwaltung[0].pk}") == 403
    assert status(gemeinsam.EXPORT, {"transfer": str(uuid.uuid4())}) == 404
    assert status(gemeinsam.DATEI, {**parameter, "file": str(fremde.pk)}) == 404
    file_version_service.replace_content(
        gutachten,
        SimpleUploadedFile("gutachten.pdf", b"%PDF-1.7 Neu", content_type="application/pdf"),
        user=None,
        mime_type="application/pdf",
        text_content="",
    )
    assert status(gemeinsam.DATEI, {**parameter, "file": str(gutachten.pk)}) == 410


# =============================================================================
# Feed: zwölf Monate
# =============================================================================


def cursor_neu(welt: Welt) -> str:
    """Cursor für den Neuabgleich: vor dem ersten Eintrag, von heute."""
    return aenderungen.cursor_fuer(welt.tenant, 0)


def test_feed_cursor_nach_zwoelf_monaten_abgelaufen(welt: Welt) -> None:
    alt = changes.encode_cursor(welt.tenant.pk, 0, timezone.localdate() - timedelta(days=366), aenderungen.EPOCH)
    with pytest.raises(changes.CursorExpiredError):
        aenderungen.lesen(welt.tenant, after=alt)
    noch = changes.encode_cursor(welt.tenant.pk, 0, timezone.localdate() - timedelta(days=365), aenderungen.EPOCH)
    assert aenderungen.lesen(welt.tenant, after=noch).eintraege

    # Rückstand seitenweise lesen: Der Cursor ist frisch, die Einträge sind alt
    SessionAblageAenderung.objects.create(
        tenant=welt.tenant, art=aenderungen.AKTE, objekt=uuid.uuid4(), aktion=aenderungen.GEAENDERT
    )
    erste = aenderungen.lesen(welt.tenant, after=None, limit=1)
    assert erste.weitere

    SessionAblageAenderung.objects.filter(tenant=welt.tenant).update(zeitpunkt=timezone.now() - timedelta(days=400))
    juenger = SessionAblageAenderung.objects.create(
        tenant=welt.tenant, art=aenderungen.AKTE, objekt=uuid.uuid4(), aktion=aenderungen.GEAENDERT
    )
    call_command("ablage_feed_aufraeumen")
    assert list(SessionAblageAenderung.objects.values_list("pk", flat=True)) == [juenger.pk]
    # Ungelesenes ist aufgeräumt: kein stilles Weiterlesen, sondern Neuabgleich
    with pytest.raises(changes.CursorExpiredError):
        aenderungen.lesen(welt.tenant, after=erste.cursor)
    assert [e.objekt for e in aenderungen.lesen(welt.tenant, after=cursor_neu(welt)).eintraege] == [juenger.objekt]


def test_feed_aufraeumen_nur_als_lueckenloser_anfang(welt: Welt) -> None:
    """Zeitpunkt und Folgenummer überholt (gleichzeitiges Schreiben): kein alter Eintrag hinter einem jüngeren fällt weg."""
    SessionAblageAenderung.objects.filter(tenant=welt.tenant).delete()
    erster, zweiter, dritter = (
        SessionAblageAenderung.objects.create(
            tenant=welt.tenant, art=aenderungen.AKTE, objekt=uuid.uuid4(), aktion=aenderungen.GEAENDERT
        )
        for _ in range(3)
    )
    alt = timezone.now() - timedelta(days=400)
    SessionAblageAenderung.objects.filter(pk__in=[erster.pk, dritter.pk]).update(zeitpunkt=alt)
    cursor = aenderungen.cursor_fuer(welt.tenant, erster.id)  # gelesen bis zum ersten

    call_command("ablage_feed_aufraeumen")
    assert list(SessionAblageAenderung.objects.order_by("id").values_list("pk", flat=True)) == [
        zweiter.pk,
        dritter.pk,
    ]
    # Der erste ist weg, der zweite und dritte noch da: Neuabgleich, keine Lücke
    with pytest.raises(changes.CursorExpiredError):
        aenderungen.lesen(welt.tenant, after=cursor)
    gelesen = aenderungen.lesen(welt.tenant, after=cursor_neu(welt))
    assert [e.objekt for e in gelesen.eintraege] == [zweiter.objekt, dritter.objekt]


def test_feed_aufraeumen_waehrend_des_lesens_ergibt_410(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    """Das Aufräumen läuft zwischen Cursorprüfung und Seitenabruf: trotzdem Neuabgleich statt stiller Lücke."""
    for _ in range(2):
        SessionAblageAenderung.objects.create(
            tenant=welt.tenant, art=aenderungen.AKTE, objekt=uuid.uuid4(), aktion=aenderungen.GEAENDERT
        )
    erste = aenderungen.lesen(welt.tenant, after=None, limit=1)
    SessionAblageAenderung.objects.filter(tenant=welt.tenant).update(zeitpunkt=timezone.now() - timedelta(days=400))
    SessionAblageAenderung.objects.create(
        tenant=welt.tenant, art=aenderungen.AKTE, objekt=uuid.uuid4(), aktion=aenderungen.GEAENDERT
    )
    original = aenderungen._zeilen

    def gleichzeitig(*args: Any) -> list[SessionAblageAenderung]:
        aenderungen.aufraeumen()
        return original(*args)

    monkeypatch.setattr(aenderungen, "_zeilen", gleichzeitig)
    with pytest.raises(changes.CursorExpiredError):
        aenderungen.lesen(welt.tenant, after=erste.cursor)


# =============================================================================
# Oberfläche
# =============================================================================


def test_einstellungen_anbindung_und_verbindung_pruefen(welt: Welt, netz: Netz) -> None:
    url = welt.url("/settings/dms/")
    user = welt.verwaltung[0]
    _, meldungen = formular(user, url, {"aktion": "fachregeln", "ziel": "cmis"})
    assert meldungen == ["Einstellungen der Ablage gespeichert."]
    seite = angemeldet(user).get(url).content.decode()
    assert 'name="open_url"' in seite and 'name="recipient"' not in seite and "Verbindung prüfen" not in seite

    daten = {
        "aktion": "anbindung",
        "enabled": "on",
        "base_url": ADRESSE["cmis"],
        "folder": "Ratsinformation",
        "open_url": "https://dms.example.org/dokument/{id}",
        "user": "mandari",
        "password": KENNWORT,
    }
    _, meldungen = formular(user, url, daten)
    assert meldungen == ["Die Anbindung an das DMS ist gespeichert."]
    seite = angemeldet(user).get(url).content.decode()
    assert KENNWORT not in seite and "Hinterlegt. Leer lassen" in seite and "Verbindung prüfen" in seite
    daten.pop("password")
    _, meldungen = formular(user, url, daten)  # ohne Kennwort bleibt das gespeicherte
    assert meldungen == ["Die Anbindung an das DMS ist gespeichert."]
    gespeichert = anbindungen.holen(welt.mandant, cmis.NAME)
    assert gespeichert is not None and gespeichert.daten()["zugang"] == {"passwort": KENNWORT}
    _, meldungen = formular(user, url, {**daten, "open_url": "javascript:alert(1)"})
    assert meldungen == [dms.OEFFNEN_UNGUELTIG]
    # Leerzeichen am Rand gehören zum Kennwort
    formular(user, url, {**daten, "password": f" {KENNWORT} "})
    gespeichert.refresh_from_db()
    assert gespeichert.daten()["zugang"] == {"passwort": f" {KENNWORT} "}
    formular(user, url, {**daten, "password": KENNWORT})

    _, meldungen = formular(user, url, {"aktion": "pruefen"})
    assert meldungen == [uebergabe.grund("ok")]
    assert netz.cmis.aktionen == []  # prüfen legt nichts an
    netz.cmis.ordner.pop("Ratsinformation")
    _, meldungen = formular(user, url, {"aktion": "pruefen"})
    assert meldungen == [uebergabe.grund("ordner_fehlt")]
    assert uebergabe.grund("ordner_fehlt") in angemeldet(user).get(url).content.decode()

    # Ohne Zielsystem, an das mandari liefert, gibt es keine Anbindung
    formular(user, url, {"aktion": "fachregeln", "ziel": "abholen"})
    _, meldungen = formular(user, url, {"aktion": "pruefen"})
    assert meldungen == [dms.KEIN_LIEFERNDES_ZIEL]


def test_akte_uebergeben_und_letzte_uebergaben(welt: Welt, netz: Netz) -> None:
    welt.einstellen("cmis", zeitpunkt_vorlage="beschluss")
    welt.anbinden("cmis")
    welt.anlage()
    akte = welt.akte(welt.vorlage)
    user = welt.verwaltung[0]
    seite = angemeldet(user).get(welt.url(f"/ablage/{akte.pk}/")).content.decode()
    assert "An das DMS übergeben" in seite and "Noch keine Übergabe" in seite

    _, meldungen = formular(user, welt.url(f"/ablage/{akte.pk}/"), {"aktion": "uebergeben"})
    assert meldungen == ["Die Dokumente gehen an das DMS. Bis zur Rückmeldung sind sie in mandari schreibgeschützt."]
    seite = angemeldet(user).get(welt.url(f"/ablage/{akte.pk}/")).content.decode()
    assert "Eine Übergabe läuft" in seite and "An das DMS übergeben</" not in seite

    netz.cmis.status = 401
    zustellen("cmis")
    seite = angemeldet(user).get(welt.url("/settings/dms/")).content.decode()
    assert "Letzte Übergaben" in seite and uebergabe.grund("anmeldung") in seite and "V/2026/001" in seite

    # Wer die Akte nicht sehen darf, sieht in den Einstellungen nur, dass es eine Übergabe gab
    SessionPaper.objects.filter(pk=welt.vorlage.pk).update(is_public=False)
    einsteller, _ = konto(welt.tenant, can_manage_settings=True)
    seite = angemeldet(einsteller).get(welt.url("/settings/dms/")).content.decode()
    assert "Akte ohne Sichtrecht" in seite and "Radweg" not in seite


def test_anlagen_der_vorlage_schreibgeschuetzt_mit_akte_und_dms_link(welt: Welt) -> None:
    welt.einstellen("abholen")
    SessionPaper.objects.filter(pk=welt.vorlage.pk).update(status="draft")  # Inhalt noch nicht festgeschrieben
    offen = welt.anlage("offen.pdf", b"%PDF-1.7 Offen")
    im_dms = welt.anlage("im-dms.pdf", b"%PDF-1.7 Im DMS")
    laufend = welt.anlage("laufend.pdf", b"%PDF-1.7 Laufend")
    im_dms.fuehrung, im_dms.dms_kennung, im_dms.dms_adresse = FUEHRT_DMS, "D-7", "https://dms.example.org/dokument/D-7"
    im_dms.save()
    SessionFile.objects.filter(pk=laufend.pk).update(fuehrung=IN_UEBERGABE)
    user = welt.verwaltung[0]
    seite = angemeldet(user).get(welt.url(f"/papers/{welt.vorlage.pk}/")).content.decode()

    assert f"/files/{offen.pk}/delete/" in seite
    assert f"/files/{im_dms.pk}/delete/" not in seite and f"/files/{laufend.pk}/delete/" not in seite
    assert f'id="anlage-ersetzen-{im_dms.pk}"' in seite and f'id="anlage-ersetzen-{laufend.pk}"' not in seite
    assert 'href="https://dms.example.org/dokument/D-7"' in seite and "Übergabe an das DMS läuft" in seite
    assert f"/ablage/{welt.akte(welt.vorlage).pk}/" in seite

    # Eine Adresse ohne https erscheint nie als Link
    im_dms.dms_adresse = "javascript:alert(1)"
    im_dms.save()
    assert "javascript:alert" not in angemeldet(user).get(welt.url(f"/papers/{welt.vorlage.pk}/")).content.decode()

    sitzung = angemeldet(user).get(welt.url(f"/meetings/{welt.sitzung.pk}/")).content.decode()
    assert f"/ablage/{welt.akte(welt.sitzung).pk}/" in sitzung


def test_aussonderungspaket(welt: Welt) -> None:
    welt.anlage()
    akte = welt.akte(welt.vorlage)
    adresse = welt.url(f"/ablage/{akte.pk}/aussonderung/")
    user = welt.verwaltung[0]
    seite = angemeldet(user).get(welt.url(f"/ablage/{akte.pk}/")).content.decode()
    assert adresse in seite

    antwort = angemeldet(user).get(adresse)
    assert antwort.status_code == 200 and antwort["Content-Type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(antwort.content)) as paket:
        (xml_name,) = [n for n in paket.namelist() if n.endswith("Aussonderung.Aussonderung.0503.xml")]
        xml = paket.read(xml_name).decode()
        assert len(paket.namelist()) == 2
    assert "Aussonderung.Aussonderung.0503" in xml and "Radweg Hauptstraße" in xml
    assert SessionAuditLog.objects.filter(object_id=akte.pk, action="download").exists()

    # Ohne „Einstellungen verwalten“ oder ohne Sicht auf jedes Dokument: kein Paket
    lesend, _ = konto(welt.tenant, can_view_papers=True)
    assert angemeldet(lesend).get(adresse).status_code == 403
    SessionFile.objects.update(is_public=False)
    einsteller, _ = konto(welt.tenant, can_manage_settings=True, can_view_papers=True)
    assert angemeldet(einsteller).get(adresse).status_code == 404


def test_aussonderung_aus_der_geprueften_menge_und_nie_unvollstaendig(
    welt: Welt, monkeypatch: pytest.MonkeyPatch
) -> None:
    gutachten = welt.anlage()
    akte = welt.akte(welt.vorlage)
    adresse = welt.url(f"/ablage/{akte.pk}/aussonderung/")
    user = welt.verwaltung[0]

    # Nach der Sichtprüfung hinzugekommen (etwa eine nichtöffentliche Anlage): nicht im Paket
    welt.anlage("intern.pdf", b"%PDF-1.7 Intern")
    _, dokumente, geloescht = uebergabe.aussonderung(akte, nur={gutachten.pk})
    assert [angaben["file"] for angaben, _ in dokumente] == [str(gutachten.pk)] and geloescht == 0

    # Inhalt gespeichert, aber nicht lesbar: kein Paket, eine Meldung, kein Abruf im Protokoll
    monkeypatch.setattr(uebergabe, "_gelesen", lambda fassung: None)
    antwort = angemeldet(user).get(adresse, follow=True)
    assert [str(m) for m in antwort.context["messages"]] == [ablage_views.AUSSONDERUNG_UNLESBAR]
    assert not SessionAuditLog.objects.filter(object_id=akte.pk, action="download").exists()
    monkeypatch.undo()

    # Altbestand mit Dateiverweis, aber ohne lesbaren Inhalt, und ein Fehler erst beim Lesen: ebenso kein Paket
    def unlesbar(fassung: Any) -> bytes:
        raise OSError("Abschnitt beschädigt")

    def ohne_fassung(datei: Any) -> None:
        return None

    stoerungen: list[tuple[Any, str, Any]] = [
        (file_version_service, "ensure_current_version", ohne_fassung),
        (uebergabe, "_gelesen", unlesbar),
    ]
    for modul, name, ersatz in stoerungen:
        monkeypatch.setattr(modul, name, ersatz)
        antwort = angemeldet(user).get(adresse, follow=True)
        assert [str(m) for m in antwort.context["messages"]] == [ablage_views.AUSSONDERUNG_UNLESBAR]
        monkeypatch.undo()
    assert not SessionAuditLog.objects.filter(object_id=akte.pk, action="download").exists()

    # Aus Datenschutzgründen gelöscht: fehlt im Paket, das Protokoll nennt die Zahl
    SessionFileBlob.objects.filter(file_versions__session_file=gutachten).update(purged_at=timezone.now())
    assert angemeldet(user).get(adresse).status_code == 200
    eintrag = SessionAuditLog.objects.get(object_id=akte.pk, action="download")
    assert eintrag.changes["dokumente"] == 1 and eintrag.changes["ohne_inhalt"] == 1

    # Scheitert der Eintrag im Prüfprotokoll, gibt es kein Paket
    def kaputt(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("Protokoll nicht erreichbar")

    monkeypatch.setattr(session_audit, "log_event", kaputt)
    with pytest.raises(RuntimeError):
        angemeldet(user).get(adresse)


def test_xdomea_pakete_sind_reproduzierbar() -> None:
    kopf = {
        "transfer": "7f1c3f9e-0000-4000-8000-000000000001",
        "created_at": "2026-12-09T10:00:00+01:00",
        "tenant": {"id": "t", "name": "Stadt Musterstadt"},
        "record": {
            "id": "a",
            "kind": "vorgang",
            "title": "Radweg",
            "file_plan_mark": "01.02",
            "file_plan_title": "Straßen",
            "retention_years": 10,
            "disposal": "bewerten",
            "dms_id": "",
            "created_at": "2026-12-01T09:00:00+01:00",
            "updated_at": "2026-12-09T09:00:00+01:00",
        },
        "documents": [
            {
                "file": "f",
                "version": 1,
                "name": "plan.pdf",
                "mime_type": "application/pdf",
                "size": 3,
                "sha256": "x",
                "kind": "anlage",
                "status": "endgueltig",
                "confidentiality": "oeffentlich",
                "retention_years": 10,
                "dms_id": "",
                "created_at": "2026-12-01T09:00:00+01:00",
                "updated_at": "2026-12-09T09:00:00+01:00",
            }
        ],
    }
    eins = xdomea_paket.abgabe_0401(kopf, {"f": b"PDF"})
    zwei = xdomea_paket.abgabe_0401(kopf, {"f": b"PDF"})
    assert eins.inhalt == zwei.inhalt and eins.name == zwei.name
    assert eins.kennungen == {"f": "f"}
    assert eins.name == "7f1c3f9e-0000-4000-8000-000000000001_Abgabe.Abgabe.0401.zip"


def test_lange_dateinamen_sind_kennung_und_pfad_zugleich() -> None:
    """Datei mit Metadaten: ein langer Name wird einmal gekürzt (Endung bleibt), Kennung = Name im Ordner."""
    stamm = f"{uuid.uuid4()}_v12"
    name = datei.dateiname(stamm, "Stellungnahme " * 30 + ".pdf")
    assert len(name) == webdav.LAENGE
    assert name.startswith(f"{stamm}_Stellungnahme") and name.endswith(".pdf")
    assert webdav.adresse("https://dav.example.org/ablage", "akte", name).rsplit("/", 1)[1] == quote(name, safe="")
    assert datei.dateiname(stamm, "plan.pdf") == f"{stamm}_plan.pdf"
