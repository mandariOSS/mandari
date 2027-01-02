# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Work in der gemeinsamen Schnittstelle (Issue #1591): wirken ``work:lesen`` und ``work:schreiben`` an allen Operationen?

- Jeder Befehl von Work ist für die Schnittstelle freigegeben und verlangt genau ``work:schreiben``, in der Beschreibung
  wie zur Laufzeit: Ein Token nur mit ``work:lesen`` (oder einem Scope eines anderen Bereichs) bekommt an jedem Befehl
  403 ``insufficient_scope``, bevor der Inhalt gelesen wird.
- Die Abfragen (``apps.work.abfragen``) verlangen ``work:lesen`` im Namen einer Person (``work:schreiben`` allein nicht):
  Organisationen der Person mit Rollen und Rechten, Aufgaben, die sie sehen darf, nie aus nichtöffentlichen TOPs.
  Eine Anwendung einer Fraktion gilt nur für diese Organisation.
- Anträge, Fraktionssitzungen mit Tagesordnung und Termine (#1591): Rechte und Sichtbarkeit wie in der Oberfläche,
  nie Nichtöffentliches (Ordner „Nichtöffentliche Vorgänge“, nichtöffentliche TOPs, TOPs zu nichtöffentlichen TOPs des
  RIS), verschlüsselte Felder entschlüsselt, Seiten nach der Grenze der Anwendung, jeder Abruf im Prüfprotokoll.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.oidc import bindings, catalog
from apps.accounts.oidc.models import OAuthApplication, OAuthTokenUse
from apps.accounts.tests import oidc_hilfen as h
from apps.accounts.tests.test_login_2fa import enable_2fa
from apps.common.tests.factories import OrganizationFactory as _OrganizationFactory
from apps.work import abfragen, befehle
from apps.work.befehle import aufgaben as aufgaben_befehle
from apps.work.faction.models import (
    FactionAgendaItem,
    FactionAttendance,
    FactionMeeting,
    FactionMeetingType,
    FactionProtocolEntry,
)
from apps.work.motions.models import DocumentFolder, Motion
from apps.work.tasks import services as aufgaben_services
from apps.work.tasks.models import Task, TaskChecklistItem
from apps.work.termine.models import Termin, TerminTeilnahme
from hub.api.openapi import build_description
from hub.commands import get_dispatcher
from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlMeeting,
    OParlPaper,
    OParlSource,
)

from .befehlshilfen import api

pytestmark = pytest.mark.django_db


def OrganizationFactory(**felder: Any) -> Any:  # noqa: N802 – wie die Fabrik
    """Organisation aus der Fabrik (ohne Typen)."""
    return cast(Any, _OrganizationFactory)(**felder)


RECHTE = [
    "dashboard.view",
    "tasks.view",
    "tasks.create",
    "faction.view_public",
    "faction.view_non_public",
    "motions.view",
    "meetings.view",
]


@pytest.fixture(autouse=True)
def _umgebung() -> Iterator[None]:
    cache.clear()
    with h.eingeschaltet():
        yield
    cache.clear()


@pytest.fixture
def mitglied(org: Any, make_member: Any) -> Any:
    member = make_member(org, RECHTE, email="mitglied@example.org")
    member.is_sworn_in = True
    member.save(update_fields=["is_sworn_in"])
    return member


@pytest.fixture
def andere(org: Any, make_member: Any) -> Any:
    return make_member(org, RECHTE, email="andere@example.org")


def _token(user: Any, *scopes: str, owner: str = "") -> str:
    app = h.anwendung(name="Fraktions-App", scopes=["openid", *scopes])[0]
    if owner:
        OAuthApplication.objects.filter(pk=app.pk).update(owner=owner)
    return h.access_token(app, user, scope=" ".join(["openid", *scopes]))


def _get(token: str | None, pfad: str, **parameter: Any) -> Any:
    kopf = {"Authorization": f"Bearer {token}"} if token else {}
    return Client().get(f"/api/mandari/v1/work/{pfad}", parameter, headers=kopf)


def _work_befehle() -> list[tuple[str, int]]:
    dispatcher = get_dispatcher()
    return sorted(
        key for key in dispatcher.handlers if (exposure := dispatcher.exposure(*key)) and exposure.area == "work"
    )


class TestBefehle:
    def test_jeder_befehl_von_work_verlangt_work_schreiben(self) -> None:
        namen = _work_befehle()
        assert len(namen) > 100
        for name, version in namen:
            assert get_dispatcher().exposure(name, version) == befehle.FREIGABE, name
        assert befehle.FREIGABE.scopes == (catalog.WORK_SCHREIBEN,)

    def test_beschreibung_nennt_work_schreiben_an_jedem_befehl(self) -> None:
        pfade = build_description()["paths"]
        work = {pfad: eintrag for pfad, eintrag in pfade.items() if pfad.startswith("/api/mandari/v1/work/{")}
        befehlspfade = [pfad for pfad in work if "/befehle/" in pfad]
        assert len(befehlspfade) == len(_work_befehle())
        for pfad in befehlspfade:
            scopes = [scope for anforderung in work[pfad]["post"]["security"] for scope in [*anforderung.values()][0]]
            assert scopes == [catalog.WORK_SCHREIBEN], pfad

    @pytest.mark.parametrize("scope", [catalog.WORK_LESEN, catalog.SESSION_LESEN, catalog.RATSDATEN_LESEN])
    def test_ohne_work_schreiben_lehnt_jeder_befehl_ab(self, org: Any, mitglied: Any, scope: str) -> None:
        token = _token(mitglied.user, scope)
        client = Client()
        for name, version in _work_befehle():
            antwort = client.post(
                f"/api/mandari/v1/work/{org.slug}/befehle/{name}/v{version}",
                data=json.dumps({}),
                content_type="application/json",
                headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "8d0f5a2e-1c3b-4e7a-9f60-2b1d0c4e8a77"},
            )
            assert antwort.status_code == 403, name
            assert 'error="insufficient_scope"' in antwort["WWW-Authenticate"], name

    def test_mit_work_schreiben_handelt_die_anwendung_im_namen_der_person(self, org: Any, mitglied: Any) -> None:
        enable_2fa(mitglied.user)
        aufgabe = Task.objects.create(organization=org, title="Antrag lesen", created_by=mitglied)
        token = _token(mitglied.user, catalog.WORK_SCHREIBEN)
        antwort = api(None, org, aufgaben_befehle.ERLEDIGEN, {"task": str(aufgabe.pk)}, Authorization=f"Bearer {token}")
        assert antwort.status_code == 201, antwort.content
        aufgabe.refresh_from_db()
        assert aufgabe.is_completed

    def test_work_schreiben_ohne_zweiten_faktor_wirkt_nicht(self, org: Any, mitglied: Any) -> None:
        aufgabe = Task.objects.create(organization=org, title="Antrag lesen", created_by=mitglied)
        token = _token(mitglied.user, catalog.WORK_SCHREIBEN)
        antwort = api(None, org, aufgaben_befehle.ERLEDIGEN, {"task": str(aufgabe.pk)}, Authorization=f"Bearer {token}")
        assert antwort.status_code == 403
        assert not Task.objects.get(pk=aufgabe.pk).is_completed


class TestOrganisationen:
    def test_ohne_token_401(self) -> None:
        antwort = _get(None, "")
        assert antwort.status_code == 401
        assert antwort["Content-Type"].startswith("application/problem+json")
        assert "Bearer" in antwort["WWW-Authenticate"]

    def test_ungueltiges_token_401(self) -> None:
        antwort = _get("mandari_at_unbekannt", "")
        assert antwort.status_code == 401
        assert 'error="invalid_token"' in antwort["WWW-Authenticate"]

    def test_ohne_scope_403(self, mitglied: Any) -> None:
        antwort = _get(_token(mitglied.user, catalog.SESSION_LESEN), "")
        assert antwort.status_code == 403
        assert 'error="insufficient_scope"' in antwort["WWW-Authenticate"]

    def test_dienst_403(self) -> None:
        app = h.anwendung(
            name="Dienst", ablauf=OAuthApplication.GRANT_CLIENT_CREDENTIALS, scopes=[catalog.RATSDATEN_LESEN]
        )[0]
        token = h.access_token(app, None, scope=catalog.RATSDATEN_LESEN)
        assert _get(token, "").status_code == 403

    def test_organisationen_mit_rollen_und_rechten(self, org: Any, mitglied: Any) -> None:
        anderswo = OrganizationFactory(name="Andere Fraktion", slug="andere")
        inaktiv = OrganizationFactory(name="Alte Fraktion", slug="alt", is_active=False)
        for weitere in (anderswo, inaktiv):
            mitglied.__class__.objects.create(user=mitglied.user, organization=weitere)
        daten = _get(_token(mitglied.user, catalog.WORK_LESEN), "").json()["data"]
        assert [eintrag["kurzname"] for eintrag in daten] == ["andere", "fraktion-test"]
        eigene = daten[1]
        assert set(RECHTE) <= set(eigene["rechte"])
        assert eigene["rollen"] and not eigene["gast"]
        assert eigene["befehle"].endswith("/api/mandari/v1/work/fraktion-test/befehle/")
        assert eigene["aufgaben"].endswith("/api/mandari/v1/work/fraktion-test/aufgaben/")

    def test_anwendung_einer_fraktion_sieht_nur_ihre_organisation(self, org: Any, mitglied: Any) -> None:
        anderswo = OrganizationFactory(name="Andere Fraktion", slug="andere")
        mitglied.__class__.objects.create(user=mitglied.user, organization=anderswo)
        owner = bindings.compose(bindings.ORGANIZATION, str(anderswo.pk))
        daten = _get(_token(mitglied.user, catalog.WORK_LESEN, owner=owner), "").json()["data"]
        assert [eintrag["kurzname"] for eintrag in daten] == ["andere"]

    def test_work_schreiben_allein_genuegt_nicht_zum_lesen(self, mitglied: Any) -> None:
        enable_2fa(mitglied.user)
        assert _get(_token(mitglied.user, catalog.WORK_SCHREIBEN), "").status_code == 403
        assert _get(_token(mitglied.user, catalog.WORK_LESEN, catalog.WORK_SCHREIBEN), "").status_code == 200


class TestAufgaben:
    @pytest.fixture
    def sitzung(self, org: Any, mitglied: Any) -> FactionMeeting:
        return FactionMeeting.objects.create(
            organization=org, title="Fraktionssitzung", start=timezone.now(), status="ongoing", created_by=mitglied
        )

    def test_sichtbare_aufgaben_ohne_nichtoeffentliches(
        self, org: Any, mitglied: Any, andere: Any, sitzung: FactionMeeting
    ) -> None:
        noe = FactionAgendaItem.objects.create(meeting=sitzung, number="N1", title="Vergabe", visibility="internal")
        Task.objects.create(organization=org, title="Eigene", created_by=mitglied)
        Task.objects.create(organization=org, title="Für alle", created_by=andere, visibility="organization")
        Task.objects.create(organization=org, title="Privat von anderen", created_by=andere)
        Task.objects.create(
            organization=org,
            title="Aus dem NÖ-Teil",
            created_by=mitglied,
            related_faction_meeting=sitzung,
            related_faction_agenda_item=noe,
        )
        Task.objects.create(organization=org, title="Erledigt", created_by=mitglied, is_completed=True)
        token = _token(mitglied.user, catalog.WORK_LESEN)

        antwort = _get(token, f"{org.slug}/aufgaben/")
        assert antwort.status_code == 200, antwort.content
        titel = {eintrag["titel"]: eintrag for eintrag in antwort.json()["data"]}
        assert set(titel) == {"Eigene", "Für alle"}
        assert titel["Eigene"]["meine"] and not titel["Für alle"]["meine"]
        assert antwort.json()["meta"]["total"] == 2

        meine = _get(token, f"{org.slug}/aufgaben/", meine="true", erledigte="true").json()["data"]
        assert {eintrag["titel"] for eintrag in meine} == {"Eigene", "Erledigt"}

    def test_kein_nichtoeffentliches_aus_rat_und_protokoll(
        self, org: Any, mitglied: Any, sitzung: FactionMeeting
    ) -> None:
        quelle = OParlSource.objects.create(name="RIS", url="https://ris.example.org/system")
        body = OParlBody.objects.create(external_id="https://ris.example.org/body", source=quelle, name="Stadt")
        rat = OParlMeeting.objects.create(external_id="https://ris.example.org/m/1", body=body, name="Rat")
        noe_rat = OParlAgendaItem.objects.create(
            external_id="https://ris.example.org/a/1", meeting=rat, number="N1", name="Grundstück", public=False
        )
        noe_top = FactionAgendaItem.objects.create(meeting=sitzung, number="N1", title="Vergabe", visibility="internal")
        offen_top = FactionAgendaItem.objects.create(meeting=sitzung, number="1", title="Haushalt", visibility="public")
        aus_noe = FactionProtocolEntry.objects.create(
            meeting=sitzung, agenda_item=noe_top, entry_type="action", created_by=mitglied, order=1
        )
        ohne_top = FactionProtocolEntry.objects.create(
            meeting=sitzung, entry_type="action", created_by=mitglied, order=2
        )
        offen = FactionProtocolEntry.objects.create(
            meeting=sitzung, agenda_item=offen_top, entry_type="action", created_by=mitglied, order=3
        )
        Task.objects.create(organization=org, title="Aus dem Rat", created_by=mitglied, related_agenda_item=noe_rat)
        for titel, eintrag in (("Angebot prüfen", aus_noe), ("Personalfrage", ohne_top), ("Pressemitteilung", offen)):
            Task.objects.create(organization=org, title=titel, created_by=mitglied, related_protocol_entry=eintrag)
        daten = _get(_token(mitglied.user, catalog.WORK_LESEN), f"{org.slug}/aufgaben/").json()["data"]
        assert [eintrag["titel"] for eintrag in daten] == ["Pressemitteilung"]

    def test_kein_nichtoeffentliches_ueber_den_bezug_zum_ris(
        self, org: Any, mitglied: Any, sitzung: FactionMeeting
    ) -> None:
        """Öffentlich gestellte TOPs mit Bezug zu einem nichtöffentlichen TOP des RIS, samt Unterpunkten und Protokoll."""
        mit_noe = FactionAgendaItem.objects.create(
            meeting=sitzung, number="2", title="Grundstück", visibility="public", related_agenda_item=_ris_top(False)
        )
        unterpunkt = FactionAgendaItem.objects.create(
            meeting=sitzung, number="2.1", title="Gutachten", visibility="public", parent=mit_noe
        )
        mit_oe = FactionAgendaItem.objects.create(
            meeting=sitzung, number="3", title="Radweg", visibility="public", related_agenda_item=_ris_top(True)
        )
        for titel, top in (("Kaufpreis prüfen", mit_noe), ("Gutachten lesen", unterpunkt), ("Radweg", mit_oe)):
            Task.objects.create(
                organization=org,
                title=titel,
                created_by=mitglied,
                related_faction_meeting=sitzung,
                related_faction_agenda_item=top,
            )
        for nummer, (titel, top) in enumerate(
            (("Vertrag", mit_noe), ("Wertermittlung", unterpunkt), ("Ampel", mit_oe))
        ):
            eintrag = FactionProtocolEntry.objects.create(
                meeting=sitzung, agenda_item=top, entry_type="action", created_by=mitglied, order=nummer
            )
            Task.objects.create(organization=org, title=titel, created_by=mitglied, related_protocol_entry=eintrag)

        daten = _get(_token(mitglied.user, catalog.WORK_LESEN), f"{org.slug}/aufgaben/").json()["data"]
        assert {eintrag["titel"] for eintrag in daten} == {"Radweg", "Ampel"}

    def test_sammeluebernahme_setzt_den_top(self, org: Any, mitglied: Any, sitzung: FactionMeeting) -> None:
        noe_top = FactionAgendaItem.objects.create(meeting=sitzung, number="N1", title="Vergabe", visibility="internal")
        eintrag = FactionProtocolEntry.objects.create(
            meeting=sitzung, agenda_item=noe_top, entry_type="action", created_by=mitglied, order=1
        )
        aufgaben_services.import_protocol_entries(org, mitglied, [str(eintrag.pk)])
        assert Task.objects.get(related_protocol_entry=eintrag).related_faction_agenda_item == noe_top

    @pytest.mark.parametrize("stand", ["gast", "inaktiv", "auslauf"])
    def test_gast_inaktiv_und_auslauf(self, org: Any, mitglied: Any, stand: str) -> None:
        Task.objects.create(organization=org, title="Für alle", created_by=mitglied, visibility="organization")
        staende: dict[str, dict[str, Any]] = {
            "gast": {"is_guest": True},
            "inaktiv": {"is_active": False},
            "auslauf": {"is_active": False, "deletion_scheduled_at": timezone.now()},
        }
        felder = staende[stand]
        type(mitglied).objects.filter(pk=mitglied.pk).update(**felder)
        token = _token(mitglied.user, catalog.WORK_LESEN)
        assert _get(token, f"{org.slug}/aufgaben/").status_code == 403
        organisationen = _get(token, "").json()["data"]
        assert organisationen == [] if stand != "gast" else organisationen[0]["rechte"] == []

    def test_seiten_nach_grenze_der_anwendung(self, org: Any, mitglied: Any) -> None:
        for nummer in range(3):
            Task.objects.create(organization=org, title=f"Aufgabe {nummer}", created_by=mitglied)
        app = h.anwendung(name="Fraktions-App", scopes=["openid", catalog.WORK_LESEN])[0]
        OAuthApplication.objects.filter(pk=app.pk).update(max_page_size=2)
        token = h.access_token(app, mitglied.user, scope=f"openid {catalog.WORK_LESEN}")
        antwort = _get(token, f"{org.slug}/aufgaben/", limit=50).json()
        assert len(antwort["data"]) == 2 and antwort["meta"] == {"total": 3, "limit": 2, "offset": 0}

    def test_ohne_recht_403(self, org: Any, make_member: Any) -> None:
        ohne = make_member(org, ["dashboard.view"], email="ohne@example.org")
        antwort = _get(_token(ohne.user, catalog.WORK_LESEN), f"{org.slug}/aufgaben/")
        assert antwort.status_code == 403 and antwort.json()["detail"] == abfragen.KEIN_RECHT

    def test_ohne_mitgliedschaft_403(self, org: Any, make_member: Any) -> None:
        fremd = make_member(OrganizationFactory(name="Fremd", slug="fremd"), RECHTE, email="fremd@example.org")
        antwort = _get(_token(fremd.user, catalog.WORK_LESEN), f"{org.slug}/aufgaben/")
        assert antwort.status_code == 403 and antwort.json()["detail"] == abfragen.KEIN_ZUGANG

    def test_unbekannte_organisation_404(self, mitglied: Any) -> None:
        assert _get(_token(mitglied.user, catalog.WORK_LESEN), "gibt-es-nicht/aufgaben/").status_code == 404

    def test_anwendung_einer_anderen_fraktion_403(self, org: Any, mitglied: Any) -> None:
        owner = bindings.compose(bindings.ORGANIZATION, str(OrganizationFactory(slug="andere").pk))
        antwort = _get(_token(mitglied.user, catalog.WORK_LESEN, owner=owner), f"{org.slug}/aufgaben/")
        assert antwort.status_code == 403 and antwort.json()["detail"] == abfragen.FREMDE_ORGANISATION

    def test_im_pruefprotokoll_je_token(self, org: Any, mitglied: Any) -> None:
        _get(_token(mitglied.user, catalog.WORK_LESEN), f"{org.slug}/aufgaben/")
        eintrag = OAuthTokenUse.objects.get()
        assert (eintrag.method, eintrag.path, eintrag.status) == (
            "GET",
            f"/api/mandari/v1/work/{org.slug}/aufgaben/",
            200,
        )
        assert eintrag.user_id == mitglied.user.pk


class TestAufgabe:
    """Eine Aufgabe im Einzelnen (#1927): Checkliste, Zuständige, Bezüge nur, wenn sichtbar."""

    def test_aufgabe_mit_checkliste_zustaendigen_und_bezuegen(self, org: Any, mitglied: Any, andere: Any) -> None:
        sitzung = FactionMeeting.objects.create(
            organization=org, title="Fraktionssitzung", start=timezone.now(), status="planned"
        )
        antrag = Motion.objects.create(organization=org, title="Radweg", author=mitglied, visibility="organization")
        aufgabe = Task.objects.create(
            organization=org,
            title="Antrag schreiben",
            description="Bis Freitag",
            created_by=mitglied,
            assigned_to=andere,
            related_motion=antrag,
            related_faction_meeting=sitzung,
        )
        aufgabe.weitere_zustaendige.add(mitglied)
        TaskChecklistItem.objects.create(task=aufgabe, title="Zahlen holen", position=2)
        TaskChecklistItem.objects.create(task=aufgabe, title="Entwurf", position=1, is_completed=True)

        antwort = _get(_token(mitglied.user, catalog.WORK_LESEN), f"{org.slug}/aufgaben/{aufgabe.pk}/")
        assert antwort.status_code == 200, antwort.content
        daten = antwort.json()
        assert daten["titel"] == "Antrag schreiben" and daten["beschreibung"] == "Bis Freitag" and daten["meine"]
        assert [(p["titel"], p["erledigt"]) for p in daten["checkliste"]] == [
            ("Entwurf", True),
            ("Zahlen holen", False),
        ]
        assert [z["mitgliedschaft"] for z in daten["zustaendige"]] == [str(andere.pk), str(mitglied.pk)]
        assert daten["antrag"] == str(antrag.pk) and daten["fraktionssitzung"] == str(sitzung.pk)
        assert daten["web"].endswith(f"/work/{org.slug}/tasks/")

    def test_bezug_ohne_recht_bleibt_leer(self, org: Any, make_member: Any) -> None:
        nur_aufgaben = make_member(org, ["tasks.view"], email="nur@example.org")
        sitzung = FactionMeeting.objects.create(organization=org, title="Sitzung", start=timezone.now())
        antrag = Motion.objects.create(organization=org, title="Radweg", author=nur_aufgaben, visibility="organization")
        aufgabe = Task.objects.create(
            organization=org,
            title="Für alle",
            created_by=nur_aufgaben,
            visibility="organization",
            related_motion=antrag,
            related_faction_meeting=sitzung,
        )
        daten = _get(_token(nur_aufgaben.user, catalog.WORK_LESEN), f"{org.slug}/aufgaben/{aufgabe.pk}/").json()
        assert daten["antrag"] is None and daten["fraktionssitzung"] is None

    def test_unsichtbare_und_nichtoeffentliche_aufgabe_404(self, org: Any, mitglied: Any, andere: Any) -> None:
        sitzung = FactionMeeting.objects.create(organization=org, title="Sitzung", start=timezone.now())
        noe = FactionAgendaItem.objects.create(meeting=sitzung, number="N1", title="Vergabe", visibility="internal")
        privat = Task.objects.create(organization=org, title="Privat von anderen", created_by=andere)
        aus_noe = Task.objects.create(
            organization=org,
            title="Aus dem NÖ-Teil",
            created_by=mitglied,
            related_faction_meeting=sitzung,
            related_faction_agenda_item=noe,
        )
        fremd = Task.objects.create(organization=OrganizationFactory(slug="fremd"), title="Fremd", created_by=None)
        token = _token(mitglied.user, catalog.WORK_LESEN)
        for aufgabe in (privat, aus_noe, fremd):
            antwort = _get(token, f"{org.slug}/aufgaben/{aufgabe.pk}/")
            assert antwort.status_code == 404 and aufgabe.title not in antwort.content.decode()


class TestMitglieder:
    def test_mitglieder_mit_rollen_ohne_gaeste(self, org: Any, make_member: Any) -> None:
        def person(email: str, vorname: str, nachname: str, rechte: tuple[str, ...] = ()) -> Any:
            mitgliedschaft = make_member(org, list(rechte), email=email)
            nutzer = mitgliedschaft.user
            nutzer.first_name, nutzer.last_name = vorname, nachname
            nutzer.save()  # Namen sind verschlüsselt, also über save()
            return mitgliedschaft

        ich = person("ich@example.org", "Ida", "Ich", ("members.view",))
        person("bert@example.org", "Bert", "Beispiel")
        gast = person("gast@example.org", "Gina", "Gast")
        gast.is_guest = True
        gast.save(update_fields=["is_guest"])
        ehemalig = person("alt@example.org", "Anton", "Alt")
        ehemalig.is_active = False
        ehemalig.save(update_fields=["is_active"])

        antwort = _get(_token(ich.user, catalog.WORK_LESEN), f"{org.slug}/mitglieder/")
        assert antwort.status_code == 200, antwort.content
        daten = antwort.json()
        assert [(m["name"], m["ich"]) for m in daten["data"]] == [("Bert Beispiel", False), ("Ida Ich", True)]
        assert daten["data"][1]["mitgliedschaft"] == str(ich.pk) and daten["data"][1]["rollen"]
        assert "example.org" not in antwort.content.decode()
        assert daten["meta"]["total"] == 2

    def test_ohne_recht_403(self, org: Any, mitglied: Any) -> None:
        antwort = _get(_token(mitglied.user, catalog.WORK_LESEN), f"{org.slug}/mitglieder/")
        assert antwort.status_code == 403 and antwort.json()["detail"] == abfragen.KEIN_RECHT


def _ris_top(public: bool) -> OParlAgendaItem:
    quelle, _ = OParlSource.objects.get_or_create(name="RIS", url="https://ris.example.org/system")
    body, _ = OParlBody.objects.get_or_create(
        external_id="https://ris.example.org/body", defaults={"source": quelle, "name": "Stadt"}
    )
    rat, _ = OParlMeeting.objects.get_or_create(
        external_id="https://ris.example.org/m/1", defaults={"body": body, "name": "Rat"}
    )
    nummer = OParlAgendaItem.objects.count() + 1
    return OParlAgendaItem.objects.create(
        external_id=f"https://ris.example.org/a/{nummer}", meeting=rat, number=str(nummer), name="TOP", public=public
    )


class TestAntraege:
    def test_sichtbare_dokumente_ohne_nichtoeffentliche_vorgaenge(self, org: Any, mitglied: Any, andere: Any) -> None:
        eigener = Motion.objects.create(organization=org, author=mitglied, title="Radweg", summary="Kurz")
        Motion.objects.create(
            organization=org, author=andere, title="Für alle", visibility="organization", status="submitted"
        )
        Motion.objects.create(organization=org, author=andere, title="Privat von anderen")
        Motion.objects.create(organization=org, author=mitglied, title="Im Papierkorb", status="deleted")
        Motion.objects.create(
            organization=org,
            author=mitglied,
            title="Vergabe Grundstück",
            visibility="organization",
            folder=DocumentFolder.non_public_folder(org),
        )
        token = _token(mitglied.user, catalog.WORK_LESEN)

        antwort = _get(token, f"{org.slug}/antraege/")
        assert antwort.status_code == 200, antwort.content
        daten = {eintrag["titel"]: eintrag for eintrag in antwort.json()["data"]}
        # Auch vereidigt nie „Nichtöffentliche Vorgänge“
        assert set(daten) == {"Radweg", "Für alle"}
        assert daten["Radweg"]["meine"] and not daten["Für alle"]["meine"]
        assert daten["Radweg"]["zusammenfassung"] == "Kurz"
        assert daten["Radweg"]["adresse"].endswith(f"/api/mandari/v1/work/{org.slug}/antraege/{eigener.pk}/")
        assert daten["Für alle"]["status"] == "submitted" and daten["Für alle"]["status_text"] == "Eingereicht"

        assert [e["titel"] for e in _get(token, f"{org.slug}/antraege/", meine="true").json()["data"]] == ["Radweg"]
        assert [e["titel"] for e in _get(token, f"{org.slug}/antraege/", status="submitted").json()["data"]] == [
            "Für alle"
        ]

    def test_einzelabruf_mit_entschluesseltem_inhalt(self, org: Any, mitglied: Any) -> None:
        motion = Motion.objects.create(organization=org, author=mitglied, title="Radweg")
        cast(Any, motion).set_content_encrypted("<p>Antragstext</p><script>alert(1)</script>")
        motion.save()
        token = _token(mitglied.user, catalog.WORK_LESEN)
        antwort = _get(token, f"{org.slug}/antraege/{motion.pk}/")
        assert antwort.status_code == 200, antwort.content
        assert antwort.json()["titel"] == "Radweg"
        assert "<p>Antragstext</p>" in antwort.json()["inhalt"] and "<script" not in antwort.json()["inhalt"]

    def test_unsichtbares_und_nichtoeffentliches_404(self, org: Any, mitglied: Any, andere: Any) -> None:
        privat = Motion.objects.create(organization=org, author=andere, title="Privat von anderen")
        noe = Motion.objects.create(
            organization=org, author=mitglied, title="Vergabe", folder=DocumentFolder.non_public_folder(org)
        )
        fremd = Motion.objects.create(
            organization=OrganizationFactory(name="Fremd", slug="fremd"), title="Fremd", visibility="organization"
        )
        token = _token(mitglied.user, catalog.WORK_LESEN)
        for dokument in (privat, noe, fremd):
            antwort = _get(token, f"{org.slug}/antraege/{dokument.pk}/")
            assert antwort.status_code == 404, dokument.title
            assert antwort.json()["detail"] == abfragen.NICHT_GEFUNDEN

    def test_bezug_eines_aenderungsantrags_nur_wenn_sichtbar(self, org: Any, mitglied: Any, andere: Any) -> None:
        # Entwürfe anderer sieht nur, wer „Entwürfe anzeigen“ hat (wie in der Oberfläche)
        sichtbar = Motion.objects.create(
            organization=org, author=andere, title="Haupt", visibility="organization", status="submitted"
        )
        Motion.objects.create(organization=org, author=andere, title="Entwurf", visibility="organization")
        privat = Motion.objects.create(organization=org, author=andere, title="Privat")
        Motion.objects.create(organization=org, author=mitglied, title="Änderung 1", parent_motion=sichtbar)
        Motion.objects.create(organization=org, author=mitglied, title="Änderung 2", parent_motion=privat)
        daten = _get(_token(mitglied.user, catalog.WORK_LESEN), f"{org.slug}/antraege/").json()["data"]
        bezuege = {eintrag["titel"]: eintrag["aenderungsantrag_zu"] for eintrag in daten}
        assert set(bezuege) == {"Haupt", "Änderung 1", "Änderung 2"}
        assert bezuege["Änderung 1"] == str(sichtbar.pk)
        assert bezuege["Änderung 2"] is None

    def test_ohne_recht_403(self, org: Any, make_member: Any) -> None:
        ohne = make_member(org, ["tasks.view"], email="ohne@example.org")
        antwort = _get(_token(ohne.user, catalog.WORK_LESEN), f"{org.slug}/antraege/")
        assert antwort.status_code == 403 and antwort.json()["detail"] == abfragen.KEIN_RECHT


class TestFraktionssitzungen:
    def test_liste_nach_zeitraum_und_sichtbarkeit_der_art(self, org: Any, mitglied: Any) -> None:
        jetzt = timezone.now()
        kommend = FactionMeeting.objects.create(
            organization=org, title="Kommende", start=jetzt + timedelta(days=3), status="planned", location="Rathaus"
        )
        FactionMeeting.objects.create(
            organization=org, title="Vergangene", start=jetzt - timedelta(days=10), status="completed"
        )
        nur_teilnehmende = FactionMeetingType.objects.create(
            organization=org, name="Arbeitskreis", visibility="participants", participants_mode="persons", position=1
        )
        FactionMeeting.objects.create(
            organization=org,
            title="Arbeitskreis",
            start=jetzt + timedelta(days=4),
            status="planned",
            meeting_type=nur_teilnehmende,
        )
        token = _token(mitglied.user, catalog.WORK_LESEN)

        kommende = _get(token, f"{org.slug}/fraktionssitzungen/").json()
        assert [eintrag["titel"] for eintrag in kommende["data"]] == ["Kommende"]
        assert kommende["data"][0]["ort"] == "Rathaus"
        assert kommende["data"][0]["adresse"].endswith(f"/fraktionssitzungen/{kommend.pk}/")
        vergangene = _get(token, f"{org.slug}/fraktionssitzungen/", zeitraum="vergangene").json()["data"]
        assert [eintrag["titel"] for eintrag in vergangene] == ["Vergangene"]
        alle = _get(token, f"{org.slug}/fraktionssitzungen/", zeitraum="alle").json()
        assert alle["meta"]["total"] == 2

    def test_tagesordnung_nur_oeffentlich(self, org: Any, mitglied: Any) -> None:
        sitzung = FactionMeeting.objects.create(
            organization=org,
            title="Fraktionssitzung",
            start=timezone.now(),
            status="planned",
            video_link="https://v.example.org/1",
        )
        cast(Any, sitzung).description = "Mit Gästen"
        sitzung.save()
        haushalt = FactionAgendaItem.objects.create(meeting=sitzung, number="1", title="Haushalt", order=1)
        cast(Any, haushalt).set_description_encrypted("Entwurf 2027")
        haushalt.save()
        FactionAgendaItem.objects.create(meeting=sitzung, parent=haushalt, number="1.1", title="Kita", order=1)
        FactionAgendaItem.objects.create(
            meeting=sitzung, parent=haushalt, number="1.2", title="Vorschlag", order=2, proposal_status="proposed"
        )
        FactionAgendaItem.objects.create(
            meeting=sitzung, parent=haushalt, number="1.3", title="Interner Unterpunkt", order=3, visibility="internal"
        )
        noe = FactionAgendaItem.objects.create(
            meeting=sitzung, number="N1", title="Vergabe", visibility="internal", order=2
        )
        FactionAgendaItem.objects.create(meeting=sitzung, parent=noe, number="N1.1", title="Angebot", order=1)
        FactionAgendaItem.objects.create(
            meeting=sitzung, number="2", title="Aus dem NÖ-Teil des Rates", order=3, related_agenda_item=_ris_top(False)
        )
        FactionAgendaItem.objects.create(
            meeting=sitzung, number="3", title="Radweg", order=4, related_agenda_item=_ris_top(True)
        )
        token = _token(mitglied.user, catalog.WORK_LESEN)

        antwort = _get(token, f"{org.slug}/fraktionssitzungen/{sitzung.pk}/")
        assert antwort.status_code == 200, antwort.content
        daten = antwort.json()
        assert daten["beschreibung"] == "Mit Gästen" and daten["videolink"] == "https://v.example.org/1"
        tagesordnung = daten["tagesordnung"]
        assert [(top["nummer"], top["titel"]) for top in tagesordnung] == [("1", "Haushalt"), ("3", "Radweg")]
        assert tagesordnung[0]["beschreibung"] == "Entwurf 2027"
        assert [kind["titel"] for kind in tagesordnung[0]["unterpunkte"]] == ["Kita"]
        inhalt = json.dumps(daten, ensure_ascii=False)
        for geheim in ("Vergabe", "Angebot", "Interner Unterpunkt", "Vorschlag", "Aus dem NÖ-Teil"):
            assert geheim not in inhalt

    def test_sitzung_einer_anderen_organisation_404(self, org: Any, mitglied: Any) -> None:
        fremd = FactionMeeting.objects.create(
            organization=OrganizationFactory(slug="fremd"), title="Fremd", start=timezone.now(), status="planned"
        )
        antwort = _get(_token(mitglied.user, catalog.WORK_LESEN), f"{org.slug}/fraktionssitzungen/{fremd.pk}/")
        assert antwort.status_code == 404 and "Fremd" not in antwort.content.decode()

    def test_unsichtbare_sitzung_404(self, org: Any, mitglied: Any) -> None:
        art = FactionMeetingType.objects.create(
            organization=org, name="Arbeitskreis", visibility="participants", participants_mode="persons", position=1
        )
        sitzung = FactionMeeting.objects.create(
            organization=org, title="Arbeitskreis", start=timezone.now(), status="planned", meeting_type=art
        )
        antwort = _get(_token(mitglied.user, catalog.WORK_LESEN), f"{org.slug}/fraktionssitzungen/{sitzung.pk}/")
        assert antwort.status_code == 404

    def test_ohne_recht_403(self, org: Any, make_member: Any) -> None:
        ohne = make_member(org, ["tasks.view"], email="ohne@example.org")
        antwort = _get(_token(ohne.user, catalog.WORK_LESEN), f"{org.slug}/fraktionssitzungen/")
        assert antwort.status_code == 403 and antwort.json()["detail"] == abfragen.KEIN_RECHT

    def test_eigene_antwort_auf_die_einladung(self, org: Any, mitglied: Any, andere: Any) -> None:
        jetzt = timezone.now()
        zugesagt = FactionMeeting.objects.create(
            organization=org, title="Zugesagt", start=jetzt + timedelta(days=1), status="invited"
        )
        ohne = FactionMeeting.objects.create(organization=org, title="Ohne", start=jetzt + timedelta(days=2))
        FactionAttendance.objects.create(meeting=zugesagt, membership=mitglied, status="confirmed")
        FactionAttendance.objects.create(meeting=ohne, membership=andere, status="declined")
        token = _token(mitglied.user, catalog.WORK_LESEN)

        liste = {e["titel"]: e["meine_antwort"] for e in _get(token, f"{org.slug}/fraktionssitzungen/").json()["data"]}
        assert liste == {"Zugesagt": "confirmed", "Ohne": None}
        assert _get(token, f"{org.slug}/fraktionssitzungen/{zugesagt.pk}/").json()["meine_antwort"] == "confirmed"


class TestTermine:
    @staticmethod
    def _termin(org: Any, wer: Any, titel: str, tage: int, **felder: Any) -> Termin:
        start = timezone.now().replace(microsecond=0) + timedelta(days=tage)
        termin = Termin.objects.create(
            organization=org, title=titel, start=start, end=start + timedelta(hours=1), created_by=wer, **felder
        )
        cast(Any, termin).set_description_encrypted(f"Beschreibung {titel}")
        termin.save()
        return termin

    def test_sichtbare_termine_mit_antwort(self, org: Any, mitglied: Any, andere: Any) -> None:
        sitzung = FactionMeeting.objects.create(
            organization=org, title="Fraktionssitzung", start=timezone.now() + timedelta(days=2), status="planned"
        )
        vorgespraech = self._termin(org, andere, "Vorgespräch", 2, faction_meeting=sitzung, location="Büro")
        self._termin(org, andere, "Privat von anderen", 3, visibility=Termin.PRIVAT)
        eingeladen = self._termin(org, andere, "Mit Einladung", 4, visibility=Termin.PRIVAT)
        TerminTeilnahme.objects.create(termin=eingeladen, membership=mitglied, status=TerminTeilnahme.ZUGESAGT)
        self._termin(org, andere, "Vorbei", -5)
        token = _token(mitglied.user, catalog.WORK_LESEN)

        antwort = _get(token, f"{org.slug}/termine/")
        assert antwort.status_code == 200, antwort.content
        daten = {eintrag["titel"]: eintrag for eintrag in antwort.json()["data"]}
        assert list(daten) == ["Vorgespräch", "Mit Einladung"]
        assert daten["Vorgespräch"]["fraktionssitzung"] == str(sitzung.pk)
        assert daten["Vorgespräch"]["beschreibung"] == "Beschreibung Vorgespräch"
        assert daten["Vorgespräch"]["ort"] == "Büro" and daten["Vorgespräch"]["meine_antwort"] is None
        assert daten["Mit Einladung"]["meine_antwort"] == "zugesagt"

        von = (timezone.localdate() - timedelta(days=6)).isoformat()
        bis = (timezone.localdate() + timedelta(days=2)).isoformat()
        titel = [eintrag["titel"] for eintrag in _get(token, f"{org.slug}/termine/", von=von, bis=bis).json()["data"]]
        assert titel == ["Vorbei", "Vorgespräch"]

        einzeln = _get(token, f"{org.slug}/termine/{vorgespraech.pk}/")
        assert einzeln.status_code == 200 and einzeln.json()["titel"] == "Vorgespräch"

    def test_sitzung_ohne_sicht_bleibt_leer(self, org: Any, mitglied: Any, andere: Any) -> None:
        art = FactionMeetingType.objects.create(
            organization=org, name="Arbeitskreis", visibility="participants", participants_mode="persons", position=1
        )
        sitzung = FactionMeeting.objects.create(
            organization=org, title="Arbeitskreis", start=timezone.now(), status="planned", meeting_type=art
        )
        termin = self._termin(org, andere, "Vorgespräch", 1, faction_meeting=sitzung)
        token = _token(mitglied.user, catalog.WORK_LESEN)
        daten = _get(token, f"{org.slug}/termine/{termin.pk}/").json()
        assert daten["fraktionssitzung"] is None
        liste = _get(token, f"{org.slug}/termine/").json()["data"]
        assert [(eintrag["titel"], eintrag["fraktionssitzung"]) for eintrag in liste] == [("Vorgespräch", None)]

    def test_privater_termin_anderer_404(self, org: Any, mitglied: Any, andere: Any) -> None:
        termin = self._termin(org, andere, "Privat", 1, visibility=Termin.PRIVAT)
        assert _get(_token(mitglied.user, catalog.WORK_LESEN), f"{org.slug}/termine/{termin.pk}/").status_code == 404

    def test_gast_403(self, org: Any, mitglied: Any) -> None:
        type(mitglied).objects.filter(pk=mitglied.pk).update(is_guest=True)
        assert _get(_token(mitglied.user, catalog.WORK_LESEN), f"{org.slug}/termine/").status_code == 403

    def test_liste_ohne_abfrage_je_termin(self, org: Any, mitglied: Any, andere: Any) -> None:
        token = _token(mitglied.user, catalog.WORK_LESEN)
        # Abwechselnd offene Sitzungen und solche „nur für Teilnehmende“, an denen die Person nicht teilnimmt
        arbeitskreis = FactionMeetingType.objects.create(
            organization=org, name="Arbeitskreis", visibility="participants", participants_mode="persons", position=1
        )

        def termin_mit_sitzung(nummer: int) -> None:
            start = timezone.now() + timedelta(days=nummer + 1)
            art = {"meeting_type": arbeitskreis} if nummer % 2 else {}
            sitzung = FactionMeeting.objects.create(
                organization=org, title=f"Sitzung {nummer}", start=start, status="planned", **art
            )
            self._termin(org, andere, f"Termin {nummer}", nummer + 1, faction_meeting=sitzung)

        def abfragen_der_liste() -> int:
            with CaptureQueriesContext(connection) as erfasst:
                antwort = _get(token, f"{org.slug}/termine/")
            assert antwort.status_code == 200, antwort.content
            return len(erfasst)

        termin_mit_sitzung(0)
        abfragen_der_liste()  # der erste Aufruf eines Tokens legt mehr an
        einer = abfragen_der_liste()
        for nummer in range(1, 4):
            termin_mit_sitzung(nummer)
        assert abfragen_der_liste() == einer
        sitzungen = [eintrag["fraktionssitzung"] for eintrag in _get(token, f"{org.slug}/termine/").json()["data"]]
        assert [sitzung is not None for sitzung in sitzungen] == [True, False, True, False]

    @pytest.mark.parametrize(
        ("parameter", "wert", "status"),
        [
            ("von", abfragen.FRUEHESTENS, 200),
            ("bis", abfragen.SPAETESTENS, 200),
            ("von", date.min, 422),
            ("bis", date.max, 422),
        ],
    )
    def test_datumsgrenzen_ohne_serverfehler(
        self, org: Any, mitglied: Any, parameter: str, wert: date, status: int
    ) -> None:
        # Am Rand des darstellbaren Bereichs ließe sich die Ortszeit nicht in UTC umrechnen: 422 statt 500
        token = _token(mitglied.user, catalog.WORK_LESEN)
        antwort = _get(token, f"{org.slug}/termine/", **{parameter: wert.isoformat()})
        assert antwort.status_code == status, antwort.content


class TestOrtszeit:
    def test_zeitpunkte_in_der_zeitzone_der_installation(self, org: Any, mitglied: Any, andere: Any) -> None:
        # 17:00 UTC ist im Dezember 18:00 in Berlin; die Schnittstelle liefert es so, wie die Oberfläche es zeigt
        beginn = datetime(2026, 12, 14, 17, 0, tzinfo=UTC)
        sitzung = FactionMeeting.objects.create(organization=org, title="Dezember", start=beginn, status="planned")
        Termin.objects.create(organization=org, title="Vorgespräch", start=beginn, created_by=andere)
        token = _token(mitglied.user, catalog.WORK_LESEN)

        daten = _get(token, f"{org.slug}/fraktionssitzungen/{sitzung.pk}/").json()
        assert daten["beginn"] == "2026-12-14T18:00:00+01:00"
        termine = _get(token, f"{org.slug}/termine/", von="2026-12-14", bis="2026-12-14").json()["data"]
        assert [termin["beginn"] for termin in termine] == ["2026-12-14T18:00:00+01:00"]


class TestGemeinsam:
    @pytest.mark.parametrize("liste", ["antraege", "fraktionssitzungen", "termine"])
    def test_ohne_work_lesen_403(self, org: Any, mitglied: Any, liste: str) -> None:
        antwort = _get(_token(mitglied.user, catalog.SESSION_LESEN), f"{org.slug}/{liste}/")
        assert antwort.status_code == 403
        assert 'error="insufficient_scope"' in antwort["WWW-Authenticate"]

    @pytest.mark.parametrize("liste", ["antraege", "fraktionssitzungen", "termine"])
    def test_anwendung_einer_anderen_fraktion_403(self, org: Any, mitglied: Any, liste: str) -> None:
        owner = bindings.compose(bindings.ORGANIZATION, str(OrganizationFactory(slug="andere").pk))
        antwort = _get(_token(mitglied.user, catalog.WORK_LESEN, owner=owner), f"{org.slug}/{liste}/")
        assert antwort.status_code == 403 and antwort.json()["detail"] == abfragen.FREMDE_ORGANISATION

    @pytest.mark.parametrize("liste", ["antraege", "fraktionssitzungen", "termine"])
    def test_seiten_nach_grenze_der_anwendung(self, org: Any, mitglied: Any, liste: str) -> None:
        for nummer in range(3):
            start = timezone.now() + timedelta(days=nummer + 1)
            Motion.objects.create(organization=org, author=mitglied, title=f"Antrag {nummer}")
            FactionMeeting.objects.create(organization=org, title=f"Sitzung {nummer}", start=start, status="planned")
            Termin.objects.create(organization=org, title=f"Termin {nummer}", start=start, created_by=mitglied)
        app = h.anwendung(name="Fraktions-App", scopes=["openid", catalog.WORK_LESEN])[0]
        OAuthApplication.objects.filter(pk=app.pk).update(max_page_size=2)
        token = h.access_token(app, mitglied.user, scope=f"openid {catalog.WORK_LESEN}")
        erste = _get(token, f"{org.slug}/{liste}/", limit=50).json()
        assert len(erste["data"]) == 2 and erste["meta"] == {"total": 3, "limit": 2, "offset": 0}
        zweite = _get(token, f"{org.slug}/{liste}/", limit=2, offset=2).json()
        assert len(zweite["data"]) == 1
        assert not {e["id"] for e in erste["data"]} & {e["id"] for e in zweite["data"]}

    @pytest.mark.parametrize("liste", ["aufgaben", "antraege", "fraktionssitzungen", "termine"])
    def test_offset_ohne_serverfehler(self, org: Any, mitglied: Any, liste: str) -> None:
        # PostgreSQL nimmt OFFSET als bigint: Weiter hinten gibt es keine Einträge, also eine leere Seite statt 500
        token = _token(mitglied.user, catalog.WORK_LESEN)
        for offset in (abfragen.MAX_OFFSET, 2**63, 10**30):
            antwort = _get(token, f"{org.slug}/{liste}/", offset=offset)
            assert antwort.status_code == 200, antwort.content
            assert antwort.json()["data"] == [] and antwort.json()["meta"]["offset"] == offset

    @pytest.mark.parametrize("art", ["antraege", "fraktionssitzungen", "termine"])
    def test_im_pruefprotokoll_je_token(self, org: Any, mitglied: Any, art: str) -> None:
        eintraege = {
            "antraege": Motion.objects.create(organization=org, author=mitglied, title="Radweg"),
            "fraktionssitzungen": FactionMeeting.objects.create(
                organization=org, title="Sitzung", start=timezone.now(), status="planned"
            ),
            "termine": Termin.objects.create(
                organization=org, title="Termin", start=timezone.now() + timedelta(hours=1), created_by=mitglied
            ),
        }
        token = _token(mitglied.user, catalog.WORK_LESEN)
        einzeln = f"{org.slug}/{art}/{eintraege[art].pk}/"
        assert _get(token, f"{org.slug}/{art}/").status_code == 200
        assert _get(token, einzeln).status_code == 200
        unbekannt = f"{org.slug}/{art}/8d0f5a2e-1c3b-4e7a-9f60-2b1d0c4e8a77/"
        assert _get(token, unbekannt).status_code == 404
        protokoll = list(
            OAuthTokenUse.objects.order_by("created", "pk").values_list("method", "path", "status", "user_id")
        )
        basis = "/api/mandari/v1/work/"
        assert protokoll == [
            ("GET", f"{basis}{org.slug}/{art}/", 200, mitglied.user.pk),
            ("GET", f"{basis}{einzeln}", 200, mitglied.user.pk),
            ("GET", f"{basis}{unbekannt}", 404, mitglied.user.pk),
        ]

    def test_organisationen_nennen_die_adressen(self, org: Any, mitglied: Any) -> None:
        eintrag = _get(_token(mitglied.user, catalog.WORK_LESEN), "").json()["data"][0]
        for liste in ("antraege", "fraktionssitzungen", "termine"):
            assert eintrag[liste].endswith(f"/api/mandari/v1/work/{org.slug}/{liste}/")


def test_beschreibung_der_abfragen() -> None:
    pfade = build_description()["paths"]
    for pfad in (
        "/api/mandari/v1/work/",
        "/api/mandari/v1/work/{organisation}/aufgaben/",
        "/api/mandari/v1/work/{organisation}/antraege/",
        "/api/mandari/v1/work/{organisation}/antraege/{antrag}/",
        "/api/mandari/v1/work/{organisation}/fraktionssitzungen/",
        "/api/mandari/v1/work/{organisation}/fraktionssitzungen/{sitzung}/",
        "/api/mandari/v1/work/{organisation}/termine/",
        "/api/mandari/v1/work/{organisation}/termine/{termin}/",
    ):
        assert pfade[pfad]["get"]["security"] == [{"mandariOidc": [catalog.WORK_LESEN]}], pfad


# ---------------------------------------------------------------------------
# Beratungsverlauf einer Vorlage (#1855)
# ---------------------------------------------------------------------------


class TestBeratungsverlauf:
    def _vorlage(self, org: Any) -> tuple[OParlPaper, list[OParlAgendaItem]]:
        """Vorlage: öffentlich im Ausschuss, dann nichtöffentlich, beide mit Ergebnis und Position der Organisation."""
        from apps.work.meetings.models import AgendaItemPosition
        from apps.work.meetings.serializers import set_encrypted

        ris = "https://ris.example.org/verlauf"
        quelle = OParlSource.objects.create(name="RIS", url=f"{ris}/system")
        body = OParlBody.objects.create(external_id=f"{ris}/body", source=quelle, name="Musterstadt")
        org.body = body
        org.save(update_fields=["body"])
        vorlage = OParlPaper.objects.create(
            external_id=f"{ris}/paper/1",
            body=body,
            name="Radweg",
            reference="V/1",
            paper_type="Vorlage",
            date=date(2026, 1, 5),
        )
        punkte = []
        for nr, (gremium, oeffentlich) in enumerate((("Verkehrsausschuss", True), ("Vergabeausschuss", False)), 1):
            sitzung = OParlMeeting.objects.create(
                external_id=f"{ris}/meeting/{nr}",
                body=body,
                name=gremium,
                start=timezone.now() - timedelta(days=20 - nr),
            )
            punkt = OParlAgendaItem.objects.create(
                external_id=f"{ris}/agenda/{nr}",
                meeting=sitzung,
                number=str(nr),
                order=nr,
                public=oeffentlich,
                result=f"empfohlen durch {gremium}",
            )
            OParlConsultation.objects.create(
                external_id=f"{ris}/consultation/{nr}",
                body=body,
                paper=vorlage,
                meeting_external_id=sitzung.external_id,
                agenda_item_external_id=punkt.external_id,
            )
            position = AgendaItemPosition(organization=org, agenda_item=punkt, position="for")
            set_encrypted(position, "reasoning", f"Grund {nr}")
            position.save()
            punkte.append(punkt)
        return vorlage, punkte

    def test_weg_ohne_nichtoeffentliches(self, org: Any, make_member: Any) -> None:
        ich = make_member(org, [*RECHTE, "meetings.prepare"], email="vorbereitung@example.org")
        vorlage, punkte = self._vorlage(org)
        sitzung = FactionMeeting.objects.create(
            organization=org, title="Fraktionssitzung", start=timezone.now() - timedelta(days=10), status="completed"
        )
        for titel, sichtbarkeit in (("Radweg offen", "public"), ("Radweg intern", "internal")):
            top = FactionAgendaItem.objects.create(meeting=sitzung, title=titel, visibility=sichtbarkeit)
            top.related_papers.add(vorlage)

        antwort = _get(_token(ich.user, catalog.WORK_LESEN), f"{org.slug}/vorlagen/{vorlage.pk}/beratungsverlauf/")

        assert antwort.status_code == 200, antwort.content
        daten = antwort.json()
        assert (daten["titel"], daten["nummer"], daten["eingebracht_am"]) == ("Radweg", "V/1", "2026-01-05")
        oeffentlich, nichtoeffentlich, fraktion = daten["stationen"]
        assert oeffentlich["titel"] == "Verkehrsausschuss" and oeffentlich["position"]["begruendung"] == "Grund 1"
        assert oeffentlich["tagesordnungspunkt"] == str(punkte[0].pk)
        assert nichtoeffentlich["oeffentlich"] is False
        assert (nichtoeffentlich["ergebnis"], nichtoeffentlich["position"]) == ("", None)
        assert "empfohlen durch Vergabeausschuss" not in antwort.content.decode()
        assert "Grund 2" not in antwort.content.decode()
        # Nur der öffentliche TOP der Fraktionssitzung, auch für Berechtigte
        assert fraktion["art"] == "fraktion" and fraktion["oeffentlich"] is True

    def test_ohne_recht_403_und_fremde_vorlage_404(self, org: Any, mitglied: Any, make_member: Any) -> None:
        vorlage, _ = self._vorlage(org)
        pfad = f"vorlagen/{vorlage.pk}/beratungsverlauf/"
        assert _get(_token(mitglied.user, catalog.WORK_LESEN), f"{org.slug}/{pfad}").status_code == 403

        fremde = OrganizationFactory(name="Andere", slug="andere-kommune")
        person = make_member(fremde, [*RECHTE, "meetings.prepare"], email="fremd@example.org")
        assert _get(_token(person.user, catalog.WORK_LESEN), f"{fremde.slug}/{pfad}").status_code == 404
