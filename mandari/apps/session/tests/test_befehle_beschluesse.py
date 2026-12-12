# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ausfertigung, Übergabe und Beschlusskontrolle als Befehle (Issue #1589, ``apps/session/befehle/beschluesse.py``).

Jeder Befehl auf beiden Wegen: über die Seiten (Formular, Meldungen) und über die gemeinsame Schnittstelle. Dazu
Ablehnungen: Recht fehlt (403), Vier-Augen-Prinzip (403), Objekt eines anderen Mandanten oder nichtöffentlich ohne
Recht (404), ungültiger Inhalt (422 ``validierung``) und Regelverstöße (422 ``unzulaessig``). Die Ereignisse prüft
``test_drehscheibe_beschluesse.py``.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from django.core.cache import cache

from apps.common.feldverschluesselung import verschluesseln
from apps.session import befehle
from apps.session.befehle import beschluesse as b
from apps.session.models import SessionAgendaItem, SessionAuditLog, SessionResolutionForwarding, SessionUser
from apps.session.tests._befehle import api, api_zugang, formular, mit_token
from apps.session.tests._niederschrift import Welt, base, nutzer, welt
from hub.commands import get_dispatcher

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def w() -> Welt:
    return welt(status="approved")


def _frisch(top: SessionAgendaItem) -> SessionAgendaItem:
    return SessionAgendaItem.objects.get(pk=top.pk)


# =============================================================================
# Sammel-Ausfertigung
# =============================================================================


class TestAusfertigung:
    def test_oberflaeche(self, w: Welt) -> None:
        url = f"{base(w)}/meetings/{w.sitzung.pk}/resolutions/generate/"
        _, erste = formular(w.genehmiger, url)
        _, zweite = formular(w.genehmiger, url)

        assert erste == ["Beschlussausfertigung: 2 Beschlussnummer(n) vergeben."]
        assert zweite == ["Alle gefassten Beschlüsse dieser Sitzung haben bereits Beschlussnummern."]
        assert _frisch(w.top).resolution_number and _frisch(w.top_noe).resolution_number

    def test_schnittstelle(self, w: Welt) -> None:
        response = api(w.genehmiger, w.tenant, b.NUMMERN_VERGEBEN, {"meeting": str(w.sitzung.pk)})

        assert response.status_code == 201, response.content
        assert response.json()["reference"] == str(w.sitzung.pk)
        assert response.json()["data"] == {"vergeben": 2}
        assert _frisch(w.top).resolution_number

    def test_recht_mandant_und_sichtbarkeit(self, w: Welt) -> None:
        fremd = welt("sued")
        w.sitzung.is_public = False
        w.sitzung.save()
        ohne_recht = api(w.protokollant, w.tenant, b.NUMMERN_VERGEBEN, {"meeting": str(w.folge.pk)})
        assert ohne_recht.status_code == 403
        assert ohne_recht.json()["detail"] == befehle.KEIN_RECHT
        sitzungsdienst = _sitzungsdienst(w)
        for sitzung in (fremd.sitzung, w.sitzung):
            response = api(sitzungsdienst, w.tenant, b.NUMMERN_VERGEBEN, {"meeting": str(sitzung.pk)})
            assert response.status_code == 404
            assert response.json()["detail"] == b.SITZUNG_UNBEKANNT
        assert not _frisch(w.top).resolution_number


def _sitzungsdienst(w: Welt) -> SessionUser:
    return nutzer(w.tenant, "sitzungsdienst", "view_meetings", "edit_meetings")


# =============================================================================
# Übergabe
# =============================================================================


class TestUebergabe:
    def test_oberflaeche(self, w: Welt) -> None:
        _, meldungen = formular(
            w.genehmiger,
            f"{base(w)}/agenda/{w.top.pk}/forwarding/add/",
            {"recipient": " Bauamt ", "method": "email", "note": "Mit Anlage"},
        )

        assert meldungen == ["Übergabe an „Bauamt“ wurde dokumentiert."]
        uebergabe = SessionResolutionForwarding.objects.get(agenda_item=w.top)
        assert (uebergabe.recipient, uebergabe.method, uebergabe.note, uebergabe.sent_by) == (
            "Bauamt",
            "email",
            "Mit Anlage",
            w.genehmiger,
        )
        eintrag = SessionAuditLog.objects.get(object_id=uebergabe.pk, action="create")
        assert eintrag.changes == {
            "beschluss": "TOP 1",
            "empfaenger": "Bauamt",
            "uebergabeweg": "E-Mail",
            "weg": "oberflaeche",
        }

    def test_schnittstelle_und_regeln(self, w: Welt) -> None:
        angelegt = api(w.genehmiger, w.tenant, b.UEBERGABE, {"agenda_item": str(w.top.pk), "recipient": "Kämmerei"})
        assert angelegt.status_code == 201, angelegt.content
        uebergabe = SessionResolutionForwarding.objects.get(pk=angelegt.json()["aggregate_id"])
        assert (uebergabe.recipient, uebergabe.method) == ("Kämmerei", "internal")

        leer = api(w.genehmiger, w.tenant, b.UEBERGABE, {"agenda_item": str(w.top.pk), "recipient": "  "})
        assert leer.status_code == 422
        assert leer.json()["detail"] == b.STELLE_FEHLT
        ungueltig = api(w.genehmiger, w.tenant, b.UEBERGABE, {"agenda_item": str(w.top.pk), "method": "brieftaube"})
        assert ungueltig.status_code == 422
        assert [fehler["pointer"] for fehler in ungueltig.json()["errors"]] == ["/method"]

    def test_vier_augen_prinzip(self, w: Welt) -> None:
        w.tenant.four_eyes_forwardings = True
        w.tenant.save()
        w.protokoll.created_by = w.genehmiger
        w.protokoll.save()

        response = api(w.genehmiger, w.tenant, b.UEBERGABE, {"agenda_item": str(w.top.pk), "recipient": "Bauamt"})
        assert response.status_code == 403
        assert response.json()["type"].endswith("/vier-augen-prinzip")
        assert "Den Beschlussauszug übergibt eine andere Person" in response.json()["detail"]
        assert not SessionResolutionForwarding.objects.exists()

    def test_access_token_und_nichtoeffentlicher_top(self, w: Welt) -> None:
        sitzungsdienst = api_zugang(_sitzungsdienst(w))
        erlaubt, _ = mit_token(sitzungsdienst, w.tenant, b.UEBERGABE, {"agenda_item": str(w.top.pk), "recipient": "A"})
        assert erlaubt.status_code == 201, erlaubt.content
        noe, _ = mit_token(sitzungsdienst, w.tenant, b.UEBERGABE, {"agenda_item": str(w.top_noe.pk), "recipient": "A"})
        assert noe.status_code == 404
        assert noe.json()["detail"] == b.TOP_UNBEKANNT


# =============================================================================
# Beschlusskontrolle
# =============================================================================


class TestBeschlusskontrolle:
    def test_oberflaeche(self, w: Welt) -> None:
        url = f"{base(w)}/agenda/{w.top.pk}/tracking/"
        _, meldungen = formular(
            w.genehmiger,
            url,
            {
                "status": "in_progress",
                "recipient": "Bauamt",
                "deadline": "2027-03-31",
                "note": "Ausschreibung läuft",
                "public_note": "In Planung",
                "public": "0",
            },
        )

        assert meldungen == ["Beschlusskontrolle aktualisiert: In Umsetzung."]
        top = _frisch(w.top)
        assert (top.implementation_status, top.implementation_recipient, str(top.implementation_deadline)) == (
            "in_progress",
            "Bauamt",
            "2027-03-31",
        )
        assert (top.implementation_public, top.implementation_updated_by) == (False, w.genehmiger)
        eintrag = SessionAuditLog.objects.filter(object_id=w.top.pk, action="update").latest("seq")
        assert eintrag.changes["umsetzungsstand"] == "In Umsetzung"
        assert eintrag.changes["weg"] == "oberflaeche"

        _, falsch = formular(w.genehmiger, url, {"status": "done", "deadline": "31.03.2027"})
        assert falsch == ["Ungültiges Datum für die Erledigungsfrist."]
        assert _frisch(w.top).implementation_status == "in_progress"

    def test_schnittstelle_nur_genannte_felder(self, w: Welt) -> None:
        SessionAgendaItem.objects.filter(pk=w.top.pk).update(
            implementation_recipient=verschluesseln(
                w.tenant, "session.SessionAgendaItem.implementation_recipient", "Bauamt"
            ),
            implementation_deadline="2027-01-01",
        )
        response = api(w.genehmiger, w.tenant, b.BESCHLUSSKONTROLLE, {"agenda_item": str(w.top.pk), "status": "done"})
        assert response.status_code == 201, response.content
        assert response.json()["data"] == {"umsetzungsstand": "done"}
        top = _frisch(w.top)
        assert (top.implementation_status, top.implementation_recipient) == ("done", "Bauamt")

        ohne_frist = api(w.genehmiger, w.tenant, b.BESCHLUSSKONTROLLE, {"agenda_item": str(w.top.pk), "deadline": None})
        assert ohne_frist.status_code == 201
        assert _frisch(w.top).implementation_deadline is None

    def test_nur_angenommene_beschluesse(self, w: Welt) -> None:
        SessionAgendaItem.objects.filter(pk=w.top.pk).update(vote_result="rejected")
        response = api(w.genehmiger, w.tenant, b.BESCHLUSSKONTROLLE, {"agenda_item": str(w.top.pk), "status": "done"})
        assert response.status_code == 422
        assert response.json()["type"].endswith("/unzulaessig")
        assert response.json()["detail"] == b.NUR_ANGENOMMENE

        _, meldungen = formular(w.genehmiger, f"{base(w)}/agenda/{w.top.pk}/tracking/", {"status": "done"})
        assert meldungen == [b.NUR_ANGENOMMENE]

    def test_recht_und_mandant(self, w: Welt) -> None:
        fremd = welt("sued")
        ohne_recht = api(
            w.protokollant, w.tenant, b.BESCHLUSSKONTROLLE, {"agenda_item": str(w.top.pk), "status": "done"}
        )
        assert ohne_recht.status_code == 403
        fremder_top = api(
            w.genehmiger, w.tenant, b.BESCHLUSSKONTROLLE, {"agenda_item": str(fremd.top.pk), "status": "done"}
        )
        assert fremder_top.status_code == 404
        assert _frisch(fremd.top).implementation_status == "open"


# =============================================================================
# Ein Weg
# =============================================================================


@pytest.mark.parametrize(
    ("name", "fachfunktion"),
    [
        (b.NUMMERN_VERGEBEN, b.nummern_vergeben),
        (b.UEBERGABE, b.uebergabe_vermerken),
        (b.BESCHLUSSKONTROLLE, b.beschlusskontrolle),
    ],
)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: object) -> None:
    handler = get_dispatcher().handlers[(name, 1)]
    assert handler.__wrapped__ is fachfunktion  # type: ignore[attr-defined]
    assert get_dispatcher().exposure(name, 1) == befehle.FREIGABE
