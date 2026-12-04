# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Terminumfrage: Gäste ohne Konto per Link und Sichtbarkeit des Ergebnisses (Issue #1489, Schritt 2).

Link erzeugen, einmal anzeigen, erneuern, widerrufen (Befehle); Gäste antworten mit Namen, ändern über den eigenen Link
oder das gemerkte Cookie bis zur Frist; sie sehen nie Namen oder Antworten der Mitglieder und nichts anderes der
Organisation; Token nur als Hash; Ergebnis erst nach eigener Antwort oder nach der Frist.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.http import QueryDict
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.work.faction.models import FactionAuditLog
from apps.work.termine import gaeste, umfrage
from apps.work.termine.models import Terminumfrage, UmfrageGast, UmfrageGastAntwort, VorschlagAntwort

pytestmark = pytest.mark.django_db

LESEN = ["dashboard.view", "meetings.view"]
ANLEGEN = [*LESEN, "calendar.create"]


@pytest.fixture(autouse=True)
def _cache() -> Any:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def org(org: Any) -> Any:
    org.work_new_design = True
    org.save(update_fields=["work_new_design"])
    return org


@pytest.fixture
def vera(org: Any, make_member: Any) -> Any:
    return make_member(org, ANLEGEN, first_name="Vera", last_name="Beispiel")


@pytest.fixture
def karim(org: Any, make_member: Any) -> Any:
    return make_member(org, LESEN, first_name="Karim", last_name="Kaya")


def _tag(nach: int) -> date:
    return timezone.localdate() + timedelta(days=nach)


def _anlegen(org: Any, mitglied: Any, **felder: Any) -> Terminumfrage:
    daten = {
        "title": "Klausur im Frühjahr",
        "location": "Rathaus",
        "description": "Haushalt.",
        "vorschlag_tag": [_tag(10).isoformat(), _tag(11).isoformat()],
        "vorschlag_beginn": ["18:00", "18:00"],
        "vorschlag_ende": ["20:00", ""],
        "wen": umfrage.ALLE,
        **felder,
    }
    anfrage = QueryDict(mutable=True)
    for name, wert in daten.items():
        anfrage.setlist(name, wert if isinstance(wert, list) else [wert])
    form = umfrage.UmfrageForm(anfrage, membership=mitglied)
    assert form.is_valid(), form.errors
    return form.speichern(org)


def _erster(fertig: Terminumfrage) -> Any:
    return fertig.vorschlaege.order_by("start").first()


def _api(mitglied: Any, befehl: str, inhalt: dict[str, Any]) -> Any:
    client = Client()
    client.force_login(mitglied.user)
    return client.post(
        f"/api/mandari/v1/work/{mitglied.organization.slug}/befehle/{befehl}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )


def _link(org: Any, vera: Any, fertig: Terminumfrage) -> str:
    """Link über die Seite der Umfrage einschalten und die Adresse (Pfad) aus der Nebenspalte lesen."""
    client = Client()
    client.force_login(vera.user)
    adresse = reverse("work:terminumfrage_gaeste", kwargs={"org_slug": org.slug, "umfrage_id": fertig.pk})
    assert client.post(adresse, {"aktion": "link"}).status_code == 302
    seite = client.get(reverse("work:terminumfrage", kwargs={"org_slug": org.slug, "umfrage_id": fertig.pk}))
    return _pfad(seite.content.decode(), "/work/umfrage/antworten/")


def _pfad(text: str, marke: str) -> str:
    """Erste Adresse mit ``marke`` im Text als Pfad (ohne SITE_URL)."""
    start = text.index(marke)
    return text[start : text.index("/", start + len(marke)) + 1]


def _antworten(client: Client, adresse: str, fertig: Terminumfrage, name: str, wahl: str = "ja") -> Any:
    daten = {"name": name, **{f"wahl-{v.pk}": wahl for v in fertig.vorschlaege.all()}}
    return client.post(adresse, daten)


# =============================================================================
# Link
# =============================================================================


def test_link_signiert_ohne_token_spalte(org: Any, vera: Any) -> None:
    fertig = _anlegen(org, vera)
    pfad = _link(org, vera, fertig)
    fertig.refresh_from_db()
    assert fertig.gast_link_version == 1 and fertig.gast_link_seit is not None
    assert not any("token" in feld.name for feld in Terminumfrage._meta.get_fields())
    assert Client().get(pfad).status_code == 200
    # Gefälschte oder veränderte Signatur: ungültig
    assert Client().get(pfad[:-3] + "xx/").status_code == 404
    # Die Änderungen im Prüfprotokoll sind verschlüsselt (#1695): nach dem Laden verglichen
    assert any(e.changes.get("gast_link") == "neu" for e in FactionAuditLog.objects.filter(organization=org))


def test_link_bleibt_fuer_verwaltende_sichtbar(org: Any, vera: Any, karim: Any) -> None:
    fertig = _anlegen(org, vera)
    pfad = _link(org, vera, fertig)
    client = Client()
    client.force_login(vera.user)
    seite = reverse("work:terminumfrage", kwargs={"org_slug": org.slug, "umfrage_id": fertig.pk})
    assert pfad in client.get(seite).content.decode()
    client.force_login(karim.user)
    assert "/work/umfrage/antworten/" not in client.get(seite).content.decode()


def test_link_nur_wer_aendern_darf(org: Any, vera: Any, karim: Any) -> None:
    fertig = _anlegen(org, vera)
    antwort = _api(karim, "work.appointment_poll.share_link", {"appointment_poll": str(fertig.pk)})
    assert antwort.status_code == 403
    adresse = reverse("work:terminumfrage_gaeste", kwargs={"org_slug": org.slug, "umfrage_id": fertig.pk})
    client = Client()
    client.force_login(karim.user)
    assert client.post(adresse, {"aktion": "link"}).status_code == 403
    fertig.refresh_from_db()
    assert fertig.gast_link_seit is None


def test_neuer_link_ersetzt_den_alten(org: Any, vera: Any) -> None:
    fertig = _anlegen(org, vera)
    alt = _link(org, vera, fertig)
    neu = _link(org, vera, fertig)
    assert alt != neu
    client = Client()
    assert client.get(alt).status_code == 404
    assert client.get(neu).status_code == 200


# =============================================================================
# Gäste antworten
# =============================================================================


def test_gast_antwortet_und_aendert(org: Any, vera: Any, karim: Any) -> None:
    fertig = _anlegen(org, vera)
    VorschlagAntwort.objects.create(vorschlag=_erster(fertig), membership=karim, wahl="nein")
    pfad = _link(org, vera, fertig)
    client = Client()
    seite = client.get(pfad)
    text = seite.content.decode()
    assert seite.status_code == 200 and "Klausur im Frühjahr" in text and "Rathaus" in text
    # Nie Namen von Mitgliedern
    assert "Karim" not in text and "Vera" not in text
    antwort = _antworten(client, pfad, fertig, "Bea Gast")
    assert antwort.status_code == 200
    assert "Ihre Antwort ist gespeichert" in antwort.content.decode()
    gast = UmfrageGast.objects.get()
    assert gast.get_name_decrypted() == "Bea Gast"  # type: ignore[attr-defined]
    assert UmfrageGastAntwort.objects.filter(gast=gast, wahl="ja").count() == 2
    # Eigener Link einmal angezeigt, im Cookie gemerkt: der nächste Aufruf ändert, statt neu anzulegen
    assert "/work/umfrage/meine-antwort/" in antwort.content.decode()
    _antworten(client, pfad, fertig, "Bea Gast", wahl="nein")
    assert UmfrageGast.objects.count() == 1
    assert UmfrageGastAntwort.objects.filter(wahl="nein").count() == 2
    # Über den eigenen Link, auch ohne Cookie
    eigen = _pfad(antwort.content.decode(), "/work/umfrage/meine-antwort/")
    anderes_geraet = Client()
    assert anderes_geraet.get(eigen).status_code == 200
    _antworten(anderes_geraet, eigen, fertig, "Bea G.", wahl="notfalls")
    assert UmfrageGast.objects.count() == 1
    assert UmfrageGastAntwort.objects.filter(wahl="notfalls").count() == 2
    teilnahmen = FactionAuditLog.objects.filter(organization=org, action="participation")
    assert any(e.changes.get("gast") == str(gast.pk) for e in teilnahmen)


def test_gast_in_der_uebersicht_der_mitglieder(org: Any, vera: Any) -> None:
    fertig = _anlegen(org, vera)
    pfad = _link(org, vera, fertig)
    _antworten(Client(), pfad, fertig, "Bea Gast")
    daten = umfrage.uebersicht(fertig, vera)
    assert any(person["name"] == "Bea Gast (Gast)" for person in daten["personen"])
    assert all("Bea Gast (Gast)" in zeile["ja"] for zeile in daten["zeilen"])
    assert daten["gaeste"] == 1


def test_ohne_namen_und_ohne_wahl(org: Any, vera: Any) -> None:
    fertig = _anlegen(org, vera)
    pfad = _link(org, vera, fertig)
    client = Client()
    assert _antworten(client, pfad, fertig, "  ").status_code == 422
    assert client.post(pfad, {"name": "Bea"}).status_code == 422
    assert not UmfrageGast.objects.exists()


def test_nach_frist_und_abschluss_keine_antwort(org: Any, vera: Any) -> None:
    fertig = _anlegen(org, vera, antwort_bis=_tag(-1).isoformat())
    pfad = _link(org, vera, fertig)
    assert _antworten(Client(), pfad, fertig, "Bea").status_code == 422
    Terminumfrage.objects.filter(pk=fertig.pk).update(antwort_bis=None, abgeschlossen_am=timezone.now())
    assert _antworten(Client(), pfad, fertig, "Bea").status_code == 422
    assert not UmfrageGast.objects.exists()


def test_widerruf_beendet_alle_links(org: Any, vera: Any) -> None:
    fertig = _anlegen(org, vera)
    pfad = _link(org, vera, fertig)
    client = Client()
    antwort = _antworten(client, pfad, fertig, "Bea")
    eigen = _pfad(antwort.content.decode(), "/work/umfrage/meine-antwort/")
    adresse = reverse("work:terminumfrage_gaeste", kwargs={"org_slug": org.slug, "umfrage_id": fertig.pk})
    mitglied = Client()
    mitglied.force_login(vera.user)
    assert mitglied.post(adresse, {"aktion": "widerrufen"}).status_code == 302
    assert Client().get(pfad).status_code == 404
    assert Client().get(eigen).status_code == 404
    # Die Antwort bleibt in der Umfrage
    assert UmfrageGastAntwort.objects.count() == 2


def test_ungueltiger_link_und_drosselung(org: Any, vera: Any) -> None:
    client = Client()
    falsch = reverse("work:umfrage_gast", kwargs={"token": "ungueltig"})
    for _ in range(gaeste.FEHLER):
        assert client.get(falsch).status_code == 404
    assert client.get(falsch).status_code == 429


def test_gesperrte_organisation(org: Any, vera: Any) -> None:
    fertig = _anlegen(org, vera)
    pfad = _link(org, vera, fertig)
    org.is_active = False
    org.save()
    assert Client().get(pfad).status_code == 404


# =============================================================================
# Sichtbarkeit des Ergebnisses
# =============================================================================


def test_ergebnis_nach_eigener_antwort(org: Any, vera: Any, karim: Any) -> None:
    fertig = _anlegen(org, vera, ergebnis_sichtbar=Terminumfrage.ERGEBNIS_NACH_ANTWORT)
    assert fertig.ergebnis_sichtbar == Terminumfrage.ERGEBNIS_NACH_ANTWORT
    VorschlagAntwort.objects.create(vorschlag=_erster(fertig), membership=vera, wahl="ja")
    vorher = umfrage.uebersicht(fertig, karim)
    assert vorher["ergebnis_verborgen"] and vorher["personen"] == []
    assert all(zeile["ja"] == [] for zeile in vorher["zeilen"])
    # Wer die Umfrage ändern darf, sieht immer alles
    assert not umfrage.uebersicht(fertig, vera)["ergebnis_verborgen"]
    VorschlagAntwort.objects.create(vorschlag=_erster(fertig), membership=karim, wahl="nein")
    nachher = umfrage.uebersicht(fertig, karim)
    assert not nachher["ergebnis_verborgen"]
    assert any(zeile["ja"] for zeile in nachher["zeilen"])


def test_ergebnis_nach_frist(org: Any, vera: Any, karim: Any) -> None:
    fertig = _anlegen(org, vera, ergebnis_sichtbar=Terminumfrage.ERGEBNIS_NACH_FRIST, antwort_bis=_tag(3).isoformat())
    VorschlagAntwort.objects.create(vorschlag=_erster(fertig), membership=karim, wahl="ja")
    assert umfrage.uebersicht(fertig, karim)["ergebnis_verborgen"]
    pfad = _link(org, vera, fertig)
    client = Client()
    antwort = _antworten(client, pfad, fertig, "Bea")
    assert "Ja, " not in antwort.content.decode()  # keine Zahlen vor der Frist
    Terminumfrage.objects.filter(pk=fertig.pk).update(antwort_bis=_tag(-1))
    fertig.refresh_from_db()
    assert not umfrage.uebersicht(fertig, karim)["ergebnis_verborgen"]
    seite = client.get(pfad).content.decode()
    assert "2 Ja" in seite  # Karim und der Gast


def test_seite_mit_gaesten_und_einstellung(org: Any, vera: Any, karim: Any) -> None:
    client = Client()
    client.force_login(vera.user)
    neu = client.get(reverse("work:terminumfrage_neu", kwargs={"org_slug": org.slug}))
    assert "Antworten der anderen" in neu.content.decode()
    # Bei „Immer“ sehen Gäste die Zahlen vor ihrer Antwort (Entscheidung 03.12.2026), der Hilfetext sagt es
    assert "Gäste die Zahl der Zusagen je Vorschlag" in neu.content.decode()
    fertig = _anlegen(org, vera, ergebnis_sichtbar=Terminumfrage.ERGEBNIS_NACH_ANTWORT)
    pfad = _link(org, vera, fertig)
    _antworten(Client(), pfad, fertig, "Bea Gast")
    seite = client.get(reverse("work:terminumfrage", kwargs={"org_slug": org.slug, "umfrage_id": fertig.pk}))
    text = seite.content.decode()
    assert "Bea Gast (Gast)" in text and "Gäste ohne Konto" in text and "dazu 1 Gast" in text
    karim_client = Client()
    karim_client.force_login(karim.user)
    text = karim_client.get(seite.request["PATH_INFO"]).content.decode()
    assert "Bea Gast" not in text and "nach Ihrer eigenen Antwort" in text
    assert "Gäste ohne Konto" not in text


def test_anlegen_ueber_den_befehl_mit_einstellung(org: Any, vera: Any) -> None:
    inhalt = {
        "title": "Klausur",
        "results_visibility": "nach_frist",
        "answer_by": _tag(5).isoformat(),
        "proposals": [
            {"day": _tag(10).isoformat(), "start_time": "18:00"},
            {"day": _tag(11).isoformat(), "start_time": "18:00"},
        ],
    }
    antwort = _api(vera, "work.appointment_poll.create", inhalt)
    assert antwort.status_code in (200, 201), antwort.content
    assert Terminumfrage.objects.get().ergebnis_sichtbar == Terminumfrage.ERGEBNIS_NACH_FRIST


# =============================================================================
# Nach der Prüfung
# =============================================================================


def test_widerruf_und_neuer_link_beleben_alte_links_nicht(org: Any, vera: Any) -> None:
    fertig = _anlegen(org, vera)
    pfad = _link(org, vera, fertig)
    gast_browser = Client()
    eigen = _pfad(_antworten(gast_browser, pfad, fertig, "Bea").content.decode(), "/work/umfrage/meine-antwort/")
    mitglied = Client()
    mitglied.force_login(vera.user)
    adresse = reverse("work:terminumfrage_gaeste", kwargs={"org_slug": org.slug, "umfrage_id": fertig.pk})
    mitglied.post(adresse, {"aktion": "widerrufen"})
    neu = _link(org, vera, fertig)
    assert Client().get(neu).status_code == 200
    assert Client().get(eigen).status_code == 404
    # Auch das gemerkte Cookie gilt nicht mehr: Unter dem neuen Link entsteht ein neuer Gast
    _antworten(gast_browser, neu, fertig, "Bea")
    assert UmfrageGast.objects.count() == 2


def test_kopfzeilen_der_gastseite(org: Any, vera: Any) -> None:
    fertig = _anlegen(org, vera)
    antwort = Client().get(_link(org, vera, fertig))
    # Mit no-referrer schickten Browser beim Absenden Origin: null, und die CSRF-Prüfung lehnte ab
    assert antwort["Referrer-Policy"] == "same-origin"
    assert antwort["Cache-Control"] == "no-store"


def test_absenden_mit_csrf_pruefung(org: Any, vera: Any) -> None:
    fertig = _anlegen(org, vera)
    pfad = _link(org, vera, fertig)
    client = Client(enforce_csrf_checks=True)
    client.get(pfad)
    token = client.cookies["csrftoken"].value
    daten = {"csrfmiddlewaretoken": token, "name": "Bea", **{f"wahl-{v.pk}": "ja" for v in fertig.vorschlaege.all()}}
    assert client.post(pfad, daten, HTTP_ORIGIN="http://testserver").status_code == 200


def test_nach_dem_festlegen_widerrufbar(org: Any, vera: Any) -> None:
    fertig = _anlegen(org, vera)
    pfad = _link(org, vera, fertig)
    umfrage.festlegen(fertig, _erster(fertig).pk, vera)
    client = Client()
    client.force_login(vera.user)
    seite = client.get(reverse("work:terminumfrage", kwargs={"org_slug": org.slug, "umfrage_id": fertig.pk}))
    text = seite.content.decode()
    assert "Link widerrufen" in text and "Neuen Link erzeugen" not in text
    adresse = reverse("work:terminumfrage_gaeste", kwargs={"org_slug": org.slug, "umfrage_id": fertig.pk})
    client.post(adresse, {"aktion": "widerrufen"})
    assert Client().get(pfad).status_code == 404


def test_nach_frist_braucht_eine_frist_und_sperrt_danach(org: Any, vera: Any, karim: Any) -> None:
    antwort = _api(
        vera,
        "work.appointment_poll.create",
        {
            "title": "Klausur",
            "results_visibility": "nach_frist",
            "proposals": [
                {"day": _tag(10).isoformat(), "start_time": "18:00"},
                {"day": _tag(11).isoformat(), "start_time": "18:00"},
            ],
        },
    )
    assert antwort.status_code == 422 and not Terminumfrage.objects.exists()
    fertig = _anlegen(org, vera, ergebnis_sichtbar=Terminumfrage.ERGEBNIS_NACH_FRIST, antwort_bis=_tag(2).isoformat())
    Terminumfrage.objects.filter(pk=fertig.pk).update(antwort_bis=_tag(-1))
    fertig.refresh_from_db()
    assert umfrage.antworten(fertig, karim, {f"wahl-{_erster(fertig).pk}": "ja"}) == 0


def test_drosselung_nur_bei_gefaelschten_links(org: Any, vera: Any) -> None:
    fertig = _anlegen(org, vera)
    alt = _link(org, vera, fertig)
    _link(org, vera, fertig)
    client = Client()
    for _ in range(gaeste.FEHLER + 2):
        assert client.get(alt).status_code == 404  # veraltet, aber echt signiert: zählt nicht
