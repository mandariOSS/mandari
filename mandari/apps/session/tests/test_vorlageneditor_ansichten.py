# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vorlageneditor und Einstellungen der Vorlagenarten und Hausvorlagen (Issues #150, #1774): Seiten, Rechte und
Mandantentrennung jedes neuen Endpunkts, Speichern als JSON, Word-Import, Ausgabe als PDF, Word, OpenDocument und
Druckansicht, dazu die Anbindung an die Seite und das Formular der Vorlage.
"""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from apps.session.models import SessionHouseTemplate, SessionPaper, SessionPaperKind, SessionTenant
from apps.session.services import vorlage_ausgabe, vorlagen_inhalt, vorlagenart_service

from .befehle_hilfen import angemeldet, konto

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


@pytest.fixture
def fremd() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Fremdstadt", slug="fremdstadt")


@pytest.fixture
def bearbeiten(tenant: SessionTenant) -> Client:
    user, _ = konto(tenant, can_view_papers=True, can_edit_papers=True, can_create_papers=True)
    return angemeldet(user)


@pytest.fixture
def lesen(tenant: SessionTenant) -> Client:
    user, _ = konto(tenant, can_view_papers=True)
    return angemeldet(user)


@pytest.fixture
def verwaltung(tenant: SessionTenant) -> Client:
    user, _ = konto(tenant, can_manage_settings=True)
    return angemeldet(user)


def vorlage(tenant: SessionTenant, **felder: Any) -> SessionPaper:
    werte = {"name": "Radweg Hauptstraße", "has_financial_impact": False, **felder}
    return SessionPaper.objects.create(tenant=tenant, **werte)


def adresse(name: str, tenant: SessionTenant, **kwargs: Any) -> str:
    return reverse(f"session:{name}", kwargs={"tenant_slug": tenant.slug, **kwargs})


def editor_daten(antwort: Any) -> dict[str, Any]:
    html = antwort.content.decode()
    start = html.index('<script id="vorlage-editor-daten" type="application/json">') + len(
        '<script id="vorlage-editor-daten" type="application/json">'
    )
    daten: dict[str, Any] = json.loads(html[start : html.index("</script>", start)])
    return daten


def word_datei(*absaetze: tuple[str, str]) -> SimpleUploadedFile:
    from docx import Document

    datei = Document()
    for art, text in absaetze:
        if art == "h":
            datei.add_heading(text, level=2)
        else:
            datei.add_paragraph(text)
    puffer = io.BytesIO()
    datei.save(puffer)
    return SimpleUploadedFile(
        "vorlage.docx",
        puffer.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )


# =============================================================================
# Editor
# =============================================================================


class TestEditor:
    def test_altvorlage_oeffnet_mit_abschnitten_und_werten(self, tenant: SessionTenant, bearbeiten: Client) -> None:
        paper = vorlage(tenant, resolution_text="Der Rat beschließt.", main_text="Alter Sachverhalt", reference="V/7")
        antwort = bearbeiten.get(adresse("paper_editor", tenant, paper_id=paper.pk))
        assert antwort.status_code == 200
        assert 'x-data="vorlagenEditor"' in antwort.content.decode()
        daten = editor_daten(antwort)
        assert daten["nurLesen"] is False
        assert daten["stand"] == vorlagen_inhalt.stand(paper)
        teile = {t.key: t.html for t in vorlagen_inhalt.lesen(daten["inhalt"])}
        assert teile["beschlussvorschlag"] == "<p>Der Rat beschließt.</p>"
        assert teile["sachverhalt"] == "<p>Alter Sachverhalt</p>"
        assert daten["konfig"]["vorlage"] is True
        assert "V/7" in daten["konfig"]["briefpapier"]["kopf_html"]
        assert {"key": "vorlagennummer", "label": "Vorlagennummer", "wert": "V/7"} in daten["platzhalter"]

    def test_nur_lesen_ohne_recht_oder_nach_der_vorlage(
        self, tenant: SessionTenant, lesen: Client, bearbeiten: Client
    ) -> None:
        paper = vorlage(tenant)
        assert editor_daten(lesen.get(adresse("paper_editor", tenant, paper_id=paper.pk)))["nurLesen"] is True
        paper.status = "review"
        paper.save()
        antwort = bearbeiten.get(adresse("paper_editor", tenant, paper_id=paper.pk))
        assert editor_daten(antwort)["nurLesen"] is True
        assert "nur noch lesen" in antwort.content.decode()

    def test_rechte_und_mandantentrennung(self, tenant: SessionTenant, fremd: SessionTenant) -> None:
        paper = vorlage(tenant)
        geheim = vorlage(tenant, is_public=False)
        ohne, _ = konto(tenant, can_view_papers=False, can_view_meetings=False)
        assert angemeldet(ohne).get(adresse("paper_editor", tenant, paper_id=paper.pk)).status_code == 403

        leser, _ = konto(tenant, can_view_papers=True)
        assert angemeldet(leser).get(adresse("paper_editor", tenant, paper_id=geheim.pk)).status_code == 404

        anderswo, _ = konto(fremd, can_view_papers=True, can_edit_papers=True)
        client = angemeldet(anderswo)
        fremde = vorlage(fremd)
        assert client.get(adresse("paper_editor", tenant, paper_id=paper.pk)).status_code == 403
        assert client.get(adresse("paper_editor", fremd, paper_id=paper.pk)).status_code == 404
        assert client.get(adresse("paper_editor", fremd, paper_id=fremde.pk)).status_code == 200


class TestSpeichern:
    def test_speichern_als_json(self, tenant: SessionTenant, bearbeiten: Client) -> None:
        paper = vorlage(tenant)
        html = (
            '<section data-abschnitt="beschlussvorschlag"><h2 data-abschnitt-titel="">B</h2><p>Beschluss</p></section>'
        )
        antwort = bearbeiten.post(
            adresse("paper_editor_save", tenant, paper_id=paper.pk),
            data=json.dumps({"content_html": html}),
            content_type="application/json",
        )
        assert antwort.status_code == 200, antwort.content
        paper.refresh_from_db()
        assert antwort.json() == {
            "ok": True,
            "fehlt": ["Sachverhalt"],
            "stand": vorlagen_inhalt.stand(paper),
        }
        assert paper.resolution_text == "Beschluss"

    def test_zweiter_editor_ueberschreibt_nicht(self, tenant: SessionTenant, bearbeiten: Client) -> None:
        paper = vorlage(tenant)
        ziel = adresse("paper_editor_save", tenant, paper_id=paper.pk)
        alt = vorlagen_inhalt.stand(paper)
        erste = '<section data-abschnitt="beschlussvorschlag"><h2 data-abschnitt-titel="">B</h2><p>Eins</p></section>'
        antwort = bearbeiten.post(
            ziel, data=json.dumps({"content_html": erste, "stand": alt}), content_type="application/json"
        )
        assert antwort.status_code == 200, antwort.content
        neu = antwort.json()["stand"]
        assert neu != alt

        # Ein zweites Fenster baut noch auf dem alten Stand auf
        zweite = erste.replace("Eins", "Zwei")
        antwort = bearbeiten.post(
            ziel, data=json.dumps({"content_html": zweite, "stand": alt}), content_type="application/json"
        )
        assert antwort.status_code == 409
        assert "jemand anderes" in antwort.json()["meldung"]
        paper.refresh_from_db()
        assert paper.resolution_text == "Eins"

        antwort = bearbeiten.post(
            ziel, data=json.dumps({"content_html": zweite, "stand": neu}), content_type="application/json"
        )
        assert antwort.status_code == 200, antwort.content

    def test_ungueltige_anfrage_und_festgeschrieben(self, tenant: SessionTenant, bearbeiten: Client) -> None:
        paper = vorlage(tenant)
        ziel = adresse("paper_editor_save", tenant, paper_id=paper.pk)
        assert bearbeiten.post(ziel, data="kein json", content_type="application/json").status_code == 400
        assert (
            bearbeiten.post(ziel, data=json.dumps({"content_html": 3}), content_type="application/json").status_code
            == 400
        )
        paper.status = "review"
        paper.save()
        antwort = bearbeiten.post(ziel, data=json.dumps({"content_html": ""}), content_type="application/json")
        assert antwort.status_code == 409
        assert antwort.json()["ok"] is False

    def test_zu_gross_mit_klarer_meldung(self, tenant: SessionTenant, bearbeiten: Client, settings: Any) -> None:
        settings.DATA_UPLOAD_MAX_MEMORY_SIZE = 1000
        paper = vorlage(tenant)
        html = (
            '<section data-abschnitt="sachverhalt"><h2 data-abschnitt-titel="">S</h2><p>'
            + "x" * 2000
            + "</p></section>"
        )
        antwort = bearbeiten.post(
            adresse("paper_editor_save", tenant, paper_id=paper.pk),
            data=json.dumps({"content_html": html}),
            content_type="application/json",
        )
        assert antwort.status_code == 413
        assert "zu groß" in antwort.json()["meldung"]

    def test_ohne_recht_zum_bearbeiten(self, tenant: SessionTenant, lesen: Client) -> None:
        paper = vorlage(tenant)
        antwort = lesen.post(
            adresse("paper_editor_save", tenant, paper_id=paper.pk),
            data=json.dumps({"content_html": ""}),
            content_type="application/json",
        )
        assert antwort.status_code == 403
        paper.refresh_from_db()
        assert paper.content_html == ""


class TestWordImport:
    def test_ueberschriften_verteilen_den_text(self, tenant: SessionTenant, bearbeiten: Client) -> None:
        paper = vorlage(tenant)
        datei = word_datei(
            ("p", "Vorbemerkung"),
            ("h", "Beschlussvorschlag"),
            ("p", "Der Rat beschließt den Radweg."),
            ("h", "Sachverhalt:"),
            ("p", "Der Weg ist schmal."),
        )
        antwort = bearbeiten.post(adresse("paper_editor_import", tenant, paper_id=paper.pk), {"datei": datei})
        assert antwort.status_code == 200, antwort.content
        daten = antwort.json()
        assert "Vorbemerkung" in daten["rest"]
        assert "Der Rat beschließt den Radweg." in daten["abschnitte"]["beschlussvorschlag"]
        assert "Der Weg ist schmal." in daten["abschnitte"]["sachverhalt"]
        paper.refresh_from_db()
        assert paper.content_html == ""  # der Import speichert nichts

    def test_direkte_formatierung_bleibt_draussen(self, tenant: SessionTenant, bearbeiten: Client) -> None:
        """Schrift, Größe, Farbe, Einzüge und leere Absätze aus Word kommen nicht mit; Betonung und Liste schon."""
        import docx
        from docx.enum.text import WD_COLOR_INDEX
        from docx.shared import Cm, Pt, RGBColor

        dokument = docx.Document()
        dokument.add_heading("Sachverhalt", 1)
        absatz = dokument.add_paragraph()
        absatz.paragraph_format.left_indent = Cm(3)
        absatz.paragraph_format.space_after = Pt(42)
        for text, fett in (("Der Weg ist ", False), ("schmal", True), (".", False)):
            lauf = absatz.add_run(text)
            lauf.bold = fett
            lauf.font.name = "Comic Sans MS"
            lauf.font.size = Pt(23)
            lauf.font.color.rgb = RGBColor(0xC0, 0x00, 0x00)
            lauf.font.highlight_color = WD_COLOR_INDEX.YELLOW
        dokument.add_paragraph("")
        dokument.add_paragraph("")
        dokument.add_paragraph("Erste Variante", style="List Bullet")
        puffer = io.BytesIO()
        dokument.save(puffer)
        datei = SimpleUploadedFile("vorlage.docx", puffer.getvalue(), content_type="application/octet-stream")

        antwort = bearbeiten.post(adresse("paper_editor_import", tenant, paper_id=vorlage(tenant).pk), {"datei": datei})
        assert antwort.status_code == 200, antwort.content
        html = antwort.json()["abschnitte"]["sachverhalt"]
        assert "<strong>schmal</strong>" in html
        assert "<li>" in html and "Erste Variante" in html
        for schrott in ("style=", "class=", "<span", "<font", "Comic", "Mso", "<p></p>"):
            assert schrott not in html, html

    def test_falsche_datei_und_festgeschrieben(self, tenant: SessionTenant, bearbeiten: Client) -> None:
        paper = vorlage(tenant)
        ziel = adresse("paper_editor_import", tenant, paper_id=paper.pk)
        falsch = SimpleUploadedFile("notiz.txt", b"Hallo", content_type="text/plain")
        assert bearbeiten.post(ziel, {"datei": falsch}).status_code == 400
        kaputt = SimpleUploadedFile("vorlage.docx", b"PK kein zip", content_type="application/octet-stream")
        assert bearbeiten.post(ziel, {"datei": kaputt}).status_code == 400
        paper.status = "approved"
        paper.save()
        assert bearbeiten.post(ziel, {"datei": word_datei(("p", "x"))}).status_code == 409


class TestAusgabe:
    def test_word_opendocument_und_druckansicht(self, tenant: SessionTenant, lesen: Client) -> None:
        paper = vorlage(tenant, resolution_text="Der Rat beschließt.", reference="V/0001/2027")
        for schluessel, art in (
            ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
            ("odt", "application/vnd.oasis.opendocument.text"),
        ):
            antwort = lesen.get(adresse("paper_document", tenant, paper_id=paper.pk, format_schluessel=schluessel))
            assert antwort.status_code == 200, schluessel
            assert antwort["Content-Type"] == art
            assert antwort["Content-Disposition"] == f'attachment; filename="V_0001_2027.{schluessel}"'
            assert antwort.content[:2] == b"PK"
        druck = lesen.get(adresse("paper_document", tenant, paper_id=paper.pk, format_schluessel="druck"))
        assert druck.status_code == 200
        assert "satz-konfig" in druck.content.decode()
        assert (
            lesen.get(adresse("paper_document", tenant, paper_id=paper.pk, format_schluessel="exe")).status_code == 404
        )

    def test_pdf(self, tenant: SessionTenant, lesen: Client, monkeypatch: pytest.MonkeyPatch) -> None:
        paper = vorlage(tenant)
        monkeypatch.setattr(vorlage_ausgabe, "pdf", lambda dok: b"%PDF-1.7 " + dok.paper.name.encode())
        antwort = lesen.get(adresse("paper_document", tenant, paper_id=paper.pk, format_schluessel="pdf"))
        assert antwort.status_code == 200
        assert antwort["Content-Type"] == "application/pdf"
        assert antwort.content.startswith(b"%PDF")

    def test_pdf_ohne_chromium_ueber_den_bisherigen_weg(
        self, tenant: SessionTenant, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from apps.common import pdf, pdf_chromium

        paper = vorlage(tenant, resolution_text="Der Rat beschließt.")
        paper.content_html = vorlagen_inhalt.normalisieren(
            '<section data-abschnitt="sachverhalt"><h2 data-abschnitt-titel="">S</h2><p>Text</p></section>',
            vorlage_ausgabe.dokument(paper).gliederung,
        )
        paper.save()
        erzeugt: dict[str, str] = {}

        def html_to_pdf(html: str, **_: Any) -> bytes:
            erzeugt["html"] = html
            return b"%PDF"

        monkeypatch.setattr(pdf_chromium, "verfuegbar", lambda: False)
        monkeypatch.setattr(pdf, "html_to_pdf", html_to_pdf)
        assert vorlage_ausgabe.pdf(vorlage_ausgabe.dokument(paper)) == b"%PDF"
        assert "Sachverhalt" in erzeugt["html"] and "<p>Text</p>" in erzeugt["html"]

    def test_fremde_vorlage(self, tenant: SessionTenant, fremd: SessionTenant) -> None:
        fremde = vorlage(fremd)
        user, _ = konto(tenant, can_view_papers=True)
        antwort = angemeldet(user).get(adresse("paper_document", tenant, paper_id=fremde.pk, format_schluessel="docx"))
        assert antwort.status_code == 404


# =============================================================================
# Seite und Formular der Vorlage
# =============================================================================


class TestVorlagenseite:
    def test_seite_zeigt_abschnitte_und_weg_zum_editor(self, tenant: SessionTenant, bearbeiten: Client) -> None:
        paper = vorlage(tenant)
        paper.content_html = (
            '<section data-abschnitt="sachverhalt"><h2 data-abschnitt-titel="">Sachverhalt</h2>'
            "<p>Mit <strong>Hervorhebung</strong></p></section>"
        )
        paper.save()
        html = bearbeiten.get(adresse("paper_detail", tenant, paper_id=paper.pk)).content.decode()
        assert adresse("paper_editor", tenant, paper_id=paper.pk) in html
        assert "<strong>Hervorhebung</strong>" in html
        assert "vorlage-dokument.css" in html

    def test_formular_mit_dokument_ohne_textfelder(self, tenant: SessionTenant, bearbeiten: Client) -> None:
        paper = vorlage(tenant, main_text="Bleibt", resolution_text="Auch")
        paper.content_html = (
            '<section data-abschnitt="beschlussvorschlag"><h2 data-abschnitt-titel="">B</h2><p>Auch</p></section>'
            '<section data-abschnitt="sachverhalt"><h2 data-abschnitt-titel="">Sachverhalt</h2><p>Bleibt</p></section>'
        )
        paper.save()
        ziel = adresse("paper_edit", tenant, paper_id=paper.pk)
        html = bearbeiten.get(ziel).content.decode()
        assert 'name="main_text"' not in html and 'name="resolution_text"' not in html
        assert "Der Text der Vorlage steht im Dokument." in html

        antwort = bearbeiten.post(
            ziel,
            {
                "name": "Neuer Titel",
                "paper_type": "proposal",
                "status": "draft",
                "is_public": "on",
                "has_financial_impact": "False",
            },
        )
        assert antwort.status_code == 302, antwort.content.decode()[:2000]
        paper.refresh_from_db()
        assert (paper.name, paper.main_text, paper.resolution_text) == ("Neuer Titel", "Bleibt", "Auch")

    def test_auswahl_der_vorlagenart_bei_mehreren_arten(self, tenant: SessionTenant, bearbeiten: Client) -> None:
        ziel = adresse("paper_create", tenant)
        assert 'name="kind"' not in bearbeiten.get(ziel).content.decode()
        art = SessionPaperKind.objects.create(tenant=tenant, paper_type="report", name="Jugendbericht")
        assert 'name="kind"' in bearbeiten.get(ziel).content.decode()

        antwort = bearbeiten.post(
            ziel,
            {
                "name": "Bericht",
                "paper_type": "proposal",
                "kind": str(art.pk),
                "is_public": "on",
                "has_financial_impact": "False",
            },
        )
        assert antwort.status_code == 302, antwort.content.decode()[:2000]
        paper = SessionPaper.objects.get(tenant=tenant)  # Betreff verschlüsselt
        assert (paper.kind_id, paper.paper_type) == (art.pk, "report")


# =============================================================================
# Einstellungen
# =============================================================================


class TestEinstellungen:
    def test_seiten_nur_mit_einstellungsrecht(
        self, tenant: SessionTenant, bearbeiten: Client, verwaltung: Client
    ) -> None:
        art = vorlagenart_service.arten(tenant)[0]
        hv = SessionHouseTemplate.objects.create(tenant=tenant, name="Haus")
        seiten = [
            adresse("settings_paper_kinds", tenant),
            adresse("settings_paper_kind", tenant, kind_id=art.pk),
            adresse("settings_house_templates", tenant),
            adresse("settings_house_template", tenant, template_id=hv.pk),
            adresse("settings_house_template_preview", tenant, template_id="standard"),
            adresse("settings_house_template_preview", tenant, template_id=str(hv.pk)),
        ]
        for seite in seiten:
            assert verwaltung.get(seite).status_code == 200, seite
            assert bearbeiten.get(seite).status_code == 403, seite
        assert (
            verwaltung.get(adresse("settings_house_template_preview", tenant, template_id="unsinn")).status_code == 404
        )

    def test_fremde_eintraege(self, tenant: SessionTenant, fremd: SessionTenant, verwaltung: Client) -> None:
        art = vorlagenart_service.arten(fremd)[0]
        hv = SessionHouseTemplate.objects.create(tenant=fremd, name="Fremd")
        assert verwaltung.get(adresse("settings_paper_kind", tenant, kind_id=art.pk)).status_code == 404
        assert verwaltung.get(adresse("settings_house_template", tenant, template_id=hv.pk)).status_code == 404
        assert (
            verwaltung.get(adresse("settings_house_template_preview", tenant, template_id=str(hv.pk))).status_code
            == 404
        )
        verwaltung.post(adresse("settings_house_template_delete", tenant, template_id=hv.pk))
        assert SessionHouseTemplate.objects.filter(pk=hv.pk).exists()

    def test_vorlagenart_anlegen_und_bearbeiten(self, tenant: SessionTenant, verwaltung: Client) -> None:
        antwort = verwaltung.post(
            adresse("settings_paper_kind_create", tenant), {"paper_type": "proposal", "name": "Eilvorlage"}
        )
        art = SessionPaperKind.objects.exclude(name="").get(tenant=tenant)
        assert antwort["Location"] == adresse("settings_paper_kind", tenant, kind_id=art.pk)
        assert "Eilvorlage" in verwaltung.get(antwort["Location"]).content.decode()

        antwort = verwaltung.post(
            adresse("settings_paper_kind", tenant, kind_id=art.pk),
            {
                "name": "Eilvorlage",
                "short_name": "EV",
                "abschnitt": ["sachverhalt", "beschlussvorschlag"],
                "position_sachverhalt": "1",
                "position_beschlussvorschlag": "2",
                "pflicht": ["beschlussvorschlag", "begruendung"],
                "pflichtangabe": ["deadline"],
                "station_gremium": ["", ""],
                "station_rolle": ["preliminary", "decision"],
                "order": "5",
                "is_active": "1",
            },
        )
        assert antwort.status_code == 302
        art.refresh_from_db()
        regeln = vorlagenart_service.regeln(art, art.paper_type)
        assert (art.short_name, art.order) == ("EV", 5)
        assert regeln.abschnitte == ("sachverhalt", "beschlussvorschlag")
        assert regeln.pflichtabschnitte == ("beschlussvorschlag",)
        assert regeln.pflichtangaben == ("deadline",)

    def test_hausvorlage_anlegen_bearbeiten_loeschen(self, tenant: SessionTenant, verwaltung: Client) -> None:
        antwort = verwaltung.post(adresse("settings_house_template_create", tenant), {"name": "Haus A"})
        hv = SessionHouseTemplate.objects.get(tenant=tenant)
        assert hv.is_default
        assert antwort["Location"] == adresse("settings_house_template", tenant, template_id=hv.pk)

        antwort = verwaltung.post(
            adresse("settings_house_template", tenant, template_id=hv.pk),
            {
                "name": "Haus A",
                "is_default": "1",
                "show_logo": "1",
                "sender_line": "Stadt Musterstadt · Der Bürgermeister",
                "footer_text": "Rathaus, Markt 1",
                "font": "caladea",
                "font_size": "12",
                "margin_top": "30",
                "margin_right": "20",
                "margin_bottom": "20",
                "margin_left": "25",
                "infofeld": ["vorlagennummer", "datum"],
                "a_key": ["beschlussvorschlag", "sachverhalt", "anlagen"],
                "a_titel": ["Beschlussvorschlag", "Sachverhalt", "Anlagen"],
                "a_muster": ["Der {gremium} beschließt:", "", "Keine"],
                "a_pflicht": ["beschlussvorschlag"],
                "a_weg": ["sachverhalt"],
            },
        )
        assert antwort.status_code == 302
        hv.refresh_from_db()
        assert (hv.font, hv.font_size, hv.margin_top) == ("caladea", 12, 30)
        assert [a["key"] for a in hv.sections] == ["beschlussvorschlag", "anlagen"]
        assert hv.sections[0]["template_text"] == "Der {gremium} beschließt:"
        assert hv.info_fields == ["vorlagennummer", "datum"]

        vorschau = verwaltung.get(adresse("settings_house_template_preview", tenant, template_id=str(hv.pk)))
        html = vorschau.content.decode()
        start = html.index('<script id="satz-konfig" type="application/json">') + len(
            '<script id="satz-konfig" type="application/json">'
        )
        konfig = json.loads(html[start : html.index("</script>", start)])
        assert "Stadt Musterstadt · Der Bürgermeister" in konfig["briefpapier"]["kopf_html"]
        assert konfig["schrift"]["schluessel"] == "caladea"

        verwaltung.post(adresse("settings_house_template_delete", tenant, template_id=hv.pk))
        assert not SessionHouseTemplate.objects.filter(pk=hv.pk).exists()
