# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Niederschriften als Befehle (Issue #1589, ``apps/session/befehle/niederschriften.py``).

Jeder Befehl auf beiden Wegen: über die Seiten (Formular, Meldungen) und über die gemeinsame Schnittstelle. Dazu
Ablehnungen: Recht fehlt (403), Vier-Augen-Prinzip (403), Sitzung eines anderen Mandanten oder nichtöffentlich ohne
Recht (404), unzulässiger Arbeitsschritt (409), ungültiger Inhalt (422 ``validierung``) und Regelverstöße (422
``unzulaessig``). Sperre, Veröffentlichung und Vertretung im Einzelnen prüfen die bisherigen Tests der Views
(``test_niederschrift_sperre.py``, ``test_niederschrift_gespeicherter_stand.py``, ``test_vier_augen_vertretung.py``).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, cast

import pytest
from django.core.cache import cache

from apps.session import befehle
from apps.session.befehle import niederschriften as n
from apps.session.models import (
    SessionAgendaItem,
    SessionAuditLog,
    SessionProtocol,
    SessionProtocolCorrection,
    SessionVote,
)
from apps.session.services import protocol_publication
from apps.session.tests._befehle import api, api_zugang, formular, mit_token
from apps.session.tests._niederschrift import Welt, base, nutzer, welt
from hub.commands import get_dispatcher

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _frisch(w: Welt) -> SessionProtocol:
    return SessionProtocol.objects.get(pk=w.protokoll.pk)


def _top(top: SessionAgendaItem) -> SessionAgendaItem:
    return SessionAgendaItem.objects.get(pk=top.pk)


# =============================================================================
# Anlegen
# =============================================================================


class TestAnlegen:
    def test_oberflaeche_und_schnittstelle(self) -> None:
        w = welt(status="draft")
        anlage = nutzer(w.tenant, "anlage", "view_meetings", "view_protocols", "create_protocols")
        url = f"{base(w)}/meetings/{w.folge.pk}/protocol/create/"
        _, erste = formular(anlage, url)
        _, zweite = formular(anlage, url)

        assert erste == ["Protokoll wurde angelegt."]
        assert zweite == ["Für diese Sitzung existiert bereits ein Protokoll."]
        neu = SessionProtocol.objects.get(meeting=w.folge)
        assert neu.created_by == anlage and "Folgesitzung" in neu.content

        vorhanden = api(anlage, w.tenant, n.ANLEGEN, {"meeting": str(w.sitzung.pk)})
        assert vorhanden.status_code == 201, vorhanden.content
        assert vorhanden.json()["reference"] == str(w.protokoll.pk)
        assert vorhanden.json()["data"] == {"angelegt": False}

    def test_recht_und_mandant(self) -> None:
        w, fremd = welt(status="draft"), welt("sued", status="draft")
        ohne_recht = api(w.protokollant, w.tenant, n.ANLEGEN, {"meeting": str(w.folge.pk)})
        assert ohne_recht.status_code == 403
        anlage = nutzer(w.tenant, "anlage", "view_meetings", "create_protocols")
        fremde_sitzung = api(anlage, w.tenant, n.ANLEGEN, {"meeting": str(fremd.folge.pk)})
        assert fremde_sitzung.status_code == 404
        assert fremde_sitzung.json()["detail"] == n.SITZUNG_UNBEKANNT
        assert not SessionProtocol.objects.filter(meeting__in=(w.folge, fremd.folge)).exists()


# =============================================================================
# Bearbeiten
# =============================================================================


class TestBearbeiten:
    def test_oberflaeche(self) -> None:
        w = welt(status="draft")
        response, meldungen = formular(
            w.protokollant,
            f"{base(w)}/meetings/{w.sitzung.pk}/protocol/edit/",
            {
                "content": "Neuer allgemeiner Teil",
                "chair_name": " Vera Vorsitz ",
                "recorder_name": "Paul Protokoll",
                f"protocol_note_{w.top.pk}": "Neu notiert",
                f"resolution_text_{w.top.pk}": "Neuer Beschluss",
                f"vote_result_{w.top.pk}": "approved",
                f"geladen_vote_result_{w.top.pk}": "approved",
                "continue": "1",
            },
        )

        assert meldungen == ["Protokoll wurde gespeichert."]
        assert response["Location"].endswith("/protocol/edit/")
        protokoll = _frisch(w)
        assert (protokoll.content, protokoll.chair_name, protokoll.recorder_name) == (
            "Neuer allgemeiner Teil",
            "Vera Vorsitz",
            "Paul Protokoll",
        )
        top = _top(w.top)
        assert (top.protocol_note, top.resolution_text, top.vote_result) == (
            "Neu notiert",
            "Neuer Beschluss",
            "approved",
        )
        # Der nichtöffentliche Teil bleibt unberührt (ohne NÖ-Recht nicht im Formular)
        assert cast(Any, protokoll).get_content_decrypted() == "GEHEIMALLGEMEIN"

    def test_zu_viele_stimmen_uebernimmt_nur_die_texte(self) -> None:
        w = welt(status="draft")
        _, meldungen = formular(
            w.protokollant,
            f"{base(w)}/meetings/{w.sitzung.pk}/protocol/edit/",
            {"content": "Text", f"protocol_note_{w.top.pk}": "Notiert", f"votes_yes_{w.top.pk}": "9"},
        )

        assert len(meldungen) == 2 and meldungen[1] == "Protokoll wurde gespeichert."
        assert meldungen[0].startswith("TOP 1: 10 Stimmen (Ja 9, Nein 1, Enthaltung 0) übersteigen")
        top = _top(w.top)
        assert (top.protocol_note, top.votes_yes) == ("Notiert", 2)

    def test_schnittstelle_und_vier_augen(self) -> None:
        w = welt(status="draft", four_eyes=True)
        redaktion = nutzer(
            w.tenant, "redaktion", "view_meetings", "view_protocols", "edit_protocols", "approve_protocols"
        )
        inhalt = {
            "meeting": str(w.sitzung.pk),
            "items": [{"agenda_item": str(w.top.pk), "vote_result": "rejected", "votes_yes": 1, "votes_no": 2}],
        }
        response = api(redaktion, w.tenant, n.BEARBEITEN, inhalt)

        assert response.status_code == 201, response.content
        assert response.json()["data"] == {"meldungen": [], "nicht_gespeichert": []}
        top = _top(w.top)
        assert (top.vote_result, top.votes_yes, top.votes_no, top.protocol_note) == (
            "rejected",
            1,
            2,
            "Aussprache zum Radweg.",
        )
        # Auch über die Schnittstelle gilt die Bearbeitung für das Vier-Augen-Prinzip
        assert _frisch(w).content_edited_by == redaktion
        api(redaktion, w.tenant, n.ZUR_PRUEFUNG, {"meeting": str(w.sitzung.pk)})
        genehmigt = api(redaktion, w.tenant, n.GENEHMIGEN, {"meeting": str(w.sitzung.pk)})
        assert genehmigt.status_code == 409
        assert _frisch(w).status == "review"

    def test_unsichtbare_tops_nennt_die_quittung(self) -> None:
        w = welt(status="draft")
        inhalt = {
            "meeting": str(w.sitzung.pk),
            "items": [
                # Großbuchstaben erlaubt der Vertrag; gemeint ist derselbe TOP
                {"agenda_item": str(w.top.pk).upper(), "protocol_note": "Neu notiert"},
                {"agenda_item": str(w.top_noe.pk), "protocol_note": "Ohne Recht"},
            ],
        }
        response = api(w.protokollant, w.tenant, n.BEARBEITEN, inhalt)

        assert response.status_code == 201, response.content
        assert response.json()["data"]["nicht_gespeichert"] == [str(w.top_noe.pk)]
        assert _top(w.top).protocol_note == "Neu notiert"
        assert _top(w.top_noe).protocol_note == "GEHEIMNOTIZ"

    def test_ablehnungen(self) -> None:
        w = welt(status="approved")
        gesperrt = api(w.protokollant, w.tenant, n.BEARBEITEN, {"meeting": str(w.sitzung.pk), "content": "X"})
        assert gesperrt.status_code == 409
        assert gesperrt.json()["detail"] == n.NICHT_BEARBEITBAR

        entwurf = welt("sued", status="draft")
        ohne_noe = api(
            entwurf.protokollant, entwurf.tenant, n.BEARBEITEN, {"meeting": str(entwurf.sitzung.pk), "content_np": "X"}
        )
        assert ohne_noe.status_code == 403
        assert ohne_noe.json()["detail"] == n.NOE_OHNE_RECHT
        ungueltig = api(
            entwurf.protokollant,
            entwurf.tenant,
            n.BEARBEITEN,
            {"meeting": str(entwurf.sitzung.pk), "items": [{"agenda_item": str(entwurf.top.pk), "votes_yes": -1}]},
        )
        assert ungueltig.status_code == 422
        assert ungueltig.json()["type"].endswith("/validierung")
        keine = api(entwurf.protokollant, entwurf.tenant, n.BEARBEITEN, {"meeting": str(entwurf.folge.pk)})
        assert keine.status_code == 409
        assert keine.json()["detail"] == n.KEINE_NIEDERSCHRIFT
        assert _frisch(entwurf).content == "Allgemeiner Teil der Sitzung."


# =============================================================================
# Arbeitsschritte
# =============================================================================


class TestArbeitsschritte:
    def test_beide_wege_durch_den_ablauf(self, monkeypatch: pytest.MonkeyPatch) -> None:
        w = welt(status="draft")
        sitzung = str(w.sitzung.pk)
        url = f"{base(w)}/meetings/{w.sitzung.pk}/protocol"

        _, meldungen = formular(w.protokollant, f"{url}/submit/")
        assert meldungen == ["Protokoll wurde zur Prüfung gegeben."]
        assert _frisch(w).status == "review"

        zurueck = api(w.genehmiger, w.tenant, n.ZURUECKWEISEN, {"meeting": sitzung, "comment": "TOP 1 ergänzen"})
        assert zurueck.status_code == 201, zurueck.content
        assert zurueck.json()["data"] == {"status": "draft", "vertreten": None, "oeffentliche_fassung": False}
        eintrag = SessionAuditLog.objects.filter(object_id=w.protokoll.pk, action="update").latest("seq")
        assert eintrag.changes["zurueckweisungs_kommentar"] == "TOP 1 ergänzen"

        assert api(w.protokollant, w.tenant, n.ZUR_PRUEFUNG, {"meeting": sitzung}).status_code == 201
        _, meldungen = formular(w.genehmiger, f"{url}/approve/", {"approval_item": str(w.folge_top.pk)})
        assert meldungen == ["Niederschrift wurde genehmigt. Ergebnis, Stimmen und Texte sind jetzt schreibgeschützt."]
        protokoll = _frisch(w)
        assert (protokoll.status, protokoll.approval_agenda_item_id) == ("approved", w.folge_top.pk)

        monkeypatch.setattr(protocol_publication, "publish", lambda protocol, **_: object())
        monkeypatch.setattr(protocol_publication, "withdraw", lambda protocol: True)
        veroeffentlicht = api(w.genehmiger, w.tenant, n.VEROEFFENTLICHEN, {"meeting": sitzung})
        assert veroeffentlicht.status_code == 201, veroeffentlicht.content
        assert veroeffentlicht.json()["data"]["oeffentliche_fassung"] is True
        assert _frisch(w).status == "published"

        _, meldungen = formular(w.genehmiger, f"{url}/unpublish/")
        assert meldungen == [
            "Veröffentlichung wurde zurückgenommen. Die öffentliche Fassung ist aus OParl und Bürgerportal entfernt."
        ]
        assert _frisch(w).status == "approved"

    def test_veroeffentlichen_ueber_die_oberflaeche_und_mit_token(self, monkeypatch: pytest.MonkeyPatch) -> None:
        w = welt(status="approved")
        monkeypatch.setattr(protocol_publication, "publish", lambda protocol, **_: None)
        monkeypatch.setattr(protocol_publication, "withdraw", lambda protocol: True)
        _, meldungen = formular(w.genehmiger, f"{base(w)}/meetings/{w.sitzung.pk}/protocol/publish/")
        assert meldungen == [
            "Niederschrift wurde veröffentlicht. Die Sitzung ist nichtöffentlich – es entsteht keine öffentliche Fassung."
        ]
        verwehrt, _ = mit_token(w.genehmiger, w.tenant, n.ZURUECKNEHMEN, {"meeting": str(w.sitzung.pk)})
        assert verwehrt.status_code == 403
        assert verwehrt.json()["detail"] == befehle.KEIN_API_ZUGANG
        erlaubt, _ = mit_token(api_zugang(w.genehmiger), w.tenant, n.ZURUECKNEHMEN, {"meeting": str(w.sitzung.pk)})
        assert erlaubt.status_code == 201, erlaubt.content
        assert erlaubt.json()["data"]["status"] == "approved"

    def test_ablehnungen(self) -> None:
        w, fremd = welt(status="draft"), welt("sued", status="draft")
        sitzung = {"meeting": str(w.sitzung.pk)}
        falscher_status = api(w.genehmiger, w.tenant, n.GENEHMIGEN, sitzung)
        assert falscher_status.status_code == 409
        assert falscher_status.json()["detail"] == "Aktion nicht möglich: Statusübergang aus „Entwurf“ unzulässig."
        ohne_recht = api(w.protokollant, w.tenant, n.VEROEFFENTLICHEN, sitzung)
        assert ohne_recht.status_code == 403
        fremde = api(w.protokollant, w.tenant, n.ZUR_PRUEFUNG, {"meeting": str(fremd.sitzung.pk)})
        assert fremde.status_code == 404
        _, keine = formular(w.protokollant, f"{base(w)}/meetings/{w.folge.pk}/protocol/submit/")
        assert keine == [n.KEINE_NIEDERSCHRIFT]
        assert _frisch(w).status == "draft" and _frisch(fremd).status == "draft"


# =============================================================================
# Berichtigung
# =============================================================================


def _berichtigen_url(w: Welt) -> str:
    return f"{base(w)}/meetings/{w.sitzung.pk}/protocol/berichtigung/"


class TestBerichtigung:
    def test_oberflaeche_sofort_wirksam(self) -> None:
        w = welt(status="approved")
        _, meldungen = formular(
            w.genehmiger,
            _berichtigen_url(w),
            {
                "top": str(w.top.pk),
                "vote_result": "rejected",
                "votes_yes": "1",
                "votes_no": "2",
                "reason": "Zählfehler",
            },
        )

        assert meldungen == ["Die Berichtigung ist wirksam und in der Niederschrift vermerkt."]
        top = _top(w.top)
        assert (top.vote_result, top.votes_yes, top.votes_no) == ("rejected", 1, 2)
        assert SessionProtocolCorrection.objects.get(protocol=w.protokoll).status == "applied"

        response, ohne_grund = formular(
            w.genehmiger, _berichtigen_url(w), {"top": str(w.top.pk), "vote_result": "approved"}
        )
        assert ohne_grund == ["Bitte geben Sie den Grund der Berichtigung an."]
        assert response["Location"].endswith(f"/protocol/berichtigung/?top={w.top.pk}")
        response, unbekannt = formular(w.genehmiger, _berichtigen_url(w), {"teil": "anhang", "reason": "X"})
        assert unbekannt == [n.KEIN_GEGENSTAND]
        assert response["Location"].endswith("/protocol/")

    def test_namentliche_stimmen_mit_ergebnis_im_formular(self) -> None:
        w = welt(status="draft")
        amsel, buche, carl = w.stimmberechtigt
        for p, stimme in ((amsel, "yes"), (buche, "yes"), (carl, "no")):
            SessionVote.objects.create(agenda_item=w.top, person=p, vote=stimme)
        SessionAgendaItem.objects.filter(pk=w.top.pk).update(voting_method="roll_call")
        SessionProtocol.objects.filter(pk=w.protokoll.pk).update(status="approved")

        # Das Formular schickt das Ergebnis mit; es ist keine Einzelstimme
        _, meldungen = formular(
            w.genehmiger,
            _berichtigen_url(w),
            {"top": str(w.top.pk), "vote_result": "approved", f"vote_{carl.pk}": "yes", "reason": "Stimme verwechselt"},
        )

        assert meldungen == ["Die Berichtigung ist wirksam und in der Niederschrift vermerkt."]
        assert SessionVote.objects.get(agenda_item=w.top, person=carl).vote == "yes"
        assert _top(w.top).votes_yes == 3

    def test_schnittstelle_allgemeiner_teil(self) -> None:
        w = welt(status="approved")
        inhalt = {
            "meeting": str(w.sitzung.pk),
            "target": "general",
            "reason": "Name falsch geschrieben",
            "values": {"recorder_name": "Paula Protokoll"},
        }
        response = api(w.genehmiger, w.tenant, n.BERICHTIGEN, inhalt)

        assert response.status_code == 201, response.content
        assert response.json()["data"] == {"wirksam": True, "hinweise": []}
        assert _frisch(w).recorder_name == "Paula Protokoll"
        nichts = api(w.genehmiger, w.tenant, n.BERICHTIGEN, inhalt)
        assert nichts.status_code == 422
        assert nichts.json()["detail"] == "Die Berichtigung ändert keinen Wert."

    def test_vier_augen_bestaetigen_und_ablehnen(self) -> None:
        w = welt(status="approved", four_eyes=True)
        _, meldungen = formular(
            w.genehmiger, _berichtigen_url(w), {"teil": "allgemein", "chair_name": "Vera V.", "reason": "Kürzel"}
        )
        assert meldungen == [
            "Die Berichtigung ist beantragt. Wirksam wird sie, sobald eine zweite Person sie bestätigt "
            "(Vier-Augen-Prinzip)."
        ]
        erste = SessionProtocolCorrection.objects.get(protocol=w.protokoll)
        entscheidung = {"meeting": str(w.sitzung.pk), "correction": str(erste.pk)}

        selbst = api(w.genehmiger, w.tenant, n.BERICHTIGUNG_BESTAETIGEN, entscheidung)
        assert selbst.status_code == 403
        assert selbst.json()["type"].endswith("/vier-augen-prinzip")
        _, meldungen = formular(w.zweite, f"{_berichtigen_url(w)}{erste.pk}/confirm/")
        assert meldungen == ["Die Berichtigung ist bestätigt und wirksam."]
        assert _frisch(w).chair_name == "Vera V."

        zweite = api(
            w.genehmiger,
            w.tenant,
            n.BERICHTIGEN,
            {
                "meeting": str(w.sitzung.pk),
                "target": "general",
                "reason": "Doch anders",
                "values": {"chair_name": "V."},
            },
        )
        assert zweite.status_code == 201 and zweite.json()["data"]["wirksam"] is False
        ablehnen = {"meeting": str(w.sitzung.pk), "correction": zweite.json()["reference"], "note": "Stand war richtig"}
        abgelehnt = api(w.zweite, w.tenant, n.BERICHTIGUNG_ABLEHNEN, ablehnen)
        assert abgelehnt.status_code == 201, abgelehnt.content
        assert abgelehnt.json()["data"] == {"status": "rejected"}
        nochmal = api(w.zweite, w.tenant, n.BERICHTIGUNG_ABLEHNEN, ablehnen)
        assert nochmal.status_code == 409
        assert nochmal.json()["detail"] == "Diese Berichtigung ist nicht mehr offen."
        _, meldungen = formular(w.zweite, f"{_berichtigen_url(w)}{erste.pk}/reject/", {"note": "zu spät"})
        assert meldungen == ["Diese Berichtigung ist nicht mehr offen."]
        assert _frisch(w).chair_name == "Vera V."

    def test_spaeter_nichtoeffentlicher_top_nur_mit_recht(self) -> None:
        w = welt(status="approved", four_eyes=True)
        pruefer = nutzer(w.tenant, "pruefer", "view_meetings", "view_protocols", "approve_protocols")
        inhalt = {
            "meeting": str(w.sitzung.pk),
            "target": "item",
            "agenda_item": str(w.top.pk),
            "reason": "Ergebnis verwechselt",
            "values": {"vote_result": "rejected"},
        }
        beantragt = api(w.genehmiger, w.tenant, n.BERICHTIGEN, inhalt)
        assert beantragt.status_code == 201, beantragt.content
        # Der TOP wird nach dem Antrag nichtöffentlich: Die Liste blendet die Berichtigung aus, die Entscheidung auch
        SessionAgendaItem.objects.filter(pk=w.top.pk).update(is_public=False)
        entscheidung = {"meeting": str(w.sitzung.pk), "correction": beantragt.json()["reference"]}

        unsichtbar = api(pruefer, w.tenant, n.BERICHTIGUNG_BESTAETIGEN, entscheidung)
        assert unsichtbar.status_code == 404
        assert unsichtbar.json()["detail"] == n.BERICHTIGUNG_UNBEKANNT
        bestaetigt = api(w.zweite, w.tenant, n.BERICHTIGUNG_BESTAETIGEN, entscheidung)
        assert bestaetigt.status_code == 201, bestaetigt.content
        assert _top(w.top).vote_result == "rejected"

    def test_nichtoeffentliches_ohne_recht(self) -> None:
        w = welt(status="approved", four_eyes=True)
        pruefer = nutzer(w.tenant, "pruefer", "view_meetings", "view_protocols", "approve_protocols")
        noe = {"meeting": str(w.sitzung.pk), "target": "general_np", "reason": "X", "values": {"content_np": "Y"}}
        response = api(pruefer, w.tenant, n.BERICHTIGEN, noe)
        assert response.status_code == 409
        assert response.json()["detail"] == n.KEIN_GEGENSTAND

        beantragt = api(w.genehmiger, w.tenant, n.BERICHTIGEN, noe)
        assert beantragt.status_code == 201, beantragt.content
        entscheidung = {"meeting": str(w.sitzung.pk), "correction": beantragt.json()["reference"]}
        unsichtbar = api(pruefer, w.tenant, n.BERICHTIGUNG_BESTAETIGEN, entscheidung)
        assert unsichtbar.status_code == 404
        assert unsichtbar.json()["detail"] == n.BERICHTIGUNG_UNBEKANNT
        ohne_recht = api(w.protokollant, w.tenant, n.BERICHTIGUNG_BESTAETIGEN, entscheidung)
        assert ohne_recht.status_code == 403


# =============================================================================
# Ein Weg
# =============================================================================


@pytest.mark.parametrize(
    ("name", "fachfunktion"),
    [
        (n.ANLEGEN, n.anlegen),
        (n.BEARBEITEN, n.bearbeiten),
        (n.ZUR_PRUEFUNG, n.zur_pruefung),
        (n.ZURUECKWEISEN, n.zurueckweisen),
        (n.GENEHMIGEN, n.genehmigen),
        (n.VEROEFFENTLICHEN, n.veroeffentlichen),
        (n.ZURUECKNEHMEN, n.zuruecknehmen),
        (n.BERICHTIGEN, n.berichtigen),
        (n.BERICHTIGUNG_BESTAETIGEN, n.berichtigung_bestaetigen),
        (n.BERICHTIGUNG_ABLEHNEN, n.berichtigung_ablehnen),
    ],
)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: object) -> None:
    handler = get_dispatcher().handlers[(name, 1)]
    assert handler.__wrapped__ is fachfunktion  # type: ignore[attr-defined]
    assert get_dispatcher().exposure(name, 1) == befehle.FREIGABE


# =============================================================================
# Ablage (Issue #154): Abschluss über die Niederschrift
# =============================================================================


def test_ablage_ergebnis_der_niederschrift_und_direkte_veroeffentlichung(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Ein Ergebnis, das die Niederschrift festhält, schließt den TOP ab wie die Abstimmung. Ohne Genehmigungsschritt gibt
    die erste Veröffentlichung die Niederschrift frei; eine spätere Veröffentlichung schließt nichts neu ab.
    """
    from apps.session.ablage import uebergabe

    beschlossen: list[str] = []
    genehmigt: list[str] = []

    def bei_beschluss(item: Any, **_: Any) -> list[Any]:
        beschlossen.append(item.vote_result)
        return []

    def bei_genehmigung(protocol: Any, **_: Any) -> list[Any]:
        genehmigt.append(protocol.status)
        return []

    monkeypatch.setattr(uebergabe, "beschlossen", bei_beschluss)
    monkeypatch.setattr(uebergabe, "niederschrift_genehmigt", bei_genehmigung)
    monkeypatch.setattr(protocol_publication, "publish", lambda protocol, **_: None)
    monkeypatch.setattr(protocol_publication, "withdraw", lambda protocol: True)
    w = welt(status="draft", protocol_approval_mode="direct")
    sitzung = str(w.sitzung.pk)
    eintrag = {"agenda_item": str(w.top.pk), "vote_result": "rejected", "votes_yes": 1, "votes_no": 2}
    for _ in range(2):
        antwort = api(w.protokollant, w.tenant, n.BEARBEITEN, {"meeting": sitzung, "items": [eintrag]})
        assert antwort.status_code == 201, antwort.content
    assert beschlossen == ["rejected"]  # nur beim Wechsel des Ergebnisses

    assert api(w.protokollant, w.tenant, n.ZUR_PRUEFUNG, {"meeting": sitzung}).status_code == 201
    for befehl in (n.VEROEFFENTLICHEN, n.ZURUECKNEHMEN, n.VEROEFFENTLICHEN):
        antwort = api(w.genehmiger, w.tenant, befehl, {"meeting": sitzung})
        assert antwort.status_code == 201, antwort.content
    assert genehmigt == ["published"]


def test_ablage_ausgangsstand_unter_der_sperre_des_schritts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Gelesen „Entwurf“, gespeichert inzwischen „in Prüfung“: Die erste Veröffentlichung gibt trotzdem frei."""
    from apps.session.ablage import uebergabe

    genehmigt: list[str] = []

    def bei_genehmigung(protocol: Any, **_: Any) -> list[Any]:
        genehmigt.append(protocol.status)
        return []

    monkeypatch.setattr(uebergabe, "niederschrift_genehmigt", bei_genehmigung)
    monkeypatch.setattr(protocol_publication, "publish", lambda protocol, **_: None)
    w = welt(status="review", protocol_approval_mode="direct")
    original = n._niederschrift

    def vorher_gelesen(sitzung: Any) -> Any:
        protokoll = original(sitzung)
        protokoll.status = "draft"  # Stand vor einem gleichzeitigen „Zur Prüfung“
        return protokoll

    monkeypatch.setattr(n, "_niederschrift", vorher_gelesen)
    antwort = api(w.genehmiger, w.tenant, n.VEROEFFENTLICHEN, {"meeting": str(w.sitzung.pk)})
    assert antwort.status_code == 201, antwort.content
    assert genehmigt == ["published"]
