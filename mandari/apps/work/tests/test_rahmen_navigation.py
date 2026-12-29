# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rahmen von Work, Teil 2 (Issue #852): Navigation nach der Entscheidung im Issue vom 06.10.2026.

Geprüft: Die Seitenleiste ist kompakt und hat „Fraktionssitzungen“ als eigenen Eintrag (Start, Sitzungen,
Fraktionssitzungen, Dokumente, Aufgaben, Team, Recherche); „Sitzungen“ hat die Reiter „Für mich“ und „Alle Gremien“;
die Recherche trägt die Seiten des Ratsinformationssystems als Unterpunkte (auf ihren Seiten offen, sonst
aufklappbar), die Sitzungen der Gremien aber nur an einer Stelle (Sitzungen › Alle Gremien, Issue #951). Am Handy:
Start, Sitzungen, Fraktion, Recherche und „Mehr“. ``aria-current`` unterscheidet die geöffnete Seite (``page``) vom
Bereich, in dem sie liegt (``true``). Brotkrumen nennen auf Detail- und Formularseiten den Seitentitel als letzte
Krume. Leiste, Kopfzeile, Reiter und Leiste unten fehlen im Druck. Jede Hauptseite ist
über den Rahmen erreichbar und antwortet.
"""

from __future__ import annotations

import re
from typing import Any, cast

import pytest
from django.template.loader import render_to_string
from django.urls import reverse

from apps.common.tests import factories
from apps.tenants.models import Organization
from apps.work import rahmen

#: Adressen, die der Rahmen (Leiste, Kopf, Reiter, Blatt „Mehr“) anbieten muss: alles, was die Navigation vor #852 hatte
HAUPTSEITEN = (
    "dashboard",
    "profile",
    "security",
    "notifications",
    "meetings",
    "documents",
    "faction",
    "tasks",
    "team",
    "website",
    "ris_search",
    "ris_meetings",
    "ris_papers",
    "ris_decisions",
    "ris_organizations",
    "ris_persons",
    "ris_files",
    "ris_map",
    "organization",
    "support",
    "neuigkeiten",
)
# Seit Issue #1548 mit dem Kalender als eigenem Bereich, seit #1961 mit der Website (Recht website.view, hier Administration)
BEREICHE = [
    "Start",
    "Kalender",
    "Sitzungen",
    "Interne Sitzungen",
    "Dokumente",
    "Aufgaben",
    "Team",
    "Recherche",
    "Website",
]
#: Reiter der Recherche (Issue #1823): die Suche als Startseite, dann die Listen; keine Unterpunkte in der Seitenleiste
RECHERCHE_REITER = {
    "ris_search": "Suche",
    "ris_papers": "Vorgänge",
    "ris_decisions": "Beschlüsse",
    "ris_organizations": "Gremien",
    "ris_persons": "Personen",
    "ris_files": "Dokumente",
    "ris_map": "Karte",
}


def _url(name: str, org: Organization) -> str:
    return reverse(f"work:{name}", kwargs={"org_slug": org.slug})


def _html(response: Any) -> str:
    assert response.status_code == 200, response.status_code
    return str(response.content.decode())


def _teil(html: str, anfang: str, ende: str) -> str:
    """Ausschnitt ab ``anfang`` bis zum nächsten ``ende``."""
    assert anfang in html, anfang
    return html.split(anfang, 1)[1].split(ende, 1)[0]


def _leiste(html: str) -> str:
    return _teil(html, 'id="work-navigation"', "</aside>")


def _oeffnendes_tag(html: str, merkmal: str) -> str:
    """Das öffnende Tag, das ``merkmal`` enthält (Attribute dürfen über mehrere Zeilen gehen)."""
    treffer = re.search(r"<[a-z]+\b[^>]*" + re.escape(merkmal) + r"[^>]*>", html)
    assert treffer, merkmal
    return treffer.group(0)


def _current(html: str, href: str) -> list[str]:
    """aria-current aller Links auf ``href`` im Ausschnitt (leer, wenn ein Link keinen Wert trägt)."""
    werte = []
    for tag in re.findall(r'<a href="' + re.escape(href) + r'"[^>]*>', html):
        treffer = re.search(r'aria-current="([^"]+)"', tag)
        werte.append(treffer.group(1) if treffer else "")
    return werte


@pytest.fixture
def admin(org: Organization, make_member: Any) -> Any:
    return make_member(org, [], email="vorsitz@example.org", is_admin=True)


# ---- „Neu“ und Zähler (Issue #1492) ------------------------------------------------------------------------------


@pytest.mark.django_db
def test_neu_zeigt_nur_was_die_person_anlegen_darf(org: Organization, make_member: Any, client_for: Any) -> None:
    nur_dokumente = make_member(org, ["dashboard.view", "motions.view", "motions.create"])
    leiste = _leiste(_html(client_for(nur_dokumente.user).get(_url("dashboard", org))))
    menue = _teil(leiste, 'id="neu-menue"', "</div>")
    assert f'href="{_url("document_create", org)}"' in menue and ">Dokument</a>" in menue
    assert _url("task_create", org) not in menue and _url("ris_anfrage", org) not in menue
    # Aufklappbereich mit gewöhnlichen Links, keine Menürollen (die verlangten Pfeiltasten)
    assert 'aria-controls="neu-menue"' in leiste and 'role="menu' not in _teil(leiste, "workNeu", "</nav>")

    alles = make_member(org, ["dashboard.view", "motions.create", "tasks.create", "ris.view"])
    menue = _teil(_leiste(_html(client_for(alles.user).get(_url("dashboard", org)))), 'id="neu-menue"', "</div>")
    assert re.findall(r"</i>([^<]+)</a>", menue) == ["Dokument", "Aufgabe", "Antwort auf eine Anfrage"]

    # Ohne ein solches Recht und für Gäste gibt es den Knopf nicht
    ohne = make_member(org, ["dashboard.view", "motions.view"])
    assert "neu-menue" not in _html(client_for(ohne.user).get(_url("dashboard", org)))
    gast = cast(Any, factories).MembershipFactory(organization=org, is_guest=True)
    assert "neu-menue" not in _html(client_for(gast.user).get(_url("guest_documents", org)))


@pytest.mark.django_db
def test_zaehler_kommen_mit_dem_abruf_der_glocke(org: Organization, make_member: Any, client_for: Any) -> None:
    from apps.work.dashboard import selectors
    from apps.work.motions.models import Motion, MotionApproval
    from apps.work.tasks.models import Task

    ich = make_member(org, ["dashboard.view", "motions.view", "tasks.view"])
    andere = make_member(org, ["motions.view"])
    for status, zugewiesen in (("todo", ich), ("in_progress", ich), ("done", ich), ("todo", andere)):
        Task.objects.create(organization=org, title="Aufgabe", status=status, assigned_to=zugewiesen, created_by=andere)
    # Weitere Zuständige sind gleichberechtigt: Die Aufgabe einer anderen Person zählt, wenn ich mit zuständig bin
    gemeinsam = Task.objects.create(organization=org, title="Gemeinsam", assigned_to=andere, created_by=andere)
    gemeinsam.weitere_zustaendige.add(ich)
    for status in ("internal_review", "archived"):
        dokument = Motion.objects.create(
            organization=org, author=andere, title="Dokument", status=status, visibility="organization"
        )
        MotionApproval.objects.create(motion=dokument, approver=ich, approval_type="chair")
        # Eine zweite Freigabe derselben Person am selben Dokument zählt nicht doppelt
        MotionApproval.objects.create(motion=dokument, approver=ich, approval_type="council")

    client = client_for(ich.user)
    antwort = client.get(_url("notification_count", org)).json()
    assert antwort["zaehler"] == {"aufgaben": 3, "dokumente": 1}
    # Dieselbe Auswahl wie „Für Sie“ auf der Startseite
    fuer_sie = selectors.fuer_sie(org, ich, limit=20)
    assert sum(e["art"].startswith("Aufgabe") for e in fuer_sie) == 3
    assert len({e["url"] for e in fuer_sie if "Wartet auf Ihre Freigabe" in e["zeile"]}) == 1
    # Die Marken stehen verborgen in der Leiste; die Zahl setzt das Skript der Glocke, die Seite fragt nicht selbst
    leiste = _leiste(_html(client.get(_url("dashboard", org))))
    assert leiste.count('data-zaehler="aufgaben" hidden') == 1 and leiste.count('data-zaehler="dokumente" hidden') == 1
    assert leiste.count("data-zaehler=") == 2

    gast = cast(Any, factories).MembershipFactory(organization=org, is_guest=True)
    assert "zaehler" not in client_for(gast.user).get(_url("notification_count", org)).json()


@pytest.mark.django_db
def test_uebersicht_der_tastaturkuerzel_passt_zum_rahmen(org: Organization, make_member: Any, client_for: Any) -> None:
    alles = make_member(org, ["dashboard.view", "motions.create", "ris.view"])
    html = _html(client_for(alles.user).get(_url("dashboard", org)))
    liste = _teil(html, 'data-testid="kuerzel-liste"', "</dl>")
    assert re.findall(r"<dt[^>]*>([^<]+)</dt>", liste) == [
        "Diese Übersicht",
        "Suche öffnen",
        "Neu anlegen",
        "Bereich der Seitenleiste öffnen",
    ]
    # Ziffern bis zur Zahl der Bereiche, die die Person öffnen darf (Bereiche ohne Recht fehlen, Issue #951)
    assert re.findall(r"<kbd[^>]*>([^<]+)</kbd>", liste) == ["?", "/", "Strg K", "N", "1", "3"]
    # Erreichbar auch ohne die Taste: Eintrag im Personenmenü; abschaltbar in der Übersicht (WCAG 2.1.4)
    assert 'aria-controls="kuerzel-dialog"' in _leiste(html) and 'x-model="kuerzelAn"' in html

    # Ohne Recht zum Anlegen fehlt die Zeile „Neu anlegen“
    ohne = make_member(org, ["dashboard.view"])
    liste = _teil(_html(client_for(ohne.user).get(_url("dashboard", org))), 'data-testid="kuerzel-liste"', "</dl>")
    assert "Neu anlegen" not in liste and "Suche öffnen" in liste
    assert rahmen.kuerzel(1, neu=False, suche=False) == [{"text": "Diese Übersicht", "tasten": ["?"], "zwischen": ""}]


# ---- Seitenleiste ------------------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_seitenleiste_kompakt_mit_fraktionssitzungen(org: Organization, admin: Any, client_for: Any) -> None:
    leiste = _leiste(_html(client_for(admin.user).get(_url("dashboard", org))))
    bereiche = _teil(leiste, 'aria-label="Bereiche"', "</nav>")
    assert re.findall(r'<span class="flex-1 min-w-0 truncate rahmen-label">([^<]+)</span>', bereiche) == BEREICHE
    assert f'href="{_url("faction", org)}"' in bereiche
    unten = leiste.split("</nav>", 1)[1]
    assert ">Einstellungen</span>" in unten and ">Hilfe und Support</span>" in unten


@pytest.mark.django_db
def test_wortmarke_nennt_sich_selbst_auch_in_der_schmalen_leiste(
    org: Organization, admin: Any, client_for: Any
) -> None:
    """
    In der schmalen Leiste bleibt von der Wortmarke sichtbar nur „m.“; ein aria-label passt dazu nie (WCAG 2.5.3,
    axe label-content-name-mismatch). Der Name steht deshalb als Text im Link, die sichtbaren Teile sind verborgen.
    """
    leiste = _leiste(_html(client_for(admin.user).get(_url("dashboard", org))))
    marke = _teil(leiste, f'<a href="{_url("dashboard", org)}" class="inline-flex items-baseline', "</a>")
    assert "aria-label" not in marke.split(">", 1)[0]
    assert '<span class="sr-only">mandari Work, Start</span>' in marke
    assert re.search(r'<span class="[^"]*" aria-hidden="true">m<span class="rahmen-label">andari</span>', marke)
    assert re.search(r'<span class="rahmen-label[^"]*" aria-hidden="true">Work</span>', marke)


@pytest.mark.django_db
def test_fraktionssitzungen_sind_eigener_bereich(org: Organization, admin: Any, client_for: Any) -> None:
    html = _html(client_for(admin.user).get(_url("faction", org)))
    leiste = _leiste(html)
    assert _current(leiste, _url("faction", org)) == ["page"]
    assert _current(leiste, _url("meetings", org)) == [""]
    # Kein Reiter „Fraktion“ mehr unter Sitzungen, die Liste steht für sich
    assert '<nav aria-label="Sitzungen"' not in html and ">Für mich</a>" not in html
    krumen = _teil(html, 'aria-label="Brotkrumen"', "</nav>")
    assert re.search(r'aria-current="page"[^>]*>Interne Sitzungen<', krumen)
    assert f'href="{_url("meetings", org)}"' not in krumen


@pytest.mark.django_db
@pytest.mark.parametrize("name", ["meetings", "ris_meetings"])
def test_sitzungen_haben_die_reiter_fuer_mich_und_alle_gremien(
    org: Organization, admin: Any, client_for: Any, name: str
) -> None:
    html = _html(client_for(admin.user).get(_url(name, org)))
    reiter = _teil(html, '<nav aria-label="Sitzungen"', "</nav>")
    assert re.findall(r'whitespace-nowrap[^"]*">([^<]+)</a>', reiter) == ["Für mich", "Alle Gremien"]
    assert _current(reiter, _url(name, org)) == ["page"]


@pytest.mark.django_db
def test_recherche_ohne_unterpunkte_in_der_seitenleiste(org: Organization, admin: Any, client_for: Any) -> None:
    """Wie „Sitzungen“: ein Eintrag in der Seitenleiste, die Seiten als Reiter (Issue #1823, KERN: eine Navigation
    je Ebene, am Handy gibt es ohnehin nur die Reiter)."""
    leiste = _leiste(_html(client_for(admin.user).get(_url("dashboard", org))))
    assert 'id="leiste-recherche"' not in leiste and 'aria-controls="leiste-recherche"' not in leiste
    assert _current(leiste, _url("ris_search", org)) == [""]
    for name in RECHERCHE_REITER:
        if name != "ris_search":
            assert f'href="{_url(name, org)}"' not in leiste, name


@pytest.mark.django_db
def test_recherche_reiter_auf_ihren_seiten(org: Organization, admin: Any, client_for: Any) -> None:
    html = _html(client_for(admin.user).get(_url("ris_search", org)))
    assert _current(_leiste(html), _url("ris_search", org)) == ["page"]
    reiter = _teil(html, '<nav aria-label="Recherche"', "</nav>")
    assert re.findall(r'whitespace-nowrap[^"]*">([^<]+)</a>', reiter) == list(RECHERCHE_REITER.values())
    assert _current(reiter, _url("ris_search", org)) == ["page"]
    # „Anfrage beantworten“ ist eine Aktion (Menü „Neu“), kein Reiter
    assert f'href="{_url("ris_anfrage", org)}"' not in reiter


# ---- aria-current: Bereich (true) und Seite (page) -------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("url_name", "bereich", "wert", "unterpunkt", "wert_unterpunkt"),
    [
        ("dashboard", "start", "page", None, None),
        ("dashboard_explicit", "start", "page", None, None),
        ("meetings", "sitzungen", "page", None, None),
        ("meeting_prepare", "sitzungen", "true", None, None),
        ("faction", "fraktionssitzungen", "page", None, None),
        ("faction_detail", "fraktionssitzungen", "true", None, None),
        ("ris_search", "recherche", "page", None, None),
        ("ris_overview", "recherche", "true", None, None),
        ("ris_papers", "recherche", "true", None, None),
        ("ris_paper_detail", "recherche", "true", None, None),
        ("ris_meetings", "sitzungen", "true", None, None),
        ("ris_meeting_detail", "sitzungen", "true", None, None),
    ],
)
def test_aria_current_unterscheidet_bereich_und_seite(
    org: Organization,
    admin: Any,
    url_name: str,
    bereich: str,
    wert: str,
    unterpunkt: str | None,
    wert_unterpunkt: str | None,
) -> None:
    nav = rahmen.navigation(org, admin, url_name)
    aktuell = {b["key"]: b["current"] for b in nav["bereiche"] if b["current"]}
    assert aktuell == {bereich: wert}
    recherche = next(b for b in nav["bereiche"] if b["key"] == "recherche")
    unter = {u["label"]: u["current"] for u in recherche["unterpunkte"] if u["current"]}
    assert unter == ({unterpunkt: wert_unterpunkt} if unterpunkt else {})
    # Die Recherche hat keine Unterpunkte mehr (Issue #1823): nichts aufzuklappen
    assert recherche["unterpunkte"] == [] and recherche["offen"] is False


def test_brotkrume_ohne_adresse_ist_nicht_die_aktuelle_seite() -> None:
    """Nur die Krume, die die Seite selbst ist, trägt aria-current (vorher jede Krume ohne Adresse)."""
    krumen = [
        {"label": "Raum", "url": "", "aktuell": False},
        {"label": "Recherche", "url": "/r/", "aktuell": False},
        {"label": "Kalender", "url": "", "aktuell": True},
    ]
    html = render_to_string("work/rahmen/_brotkrumen.html", {"work_rahmen": {"brotkrumen": krumen}})
    assert re.findall(r'aria-current="page"[^>]*>([^<]+)<', html) == ["Kalender"]
    assert '<span class="truncate">Raum</span>' in html and '<a href="/r/"' in html


# ---- Handy ---------------------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_leiste_unten_start_sitzungen_fraktion_recherche_mehr(org: Organization, admin: Any, client_for: Any) -> None:
    html = _html(client_for(admin.user).get(_url("faction", org)))
    leiste_unten = _teil(html, 'aria-label="Hauptbereiche"', "</nav>")
    assert re.findall(r'<span class="max-w-full truncate">([^<]+)</span>', leiste_unten) == [
        "Start",
        "Sitzungen",
        "Intern",
        "Recherche",
    ]
    assert "<span>Mehr</span>" in leiste_unten
    assert _current(leiste_unten, _url("faction", org)) == ["page"]
    mehr = _teil(html, 'aria-label="Weitere Bereiche"', "</nav>")
    beschriftungen = re.findall(r'<span class="flex-1 min-w-0 truncate">([^<]+)</span>', mehr)
    assert beschriftungen == [
        "Kalender",
        "Dokumente",
        "Aufgaben",
        "Team",
        "Website",
        "Benachrichtigungen",
        "Einstellungen",
        "Hilfe und Support",
    ]


# ---- Druck ---------------------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_druck_zeigt_nur_den_inhalt(org: Organization, admin: Any, client_for: Any) -> None:
    html = _html(client_for(admin.user).get(_url("meetings", org)))
    assert "print:hidden!" in _oeffnendes_tag(html, 'id="work-navigation"')
    assert "print:hidden" in _oeffnendes_tag(html, 'class="sticky top-0')
    assert "print:hidden" in _oeffnendes_tag(html, 'aria-label="Sitzungen"')
    assert "print:hidden!" in _oeffnendes_tag(html, 'aria-label="Hauptbereiche"')
    assert "print:p-0!" in _oeffnendes_tag(html, 'class="work-main')
    # Der Seitentitel bleibt (im Kopfband c-rahmen.kopfband, seit Issue #951 auch auf „Meine Sitzungen“)
    assert re.search(r"<h1[^>]*>\s*Meine Sitzungen\s*</h1>", html)


# ---- Jede Hauptseite ist über den Rahmen erreichbar ----------------------------------------------------------


@pytest.mark.django_db
def test_jede_hauptseite_steht_im_rahmen(org: Organization, admin: Any, client_for: Any) -> None:
    client = client_for(admin.user)
    html = _html(client.get(_url("dashboard", org)))
    # guest_documents nur für Gäste (Test unten); suche nur mit WORK_SUCHE=aktiv, dann über das Suchfeld und Strg K
    # (test_suche_eigene_inhalte.py); die Übersicht der Recherche leitet zu ihrer Suche (Issue #1823)
    # „Ratsinformation › Sitzungen“ steht nur an einer Stelle: Reiter „Alle Gremien“ auf „Sitzungen“ (Issue #951);
    # die Seiten der Recherche sind Reiter auf ihrer Suche (Issue #1823)
    reiter_sitzungen = _teil(_html(client.get(_url("meetings", org))), '<nav aria-label="Sitzungen"', "</nav>")
    reiter_recherche = _teil(_html(client.get(_url("ris_search", org))), '<nav aria-label="Recherche"', "</nav>")
    reiter = reiter_sitzungen + reiter_recherche
    fehlend = [name for name in HAUPTSEITEN if f'"{_url(name, org)}"' not in html + reiter]
    assert fehlend == [], fehlend
    raum_dialog = html.split('id="raum-dialog"', 1)[1]
    assert re.search(r'<a href="/"[^>]*>Zur Startseite von mandari</a>', raum_dialog)
    for name in HAUPTSEITEN:
        antwort = client.get(_url(name, org))
        assert antwort.status_code == 200, (name, antwort.status_code)


@pytest.mark.django_db
def test_gast_behaelt_freigaben_und_profil(org: Organization, client_for: Any) -> None:
    gast = cast(Any, factories.MembershipFactory)(organization=org, is_guest=True, roles=[])
    html = _html(client_for(gast.user).get(_url("guest_documents", org)))
    assert f'href="{_url("guest_documents", org)}"' in _leiste(html)
    assert f'href="{_url("profile", org)}"' in html
    assert 'id="leiste-recherche"' not in html


# ---- Sitzungen der Gremien nur an einer Stelle (Issue #951) --------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("name", ["dashboard", "ris_search", "ris_papers", "ris_meetings"])
def test_sitzungen_der_gremien_nur_unter_sitzungen(org: Organization, admin: Any, client_for: Any, name: str) -> None:
    """Die Recherche verweist nicht ein zweites Mal auf die Sitzungen der Gremien; der Weg ist „Sitzungen › Alle
    Gremien“."""
    html = _html(client_for(admin.user).get(_url(name, org)))
    leiste = _leiste(html)
    assert f'href="{_url("ris_meetings", org)}"' not in leiste
    assert "Sitzungen der Gremien" not in leiste
    if '<nav aria-label="Recherche"' in html:
        assert f'href="{_url("ris_meetings", org)}"' not in _teil(html, '<nav aria-label="Recherche"', "</nav>")


# ---- Brotkrumen ----------------------------------------------------------------------------------------------


def _krumen(html: str) -> list[tuple[str, str]]:
    """(Beschriftung, Art) je Brotkrume: ``link``, ``aktuell`` (aria-current) oder ``text``."""
    teil = _teil(html, 'aria-label="Brotkrumen"', "</nav>")
    ergebnis = []
    for li in re.findall(r"<li\b.*?</li>", teil, re.S):
        treffer = re.search(r"<(a|span)\b([^>]*)>\s*([^<]+?)\s*</(?:a|span)>", li)
        assert treffer, li
        art = "link" if treffer.group(1) == "a" else "aktuell" if "aria-current" in treffer.group(2) else "text"
        ergebnis.append((treffer.group(3), art))
    return ergebnis


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("name", "erwartet"),
    [
        # Formularseiten der Einstellungen: Bereich als Weg zurück, der Seitentitel als aktuelle Seite
        ("members", [("Einstellungen", "link"), ("Mitglieder", "aktuell")]),
        # Seit Issue #1230 „Sitzungen › Veröffentlichung“ (bisher „API“)
        ("organization_api_settings", [("Einstellungen", "link"), ("Veröffentlichung", "aktuell")]),
        ("organization_documents", [("Einstellungen", "link"), ("Dokumente", "aktuell")]),
        # Dokument-Einstellungen gehören zu den Einstellungen, nicht zu den Dokumenten (Issue #951)
        ("document_type_list", [("Einstellungen", "link"), ("Dokumenttypen", "aktuell")]),
        ("security", [("Profil", "link"), ("Sicherheit", "aktuell")]),
        ("document_create", [("Dokumente", "link"), ("Neues Dokument", "aktuell")]),
        # Seiten, die der Rahmen selbst kennt: keine zweite Krume
        ("dashboard", [("Start", "aktuell")]),
        ("dashboard_explicit", [("Start", "aktuell")]),
        ("meetings", [("Sitzungen", "aktuell")]),
        ("ris_meetings", [("Sitzungen", "link"), ("Alle Gremien", "aktuell")]),
        # Der Kalender ist ein eigener Bereich (Issue #1548), seine Termine liegen darunter
        ("meetings_calendar", [("Kalender", "aktuell")]),
        ("ris_papers", [("Recherche", "link"), ("Vorgänge", "aktuell")]),
    ],
)
def test_brotkrumen_nennen_die_geoeffnete_seite(
    org: Organization, admin: Any, client_for: Any, name: str, erwartet: list[tuple[str, str]]
) -> None:
    krumen = _krumen(_html(client_for(admin.user).get(_url(name, org))))
    assert krumen[0] == ("Fraktion Test", "link")
    assert krumen[1:] == erwartet
    # Genau eine Krume ist die geöffnete Seite
    assert [k for k in krumen if k[1] == "aktuell"] == [erwartet[-1]]


def test_merken_gibt_aus_und_legt_ab() -> None:
    from django.template import Context, Template

    vorlage = Template(
        '{% load work_rahmen %}<t>{% merken "titel" %}\n  Vorbereitung:\n  A &amp; B {% endmerken %}</t>{{ titel }}'
    )
    assert vorlage.render(Context()) == "<t>\n  Vorbereitung:\n  A &amp; B </t>Vorbereitung: A &amp; B"


# ---- Gemeinsame Bausteine ------------------------------------------------------------------------------------


def _baustein(source: str, **context: object) -> str:
    from django.template import engines
    from django_cotton.compiler_regex import CottonCompiler

    return str(engines["django"].from_string(CottonCompiler().process(source)).render(context))


def _flach(html: str) -> str:
    return re.sub(r">\s+<", "><", " ".join(html.split())).strip()


def test_brotkrume_von_insight_bleibt_gleich() -> None:
    """Insight nutzt den gemeinsamen Baustein (Issue #783); die aktuelle Seite wird zuerst gekürzt (Issue #1967)."""
    html = _baustein("<c-insight.brotkrume>Sitzung</c-insight.brotkrume>")
    assert _flach(html) == (
        '<li class="flex items-center gap-1.5 min-w-24 shrink-[9999]">'
        '<i data-lucide="chevron-right" class="w-3.5 h-3.5 shrink-0 text-muted-foreground" aria-hidden="true"></i>'
        '<span aria-current="page" class="font-medium text-foreground truncate">Sitzung</span></li>'
    )


def test_brotkrume_mit_adresse_und_als_text() -> None:
    link = _flach(_baustein('<c-rahmen.brotkrume href="/r/">Recherche</c-rahmen.brotkrume>'))
    assert '<a href="/r/"' in link and "aria-current" not in link and "chevron-right" in link
    text = _flach(_baustein('<c-rahmen.brotkrume nur_text="1" erste="1">Raum</c-rahmen.brotkrume>'))
    assert '<span class="truncate">Raum</span>' in text
    assert "aria-current" not in text and "chevron-right" not in text


def test_link_reiter() -> None:
    """Allgemeiner Link-Reiter (für Rahmen, Einstellungen, Profil): Links mit aria-current, weitere Attribute am Link."""
    html = _baustein(
        '<c-rahmen.reiter label="Einstellungen" class="mb-6">'
        '<c-rahmen.reiter-link href="/a/" aktiv>Allgemein</c-rahmen.reiter-link>'
        '<c-rahmen.reiter-link href="/b/" hx-boost="true">Mitglieder</c-rahmen.reiter-link>'
        '<c-rahmen.reiter-link href="/c/" :aktiv="True" current="true">Rollen</c-rahmen.reiter-link>'
        "</c-rahmen.reiter>"
    )
    nav = _oeffnendes_tag(html, 'aria-label="Einstellungen"')
    assert nav.startswith("<nav ") and "print:hidden" in nav and "mb-6" in nav
    assert _current(html, "/a/") == ["page"]
    assert _current(html, "/b/") == [""]
    assert _current(html, "/c/") == ["true"]
    assert 'hx-boost="true"' in _oeffnendes_tag(html, 'href="/b/"')
    assert re.findall(r'whitespace-nowrap[^"]*">([^<]+)</a>', html) == ["Allgemein", "Mitglieder", "Rollen"]
