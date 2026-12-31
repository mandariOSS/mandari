# SPDX-License-Identifier: AGPL-3.0-or-later
"""
DMS-Anbindung mit fremden Maßstäben (Issue #154): Die Nachrichten nach xdomea 4.0.0 gegen die amtlichen Schemadateien
aus dem XRepository, die Übergabe über CMIS 1.1 an Apache Chemistry OpenCMIS. Die übrigen Tests der Anbindung
(``apps/session/tests/test_ablage_dms.py``) arbeiten mit einer Nachbildung des DMS.
"""

from __future__ import annotations

import io
import os
import uuid
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from lxml import etree

from apps.events.models import IdempotencyKey
from apps.session.ablage import fuehrung, uebergabe
from apps.session.models import (
    FUEHRT_DMS,
    SessionAktenplanEintrag,
    SessionAktenplanRegel,
    SessionFile,
    SessionProtocol,
)
from apps.session.services import file_version_service
from apps.session.tests.befehle_hilfen import angemeldet
from apps.session.tests.test_ablage_dms import (
    ADAPTER,
    KENNWORT,
    Netz,
    Welt,
    _umgebung,  # noqa: F401 – Einstellungen und Erzeuger der Dokumente
    ereignisse,
    netz,  # noqa: F401 – WebDAV für die xdomea-Pakete
    zustellen,
)
from hub.adapters import anbindungen, ausgang
from hub.adapters.ausgang import ZustellError
from hub.adapters.models import Zustellung

pytestmark = pytest.mark.django_db

SCHEMA = Path(os.environ["DMS_NACHWEIS_SCHEMA"])
CMIS = os.environ["DMS_NACHWEIS_CMIS"]


@pytest.fixture
def welt() -> Welt:
    return Welt()


# =============================================================================
# xdomea gegen das amtliche Schema
# =============================================================================


class _Lokal(etree.Resolver):
    """Eingebundene Schemata nur aus dem Ordner, nie aus dem Netz."""

    def resolve(self, system_url: str, public_id: str, context: Any) -> Any:
        name = system_url.replace("\\", "/").rsplit("/", 1)[-1]
        return self.resolve_filename(str(SCHEMA / name), context)


def _schema(name: str) -> etree.XMLSchema:
    leser = etree.XMLParser(no_network=True)
    leser.resolvers.add(_Lokal())
    return etree.XMLSchema(etree.parse(str(SCHEMA / name), leser))


def _verstoesse(schema: etree.XMLSchema, paket: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(paket)) as archiv:
        (name,) = [n for n in archiv.namelist() if n.endswith((".0401.xml", ".0503.xml"))]
        nachricht = etree.fromstring(archiv.read(name))
        # Jede genannte Datei liegt im Paket
        genannt = nachricht.findall(".//{*}Primaerdokument/{*}Dateiname")
        assert {str(e.text) for e in genannt} == set(archiv.namelist()) - {name}
    schema.validate(nachricht)
    return [f"Zeile {fehler.line}: {fehler.message}" for fehler in schema.error_log]


@pytest.fixture
def akte_mit_allem(welt: Welt) -> Any:
    """Aktenplan mit Frist, Umlaute und Sonderzeichen, nichtöffentliches Dokument, unbekanntes Format, ohne Endung."""
    plan = SessionAktenplanEintrag.objects.create(
        tenant=welt.tenant, kennzeichen="61.20", titel="Straßen & Wege", aufbewahrung_jahre=30, aussonderung="bewerten"
    )
    SessionAktenplanRegel.objects.create(tenant=welt.tenant, eintrag=plan, aktenart="vorgang")
    for name in ("Gutachten Übergang <Süd>.pdf", "Lageplan.dwg"):
        welt.anlage(name, f"Inhalt {name}".encode())
    vermerk = welt.anlage("Vermerk", b"Inhalt Vermerk")
    vermerk.is_public = False
    vermerk.save(update_fields=["is_public"])
    return welt.akte(welt.vorlage)


@pytest.mark.parametrize("ausgestattet", [True, False], ids=["mit Aktenplan und Fristen", "nur Pflichtangaben"])
def test_abgabe_und_aussonderung_sind_gueltiges_xdomea(
    welt: Welt,
    netz: Netz,  # noqa: F811
    ausgestattet: bool,
    request: pytest.FixtureRequest,
) -> None:
    akte = request.getfixturevalue("akte_mit_allem") if ausgestattet else None
    if akte is None:
        welt.anlage()
        akte = welt.akte(welt.vorlage)
    welt.einstellen("xdomea")
    welt.anbinden("xdomea", **({"empfaenger": "Stadtarchiv Musterstadt"} if ausgestattet else {}))
    uebergabe.vorlage_freigegeben(welt.vorlage)
    zustellen("xdomea")
    (abgabe,) = netz.webdav.dateien.values()
    assert _verstoesse(_schema("xdomea-Nachrichten-AbgabeDurchfuehren.xsd"), abgabe) == []

    antwort = angemeldet(welt.verwaltung[0]).get(welt.url(f"/ablage/{akte.pk}/aussonderung/"))
    assert antwort.status_code == 200
    assert _verstoesse(_schema("xdomea-Nachrichten-AussonderungDurchfuehren.xsd"), antwort.content) == []


def test_schema_erkennt_einen_verstoss(welt: Welt, netz: Netz) -> None:  # noqa: F811
    """Gegenprobe: Fehlt ein Pflichtfeld, meldet das Schema es."""
    welt.anlage()
    welt.einstellen("xdomea")
    welt.anbinden("xdomea")
    uebergabe.vorlage_freigegeben(welt.vorlage)
    zustellen("xdomea")
    (inhalt,) = netz.webdav.dateien.values()
    with zipfile.ZipFile(io.BytesIO(inhalt)) as archiv:
        (name,) = [n for n in archiv.namelist() if n.endswith(".xml")]
        nachricht = etree.fromstring(archiv.read(name))
    kopf = nachricht.find("{*}nachrichtenkopf")
    assert kopf is not None
    nachricht.remove(kopf)
    assert not _schema("xdomea-Nachrichten-AbgabeDurchfuehren.xsd").validate(nachricht)


# =============================================================================
# CMIS gegen einen fremden Server
# =============================================================================


class Dms:
    """Blick in das CMIS-System von außen, ohne den Adapter."""

    def __init__(self, http: httpx.Client) -> None:
        self.http = http
        self.wurzel = str(next(iter(http.get(CMIS).raise_for_status().json().values()))["rootFolderUrl"])
        self.zielordner = f"Ratsinformation {uuid.uuid4().hex[:8]}"
        self._post(
            self.wurzel,
            {"cmisaction": "createFolder"},
            {"cmis:name": self.zielordner, "cmis:objectTypeId": "cmis:folder"},
        )

    def _post(self, adresse: str, felder: dict[str, str], eigenschaften: dict[str, str]) -> None:
        for nummer, (name, wert) in enumerate(eigenschaften.items()):
            felder |= {f"propertyId[{nummer}]": name, f"propertyValue[{nummer}]": wert}
        self.http.post(adresse, data=felder).raise_for_status()

    def dokumente(self, ordner: str) -> dict[str, tuple[str, bytes]]:
        """Marke → (Name, Inhalt) der Dokumente im Ordner."""
        kinder = self.http.get(
            self.wurzel, params={"objectId": ordner, "cmisselector": "children", "succinct": "true"}
        ).json()["objects"]
        gefunden = {}
        for kind in kinder:
            eigenschaften = kind["object"]["succinctProperties"]
            inhalt = self.http.get(
                self.wurzel, params={"objectId": eigenschaften["cmis:objectId"], "cmisselector": "content"}
            )
            gefunden[eigenschaften["cmis:description"]] = (eigenschaften["cmis:name"], inhalt.content)
        return gefunden

    def ordner(self) -> list[str]:
        """Namen der Ordner im Zielordner."""
        antwort = self.http.get(
            f"{self.wurzel}/{self.zielordner}", params={"cmisselector": "children", "succinct": "true"}
        )
        return [k["object"]["succinctProperties"]["cmis:name"] for k in antwort.json()["objects"]]


@pytest.fixture
def echtes_dms(welt: Welt, settings: Any) -> Iterator[Dms]:
    settings.ADAPTER_ERLAUBTE_HOSTS = [urlsplit(CMIS).hostname]
    settings.ADAPTER_HTTP_ERLAUBT = True
    with httpx.Client(auth=("mandari", KENNWORT), timeout=30) as http:
        dms = Dms(http)
        welt.einstellen("cmis", zeitpunkt_sitzung="ladung")
        _anbinden(welt, dms.zielordner)
        yield dms


def _anbinden(welt: Welt, ordner: str) -> Any:
    return anbindungen.speichern(
        welt.mandant,
        ADAPTER["cmis"],
        aktiv=True,
        adresse=CMIS,
        einstellungen={"benutzer": "mandari", "ordner": ordner, "oeffnen": "https://dms.example.org/dokument/{id}"},
        zugang={"passwort": KENNWORT},
    )


def test_vorgangsakte_liegt_vollstaendig_im_dms(welt: Welt, echtes_dms: Dms) -> None:
    gross = b"%PDF-1.7 " + b"x" * 3_000_000
    gutachten = welt.anlage("Gutachten Übergang: Süd/Nord.pdf", gross)
    karte = welt.anlage("karte.pdf", b"%PDF-1.7 Karte")
    akte = welt.akte(welt.vorlage)
    (neu,) = uebergabe.vorlage_freigegeben(welt.vorlage)
    (ereignis,) = ereignisse()
    zustellen("cmis", ereignis)

    neu.refresh_from_db()
    akte.refresh_from_db()
    gutachten.refresh_from_db()
    assert (neu.status, gutachten.fuehrung) == ("uebergeben", FUEHRT_DMS)
    assert gutachten.dms_link.startswith("https://dms.example.org/dokument/")
    assert echtes_dms.ordner() == [f"V 2026 001 Radweg Hauptstraße [{str(akte.pk)[:8]}]"]
    abgelegt = echtes_dms.dokumente(akte.dms_kennung)
    assert {marke: inhalt for marke, (_, inhalt) in abgelegt.items()} == {
        f"mandari:{gutachten.pk}:1": gross,
        f"mandari:{karte.pk}:1": b"%PDF-1.7 Karte",
    }
    assert all(name.endswith(" Fassung 1).pdf") for name, _ in abgelegt.values())

    # Ausfall zwischen Ablage und Rückmeldung: Die Wiederholung findet die Dokumente und legt nichts doppelt an
    Zustellung.objects.all().delete()
    IdempotencyKey.objects.filter(key__startswith=str(neu.pk)).delete()
    neu.status, neu.abgeschlossen_am, neu.dms_kennung = "laeuft", None, ""
    neu.save(update_fields=["status", "abgeschlossen_am", "dms_kennung"])
    zustellen("cmis", ereignis)
    neu.refresh_from_db()
    assert neu.status == "uebergeben" and echtes_dms.dokumente(akte.dms_kennung) == abgelegt

    # Neue Fassung: kommt in denselben Ordner dazu
    file_version_service.replace_content(
        karte,
        SimpleUploadedFile("karte.pdf", b"%PDF-1.7 Karte neu", content_type="application/pdf"),
        user=None,
        mime_type="application/pdf",
        text_content="",
    )
    fuehrung.neue_fassung(karte)
    uebergabe.von_hand(akte)
    zustellen("cmis")
    assert echtes_dms.dokumente(akte.dms_kennung)[f"mandari:{karte.pk}:2"][1] == b"%PDF-1.7 Karte neu"
    assert len(echtes_dms.ordner()) == 1


def test_sitzungsakte_mit_einladung_anlage_und_niederschrift(welt: Welt, echtes_dms: Dms) -> None:
    welt.anlage("karte.pdf", b"%PDF-1.7 Karte", meeting=welt.sitzung)
    uebergabe.ladung_versandt(welt.sitzung, "invitation")
    zustellen("cmis")
    uebergabe.niederschrift_genehmigt(SessionProtocol.objects.create(meeting=welt.sitzung, status="approved"))
    zustellen("cmis")
    akte = welt.akte(welt.sitzung)
    akte.refresh_from_db()
    assert sorted(inhalt for _, inhalt in echtes_dms.dokumente(akte.dms_kennung).values()) == [
        b"%PDF-1.7 Einladung",
        b"%PDF-1.7 Karte",
        b"%PDF-1.7 Niederschrift",
    ]
    assert set(SessionFile.objects.values_list("fuehrung", flat=True)) == {FUEHRT_DMS}


def test_verbindung_pruefen(welt: Welt, echtes_dms: Dms) -> None:
    adapter = ausgang.adapter(ADAPTER["cmis"])
    assert adapter is not None
    adapter.verbindung_pruefen(anbindungen.holen(welt.mandant, ADAPTER["cmis"]))
    assert echtes_dms.ordner() == []
    with pytest.raises(ZustellError) as fehler:
        adapter.verbindung_pruefen(_anbinden(welt, "Gibt es nicht"))
    assert fehler.value.code == "ordner_fehlt"
