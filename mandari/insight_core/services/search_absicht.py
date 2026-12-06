# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Absicht der Eingabe erkennen (Issue #940): Gremium, Art, Jahr und Stadtteil – sichtbar und einzeln abwählbar.

Eine feste Regel über die eigenen Daten der Kommune, kein Sprachmodell und kein externer Dienst. Was sie erkennt,
nennt die Suchseite über der Liste („Aus Ihrer Eingabe erkannt“), jeweils mit einem Link, der es wieder abwählt
(Parameter ``ohne``; „Nur Wortsuche“, ``ort=aus``, schaltet auch den Stadtteil ab). Nichts fällt still weg:

* **Gremium** („Radweg Bauausschuss“): genauer Name oder Kurzname eines öffentlichen Gremiums der Kommune mit
  Sitzungen; ein Name aus einem Wort nur, wenn er nach Gremium aussieht („Bauausschuss“, „HFWA“, nicht „Umwelt“).
  Filter auf die Beratung in diesem Gremium; die Wörter des Namens entfallen in der Wortsuche.
* **Art** („Anträge Radweg“, „Anfrage“, „Niederschrift“): Filter „Art“ wie in der Filterspalte; das Wort entfällt.
* **Jahr** („Radweg 2024“): Vorgänge und Sitzungen aus diesem Jahr stehen weiter oben. Kein Filter: „Haushalt 2025“
  meint meist den Haushalt, der 2024 beschlossen wurde. Die Jahreszahl bleibt ein Suchwort.
* **Stadtteil** („Spielplatz Hiltrup“): Ortsteile aus dem Kommunenverzeichnis und die Bezirke der Bezirksvertretungen,
  Ortsbeiräte usw. Treffer, die den Stadtteil im Titel nennen oder in seiner Bezirksvertretung beraten wurden, stehen
  weiter oben. Kein Filter; der Name bleibt ein Suchwort.

Filter wirken nur, wenn danach noch ein Suchwort übrig bleibt („Bezirksvertretung Mitte“ allein bleibt eine Wortsuche
und findet das Gremium selbst), und die Suchseite nimmt sie zurück, wenn unter den Treffern kein Vorgang dieses
Gremiums bzw. dieser Art ist. Wer selbst ein Gremium gewählt hat, bekommt dafür keine Erkennung; wer selbst eine Art
gewählt hat, auch nicht, aber Wörter genau dieser Art („Anträge“ bei gewählter Art „Antrag“) entfallen in der
Wortsuche, weil der Filter sie schon abdeckt. Jahr und Stadtteil ordnen nur nach Relevanz (nicht bei „Neueste“).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from typing import TYPE_CHECKING, Any, Final

from insight_search.komposita import falte

from .search_filters import ERKENNUNGEN

if TYPE_CHECKING:
    from insight_core.models import OParlBody

    from .search_filters import SearchQuery
    from .search_ranking import RelationBoost

__all__ = [
    "ERKENNUNGEN",
    "Absicht",
    "Anwendung",
    "Erkannt",
    "Stadtteil",
    "anwenden",
    "daten_der_kommune",
    "erkennen",
    "hat_artwort",
    "stadtteile_aus",
]

#: Wörter einer Art (Vergleichsform, ohne Endung) → Art wie in der Filterspalte (``normalize_paper_type``). Bewusst ohne
#: „Vorlage“ und „Bericht“: Beide stehen oft für jede Art von Vorgang.
ART_WOERTER: Final[Mapping[str, str]] = {
    "antrag": "Antrag",
    "antrage": "Antrag",
    "anfrage": "Anfrage",
    "niederschrift": "Niederschrift",
    "mitteilung": "Mitteilung",
    "stellungnahme": "Stellungnahme",
    "beschlussvorlage": "Vorlage",
    "einwohnerfrage": "Einwohnerfrage",
    "einwohneranfrage": "Einwohnerfrage",
    "anregung": "Anregung",
    "burgerantrag": "Bürgerantrag",
    "burgerantrage": "Bürgerantrag",
}
_ENDUNGEN: Final = ("en", "n", "e", "s")
#: Wörter, die allein keine Suche tragen (nach Abzug erkannter Filter)
FUELLWOERTER: Final = frozenset(
    falte(w)
    for w in (
        "in",
        "im",
        "am",
        "an",
        "der",
        "die",
        "das",
        "des",
        "dem",
        "den",
        "zum",
        "zur",
        "für",
        "von",
        "vom",
        "und",
        "oder",
        "mit",
        "zu",
        "bei",
        "auf",
        "aus",
        "nach",
        "über",
        "alle",
    )
)
#: Gremien, die für einen Stadtteil stehen: Präfix → der Rest des Namens ist der Stadtteil
BEZIRKSGREMIEN: Final = re.compile(
    r"^(?:bezirksvertretung|bezirksausschuss|bezirksbeirat|stadtbezirksrat|bezirksrat|ortsbeirat|ortschaftsrat|"
    r"ortsrat|stadtteilbeirat|ortsbezirk)\s+(?P<ort>.+)$",
    re.IGNORECASE,
)
#: Endungen, an denen ein Name aus einem Wort als Gremium zu erkennen ist
_GREMIUMSWOERTER: Final = (
    "ausschuss",
    "rat",
    "beirat",
    "vertretung",
    "kommission",
    "konferenz",
    "versammlung",
    "kreistag",
    "bezirkstag",
)
_KUERZEL: Final = re.compile(r"\d|[A-ZÄÖÜ]{2}")
MIN_NAME: Final = 4
MAX_SPANNE: Final = 10
ERSTES_JAHR: Final = 1990
_JAHR: Final = re.compile(r"^(?:19|20)\d\d$")


@dataclass(frozen=True)
class Erkannt:
    """Eine erkannte Angabe: Art der Erkennung, Wert (Name, Art, Jahr), Stellen der Wörter, Filter oder Gewichtung."""

    art: str
    wert: str
    stellen: tuple[int, ...]
    filter: bool


@dataclass(frozen=True)
class Stadtteil:
    """Stadtteil mit den Namen seiner Bezirksgremien (für die Gewichtung über die Beratung)."""

    name: str
    gremien: tuple[str, ...] = ()


@dataclass
class Absicht:
    """Wörter der Eingabe und was daraus erkannt ist."""

    woerter: list[str]
    erkannt: list[Erkannt] = field(default_factory=list)

    def get(self, art: str) -> Erkannt | None:
        return next((e for e in self.erkannt if e.art == art), None)

    @property
    def filter(self) -> list[Erkannt]:
        return [e for e in self.erkannt if e.filter]

    def text(self) -> str:
        """Die Eingabe ohne die Wörter erkannter Filter (Gremium, Art)."""
        belegt = {stelle for e in self.filter for stelle in e.stellen}
        return " ".join(w for stelle, w in enumerate(self.woerter) if stelle not in belegt)


def _grundform(gefaltet: str, tabelle: Mapping[str, str]) -> str | None:
    if gefaltet in tabelle:
        return tabelle[gefaltet]
    for endung in _ENDUNGEN:
        if gefaltet.endswith(endung) and gefaltet[: -len(endung)] in tabelle:
            return tabelle[gefaltet[: -len(endung)]]
    return None


def _spannen(woerter: list[str], frei: set[int], laenge: int) -> Iterable[tuple[int, ...]]:
    """Zusammenhängende freie Stellen, längste zuerst."""
    for groesse in range(min(laenge, len(woerter)), 0, -1):
        for anfang in range(len(woerter) - groesse + 1):
            stellen = tuple(range(anfang, anfang + groesse))
            if all(s in frei for s in stellen):
                yield stellen


def _finde(
    woerter: list[str], gefaltet: list[str], frei: set[int], namen: Mapping[str, Any]
) -> tuple[tuple[int, ...], Any] | None:
    for stellen in _spannen(woerter, frei, MAX_SPANNE):
        schluessel = "".join(gefaltet[s] for s in stellen)
        if len(schluessel) >= MIN_NAME and schluessel in namen:
            return stellen, namen[schluessel]
    return None


def _namenswoerter(name: str) -> set[str]:
    """Wörter des Namens der Kommune („Wissenschaftsstadt Darmstadt“ → wissenschaftsstadt, darmstadt)."""
    return {falte(teil) for teil in re.split(r"[\s/-]+", name) if falte(teil)}


def hat_artwort(eingabe: str) -> bool:
    """Enthält die Eingabe ein Wort einer Art („Anträge“)?"""
    return any(_grundform(falte(wort), ART_WOERTER) is not None for wort in eingabe.split())


def _wie_gremium(name: str) -> bool:
    """Ein Name aus einem Wort zählt nur, wenn er nach Gremium aussieht; sonst schluckte „Umwelt“ ein Suchwort."""
    if len(name.split()) > 1 or _KUERZEL.search(name):
        return True
    return falte(name).endswith(_GREMIUMSWOERTER)


def _hat_suchwort(absicht: Absicht, gefaltet: list[str]) -> bool:
    belegt = {stelle for e in absicht.filter for stelle in e.stellen}
    return any(w and w not in FUELLWOERTER for s, w in enumerate(gefaltet) if s not in belegt)


def erkennen(
    eingabe: str,
    *,
    heute: date,
    gremien: Iterable[tuple[str, str]] = (),
    stadtteile: Iterable[Stadtteil] = (),
    ohne: Collection[str] = (),
    mit_ort: bool = True,
    art_gewaehlt: bool = False,
    arten_gewaehlt: Collection[str] = (),
    gremium_gewaehlt: bool = False,
    eigener_name: str = "",
) -> Absicht:
    """
    Erkennt Gremium, Art, Jahr und Stadtteil in der Eingabe (reine Funktion, ohne Datenbank).

    Args:
        gremien: (Name, Kurzname) der Gremien der Kommune; gefiltert wird immer mit dem Namen
        stadtteile: Stadtteile der Kommune
        ohne: abgewählte Erkennungen (``ERKENNUNGEN``)
        mit_ort: Stadtteil erkennen (``ort=aus`` schaltet ab)
        art_gewaehlt, gremium_gewaehlt: Filter schon selbst gewählt, dann keine Erkennung dafür
        arten_gewaehlt: selbst gewählte Arten; Wörter genau dieser Arten entfallen (``artwort``, ohne Hinweis)
        eigener_name: Name der Kommune; ein Ortsteil mit einem Wort daraus als Namen zählt nicht („Münster“)
    """
    woerter = eingabe.split()
    gefaltet = [falte(w) for w in woerter]
    absicht = Absicht(woerter=woerter)
    frei = {s for s, w in enumerate(gefaltet) if w}

    if "gremium" not in ohne and not gremium_gewaehlt:
        namen: dict[str, str] = {}
        for name, kurz in gremien:
            for variante in (name, kurz):
                if variante and name and _wie_gremium(variante):
                    namen.setdefault(falte(variante), name)
        gefunden = _finde(woerter, gefaltet, frei, namen)
        if gefunden is not None:
            stellen, name = gefunden
            absicht.erkannt.append(Erkannt("gremium", name, stellen, filter=True))
            frei -= set(stellen)

    if "art" not in ohne and not art_gewaehlt:
        for stelle in sorted(frei):
            art = _grundform(gefaltet[stelle], ART_WOERTER)
            if art is not None:
                absicht.erkannt.append(Erkannt("art", art, (stelle,), filter=True))
                frei.discard(stelle)
                break
    elif "art" not in ohne:
        # Selbst gewählte Art: „Anträge“ bei gewählter Art „Antrag“ deckt der Filter ab, das Wort entfällt
        for stelle in sorted(frei):
            art = _grundform(gefaltet[stelle], ART_WOERTER)
            if art is not None and art in arten_gewaehlt:
                absicht.erkannt.append(Erkannt("artwort", art, (stelle,), filter=True))
                frei.discard(stelle)

    # Filter nur, wenn danach noch gesucht wird; sonst der zuletzt erkannte zuerst zurück
    while absicht.filter and not _hat_suchwort(absicht, gefaltet):
        zurueck = absicht.filter[-1]
        absicht.erkannt.remove(zurueck)
        frei |= set(zurueck.stellen)

    if "jahr" not in ohne:
        for stelle in sorted(frei):
            if _JAHR.match(woerter[stelle]) and ERSTES_JAHR <= int(woerter[stelle]) <= heute.year:
                absicht.erkannt.append(Erkannt("jahr", woerter[stelle], (stelle,), filter=False))
                break

    if mit_ort and "stadtteil" not in ohne:
        eigen = _namenswoerter(eigener_name)
        orte = {falte(t.name): t for t in stadtteile if falte(t.name) and falte(t.name) not in eigen}
        gefunden = _finde(woerter, gefaltet, frei, orte)
        if gefunden is not None:
            stellen, stadtteil = gefunden
            absicht.erkannt.append(Erkannt("stadtteil", stadtteil.name, stellen, filter=False))
    return absicht


# --- Daten der Kommune ---------------------------------------------------------------------------------

#: So lange gelten Gremien und Stadtteile einer Kommune als bekannt (Sekunden)
CACHE_SEKUNDEN: Final = 3600


def stadtteile_aus(ortsteile: Iterable[str], gremien: Iterable[str], eigener_name: str = "") -> list[Stadtteil]:
    """Stadtteile aus den Ortsteilen des Verzeichnisses und den Namen der Bezirksgremien.

    „Bezirksvertretung Hiltrup“ ergibt „Hiltrup“, „Ortsbeirat Darmstadt-Arheilgen“ auch „Arheilgen“ (ohne den Namen
    der Kommune davor).
    """
    eigen = _namenswoerter(eigener_name)
    je_ort: dict[str, tuple[str, list[str]]] = {}

    def dazu(name: str, gremium: str = "") -> None:
        name = " ".join(name.split())
        schluessel = falte(name)
        if len(schluessel) < MIN_NAME or schluessel in eigen:
            return
        eintrag = je_ort.setdefault(schluessel, (name, []))
        if gremium and gremium not in eintrag[1]:
            eintrag[1].append(gremium)

    for ortsteil in ortsteile:
        dazu(ortsteil)
    for gremium in gremien:
        treffer = BEZIRKSGREMIEN.match(" ".join(gremium.split()))
        if treffer is None:
            continue
        ort = treffer.group("ort").strip()
        dazu(ort, gremium)
        if "-" in ort and falte(ort.split("-", 1)[0]) in eigen:
            dazu(ort.split("-", 1)[1], gremium)
    return [Stadtteil(name, tuple(gremien_)) for name, gremien_ in je_ort.values()]


def daten_der_kommune(body: OParlBody) -> tuple[list[tuple[str, str]], list[Stadtteil]]:
    """Gremien mit Sitzungen (Name, Kurzname) und Stadtteile einer Kommune; eine Stunde zwischengespeichert."""
    from django.core.cache import cache

    def laden() -> tuple[list[tuple[str, str]], list[Stadtteil]]:
        from django.db.models import Q

        from hub.ris import selectors as ris
        from insight_core.models import Municipality, MunicipalityTerm

        gremien = [
            (str(name), str(kurz or ""))
            for name, kurz in ris.public_organizations_with_meetings([body]).values_list("name", "short_name")
            if name
        ]
        bedingung = Q(key=body.rgs) if body.rgs else Q(pk__in=[])
        if body.ags:
            bedingung |= Q(ags=body.ags, is_association=False)
        ortsteile = list(
            MunicipalityTerm.objects.filter(
                municipality__in=Municipality.objects.filter(bedingung), kind=MunicipalityTerm.Kind.DISTRICT_PART
            )
            .values_list("label", flat=True)
            .distinct()
        )
        eigen = body.get_display_name()
        return gremien, stadtteile_aus(ortsteile, (name for name, _kurz in gremien), eigen)

    daten: tuple[list[tuple[str, str]], list[Stadtteil]] | None = cache.get_or_set(
        f"suche:absicht:{body.pk}", laden, CACHE_SEKUNDEN
    )
    return daten if daten is not None else laden()


# --- Anwenden auf der Suchseite ------------------------------------------------------------------------

#: Faktoren der Gewichtung (wie der Bezug in Work: nur die Reihenfolge, nie die Treffermenge)
JAHR_FAKTOR: Final = 1.5
ORT_FAKTOR: Final = 1.5


@dataclass
class Anwendung:
    """Was die Suchseite aus der Erkennung macht: wirksame Parameter, Gewichtung und die Hinweise über der Liste."""

    params: SearchQuery
    gewichtung: RelationBoost | None
    hinweise: list[dict[str, str]]
    art: str = ""
    gremium: str = ""

    @property
    def filtert(self) -> bool:
        return bool(self.art or self.gremium)


def anwenden(params: SearchQuery, body: OParlBody, heute: date, *, ausser: Collection[str] = ()) -> Anwendung | None:
    """Erkennung auf die Parameter der Suchseite anwenden (``None``: nichts erkannt).

    Die wirksamen Parameter tragen die Eingabe ohne die Wörter erkannter Filter und die Filter selbst; die Adressen
    der Hinweise bauen auf den Parametern der Anfrage auf und wählen genau eine Erkennung ab. ``ausser`` schaltet
    Erkennungen ab, ohne dass die Adressen es weitertragen (die Suchseite: erkannte Art, die unter den Treffern nicht
    vorkommt). Art nur auf Reitern mit Vorgängen, Gremium nicht bei Personen und Gremien, Jahr und Stadtteil nur bei
    Sortierung nach Relevanz: Sonst wirkten sie nicht und nähmen der Wortsuche nur Wörter.
    """
    from hub.ris.vorlagennummer import sieht_wie_nummer_aus

    from .search_ranking import RelationBoost

    if not params.query or sieht_wie_nummer_aus(params.query):
        return None
    ausser = list(ausser)
    if params.result_type not in ("", "papers", "files"):
        ausser.append("art")
    if params.result_type in ("persons", "organizations"):
        ausser.append("gremium")
    if params.sort != "relevance":
        ausser += ["jahr", "stadtteil"]
    gremien, stadtteile = daten_der_kommune(body)
    absicht = erkennen(
        params.query,
        heute=heute,
        gremien=gremien,
        stadtteile=stadtteile,
        ohne=[*params.ohne, *ausser],
        mit_ort=params.ort,
        art_gewaehlt=bool(params.paper_types or params.paper_type),
        arten_gewaehlt=params.paper_types,
        gremium_gewaehlt=bool(params.committee),
        eigener_name=body.get_display_name(),
    )
    if not absicht.erkannt:
        return None
    wirksam = replace(params, query=absicht.text())
    hinweise: list[dict[str, str]] = []
    gremium, art = absicht.get("gremium"), absicht.get("art")
    jahr, ort = absicht.get("jahr"), absicht.get("stadtteil")

    def ohne(art_: str) -> str:
        return params.url(ohne=[*params.ohne, art_])

    if gremium is not None:
        wirksam.committee = gremium.wert
        hinweise.append({"label": f"Gremium: {gremium.wert}", "url": ohne("gremium"), "aktion": "entfernen"})
    if art is not None:
        wirksam.paper_types = [art.wert]
        hinweise.append({"label": f"Art: {art.wert}", "url": ohne("art"), "aktion": "entfernen"})
    if jahr is not None:
        hinweise.append({"label": f"Jahr {jahr.wert} zuerst", "url": ohne("jahr"), "aktion": "nicht vorziehen"})
    if ort is not None:
        hinweise.append(
            {"label": f"Stadtteil {ort.wert} zuerst", "url": ohne("stadtteil"), "aktion": "nicht vorziehen"}
        )
    gewichtung = None
    if jahr is not None or ort is not None:
        bezirk = next((t for t in stadtteile if ort is not None and t.name == ort.wert), None)
        gewichtung = RelationBoost(
            year=int(jahr.wert) if jahr is not None else None,
            year_factor=JAHR_FAKTOR if jahr is not None else 1.0,
            place_names=(ort.wert,) if ort is not None else (),
            place_committees=bezirk.gremien if bezirk is not None else (),
            place_factor=ORT_FAKTOR if ort is not None else 1.0,
        )
    return Anwendung(
        params=wirksam,
        gewichtung=gewichtung,
        hinweise=hinweise,
        art=art.wert if art is not None else "",
        gremium=gremium.wert if gremium is not None else "",
    )
