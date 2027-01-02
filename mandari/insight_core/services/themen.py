# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Themen der Vorgänge im Bürgerportal (Issue #2032): „Kita und Schule“, „Rad- und Fußverkehr“ …

Feste Regeln am Titel, kein Sprachmodell: ``finde`` nennt höchstens drei Themen mit den Wörtern, die dafür sprechen.
Sie stehen als Begründung am Vorgang. Seiten je Thema: ``services/themenseiten.py``.

Ein Thema (``THEMEN``) hat drei Muster, alle ohne Unterscheidung der Groß- und Kleinschreibung:

- ``wort``: Anfänge einzelner Wörter („schwimm“), mit ``*`` davor auch mitten im Wort („*radweg“), mit ``$`` dahinter
  das ganze Wort.
- ``nicht``: Zeichenfolgen, mit denen ein Wort doch nicht zählt („Schulden“, „Jugendhilfeausschuss“).
- ``wendung``: Wendungen aus mehreren Wörtern, gesucht im ganzen Titel („Tempo 30“).

Nicht zählen Straßennamen („Schulstraße“), Namen von Gremien, Ämtern und Fraktionen („Ausschuss für Umwelt“) und
Formalien („Umbesetzung im Schulausschuss“).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Final

#: So viele Themen nennt ein Vorgang höchstens
HOECHSTENS: Final = 3


@dataclass(frozen=True)
class Thema:
    """Ein Thema mit den Mustern, an denen es erkannt wird; ``satz`` sagt, was dazugehört."""

    slug: str
    name: str
    satz: str
    wort: re.Pattern[str]
    nicht: re.Pattern[str] | None
    wendung: re.Pattern[str] | None


def _thema(slug: str, name: str, satz: str, *, wort: str, nicht: str = "", wendung: str = "") -> Thema:
    anfaenge = "|".join(teil.replace("*", ".*") for teil in wort.split())
    return Thema(
        slug=slug,
        name=name,
        satz=satz,
        wort=re.compile(f"(?:{anfaenge})", re.IGNORECASE),
        nicht=re.compile("|".join(nicht.split()), re.IGNORECASE) if nicht else None,
        wendung=re.compile(wendung, re.IGNORECASE) if wendung else None,
    )


THEMEN: Final[tuple[Thema, ...]] = (
    _thema(
        "kita-und-schule",
        "Kita und Schule",
        "Kitas, Schulen, Ganztag und Schulbau",
        wort="kitas?$ kita[bpt] kindertages(?:st|ein|pfl|bet) kindergart kindergärt kinderkripp kinderbetreu "
        "*schul(?:e|en|er|ern|erin|erinnen)$ schul(?!d|ung|ze|z$|t) "
        "*schul(?:hof|höfe|bau|neubau|gebäude|zentr|jahr|entwicklung) gymnasi berufskolleg lernmittel *ganztag "
        "ogs$ ogata$ mensa$",
        nicht="schulden|schuldner umschul schulung hochschul ^vhs musikschul fahrschul baumschul tanzschul schulte "
        "schulz schulenb schulweg mitschul",
    ),
    _thema(
        "kinder-und-jugend",
        "Kinder und Jugend",
        "Spielplätze, Jugendtreffs, Familien und Jugendhilfe",
        wort="*spielpl(?:atz|ätz) spielfläch spielger bolzpl kinder(?!tages|garten|gärten|betreu|kripp) jugend "
        "*jugendl *jugendhilfe *jugendzentr *jugendtreff *jugendarbeit skate pumptrack "
        "familien?$ familienz familienb familienh familienf streetwork",
        nicht="ausschuss jugendstil jugendherb kinderhaus",  # Stadtteil von Münster
    ),
    _thema(
        "bauen-und-wohnen",
        "Bauen und Wohnen",
        "Bebauungspläne, Wohnungsbau, Quartiere und Mieten",
        wort="*bebauungspl b-?plan bauleitpl flächennutzungspl *wohnungs?bau *wohnung(?:en)?$ *wohnraum "
        "wohn(?!ungslos|mobil|sitz|ort|haft|heim) *wohngebiet *wohnh(?:aus|äus) *wohnquartier baugebiet neubaugebiet "
        "bauantr bauvoranfr bauvorbesch bauvorhaben baulück baugenehm baugrundst mehrfamilienh ein(?:f|z)amilienh "
        "einfamilienh doppelhaush reihenh stadtentwickl stadterneu quartiersentw isek$ insek$ sanierungsgebiet "
        "städtebau mieten?$ mietspieg mietpreis mieter vorkaufsr erbbau zweckentfr veränderungssp nachverdicht baulandm "
        "bauland$ konversion",
        nicht="anwohn einwohn bewohn ausschuss",
        wendung=r"soziale stadt\b",
    ),
    _thema(
        "rad-und-fussverkehr",
        "Rad- und Fußverkehr",
        "Radwege, Fahrradstraßen, Gehwege und sichere Schulwege",
        wort="*radverk *fahrr(?:ad|äd) *mietrad *radweg *radfahr *radschnell radrout radpend radständ radstell "
        "radabst radvorr radstat radinfra radnetz lastenr leihr *bikes?$ bikesh *fußg(?:ä|e) *fußweg *fußverk "
        "*gehweg gehsteig bürgersteig zebrastr querungsh überquer mittelinsel velorou *schulweg elternhaltest "
        "elterntaxi",
        wendung=r"\brad-\s?(?:und|/|&)|geh-?\s?und\s?radweg|zu fuß|e-?scooter|stadtradeln",
    ),
    _thema(
        "bus-und-bahn",
        "Bus und Bahn",
        "Busse, Stadt- und S-Bahnen, Haltestellen und Fahrpläne",
        wort="öpnv *nahverk regionalverk *buslini *bushal bus(?:se|sen|ses)?$ bus(?:verk|bahnh|spur|verb|netz|takt|depot|betr|besch) "
        "*omnibus zob$ *haltest *straßenbahn *stadtbahn *bahnhofs?$ bahnhofsm bahnhofsg *haltepunkt *schienen "
        "fahrplan deutschlandtick jobticket sozialtick *bahnsteig *bahnlinie *bahnstrecke regionalbahn schnellbus "
        "nachtbus expressbus bürgerbus seilbahn verkehrsbetr rheinbahn kvb$",
        nicht="elternhaltest",
        wendung=r"\b[us]-bahn|\blinien?\s\d{1,3}\b|\bpark\s?(?:and|&|\+)\s?ride|on-demand-verkehr",
    ),
    _thema(
        "strassen-und-parken",
        "Straßen und Parken",
        "Tempo, Parkplätze, Kreuzungen, Baustellen und Brücken",
        wort="verkehrsber verkehrssich verkehrsf verkehrsr verkehrssit verkehrsk verkehrsl verkehrsm verkehrsa "
        "verkehrsü verkehrsz verkehrs?$ autoverk durchgangsverk schwerlast lkw pkw kfz parken$ "
        "*parkpl(?:atz|ätz) *parkraum parksitu parkdr parkverb parkverh parkzone parkhaus parkhäus parkgeb parkend "
        "falschpark *bewohnerpark tiefgarag kreisverk *kreuzung(?:en|sbereich)?$ *einmündung(?:en|sbereich)?$ "
        "fahrbahn straßenausb straßensan straßenbau straßenern straßenunterh straßenschäd straßenverk geschwindig "
        "ampel *ampelanl bedarfsampel lichtsignal lichtzeich einbahn poller schlagl halteverb raser blitzer carsharing "
        "ladezone temporeduz tempolimit umgehungsstr ortsumg mobilitätsk mobilitätsw mobilität$ autobahn "
        "*brücke[ns]?$ brückenb brückens brückenn unfallsch baustellen?$ stellpl(?:atz|ätz)",
        nicht="verkehrsbetr verkehrsverein verkehrsverb autobahnkirche bahn-verk demand-verk",
        wendung=r"\btempo\s?-?\s?[1-7]0\b",
    ),
    _thema(
        "klima-und-energie",
        "Klima und Energie",
        "Klimaschutz, Hitze, Solar, Wind und Wärme",
        wort="*klima *energie photovolt pv$ pv- solar hitze windkr windr windenerg windpark wärmepl wärmew wärmenetz "
        "wärmepump wärmeverso fernwärm geotherm ladesäul ladeinfr ladestat elektromob e-mobil *emission *co2 "
        "treibhaus nachhaltigkeit wasserstoff balkonkraft stromspar dachbegr trinkbrunnen",
        nicht="ausschuss reizklima betriebsklima fraktion",
    ),
    _thema(
        "natur-und-umwelt",
        "Natur und Umwelt",
        "Parks, Bäume, Gewässer, Tiere und Lärm",
        wort="baum(?!ann|aßn|arkt|eister|berg|schul|woll|haus|hof|gart|heide) *bäume?n?$ *baumfäll *baumpfl *baumbest "
        "*baumsch fällung fällgen grünfläch grünanl grünzug grünzüg grünpfl grünsatz grünordn *begrün entsiegel "
        "parkanl parks?$ *stadtpark volksgart naturs naturd natur$ landschaftspl landschaftss *artensch artenv biodiv "
        "insekt *tierschutz tierheim tiere?$ hunde(?!steuer|rt) taube wildtier igel nutria gänse wald$ wälder waldst "
        "stadtwald gewässer hochwass starkreg überschwemm renatur umwelt lärm luftrein luftqual kleingärt kleingart "
        "rheina?u(?:e|en|fer)$ blühfläch blühstr feuerwerk *stadtgrün altlast",
        nicht="umweltpartei ausschuss dachbegr",
        wendung=r"\bböller|urban gardening|tiny forest",
    ),
    _thema(
        "sauberkeit-und-abfall",
        "Sauberkeit und Abfall",
        "Müll, Straßenreinigung, Toiletten, Wasser und Abwasser",
        wort="abfall *müll(?!er|heim) sauberk *straßenreinig winterdienst *abwasser *entwässer kanal(?!str|prom) "
        "trinkwass regenwass wasserverso wasserschutzg schmutzwass kläranl klärw recycl wertstoff altkleid altglas "
        "glascont papierk zigarett *toilette wcs?$ wc-?anl kippen graffiti",
        nicht="ausschuss",
    ),
    _thema(
        "soziales-und-gesundheit",
        "Soziales und Gesundheit",
        "Pflege, Inklusion, Integration, Wohnungslosigkeit und Kliniken",
        wort="sozial(?!vertr|demokr|fraktion|tick) *senior altenh altenp altenz pflege(?:b|heim|e|st|k|f|pl) "
        "*tagespflege kurzzeitpfl inklus barrierefr barrierea behinder schwerbeh gehörlos *flüchtl geflücht asyl migrat "
        "integration obdachl wohnungsl armut jobcenter bürgergeld gesundh krankenh klinik ärzt hausarzt suchth suchtp "
        "drogen *selbsthilfe gleichstell chancengl chancenger frauen gewaltsch *diskrimin queer lsbt teilhab hospiz "
        "ehrenamt demenz einsamkeit interkult *rassis *antisemit hebamm",
        nicht="ausschuss kindertagespfl",
        wendung=r"\bistanbul-?konvention",
    ),
    _thema(
        "kultur-und-geschichte",
        "Kultur und Geschichte",
        "Museen, Theater, Bibliotheken, Denkmäler und Feste",
        wort="*kultur *museum *museen *theater bühnen?$ *bibliothek *bücherei *musiksch musikf musikv musik$ *orchester "
        "philharm oper$ opernh *denkm(?:al|äl) kunst(?!stoff|rasen) *künstler *ausstellung(?:en)?$ brauchtum "
        "heimatpfl heimatv heimatpr *karneval schützenf schützenv stadtarchiv archivg historisch stadtgesch *konzerte?$ "
        "gedenk stolperst mahnmal straßenbenenn straßenumbenenn volkshochsch vhs literatur festival *stadtfest "
        "*volksfest kirmes kinos?$ stadthalle",
        nicht="ausschuss interkult agrikultur monokult kultursteuer willkommensk",
    ),
    _thema(
        "sport-und-baeder",
        "Sport und Bäder",
        "Sportplätze, Hallen, Schwimmbäder und Vereine",
        wort="sport *sportpl *sporth *sportst *sportanl *sportver *sportf *sportp schwimm *schwimmb "
        "*hallenb(?:ad|äd) *freib(?:ad|äd) bäder$ bäderl bäderk kombib *stadion turnh *kunstrasen eissp eishal "
        "fußballpl fußballv leichtathl olympi calisthen tennisp ruder(?:cl|ve)",
        nicht="ausschuss transport",
    ),
    _thema(
        "sicherheit-und-feuerwehr",
        "Sicherheit und Feuerwehr",
        "Feuerwehr, Rettungsdienst, Ordnungsamt und Prävention",
        wort="*feuerwehr feuerwachen?$ rettungs(?!sch) notfalls notarzt polizei ordnungsamt ordnungsd ordnungspart "
        "kriminal videoüberw videobeob videosch katastroph bevölkerungssch zivilsch brandsch sirene kampfmittel "
        "waffenverb gewaltpräv sicherheitsk sicherheitsl sicherheitsd angstr(?:aum|äum) alkoholverb glasverb vandalism "
        "stadtordnung",
        nicht="ausschuss",
    ),
    _thema(
        "haushalt-und-steuern",
        "Haushalt und Steuern",
        "Haushalt, Steuern, Gebühren und städtische Unternehmen",
        wort="haushalts?$ haushalts(?:sat|pl|entw|kons|sich|sperre|lage|ber|verf|rede|führ) nachtragsh doppelh *grundsteuer "
        "*gewerbesteuer steuern?$ steuers steuere hundest vergnügungsst bettenst beherbergungsst übernachtungsst "
        "verpackungsst zweitwohnungss hebes(?:atz|ätz) *gebühr(?!enfrei) entgeltordn *beitragss *jahresabschl "
        "*gesamtabschl wirtschaftspl finanzpl finanzst finanzl verschuld schulden kassenkr *überplanm *außerplanm "
        "mehraufwend kreisuml eröffnungsb beteiligungsb rechnungspr",
        nicht="ausschuss doppelhaush",
    ),
    _thema(
        "wirtschaft-und-handel",
        "Wirtschaft und Handel",
        "Handel, Märkte, Gastronomie, Gewerbe und Tourismus",
        wort="wirtschaftsf wirtschaftsst wirtschaft$ innenstadt(?:e|k|b(?!ez)|st) *einzelhand einkaufsz nahverso "
        "*wochenmarkt *weihnachtsm gewerbe(?:g|f|p|tr|$) leerst(?:and|ände)$ leerstandsm *touris gastro *gastronomie "
        "sonntagsöff verkaufsoff ladenöff stadtmarketing start-?up *hotels?$ messe$ messeg arbeitsplätze *industriegeb "
        "*industriep citymanag zentrenm zentrenk fußgängerz großmarkt",
        nicht="ausschuss",
        wendung=r"(?:belebung|stärkung|entwicklung|attraktiv\w*) der innenstadt|lebendige innenstadt",
    ),
    _thema(
        "digitales-und-buergerservice",
        "Digitales und Bürgerservice",
        "Digitale Dienste, Bürgerämter und Beteiligung",
        wort="*digital *wlan ki$ ki-ge breitband glasfas mobilfunk 5g$ smart online software bürgerbüros?$ bürgeramt "
        "bürgerämt bürgerserv bürgerbet bürgerhaush *einwohnerbet jugendbet kfz-zul standesamt terminverg "
        "ratsinformationss livestream transparenzs informationsfr app$ website internetauf",
        nicht="ausschuss",
        wendung=r"künstliche[rn]? intelligenz|open (?:source|data)|e-?government",
    ),
)

_NACH_SLUG: Final = {thema.slug: thema for thema in THEMEN}

_WORT: Final = re.compile(r"[^\W_]+(?:-[^\W_]+)*")
#: Endungen von Straßennamen …
_STRASSE: Final = re.compile(
    r"(?:stra(?:ß|ss)en?|str|allee|gasse|chaussee|ufer|damm|wege?s?|platz(?:es)?|steig|stieg)$", re.IGNORECASE
)
#: … und Wörter mit solcher Endung, die keine sind
_KEINE_STRASSE: Final = re.compile(
    r"(?:fahrrad|einbahn|umgehungs|gemeinde|anlieger|spiel)stra(?:ß|ss)en?$"
    r"|(?:spiel|sport|park|bolz|fußball|tennis|stell|auslauf|arbeits|markt)platz(?:es)?$"
    r"|(?:rad|geh|fuß|schul|feld|wander|wirtschafts|rettungs)wege?s?$|(?:bürger|bahn|geh)steig$|rheinufer$",
    re.IGNORECASE,
)
#: Namen von Gremien und Ämtern: bis zum nächsten Satzzeichen, wenn „für“ folgt, sonst die großgeschriebenen Wörter.
#: Steckt das Thema im Namen des Ausschusses („Schul- und Sportausschuss“), nur der Name: dahinter steht oft die Sache.
#: Fachämter und Beiräte zählen („KI im Jugendamt“, „Einrichtung eines Inklusionsbeirates“): Da geht es um die Sache.
_GREMIUM: Final = re.compile(
    r"\b(?i:(?:fach|unter|betriebs|haupt|rats)?ausschuss(?:es)?|ausschüsse|beirat(?:e?s)?|kommission|dezernat|amt(?:es)?"
    r"|fachbereichs?|geschäftsbereichs?)\b(?:\s+\d+)?"
    r"(?:\s+(?:für|des|der)\s[^:;.(–\"„]*|(?:\s+(?:und\s+)?[A-ZÄÖÜ][^\s:;.(–\"„,]*,?)+)?"
    r"|\b(?i:(?:[^\W\d_]+-(?:,\s*|\s+(?:und|u\.)\s+))*[^\W\d_]+(?:ausschuss(?:es)?|ausschüssen?))\b"
)
#: Eigennamen, die ein Thema vortäuschen
_NAMEN: Final = re.compile(
    r"(?i:klima[- ]?freunde\w*|klima-fraktion|(?:bezirksvertretung|stadtbezirk|bv)\s+innenstadt"
    r"|(?:bürgerzentrum|bürgerhaus|kulturzentrum)\s+alte feuerwache|tierschutz ?partei|umweltpartei|park\s?(?:and|&|\+)\s?ride)"
)
#: Formalien und Personalien der Gremien: kein Thema
_FORMALIE: Final = re.compile(
    r"\b(?:(?:um|nach)besetzung\w*|besetzung|schriftführ\w*"
    r"|bestellung (?:von(?! (?:\w+ )?\w*(?:fahrzeug|gerät|material|möbel|software))|des|der|eines|einer|weiter\w*|stellv\w*)"
    r"|entsendung|sitzungstermin\w*|niederschrift\w*|einführung (?:von|des|der|eines|einer) (?:rats|bezirks|sachk|mitgl)\w*"
    r"|nachfolge|wahl (?:der|des|einer|eines|von)|zusammensetzung|tagesordnung\w*|geschäftsordnung|abberufung"
    r"|benennung (?:(?:von|eines|einer|der|des) )?(?:mitgl|vertret|sachk|beis)\w*|vertret(?:er|ung|erin)\w* (?:der|des|in)"
    r"|beschlusskontrolle|vertagungsbitte)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Fund:
    """Ein Thema eines Vorgangs mit den Wörtern im Titel, die dafür sprechen."""

    thema: Thema
    woerter: tuple[str, ...]

    @property
    def begruendung(self) -> str:
        """„Im Titel: Radweg, Fahrradstraße“"""
        return f"Im Titel: {', '.join(self.woerter)}"


def nach_slug(slug: str) -> Thema | None:
    return _NACH_SLUG.get(slug)


@lru_cache(maxsize=20_000)
def _themen_des_worts(wort: str) -> tuple[str, ...]:
    """Themen eines Worts; mit Bindestrich zählen das ganze Wort und seine Teile („GGS-Neubau“, „E-Mobilität“)."""
    if _STRASSE.search(wort) and not _KEINE_STRASSE.search(wort):
        return ()
    teile = dict.fromkeys((wort, *wort.split("-")))
    return tuple(
        thema.slug
        for thema in THEMEN
        if not (thema.nicht and thema.nicht.search(wort)) and any(thema.wort.match(teil) for teil in teile)
    )


def finde(titel: str | None) -> list[Fund]:
    """Themen eines Titels, höchstens ``HOECHSTENS``: die mit den meisten Nennungen zuerst, dann nach der Stelle."""
    if not titel or _FORMALIE.search(titel):
        return []
    text = _GREMIUM.sub(" ", titel)
    # Gleich lang ersetzen: die Stellen der Wörter und der Wendungen bleiben vergleichbar
    ohne_namen = _NAMEN.sub(lambda name: " " * len(name.group()), text)
    stellen: dict[str, int] = {}
    woerter: dict[str, dict[str, None]] = {}

    def merken(slug: str, wort: str, stelle: int) -> None:
        stellen[slug] = min(stelle, stellen.get(slug, stelle))
        woerter.setdefault(slug, {})[wort] = None

    for treffer in _WORT.finditer(ohne_namen):
        for slug in _themen_des_worts(treffer.group()):
            merken(slug, treffer.group(), treffer.start())
    for thema in THEMEN:
        wendung = thema.wendung.search(text) if thema.wendung else None
        if wendung is not None:
            merken(thema.slug, " ".join(wendung.group().split()), wendung.start())
    reihenfolge = sorted(woerter, key=lambda slug: (-len(woerter[slug]), stellen[slug]))
    return [Fund(_NACH_SLUG[slug], tuple(woerter[slug])) for slug in reihenfolge[:HOECHSTENS]]
