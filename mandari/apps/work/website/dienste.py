# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Verbindung zur Website anlegen, Schlüssel ersetzen, prüfen und trennen (Issue #1961).

Aufgerufen von den Befehlen ``work.website.connect`` und ``work.website.disconnect`` (``apps.work.befehle.website``);
die Prüfung der Verbindung (``pruefen``) auch von der Seite der Website.

``protokollieren`` schreibt Vorgänge auf der Website (anlegen, ändern, veröffentlichen …) ins Änderungsprotokoll der
Organisation: Bereich, Vorgang und Kennung des Eintrags, nie Inhalte.

Verbinden heißt: Domain prüfen (https, kein internes Netz), Schlüssel prüfen, ``GET /me`` bei der Website. Gespeichert
wird nur, was die Website dabei bestätigt: Die Domain der Website (``site.domain``) muss zur angegebenen passen (mit oder
ohne ``www.``), sonst gehört der Schlüssel zu einer anderen Website. Die Adresse des MCP-Servers kommt aus ``GET /me``,
wenn sie dieselbe Herkunft hat (``verbindung.mcp_adresse``).
"""

from __future__ import annotations

from typing import Any

from django.utils import timezone

from . import beschreibung
from .models import Website, als_dict
from .verbindung import WebsiteClient, WebsiteError, abgeschaltet, adresse_pruefen, mcp_adresse, schluessel_pruefen


def _ohne_www(host: str) -> str:
    host = host.split(":", 1)[0].lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def _angaben(me: dict[str, Any]) -> dict[str, Any]:
    """Was von ``GET /me`` gespeichert wird (ohne Unbekanntes, Texte gekürzt)."""
    schluessel = als_dict(me.get("key"))
    stufen = []
    umfang = me.get("scopes")
    for eintrag in umfang if isinstance(umfang, list) else []:
        if isinstance(eintrag, dict) and isinstance(eintrag.get("area"), str):
            stufen.append(
                {
                    "area": eintrag["area"][:60],
                    "label": str(eintrag.get("label") or eintrag["area"])[:100],
                    "level": str(eintrag.get("level") or "")[:20],
                }
            )
    liste = me.get("languages")
    sprachen = [str(s)[:10] for s in (liste if isinstance(liste, list) else []) if isinstance(s, str)][:20]
    return {
        "key": {
            "name": str(schluessel.get("name") or "")[:100],
            "prefix": str(schluessel.get("prefix") or "")[:40],
            "expires_at": str(schluessel.get("expires_at") or "")[:40],
            "rate_limit_per_minute": schluessel.get("rate_limit_per_minute")
            if isinstance(schluessel.get("rate_limit_per_minute"), int)
            else None,
        },
        "author": str(me.get("author") or "")[:150],
        "languages": sprachen,
        "default_language": str(me.get("default_language") or (sprachen[0] if sprachen else ""))[:10],
        "scopes": stufen,
    }


def _pruefen_bei_website(api_url: str, domain: str, schluessel: str) -> tuple[dict[str, Any], str]:
    """``GET /me`` mit dem Schlüssel: (Angaben, Adresse des MCP-Servers); ``WebsiteError`` bei fremder Website."""
    me = WebsiteClient(api_url, schluessel).me()
    site = als_dict(me.get("site"))
    gemeldet = str(site.get("domain") or "")
    if not gemeldet or _ohne_www(gemeldet) != _ohne_www(domain):
        raise WebsiteError("fremde_website")
    links = als_dict(me.get("links"))
    angaben = _angaben(me)
    angaben["site_name"] = str(site.get("name") or "")[:200]
    return angaben, mcp_adresse(api_url, links.get("mcp"))


def verbinden(
    organization: Any, membership: Any, adresse: str, schluessel: str, *, website: Website | None = None
) -> Website:
    """
    Website verbinden oder den Schlüssel einer verbundenen ersetzen (``website``; dann muss die Domain dieselbe
    bleiben). Ist die Domain schon verbunden, wird deren Schlüssel ersetzt. ``WebsiteError`` bei jedem Hindernis.
    """
    if abgeschaltet():
        raise WebsiteError("demo")
    domain, api_url = adresse_pruefen(adresse)
    schluessel = schluessel_pruefen(schluessel)
    if website is not None and _ohne_www(website.domain) != _ohne_www(domain):
        raise WebsiteError("fremde_website")
    angaben, mcp_url = _pruefen_bei_website(api_url, domain, schluessel)
    if website is None:
        website = next((w for w in Website.objects.filter(organization=organization) if w.domain == domain), None)
    if website is None:
        website = Website(organization=organization)
    website.domain = domain
    website.api_url = api_url
    website.mcp_url = mcp_url
    website.name = angaben.pop("site_name", "") or domain
    website.angaben = angaben
    website.set_key(schluessel)
    website.connected_by = membership
    website.connected_at = timezone.now()
    website.checked_at = timezone.now()
    website.save()
    beschreibung.vergessen(website)
    return website


def pruefen(website: Website) -> Website:
    """Verbindung mit dem gespeicherten Schlüssel neu prüfen und die Angaben (Stufen, Sprachen) erneuern."""
    angaben, mcp_url = _pruefen_bei_website(website.api_url, website.domain, website.get_key())
    website.name = angaben.pop("site_name", "") or website.name
    website.angaben = angaben
    website.mcp_url = mcp_url
    website.checked_at = timezone.now()
    website.save(update_fields=["name", "angaben", "mcp_url", "checked_at", "updated_at"])
    beschreibung.vergessen(website)
    return website


def trennen(website: Website) -> None:
    """Verbindung löschen (mit ihr der Schlüssel); auf der Website bleibt alles, wie es ist."""
    beschreibung.vergessen(website)
    website.delete()


def protokollieren(
    website: Website, membership: Any, vorgang: str, bereich: str, eintrag: object, *, ki: bool = False, **angaben: Any
) -> None:
    """Vorgang auf der Website im Änderungsprotokoll der Organisation (ohne Inhalte; ``ki`` für den Assistenten)."""
    from apps.work.faction import audit

    audit.log_event(
        "update",
        website,
        organization=website.organization,
        membership=membership,
        changes={
            "website": {"vorgang": vorgang, "bereich": bereich, "eintrag": str(eintrag or ""), "ki": ki, **angaben}
        },
    )
