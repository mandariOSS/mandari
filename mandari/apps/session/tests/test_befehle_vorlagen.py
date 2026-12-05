# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vorlagen, Unternummern, Freigabelauf und Fassungen als Befehle (Issue #1589, ``apps/session/befehle/vorlagen.py``).

Jeder Befehl über beide Wege: die Oberfläche (Formular, Meldung, Weiterleitung wie bisher) und die gemeinsame
Schnittstelle (``POST /api/mandari/v1/session/<mandant>/befehle/<befehl>/v1``). Dazu die Ablehnungen: Recht fehlt,
fremder Mandant, Inhalt gegen den Vertrag, fachliche Regeln. Die bisherigen Tests der Views (Vier-Augen-Prinzip,
Festschreibung, Körperschaften, Nummernkreise) laufen unverändert über dieselben Befehle.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from django.core import mail
from django.core.cache import cache

from apps.common.feldverschluesselung import pks_wo, verschluesseln
from apps.session.befehle import vorlagen as vo
from apps.session.models import (
    SessionAuditLog,
    SessionCosignature,
    SessionCosignatureRule,
    SessionOrganization,
    SessionPaper,
    SessionPaperVersion,
    SessionTenant,
)
from apps.session.services import paper_version_service

from .befehle_hilfen import api, formular, konto, pruefe_ablehnungen, pruefe_freigabe

pytestmark = pytest.mark.django_db

ALLE = [
    (vo.ANLEGEN, vo.anlegen),
    (vo.AENDERN, vo.aendern),
    (vo.UNTERNUMMER, vo.unternummer),
    (vo.VORLEGEN, vo.vorlegen),
    (vo.FREIGEBEN, vo.freigeben),
    (vo.ZURUECKWEISEN, vo.zurueckweisen),
    (vo.FASSUNG_SICHERN, vo.fassung_sichern),
    (vo.FASSUNG_WIEDERHERSTELLEN, vo.fassung_wiederherstellen),
]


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
def sachbearbeitung(tenant: SessionTenant) -> Any:
    return konto(tenant, can_create_papers=True, can_edit_papers=True, can_view_non_public_papers=True)


@pytest.fixture
def pruefung(tenant: SessionTenant) -> Any:
    return konto(tenant, can_approve_papers=True, can_view_non_public_papers=True)


def url(tenant: SessionTenant, pfad: str) -> str:
    return f"/session/{tenant.slug}{pfad}"


def vorlage(tenant: SessionTenant, **felder: Any) -> SessionPaper:
    werte = {"name": "Radweg Hauptstraße", "has_financial_impact": False, **felder}
    return SessionPaper.objects.create(tenant=tenant, **werte)


@pytest.mark.parametrize(("name", "fachfunktion"), ALLE)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: Any) -> None:
    pruefe_freigabe(name, fachfunktion)


@pytest.mark.parametrize("name", [name for name, _ in ALLE])
def test_ablehnungen_jedes_befehls(tenant: SessionTenant, fremd: SessionTenant, name: str) -> None:
    pruefe_ablehnungen(tenant, fremd, name, is_admin=True)


# =============================================================================
# Anlegen und Ändern
# =============================================================================


class TestAngaben:
    def test_anlegen_ueber_die_oberflaeche(self, tenant: SessionTenant, sachbearbeitung: Any) -> None:
        user, session_user = sachbearbeitung
        antwort, meldungen = formular(
            user,
            url(tenant, "/papers/create/"),
            {"name": "  Radweg Hauptstraße ", "paper_type": "proposal", "main_text": "<p>Sachverhalt</p>"},
        )

        paper = SessionPaper.objects.get(tenant=tenant)
        assert antwort.status_code == 302
        assert antwort["Location"] == url(tenant, f"/papers/{paper.pk}/")
        assert meldungen == [f"Vorlage wurde erstellt. {tenant.reference_label}: {paper.display_reference}."]
        assert (paper.name, paper.created_by_id, paper.status) == ("Radweg Hauptstraße", session_user.pk, "draft")
        eintrag = SessionAuditLog.objects.get(tenant=tenant, object_id=paper.pk, action="create")
        assert eintrag.user_id == session_user.pk

    def test_anlegen_und_aendern_ueber_die_schnittstelle(self, tenant: SessionTenant, sachbearbeitung: Any) -> None:
        user, _ = sachbearbeitung
        rat = SessionOrganization.objects.create(tenant=tenant, name="Rat", organization_type="council")
        antwort = api(user, tenant, vo.ANLEGEN, {"name": "Spielplatz", "main_organization": str(rat.pk)})
        assert antwort.status_code == 201, antwort.content
        paper = SessionPaper.objects.get(pk=antwort.json()["aggregate_id"])
        assert (paper.main_organization_id, paper.paper_type) == (rat.pk, "proposal")

        antwort = api(user, tenant, vo.AENDERN, {"paper": str(paper.pk), "deadline": "2026-12-15", "is_public": False})
        assert antwort.status_code == 201, antwort.content
        paper.refresh_from_db()
        assert (str(paper.deadline), paper.is_public, paper.name) == ("2026-12-15", False, "Spielplatz")

    def test_aendern_ueber_die_oberflaeche(self, tenant: SessionTenant, sachbearbeitung: Any) -> None:
        user, _ = sachbearbeitung
        paper = vorlage(tenant)
        antwort, meldungen = formular(
            user,
            url(tenant, f"/papers/{paper.pk}/edit/"),
            {
                "name": "Radweg Ringstraße",
                "paper_type": "proposal",
                "status": "draft",
                "is_public": "on",
                "has_financial_impact": "false",
            },
        )

        assert antwort.status_code == 302
        paper.refresh_from_db()
        assert paper.name == "Radweg Ringstraße"
        assert meldungen == [f"Vorlage wurde aktualisiert. {tenant.reference_label}: {paper.display_reference}."]

    def test_festgeschriebener_inhalt_im_formular_und_ueber_die_schnittstelle(
        self, tenant: SessionTenant, sachbearbeitung: Any
    ) -> None:
        user, _ = sachbearbeitung
        paper = vorlage(tenant, status="review")

        antwort, _ = formular(
            user,
            url(tenant, f"/papers/{paper.pk}/edit/"),
            {
                "name": "Anders",
                "paper_type": "proposal",
                "status": "review",
                "is_public": "on",
                "has_financial_impact": "false",
            },
        )
        assert antwort.status_code == 200
        assert paper_version_service.CONTENT_LOCKED_MESSAGE in antwort.content.decode()

        antwort = api(user, tenant, vo.AENDERN, {"paper": str(paper.pk), "name": "Anders"})
        assert antwort.status_code == 422
        assert antwort.json()["type"].endswith("/unzulaessig")
        assert antwort.json()["detail"] == paper_version_service.CONTENT_LOCKED_MESSAGE
        paper.refresh_from_db()
        assert paper.name == "Radweg Hauptstraße"

    def test_status_nur_ueber_den_freigabelauf(self, tenant: SessionTenant, sachbearbeitung: Any) -> None:
        user, _ = sachbearbeitung
        paper = vorlage(tenant)
        antwort = api(user, tenant, vo.AENDERN, {"paper": str(paper.pk), "status": "approved"})
        assert antwort.status_code == 422
        assert antwort.json()["detail"] == vo.STATUS_NICHT_WAEHLBAR
        assert antwort.json()["errors"][0]["pointer"] == "/status"

    def test_nummer_von_hand_nur_mit_einstellungsrecht(self, tenant: SessionTenant, sachbearbeitung: Any) -> None:
        user, _ = sachbearbeitung
        antwort = api(user, tenant, vo.ANLEGEN, {"name": "Altbestand", "reference": "V/0599/2024"})
        assert antwort.status_code == 403
        assert antwort.json()["detail"] == vo.NUMMER_NUR_EINSTELLUNGEN

        verwaltung, _ = konto(tenant, can_create_papers=True, can_manage_settings=True)
        assert api(verwaltung, tenant, vo.ANLEGEN, {"name": "Alt", "reference": "V/0599/2024"}).status_code == 201
        doppelt = api(verwaltung, tenant, vo.ANLEGEN, {"name": "Alt 2", "reference": "V/0599/2024"})
        assert doppelt.status_code == 422
        assert doppelt.json()["errors"][0]["pointer"] == "/reference"

    def test_vorlage_und_gremium_eines_anderen_mandanten(
        self, tenant: SessionTenant, fremd: SessionTenant, sachbearbeitung: Any
    ) -> None:
        user, _ = sachbearbeitung
        fremde = vorlage(fremd)
        gremium = SessionOrganization.objects.create(tenant=fremd, name="Rat", organization_type="council")

        antwort = api(user, tenant, vo.AENDERN, {"paper": str(fremde.pk), "name": "Gekapert"})
        assert antwort.status_code == 404
        assert antwort.json()["detail"] == vo.UNBEKANNT
        antwort = api(user, tenant, vo.ANLEGEN, {"name": "X", "main_organization": str(gremium.pk)})
        assert antwort.status_code == 422
        assert antwort.json()["errors"] == [{"pointer": "/main_organization", "detail": vo.NICHT_GEFUNDEN}]

    def test_nichtoeffentliche_vorlage_ohne_noe_recht_gibt_es_nicht(self, tenant: SessionTenant) -> None:
        user, _ = konto(tenant, can_edit_papers=True)
        paper = vorlage(tenant, is_public=False)
        antwort = api(user, tenant, vo.AENDERN, {"paper": str(paper.pk), "deadline": None})
        assert antwort.status_code == 404


# =============================================================================
# Unternummer
# =============================================================================


def test_unternummer_ueber_beide_wege(tenant: SessionTenant, sachbearbeitung: Any) -> None:
    user, _ = sachbearbeitung
    bezug = vorlage(tenant, reference="22-0593", status="approved")

    antwort, meldungen = formular(
        user, url(tenant, f"/papers/{bezug.pk}/unternummer/"), {"relation_type": "supplement"}
    )
    kind = SessionPaper.objects.get(parent_paper=bezug)
    assert antwort["Location"] == url(tenant, f"/papers/{kind.pk}/edit/")
    assert meldungen == [f"Ergänzung angelegt – {tenant.reference_label} {kind.display_reference}."]
    assert kind.relation_type == "supplement"

    antwort = api(user, tenant, vo.UNTERNUMMER, {"paper": str(bezug.pk), "relation_type": "answer"})
    assert antwort.status_code == 201, antwort.content
    assert SessionPaper.objects.get(pk=antwort.json()["aggregate_id"]).paper_type == "answer"

    _, meldungen = formular(user, url(tenant, f"/papers/{bezug.pk}/unternummer/"), {"relation_type": ""})
    assert meldungen == ["Bitte die Art des Bezugs wählen."]


def test_unternummer_braucht_die_nummer_der_bezugsvorlage(tenant: SessionTenant, sachbearbeitung: Any) -> None:
    user, _ = sachbearbeitung
    bezug = vorlage(tenant)
    SessionPaper.objects.filter(pk=bezug.pk).update(reference="")  # Nummer erst bei der Freigabe
    antwort = api(user, tenant, vo.UNTERNUMMER, {"paper": str(bezug.pk), "relation_type": "revision"})
    assert antwort.status_code == 409
    assert antwort.json()["type"].endswith("/ohne-nummer")


# =============================================================================
# Freigabelauf
# =============================================================================


class TestFreigabelauf:
    def test_vorlegen_freigeben_ueber_die_oberflaeche(
        self, tenant: SessionTenant, sachbearbeitung: Any, pruefung: Any, django_capture_on_commit_callbacks: Any
    ) -> None:
        paper = vorlage(tenant)
        mail.outbox = []
        with django_capture_on_commit_callbacks(execute=True):
            antwort, meldungen = formular(sachbearbeitung[0], url(tenant, f"/papers/{paper.pk}/workflow/submit/"))
        assert antwort["Location"] == url(tenant, f"/papers/{paper.pk}/")
        paper.refresh_from_db()
        assert paper.status == "review"
        assert meldungen == [f"Vorlage {paper.display_reference} wurde zur Freigabe vorgelegt."]
        assert any(pruefung[0].email in nachricht.to for nachricht in mail.outbox)

        _, meldungen = formular(pruefung[0], url(tenant, f"/papers/{paper.pk}/workflow/approve/"))
        paper.refresh_from_db()
        assert (paper.status, paper.approved_by_id) == ("approved", pruefung[1].pk)
        assert meldungen == [f"Vorlage wurde freigegeben – {tenant.reference_label} {paper.display_reference}."]

    def test_vorlegen_mit_mitzeichnung_und_zurueckweisen_ueber_die_schnittstelle(
        self, tenant: SessionTenant, sachbearbeitung: Any, pruefung: Any, django_capture_on_commit_callbacks: Any
    ) -> None:
        amt = SessionOrganization.objects.create(tenant=tenant, name="Kämmerei", organization_type="department")
        SessionCosignatureRule.objects.create(tenant=tenant, department=amt)
        paper = vorlage(tenant, created_by=sachbearbeitung[1])

        antwort = api(sachbearbeitung[0], tenant, vo.VORLEGEN, {"paper": str(paper.pk)})
        assert antwort.status_code == 201, antwort.content
        assert antwort.json()["data"] == {"status": "review", "mitzeichnungen": 1}

        offen = api(pruefung[0], tenant, vo.FREIGEBEN, {"paper": str(paper.pk)})
        assert offen.status_code == 409
        assert offen.json()["detail"] == "Freigabe nicht möglich — Mitzeichnung noch offen: Kämmerei."

        mail.outbox = []
        with django_capture_on_commit_callbacks(execute=True):
            antwort = api(pruefung[0], tenant, vo.ZURUECKWEISEN, {"paper": str(paper.pk), "comment": "Kosten?"})
        assert antwort.status_code == 201, antwort.content
        paper.refresh_from_db()
        assert paper.status == "draft"
        assert [nachricht.to for nachricht in mail.outbox] == [[sachbearbeitung[0].email]]
        eintrag = SessionAuditLog.objects.get(
            pk__in=pks_wo(
                SessionAuditLog.objects.filter(object_id=paper.pk),
                "changes",
                lambda w: isinstance(w, dict) and ("zurueckweisungs_kommentar") in w,
            )
        )
        # Mit der Browser-Sitzung ist der Weg die eigene Oberfläche, auch über die Adresse der Schnittstelle
        assert eintrag.changes["weg"] == "oberflaeche"
        assert SessionCosignature.objects.filter(paper=paper).count() == 1

    def test_zurueckweisen_ueber_die_oberflaeche(self, tenant: SessionTenant, pruefung: Any) -> None:
        paper = vorlage(tenant, status="review")
        _, meldungen = formular(
            pruefung[0], url(tenant, f"/papers/{paper.pk}/workflow/reject/"), {"comment": "Bitte ergänzen"}
        )
        paper.refresh_from_db()
        assert paper.status == "draft"
        assert meldungen == [f"Vorlage {paper.display_reference} wurde mit Anmerkungen zurückgewiesen."]

    def test_vorlegen_ohne_angabe_zu_finanzen(self, tenant: SessionTenant, sachbearbeitung: Any) -> None:
        paper = vorlage(tenant, has_financial_impact=None)
        _, meldungen = formular(sachbearbeitung[0], url(tenant, f"/papers/{paper.pk}/workflow/submit/"))
        assert meldungen == [vo.FINANZEN_FEHLT]
        antwort = api(sachbearbeitung[0], tenant, vo.VORLEGEN, {"paper": str(paper.pk)})
        assert antwort.status_code == 409 and antwort.json()["detail"] == vo.FINANZEN_FEHLT

    def test_falscher_status(self, tenant: SessionTenant, pruefung: Any) -> None:
        paper = vorlage(tenant)
        antwort = api(pruefung[0], tenant, vo.FREIGEBEN, {"paper": str(paper.pk)})
        assert antwort.status_code == 409
        assert antwort.json()["detail"] == "Aktion nicht möglich: Vorlage ist im Status „Entwurf“."

    def test_vier_augen_auch_ueber_die_schnittstelle(self, tenant: SessionTenant) -> None:
        """Wer über die Schnittstelle inhaltlich bearbeitet, gibt nicht selbst frei (letzte Bearbeitung je Befehl)."""
        SessionTenant.objects.filter(pk=tenant.pk).update(four_eyes_papers="always")
        beides, person = konto(tenant, can_edit_papers=True, can_approve_papers=True)
        paper = vorlage(tenant)

        assert api(beides, tenant, vo.AENDERN, {"paper": str(paper.pk), "main_text": "<p>Neu</p>"}).status_code == 201
        paper.refresh_from_db()
        assert paper.content_edited_by_id == person.pk
        SessionPaper.objects.filter(pk=paper.pk).update(status="review")

        antwort = api(beides, tenant, vo.FREIGEBEN, {"paper": str(paper.pk)})
        assert antwort.status_code == 403
        assert antwort.json()["type"].endswith("/vier-augen-prinzip")


# =============================================================================
# Fassungen
# =============================================================================


def test_fassung_sichern_und_wiederherstellen_ueber_beide_wege(tenant: SessionTenant, sachbearbeitung: Any) -> None:
    user, session_user = sachbearbeitung
    paper = vorlage(tenant, main_text="<p>Erste Fassung</p>")

    antwort, meldungen = formular(user, url(tenant, f"/papers/{paper.pk}/fassungen/sichern/"), {"note": "Stand A"})
    assert antwort["Location"] == url(tenant, f"/papers/{paper.pk}/fassungen/")
    assert meldungen == ["Fassung 1 wurde gesichert."]
    erste = SessionPaperVersion.objects.get(paper=paper, number=1)
    assert (erste.note, erste.created_by_id) == ("Stand A", session_user.pk)

    SessionPaper.objects.filter(pk=paper.pk).update(
        main_text=verschluesseln(paper.tenant, "session.SessionPaper.main_text", "<p>Zweite Fassung</p>")
    )
    antwort = api(user, tenant, vo.FASSUNG_SICHERN, {"paper": str(paper.pk)})
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"] == {"number": 2}

    antwort, meldungen = formular(user, url(tenant, f"/papers/{paper.pk}/fassungen/1/wiederherstellen/"))
    assert antwort["Location"] == url(tenant, f"/papers/{paper.pk}/")
    assert meldungen == ["Fassung 1 wurde als neue Fassung 3 wiederhergestellt."]
    paper.refresh_from_db()
    assert paper.main_text == "<p>Erste Fassung</p>"

    antwort = api(user, tenant, vo.FASSUNG_WIEDERHERSTELLEN, {"paper": str(paper.pk), "number": 2})
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"]["restored_from"] == 2
    unbekannt = api(user, tenant, vo.FASSUNG_WIEDERHERSTELLEN, {"paper": str(paper.pk), "number": 99})
    assert unbekannt.status_code == 404 and unbekannt.json()["detail"] == vo.FASSUNG_UNBEKANNT


def test_wiederherstellen_nur_im_entwurf(tenant: SessionTenant, sachbearbeitung: Any) -> None:
    user, _ = sachbearbeitung
    paper = vorlage(tenant)
    paper_version_service.save_manually(paper, user=None, note="")
    SessionPaper.objects.filter(pk=paper.pk).update(status="approved")

    _, meldungen = formular(user, url(tenant, f"/papers/{paper.pk}/fassungen/1/wiederherstellen/"))
    assert meldungen and meldungen[0].startswith("Wiederherstellen ist nur im Entwurf möglich")
    antwort = api(user, tenant, vo.FASSUNG_WIEDERHERSTELLEN, {"paper": str(paper.pk), "number": 1})
    assert antwort.status_code == 409


def test_hinweise_der_wiederherstellung_kommen_mit_kennungen(tenant: SessionTenant) -> None:
    hinweise = [{"art": paper_version_service.HINT_RELATION_GONE, "feld": "main_organization"}]
    paper = vorlage(tenant)
    version = paper_version_service.save_manually(paper, user=None, note="")
    version.details = {"main_organization": {"id": "x", "name": "Bauausschuss"}}
    assert paper_version_service.restore_notes(version, hinweise) == [
        "„Bauausschuss“ gibt es nicht mehr – die bisherige Angabe bleibt."
    ]
