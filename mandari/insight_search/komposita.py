# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Komposita der Ratsarbeit (Issue #940, Entscheidung S7): eigene, frei lizenzierbare Liste, mitgeliefert.

Zur Suchzeit (``search_ranking.parse``): Steht ein Wort der Liste in der Anfrage, kommen Lesarten mit geringerem Gewicht
dazu, die auch andere Schreibweisen finden. Sie bleiben auch mit der Abbildung 3, weil sie in die Gegenrichtung wirken
(„Rad weg“ findet „Radweg“, „Lärmschutz“ findet „Schutz vor Lärm“, „Radweg“ findet „Radwegenetz“).

Im Analyzer (Abbildung 3, ``insight_search.indices``): ``zerlegungsregeln`` bildet aus derselben Liste einen Filter,
der beim Indexieren zu jedem Kompositum der Liste (auch gebeugt, „Haushaltssatzungen“, „Spielplätze“) seine Teile an
derselben Stelle mitschreibt. „Satzung“ findet dann „Haushaltssatzung“, „Schule“ die „Grundschule“, „Lärm“ die
„Lärmschutzwand“. Bewusst nicht ``dictionary_decompounder``: Er sucht jeden Teil als Zeichenfolge in jedem Wort und
fände „rad“ in „gerade“ und „Paradies“, „weg“ in „Wegener“, „bau“ in „Bauer“. Die Regeln hier zerlegen nur Wörter der
Liste. Teile aus ``ALLGEMEINE_TEILE`` („Antrag“, „Plan“, „Rat“) schreibt sie nicht mit: Sonst fände „Rat“ jede
„Ratssitzung“.

Je Eintrag:

* ``wort``: das Kompositum in Grundform („radweg“).
* ``teile``: die Wörter, aus denen es besteht, ohne Fugenlaut („rad“, „weg“; „haushalt“, „satzung“ für
  „Haushaltssatzung“). Getrennt eingegeben („Rad weg“, „Haushalt Satzung“, „Rad-Weg“) sucht die Abfrage auch das
  Kompositum; das Kompositum selbst findet zusätzlich Titel, die beide Teile nennen („Schutz vor Lärm“).
* ``gleich``: gleichbedeutende Wörter oder Wendungen („fahrradweg“, „rad- und gehweg“; „b-plan“). Sie gelten in
  beide Richtungen, soweit sie ein einzelnes Wort sind.
* ``praefix``: Wörter, die mit dem Kompositum beginnen, zählen mit („Radwegenetz“, „Lärmschutzwand“). Aus bei
  Wörtern, deren Anfang auch anderes meint.

Aufgenommen wird nur, was in Vorlagen und Niederschriften häufig ist und dessen Teile eigenständige Wörter sind
(nicht „Mietspiegel“: „Miete“ und „Spiegel“ im selben Titel meinen selten den Mietspiegel). Keine Oberbegriffe als
``gleich`` („Kita“ ist nicht „Schule“, „Hallenbad“ nicht „Schwimmbad“).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cache
from typing import Final


@dataclass(frozen=True)
class Kompositum:
    """Ein Eintrag der Liste (alle Angaben klein geschrieben, mit Umlauten)."""

    wort: str
    teile: tuple[str, ...]
    gleich: tuple[str, ...] = ()
    praefix: bool = True


def _k(wort: str, teile: str, gleich: str = "", *, praefix: bool = True) -> Kompositum:
    """Kurzform für die Liste: Teile und Gleichbedeutungen durch „|“ getrennt."""
    return Kompositum(
        wort=wort,
        teile=tuple(teile.split("|")),
        gleich=tuple(g for g in gleich.split("|") if g),
        praefix=praefix,
    )


#: Die Liste. Neue Einträge: Teile ohne Fugenlaut, ``gleich`` nur echte Gleichbedeutungen.
KOMPOSITA: Final[tuple[Kompositum, ...]] = (
    # Verkehr
    _k("radweg", "rad|weg", "fahrradweg|rad- und gehweg|rad- und fußweg|geh- und radweg"),
    _k("fahrradweg", "fahrrad|weg", "radweg"),
    _k("radverkehr", "rad|verkehr", "fahrradverkehr"),
    _k("fahrradverkehr", "fahrrad|verkehr", "radverkehr"),
    _k("radschnellweg", "rad|schnellweg", "radschnellverbindung"),
    _k("fahrradstellplatz", "fahrrad|stellplatz", "fahrradabstellanlage|fahrradparkplatz"),
    _k("gehweg", "geh|weg", "bürgersteig|gehsteig"),
    _k("fußweg", "fuß|weg"),
    _k("schulweg", "schule|weg"),
    _k("kreisverkehr", "kreis|verkehr", "kreisel"),
    _k("parkplatz", "park|platz"),
    _k("parkhaus", "park|haus"),
    _k("bushaltestelle", "bus|haltestelle"),
    _k("straßenbahn", "straße|bahn", "tram"),
    _k("straßenbeleuchtung", "straße|beleuchtung"),
    _k("straßenreinigung", "straße|reinigung"),
    _k("straßenausbau", "straße|ausbau"),
    _k("verkehrsberuhigung", "verkehr|beruhigung"),
    _k("geschwindigkeitsbegrenzung", "geschwindigkeit|begrenzung", "tempolimit"),
    _k("lärmschutz", "lärm|schutz", "schallschutz"),
    _k("lärmschutzwand", "lärmschutz|wand", "schallschutzwand"),
    _k("ladesäule", "lade|säule", "ladestation"),
    _k("carsharing", "car|sharing"),
    _k("nahverkehrsplan", "nahverkehr|plan"),
    # Bauen, Planen, Umwelt
    _k("bebauungsplan", "bebauung|plan", "b-plan|bplan"),
    _k("flächennutzungsplan", "flächennutzung|plan", "fnp|f-plan"),
    _k("baugebiet", "bau|gebiet"),
    _k("baugenehmigung", "bau|genehmigung"),
    _k("bauantrag", "bau|antrag"),
    _k("denkmalschutz", "denkmal|schutz"),
    _k("städtebauförderung", "städtebau|förderung"),
    _k("stadtentwicklung", "stadt|entwicklung"),
    _k("innenstadt", "innen|stadt", "stadtzentrum"),
    _k("spielplatz", "spiel|platz", "kinderspielplatz"),
    _k("bolzplatz", "bolz|platz"),
    _k("sporthalle", "sport|halle", "turnhalle"),
    _k("turnhalle", "turn|halle", "sporthalle"),
    _k("sportplatz", "sport|platz"),
    _k("schwimmbad", "schwimm|bad"),
    _k("grünfläche", "grün|fläche", "grünanlage"),
    _k("baumfällung", "baum|fällung"),
    _k("baumschutzsatzung", "baumschutz|satzung"),
    _k("kleingarten", "klein|garten", "schrebergarten"),
    _k("photovoltaikanlage", "photovoltaik|anlage", "pv-anlage|solaranlage"),
    _k("solaranlage", "solar|anlage", "photovoltaikanlage|pv-anlage"),
    _k("windkraftanlage", "windkraft|anlage", "windenergieanlage|windrad"),
    _k("windenergieanlage", "windenergie|anlage", "windkraftanlage|windrad"),
    _k("wärmepumpe", "wärme|pumpe"),
    _k("fernwärme", "fern|wärme"),
    _k("wärmeplanung", "wärme|planung"),
    _k("klimaschutz", "klima|schutz"),
    _k("klimaschutzkonzept", "klimaschutz|konzept"),
    _k("hochwasserschutz", "hochwasser|schutz"),
    _k("trinkbrunnen", "trink|brunnen", "trinkwasserbrunnen"),
    _k("müllabfuhr", "müll|abfuhr", "abfallentsorgung|müllentsorgung"),
    _k("abfallentsorgung", "abfall|entsorgung", "müllabfuhr|müllentsorgung"),
    _k("glasfaserausbau", "glasfaser|ausbau"),
    _k("breitbandausbau", "breitband|ausbau"),
    # Soziales, Bildung, Wohnen
    _k("kindergarten", "kinder|garten", "kindertagesstätte"),
    _k("kindertagesstätte", "kinder|tagesstätte", "kita"),
    _k("grundschule", "grund|schule"),
    _k("gesamtschule", "gesamt|schule"),
    _k("ganztagsschule", "ganztag|schule"),
    _k("schulentwicklungsplan", "schulentwicklung|plan", "schulentwicklungsplanung"),
    _k("jugendzentrum", "jugend|zentrum", "jugendtreff|jugendhaus"),
    _k("jugendhilfe", "jugend|hilfe"),
    _k("seniorenheim", "senioren|heim", "altenheim"),
    _k("flüchtlingsunterkunft", "flüchtling|unterkunft", "geflüchtetenunterkunft"),
    _k("wohnungsbau", "wohnung|bau", "wohnbau"),
    _k("sozialwohnung", "sozial|wohnung", "sozialer wohnungsbau"),
    _k("bürgerbeteiligung", "bürger|beteiligung", "öffentlichkeitsbeteiligung"),
    _k("bürgerbüro", "bürger|büro", "bürgeramt"),
    _k("bürgerhaus", "bürger|haus"),
    _k("quartiersmanagement", "quartier|management"),
    # Haushalt und Finanzen
    _k("haushaltssatzung", "haushalt|satzung"),
    _k("haushaltsplan", "haushalt|plan"),
    _k("nachtragshaushalt", "nachtrag|haushalt"),
    _k("jahresabschluss", "jahr|abschluss"),
    _k("gewerbesteuer", "gewerbe|steuer"),
    _k("grundsteuer", "grund|steuer"),
    _k("hundesteuer", "hund|steuer"),
    _k("gebührensatzung", "gebühr|satzung"),
    _k("stellenplan", "stelle|plan"),
    _k("wirtschaftsförderung", "wirtschaft|förderung"),
    _k("gewerbegebiet", "gewerbe|gebiet"),
    # Gremien und Verfahren
    _k("ratssitzung", "rat|sitzung"),
    _k("ausschusssitzung", "ausschuss|sitzung"),
    _k("tagesordnungspunkt", "tagesordnung|punkt", "top"),
    _k("sitzungsprotokoll", "sitzung|protokoll", "niederschrift"),
    _k("beschlussvorlage", "beschluss|vorlage"),
    _k("änderungsantrag", "änderung|antrag"),
    _k("dringlichkeitsantrag", "dringlichkeit|antrag"),
    _k("bürgerantrag", "bürger|antrag", "einwohnerantrag"),
    _k("einwohnerfragestunde", "einwohner|fragestunde", "bürgerfragestunde"),
    _k("bürgerfragestunde", "bürger|fragestunde", "einwohnerfragestunde"),
    _k("bezirksvertretung", "bezirk|vertretung"),
    _k("ortsbeirat", "ort|beirat"),
    # Sicherheit, Ordnung, Wirtschaft
    _k("feuerwehrbedarfsplan", "feuerwehr|bedarfsplan"),
    _k("feuerwache", "feuer|wache", "feuerwehrhaus|feuerwehrgerätehaus"),
    _k("rettungswache", "rettung|wache"),
    _k("videoüberwachung", "video|überwachung"),
    _k("wochenmarkt", "woche|markt"),
    _k("weihnachtsmarkt", "weihnacht|markt"),
)

#: Fugenlaute zwischen den Teilen („Haushalt-s-satzung“, „Straße-n-bahn“, „Jahr-es-abschluss“)
FUGEN: Final = ("", "s", "es", "n", "en", "e", "er")
#: Endungen, unter denen ein Wort der Anfrage noch das Kompositum meint („Radwege“, „Spielplätze“)
_ENDUNGEN: Final = ("en", "es", "er", "e", "n", "s")
#: Teile, die allein in fast jedem Titel stehen können: Ein Titel mit „Bau“ und „Antrag“ meint selten den Bauantrag
#: („Antrag der Fraktion: Bau eines Radwegs“). Einträge mit einem solchen Teil bekommen keine Lesart „Titel mit allen
#: Teilen“, nur die zusammengeschriebene Form, den Wortanfang und die Gleichbedeutungen.
ALLGEMEINE_TEILE: Final = frozenset(
    {
        "antrag",
        "ausschuss",
        "bau",
        "beschluss",
        "bezirk",
        "bürger",
        "dringlichkeit",
        "einwohner",
        "fern",
        "gesamt",
        "grund",
        "haus",
        "innen",
        "jahr",
        "klein",
        "kreis",
        "nachtrag",
        "ort",
        "park",
        "plan",
        "platz",
        "punkt",
        "rat",
        "sitzung",
        "stadt",
        "stelle",
        "vorlage",
        "woche",
        "änderung",
    }
)
#: Kürzer als so viele Buchstaben gilt ein Kompositum nicht als Wortanfang (``praefix``)
MIN_PRAEFIX: Final = 6
_FALTEN: Final = str.maketrans({"ä": "a", "ö": "o", "ü": "u", "ß": "ss"})
_NICHT_BUCHSTABE: Final = re.compile(r"[^a-z0-9]+")


def falte(wort: str) -> str:
    """Vergleichsform: klein, Umlaute ohne Punkte, „ß“ als „ss“, ohne Bindestriche („Lärm-Schutz“ → „larmschutz“)."""
    return _NICHT_BUCHSTABE.sub("", wort.lower().translate(_FALTEN))


@cache
def _nach_wort() -> dict[str, Kompositum]:
    return {falte(k.wort): k for k in KOMPOSITA}


@cache
def _nach_teilen() -> dict[tuple[str, ...], Kompositum]:
    """Teile mit allen Fugenlauten am ersten Teil („haushalt satzung“ und „haushalts satzung“)."""
    tabelle: dict[tuple[str, ...], Kompositum] = {}
    for k in KOMPOSITA:
        erster, *rest = (falte(teil) for teil in k.teile)
        for fuge in FUGEN:
            tabelle.setdefault((erster + fuge, *rest), k)
    return tabelle


@cache
def gleichbedeutungen() -> dict[str, tuple[str, ...]]:
    """Gleichbedeutende Lesarten je Wort (Vergleichsform), in beide Richtungen, soweit ein einzelnes Wort."""
    tabelle: dict[str, list[str]] = {}
    for k in KOMPOSITA:
        for g in k.gleich:
            tabelle.setdefault(falte(k.wort), []).append(g)
            if " " not in g:
                tabelle.setdefault(falte(g), []).append(k.wort)
    return {wort: tuple(dict.fromkeys(liste)) for wort, liste in tabelle.items()}


def zum_wort(wort: str) -> Kompositum | None:
    """Eintrag zu einem Wort der Anfrage, auch gebeugt („Radwege“, „Spielplätze“, „Haushaltssatzungen“)."""
    gefaltet = falte(wort)
    tabelle = _nach_wort()
    if gefaltet in tabelle:
        return tabelle[gefaltet]
    for endung in _ENDUNGEN:
        if gefaltet.endswith(endung) and gefaltet[: -len(endung)] in tabelle:
            return tabelle[gefaltet[: -len(endung)]]
    return None


def zu_teilen(woerter: list[str] | tuple[str, ...]) -> Kompositum | None:
    """Eintrag, dessen Teile genau diese Wörter sind („Rad weg“, „Haushalts Satzung“, „rad-weg“)."""
    gefaltet = tuple(falte(w) for w in woerter)
    if len(gefaltet) < 2 or not all(gefaltet):
        return None
    treffer = _nach_teilen().get(gefaltet)
    if treffer is None and gefaltet[-1]:
        # Letzter Teil gebeugt („Rad wege“)
        for endung in _ENDUNGEN:
            if gefaltet[-1].endswith(endung):
                treffer = _nach_teilen().get((*gefaltet[:-1], gefaltet[-1][: -len(endung)]))
                if treffer is not None:
                    break
    return treffer


def mit_titelteilen(k: Kompositum) -> bool:
    """Zählen Titel, die alle Teile nennen („Rad- und Fußweg“ für „Radweg“)? Nicht bei allgemeinen Teilen."""
    allgemein = {falte(teil) for teil in ALLGEMEINE_TEILE}
    return not any(falte(teil) in allgemein for teil in k.teile)


def mit_praefix(k: Kompositum) -> bool:
    """Zählen Wörter, die mit dem Kompositum beginnen?"""
    return k.praefix and len(falte(k.wort)) >= MIN_PRAEFIX


# --- Zerlegung im Analyzer (Abbildung 3) --------------------------------------------------------------------------

#: Endungen, unter denen ein Kompositum im Text steht („Radwege“, „Radwegen“, „Radwegs“, „Haushaltssatzungen“)
FLEXION: Final = ("", "e", "en", "er", "ern", "es", "n", "s")
#: Endungen nach einem Umlaut im letzten Teil („Spielplätze“, „Bürgerhäuser“, „Kleingärten“)
FLEXION_UMLAUT: Final = ("", "e", "en", "er", "ern")
_UMLAUTE: Final = {"au": "äu", "a": "ä", "o": "ö", "u": "ü"}
_UMLAUTBAR: Final = re.compile(r"au|[aou]")


def _mit_umlaut(wort: str, letzter_teil: str) -> str | None:
    """Das Kompositum mit Umlaut im letzten Teil („spielplatz“ → „spielplätz“, „bürgerhaus“ → „bürgerhäus“)."""
    if not wort.endswith(letzter_teil):
        return None
    treffer = list(_UMLAUTBAR.finditer(letzter_teil))
    if not treffer:
        return None
    letzter = treffer[-1]
    anfang = len(wort) - len(letzter_teil) + letzter.start()
    return wort[:anfang] + _UMLAUTE[letzter.group()] + wort[anfang + len(letzter.group()) :]


def flexionsformen(k: Kompositum) -> tuple[str, ...]:
    """Formen eines Kompositums im Text, klein geschrieben, mit „ss“ statt „ß“ als weitere Schreibweise."""
    formen = [k.wort + endung for endung in FLEXION]
    umlaut = _mit_umlaut(k.wort, k.teile[-1])
    if umlaut is not None:
        formen += [umlaut + endung for endung in FLEXION_UMLAUT]
    formen += [form.replace("ß", "ss") for form in formen if "ß" in form]
    return tuple(dict.fromkeys(formen))


def index_teile(k: Kompositum) -> tuple[str, ...]:
    """
    Teile, die der Analyzer zum Kompositum mitschreibt: ohne ``ALLGEMEINE_TEILE``, zusammengesetzte Teile der Liste
    mit ihren eigenen Teilen („Lärmschutzwand“ → „Lärmschutz“, „Wand“, „Lärm“, „Schutz“).
    """
    allgemein = {falte(teil) for teil in ALLGEMEINE_TEILE}
    teile: list[str] = []
    offen = list(k.teile)
    gesehen = {falte(k.wort)}
    while offen:
        teil = offen.pop(0)
        gefaltet = falte(teil)
        if gefaltet in gesehen:
            continue
        gesehen.add(gefaltet)
        if gefaltet not in allgemein:
            teile.append(teil)
        unter = _nach_wort().get(gefaltet)
        if unter is not None:
            offen += list(unter.teile)
    return tuple(teile)


@cache
def zerlegungsregeln() -> tuple[str, ...]:
    """
    Regeln für den Filter ``komposita_zerlegung`` (Typ ``synonym``, nur beim Indexieren): „radweg, radwege, … =>
    radweg, rad, weg“. Jede Form des Kompositums wird zur Grundform und den Teilen an derselben Stelle; der Stemmer
    danach macht aus allen dieselben Stämme. Einträge ohne eigenständige Teile (nur ``ALLGEMEINE_TEILE``) fehlen.
    """
    regeln: list[str] = []
    for k in KOMPOSITA:
        teile = index_teile(k)
        if not teile:
            continue
        ziel = dict.fromkeys([k.wort, *teile])
        regeln.append(f"{', '.join(flexionsformen(k))} => {', '.join(ziel)}")
    return tuple(regeln)
