# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einstellungen, Teil 3a (Issue #951, Teilpaket 3): Organisation, E-Mail-Versand, Registrierung, API und
Anmeldesicherheit. Geprüft wird:

- Rechte: Antwortcode je Rolle; Reiter nur, wo die Person die Seite öffnen darf (Issue #1230,
  test_einstellungen_1230.py).
- Bausteine statt Hand-Markup: keine Kästen, kein Inline-Stil, keine Inline-Handler.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings

from apps.work.faction.models import FactionPublicApiAccess
from apps.work.organization import einstellungen

from .einstellungen_hilfen import codes_je_rolle, fixtures_uebernehmen
from .einstellungen_hilfen import html as _html
from .einstellungen_hilfen import url as _url
from .einstellungen_hilfen import vorlagen as _vorlagen

pytestmark = pytest.mark.django_db
fixtures_uebernehmen(globals())

NEU = Path(settings.BASE_DIR) / "templates" / "work" / "organization" / "neu"


# ---------------------------------------------------------------------------
# Teil 3a: Allgemein (Organisation, E-Mail-Versand, Registrierung, API) und Sicherheit
# ---------------------------------------------------------------------------

SEITEN_3A = {
    "organization": "work/organization/neu/allgemein.html",
    "organization_email_settings": "work/organization/neu/email.html",
    "organization_registration": "work/organization/neu/registrierung.html",
    "organization_api_settings": "work/organization/neu/api.html",
}


@pytest.mark.parametrize(("name", "vorlage"), SEITEN_3A.items())
def test_seite_mit_ihrer_vorlage(org: Any, admin: Any, client_for: Any, name: str, vorlage: str) -> None:
    client = client_for(admin.user)
    assert vorlage in _vorlagen(client.get(_url(name, org)))


def test_allgemein_nur_lesend(org: Any, leser: Any, client_for: Any) -> None:
    html = _html(client_for(leser.user).get(_url("organization", org)))
    assert 'name="action"' not in html
    assert "Nur zum Lesen." in html


#: Antwortcodes je Rolle (einstellungen_hilfen.ROLLEN)
CODES_3A = {
    "organization": {"admin": 200, "leser": 200, "bearbeitung": 200, "fraktionsleitung": 200, "mitglied": 403},
    "organization_email_settings": {"admin": 200, "leser": 403, "bearbeitung": 200, "fraktionsleitung": 403},
    "organization_registration": {"admin": 200, "leser": 403, "bearbeitung": 200, "mitgliederverwaltung": 403},
    "organization_api_settings": {"admin": 200, "leser": 403, "bearbeitung": 403, "fraktionsleitung": 200},
}


@pytest.mark.parametrize("name", SEITEN_3A)
def test_rechte_je_rolle_3a(org: Any, rollen: dict[str, Any], client_for: Any, name: str) -> None:
    FactionPublicApiAccess.for_organization(org)
    codes = codes_je_rolle(client_for, rollen, _url(name, org))
    assert {rolle: codes[rolle] for rolle in CODES_3A[name]} == CODES_3A[name]
    if name == "organization":
        assert codes_je_rolle(client_for, rollen, f"{_url(name, org)}?bereich=sicherheit") == codes


def test_anmeldesicherheit_ist_eigene_seite_und_bleibt_nach_dem_speichern(
    org: Any, admin: Any, client_for: Any
) -> None:
    client = client_for(admin.user)
    pfad = _url("organization", org)
    html = _html(client.get(f"{pfad}?bereich=sicherheit"))
    assert 'name="require_2fa"' in html
    assert f'href="{pfad}?bereich=sicherheit" aria-current="page"' in html
    assert 'name="require_2fa"' not in _html(client.get(pfad))
    antwort = client.post(f"{pfad}?bereich=sicherheit", {"action": "update_security", "require_2fa": "on"})
    assert antwort.status_code == 302
    assert antwort["Location"] == f"{pfad}?bereich=sicherheit"
    org.refresh_from_db()
    assert org.require_2fa
    # Ohne Bereich zurück auf die Seite selbst
    antwort = client.post(pfad, {"action": "update_security"})
    assert antwort["Location"] == pfad
    org.refresh_from_db()
    assert not org.require_2fa


def test_parteien_nur_lesend(org: Any, admin: Any, client_for: Any) -> None:
    """Parteien legt die Plattform fest (Issue #1685): kein Formular, nur die eigene Partei, kein Inline-onclick."""
    html = _html(client_for(admin.user).get(_url("organization", org)))
    assert 'name="parties"' not in html and 'value="update_parties"' not in html
    assert org.party_group.name in html
    assert "onclick" not in html


# ---------------------------------------------------------------------------
# Reiter und Unterpunkte
# ---------------------------------------------------------------------------


def _reiter(html: str) -> list[str]:
    teil = html.split('<nav aria-label="Einstellungen"', 1)[1].split("</nav>", 1)[0]
    return re.findall(r"<a [^>]*>\s*([^<]+?)\s*</a>", teil)


def test_reiter_fuer_die_administration(org: Any, admin: Any, client_for: Any) -> None:
    """Fünf Bereiche (Issue #1230); E-Mail-Versand ist Unterpunkt von „Organisation“."""
    html = _html(client_for(admin.user).get(_url("organization_email_settings", org)))
    assert _reiter(html) == ["Organisation", "Mitglieder und Rechte", "Sitzungen", "Dokumente", "Rat und Verwaltung"]
    unterpunkte = html.split('data-testid="einstellungen-unterpunkte"', 1)[1].split("</nav>", 1)[0]
    gefunden = re.findall(r'<a href="([^"]+)"', unterpunkte)
    assert gefunden == [
        _url(n, org)
        for n in (
            "organization",
            "organization_email_settings",
            "document_topic_list",
            "organization_ki_credits",
            "organization_full_export",
        )
    ]
    aktuell = re.findall(r'<a href="([^"]+)" aria-current="page"', unterpunkte)
    assert aktuell == [_url("organization_email_settings", org)]


def test_jede_bisherige_reiterseite_bleibt_erreichbar(org: Any, admin: Any, client_for: Any) -> None:
    """Jedes Ziel der früheren Leiste und jede Unterseite steht als Reiter oder als Unterpunkt auf der Seite
    seines Reiters."""
    client = client_for(admin.user)
    bisher = [
        "organization",
        "organization_faction_settings",
        "organization_documents",
        "organization_api_settings",
        "organization_ris_settings",
        "organization_email_settings",
        "council_parties",
        "members",
        "roles",
        "organization_registration",
        "document_topic_list",
        "organization_admin_contacts",
    ]
    reiterseiten = {r["url"] for r in einstellungen.navigation(org, admin, "organisation")["reiter"]}
    erreichbar: set[str] = set()
    for url in reiterseiten:
        html = client.get(url).content.decode()
        erreichbar |= set(re.findall(r'href="([^"]+)"', html))
    assert [name for name in bisher if _url(name, org) not in erreichbar] == []


def test_reiter_fuer_leserinnen(org: Any, leser: Any, client_for: Any) -> None:
    """Ohne organization.edit, faction.* und organization.manage_roles: keine Reiter, die auf 403 führen."""
    html = _html(client_for(leser.user).get(_url("organization", org)))
    assert _reiter(html) == ["Organisation", "Mitglieder und Rechte", "Dokumente"]
    for name in (
        "organization_faction_settings",
        "organization_api_settings",
        "organization_ris_settings",
        "roles",
        "organization_email_settings",
        "organization_registration",
        "council_parties",
        "organization_admin_contacts",
        "document_topic_list",
    ):
        assert f'href="{_url(name, org)}"' not in html, name


# ---------------------------------------------------------------------------
# Bausteine statt Hand-Markup
# ---------------------------------------------------------------------------


def test_vorlagen_ohne_kaesten_inline_stil_und_handler() -> None:
    for datei in sorted(NEU.glob("*.html")):
        text = datei.read_text(encoding="utf-8")
        assert ' style="' not in text, datei.name
        assert " onclick=" not in text and " onsubmit=" not in text, datei.name
        assert "rounded-xl border" not in text, datei.name
        assert "shadow-xs" not in text, datei.name
        assert text.count("\n") < 300, datei.name
