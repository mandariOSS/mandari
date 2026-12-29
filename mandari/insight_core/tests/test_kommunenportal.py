# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gebuchtes Bürgerportal einer Kommune (Epic #2040): eigenes Erscheinungsbild, eigene Links, Vorschau vor der
Freischaltung. Kommunen ohne gebuchtes Portal bleiben beim gemeinsamen.
"""

from __future__ import annotations

from typing import Any

import pytest
from django.core import signing
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from insight_core import gestaltung, kommunenportal
from insight_core.farbskala import MINDESTKONTRAST, hex_zu_rgb, kontrast
from insight_core.models import Kommunenportal, OParlBody, OParlSource
from insight_core.models_portal import css_pruefen, verweise_pruefen

pytestmark = pytest.mark.django_db

IMPRESSUM = "https://www.beispielstadt.example/impressum"
PFLICHT = {
    "impressum_url": IMPRESSUM,
    "datenschutz_url": "https://www.beispielstadt.example/datenschutz",
    "barrierefreiheit_url": "https://www.beispielstadt.example/barrierefreiheit",
}


@pytest.fixture(autouse=True)
def _leerer_cache() -> Any:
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
def ohne_wartezeit(django_capture_on_commit_callbacks: Any) -> Any:
    """Der Cache wird erst nach dem Commit verworfen; im Test läuft das sofort."""
    return django_capture_on_commit_callbacks


def _portal(kommune: OParlBody, **angaben: Any) -> Kommunenportal:
    portal = Kommunenportal(body=kommune, **{**PFLICHT, "aktiv": True, **angaben})
    portal.full_clean()
    portal.save()
    cache.clear()
    return portal


def _start(client: Client, kommune: OParlBody) -> str:
    antwort = client.get(reverse("insight_core:insight:portal_entry", args=[kommune.slug]), follow=True)
    assert antwort.status_code == 200
    return antwort.content.decode()


# --- Erscheinungsbild -------------------------------------------------------------------------------------------


def test_ohne_gebuchtes_portal_bleibt_alles_beim_alten(client: Client, kommune: OParlBody) -> None:
    html = _start(client, kommune)
    assert "data-kommunenportal" not in html
    assert 'class="portal-kopf' not in html and 'class="portal-fuss' not in html
    assert "Beispielstadt transparent" in html


def test_freigeschaltetes_portal_traegt_das_erscheinungsbild(client: Client, kommune: OParlBody) -> None:
    _portal(
        kommune,
        titel="Ratsinformationssystem",
        startseite_titel="Was entscheidet der Rat?",
        farbe="#a3195b",
        kopf_farbe="#003366",
        streifen_farbe="#ffcc00",
        ecken="eckig",
        schrift="open-sans",
        leichte_sprache_url="https://www.beispielstadt.example/leicht",
        weitere_links="Stadtplan | https://karte.beispielstadt.example/",
        eigene_regeln=".portal-titel { letter-spacing: 0.02em; }",
    )
    html = _start(client, kommune)

    kopf = html[: html.index("</head>")]
    assert "data-kommunenportal" in kopf and 'data-portal-aufbau="kopf"' in kopf
    assert '<meta property="og:site_name" content="Ratsinformationssystem">' in kopf
    for regel in (
        "--portal-kopf: #003366",
        "--portal-kopf-schrift: #ffffff",
        "--portal-streifen: #ffcc00",
        "--radius: calc(0px - 4px)",
        "Open Sans",
        "letter-spacing: 0.02em",
    ):
        assert regel in kopf, regel
    assert "Was entscheidet der Rat?" in html and "Beispielstadt transparent" not in html
    fuss = html[html.index('<footer class="portal-fuss') :]
    for link in (*PFLICHT.values(), "https://www.beispielstadt.example/leicht", "https://karte.beispielstadt.example/"):
        assert link in fuss, link
    assert "https://github.com/mandariOSS/mandari" in fuss, "Quellcode-Link nach AGPL-3.0, Abschnitt 13"
    vorgaenge = client.get(reverse("insight_core:insight:paper_list")).content.decode()
    assert "| Ratsinformationssystem</title>" in vorgaenge


def test_aufbau_mit_seitenleiste(client: Client, kommune: OParlBody) -> None:
    _portal(kommune, aufbau="leiste")
    html = _start(client, kommune)
    assert 'data-portal-aufbau="leiste"' in html
    assert 'class="portal-kopf hidden' not in html and "lg:pl-64" in html


def test_navigation_und_startseite_nach_wahl_der_kommune(client: Client, kommune: OParlBody) -> None:
    _portal(kommune, bereiche_aus=["personen", "karte"], startseite_aus=["naehe", "sitzungen"])
    html = _start(client, kommune)
    kopf = html[html.index('<nav aria-label="Bereiche"') :].split("</nav>", 1)[0]
    assert ">Gremien<" in kopf and ">Personen<" not in kopf and ">Karte<" not in kopf
    unten = html[html.index('<nav aria-label="Hauptbereiche"') :].split("</nav>", 1)[0]
    assert "Beschlüsse" in unten and "Karte" not in unten
    assert 'id="in-ihrer-naehe"' not in html and 'id="naechste-sitzungen"' not in html
    assert 'id="neue-vorgaenge"' in html
    # Ausgeblendet heißt nicht gesperrt: Links auf Personen führen weiter ans Ziel
    assert client.get(reverse("insight_core:insight:person_list")).status_code == 200


def test_ohne_dunklen_modus_fehlt_der_schalter(client: Client, kommune: OParlBody) -> None:
    _portal(kommune, dunkler_modus=False)
    html = _start(client, kommune)
    assert 'data-dunkelmodus="aus"' in html
    assert "Dunkler Modus" not in html and "Zum dunklen Modus wechseln" not in html


def test_andere_kommunen_bleiben_unberuehrt(client: Client, kommune: OParlBody) -> None:
    _portal(kommune, kopf_farbe="#003366")
    assert "#003366" in _start(client, kommune)
    andere = _start(client, _kommune("Musterhausen", "musterhausen"))
    assert "#003366" not in andere and "data-kommunenportal" not in andere


def test_aenderung_gilt_sofort(client: Client, kommune: OParlBody, ohne_wartezeit: Any) -> None:
    portal = _portal(kommune, titel="Alt")
    assert "Alt" in _start(client, kommune)
    portal.titel = "Neuer Name"
    with ohne_wartezeit(execute=True):
        portal.save()
    assert "Neuer Name" in _start(client, kommune)
    with ohne_wartezeit(execute=True):
        portal.delete()
    assert "data-kommunenportal" not in _start(client, kommune)


def test_gleichzeitig_gelesener_stand_ueberlebt_das_speichern_nicht(
    kommune: OParlBody, ohne_wartezeit: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    portal = _portal(kommune, titel="Alt")
    aufbereiten = kommunenportal.aus_portal

    def dazwischen_speichern(gelesen: Kommunenportal, body: OParlBody) -> Any:
        """Zwischen Lesen und Ablegen speichert jemand im Admin."""
        monkeypatch.setattr(kommunenportal, "aus_portal", aufbereiten)
        portal.titel = "Neu"
        with ohne_wartezeit(execute=True):
            portal.save()
        return aufbereiten(gelesen, body)

    monkeypatch.setattr(kommunenportal, "aus_portal", dazwischen_speichern)
    erster = kommunenportal.laden(kommune)
    assert erster is not None and erster.titel == "Alt", "diese Anfrage hatte schon gelesen"
    zweiter = kommunenportal.laden(kommune)
    assert zweiter is not None and zweiter.titel == "Neu"


def test_wechsel_der_kommune_gilt_sofort_fuer_beide(kommune: OParlBody, ohne_wartezeit: Any) -> None:
    andere = _kommune("Nachbarstadt", "nachbarstadt")
    portal = _portal(kommune, titel="Ratsinformationen")
    assert kommunenportal.laden(kommune) is not None and kommunenportal.laden(andere) is None
    portal.body = andere
    with ohne_wartezeit(execute=True):
        portal.save()
    assert kommunenportal.laden(kommune) is None and kommunenportal.laden(andere) is not None


def test_dunkles_logo_auch_ohne_helles(client: Client, kommune: OParlBody, settings: Any, tmp_path: Any) -> None:
    settings.MEDIA_ROOT = tmp_path
    _portal(kommune, logo_dunkel=SimpleUploadedFile("weiss.svg", b"<svg/>"))
    kopf = _start(client, kommune).split('<header class="portal-kopf', 1)[1].split("</header>", 1)[0]
    assert "weiss" in kopf and "dark:block" in kopf


@pytest.mark.parametrize("flaeche", ["#ffffff", "#ffcc00", "#767676", "#808080", "#5f9ea0", "#003366", "#e2001a"])
def test_schrift_auf_jeder_flaeche_lesbar(flaeche: str) -> None:
    schrift = gestaltung.schrift_auf(flaeche)
    assert kontrast(hex_zu_rgb(schrift), hex_zu_rgb(flaeche)) >= MINDESTKONTRAST


def test_logo_mit_namen_wiederholt_ihn_nicht(client: Client, kommune: OParlBody, settings: Any, tmp_path: Any) -> None:
    settings.MEDIA_ROOT = tmp_path
    _portal(kommune, logo="bodies/portale/logo.svg", logo_mit_namen=True)
    kopf = _start(client, kommune).split('<header class="portal-kopf', 1)[1].split("</a>\n", 3)
    marke = next(teil for teil in kopf if "portal-titel" in teil)
    assert 'alt="Beispielstadt"' in marke and ">Bürgerportal</span>" in marke
    assert ">Beispielstadt</span>" not in marke


# --- Vorschau ---------------------------------------------------------------------------------------------------


def test_nicht_freigeschaltet_nur_ueber_den_vorschau_link(client: Client, kommune: OParlBody) -> None:
    _portal(kommune, aktiv=False, titel="Entwurf", impressum_url="")
    assert "data-kommunenportal" not in _start(client, kommune)

    pfad = kommunenportal.vorschau_pfad(kommune)
    antwort = client.get(pfad, follow=True)
    html = antwort.content.decode()
    assert "data-kommunenportal" in html and "noch nicht freigeschaltet" in html and "Entwurf" in html
    assert "data-kommunenportal" not in _start(Client(), kommune), "andere Besucher:innen sehen nichts davon"

    ende = client.get(reverse("insight_core:insight:portal_preview_end"), follow=True).content.decode()
    assert "data-kommunenportal" not in ende


def test_vorschau_link_gilt_nur_fuer_seine_kommune_und_frist(
    client: Client, kommune: OParlBody, monkeypatch: pytest.MonkeyPatch
) -> None:
    _portal(kommune, aktiv=False)
    andere = _kommune("Musterhausen", "musterhausen")
    _portal(andere, aktiv=False)
    zeichen = kommunenportal.vorschau_pfad(kommune).rstrip("/").rsplit("/", 1)[1]
    fremd = reverse("insight_core:insight:portal_preview", kwargs={"slug": andere.slug, "zeichen": zeichen})
    assert client.get(fremd).status_code == 404
    gefaelscht = signing.dumps(str(kommune.pk), salt="falsch")
    assert not kommunenportal.vorschau_gueltig(gefaelscht, kommune)
    monkeypatch.setattr(kommunenportal, "VORSCHAU_TAGE", -1)
    assert client.get(kommunenportal.vorschau_pfad(kommune)).status_code == 404


def test_vorschau_kommt_nicht_in_den_index(client: Client, kommune: OParlBody) -> None:
    _portal(kommune, aktiv=False)
    assert "noindex" in client.get(kommunenportal.vorschau_pfad(kommune))["X-Robots-Tag"]
    html = client.get(kommunenportal.vorschau_pfad(kommune), follow=True).content.decode()
    assert '<meta name="robots" content="noindex, nofollow">' in html and 'rel="canonical"' not in html
    Kommunenportal.objects.filter(body=kommune).update(aktiv=True)
    cache.clear()
    html = _start(client, kommune)
    assert 'content="noindex' not in html and 'rel="canonical"' in html


# --- Prüfungen beim Speichern -----------------------------------------------------------------------------------


def test_freischalten_verlangt_die_pflichtlinks(kommune: OParlBody) -> None:
    with pytest.raises(ValidationError) as fehler:
        Kommunenportal(body=kommune, aktiv=True, impressum_url=IMPRESSUM).full_clean()
    assert set(fehler.value.message_dict) == {"datenschutz_url", "barrierefreiheit_url"}
    Kommunenportal(body=kommune, aktiv=False).full_clean()


def test_eigene_schrift_braucht_eine_datei(kommune: OParlBody) -> None:
    with pytest.raises(ValidationError) as fehler:
        Kommunenportal(body=kommune, schrift="eigene").full_clean()
    assert "schrift_datei" in fehler.value.message_dict


@pytest.mark.parametrize(
    "regeln",
    [
        "</style><script>alert(1)</script>",
        "@import 'https://fremd.example/x.css';",
        "a { background: url(https://fremd.example/x.png); }",
        "a { background: u\\72l(x); }",
        "a { color: red;",
        "/* offen",
    ],
)
def test_eigene_regeln_laden_nichts_nach(regeln: str, kommune: OParlBody) -> None:
    with pytest.raises(ValidationError):
        css_pruefen(regeln)
    # Am Admin vorbei gespeichert, kommen sie trotzdem nicht auf die Seite
    assert regeln not in gestaltung.css(Kommunenportal(body=kommune, eigene_regeln=regeln))


@pytest.mark.parametrize("zeilen", ["Stadtplan", "Stadtplan | javascript:alert(1)", "A | https://a.example/\n" * 9])
def test_weitere_links_geprueft(zeilen: str) -> None:
    with pytest.raises(ValidationError):
        verweise_pruefen(zeilen)
    verweise_pruefen("Stadtplan | https://karte.example/\n\nBauleitplanung | https://plan.example/")


def test_kommune_mit_portal_laesst_sich_nicht_loeschen(kommune: OParlBody) -> None:
    """Das Löschen bricht vor dem ersten Datensatz ab und nennt das Portal (``PROTECT``, wie bei Abos)."""
    from insight_core.services.body_deletion import delete_body_data

    portal = Kommunenportal.objects.create(body=kommune)
    ergebnis = delete_body_data(str(kommune.pk))
    assert ergebnis["deleted"] == 0
    assert any("Kommunenportal" in verweis for verweis in ergebnis["blocked_by"])
    portal.delete()
    assert "blocked_by" not in delete_body_data(str(kommune.pk))
