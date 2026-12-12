# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Eigene Termine und Terminumfragen als Befehle (Issue #1590, Termine #1489).

Jeder Befehl aus ``apps/work/befehle/termine.py`` läuft auf beiden Wegen: aus den Seiten der Termine und Umfragen und
über ``POST /api/mandari/v1/work/<organisation>/befehle/work.appointment….``. Geprüft werden Wirkung, Meldungen und
Weiterleitungen wie bisher, Fehler am Formular, das Prüfprotokoll mit dem Weg, Rechte, Sichtbarkeit und
Mandantentrennung.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from apps.common.tests.factories import OrganizationFactory
from apps.work import befehle
from apps.work.befehle import termine as befehle_termine
from apps.work.termine.models import Termin, TerminTeilnahme, Terminumfrage, VorschlagAntwort

from .befehlshilfen import angemeldet, api, ist_freigegebene_fachfunktion, meldungen, mit_token, protokoll

pytestmark = pytest.mark.django_db

LESEN = ["dashboard.view", "meetings.view"]
ANLEGEN = [*LESEN, "calendar.create"]


def morgen() -> str:
    """Morgen als ISO-Datum, bei jedem Aufruf neu (nicht beim Import; test_testdaten_ohne_importdatum.py)."""
    return (timezone.localdate() + timedelta(days=1)).isoformat()


def uebermorgen() -> str:
    """Übermorgen als ISO-Datum, bei jedem Aufruf neu."""
    return (timezone.localdate() + timedelta(days=2)).isoformat()


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def vera(org: Any, make_member: Any) -> Any:
    return make_member(org, ANLEGEN, first_name="Vera", last_name="Beispiel")


@pytest.fixture
def karim(org: Any, make_member: Any) -> Any:
    return make_member(org, LESEN, first_name="Karim", last_name="Kaya")


def _url(name: str, org: Any, **kwargs: Any) -> str:
    return reverse(f"work:{name}", kwargs={"org_slug": org.slug, **kwargs})


def _formular(**felder: Any) -> dict[str, Any]:
    return {
        "title": "Ortstermin Brücke",
        "tag": morgen(),
        "beginn": "17:30",
        "ende": "18:30",
        "location": "Mühlenweg 4",
        "video_url": "",
        "description": "Treffpunkt am Parkplatz.",
        "visibility": Termin.ALLE,
        **felder,
    }


def _termin(org: Any, wer: Any, **felder: Any) -> Termin:
    start = timezone.now() + timedelta(days=1)
    werte = {"title": "Vorbesprechung", "start": start, "end": start + timedelta(hours=1), "visibility": Termin.ALLE}
    return Termin.objects.create(organization=org, created_by=wer, **{**werte, **felder})


def _umfrage(client: Any, org: Any, **felder: Any) -> Any:
    daten = {
        "title": "Klausurtagung",
        "wen": "alle",
        "vorschlag_tag": [morgen(), uebermorgen()],
        "vorschlag_beginn": ["10:00", "10:00"],
        "vorschlag_ende": ["16:00", ""],
        **felder,
    }
    return client.post(_url("terminumfrage_neu", org), daten)


# =============================================================================
# Oberfläche
# =============================================================================


class TestTermineOberflaeche:
    def test_anlegen_mit_einladung_und_protokoll(self, org: Any, vera: Any, karim: Any) -> None:
        antwort = angemeldet(vera.user).post(_url("termin_neu", org), _formular(eingeladene=[str(karim.pk)]))

        assert antwort.status_code == 302 and antwort["Location"] == _url("meetings_calendar", org)
        assert meldungen(antwort) == ["Termin angelegt."]
        termin = Termin.objects.get(organization=org)
        assert (termin.title, termin.location, termin.created_by) == ("Ortstermin Brücke", "Mühlenweg 4", vera)
        assert list(termin.teilnahmen.values_list("membership_id", flat=True)) == [karim.pk]
        eintrag = protokoll(org, termin, "create")
        assert eintrag.changes == {"sichtbarkeit": Termin.ALLE, "weg": "oberflaeche"}
        assert eintrag.object_repr == "Termin"

    def test_fehler_steht_am_feld(self, org: Any, vera: Any) -> None:
        antwort = angemeldet(vera.user).post(_url("termin_neu", org), _formular(beginn="", ende=""))

        assert antwort.status_code == 422
        assert "Bitte eine Uhrzeit angeben oder „Ganztägig“ wählen." in antwort.content.decode()
        assert not Termin.objects.exists()

    def test_aendern_antworten_und_loeschen(self, org: Any, vera: Any, karim: Any) -> None:
        termin = _termin(org, vera)
        TerminTeilnahme.objects.create(termin=termin, membership=karim)

        gespeichert = angemeldet(vera.user).post(
            _url("termin", org, termin_id=termin.pk),
            _formular(title="Ortstermin verschoben", eingeladene=[str(karim.pk)]),
        )
        assert meldungen(gespeichert) == ["Termin gespeichert."]
        termin.refresh_from_db()
        assert termin.title == "Ortstermin verschoben"
        assert protokoll(org, termin, "update").changes["weg"] == "oberflaeche"

        zugesagt = angemeldet(karim.user).post(
            _url("termin_antwort", org, termin_id=termin.pk), {"antwort": "zugesagt"}
        )
        assert meldungen(zugesagt) == ["Ihre Antwort ist gespeichert."]
        assert TerminTeilnahme.objects.get(termin=termin, membership=karim).status == TerminTeilnahme.ZUGESAGT
        ohne_einladung = angemeldet(vera.user).post(
            _url("termin_antwort", org, termin_id=termin.pk), {"antwort": "zugesagt"}
        )
        assert meldungen(ohne_einladung) == ["Die Antwort ließ sich nicht speichern."]

        geloescht = angemeldet(vera.user).post(_url("termin_loeschen", org, termin_id=termin.pk))
        assert meldungen(geloescht) == ["Termin gelöscht."]
        assert not Termin.objects.filter(pk=termin.pk).exists()
        assert protokoll(org, termin, "delete").membership == vera

    def test_aendern_ohne_recht_bleibt_403(self, org: Any, vera: Any, karim: Any) -> None:
        termin = _termin(org, vera)
        antwort = angemeldet(karim.user).post(_url("termin", org, termin_id=termin.pk), _formular(title="Gekapert"))
        assert antwort.status_code == 403
        termin.refresh_from_db()
        assert termin.title == "Vorbesprechung"


class TestUmfragenOberflaeche:
    def test_anlegen_antworten_ergaenzen_festlegen_loeschen(self, org: Any, vera: Any, karim: Any) -> None:
        angelegt = _umfrage(angemeldet(vera.user), org)
        umfrage = Terminumfrage.objects.get(organization=org)
        assert angelegt["Location"] == _url("terminumfrage", org, umfrage_id=umfrage.pk)
        assert meldungen(angelegt) == ["Terminumfrage angelegt. Die Gefragten sind benachrichtigt."]
        erster, zweiter = umfrage.vorschlaege.order_by("start")
        assert protokoll(org, umfrage, "create").changes == {"vorschlaege": 2, "weg": "oberflaeche"}

        geantwortet = angemeldet(karim.user).post(
            _url("terminumfrage", org, umfrage_id=umfrage.pk), {f"wahl-{erster.pk}": "ja", f"wahl-{zweiter.pk}": "nein"}
        )
        assert meldungen(geantwortet) == ["Ihre Antwort ist gespeichert."]
        assert VorschlagAntwort.objects.get(vorschlag=erster, membership=karim).wahl == "ja"

        ergaenzt = angemeldet(vera.user).post(
            _url("terminumfrage_vorschlag", org, umfrage_id=umfrage.pk), {"tag": morgen(), "beginn": "18:00"}
        )
        assert meldungen(ergaenzt) == ["Vorschlag ergänzt. Die Gefragten sind benachrichtigt."]
        doppelt = angemeldet(vera.user).post(
            _url("terminumfrage_vorschlag", org, umfrage_id=umfrage.pk), {"tag": morgen(), "beginn": "18:00"}
        )
        assert meldungen(doppelt) == ["Diesen Zeitpunkt gibt es in der Umfrage schon."]
        unvollstaendig = angemeldet(vera.user).post(
            _url("terminumfrage_vorschlag", org, umfrage_id=umfrage.pk), {"tag": morgen()}
        )
        assert meldungen(unvollstaendig) == ["Jeder Vorschlag braucht einen Tag und eine Uhrzeit für den Beginn."]

        festgelegt = angemeldet(vera.user).post(
            _url("terminumfrage_festlegen", org, umfrage_id=umfrage.pk), {"vorschlag": str(erster.pk)}
        )
        umfrage.refresh_from_db()
        assert umfrage.abgeschlossen_am is not None and umfrage.termin is not None
        assert meldungen(festgelegt) == ["Termin festgelegt. Die Gefragten sind benachrichtigt."]
        assert festgelegt["Location"] == _url("termin", org, termin_id=umfrage.termin.pk)
        teilnahme = TerminTeilnahme.objects.get(termin=umfrage.termin, membership=karim)
        assert teilnahme.status == TerminTeilnahme.ZUGESAGT

        nochmal = angemeldet(vera.user).post(
            _url("terminumfrage_festlegen", org, umfrage_id=umfrage.pk), {"vorschlag": str(zweiter.pk)}
        )
        assert meldungen(nochmal) == ["Der Vorschlag ließ sich nicht festlegen."]

        geloescht = angemeldet(vera.user).post(_url("terminumfrage_loeschen", org, umfrage_id=umfrage.pk))
        assert meldungen(geloescht) == ["Terminumfrage gelöscht."]
        assert not Terminumfrage.objects.filter(pk=umfrage.pk).exists()
        assert Termin.objects.filter(pk=teilnahme.termin_id).exists()

    def test_anlegen_mit_einem_vorschlag_zeigt_den_fehler(self, org: Any, vera: Any) -> None:
        antwort = _umfrage(angemeldet(vera.user), org, vorschlag_tag=[morgen()], vorschlag_beginn=["10:00"])
        assert antwort.status_code == 422
        assert "Bitte mindestens zwei Zeitpunkte vorschlagen." in antwort.content.decode()
        assert not Terminumfrage.objects.exists()


# =============================================================================
# Schnittstelle
# =============================================================================


class TestSchnittstelle:
    def test_termin_anlegen_aendern_antworten_loeschen(self, org: Any, vera: Any, karim: Any) -> None:
        inhalt = {"title": "Vorbesprechung", "day": morgen(), "start_time": "18:00", "invitees": [str(karim.pk)]}
        angelegt = api(vera.user, org, befehle_termine.TERMIN_ANLEGEN, inhalt)
        assert angelegt.status_code == 201, angelegt.content
        termin = Termin.objects.get(pk=angelegt.json()["aggregate_id"])
        assert (termin.title, termin.end, termin.visibility) == ("Vorbesprechung", None, Termin.ALLE)

        kennung = {"appointment": str(termin.pk)}
        geaendert = api(vera.user, org, befehle_termine.TERMIN_AENDERN, {**kennung, "end_time": "19:00"})
        assert geaendert.status_code == 201, geaendert.content
        termin.refresh_from_db()
        assert termin.title == "Vorbesprechung" and timezone.localtime(termin.end).strftime("%H:%M") == "19:00"
        assert list(termin.teilnahmen.values_list("membership_id", flat=True)) == [karim.pk]

        zusage = api(karim.user, org, befehle_termine.TERMIN_ANTWORTEN, {**kennung, "response": "vielleicht"})
        assert zusage.status_code == 201 and zusage.json()["data"] == {"response": "vielleicht"}
        ohne = api(vera.user, org, befehle_termine.TERMIN_ANTWORTEN, {**kennung, "response": "zugesagt"})
        assert ohne.status_code == 422 and ohne.json()["detail"] == befehle_termine.NICHT_EINGELADEN

        assert api(vera.user, org, befehle_termine.TERMIN_LOESCHEN, kennung).status_code == 201
        assert not Termin.objects.filter(pk=termin.pk).exists()

    def test_access_token_und_fehler_am_feld(self, org: Any, vera: Any) -> None:
        antwort, anwendung = mit_token(
            vera.user, org, befehle_termine.TERMIN_ANLEGEN, {"title": "Aus der App", "day": morgen(), "all_day": True}
        )
        assert antwort.status_code == 201, antwort.content
        eintrag = protokoll(org, Termin.objects.get(pk=antwort.json()["aggregate_id"]), "create")
        assert (eintrag.changes["weg"], eintrag.changes["anwendung"]) == ("schnittstelle", anwendung)

        ohne_beginn = api(vera.user, org, befehle_termine.TERMIN_ANLEGEN, {"title": "Ohne Zeit", "day": morgen()})
        assert ohne_beginn.status_code == 422
        assert ohne_beginn.json()["errors"] == [
            {"pointer": "/start_time", "detail": "Bitte eine Uhrzeit angeben oder „Ganztägig“ wählen."}
        ]

    def test_umfrage_bis_zur_sitzung(self, org: Any, make_member: Any, karim: Any) -> None:
        planer = make_member(org, [*ANLEGEN, "faction.create", "faction.view_public"], email="planer@example.org")
        inhalt = {
            "title": "Klausurtagung",
            "ask": "auswahl",
            "asked": [str(karim.pk)],
            "proposals": [{"day": morgen(), "start_time": "10:00"}, {"day": uebermorgen(), "start_time": "10:00"}],
        }
        angelegt = api(planer.user, org, befehle_termine.UMFRAGE_ANLEGEN, inhalt)
        assert angelegt.status_code == 201, angelegt.content
        umfrage = Terminumfrage.objects.get(pk=angelegt.json()["aggregate_id"])
        erster = umfrage.vorschlaege.order_by("start").first()
        assert erster is not None
        kennung = {"appointment_poll": str(umfrage.pk)}

        antwort = api(
            karim.user,
            org,
            befehle_termine.UMFRAGE_ANTWORTEN,
            {**kennung, "answers": [{"proposal": str(erster.pk), "choice": "notfalls"}]},
        )
        assert antwort.json()["data"] == {"saved": 1}
        ergaenzt = api(
            planer.user, org, befehle_termine.UMFRAGE_ERGAENZEN, {**kennung, "day": morgen(), "start_time": "19:00"}
        )
        assert ergaenzt.status_code == 201
        assert umfrage.vorschlaege.count() == 3

        als_sitzung = api(
            planer.user,
            org,
            befehle_termine.UMFRAGE_FESTLEGEN,
            {**kennung, "proposal": str(erster.pk), "outcome": "meeting"},
        )
        assert als_sitzung.status_code == 201, als_sitzung.content
        assert als_sitzung.json()["data"]["outcome"] == "meeting"
        umfrage.refresh_from_db()
        assert str(umfrage.faction_meeting_id) == als_sitzung.json()["data"]["meeting"]

        abgeschlossen = api(
            karim.user,
            org,
            befehle_termine.UMFRAGE_ANTWORTEN,
            {**kennung, "answers": [{"proposal": str(erster.pk), "choice": "ja"}]},
        )
        assert abgeschlossen.status_code == 422 and abgeschlossen.json()["detail"] == befehle_termine.NICHT_GEFRAGT
        assert api(planer.user, org, befehle_termine.UMFRAGE_LOESCHEN, kennung).status_code == 201


# =============================================================================
# Ablehnungen
# =============================================================================


class TestAblehnungen:
    def test_ohne_recht_403(self, org: Any, karim: Any) -> None:
        antwort = api(karim.user, org, befehle_termine.TERMIN_ANLEGEN, {"title": "T", "day": morgen(), "all_day": True})
        assert antwort.status_code == 403 and antwort.json()["detail"] == befehle.KEIN_RECHT
        assert not Termin.objects.exists()

    def test_sichtbar_aber_nicht_aenderbar_403(self, org: Any, vera: Any, karim: Any) -> None:
        termin = _termin(org, vera)
        antwort = api(karim.user, org, befehle_termine.TERMIN_AENDERN, {"appointment": str(termin.pk), "title": "X"})
        assert antwort.status_code == 403 and antwort.json()["detail"] == befehle_termine.TERMIN_NICHT_AENDERN

    def test_privater_termin_anderer_404(self, org: Any, vera: Any, karim: Any) -> None:
        termin = _termin(org, vera, visibility=Termin.PRIVAT)
        antwort = api(
            karim.user, org, befehle_termine.TERMIN_ANTWORTEN, {"appointment": str(termin.pk), "response": "zugesagt"}
        )
        assert antwort.status_code == 404 and antwort.json()["detail"] == befehle_termine.TERMIN_UNBEKANNT

    def test_andere_organisation(self, org: Any, vera: Any, make_member: Any) -> None:
        termin = _termin(org, vera)
        fremd = OrganizationFactory()  # type: ignore[no-untyped-call]
        fremdes_mitglied = make_member(fremd, ANLEGEN)
        assert (
            api(
                fremdes_mitglied.user, fremd, befehle_termine.TERMIN_LOESCHEN, {"appointment": str(termin.pk)}
            ).status_code
            == 404
        )
        ohne_zugang = api(fremdes_mitglied.user, org, befehle_termine.TERMIN_LOESCHEN, {"appointment": str(termin.pk)})
        assert ohne_zugang.status_code == 403 and ohne_zugang.json()["detail"] == befehle.KEIN_ZUGANG
        assert Termin.objects.filter(pk=termin.pk).exists()

    @pytest.mark.parametrize(
        "inhalt",
        [
            # "day": morgen ohne Klammern – das Datum erst im Test rechnen, nicht beim Sammeln
            {"title": "T", "day": morgen, "start_time": "1800"},
            {"title": "T", "day": "morgen", "start_time": "18:00"},
            {"title": "T", "day": morgen, "start_time": "18:00", "visibility": "alle"},
        ],
    )
    def test_ungueltiger_inhalt_422(self, org: Any, vera: Any, inhalt: dict[str, Any]) -> None:
        inhalt = {feld: wert() if callable(wert) else wert for feld, wert in inhalt.items()}
        antwort = api(vera.user, org, befehle_termine.TERMIN_ANLEGEN, inhalt)
        assert antwort.status_code == 422
        assert not Termin.objects.exists()


@pytest.mark.parametrize(
    ("name", "fachfunktion"),
    [
        (befehle_termine.TERMIN_ANLEGEN, befehle_termine.termin_anlegen),
        (befehle_termine.TERMIN_AENDERN, befehle_termine.termin_aendern),
        (befehle_termine.TERMIN_LOESCHEN, befehle_termine.termin_loeschen),
        (befehle_termine.TERMIN_ANTWORTEN, befehle_termine.termin_antworten),
        (befehle_termine.UMFRAGE_ANLEGEN, befehle_termine.umfrage_anlegen),
        (befehle_termine.UMFRAGE_ANTWORTEN, befehle_termine.umfrage_antworten),
        (befehle_termine.UMFRAGE_ERGAENZEN, befehle_termine.umfrage_ergaenzen),
        (befehle_termine.UMFRAGE_FESTLEGEN, befehle_termine.umfrage_festlegen),
        (befehle_termine.UMFRAGE_LOESCHEN, befehle_termine.umfrage_loeschen),
        (befehle_termine.UMFRAGE_LINK, befehle_termine.umfrage_link),
        (befehle_termine.UMFRAGE_LINK_WIDERRUFEN, befehle_termine.umfrage_link_widerrufen),
        (befehle_termine.GERAET_ANLEGEN, befehle_termine.geraet_anlegen),
        (befehle_termine.GERAET_ENTFERNEN, befehle_termine.geraet_entfernen),
    ],
)
def test_ein_weg_je_befehl(name: str, fachfunktion: Any) -> None:
    assert ist_freigegebene_fachfunktion(name, fachfunktion)
