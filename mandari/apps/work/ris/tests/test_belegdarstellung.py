# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Eine Darstellung für Antworten aus den Ratsdaten (Issue #1488, Schritt 3): „Fragen an die Ratsdaten“ und die Recherche
der Schreibhilfe im Editor zeigen wie der Antwortentwurf Fußnoten, offene Punkte und die Zeile „Belegprüfung“.

Die Schreibhilfe schickt dabei nur die Frage an den KI-Dienst, weder das Dokument noch die Markierung. Der Anbieter
folgt einem Drehbuch (``SkriptAnbieter``); es geht kein Aufruf ins Netz.
"""

from __future__ import annotations

import json
import uuid
from typing import Any
from urllib.parse import urlsplit

import pytest
from django.urls import reverse
from django.utils.safestring import SafeString

from apps.common.ki_anbieter import KiEndpunkt
from apps.work.motions.models import Motion, OrganizationAITokenUsage
from apps.work.ris import belege, fragen
from insight_ai.services import chat_service
from insight_ai.services.chat_tools import FRAKTIONSVORGAENGE
from insight_ai.tests.anbieter import SkriptAnbieter, letztes_ergebnis, werkzeuge
from insight_ai.tests.musterstadt import JETZT, FakeSuche, Musterstadt, baue_musterstadt, kennung
from insight_core.models import OParlOrganization, VorgangUrheber

pytestmark = pytest.mark.django_db

STACKIT = "https://api.openai-compat.model-serving.eu01.onstackit.cloud/v1"
ENDPUNKT = KiEndpunkt(
    anbieter="stackit",
    anzeigename="STACKIT AI Model Serving",
    verarbeitungsort="Rechenzentren in Deutschland (EU)",
    base_url=STACKIT,
    api_key="org-testschluessel-geheim",
    modell="eu-modell",
)
FRAGE = "Was wurde zum Radweg an der Musterstraße beschlossen und was kostet er?"


@pytest.fixture(autouse=True)
def _freigabe(settings: Any) -> None:
    settings.KI_ERLAUBTE_HOSTS = [urlsplit(STACKIT).hostname]
    settings.SITE_URL = "https://ratsdaten.example"


@pytest.fixture
def stadt(org: Any, monkeypatch: pytest.MonkeyPatch) -> Musterstadt:
    monkeypatch.setattr("insight_core.services.search_service.get_search_service", lambda: FakeSuche())
    stadt = baue_musterstadt()
    org.body = stadt.body
    org.work_new_design = True
    org.ai_enabled = True
    org.save(update_fields=["body", "work_new_design", "ai_enabled"])
    return stadt


def anbieter(monkeypatch: pytest.MonkeyPatch, *schritte: Any) -> SkriptAnbieter:
    """Endpunkt der Organisation für Editor und Recherche fest, der Anbieter folgt dem Drehbuch."""
    fake = SkriptAnbieter(list(schritte))
    monkeypatch.setattr(fragen, "endpunkt", lambda organization, stufe="mittel": ENDPUNKT)
    monkeypatch.setattr("apps.work.motions.services.endpunkt_fuer_work", lambda organization, stufe="mittel": ENDPUNKT)

    def fuer_endpunkt(endpunkt: KiEndpunkt) -> SkriptAnbieter:
        fake.endpunkte.append(endpunkt)
        return fake

    monkeypatch.setattr(chat_service, "OpenAIKompatiblerProvider", fuer_endpunkt)
    monkeypatch.setattr("django.utils.timezone.now", lambda: JETZT)
    return fake


def antwort_radweg(messages: list[dict[str, Any]]) -> str:
    """Antwort wie von einem Modell: Fakt mit Fundstelle, eine erfundene Zahl, offene Punkte."""
    vorgang = letztes_ergebnis(messages)
    return (
        f"Die Verwaltung hat die [Vorlage {vorgang['az']}]({vorgang['link']}) am {vorgang['datum']} eingebracht.\n\n"
        "Der Radweg kostet 480.000 Euro.\n\n"
        "OFFEN:\n"
        "- Zu den Kosten des Radwegs liegt in den Ratsdaten nichts vor.\n"
    )


def radweg(stadt: Musterstadt) -> list[Any]:
    return [werkzeuge(("vorgang", {"id": str(stadt.vorlage.pk)})), antwort_radweg]


def test_frage_zeigt_offene_punkte_und_belegpruefung(
    org: Any, stadt: Musterstadt, make_member: Any, client_for: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    anbieter(monkeypatch, *radweg(stadt))
    mitglied = make_member(org, ["ris.view"], email="frage@example.org")

    html = (
        client_for(mitglied.user)
        .post(
            reverse("work:ris_frage", kwargs={"org_slug": org.slug}), {"frage": FRAGE}, headers={"HX-Request": "true"}
        )
        .content.decode()
    )

    work_link = f"/work/{org.slug}/ris/papers/{stadt.vorlage.pk}/"
    ki_text = html[html.index('data-ai-generated="true"') : html.index('data-testid="frage-offen"')]
    assert f'<sup><a href="{work_link}" target="_blank"' in ki_text
    # Offene Punkte stehen getrennt und nicht im KI-Text
    offen = html[html.index('data-testid="frage-offen"') :]
    assert "Zu den Kosten des Radwegs" in offen and "Kosten des Radwegs" not in ki_text
    # Die erfundene Zahl markiert ihren Absatz, die Zeile „Belegprüfung“ zählt ihn
    assert "Bitte prüfen: Die Angabe 480.000 steht nicht in den abgerufenen Ratsdaten." in ki_text
    assert '<span class="wf-beleg-pruefung-teil wf-beleg-pruefung-warn">1 bitte prüfen</span>' in html
    assert ">1 belegt</span>" in html and ">1 Fundstelle</span>" in html


def test_schreibhilfe_recherchiert_nur_mit_der_frage(
    org: Any, stadt: Musterstadt, make_member: Any, client_for: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = anbieter(monkeypatch, *radweg(stadt))
    mitglied = make_member(org, ["motions.view", "motions.edit", "ris.view"], email="schreibhilfe@example.org")

    antwort = client_for(mitglied.user).post(
        reverse("work:document_ai", kwargs={"org_slug": org.slug}),
        {
            "action": "ratsdaten",
            "instruction": FRAGE,
            "text": "<p>Geheimer Antragstext der Fraktion</p>",
            "selected_text": "Geheime Markierung",
            "history": json.dumps([{"role": "user", "content": "Geheimer Verlauf"}]),
        },
    )

    assert antwort.status_code == 200, antwort.content
    daten = antwort.json()
    assert daten["success"] is True and daten["ai_generated"] is True and "quota" in daten
    # Nur die Frage geht an den KI-Dienst: weder Dokument noch Markierung noch Verlauf
    gesendet = json.dumps([a["messages"] for a in fake.aufrufe], ensure_ascii=False)
    assert "Radweg an der Musterstraße beschlossen" in gesendet and "Schreibhilfe im Dokumenteditor" in gesendet
    assert "Geheim" not in gesendet and org.name not in gesendet
    assert fake.endpunkte == [ENDPUNKT]
    # Dieselbe Darstellung wie Frage und Antwortentwurf, vom Server gerendert
    html = daten["html"]
    assert 'data-testid="ki-ratsdaten"' in html and "Belegprüfung" in html and "<sup><a href=" in html
    assert "Zu den Kosten des Radwegs" in html and "1 bitte prüfen" in html
    # Zum Einfügen: Fußnoten als [1], Quellenverzeichnis mit der öffentlichen Seite, nichts aus Work
    oeffentlich = f"https://ratsdaten.example/insight/vorgaenge/{stadt.vorlage.pk}/"
    assert "[1]" in daten["einfuegen"] and f'href="{oeffentlich}"' in daten["einfuegen"]
    assert "/work/" not in daten["einfuegen"] and "<sup" not in daten["einfuegen"]
    assert daten["text"].endswith(f"Quellen\n[1] Radweg an der Musterstraße\n    {oeffentlich}")
    assert "/work/" not in daten["text"]
    # Als Änderungsvorschlag am Rand: ein Absatz mit Fußnoten und Quellen, die Belegprüfung als Notiz
    vorschlag = daten["vorschlag"]
    assert "\n" not in vorschlag and "[1]" in vorschlag and "/work/" not in vorschlag
    assert vorschlag.endswith(f"Quellen: [1] Radweg an der Musterstraße, {oeffentlich}")
    assert daten["notiz"] == "Recherche in den Ratsdaten. Belegprüfung: 1 belegt · 1 bitte prüfen · 1 Fundstelle"
    # Verbrauch zählt wie bei jeder Frage
    assert OrganizationAITokenUsage.get_tokens_used(org, OrganizationAITokenUsage.PERIOD_MONTH) > 0


def test_schreibhilfe_recherche_braucht_ratsdaten_recht_und_zeigt_hinweise(
    org: Any, stadt: Musterstadt, make_member: Any, client_for: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = anbieter(monkeypatch, *radweg(stadt))
    ohne = make_member(org, ["motions.view", "motions.edit"], email="ohne-ris@example.org")
    mit = make_member(org, ["motions.view", "motions.edit", "ris.view"], email="mit-ris@example.org")
    adresse = reverse("work:document_ai", kwargs={"org_slug": org.slug})

    abgelehnt = client_for(ohne.user).post(adresse, {"action": "ratsdaten", "instruction": FRAGE})
    assert abgelehnt.status_code == 403

    kurz = client_for(mit.user).post(adresse, {"action": "ratsdaten", "instruction": "Radweg?"}).json()
    assert kurz["success"] is True and kurz["hinweis"] == fragen.ZU_KURZ and "html" not in kurz
    assert fake.aufrufe == []

    # Schalter im KI-Bereich nur mit dem Recht, Ratsdaten zu sehen
    dokument = Motion.objects.create(organization=org, author=mit, title="Radweg", visibility="organization")
    editor = reverse("work:document_editor", kwargs={"org_slug": org.slug, "motion_id": dokument.pk})
    assert 'data-testid="ki-ratsdaten-schalter"' in client_for(mit.user).get(editor).content.decode()
    dokument_ohne = Motion.objects.create(organization=org, author=ohne, title="Radweg", visibility="organization")
    editor_ohne = reverse("work:document_editor", kwargs={"org_slug": org.slug, "motion_id": dokument_ohne.pk})
    assert 'data-testid="ki-ratsdaten-schalter"' not in client_for(ohne.user).get(editor_ohne).content.decode()


def nur_offen(_messages: list[dict[str, Any]]) -> str:
    return "OFFEN:\n- Zu den Kosten des Radwegs liegt in den Ratsdaten nichts vor.\n"


def test_nur_offene_punkte_sind_eine_antwort(
    org: Any, stadt: Musterstadt, make_member: Any, client_for: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Geben die Ratsdaten nichts her, zeigt die Antwort die offenen Punkte statt „keine Antwort“."""
    mitglied = make_member(org, ["ris.view", "motions.view", "motions.edit"], email="offen@example.org")
    anbieter(monkeypatch, werkzeuge(("vorgang", {"id": str(stadt.vorlage.pk)})), nur_offen)
    html = (
        client_for(mitglied.user)
        .post(
            reverse("work:ris_frage", kwargs={"org_slug": org.slug}), {"frage": FRAGE}, headers={"HX-Request": "true"}
        )
        .content.decode()
    )
    assert 'data-testid="frage-nichts"' in html and 'data-testid="frage-offen"' in html
    assert fragen.KEINE_ANTWORT not in html and "Belegprüfung" not in html

    anbieter(monkeypatch, werkzeuge(("vorgang", {"id": str(stadt.vorlage.pk)})), nur_offen)
    daten = (
        client_for(mitglied.user)
        .post(reverse("work:document_ai", kwargs={"org_slug": org.slug}), {"action": "ratsdaten", "instruction": FRAGE})
        .json()
    )
    assert "Zu den Kosten des Radwegs" in daten["html"] and daten["einfuegen"] == "" and daten["text"] == ""
    assert daten["vorschlag"] == "" and daten["notiz"] == ""


def test_vorschlagstext_in_einem_absatz_und_mit_grenze() -> None:
    def absatz(text: str, *, liste: bool = False) -> belege.Absatz:
        return belege.Absatz(html=SafeString(text), text=text, text_belegt=text, liste=liste, belege=1)

    antwort = belege.Belegt(
        absaetze=[absatz("Der Rat hat beschlossen [1]."), absatz("Erster Punkt\nmit Umbruch [2].", liste=True)],
        fundstellen=[
            belege.Fundstelle(1, "Radweg", "paper", "/work/x/ris/papers/1/", "https://ratsdaten.example/v/1/"),
            belege.Fundstelle(2, "Satzung", "eigen", "/work/x/documents/2/"),
        ],
    )
    assert antwort.vorschlagstext(1000) == (
        "Der Rat hat beschlossen [1]. Erster Punkt mit Umbruch [2]. "
        "Quellen: [1] Radweg, https://ratsdaten.example/v/1/; [2] Satzung"
    )
    # Zu lang für einen Vorschlag: dann bleibt nur „Direkt übernehmen“
    assert antwort.vorschlagstext(20) == ""


def _kontext() -> belege.BelegToolContext:
    sitzung = "/work/meine/ris/meetings/11111111-1111-4111-8111-111111111111/"
    ctx = belege.BelegToolContext(body_id=uuid.uuid4(), body_name="Stadt Musterstadt", now=JETZT, org_slug="meine")
    ctx.note(sitzung, "Rat (Mi 07.10.2026)", "meeting", detail=True)
    ctx.ergebnisse.append(json.dumps({"sitzungen": [f"Mi 07.10.2026 17:00 | Rat | Rathaus | {sitzung}"]}))
    return ctx


def test_woche_ueberschriften_zeilenumbrueche_und_fettdruck() -> None:
    """Befunde der Prüfung: Woche aus dem Prompt, Überschrift mit Datum, Umbrüche im Absatz, Fett über einen Link."""
    sitzung = "/work/meine/ris/meetings/11111111-1111-4111-8111-111111111111/"
    ctx = _kontext()
    antwort = fragen.Antwort(frage="Was steht diese Woche an?")
    # JETZT ist Dienstag, 06.10.2026: Die Woche läuft vom 05.10. bis 11.10.2026
    belege.aufbereiten(
        antwort,
        "### Sitzungen am 07.10.2026\n"
        f"**Der [Rat]({sitzung}) tagt** diese Woche (05.10.2026 bis 11.10.2026).\n"
        "Ort: Rathaus\n\n"
        "OFFEN: nichts\n",
        ctx,
        anfrage=antwort.frage,
        now=JETZT,
    )

    ueberschrift, absatz = antwort.absaetze
    assert ueberschrift.ueberschrift and not ueberschrift.hinweise and ueberschrift.stand == "ueberschrift"
    assert not absatz.hinweise and absatz.stand == "belegt"
    assert absatz.text == "Der Rat tagt diese Woche (05.10.2026 bis 11.10.2026).\nOrt: Rathaus"
    assert "**" not in absatz.html and "**" not in absatz.text_belegt
    assert "<br>Ort: Rathaus" in absatz.html
    assert "<p>Der Rat [1] tagt diese Woche (05.10.2026 bis 11.10.2026).<br>Ort: Rathaus</p>" in antwort.editor_html()
    assert antwort.belegpruefung == [("1 belegt", False), ("1 Fundstelle", False)]


# --- Schritt 4: Vorgänge unserer Fraktion (öffentliche Ratsdaten, Issue #1138) ------------------------


def _fraktion_mit_antrag(org: Any, stadt: Musterstadt) -> Any:
    """Fraktion im RIS, die die Organisation vertritt, als antragstellende Fraktion der Radweg-Vorlage."""
    fraktion = OParlOrganization.objects.create(
        external_id=kennung("organizations"), body=stadt.body, name="Fraktion Muster", organization_type="faction"
    )
    org.oparl_organizations.add(fraktion)
    VorgangUrheber.objects.create(
        paper_id=stadt.vorlage.pk,
        body_id=stadt.body.pk,
        organisation_id=fraktion.pk,
        bezeichnung="Fraktion Muster",
        herkunft=VorgangUrheber.SOURCE,
    )
    # Ein Antrag einer anderen Fraktion zum selben Thema erscheint nicht
    andere = OParlOrganization.objects.create(external_id=kennung("organizations"), body=stadt.body, name="Andere")
    VorgangUrheber.objects.create(
        paper_id=stadt.grundstueck.pk,
        body_id=stadt.body.pk,
        organisation_id=andere.pk,
        bezeichnung="Andere",
        herkunft=VorgangUrheber.SOURCE,
    )
    return fraktion


def antwort_fraktion(messages: list[dict[str, Any]]) -> str:
    [vorgang] = letztes_ergebnis(messages)["vorgaenge"]
    return f"Unsere Fraktion hat die [Vorlage {vorgang['az']}]({vorgang['link']}) eingebracht.\n\nOFFEN: nichts\n"


def test_vorgaenge_der_fraktion_nur_mit_hinterlegter_fraktion(
    org: Any, stadt: Musterstadt, make_member: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    mitglied = make_member(org, ["ris.view"], email="fraktion@example.org")
    fake = anbieter(monkeypatch, werkzeuge((FRAKTIONSVORGAENGE, {"thema": "Radweg"})), antwort_fraktion)

    # Ohne hinterlegte Fraktion: kein Werkzeug, auch nicht auf Zuruf
    ohne = fragen.beantworten(org, mitglied, "Was hat unsere Fraktion zum Radweg beantragt?", stadt.body)
    namen = {tool["function"]["name"] for tool in fake.aufrufe[0]["tools"]}
    assert FRAKTIONSVORGAENGE not in namen
    assert "Unbekanntes Werkzeug" in json.dumps(fake.aufrufe[1]["messages"], ensure_ascii=False)
    assert not ohne.fundstellen

    _fraktion_mit_antrag(org, stadt)
    fake = anbieter(monkeypatch, werkzeuge((FRAKTIONSVORGAENGE, {"thema": "Radweg"})), antwort_fraktion)
    antwort = fragen.beantworten(org, mitglied, "Was hat unsere Fraktion zum Radweg beantragt?", stadt.body)

    erster = fake.aufrufe[0]
    assert FRAKTIONSVORGAENGE in {tool["function"]["name"] for tool in erster["tools"]}
    assert "EIGENE FRAKTION" in erster["messages"][0]["content"]
    ergebnis = json.loads(fake.aufrufe[1]["messages"][-1]["content"])
    assert [v["az"] for v in ergebnis["vorgaenge"]] == [stadt.vorlage.reference]
    # Öffentliche Ratsdaten: Fundstelle wie jeder Vorgang, mit Link in Work
    assert [f.url for f in antwort.fundstellen] == [f"/work/{org.slug}/ris/papers/{stadt.vorlage.pk}/"]
    assert antwort.geprueft


def test_buergerportal_bietet_das_fraktionswerkzeug_nie_an() -> None:
    from insight_ai.services import chat_tools

    assert FRAKTIONSVORGAENGE not in chat_tools.TOOL_NAMES and FRAKTIONSVORGAENGE not in chat_tools.HANDLERS
