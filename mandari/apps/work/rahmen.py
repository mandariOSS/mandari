# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rahmen von Work: Schalter für das neue Erscheinungsbild und die Navigation des neuen Rahmens (Issue #852).

Schalter: ``neues_design(organization)`` sagt, ob eine Organisation den neuen Rahmen nutzt (Feld
``Organization.work_new_design``, Standard aus, die Demo an). Seiten mit eigener neuer Ansicht wählen damit ihre
Vorlage. Der Kontextprozessor ``rahmen_kontext`` gibt den Wert als ``work_neues_design`` an alle Vorlagen;
``work/base_work.html`` erweitert damit entweder den neuen (``work/base_work_neu.html``) oder den bisherigen Rahmen
(``work/base_work_alt.html``). Der bisherige Rahmen bleibt unverändert, bis Sven den neuen freigibt.

Navigation des neuen Rahmens: kompakte Seitenleiste mit Start, Kalender, Sitzungen, Interne Sitzungen, Dokumente,
Aufgaben, Team und Recherche, darunter Einstellungen, Hilfe und die Person (Entscheidung im Issue vom 06.10.2026: kompakt, aber
„Fraktionssitzungen“ als eigener Eintrag, im Kern die bisherige Gliederung; der Kalender ist seit Issue #1548 ein eigener
Bereich, keine Unterseite der Sitzungen, mit seinen Terminen und Terminumfragen). Welcher Bereich aktiv ist, folgt aus dem
Namen der aufgerufenen Adresse; die rund 70 Seiten brauchen dafür keine eigene Angabe. Sitzungen und Recherche haben
Reiter über die vorhandenen Listen, beide ohne Unterpunkte in der Seitenleiste (Issue #1823 nach dem KERN UX-Standard:
ein Weg je Ebene, Konsistenz; bis dahin standen die Seiten der Recherche zusätzlich in der Seitenleiste). Die Recherche
beginnt mit der Suche; die bisherige Übersicht ist ihr Leerzustand. Die Sitzungen der Gremien stehen nur unter
„Sitzungen › Alle Gremien“. Jede bisherige Seite bleibt unter ihrer Adresse erreichbar, das Ratsinformationssystem
bleibt vollständig in Work (Entscheidung Sven vom 06.10.2026: keine RIS-Seite fällt weg).

Brotkrumen: Raum › Bereich › Reiter › Seite. Kennt der Rahmen die Seite nicht selbst (Detail- und Formularseiten),
ergänzt ``work/base_work_neu.html`` ihren Titel als letzte Krume (``seite_titel_krume``).

``aria-current``: ``page`` nur am Eintrag, der genau auf die geöffnete Seite zeigt; ``true`` am Bereich (bzw.
Unterpunkt), in dem die Seite liegt, z. B. „Recherche“ auf einem Vorgang.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from django.http import HttpRequest
from django.urls import NoReverseMatch, reverse

from apps.work import neuigkeiten
from apps.work.notifications import push

#: Kennfarbe von Work, wenn die Organisation keine gültige Farbe hat (Indigo 600)
STANDARD_FARBE = "#4f46e5"
_HEX_FARBE = re.compile(r"^#[0-9a-fA-F]{6}$")
_WORT = re.compile(r"[^\W\d_]+")


def suche_eigene() -> bool:
    """True, wenn die Suche über eigene Inhalte eingeschaltet ist (``WORK_SUCHE=aktiv``, Issue #1698)."""
    from django.conf import settings

    return str(getattr(settings, "WORK_SUCHE", "aus")) == "aktiv"


def neues_design(organization: Any) -> bool:
    """True, wenn die Organisation das neue Erscheinungsbild von Work eingeschaltet hat (Issue #852)."""
    return bool(organization is not None and getattr(organization, "work_new_design", False))


class NeueVorlageMixin:
    """
    Seite mit eigener Vorlage im neuen Erscheinungsbild (Issue #951): Ist der Schalter der Organisation an, rendert die
    View ``neue_vorlage``, sonst ihre bisherige Vorlage. Die bisherige Vorlage bleibt unverändert, Kontext und Rechte
    sind in beiden Fällen dieselben. ``?ansicht=bisher`` öffnet die bisherige Vorlage auch bei eingeschaltetem Schalter
    (Rückweg wie beim Antragseditor, falls auf der neuen Seite etwas fehlt). Vor ``WorkViewMixin`` in die Basisklassen
    setzen.
    """

    #: Vorlage im neuen Erscheinungsbild; leer = dieselbe Vorlage wie bisher
    neue_vorlage = ""

    def neue_ansicht(self) -> bool:
        """True, wenn die Seite in ihrer neuen Vorlage erscheint."""
        request = getattr(self, "request", None)
        bisher = request is not None and request.GET.get("ansicht") == "bisher"
        return bool(self.neue_vorlage) and not bisher and neues_design(getattr(self, "organization", None))

    def get_template_names(self) -> list[str]:
        if self.neue_ansicht():
            return [self.neue_vorlage]
        namen: list[str] = super().get_template_names()  # type: ignore[misc]
        return namen


#: Kopfzeile, mit der eine Seite im neuen Erscheinungsbild ihre HTMX-Fragmente anfordert (``hx-headers``, Issue #951)
KOPF_GESTALTUNG = "X-Work-Gestaltung"


def fragment_neu(request: HttpRequest) -> bool:
    """
    True, wenn die anfragende Seite im neuen Erscheinungsbild steht: Sie setzt ``hx-headers`` mit
    ``X-Work-Gestaltung: neu`` an ihren Fragmenten (Aufgabenkarten, Nachrichten eines Tickets). Ohne die Kopfzeile
    bekommt die bisherige Seite ihre bisherigen Fragmente – auch bei eingeschaltetem Schalter (``?ansicht=bisher``).
    """
    return request.headers.get(KOPF_GESTALTUNG) == "neu"


@dataclass(frozen=True)
class Ziel:
    """Eintrag der Navigation: Schlüssel, Beschriftung, Adressname (``work:…``), Symbol (Lucide), Kurzform."""

    key: str
    label: str
    url_name: str
    icon: str = ""
    #: Beschriftung in der Leiste unten am Handy, wenn die volle zu lang ist
    kurz: str = ""


BEREICHE: tuple[Ziel, ...] = (
    Ziel("start", "Start", "work:dashboard", "house"),
    Ziel("kalender", "Kalender", "work:meetings_calendar", "calendar-range"),
    Ziel("sitzungen", "Sitzungen", "work:meetings", "calendar-days"),
    Ziel("fraktionssitzungen", "Interne Sitzungen", "work:faction", "users", kurz="Intern"),
    Ziel("dokumente", "Dokumente", "work:documents", "file-text"),
    Ziel("aufgaben", "Aufgaben", "work:tasks", "square-check"),
    Ziel("team", "Team", "work:team", "contact"),
    Ziel("recherche", "Recherche", "work:ris_search", "library"),
    # Website der Organisation (Issue #1961): nur mit Recht „Website ansehen“ (apps/work/wege.py)
    Ziel("website", "Website", "work:website", "globe"),
)
#: Leiste unten am Handy (danach „Mehr“), Entscheidung im Issue vom 06.10.2026
LEISTE_UNTEN: tuple[str, ...] = ("start", "sitzungen", "fraktionssitzungen", "recherche")
#: Adressen, die dieselbe Seite wie der Bereich zeigen
GLEICHE_SEITE: dict[str, str] = {"dashboard_explicit": "dashboard"}
#: Gäste sehen nur, was ihnen freigegeben ist (wie im bisherigen Rahmen)
GAST_BEREICHE: tuple[Ziel, ...] = (Ziel("dokumente", "Freigegebene Dokumente", "work:guest_documents", "file-lock"),)
EINSTELLUNGEN = Ziel("einstellungen", "Einstellungen", "work:organization", "settings")
HILFE = Ziel("hilfe", "Hilfe und Support", "work:support", "circle-help")
PERSON = Ziel("person", "Profil", "work:profile", "user")
BENACHRICHTIGUNGEN = Ziel("benachrichtigungen", "Benachrichtigungen", "work:notifications", "bell")

#: Menü „Neu“ oben in der Seitenleiste (Issue #1492): Eintrag und das Recht, das er verlangt. Es führt nur auf
#: Seiten, die es schon gibt; ein Eintrag ohne Recht erscheint nicht, ohne jeden Eintrag fehlt der Knopf.
NEU: tuple[tuple[Ziel, str], ...] = (
    (Ziel("dokument", "Dokument", "work:document_create", "file-plus"), "motions.create"),
    (Ziel("aufgabe", "Aufgabe", "work:task_create", "square-plus"), "tasks.create"),
    (Ziel("termin", "Termin", "work:termin_neu", "calendar-plus"), "calendar.create"),
    (Ziel("terminumfrage", "Terminumfrage", "work:terminumfrage_neu", "calendar-search"), "calendar.create"),
    (Ziel("anfrage", "Antwort auf eine Anfrage", "work:ris_anfrage", "message-square-reply"), "ris.view"),
)


def kuerzel(bereiche: int, *, neu: bool, suche: bool) -> list[dict[str, Any]]:
    """
    Zeilen der Übersicht „Tastaturkürzel“ (Issue #1492), passend zu dem, was die Person im Rahmen hat: Beschreibung,
    Tasten und das Wort zwischen zwei Tasten. Die Tasten selbst wertet ``frontend/alpine/work-rahmen.ts`` aus.
    """
    zeilen: list[dict[str, Any]] = [{"text": "Diese Übersicht", "tasten": ["?"], "zwischen": ""}]
    if suche:
        zeilen.append({"text": "Suche öffnen", "tasten": ["/", "Strg K"], "zwischen": "oder"})
    if neu:
        zeilen.append({"text": "Neu anlegen", "tasten": ["N"], "zwischen": ""})
    if bereiche > 1:
        zeilen.append(
            {"text": "Bereich der Seitenleiste öffnen", "tasten": ["1", str(min(bereiche, 9))], "zwischen": "bis"}
        )
    return zeilen


#: Bereiche mit einer Zahl an der Navigation: offene Arbeit der Person (``dashboard.selectors.zaehler``)
ZAEHLER: frozenset[str] = frozenset({"aufgaben", "dokumente"})

#: Listen des Ratsinformationssystems in der Reihenfolge der bisherigen Seitenleiste. „Anfrage beantworten“ ist eine
#: Aktion und kein Reiter (KERN: keine Aktionen über Navigationseinträge, Issue #1823); sie steht im Menü „Neu“ und als
#: Link auf der Suche.
_RIS_SEITEN: tuple[Ziel, ...] = (
    Ziel("vorgaenge", "Vorgänge", "work:ris_papers"),
    Ziel("beschluesse", "Beschlüsse", "work:ris_decisions"),
    Ziel("gremien", "Gremien", "work:ris_organizations"),
    Ziel("personen", "Personen", "work:ris_persons"),
    Ziel("dokumente", "Dokumente", "work:ris_files"),
    Ziel("karte", "Karte", "work:ris_map"),
)

#: Reiter über den vorhandenen Listen; der erste ist die Startseite des Bereichs. Fraktionssitzungen sind seit der
#: Entscheidung vom 06.10.2026 ein eigener Bereich und kein Reiter mehr unter „Sitzungen“.
REITER: dict[str, tuple[Ziel, ...]] = {
    "sitzungen": (
        Ziel("fuer_mich", "Für mich", "work:meetings"),
        Ziel("alle_gremien", "Alle Gremien", "work:ris_meetings"),
    ),
    # Die Suche ist die Startseite der Recherche, die bisherige Übersicht ihr Leerzustand (Issue #1823)
    "recherche": (Ziel("suche", "Suche", "work:ris_search"), *_RIS_SEITEN),
}

#: Unterpunkte in der Seitenleiste (aufklappbar). Die Recherche hatte bis Issue #1823 ihre Listen hier noch einmal
#: zusätzlich zu den Reitern; seitdem gibt es je Ebene einen Weg, wie bei den Sitzungen (KERN: Konsistenz).
UNTERPUNKTE: dict[str, tuple[Ziel, ...]] = {}

#: Seiten mit fester Einordnung: Adressname → (Bereich, Reiter, eigene Brotkrume)
SEITEN: dict[str, tuple[str, str | None, str | None]] = {
    "dashboard": ("start", None, None),
    "dashboard_explicit": ("start", None, None),
    "meetings": ("sitzungen", "fuer_mich", None),
    "meetings_calendar": ("kalender", None, None),
    "termin_neu": ("kalender", None, "Neuer Termin"),
    "termin": ("kalender", None, "Termin"),
    "terminumfrage_neu": ("kalender", None, "Neue Terminumfrage"),
    "terminumfrage": ("kalender", None, "Terminumfrage"),
    "kalender_abgleich": ("kalender", None, "Kalenderprogramme verbinden"),
    "session_invitations": ("sitzungen", None, "Ladungen der Verwaltung"),
    "ris_meetings": ("sitzungen", "alle_gremien", None),
    "ris_meeting_detail": ("sitzungen", "alle_gremien", None),
    "faction": ("fraktionssitzungen", None, None),
    "guest_documents": ("dokumente", None, None),
    # Freigaben an andere Organisationen (Issue #582)
    "organisationsfreigaben": ("dokumente", None, "Mit uns geteilt"),
    "geteiltes_dokument": ("dokumente", None, None),
    "folder_organisationen": ("dokumente", None, None),
    # Die bisherige Übersicht führt im neuen Rahmen auf die Suche (Issue #1823)
    "ris_overview": ("recherche", "suche", None),
    "ris_search": ("recherche", "suche", None),
    "ris_anfrage": ("recherche", None, "Anfrage beantworten"),
    "ris_anfrage_auswertung": ("recherche", None, "Auswertung der Anfragen"),
    "ris_papers": ("recherche", "vorgaenge", None),
    "ris_paper_detail": ("recherche", "vorgaenge", None),
    "ris_decisions": ("recherche", "beschluesse", None),
    "ris_decision_detail": ("recherche", "beschluesse", None),
    "ris_organizations": ("recherche", "gremien", None),
    "ris_organization_detail": ("recherche", "gremien", None),
    "ris_persons": ("recherche", "personen", None),
    "ris_person_detail": ("recherche", "personen", None),
    "ris_files": ("recherche", "dokumente", None),
    "ris_map": ("recherche", "karte", None),
    "paper_comments_api": ("recherche", None, None),
    # „Was ist neu?“ (Issue #1463) liegt bei der Hilfe; erreichbar über die Version unten in der Seitenleiste
    "neuigkeiten": ("hilfe", None, "Was ist neu?"),
}

#: Übrige Seiten nach dem Anfang ihres Adressnamens (Reihenfolge zählt: längere Anfänge zuerst)
PRAEFIXE: tuple[tuple[str, str, str | None], ...] = (
    ("meeting", "sitzungen", "fuer_mich"),
    ("termin", "kalender", None),
    ("faction", "fraktionssitzungen", None),
    ("session_invitation", "sitzungen", None),
    # Dokument-Einstellungen liegen unter /organization/documents/ und gehören zu den Einstellungen (Issue #951)
    ("document_settings", "einstellungen", None),
    ("document_type", "einstellungen", None),
    ("document_topic", "einstellungen", None),
    ("document_template", "einstellungen", None),
    ("document_letterhead", "einstellungen", None),
    ("document", "dokumente", None),
    ("motion", "dokumente", None),
    ("task", "aufgaben", None),
    ("team", "team", None),
    ("website", "website", None),
    ("ris_", "recherche", None),
    ("organization", "einstellungen", None),
    ("member", "einstellungen", None),
    ("guest_", "einstellungen", None),
    ("invitation_", "einstellungen", None),
    ("role", "einstellungen", None),
    ("council_parties", "einstellungen", None),
    ("support", "hilfe", None),
    ("knowledge_base", "hilfe", None),
    ("kb_", "hilfe", None),
    ("profile", "person", None),
    ("security", "person", None),
    ("export_", "person", None),
    ("notification", "benachrichtigungen", None),
)


def einordnen(url_name: str) -> tuple[str | None, str | None, str | None]:
    """(Bereich, Reiter, eigene Brotkrume) einer Work-Seite nach ihrem Adressnamen; unbekannt → (None, None, None)."""
    if url_name in SEITEN:
        return SEITEN[url_name]
    for praefix, bereich, reiter in PRAEFIXE:
        if url_name.startswith(praefix):
            return bereich, reiter, None
    return None, None, None


def raum_kuerzel(name: str) -> str:
    """Zwei Buchstaben für das Raumzeichen: Anfänge der ersten beiden Wörter, sonst die ersten zwei Buchstaben."""
    woerter: list[str] = _WORT.findall(name or "")
    if len(woerter) >= 2:
        return (woerter[0][0] + woerter[1][0]).upper()
    if woerter:
        return woerter[0][:2].upper()
    return "?"


def raum_farbe(organization: Any) -> str:
    """Farbe der Organisation für das Raumzeichen; nur gültige #rrggbb-Werte, sonst Indigo."""
    farbe = str(getattr(organization, "effective_primary_color", "") or "")
    return farbe if _HEX_FARBE.match(farbe) else STANDARD_FARBE


def _url(ziel: Ziel, org_slug: str) -> str:
    try:
        return reverse(ziel.url_name, kwargs={"org_slug": org_slug})
    except NoReverseMatch:
        return ""


def _ist_seite(ziel: Ziel, url_name: str) -> bool:
    """True, wenn der Eintrag genau auf die geöffnete Seite zeigt."""
    return ziel.url_name == f"work:{GLEICHE_SEITE.get(url_name, url_name)}"


def aria_current(ziel: Ziel, url_name: str, enthaelt: bool) -> str:
    """``page`` für die geöffnete Seite selbst, ``true`` für den Bereich bzw. Unterpunkt, in dem sie liegt, sonst leer."""
    if _ist_seite(ziel, url_name):
        return "page"
    return "true" if enthaelt else ""


def _eintrag(ziel: Ziel, org_slug: str, aktiv: bool, url_name: str = "") -> dict[str, Any]:
    return {
        "key": ziel.key,
        "label": ziel.label,
        "kurz": ziel.kurz or ziel.label,
        "icon": ziel.icon,
        "url": _url(ziel, org_slug),
        "aktiv": aktiv,
        "current": aria_current(ziel, url_name, aktiv) if aktiv else "",
    }


def _unterpunkte(bereich_key: str, org_slug: str, url_name: str) -> list[dict[str, Any]]:
    """Unterpunkte eines Bereichs; enthalten ist die Seite, wenn sie in Bereich und Reiter des Ziels liegt."""
    lage = einordnen(url_name)[:2]
    return [
        _eintrag(z, org_slug, _ist_seite(z, url_name) or lage == einordnen(z.url_name.split(":", 1)[1])[:2], url_name)
        for z in UNTERPUNKTE.get(bereich_key, ())
    ]


def raum_art(organization: Any) -> str:
    """Zweite Zeile am Raum-Knopf: die Kommune der Organisation, sonst ihre Partei."""
    body = getattr(organization, "body", None)
    if body is not None:
        return str(body.get_display_name())
    partei = getattr(organization, "party_group", None)
    return str(partei.name) if partei is not None else ""


def raeume(user: Any, organization: Any) -> list[dict[str, Any]]:
    """Alle Organisationen des Kontos für den Raum-Dialog (eine Abfrage), die geöffnete markiert."""
    from apps.tenants.models import Membership

    if user is None or not getattr(user, "is_authenticated", False):
        return []
    mitgliedschaften = (
        Membership.objects.filter(user=user, is_active=True, organization__is_active=True)
        .select_related("organization")
        .order_by("organization__name")
    )
    return [
        {
            "name": m.organization.name,
            "url": reverse("work:dashboard", kwargs={"org_slug": m.organization.slug}),
            "kuerzel": raum_kuerzel(m.organization.name),
            "gast": m.is_guest,
            "aktuell": m.organization_id == organization.id,
        }
        for m in mitgliedschaften
    ]


def navigation(organization: Any, membership: Any, url_name: str) -> dict[str, Any]:
    """
    Alles, was der neue Rahmen zum Zeichnen braucht: Bereiche der Seitenleiste und der Leiste unten, Reiter,
    Brotkrumen, Raumzeichen. Rechte wie im bisherigen Rahmen: Gäste sehen nur ihre Freigaben, Einstellungen nur
    mit ``organization.view``. Bereiche, Unterpunkte und Reiter, deren Seite die Person nicht öffnen darf, fehlen
    (Issue #951, :func:`apps.work.wege.pfad_erlaubt`).
    """
    from apps.work.wege import pfad_erlaubt

    slug = organization.slug
    ist_gast = bool(getattr(membership, "is_guest", False))
    bereich, reiter_key, seite = einordnen(url_name)

    def erlaubt(eintraege: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # Ohne Recht kein Eintrag (Issue #951): Was die Ziel-View abweisen würde, fehlt; „Start“ bleibt immer
        return [e for e in eintraege if e["key"] == "start" or pfad_erlaubt(e["url"], membership, organization)]

    hauptbereiche = GAST_BEREICHE if ist_gast else BEREICHE
    bereiche = erlaubt([_eintrag(z, slug, z.key == bereich, url_name) for z in hauptbereiche])
    for eintrag in bereiche:
        unterpunkte = [] if ist_gast else erlaubt(_unterpunkte(eintrag["key"], slug, url_name))
        eintrag["unterpunkte"] = unterpunkte
        # Die Zahl selbst kommt mit dem Abruf der Glocke; beim Seitenaufruf kostet sie keine Abfrage
        eintrag["zaehler"] = eintrag["key"] if not ist_gast and eintrag["key"] in ZAEHLER else ""
        # Offen auf den Seiten des Bereichs und auf jeder Seite, die einer der Unterpunkte zeigt
        eintrag["offen"] = bool(unterpunkte) and (eintrag["aktiv"] or any(u["aktiv"] for u in unterpunkte))

    unten: list[dict[str, Any]] = []
    if not ist_gast:
        if membership is not None and membership.has_permission("organization.view"):
            unten.append(_eintrag(EINSTELLUNGEN, slug, bereich == "einstellungen", url_name))
        unten.append(_eintrag(HILFE, slug, bereich == "hilfe", url_name))

    # Leiste unten am Handy: Start, Sitzungen, Fraktion, Recherche und „Mehr“ (Entscheidung vom 06.10.2026)
    benachrichtigungen = _eintrag(BENACHRICHTIGUNGEN, slug, bereich == "benachrichtigungen", url_name)
    if ist_gast:
        leiste_unten = bereiche
        mehr = [benachrichtigungen]
    else:
        leiste_unten = [b for b in bereiche if b["key"] in LEISTE_UNTEN]
        mehr = [b for b in bereiche if b["key"] not in LEISTE_UNTEN]
        mehr.append(benachrichtigungen)
        mehr.extend(unten)
    mehr_aktiv = any(m["aktiv"] for m in mehr) or bereich == "person"

    # Reiter nur auf den Listen selbst; Detailseiten tragen den Weg in den Brotkrumen
    reiter_ziele = () if ist_gast else REITER.get(bereich or "", ())
    reiter_aktuell = next((z for z in reiter_ziele if _ist_seite(z, url_name)), None)
    reiter = erlaubt([_eintrag(z, slug, z is reiter_aktuell, url_name) for z in reiter_ziele]) if reiter_aktuell else []

    neu: list[dict[str, Any]] = []
    if not ist_gast and membership is not None:
        neu = [_eintrag(ziel, slug, False) for ziel, recht in NEU if membership.has_permission(recht)]

    neu = [eintrag for eintrag in neu if eintrag["url"]]
    # Mit der Suche über eigene Inhalte (Issue #1698) öffnen Strg K und „/“ sie statt der Recherche
    eigene = suche_eigene()
    suche_url = "" if ist_gast else _url(Ziel("suche", "Suche", "work:suche" if eigene else "work:ris_search"), slug)

    return {
        "bereich": bereich,
        "bereiche": bereiche,
        "neu": neu,
        "kuerzel": kuerzel(len(bereiche), neu=bool(neu), suche=bool(suche_url)),
        "unten": unten,
        "leiste_unten": leiste_unten,
        "mehr": mehr,
        "mehr_aktiv": mehr_aktiv,
        "reiter": reiter,
        # Name der Reiterleiste auch dann, wenn der Bereich selbst mangels Recht nicht in der Seitenleiste steht
        "reiter_label": next((z.label for z in hauptbereiche if z.key == bereich), ""),
        "brotkrumen": [
            # Krumen auf Seiten ohne Recht bleiben als Text stehen (Issue #951)
            k if k["aktuell"] or pfad_erlaubt(k["url"], membership, organization) else {**k, "url": ""}
            for k in brotkrumen(organization, hauptbereiche, bereich, reiter_key, seite, url_name)
        ],
        "ist_gast": ist_gast,
        "start_url": bereiche[0]["url"],
        "suche_url": suche_url,
        "suche_eigene": eigene,
        "raum_kuerzel": raum_kuerzel(organization.name),
        "raum_farbe": raum_farbe(organization),
        "raum_art": raum_art(organization),
    }


def brotkrumen(
    organization: Any,
    hauptbereiche: tuple[Ziel, ...],
    bereich: str | None,
    reiter_key: str | None,
    seite: str | None,
    url_name: str,
) -> list[dict[str, Any]]:
    """
    Raum › Bereich › Reiter › Seite; der letzte Eintrag ist die aktuelle Seite, sofern der Rahmen sie kennt. Sonst
    (Detail- und Formularseiten) ergänzt ``work/base_work_neu.html`` den Seitentitel als letzte Krume.
    """
    slug = organization.slug
    alle = {z.key: z for z in (*hauptbereiche, EINSTELLUNGEN, HILFE, PERSON, BENACHRICHTIGUNGEN)}
    krumen: list[dict[str, Any]] = [{"label": organization.name, "url": _url(hauptbereiche[0], slug), "aktuell": False}]
    ziel = alle.get(bereich or "")
    if ziel is None:
        return krumen
    reiter = next((z for z in REITER.get(ziel.key, ()) if z.key == reiter_key), None)
    erster_reiter = REITER.get(ziel.key, (None,))[0]
    # Der erste Reiter ist die Startseite des Bereichs und bekommt keine eigene Krume
    if reiter is not None and reiter is erster_reiter:
        reiter = None
    auf_bereich = _ist_seite(ziel, url_name) and seite is None
    krumen.append({"label": ziel.label, "url": _url(ziel, slug), "aktuell": auf_bereich})
    if reiter is not None:
        auf_reiter = _ist_seite(reiter, url_name) and seite is None
        krumen.append({"label": reiter.label, "url": _url(reiter, slug), "aktuell": auf_reiter})
    if seite:
        krumen.append({"label": seite, "url": "", "aktuell": True})
    return krumen


def rahmen_kontext(request: HttpRequest) -> dict[str, Any]:
    """
    Kontextprozessor: ``work_neues_design`` für alle Work-Seiten und, wenn eingeschaltet, ``work_rahmen`` mit der
    Navigation. Dazu in beiden Erscheinungsbildern ``work_neuigkeiten_neu``: Gibt es unter „Was ist neu?“ etwas, das
    die Person noch nicht gesehen hat (Punkt neben der Version in der Seitenleiste, Issue #1463; ohne Abfrage)?
    Außerhalb von Work (keine Organisation an der Anfrage) liefert er nichts.
    """
    organization = getattr(request, "organization", None)
    if organization is None:
        return {}
    aktiv = neues_design(organization)
    kontext: dict[str, Any] = {
        "work_neues_design": aktiv,
        "work_neuigkeiten_neu": neuigkeiten.ungesehen(getattr(request, "user", None)),
        # Eintrag „Suche“ im bisherigen Rahmen (Issue #1698); der neue Rahmen nimmt suche_url
        "work_suche_eigene": suche_eigene(),
    }
    if aktiv:
        match = getattr(request, "resolver_match", None)
        url_name = match.url_name if match is not None and match.namespace == "work" else ""
        rahmen = navigation(organization, getattr(request, "membership", None), url_name or "")
        rahmen["raeume"] = raeume(getattr(request, "user", None), organization)
        kontext["work_rahmen"] = rahmen
        kontext["work_push"] = push.aktiv()  # Hinweis unter der Glocke (Issue #1987)
    return kontext
