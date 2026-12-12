# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Öffentliche Sitzungen der Fraktionen in der gemeinsamen Schnittstelle (Issue #1590).

Der Nachfolger unter ``/api/mandari/v1/fraktionen/`` liefert dasselbe wie die abgekündigte Fraktions-API v1 unter
``/api/public/v1/``: dieselben Sitzungen, dieselben öffentlichen TOPs, dieselben Einstellungen (Ort, Tagesordnung,
Zeitraum, Origins, Cache). Die alte Fraktions-API bleibt und kündigt sich mit ``Deprecation``, ``Sunset`` und ``Link``
an.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.common.tests.factories import OrganizationFactory
from apps.tenants.models import Organization
from apps.work.faction.models import FactionAgendaItem, FactionMeeting, FactionMeetingType, FactionPublicApiAccess
from apps.work.faction.public_api import ABKUENDIGUNG
from insight_core.models import OParlAgendaItem, OParlBody, OParlMeeting, OParlSource

ALT = "/api/public/v1/fraktionen"
NEU = "/api/mandari/v1/fraktionen"

pytestmark = pytest.mark.django_db


@pytest.fixture
def oeffentlich(org: Any) -> FactionMeetingType:
    return FactionMeetingType.objects.create(organization=org, name="Öffentlich", visibility="public")


@pytest.fixture
def intern(org: Any) -> FactionMeetingType:
    return FactionMeetingType.objects.create(organization=org, name="AG", visibility="members")


@pytest.fixture
def zugang(org: Any) -> FactionPublicApiAccess:
    return FactionPublicApiAccess.objects.create(organization=org, is_enabled=True)


def _sitzung(org: Any, art: FactionMeetingType, titel: str, tage: int, **felder: Any) -> FactionMeeting:
    # Sitzungen beginnen zur vollen Minute; die Schnittstelle gibt Zeitpunkte auf Millisekunden genau aus
    start = (timezone.now() + timedelta(days=tage)).replace(second=0, microsecond=0)
    felder.setdefault("status", "planned")
    return FactionMeeting.objects.create(
        organization=org, meeting_type=art, title=titel, start=start, end=start + timedelta(hours=2), **felder
    )


def _top(sitzung: FactionMeeting, nummer: str, titel: str, **felder: Any) -> FactionAgendaItem:
    felder.setdefault("order", int(nummer.split(".")[-1]) if nummer else 0)
    return FactionAgendaItem.objects.create(meeting=sitzung, number=nummer, title=titel, **felder)


def _ris_top(public: bool) -> OParlAgendaItem:
    """TOP im Ratsinformationssystem, auf den sich ein TOP der Fraktion bezieht."""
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


@pytest.fixture
def bestand(org: Any, oeffentlich: FactionMeetingType, intern: FactionMeetingType) -> dict[str, FactionMeeting]:
    """Sitzungen aller Arten: öffentlich, abgesagt, online, Entwurf, interne Art, außerhalb des Zeitraums."""
    kommend = _sitzung(org, oeffentlich, "Fraktionssitzung Dezember", 3, location="Rathaus, Raum 1", meeting_number=12)
    top1 = _top(kommend, "1", "Begrüßung")
    _top(kommend, "1.1", "Protokoll", parent=top1, order=1)
    _top(kommend, "1.2", "Geheimer Unterpunkt", parent=top1, order=2, visibility="internal")
    _top(kommend, "2", "Personalangelegenheit", visibility="internal")
    _top(kommend, "3", "Vorgeschlagener Punkt", proposal_status="proposed")
    _top(kommend, "4", "Haushalt")
    return {
        "kommend": kommend,
        "vergangen": _sitzung(org, oeffentlich, "Fraktionssitzung November", -20, status="completed"),
        "abgesagt": _sitzung(org, oeffentlich, "Abgesagte Sitzung", 10, status="cancelled", location="Rathaus"),
        "online": _sitzung(org, oeffentlich, "Online-Sitzung", 5, is_virtual=True),
        "entwurf": _sitzung(org, oeffentlich, "Entwurf", 4, status="draft"),
        "intern": _sitzung(org, intern, "AG Umwelt", 2),
        "fern": _sitzung(org, oeffentlich, "Sitzung in zwei Jahren", 800),
    }


def _alt_auf_neu(sitzung: dict[str, Any]) -> dict[str, Any]:
    """Felder der Fraktions-API v1 in den Namen des Nachfolgers."""
    return {
        "id": sitzung["id"],
        "titel": sitzung["title"],
        "nummer": sitzung["number"],
        "beginn": sitzung["start"],
        "ende": sitzung["end"],
        "ort": sitzung["location"],
        "online": sitzung["is_virtual"],
        "status": sitzung["status"],
        "abgesagt": sitzung["cancelled"],
    }


def _zeitpunkt(wert: str | None) -> str | None:
    """Zeitpunkt in UTC: v1 liefert UTC, der Nachfolger die Zeitzone der Installation."""
    return datetime.fromisoformat(wert.replace("Z", "+00:00")).astimezone(UTC).isoformat() if wert else None


def _neu_vergleichbar(sitzung: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": sitzung["id"],
        "titel": sitzung["titel"],
        "nummer": sitzung["nummer"],
        "beginn": _zeitpunkt(sitzung["beginn"]),
        "ende": _zeitpunkt(sitzung["ende"]),
        "ort": sitzung["ort"],
        "online": sitzung["online"],
        "status": sitzung["status"],
        "abgesagt": sitzung["abgesagt"],
    }


def _alt_vergleichbar(sitzung: dict[str, Any]) -> dict[str, Any]:
    werte = _alt_auf_neu(sitzung)
    for feld in ("beginn", "ende"):
        werte[feld] = _zeitpunkt(werte[feld])
    return werte


def _flach(tagesordnung: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Verschachtelte Tagesordnung des Nachfolgers so flach, wie die Fraktions-API v1 sie liefert."""
    flach: list[dict[str, str]] = []
    for punkt in tagesordnung:
        flach.append({"number": punkt["nummer"], "title": punkt["titel"]})
        flach.extend({"number": unter["nummer"], "title": unter["titel"]} for unter in punkt["unterpunkte"])
    return flach


class TestGleichwertigkeit:
    def test_dieselben_sitzungen_mit_denselben_angaben(
        self, client: Any, zugang: FactionPublicApiAccess, bestand: dict[str, FactionMeeting]
    ) -> None:
        alt = client.get(f"{ALT}/{zugang.token}/sitzungen/").json()
        neu = client.get(f"{NEU}/{zugang.token}/sitzungen/").json()

        assert [_alt_vergleichbar(s) for s in alt["meetings"]] == [_neu_vergleichbar(s) for s in neu["data"]]
        assert neu["meta"] == {"total": alt["count"], "limit": 100, "offset": 0}
        assert neu["organisation"] == alt["organization"]
        titel = [s["titel"] for s in neu["data"]]
        assert titel == [
            "Fraktionssitzung November",
            "Fraktionssitzung Dezember",
            "Online-Sitzung",
            "Abgesagte Sitzung",
        ]
        assert neu["data"][2]["ort"] == "Online"
        assert neu["data"][3]["abgesagt"] is True
        assert neu["data"][1]["adresse"] == f"http://testserver{NEU}/{zugang.token}/sitzungen/{bestand['kommend'].pk}/"

    def test_dieselbe_oeffentliche_tagesordnung(
        self, client: Any, zugang: FactionPublicApiAccess, bestand: dict[str, FactionMeeting]
    ) -> None:
        sitzung = bestand["kommend"]
        alt = client.get(f"{ALT}/{zugang.token}/sitzungen/{sitzung.pk}/").json()
        neu = client.get(f"{NEU}/{zugang.token}/sitzungen/{sitzung.pk}/").json()

        assert _flach(neu["tagesordnung"]) == alt["agenda"]
        assert neu["tagesordnung"] == [
            {"nummer": "1", "titel": "Begrüßung", "unterpunkte": [{"nummer": "1.1", "titel": "Protokoll"}]},
            {"nummer": "4", "titel": "Haushalt", "unterpunkte": []},
        ]
        assert _neu_vergleichbar(neu) == _alt_vergleichbar(alt)
        assert neu["organisation"] == alt["organization"]
        inhalt = str(neu)
        for geheim in ("Geheimer Unterpunkt", "Personalangelegenheit", "Vorgeschlagener Punkt"):
            assert geheim not in inhalt

    def test_einstellungen_ort_und_tagesordnung_gelten_fuer_beide(
        self, client: Any, zugang: FactionPublicApiAccess, bestand: dict[str, FactionMeeting]
    ) -> None:
        zugang.show_location = False
        zugang.show_agenda = False
        zugang.save()
        sitzung = bestand["kommend"]
        alt = client.get(f"{ALT}/{zugang.token}/sitzungen/{sitzung.pk}/").json()
        neu = client.get(f"{NEU}/{zugang.token}/sitzungen/{sitzung.pk}/").json()

        assert alt["location"] == neu["ort"] == ""
        assert "agenda" not in alt
        assert neu["tagesordnung"] is None
        assert "Rathaus" not in str(client.get(f"{NEU}/{zugang.token}/sitzungen/").json())

    def test_zeitraum_der_fraktion(
        self, client: Any, zugang: FactionPublicApiAccess, bestand: dict[str, FactionMeeting]
    ) -> None:
        zugang.past_days = 10
        zugang.future_days = 4
        zugang.save()
        alt = [s["title"] for s in client.get(f"{ALT}/{zugang.token}/sitzungen/").json()["meetings"]]
        neu = [s["titel"] for s in client.get(f"{NEU}/{zugang.token}/sitzungen/").json()["data"]]
        assert alt == neu == ["Fraktionssitzung Dezember"]
        # Einzelne Sitzungen bleiben wie bisher auch außerhalb des Zeitraums abrufbar
        fern = bestand["fern"]
        assert client.get(f"{ALT}/{zugang.token}/sitzungen/{fern.pk}/").status_code == 200
        assert client.get(f"{NEU}/{zugang.token}/sitzungen/{fern.pk}/").status_code == 200

    def test_punkte_aus_dem_nichtoeffentlichen_teil_des_rates_in_keinem_weg(
        self, client: Any, zugang: FactionPublicApiAccess, bestand: dict[str, FactionMeeting]
    ) -> None:
        # Auch wenn die Fraktion sie in den öffentlichen Teil verschoben hat (wie bei work:lesen)
        sitzung = bestand["kommend"]
        begruessung = sitzung.agenda_items.get(number="1")
        _top(
            sitzung,
            "1.3",
            "Unterpunkt aus dem NÖ-Teil",
            parent=begruessung,
            order=3,
            related_agenda_item=_ris_top(False),
        )
        _top(sitzung, "5", "Vergabe aus dem NÖ-Teil", related_agenda_item=_ris_top(False))
        _top(sitzung, "6", "Radweg", related_agenda_item=_ris_top(True))
        alt = client.get(f"{ALT}/{zugang.token}/sitzungen/{sitzung.pk}/").json()
        neu = client.get(f"{NEU}/{zugang.token}/sitzungen/{sitzung.pk}/").json()

        assert [top["nummer"] for top in neu["tagesordnung"]] == ["1", "4", "6"]
        assert neu["tagesordnung"][0]["unterpunkte"] == [{"nummer": "1.1", "titel": "Protokoll"}]
        assert _flach(neu["tagesordnung"]) == alt["agenda"]
        assert "NÖ-Teil" not in str(alt) + str(neu)

    def test_zeitraum_und_seiten(
        self, client: Any, zugang: FactionPublicApiAccess, bestand: dict[str, FactionMeeting]
    ) -> None:
        def titel(**parameter: Any) -> list[str]:
            return [s["titel"] for s in client.get(f"{NEU}/{zugang.token}/sitzungen/", parameter).json()["data"]]

        assert titel(zeitraum="kommende") == ["Fraktionssitzung Dezember", "Online-Sitzung", "Abgesagte Sitzung"]
        assert titel(zeitraum="vergangene") == ["Fraktionssitzung November"]
        seite = client.get(f"{NEU}/{zugang.token}/sitzungen/", {"limit": 1, "offset": 1}).json()
        assert [s["titel"] for s in seite["data"]] == ["Fraktionssitzung Dezember"]
        assert seite["meta"] == {"total": 4, "limit": 1, "offset": 1}
        # Weiter hinten als PostgreSQL zählen kann: leere Seite statt Serverfehler, wie bei den Abfragen von Work
        zu_weit = client.get(f"{NEU}/{zugang.token}/sitzungen/", {"offset": 2**63})
        assert zu_weit.status_code == 200 and zu_weit.json()["data"] == []

    @pytest.mark.parametrize("sitzung", ["entwurf", "intern"])
    def test_nicht_oeffentliche_sitzungen_in_keinem_weg(
        self, client: Any, zugang: FactionPublicApiAccess, bestand: dict[str, FactionMeeting], sitzung: str
    ) -> None:
        pk = bestand[sitzung].pk
        assert client.get(f"{ALT}/{zugang.token}/sitzungen/{pk}/").status_code == 404
        antwort = client.get(f"{NEU}/{zugang.token}/sitzungen/{pk}/")
        assert antwort.status_code == 404
        assert antwort["Content-Type"].startswith("application/problem+json")
        assert antwort["Access-Control-Allow-Origin"] == "*"
        assert antwort["Cache-Control"] == "no-store"

    def test_fremde_sitzung_nicht(
        self, client: Any, zugang: FactionPublicApiAccess, bestand: dict[str, FactionMeeting]
    ) -> None:
        andere = cast(Organization, OrganizationFactory(name="Andere Fraktion", slug="andere-fraktion"))  # type: ignore[no-untyped-call]
        art = FactionMeetingType.objects.create(organization=andere, name="Öffentlich", visibility="public")
        fremd = _sitzung(andere, art, "Fremde Sitzung", 3)
        assert client.get(f"{ALT}/{zugang.token}/sitzungen/{fremd.pk}/").status_code == 404
        assert client.get(f"{NEU}/{zugang.token}/sitzungen/{fremd.pk}/").status_code == 404


class TestZugang:
    @pytest.mark.parametrize("fall", ["unbekannt", "abgeschaltet", "organisation_inaktiv"])
    def test_ohne_gueltigen_zugang_404_in_beiden_wegen(
        self, client: Any, org: Any, zugang: FactionPublicApiAccess, fall: str
    ) -> None:
        token = zugang.token
        if fall == "unbekannt":
            token = "gibt-es-nicht"
        elif fall == "abgeschaltet":
            zugang.is_enabled = False
            zugang.save()
        else:
            type(org).objects.filter(pk=org.pk).update(is_active=False)
        for pfad in ("", "sitzungen/"):
            assert client.get(f"{ALT}/{token}/{pfad}").status_code == 404
            antwort = client.get(f"{NEU}/{token}/{pfad}")
            assert antwort.status_code == 404
            assert antwort.json()["detail"] == "Unbekannter oder abgeschalteter Zugang."

    def test_einstieg(self, client: Any, org: Any, zugang: FactionPublicApiAccess) -> None:
        antwort = client.get(f"{NEU}/{zugang.token}/")
        assert antwort.status_code == 200
        assert antwort.json() == {
            "organisation": {"name": org.name},
            "sitzungen": f"http://testserver{NEU}/{zugang.token}/sitzungen/",
            "vergangene_tage": zugang.past_days,
            "kommende_tage": zugang.future_days,
            "tagesordnung": True,
        }

    def test_abrufe_zaehlen_gemeinsam(self, client: Any, zugang: FactionPublicApiAccess) -> None:
        client.get(f"{ALT}/{zugang.token}/sitzungen/")
        client.get(f"{NEU}/{zugang.token}/sitzungen/")
        client.get(f"{NEU}/{zugang.token}/")
        zugang.refresh_from_db()
        assert zugang.request_count == 3
        assert zugang.last_request_at is not None


class TestKopfzeilen:
    def test_cors_und_cache_wie_bisher(self, client: Any, zugang: FactionPublicApiAccess) -> None:
        zugang.cache_seconds = 600
        zugang.save()
        for basis in (ALT, NEU):
            antwort = client.get(f"{basis}/{zugang.token}/sitzungen/")
            assert antwort["Access-Control-Allow-Origin"] == "*"
            assert antwort["Cache-Control"] == "public, max-age=600"
            assert antwort["X-Content-Type-Options"] == "nosniff"

    def test_erlaubte_origins(self, client: Any, zugang: FactionPublicApiAccess) -> None:
        zugang.allowed_origins = "https://fraktion.example.org"
        zugang.save()
        for basis in (ALT, NEU):
            erlaubt = client.get(f"{basis}/{zugang.token}/sitzungen/", HTTP_ORIGIN="https://fraktion.example.org")
            assert erlaubt["Access-Control-Allow-Origin"] == "https://fraktion.example.org"
            assert "Origin" in erlaubt["Vary"]
            fremd = client.get(f"{basis}/{zugang.token}/sitzungen/", HTTP_ORIGIN="https://fremd.example.org")
            assert "Access-Control-Allow-Origin" not in fremd
            # Auch ohne passenden Origin hängt die Antwort vom Origin ab: kein Cache darf sie weitergeben
            ohne = client.get(f"{basis}/{zugang.token}/sitzungen/")
            assert "Origin" in fremd["Vary"] and "Origin" in ohne["Vary"]

    def test_ohne_cache(self, client: Any, zugang: FactionPublicApiAccess) -> None:
        zugang.cache_seconds = 0
        zugang.save()
        assert client.get(f"{NEU}/{zugang.token}/sitzungen/")["Cache-Control"] == "no-store"

    def test_preflight(self, client: Any, zugang: FactionPublicApiAccess, bestand: dict[str, FactionMeeting]) -> None:
        for pfad in ("", "sitzungen/", f"sitzungen/{bestand['kommend'].pk}/"):
            antwort = client.options(f"{NEU}/{zugang.token}/{pfad}")
            assert antwort.status_code == 204
            assert antwort["Access-Control-Allow-Origin"] == "*"
            assert antwort["Access-Control-Allow-Methods"] == "GET, OPTIONS"
            alt = client.options(f"{ALT}/{zugang.token}/{pfad}")
            assert alt.status_code == 204 and alt["Access-Control-Allow-Origin"] == "*"
            assert alt["Deprecation"] == "@1797292800"
            assert alt["Link"] == f'<{NEU}/{zugang.token}/{pfad}>; rel="successor-version"'

    def test_ungueltige_adressen_als_problem(self, client: Any, zugang: FactionPublicApiAccess) -> None:
        # Auch eine falsche Sitzungskennung oder ein Token mit fremden Zeichen bleibt im Browser lesbar
        for pfad, status in ((f"{zugang.token}/sitzungen/keine-kennung/", 422), ("kein%20token/", 404)):
            antwort = client.get(f"{NEU}/{pfad}")
            assert antwort.status_code == status, pfad
            assert antwort["Content-Type"].startswith("application/problem+json"), pfad
            assert antwort["Access-Control-Allow-Origin"] == "*", pfad
            assert antwort["Cache-Control"] == "no-store", pfad

    def test_zeitpunkte_in_ortszeit(self, client: Any, org: Any, oeffentlich: FactionMeetingType, zugang: Any) -> None:
        beginn = datetime(2027, 12, 14, 17, 0, tzinfo=UTC)  # 18:00 in Berlin
        sitzung = FactionMeeting.objects.create(
            organization=org, meeting_type=oeffentlich, title="Dezember", start=beginn, status="planned"
        )
        neu = client.get(f"{NEU}/{zugang.token}/sitzungen/{sitzung.pk}/").json()
        assert neu["beginn"] == "2027-12-14T18:00:00+01:00"

    def test_nachfolger_ohne_abkuendigung(self, client: Any, zugang: FactionPublicApiAccess) -> None:
        antwort = client.get(f"{NEU}/{zugang.token}/sitzungen/")
        assert "Deprecation" not in antwort and "Sunset" not in antwort


class TestAbkuendigung:
    def test_jede_antwort_der_alten_api_nennt_wegfall_und_nachfolger(
        self, client: Any, zugang: FactionPublicApiAccess, bestand: dict[str, FactionMeeting]
    ) -> None:
        sitzung = bestand["kommend"].pk
        unbekannt = uuid4()
        token = zugang.token
        erwartet = {
            f"{ALT}/{token}/": (f"{NEU}/{token}/", 200),
            f"{ALT}/{token}/sitzungen/": (f"{NEU}/{token}/sitzungen/", 200),
            f"{ALT}/{token}/sitzungen/{sitzung}/": (f"{NEU}/{token}/sitzungen/{sitzung}/", 200),
            "/api/public/v1/openapi.json": ("/api/openapi.json", 200),
            f"{ALT}/gibt-es-nicht/sitzungen/": (f"{NEU}/gibt-es-nicht/sitzungen/", 404),
            f"{ALT}/{token}/sitzungen/{unbekannt}/": (f"{NEU}/{token}/sitzungen/{unbekannt}/", 404),
        }
        for alt, (nachfolger, status) in erwartet.items():
            antwort = client.get(alt)
            assert antwort.status_code == status, alt
            assert antwort["Deprecation"] == "@1797292800", alt
            assert antwort["Sunset"] == "Wed, 30 Jun 2027 00:00:00 GMT", alt
            assert antwort["Link"] == f'<{nachfolger}>; rel="successor-version"', alt
            assert antwort["Access-Control-Expose-Headers"] == "Deprecation, Sunset, Link", alt
            # Der Nachfolger antwortet unter der Adresse aus dem Link genauso
            assert client.get(nachfolger).status_code == status, nachfolger

    def test_falsche_adressen_der_alten_api(self, client: Any, zugang: FactionPublicApiAccess) -> None:
        # Keine Route passt: JSON-404 mit CORS und Abkündigung statt der HTML-Seite
        antwort = client.get(f"{ALT}/{zugang.token}/sitzungen/keine-kennung/")
        assert antwort.status_code == 404 and antwort.json()["error"] == "not_found"
        assert antwort["Access-Control-Allow-Origin"] == "*"
        assert antwort["Deprecation"] == "@1797292800"
        assert antwort["Link"] == f'<{NEU}/{zugang.token}/sitzungen/keine-kennung/>; rel="successor-version"'
        # Sonderzeichen landen kodiert im Link
        assert client.get(f"{ALT}/a%3Eb%20c/")["Link"] == f'<{NEU}/a%3Eb%20c/>; rel="successor-version"'
        # Ohne Schrägstrich am Ende leitet Django wie bisher weiter
        weiter = client.get(f"{ALT}/{zugang.token}")
        assert weiter.status_code == 301 and weiter["Location"].endswith(f"{ALT}/{zugang.token}/")

    def test_frist_nach_release_politik(self) -> None:
        # Abschnitt 6: Die Fraktions-API v1 kündigt Brüche sechs Monate vorher an
        assert ABKUENDIGUNG.sunset - ABKUENDIGUNG.deprecated_at >= timedelta(days=182)

    def test_alte_beschreibung_markiert_jede_operation(self, client: Any) -> None:
        schema = client.get("/api/public/v1/openapi.json").json()
        operationen = [op for pfad in schema["paths"].values() for op in pfad.values()]
        assert operationen and all(op["deprecated"] is True for op in operationen)
        assert "/api/mandari/v1/fraktionen/" in schema["info"]["description"]


class TestBeschreibung:
    def test_bereich_in_der_gemeinsamen_beschreibung(self, client: Any) -> None:
        beschreibung = client.get("/api/openapi.json").json()
        pfade = {pfad for pfad in beschreibung["paths"] if pfad.startswith(NEU)}
        assert pfade == {
            f"{NEU}/{{zugang}}/",
            f"{NEU}/{{zugang}}/sitzungen/",
            f"{NEU}/{{zugang}}/sitzungen/{{sitzung}}/",
        }
        for pfad in pfade:
            operationen = beschreibung["paths"][pfad]
            assert set(operationen) == {"get"}, "Preflight gehört nicht in die Beschreibung"
            assert "security" not in operationen["get"], "ohne Anmeldung"
        assert "OeffentlicheSitzungMitTagesordnung" in beschreibung["components"]["schemas"]

    def test_bereich_im_einstieg(self, client: Any) -> None:
        bereiche = {bereich["key"]: bereich for bereich in client.get("/api/").json()["areas"]}
        assert bereiche["fraktionen"]["entry"].endswith(f"{NEU}/{{zugang}}/")


class TestEinstellungen:
    @pytest.mark.parametrize("ansicht", ["", "?ansicht=bisher"])
    def test_seite_zeigt_nachfolger_und_frist_der_alten_adresse(
        self, org: Any, make_member: Any, client_for: Any, zugang: FactionPublicApiAccess, ansicht: str
    ) -> None:
        org.work_new_design = True
        org.save()
        admin = make_member(org, [], email="admin@example.org", is_admin=True)
        antwort = client_for(admin.user).get(f"{reverse('work:organization_api_settings', args=[org.slug])}{ansicht}")
        assert antwort.status_code == 200
        html = antwort.content.decode()
        assert f"{NEU}/{zugang.token}/" in html
        assert f"{NEU}/{zugang.token}/sitzungen/?zeitraum=kommende" in html
        assert f"{ALT}/{zugang.token}/" in html
        assert "30.06.2027" in html
        # Das Snippet liest die Felder des Nachfolgers und lädt alle Seiten, bevor es filtert
        assert "seite.data" in html and "s.beginn" in html and "data.meetings" not in html
        assert "?zeitraum=kommende&amp;limit=200&amp;offset=" in html and "seite.meta.total" in html
