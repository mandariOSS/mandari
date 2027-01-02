# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Word-Hausvorlagen für Einladung, Niederschrift und Beschlussauszug (Issue #1902): Muster, Befehle mit Ablehnungen,
Ausgabe als Word und PDF samt Rückfall auf das Layout von mandari, Trennung öffentlich und nichtöffentlich, mehrere
Körperschaften und die Seite in den Einstellungen.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import uuid
from collections.abc import Iterator
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from docx import Document

from apps.common import pdf_chromium, pdf_word, wordvorlage
from apps.session.befehle import dokumentvorlagen as befehle
from apps.session.models import (
    SessionAgendaItem,
    SessionAuditLog,
    SessionBody,
    SessionDocumentTemplate,
    SessionMeeting,
    SessionOrganization,
    SessionProtocol,
    SessionTenant,
)
from apps.session.services import body_service, dokumentvorlagen, invitation_service, protocol_service
from apps.session.services import resolution_service as beschluesse

from .befehle_hilfen import angemeldet, api, konto, pruefe_ablehnungen, pruefe_freigabe

pytestmark = pytest.mark.django_db

ARTEN = list(dokumentvorlagen.ARTEN)


@pytest.fixture(autouse=True)
def _umgebung(settings: Any, tmp_path: Any) -> Iterator[None]:
    cache.clear()
    settings.MEDIA_ROOT = str(tmp_path)
    settings.GOTENBERG_URL = ""
    yield
    cache.clear()


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(
        name="Stadt Musterstadt", slug="musterstadt", address="Rathausplatz 1\n12345 Ort"
    )


@pytest.fixture
def fremd() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Fremdstadt", slug="fremdstadt")


@pytest.fixture
def verwaltung(tenant: SessionTenant) -> Any:
    return konto(tenant, can_manage_settings=True)[0]


@pytest.fixture
def sitzung(tenant: SessionTenant) -> SessionMeeting:
    gremium = SessionOrganization.objects.create(tenant=tenant, name="Bauausschuss", organization_type="committee")
    sitzung = SessionMeeting.objects.create(
        tenant=tenant,
        organization=gremium,
        name="4. Sitzung",
        start=timezone.make_aware(timezone.datetime(2027, 1, 12, 18, 0)),  # type: ignore[attr-defined]
        location="Rathaus",
        is_public=True,
    )
    SessionAgendaItem.objects.create(
        meeting=sitzung,
        number="1",
        order=1,
        name="Radweg",
        is_public=True,
        vote_result="approved",
        votes_yes=9,
        votes_no=2,
        votes_abstain=1,
        resolution_text="Der Radweg wird gebaut.",
        protocol_note="Die Verwaltung stellt die Planung vor.",
    )
    SessionAgendaItem.objects.create(meeting=sitzung, number="2", order=2, name="Grundstück Hafen", is_public=False)
    return sitzung


@pytest.fixture
def protokoll(sitzung: SessionMeeting) -> SessionProtocol:
    return SessionProtocol.objects.create(meeting=sitzung, status="draft", content="Ordnungsgemäß geladen.")


def _word(*absaetze: str) -> bytes:
    doc = Document()
    for absatz in absaetze:
        doc.add_paragraph(absatz)
    ausgabe = io.BytesIO()
    doc.save(ausgabe)
    return ausgabe.getvalue()


#: Kleinste zulässige Einladung mit eigenem Text, an dem die Tests die Hausvorlage erkennen
EINLADUNG = _word(
    "HAUSVORLAGE {titel}", "{sitzung_datum}", "{je_top}", "{teil}", "{top_nummer} {top_betreff}", "{ende_top}"
)


def _text(daten: bytes) -> str:
    doc = Document(io.BytesIO(daten))
    zeilen = [absatz.text for absatz in doc.paragraphs]
    zeilen += [zelle.text for tabelle in doc.tables for zeile in tabelle.rows for zelle in zeile.cells]
    return "\n".join(zeilen)


def _hinterlegen(tenant: SessionTenant, art: str, daten: bytes, body: SessionBody | None = None) -> None:
    vorlage = SessionDocumentTemplate(
        tenant=tenant, body=body or body_service.default_body(tenant), kind=art, name="Hausvorlage.docx"
    )
    vorlage.file.save("vorlage.docx", io.BytesIO(daten), save=False)  # type: ignore[arg-type]
    vorlage.save()


def _senden(konto: Any, tenant: SessionTenant, daten: bytes, name: str = "Haus.docx", **inhalt: Any) -> Any:
    angabe = {"name": name, "size": len(daten), "sha256": hashlib.sha256(daten).hexdigest()}
    return angemeldet(konto).post(
        f"/api/mandari/v1/session/{tenant.slug}/befehle/{befehle.SPEICHERN}/v1",
        data={
            "body": json.dumps({"kind": "invitation", **inhalt, "upload": angabe}),
            "attachment": SimpleUploadedFile("upload.bin", daten),
        },
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )


def _adresse(tenant: SessionTenant, name: str = "", art: str = "einladung", **angaben: str) -> str:
    ziel = reverse(f"session:settings_document_template{name}", kwargs={"tenant_slug": tenant.slug, "art": art})
    return ziel + ("?" + "&".join(f"{k}={v}" for k, v in angaben.items()) if angaben else "")


class TestMuster:
    @pytest.mark.parametrize("art", ARTEN)
    def test_muster_besteht_die_pruefung_ohne_hinweise(self, art: str) -> None:
        befund = wordvorlage.pruefen(dokumentvorlagen.muster(art), dokumentvorlagen.ARTEN[art].katalog)

        assert (befund.fehler, befund.hinweise) == ([], [])

    @pytest.mark.parametrize("art", ARTEN)
    def test_vorschau_fuellt_jeden_platzhalter(self, art: str, tenant: SessionTenant) -> None:
        text = _text(dokumentvorlagen.vorschau(art, tenant, body_service.default_body(tenant)))

        assert "Bauausschuss" in text
        assert not re.search(r"\{[a-z_]+\}", text)

    @pytest.mark.parametrize("art", ARTEN)
    def test_ausgabe_belegt_nur_platzhalter_des_katalogs(
        self, art: str, sitzung: SessionMeeting, protokoll: SessionProtocol
    ) -> None:
        """Was die Ausgabe liefert, steht im Katalog und umgekehrt; sonst bliebe ein Platzhalter leer oder unbekannt."""
        punkt = sitzung.agenda_items.get(number="1")
        kontext: dict[str, Any] = {
            dokumentvorlagen.EINLADUNG: lambda: invitation_service.agenda_kontext(sitzung, include_non_public=True),
            dokumentvorlagen.NIEDERSCHRIFT: lambda: protocol_service.protokoll_kontext(protokoll, internal=True),
            dokumentvorlagen.BESCHLUSSAUSZUG: lambda: beschluesse.auszug_kontext([punkt], internal=True),
        }[art]()
        katalog = dokumentvorlagen.ARTEN[art].katalog

        for teil in dokumentvorlagen.teile(art, kontext, body_service.default_body(sitzung.tenant)):
            assert set(teil.werte) == {p.schluessel for p in katalog if not p.je_punkt}
            for werte in teil.punkte:
                assert set(werte) == {p.schluessel for p in katalog if p.je_punkt}


class TestBefehle:
    def test_freigabe_und_ablehnungen(self, tenant: SessionTenant, fremd: SessionTenant) -> None:
        pruefe_freigabe(befehle.SPEICHERN, befehle.speichern)
        pruefe_freigabe(befehle.LOESCHEN, befehle.loeschen)
        pruefe_ablehnungen(tenant, fremd, befehle.LOESCHEN, can_manage_settings=True)
        pruefe_ablehnungen(tenant, fremd, befehle.SPEICHERN, can_manage_settings=True)

    def test_hinterlegen_ersetzen_und_entfernen(
        self, tenant: SessionTenant, verwaltung: Any, django_capture_on_commit_callbacks: Any
    ) -> None:
        antwort = _senden(verwaltung, tenant, EINLADUNG)
        assert antwort.status_code == 201, antwort.content
        assert antwort.json()["data"]["kind"] == "invitation"
        assert antwort.json()["data"]["warnings"] > 0
        vorlage = SessionDocumentTemplate.objects.get(tenant=tenant)
        assert (vorlage.name, vorlage.body) == ("Haus.docx", body_service.default_body(tenant))
        assert "HAUSVORLAGE" in _text(dokumentvorlagen.lesen(vorlage))
        alt = vorlage.file.name
        assert alt is not None

        with django_capture_on_commit_callbacks(execute=True):
            antwort = _senden(verwaltung, tenant, EINLADUNG, name="Neu.docx")
        assert antwort.status_code == 201, antwort.content
        vorlage = SessionDocumentTemplate.objects.get(tenant=tenant)
        assert vorlage.name == "Neu.docx"
        assert not vorlage.file.storage.exists(alt)

        with django_capture_on_commit_callbacks(execute=True):
            antwort = api(verwaltung, tenant, befehle.LOESCHEN, {"kind": "invitation"})
        assert antwort.status_code == 201, antwort.content
        assert not SessionDocumentTemplate.objects.exists()
        assert not vorlage.file.storage.exists(cast(str, vorlage.file.name))
        aktionen = SessionAuditLog.objects.filter(tenant=tenant, model_name="SessionDocumentTemplate")
        assert list(aktionen.order_by("created_at", "seq").values_list("action", flat=True)) == [
            "create",
            "update",
            "delete",
        ]
        assert api(verwaltung, tenant, befehle.LOESCHEN, {"kind": "invitation"}).status_code == 404

    @pytest.mark.parametrize(
        ("daten", "name", "satz"),
        [
            (b"kein Word", "Haus.docx", wordvorlage.UNLESBAR),
            (EINLADUNG, "Haus.docm", "Dateityp „docm“ ist nicht erlaubt. Möglich sind: docx."),
            (_word("{sitzungdatum}"), "Haus.docx", "{sitzungdatum}"),
            (_word("{sitzung_datum}"), "Haus.docx", "{top_betreff}"),
        ],
    )
    def test_ungeeignete_datei_nennt_den_grund(
        self, tenant: SessionTenant, verwaltung: Any, daten: bytes, name: str, satz: str
    ) -> None:
        antwort = _senden(verwaltung, tenant, daten, name=name)

        assert antwort.status_code == 422
        assert satz in antwort.json()["detail"]
        assert {fehler["pointer"] for fehler in antwort.json()["errors"]} == {"/upload"}
        assert not SessionDocumentTemplate.objects.exists()

    def test_koerperschaft_eines_anderen_mandanten(
        self, tenant: SessionTenant, fremd: SessionTenant, verwaltung: Any
    ) -> None:
        antwort = _senden(verwaltung, tenant, EINLADUNG, body=str(body_service.default_body(fremd).pk))

        assert (antwort.status_code, antwort.json()["detail"]) == (422, befehle.KOERPERSCHAFT_UNBEKANNT)


class TestAusgabe:
    def test_word_ohne_eigene_vorlage_nutzt_das_muster(self, sitzung: SessionMeeting) -> None:
        text = _text(invitation_service.build_agenda_docx(sitzung, include_non_public=True))

        assert "Dienstag, 12.01.2027, 18:00 Uhr" in text
        assert "Radweg" in text and "Grundstück Hafen" in text
        assert "Nichtöffentlicher Teil" in text

    def test_oeffentliche_fassung_ohne_nichtoeffentliches(self, tenant: SessionTenant, sitzung: SessionMeeting) -> None:
        _hinterlegen(tenant, "invitation", EINLADUNG)

        text = _text(invitation_service.build_agenda_docx(sitzung, include_non_public=False))

        assert "HAUSVORLAGE Einladung" in text and "1 Radweg" in text
        assert "Grundstück" not in text and "Nichtöffentlicher Teil" not in text

    def test_niederschrift_kennzeichnet_nichtoeffentliches_und_laesst_es_oeffentlich_weg(
        self, sitzung: SessionMeeting, protokoll: SessionProtocol
    ) -> None:
        punkt = sitzung.agenda_items.get(number="1")
        cast(Any, punkt).set_protocol_note_encrypted("Nur intern besprochen.")
        punkt.save()

        intern = _text(protocol_service.build_protocol_docx(protokoll, internal=True))
        offen = _text(protocol_service.build_protocol_docx(protokoll, internal=False))

        assert "[Nichtöffentlich] Nur intern besprochen." in intern
        assert "Nur intern" not in offen and "Grundstück" not in offen
        assert "Beschluss: Der Radweg wird gebaut." in offen
        assert "Mehrheitlich" in offen or "Angenommen" in offen

    def test_beschlussauszug_je_beschluss_eine_seite(self, sitzung: SessionMeeting) -> None:
        punkt = sitzung.agenda_items.get(number="1")

        einer = beschluesse.build_extract_docx([punkt], internal=False)
        zwei = beschluesse.build_extract_docx([punkt, punkt], internal=False)

        assert _text(einer).count("Auszugsvermerk") == 1
        assert _text(zwei).count("Auszugsvermerk") == 2
        assert "Der Radweg wird gebaut." in _text(einer)

    def test_pdf_aus_der_vorlage_der_koerperschaft(
        self, tenant: SessionTenant, sitzung: SessionMeeting, settings: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        gesendet: list[bytes] = []

        def senden(weg: str, felder: dict[str, str], dateien: list[tuple[str, bytes, str]]) -> bytes:
            assert weg == "libreoffice/convert" and felder["nativeTaggedPdf"] == "true"
            gesendet.append(dateien[0][1])
            return b"%PDF aus Word"

        settings.GOTENBERG_URL = "http://pdf.test"
        monkeypatch.setattr(pdf_word, "senden", senden)
        ort = SessionBody.objects.create(tenant=tenant, name="Ortschaft Hafen", slug="hafen")
        _hinterlegen(tenant, "invitation", EINLADUNG, ort)
        # Vorlage nur für die Ortschaft: Das Gremium der Stadt behält das Layout von mandari
        assert (
            dokumentvorlagen.als_pdf("invitation", invitation_service.agenda_kontext(sitzung, include_non_public=True))
            is None
        )
        assert gesendet == []

        sitzung.organization.body = ort
        sitzung.organization.save()
        pdf = invitation_service.build_agenda_pdf(sitzung, include_non_public=True)

        assert pdf == b"%PDF aus Word"
        assert "HAUSVORLAGE" in _text(gesendet[0]) and "Grundstück Hafen" in _text(gesendet[0])

    @pytest.mark.parametrize("fehler", [pdf_chromium.ChromiumNichtVerfuegbarError("404"), None])
    def test_ohne_umwandlung_bleibt_das_layout_von_mandari(
        self,
        tenant: SessionTenant,
        sitzung: SessionMeeting,
        settings: Any,
        monkeypatch: pytest.MonkeyPatch,
        fehler: Exception | None,
    ) -> None:
        """Dienst ohne LibreOffice oder gar kein Dienst: Die Ladung geht trotzdem hinaus."""

        def senden(*_: Any) -> bytes:
            raise cast(Exception, fehler)

        if fehler is not None:
            settings.GOTENBERG_URL = "http://pdf.test"
            monkeypatch.setattr(pdf_word, "senden", senden)
        _hinterlegen(tenant, "invitation", EINLADUNG)

        pdf = invitation_service.build_agenda_pdf(sitzung, include_non_public=True)

        assert pdf.startswith(b"%PDF-")

    def test_archiv_behaelt_das_layout_von_mandari(self, tenant: SessionTenant, protokoll: SessionProtocol) -> None:
        _hinterlegen(tenant, "protocol", dokumentvorlagen.muster("protocol"))

        html: list[str] = []

        def umwandeln(text: str) -> bytes:
            html.append(text)
            return b"%PDF/A"

        protocol_service.build_protocol_pdf(protokoll, internal=True, umwandler=umwandeln)

        assert "Niederschrift" in html[0]


class TestAbruf:
    @pytest.mark.parametrize(
        ("name", "kwargs", "query", "datei", "erwartet"),
        [
            ("meeting_agenda_pdf", "meeting_id", "format=word", "einladung-tagesordnung.docx", "Radweg"),
            ("meeting_protocol_pdf", "meeting_id", "format=word", "niederschrift.docx", "Die Verwaltung stellt"),
            ("resolutions_meeting_pdf", "meeting_id", "format=word", "beschlussauszuege.docx", "wird gebaut"),
            ("resolution_extract_pdf", "item_id", "format=word", "beschlussauszug.docx", "wird gebaut"),
        ],
    )
    def test_word_neben_dem_pdf(
        self,
        tenant: SessionTenant,
        sitzung: SessionMeeting,
        protokoll: SessionProtocol,
        name: str,
        kwargs: str,
        query: str,
        datei: str,
        erwartet: str,
    ) -> None:
        user, _ = konto(tenant, can_view_meetings=True, can_view_protocols=True)
        ziel = sitzung.pk if kwargs == "meeting_id" else sitzung.agenda_items.get(number="1").pk
        adresse = reverse(f"session:{name}", kwargs={"tenant_slug": tenant.slug, kwargs: ziel})

        antwort = angemeldet(user).get(f"{adresse}?{query}")

        assert antwort.status_code == 200
        assert antwort["Content-Type"] == dokumentvorlagen.DOCX
        assert f'filename="{datei}"' in antwort["Content-Disposition"]
        assert erwartet in _text(antwort.content)
        assert "Grundstück" not in _text(antwort.content)
        assert angemeldet(user).get(adresse)["Content-Type"] == "application/pdf"


class TestEinstellungen:
    def test_ohne_recht_kein_zugang(self, tenant: SessionTenant, sitzung: SessionMeeting) -> None:
        user, _ = konto(tenant, can_view_meetings=True)

        for name in ("", "_file", "_preview"):
            assert angemeldet(user).get(_adresse(tenant, name)).status_code == 403
        assert angemeldet(user).post(_adresse(tenant, "_delete")).status_code == 403

    def test_uebersicht_und_seiten(self, tenant: SessionTenant, verwaltung: Any) -> None:
        client = angemeldet(verwaltung)
        liste = client.get(reverse("session:settings_house_templates", kwargs={"tenant_slug": tenant.slug}))
        assert liste.content.decode().count("Layout von mandari") == 3

        for art in dokumentvorlagen.ARTEN.values():
            assert _adresse(tenant, art=art.adresse) in liste.content.decode()
            seite = client.get(_adresse(tenant, art=art.adresse)).content.decode()
            for platzhalter in art.katalog:
                assert f"{{{platzhalter.schluessel}}}" in seite
            muster = client.get(_adresse(tenant, "_file", art=art.adresse))
            assert art.titel in muster["Content-Disposition"]
            assert b"".join(cast(Any, muster).streaming_content)[:2] == b"PK"
        assert client.get(_adresse(tenant, art="rechnung")).status_code == 404

    def test_hochladen_mit_fehler_und_erfolg(self, tenant: SessionTenant, verwaltung: Any) -> None:
        client = angemeldet(verwaltung)
        leer = client.post(_adresse(tenant)).content.decode()
        assert "Bitte wählen Sie eine Word-Datei" in leer

        falsch = client.post(
            _adresse(tenant), {"datei": SimpleUploadedFile("Haus.docx", _word("{sitzung_datum} {ortt}"))}
        ).content.decode()
        assert "Die Datei wurde nicht übernommen." in falsch
        assert "{ortt}" in falsch and "{top_betreff}" in falsch

        antwort = client.post(_adresse(tenant), {"datei": SimpleUploadedFile("Haus.docx", EINLADUNG)}, follow=True)
        seite = antwort.content.decode()
        assert "Vorlage gespeichert." in seite and "Haus.docx" in seite
        assert "Bei hybriden Sitzungen fehlen dann" in seite
        assert "PDFs bleiben im Layout von mandari" in seite

        word = client.get(_adresse(tenant, "_preview", format="word"))
        assert "HAUSVORLAGE" in _text(b"".join(cast(Any, word).streaming_content))
        eigene = client.get(_adresse(tenant, "_file"))
        assert "Haus.docx" in eigene["Content-Disposition"]
        # Ohne PDF-Dienst führt die PDF-Vorschau mit einem Hinweis zurück
        assert client.get(_adresse(tenant, "_preview"))["Location"] == _adresse(tenant)

        client.post(_adresse(tenant, "_delete"))
        assert not SessionDocumentTemplate.objects.exists()

    def test_dienst_ohne_libreoffice_wird_gemeldet(
        self, tenant: SessionTenant, verwaltung: Any, settings: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def senden(*_: Any) -> bytes:
            raise pdf_chromium.ChromiumNichtVerfuegbarError("404")

        settings.GOTENBERG_URL = "http://pdf.test"
        monkeypatch.setattr(pdf_word, "senden", senden)

        seite = angemeldet(verwaltung).post(
            _adresse(tenant), {"datei": SimpleUploadedFile("Haus.docx", EINLADUNG)}, follow=True
        )

        assert "Dienst konnte Ihre Vorlage nicht umwandeln" in seite.content.decode()

    def test_je_koerperschaft_eine_vorlage(self, tenant: SessionTenant, verwaltung: Any) -> None:
        body_service.default_body(tenant)
        ort = SessionBody.objects.create(tenant=tenant, name="Ortschaft Hafen", slug="hafen")
        client = angemeldet(verwaltung)
        assert 'name="koerperschaft"' in client.get(_adresse(tenant)).content.decode()

        antwort = client.post(
            _adresse(tenant, koerperschaft="hafen"), {"datei": SimpleUploadedFile("Haus.docx", EINLADUNG)}
        )

        assert antwort["Location"] == _adresse(tenant, koerperschaft="hafen")
        assert SessionDocumentTemplate.objects.get().body == ort
        liste = client.get(reverse("session:settings_house_templates", kwargs={"tenant_slug": tenant.slug}))
        assert "Eigene Word-Vorlage: Ortschaft Hafen" in liste.content.decode()
