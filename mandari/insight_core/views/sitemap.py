# SPDX-License-Identifier: AGPL-3.0-or-later
"""
robots.txt und Sitemaps des Bürgerportals (mandari Insight).

Aufteilung und Abfragen der Sitemaps: ``insight_core/services/sitemaps.py`` (Issue #914).
"""

import uuid
from datetime import UTC

from django.http import Http404, HttpResponse, HttpResponsePermanentRedirect
from django.urls import reverse
from django.utils import timezone

# GET und HEAD: Suchmaschinen und Prüfwerkzeuge fragen robots.txt und Sitemaps auch per HEAD an (Issue #914)
from django.views.decorators.http import require_safe

from apps.common import module
from hub.ris import selectors as ris_selectors

from .. import portaldomains, publication
from ..navigation import KOMMUNEN_LISTEN
from ..services import anfragenzahlen, mitreden, sitemaps, stadtteilseiten, themenseiten

# =============================================================================
# SEO: robots.txt und Sitemaps
# =============================================================================


def _site_url():
    """Adresse der Installation oder, in Anfragen an die Domain einer Kommune, diese (Epic #2040)."""
    return portaldomains.basis()


def _gelistet_unter_dieser_adresse():
    """
    Kommunen des Sitemap-Index: auf der Domain einer Kommune nur sie, im gemeinsamen Bürgerportal alle ohne eigene
    Domain. Jede Seite steht so in genau einem Index, unter ihrer kanonischen Adresse.
    """
    bodies = ris_selectors.listed_bodies().only("id", "slug")
    if portaldomains.auf_einer_domain():
        return [body for body in bodies if portaldomains.gehoert_dazu(body.pk)]
    return [body for body in bodies if portaldomains.domain_der_kommune(body.pk) is None]


@require_safe
def robots_txt(request):
    """robots.txt mit Verweis auf den Insight-Sitemap-Index.

    In der Produktions-Topologie beantwortet die Marketing-Site /robots.txt;
    dieser Endpunkt greift im Self-Hosting-Betrieb (Django ist einzige Site).
    """
    lines = [
        "User-agent: *",
        "Allow: /",
        "Disallow: /admin/",
        "Disallow: /accounts/",
        "Disallow: /api/",
        "Disallow: /session/",
        "Disallow: /work/",
        "Disallow: /insight/merkliste/",
        "Disallow: /insight/gespeichert/",
        "Disallow: /insight/dokumente/",
        # Nichts für den Index, aber zu jedem Vorgang verlinkt: Abo-Hilfe, Feeds einzelner Vorgänge und Gremien,
        # Kalenderdateien. Suchmaschinen und KI-Dienste holten davon rund 120.000 Seiten am Tag (#1983)
        "Disallow: /insight/abonnieren/",
        "Disallow: /insight/vorgaenge/*/feed.atom",
        "Disallow: /insight/gremien/*/feed.atom",
        "Disallow: /insight/k/*/stadtteile/*/feed.atom",
        "Disallow: /insight/k/*/themen/*/feed.atom",
        "Disallow: /insight/termine/*/kalender.ics",
        "Disallow: /insight/kommunen/?",
        "Disallow: /insight/?body=",
        "Disallow: /*?download=",
        "Disallow: /*&download=",
        "",
    ]
    # Ohne Bürgerportal (Issue #1594) gibt es keine Sitemap
    if module.aktiv(module.PORTAL):
        lines += [f"Sitemap: {_site_url()}/sitemap-insight-index.xml", ""]
    return HttpResponse("\n".join(lines), content_type="text/plain; charset=utf-8")


@require_safe
def indexnow_schluessel(request, name):
    """``/insight/<schlüssel>.txt``: Schlüsseldatei für IndexNow (``services/indexnow.py``), nur mit ``INDEXNOW_KEY``."""
    from ..services import indexnow

    aktuell = indexnow.schluessel()
    if not aktuell or name != aktuell:
        raise Http404
    response = HttpResponse(aktuell, content_type="text/plain; charset=utf-8")
    response["Cache-Control"] = "public, max-age=86400"
    return response


def _sitemap_key(body):
    """Kennung der Body-Sitemap: Slug, für Kommunen ohne Slug die ID."""
    return body.slug or str(body.id)


def _w3c(zeitpunkt):
    """Zeitpunkt im W3C-Format in UTC; Werte ohne Zeitzone stammen aus der Datenbank und sind schon UTC."""
    if zeitpunkt.tzinfo is None:
        zeitpunkt = zeitpunkt.replace(tzinfo=UTC)
    return zeitpunkt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _xml_antwort(xml_parts):
    response = HttpResponse("\n".join(xml_parts), content_type="application/xml; charset=utf-8")
    # Cache für 24 Stunden
    response["Cache-Control"] = "public, max-age=86400"
    return response


@require_safe
def sitemap_index(request):
    """
    Sitemap-Index: je gelistete Kommune die Grund-Sitemap und die nummerierten Dateien für Vorgänge und Sitzungen.

    Kennung ist der Slug, für Kommunen ohne Slug die ID. ``lastmod`` der nummerierten Dateien ist die jüngste
    glaubhafte Änderung ihrer Einträge (Issues #914, #939); ohne glaubhaften Zeitpunkt fehlt ``lastmod``. Die Dateien
    kommen aus der Vorberechnung (``sitemaps.index_dateien``, Issue #1259): zwei Abfragen für alle Kommunen, auch ohne
    Cache.

    ``lastmod`` der Grund-Sitemap ist das ihrer Stadtseite: die jüngste glaubhafte Änderung der Vorgänge und Sitzungen
    der Kommune, aus denselben vorberechneten Werten und ohne weitere Abfrage. Nicht der letzte Abgleich: Er läuft
    auch, wenn sich nichts geändert hat (Issue #939). Änderungen nur an Gremien, Personen oder Ratsfragen zählt der
    Index nicht mit; das wären Abfragen je Kommune. Ohne Stadtseite (Kommune ohne Slug) fehlt ``lastmod``.
    """
    site_url = _site_url()
    xml_parts = ['<?xml version="1.0" encoding="UTF-8"?>']
    xml_parts.append('<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">')

    def add_sitemap(pfad, lastmod):
        xml_parts.append("  <sitemap>")
        xml_parts.append(f"    <loc>{site_url}{pfad}</loc>")
        if lastmod:
            xml_parts.append(f"    <lastmod>{_w3c(lastmod)}</lastmod>")
        xml_parts.append("  </sitemap>")

    bodies = _gelistet_unter_dieser_adresse()
    dateien = sitemaps.index_dateien(body.pk for body in bodies)
    for body in bodies:
        kennung = _sitemap_key(body)
        eigene = [datei for art in sitemaps.ARTEN.values() for datei in dateien.get((body.pk, art.kennung), [])]
        add_sitemap(
            reverse("insight_core:body_sitemap", kwargs={"body_slug": kennung}),
            sitemaps.juengste_aenderung(eigene) if body.slug else None,
        )
        for datei in eigene:
            pfad = reverse(
                "insight_core:body_sitemap_seite",
                kwargs={"body_slug": kennung, "art": datei.art.kennung, "seite": datei.seite},
            )
            add_sitemap(pfad, datei.lastmod)
    xml_parts.append("</sitemapindex>")
    return _xml_antwort(xml_parts)


def _kommune_der_sitemap(body_slug, umleitung):
    """
    Kommune einer Sitemap – oder die Antwort, die an ihre Stelle tritt.

    Kommunen mit Slug haben nur die Adresse mit Slug, die ID leitet dauerhaft um (``umleitung`` baut das Ziel
    aus dem Slug). Hat die Kommune eine eigene Domain, liegt ihre Sitemap dort. Dauerhaft zurückgenommen: 410, vorübergehend abgeschaltet: 503 mit Retry-After (Issue #618).
    """
    body = ris_selectors.listed_body_by_slug(body_slug)
    body_id = None
    if body is None:
        # Kommunen ohne Slug stehen mit ihrer ID im Index; mit Slug gilt nur dessen Adresse
        try:
            body_id = uuid.UUID(body_slug)
        except ValueError:
            body_id = None
        body = ris_selectors.listed_body_by_id(body_id) if body_id else None
    if body is not None and not portaldomains.gehoert_dazu(body.pk):
        raise Http404("Keine Sitemap dieser Kommune auf der Domain einer anderen")
    if body is not None and body_id is not None and body.slug:
        return None, HttpResponsePermanentRedirect(umleitung(body.slug))
    if body is None:
        # Dauerhaft zurückgenommen (Issue #618): „nicht mehr verfügbar“ statt „gibt es nicht“
        gone = ris_selectors.body_id_by_reference(body_slug)
        state = publication.body_state(gone)
        if state is not None and state.withdrawn and portaldomains.gehoert_dazu(gone):
            return None, HttpResponse(
                "Sitemap nicht mehr verfügbar", status=410, content_type="text/plain; charset=utf-8"
            )
        raise Http404("Kommune nicht gefunden")

    domain = None if portaldomains.auf_einer_domain() else portaldomains.domain_der_kommune(body.pk)
    if domain is not None:
        return None, HttpResponsePermanentRedirect(f"{domain.basis}{umleitung(body.slug)}")

    # Vorübergehend abgeschaltet (Issue #618): wie die Seiten 503 mit Retry-After, Suchmaschinen
    # behalten die Adressen. Archiv: unverändert, der Bestand bleibt lesbar.
    state = publication.body_state(body.pk)
    if state is not None and state.paused:
        response = HttpResponse(
            "Sitemap vorübergehend nicht verfügbar", status=503, content_type="text/plain; charset=utf-8"
        )
        response["Retry-After"] = str(publication.RETRY_AFTER_SECONDS)
        response["Cache-Control"] = "no-store"
        return None, response
    return body, None


class _Urlset:
    """``<urlset>`` einer Sitemap, Eintrag für Eintrag."""

    def __init__(self):
        self.site_url = _site_url()
        self.eigene_domain = portaldomains.eigene() is not None
        self.xml_parts = ['<?xml version="1.0" encoding="UTF-8"?>']
        self.xml_parts.append('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">')

    def add(self, loc, lastmod=None, changefreq="monthly", priority="0.5"):
        # Ein Teil je Eintrag statt je Zeile: Bei 10.000 Einträgen hält die Liste ein Sechstel der Objekte
        zeitpunkt = f"\n    <lastmod>{_w3c(lastmod)}</lastmod>" if lastmod else ""
        self.xml_parts.append(
            f"  <url>\n    <loc>{self.adresse(loc)}</loc>{zeitpunkt}\n"
            f"    <changefreq>{changefreq}</changefreq>\n    <priority>{priority}</priority>\n  </url>"
        )

    def adresse(self, pfad):
        # Nur auf der Domain einer Kommune weicht der Pfad ab; bei 10.000 Einträgen zählt die Abkürzung
        return portaldomains.absolut(pfad) if self.eigene_domain else f"{self.site_url}{pfad}"

    def antwort(self):
        self.xml_parts.append("</urlset>")
        return _xml_antwort(self.xml_parts)


@require_safe
def body_sitemap(request, body_slug):
    """
    Grund-Sitemap einer Kommune: Stadtseite, ihre Listen (Sitzungen, Vorgänge, Gremien, Personen; Issue #939),
    Stadtteile (Issue #2030), Themen (Issue #2032), „Mitreden“ (Issue #2034), Gremien, Personen mit laufender
    Mitgliedschaft und Ratsfragen.

    Vorgänge und Sitzungen stehen in eigenen, nummerierten Dateien (``body_sitemap_seite``, Issue #914).
    """
    body, antwort = _kommune_der_sitemap(
        body_slug, lambda slug: reverse("insight_core:body_sitemap", kwargs={"body_slug": slug})
    )
    if antwort is not None:
        return antwort

    urlset = _Urlset()
    if body.slug:
        # Stadtseite der Kommune (/insight/k/<slug>/): Einstieg für „Ratsinformationen <Kommune>“
        # lastmod: jüngste glaubhafte Änderung ihrer Vorgänge und Sitzungen, nicht der letzte Abgleich (Issue #939)
        stadtseite = reverse("insight_core:insight:portal_entry", kwargs={"slug": body.slug})
        # Höchste Priorität: Sie soll vor einzelnen Vorgängen für „Ratsinformationssystem <Kommune>“ erscheinen
        urlset.add(stadtseite, sitemaps.aenderung_der_kommune(body.pk), "daily", "1.0")
        # Listen je Kommune (Issue #939), erste Seite: Über ihre Seitenlinks erreichen Suchmaschinen die Detailseiten
        for liste in KOMMUNEN_LISTEN.values():
            urlset.add(reverse(f"insight_core:insight:{liste}", kwargs={"slug": body.slug}), None, "daily", "0.8")
        # Seiten je Stadtteil (Issue #2030) und je Thema (Issue #2032) nach dem Stand des Zeitplans, die Sitemap rechnet
        # nicht selbst; dünne Seiten tragen noindex und fehlen hier
        zugeordnet = stadtteilseiten.verweise(body, rechnen=False)
        gebiete = [v for v in zugeordnet if v.anzahl >= stadtteilseiten.MIN_FUER_INDEX]
        if gebiete:
            adresse = {"slug": body.slug}
            urlset.add(reverse("insight_core:insight:portal_district_list", kwargs=adresse), None, "weekly", "0.6")
        for gebiet in gebiete:
            seite = reverse("insight_core:insight:portal_district", kwargs={**adresse, "stadtteil": gebiet.slug})
            urlset.add(seite, None, "daily", "0.7")
        if mitreden_seite := mitreden.adresse(body):
            urlset.add(mitreden_seite, None, "weekly", "0.6")
        if zahlen_seite := anfragenzahlen.adresse(body):
            urlset.add(zahlen_seite, None, "weekly", "0.5")
        gewaehlt = themenseiten.verweise(body, rechnen=False)
        if gewaehlt:
            uebersicht = reverse("insight_core:insight:portal_topic_list", kwargs={"slug": body.slug})
            urlset.add(uebersicht, None, "weekly", "0.6")
        for thema in gewaehlt:
            seite = reverse("insight_core:insight:portal_topic", kwargs={"slug": body.slug, "thema": thema.slug})
            urlset.add(seite, None, "daily", "0.7")
    for org_id, lastmod in sitemaps.gremien(body.pk):
        urlset.add(f"/insight/gremien/{org_id}/", lastmod, "monthly", "0.5")
    # Nur Personen mit laufender Mitgliedschaft; die übrigen Personenseiten tragen noindex
    for person_id, lastmod in sitemaps.personen(body.pk):
        urlset.add(f"/insight/personen/{person_id}/", lastmod, "monthly", "0.4")
    # Ratsfragen (öffentlich, mit eigener URL)
    for question_id, lastmod in sitemaps.ratsfragen(body.pk):
        urlset.add(f"/insight/fragen/{question_id}/", lastmod, "weekly", "0.5")
    return urlset.antwort()


@require_safe
def body_sitemap_seite(request, body_slug, art, seite):
    """Nummerierte Sitemap mit den Vorgängen bzw. Sitzungen einer Kommune, je Datei höchstens 10.000 (Issue #914)."""
    sitemap_art = sitemaps.ARTEN.get(art)
    if sitemap_art is None:
        raise Http404("Keine Sitemap unter dieser Adresse")
    nummer = int(seite)
    body, antwort = _kommune_der_sitemap(
        body_slug,
        lambda slug: reverse(
            "insight_core:body_sitemap_seite", kwargs={"body_slug": slug, "art": art, "seite": nummer}
        ),
    )
    if antwort is not None:
        return antwort

    urlset = _Urlset()
    leer = True
    jetzt = timezone.now()
    for eintrag_id, lastmod, datum in sitemaps.eintraege(sitemap_art, body.pk, nummer):
        leer = False
        # Aktuelle Einträge vor älteren (Datum bzw. Termin, sitemaps.AKTUELL)
        changefreq, priority = sitemap_art.angaben(datum, jetzt)
        urlset.add(f"{sitemap_art.pfad}{eintrag_id}/", lastmod, changefreq, priority)
    if leer:
        # Hinter der letzten Datei gibt es keine weitere; der Index nennt nur Dateien mit Einträgen
        raise Http404("Keine Sitemap unter dieser Adresse")
    return urlset.antwort()
