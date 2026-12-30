# SPDX-License-Identifier: AGPL-3.0-or-later
"""Ein Export von Anfang bis Ende (Issue #1795): Paket nach BagIt, Dateien, Persönliches, Fehler, Mandantentrennung."""

from __future__ import annotations

import io
import zipfile
from datetime import datetime
from typing import Any

import pytest
from django.core.files.base import ContentFile

from apps.common.tests.factories import MembershipFactory, OrganizationFactory
from apps.session.models import SessionFile, SessionPaper, SessionTenant
from apps.session.services import file_version_service
from apps.work.motions.models import Motion, MotionDocument
from hub.export.paket import Paket, dateiname
from hub.export.tests.pakete import Export, pruefe_paket
from hub.export.zipstrom import VORLAUF, Zipstrom

#: Fabriken ohne Typangaben
neue_mitgliedschaft: Any = MembershipFactory
neue_organisation: Any = OrganizationFactory
pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _ablage(settings: Any, tmp_path: Any) -> None:
    settings.MEDIA_ROOT = str(tmp_path)


def test_organisation_mit_dokument_und_anlage() -> None:
    organisation = neue_organisation(name="Fraktion Grün/Offen", slug="gruen")
    mitglied: Any = neue_mitgliedschaft(organization=organisation)
    dokument = Motion.objects.create(
        organization=organisation, author=mitglied, title="Mehr Bänke", visibility="organization"
    )
    anlage = MotionDocument(motion=dokument, filename="Lageplan: Süd.pdf")
    anlage.file.save("x.pdf", ContentFile(b"%PDF-1.4 Lageplan"), save=True)
    export = Export(organisation)
    pruefe_paket(export)

    [zeile] = export.json("data/work/Motion.json")
    assert zeile["type"] == "mandari:work.Motion"
    assert zeile["title"] == "Mehr Bänke"
    assert zeile["author"] == str(mitglied.pk)
    [datei] = export.json("data/work/MotionDocument.json")
    # Doppelpunkt ist unter Windows im Dateinamen nicht erlaubt; der Datensatz nennt den ursprünglichen Namen
    assert datei["filename"] == "Lageplan: Süd.pdf"
    assert datei["file"] == "data/work/dateien/MotionDocument/Lageplan_ Süd.pdf"
    assert export.lesen(datei["file"]) == b"%PDF-1.4 Lageplan"
    konten = {konto["id"]: konto for konto in export.json("data/konten.json")}
    assert konten[str(mitglied.user_id)]["email"] == mitglied.user.email
    assert set(konten[str(mitglied.user_id)]) == {"type", "id", "first_name", "last_name", "email"}

    angaben = export.json("mandari-export.json")
    assert (angaben["format"], angaben["version"]) == ("mandari-export", "1.0")
    arten = {eintrag["type"]: eintrag for eintrag in angaben["models"]}
    assert arten["mandari:work.MotionDocument"]["records"] == arten["mandari:work.MotionDocument"]["files"] == 1
    assert angaben["errors"] == []
    seite = export.lesen("LIESMICH.html").decode("utf-8")
    assert "Fraktion Grün/Offen" in seite
    assert "data/work/Motion.json" in seite


def test_nur_die_eigene_organisation() -> None:
    eine, andere = neue_organisation(name="Eine", slug="eine"), neue_organisation(name="Andere", slug="andere")
    for organisation in (eine, andere):
        Motion.objects.create(
            organization=organisation,
            author=neue_mitgliedschaft(organization=organisation),
            title=f"Antrag {organisation.name}",
            visibility="organization",
        )
    export = Export(eine)
    alles = b"".join(export.lesen(pfad) for pfad in export.dateien).decode("utf-8")
    assert "Antrag Eine" in alles
    assert "Antrag Andere" not in alles
    assert str(andere.pk) not in alles


def test_privates_dokument_ohne_inhalt() -> None:
    organisation = neue_organisation()
    mitglied: Any = neue_mitgliedschaft(organization=organisation)
    dokument = Motion.objects.create(
        organization=organisation, author=mitglied, title="Nur für mich", visibility="private"
    )
    anlage = MotionDocument(motion=dokument, filename="geheim.txt")
    anlage.file.save("x.txt", ContentFile(b"Streng privat"), save=True)
    export = Export(organisation)
    [zeile] = export.json("data/work/Motion.json")
    assert zeile["withheld"] == "personal"
    assert zeile["author"] == str(mitglied.pk)
    assert "title" not in zeile
    alles = b"".join(export.lesen(pfad) for pfad in export.dateien).decode("utf-8")
    for inhalt in ("Nur für mich", "geheim.txt", "Streng privat"):
        assert inhalt not in alles
    arten = {eintrag["type"]: eintrag for eintrag in export.json("mandari-export.json")["models"]}
    assert arten["mandari:work.Motion"]["withheld"] == 1


def test_fehlende_datei_haelt_den_export_nicht_auf() -> None:
    organisation = neue_organisation()
    dokument = Motion.objects.create(
        organization=organisation,
        author=neue_mitgliedschaft(organization=organisation),
        title="A",
        visibility="organization",
    )
    anlage = MotionDocument(motion=dokument, filename="weg.txt")
    anlage.file.save("x.txt", ContentFile(b"Inhalt"), save=True)
    anlage.file.storage.delete(str(anlage.file.name))
    export = Export(organisation)
    pruefe_paket(export)
    [fehler] = export.json("mandari-export.json")["errors"]
    assert fehler["object"] == "work.MotionDocument"
    assert "nicht vorhanden" in fehler["reason"]
    assert "nicht vorhanden" in export.lesen("LIESMICH.html").decode("utf-8")


def test_unlesbarer_wert_haelt_den_export_nicht_auf() -> None:
    organisation = neue_organisation()
    dokument = Motion.objects.create(
        organization=organisation,
        author=neue_mitgliedschaft(organization=organisation),
        title="A",
        visibility="organization",
    )
    Motion.objects.filter(pk=dokument.pk).update(content_encrypted=b"\x00" * 40)
    export = Export(organisation)
    [zeile] = export.json("data/work/Motion.json")
    assert zeile["title"] == "A"
    assert zeile["content"] is None
    assert [fehler["reason"] for fehler in export.lauf.fehler] == [
        "content: nicht lesbar",
        "data/dokumente: Dokument ließ sich nicht erzeugen",
    ]


def test_session_anlage_und_ihre_fassungen_einmal_im_paket() -> None:
    mandant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")
    vorlage = SessionPaper.objects.create(tenant=mandant, name="Haushalt", is_public=False)
    anlage = SessionFile(tenant=mandant, paper=vorlage, name="Haushalt.pdf")
    anlage.file.save("Haushalt.pdf", ContentFile(b"%PDF Haushalt"), save=True)
    assert file_version_service
    export = Export(mandant)
    pruefe_paket(export)
    [zeile] = export.json("data/session/SessionFile.json")
    [inhalt] = export.json("data/session/SessionFileBlob.json")
    assert zeile["file"] == inhalt["file"] == "data/session/dateien/SessionFile/Haushalt.pdf"
    assert export.lesen(zeile["file"]) == b"%PDF Haushalt"
    [nichtoeffentlich] = export.json("data/session/SessionPaper.json")
    assert nichtoeffentlich["name"] == "Haushalt"


def test_pruefprotokoll_nur_mit_recht() -> None:
    mandant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")
    SessionPaper.objects.create(tenant=mandant, name="Haushalt")
    mit, ohne = Export(mandant), Export(mandant, mit_pruefprotokoll=False)
    assert "data/session/SessionAuditLog.json" in mit.dateien
    assert "data/session/SessionAuditLog.json" not in ohne.dateien
    assert "Recht" in ohne.json("mandari-export.json")["omitted_models"]["session.SessionAuditLog"]
    assert "session.SessionAuditLog" not in mit.json("mandari-export.json")["omitted_models"]


# --- Paket und ZIP -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "erwartet"),
    [
        ("Vorlage 12/2026.pdf", "Vorlage 12_2026.pdf"),
        ("..\\..\\etc\\passwd", "_.._etc_passwd"),
        ("CON.txt", "datei-CON.txt"),
        ("  ", "datei"),
        ("100 % sicher.txt", "100 _ sicher.txt"),
        ("ü" * 200 + ".docx", "ü" * 95 + ".docx"),
    ],
)
def test_dateiname(name: str, erwartet: str) -> None:
    assert dateiname(name) == erwartet


def test_gleiche_namen_bekommen_eine_nummer() -> None:
    paket = Paket("export", datetime(2026, 1, 1))
    assert paket.freier_pfad("d", "Plan.pdf") == "d/Plan.pdf"
    assert paket.freier_pfad("d", "PLAN.pdf") == "d/PLAN (2).pdf"
    assert paket.freier_pfad("e", "Plan.pdf") == "e/Plan.pdf"


def test_zipstrom_grosse_und_kleine_eintraege() -> None:
    strom = Zipstrom(datetime(2026, 5, 4, 9, 30))
    gross = [b"a" * 1024 * 1024] * (VORLAUF // (1024 * 1024) + 2)
    daten = b"".join([*strom.eintrag("klein.txt", [b"Hallo"]), *strom.eintrag("gross.bin", iter(gross)), *strom.ende()])
    with zipfile.ZipFile(io.BytesIO(daten)) as archiv:
        assert archiv.testzip() is None
        assert archiv.read("klein.txt") == b"Hallo"
        assert archiv.read("gross.bin") == b"".join(gross)
