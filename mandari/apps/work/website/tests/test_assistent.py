# SPDX-License-Identifier: AGPL-3.0-or-later
"""
KI-Assistent der Website (Issue #1961): Werkzeuge nur bis zur Stufe der Person, Entwürfe führt er aus, was online
wirkt, wird ein Vorschlag, den eine Person mit Recht zum Veröffentlichen bestätigt; Verlauf signiert und gebunden.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from apps.work.website import assistent, beschreibung
from apps.work.website.beschreibung import Beschreibung, Operation
from apps.work.website.verbindung import WebsiteClient, WebsiteError
from insight_ai.providers.base import ToolCall, ToolChatResponse

from . import fake

pytestmark = pytest.mark.django_db


def _lauf(website: Any, membership: Any, stufe: str = "publish") -> assistent.Lauf:
    client = WebsiteClient.fuer(website)
    b = beschreibung.laden(website, client)
    _tools, einordnungen = assistent.werkzeuge_fuer(client.mcp_werkzeuge(), b, stufe)
    return assistent.Lauf(
        website=website, membership=membership, client=client, beschreibung=b, einordnungen=einordnungen
    )


def test_stufe_der_person(org: Any, admin: Any, personal: Any, make_member: Any) -> None:
    assert assistent.stufe_der_person(admin) == "publish"
    assert assistent.stufe_der_person(personal) == "publish"
    assert assistent.stufe_der_person(make_member(org, ["website.view", "website.edit"])) == "draft"
    assert assistent.stufe_der_person(make_member(org, ["website.view"])) == "read"
    assert assistent.stufe_der_person(make_member(org, ["dashboard.view"])) == ""


def test_werkzeuge_nach_stufe(website: Any) -> None:
    client = WebsiteClient.fuer(website)
    b = beschreibung.laden(website, client)
    werkzeuge = client.mcp_werkzeuge()
    entwerfen, _ = assistent.werkzeuge_fuer(werkzeuge, b, "draft")
    namen = {t["function"]["name"] for t in entwerfen}
    assert {"posts_create_draft", "posts_update_draft", "events_update", "posts_list"} <= namen
    assert "posts_publish" not in namen and "media_upload" not in namen
    alle, _ = assistent.werkzeuge_fuer(werkzeuge, b, "publish")
    veroeffentlichen = next(t for t in alle if t["function"]["name"] == "posts_publish")
    assert "Vorschlag" in veroeffentlichen["function"]["description"]
    # idempotency_key setzt mandari, nie das Modell
    assert all("idempotency_key" not in t["function"]["parameters"]["properties"] for t in alle)


def test_entwurf_wird_ausgefuehrt(website: Any, personal: Any, seite: fake.FakeWebsite) -> None:
    lauf = _lauf(website, personal)
    ergebnis = json.loads(
        lauf.ausfuehren("posts_create_draft", json.dumps({"title": "Vom Assistenten", "idempotency_key": "vom-modell"}))
    )
    assert ergebnis["title"] == "Vom Assistenten" and ergebnis["status"] == "draft"
    anfrage = [a for a in seite.anfragen if a.url.path == "/-/mcp/"][-1]
    argumente = json.loads(anfrage.content)["params"]["arguments"]
    assert argumente["idempotency_key"].startswith(f"mandari:{website.pk}:ki:")
    assert lauf.schritte == ["Beiträge: Entwurf angelegt – Vom Assistenten"]


def test_versionierte_aenderung_wird_ausgefuehrt(website: Any, personal: Any, seite: fake.FakeWebsite) -> None:
    lauf = _lauf(website, personal)
    lauf.ausfuehren("posts_update_draft", {"id": 1, "title": "Neue Fassung"})
    assert seite.eintrag("posts", 1)["title"] == "Neue Fassung"
    assert seite.eintrag("posts", 1)["has_unpublished_changes"]
    assert not lauf.vorschlaege


def test_veroeffentlichen_wird_vorschlag(website: Any, personal: Any, seite: fake.FakeWebsite) -> None:
    lauf = _lauf(website, personal)
    text = lauf.ausfuehren("posts_publish", {"id": 2})
    assert "Noch nicht ausgeführt" in text
    assert seite.eintrag("posts", 2)["status"] == "draft"
    (vorschlag,) = lauf.vorschlaege
    assert vorschlag.titel == "Beiträge: „Radwege am Ring“ veröffentlichen"
    assert vorschlag.argumente["if_match"] == seite.eintrag("posts", 2)["etag"]


def test_live_aenderung_ohne_versionen_wird_vorschlag(website: Any, personal: Any, seite: fake.FakeWebsite) -> None:
    lauf = _lauf(website, personal)
    lauf.ausfuehren("events_update", {"id": 10, "title": "Ratssitzung (verlegt)"})
    assert seite.eintrag("events", 10)["title"] == "Ratssitzung"
    assert lauf.vorschlaege[0].aktion == "update"


def test_ohne_veroeffentlichungsrecht_kein_vorschlag(
    org: Any, website: Any, make_member: Any, seite: fake.FakeWebsite
) -> None:
    redaktion = make_member(org, ["website.view", "website.edit"])
    lauf = _lauf(website, redaktion, stufe="draft")
    assert "Unbekanntes Werkzeug" in lauf.ausfuehren("posts_publish", {"id": 2})
    text = lauf.ausfuehren("events_update", {"id": 10, "title": "x"})
    assert "Recht zum Veröffentlichen" in text and not lauf.vorschlaege


def test_vorschlag_bestaetigen(website: Any, personal: Any, seite: fake.FakeWebsite) -> None:
    lauf = _lauf(website, personal)
    lauf.ausfuehren("posts_publish", {"id": 2})
    kennung = lauf.vorschlaege[0].kennung
    assert assistent.vorschlag_ausfuehren(website, personal, kennung).startswith("Erledigt")
    assert seite.eintrag("posts", 2)["status"] == "published"
    # einmalig
    assert assistent.vorschlag_ausfuehren(website, personal, kennung) == assistent.VORSCHLAG_UNBEKANNT


def test_vorschlag_gehoert_der_person(
    org: Any, website: Any, personal: Any, make_member: Any, seite: fake.FakeWebsite
) -> None:
    lauf = _lauf(website, personal)
    lauf.ausfuehren("posts_publish", {"id": 2})
    andere = make_member(org, ["website.view", "website.edit", "website.publish"])
    assert assistent.vorschlag_ausfuehren(website, andere, lauf.vorschlaege[0].kennung) == assistent.VORSCHLAG_UNBEKANNT
    with pytest.raises(PermissionError):
        assistent.vorschlag_ausfuehren(
            website, make_member(org, ["website.view", "website.edit"]), lauf.vorschlaege[0].kennung
        )
    assert seite.eintrag("posts", 2)["status"] == "draft"


@pytest.mark.parametrize(
    ("methode", "aktion", "angegeben", "erwartet"),
    [
        ("GET", "list", "read", "read"),
        ("GET", "get", "publish", "publish"),
        ("POST", "create", "read", "draft"),
        ("PATCH", "update", "read", "draft"),
        ("POST", "duplicate", "draft", "publish"),
        ("POST", "publish", "read", "publish"),
    ],
)
def test_stufe_der_website_gilt_nur_nach_oben(methode: str, aktion: str, angegeben: str, erwartet: str) -> None:
    op = Operation(methode=methode, pfad="/posts", bereich="posts", aktion=aktion, stufe=angegeben, werkzeug="w")
    b = Beschreibung(titel="", bereiche={}, werkzeuge={"w": op})
    assert assistent.einordnen({"name": "w"}, b).stufe == erwartet


def test_werkzeug_ohne_operation_ist_vorschlag() -> None:
    b = Beschreibung(titel="", bereiche={}, werkzeuge={})
    einordnung = assistent.einordnen({"name": "x", "annotations": {"readOnlyHint": True}}, b)
    assert einordnung.stufe == "publish" and einordnung.operation is None


def test_online_setzen_wird_vorschlag(website: Any, personal: Any, seite: fake.FakeWebsite) -> None:
    lauf = _lauf(website, personal)
    text = lauf.ausfuehren("posts_create_draft", {"title": "Gleich online", "status": "published"})
    assert "Noch nicht ausgeführt" in text and lauf.vorschlaege
    assert all(e["title"] != "Gleich online" for e in seite.eintraege["posts"].values())


def test_vorschlag_zeigt_neue_werte(website: Any, personal: Any, seite: fake.FakeWebsite) -> None:
    lauf = _lauf(website, personal)
    lauf.ausfuehren("events_update", {"id": 10, "title": "Ratssitzung (verlegt)"})
    (vorschlag,) = lauf.vorschlaege
    assert vorschlag.aenderungen == [("Titel", "Ratssitzung (verlegt)", "")]
    gemerkt = assistent.vorschlag_holen(personal, website, vorschlag.kennung)
    assert gemerkt is not None and gemerkt.aenderungen == vorschlag.aenderungen


def test_vorschlag_zeigt_html_vollstaendig(website: Any, personal: Any, seite: fake.FakeWebsite) -> None:
    lauf = _lauf(website, personal)
    text = '<p>Mehr unter <a href="https://beispiel.example/ziel">diesem Link</a></p>'
    lauf.ausfuehren("events_update", {"id": 10, "description": text, "language": "de"})
    (vorschlag,) = lauf.vorschlaege
    assert ("Beschreibung", "Mehr unter diesem Link", text) in vorschlag.aenderungen
    assert ("Sprachfassung", "de", "") in vorschlag.aenderungen


def test_zu_langer_wert_wird_kein_vorschlag(website: Any, personal: Any, seite: fake.FakeWebsite) -> None:
    # Bestätigt wird nur, was die Person vollständig sehen kann
    lauf = _lauf(website, personal)
    text = "<p>" + "x" * beschreibung.MAX_VOLLTEXT + "</p>"
    antwort = json.loads(lauf.ausfuehren("events_update", {"id": 10, "description": text}))
    assert antwort == {"fehler": assistent.ZU_LANG_FUER_VORSCHLAG} and not lauf.vorschlaege
    assert "50.000 Zeichen" in assistent.ZU_LANG_FUER_VORSCHLAG


def test_vorschlag_gilt_nur_fuer_seine_verbindung(website: Any, personal: Any, seite: fake.FakeWebsite) -> None:
    lauf = _lauf(website, personal)
    lauf.ausfuehren("posts_publish", {"id": 2})
    website.connected_at = timezone.now() + timedelta(seconds=1)
    website.save()
    kennung = lauf.vorschlaege[0].kennung
    assert assistent.vorschlag_ausfuehren(website, personal, kennung) == assistent.VORSCHLAG_ALTE_VERBINDUNG
    assert seite.eintrag("posts", 2)["status"] == "draft"
    assert assistent.vorschlag_holen(personal, website, kennung) is None


class Unterbrochen:
    """Client, dessen Aufruf ohne Antwort endet (Ausgang offen)."""

    def mcp_aufrufen(self, name: str, argumente: Any) -> dict[str, Any]:
        raise WebsiteError("nicht_erreichbar")


def test_vorschlag_bleibt_bei_unklarem_ausgang(website: Any, personal: Any, seite: fake.FakeWebsite) -> None:
    lauf = _lauf(website, personal)
    lauf.ausfuehren("posts_publish", {"id": 2})
    kennung = lauf.vorschlaege[0].kennung
    meldung = assistent.vorschlag_ausfuehren(website, personal, kennung, client=Unterbrochen())  # type: ignore[arg-type]
    assert assistent.VORSCHLAG_OFFEN in meldung
    assert assistent.vorschlag_holen(personal, website, kennung) is not None
    assert assistent.vorschlag_ausfuehren(website, personal, kennung).startswith("Erledigt")
    assert seite.eintrag("posts", 2)["status"] == "published"


def test_vorschlag_nur_einmal_zugleich(website: Any, personal: Any, seite: fake.FakeWebsite) -> None:
    lauf = _lauf(website, personal)
    lauf.ausfuehren("posts_publish", {"id": 2})
    kennung = lauf.vorschlaege[0].kennung
    cache.add(assistent._vorschlag_schluessel(personal, website, kennung) + ":laeuft", 1, 60)
    assert assistent.vorschlag_ausfuehren(website, personal, kennung) == assistent.VORSCHLAG_LAEUFT
    assert seite.eintrag("posts", 2)["status"] == "draft"


def test_hoechstens_zehn_offene_vorschlaege(website: Any, personal: Any, seite: fake.FakeWebsite) -> None:
    lauf = _lauf(website, personal)
    lauf.bereits_offen = assistent.MAX_OFFEN - 1
    assert "Noch nicht ausgeführt" in lauf.ausfuehren("posts_publish", {"id": 2})
    assert assistent.ZU_VIELE_VORSCHLAEGE in json.loads(lauf.ausfuehren("posts_unpublish", {"id": 1}))["fehler"]
    assert len(lauf.vorschlaege) == 1


def test_offene_vorschlaege_bleiben_im_chat(website: Any, personal: Any, seite: fake.FakeWebsite) -> None:
    lauf = _lauf(website, personal)
    lauf.ausfuehren("posts_publish", {"id": 2})
    kennung = lauf.vorschlaege[0].kennung
    ergebnis = assistent.beantworten(website, personal, "", offen=[kennung, "unbekannt"])
    assert [v.kennung for v in ergebnis.vorschlaege] == [kennung]
    assistent.vorschlag_verwerfen(personal, website, kennung)
    assert assistent.beantworten(website, personal, "", offen=[kennung]).vorschlaege == []


def test_verlauf_gebunden(org: Any, website: Any, personal: Any, make_member: Any) -> None:
    signiert = assistent.verlauf_signieren(personal, website, [{"role": "user", "content": "Hallo"}])
    assert assistent.verlauf_lesen(personal, website, signiert) == [{"role": "user", "content": "Hallo"}]
    assert assistent.verlauf_lesen(make_member(org, ["website.view"]), website, signiert) is None
    assert assistent.verlauf_lesen(personal, website, "kaputt") is None


class Anbieter:
    """Modell mit festem Ablauf: Entwurf anlegen, veröffentlichen (wird Vorschlag), antworten."""

    def __init__(self, endpunkt: object) -> None:
        self.runde = 0

    def chat_with_tools(
        self, messages: list[dict[str, Any]], tools: Any = None, tool_choice: Any = None, **_: Any
    ) -> ToolChatResponse:
        werkzeuge = sum(1 for m in messages if m.get("role") == "tool")
        if werkzeuge == 0:
            aufruf = ToolCall(id="a", name="posts_create_draft", arguments=json.dumps({"title": "Ratssitzung kompakt"}))
        elif werkzeuge == 1:
            aufruf = ToolCall(id="b", name="posts_publish", arguments=json.dumps({"id": 1001}))
        else:
            return ToolChatResponse("Entwurf angelegt, Veröffentlichen vorgeschlagen.", "test", 10, 5, 15)
        nachricht = {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": aufruf.id, "type": "function", "function": {"name": aufruf.name, "arguments": aufruf.arguments}}
            ],
        }
        return ToolChatResponse("", "test", 10, 5, 15, [aufruf], nachricht)


@pytest.fixture
def mit_ki(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    from apps.work.motions.services import MotionAIService
    from apps.work.ris import fragen

    gebucht: list[tuple[Any, ...]] = []
    monkeypatch.setattr(assistent, "_endpunkt", lambda organisation: object())
    monkeypatch.setattr(assistent, "anbieter", Anbieter)
    monkeypatch.setattr(MotionAIService, "kontingent_reservieren", lambda self, tokens, endpunkt: (True, ""))
    monkeypatch.setattr(fragen, "verbrauch_buchen", lambda *argumente: gebucht.append(argumente))
    return gebucht


def test_beantworten(website: Any, personal: Any, seite: fake.FakeWebsite, mit_ki: list[tuple[Any, ...]]) -> None:
    ergebnis = assistent.beantworten(website, personal, "Lege einen Beitrag zur Ratssitzung an und veröffentliche ihn.")
    assert ergebnis.antwort == "Entwurf angelegt, Veröffentlichen vorgeschlagen."
    assert ergebnis.schritte[0] == "Beiträge: Entwurf angelegt – Ratssitzung kompakt"
    assert len(ergebnis.vorschlaege) == 1
    assert seite.eintrag("posts", 1001)["status"] == "draft"
    assert [n["role"] for n in ergebnis.nachrichten] == ["user", "assistant"]
    assert mit_ki[0][1:] == (45, 30, 15)
    # Der Verlauf geht in die nächste Nachricht mit
    assert assistent.verlauf_lesen(personal, website, ergebnis.verlauf) == ergebnis.nachrichten


def test_ohne_ki_endpunkt(website: Any, personal: Any) -> None:
    ergebnis = assistent.beantworten(website, personal, "Hallo")
    assert ergebnis.hinweis == assistent.KEIN_ZUGANG


def test_leere_und_zu_lange_nachricht(website: Any, personal: Any, mit_ki: Any) -> None:
    assert assistent.beantworten(website, personal, "  ").hinweis == assistent.LEER
    assert assistent.beantworten(website, personal, "x" * 2001).hinweis == assistent.ZU_LANG


def test_chat_in_der_uebersicht(
    org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any, mit_ki: Any
) -> None:
    client = client_for(personal.user)
    url = reverse("work:website_uebersicht", kwargs={"org_slug": org.slug, "website_id": website.pk})
    assert "KI-Assistent" in client.get(url).content.decode()
    assistent_url = reverse("work:website_assistent", kwargs={"org_slug": org.slug, "website_id": website.pk})
    antwort = client.post(assistent_url, {"nachricht": "Beitrag anlegen"}, headers={"HX-Request": "true"})
    inhalt = antwort.content.decode()
    assert antwort.status_code == 200 and "<html" not in inhalt
    assert "Entwurf angelegt, Veröffentlichen vorgeschlagen." in inhalt
    assert "Bestätigen" in inhalt
    kennung = inhalt.split("/vorschlag/")[1].split("/")[0]
    vorschlag_url = reverse(
        "work:website_vorschlag", kwargs={"org_slug": org.slug, "website_id": website.pk, "kennung": kennung}
    )
    bestaetigt = client.post(vorschlag_url, {"aktion": "ausfuehren"}, headers={"HX-Request": "true"})
    assert "Erledigt" in bestaetigt.content.decode()
    assert seite.eintrag("posts", 1001)["status"] == "published"


def test_chat_ohne_javascript(org: Any, website: Any, personal: Any, client_for: Any, mit_ki: Any) -> None:
    url = reverse("work:website_assistent", kwargs={"org_slug": org.slug, "website_id": website.pk})
    antwort = client_for(personal.user).post(url, {"nachricht": "Beitrag anlegen"})
    inhalt = antwort.content.decode()
    assert antwort.status_code == 200 and "<html" in inhalt and "Bereiche" in inhalt
    assert "Entwurf angelegt, Veröffentlichen vorgeschlagen." in inhalt


def test_offener_vorschlag_ohne_javascript(
    org: Any,
    website: Any,
    personal: Any,
    seite: fake.FakeWebsite,
    client_for: Any,
    mit_ki: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Bleibt der Ausgang offen, steht der Vorschlag nach der Weiterleitung wieder zum Bestätigen da
    lauf = _lauf(website, personal)
    lauf.ausfuehren("posts_publish", {"id": 2})
    kennung = lauf.vorschlaege[0].kennung

    def unterbrochen(self: Any, name: str, argumente: Any) -> dict[str, Any]:
        raise WebsiteError("nicht_erreichbar")

    monkeypatch.setattr(WebsiteClient, "mcp_aufrufen", unterbrochen)
    client = client_for(personal.user)
    url = reverse("work:website_vorschlag", kwargs={"org_slug": org.slug, "website_id": website.pk, "kennung": kennung})
    antwort = client.post(url, {"aktion": "ausfuehren"})
    assert antwort.status_code == 302 and antwort["Location"].endswith(f"?vorschlag={kennung}")
    inhalt = client.get(antwort["Location"]).content.decode()
    assert f"/vorschlag/{kennung}/" in inhalt


def test_chat_nur_mit_bearbeitungsrecht(org: Any, website: Any, make_member: Any, client_for: Any, mit_ki: Any) -> None:
    leser = make_member(org, ["website.view"])
    client = client_for(leser.user)
    assert (
        "KI-Assistent"
        not in client.get(
            reverse("work:website_uebersicht", kwargs={"org_slug": org.slug, "website_id": website.pk})
        ).content.decode()
    )
    url = reverse("work:website_assistent", kwargs={"org_slug": org.slug, "website_id": website.pk})
    assert client.post(url, {"nachricht": "x"}).status_code == 403
