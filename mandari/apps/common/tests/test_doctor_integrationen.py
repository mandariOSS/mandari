# SPDX-License-Identifier: AGPL-3.0-or-later
"""
``manage.py doctor``, zweiter Teil (Issue #964): Suchindex, Ingestor, Schalter der Datendrehscheibe, KI-Anbieter,
Texterkennung, externe Texterkennung und Geodienste; dazu der System-Check für ``check --deploy`` und die
Admin-Seite „Integrationen“.

Netz gibt es in keinem Test: Abrufe gehen über die Nahtstellen ``insight_core.doctor._abruf``,
``apps.common.doctor.ki._modellliste`` und ``urllib.request.urlopen`` (Suchindex), die die Tests ersetzen. Jede
Fehlermeldung eines ersetzten Dienstes trägt ein Geheimnis; keines darf im Befund stehen.
"""

from __future__ import annotations

import base64
import io
import json
import subprocess
import urllib.error
from typing import Any

import httpx
import pytest
from django.core import checks
from django.test import Client
from django.urls import reverse

from apps.common.doctor import Kontext, Pruefung, Status, ok, schalter
from apps.common.doctor import ki as ki_pruefung
from insight_core import doctor as ablage
from insight_core.services import dienste
from insight_search import doctor as suchindex
from insight_sync import doctor as ingestor

GEHEIM = "GEHEIM-schluessel-4711"
KONTEXT = Kontext(zeitgrenze=2.0)


def _ohne_geheimnis(*texte: str) -> None:
    for text in texte:
        assert "GEHEIM" not in text and "4711" not in text, text


def _texte(befund: Any) -> tuple[str, ...]:
    return (befund.meldung, befund.hinweis, *befund.einzelheiten)


# ---------------------------------------------------------------------------------------------- Suchindex


class _Antwort(io.BytesIO):
    def __enter__(self) -> _Antwort:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


def _cluster(monkeypatch: pytest.MonkeyPatch, ergebnis: Any) -> list[tuple[str, str]]:
    aufrufe: list[tuple[str, str]] = []

    def urlopen(anfrage: Any, timeout: float) -> _Antwort:
        aufrufe.append((anfrage.full_url, anfrage.get_header("Authorization") or ""))
        if isinstance(ergebnis, BaseException):
            raise ergebnis
        return _Antwort(json.dumps(ergebnis).encode())

    monkeypatch.setattr("insight_search.doctor.urllib.request.urlopen", urlopen)
    return aufrufe


def test_suchindex_ohne_adresse_ist_uebersprungen(settings: Any) -> None:
    settings.ELASTICSEARCH_URL = ""
    assert suchindex.pruefe_suchindex(KONTEXT).status is Status.UEBERSPRUNGEN


@pytest.mark.parametrize(
    ("zustand", "status"),
    [("green", Status.OK), ("yellow", Status.OK), ("red", Status.FEHLER), ("seltsam", Status.WARNUNG)],
)
def test_suchindex_meldet_den_zustand_des_clusters(
    settings: Any, monkeypatch: pytest.MonkeyPatch, zustand: str, status: Status
) -> None:
    settings.ELASTICSEARCH_URL = f"http://nutzer:{GEHEIM}@es.invalid:9200/"
    aufrufe = _cluster(monkeypatch, {"status": zustand, "number_of_nodes": 1})
    befund = suchindex.pruefe_suchindex(KONTEXT)
    assert befund.status is status
    # Zugangsdaten aus der Adresse gehen als Basic-Auth mit, die Adresse selbst ohne sie
    zugang = base64.b64encode(f"nutzer:{GEHEIM}".encode()).decode()
    assert aufrufe == [("http://es.invalid:9200/_cluster/health", f"Basic {zugang}")]
    _ohne_geheimnis(*_texte(befund))


@pytest.mark.parametrize(
    "fehler_",
    [
        urllib.error.URLError(f"keine Verbindung zu {GEHEIM}"),
        urllib.error.HTTPError(f"http://es.invalid/{GEHEIM}", 401, f"nein {GEHEIM}", {}, None),  # type: ignore[arg-type]
    ],
)
def test_suchindex_fehler_ohne_adresse_und_ohne_text_der_ausnahme(
    settings: Any, monkeypatch: pytest.MonkeyPatch, fehler_: BaseException
) -> None:
    settings.ELASTICSEARCH_URL = f"http://nutzer:{GEHEIM}@es.invalid:9200"
    _cluster(monkeypatch, fehler_)
    befund = suchindex.pruefe_suchindex(KONTEXT)
    assert befund.status is Status.FEHLER
    _ohne_geheimnis(*_texte(befund))


def test_suchindex_als_optional_erklaert_ist_nur_eine_warnung(settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kubernetes ohne Elasticsearch (HEALTH_READY_OPTIONAL=elasticsearch): Die Suche läuft über die Datenbank."""
    settings.ELASTICSEARCH_URL = "http://localhost:9200"
    monkeypatch.setenv("HEALTH_READY_OPTIONAL", "elasticsearch")
    _cluster(monkeypatch, urllib.error.URLError("Connection refused"))
    assert suchindex.pruefe_suchindex(KONTEXT).status is Status.WARNUNG


# ---------------------------------------------------------------------------------------------- Ingestor


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("aktivitaet", "quelle", "status"),
    [
        ("heartbeat", True, Status.OK),
        ("synclog", True, Status.WARNUNG),
        (None, False, Status.UEBERSPRUNGEN),
        (None, True, Status.FEHLER),
    ],
)
def test_ingestor_lebt_ist_aus_oder_fehlt(
    monkeypatch: pytest.MonkeyPatch, aktivitaet: str | None, quelle: bool, status: Status
) -> None:
    from insight_core.models import OParlSource

    if quelle:
        OParlSource.objects.create(name="Beispielquelle", url="https://ris.beispielstadt.example/oparl/system")
    monkeypatch.setattr(ingestor, "ingestor_activity", lambda: aktivitaet)
    assert ingestor.pruefe_ingestor(KONTEXT).status is status


# ---------------------------------------------------------------------------------------------- Schalter


@pytest.fixture
def schalter_aus(settings: Any) -> Any:
    for name in (
        "SEARCH_INDEX_SUBSCRIPTION",
        "GEOREF_SUBSCRIPTION",
        "SUMMARY_SUBSCRIPTION",
        "WORK_NOTIFICATION_SUBSCRIPTION",
        "RIS_SESSION_PROJECTOR",
        "SESSION_EVENTS",
    ):
        setattr(settings, name, "aus")
    settings.INGESTOR_EVENTS_ENABLED = False
    settings.OPARL_CHANGES_ENABLED = False
    settings.EVENTS_WORKER_REQUIRED = ""
    settings.TASKS = {
        "default": {**settings.TASKS["default"], "BACKEND": "django.tasks.backends.immediate.ImmediateBackend"}
    }
    return settings


def test_schalter_ab_werk_ohne_widerspruch(schalter_aus: Any) -> None:
    assert schalter.widersprueche() == []
    assert schalter.pruefe_schalter(KONTEXT).status is Status.OK
    assert schalter.schalter_pruefen() == []


@pytest.mark.parametrize(
    ("einstellungen", "status"),
    [
        # Abonnement ohne Ereignisse: im Schattenbetrieb nur eine Warnung, aktiv veraltet der Suchindex
        ({"GEOREF_SUBSCRIPTION": "schatten"}, Status.WARNUNG),
        ({"SEARCH_INDEX_SUBSCRIPTION": "aktiv"}, Status.FEHLER),
        ({"SEARCH_INDEX_SUBSCRIPTION": "aktiv", "INGESTOR_EVENTS_ENABLED": True}, Status.OK),
        ({"OPARL_CHANGES_ENABLED": True}, Status.WARNUNG),
        # Den Feed der Session-Schnittstelle speisen auch die Ereignisse von Session
        ({"OPARL_CHANGES_ENABLED": True, "SESSION_EVENTS": "schatten"}, Status.OK),
        # Der RIS-Projektor wirkt auch mit Ereignissen je Mandant (dokumentierter Weg): kein Fehlalarm
        ({"RIS_SESSION_PROJECTOR": "schatten"}, Status.OK),
        ({"INGESTOR_EVENTS_ENABLED": True, "EVENTS_WORKER_REQUIRED": "false"}, Status.WARNUNG),
        ({"INGESTOR_EVENTS_ENABLED": True, "EVENTS_WORKER_REQUIRED": "0"}, Status.WARNUNG),
    ],
)
def test_schalter_widersprueche(schalter_aus: Any, einstellungen: dict[str, Any], status: Status) -> None:
    for name, wert in einstellungen.items():
        setattr(schalter_aus, name, wert)
    befund = schalter.pruefe_schalter(KONTEXT)
    assert befund.status is status
    if status is not Status.OK:
        assert len(befund.einzelheiten) == len(schalter.widersprueche()) >= 1


def test_schalter_als_system_check_fuer_deploy(schalter_aus: Any) -> None:
    schalter_aus.SEARCH_INDEX_SUBSCRIPTION = "aktiv"
    meldungen = checks.run_checks(include_deployment_checks=True, tags=[checks.Tags.compatibility])
    eigene = [m for m in meldungen if m.id == "mandari.W964"]
    assert len(eigene) == 1 and eigene[0].level == checks.WARNING
    assert "INGESTOR_EVENTS_ENABLED" in eigene[0].msg
    # Ohne --deploy läuft die Prüfung nicht: Der Start bleibt unberührt
    assert not [m for m in checks.run_checks(tags=[checks.Tags.compatibility]) if m.id == "mandari.W964"]


# ---------------------------------------------------------------------------------------------- KI-Anbieter


@pytest.fixture
def ki_eingerichtet(db: Any, settings: Any) -> Any:
    from apps.common.models import AISettings

    settings.KI_ERLAUBTE_HOSTS = ["ki.beispiel.example"]
    settings.DEMO_INSTANCE = False
    ki = AISettings(
        pk=1,
        provider="eigener",
        base_url="https://ki.beispiel.example/v1",
        model_name="modell-a",
        anzeigename="Beispiel-KI",
        verarbeitungsort="Deutschland",
    )
    ki.set_api_key(GEHEIM)
    ki.save()
    return ki


@pytest.mark.django_db
def test_ki_ohne_anbieter_ist_uebersprungen_und_legt_nichts_an() -> None:
    from apps.common.models import AISettings

    assert ki_pruefung.pruefe_ki(KONTEXT).status is Status.UEBERSPRUNGEN
    assert not AISettings.objects.exists()


@pytest.mark.parametrize(
    ("antwort", "status"),
    [
        ((200, ["modell-a", "modell-b"]), Status.OK),
        ((200, ["modell-b"]), Status.WARNUNG),
        ((401, []), Status.FEHLER),
        ((404, []), Status.WARNUNG),
    ],
)
def test_ki_modellliste(
    ki_eingerichtet: Any, monkeypatch: pytest.MonkeyPatch, antwort: tuple[int, list[str]], status: Status
) -> None:
    erhalten: list[tuple[str, str]] = []

    def modellliste(basis: str, schluessel: str, zeitgrenze: float) -> tuple[int, list[str]]:
        erhalten.append((basis, schluessel))
        return antwort

    monkeypatch.setattr(ki_pruefung, "_modellliste", modellliste)
    befund = ki_pruefung.pruefe_ki(KONTEXT)
    assert befund.status is status
    assert erhalten == [("https://ki.beispiel.example/v1", GEHEIM)]
    _ohne_geheimnis(*_texte(befund))


@pytest.mark.django_db
def test_ki_in_der_demo_uebersprungen(settings: Any) -> None:
    settings.DEMO_INSTANCE = True
    assert ki_pruefung.pruefe_ki(KONTEXT).status is Status.UEBERSPRUNGEN


@pytest.mark.django_db
def test_ki_nur_claude_fuer_zusammenfassungen_wird_geprueft(monkeypatch: pytest.MonkeyPatch, settings: Any) -> None:
    from apps.common import ki_anbieter

    settings.DEMO_INSTANCE = False
    endpunkt = object()
    geprueft: list[object] = []
    monkeypatch.setattr(ki_anbieter, "claude_der_einstellungen", lambda ki: endpunkt)

    def pruefe_claude(claude: object, zeitgrenze: float) -> Any:
        geprueft.append(claude)
        return ki_anbieter.Pruefergebnis(
            ok=False, art="schluessel", meldung="Schlüssel abgelehnt (HTTP 401)", modell="m"
        )

    monkeypatch.setattr(ki_anbieter, "pruefe_claude", pruefe_claude)
    befund = ki_pruefung.pruefe_ki(KONTEXT)
    assert geprueft == [endpunkt]
    assert befund.status is Status.WARNUNG and "Claude" in befund.einzelheiten[0]


def test_ki_host_nicht_freigegeben_ist_ein_fehler(ki_eingerichtet: Any, settings: Any) -> None:
    settings.KI_ERLAUBTE_HOSTS = []
    befund = ki_pruefung.pruefe_ki(KONTEXT)
    assert befund.status is Status.FEHLER and "KI_ERLAUBTE_HOSTS" in befund.meldung + befund.hinweis


def test_ki_verbindungsfehler_ohne_text_der_ausnahme(ki_eingerichtet: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    def kaputt(basis: str, schluessel: str, zeitgrenze: float) -> tuple[int, list[str]]:
        raise httpx.ConnectError(f"Bearer {schluessel} abgelehnt")

    monkeypatch.setattr(ki_pruefung, "_modellliste", kaputt)
    befund = ki_pruefung.pruefe_ki(KONTEXT)
    assert befund.status is Status.FEHLER and "ConnectError" in befund.meldung
    _ohne_geheimnis(*_texte(befund))


# ---------------------------------------------------------------------------------------------- Texterkennung


@pytest.mark.parametrize(("runner", "status"), [("ingestor", Status.WARNUNG), ("worker", Status.FEHLER)])
def test_texterkennung_ohne_programme(
    settings: Any, monkeypatch: pytest.MonkeyPatch, runner: str, status: Status
) -> None:
    settings.TEXT_EXTRACTION_RUNNER = runner
    monkeypatch.setattr("insight_core.doctor.shutil.which", lambda programm: None)
    befund = ablage.pruefe_texterkennung(KONTEXT)
    assert befund.status is status and "tesseract und pdftoppm fehlt" in befund.meldung


@pytest.mark.parametrize(
    ("sprachen", "status"),
    [("eng\ndeu\nosd\n", Status.OK), ("eng\nosd\n", Status.FEHLER), ("deu\neng\n", Status.OK)],
)
def test_texterkennung_braucht_das_deutsche_sprachpaket(
    monkeypatch: pytest.MonkeyPatch, sprachen: str, status: Status
) -> None:
    monkeypatch.setattr("insight_core.doctor.shutil.which", lambda programm: f"/usr/bin/{programm}")

    def tesseract(befehl: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        assert befehl == ["tesseract", "--list-langs"]
        return subprocess.CompletedProcess(befehl, 0, stdout=f'List of available languages in "/x" (3):\n{sprachen}')

    monkeypatch.setattr("insight_core.doctor.subprocess.run", tesseract)
    assert ablage.pruefe_texterkennung(KONTEXT).status is status


@pytest.fixture
def mistral(settings: Any) -> Any:
    settings.MISTRAL_API_KEY = GEHEIM
    settings.MISTRAL_BASE_URL = "https://ocr.beispiel.example/v1"
    settings.KI_ERLAUBTE_HOSTS = ["ocr.beispiel.example"]
    return settings


def test_externe_texterkennung_aus_halb_eingestellt_oder_nicht_freigegeben(mistral: Any) -> None:
    mistral.MISTRAL_API_KEY = ""
    assert ablage.pruefe_texterkennung_extern(KONTEXT).status is Status.UEBERSPRUNGEN
    mistral.MISTRAL_API_KEY = GEHEIM
    mistral.MISTRAL_BASE_URL = ""
    assert ablage.pruefe_texterkennung_extern(KONTEXT).status is Status.WARNUNG
    mistral.MISTRAL_BASE_URL = "https://ocr.beispiel.example/v1"
    mistral.KI_ERLAUBTE_HOSTS = []
    befund = ablage.pruefe_texterkennung_extern(KONTEXT)
    assert befund.status is Status.WARNUNG and "KI_ERLAUBTE_HOSTS" in befund.meldung


@pytest.mark.parametrize(
    ("antwort", "status"),
    [(200, Status.OK), (401, Status.FEHLER), (500, Status.WARNUNG), (httpx.ConnectError(f"x {GEHEIM}"), Status.FEHLER)],
)
def test_externe_texterkennung_fragt_nur_die_modellliste(
    mistral: Any, monkeypatch: pytest.MonkeyPatch, antwort: Any, status: Status
) -> None:
    aufrufe: list[tuple[str, dict[str, str]]] = []

    def abruf(url: str, kopf: dict[str, str], zeitgrenze: float) -> httpx.Response:
        aufrufe.append((url, kopf))
        if isinstance(antwort, BaseException):
            raise antwort
        return httpx.Response(antwort, text=f"Antwort mit {GEHEIM}")

    monkeypatch.setattr(ablage, "_abruf", abruf)
    befund = ablage.pruefe_texterkennung_extern(KONTEXT)
    assert befund.status is status
    assert aufrufe == [("https://ocr.beispiel.example/v1/models", {"Authorization": f"Bearer {GEHEIM}"})]
    _ohne_geheimnis(*_texte(befund))


# ---------------------------------------------------------------------------------------------- Geodienste


def test_geodienste_ohne_buergerportal_uebersprungen(settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from apps.common import module

    monkeypatch.setattr(module, "aktiv", lambda kennung: False)
    assert ablage.pruefe_geodienste(KONTEXT).status is Status.UEBERSPRUNGEN


@pytest.mark.parametrize(("codes", "status"), [((200, 200, 200), Status.OK), ((200, 503, 200), Status.WARNUNG)])
def test_geodienste_mit_kennung_und_im_takt(
    settings: Any, monkeypatch: pytest.MonkeyPatch, codes: tuple[int, ...], status: Status
) -> None:
    settings.GEOREF_ENABLED = True
    settings.PHOTON_API_URL = "https://photon.beispiel.example/api/"
    getaktet: list[str] = []
    abgerufen: list[tuple[str, dict[str, str]]] = []
    antworten = iter(codes)

    def warten(url: str, dienst: str, max_wait: float | None = None) -> bool:
        getaktet.append(dienst)
        return True

    monkeypatch.setattr(dienste, "warten", warten)

    def abruf(url: str, kopf: dict[str, str], zeitgrenze: float) -> httpx.Response:
        abgerufen.append((url, kopf))
        return httpx.Response(next(antworten))

    monkeypatch.setattr(ablage, "_abruf", abruf)
    befund = ablage.pruefe_geodienste(KONTEXT)
    assert befund.status is status and len(befund.einzelheiten) == 3
    assert getaktet == [dienste.PHOTON, dienste.KACHELN, dienste.NOMINATIM]
    assert abgerufen[0][0] == "https://photon.beispiel.example/api/?q=Rathaus&limit=1"
    assert all(kopf == {"User-Agent": dienste.USER_AGENT} for _, kopf in abgerufen)


def test_geodienste_ohne_freien_takt_fragen_nicht_an(settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    settings.GEOREF_ENABLED = False
    monkeypatch.setattr(dienste, "warten", lambda url, dienst, max_wait=None: False)
    monkeypatch.setattr(ablage, "_abruf", lambda *args: pytest.fail("ohne freien Takt keine Anfrage"))
    befund = ablage.pruefe_geodienste(KONTEXT)
    assert befund.status is Status.UEBERSPRUNGEN and all("nicht geprüft" in zeile for zeile in befund.einzelheiten)


def test_geodienste_bleiben_ohne_netz_unter_der_zeitgrenze(settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stille Firewall: Jede Probe bekommt nur ihren Anteil, der Lauf meldet eine Warnung statt „keine Antwort“."""
    settings.GEOREF_ENABLED = True
    settings.PHOTON_API_URL = "https://photon.beispiel.example/api/"
    budgets: list[float] = []

    def warten(url: str, dienst: str, max_wait: float = 0.0) -> bool:
        budgets.append(max_wait)
        return True

    monkeypatch.setattr(dienste, "warten", warten)

    def haengt(url: str, kopf: dict[str, str], zeitgrenze: float) -> httpx.Response:
        budgets.append(zeitgrenze)
        raise httpx.ConnectTimeout("keine Antwort")

    monkeypatch.setattr(ablage, "_abruf", haengt)
    befund = ablage.pruefe_geodienste(Kontext(zeitgrenze=10.0))
    assert befund.status is Status.WARNUNG
    # Je Probe Warten und Abruf zusammen höchstens ein Viertel der Zeitgrenze (drei Proben plus Reserve)
    assert sum(budgets) <= 10.0 * 3 / 4 + 1e-9


# ---------------------------------------------------------------------------------------------- Admin


@pytest.fixture
def feste_pruefungen(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps.common import admin_integrationen

    eintraege = [
        Pruefung("smtp", "Mailversand (SMTP)", lambda kontext: ok("erreichbar"), 1),
        Pruefung("umgebung-datei", "Abgleich", lambda kontext: ok("nie im Admin"), 2),
    ]
    monkeypatch.setattr(admin_integrationen, "registrierte", lambda: eintraege)


@pytest.mark.django_db
def test_admin_seite_prueft_erst_auf_knopfdruck(feste_pruefungen: None, admin_client: Client) -> None:
    adresse = reverse("admin:common_integrationen")
    seite = admin_client.get(adresse)
    assert seite.status_code == 200
    inhalt = seite.content.decode()
    assert "Jetzt prüfen" in inhalt and "Mailversand (SMTP)" in inhalt and "erreichbar" not in inhalt
    assert "Abgleich" not in inhalt  # braucht die .env, nur im Befehl

    ergebnis = admin_client.post(adresse).content.decode()
    assert "erreichbar" in ergebnis and "Test-E-Mail senden" in ergebnis and "nie im Admin" not in ergebnis


@pytest.mark.django_db
def test_admin_seite_nur_fuer_superuser(feste_pruefungen: None, client: Client, django_user_model: Any) -> None:
    mitarbeiter = django_user_model.objects.create_user(email="team@example.org", password="x" * 16, is_staff=True)
    client.force_login(mitarbeiter)
    assert client.get(reverse("admin:common_integrationen")).status_code == 403
    assert client.post(reverse("admin:common_integrationen")).status_code == 403
