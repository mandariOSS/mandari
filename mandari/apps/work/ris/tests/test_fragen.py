# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fragen an die Ratsdaten in Work (Issue #853): Antwort über die Werkzeug-Schicht aus #899 mit Quellen und Links in
Work, nur öffentliche Ratsdaten an den Anbieter, je Organisation abschaltbar, Kontingente wie im Editor.

Der Anbieter ist ersetzt (``SkriptAnbieter`` aus den Tests von #899) oder antwortet über ``httpx.MockTransport``; es
geht kein Aufruf ins Netz. Der Endpunkt kommt nur aus ``endpunkt_fuer_work`` (Issue #950, Positivliste
``KI_ERLAUBTE_HOSTS``).
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
from django.core.cache import cache
from django.urls import reverse

from apps.common.feldverschluesselung import fuer_update
from apps.common.ki_anbieter import KiEndpunkt
from apps.common.models import AISettings
from apps.common.tests.verbindungsprobe import pool_erschoepft
from apps.tenants.models import Organization
from apps.work.motions.ai_security import AIRateLimiter
from apps.work.motions.models import Motion, OrganizationAITokenUsage
from apps.work.ris import belege, fragen
from insight_ai.services import chat_service
from insight_ai.services.chat_service import ChatAbbruchError, Usage
from insight_ai.tests.anbieter import SkriptAnbieter, antwort_sitzungen, diese_woche, werkzeuge
from insight_ai.tests.musterstadt import JETZT, FakeSuche, Musterstadt, baue_musterstadt
from insight_core.models import ChatUsage

pytestmark = pytest.mark.django_db

STACKIT = "https://api.openai-compat.model-serving.eu01.onstackit.cloud/v1"
#: Endpunkt der Organisation in den Tests mit Drehbuch-Anbieter (statt endpunkt_fuer_work)
ENDPUNKT = KiEndpunkt(
    anbieter="stackit",
    anzeigename="STACKIT AI Model Serving",
    verarbeitungsort="Rechenzentren in Deutschland (EU)",
    base_url=STACKIT,
    api_key="org-testschluessel-geheim",
    modell="eu-modell",
)


@pytest.fixture(autouse=True)
def _freigabe(settings: Any) -> None:
    """Die Positivliste hat keinen Standard: Die Tests geben den Host der Vorlage ausdrücklich frei."""
    settings.KI_ERLAUBTE_HOSTS = [urlsplit(STACKIT).hostname]


@pytest.fixture
def stadt(org: Any, monkeypatch: pytest.MonkeyPatch) -> Musterstadt:
    monkeypatch.setattr("insight_core.services.search_service.get_search_service", lambda: FakeSuche())
    stadt = baue_musterstadt()
    org.body = stadt.body
    org.work_new_design = True
    org.ai_enabled = True
    org.save(update_fields=["body", "work_new_design", "ai_enabled"])
    return stadt


@pytest.fixture
def mitglied(org: Any, make_member: Any) -> Any:
    return make_member(org, ["ris.view", "motions.view"], email="fragen@example.org")


def anbieter(monkeypatch: pytest.MonkeyPatch, *schritte: Any, verfuegbar: bool = True) -> SkriptAnbieter:
    """Endpunkt der Organisation fest, der Anbieter für ihn folgt dem Drehbuch (``fake.endpunkte``: gefragte Endpunkte)."""
    fake = SkriptAnbieter(list(schritte), verfuegbar=verfuegbar)
    monkeypatch.setattr(fragen, "endpunkt", lambda organization, stufe="mittel": ENDPUNKT)

    def fuer_endpunkt(endpunkt: KiEndpunkt) -> SkriptAnbieter:
        fake.endpunkte.append(endpunkt)
        return fake

    monkeypatch.setattr(chat_service, "OpenAIKompatiblerProvider", fuer_endpunkt)
    monkeypatch.setattr("django.utils.timezone.now", lambda: JETZT)
    return fake


def _sitzungen_dieser_woche() -> list[Any]:
    return [
        lambda messages: [("sitzungen_im_zeitraum", dict(zip(("von", "bis"), diese_woche(messages), strict=True)))],
        antwort_sitzungen,
    ]


def test_antwort_mit_links_und_quellen_in_work(
    org: Any, stadt: Musterstadt, mitglied: Any, client_for: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = anbieter(monkeypatch, *_sitzungen_dieser_woche())
    Motion.objects.create(organization=org, author=mitglied, title="Geheimer Entwurf Kita", visibility="organization")

    antwort = client_for(mitglied.user).post(
        reverse("work:ris_frage", kwargs={"org_slug": org.slug}),
        {"frage": "Welche Sitzungen finden diese Woche statt?"},
        headers={"HX-Request": "true"},
    )

    html = antwort.content.decode()
    work_link = f"/work/{org.slug}/ris/meetings/{stadt.rat_sitzung.pk}/"
    assert antwort.status_code == 200 and "<html" not in html
    # Dieselbe Darstellung wie der Antwortentwurf (Issue #1488, Schritt 3): Fußnote im Text, Verzeichnis daneben
    assert f'<sup><a href="{work_link}" target="_blank"' in html and "/insight/termine/" not in html
    assert "KI-Antwort aus den öffentlichen Ratsdaten von Stadt Musterstadt; maßgeblich sind die Fundstellen." in html
    # Drei Sitzungen in dieser Woche: drei belegte Listenpunkte, der Einleitungssatz ohne Fundstelle
    assert 'data-testid="frage-belegpruefung"' in html and ">3 belegt</span>" in html
    assert ">1 ohne Fundstelle</span>" in html and ">3 Fundstellen</span>" in html
    # Maschinenlesbar gekennzeichnet ist genau der KI-Text, nicht das Verzeichnis (EU AI Act Art. 50, Issue #938)
    assert html.count('data-ai-generated="true"') == 1
    ki_text = html[html.index('data-ai-generated="true"') : html.index('data-testid="frage-fundstellen"')]
    assert f'<sup><a href="{work_link}"' in ki_text and '<ul class="wf-beleg-liste">' in ki_text
    assert html.count(f'href="{work_link}"') == 2  # als Fußnote und im Verzeichnis
    # Systemprompt von Work mit den Regeln für Fundstellen und offene Punkte, Links im Werkzeugergebnis auf Work
    gesendet = json.dumps([a["messages"] for a in fake.aufrufe], ensure_ascii=False)
    assert "mandari Work" in gesendet and "Stadt Musterstadt" in gesendet and work_link in gesendet
    assert "OFFEN:" in gesendet
    # Nur öffentliche Ratsdaten gehen an den Anbieter: nichts aus der Organisation
    assert "Geheimer Entwurf" not in gesendet and org.name not in gesendet
    # Gefragt wird genau der einmal aufgelöste Endpunkt der Organisation
    assert fake.endpunkte == [ENDPUNKT]
    # Verbrauch zählt für das Kontingent der Organisation; die Frage selbst wird nicht gespeichert
    assert OrganizationAITokenUsage.get_tokens_used(org, OrganizationAITokenUsage.PERIOD_MONTH) > 0
    assert not ChatUsage.objects.exists()


def test_abgeschaltet_kontingent_und_demo_ohne_anbieter(
    org: Any, stadt: Musterstadt, mitglied: Any, client_for: Any, monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    fake = anbieter(monkeypatch, *_sitzungen_dieser_woche())
    client = client_for(mitglied.user)
    suche = reverse("work:ris_search", kwargs={"org_slug": org.slug})
    assert 'id="ki-starten"' in client.get(suche).content.decode()

    org.ai_enabled = False
    org.save(update_fields=["ai_enabled"])
    assert 'id="ki-starten"' not in client.get(suche).content.decode()
    abgelehnt = client.post(reverse("work:ris_frage", kwargs={"org_slug": org.slug}), {"frage": "Was steht morgen an?"})
    assert fragen.KEIN_ZUGANG in abgelehnt.content.decode()

    # Keine freien Credits (Issue #1641) schalten das Feld nicht ab; erst der Aufruf meldet aufgebrauchte Credits
    org.ai_enabled = True
    org.ki_credits_monat = 0
    org.save(update_fields=["ai_enabled", "ki_credits_monat"])
    assert fragen.verfuegbar(org)
    org.ki_credits_monat = None
    org.ai_token_limit_daily = 10
    org.save(update_fields=["ki_credits_monat", "ai_token_limit_daily"])
    erschoepft = fragen.beantworten(org, mitglied, "Welche Sitzungen finden diese Woche statt?", stadt.body)
    assert erschoepft.hinweis == "Tageslimit für KI-Tokens erreicht."

    org.ai_token_limit_daily = 100_000
    org.save(update_fields=["ai_token_limit_daily"])
    settings.DEMO_INSTANCE = True
    assert not fragen.verfuegbar(org)
    settings.DEMO_INSTANCE = False
    assert fragen.verfuegbar(org)
    monkeypatch.setattr(fragen, "endpunkt", lambda organization, stufe="mittel": None)
    assert not fragen.verfuegbar(org)
    assert fragen.beantworten(org, mitglied, "Welche Sitzungen finden diese Woche statt?", stadt.body).hinweis == (
        fragen.KEIN_ZUGANG
    )
    assert fake.aufrufe == []


def test_filter_kurze_fragen_und_fehler_ohne_ausnahmetext(
    org: Any, stadt: Musterstadt, mitglied: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = anbieter(monkeypatch, *_sitzungen_dieser_woche())

    # Ein Stichwort genügt (Überblick, Issue #1823); ohne ein Wort gibt es nichts zu recherchieren
    assert fragen.beantworten(org, mitglied, "?", stadt.body).hinweis == fragen.KEIN_THEMA
    blockiert = fragen.beantworten(org, mitglied, "Bitte an max@example.org schreiben, wann tagt der Rat", stadt.body)
    assert blockiert.hinweis and not blockiert.absaetze
    assert (
        fragen.beantworten(org, mitglied, "Welche Sitzungen gibt es diese Woche?", None).hinweis
        == fragen.KEINE_RATSDATEN
    )
    assert fake.aufrufe == []

    def kaputt(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("geheimer Fehlertext")

    monkeypatch.setattr(chat_service, "process_chat_message", kaputt)
    vorher = AIRateLimiter.get_remaining(mitglied.user_id, "per_day")
    fehler = fragen.beantworten(org, mitglied, "Welche Sitzungen finden diese Woche statt?", stadt.body)
    assert fehler.hinweis == fragen.NICHT_ERREICHBAR and "geheim" not in fehler.hinweis
    # Auch der Fehlschlag zählt für die Grenze je Person
    assert AIRateLimiter.get_remaining(mitglied.user_id, "per_day") == vorher - 1


def test_fehlschlag_bucht_grenze_und_verbrauch(
    org: Any, stadt: Musterstadt, mitglied: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scheitert die Antwort nach einer Werkzeugrunde, zählen Anfrage und Token der Runde davor (Kontingente)."""
    fake = anbieter(
        monkeypatch,
        werkzeuge(("gremien", {})),
        ValueError("Der KI-Anbieter hat nicht geantwortet."),
        ValueError("Der KI-Anbieter hat nicht geantwortet."),
    )
    vorher = AIRateLimiter.get_remaining(mitglied.user_id, "per_day")

    fehler = fragen.beantworten(org, mitglied, "Welche Gremien gibt es in der Stadt?", stadt.body)

    assert fehler.hinweis == fragen.NICHT_ERREICHBAR and not fehler.absaetze
    assert len(fake.aufrufe) == 3 and fake.endpunkte == [ENDPUNKT]
    assert AIRateLimiter.get_remaining(mitglied.user_id, "per_day") == vorher - 1
    assert OrganizationAITokenUsage.get_tokens_used(org, OrganizationAITokenUsage.PERIOD_MONTH) > 0


def test_fehlschlag_mit_verbrauch_aus_dem_chat_dienst(
    org: Any, stadt: Musterstadt, mitglied: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    anbieter(monkeypatch)

    def abbruch(*args: Any, **kwargs: Any) -> Any:
        raise ChatAbbruchError("weg", Usage(prompt_tokens=700, completion_tokens=50, rounds=1))

    monkeypatch.setattr(chat_service, "process_chat_message", abbruch)
    fragen.beantworten(org, mitglied, "Welche Gremien gibt es in der Stadt?", stadt.body)
    assert OrganizationAITokenUsage.get_tokens_used(org, OrganizationAITokenUsage.PERIOD_MONTH) == 750


def test_antwort_auch_wenn_das_buchen_am_erschoepften_pool_scheitert(
    org: Any, stadt: Musterstadt, mitglied: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """
    Issue #1024: Scheitert das Buchen nach dem KI-Aufruf am erschöpften Pool, kommt die Antwort trotzdem; die Warnung
    nennt den Grund ohne Frage, Person oder Organisation. Andere Fehler beim Buchen gehen weiter nach oben.
    """
    from apps.work.motions.services import MotionAIService

    def erschoepft(self: Any, total_tokens: int, *_richtungen: Any) -> None:
        raise pool_erschoepft()

    monkeypatch.setattr(MotionAIService, "verbrauch_buchen", erschoepft)
    anbieter(monkeypatch, *_sitzungen_dieser_woche())
    with caplog.at_level(logging.WARNING, logger="apps.work.ris.fragen"):
        antwort = fragen.beantworten(org, mitglied, "Welche Sitzungen finden diese Woche statt?", stadt.body)

    assert antwort.absaetze and not antwort.hinweis
    assert f"/work/{org.slug}/ris/meetings/{stadt.rat_sitzung.pk}/" in [f.url for f in antwort.fundstellen]
    warnungen = [r.getMessage() for r in caplog.records if r.name == "apps.work.ris.fragen"]
    assert len(warnungen) == 1 and "Verbrauch nicht gebucht (Pool erschöpft" in warnungen[0], warnungen
    assert not any(teil in warnungen[0] for teil in ("Sitzungen", org.slug, org.name, "fragen@example.org"))

    # Auch nach einem Fehlschlag bleibt es beim festen Hinweis
    anbieter(monkeypatch, werkzeuge(("gremien", {})), ValueError("keine Antwort"), ValueError("keine Antwort"))
    fehler = fragen.beantworten(org, mitglied, "Welche Gremien gibt es in der Stadt?", stadt.body)
    assert fehler.hinweis == fragen.NICHT_ERREICHBAR

    def kaputt(self: Any, total_tokens: int, *_richtungen: Any) -> None:
        raise RuntimeError("kein Datenbankfehler")

    monkeypatch.setattr(MotionAIService, "verbrauch_buchen", kaputt)
    anbieter(monkeypatch, *_sitzungen_dieser_woche())
    with pytest.raises(RuntimeError):
        fragen.beantworten(org, mitglied, "Welche Sitzungen finden diese Woche statt?", stadt.body)


def test_ohne_javascript_eigene_seite_get_fuehrt_zur_suche(
    org: Any, stadt: Musterstadt, mitglied: Any, client_for: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    anbieter(monkeypatch, *_sitzungen_dieser_woche())
    client = client_for(mitglied.user)
    adresse = reverse("work:ris_frage", kwargs={"org_slug": org.slug})

    seite = client.post(adresse, {"frage": "Welche Sitzungen finden diese Woche statt?"}).content.decode()
    assert "<html" in seite and "KI-Recherche" in seite and "Zur Suche" in seite
    # Im neuen Erscheinungsbild wie die übrigen Seiten (Kopfband, Zahl der Seiten ohne Umstellung: 0, Issue #951)
    assert 'data-gestaltung="neu"' in seite

    zurueck = client.get(adresse)
    assert zurueck.status_code == 302 and zurueck["Location"] == reverse(
        "work:ris_search", kwargs={"org_slug": org.slug}
    )


def test_antwort_maskiert_und_nur_gelieferte_links_werden_fundstellen() -> None:
    """Die Antwort stammt vom KI-Dienst: alles maskiert, nur Links auf gelieferte Einträge werden Fußnoten."""
    sitzung = "/work/meine/ris/meetings/11111111-1111-4111-8111-111111111111/"
    ctx = belege.BelegToolContext(body_id=uuid.uuid4(), body_name="Stadt Musterstadt", now=JETZT, org_slug="meine")
    ctx.note(sitzung, "Rat (Di 07.10.2026)", "meeting", detail=True)
    ctx.ergebnisse.append(json.dumps({"sitzungen": [f"Di 07.10.2026 17:00 | Rat | Rathaus | {sitzung}"]}))
    antwort = fragen.Antwort(frage="Wann tagt der Rat?")

    belege.aufbereiten(
        antwort,
        "## Ergebnis\n"
        f"Der **Rat** tagt am [07.10.2026]({sitzung}) <script>alert(1)</script>.\n"
        "- [fremd](https://boese.example/x)\n"
        "- [andere Organisation](/work/andere/ris/papers/2/)\n"
        '- [Trick](/work/meine/x" onmouseover="y)\n'
        "- [Skript](javascript:alert(1))\n\n"
        "Zweiter Absatz\n\n"
        "OFFEN:\n- Ob der Rat öffentlich tagt, steht nicht in den Ratsdaten.\n",
        ctx,
        anfrage=antwort.frage,
        now=JETZT,
    )

    html = "".join(str(absatz.html) for absatz in antwort.absaetze)
    ueberschrift, satz, *liste, schluss = antwort.absaetze
    assert ueberschrift.ueberschrift and ueberschrift.text == "Ergebnis"
    assert "<strong>Rat</strong>" in html and f'<sup><a href="{sitzung}" target="_blank"' in html
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "boese.example" not in html and "/work/andere/" not in html and "javascript:" not in html
    assert 'onmouseover="' not in html and html.count("<a ") == 1
    # Fremde Ziele verlieren den Link, der Listenpunkt wird zum Prüfen markiert; ein Ziel mit Leerzeichen ist kein Link
    fremd, andere, trick, skript = liste
    assert fremd.hinweise == andere.hinweise == skript.hinweise == (belege.FREMDE_FUNDSTELLE,)
    assert not trick.hinweise and "&quot; onmouseover=&quot;" in trick.html
    assert [block.liste for block in antwort.bloecke] == [False, False, True, False]
    assert satz.stand == "belegt" and schluss.stand == "ohne" and ueberschrift.stand == "ueberschrift"
    assert antwort.offen == ["Ob der Rat öffentlich tagt, steht nicht in den Ratsdaten."]
    assert antwort.belegpruefung == [
        ("1 belegt", False),
        ("3 bitte prüfen", True),
        ("2 ohne Fundstelle", False),
        ("1 Fundstelle", False),
    ]
    assert antwort.belegpruefung_text == "Belegprüfung: 1 belegt · 3 bitte prüfen · 2 ohne Fundstelle · 1 Fundstelle"


def test_werkzeugkontext_verlinkt_auf_work(org: Any, stadt: Musterstadt) -> None:
    ctx = fragen.WorkToolContext(body_id=stadt.body.pk, body_name="Stadt Musterstadt", now=JETZT, org_slug=org.slug)

    assert ctx.link("paper_detail", stadt.body.pk) == f"/work/{org.slug}/ris/papers/{stadt.body.pk}/"
    assert ctx.link("person_detail", stadt.body.pk).startswith(f"/work/{org.slug}/ris/persons/")


@pytest.fixture
def anfragen(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    """Jede HTTP-Anfrage an einen KI-Anbieter landet hier statt im Netz (Antwort ohne Werkzeugaufrufe)."""
    gesendet: list[httpx.Request] = []

    def antwort(request: httpx.Request) -> httpx.Response:
        gesendet.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "Antwort."}}], "usage": {}})

    echter_client = httpx.Client

    def client(**kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(antwort)
        return echter_client(**kwargs)

    monkeypatch.setattr(httpx, "Client", client)
    cache.delete(AISettings.CACHE_KEY)
    return gesendet


def test_endpunkt_der_organisation_aus_der_ki_konfiguration(
    org: Any, stadt: Musterstadt, mitglied: Any, anfragen: list[httpx.Request]
) -> None:
    """Fragen nutzen den Endpunkt der Organisation wie Schreibhilfe und Co-Editor, keinen fest eingebauten (#950)."""
    org.set_ai_api_key("org-testschluessel-geheim")
    org.ai_provider = "stackit"
    org.ai_model = "eu-modell"
    org.save()

    gewaehlt = fragen.endpunkt(org)
    assert gewaehlt is not None and fragen.verfuegbar(org)
    assert (gewaehlt.chat_url, gewaehlt.modell) == (f"{STACKIT}/chat/completions", "eu-modell")

    antwort = fragen.beantworten(org, mitglied, "Welche Sitzungen finden diese Woche statt?", stadt.body)
    assert not antwort.hinweis and len(anfragen) >= 1
    assert {str(a.url) for a in anfragen} == {f"{STACKIT}/chat/completions"}
    assert {a.headers["Authorization"] for a in anfragen} == {"Bearer org-testschluessel-geheim"}

    # Ohne Schlüssel der Organisation und ohne KI-Einstellungen für Work: kein Endpunkt, kein Fragefeld
    org.set_ai_api_key("")
    org.save()
    assert fragen.endpunkt(org) is None and not fragen.verfuegbar(org)


def test_adresse_ausserhalb_der_positivliste_ohne_fragefeld_und_ohne_aufruf(
    org: Any, stadt: Musterstadt, mitglied: Any, client_for: Any, anfragen: list[httpx.Request]
) -> None:
    # Plattform eingerichtet (freigegeben): trotzdem kein Rückfall, wenn die Organisation eine gesperrte Adresse hat
    ki = AISettings.get_settings()
    ki.provider, ki.enabled, ki.model_name = "stackit", True, "modell-work"
    ki.set_api_key("plattform-testschluessel-geheim")
    ki.save()
    org.set_ai_api_key("org-testschluessel-geheim")
    org.save()
    Organization.objects.filter(pk=org.pk).update(
        **fuer_update(
            org,
            {
                "ai_provider": "eigener",
                "ai_base_url": "https://ki.nicht-freigegeben.example/v1",
                "ai_anzeigename": "Fremd",
                "ai_verarbeitungsort": "unbekannt",
                "ai_model": "modell",
            },
        )
    )
    org.refresh_from_db()
    client = client_for(mitglied.user)

    assert fragen.endpunkt(org) is None and not fragen.verfuegbar(org)
    seite = client.get(reverse("work:ris_search", kwargs={"org_slug": org.slug})).content.decode()
    assert 'id="ki-starten"' not in seite and 'id="ki-antwort"' not in seite
    antwort = client.post(
        reverse("work:ris_frage", kwargs={"org_slug": org.slug}),
        {"frage": "Welche Sitzungen finden diese Woche statt?"},
        headers={"HX-Request": "true"},
    )
    assert fragen.KEIN_ZUGANG in antwort.content.decode()
    assert anfragen == []


def test_live_suche_prueft_das_fragefeld_nicht(
    org: Any, stadt: Musterstadt, mitglied: Any, client_for: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    aufrufe: list[Any] = []

    def verfuegbar(organization: Any) -> bool:
        aufrufe.append(organization)
        return True

    monkeypatch.setattr(fragen, "verfuegbar", verfuegbar)
    client = client_for(mitglied.user)
    suche = reverse("work:ris_search", kwargs={"org_slug": org.slug})

    client.get(suche, {"q": "Radweg"}, headers={"HX-Request": "true"})
    client.get(suche, {"q": "R"}, headers={"HX-Request": "true"})
    assert aufrufe == []
    assert 'id="ki-starten"' in client.get(suche, {"q": "Radweg"}).content.decode() and len(aufrufe) == 1


def test_im_bisherigen_rahmen_fuehrt_die_frage_zur_suche(
    org: Any, stadt: Musterstadt, mitglied: Any, client_for: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = anbieter(monkeypatch, *_sitzungen_dieser_woche())
    org.work_new_design = False
    org.save(update_fields=["work_new_design"])

    antwort = client_for(mitglied.user).post(
        reverse("work:ris_frage", kwargs={"org_slug": org.slug}),
        {"frage": "Welche Sitzungen finden diese Woche statt?"},
    )

    assert antwort.status_code == 302
    assert antwort["Location"] == reverse("work:ris_search", kwargs={"org_slug": org.slug})
    assert fake.aufrufe == []


def _ueberlappende_fragen(
    org: Any, stadt: Musterstadt, mitglied: Any, monkeypatch: pytest.MonkeyPatch, anzahl: int
) -> tuple[list[str], list[fragen.Antwort]]:
    """Ersetzt den Antwortdienst: Während die erste Antwort „läuft“, treffen ``anzahl`` weitere Fragen ein."""
    anbieter(monkeypatch)
    aufrufe: list[str] = []
    ueberlappend: list[fragen.Antwort] = []

    def antworten(frage: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        aufrufe.append(frage)
        if len(aufrufe) == 1:
            ueberlappend.extend(
                fragen.beantworten(org, mitglied, f"Welche Sitzungen gibt es im Monat {n}?", stadt.body)
                for n in range(anzahl)
            )
        return {"response": "Der Rat tagt am Dienstag.", "sources": [], "tokens_used": 800}

    monkeypatch.setattr(chat_service, "process_chat_message", antworten)
    erste = fragen.beantworten(org, mitglied, "Welche Sitzungen finden diese Woche statt?", stadt.body)
    assert erste.absaetze and not erste.hinweis
    return aufrufe, ueberlappend


def test_grenze_je_person_gilt_fuer_ueberlappende_fragen(
    org: Any, stadt: Musterstadt, mitglied: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Zwölf Fragen, von denen elf während der ersten eintreffen: Höchstens zehn je Minute gehen zum Anbieter."""
    aufrufe, ueberlappend = _ueberlappende_fragen(org, stadt, mitglied, monkeypatch, 11)

    assert len(aufrufe) == AIRateLimiter.LIMITS["per_minute"] == 10
    assert [a.hinweis for a in ueberlappend if a.hinweis] == ["Zu viele Anfragen. Bitte warten Sie eine Minute."] * 2
    assert AIRateLimiter.get_remaining(mitglied.user_id, "per_minute") == 0
    # Die Schätzung je Frage ist auf den echten Verbrauch berichtigt; abgewiesene Fragen belegen nichts
    assert OrganizationAITokenUsage.get_tokens_used(org, OrganizationAITokenUsage.PERIOD_DAY) == 10 * 800


def test_kontingent_gilt_fuer_ueberlappende_fragen(
    org: Any, stadt: Musterstadt, mitglied: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reicht das Tageskontingent nur für eine geschätzte Frage, geht während der laufenden keine weitere hinaus."""
    org.ai_token_limit_daily = fragen.GESCHAETZTE_TOKEN + 100
    org.save(update_fields=["ai_token_limit_daily"])

    aufrufe, ueberlappend = _ueberlappende_fragen(org, stadt, mitglied, monkeypatch, 2)

    assert len(aufrufe) == 1
    assert [a.hinweis for a in ueberlappend] == ["Tageslimit für KI-Tokens erreicht."] * 2
    assert OrganizationAITokenUsage.get_tokens_used(org, OrganizationAITokenUsage.PERIOD_DAY) == 800
    # Nur die Frage, die lief, zählt für die Grenze je Person
    assert AIRateLimiter.get_remaining(mitglied.user_id, "per_minute") == 9
