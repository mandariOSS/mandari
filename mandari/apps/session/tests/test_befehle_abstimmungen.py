# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abstimmung und Umlaufbeschlüsse als Befehle (Issue #1589, ``apps/session/befehle/abstimmungen.py``).

Jeder Befehl auf beiden Wegen: über die Seiten (Formular, Meldungen) und über die gemeinsame Schnittstelle
``POST /api/mandari/v1/session/<mandant>/befehle/<befehl>/v1``. Dazu Ablehnungen: Recht fehlt (403), Objekt eines
anderen Mandanten oder nichtöffentlich ohne Recht (404), ungültiger Inhalt (422 ``validierung``) und Regelverstöße
(422 ``unzulaessig`` mit dem Satz der Oberfläche). Sperren, Stimmrecht und Landesrecht im Einzelnen prüfen die
bisherigen Tests der Views (``test_niederschrift_sperre.py``, ``test_hybridregel.py``, ``test_landesrecht.py``).
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from django.core.cache import cache

from apps.session import befehle
from apps.session.befehle import abstimmungen as a
from apps.session.models import SessionAuditLog, SessionCircularResolution, SessionCircularVote, SessionVote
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
    return welt(status="draft")


def _erfassen(w: Welt, **daten: str) -> list[str]:
    return formular(w.protokollant, f"{base(w)}/agenda/{w.top.pk}/voting/", daten)[1]


def _umlauf(w: Welt, **felder: object) -> SessionCircularResolution:
    werte = {"title": "Zuschuss", "resolution_text": "Bewilligt.", "deadline": "2030-01-31", **felder}
    umlauf = SessionCircularResolution.objects.create(tenant=w.tenant, organization=w.gremium, **werte)
    umlauf.reference = "U/2030/0007"
    umlauf.save()
    return umlauf


# =============================================================================
# Abstimmung erfassen
# =============================================================================


class TestAbstimmung:
    def test_oberflaeche(self, w: Welt) -> None:
        amsel, buche, carl = w.stimmberechtigt
        meldungen = _erfassen(
            w,
            voting_method="open",
            geladen_voting_method="summary",
            vote_result="approved",
            geladen_vote_result="approved",
            **{f"vote_{amsel.pk}": "yes", f"vote_{buche.pk}": "yes", f"vote_{carl.pk}": "abstain"},
        )

        assert meldungen == ["Abstimmung zu TOP 1 erfasst (Ja 2 / Nein 0 / Enthaltung 1)."]
        w.top.refresh_from_db()
        assert (w.top.voting_method, w.top.votes_yes, w.top.votes_no, w.top.votes_abstain) == ("open", 2, 0, 1)
        assert SessionVote.objects.filter(agenda_item=w.top).count() == 3
        eintrag = SessionAuditLog.objects.get(object_id=w.top.pk, action="vote")
        assert eintrag.user == w.protokollant
        assert (eintrag.changes["ja"], eintrag.changes["weg"]) == (2, "oberflaeche")

    def test_unveraenderte_felder_behalten_den_gespeicherten_stand(self, w: Welt) -> None:
        # Ergebnis inzwischen im Cockpit festgestellt: Die Seite schickt den Stand beim Laden mit
        type(w.top).objects.filter(pk=w.top.pk).update(vote_result="rejected")
        meldungen = _erfassen(
            w, vote_result="approved", geladen_vote_result="approved", votes_yes="2", geladen_votes_yes="2"
        )

        assert meldungen == ["Abstimmung zu TOP 1 erfasst (Ja 2 / Nein 1 / Enthaltung 0)."]
        w.top.refresh_from_db()
        assert w.top.vote_result == "rejected"

    def test_schnittstelle(self, w: Welt) -> None:
        inhalt = {
            "agenda_item": str(w.top.pk),
            "voting_method": "secret",
            "votes_yes": 2,
            "votes_no": 0,
            "votes_abstain": 1,
            "vote_result": "approved",
        }
        response = api(w.protokollant, w.tenant, a.ABSTIMMEN, inhalt)

        assert response.status_code == 201, response.content
        quittung = response.json()
        assert quittung["reference"] == str(w.top.pk)
        assert {k: quittung["data"][k] for k in ("ausgang", "ergebnis", "ja", "nein", "enthaltung")} == {
            "ausgang": a.ERFASST,
            "ergebnis": "approved",
            "ja": 2,
            "nein": 0,
            "enthaltung": 1,
        }
        # Mit der Browser-Sitzung ist es die eigene Oberfläche, mit Access-Token eine Anwendung (unten)
        eintrag = SessionAuditLog.objects.get(object_id=w.top.pk, action="vote")
        assert eintrag.changes["weg"] == "oberflaeche"

    def test_geheime_abstimmung_behaelt_kein_stimmverhalten(self, w: Welt) -> None:
        amsel, buche = w.stimmberechtigt[:2]
        offen = {
            "agenda_item": str(w.top.pk),
            "voting_method": "open",
            # Großbuchstaben erlaubt der Vertrag; gemeint ist dieselbe Person
            "votes": [{"person": str(amsel.pk).upper(), "vote": "yes"}, {"person": str(buche.pk), "vote": "excluded"}],
        }
        assert api(w.protokollant, w.tenant, a.ABSTIMMEN, offen).status_code == 201
        assert SessionVote.objects.get(agenda_item=w.top, person=amsel).vote == "yes"

        # Wechsel zu geheim ohne Einzelstimmen im Inhalt: Das Stimmverhalten entfällt, der Vermerk „befangen“ bleibt
        geheim = {"agenda_item": str(w.top.pk), "voting_method": "secret", "votes_yes": 1}
        response = api(w.protokollant, w.tenant, a.ABSTIMMEN, geheim)

        assert response.status_code == 201, response.content
        stimmen = dict(SessionVote.objects.filter(agenda_item=w.top).values_list("person_id", "vote"))
        assert stimmen == {buche.pk: "excluded"}

    def test_access_token_braucht_api_zugang(self, w: Welt) -> None:
        inhalt = {"agenda_item": str(w.top.pk), "vote_result": "rejected"}
        verwehrt, _ = mit_token(w.protokollant, w.tenant, a.ABSTIMMEN, inhalt)
        erlaubt, app = mit_token(api_zugang(w.protokollant), w.tenant, a.ABSTIMMEN, inhalt)

        assert verwehrt.status_code == 403
        assert verwehrt.json()["detail"] == befehle.KEIN_API_ZUGANG
        assert erlaubt.status_code == 201, erlaubt.content
        eintrag = SessionAuditLog.objects.get(object_id=w.top.pk, action="vote")
        assert eintrag.changes["anwendung"] == app.client_id

    def test_stimme_ohne_stimmrecht_ist_unzulaessig(self, w: Welt) -> None:
        inhalt = {
            "agenda_item": str(w.top.pk),
            "voting_method": "open",
            "votes": [{"person": str(w.beratend.pk), "vote": "yes"}],
        }
        response = api(w.protokollant, w.tenant, a.ABSTIMMEN, inhalt)

        assert response.status_code == 422
        assert response.json()["type"].endswith("/unzulaessig")
        assert response.json()["detail"].startswith("Stimmen werden nur von stimmberechtigten Anwesenden erfasst.")
        assert not SessionVote.objects.filter(agenda_item=w.top).exists()
        w.top.refresh_from_db()
        assert w.top.voting_method == "summary", "alles oder nichts"

    def test_zu_viele_stimmen_bei_vollstaendiger_anwesenheit(self, w: Welt) -> None:
        response = api(w.protokollant, w.tenant, a.ABSTIMMEN, {"agenda_item": str(w.top.pk), "votes_yes": 9})
        assert response.status_code == 422
        assert "übersteigen die Zahl der stimmberechtigten Anwesenden (3)" in response.json()["detail"]

        meldungen = _erfassen(w, votes_yes="9")
        assert meldungen == [response.json()["detail"]]

    def test_recht_fehlt(self, w: Welt) -> None:
        response = api(w.leser, w.tenant, a.ABSTIMMEN, {"agenda_item": str(w.top.pk), "vote_result": "rejected"})
        assert response.status_code == 403
        assert response.json()["detail"] == befehle.KEIN_RECHT

    def test_fremder_und_nichtoeffentlicher_top(self, w: Welt) -> None:
        fremd = welt("sued", status="draft")
        for top in (fremd.top, w.top_noe):
            response = api(w.protokollant, w.tenant, a.ABSTIMMEN, {"agenda_item": str(top.pk), "vote_result": "noted"})
            assert response.status_code == 404
            assert response.json()["detail"] == a.TOP_UNBEKANNT

    def test_ungueltiger_inhalt(self, w: Welt) -> None:
        response = api(w.protokollant, w.tenant, a.ABSTIMMEN, {"agenda_item": str(w.top.pk), "voting_method": "laut"})
        assert response.status_code == 422
        assert [fehler["pointer"] for fehler in response.json()["errors"]] == ["/voting_method"]


# =============================================================================
# Umlaufbeschlüsse
# =============================================================================


class TestUmlauf:
    def test_oberflaeche_starten_ruecklauf_abschliessen(self, w: Welt) -> None:
        amsel = w.stimmberechtigt[0]
        _, meldungen = formular(
            w.genehmiger,
            f"{base(w)}/circulars/create/",
            {
                "organization": str(w.gremium.pk),
                "title": " Zuschuss Sportverein ",
                "resolution_text": "Bewilligt.",
                "deadline": "2030-01-31",
                "is_public": "1",
            },
        )
        umlauf = SessionCircularResolution.objects.get(tenant=w.tenant)
        assert meldungen == [f"Umlaufbeschluss {umlauf.reference} wurde gestartet."]
        assert (umlauf.title, umlauf.is_public, umlauf.created_by) == ("Zuschuss Sportverein", True, w.genehmiger)
        assert SessionAuditLog.objects.get(object_id=umlauf.pk, action="create").changes["weg"] == "oberflaeche"

        _, meldungen = formular(
            w.genehmiger, f"{base(w)}/circulars/{umlauf.pk}/vote/", {"person": str(amsel.pk), "vote": "yes"}
        )
        assert meldungen == [f"Rücklauf von {amsel.display_name} erfasst."]

        _, meldungen = formular(w.genehmiger, f"{base(w)}/circulars/{umlauf.pk}/close/", {"result": "adopted"})
        assert meldungen == [f"Umlaufbeschluss {umlauf.reference}: Angenommen (Ja 1 / Nein 0 / Enthaltung 0)."]
        umlauf.refresh_from_db()
        assert umlauf.status == "adopted" and umlauf.decided_at is not None

        _, nochmal = formular(w.genehmiger, f"{base(w)}/circulars/{umlauf.pk}/close/", {"result": "rejected"})
        _, spaet = formular(
            w.genehmiger, f"{base(w)}/circulars/{umlauf.pk}/vote/", {"person": str(amsel.pk), "vote": "no"}
        )
        assert nochmal == spaet == [a.ABGESCHLOSSEN]

    def test_oberflaeche_fehlende_angaben(self, w: Welt) -> None:
        _, meldungen = formular(w.genehmiger, f"{base(w)}/circulars/create/", {"title": "Ohne Gremium"})
        assert meldungen == [a.UMLAUF_ANGABEN]
        umlauf = _umlauf(w)
        _, meldungen = formular(w.genehmiger, f"{base(w)}/circulars/{umlauf.pk}/vote/", {"person": "kaputt"})
        assert meldungen == [a.RUECKLAUF_ANGABEN]
        assert not SessionCircularResolution.objects.exclude(pk=umlauf.pk).exists()

    def test_schnittstelle(self, w: Welt) -> None:
        buche, dachs = w.stimmberechtigt[1], w.beratend
        inhalt = {
            "organization": str(w.gremium.pk),
            "title": "Zuschuss",
            "resolution_text": "Bewilligt.",
            "deadline": "2030-01-31",
        }
        angelegt = api(w.genehmiger, w.tenant, a.UMLAUF_STARTEN, inhalt)
        assert angelegt.status_code == 201, angelegt.content
        umlauf = SessionCircularResolution.objects.get(pk=angelegt.json()["aggregate_id"])
        assert angelegt.json()["data"]["umlauf_nummer"] == umlauf.reference
        assert umlauf.is_public is False, "ohne Angabe nichtöffentlich"

        ruecklauf = {"circular": str(umlauf.pk), "person": str(buche.pk), "vote": "no", "received_at": "2026-11-02"}
        erfasst = api(w.genehmiger, w.tenant, a.RUECKLAUF, ruecklauf)
        assert erfasst.status_code == 201, erfasst.content
        stimme = SessionCircularVote.objects.get(circular=umlauf)
        assert (stimme.person, stimme.vote, stimme.received_at.isoformat()) == (buche, "no", "2026-11-02")

        # Beratende Mitglieder stimmen nicht ab
        ohne = api(w.genehmiger, w.tenant, a.RUECKLAUF, {**ruecklauf, "person": str(dachs.pk)})
        assert ohne.status_code == 422
        assert ohne.json()["detail"] == a.RUECKLAUF_ANGABEN

        geschlossen = api(
            w.genehmiger, w.tenant, a.UMLAUF_ABSCHLIESSEN, {"circular": str(umlauf.pk), "result": "rejected"}
        )
        assert geschlossen.status_code == 201, geschlossen.content
        assert {k: geschlossen.json()["data"][k] for k in ("ergebnis", "ja", "nein")} == {
            "ergebnis": "rejected",
            "ja": 0,
            "nein": 1,
        }
        nochmal = api(w.genehmiger, w.tenant, a.UMLAUF_ABSCHLIESSEN, {"circular": str(umlauf.pk), "result": "adopted"})
        assert nochmal.status_code == 409
        assert nochmal.json()["detail"] == a.ABGESCHLOSSEN

    def test_nichtoeffentliche_vorlage_nur_im_nichtoeffentlichen_umlauf(self, w: Welt) -> None:
        from apps.session.models import SessionPaper

        vorlage = SessionPaper.objects.create(tenant=w.tenant, reference="V/1", name="Personal", is_public=False)
        inhalt = {
            "organization": str(w.gremium.pk),
            "title": "Personal",
            "resolution_text": "Text",
            "deadline": "2030-01-31",
            "paper": str(vorlage.pk),
            "is_public": True,
        }
        ohne_vorlagenrecht = api(w.genehmiger, w.tenant, a.UMLAUF_STARTEN, inhalt)
        assert ohne_vorlagenrecht.status_code == 422
        assert ohne_vorlagenrecht.json()["detail"] == a.VORLAGE_UNBEKANNT

        vorlagen = nutzer(w.tenant, "vorlagen", "view_meetings", "edit_meetings", "view_non_public_papers")
        response = api(vorlagen, w.tenant, a.UMLAUF_STARTEN, inhalt)
        assert response.status_code == 422
        assert response.json()["detail"] == a.VORLAGE_NICHTOEFFENTLICH
        assert api(vorlagen, w.tenant, a.UMLAUF_STARTEN, {**inhalt, "is_public": False}).status_code == 201

    def test_recht_mandant_und_sichtbarkeit(self, w: Welt) -> None:
        umlauf = _umlauf(w, is_public=False)
        fremd = _umlauf(welt("sued", status="draft"))
        sitzungsdienst = nutzer(w.tenant, "sitzungsdienst", "view_meetings", "edit_meetings")

        ohne_recht = api(
            w.protokollant, w.tenant, a.UMLAUF_ABSCHLIESSEN, {"circular": str(umlauf.pk), "result": "adopted"}
        )
        assert ohne_recht.status_code == 403
        for kennung in (umlauf.pk, fremd.pk):
            response = api(
                sitzungsdienst, w.tenant, a.UMLAUF_ABSCHLIESSEN, {"circular": str(kennung), "result": "adopted"}
            )
            assert response.status_code == 404
            assert response.json()["detail"] == a.UMLAUF_UNBEKANNT
        ungueltig = api(
            w.genehmiger, w.tenant, a.UMLAUF_ABSCHLIESSEN, {"circular": str(umlauf.pk), "result": "vertagt"}
        )
        assert ungueltig.status_code == 422
        umlauf.refresh_from_db()
        assert umlauf.status == "open"


# =============================================================================
# Ein Weg
# =============================================================================


@pytest.mark.parametrize(
    ("name", "fachfunktion"),
    [
        (a.ABSTIMMEN, a.abstimmen),
        (a.UMLAUF_STARTEN, a.umlauf_starten),
        (a.RUECKLAUF, a.ruecklauf_erfassen),
        (a.UMLAUF_ABSCHLIESSEN, a.umlauf_abschliessen),
    ],
)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: object) -> None:
    handler = get_dispatcher().handlers[(name, 1)]
    assert handler.__wrapped__ is fachfunktion  # type: ignore[attr-defined]
    assert get_dispatcher().exposure(name, 1) == befehle.FREIGABE
