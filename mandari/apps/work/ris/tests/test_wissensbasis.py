# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Wissensbasis der Fraktion (Issue #1488, Schritt 4): Ordner als Quelle für Entwürfe freigeben, Abschnitte mit Seite,
Fundstelle „Eigene Quelle“ ohne Link im kopierten Text, und die Grenzen: nur freigegebene Ordner, nur Dokumente der
ganzen Organisation, nie Nichtöffentliches, nur mit zugelassenem KI-Endpunkt.

Der Anbieter folgt einem Drehbuch (``SkriptAnbieter``); es geht kein Aufruf ins Netz.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, cast
from urllib.parse import urlsplit

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from apps.common.ki_anbieter import KiEndpunkt
from apps.common.models import AISettings
from apps.work.motions.models import DocumentFolder, Motion
from apps.work.ris import fragen, wissensbasis
from insight_ai.services import chat_service
from insight_ai.tests.anbieter import SkriptAnbieter, letztes_ergebnis, werkzeuge
from insight_ai.tests.musterstadt import JETZT, FakeSuche, Musterstadt, baue_musterstadt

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
SEITENUMBRUCH = '<div data-page-break="true" class="page-break"></div>'
FRAGE = "Was sagt unser Wahlprogramm zum Radverkehr an der Musterstraße?"


@pytest.fixture(autouse=True)
def _freigabe(settings: Any) -> None:
    settings.KI_ERLAUBTE_HOSTS = [urlsplit(STACKIT).hostname]
    settings.SITE_URL = "https://ratsdaten.example"
    # Die KI-Einstellungen liegen im Cache; ohne Leeren gälte die Zulassung eines vorigen Tests weiter
    cache.clear()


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
def zulassen() -> None:
    """Der Betrieb lässt eigene Quellen für den Endpunkt der Plattform zu (KI-Einstellungen)."""
    ki = AISettings.get_settings()
    ki.work_eigene_quellen = True
    ki.save()


def anbieter(monkeypatch: pytest.MonkeyPatch, *schritte: Any) -> SkriptAnbieter:
    fake = SkriptAnbieter(list(schritte))
    monkeypatch.setattr(fragen, "endpunkt", lambda organization, stufe="mittel": ENDPUNKT)

    def fuer_endpunkt(endpunkt: KiEndpunkt) -> SkriptAnbieter:
        fake.endpunkte.append(endpunkt)
        return fake

    monkeypatch.setattr(chat_service, "OpenAIKompatiblerProvider", fuer_endpunkt)
    monkeypatch.setattr("django.utils.timezone.now", lambda: JETZT)
    return fake


def dokument(org: Any, autor: Any, titel: str, html: str, ordner: Any, **felder: Any) -> Motion:
    werte = {"visibility": "organization", "status": "approved", **felder}
    motion = Motion.objects.create(organization=org, author=autor, title=titel, folder=ordner, **werte)
    cast(Any, motion).set_content_encrypted(html)
    motion.save()
    return motion


@pytest.fixture
def ablage(org: Any, make_member: Any) -> dict[str, Any]:
    """Freigegebener Ordner mit Unterordner, ein nicht freigegebener, „Nichtöffentliche Vorgänge“ mit Unterordner."""
    autor = make_member(org, ["motions.create", "motions.view", "ris.view"], email="wissen@example.org")
    programm = DocumentFolder.objects.create(organization=org, name="Programm", ki_quelle=True)
    presse = DocumentFolder.objects.create(organization=org, name="Presse", parent=programm)
    intern = DocumentFolder.objects.create(organization=org, name="Intern", created_by=autor)
    geheim = DocumentFolder.objects.create(organization=org, name=DocumentFolder.NON_PUBLIC_NAME, sworn_in_only=True)
    unter_geheim = DocumentFolder.objects.create(organization=org, name="Grundstücke", parent=geheim, ki_quelle=True)
    wahlprogramm = dokument(
        org,
        autor,
        "Wahlprogramm 2025",
        "<h2>Mobilität</h2><p>Wir wollen sichere Radwege.</p>"
        + SEITENUMBRUCH
        + "<p>Für den Radverkehr an der Musterstraße fordern wir eine geschützte Spur.</p>",
        programm,
    )
    return {
        "autor": autor,
        "programm": programm,
        "presse": presse,
        "intern": intern,
        "unter_geheim": unter_geheim,
        "wahlprogramm": wahlprogramm,
        "presse_dok": dokument(org, autor, "Pressemitteilung Radverkehr", "<p>Radverkehr stärken.</p>", presse),
        "privat": dokument(
            org, autor, "Privat Radverkehr", "<p>Geheimer Radverkehr privat</p>", programm, visibility="private"
        ),
        "entwurf": dokument(
            org, autor, "Entwurf Radverkehr", "<p>Geheimer Radverkehr Entwurf</p>", programm, status="draft"
        ),
        "zurueck": dokument(
            org, autor, "Alt Radverkehr", "<p>Geheimer Radverkehr alt</p>", programm, status="withdrawn"
        ),
        "intern_dok": dokument(org, autor, "Intern Radverkehr", "<p>Geheimer Radverkehr intern</p>", intern),
        "absprache": dokument(
            org,
            autor,
            "Absprache Radverkehr",
            "<p>Geheimer Radverkehr Absprache</p>",
            programm,
            status="internal_review",
        ),
        "wasserzeichen": dokument(
            org, autor, "Markiert Radverkehr", "<p>Geheimer Radverkehr markiert</p>", programm, draft_mark=True
        ),
        "geteilt": dokument(
            org, autor, "Geteilt Radverkehr", "<p>Geheimer Radverkehr geteilt</p>", programm, visibility="shared"
        ),
        "nichtoeffentlich": dokument(
            org, autor, "Grundstück Radverkehr", "<p>Geheimer Radverkehr nö</p>", unter_geheim, visibility="private"
        ),
    }


def test_nur_freigegebene_ordner_und_beschlossene_dokumente_der_ganzen_organisation(
    org: Any, ablage: dict[str, Any], make_member: Any
) -> None:
    assert wissensbasis.freigegebene_ordner(org) == {ablage["programm"].pk, ablage["presse"].pk}
    titel = {d.title for d in wissensbasis.dokumente(org, ablage["autor"])}
    assert titel == {"Wahlprogramm 2025", "Pressemitteilung Radverkehr"}
    # Wer Dokumente nicht ansehen darf, bekommt auch über die Wissensbasis keine
    nur_ris = make_member(org, ["ris.view"], email="nur-ris@example.org")
    assert not list(wissensbasis.dokumente(org, nur_ris))


def test_abschnitte_mit_seite() -> None:
    teile = wissensbasis.abschnitte(
        "<h2>Mobilität</h2><p>Wir wollen &quot;sichere&quot; Radwege.</p>" + SEITENUMBRUCH + "<ul><li>Spur</li></ul>"
    )
    assert [(a.seite, a.nummer, a.text) for a in teile] == [
        (1, 1, 'Mobilität\nWir wollen "sichere" Radwege.'),
        (2, 2, "Spur"),
    ]


def test_abschnitte_ohne_bilder_ohne_kontakt_und_mit_langen_absaetzen() -> None:
    bild = '<img src="data:image/png;base64,' + "A" * 5000 + '">'
    langer = " ".join(["Wort"] * 600) + " Radverkehr am Ende"
    teile = wissensbasis.abschnitte(
        f"<p>{bild}Radverkehr an der Musterstraße</p><p>{langer}</p><p>Pressekontakt: presse@example.org</p>"
    )
    text = "\n".join(a.text for a in teile)
    assert "base64" not in text and "AAAA" not in text and "Radverkehr an der Musterstraße" in text
    # Ein langer Absatz wird geteilt, nicht gekürzt: auch sein Ende ist durchsuchbar
    assert "Radverkehr am Ende" in text and all(len(a.text) <= 2 * wissensbasis.ABSCHNITT_ZEICHEN for a in teile)
    assert "presse@example.org" not in text and wissensbasis.ENTFERNT in text


def test_buergerportal_und_mcp_kennen_die_wissensbasis_nicht(stadt: Musterstadt) -> None:
    from insight_ai.services import chat_tools

    ctx = chat_tools.context_for(stadt.body.pk, now=JETZT)
    assert ctx is not None and ctx.zusatzwerkzeug(wissensbasis.WERKZEUG) is None
    assert wissensbasis.WERKZEUG not in chat_tools.HANDLERS and wissensbasis.WERKZEUG not in chat_tools.TOOL_NAMES


def test_zulassung_durch_betrieb_oder_eigenen_schluessel(org: Any, stadt: Musterstadt, ablage: dict[str, Any]) -> None:
    autor = ablage["autor"]
    assert not wissensbasis.zugelassen(org) and not wissensbasis.verfuegbar(org, autor)
    org.set_ai_api_key("eigener-schluessel")
    org.save()
    assert wissensbasis.verfuegbar(org, autor)
    org.ai_enabled = False
    org.save(update_fields=["ai_enabled"])
    assert not wissensbasis.zugelassen(org)


def antwort_aus_quelle(messages: list[dict[str, Any]]) -> str:
    abschnitt = letztes_ergebnis(messages)["abschnitte"][0]
    return (
        f"Unsere Fraktion fordert eine geschützte Spur ([Wahlprogramm, S. {abschnitt['seite']}]({abschnitt['link']})).\n\n"
        "OFFEN: nichts\n"
    )


def test_eigene_quellen_als_fundstelle_ohne_link(
    org: Any, stadt: Musterstadt, ablage: dict[str, Any], zulassen: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = anbieter(
        monkeypatch, werkzeuge((wissensbasis.WERKZEUG, {"suchtext": "Radverkehr Musterstraße"})), antwort_aus_quelle
    )

    antwort = fragen.beantworten(org, ablage["autor"], FRAGE, stadt.body)

    erster = fake.aufrufe[0]
    assert wissensbasis.WERKZEUG in {tool["function"]["name"] for tool in erster["tools"]}
    assert "EIGENE QUELLEN" in erster["messages"][0]["content"]
    gesendet = json.dumps([a["messages"] for a in fake.aufrufe], ensure_ascii=False)
    # Nur Abschnitte aus freigegebenen Ordnern und organisationsweiten Dokumenten gehen hinaus
    assert "geschützte Spur" in gesendet and "Geheimer" not in gesendet
    ergebnis = json.loads(fake.aufrufe[1]["messages"][-1]["content"])
    assert ergebnis["abschnitte"][0]["titel"] == "Wahlprogramm 2025" and ergebnis["abschnitte"][0]["seite"] == 2
    [fundstelle] = antwort.fundstellen
    editor = reverse("work:document_editor", kwargs={"org_slug": org.slug, "motion_id": ablage["wahlprogramm"].pk})
    assert fundstelle.eigen and fundstelle.art == "Eigene Quelle" and fundstelle.url.startswith(editor)
    assert fundstelle.oeffentlich == "" and fundstelle.titel == "Wahlprogramm 2025, S. 2"
    # Im Text als eigene Fundstelle erkennbar, im kopierten Verzeichnis ohne Link
    assert 'class="wf-beleg-eigen"' in str(antwort.absaetze[0].html)
    assert antwort.kopiertext().endswith("Quellen\n[1] Wahlprogramm 2025, S. 2 (eigene Quelle)")
    assert "/work/" not in antwort.editor_html()


def test_ohne_zulassung_oder_freigabe_kein_werkzeug(
    org: Any, stadt: Musterstadt, ablage: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = anbieter(monkeypatch, werkzeuge((wissensbasis.WERKZEUG, {"suchtext": "Radverkehr"})), "Nichts.")

    fragen.beantworten(org, ablage["autor"], FRAGE, stadt.body)

    assert wissensbasis.WERKZEUG not in {tool["function"]["name"] for tool in fake.aufrufe[0]["tools"]}
    assert "Unbekanntes Werkzeug" in json.dumps(fake.aufrufe[1]["messages"], ensure_ascii=False)
    assert "Geheimer" not in json.dumps(fake.aufrufe, ensure_ascii=False)


def test_ordner_freigeben_ueber_den_dialog(
    org: Any, ablage: dict[str, Any], zulassen: None, make_member: Any, client_for: Any
) -> None:
    autor = ablage["autor"]
    client = client_for(autor.user)
    liste = client.get(reverse("work:documents", kwargs={"org_slug": org.slug})).content.decode()
    assert 'data-testid="ordner-ki-quelle"' in liste
    adresse = reverse("work:document_folder_update", kwargs={"org_slug": org.slug, "folder_id": ablage["intern"].pk})

    client.post(adresse, {"name": "Intern", "color": "", "ki_quelle_angezeigt": "1", "ki_quelle": "on"})
    ablage["intern"].refresh_from_db()
    assert ablage["intern"].ki_quelle
    # Ohne den Schalter im Formular (etwa ohne Zulassung) bleibt die Freigabe, wie sie ist
    client.post(adresse, {"name": "Intern", "color": ""})
    ablage["intern"].refresh_from_db()
    assert ablage["intern"].ki_quelle
    client.post(adresse, {"name": "Intern", "color": "", "ki_quelle_angezeigt": "1"})
    ablage["intern"].refresh_from_db()
    assert not ablage["intern"].ki_quelle

    # Ein fremder Ordner nur mit „Organisation bearbeiten“; Nichtöffentliches nie
    andere = make_member(org, ["motions.create", "motions.view"], email="andere@example.org")
    fremd = client_for(andere.user).post(adresse, {"name": "Intern", "ki_quelle_angezeigt": "1", "ki_quelle": "on"})
    ablage["intern"].refresh_from_db()
    assert fremd.status_code == 403 and not ablage["intern"].ki_quelle


def test_verschieben_in_eine_quelle_braucht_das_freigaberecht(
    org: Any, ablage: dict[str, Any], make_member: Any, client_for: Any
) -> None:
    """Wer ein fremdes Dokument nur bearbeiten darf, schiebt es nicht in einen freigegebenen Ordner (an die KI)."""
    from apps.work.motions.models import KI_FOLDER_MOVE_DENIED

    mitarbeit = make_member(org, ["motions.view", "motions.edit"], email="mitarbeit@example.org")
    fremd = ablage["intern_dok"]
    fremd.contributors.add(mitarbeit)
    assert fremd.can_edit(mitarbeit) and not fremd.can_share(mitarbeit)
    assert fremd.ki_folder_move_denied(ablage["presse"], mitarbeit) == KI_FOLDER_MOVE_DENIED
    assert fremd.ki_folder_move_denied(ablage["intern"], mitarbeit) == ""
    # Wer das Dokument verwaltet und freigeben darf, verschiebt es
    teilen = make_member(
        org, ["motions.view", "motions.edit", "motions.edit_all", "motions.share"], email="teilen@example.org"
    )
    assert fremd.can_share(teilen) and fremd.ki_folder_move_denied(ablage["presse"], teilen) == ""


def test_befehl_lehnt_nichtoeffentliches_ab(org: Any, ablage: dict[str, Any], make_member: Any) -> None:
    """Auch eine vereidigte Verwaltung gibt nichts unter „Nichtöffentliche Vorgänge“ frei (422 mit ganzem Satz)."""
    from apps.work.befehle import antrag_freigaben

    verwaltung = make_member(
        org, ["organization.edit", "motions.view", "faction.view_non_public"], email="verwaltung@example.org"
    )
    verwaltung.is_sworn_in = True
    verwaltung.save(update_fields=["is_sworn_in"])
    ablage["unter_geheim"].ki_quelle = False
    ablage["unter_geheim"].save(update_fields=["ki_quelle"])
    client = Client()
    client.force_login(verwaltung.user)

    antwort = client.post(
        f"/api/mandari/v1/work/{org.slug}/befehle/{antrag_freigaben.ORDNER_KI_QUELLE}/v1",
        data=json.dumps({"folder": str(ablage["unter_geheim"].pk), "source": True}),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )

    assert antwort.status_code == 422, antwort.content
    assert antwort.json()["detail"] == antrag_freigaben.NICHTOEFFENTLICH_KEINE_QUELLE
    ablage["unter_geheim"].refresh_from_db()
    assert not ablage["unter_geheim"].ki_quelle
