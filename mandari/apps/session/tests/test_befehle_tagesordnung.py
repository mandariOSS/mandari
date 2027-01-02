# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Tagesordnung und Schnellerfassung der Anwesenheit als Befehle (Issue #1589, ``apps/session/befehle/tagesordnung.py``).

Je Befehl beide Wege: die Seite der Sitzung (Formulare, Schaltflächen, Ziehen und Ablegen, HTMX-Zeile der
Anwesenheitsliste) und die gemeinsame Schnittstelle. Dazu Ablehnungen: fehlendes Recht (403), Sitzung oder Punkt
eines anderen Mandanten oder ohne NÖ-Recht (404), ungültiger Inhalt (422), Regelverstöße (422 ``unzulaessig`` am Feld)
und die Sperre nach genehmigter Niederschrift (409). Die Regeln im Einzelnen prüfen ``test_formular_pruefungen.py``,
``test_tagesordnung_sichtbarkeit.py``, ``test_sitzungen_korrekturen.py``, ``test_ende_tops.py`` und
``test_ladung_rueckmeldung.py``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, time
from typing import Any, cast

import pytest
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.db.models import QuerySet
from django.test import Client
from django.utils import timezone

from apps.accounts.models import User
from apps.common.feldverschluesselung import filtern, pks_wo
from apps.common.tests.factories import UserFactory
from apps.session import befehle
from apps.session.befehle import tagesordnung as t
from apps.session.models import (
    SessionAgendaItem,
    SessionAttendance,
    SessionAuditLog,
    SessionMeeting,
    SessionOrganization,
    SessionPaper,
    SessionPerson,
    SessionProtocol,
    SessionRole,
    SessionTenant,
    SessionUser,
)
from apps.session.services import invitation_response_service, meeting_format_service, protocol_lock
from hub.commands import get_dispatcher

pytestmark = pytest.mark.django_db

ALLE = [
    (t.VORLAGE_UEBERNEHMEN, t.vorlage_uebernehmen),
    (t.ANLEGEN, t.anlegen),
    (t.AENDERN, t.aendern),
    (t.ABSETZEN, t.absetzen),
    (t.WIEDER_AUFNEHMEN, t.wieder_aufnehmen),
    (t.LOESCHEN, t.loeschen),
    (t.VERSCHIEBEN, t.verschieben),
    (t.ORDNEN, t.ordnen),
    (t.ANWESENHEIT, t.anwesenheit_erfassen),
]


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def konto(tenant: SessionTenant, **rechte: bool) -> User:
    user = cast(User, UserFactory())  # type: ignore[no-untyped-call]
    session_user = SessionUser.objects.create(user=user, tenant=tenant, is_active=True)
    rolle = SessionRole.objects.create(tenant=tenant, name=f"Rolle {uuid.uuid4().hex[:8]}", **rechte)
    session_user.roles.add(rolle)
    return user


@dataclass
class Welt:
    tenant: SessionTenant
    sitzung: SessionMeeting
    eins: SessionAgendaItem
    zwei: SessionAgendaItem
    verwaltung: User

    @property
    def basis(self) -> str:
        return f"/session/{self.tenant.slug}"

    def top(self, punkt: SessionAgendaItem) -> SessionAgendaItem:
        punkt.refresh_from_db()
        return punkt


@pytest.fixture
def welt() -> Welt:
    tenant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")
    rat = SessionOrganization.objects.create(tenant=tenant, name="Rat", organization_type="council")
    sitzung = SessionMeeting.objects.create(
        tenant=tenant, organization=rat, name="Ratssitzung", start=timezone.make_aware(datetime(2031, 3, 1, 18, 0))
    )
    eins = SessionAgendaItem.objects.create(meeting=sitzung, name="Eröffnung", number="1", order=1)
    zwei = SessionAgendaItem.objects.create(meeting=sitzung, name="Haushalt", number="2", order=2)
    verwaltung = konto(tenant, can_edit_meetings=True, can_view_non_public_meetings=True, can_manage_attendance=True)
    return Welt(tenant=tenant, sitzung=sitzung, eins=eins, zwei=zwei, verwaltung=verwaltung)


def oberflaeche(user: User) -> Client:
    client = Client()
    client.force_login(user)
    return client


def formular(user: User, adresse: str, daten: dict[str, Any], **kopf: str) -> tuple[Any, list[str]]:
    antwort = oberflaeche(user).post(adresse, daten, headers=kopf)
    return antwort, [str(meldung) for meldung in get_messages(antwort.wsgi_request)]


def api(user: User, tenant: SessionTenant, befehl: str, inhalt: dict[str, Any]) -> Any:
    return oberflaeche(user).post(
        f"/api/mandari/v1/session/{tenant.slug}/befehle/{befehl}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )


def genehmigt(sitzung: SessionMeeting) -> None:
    SessionProtocol.objects.create(meeting=sitzung, status="approved")


@pytest.mark.parametrize(("name", "fachfunktion"), ALLE)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: Any) -> None:
    assert get_dispatcher().handlers[(name, 1)].__wrapped__ is fachfunktion  # type: ignore[attr-defined]
    assert get_dispatcher().exposure(name, 1) == befehle.FREIGABE


# =============================================================================
# Tagesordnungsvorlage
# =============================================================================


class TestVorlage:
    @pytest.fixture(autouse=True)
    def _niedersachsen(self, welt: Welt) -> None:
        meeting_format_service.sync_profiles()
        welt.tenant.state_profile_id = "NI"
        welt.tenant.save()

    def test_oberflaeche(self, welt: Welt) -> None:
        antwort, meldungen = formular(
            welt.verwaltung,
            f"{welt.basis}/meetings/{welt.sitzung.pk}/agenda/vorlage/",
            {"vorlage": "konstituierend_ni"},
        )

        assert antwort.status_code == 302
        anzahl = SessionAgendaItem.objects.filter(meeting=welt.sitzung).count() - 2
        assert anzahl > 0 and meldungen[0].startswith(f"{anzahl} Tagesordnungspunkte aus „")
        eintrag = SessionAuditLog.objects.get(
            pk__in=pks_wo(
                SessionAuditLog.objects.filter(object_id=welt.sitzung.pk),
                "changes",
                lambda w: isinstance(w, dict) and ("tagesordnungsvorlage") in w,
            )
        )
        assert eintrag.changes["tops"] == anzahl and eintrag.changes["weg"] == "oberflaeche"

    def test_schnittstelle_unbekannte_vorlage_und_sperre(self, welt: Welt) -> None:
        sitzung = str(welt.sitzung.pk)
        unbekannt = api(
            welt.verwaltung, welt.tenant, t.VORLAGE_UEBERNEHMEN, {"meeting": sitzung, "template": "gibt_es"}
        )
        assert unbekannt.status_code == 422 and unbekannt.json()["detail"] == t.VORLAGE_WAEHLEN

        ok = api(
            welt.verwaltung, welt.tenant, t.VORLAGE_UEBERNEHMEN, {"meeting": sitzung, "template": "konstituierend_ni"}
        )
        assert ok.status_code == 201, ok.content
        assert ok.json()["data"]["angelegt"] == SessionAgendaItem.objects.filter(meeting=welt.sitzung).count() - 2

        genehmigt(welt.sitzung)
        gesperrt = api(
            welt.verwaltung, welt.tenant, t.VORLAGE_UEBERNEHMEN, {"meeting": sitzung, "template": "konstituierend_ni"}
        )
        assert gesperrt.status_code == 409 and gesperrt.json()["detail"] == protocol_lock.MESSAGE_AGENDA


# =============================================================================
# Tagesordnungspunkte
# =============================================================================


class TestAnlegen:
    def test_oberflaeche_htmx(self, welt: Welt) -> None:
        antwort, _ = formular(
            welt.verwaltung,
            f"{welt.basis}/meetings/{welt.sitzung.pk}/agenda/add/",
            {"name": "Verschiedenes", "is_public": "on"},
            **{"HX-Request": "true"},
        )

        assert antwort.status_code == 204 and antwort["HX-Refresh"] == "true"
        neu = filtern(SessionAgendaItem.objects, meeting=welt.sitzung, name="Verschiedenes").get()
        assert neu.number == "3"

    def test_schnittstelle_mit_nachtrag(self, welt: Welt) -> None:
        SessionMeeting.objects.filter(pk=welt.sitzung.pk).update(invitation_sent_at=timezone.now())
        antwort = api(welt.verwaltung, welt.tenant, t.ANLEGEN, {"meeting": str(welt.sitzung.pk), "name": "Dringlich"})

        assert antwort.status_code == 201, antwort.content
        neu = SessionAgendaItem.objects.get(pk=antwort.json()["reference"])
        assert (neu.number, neu.is_supplementary, antwort.json()["data"]) == ("3", True, {"nummer": "3"})

    def test_regeln_am_feld(self, welt: Welt) -> None:
        noe_vorlage = SessionPaper.objects.create(
            tenant=welt.tenant, name="Kaufpreis", is_public=False, status="approved"
        )
        sitzung = str(welt.sitzung.pk)
        geheim = api(
            welt.verwaltung,
            welt.tenant,
            t.ANLEGEN,
            {"meeting": sitzung, "name": "Grundstück", "is_public": True, "requires_secrecy": True},
        )
        assert geheim.status_code == 422 and geheim.json()["errors"][0]["pointer"] == "/is_public"
        vorlage = api(
            welt.verwaltung,
            welt.tenant,
            t.ANLEGEN,
            {"meeting": sitzung, "name": "Kauf", "is_public": True, "paper": str(noe_vorlage.pk)},
        )
        assert vorlage.status_code == 422 and vorlage.json()["errors"][0]["pointer"] == "/paper"
        leer = api(welt.verwaltung, welt.tenant, t.ANLEGEN, {"meeting": sitzung, "name": "   "})
        assert leer.status_code == 422
        assert SessionAgendaItem.objects.filter(meeting=welt.sitzung).count() == 2

    def test_ohne_recht_fremd_und_gesperrt(self, welt: Welt) -> None:
        inhalt = {"meeting": str(welt.sitzung.pk), "name": "Neu"}
        ohne = api(konto(welt.tenant, can_manage_attendance=True), welt.tenant, t.ANLEGEN, inhalt)
        assert ohne.status_code == 403
        fremd = SessionTenant.objects.create(name="Fremdstadt", slug="fremdstadt")
        anderswo = api(konto(fremd, can_edit_meetings=True), fremd, t.ANLEGEN, inhalt)
        assert anderswo.status_code == 404 and anderswo.json()["detail"] == t.SITZUNG_UNBEKANNT
        genehmigt(welt.sitzung)
        gesperrt = api(welt.verwaltung, welt.tenant, t.ANLEGEN, inhalt)
        assert gesperrt.status_code == 409
        antwort, meldungen = formular(
            welt.verwaltung, f"{welt.basis}/meetings/{welt.sitzung.pk}/agenda/add/", {"name": "Neu", "is_public": "on"}
        )
        assert antwort.status_code == 302 and meldungen == [protocol_lock.MESSAGE_AGENDA]
        assert not filtern(SessionAgendaItem.objects, name="Neu").exists()


class TestAendern:
    def test_oberflaeche(self, welt: Welt) -> None:
        antwort, meldungen = formular(
            welt.verwaltung, f"{welt.basis}/agenda/{welt.zwei.pk}/edit/", {"name": "Haushalt 2032", "is_public": "on"}
        )
        assert antwort.status_code == 302 and meldungen == ["TOP „Haushalt 2032“ wurde aktualisiert."]
        assert welt.top(welt.zwei).name == "Haushalt 2032"

    def test_schnittstelle_nur_genannte_felder_und_noe_wechsel(self, welt: Welt) -> None:
        antwort = api(welt.verwaltung, welt.tenant, t.AENDERN, {"agendaitem": str(welt.eins.pk), "is_public": False})
        assert antwort.status_code == 201, antwort.content
        eins = welt.top(welt.eins)
        assert (eins.name, eins.is_public, eins.number) == ("Eröffnung", False, "N1")
        assert antwort.json()["data"] == {"geaendert": ["is_public"]}

    def test_nach_genehmigung_nur_ruecknahme(self, welt: Welt) -> None:
        genehmigt(welt.sitzung)
        umbenannt = api(welt.verwaltung, welt.tenant, t.AENDERN, {"agendaitem": str(welt.zwei.pk), "name": "Neu"})
        assert umbenannt.status_code == 409 and umbenannt.json()["detail"] == protocol_lock.MESSAGE_RETRACT_ONLY
        zurueck = api(welt.verwaltung, welt.tenant, t.AENDERN, {"agendaitem": str(welt.zwei.pk), "is_public": False})
        assert zurueck.status_code == 201, zurueck.content
        zwei = welt.top(welt.zwei)
        assert (zwei.name, zwei.is_public, zwei.number) == ("Haushalt", False, "2")

    def test_noe_punkt_ohne_noe_recht_404(self, welt: Welt) -> None:
        SessionAgendaItem.objects.filter(pk=welt.zwei.pk).update(is_public=False)
        ohne_noe = konto(welt.tenant, can_edit_meetings=True)
        antwort = api(ohne_noe, welt.tenant, t.AENDERN, {"agendaitem": str(welt.zwei.pk), "name": "Gelesen"})
        assert antwort.status_code == 404 and antwort.json()["detail"] == t.TOP_UNBEKANNT


class TestAbsetzenUndLoeschen:
    def test_oberflaeche(self, welt: Welt) -> None:
        adresse = f"{welt.basis}/agenda/{welt.zwei.pk}/withdraw/"
        _, abgesetzt = formular(welt.verwaltung, adresse, {"reason": " Beratungsbedarf "})
        assert abgesetzt == ["TOP 2 „Haushalt“ wurde abgesetzt."]
        zwei = welt.top(welt.zwei)
        assert (zwei.is_withdrawn, zwei.withdrawn_reason) == (True, "Beratungsbedarf")
        _, aufgehoben = formular(welt.verwaltung, adresse, {"restore": "1"})
        assert aufgehoben == ["Absetzung von TOP 2 wurde aufgehoben."]
        assert not welt.top(welt.zwei).is_withdrawn

        _, geloescht = formular(welt.verwaltung, f"{welt.basis}/agenda/{welt.eins.pk}/delete/", {})
        assert geloescht == ["TOP 1 „Eröffnung“ wurde gelöscht."]
        assert welt.top(welt.zwei).number == "1"

    def test_schnittstelle(self, welt: Welt) -> None:
        kennung = {"agendaitem": str(welt.zwei.pk)}
        assert api(welt.verwaltung, welt.tenant, t.ABSETZEN, {**kennung, "reason": "vertagt"}).status_code == 201
        assert welt.top(welt.zwei).withdrawn_reason == "vertagt"
        assert api(welt.verwaltung, welt.tenant, t.WIEDER_AUFNEHMEN, kennung).status_code == 201
        assert welt.top(welt.zwei).withdrawn_reason == ""
        assert api(welt.verwaltung, welt.tenant, t.LOESCHEN, kennung).status_code == 201
        assert not SessionAgendaItem.objects.filter(pk=welt.zwei.pk).exists()

    def test_gesperrt_409(self, welt: Welt) -> None:
        genehmigt(welt.sitzung)
        kennung = {"agendaitem": str(welt.zwei.pk)}
        loeschen = api(welt.verwaltung, welt.tenant, t.LOESCHEN, kennung)
        assert loeschen.status_code == 409 and loeschen.json()["detail"] == protocol_lock.MESSAGE_DELETE_ITEM
        absetzen = api(welt.verwaltung, welt.tenant, t.ABSETZEN, kennung)
        assert absetzen.status_code == 409
        antwort, meldungen = formular(welt.verwaltung, f"{welt.basis}/agenda/{welt.zwei.pk}/withdraw/", {})
        assert antwort.status_code == 302 and meldungen == [protocol_lock.MESSAGE_AGENDA]
        assert not welt.top(welt.zwei).is_withdrawn


class TestReihenfolge:
    def test_oberflaeche(self, welt: Welt) -> None:
        formular(welt.verwaltung, f"{welt.basis}/agenda/{welt.zwei.pk}/move/", {"direction": "up"})
        assert (welt.top(welt.zwei).number, welt.top(welt.eins).number) == ("1", "2")
        _, unsinn = formular(welt.verwaltung, f"{welt.basis}/agenda/{welt.zwei.pk}/move/", {"direction": "quer"})
        assert unsinn == ["Ungültige Richtung."]

        antwort, _ = formular(
            welt.verwaltung,
            f"{welt.basis}/meetings/{welt.sitzung.pk}/agenda/reorder/",
            {"order": f"{welt.eins.pk},kein-top,{welt.zwei.pk}"},
            **{"X-Requested-With": "XMLHttpRequest"},
        )
        assert antwort.json() == {"ok": True}
        assert (welt.top(welt.eins).number, welt.top(welt.zwei).number) == ("1", "2")

    def test_schnittstelle(self, welt: Welt) -> None:
        verschoben = api(
            welt.verwaltung, welt.tenant, t.VERSCHIEBEN, {"agendaitem": str(welt.eins.pk), "direction": "down"}
        )
        assert verschoben.status_code == 201 and verschoben.json()["data"] == {"verschoben": True}
        am_rand = api(
            welt.verwaltung, welt.tenant, t.VERSCHIEBEN, {"agendaitem": str(welt.eins.pk), "direction": "down"}
        )
        assert am_rand.json()["data"] == {"verschoben": False}

        geordnet = api(
            welt.verwaltung,
            welt.tenant,
            t.ORDNEN,
            {"meeting": str(welt.sitzung.pk), "order": [str(welt.eins.pk), str(welt.zwei.pk)]},
        )
        assert geordnet.status_code == 201
        assert (welt.top(welt.eins).number, welt.top(welt.zwei).number) == ("1", "2")

    def test_gesperrt_per_skript(self, welt: Welt) -> None:
        genehmigt(welt.sitzung)
        antwort, _ = formular(
            welt.verwaltung,
            f"{welt.basis}/meetings/{welt.sitzung.pk}/agenda/reorder/",
            {"order": f"{welt.zwei.pk},{welt.eins.pk}"},
            **{"X-Requested-With": "XMLHttpRequest"},
        )
        assert antwort.status_code == 409
        assert antwort.json() == {"ok": False, "message": protocol_lock.MESSAGE_AGENDA}


# =============================================================================
# Anwesenheit (Schnellerfassung)
# =============================================================================


class TestAnwesenheit:
    @pytest.fixture
    def zeile(self, welt: Welt) -> SessionAttendance:
        person = SessionPerson.objects.create(tenant=welt.tenant, given_name="Erika", family_name="Musterfrau")
        return SessionAttendance.objects.create(
            meeting=welt.sitzung, person=person, status="declined", substitute_requested=True
        )

    def test_oberflaeche_htmx(self, welt: Welt, zeile: SessionAttendance) -> None:
        adresse = f"{welt.basis}/attendance/{zeile.pk}/update/"
        antwort, _ = formular(
            welt.verwaltung,
            adresse,
            {"status": "present", "arrival_time": "18:05", "departure_time": "", "notes": " pünktlich "},
            **{"HX-Request": "true"},
        )

        assert antwort.status_code == 200 and f'hx-post="{adresse}"' in antwort.content.decode()
        zeile.refresh_from_db()
        assert (zeile.status, zeile.arrival_time, zeile.notes) == ("present", time(18, 5), "pünktlich")

    def test_schnittstelle_zusage_hebt_vertretungswunsch_auf(self, welt: Welt, zeile: SessionAttendance) -> None:
        antwort = api(welt.verwaltung, welt.tenant, t.ANWESENHEIT, {"attendance": str(zeile.pk), "status": "confirmed"})

        assert antwort.status_code == 201, antwort.content
        zeile.refresh_from_db()
        assert (zeile.status, zeile.response_source, zeile.substitute_requested) == ("confirmed", "staff", False)
        assert zeile.responded_at is not None

    def test_entwarnung_erst_wenn_die_sitzung_gesperrt_ist(
        self, welt: Welt, zeile: SessionAttendance, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """
        Die Entwarnung an die Stellvertretung geht sofort hinaus. Bis dahin muss die Sitzung gesperrt sein: Verschöbe sie
        ein anderer Befehl in ein Gremium außerhalb des Geltungsbereichs, rollte die Zusage zurück, die Mail nicht (#773).
        SQLite kennt keine Zeilensperren, geprüft wird deshalb die Reihenfolge.
        """
        SessionAttendance.objects.filter(pk=zeile.pk).update(substitutes_notified_at=timezone.now())
        folge: list[str] = []
        original = QuerySet.select_for_update

        def aufzeichnen(self: QuerySet[Any], *args: Any, **kwargs: Any) -> QuerySet[Any]:
            folge.append(self.model.__name__)
            return original(self, *args, **kwargs)

        def entwarnen(anwesenheit: SessionAttendance) -> int:
            folge.append("Entwarnung")
            return 0

        monkeypatch.setattr(QuerySet, "select_for_update", aufzeichnen)
        monkeypatch.setattr(invitation_response_service, "withdraw_substitution", entwarnen)
        antwort = api(welt.verwaltung, welt.tenant, t.ANWESENHEIT, {"attendance": str(zeile.pk), "status": "confirmed"})

        assert antwort.status_code == 201, antwort.content
        schritte = [name for name in folge if name in ("SessionMeeting", "SessionAttendance", "Entwarnung")]
        assert schritte[:3] == ["SessionMeeting", "SessionAttendance", "Entwarnung"]

    def test_zugeschaltet_nur_hybrid_oder_digital(self, welt: Welt, zeile: SessionAttendance) -> None:
        antwort = api(
            welt.verwaltung, welt.tenant, t.ANWESENHEIT, {"attendance": str(zeile.pk), "participation_mode": "remote"}
        )
        assert antwort.status_code == 422 and antwort.json()["detail"] == t.NICHT_ZUGESCHALTET
        assert antwort.json()["errors"] == [{"pointer": "/participation_mode", "detail": t.NICHT_ZUGESCHALTET}]
        unlesbar = api(welt.verwaltung, welt.tenant, t.ANWESENHEIT, {"attendance": str(zeile.pk), "arrival_time": "18"})
        assert unlesbar.status_code == 422 and unlesbar.json()["type"].endswith("/validierung")

    def test_ohne_recht_fremd_und_gesperrt(self, welt: Welt, zeile: SessionAttendance) -> None:
        inhalt = {"attendance": str(zeile.pk), "status": "present"}
        assert api(konto(welt.tenant, can_edit_meetings=True), welt.tenant, t.ANWESENHEIT, inhalt).status_code == 403
        fremd = SessionTenant.objects.create(name="Fremdstadt", slug="fremdstadt")
        anderswo = api(konto(fremd, can_manage_attendance=True), fremd, t.ANWESENHEIT, inhalt)
        assert anderswo.status_code == 404 and anderswo.json()["detail"] == t.ANWESENHEIT_UNBEKANNT
        genehmigt(welt.sitzung)
        gesperrt = api(welt.verwaltung, welt.tenant, t.ANWESENHEIT, inhalt)
        assert gesperrt.status_code == 409 and gesperrt.json()["detail"] == protocol_lock.MESSAGE_ATTENDANCE
        zeile.refresh_from_db()
        assert zeile.status == "declined"
