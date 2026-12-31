# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vorlagenarten, Hausvorlagen und das Dokument einer Vorlage (Issues #150, #1774).

Dienste (``vorlagen_inhalt``, ``hausvorlage_service``, ``vorlagenart_service``) und Befehle
(``session.paperkind.*``, ``session.housetemplate.*``, ``session.paper.save_content``) über die gemeinsame
Schnittstelle: Ablehnungen, Regeln, Festschreibung, abgeleitete Textfelder, Pflichtabschnitte vor der Freigabe,
Standard-Beratungsfolge und Nummernkreis der Art.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.template.loader import render_to_string
from django.utils import timezone

from apps.session.befehle import vorlagen as vo
from apps.session.befehle import vorlagenarten as va
from apps.session.models import (
    SessionAuditLog,
    SessionConsultation,
    SessionHouseTemplate,
    SessionMeeting,
    SessionNumberRange,
    SessionOrganization,
    SessionPaper,
    SessionPaperKind,
    SessionTenant,
)
from apps.session.services import hausvorlage_service, vorlage_ausgabe, vorlagen_inhalt, vorlagenart_service
from apps.session.services.hausvorlage_service import Abschnitt

from .befehle_hilfen import api, konto, pruefe_ablehnungen, pruefe_freigabe

pytestmark = pytest.mark.django_db

ALLE = [
    (va.ART_ANLEGEN, va.art_anlegen),
    (va.ART_AENDERN, va.art_aendern),
    (va.HAUS_ANLEGEN, va.haus_anlegen),
    (va.HAUS_AENDERN, va.haus_aendern),
    (va.HAUS_LOESCHEN, va.haus_loeschen),
    (vo.DOKUMENT_SPEICHERN, vo.dokument_speichern),
]

GLIEDERUNG = (
    Abschnitt("beschlussvorschlag", "Beschlussvorschlag", required=True),
    Abschnitt("sachverhalt", "Sachverhalt", required=True),
    Abschnitt("begruendung", "Begründung"),
    Abschnitt("finanzen", "Finanzielle Auswirkungen"),
)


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
def verwaltung(tenant: SessionTenant) -> Any:
    return konto(tenant, can_manage_settings=True)


@pytest.fixture
def sachbearbeitung(tenant: SessionTenant) -> Any:
    return konto(tenant, can_create_papers=True, can_edit_papers=True, can_view_non_public_papers=True)


def vorlage(tenant: SessionTenant, **felder: Any) -> SessionPaper:
    werte = {"name": "Radweg Hauptstraße", "has_financial_impact": False, **felder}
    return SessionPaper.objects.create(tenant=tenant, **werte)


def dokument(**abschnitte: str) -> str:
    return "".join(
        f'<section data-abschnitt="{key}"><h2 data-abschnitt-titel="">{key}</h2>{html}</section>'
        for key, html in abschnitte.items()
    )


@pytest.mark.parametrize(("name", "fachfunktion"), ALLE)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: Any) -> None:
    pruefe_freigabe(name, fachfunktion)


@pytest.mark.parametrize("name", [name for name, _ in ALLE])
def test_ablehnungen_jedes_befehls(tenant: SessionTenant, fremd: SessionTenant, name: str) -> None:
    pruefe_ablehnungen(tenant, fremd, name, is_admin=True)


# =============================================================================
# Dokument: lesen, bereinigen, ableiten
# =============================================================================


class TestDokument:
    def test_normalisieren_bereinigt_ordnet_und_ergaenzt(self) -> None:
        roh = (
            '<section data-abschnitt="sachverhalt"><h2 data-abschnitt-titel="">Falscher Titel</h2>'
            '<p onclick="x()">Text<script>alert(1)</script></p></section>'
            '<section data-abschnitt="beschlussvorschlag"><h2 data-abschnitt-titel="">B</h2><p>Der Rat beschließt.</p></section>'
        )
        html = vorlagen_inhalt.normalisieren(roh, GLIEDERUNG)
        teile = vorlagen_inhalt.lesen(html)

        assert [t.key for t in teile] == ["beschlussvorschlag", "sachverhalt", "begruendung", "finanzen"]
        # Überschrift immer aus der Hausvorlage, Inhalt über die Positivliste
        assert [t.title for t in teile][:2] == ["Beschlussvorschlag", "Sachverhalt"]
        assert "script" not in html and "onclick" not in html
        assert 'data-pflicht="true"' in html

    def test_unbekannter_abschnitt_bleibt_am_ende(self) -> None:
        roh = dokument(sachverhalt="<p>A</p>", klima="<p>Klimatext</p>", leer="<p></p>")
        teile = vorlagen_inhalt.lesen(vorlagen_inhalt.normalisieren(roh, GLIEDERUNG))
        assert [t.key for t in teile][-1] == "klima"
        assert "leer" not in [t.key for t in teile]

    def test_ableiten_der_textfelder(self) -> None:
        html = vorlagen_inhalt.normalisieren(
            dokument(
                beschlussvorschlag="<p>Der Rat beschließt die Sanierung.</p>",
                sachverhalt="<p>Die Schule ist alt.</p><ul><li>Dach</li><li>Fenster</li></ul>",
                begruendung="<p>Weil es nötig ist.</p>",
                finanzen="<p>120.000 Euro, Haushaltsstelle 2.1</p>",
            ),
            GLIEDERUNG,
        )
        felder = vorlagen_inhalt.ableiten(html, GLIEDERUNG)
        assert felder["resolution_text"] == "Der Rat beschließt die Sanierung."
        assert felder["financial_impact_note"] == "120.000 Euro, Haushaltsstelle 2.1"
        assert felder["main_text"] == "Die Schule ist alt.\n\n• Dach\n\n• Fenster\n\nBegründung\nWeil es nötig ist."

    def test_ohne_finanzabschnitt_bleibt_der_hinweis(self) -> None:
        gliederung = GLIEDERUNG[:2]
        felder = vorlagen_inhalt.ableiten(dokument(beschlussvorschlag="<p>B</p>"), gliederung)
        assert "financial_impact_note" not in felder

    def test_pflichtluecken(self) -> None:
        html = vorlagen_inhalt.normalisieren(
            dokument(beschlussvorschlag="<p>B</p>", sachverhalt="<p> </p>"), GLIEDERUNG
        )
        assert vorlagen_inhalt.pflichtluecken(html, GLIEDERUNG) == ["Sachverhalt"]
        # Eine Tabelle ohne Text zählt als Inhalt
        mit_tabelle = vorlagen_inhalt.normalisieren(
            dokument(beschlussvorschlag="<p>B</p>", sachverhalt="<table><tr><td></td></tr></table>"), GLIEDERUNG
        )
        assert vorlagen_inhalt.pflichtluecken(mit_tabelle, GLIEDERUNG) == []

    def test_altvorlage_wird_beim_oeffnen_in_abschnitte_verteilt(self, tenant: SessionTenant) -> None:
        paper = vorlage(
            tenant,
            main_text="Erster Absatz.\n\nZweiter Absatz",
            resolution_text="Der Rat beschließt.",
            financial_impact_note="10 Euro",
        )
        html = vorlagen_inhalt.grundgeruest(paper, GLIEDERUNG, {})
        teile = {t.key: t.html for t in vorlagen_inhalt.lesen(html)}
        assert teile["beschlussvorschlag"] == "<p>Der Rat beschließt.</p>"
        assert teile["sachverhalt"] == "<p>Erster Absatz.</p><p>Zweiter Absatz</p>"
        assert teile["finanzen"] == "<p>10 Euro</p>"

    def test_sachverhalt_ohne_abschnitt_geht_nicht_verloren(self, tenant: SessionTenant) -> None:
        paper = vorlage(tenant, main_text="Alter Text", resolution_text="B")
        html = vorlagen_inhalt.grundgeruest(paper, GLIEDERUNG[:1], {})
        assert [(t.key, t.html) for t in vorlagen_inhalt.lesen(html)] == [
            ("beschlussvorschlag", "<p>B</p>"),
            ("sachverhalt", "<p>Alter Text</p>"),
        ]

    def test_platzhalter_zeigen_den_aktuellen_wert(self) -> None:
        html = (
            '<p>Vorlage <span data-platzhalter="vorlagennummer">alt</span> und <span data-platzhalter="x">y</span></p>'
        )
        neu = vorlagen_inhalt.mit_werten(html, {"vorlagennummer": "V/0007/2027"})
        assert '<span data-platzhalter="vorlagennummer">V/0007/2027</span>' in neu
        assert '<span data-platzhalter="x">y</span>' in neu

    def test_mustertext_mit_platzhaltern(self) -> None:
        html = hausvorlage_service.mustertext_html("Der {gremium} beschließt <b>.\n\nZweiter", {"gremium": "Rat"})
        assert html == ('<p>Der <span data-platzhalter="gremium">Rat</span> beschließt &lt;b&gt;.</p><p>Zweiter</p>')


# =============================================================================
# Vorlagenarten
# =============================================================================


class TestVorlagenarten:
    def test_neuer_mandant_hat_die_grundarten(self, tenant: SessionTenant) -> None:
        arten = vorlagenart_service.arten(tenant)
        assert sorted(a.paper_type for a in arten) == sorted(
            k for k, _ in cast(Any, SessionPaperKind._meta.get_field("paper_type")).choices
        )
        beschluss = next(a for a in arten if a.paper_type == "proposal")
        assert (vorlagenart_service.kuerzel(beschluss), beschluss.label) == ("BV", "Beschlussvorlage")
        regeln = vorlagenart_service.regeln(beschluss, "proposal")
        assert regeln.abschnitte[:2] == ("beschlussvorschlag", "sachverhalt")

    def test_anlegen_und_aendern_mit_regeln(self, tenant: SessionTenant, verwaltung: Any) -> None:
        user, _ = verwaltung
        rat = SessionOrganization.objects.create(tenant=tenant, name="Rat", organization_type="council")
        kreis = SessionNumberRange.objects.create(tenant=tenant, name="BV", pattern="BV/{lfd}")
        antwort = api(user, tenant, va.ART_ANLEGEN, {"paper_type": "proposal", "name": "Beschlussvorlage Jugend"})
        assert antwort.status_code == 201, antwort.content
        art = SessionPaperKind.objects.get(pk=antwort.json()["aggregate_id"])

        antwort = api(
            user,
            tenant,
            va.ART_AENDERN,
            {
                "paperkind": str(art.pk),
                "short_name": "BVJ",
                "number_range": str(kreis.pk),
                "sections": ["sachverhalt", "beschlussvorschlag"],
                "required_sections": ["sachverhalt"],
                "required_fields": ["deadline"],
                "consultations": [{"organization": str(rat.pk), "role": "decision"}],
            },
        )
        assert antwort.status_code == 201, antwort.content
        art.refresh_from_db()
        regeln = vorlagenart_service.regeln(art, art.paper_type)
        assert (vorlagenart_service.kuerzel(art), art.number_range_id) == ("BVJ", kreis.pk)
        assert regeln.abschnitte == ("sachverhalt", "beschlussvorschlag")
        assert regeln.pflichtabschnitte == ("sachverhalt",)
        assert regeln.pflichtangaben == ("deadline",)
        assert [(s.gremium, s.rolle) for s in regeln.beratungsfolge] == [(str(rat.pk), "decision")]
        assert SessionAuditLog.objects.filter(tenant=tenant, object_id=art.pk, action="update").exists()

    def test_unbekannter_abschnitt_und_fremdes_gremium(
        self, tenant: SessionTenant, fremd: SessionTenant, verwaltung: Any
    ) -> None:
        user, _ = verwaltung
        art = vorlagenart_service.arten(tenant)[0]
        fremdes = SessionOrganization.objects.create(tenant=fremd, name="Rat", organization_type="council")
        antwort = api(user, tenant, va.ART_AENDERN, {"paperkind": str(art.pk), "sections": ["gibtsnicht"]})
        assert antwort.status_code == 422
        assert antwort.json()["errors"][0]["pointer"] == "/sections"
        antwort = api(
            user,
            tenant,
            va.ART_AENDERN,
            {"paperkind": str(art.pk), "consultations": [{"organization": str(fremdes.pk), "role": "decision"}]},
        )
        assert antwort.status_code == 422
        assert antwort.json()["errors"][0]["pointer"] == "/consultations"

    def test_art_eines_anderen_mandanten(self, tenant: SessionTenant, fremd: SessionTenant, verwaltung: Any) -> None:
        user, _ = verwaltung
        fremde_art = vorlagenart_service.arten(fremd)[0]
        antwort = api(user, tenant, va.ART_AENDERN, {"paperkind": str(fremde_art.pk), "name": "x"})
        assert antwort.status_code == 404

    def test_neue_vorlage_bekommt_art_beratungsfolge_und_nummernkreis(
        self, tenant: SessionTenant, sachbearbeitung: Any
    ) -> None:
        user, _ = sachbearbeitung
        rat = SessionOrganization.objects.create(tenant=tenant, name="Rat", organization_type="council")
        schule = SessionOrganization.objects.create(tenant=tenant, name="Schulausschuss", organization_type="committee")
        kreis = SessionNumberRange.objects.create(tenant=tenant, name="Jugend", pattern="J/{lfd}", assign_on="create")
        art = SessionPaperKind.objects.create(
            tenant=tenant,
            paper_type="report",
            name="Jugendbericht",
            number_range=kreis,
            rules={
                "consultations": [
                    {"organization": str(schule.pk), "role": "preliminary"},
                    {"organization": str(rat.pk), "role": "decision"},
                ]
            },
        )
        antwort = api(user, tenant, vo.ANLEGEN, {"name": "Bericht", "paper_type": "proposal", "kind": str(art.pk)})
        assert antwort.status_code == 201, antwort.content
        paper = SessionPaper.objects.get(pk=antwort.json()["aggregate_id"])
        assert (paper.kind_id, paper.paper_type, paper.reference) == (art.pk, "report", "J/1")
        stationen = SessionConsultation.objects.filter(paper=paper).order_by("order")
        assert [(s.organization_id, s.role) for s in stationen] == [(schule.pk, "preliminary"), (rat.pk, "decision")]

    def test_nummer_je_amt_ueber_den_befehl(self, tenant: SessionTenant, sachbearbeitung: Any) -> None:
        user, _ = sachbearbeitung
        amt = SessionOrganization.objects.create(
            tenant=tenant, name="Jugendamt", short_name="51", organization_type="department"
        )
        kreis = SessionNumberRange.objects.create(tenant=tenant, name="Jugend", pattern="J/{amt}/{lfd}", reset="never")
        art = SessionPaperKind.objects.create(
            tenant=tenant, paper_type="report", name="Jugendbericht", number_range=kreis
        )
        ohne = api(user, tenant, vo.ANLEGEN, {"name": "Bericht", "kind": str(art.pk)})
        assert ohne.status_code == 409, ohne.content
        assert "federführendes Amt mit Kurzname" in ohne.content.decode()
        mit = api(user, tenant, vo.ANLEGEN, {"name": "Bericht", "kind": str(art.pk), "lead_department": str(amt.pk)})
        assert mit.status_code == 201, mit.content
        assert SessionPaper.objects.get(pk=mit.json()["aggregate_id"]).reference == "J/51/1"

    def test_inaktive_art_nicht_waehlbar(self, tenant: SessionTenant, sachbearbeitung: Any) -> None:
        user, _ = sachbearbeitung
        art = SessionPaperKind.objects.create(tenant=tenant, paper_type="proposal", name="Alt", is_active=False)
        antwort = api(user, tenant, vo.ANLEGEN, {"name": "B", "kind": str(art.pk)})
        assert antwort.status_code == 422
        assert antwort.json()["errors"][0]["pointer"] == "/kind"

    def test_andere_grundart_loest_die_art(self, tenant: SessionTenant, sachbearbeitung: Any) -> None:
        user, _ = sachbearbeitung
        art = SessionPaperKind.objects.create(tenant=tenant, paper_type="proposal", name="Sonder")
        paper = vorlage(tenant, kind=art)
        antwort = api(user, tenant, vo.AENDERN, {"paper": str(paper.pk), "paper_type": "report"})
        assert antwort.status_code == 201, antwort.content
        paper.refresh_from_db()
        assert (paper.kind_id, paper.paper_type) == (None, "report")


# =============================================================================
# Hausvorlagen
# =============================================================================


class TestHausvorlagen:
    def test_ohne_eigene_gilt_die_eingebaute(self, tenant: SessionTenant) -> None:
        hv = hausvorlage_service.fuer_mandant(tenant)
        assert (hv.pk, hv.sender_line) == (None, "Stadt Musterstadt")
        assert hv.abschnitt("beschlussvorschlag") is not None

    def test_anlegen_standard_wechselt(self, tenant: SessionTenant, verwaltung: Any) -> None:
        user, _ = verwaltung
        erste = api(user, tenant, va.HAUS_ANLEGEN, {"name": "Hausvorlage A", "is_default": True})
        assert erste.status_code == 201, erste.content
        zweite = api(user, tenant, va.HAUS_ANLEGEN, {"name": "Hausvorlage B", "is_default": True})
        assert zweite.status_code == 201, zweite.content
        standard = SessionHouseTemplate.objects.get(tenant=tenant, is_default=True)
        assert str(standard.pk) == zweite.json()["aggregate_id"]
        assert hausvorlage_service.fuer_mandant(tenant).name == "Hausvorlage B"

    def test_aendern_mit_gliederung_und_schrift(self, tenant: SessionTenant, verwaltung: Any) -> None:
        user, _ = verwaltung
        modell = SessionHouseTemplate.objects.create(tenant=tenant, name="Haus", is_default=True)
        antwort = api(
            user,
            tenant,
            va.HAUS_AENDERN,
            {
                "housetemplate": str(modell.pk),
                "font": "caladea",
                "margin_left": 30,
                "info_fields": ["vorlagennummer", "datum"],
                "sections": [
                    {"key": "beschlussvorschlag", "title": "Beschluss", "required": True},
                    {"key": "anlagen", "title": "Anlagen", "template_text": "Keine"},
                ],
            },
        )
        assert antwort.status_code == 201, antwort.content
        hv = hausvorlage_service.fuer_mandant(tenant)
        assert (hv.font, hv.raender[3], hv.info_fields) == ("caladea", 30, ("vorlagennummer", "datum"))
        assert [(a.key, a.title, a.required) for a in hv.abschnitte] == [
            ("beschlussvorschlag", "Beschluss", True),
            ("anlagen", "Anlagen", False),
        ]

    def test_unbekannte_schrift_und_doppelte_kennung(self, tenant: SessionTenant, verwaltung: Any) -> None:
        user, _ = verwaltung
        modell = SessionHouseTemplate.objects.create(tenant=tenant, name="Haus")
        antwort = api(user, tenant, va.HAUS_AENDERN, {"housetemplate": str(modell.pk), "font": "comic"})
        assert antwort.status_code == 422
        doppelt = [{"key": "a", "title": "A"}, {"key": "a", "title": "B"}]
        antwort = api(user, tenant, va.HAUS_AENDERN, {"housetemplate": str(modell.pk), "sections": doppelt})
        assert antwort.status_code == 422

    def test_loeschen_art_nimmt_den_standard(self, tenant: SessionTenant, verwaltung: Any) -> None:
        user, _ = verwaltung
        modell = SessionHouseTemplate.objects.create(tenant=tenant, name="Haus")
        art = vorlagenart_service.arten(tenant)[0]
        art.house_template = modell
        art.save()
        antwort = api(user, tenant, va.HAUS_LOESCHEN, {"housetemplate": str(modell.pk)})
        assert antwort.status_code == 201, antwort.content
        art.refresh_from_db()
        assert art.house_template_id is None

    def test_kopf_mit_infoblock_und_beratungsfolge(self, tenant: SessionTenant) -> None:
        hv = hausvorlage_service.standard(tenant)
        werte = {"vorlagennummer": "V/1/2027", "datum": "01.02.2027", "betreff": "Radweg <Nord>"}
        kopf = hausvorlage_service.kopf_html(
            hv, tenant, werte, [{"gremium": "Rat", "termin": "", "rolle": "Entscheidung"}]
        )
        assert "V/1/2027" in kopf and "Radweg &lt;Nord&gt;" in kopf
        assert '<table class="vorlage-beratungsfolge">' in kopf and "Entscheidung" in kopf
        konfig = hausvorlage_service.satz_konfig(hv, kopf=kopf, werte=werte)
        assert konfig["vorlage"] is True and konfig["briefpapier"]["kopf_html"] == kopf


# =============================================================================
# Dokument speichern und zur Freigabe vorlegen
# =============================================================================


class TestDokumentSpeichern:
    def test_speichern_bereinigt_und_leitet_ab(self, tenant: SessionTenant, sachbearbeitung: Any) -> None:
        user, _ = sachbearbeitung
        paper = vorlage(tenant)
        html = dokument(
            beschlussvorschlag="<p>Der Rat beschließt.</p><img src=x onerror=alert(1)>",
            sachverhalt="<p>Der Sachverhalt.</p>",
        )
        antwort = api(user, tenant, vo.DOKUMENT_SPEICHERN, {"paper": str(paper.pk), "content_html": html})
        assert antwort.status_code == 201, antwort.content
        paper.refresh_from_db()
        assert "onerror" not in paper.content_html
        assert (paper.resolution_text, paper.main_text) == ("Der Rat beschließt.", "Der Sachverhalt.")
        assert [t.key for t in vorlagen_inhalt.lesen(paper.content_html)][:2] == ["beschlussvorschlag", "sachverhalt"]

    def test_fremder_stand_wird_nicht_ueberschrieben(self, tenant: SessionTenant, sachbearbeitung: Any) -> None:
        user, _ = sachbearbeitung
        paper = vorlage(tenant)
        alt = vorlagen_inhalt.stand(paper)
        erste = {"paper": str(paper.pk), "content_html": dokument(beschlussvorschlag="<p>Eins</p>"), "stand": alt}
        assert api(user, tenant, vo.DOKUMENT_SPEICHERN, erste).status_code == 201

        zweite = {"paper": str(paper.pk), "content_html": dokument(beschlussvorschlag="<p>Zwei</p>"), "stand": alt}
        antwort = api(user, tenant, vo.DOKUMENT_SPEICHERN, zweite)
        assert antwort.status_code == 409, antwort.content
        paper.refresh_from_db()
        assert paper.resolution_text == "Eins"

        zweite["stand"] = vorlagen_inhalt.stand(paper)
        assert api(user, tenant, vo.DOKUMENT_SPEICHERN, zweite).status_code == 201
        paper.refresh_from_db()
        assert paper.resolution_text == "Zwei"

    def test_festgeschrieben_ab_der_vorlage(self, tenant: SessionTenant, sachbearbeitung: Any) -> None:
        user, _ = sachbearbeitung
        paper = vorlage(tenant, status="review")
        antwort = api(user, tenant, vo.DOKUMENT_SPEICHERN, {"paper": str(paper.pk), "content_html": dokument()})
        assert antwort.status_code == 409
        paper.refresh_from_db()
        assert paper.content_html == ""

    def test_leerer_pflichtabschnitt_haelt_die_vorlage_auf(self, tenant: SessionTenant, sachbearbeitung: Any) -> None:
        user, _ = sachbearbeitung
        paper = vorlage(tenant)
        api(
            user,
            tenant,
            vo.DOKUMENT_SPEICHERN,
            {"paper": str(paper.pk), "content_html": dokument(beschlussvorschlag="<p>B</p>")},
        )
        antwort = api(user, tenant, vo.VORLEGEN, {"paper": str(paper.pk)})
        assert antwort.status_code == 409, antwort.content
        assert "Sachverhalt" in antwort.json()["detail"]

        api(
            user,
            tenant,
            vo.DOKUMENT_SPEICHERN,
            {"paper": str(paper.pk), "content_html": dokument(beschlussvorschlag="<p>B</p>", sachverhalt="<p>S</p>")},
        )
        assert api(user, tenant, vo.VORLEGEN, {"paper": str(paper.pk)}).status_code == 201

    def test_pflichtangabe_der_art(self, tenant: SessionTenant, sachbearbeitung: Any) -> None:
        user, _ = sachbearbeitung
        art = SessionPaperKind.objects.create(
            tenant=tenant, paper_type="proposal", name="Mit Frist", rules={"required_fields": ["deadline"]}
        )
        paper = vorlage(tenant, kind=art)
        antwort = api(user, tenant, vo.VORLEGEN, {"paper": str(paper.pk)})
        assert antwort.status_code == 409
        assert "Frist" in antwort.json()["detail"]

    def test_fassung_und_vergleich_je_abschnitt(self, tenant: SessionTenant, sachbearbeitung: Any) -> None:
        from apps.session.services import paper_version_diff, paper_version_service

        user, session_user = sachbearbeitung
        paper = vorlage(tenant)
        api(
            user,
            tenant,
            vo.DOKUMENT_SPEICHERN,
            {"paper": str(paper.pk), "content_html": dokument(sachverhalt="<p>Alt</p>")},
        )
        paper.refresh_from_db()
        alt = paper_version_service.snapshot(paper, trigger="manual", user=session_user)
        api(
            user,
            tenant,
            vo.DOKUMENT_SPEICHERN,
            {"paper": str(paper.pk), "content_html": dokument(sachverhalt="<p>Neu</p>")},
        )
        paper.refresh_from_db()
        neu = paper_version_service.snapshot(paper, trigger="manual", user=session_user)
        assert "Alt" in alt.content_html and "Neu" in neu.content_html

        vergleich = paper_version_diff.compare(alt, neu, older_entries=[], newer_entries=[])
        geaendert = {text.label for text in vergleich.texts if text.changed}
        assert geaendert == {"Sachverhalt"}

    def test_sitzungsmappe_nutzt_die_abschnitte(self, tenant: SessionTenant) -> None:
        paper = vorlage(tenant)
        paper.content_html = dokument(sachverhalt="<p>Mit <strong>fett</strong></p>")
        paper.save()
        abschnitte = vorlage_ausgabe.mappe_abschnitte(vorlage_ausgabe.dokument(paper))
        assert ("Sachverhalt", "<p>Mit <strong>fett</strong></p>") in [(t, str(h)) for t, h in abschnitte]


# =============================================================================
# Befunde aus dem Review: Daten bleiben stimmig
# =============================================================================


class TestDokumentUndFelder:
    def test_inhalt_ohne_abschnitte_wird_abgelehnt(self, tenant: SessionTenant, sachbearbeitung: Any) -> None:
        user, _ = sachbearbeitung
        paper = vorlage(tenant, main_text="Alter Sachverhalt", resolution_text="Alter Beschluss")
        for html in ("<p>Neuer Text</p>", "<p>davor</p>" + dokument(beschlussvorschlag="<p>B</p>")):
            antwort = api(user, tenant, vo.DOKUMENT_SPEICHERN, {"paper": str(paper.pk), "content_html": html})
            assert antwort.status_code == 422, antwort.content
        paper.refresh_from_db()
        assert (paper.main_text, paper.resolution_text, paper.content_html) == (
            "Alter Sachverhalt",
            "Alter Beschluss",
            "",
        )

    def test_platzhalter_in_den_feldern_mit_aktuellem_wert(self, tenant: SessionTenant, sachbearbeitung: Any) -> None:
        user, _ = sachbearbeitung
        # Nummer erst bei der Freigabe: Beim Schreiben steht im Dokument noch kein Wert
        SessionNumberRange.objects.filter(tenant=tenant).update(assign_on="release")
        paper = vorlage(tenant)
        assert not paper.reference
        html = dokument(
            beschlussvorschlag='<p>Zu <span data-platzhalter="vorlagennummer">beliebig</span> beschließt der Rat.</p>'
        )
        api(user, tenant, vo.DOKUMENT_SPEICHERN, {"paper": str(paper.pk), "content_html": html})
        paper.refresh_from_db()
        assert "beliebig" not in paper.resolution_text
        assert paper.display_reference in paper.resolution_text

        paper.status = "approved"
        paper.save()
        paper.refresh_from_db()
        assert paper.reference
        assert paper.resolution_text == f"Zu {paper.reference} beschließt der Rat."

    def test_angaben_aendern_keine_texte_aus_dem_dokument(self, tenant: SessionTenant, sachbearbeitung: Any) -> None:
        user, _ = sachbearbeitung
        paper = vorlage(tenant)
        html = dokument(
            beschlussvorschlag='<p>Stand <span data-platzhalter="datum">x</span></p>', sachverhalt="<p>S</p>"
        )
        api(user, tenant, vo.DOKUMENT_SPEICHERN, {"paper": str(paper.pk), "content_html": html})
        paper.refresh_from_db()

        antwort = api(user, tenant, vo.AENDERN, {"paper": str(paper.pk), "main_text": "Über die Schnittstelle"})
        assert antwort.status_code == 422, antwort.content
        assert antwort.json()["errors"][0]["pointer"] == "/main_text"
        # Derselbe Text (etwa aus einem Formular, das ihn mitschickt) ist kein Widerspruch
        antwort = api(user, tenant, vo.AENDERN, {"paper": str(paper.pk), "main_text": paper.main_text})
        assert antwort.status_code == 201, antwort.content

        # Geänderte Angaben erreichen über die Platzhalter auch die Textfelder
        antwort = api(user, tenant, vo.AENDERN, {"paper": str(paper.pk), "date": "2027-03-01"})
        assert antwort.status_code == 201, antwort.content
        paper.refresh_from_db()
        assert paper.resolution_text == "Stand 01.03.2027"

    def test_stand_umfasst_die_textfelder_einer_altvorlage(self, tenant: SessionTenant, sachbearbeitung: Any) -> None:
        user, _ = sachbearbeitung
        paper = vorlage(tenant, main_text="Alt")
        alt = vorlagen_inhalt.stand(paper)
        # Jemand ändert den Sachverhalt im Formular „Angaben“, während der Editor offen ist
        api(user, tenant, vo.AENDERN, {"paper": str(paper.pk), "main_text": "Neu aus den Angaben"})
        inhalt = {"paper": str(paper.pk), "content_html": dokument(sachverhalt="<p>Editor</p>"), "stand": alt}
        assert api(user, tenant, vo.DOKUMENT_SPEICHERN, inhalt).status_code == 409
        paper.refresh_from_db()
        assert paper.main_text == "Neu aus den Angaben"

    def test_quittung_nennt_den_neuen_stand(self, tenant: SessionTenant, sachbearbeitung: Any) -> None:
        user, _ = sachbearbeitung
        paper = vorlage(tenant)
        inhalt = {"paper": str(paper.pk), "content_html": dokument(beschlussvorschlag="<p>B</p>")}
        antwort = api(user, tenant, vo.DOKUMENT_SPEICHERN, inhalt)
        paper.refresh_from_db()
        assert antwort.json()["data"]["stand"] == vorlagen_inhalt.stand(paper)

    def test_noe_station_im_kopf_nur_mit_recht(self, tenant: SessionTenant) -> None:
        ausschuss = SessionOrganization.objects.create(
            tenant=tenant, name="Hauptausschuss", organization_type="council"
        )
        sitzung = SessionMeeting.objects.create(
            tenant=tenant, organization=ausschuss, name="HA", start=timezone.now(), is_public=False
        )
        paper = vorlage(tenant)
        SessionConsultation.objects.create(paper=paper, organization=ausschuss, meeting=sitzung, role="decision")
        ohne = hausvorlage_service.beratungsfolge(paper)
        assert ohne == [{"gremium": "Nichtöffentliche Beratung", "termin": "", "rolle": ""}]
        mit = hausvorlage_service.beratungsfolge(paper, {"view_meetings", "view_non_public_meetings"})
        assert mit[0]["gremium"] == "Hauptausschuss"

    def test_mappe_zeigt_erlaeuterung_ohne_finanzabschnitt(self, tenant: SessionTenant) -> None:
        paper = vorlage(tenant, has_financial_impact=True, financial_impact_note="50.000 Euro im Haushalt 2027")
        paper.content_html = dokument(sachverhalt="<p>S</p>")
        paper.save()
        kontext = {
            "paper": paper,
            "abschnitte": vorlage_ausgabe.mappe_abschnitte(vorlage_ausgabe.dokument(paper)),
            "finanzen_im_dokument": vorlagen_inhalt.hat_abschnitt(paper.content_html, hausvorlage_service.FINANZEN),
        }
        assert "50.000 Euro im Haushalt 2027" in render_to_string("session/pdf/package_paper.html", kontext)

    def test_webp_logo_im_word_kopf(self) -> None:
        import base64
        import io

        from PIL import Image

        puffer = io.BytesIO()
        Image.new("RGB", (4, 4), "white").save(puffer, format="WEBP")
        logo = "data:image/webp;base64," + base64.b64encode(puffer.getvalue()).decode()
        png = vorlage_ausgabe._logo_fuer_word(logo)
        assert png is not None and png.startswith(b"\x89PNG")
        assert vorlage_ausgabe._logo_fuer_word("data:image/png;base64,%%%") is None
