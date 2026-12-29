# SPDX-License-Identifier: AGPL-3.0-or-later
"""
KI-Assistent und Suche im gebuchten Kommunenportal (Epic #2040): Die Kommune schaltet den Assistenten für sich ein,
hat ein eigenes Tageskontingent und ihre eigene Datenschutzerklärung; die Suche führt mit der Eingabe zu ihm.
Es geht kein Aufruf ins Netz.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.common.models import AISettings
from insight_ai.services import chat_service
from insight_core import kommunenportal, portaldomains
from insight_core.admin_portal import KommunenportalAdmin
from insight_core.models import ChatUsage, Kommunenportal, OParlBody, OParlPaper, OParlSource, PortalDomain
from insight_core.services import chat_guard, search_service
from insight_core.tests.test_suche_parameter_und_bezug import _Aufzeichnung
from insight_search.vektor import suche as vektorsuche

pytestmark = pytest.mark.django_db

HOST = "ris.beispielstadt.example"
DATENSCHUTZ = "https://www.beispielstadt.example/datenschutz"
CHAT = "/insight/chat/"
FRAGE = "Wann wird der Radweg gebaut?"
ANTWORT = {
    "response": "Der Rat berät am Dienstag.",
    "sources": [],
    "tokens_used": 900,
    "prompt_tokens": 700,
    "completion_tokens": 200,
    "rounds": 2,
}


@pytest.fixture(autouse=True)
def _umgebung(settings: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    settings.SITE_URL = "https://mandari.example.org"
    settings.ALLOWED_HOSTS = ["testserver"]
    settings.INSIGHT_KI_ASSISTENT = False  # im gemeinsamen Bürgerportal aus
    settings.KI_ERLAUBTE_HOSTS = ["api.openai-compat.model-serving.eu01.onstackit.cloud"]
    ki = AISettings.get_settings()
    ki.provider, ki.insight_enabled, ki.insight_model = "stackit", True, "modell-portal"
    ki.set_api_key("kommunenportal-testschluessel-geheim-0123456789")
    ki.save()
    monkeypatch.setattr(chat_service, "process_chat_message", lambda message, **kwargs: dict(ANTWORT))
    cache.clear()
    yield
    cache.clear()


def _kommune(name: str) -> OParlBody:
    quelle = OParlSource.objects.create(name=f"RIS {name}", url=f"https://ris.example.org/{name}/system")
    return OParlBody.objects.create(
        external_id=f"https://ris.example.org/{name}", source=quelle, name=name, slug=name, last_sync=timezone.now()
    )


@pytest.fixture
def kommune(db: Any) -> OParlBody:
    return _kommune("beispielstadt")


def _portal(kommune: OParlBody, **angaben: Any) -> Kommunenportal:
    portal = Kommunenportal.objects.create(
        body=kommune, **{"aktiv": True, "ki_recherche": True, "datenschutz_url": DATENSCHUTZ, **angaben}
    )
    cache.clear()
    return portal


def _besucher(kommune: OParlBody, adresse: str = "198.51.100.7") -> Client:
    client = Client(REMOTE_ADDR=adresse)
    client.get(reverse("insight_core:insight:portal_entry", args=[kommune.slug]))
    return client


def _einwilligen(client: Client, **angaben: Any) -> Any:
    seite = client.get(CHAT, **angaben)
    kennung = seite.context["ki_endpunkt"].einwilligungskennung
    antwort = _senden(client, {"consent": True, "kennung": kennung}, **angaben)
    assert antwort.status_code == 200, antwort.content
    return seite


def _senden(client: Client, daten: dict[str, Any], **angaben: Any) -> Any:
    return client.post(f"{CHAT}api/message/", json.dumps(daten), content_type="application/json", **angaben)


def test_nur_das_portal_mit_schalter_bietet_den_assistenten_an(kommune: OParlBody) -> None:
    andere = _kommune("nachbarstadt")
    _portal(kommune)
    _portal(andere, ki_recherche=False)

    mit = _besucher(kommune).get(CHAT).content.decode()
    ohne = _besucher(andere).get(CHAT).content.decode()

    assert 'x-data="chatApp"' in mit and f'href="{CHAT}"' in mit
    assert "derzeit abgeschaltet" in ohne and f'href="{CHAT}"' not in ohne
    gemeinsam = _besucher(_kommune("drittstadt"))
    assert "derzeit abgeschaltet" in gemeinsam.get(CHAT).content.decode(), "gemeinsames Bürgerportal"
    assert _senden(_besucher(andere), {"message": FRAGE}).status_code == 503


def test_schalter_der_installation_gilt_nicht_im_gebuchten_portal(kommune: OParlBody, settings: Any) -> None:
    settings.INSIGHT_KI_ASSISTENT = True
    _portal(kommune, ki_recherche=False)
    assert "derzeit abgeschaltet" in _besucher(kommune).get(CHAT).content.decode()


def test_einwilligung_nennt_die_datenschutzerklaerung_der_kommune(kommune: OParlBody, settings: Any) -> None:
    settings.INSIGHT_KI_ASSISTENT, settings.MARKETING_URL = True, "https://plattform.example"
    _portal(kommune)
    assert f'href="{DATENSCHUTZ}"' in _besucher(kommune).get(CHAT).content.decode()
    gemeinsam = _besucher(_kommune("nachbarstadt")).get(CHAT).content.decode()
    assert 'href="https://plattform.example/datenschutz/"' in gemeinsam


def test_kontingent_der_kommune_ist_getrennt_vom_gemeinsamen(kommune: OParlBody, settings: Any) -> None:
    settings.INSIGHT_KI_ASSISTENT, settings.INSIGHT_CHAT_DAILY_MAX_CALLS = True, 1
    portal = _portal(kommune, ki_antworten_am_tag=2)
    # Verbrauch im gemeinsamen Bürgerportal zählt hier nicht
    ChatUsage.objects.create(session_key="x", ip_address="192.0.2.1", message="", rounds=5, tokens_used=9000)
    stati = []
    for nummer in range(3):
        client = _besucher(kommune, f"198.51.100.{nummer}")
        _einwilligen(client)
        stati.append(_senden(client, {"message": f"{FRAGE} ({nummer})"}))

    assert [a.status_code for a in stati] == [200, 200, 503]
    assert stati[2].json()["error"] == "daily_budget_reached"
    assert ChatUsage.objects.filter(kommunenportal=portal).count() == 2
    # Umgekehrt zählt der Verbrauch des Portals nicht gegen die Tagesobergrenze des gemeinsamen
    ChatUsage.objects.filter(kommunenportal__isnull=True).delete()
    gemeinsam = _besucher(_kommune("nachbarstadt"), "203.0.113.5")
    _einwilligen(gemeinsam)
    # … auch nicht, solange dort noch eine Antwort läuft oder nachdem das Portal gelöscht ist
    assert chat_guard.platz_belegen(gebucht=True) is not None
    portal.delete()
    assert not ChatUsage.objects.exists()
    assert _senden(gemeinsam, {"message": FRAGE}).status_code == 200


def test_gaeste_haben_im_portal_mehr_fragen(kommune: OParlBody) -> None:
    portal = _portal(kommune)
    client = _besucher(kommune)
    _einwilligen(client)
    schon = [
        ChatUsage(session_key="x", ip_address="198.51.100.7", message="", rounds=2, kommunenportal=portal)
        for _ in range(19)
    ]
    ChatUsage.objects.bulk_create(schon)
    assert _senden(client, {"message": FRAGE}).json()["remaining_today"] == 0
    abgelehnt = _senden(client, {"message": f"{FRAGE} Noch einmal gefragt."})
    assert abgelehnt.status_code == 429
    assert "Konto" not in abgelehnt.json()["message"], "auf der Domain der Kommune gibt es keine Konten"


def test_eigene_domain_mit_csrf_schutz(kommune: OParlBody, monkeypatch: pytest.MonkeyPatch) -> None:
    portal = _portal(kommune)
    jetzt = timezone.now()
    PortalDomain.objects.create(portal=portal, host=HOST)
    PortalDomain.objects.update(bestaetigt_am=jetzt, erreichbar_am=jetzt)
    monkeypatch.setattr(portaldomains, "_stand", None)
    client = Client(enforce_csrf_checks=True, HTTP_HOST=HOST)
    kopf: dict[str, Any] = {"secure": True}
    seite = client.get(CHAT, **kopf)
    assert seite.status_code == 200
    token = client.cookies["csrftoken"].value
    kopf |= {"HTTP_ORIGIN": f"https://{HOST}", "HTTP_X_CSRFTOKEN": token}
    zustimmung = {"consent": True, "kennung": seite.context["ki_endpunkt"].einwilligungskennung}
    assert _senden(client, zustimmung, **kopf).status_code == 200
    antwort = _senden(client, {"message": FRAGE}, **kopf)
    assert antwort.status_code == 200 and antwort.json()["ai_generated"] is True
    fremd = {**kopf, "HTTP_ORIGIN": "https://fremd.example"}
    assert _senden(client, {"message": FRAGE}, **fremd).status_code == 403


def test_vorschau_zeigt_den_assistenten_vor_der_freischaltung(kommune: OParlBody) -> None:
    _portal(kommune, aktiv=False)
    assert "derzeit abgeschaltet" in _besucher(kommune).get(CHAT).content.decode()
    client = Client()
    client.get(kommunenportal.vorschau_pfad(kommune))
    assert 'x-data="chatApp"' in client.get(CHAT).content.decode()


@pytest.mark.parametrize("an", [True, False])
def test_vorschau_zeigt_die_suche_nach_bedeutung_vor_der_freischaltung(
    kommune: OParlBody, an: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Der Schalter gilt in Suche, „Ohne Filter“, „Ähnliche Vorgänge“ und KI-Assistent, nur für diese Kommune."""
    _portal(kommune, aktiv=False, suche_bedeutung=an)
    vorgang, fremder = (
        OParlPaper.objects.create(external_id=f"https://ris.example.org/{b.slug}/v1", body=b, name="Radweg")
        for b in (kommune, _kommune("nachbarstadt"))
    )
    dienst = _Aufzeichnung(treffer=False)
    vorgaben: dict[str, list[Any]] = {"aehnlich": [], "assistent": []}

    def aehnliche(vorgang_id: Any, body_ids: Any, limit: int = 5, vorgabe: bool | None = None) -> vektorsuche.Aehnliche:
        vorgaben["aehnlich"].append(vorgabe)
        return vektorsuche.Aehnliche([], [])

    def antworten(message: str, **angaben: Any) -> dict[str, Any]:
        vorgaben["assistent"].append(angaben["bedeutung"])
        return dict(ANTWORT)

    monkeypatch.setattr(search_service, "get_search_service", lambda: dienst)
    monkeypatch.setattr(vektorsuche, "aehnliche", aehnliche)
    monkeypatch.setattr(chat_service, "process_chat_message", antworten)
    vorschau = Client()
    vorschau.get(kommunenportal.vorschau_pfad(kommune))
    for client in (vorschau, _besucher(kommune)):
        client.get(f"/insight/k/{kommune.slug}/suche/", {"q": "radwege", "period": "12m"})
        for seite in (vorgang, fremder):
            client.get(reverse("insight_core:insight:paper_detail", args=[seite.pk]))
    _einwilligen(vorschau)
    assert _senden(vorschau, {"message": FRAGE}).status_code == 200

    # Suche mit Filter und „Ohne Filter“, erst in der Vorschau, dann ohne sie
    assert [suche["hybrid"] for suche in dienst.suchen] == [an, an, None, None]
    assert vorgaben == {"aehnlich": [an, None, None, None], "assistent": [an]}


def test_suche_fuehrt_mit_der_eingabe_zum_assistenten(kommune: OParlBody, monkeypatch: pytest.MonkeyPatch) -> None:
    _portal(kommune)
    monkeypatch.setattr(search_service, "get_search_service", lambda: None)  # ohne Suchdienst: Ersatzsuche
    suche = f"/insight/k/{kommune.slug}/suche/"
    # Ohne Sitzung führt der Link über den Einstieg der Kommune; die Frage geht mit
    client = Client()
    html = client.get(suche, {"q": FRAGE}).content.decode()
    ziel = f"/insight/k/{kommune.slug}/chat/?frage=Wann+wird+der+Radweg+gebaut%3F"
    assert f'href="{ziel}"' in html
    antwort = client.get(ziel, follow=True)
    assert antwort.redirect_chain == [(f"{CHAT}?frage=Wann+wird+der+Radweg+gebaut%3F", 302)]
    assert f'data-frage="{FRAGE}"' in antwort.content.decode()
    assert not ChatUsage.objects.exists(), "vorausgefüllt, nicht gesendet"
    # Nicht bei Vorlagennummern und nicht, wo es keinen Assistenten gibt
    assert "suche-ki-frage" not in client.get(suche, {"q": "V/0591/2026"}).content.decode()
    Kommunenportal.objects.update(ki_recherche=False)
    cache.clear()
    assert "suche-ki-frage" not in client.get(suche, {"q": FRAGE}).content.decode()


@pytest.mark.parametrize("frage", ['"><script>alert(1)</script>', "a" * 900])
def test_frage_aus_der_adresse_ist_begrenzt_und_maskiert(kommune: OParlBody, frage: str) -> None:
    _portal(kommune)
    antwort = _besucher(kommune).get(CHAT, {"frage": frage})
    assert len(antwort.context["frage"]) <= 500
    assert "<script>alert(1)" not in antwort.content.decode()


def test_speichern_verwirft_den_stand(kommune: OParlBody, django_capture_on_commit_callbacks: Any) -> None:
    portal = _portal(kommune)
    assert kommunenportal.sucht_nach_bedeutung(kommune.pk) is True
    with django_capture_on_commit_callbacks(execute=True):
        portal.suche_bedeutung = False
        portal.save()
    assert kommunenportal.sucht_nach_bedeutung(kommune.pk) is False


def test_admin_nennt_anbieter_und_stand(kommune: OParlBody, settings: Any) -> None:
    from django.contrib import admin

    portal = _portal(kommune)
    ChatUsage.objects.create(session_key="x", ip_address="192.0.2.1", message="", rounds=2, kommunenportal=portal)
    seite = KommunenportalAdmin(Kommunenportal, admin.site)
    assert "STACKIT" in seite.ki_stand(portal) and "Antworten heute: 1." in seite.ki_stand(portal)
    settings.KI_ERLAUBTE_HOSTS = []
    assert seite.ki_stand(portal).startswith("Noch keiner")
    assert "nur nach Wörtern" in seite.suche_stand(portal)
