# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Navigation des Sitzungsdienstes (Issue #944): Bereiche, Reiter und Brotkrumen für ``session/base_session.html``.

Navigation: derselbe Rahmen wie Work (Seitenleiste auf grauer Fläche, Kopfzeile mit Brotkrumen und Suche, Leiste
unten am Handy) mit den Bereichen des Sitzungsdienstes: Start, Sitzungen, Vorlagen, Anträge, Beschlüsse, Gremien und
Personen, darunter Leitstellen, Verwaltung (aufklappbar: Sitzungsgelder, Endgeräte, Berichte, Audit-Log) und
Einstellungen. Jeder Eintrag erscheint nur mit dem Recht, das auch die Seite verlangt; einige Ziele stehen als Reiter
über ihrer Liste
(Sitzungen: Liste, Kalender, Jahresplanung, Archiv; Vorlagen: Alle, Zu prüfen, Meine Mitzeichnungen; Anträge: Alle, Meine Ämter; Beschlüsse:
Beschlussregister, Umlaufbeschlüsse). Welcher Bereich aktiv ist, folgt aus dem Namen der aufgerufenen Adresse.

Brotkrumen: Mandant › Bereich › Reiter › Seite. Kennt der Rahmen die Seite nicht selbst (Detail- und Formularseiten),
ergänzt ``session/base_session.html`` ihren Titel als letzte Krume. Unterseiten mit einer Elternseite dazwischen
(Ladung, Niederschrift oder Abstimmung einer Sitzung, Fassungen einer Vorlage, Verlauf einer Anlage) setzen den Weg
zurück selbst im Block ``brotkrumen_aktuell`` (z. B. ``session/rahmen/_krume_sitzung.html``).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Any

from django.urls import NoReverseMatch, reverse

from .einstellungen import ALLE as EINSTELLUNGSRECHTE
from .rechte.katalog import LEITRECHTE, SITZUNGSGELD
from .rechte.pruefung import Zugriff

#: Farbe des Raumzeichens, wenn der Mandant keine gültige Farbe hat (Indigo 600 wie Work)
STANDARD_FARBE = "#4f46e5"
_HEX_FARBE = re.compile(r"^#[0-9a-fA-F]{6}$")
_WORT = re.compile(r"[^\W\d_]+")


@dataclass(frozen=True)
class Ziel:
    """Eintrag der Navigation: Schlüssel, Beschriftung, Adressname (``session:…``), Symbol, Rechte (eines genügt)."""

    key: str
    label: str
    url_name: str
    icon: str = ""
    #: Ohne Angabe für alle, sonst genügt eines dieser Rechte (wie die Seite selbst)
    rechte: tuple[str, ...] = ()
    #: Beschriftung in der Leiste unten am Handy, wenn die volle zu lang ist
    kurz: str = ""
    #: Auswertungen über alle Gremien oder Ämter: Ein Recht mit Geltungsbereich (Issue #773) genügt nicht
    ganzer_mandant: bool = False


MEETINGS = ("view_meetings",)

BEREICHE: tuple[Ziel, ...] = (
    Ziel("start", "Start", "session:dashboard", "house"),
    Ziel("sitzungen", "Sitzungen", "session:meetings", "calendar-days", MEETINGS),
    # Ohne „Vorlagen sehen“ führt der Bereich auf „Zu prüfen“ oder „Meine Mitzeichnungen“, je nach Recht
    Ziel("vorlagen", "Vorlagen", "session:papers", "file-text", ("view_papers",)),
    Ziel("antraege", "Anträge", "session:applications", "inbox", ("view_applications",)),
    Ziel("beschluesse", "Beschlüsse", "session:resolutions", "gavel", ("beschluss.sehen",)),
    Ziel("gremien", "Gremien", "session:organizations", "landmark", ("gremium.sehen",)),
    Ziel("personen", "Personen", "session:persons", "contact", ("person.sehen",)),
)
#: Ohne „Beschlüsse sehen“ führt der Bereich auf die Umlaufbeschlüsse
UMLAUF = Ziel("beschluesse", "Beschlüsse", "session:circulars", "gavel", ("umlauf.sehen",))
VORLAGEN_PRUEFEN = Ziel("vorlagen", "Vorlagen", "session:papers_review", "file-text", ("approve_papers",))
VORLAGEN_MITZEICHNEN = Ziel("vorlagen", "Vorlagen", "session:my_cosignatures", "file-text", ("vorlage.mitzeichnen",))
#: Weitere Ziele eines Bereichs, wenn das Recht für das erste fehlt: das erste erlaubte gilt
AUSWEICHZIELE: dict[str, tuple[Ziel, ...]] = {
    "vorlagen": (VORLAGEN_PRUEFEN, VORLAGEN_MITZEICHNEN),
    "beschluesse": (UMLAUF,),
}
#: Leiste unten am Handy (danach „Mehr“): die Kernabläufe Sitzung, Vorlage und Beschluss
LEISTE_UNTEN: tuple[str, ...] = ("start", "sitzungen", "vorlagen", "beschluesse")

VERWALTUNG = Ziel("verwaltung", "Verwaltung", "", "briefcase")
VERWALTUNG_SEITEN: tuple[Ziel, ...] = (
    Ziel("sitzungsgelder", "Sitzungsgelder", "session:allowances", "banknote", SITZUNGSGELD),
    Ziel("endgeraete", "Endgeräte", "session:devices", "tablet", ("manage_devices",)),
    Ziel("berichte", "Berichte", "session:reports", "chart-column", MEETINGS, ganzer_mandant=True),
    # Akten, Aktenplan und Übergabe an das DMS (Issue #154)
    Ziel("ablage", "Ablage", "session:ablage", "archive", ("view_papers", "view_meetings")),
    Ziel("audit", "Audit-Log", "session:audit_log", "shield-check", ("view_audit_log",)),
)
EINSTELLUNGEN = Ziel("einstellungen", "Einstellungen", "session:settings", "settings", EINSTELLUNGSRECHTE)
SUCHE = Ziel("suche", "Suche", "session:search", "search")

#: Reiter über den vorhandenen Listen; der erste ist die Startseite des Bereichs
REITER: dict[str, tuple[Ziel, ...]] = {
    "sitzungen": (
        Ziel("liste", "Alle Sitzungen", "session:meetings", rechte=MEETINGS),
        Ziel("kalender", "Kalender", "session:meeting_calendar", rechte=MEETINGS),
        # Die Jahresplanung (MeetingPlanView) verlangt das Recht, Sitzungen zu bearbeiten – nur dann der Reiter
        Ziel("jahresplanung", "Jahresplanung", "session:meeting_plan", rechte=("sitzung.planen",)),
        Ziel("archiv", "Archiv", "session:archive", rechte=MEETINGS),
    ),
    "vorlagen": (
        Ziel("alle", "Alle Vorlagen", "session:papers", rechte=("view_papers",)),
        Ziel("pruefen", "Zu prüfen", "session:papers_review", rechte=("approve_papers",)),
        Ziel("mitzeichnungen", "Meine Mitzeichnungen", "session:my_cosignatures", rechte=("vorlage.mitzeichnen",)),
    ),
    # Anträge aller Ämter und die der eigenen (Issue #1769)
    "antraege": (
        Ziel("antraege_alle", "Alle Anträge", "session:applications", rechte=("view_applications",)),
        Ziel("antraege_meine", "Meine Ämter", "session:applications_mine", rechte=("view_applications",)),
    ),
    # Berichte zu Sitzungen und Vorlagen und die Kennzahlen zu Anträgen (Issue #1769)
    "berichte": (
        Ziel("berichte_sitzungen", "Sitzungen und Vorlagen", "session:reports", rechte=MEETINGS, ganzer_mandant=True),
        Ziel(
            "berichte_antraege",
            "Anträge und Anfragen",
            "session:report_applications",
            rechte=("view_applications",),
            ganzer_mandant=True,
        ),
    ),
    "beschluesse": (
        Ziel("register", "Beschlussregister", "session:resolutions", rechte=("beschluss.sehen",)),
        Ziel("umlauf", "Umlaufbeschlüsse", "session:circulars", rechte=("umlauf.sehen",)),
    ),
}
#: Zahl am Reiter bzw. am Bereich: Name der Kontextvariable aus ``SessionMixin.get_context_data``
ZAEHLER: dict[str, str] = {
    "pruefen": "papers_review_count",
    "mitzeichnungen": "cosign_count",
    "antraege": "pending_applications_count",
}
#: Offene Anträge (Zahl an „Anträge“, wie auf dem Start gezählt)
OFFENE_ANTRAEGE: tuple[str, ...] = ("submitted", "received", "in_review")

#: Seiten mit fester Einordnung: Adressname → (Bereich, Reiter, eigene Brotkrume)
SEITEN: dict[str, tuple[str, str | None, str | None]] = {
    "dashboard": ("start", None, None),
    "dashboard_explicit": ("start", None, None),
    "search": ("suche", None, None),
    "meetings": ("sitzungen", "liste", None),
    "meeting_calendar": ("sitzungen", "kalender", None),
    "meeting_plan": ("sitzungen", "jahresplanung", None),
    "archive": ("sitzungen", "archiv", None),
    "papers": ("vorlagen", "alle", None),
    "papers_review": ("vorlagen", "pruefen", None),
    "my_cosignatures": ("vorlagen", "mitzeichnungen", None),
    "applications": ("antraege", "antraege_alle", None),
    "applications_mine": ("antraege", "antraege_meine", None),
    "resolutions": ("beschluesse", "register", None),
    "circulars": ("beschluesse", "umlauf", None),
    # Ein Umlaufbeschluss steht unter seinem Reiter: Beschlüsse › Umlaufbeschlüsse › Seite
    "circular_detail": ("beschluesse", "umlauf", None),
    "circular_create": ("beschluesse", "umlauf", None),
    "voting_capture": ("sitzungen", None, None),
    "allowances": ("sitzungsgelder", None, None),
    "allowances_monthly": ("sitzungsgelder", None, None),
    "allowance_year": ("sitzungsgelder", None, None),
    "devices": ("endgeraete", None, None),
    "reports": ("berichte", "berichte_sitzungen", None),
    "report_applications": ("berichte", "berichte_antraege", None),
    "audit_log": ("audit", None, None),
    "users": ("einstellungen", None, None),
    "terms": ("einstellungen", None, None),
    "privacy_notice": ("einstellungen", None, None),
    "full_export": ("einstellungen", None, None),
    # Veröffentlichung im Bürgerportal beenden: Unterseite der Einstellungen (Teil 2b)
    "portal_publication_end": ("einstellungen", None, None),
}

#: Übrige Seiten nach dem Anfang ihres Adressnamens (Reihenfolge zählt: längere Anfänge zuerst)
PRAEFIXE: tuple[tuple[str, str], ...] = (
    ("meeting", "sitzungen"),
    ("agenda", "sitzungen"),
    ("attendance", "sitzungen"),
    ("circular", "beschluesse"),
    ("resolution", "beschluesse"),
    ("paper", "vorlagen"),
    ("consultation", "vorlagen"),
    ("cosign", "vorlagen"),
    ("application", "antraege"),
    ("organization", "gremien"),
    ("membership", "gremien"),
    ("person", "personen"),
    ("allowance", "sitzungsgelder"),
    ("monthly", "sitzungsgelder"),
    ("device", "endgeraete"),
    ("ablage", "ablage"),
    ("settings", "einstellungen"),
    ("user", "einstellungen"),
    ("role", "einstellungen"),
    ("term", "einstellungen"),
    ("invitation", "einstellungen"),
    ("privacy", "einstellungen"),
    ("file", ""),
)


def einordnen(url_name: str) -> tuple[str | None, str | None, str | None]:
    """(Bereich, Reiter, eigene Brotkrume) einer Seite nach ihrem Adressnamen; unbekannt → (None, None, None)."""
    if url_name in SEITEN:
        return SEITEN[url_name]
    for praefix, bereich in PRAEFIXE:
        if url_name.startswith(praefix):
            return bereich or None, None, None
    return None, None, None


def raum_kuerzel(name: str) -> str:
    """Zwei Buchstaben für das Raumzeichen: Anfänge der ersten beiden Wörter, sonst die ersten zwei Buchstaben."""
    woerter: list[str] = _WORT.findall(name or "")
    if len(woerter) >= 2:
        return (woerter[0][0] + woerter[1][0]).upper()
    if woerter:
        return woerter[0][:2].upper()
    return "?"


def raum_farbe(tenant: Any) -> str:
    """Farbe des Mandanten für das Raumzeichen; nur gültige #rrggbb-Werte, sonst Indigo."""
    farbe = str(getattr(tenant, "primary_color", "") or "")
    return farbe if _HEX_FARBE.match(farbe) else STANDARD_FARBE


def _erlaubt(ziel: Ziel, rechte: Collection[str]) -> bool:
    """
    Steht der Eintrag in der Navigation? Mit dem Zugriff der Anfrage auch für ein Recht im Geltungsbereich (Issue #773),
    auf der Seite eines Objekts genauso wie auf jeder anderen; Auswertungen nur für ein Recht im ganzen Mandanten.
    """
    if not ziel.rechte:
        return True
    if not isinstance(rechte, Zugriff):
        return any(recht in rechte for recht in ziel.rechte)
    if ziel.ganzer_mandant:
        return any(rechte.mandantenweit(LEITRECHTE.get(recht, recht)) for recht in ziel.rechte)
    return not rechte.irgendwo_menge.isdisjoint(ziel.rechte)


def _url(ziel: Ziel, slug: str) -> str:
    try:
        return reverse(ziel.url_name, kwargs={"tenant_slug": slug})
    except NoReverseMatch:
        return ""


def _ist_seite(ziel: Ziel, url_name: str) -> bool:
    """True, wenn der Eintrag genau auf die geöffnete Seite zeigt."""
    seite = "dashboard" if url_name == "dashboard_explicit" else url_name
    return ziel.url_name == f"session:{seite}"


def _eintrag(ziel: Ziel, slug: str, aktiv: bool, url_name: str, zahl: int = 0) -> dict[str, Any]:
    current = ("page" if _ist_seite(ziel, url_name) else "true") if aktiv else ""
    return {
        "key": ziel.key,
        "label": ziel.label,
        "kurz": ziel.kurz or ziel.label,
        "icon": ziel.icon,
        "url": _url(ziel, slug),
        "aktiv": aktiv,
        "current": current,
        "zahl": zahl,
        "unterpunkte": [],
        "offen": False,
    }


def _zahlen(zaehler: dict[str, Any] | None) -> dict[str, int]:
    """Zahlen der Arbeitsvorräte (zu prüfende Vorlagen, offene Mitzeichnungen, offene Anträge) aus dem Seitenkontext."""
    werte = zaehler or {}
    return {key: int(werte.get(variable) or 0) for key, variable in ZAEHLER.items()}


def navigation(
    tenant: Any,
    rechte: Collection[str],
    url_name: str,
    *,
    raeume: Iterable[dict[str, str]] = (),
    leitstellen: Iterable[dict[str, str]] = (),
    zaehler: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Alles, was der Rahmen zum Zeichnen braucht: Bereiche der Seitenleiste und der Leiste unten, Reiter,
    Brotkrumen, Raumzeichen und Mandanten. Jeder Eintrag steht nur mit dem Recht seiner Seite da. ``raeume`` und ``leitstellen`` kommen aus dem Zwischenspeicher der Anmeldung (keine Abfrage).
    """
    slug = tenant.slug
    bereich, reiter_key, seite = einordnen(url_name)
    zahlen = _zahlen(zaehler)
    # Zahl am Bereich: an „Vorlagen“ die offene Arbeit beider Reiter, an „Anträge“ die offenen Anträge
    am_bereich = {"vorlagen": zahlen["pruefen"] + zahlen["mitzeichnungen"], "antraege": zahlen["antraege"]}

    bereiche: list[dict[str, Any]] = []
    for ziel in BEREICHE:
        erlaubt = next((z for z in (ziel, *AUSWEICHZIELE.get(ziel.key, ())) if _erlaubt(z, rechte)), None)
        if erlaubt is None:
            continue
        bereiche.append(_eintrag(erlaubt, slug, ziel.key == bereich, url_name, am_bereich.get(ziel.key, 0)))

    # Verwaltung: aufklappbar, offen auf ihren Seiten; nur, wenn mindestens eine Seite erlaubt ist
    unten: list[dict[str, Any]] = []
    for leitstelle in leitstellen:
        url = reverse("session:leitstelle", kwargs={"group_slug": leitstelle["slug"]})
        unten.append(
            {
                "key": f"leitstelle-{leitstelle['slug']}",
                "label": f"Leitstelle {leitstelle['name']}",
                "kurz": "Leitstelle",
                "icon": "radar",
                "url": url,
                "aktiv": False,
                "current": "",
                "zahl": 0,
                "unterpunkte": [],
                "offen": False,
            }
        )
    verwaltung = [_eintrag(z, slug, z.key == bereich, url_name) for z in VERWALTUNG_SEITEN if _erlaubt(z, rechte)]
    if verwaltung:
        gruppe = _eintrag(VERWALTUNG, slug, any(u["aktiv"] for u in verwaltung), url_name)
        gruppe["url"] = verwaltung[0]["url"]
        gruppe["current"] = "true" if gruppe["aktiv"] else ""
        gruppe["unterpunkte"] = verwaltung
        gruppe["offen"] = gruppe["aktiv"]
        unten.append(gruppe)
    if _erlaubt(EINSTELLUNGEN, rechte):
        unten.append(_eintrag(EINSTELLUNGEN, slug, bereich == "einstellungen", url_name))

    leiste_unten = [b for b in bereiche if b["key"] in LEISTE_UNTEN]
    mehr = [b for b in bereiche if b["key"] not in LEISTE_UNTEN]
    for eintrag in unten:
        mehr.extend(eintrag["unterpunkte"] or [eintrag])
    mehr_aktiv = any(m["aktiv"] for m in mehr)

    # Reiter nur auf den Listen selbst; Detailseiten tragen den Weg in den Brotkrumen
    reiter_ziele = [z for z in REITER.get(bereich or "", ()) if _erlaubt(z, rechte)]
    reiter_aktuell = next((z for z in reiter_ziele if _ist_seite(z, url_name)), None)
    reiter = (
        [_eintrag(z, slug, z is reiter_aktuell, url_name, zahlen.get(z.key, 0)) for z in reiter_ziele]
        if reiter_aktuell is not None and len(reiter_ziele) > 1
        else []
    )
    return {
        "bereich": bereich,
        "bereiche": bereiche,
        "unten": unten,
        "leiste_unten": leiste_unten,
        "mehr": mehr,
        "mehr_aktiv": mehr_aktiv,
        "reiter": reiter,
        "reiter_label": next((b["label"] for b in bereiche if b["aktiv"]), ""),
        "brotkrumen": brotkrumen(tenant, bereiche, unten, bereich, reiter_key, seite, url_name),
        "start_url": _url(BEREICHE[0], slug),
        "suche_url": _url(SUCHE, slug),
        "raum_kuerzel": raum_kuerzel(tenant.short_name or tenant.name),
        "raum_farbe": raum_farbe(tenant),
        "raeume": [
            {
                "name": raum["name"],
                "url": reverse("session:dashboard", kwargs={"tenant_slug": raum["slug"]}),
                "kuerzel": raum_kuerzel(raum["name"]),
                "aktuell": raum["slug"] == slug,
            }
            for raum in raeume
        ],
        "leitstellen": [eintrag for eintrag in unten if eintrag["key"].startswith("leitstelle-")],
    }


def leitstelle_navigation(
    group: Any,
    sieht_vorraete: bool,
    url_name: str,
    *,
    raeume: Iterable[dict[str, str]] = (),
    leitstellen: Iterable[dict[str, str]] = (),
) -> dict[str, Any]:
    """
    Navigation des Rahmens für die Leitstelle einer Mandantengruppe (Issue #317, Teil 2b): Bereiche „Übersicht“
    und – nur für die Gruppenrolle „Leitstelle“ (``sieht_vorraete``) – „Suche“, unten die übrigen Leitstellen. Die
    Kopfsuche sucht in allen Mandanten der Gruppe (nur mit Suchrecht), der Raum-Dialog wechselt in einen Mandanten des
    Kontos. Gleiche Form wie :func:`navigation`, damit derselbe Rahmen sie zeichnet; ``raum_name`` und ``raum_art``
    ersetzen dort Name und Art des Mandanten.
    """
    uebersicht_url = reverse("session:leitstelle", kwargs={"group_slug": group.slug})
    suche_url = reverse("session:leitstelle_search", kwargs={"group_slug": group.slug}) if sieht_vorraete else ""

    def eintrag(key: str, label: str, url: str, icon: str, aktiv: bool, kurz: str = "") -> dict[str, Any]:
        return {
            "key": key,
            "label": label,
            "kurz": kurz or label,
            "icon": icon,
            "url": url,
            "aktiv": aktiv,
            "current": "page" if aktiv else "",
            "zahl": 0,
            "unterpunkte": [],
            "offen": False,
        }

    bereiche = [eintrag("uebersicht", "Übersicht", uebersicht_url, "radar", url_name == "leitstelle")]
    if sieht_vorraete:
        bereiche.append(
            eintrag("suche", "Suche in allen Mandanten", suche_url, "search", url_name == "leitstelle_search", "Suche")
        )
    unten = [
        eintrag(
            f"leitstelle-{andere['slug']}",
            f"Leitstelle {andere['name']}",
            reverse("session:leitstelle", kwargs={"group_slug": andere["slug"]}),
            "radar",
            False,
            "Leitstelle",
        )
        for andere in leitstellen
        if andere["slug"] != group.slug
    ]
    krumen: list[dict[str, Any]] = [
        {"label": f"Leitstelle {group.name}", "url": uebersicht_url, "aktuell": url_name == "leitstelle"}
    ]
    if url_name == "leitstelle_search":
        krumen.append({"label": "Suche", "url": suche_url, "aktuell": True})
    return {
        "bereich": "leitstelle",
        "bereiche": bereiche,
        "unten": unten,
        "leiste_unten": bereiche,
        "mehr": list(unten),
        "mehr_aktiv": False,
        "reiter": [],
        "reiter_label": "",
        "brotkrumen": krumen,
        "start_url": uebersicht_url,
        "suche_url": suche_url,
        "suche_platzhalter": "Alle Mandanten der Gruppe …",
        "raum_name": f"Leitstelle {group.name}",
        "raum_art": "Leitstelle" if sieht_vorraete else "Leitstelle · Kennzahlen",
        "raum_kuerzel": raum_kuerzel(group.name),
        "raum_farbe": STANDARD_FARBE,
        "raeume": [
            {
                "name": raum["name"],
                "url": reverse("session:dashboard", kwargs={"tenant_slug": raum["slug"]}),
                "kuerzel": raum_kuerzel(raum["name"]),
                "aktuell": False,
            }
            for raum in raeume
        ],
        "leitstellen": unten,
    }


def brotkrumen(
    tenant: Any,
    bereiche: list[dict[str, Any]],
    unten: list[dict[str, Any]],
    bereich: str | None,
    reiter_key: str | None,
    seite: str | None,
    url_name: str,
) -> list[dict[str, Any]]:
    """
    Mandant › Bereich › Reiter › Seite; der letzte Eintrag ist die aktuelle Seite, sofern der Rahmen sie kennt. Sonst
    (Detail- und Formularseiten) ergänzt ``session/base_session.html`` den Seitentitel als letzte Krume. Die Seiten
    der Verwaltung stehen unter „Verwaltung“ (ohne eigene Seite, nur Text).
    """
    krumen: list[dict[str, Any]] = [{"label": tenant.name, "url": _url(BEREICHE[0], tenant.slug), "aktuell": False}]
    if bereich == "start":
        krumen[0]["aktuell"] = True
        return krumen
    alle = {e["key"]: e for e in bereiche}
    for eintrag in unten:
        alle[eintrag["key"]] = eintrag
        for unterpunkt in eintrag["unterpunkte"]:
            alle[unterpunkt["key"]] = {**unterpunkt, "gruppe": eintrag}
    if bereich == "suche":
        alle["suche"] = _eintrag(SUCHE, tenant.slug, True, url_name)
    ziel = alle.get(bereich or "")
    if ziel is None:
        return krumen
    if "gruppe" in ziel:
        krumen.append({"label": ziel["gruppe"]["label"], "url": "", "aktuell": False})
    reiter_ziele = REITER.get(ziel["key"], ())
    reiter = next((z for z in reiter_ziele if z.key == reiter_key), None)
    # Der erste Reiter ist die Startseite des Bereichs und bekommt keine eigene Krume
    if reiter is not None and reiter_ziele and reiter is reiter_ziele[0]:
        reiter = None
    auf_bereich = ziel["current"] == "page" and seite is None and reiter is None
    krumen.append({"label": ziel["label"], "url": ziel["url"], "aktuell": auf_bereich})
    if reiter is not None:
        krumen.append(
            {"label": reiter.label, "url": _url(reiter, tenant.slug), "aktuell": _ist_seite(reiter, url_name)}
        )
    if seite:
        krumen.append({"label": seite, "url": "", "aktuell": True})
    return krumen


def rahmen_kontext(view: Any, kontext: dict[str, Any]) -> dict[str, Any]:
    """
    Kontext des Rahmens für eine Seite des Sitzungsdienstes (aufgerufen aus ``SessionMixin.get_context_data``):
    ``session_rahmen`` mit der Navigation. Rechte, Mandanten, Leitstellen und Zahlen stammen aus dem schon berechneten
    Seitenkontext – keine weitere Abfrage.
    """
    tenant = kontext.get("session_tenant")
    if tenant is None:
        return {}
    match = getattr(getattr(view, "request", None), "resolver_match", None)
    url_name = match.url_name if match is not None and match.namespace == "session" else ""
    checker = kontext.get("permission_checker")
    rechte: Collection[str] = checker.permissions if checker is not None else set()
    rahmen = navigation(
        tenant,
        rechte,
        url_name or "",
        raeume=kontext.get("user_tenants") or (),
        leitstellen=kontext.get("user_leitstellen") or (),
        zaehler=kontext,
    )
    if rahmen["bereich"] == "einstellungen":
        # Reiter und Unterpunkte der Einstellungen (Teil 2b): session/neu/einstellungen/_reiter.html
        from .einstellungen import navigation as einstellungen_navigation

        rahmen["einstellungen"] = einstellungen_navigation(tenant, rechte, url_name or "")
    return {"session_rahmen": rahmen}
