# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Eigene Domain eines Kommunenportals (Epic #2040): Zuordnung, Weiterleitungen, kanonische Adressen, Sitemaps, Links in
Mails und die Prüfung von DNS und Zertifikat.
"""

from __future__ import annotations

import json
import re
import socket
from collections.abc import Callable
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import DatabaseError
from django.test import Client
from django.utils import timezone

from insight_core import portaldomains
from insight_core.models import Kommunenportal, OParlBody, OParlMeeting, OParlPaper, OParlSource, PortalDomain
from insight_core.services import indexnow, portaldomain_pruefung, vorgang_abo

pytestmark = pytest.mark.django_db

HOST = "ris.beispielstadt.example"
SITE = "https://mandari.example.org"
ABMELDEN = "/insight/vorgaenge/abo/abmelden/0b6f2f3e-3d0f-4a53-9d9c-0d8f0f3b8a11/"
PFLICHT = {
    "impressum_url": "https://www.beispielstadt.example/impressum",
    "datenschutz_url": "https://www.beispielstadt.example/datenschutz",
    "barrierefreiheit_url": "https://www.beispielstadt.example/barrierefreiheit",
}


@pytest.fixture(autouse=True)
def _umgebung(settings: Any) -> Any:
    settings.SITE_URL = SITE
    settings.ALLOWED_HOSTS = ["testserver", "mandari.example.org"]
    cache.clear()
    yield
    cache.clear()


def _kommune(name: str, slug: str) -> OParlBody:
    source = OParlSource.objects.create(name=f"RIS {name}", url=f"https://ris.example.org/{slug}/system")
    return OParlBody.objects.create(
        external_id=f"https://ris.example.org/{slug}",
        source=source,
        name=f"Stadt {name}",
        display_name=name,
        slug=slug,
        last_sync=timezone.now(),
    )


@pytest.fixture
def kommune(db: Any) -> OParlBody:
    return _kommune("Beispielstadt", "beispielstadt")


@pytest.fixture
def andere(db: Any) -> OParlBody:
    return _kommune("Nachbarstadt", "nachbarstadt")


def _domain(
    kommune: OParlBody, host: str = HOST, *, aktiv: bool = True, bestaetigt: bool = True, erreichbar: bool = True
) -> PortalDomain:
    portal, _ = Kommunenportal.objects.get_or_create(body=kommune, defaults={**PFLICHT, "aktiv": aktiv})
    domain = PortalDomain(portal=portal, host=host)
    domain.full_clean()
    domain.save()
    vorher = timezone.now() - timedelta(hours=1)
    PortalDomain.objects.filter(pk=domain.pk).update(
        bestaetigt_am=vorher if bestaetigt else None, erreichbar_am=vorher if erreichbar else None
    )
    domain.refresh_from_db()
    portaldomains._stand = None
    return domain


def _vorgang(kommune: OParlBody) -> OParlPaper:
    return OParlPaper.objects.create(
        external_id=f"{kommune.external_id}/paper/1", body=kommune, name="Radweg Hammer Straße", reference="V/1/2026"
    )


@pytest.fixture
def client() -> Client:
    return Client(HTTP_HOST=HOST, HTTP_X_FORWARDED_PROTO="https")


class TestEintrag:
    @pytest.mark.parametrize(
        ("eingabe", "host"),
        [
            ("RIS.Beispielstadt.de", "ris.beispielstadt.de"),
            ("https://ris.beispielstadt.de/start", "ris.beispielstadt.de"),
            ("ris.müllheim.de.", "ris.xn--mllheim-n2a.de"),
        ],
    )
    def test_host_wird_vereinheitlicht(self, kommune: OParlBody, eingabe: str, host: str) -> None:
        assert _domain(kommune, eingabe).host == host

    @pytest.mark.parametrize(
        "eingabe",
        ["beispielstadt", "ris.beispiel stadt.de", "ris.de:8000", "1.2.3.4", "*.stadt.de", "https://[ris.stadt.de"],
    )
    def test_kein_hostname(self, kommune: OParlBody, eingabe: str) -> None:
        with pytest.raises(ValidationError):
            _domain(kommune, eingabe)

    def test_adresse_der_installation_ist_vergeben(self, kommune: OParlBody) -> None:
        with pytest.raises(ValidationError, match="nutzt die Installation"):
            _domain(kommune, "mandari.example.org")

    def test_genau_eine_hauptadresse(self, kommune: OParlBody) -> None:
        erste, zweite = _domain(kommune), _domain(kommune, "rat.beispielstadt.example")
        assert (erste.haupt, zweite.haupt) == (True, False)

        zweite.haupt = True
        zweite.save()

        erste.refresh_from_db()
        assert not erste.haupt

    def test_teilweises_speichern_waehlt_keine_hauptadresse(self, kommune: OParlBody) -> None:
        erste, zweite = _domain(kommune), _domain(kommune, "rat.beispielstadt.example")
        zweite.haupt = True
        zweite.save()

        erste.save(update_fields=["hinweis"])  # erste.haupt ist hier noch der alte Stand

        zweite.refresh_from_db()
        assert zweite.haupt

    def test_neuer_name_wird_neu_geprueft(self, kommune: OParlBody) -> None:
        domain = _domain(kommune)
        domain.host = "neu.beispielstadt.example"
        domain.save()
        assert domain.bestaetigt_am is None and domain.erreichbar_am is None and domain.stand == "wartet auf das DNS"


class TestAnfragen:
    def test_domain_zeigt_das_portal_der_kommune(self, client: Client, kommune: OParlBody) -> None:
        _domain(kommune)

        assert client.get("/")["Location"] == "/insight/"
        antwort = client.get("/insight/")

        assert antwort.status_code == 200
        portal = antwort.context["insight_portal"]
        assert portal.body == kommune and portal.via_host and portal.eigene_domain
        html = antwort.content.decode()
        assert "Anmelden" not in html and "/accounts/" not in html

    def test_unbekannte_und_unbestaetigte_domains_bleiben_abgewiesen(self, client: Client, kommune: OParlBody) -> None:
        assert client.get("/insight/").status_code == 400
        _domain(kommune, bestaetigt=False, erreichbar=False)
        assert client.get("/insight/").status_code == 400

    @pytest.mark.parametrize(
        "pfad", ["/work/", "/admin/", "/session/", "/api/", "/oparl/v1/system", "/metrics/", "/gibt-es-nicht/"]
    )
    def test_nur_das_buergerportal(self, client: Client, kommune: OParlBody, pfad: str) -> None:
        _domain(kommune)
        assert client.get(pfad).status_code == 404

    def test_anmeldung_bei_der_installation(self, client: Client, kommune: OParlBody) -> None:
        _domain(kommune)
        assert client.get("/accounts/login/?next=/insight/")["Location"] == f"{SITE}/accounts/login/?next=/insight/"

    def test_weitere_domain_leitet_auf_die_hauptadresse(self, kommune: OParlBody) -> None:
        _domain(kommune)
        _domain(kommune, "rat.beispielstadt.example")

        antwort = Client(HTTP_HOST="rat.beispielstadt.example").get("/insight/termine/?page=2")

        # Nichts, was sich der Browser merkt: Nach einem Wechsel der Hauptadresse liefe es sonst im Kreis
        assert antwort.status_code == 302 and antwort["Cache-Control"] == "no-store"
        assert antwort["Location"] == f"https://{HOST}/insight/termine/?page=2"

    def test_hauptadresse_ohne_zertifikat_leitet_noch_nicht(self, kommune: OParlBody) -> None:
        _domain(kommune, erreichbar=False)
        _domain(kommune, "rat.beispielstadt.example")
        assert Client(HTTP_HOST="rat.beispielstadt.example").get("/insight/").status_code == 200

    @pytest.mark.parametrize(
        ("pfad", "ziel"),
        [
            ("/", "/insight/k/beispielstadt/"),
            ("/insight/", "/insight/k/beispielstadt/"),
            ("/insight/termine/?page=2", "/insight/k/beispielstadt/termine/?page=2"),
            # Links in schon verschickten Mails führen weiter zu ihrer Seite
            (ABMELDEN, ABMELDEN),
            ("/admin/", "/insight/k/beispielstadt/"),
        ],
    )
    def test_nicht_freigeschaltetes_portal_fuehrt_ins_gemeinsame(
        self, client: Client, kommune: OParlBody, pfad: str, ziel: str
    ) -> None:
        _domain(kommune, aktiv=False)
        antwort = client.get(pfad)
        assert antwort.status_code == 302 and antwort["Location"] == SITE + ziel

    def test_kennung_und_zertifikatsfrage(self, client: Client, kommune: OParlBody) -> None:
        domain = _domain(kommune, erreichbar=False)
        assert client.get(portaldomains.KENNUNG_PFAD).content.decode() == str(domain.pk)

        # Der Webserver fragt unter dem internen Namen des Dienstes, der nicht in ALLOWED_HOSTS steht
        webserver = Client(HTTP_HOST="mandari:8000")
        assert webserver.get(portaldomains.ZERTIFIKAT_PFAD, {"domain": HOST}).status_code == 200
        assert webserver.get(portaldomains.ZERTIFIKAT_PFAD, {"domain": "fremd.example"}).status_code == 404
        assert client.get(portaldomains.ZERTIFIKAT_PFAD, {"domain": HOST}).status_code == 404

    def test_formular_mit_csrf_schutz(self, kommune: OParlBody) -> None:
        """Die Herkunftsprüfung vergleicht mit dem Host der Anfrage; die Domain braucht keinen Eintrag."""
        _domain(kommune)
        client = Client(HTTP_HOST=HOST, HTTP_X_FORWARDED_PROTO="https", enforce_csrf_checks=True)
        client.get("/feedback/")
        marke = client.cookies[next(name for name in client.cookies if "csrf" in name)].value
        daten = {"csrfmiddlewaretoken": marke}
        assert client.post("/feedback/", daten, HTTP_ORIGIN=f"https://{HOST}").status_code != 403
        assert client.post("/feedback/", daten, HTTP_ORIGIN="https://fremd.example").status_code == 403

    def test_ausfall_der_datenbank_behaelt_die_domains(
        self, client: Client, kommune: OParlBody, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _domain(kommune)
        assert HOST in portaldomains.karte()

        def kaputt() -> Any:
            raise DatabaseError("weg")

        monkeypatch.setattr(portaldomains, "_lesen", kaputt)
        stand = portaldomains._stand
        assert stand is not None
        monkeypatch.setattr(portaldomains, "_stand", (stand[0] - 3600, stand[1]))
        assert HOST in portaldomains.karte()


class TestAdressen:
    def test_kanonische_adresse_liegt_auf_der_domain(self, client: Client, kommune: OParlBody) -> None:
        _domain(kommune)
        vorgang = _vorgang(kommune)
        erwartet = f'<link rel="canonical" href="https://{HOST}/insight/vorgaenge/{vorgang.pk}/">'

        assert erwartet in client.get(f"/insight/vorgaenge/{vorgang.pk}/").content.decode()
        # Dieselbe Seite im gemeinsamen Bürgerportal nennt die Domain der Kommune als Original
        gemeinsam = Client().get(f"/insight/vorgaenge/{vorgang.pk}/").content.decode()
        assert erwartet in gemeinsam

    def test_ohne_erreichbare_domain_bleibt_die_installation(self, kommune: OParlBody) -> None:
        _domain(kommune, erreichbar=False)
        vorgang = _vorgang(kommune)
        html = Client().get(f"/insight/vorgaenge/{vorgang.pk}/").content.decode()
        assert f'<link rel="canonical" href="{SITE}/insight/vorgaenge/{vorgang.pk}/">' in html

    def test_listen_haben_die_kurze_adresse(self, client: Client, kommune: OParlBody) -> None:
        _domain(kommune)

        assert client.get("/insight/k/beispielstadt/")["Location"] == f"https://{HOST}/insight/"
        umleitung = client.get("/insight/k/beispielstadt/vorgaenge/?page=2")
        assert umleitung.status_code == 301
        assert umleitung["Location"] == f"https://{HOST}/insight/vorgaenge/?page=2"

        liste = client.get("/insight/vorgaenge/")
        assert f'<link rel="canonical" href="https://{HOST}/insight/vorgaenge/">' in liste.content.decode()
        gemeinsam = Client().get("/insight/k/beispielstadt/vorgaenge/").content.decode()
        assert f'<link rel="canonical" href="https://{HOST}/insight/vorgaenge/">' in gemeinsam

    def test_blaetterseiten_bleiben_im_index(self, client: Client, kommune: OParlBody) -> None:
        _domain(kommune)
        for nummer in range(60):
            OParlPaper.objects.create(
                external_id=f"https://ris.example.org/p/{nummer}", body=kommune, name=f"V {nummer}"
            )

        html = client.get("/insight/vorgaenge/?page=2").content.decode()
        assert f'<link rel="canonical" href="https://{HOST}/insight/vorgaenge/?page=2">' in html
        assert "noindex" in client.get("/insight/vorgaenge/?type=antrag").content.decode()
        # Im gemeinsamen Portal bleibt die Seite im Index und nennt dieselbe Adresse
        gemeinsam = Client().get("/insight/k/beispielstadt/vorgaenge/?page=2").content.decode()
        assert f'<link rel="canonical" href="https://{HOST}/insight/vorgaenge/?page=2">' in gemeinsam
        # Die Beschlussumsetzung hat keine Adresse je Seite
        assert "noindex" in client.get("/insight/beschluesse/umsetzung/?page=2").content.decode()

    @pytest.mark.parametrize("seite", ["vorgang", "liste", "kommune"])
    def test_strukturierte_daten_sind_unter_beiden_adressen_gleich(
        self, client: Client, kommune: OParlBody, seite: str
    ) -> None:
        _domain(kommune)
        vorgang = _vorgang(kommune)
        eigen, gemeinsam = {
            "vorgang": (f"/insight/vorgaenge/{vorgang.pk}/", f"/insight/vorgaenge/{vorgang.pk}/"),
            "liste": ("/insight/vorgaenge/", "/insight/k/beispielstadt/vorgaenge/"),
            "kommune": ("/insight/", "/insight/k/beispielstadt/"),
        }[seite]

        def daten(antwort: Any) -> list[Any]:
            html = antwort.content.decode()
            return [
                json.loads(teil) for teil in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html)
            ]

        erwartet = daten(client.get(eigen))
        assert erwartet and SITE not in json.dumps(erwartet)
        assert daten(Client().get(gemeinsam)) == erwartet

    def test_strukturierte_daten_nennen_die_kommune(self, client: Client, kommune: OParlBody) -> None:
        _domain(kommune)
        html = client.get(f"/insight/vorgaenge/{_vorgang(kommune).pk}/").content.decode()
        assert '"@type": "GovernmentOrganization"' in html
        assert "mandari Insight" not in html.split("<body")[0]

    def test_mails_und_meldungen(self, kommune: OParlBody, andere: OParlBody) -> None:
        _domain(kommune)
        assert portaldomains.basis_der_kommune(kommune.pk) == f"https://{HOST}"
        assert portaldomains.basis_der_kommune(andere.pk) == SITE
        assert vorgang_abo._basis(_vorgang(kommune)) == f"https://{HOST}"
        assert vorgang_abo._basis() == SITE


class TestSitemaps:
    def test_jede_kommune_steht_in_genau_einem_index(
        self, client: Client, kommune: OParlBody, andere: OParlBody
    ) -> None:
        _domain(kommune)

        eigener = client.get("/sitemap-insight-index.xml").content.decode()
        gemeinsamer = Client().get("/sitemap-insight-index.xml").content.decode()

        assert f"https://{HOST}/sitemap-insight-beispielstadt.xml" in eigener and "nachbarstadt" not in eigener
        assert f"{SITE}/sitemap-insight-nachbarstadt.xml" in gemeinsamer and "beispielstadt" not in gemeinsamer

    def test_sitemap_der_kommune(self, client: Client, kommune: OParlBody, andere: OParlBody) -> None:
        _domain(kommune)

        xml = client.get("/sitemap-insight-beispielstadt.xml").content.decode()
        assert f"<loc>https://{HOST}/insight/</loc>" in xml
        assert f"<loc>https://{HOST}/insight/vorgaenge/</loc>" in xml
        assert "/k/beispielstadt/vorgaenge/" not in xml

        assert client.get("/sitemap-insight-nachbarstadt.xml").status_code == 404
        assert client.get(f"/sitemap-insight-{andere.pk}.xml").status_code == 404
        assert client.get(f"/sitemap-insight-{kommune.pk}.xml")["Location"] == "/sitemap-insight-beispielstadt.xml"
        umleitung = Client().get("/sitemap-insight-beispielstadt.xml")
        assert umleitung.status_code == 301
        assert umleitung["Location"] == f"https://{HOST}/sitemap-insight-beispielstadt.xml"

    def test_ohne_zertifikat_schon_nur_die_eigene_kommune(
        self, client: Client, kommune: OParlBody, andere: OParlBody
    ) -> None:
        _domain(kommune, erreichbar=False)
        index = client.get("/sitemap-insight-index.xml").content.decode()
        assert f"{SITE}/sitemap-insight-beispielstadt.xml" in index and "nachbarstadt" not in index
        assert client.get("/sitemap-insight-nachbarstadt.xml").status_code == 404

    def test_robots(self, client: Client, kommune: OParlBody) -> None:
        _domain(kommune)
        assert f"Sitemap: https://{HOST}/sitemap-insight-index.xml" in client.get("/robots.txt").content.decode()


def test_indexnow_meldet_je_host(kommune: OParlBody, settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    settings.INDEXNOW_KEY = "a" * 32
    _domain(kommune)
    gemeldet: list[dict[str, Any]] = []

    class _Client(httpx.Client):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(transport=httpx.MockTransport(self._antwort))

        def _antwort(self, anfrage: httpx.Request) -> httpx.Response:
            gemeldet.append(json.loads(anfrage.content))
            return httpx.Response(200)

    monkeypatch.setattr(httpx, "Client", _Client)
    adressen = [
        f"{SITE}/insight/vorgaenge/1/",
        f"https://{HOST}/insight/vorgaenge/2/",
        "https://fremd.example/insight/3/",
    ]

    assert indexnow.melden(adressen) == 2
    assert {daten["host"]: daten["urlList"] for daten in gemeldet} == {
        "mandari.example.org": [adressen[0]],
        HOST: [adressen[1]],
    }
    assert {daten["keyLocation"] for daten in gemeldet} == {
        f"{SITE}/insight/{'a' * 32}.txt",
        f"https://{HOST}/insight/{'a' * 32}.txt",
    }


class TestPruefung:
    @pytest.fixture
    def dns(self, monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
        eintraege = {"mandari.example.org": ["203.0.113.10", "2001:db8::10"]}

        def getaddrinfo(host: str, *args: Any, **kwargs: Any) -> list[Any]:
            if host not in eintraege:
                raise socket.gaierror("unbekannt")
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (adresse, 443)) for adresse in eintraege[host]]

        monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
        return eintraege

    @pytest.fixture
    def https(self, monkeypatch: pytest.MonkeyPatch) -> Callable[[Callable[[httpx.Request], httpx.Response]], None]:
        def einrichten(antwort: Callable[[httpx.Request], httpx.Response]) -> None:
            monkeypatch.setattr(
                portaldomain_pruefung,
                "guarded_client",
                lambda **kwargs: httpx.Client(transport=httpx.MockTransport(antwort)),
            )

        return einrichten

    def test_vom_eintrag_bis_zur_erreichbarkeit(self, kommune: OParlBody, dns: Any, https: Any) -> None:
        domain = _domain(kommune, bestaetigt=False, erreichbar=False)

        portaldomain_pruefung.pruefen(domain)
        assert domain.stand == "wartet auf das DNS" and "noch keinen Eintrag" in domain.hinweis

        dns[HOST] = ["203.0.113.10", "2001:db8::99"]
        portaldomain_pruefung.pruefen(domain)
        assert domain.bestaetigt_am is None and "2001:db8::99" in domain.hinweis

        dns[HOST] = ["203.0.113.10"]
        portaldomain_pruefung.pruefen(domain)
        assert domain.stand == "DNS bestätigt"

        assert PortalDomain.objects.get().bestaetigt_am == domain.bestaetigt_am

        # Erst wenn alle Webprozesse die Domain kennen, fragt mandari sie selbst ab
        domain.bestaetigt_am = timezone.now() - timedelta(minutes=5)

        def ohne_zertifikat(anfrage: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")

        https(ohne_zertifikat)
        portaldomain_pruefung.pruefen(domain)
        assert domain.erreichbar_am is None and "Zertifikat" in domain.hinweis

        https(lambda anfrage: httpx.Response(200, text=str(domain.pk)))
        portaldomain_pruefung.pruefen(domain)
        assert domain.stand == "erreichbar" and domain.hinweis == ""

    def test_fremde_antwort_zaehlt_nicht(self, kommune: OParlBody, dns: Any, https: Any) -> None:
        domain = _domain(kommune, erreichbar=False)
        dns[HOST] = ["203.0.113.10"]
        https(lambda anfrage: httpx.Response(200, text="Willkommen"))
        portaldomain_pruefung.pruefen(domain)
        assert domain.erreichbar_am is None and "etwas anderes" in domain.hinweis

    def test_aenderung_waehrend_der_pruefung(self, kommune: OParlBody, dns: Any, https: Any) -> None:
        """Ein Ergebnis gilt nur für den geprüften Namen."""
        domain = _domain(kommune, erreichbar=False)
        dns[HOST] = ["203.0.113.10"]

        def umbenannt(anfrage: httpx.Request) -> httpx.Response:
            eintrag = PortalDomain.objects.get(pk=domain.pk)
            eintrag.host = "neu.beispielstadt.example"
            eintrag.save()
            return httpx.Response(200, text=str(domain.pk))

        https(umbenannt)
        portaldomain_pruefung.pruefen(domain)

        domain.refresh_from_db()
        assert domain.host == "neu.beispielstadt.example"
        assert domain.bestaetigt_am is None and domain.erreichbar_am is None and domain.geprueft_am is None

    def test_lauf_hat_eine_zeitgrenze_und_beginnt_mit_der_aeltesten(
        self, kommune: OParlBody, dns: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        namen = [HOST, "rat.beispielstadt.example", "neu.beispielstadt.example"]
        for alter, name in zip((1, 2, None), namen, strict=True):
            zeit = timezone.now() - timedelta(hours=alter) if alter else None
            PortalDomain.objects.filter(pk=_domain(kommune, name, erreichbar=False).pk).update(geprueft_am=zeit)
        uhr = iter([0.0, 0.0, 100.0, 200.0])
        monkeypatch.setattr(portaldomain_pruefung, "time", SimpleNamespace(monotonic=lambda: next(uhr)))
        geprueft: list[str] = []
        monkeypatch.setattr(portaldomain_pruefung, "pruefen", lambda domain: geprueft.append(domain.host))

        assert portaldomain_pruefung.faellige_pruefen() == 2
        assert geprueft == ["neu.beispielstadt.example", "rat.beispielstadt.example"]

    def test_stoerung_schaltet_nicht_ab(self, kommune: OParlBody, dns: Any) -> None:
        domain = _domain(kommune)
        portaldomain_pruefung.pruefen(domain)
        assert domain.stand == "gestört"
        portaldomains._stand = None
        assert HOST in portaldomains.karte()

    def test_eigenes_ziel(self, kommune: OParlBody, dns: Any, settings: Any) -> None:
        settings.PORTAL_DOMAIN_ZIEL = ["portale.example.org", "198.51.100.7"]
        dns.update({"portale.example.org": ["198.51.100.6"], "198.51.100.7": ["198.51.100.7"], HOST: ["198.51.100.7"]})
        domain = _domain(kommune, bestaetigt=False, erreichbar=False)
        portaldomain_pruefung.pruefen(domain)
        assert domain.stand == "DNS bestätigt"

    def test_faellig_sind_offene_gestoerte_und_alte(self, kommune: OParlBody, dns: Any) -> None:
        domain = _domain(kommune)
        PortalDomain.objects.update(geprueft_am=timezone.now())
        assert portaldomain_pruefung.faellige_pruefen() == 0
        PortalDomain.objects.filter(pk=domain.pk).update(geprueft_am=timezone.now() - timedelta(days=2))
        assert portaldomain_pruefung.faellige_pruefen() == 1  # ohne DNS-Eintrag danach gestört
        assert portaldomain_pruefung.faellige_pruefen() == 1


def test_admin_zeigt_domains_und_dns_angabe(admin_client: Client, kommune: OParlBody) -> None:
    domain = _domain(kommune, bestaetigt=False, erreichbar=False)
    html = admin_client.get(f"/admin/insight_core/kommunenportal/{domain.portal_id}/change/").content.decode()
    assert "CNAME mandari.example.org." in html and HOST in html and "wartet auf das DNS" in html


def test_kalender_verweist_auf_die_domain(client: Client, kommune: OParlBody) -> None:
    _domain(kommune)
    OParlMeeting.objects.create(
        external_id="https://ris.example.org/m/1", body=kommune, name="Rat", start=timezone.now() + timedelta(days=3)
    )
    # Auch ein Abo aus dem gemeinsamen Portal nennt die Adresse der Kommune
    for ics in (
        client.get("/insight/termine/kalender.ics"),
        Client().get("/insight/termine/kalender.ics", {"kommune": str(kommune.pk)}),
    ):
        assert ics.status_code == 200
        inhalt = ics.content.decode().replace("\r\n ", "")
        assert f"https://{HOST}/insight/termine/" in inhalt and SITE not in inhalt


def test_feeds_verweisen_auf_die_domain(client: Client, kommune: OParlBody) -> None:
    vorgang = _vorgang(kommune)
    einzeln, liste = f"/insight/vorgaenge/{vorgang.pk}/feed.atom", "/insight/vorgaenge/feed.atom"
    auswahl = {"kommune": str(kommune.pk)}
    assert f"{SITE}/insight/vorgaenge/{vorgang.pk}/" in Client().get(einzeln).content.decode()

    _domain(kommune)

    # Unter beiden Adressen derselbe Feed, trotz des schon gemerkten mit der alten Adresse
    feed = Client().get(einzeln).content.decode()
    assert f"https://{HOST}/insight/vorgaenge/{vorgang.pk}/" in feed and SITE not in feed
    assert client.get(einzeln).content.decode() == feed
    feed = Client().get(liste, auswahl).content.decode()
    assert f'href="https://{HOST}/insight/vorgaenge/"' in feed and SITE not in feed
    assert client.get(liste).content.decode() == feed
