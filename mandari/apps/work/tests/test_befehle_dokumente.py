# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Erste Befehle von Work (Issue #1590) für Dokumente (Issue #1600).

- ``work.document.set_draft_mark``: Wasserzeichen „Entwurf“ im Editor und im PDF.
- ``work.template.create_from_document``: Vorlage aus einem Dokument samt Briefpapier, Textzeilen des Briefpapiers abwählbar.

Beide Wege laufen durch dieselbe Fachfunktion (``apps/work/befehle/dokumente.py``): aus einer View mit
``ausfuehren(request, …)`` und über ``POST /api/mandari/v1/work/<organisation>/befehle/<befehl>/v1`` mit der
Browser-Sitzung oder einem Access-Token im Namen einer Person (Scope ``work:schreiben``). Geprüft werden Rechte nach
dem Rechtemodell von Work, Zugriff auf das Dokument, Mandantentrennung und das Prüfprotokoll mit dem Weg.
"""

from __future__ import annotations

import io
import json
import uuid
from collections.abc import Iterator
from typing import Any, cast

import pypdfium2 as pdfium
import pypdfium2.raw as raw
import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, RequestFactory
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from apps.accounts.oidc import catalog
from apps.accounts.tests import oidc_hilfen as h
from apps.accounts.tests.test_login_2fa import enable_2fa
from apps.work import befehle
from apps.work.befehle import dokumente
from apps.work.faction.models import FactionAuditLog
from apps.work.motions import pdf_treu, vorlagen
from apps.work.motions.druck import druck_kontext
from apps.work.motions.import_service import MotionImportService
from apps.work.motions.models import Motion, MotionTemplate, OrganizationLetterhead
from apps.work.motions.tests.test_pdf_treu import ABSATZ, LINKS, _zeilenumbruch

pytestmark = pytest.mark.django_db

KOPFZEILE = "Antrag an den Rat Nr. A-R/0067/2026"
# Andere Entwürfe sehen (view_drafts) und alle Dokumente bearbeiten (edit_all), wie die Fraktionsgeschäftsführung
RECHTE_MITGLIED = ["motions.view", "motions.view_drafts", "motions.create", "motions.edit", "motions.edit_all"]
RECHTE_VORSTAND = [*RECHTE_MITGLIED, "organization.edit"]


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _koalitionsantrag() -> bytes:
    """Zwei Seiten wie ein gemeinsamer Antrag: Logos (Flächen), Kopfzeile mit Antragsnummer auf jeder Seite, Text."""
    puffer = io.BytesIO()
    leinwand = canvas.Canvas(puffer, pagesize=A4)
    breite, hoehe = A4
    for seite in range(2):
        leinwand.setFont("Helvetica-Bold", 9)
        leinwand.drawRightString(breite - LINKS, hoehe - 30, KOPFZEILE)
        if seite == 0:
            for nr, farbe in enumerate(((0.4, 0.7, 0.2), (0.9, 0.1, 0.1), (0.3, 0.1, 0.5))):
                leinwand.setFillColorRGB(*farbe)
                leinwand.rect(LINKS + nr * 150, hoehe - 110, 120, 50, fill=1, stroke=0)
            leinwand.setFillColorRGB(0, 0, 0)
        y = hoehe - 170
        leinwand.setFont("Helvetica-Bold", 13)
        leinwand.drawString(LINKS, y, "Ratsantrag" if seite == 0 else "Begründung")
        y -= 24
        leinwand.setFont("Helvetica", 11)
        for _ in range(3):
            for zeile in _zeilenumbruch(ABSATZ, breite - 2 * LINKS, "Helvetica", 11):
                leinwand.drawString(LINKS, y, zeile)
                y -= 14
            y -= 10
        leinwand.showPage()
    leinwand.save()
    return puffer.getvalue()


@pytest.fixture
def vorstand(org: Any, make_member: Any) -> Any:
    return make_member(org, RECHTE_VORSTAND)


@pytest.fixture
def mitglied(org: Any, make_member: Any) -> Any:
    return make_member(org, RECHTE_MITGLIED)


@pytest.fixture
def antrag(org: Any, vorstand: Any) -> Motion:
    """Übernommenes PDF mit dokumenteigenem Briefpapier (#1600), für die Organisation freigegeben."""
    datei = SimpleUploadedFile("koalition.pdf", _koalitionsantrag(), content_type="application/pdf")
    ergebnis = MotionImportService.import_pdf(datei, org, vorstand, visibility="organization")
    assert ergebnis.success and ergebnis.motion is not None
    # Organisationsweit (der Import setzt das nur mit dem Recht zum Teilen)
    Motion.objects.filter(pk=ergebnis.motion.pk).update(visibility="organization")
    return Motion.objects.get(pk=ergebnis.motion.pk)


def _api(user: Any, org: Any, befehl: str, inhalt: dict[str, Any], **kopf: str) -> Any:
    client = Client()
    if user is not None:
        client.force_login(user)
    url = f"/api/mandari/v1/work/{org.slug}/befehle/{befehl}/v1"
    headers = {"Idempotency-Key": str(uuid.uuid4()), **kopf}
    return client.post(url, data=json.dumps(inhalt), content_type="application/json", headers=headers)


def _seitentexte(daten: bytes) -> str:
    pdf = pdfium.PdfDocument(daten)
    return "\n".join(pdf[i].get_textpage().get_text_range() for i in range(len(pdf)))


def _flaechen(daten: bytes) -> int:
    pdf = pdfium.PdfDocument(daten)
    return sum(1 for i in range(len(pdf)) for obj in pdf[i].get_objects() if obj.type == raw.FPDF_PAGEOBJ_PATH)


# =============================================================================
# Wasserzeichen „Entwurf“
# =============================================================================


class TestEntwurfKennzeichnen:
    def test_oberflaeche_kennzeichnet_und_protokolliert(self, org: Any, antrag: Motion, vorstand: Any) -> None:
        anfrage = RequestFactory().post("/")
        anfrage.user = vorstand.user
        cast(Any, anfrage).organization = org

        ergebnis = befehle.ausfuehren(
            anfrage, dokumente.ENTWURF_KENNZEICHNEN, {"document": str(antrag.pk), "draft_mark": True}
        )

        assert ergebnis.ok, ergebnis.meldung
        antrag.refresh_from_db()
        assert antrag.draft_mark is True
        eintrag = FactionAuditLog.objects.get(organization=org, object_id=antrag.pk, action="update")
        assert eintrag.membership_id == vorstand.pk
        assert eintrag.changes == {"entwurf": True, "weg": "oberflaeche"}
        assert eintrag.object_repr == "Dokument"

    def test_schnittstelle_mit_browser_sitzung_und_wieder_aufheben(
        self, org: Any, antrag: Motion, mitglied: Any
    ) -> None:
        an = _api(mitglied.user, org, dokumente.ENTWURF_KENNZEICHNEN, {"document": str(antrag.pk), "draft_mark": True})
        assert an.status_code == 201, an.content
        assert an.json()["reference"] == str(antrag.pk)
        antrag.refresh_from_db()
        assert antrag.draft_mark is True
        assert druck_kontext(antrag, paket=True)["konfig"]["wasserzeichen"] == "Entwurf"

        aus = _api(
            mitglied.user, org, dokumente.ENTWURF_KENNZEICHNEN, {"document": str(antrag.pk), "draft_mark": False}
        )
        assert aus.status_code == 201, aus.content
        antrag.refresh_from_db()
        assert antrag.draft_mark is False
        assert druck_kontext(antrag, paket=True)["konfig"]["wasserzeichen"] == ""

    def test_access_token_im_namen_einer_person(self, org: Any, antrag: Motion, mitglied: Any) -> None:
        app = h.anwendung(name="Fraktionsapp", scopes=["openid", catalog.WORK_SCHREIBEN])[0]
        with h.eingeschaltet():
            enable_2fa(mitglied.user)
            token = h.access_token(app, mitglied.user, scope=f"openid {catalog.WORK_SCHREIBEN}")
            antwort = _api(
                None,
                org,
                dokumente.ENTWURF_KENNZEICHNEN,
                {"document": str(antrag.pk), "draft_mark": True},
                Authorization=f"Bearer {token}",
            )

        assert antwort.status_code == 201, antwort.content
        eintrag = FactionAuditLog.objects.get(organization=org, object_id=antrag.pk, action="update")
        assert eintrag.changes["weg"] == "schnittstelle"
        assert eintrag.changes["anwendung"] == app.client_id

    def test_ohne_recht_403(self, org: Any, antrag: Motion, make_member: Any) -> None:
        lesend = make_member(org, ["motions.view", "motions.view_drafts"])
        antwort = _api(
            lesend.user, org, dokumente.ENTWURF_KENNZEICHNEN, {"document": str(antrag.pk), "draft_mark": True}
        )
        assert antwort.status_code == 403
        assert antwort.json()["detail"] == befehle.KEIN_RECHT

    def test_privates_dokument_einer_anderen_person_404(self, org: Any, antrag: Motion, mitglied: Any) -> None:
        Motion.objects.filter(pk=antrag.pk).update(visibility="private")
        antwort = _api(
            mitglied.user, org, dokumente.ENTWURF_KENNZEICHNEN, {"document": str(antrag.pk), "draft_mark": True}
        )
        assert antwort.status_code == 404
        assert antwort.json()["detail"] == dokumente.DOKUMENT_UNBEKANNT

    def test_dokument_einer_anderen_organisation_404(self, antrag: Motion, make_member: Any) -> None:
        from apps.common.tests.factories import OrganizationFactory

        fremd = OrganizationFactory()  # type: ignore[no-untyped-call]
        fremdes_mitglied = make_member(fremd, RECHTE_VORSTAND)
        antwort = _api(
            fremdes_mitglied.user,
            fremd,
            dokumente.ENTWURF_KENNZEICHNEN,
            {"document": str(antrag.pk), "draft_mark": True},
        )
        assert antwort.status_code == 404
        antrag.refresh_from_db()
        assert antrag.draft_mark is False

    def test_ohne_mitgliedschaft_403(self, org: Any, antrag: Motion, make_member: Any) -> None:
        from apps.common.tests.factories import OrganizationFactory

        aussen = make_member(OrganizationFactory(), RECHTE_VORSTAND)  # type: ignore[no-untyped-call]
        antwort = _api(
            aussen.user, org, dokumente.ENTWURF_KENNZEICHNEN, {"document": str(antrag.pk), "draft_mark": True}
        )
        assert antwort.status_code == 403
        assert antwort.json()["detail"] == befehle.KEIN_ZUGANG


# =============================================================================
# Vorlage aus einem Dokument
# =============================================================================


class TestVorlageAusDokument:
    def test_briefpapier_texte_nennen_die_kopfzeile_als_vermerk(self, antrag: Motion) -> None:
        # Die Antragsnummer ergänzt die Verwaltung: Der Dialog wählt sie vorab ab
        assert vorlagen.briefpapier_texte_fuer_dialog(antrag) == [{"text": KOPFZEILE, "vermerk": True}]

    def test_vorlage_mit_kopie_des_briefpapiers_ohne_kopfzeile(self, org: Any, antrag: Motion, vorstand: Any) -> None:
        original = antrag.letterhead
        assert original is not None and original.dokument_id == antrag.pk
        inhalt = {
            "document": str(antrag.pk),
            "name": "Koalitionsantrag",
            "letterhead_name": "Koalition Grüne · SPD · Volt",
            "omit_letterhead_texts": [KOPFZEILE],
        }

        antwort = _api(vorstand.user, org, dokumente.VORLAGE_AUS_DOKUMENT, inhalt)

        assert antwort.status_code == 201, antwort.content
        quittung = antwort.json()
        vorlage = MotionTemplate.objects.get(pk=quittung["reference"])
        assert vorlage.organization == org and vorlage.name == "Koalitionsantrag"
        assert "Ratsantrag" in vorlage.content_template and "padding-left" in vorlage.content_template
        # Briefpapier der Organisation (in der Auswahl), mit den Maßen des Satzes, ohne die Kopfzeile, Logos bleiben
        briefpapier = vorlage.letterhead
        assert briefpapier is not None and briefpapier.pk != original.pk
        assert quittung["data"]["letterhead"] == str(briefpapier.pk)
        assert briefpapier.dokument_id is None and briefpapier.name == "Koalition Grüne · SPD · Volt"
        assert OrganizationLetterhead.objects.filter(pk=briefpapier.pk).exists()
        assert briefpapier.satz == original.satz and briefpapier.content_margin_left == original.content_margin_left
        neu, alt = vorlagen.briefpapier_lesen(briefpapier), vorlagen.briefpapier_lesen(original)
        assert KOPFZEILE in _seitentexte(alt) and KOPFZEILE not in _seitentexte(neu)
        assert _flaechen(neu) == _flaechen(alt) > 0
        # Das Dokument behält sein Briefpapier unverändert
        antrag.refresh_from_db()
        assert antrag.letterhead_id == original.pk
        aktionen = set(FactionAuditLog.objects.filter(organization=org).values_list("model_name", "action"))
        assert {("MotionTemplate", "create"), ("OrganizationLetterhead", "create")} <= aktionen

    def test_neues_dokument_aus_der_vorlage_bekommt_text_und_briefpapier(
        self, org: Any, antrag: Motion, vorstand: Any
    ) -> None:
        antwort = _api(
            vorstand.user, org, dokumente.VORLAGE_AUS_DOKUMENT, {"document": str(antrag.pk), "name": "Koalition"}
        )
        assert antwort.status_code == 201, antwort.content
        vorlage = MotionTemplate.objects.get(pk=antwort.json()["reference"])
        # Ohne eigenen Namen heißt das Briefpapier wie die Vorlage; ohne abgewählte Zeilen bleibt die Kopfzeile
        assert vorlage.letterhead is not None and vorlage.letterhead.name == "Koalition"
        assert KOPFZEILE in _seitentexte(vorlagen.briefpapier_lesen(vorlage.letterhead))

    def test_dokument_mit_briefpapier_der_organisation_nutzt_es_weiter(
        self, org: Any, antrag: Motion, vorstand: Any
    ) -> None:
        gemeinsam = OrganizationLetterhead.objects.create(organization=org, name="Fraktion", kind="generated")
        Motion.objects.filter(pk=antrag.pk).update(letterhead=gemeinsam)
        antwort = _api(
            vorstand.user, org, dokumente.VORLAGE_AUS_DOKUMENT, {"document": str(antrag.pk), "name": "Anfrage"}
        )
        assert antwort.status_code == 201, antwort.content
        vorlage = MotionTemplate.objects.get(pk=antwort.json()["reference"])
        assert vorlage.letterhead_id == gemeinsam.pk
        assert OrganizationLetterhead.objects.filter(organization=org).count() == 1

    def test_ohne_recht_auf_einstellungen_403(self, org: Any, antrag: Motion, mitglied: Any) -> None:
        antwort = _api(
            mitglied.user, org, dokumente.VORLAGE_AUS_DOKUMENT, {"document": str(antrag.pk), "name": "Koalition"}
        )
        assert antwort.status_code == 403
        assert not MotionTemplate.objects.filter(organization=org).exists()

    def test_leerer_name_422(self, org: Any, antrag: Motion, vorstand: Any) -> None:
        antwort = _api(vorstand.user, org, dokumente.VORLAGE_AUS_DOKUMENT, {"document": str(antrag.pk), "name": "   "})
        assert antwort.status_code == 422
        assert not MotionTemplate.objects.filter(organization=org).exists()


def test_ohne_texte_laesst_logos_und_anderen_text() -> None:
    hintergrund = pdf_treu.uebernehmen(_koalitionsantrag()).hintergrund_pdf
    assert pdf_treu.hintergrund_texte(hintergrund) == [KOPFZEILE]
    ohne = pdf_treu.ohne_texte(hintergrund, {KOPFZEILE})
    assert pdf_treu.hintergrund_texte(ohne) == []
    assert _flaechen(ohne) == _flaechen(hintergrund) > 0


@pytest.mark.parametrize(
    ("text", "vermerk"),
    [
        (KOPFZEILE, True),
        ("Vorlagen-Nr. V/0592/2026", True),
        ("Drucksache 12/2026", True),
        ("Az. 51.2-123", True),
        ("Eingang: 26.11.2026", True),
        ("Fraktion Volt · Rathausplatz 1 · 48143 Münster", False),
        ("Münster, 25.11.2026", False),
        ("Seite 2 von 2", False),
        ("Ratsfraktion GAL Münster", False),
    ],
)
def test_verwaltungsvermerk(text: str, vermerk: bool) -> None:
    assert vorlagen.verwaltungsvermerk(text) is vermerk
