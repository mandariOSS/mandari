# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Dateien an Dokumenten als Befehle (Issue #1590): ``apps/work/befehle/antrag_dateien.py``.

``work.document.import`` (PDF und DOCX übernehmen) und ``work.document_attachment.create``, ``.rename`` und ``.delete``
laufen auf beiden Wegen durch dieselbe Fachfunktion: aus den Seiten ``/work/<organisation>/documents/import/`` und den
Anhängen im Editor, und über ``POST /api/mandari/v1/work/<organisation>/befehle/<befehl>/v1``, Dateien dort als Teile
``attachment`` einer Anfrage mit ``multipart/form-data``. Dazu die Ablehnungen: Recht fehlt, fremde Organisation,
ungültiger Inhalt, ungeeignete oder fehlende Datei. Zum Schluss ein PDF-Briefkopf über die Schnittstelle (#1638).
"""

from __future__ import annotations

import hashlib
import io
import json
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import docx
import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.common.tests.factories import OrganizationFactory
from apps.work import befehle
from apps.work.befehle import antrag_dateien
from apps.work.befehle import dokument_einstellungen as einstellungen
from apps.work.motions import attachments
from apps.work.motions.import_service import IMPORT_FAILED_MESSAGE
from apps.work.motions.models import Motion, MotionDocument, MotionType, OrganizationLetterhead

from .befehlshilfen import angemeldet, api, ist_freigegebene_fachfunktion, meldungen, mit_token, protokoll

pytestmark = pytest.mark.django_db

RECHTE = ["dashboard.view", "motions.view", "motions.create", "motions.edit"]
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PDF = b"%PDF-1.4 Lageplan"
HTMX = {"HX-Request": "true"}


@pytest.fixture(autouse=True)
def _umgebung(tmp_path: Path, settings: Any) -> Iterator[None]:
    settings.MEDIA_ROOT = tmp_path
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def mitglied(org: Any, make_member: Any) -> Any:
    return make_member(org, RECHTE, email="mitglied@example.org")


@pytest.fixture
def antrag(org: Any, mitglied: Any) -> Motion:
    return Motion.objects.create(organization=org, author=mitglied, title="Radweg", visibility="organization")


def _docx(text: str = "Der Rat beschließt, 50 Bäume zu pflanzen.") -> bytes:
    dokument = docx.Document()
    dokument.add_heading("Antrag: Mehr Bäume", 1)
    dokument.add_paragraph(text)
    puffer = io.BytesIO()
    dokument.save(puffer)
    return puffer.getvalue()


def _angabe(name: str, inhalt: bytes) -> dict[str, Any]:
    return {"name": name, "size": len(inhalt), "sha256": hashlib.sha256(inhalt).hexdigest()}


def _mit_dateien(user: Any, org: Any, befehl: str, inhalt: dict[str, Any], dateien: dict[str, bytes]) -> Any:
    """Befehl über die Schnittstelle als ``multipart/form-data``: Inhalt im Teil body, je Datei ein Teil attachment."""
    teile = [SimpleUploadedFile(name, daten) for name, daten in dateien.items()]
    return angemeldet(user).post(
        f"/api/mandari/v1/work/{org.slug}/befehle/{befehl}/v1",
        data={"body": json.dumps(inhalt), "attachment": teile},
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )


def _editor_url(org: Any, motion: Motion, suffix: str) -> str:
    return f"/work/{org.slug}/documents/{motion.id}/{suffix}"


# =============================================================================
# Dokumente aus PDF oder DOCX übernehmen
# =============================================================================


class TestImport:
    def test_oberflaeche_legt_dokument_an_und_meldet_fehlschlaege(self, org: Any, mitglied: Any) -> None:
        typ = MotionType.objects.create(organization=org, name="Antrag", slug="antrag")
        gut = SimpleUploadedFile("baeume.docx", _docx(), content_type=DOCX)
        kaputt = SimpleUploadedFile("kaputt.docx", b"PK\x03\x04 kein Word", content_type=DOCX)
        programm = SimpleUploadedFile("programm.exe", b"MZ", content_type="application/octet-stream")
        antwort = angemeldet(mitglied.user).post(
            f"/work/{org.slug}/documents/import/",
            {"import_files": [gut, kaputt, programm], "document_type": str(typ.pk), "visibility": "organization"},
        )

        motion = Motion.objects.get(organization=org)
        assert antwort.status_code == 302
        assert antwort["Location"] == f"/work/{org.slug}/documents/{motion.pk}/"
        texte = meldungen(antwort)
        assert any(t.startswith("'programm.exe' übersprungen: Dateityp") for t in texte), texte
        assert f"Import fehlgeschlagen: {IMPORT_FAILED_MESSAGE}" in texte
        assert "Dokument 'Baeume' erfolgreich importiert." in texte
        assert (motion.title, motion.document_type, motion.visibility, motion.author) == (
            "Baeume",
            typ,
            "private",  # Teilen nur mit dem Recht dazu, wie beim Anlegen
            mitglied,
        )
        assert "50 Bäume" in (motion.content or "")
        assert motion.documents.get().filename == "baeume.docx"
        assert protokoll(org, motion, "create").changes == {"importiert": True, "weg": "oberflaeche"}

    def test_formular_traegt_den_idempotenzschluessel(self, org: Any, mitglied: Any) -> None:
        for neues_design in (False, True):
            org.work_new_design = neues_design
            org.save(update_fields=["work_new_design"])
            seite = angemeldet(mitglied.user).get(f"/work/{org.slug}/documents/import/")
            assert 'name="idempotency_key"' in seite.content.decode()

    def test_schnittstelle_mit_dateien(self, org: Any, mitglied: Any) -> None:
        daten = _docx()
        antwort = _mit_dateien(
            mitglied.user,
            org,
            antrag_dateien.IMPORTIEREN,
            {"files": [_angabe("baeume.docx", daten), _angabe("kaputt.docx", b"PK kaputt")]},
            {"baeume.docx": daten, "kaputt.docx": b"PK kaputt"},
        )
        assert antwort.status_code == 201, antwort.content
        motion = Motion.objects.get(organization=org)
        assert antwort.json()["data"] == {
            "documents": [str(motion.pk)],
            "files": [{"index": 0, "document": str(motion.pk)}, {"index": 1, "error": "unlesbar"}],
        }
        # Mit der Browser-Sitzung ist der Weg die Oberfläche; mit Access-Token siehe test_schnittstelle_mit_token
        assert protokoll(org, motion, "create").changes["weg"] == "oberflaeche"

    def test_ungeeignete_oder_fehlende_datei_422(self, org: Any, mitglied: Any) -> None:
        ungeeignet = _mit_dateien(
            mitglied.user,
            org,
            antrag_dateien.IMPORTIEREN,
            {"files": [_angabe("antrag.odt", b"PK odt")]},
            {"antrag.odt": b"PK odt"},
        )
        assert ungeeignet.status_code == 422
        (fehler,) = ungeeignet.json()["errors"]
        assert fehler["pointer"] == "/files/0" and "als DOCX oder PDF speichern" in fehler["detail"]
        ohne_datei = api(mitglied.user, org, antrag_dateien.IMPORTIEREN, {"files": [_angabe("a.docx", b"x")]})
        assert ohne_datei.status_code == 422
        assert ohne_datei.json()["errors"] == [{"pointer": "/files/0", "detail": "Datei fehlt"}]
        assert not Motion.objects.exists()

    def test_ohne_recht_und_fremde_organisation(self, org: Any, make_member: Any) -> None:
        lesend = make_member(org, ["dashboard.view", "motions.view"])
        inhalt = {"files": [_angabe("a.docx", b"x")]}
        antwort = api(lesend.user, org, antrag_dateien.IMPORTIEREN, inhalt)
        assert antwort.status_code == 403 and antwort.json()["detail"] == befehle.KEIN_RECHT
        fremd = make_member(OrganizationFactory(), RECHTE)  # type: ignore[no-untyped-call]
        ohne_zugang = api(fremd.user, org, antrag_dateien.IMPORTIEREN, inhalt)
        assert ohne_zugang.status_code == 403 and ohne_zugang.json()["detail"] == befehle.KEIN_ZUGANG


# =============================================================================
# Anhänge
# =============================================================================


class TestAnhaenge:
    def test_oberflaeche_hochladen_umbenennen_entfernen(
        self, org: Any, antrag: Motion, mitglied: Any, django_capture_on_commit_callbacks: Any
    ) -> None:
        client = angemeldet(mitglied.user)
        hochgeladen = client.post(
            _editor_url(org, antrag, "upload/"),
            {
                "file": [
                    SimpleUploadedFile("Lageplan.pdf", PDF),
                    SimpleUploadedFile("seite.html", b"<script>"),
                ]
            },
            headers=HTMX,
        )
        html = hochgeladen.content.decode()
        assert "Anhang hinzugefügt." in html and "„seite.html“: Dateityp" in html
        anhang = MotionDocument.objects.get(motion=antrag)
        assert (anhang.filename, anhang.uploaded_by) == ("Lageplan.pdf", mitglied)
        assert protokoll(org, anhang, "create").changes == {"weg": "oberflaeche"}
        assert html.count('name="idempotency_key"') == 3  # Hochladen, Umbenennen, Entfernen

        umbenannt = client.post(
            _editor_url(org, antrag, f"files/{anhang.id}/rename/"), {"filename": "Nord"}, headers=HTMX
        )
        assert "Anhang umbenannt." in umbenannt.content.decode()
        anhang.refresh_from_db()
        assert anhang.filename == "Nord.pdf"
        leer = client.post(_editor_url(org, antrag, f"files/{anhang.id}/rename/"), {"filename": " "}, headers=HTMX)
        assert "Bitte einen Namen angeben." in leer.content.decode()

        with django_capture_on_commit_callbacks(execute=True):
            entfernt = client.post(_editor_url(org, antrag, f"files/{anhang.id}/delete/"), headers=HTMX)
        assert "Anhang entfernt." in entfernt.content.decode()
        assert not MotionDocument.objects.filter(pk=anhang.pk).exists()

    def test_hoechstzahl_der_anhaenge(self, org: Any, antrag: Motion, mitglied: Any, monkeypatch: Any) -> None:
        monkeypatch.setattr(attachments, "MAX_ATTACHMENTS", 1)
        antwort = angemeldet(mitglied.user).post(
            _editor_url(org, antrag, "upload/"),
            {"file": [SimpleUploadedFile("a.pdf", PDF), SimpleUploadedFile("b.pdf", b"%PDF-1.4 b")]},
            headers=HTMX,
        )
        html = antwort.content.decode()
        assert "Anhang hinzugefügt." in html and f"„b.pdf“: {attachments.zu_viele()}" in html
        assert list(MotionDocument.objects.filter(motion=antrag).values_list("filename", flat=True)) == ["a.pdf"]

    def test_schnittstelle(self, org: Any, antrag: Motion, mitglied: Any) -> None:
        angelegt = _mit_dateien(
            mitglied.user,
            org,
            antrag_dateien.ANHAENGEN,
            {"document": str(antrag.pk), "files": [_angabe("Plan.pdf", PDF)]},
            {"Plan.pdf": PDF},
        )
        assert angelegt.status_code == 201, angelegt.content
        anhang = MotionDocument.objects.get(motion=antrag)
        assert angelegt.json()["data"] == {"attachments": [str(anhang.pk)], "over_limit": []}
        assert anhang.mime_type == "application/pdf" and anhang.file.read() == PDF

        kennung = {"document_attachment": str(anhang.pk)}
        umbenannt = api(mitglied.user, org, antrag_dateien.UMBENENNEN, {**kennung, "filename": "Lageplan"})
        assert umbenannt.status_code == 201 and umbenannt.json()["data"] == {"document": str(antrag.pk)}
        anhang.refresh_from_db()
        assert anhang.filename == "Lageplan.pdf"
        assert protokoll(org, anhang, "update").changes == {"weg": "oberflaeche"}

        assert api(mitglied.user, org, antrag_dateien.ENTFERNEN, kennung).status_code == 201
        assert not MotionDocument.objects.filter(pk=anhang.pk).exists()

    def test_schnittstelle_mit_token(self, org: Any, antrag: Motion, mitglied: Any) -> None:
        anhang = MotionDocument.objects.create(
            motion=antrag, file=SimpleUploadedFile("Plan.pdf", PDF), filename="Plan.pdf", file_size=len(PDF)
        )
        antwort, anwendung = mit_token(
            mitglied.user, org, antrag_dateien.UMBENENNEN, {"document_attachment": str(anhang.pk), "filename": "Süd"}
        )
        assert antwort.status_code == 201, antwort.content
        assert protokoll(org, anhang, "update").changes == {"weg": "schnittstelle", "anwendung": anwendung}

    def test_ablehnungen(self, org: Any, antrag: Motion, mitglied: Any, make_member: Any) -> None:
        anhang = MotionDocument.objects.create(
            motion=antrag, file=SimpleUploadedFile("Plan.pdf", PDF), filename="Plan.pdf", file_size=len(PDF)
        )
        kennung = {"document_attachment": str(anhang.pk)}
        # Ungeeignete Datei, leerer Name, ungültiger Inhalt
        ungeeignet = _mit_dateien(
            mitglied.user,
            org,
            antrag_dateien.ANHAENGEN,
            {"document": str(antrag.pk), "files": [_angabe("seite.html", b"<p>")]},
            {"seite.html": b"<p>"},
        )
        assert ungeeignet.status_code == 422 and ungeeignet.json()["errors"][0]["pointer"] == "/files/0"
        leer = api(mitglied.user, org, antrag_dateien.UMBENENNEN, {**kennung, "filename": "  "})
        assert leer.status_code == 422 and leer.json()["detail"] == "Bitte einen Namen angeben."
        assert api(mitglied.user, org, antrag_dateien.ENTFERNEN, {"document_attachment": "kein"}).status_code == 422

        # Ohne Recht 403; ohne Bearbeitungsrecht am Dokument 403
        lesend = make_member(org, ["dashboard.view", "motions.view"])
        assert api(lesend.user, org, antrag_dateien.ENTFERNEN, kennung).status_code == 403
        privat = Motion.objects.create(organization=org, author=mitglied, title="Privat", visibility="private")
        fremder_anhang = MotionDocument.objects.create(
            motion=privat, file=SimpleUploadedFile("x.pdf", PDF), filename="x.pdf", file_size=len(PDF)
        )
        andere = make_member(org, RECHTE)
        ohne_zugriff = api(andere.user, org, antrag_dateien.ENTFERNEN, {"document_attachment": str(fremder_anhang.pk)})
        assert ohne_zugriff.status_code == 403

        # Anhang einer anderen Organisation: 404
        fremde_org = OrganizationFactory()  # type: ignore[no-untyped-call]
        fremdes_mitglied = make_member(fremde_org, RECHTE)
        assert api(fremdes_mitglied.user, fremde_org, antrag_dateien.ENTFERNEN, kennung).status_code == 404
        assert MotionDocument.objects.filter(pk__in=[anhang.pk, fremder_anhang.pk]).count() == 2


# =============================================================================
# PDF-Briefkopf über die Schnittstelle (seit #1638 ohne Sonderweg)
# =============================================================================


def test_pdf_briefkopf_ueber_die_schnittstelle(org: Any, make_member: Any) -> None:
    verwaltung = make_member(org, ["organization.edit"])
    briefkopf = b"%PDF-1.4 Briefkopf"
    antwort = _mit_dateien(
        verwaltung.user,
        org,
        einstellungen.BRIEFKOPF_ANLEGEN,
        {"name": "Fraktion", "kind": "pdf", "pdf_file": _angabe("kopf.pdf", briefkopf)},
        {"kopf.pdf": briefkopf},
    )
    assert antwort.status_code == 201, antwort.content
    angelegt = OrganizationLetterhead.objects.get(pk=antwort.json()["aggregate_id"])
    assert angelegt.kind == "pdf" and angelegt.pdf_file.read() == briefkopf


@pytest.mark.parametrize(
    ("name", "fachfunktion"),
    [
        (antrag_dateien.IMPORTIEREN, antrag_dateien.importieren),
        (antrag_dateien.ANHAENGEN, antrag_dateien.anhaengen),
        (antrag_dateien.UMBENENNEN, antrag_dateien.umbenennen),
        (antrag_dateien.ENTFERNEN, antrag_dateien.entfernen),
    ],
)
def test_ein_weg_je_befehl(name: str, fachfunktion: Any) -> None:
    assert ist_freigegebene_fachfunktion(name, fachfunktion)
