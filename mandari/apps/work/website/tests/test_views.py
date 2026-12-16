# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Seiten der Website-Verwaltung (Issue #1961): Rechte, Navigation, Listen, Formulare (anlegen, ändern mit If-Match,
Konflikt), Aktionen (veröffentlichen, planen), Hochladen, Störungen und die Verbindung.
"""

from __future__ import annotations

import html
import json
import re
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils.html import escape

from apps.work.faction.models import FactionAuditLog
from apps.work.website import formulare, views
from apps.work.website.beschreibung import Operation
from apps.work.website.models import Website

from . import fake
from .conftest import PERSONAL

pytestmark = pytest.mark.django_db


def _url(name: str, org: Any, **kwargs: Any) -> str:
    return reverse(f"work:{name}", kwargs={"org_slug": org.slug, **kwargs})


def _w(name: str, org: Any, website: Any, **kwargs: Any) -> str:
    return _url(name, org, website_id=website.pk, **kwargs)


def _anfragen(seite: fake.FakeWebsite, methode: str, pfad: str) -> list[Any]:
    return [a for a in seite.anfragen if a.method == methode and a.url.path == f"/-/api/v2{pfad}"]


def _verborgen(inhalt: str, name: str) -> str:
    """Wert eines versteckten Felds im Formular."""
    treffer = re.search(rf'name="{name}" value="([^"]*)"', inhalt)
    assert treffer, name
    return html.unescape(treffer.group(1))


def _aendern(seite: fake.FakeWebsite, bereich: str, kennung: int, **felder: Any) -> None:
    """Eintrag auf der Website ändern, als hätte es jemand anderes getan (neuer ``etag``)."""
    seite.eintrag(bereich, kennung).update(felder)
    seite._stempeln(bereich, seite.eintrag(bereich, kennung))


# -- Rechte und Navigation -----------------------------------------------------------------------------------------


def test_ohne_recht_keine_seite(org: Any, website: Any, make_member: Any, client_for: Any) -> None:
    mitglied = make_member(org, ["dashboard.view"])
    client = client_for(mitglied.user)
    for url in (
        _url("website", org),
        _w("website_uebersicht", org, website),
        _w("website_bereich", org, website, bereich="posts"),
    ):
        assert client.get(url).status_code == 403
    antwort = client.get(_url("dashboard", org))
    assert _url("website", org) not in antwort.content.decode()


def test_menue_mit_recht(org: Any, website: Any, personal: Any, client_for: Any) -> None:
    antwort = client_for(personal.user).get(_w("website_uebersicht", org, website))
    assert antwort.status_code == 200
    inhalt = antwort.content.decode()
    assert f'href="{_url("website", org)}"' in inhalt
    assert "Beiträge" in inhalt and "Termine" in inhalt
    # Verbindung nur für die Verwaltung
    assert _w("website_verbindung", org, website) not in inhalt


def test_bisherige_leiste(org: Any, website: Any, personal: Any, client_for: Any) -> None:
    org.work_new_design = False
    org.save(update_fields=["work_new_design"])
    antwort = client_for(personal.user).get(_w("website_uebersicht", org, website))
    assert antwort.status_code == 200
    assert f'href="{_url("website", org)}"' in antwort.content.decode()


def test_start_leitet_zur_einzigen_website(org: Any, website: Any, personal: Any, client_for: Any) -> None:
    antwort = client_for(personal.user).get(_url("website", org))
    assert antwort.status_code == 302 and antwort["Location"] == _w("website_uebersicht", org, website)


def test_start_ohne_website(org: Any, admin: Any, personal: Any, client_for: Any) -> None:
    inhalt = client_for(personal.user).get(_url("website", org)).content.decode()
    assert "Noch ist keine Website verbunden" in inhalt
    assert _url("website_verbinden", org) not in inhalt
    assert _url("website_verbinden", org) in client_for(admin.user).get(_url("website", org)).content.decode()


def test_fremde_website(org: Any, website: Any, make_member: Any, client_for: Any) -> None:
    from apps.common.tests import factories

    andere = factories.OrganizationFactory(name="Andere Fraktion", slug="andere-fraktion")  # type: ignore[no-untyped-call]
    fremd = make_member(andere, PERSONAL)
    antwort = client_for(fremd.user).get(_url("website_uebersicht", andere, website_id=website.pk))
    assert antwort.status_code == 404


# -- Verbinden und Verbindung --------------------------------------------------------------------------------------


def test_verbinden(org: Any, admin: Any, seite: fake.FakeWebsite, client_for: Any) -> None:
    client = client_for(admin.user)
    assert client.get(_url("website_verbinden", org)).status_code == 200
    antwort = client.post(_url("website_verbinden", org), {"address": fake.DOMAIN, "key": fake.SCHLUESSEL})
    website = Website.objects.get(organization=org)
    assert antwort.status_code == 302 and antwort["Location"] == _w("website_uebersicht", org, website)


def test_verbinden_mit_falschem_schluessel(org: Any, admin: Any, seite: fake.FakeWebsite, client_for: Any) -> None:
    antwort = client_for(admin.user).post(
        _url("website_verbinden", org), {"address": fake.DOMAIN, "key": "vapi_Falsch0123456789abcdef"}
    )
    assert antwort.status_code == 422
    inhalt = antwort.content.decode()
    assert "Die Website hat den Schlüssel abgelehnt" in inhalt
    assert "vapi_Falsch" not in inhalt  # das Schlüsselfeld zeigt nie einen Wert
    assert 'value="fraktion.example"' in inhalt


def test_personal_verbindet_nicht(org: Any, personal: Any, client_for: Any) -> None:
    assert client_for(personal.user).get(_url("website_verbinden", org)).status_code == 403


def test_verbindung_zeigt_nie_den_schluessel(org: Any, website: Any, admin: Any, client_for: Any) -> None:
    inhalt = client_for(admin.user).get(_w("website_verbindung", org, website)).content.decode()
    assert "vapi_Test" in inhalt and fake.SCHLUESSEL not in inhalt
    assert "Beiträge" in inhalt and "veröffentlichen" in inhalt


def test_trennen(org: Any, website: Any, admin: Any, client_for: Any) -> None:
    antwort = client_for(admin.user).post(_w("website_verbindung", org, website), {"aktion": "trennen"})
    assert antwort.status_code == 302 and antwort["Location"] == _url("website", org)
    assert not Website.objects.exists()


def test_pruefen(org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any) -> None:
    seite.stufen["events"] = "read"
    antwort = client_for(personal.user).post(_w("website_pruefen", org, website))
    assert antwort.status_code == 302
    website.refresh_from_db()
    assert website.stufe("events") == "read"


# -- Listen ----------------------------------------------------------------------------------------------------------


def test_liste_mit_stand(org: Any, website: Any, personal: Any, client_for: Any) -> None:
    inhalt = client_for(personal.user).get(_w("website_bereich", org, website, bereich="posts")).content.decode()
    assert "Haushalt 2027: Unsere Anträge" in inhalt and "Radwege am Ring" in inhalt
    assert "online" in inhalt and "Entwurf" in inhalt
    assert _w("website_neu", org, website, bereich="posts") in inhalt


def test_liste_filtert_nach_stand(
    org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any
) -> None:
    inhalt = (
        client_for(personal.user)
        .get(_w("website_bereich", org, website, bereich="posts"), {"status": "draft"})
        .content.decode()
    )
    assert "Radwege am Ring" in inhalt and "Haushalt 2027" not in inhalt
    assert _anfragen(seite, "GET", "/posts")[-1].url.params["status"] == "draft"


def test_liste_ohne_entwurfsrecht_ohne_knopf(org: Any, website: Any, make_member: Any, client_for: Any) -> None:
    leser = make_member(org, ["website.view"])
    inhalt = client_for(leser.user).get(_w("website_bereich", org, website, bereich="posts")).content.decode()
    assert _w("website_neu", org, website, bereich="posts") not in inhalt


def test_einstellungen_als_angaben(org: Any, website: Any, personal: Any, client_for: Any) -> None:
    inhalt = client_for(personal.user).get(_w("website_bereich", org, website, bereich="settings")).content.decode()
    assert "Fraktion im Rat" in inhalt


def test_bereich_ohne_lesestufe(
    org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any
) -> None:
    website.angaben = {**website.angaben, "scopes": [{"area": "posts", "level": "read"}]}
    website.save()
    client = client_for(personal.user)
    assert client.get(_w("website_bereich", org, website, bereich="events")).status_code == 404
    assert client.get(_w("website_bereich", org, website, bereich="unbekannt")).status_code == 404


def test_stoerung(org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any) -> None:
    seite.ausfall = True
    antwort = client_for(personal.user).get(_w("website_bereich", org, website, bereich="posts"))
    assert antwort.status_code == 503
    assert "Die Website ist gerade nicht erreichbar" in antwort.content.decode()


# -- Anlegen ---------------------------------------------------------------------------------------------------------


def test_neuer_entwurf(org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any) -> None:
    client = client_for(personal.user)
    formular = client.get(_w("website_neu", org, website, bereich="posts"))
    assert formular.status_code == 200
    inhalt = formular.content.decode()
    assert 'name="title"' in inhalt and 'data-website-html="1"' in inhalt and "Gruppenfoto" in inhalt
    antwort = client.post(
        _w("website_neu", org, website, bereich="posts"),
        {
            "title": "Neuer Beitrag",
            "content": "<p>Text</p>",
            "categories": ["verkehr"],
            "image_id": "100",
            "idempotency_key": "3f2b8c1e-7d4a-4c6b-9e1f-0a2b3c4d5e6f",
        },
    )
    assert antwort.status_code == 302
    anfrage = _anfragen(seite, "POST", "/posts")[-1]
    assert (
        anfrage.headers["Idempotency-Key"] == f"mandari:{website.pk}:posts:anlegen:3f2b8c1e-7d4a-4c6b-9e1f-0a2b3c4d5e6f"
    )
    assert json.loads(anfrage.content) == {
        "title": "Neuer Beitrag",
        "content": "<p>Text</p>",
        "categories": ["verkehr"],
        "image_id": 100,
    }
    neu = max(seite.eintraege["posts"])
    assert antwort["Location"] == _w("website_eintrag", org, website, bereich="posts", kennung=neu)
    protokoll = FactionAuditLog.objects.get(organization=org, object_id=website.pk)
    assert protokoll.changes["website"] == {"vorgang": "create", "bereich": "posts", "eintrag": str(neu), "ki": False}


def test_feldfehler_der_website(org: Any, website: Any, personal: Any, client_for: Any) -> None:
    antwort = client_for(personal.user).post(
        _w("website_neu", org, website, bereich="posts"), {"title": "Komm", "content": "<p>Jetzt Mitglied werden</p>"}
    )
    assert antwort.status_code == 422
    assert "Aufrufe zum Beitritt sind nicht erlaubt." in antwort.content.decode()


def test_hochladen(org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any) -> None:
    datei = SimpleUploadedFile("plakat.pdf", b"%PDF-1.4 test", content_type="application/pdf")
    antwort = client_for(personal.user).post(
        _w("website_neu", org, website, bereich="media"), {"file": datei, "alt": ""}
    )
    assert antwort.status_code == 302
    assert any(m["filename"] == "plakat.pdf" for m in seite.eintraege["media"].values())
    assert "multipart/form-data" in _anfragen(seite, "POST", "/media")[-1].headers["Content-Type"]


def test_zu_grosse_datei(
    org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(formulare, "MAX_DATEI", 4)
    datei = SimpleUploadedFile("gross.pdf", b"%PDF-1.4 test", content_type="application/pdf")
    antwort = client_for(personal.user).post(_w("website_neu", org, website, bereich="media"), {"file": datei})
    assert antwort.status_code == 422
    assert not _anfragen(seite, "POST", "/media")


def test_dateityp_geprueft(org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any) -> None:
    datei = SimpleUploadedFile("werkzeug.exe", b"MZ", content_type="application/octet-stream")
    antwort = client_for(personal.user).post(_w("website_neu", org, website, bereich="media"), {"file": datei})
    assert antwort.status_code == 422
    assert "nicht erlaubt" in antwort.content.decode()
    assert not _anfragen(seite, "POST", "/media")


# -- Ändern ----------------------------------------------------------------------------------------------------------


def test_aendern_mit_if_match(org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any) -> None:
    client = client_for(personal.user)
    url = _w("website_eintrag", org, website, bereich="posts", kennung=2)
    etag = seite.eintrag("posts", 2)["etag"]
    inhalt = client.get(url).content.decode()
    assert 'value="Radwege am Ring"' in inhalt and "Vorschau" in inhalt
    antwort = client.post(
        url, {"etag": etag, "title": "Radwege am Ring – ergänzt", "teaser": "", "content": "<p>Entwurf</p>"}
    )
    assert antwort.status_code == 302
    anfrage = _anfragen(seite, "PATCH", "/posts/2")[-1]
    assert anfrage.headers["If-Match"] == etag
    assert json.loads(anfrage.content) == {"title": "Radwege am Ring – ergänzt"}


def test_nichts_geaendert(org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any) -> None:
    url = _w("website_eintrag", org, website, bereich="posts", kennung=2)
    etag = seite.eintrag("posts", 2)["etag"]
    antwort = client_for(personal.user).post(
        url, {"etag": etag, "title": "Radwege am Ring", "content": "<p>Entwurf</p>"}
    )
    assert antwort.status_code == 302
    assert not _anfragen(seite, "PATCH", "/posts/2")


def test_konflikt_fuehrt_zusammen(
    org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any
) -> None:
    client = client_for(personal.user)
    url = _w("website_eintrag", org, website, bereich="posts", kennung=2)
    gezeigt = client.get(url).content.decode()
    _aendern(seite, "posts", 2, teaser="Inzwischen geändert")
    eingabe = {"title": "Meine Fassung", "teaser": "", "content": "<p>Entwurf</p>"}
    antwort = client.post(url, {"etag": _verborgen(gezeigt, "etag"), "basis": _verborgen(gezeigt, "basis"), **eingabe})
    assert antwort.status_code == 409
    inhalt = antwort.content.decode()
    assert "Ihre Änderungen stehen im Formular" in inhalt and "Auch auf der Website geändert" not in inhalt
    assert "wahl__" not in inhalt
    # eigene Änderung bleibt, das unberührte Feld zeigt den neuen Stand
    assert 'value="Meine Fassung"' in inhalt and "Inzwischen geändert" in inhalt
    assert _verborgen(inhalt, "etag") == seite.eintrag("posts", 2)["etag"]
    assert not _anfragen(seite, "PATCH", "/posts/2")
    # Erneut speichern schickt nur die eigene Änderung; die fremde bleibt
    erneut = {**eingabe, "teaser": "Inzwischen geändert"}
    antwort = client.post(url, {"etag": _verborgen(inhalt, "etag"), "basis": _verborgen(inhalt, "basis"), **erneut})
    assert antwort.status_code == 302
    assert json.loads(_anfragen(seite, "PATCH", "/posts/2")[-1].content) == {"title": "Meine Fassung"}
    assert seite.eintrag("posts", 2)["teaser"] == "Inzwischen geändert"


@pytest.mark.parametrize(("wahl", "erwartet"), [("eigene", {"teaser": "Meine Einleitung"}), ("website", None)])
def test_konflikt_im_selben_feld_verlangt_wahl(
    org: Any,
    website: Any,
    personal: Any,
    seite: fake.FakeWebsite,
    client_for: Any,
    wahl: str,
    erwartet: dict[str, str] | None,
) -> None:
    client = client_for(personal.user)
    url = _w("website_eintrag", org, website, bereich="posts", kennung=2)
    gezeigt = client.get(url).content.decode()
    _aendern(seite, "posts", 2, teaser="Fassung der Website")
    eingabe = {"title": "Radwege am Ring", "teaser": "Meine Einleitung", "content": "<p>Entwurf</p>"}
    antwort = client.post(url, {"etag": _verborgen(gezeigt, "etag"), "basis": _verborgen(gezeigt, "basis"), **eingabe})
    assert antwort.status_code == 409
    inhalt = antwort.content.decode()
    # beide Fassungen sichtbar, die Wahl ist Pflicht
    assert "Auch auf der Website geändert: Einleitung" in inhalt and "Meine Einleitung" in inhalt
    assert "Auf der Website steht jetzt: Fassung der Website" in inhalt and 'name="wahl__teaser"' in inhalt
    zusammen = {"etag": _verborgen(inhalt, "etag"), "basis": _verborgen(inhalt, "basis"), **eingabe}
    ohne_wahl = client.post(url, zusammen)
    assert ohne_wahl.status_code == 422 and "Bitte wählen, welche Fassung gilt." in ohne_wahl.content.decode()
    assert not _anfragen(seite, "PATCH", "/posts/2")
    assert client.post(url, {**zusammen, "wahl__teaser": wahl}).status_code == 302
    gesendet = _anfragen(seite, "PATCH", "/posts/2")
    if erwartet is None:
        assert not gesendet and seite.eintrag("posts", 2)["teaser"] == "Fassung der Website"
    else:
        assert json.loads(gesendet[-1].content) == erwartet


def test_konflikt_zeigt_ganze_fassung_der_website(
    org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any
) -> None:
    # Die Änderung der Website liegt hinter 60.000 Zeichen und steckt in einem Link: Sie bleibt sichtbar
    client = client_for(personal.user)
    url = _w("website_eintrag", org, website, bereich="posts", kennung=2)
    gezeigt = client.get(url).content.decode()
    fassung = "<p>" + "Langer Absatz. " * 4000 + '</p><p><a href="https://neu.example/ziel">Quelle</a></p>'
    assert len(fassung) > 60_000
    _aendern(seite, "posts", 2, content=fassung)
    antwort = client.post(
        url,
        {
            "etag": _verborgen(gezeigt, "etag"),
            "basis": _verborgen(gezeigt, "basis"),
            "title": "Radwege am Ring",
            "content": "<p>Meine Fassung</p>",
        },
    )
    assert antwort.status_code == 409
    inhalt = antwort.content.decode()
    assert 'name="wahl__content"' in inhalt and 'data-testid="website-fassung"' in inhalt
    assert escape(fassung) in inhalt and "neu.example/ziel" in inhalt


def test_konflikt_ohne_vergleichsbasis(
    org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any
) -> None:
    url = _w("website_eintrag", org, website, bereich="posts", kennung=2)
    alt = seite.eintrag("posts", 2)["etag"]
    _aendern(seite, "posts", 2, teaser="Inzwischen geändert")
    antwort = client_for(personal.user).post(url, {"etag": alt, "title": "Meine Fassung", "content": "<p>Entwurf</p>"})
    assert antwort.status_code == 409
    inhalt = antwort.content.decode()
    assert "bitte die Änderung erneut eintragen" in inhalt and "Inzwischen geändert" in inhalt
    assert escape(seite.eintrag("posts", 2)["etag"]) in inhalt
    assert not _anfragen(seite, "PATCH", "/posts/2")


def test_speichern_ohne_antwort_behaelt_eingaben(
    org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any
) -> None:
    seite.ausfall_bei = {"PATCH"}
    url = _w("website_eintrag", org, website, bereich="posts", kennung=2)
    etag = seite.eintrag("posts", 2)["etag"]
    antwort = client_for(personal.user).post(url, {"etag": etag, "title": "Meine Fassung", "content": "<p>Entwurf</p>"})
    assert antwort.status_code == 503
    inhalt = antwort.content.decode()
    assert "Ihre Eingaben sind noch da" in inhalt and 'value="Meine Fassung"' in inhalt


def test_anlegen_ohne_antwort_behaelt_schluessel(
    org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any
) -> None:
    client = client_for(personal.user)
    url = _w("website_neu", org, website, bereich="posts")
    schluessel = "6f0c5a8e-6a43-4d47-9a51-0d2b5a4a1b11"
    eingabe = {"idempotency_key": schluessel, "title": "Neu", "content": "<p>Text</p>"}
    seite.ausfall_bei = {"POST"}
    antwort = client.post(url, eingabe)
    assert antwort.status_code == 503
    inhalt = antwort.content.decode()
    assert 'value="Neu"' in inhalt and _verborgen(inhalt, "idempotency_key") == schluessel
    seite.ausfall_bei = set()
    assert client.post(url, {**eingabe, "idempotency_key": _verborgen(inhalt, "idempotency_key")}).status_code == 302
    gesendet = {a.headers["Idempotency-Key"] for a in _anfragen(seite, "POST", "/posts")}
    assert gesendet == {f"mandari:{website.pk}:posts:anlegen:{schluessel}"}
    assert [e["title"] for e in seite.eintraege["posts"].values()].count("Neu") == 1


def test_hochladen_ohne_antwort_behaelt_eingaben(
    org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any
) -> None:
    schluessel = "0b7f4c1e-2d6a-4e8b-9f3c-5a1d2e3f4a5b"
    seite.ausfall_bei = {"POST"}
    datei = SimpleUploadedFile("plakat.pdf", b"%PDF-1.4 test", content_type="application/pdf")
    antwort = client_for(personal.user).post(
        _w("website_neu", org, website, bereich="media"),
        {"idempotency_key": schluessel, "file": datei, "alt": "Plakat zur Sitzung"},
    )
    assert antwort.status_code == 503
    inhalt = antwort.content.decode()
    assert "Die Datei bitte erneut auswählen." in inhalt and 'value="Plakat zur Sitzung"' in inhalt
    assert _verborgen(inhalt, "idempotency_key") == schluessel


def test_auswahl_ueber_mehrere_seiten(
    org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any
) -> None:
    for kennung in range(200, 360):
        seite.eintraege["media"][kennung] = {"id": kennung, "kind": "image", "title": f"Bild {kennung}", "alt": ""}
    inhalt = client_for(personal.user).get(_w("website_neu", org, website, bereich="posts")).content.decode()
    assert 'value="359"' in inhalt
    offsets = [a.url.params.get("offset") for a in _anfragen(seite, "GET", "/media")]
    assert offsets == [None, "100"]


def test_zu_grosse_auswahl_wird_freie_eingabe(
    org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any
) -> None:
    # Mehr Bilder, als die Auswahl fasst: Jedes bleibt über seine Nummer erreichbar
    for kennung in range(200, 800):
        seite.eintraege["media"][kennung] = {"id": kennung, "kind": "image", "title": f"Bild {kennung}", "alt": ""}
    client = client_for(personal.user)
    url = _w("website_neu", org, website, bereich="posts")
    inhalt = client.get(url).content.decode()
    assert re.search(r'<input type="number" name="image_id"', inhalt)
    assert formulare.FREIE_NUMMER in inhalt
    offsets = [a.url.params.get("offset") for a in _anfragen(seite, "GET", "/media")]
    assert offsets == [None, "100", "200", "300", "400", "500"]
    eingabe = {"title": "Neu", "content": "<p>Text</p>", "image_id": "799"}
    antwort = client.post(url, {**eingabe, "idempotency_key": _verborgen(inhalt, "idempotency_key")})
    assert antwort.status_code == 302
    assert json.loads(_anfragen(seite, "POST", "/posts")[-1].content)["image_id"] == 799


def test_zu_grosse_kategorienauswahl_ueber_kurznamen(
    org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any
) -> None:
    # Kategorien lassen sich nicht weiterblättern: Bei einer vollen Seite wird frei eingegeben, über den Kurznamen,
    # den die Liste der Kategorien zeigt
    seite.kategorien += [{"id": 1000 + n, "slug": f"thema-{n}", "name": f"Thema {n}"} for n in range(150)]
    client = client_for(personal.user)
    liste = client.get(_w("website_bereich", org, website, bereich="categories")).content.decode()
    assert "Nr. 1 · haushalt" in liste
    url = _w("website_eintrag", org, website, bereich="posts", kennung=1)
    inhalt = client.get(url).content.decode()
    assert re.search(r'<textarea name="categories"', inhalt) and formulare.FREIE_KURZNAMEN in inhalt
    antwort = client.post(
        url,
        {
            "etag": _verborgen(inhalt, "etag"),
            "basis": _verborgen(inhalt, "basis"),
            "title": "Haushalt 2027: Unsere Anträge",
            "teaser": "Was wir beantragen.",
            "content": "<p>Text</p>",
            "categories": "haushalt\nthema-149",
        },
    )
    assert antwort.status_code == 302
    gesendet = json.loads(_anfragen(seite, "PATCH", "/posts/1")[-1].content)
    assert gesendet == {"categories": ["haushalt", "thema-149"]}


def test_bestehende_kategorie_ausserhalb_der_auswahl(
    org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any
) -> None:
    _aendern(seite, "posts", 1, categories=["haushalt", "archiv"])
    client = client_for(personal.user)
    url = _w("website_eintrag", org, website, bereich="posts", kennung=1)
    inhalt = client.get(url).content.decode()
    assert re.search(r'value="archiv"[^>]*checked', inhalt)
    eingabe = {"title": "Haushalt 2027: Unsere Anträge", "teaser": "Was wir beantragen.", "content": "<p>Text</p>"}
    antwort = client.post(
        url,
        {
            "etag": _verborgen(inhalt, "etag"),
            "basis": _verborgen(inhalt, "basis"),
            **eingabe,
            "title": "Haushalt 2027",
            "categories": ["haushalt", "archiv"],
        },
    )
    assert antwort.status_code == 302
    assert json.loads(_anfragen(seite, "PATCH", "/posts/1")[-1].content) == {"title": "Haushalt 2027"}


def test_kategorien_ohne_auswahl_als_zeilen(
    org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any
) -> None:
    # Ohne Recht auf die Kategorien gibt es keine Auswahl: ein Wert je Zeile, auch mehrfach gesendete bleiben
    website.angaben = {**website.angaben, "scopes": [{"area": "posts", "level": "publish"}]}
    website.save()
    client = client_for(personal.user)
    url = _w("website_eintrag", org, website, bereich="posts", kennung=1)
    inhalt = client.get(url).content.decode()
    assert "['haushalt']" not in inhalt and re.search(r'name="categories"[^>]*>\s*haushalt</textarea>', inhalt)
    antwort = client.post(
        url,
        {
            "etag": _verborgen(inhalt, "etag"),
            "basis": _verborgen(inhalt, "basis"),
            "title": "Haushalt 2027: Unsere Anträge",
            "teaser": "Was wir beantragen.",
            "content": "<p>Text</p>",
            "categories": ["haushalt", "verkehr"],
        },
    )
    assert antwort.status_code == 302
    assert json.loads(_anfragen(seite, "PATCH", "/posts/1")[-1].content) == {"categories": ["haushalt", "verkehr"]}


def test_kategorien_als_zeilen_und_wieder_mit_auswahl(
    org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any
) -> None:
    # Das Formular zeigte ein Textfeld (Auswahl lud nicht), beim Speichern lädt sie: Jede Zeile ist ein Wert
    client = client_for(personal.user)
    url = _w("website_eintrag", org, website, bereich="posts", kennung=1)
    inhalt = client.get(url).content.decode()
    antwort = client.post(
        url,
        {
            "etag": _verborgen(inhalt, "etag"),
            "basis": _verborgen(inhalt, "basis"),
            "title": "Haushalt 2027: Unsere Anträge",
            "teaser": "Was wir beantragen.",
            "content": "<p>Text</p>",
            "categories": "haushalt\r\nverkehr",
        },
    )
    assert antwort.status_code == 302
    assert json.loads(_anfragen(seite, "PATCH", "/posts/1")[-1].content) == {"categories": ["haushalt", "verkehr"]}


def test_schluessel_bleibt_bei_fehler_vor_dem_senden(
    org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any
) -> None:
    # Nach einem Versuch ohne Antwort bleibt der Schlüssel, auch wenn die nächste Abgabe schon in Work scheitert
    schluessel = "6c1f3a2b-4d5e-4f60-8a7b-9c0d1e2f3a4b"
    client = client_for(personal.user)
    url = _w("website_neu", org, website, bereich="posts")
    seite.ausfall_bei = {"POST"}
    assert client.post(url, {"idempotency_key": schluessel, "title": "Neu", "content": "<p>x</p>"}).status_code == 503
    seite.ausfall_bei = set()
    antwort = client.post(url, {"idempotency_key": schluessel, "title": "", "content": "<p>x</p>"})
    assert antwort.status_code == 422 and _verborgen(antwort.content.decode(), "idempotency_key") == schluessel


@pytest.mark.parametrize(
    ("aktion", "stufe", "rumpf", "erwartet"),
    [
        ("create", "draft", {"title": "x"}, False),
        ("create", "draft", {"status": "draft"}, False),
        ("create", "draft", {"status": "published"}, True),
        ("create", "draft", {"published": True}, True),
        ("create", "publish", {"title": "x"}, True),
        ("upload", "publish", {}, True),
        # Ändern, das laut Website die Stufe „veröffentlichen“ verlangt, braucht das Recht dazu
        ("update", "publish", {"title": "x"}, True),
        ("update", "draft", {"title": "x"}, False),
        ("update", "draft", {"status": "published"}, True),
    ],
)
def test_veroeffentlicht_direkt(aktion: str, stufe: str, rumpf: dict[str, Any], erwartet: bool) -> None:
    op = Operation(methode="POST", pfad="/posts", bereich="posts", aktion=aktion, stufe=stufe)
    assert views.veroeffentlicht_direkt(op, rumpf) is erwartet


def test_bereichsnamen_ohne_kollision(org: Any, website: Any) -> None:
    # Bereiche, Einträge und Verwaltung haben eigene Pfade: Ein Bereich „assistent“ und ein Eintrag „neu“ sind möglich
    assert _w("website_bereich", org, website, bereich="assistent") != _w("website_assistent", org, website)
    assert _w("website_eintrag", org, website, bereich="posts", kennung="neu") != _w(
        "website_neu", org, website, bereich="posts"
    )


def test_aenderung_die_online_wirkt_braucht_recht(
    org: Any, website: Any, make_member: Any, seite: fake.FakeWebsite, client_for: Any
) -> None:
    redaktion = make_member(org, ["website.view", "website.edit"])
    url = _w("website_eintrag", org, website, bereich="events", kennung=10)
    etag = seite.eintrag("events", 10)["etag"]
    antwort = client_for(redaktion.user).post(
        url,
        {
            "etag": etag,
            "title": "Ratssitzung (verlegt)",
            "kind": "ratssitzung",
            "start": "2026-12-17T17:00",
            "location_name": "Rathaus",
        },
    )
    assert antwort.status_code == 403
    assert "wirkt sofort auf der Website" in antwort.content.decode()
    assert not _anfragen(seite, "PATCH", "/events/10")


def test_entwurf_eines_veroeffentlichten_beitrags_ohne_veroeffentlichen(
    org: Any, website: Any, make_member: Any, seite: fake.FakeWebsite, client_for: Any
) -> None:
    redaktion = make_member(org, ["website.view", "website.edit"])
    url = _w("website_eintrag", org, website, bereich="posts", kennung=1)
    eintrag = seite.eintrag("posts", 1)
    antwort = client_for(redaktion.user).post(
        url,
        {
            "etag": eintrag["etag"],
            "title": "Haushalt 2027: Alle Anträge",
            "teaser": eintrag["teaser"],
            "content": eintrag["content"],
            "categories": ["haushalt"],
        },
    )
    assert antwort.status_code == 302
    assert seite.eintrag("posts", 1)["has_unpublished_changes"]


def test_leser_sieht_angaben_ohne_formular(org: Any, website: Any, make_member: Any, client_for: Any) -> None:
    leser = make_member(org, ["website.view"])
    url = _w("website_eintrag", org, website, bereich="posts", kennung=1)
    client = client_for(leser.user)
    inhalt = client.get(url).content.decode()
    assert "Haushalt 2027" in inhalt and 'name="title"' not in inhalt
    assert client.post(url, {"title": "x"}).status_code == 403


# -- Aktionen --------------------------------------------------------------------------------------------------------


def test_veroeffentlichen(org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any) -> None:
    etag = seite.eintrag("posts", 2)["etag"]
    antwort = client_for(personal.user).post(
        _w("website_aktion", org, website, bereich="posts", kennung=2, aktion="publish"), {"etag": etag}
    )
    assert antwort.status_code == 302
    assert seite.eintrag("posts", 2)["status"] == "published"
    anfrage = _anfragen(seite, "POST", "/posts/2/publish")[-1]
    assert anfrage.headers["If-Match"] == etag and anfrage.headers["Idempotency-Key"].startswith(
        f"mandari:{website.pk}:"
    )


def test_planen(org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any) -> None:
    etag = seite.eintrag("posts", 2)["etag"]
    client_for(personal.user).post(
        _w("website_aktion", org, website, bereich="posts", kennung=2, aktion="publish"),
        {"etag": etag, "at": "2027-01-05T08:00"},
    )
    eintrag = seite.eintrag("posts", 2)
    assert eintrag["status"] == "draft" and eintrag["scheduled"]["publish_at"].startswith("2027-01-05T08:00")


def test_veroeffentlichen_ohne_recht(
    org: Any, website: Any, make_member: Any, seite: fake.FakeWebsite, client_for: Any
) -> None:
    redaktion = make_member(org, ["website.view", "website.edit"])
    url = _w("website_aktion", org, website, bereich="posts", kennung=2, aktion="publish")
    assert client_for(redaktion.user).post(url, {"etag": "x"}).status_code == 403
    inhalt = (
        client_for(redaktion.user).get(_w("website_eintrag", org, website, bereich="posts", kennung=2)).content.decode()
    )
    assert url not in inhalt


def test_veralteter_stand_beim_veroeffentlichen(
    org: Any, website: Any, personal: Any, seite: fake.FakeWebsite, client_for: Any
) -> None:
    antwort = client_for(personal.user).post(
        _w("website_aktion", org, website, bereich="posts", kennung=2, aktion="publish"),
        {"etag": '"veraltet"'},
        follow=True,
    )
    assert "inzwischen auf der Website geändert" in antwort.content.decode()
    assert seite.eintrag("posts", 2)["status"] == "draft"


def test_unbekannte_aktion(org: Any, website: Any, personal: Any, client_for: Any) -> None:
    url = _w("website_aktion", org, website, bereich="posts", kennung=2, aktion="loeschen")
    assert client_for(personal.user).post(url, {"etag": "x"}).status_code == 404
