# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Befehle der RIS-Ansichten in Work (Issue #1590, ``apps/work/befehle/ris.py``).

- ``work.document.create_from_inquiry``: Antwortentwurf von „Anfrage beantworten“ als Dokument übernehmen (#1488).
- ``work.risreassignment.revert``: Übernahme der Work-Daten nach einer Neuveröffentlichung im RIS zurücknehmen (#868).

Beide Wege laufen durch dieselbe Fachfunktion: die Formulare der Recherche mit ``ausfuehren(request, …)`` und
``POST /api/mandari/v1/work/<organisation>/befehle/<befehl>/v1`` mit Browser-Sitzung oder Access-Token im Namen einer
Person (Scope ``work:schreiben``). Geprüft werden Rechte, Mandantentrennung, ungültiger Inhalt und das Protokoll.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from django.utils.safestring import mark_safe

from apps.accounts.oidc import catalog
from apps.accounts.tests import oidc_hilfen as h
from apps.accounts.tests.test_login_2fa import enable_2fa
from apps.common.tests.factories import OrganizationFactory
from apps.work import befehle
from apps.work.befehle import ris as ris_befehle
from apps.work.faction.models import FactionAuditLog
from apps.work.meetings.models import AgendaItemNote, MeetingPreparation
from apps.work.motions.models import Motion
from apps.work.ris import anfrage_dokument, anfragen, verknuepfungen
from apps.work.ris.models import RisAnker, RisNeuzuordnung
from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlMeeting,
    OParlOrganization,
    OParlPaper,
    OParlSource,
)

pytestmark = pytest.mark.django_db

RIS = "https://ris.example.org"
RECHTE_ANFRAGE = list(anfrage_dokument.RECHTE)
RECHTE_VORSTAND = ["ris.view", "meetings.view", "meetings.prepare", "organization.edit"]


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _api(user: Any, org: Any, befehl: str, inhalt: dict[str, Any], **kopf: str) -> Any:
    client = Client()
    if user is not None:
        client.force_login(user)
    url = f"/api/mandari/v1/work/{org.slug}/befehle/{befehl}/v1"
    headers = {"Idempotency-Key": str(uuid.uuid4()), **kopf}
    return client.post(url, data=json.dumps(inhalt), content_type="application/json", headers=headers)


# =============================================================================
# Antwortentwurf als Dokument
# =============================================================================


def _entwurf() -> anfragen.Entwurf:
    """Ein geprüfter Entwurf, wie ihn „Anfrage beantworten“ anzeigt (ohne KI-Aufruf)."""
    text = "Der Rat hat die Sanierung der Sporthalle am 12. März beschlossen [1]."
    return anfragen.Entwurf(
        anfrage="Wann wird die Sporthalle saniert?",
        art="buerger",
        anrede="Sehr geehrte Frau Muster,",
        betreff="Sanierung der Sporthalle",
        absaetze=[anfragen.Absatz(html=mark_safe(text), text=text, text_belegt=text)],
        fundstellen=[
            anfragen.Fundstelle(1, "Sanierung der Sporthalle", "vorgang", "/work/", "https://ratsdaten.example/v/1/")
        ],
        offen=["Zu den Kosten liegt nichts vor."],
        absender=["Vera Beispielfrau"],
    )


@pytest.fixture
def verfasserin(org: Any, make_member: Any) -> Any:
    return make_member(org, RECHTE_ANFRAGE)


class TestAusAnfrage:
    def test_oberflaeche_legt_dokument_an_und_protokolliert(self, org: Any, verfasserin: Any, client_for: Any) -> None:
        siegel = anfrage_dokument.siegel(_entwurf(), org, verfasserin)
        adresse = reverse("work:ris_anfrage_dokument", kwargs={"org_slug": org.slug})

        antwort = client_for(verfasserin.user).post(adresse, {"siegel": siegel}, follow=True)

        dokument = Motion.objects.get()
        assert antwort.redirect_chain[0][0] == reverse(
            "work:document_editor", kwargs={"org_slug": org.slug, "motion_id": dokument.pk}
        )
        assert anfrage_dokument.ANGELEGT in antwort.content.decode()
        assert dokument.title == "Antwort: Sanierung der Sporthalle" and dokument.author == verfasserin
        eintrag = FactionAuditLog.objects.get(organization=org, object_id=dokument.pk, action="create")
        assert eintrag.membership_id == verfasserin.pk
        assert eintrag.changes == {"quelle": "anfrage", "weg": "oberflaeche"}

    def test_schnittstelle_mit_browser_sitzung_einmal_je_entwurf(self, org: Any, verfasserin: Any) -> None:
        inhalt = {"seal": anfrage_dokument.siegel(_entwurf(), org, verfasserin)}

        erste = _api(verfasserin.user, org, ris_befehle.AUS_ANFRAGE, inhalt)
        zweite = _api(verfasserin.user, org, ris_befehle.AUS_ANFRAGE, inhalt)

        assert erste.status_code == 201, erste.content
        dokument = Motion.objects.get()
        assert erste.json()["reference"] == str(dokument.pk) and erste.json()["data"] == {"created": True}
        # Dasselbe Paket mit einem neuen Schlüssel: dasselbe Dokument, kein zweites
        assert zweite.status_code == 201 and zweite.json()["data"] == {"created": False}
        assert zweite.json()["reference"] == str(dokument.pk) and Motion.objects.count() == 1
        assert list(dokument.checklist_items.values_list("title", flat=True))[-1] == (
            "Offen: Zu den Kosten liegt nichts vor."
        )

    def test_access_token_im_namen_einer_person(self, org: Any, verfasserin: Any) -> None:
        app = h.anwendung(name="Fraktionsapp", scopes=["openid", catalog.WORK_SCHREIBEN])[0]
        with h.eingeschaltet():
            enable_2fa(verfasserin.user)
            token = h.access_token(app, verfasserin.user, scope=f"openid {catalog.WORK_SCHREIBEN}")
            antwort = _api(
                None,
                org,
                ris_befehle.AUS_ANFRAGE,
                {"seal": anfrage_dokument.siegel(_entwurf(), org, verfasserin)},
                Authorization=f"Bearer {token}",
            )

        assert antwort.status_code == 201, antwort.content
        eintrag = FactionAuditLog.objects.get(organization=org, action="create", model_name="Motion")
        assert eintrag.changes["weg"] == "schnittstelle" and eintrag.changes["anwendung"] == app.client_id

    def test_ohne_recht_403(self, org: Any, make_member: Any) -> None:
        nur_lesen = make_member(org, ["ris.view", "motions.view"])
        antwort = _api(
            nur_lesen.user, org, ris_befehle.AUS_ANFRAGE, {"seal": anfrage_dokument.siegel(_entwurf(), org, nur_lesen)}
        )
        assert antwort.status_code == 403
        assert antwort.json()["detail"] == befehle.KEIN_RECHT
        assert not Motion.objects.exists()

    def test_paket_einer_anderen_organisation_oder_person_gilt_nicht(
        self, org: Any, verfasserin: Any, make_member: Any
    ) -> None:
        fremd = OrganizationFactory()  # type: ignore[no-untyped-call]
        fremde_verfasserin = make_member(fremd, RECHTE_ANFRAGE)
        kollegin = make_member(org, RECHTE_ANFRAGE)
        for person, paket in (
            (fremde_verfasserin, anfrage_dokument.siegel(_entwurf(), org, verfasserin)),
            (kollegin, anfrage_dokument.siegel(_entwurf(), org, verfasserin)),
        ):
            antwort = _api(person.user, person.organization, ris_befehle.AUS_ANFRAGE, {"seal": paket})
            assert antwort.status_code == 422
            assert antwort.json()["type"].endswith("unzulaessig")
            assert antwort.json()["detail"] == anfrage_dokument.UNGUELTIG
        assert not Motion.objects.exists()

    def test_ohne_mitgliedschaft_403(self, org: Any, verfasserin: Any, make_member: Any) -> None:
        aussen = make_member(OrganizationFactory(), RECHTE_ANFRAGE)  # type: ignore[no-untyped-call]
        paket = anfrage_dokument.siegel(_entwurf(), org, verfasserin)
        antwort = _api(aussen.user, org, ris_befehle.AUS_ANFRAGE, {"seal": paket})
        assert antwort.status_code == 403
        assert antwort.json()["detail"] == befehle.KEIN_ZUGANG

    def test_ungueltiger_inhalt_422(self, org: Any, verfasserin: Any, client_for: Any) -> None:
        verfaelscht = anfrage_dokument.siegel(_entwurf(), org, verfasserin)[:-3] + "abc"
        assert _api(verfasserin.user, org, ris_befehle.AUS_ANFRAGE, {"seal": verfaelscht}).status_code == 422
        fehlt = _api(verfasserin.user, org, ris_befehle.AUS_ANFRAGE, {})
        assert fehlt.status_code == 422 and fehlt.json()["errors"]
        # Die Oberfläche zeigt denselben Satz wie bisher und führt zurück zur Anfrage
        adresse = reverse("work:ris_anfrage_dokument", kwargs={"org_slug": org.slug})
        antwort = client_for(verfasserin.user).post(adresse, {"siegel": verfaelscht})
        assert antwort.url == reverse("work:ris_anfrage", kwargs={"org_slug": org.slug})
        assert not Motion.objects.exists()


# =============================================================================
# Übernahme aus dem RIS zurücknehmen
# =============================================================================


@pytest.fixture
def body(org: Any, settings: Any) -> OParlBody:
    settings.WORK_RIS_RELINK = "aktiv"
    source = OParlSource.objects.create(name="Test-RIS", url=f"{RIS}/system")
    body = OParlBody.objects.create(external_id=f"{RIS}/body/1", source=source, name="Stadt Test")
    org.body = body
    org.save(update_fields=["body"])
    return body


@pytest.fixture
def vorstand(org: Any, make_member: Any) -> Any:
    return make_member(org, RECHTE_VORSTAND)


def _sitzung(body: OParlBody, adresse: str, rat: OParlOrganization, vorlage: OParlPaper) -> OParlAgendaItem:
    beginn = timezone.localtime(timezone.now() + timedelta(days=3)).replace(hour=17, minute=0, second=0, microsecond=0)
    sitzung = OParlMeeting.objects.create(external_id=f"{RIS}/{adresse}", body=body, name="Rat", start=beginn)
    sitzung.organizations.set([rat])
    item = OParlAgendaItem.objects.create(
        external_id=f"{RIS}/{adresse}/top/1", meeting=sitzung, number="1", name="Haushalt"
    )
    OParlConsultation.objects.create(
        external_id=f"{RIS}/{adresse}/consultation/1",
        body=body,
        paper=vorlage,
        agenda_item_external_id=item.external_id,
        meeting_external_id=sitzung.external_id,
    )
    return item


@pytest.fixture
def uebernahme(org: Any, body: OParlBody, vorstand: Any) -> dict[str, Any]:
    """Eine neu veröffentlichte Sitzung, an die Vorbereitung und Notiz umgezogen sind."""
    rat = OParlOrganization.objects.create(external_id=f"{RIS}/organization/rat", body=body, name="Rat")
    vorlage = OParlPaper.objects.create(external_id=f"{RIS}/paper/1", body=body, name="Haushalt", reference="V/1")
    alt_top = _sitzung(body, "meeting/1", rat, vorlage)
    alt = alt_top.meeting
    vorbereitung = MeetingPreparation.objects.create(organization=org, meeting=alt, is_prepared=True)
    notiz: Any = AgendaItemNote(organization=org, agenda_item=alt_top, author=vorstand)
    notiz.set_content_encrypted("Inhalt der Fraktion")
    notiz.save()
    jetzt = timezone.now() + verknuepfungen.RUHEZEIT + timedelta(minutes=1)
    verknuepfungen.abgleichen(modus="aktiv", jetzt=jetzt)
    alt.mark_deleted()
    neu_top = _sitzung(body, "meeting/1-neu", rat, vorlage)
    OParlMeeting.objects.filter(pk__in=[alt.pk, neu_top.meeting_id]).update(updated_at=jetzt + timedelta(minutes=1))
    verknuepfungen.abgleichen(modus="aktiv", jetzt=jetzt + 2 * verknuepfungen.RUHEZEIT)
    eintrag = RisNeuzuordnung.objects.get(organization=org, art=RisAnker.ART_SITZUNG)
    assert MeetingPreparation.objects.get(pk=vorbereitung.pk).meeting_id == neu_top.meeting_id
    return {
        "eintrag": eintrag,
        "alt": alt,
        "alt_top": alt_top,
        "neu": neu_top.meeting,
        "neu_top": neu_top,
        "vorbereitung": vorbereitung,
        "notiz": notiz,
    }


def _zurueck(d: dict[str, Any]) -> bool:
    return bool(
        MeetingPreparation.objects.get(pk=d["vorbereitung"].pk).meeting_id == d["alt"].pk
        and AgendaItemNote.objects.get(pk=d["notiz"].pk).agenda_item_id == d["alt_top"].pk
    )


class TestUebernahmeZuruecknehmen:
    def test_sitzungsseite_nennt_uebernahme_und_nimmt_sie_zurueck(
        self, org: Any, vorstand: Any, uebernahme: dict[str, Any], client_for: Any
    ) -> None:
        client = client_for(vorstand.user)
        seite = reverse("work:ris_meeting_detail", kwargs={"org_slug": org.slug, "meeting_id": uebernahme["neu"].pk})
        html = client.get(seite).content.decode()
        assert 'data-testid="ris-uebernahme"' in html and "Übernahme zurücknehmen" in html

        adresse = reverse(
            "work:ris_uebernahme_zuruecknehmen", kwargs={"org_slug": org.slug, "meeting_id": uebernahme["neu"].pk}
        )
        antwort = client.post(adresse, {"uebernahme": str(uebernahme["eintrag"].pk)}, follow=True)

        assert antwort.redirect_chain[0][0] == seite
        assert "Übernahme zurückgenommen." in antwort.content.decode()
        assert 'data-testid="ris-uebernahme"' not in antwort.content.decode()
        assert _zurueck(uebernahme)
        eintrag = FactionAuditLog.objects.get(organization=org, object_id=uebernahme["eintrag"].pk)
        assert eintrag.membership_id == vorstand.pk and eintrag.action == "update"
        assert eintrag.changes == {
            "art": "sitzung",
            "zurueckgenommen": 2,
            "offen": 0,
            "weg": "oberflaeche",
        }

    @pytest.mark.parametrize("neues_design", [False, True], ids=["bisher", "neu"])
    def test_vorbereitung_nennt_uebernahme_und_fuehrt_zurueck(
        self, org: Any, vorstand: Any, uebernahme: dict[str, Any], client_for: Any, neues_design: bool
    ) -> None:
        org.work_new_design = neues_design
        org.save(update_fields=["work_new_design"])
        client = client_for(vorstand.user)
        seite = reverse("work:meeting_prepare", kwargs={"org_slug": org.slug, "meeting_id": uebernahme["neu"].pk})
        html = client.get(seite).content.decode()
        assert 'data-testid="ris-uebernahme"' in html and "Übernahme zurücknehmen" in html
        assert 'name="zurueck" value="vorbereitung"' in html

        adresse = reverse(
            "work:ris_uebernahme_zuruecknehmen", kwargs={"org_slug": org.slug, "meeting_id": uebernahme["neu"].pk}
        )
        antwort = client.post(adresse, {"uebernahme": str(uebernahme["eintrag"].pk), "zurueck": "vorbereitung"})

        assert antwort.status_code == 302 and antwort.url == seite
        assert _zurueck(uebernahme)
        assert 'data-testid="ris-uebernahme"' not in client.get(seite).content.decode()

    @pytest.mark.parametrize("neues_design", [False, True], ids=["bisher", "neu"])
    def test_vorbereitung_ohne_recht_ohne_knopf(
        self, org: Any, uebernahme: dict[str, Any], make_member: Any, client_for: Any, neues_design: bool
    ) -> None:
        org.work_new_design = neues_design
        org.save(update_fields=["work_new_design"])
        vorbereitend = make_member(org, ["ris.view", "meetings.view", "meetings.prepare"])
        seite = reverse("work:meeting_prepare", kwargs={"org_slug": org.slug, "meeting_id": uebernahme["neu"].pk})
        html = client_for(vorbereitend.user).get(seite).content.decode()
        assert 'data-testid="ris-uebernahme"' in html and "Übernahme zurücknehmen" not in html

    def test_vorbereitung_einer_anderen_sitzung_ohne_hinweis(
        self, org: Any, vorstand: Any, uebernahme: dict[str, Any], client_for: Any
    ) -> None:
        # An der früheren Veröffentlichung gilt keine Übernahme: Die Daten sind von dort weggezogen
        seite = reverse("work:meeting_prepare", kwargs={"org_slug": org.slug, "meeting_id": uebernahme["alt"].pk})
        antwort = client_for(vorstand.user).get(seite)
        assert antwort.status_code == 200
        assert 'data-testid="ris-uebernahme"' not in antwort.content.decode()

    def test_schnittstelle_mit_browser_sitzung(self, org: Any, vorstand: Any, uebernahme: dict[str, Any]) -> None:
        antwort = _api(vorstand.user, org, ris_befehle.ZURUECKNEHMEN, {"reassignment": str(uebernahme["eintrag"].pk)})

        assert antwort.status_code == 201, antwort.content
        assert antwort.json()["data"] == {"art": "sitzung", "datensaetze": 2, "offen": 0}
        assert _zurueck(uebernahme)
        # Ein zweites Mal gibt es nichts mehr zurückzunehmen
        nochmal = _api(vorstand.user, org, ris_befehle.ZURUECKNEHMEN, {"reassignment": str(uebernahme["eintrag"].pk)})
        assert nochmal.status_code == 409 and nochmal.json()["detail"] == ris_befehle.SCHON_ZURUECK

    def test_ohne_recht_403_und_ohne_knopf(
        self, org: Any, uebernahme: dict[str, Any], make_member: Any, client_for: Any
    ) -> None:
        vorbereitend = make_member(org, ["ris.view", "meetings.view", "meetings.prepare"])
        seite = reverse("work:ris_meeting_detail", kwargs={"org_slug": org.slug, "meeting_id": uebernahme["neu"].pk})
        html = client_for(vorbereitend.user).get(seite).content.decode()
        assert 'data-testid="ris-uebernahme"' in html and "Übernahme zurücknehmen" not in html

        antwort = _api(
            vorbereitend.user, org, ris_befehle.ZURUECKNEHMEN, {"reassignment": str(uebernahme["eintrag"].pk)}
        )
        assert antwort.status_code == 403 and antwort.json()["detail"] == befehle.KEIN_RECHT
        assert not _zurueck(uebernahme)

    def test_uebernahme_einer_anderen_organisation_404(self, uebernahme: dict[str, Any], make_member: Any) -> None:
        fremd = OrganizationFactory()  # type: ignore[no-untyped-call]
        fremder_vorstand = make_member(fremd, RECHTE_VORSTAND)
        antwort = _api(
            fremder_vorstand.user, fremd, ris_befehle.ZURUECKNEHMEN, {"reassignment": str(uebernahme["eintrag"].pk)}
        )
        assert antwort.status_code == 404 and antwort.json()["detail"] == ris_befehle.UEBERNAHME_UNBEKANNT
        assert not _zurueck(uebernahme)

    def test_ohne_umzug_und_ungueltige_kennung_422(self, org: Any, vorstand: Any, uebernahme: dict[str, Any]) -> None:
        entfallen = RisNeuzuordnung.objects.create(
            organization=org, art=RisAnker.ART_TOP, von=uuid.uuid4(), ergebnis="entfallen"
        )
        antwort = _api(vorstand.user, org, ris_befehle.ZURUECKNEHMEN, {"reassignment": str(entfallen.pk)})
        assert antwort.status_code == 422 and antwort.json()["detail"] == ris_befehle.KEIN_UMZUG
        assert antwort.json()["type"].endswith("unzulaessig")

        ungueltig = _api(vorstand.user, org, ris_befehle.ZURUECKNEHMEN, {"reassignment": "keine-kennung"})
        assert ungueltig.status_code == 422 and ungueltig.json()["errors"]
        assert not _zurueck(uebernahme)

    def test_abgleich_laeuft_409(self, org: Any, vorstand: Any, uebernahme: dict[str, Any]) -> None:
        cache.add("work:ris_verknuepfungen_abgleichen", "1", timeout=60)
        antwort = _api(vorstand.user, org, ris_befehle.ZURUECKNEHMEN, {"reassignment": str(uebernahme["eintrag"].pk)})
        assert antwort.status_code == 409 and antwort.json()["detail"] == ris_befehle.ABGLEICH_LAEUFT
        assert not _zurueck(uebernahme)
