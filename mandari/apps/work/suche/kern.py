# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Suchkern für die eigenen Inhalte einer Organisation (Issue #1698), ohne Django.

Entscheidung und Messung: ``docs/adr/20261203-work-suche-verschluesselt.md``. Der Kern kennt weder Datenbank noch
Schlüssel; er baut aus Titel, Text und Vektoren einen **Eintrag**, packt ihn für die Ablage (``verpacken``, danach
verschlüsselt ``apps.work.suche.ablage``) und durchsucht einen **Bestand** von Einträgen im Arbeitsspeicher.

**Wörter.** Jeder Text wird einmal beim Schreiben normalisiert: klein, Umlaute und ß gefaltet (``ä``/``ae`` → ``a``,
``ß`` → ``ss``, wie die deutsche Normalisierung von Lucene), häufige Füllwörter entfernt, jedes Wort mit dem leichten
deutschen Stammformverfahren (Savoy, ``GermanLightStemmer``) gekürzt. Gespeichert werden je Eintrag die Stämme mit
ihrer Häufigkeit; der Bestand hält daraus einen invertierten Index (Stamm → Einträge). Gefunden wird der ganze Stamm
(Gewicht 1), ein Wortanfang (0,8) und, ab vier Zeichen, ein Teil eines Wortes (0,4, etwa in „Schulradweg“), über das
Verzeichnis aller Stämme der Organisation. Gewichtet nach BM25, der Titel zählt dreifach, und wer alle Suchwörter
enthält, steht vor dem, der nur einige hat. Begriffe in Anführungszeichen müssen als Folge vorkommen; das prüft der
Kern am Text der Kandidaten. Bleibt ein Suchwort ohne Treffer, zählen Stämme mit einem Tippfehler Abstand.

**Bedeutung.** Zwei Wege: kommunale Synonyme (``insight_search.synonyms``, vom Aufrufer als ``synonyme``
übergeben, Gewicht 0,6) und, wenn eine Einbettung eingerichtet ist, Vektoren je Abschnitt. Vektoren liegen als
Vorzeichenbits (Vorauswahl über die Hamming-Distanz, ``int.bit_count``) und als 8-Bit-Werte (genaue Kosinus-
Ähnlichkeit für die Vorauswahl). Beide Ranglisten verschmelzen nach Reciprocal Rank Fusion (k = 60).

**Text getrennt.** ``verpacken`` liefert den Suchteil, ``text_verpacken`` den Text. Im Arbeitsspeicher liegt nur der
Suchteil; den Text lädt der Aufrufer für die angezeigten Treffer nach (``ausschnitt``) und für Phrasen
(``Textquelle``). So bleibt der Bestand klein und das Laden schnell (Messung im ADR).

**Ausschnitt.** Zu jedem Treffer liefert ``ausschnitt`` Textteile mit Markierung (``[(text, markiert)]``); die
Vorlage setzt die Markierung, Django maskiert den Text. Ein Treffer nur nach Bedeutung zeigt den passenden Abschnitt.
"""

from __future__ import annotations

import json
import math
import operator
import re
import struct
import sys
import unicodedata
import zlib
from array import array
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Final

#: Format der gepackten Einträge; ein neues Format verlangt einen Neuaufbau (``work_suchindex aufbauen``)
FORMAT: Final = 1
#: Format des Schnappschusses eines ganzen Bestands; ein anderes Format wird verworfen und neu geschrieben
SCHNAPPSCHUSS_FORMAT: Final = 101
#: Höchstens so viele Zeichen Text je Eintrag (Texterkennung großer Dateien); der Rest wird nicht durchsucht
MAX_TEXT: Final = 400_000
#: BM25
K1: Final = 1.2
B: Final = 0.75
#: Gewichte der Fundarten im Spiegel
GEWICHT_GANZ: Final = 1.0
GEWICHT_ANFANG: Final = 0.8
GEWICHT_INNEN: Final = 0.4
GEWICHT_SYNONYM: Final = 0.6
GEWICHT_UNSCHARF: Final = 0.5
GEWICHT_TITEL: Final = 3.0
#: Teilwortsuche erst ab dieser Stammlänge (kürzere fänden in fast jedem Wort etwas)
INNEN_AB: Final = 4
#: Unscharfe Suche (ein Tippfehler) erst ab dieser Stammlänge und nur, wenn der Stamm nichts findet
UNSCHARF_AB: Final = 5
#: Höchstens so viele Formen (Wortanfang, Teilwort) je Suchwort
MAX_FORMEN: Final = 400
#: Höchstens so viele Kandidaten einer Phrase werden am Text geprüft
MAX_PHRASE: Final = 100
#: Reciprocal Rank Fusion
RRF_K: Final = 60
#: Vorauswahl der Abschnitte über die Hamming-Distanz, danach genauer Kosinus
VORAUSWAHL: Final = 400
#: Höchstens so viele Treffer nach Bedeutung gehen in die Verschmelzung
BEDEUTUNG_TREFFER: Final = 60
#: Länge des Ausschnitts in Zeichen
AUSSCHNITT: Final = 220

_WORT: Final = re.compile(r"[^\W_]+")
_PHRASE: Final = re.compile(r'"([^"]+)"')
_FALTUNG: Final = str.maketrans(
    {
        "ß": "ss",
        "ä": "a",
        "ö": "o",
        "ü": "u",
        "à": "a",
        "á": "a",
        "â": "a",
        "è": "e",
        "é": "e",
        "ê": "e",
        "ì": "i",
        "í": "i",
        "î": "i",
        "ï": "i",
        "ò": "o",
        "ó": "o",
        "ô": "o",
        "ù": "u",
        "ú": "u",
        "û": "u",
    }
)
#: ``ae``, ``oe``, ``ue`` als Umlaut, nicht nach einem Vokal (``Bauer``, ``neue``) und ``ue`` nicht nach ``q``
_UMSCHRIFT: Final = re.compile(r"(?<![aeiouq])([aou])e")
_ST_ENDE: Final = frozenset("bdfghklmnt")

_FUELLWOERTER_ROH: Final = (
    "aber alle allem allen aller alles als also am an andere anderem anderen anderer anderes auch auf aus bei bin bis "
    "bist da damit dann das dass dein deine dem den der des dessen die dies diese diesem diesen dieser dieses doch dort "
    "du durch ein eine einem einen einer eines er es euer eure für hab habe haben hat hatte hatten hier ich ihr ihre im "
    "in ist ja jede jedem jeden jeder jedes jetzt kann kein keine können man mein meine mit muss nach nicht nichts noch "
    "nun nur ob oder ohne sehr sein seine sich sie sind so soll sollte sondern sonst über um und uns unser unter vom von "
    "vor war waren was weil welche wenn werde werden wie wieder wir wird wo zu zum zur zwar zwischen"
)


@lru_cache(maxsize=200_000)
def falten(wort: str) -> str:
    """Kleinschreibung, Umlaute und ß gefaltet, andere Akzente entfernt (``Bürger`` → ``burger``)."""
    klein = wort.lower().translate(_FALTUNG)
    if not klein.isascii():
        klein = "".join(z for z in unicodedata.normalize("NFKD", klein) if not unicodedata.combining(z))
    return _UMSCHRIFT.sub(r"\1", klein)


def _schritt1(s: str) -> str:
    n = len(s)
    if n > 5 and s.endswith("ern"):
        return s[:-3]
    if n > 4 and s[-2] == "e" and s[-1] in "mnrs":
        return s[:-2]
    if n > 3 and s[-1] == "e":
        return s[:-1]
    if n > 3 and s[-1] == "s" and s[-2] in _ST_ENDE:
        return s[:-1]
    # Plural auf -s nach Vokal (Kitas, Autos, Büros); nicht in Savoys Verfahren, aber in Kommunaltexten häufig
    if n > 4 and s[-1] == "s" and s[-2] in "aiouy":
        return s[:-1]
    return s


def _schritt2(s: str) -> str:
    n = len(s)
    if n > 5 and s.endswith("est"):
        return s[:-3]
    if n > 4 and s[-2] == "e" and s[-1] in "rn":
        return s[:-2]
    if n > 4 and s.endswith("st") and s[-3] in _ST_ENDE:
        return s[:-2]
    return s


FUELLWOERTER: Final = frozenset(falten(w) for w in _FUELLWOERTER_ROH.split())


@lru_cache(maxsize=200_000)
def stamm(wort: str) -> str:
    """Stamm eines Wortes nach Faltung (leichtes deutsches Verfahren nach Savoy); Zahlen bleiben, wie sie sind."""
    gefaltet = falten(wort)
    if gefaltet.isdigit():
        return gefaltet
    return _schritt2(_schritt1(gefaltet))


def staemme(text: str, *, fuellwoerter: bool = False) -> list[str]:
    """Stämme der Wörter eines Textes in ihrer Reihenfolge; Füllwörter entfallen (außer ``fuellwoerter=True``)."""
    ergebnis = []
    for wort in _WORT.findall(text):
        if not fuellwoerter and falten(wort) in FUELLWOERTER:
            continue
        ergebnis.append(stamm(wort))
    return ergebnis


def spiegel(text: str) -> str:
    """Spiegel eines Textes: seine Stämme, durch Leerzeichen getrennt, mit Leerzeichen am Anfang und Ende."""
    teile = staemme(text)
    return f" {' '.join(teile)} " if teile else " "


# --- Vektoren -------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Vektor:
    """Vektor eines Abschnitts: Vorzeichenbits, 8-Bit-Werte, deren Norm und die Lage des Abschnitts im Text."""

    bits: int
    werte: bytes
    norm: float
    anfang: int
    ende: int


def quantisieren(werte: Sequence[float], anfang: int = 0, ende: int = 0) -> Vektor:
    """Gleitkommavektor → Vorzeichenbits und 8-Bit-Werte (Skala je Vektor; für den Kosinus kürzt sie sich weg)."""
    groesst = max((abs(w) for w in werte), default=0.0) or 1.0
    ganz = array("b", (max(-127, min(127, round(w / groesst * 127))) for w in werte))
    bits = 0
    for w in werte:
        bits = (bits << 1) | (1 if w > 0 else 0)
    norm = math.sqrt(sum(x * x for x in ganz)) or 1.0
    return Vektor(bits=bits, werte=ganz.tobytes(), norm=norm, anfang=anfang, ende=ende)


def _abfragevektor(werte: Sequence[float]) -> tuple[int, list[float], float]:
    bits = 0
    for w in werte:
        bits = (bits << 1) | (1 if w > 0 else 0)
    norm = math.sqrt(sum(w * w for w in werte)) or 1.0
    return bits, list(werte), norm


def kosinus(abfrage: Sequence[float], abfrage_norm: float, vektor: Vektor) -> float:
    """Kosinus zwischen Abfragevektor (Gleitkomma) und gespeichertem 8-Bit-Vektor."""
    punkt = sum(map(operator.mul, abfrage, array("b", vektor.werte)))
    return float(punkt) / (abfrage_norm * vektor.norm)


# --- Einträge -------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Eintrag:
    """Ein durchsuchbares Objekt der Organisation (Art und Kennung) im Arbeitsspeicher.

    Der Text selbst gehört nicht dazu: Er liegt getrennt (``verpacken`` liefert zwei Teile) und wird nur für die
    angezeigten Treffer geladen (Ausschnitt) oder für die Prüfung einer Phrase. Für die Suche genügen die Stämme mit
    ihrer Häufigkeit (``woerter``), der Spiegel des Titels und die Vektoren.
    """

    art: str
    objekt: str
    titel: str
    meta: dict[str, Any]
    spiegel_titel: str
    #: Stämme des Textes mit Häufigkeit (nur beim Bauen und Laden belegt, danach im Index des Bestands)
    woerter: dict[str, int]
    laenge: int
    vektoren: tuple[Vektor, ...] = ()
    #: Name des Einbettungsmodells der Vektoren; ein anderes Modell macht sie unbrauchbar
    modell: str = ""

    @property
    def schluessel(self) -> str:
        return schluessel(self.art, self.objekt)


def schluessel(art: str, objekt: str) -> str:
    return f"{art}:{objekt}"


def eintrag(
    art: str,
    objekt: str,
    titel: str,
    text: str,
    meta: Mapping[str, Any] | None = None,
    *,
    vektoren: Iterable[Vektor] = (),
    modell: str = "",
) -> tuple[Eintrag, str]:
    """Eintrag aus Titel und Text bauen; liefert den Eintrag und den (auf ``MAX_TEXT`` gekürzten) Text."""
    text = (text or "")[:MAX_TEXT]
    titel = (titel or "").strip()
    folge = staemme(text)
    return (
        Eintrag(
            art=art,
            objekt=str(objekt),
            titel=titel,
            meta=dict(meta or {}),
            spiegel_titel=spiegel(titel),
            woerter=dict(Counter(folge)),
            laenge=max(1, len(folge)),
            vektoren=tuple(vektoren),
            modell=modell,
        ),
        text,
    )


_KOPF: Final = struct.Struct(">BI")


def verpacken(e: Eintrag) -> bytes:
    """Suchteil eines Eintrags für die Ablage (vor der Verschlüsselung): Formatbyte, Länge, komprimiertes JSON mit
    Stämmen und Häufigkeiten, danach die Vektoren roh (Vorzeichenbits und 8-Bit-Werte je Abschnitt)."""
    dim = len(e.vektoren[0].werte) if e.vektoren else 0
    daten = {
        "a": e.art,
        "o": e.objekt,
        "t": e.titel,
        "m": e.meta,
        "st": e.spiegel_titel,
        "w": " ".join(e.woerter),
        "c": list(e.woerter.values()),
        "n": e.laenge,
        "mo": e.modell,
        "d": dim,
        "v": [[v.norm, v.anfang, v.ende] for v in e.vektoren],
    }
    kopf = zlib.compress(json.dumps(daten, ensure_ascii=False, separators=(",", ":")).encode(), 6)
    vektoren = b"".join(v.bits.to_bytes(dim // 8 + (dim % 8 > 0), "big") + v.werte for v in e.vektoren)
    return _KOPF.pack(FORMAT, len(kopf)) + kopf + vektoren


def text_verpacken(text: str) -> bytes:
    """Text eines Eintrags für die Ablage (vor der Verschlüsselung), komprimiert."""
    return zlib.compress((text or "").encode(), 6)


def text_entpacken(rohdaten: bytes) -> str:
    return zlib.decompress(rohdaten).decode() if rohdaten else ""


class UnbekanntesFormatError(ValueError):
    """Gepackter Eintrag in einem unbekannten Format (Neuaufbau nötig)."""


def entpacken(rohdaten: bytes) -> Eintrag:
    """Gegenstück zu ``verpacken``."""
    if len(rohdaten) < _KOPF.size:
        raise UnbekanntesFormatError("zu kurz")
    format_, laenge = _KOPF.unpack_from(rohdaten)
    if format_ != FORMAT:
        raise UnbekanntesFormatError(f"Format {format_!r} statt {FORMAT}")
    daten = json.loads(zlib.decompress(rohdaten[_KOPF.size : _KOPF.size + laenge]))
    dim = daten["d"]
    bitbytes = dim // 8 + (dim % 8 > 0)
    schritt = bitbytes + dim
    pos = _KOPF.size + laenge
    vektoren = []
    for norm, anfang, ende in daten["v"]:
        bits = int.from_bytes(rohdaten[pos : pos + bitbytes], "big")
        vektoren.append(Vektor(bits, rohdaten[pos + bitbytes : pos + schritt], norm, anfang, ende))
        pos += schritt
    woerter = daten["w"].split()
    return Eintrag(
        art=daten["a"],
        objekt=daten["o"],
        titel=daten["t"],
        meta=daten["m"],
        spiegel_titel=daten["st"],
        woerter=dict(zip(woerter, daten["c"], strict=True)),
        laenge=daten["n"],
        modell=daten["mo"],
        vektoren=tuple(vektoren),
    )


# --- Anfrage --------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Variante:
    """Eine Form eines Suchworts: Stamm (bei Phrasen die Stammfolge) und Gewicht."""

    stamm: str
    gewicht: float
    #: Teilwortsuche erlaubt (nur für einzelne Stämme ab ``INNEN_AB`` Zeichen)
    innen: bool


@dataclass(frozen=True, slots=True)
class Begriff:
    """Ein Suchwort (oder eine Phrase) mit seinen Varianten; ``wort`` ist die Eingabe."""

    wort: str
    varianten: tuple[Variante, ...]
    phrase: bool = False


@dataclass(frozen=True, slots=True)
class Anfrage:
    text: str
    begriffe: tuple[Begriff, ...]

    @property
    def leer(self) -> bool:
        return not self.begriffe


def anfrage(text: str, synonyme: Mapping[str, Sequence[str]] | None = None) -> Anfrage:
    """Suchtext zerlegen: Phrasen in Anführungszeichen, sonst Wörter; Füllwörter nur, wenn sonst nichts bleibt.

    ``synonyme`` bildet einen gefalteten Stamm auf Synonyme (Wörter oder Wortfolgen) ab (``synonymtabelle``).
    """
    text = (text or "").strip()[:500]
    begriffe: list[Begriff] = []
    for phrase in _PHRASE.findall(text):
        # Im Index stehen keine Füllwörter, in der Phrase deshalb auch nicht
        folge = staemme(phrase) or staemme(phrase, fuellwoerter=True)
        if folge:
            begriffe.append(Begriff(phrase, (Variante(" ".join(folge), 1.0, False),), phrase=len(folge) > 1))
    rest = _PHRASE.sub(" ", text)
    woerter = _WORT.findall(rest)
    inhalt = [w for w in woerter if falten(w) not in FUELLWOERTER] or woerter
    gesehen: set[str] = set()
    for wort in inhalt[:12]:
        s = stamm(wort)
        if s in gesehen:
            continue
        gesehen.add(s)
        varianten = [Variante(s, 1.0, len(s) >= INNEN_AB)]
        for synonym in (synonyme or {}).get(s, ()):
            synonym_stamm = " ".join(staemme(synonym, fuellwoerter=True))
            if synonym_stamm and synonym_stamm != s and " " not in synonym_stamm:
                varianten.append(Variante(synonym_stamm, GEWICHT_SYNONYM, len(synonym_stamm) >= INNEN_AB))
        begriffe.append(Begriff(wort, tuple(varianten)))
    return Anfrage(text, tuple(begriffe))


def synonymtabelle(tabelle: Mapping[str, Sequence[str]]) -> dict[str, tuple[str, ...]]:
    """Synonymliste (Begriff → Synonyme, wie ``GERMAN_MUNICIPAL_SYNONYMS``) auf gefaltete Stämme abbilden; nur
    einzelne Wörter, in beide Richtungen."""
    ergebnis: dict[str, set[str]] = {}
    for begriff, liste in tabelle.items():
        gruppe = [begriff, *liste]
        for wort in gruppe:
            folge = staemme(wort, fuellwoerter=True)
            if len(folge) != 1:
                continue
            ergebnis.setdefault(folge[0], set()).update(w for w in gruppe if w != wort and len(w.split()) == 1)
    return {k: tuple(sorted(v)) for k, v in ergebnis.items() if v}


# --- Bestand und Suche ----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Fund:
    """Ein Treffer: Eintrag, Punkte nach der Verschmelzung, Quelle (``wort``, ``bedeutung``, ``beides``) und beim
    Treffer nach Bedeutung der passende Abschnitt."""

    eintrag: Eintrag
    punkte: float
    quelle: str
    abschnitt: Vektor | None = None


#: Liefert die Texte zu Schlüsseln (für die Prüfung von Phrasen); fehlende Schlüssel zählen als „ohne Text“
Textquelle = Callable[[list[str]], Mapping[str, str]]


class _Postings:
    """Stamm → Nummern der Einträge und Häufigkeit, als kompakte Felder (``array``)."""

    __slots__ = ("liste",)

    def __init__(self) -> None:
        self.liste: dict[str, tuple[array[int], array[int]]] = {}

    def hinzu(self, nummer: int, woerter: Mapping[str, int]) -> bool:
        """Stämme eines Eintrags aufnehmen; ``True``, wenn ein neuer Stamm dabei war."""
        neu = False
        liste = self.liste
        for wort, anzahl in woerter.items():
            paar = liste.get(wort)
            if paar is None:
                paar = (array("I"), array("H"))
                liste[sys.intern(wort)] = paar
                neu = True
            paar[0].append(nummer)
            paar[1].append(anzahl if anzahl < 65535 else 65535)
        return neu


class Bestand:
    """Alle Einträge einer Organisation im Arbeitsspeicher: Einträge nach Schlüssel, ein invertierter Index der
    Stämme (Text und Titel) und die Vektoren der Abschnitte.

    Ein geänderter Eintrag bekommt eine neue Nummer; die alte bleibt als Lücke im Index, bis sich genug Lücken
    angesammelt haben (``_verdichten``). Die Häufigkeiten eines Eintrags stehen danach nur noch im Index.
    """

    def __init__(self) -> None:
        self._leeren()

    def _leeren(self) -> None:
        self.eintraege: dict[str, Eintrag] = {}
        self._nummer: dict[str, int] = {}
        self._liste: list[Eintrag | None] = []
        self._text = _Postings()
        self._titel = _Postings()
        self._summe_laenge = 0
        self._luecken = 0
        self._vokabel: str | None = None
        self._vektoren: tuple[list[int], list[Vektor], list[Eintrag]] | None = None

    def __len__(self) -> int:
        return len(self.eintraege)

    def setzen(self, e: Eintrag) -> None:
        key = e.schluessel
        self._weg(key)
        nummer = len(self._liste)
        self._liste.append(e)
        self._nummer[key] = nummer
        self.eintraege[key] = e
        self._summe_laenge += e.laenge
        titel = Counter(e.spiegel_titel.split())
        if self._text.hinzu(nummer, e.woerter) | self._titel.hinzu(nummer, titel):
            self._vokabel = None
        e.woerter = {}
        if e.vektoren:
            self._vektoren = None
        if self._luecken > 1000 and self._luecken > len(self.eintraege):
            self._verdichten()

    def entfernen(self, schluessel_: str) -> None:
        self._weg(schluessel_)

    def _weg(self, key: str) -> bool:
        nummer = self._nummer.pop(key, None)
        if nummer is None:
            return False
        alt = self.eintraege.pop(key)
        self._liste[nummer] = None
        self._summe_laenge -= alt.laenge
        self._luecken += 1
        if alt.vektoren:
            self._vektoren = None
        return True

    def _verdichten(self) -> None:
        """Index ohne Lücken neu aufbauen; die Häufigkeiten kommen dafür aus dem bisherigen Index zurück."""
        woerter: dict[int, dict[str, int]] = {}
        for wort, (nummern, anzahlen) in self._text.liste.items():
            for n, anzahl in zip(nummern, anzahlen, strict=True):
                if self._liste[n] is not None:
                    woerter.setdefault(n, {})[wort] = anzahl
        alt = [(e, woerter.get(n, {})) for n, e in enumerate(self._liste) if e is not None]
        self._leeren()
        for e, w in alt:
            e.woerter = w
            self.setzen(e)

    @property
    def mittlere_laenge(self) -> float:
        return self._summe_laenge / len(self.eintraege) if self.eintraege else 1.0

    def groesse(self) -> int:
        """Ungefährer Speicherbedarf in Byte (Einträge, Index, Vektoren)."""
        summe = sum(len(e.titel) + len(e.spiegel_titel) + 400 for e in self.eintraege.values())
        summe += sum(len(v.werte) + len(v.werte) // 8 + 200 for e in self.eintraege.values() for v in e.vektoren)
        for postings in (self._text.liste, self._titel.liste):
            summe += sum(len(w) + 250 + 6 * len(n) for w, (n, _h) in postings.items())
        return summe

    # --- Schnappschuss ---

    def schnappschuss(self) -> bytes:
        """Der ganze Bestand samt Index als ein Block (vor der Verschlüsselung).

        Aufbau: Kopf (Format, Länge), komprimiertes JSON mit den Einträgen und den Stämmen samt Zahl ihrer Fundstellen,
        komprimiert die Fundstellen selbst als Felder (Nummer ``uint32``, Häufigkeit ``uint16``, little-endian), danach
        die Vektoren roh. ``aus_schnappschuss`` übernimmt die Felder, statt den Index Wort für Wort aufzubauen; das ist
        der teure Teil beim Laden vieler einzelner Einträge (Messung im ADR).
        """
        lebend = [n for n, e in enumerate(self._liste) if e is not None]
        neu = {alt: i for i, alt in enumerate(lebend)}
        eintraege = [e for e in self._liste if e is not None]

        def postings(p: _Postings) -> tuple[list[str], list[int], array[int], array[int]]:
            woerter: list[str] = []
            zahlen: list[int] = []
            alle_n: array[int] = array("I")
            alle_h: array[int] = array("H")
            for wort, (nummern, anzahlen) in p.liste.items():
                vorher = len(alle_n)
                for n, h in zip(nummern, anzahlen, strict=True):
                    i = neu.get(n)
                    if i is not None:
                        alle_n.append(i)
                        alle_h.append(h)
                if len(alle_n) > vorher:
                    woerter.append(wort)
                    zahlen.append(len(alle_n) - vorher)
            return woerter, zahlen, alle_n, alle_h

        text_w, text_z, text_n, text_h = postings(self._text)
        titel_w, titel_z, titel_n, titel_h = postings(self._titel)
        kopf = {
            "e": [
                [
                    e.art,
                    e.objekt,
                    e.titel,
                    e.meta,
                    e.spiegel_titel,
                    e.laenge,
                    e.modell,
                    len(e.vektoren[0].werte) if e.vektoren else 0,
                    [[v.norm, v.anfang, v.ende] for v in e.vektoren],
                ]
                for e in eintraege
            ],
            "tw": text_w,
            "tz": text_z,
            "uw": titel_w,
            "uz": titel_z,
        }
        felder = []
        for feld in (text_n, text_h, titel_n, titel_h):
            if sys.byteorder != "little":
                feld.byteswap()
            felder.append(feld.tobytes())
        json_teil = zlib.compress(json.dumps(kopf, ensure_ascii=False, separators=(",", ":")).encode(), 6)
        index_teil = zlib.compress(b"".join(felder), 1)
        vektoren = b"".join(
            v.bits.to_bytes(len(v.werte) // 8 + (len(v.werte) % 8 > 0), "big") + v.werte
            for e in eintraege
            for v in e.vektoren
        )
        return (
            _KOPF.pack(SCHNAPPSCHUSS_FORMAT, len(json_teil))
            + json_teil
            + struct.pack(">I", len(index_teil))
            + index_teil
            + vektoren
        )

    @classmethod
    def aus_schnappschuss(cls, rohdaten: bytes) -> Bestand:
        """Gegenstück zu ``schnappschuss``."""
        if len(rohdaten) < _KOPF.size:
            raise UnbekanntesFormatError("zu kurz")
        format_, laenge = _KOPF.unpack_from(rohdaten)
        if format_ != SCHNAPPSCHUSS_FORMAT:
            raise UnbekanntesFormatError(f"Schnappschuss im Format {format_!r} statt {SCHNAPPSCHUSS_FORMAT}")
        pos = _KOPF.size
        kopf = json.loads(zlib.decompress(rohdaten[pos : pos + laenge]))
        pos += laenge
        (index_laenge,) = struct.unpack_from(">I", rohdaten, pos)
        pos += 4
        index = zlib.decompress(rohdaten[pos : pos + index_laenge])
        pos += index_laenge
        b = cls()
        for art, objekt, titel, meta, spiegel_titel, laenge_, modell, dim, angaben in kopf["e"]:
            bitbytes = dim // 8 + (dim % 8 > 0)
            vektoren = []
            for norm, anfang, ende in angaben:
                bits = int.from_bytes(rohdaten[pos : pos + bitbytes], "big")
                vektoren.append(Vektor(bits, rohdaten[pos + bitbytes : pos + bitbytes + dim], norm, anfang, ende))
                pos += bitbytes + dim
            e = Eintrag(art, objekt, titel, meta, spiegel_titel, {}, laenge_, tuple(vektoren), modell)
            b._nummer[e.schluessel] = len(b._liste)
            b._liste.append(e)
            b.eintraege[e.schluessel] = e
            b._summe_laenge += laenge_
        versatz = 0
        for ziel, woerter, zahlen in ((b._text, kopf["tw"], kopf["tz"]), (b._titel, kopf["uw"], kopf["uz"])):
            gesamt = sum(zahlen)
            alle_n: array[int] = array("I")
            alle_n.frombytes(index[versatz : versatz + 4 * gesamt])
            versatz += 4 * gesamt
            alle_h: array[int] = array("H")
            alle_h.frombytes(index[versatz : versatz + 2 * gesamt])
            versatz += 2 * gesamt
            if sys.byteorder != "little":
                alle_n.byteswap()
                alle_h.byteswap()
            liste: dict[str, tuple[array[int], array[int]]] = {}
            anfang = 0
            for wort, zahl in zip(woerter, zahlen, strict=True):
                liste[sys.intern(wort)] = (alle_n[anfang : anfang + zahl], alle_h[anfang : anfang + zahl])
                anfang += zahl
            ziel.liste = liste
        return b

    # --- Wörter ---

    def _vokabeltext(self) -> str:
        if self._vokabel is None:
            woerter = set(self._text.liste) | set(self._titel.liste)
            self._vokabel = f" {' '.join(woerter)} "
        return self._vokabel

    def _formen(self, v: Variante) -> dict[str, float]:
        """Stämme im Bestand zu einer Variante mit Gewicht: der Stamm selbst, Wörter mit diesem Anfang (ab drei
        Zeichen) und, wenn erlaubt, Wörter, die ihn enthalten."""
        s = v.stamm
        formen: dict[str, float] = {}
        if s in self._text.liste or s in self._titel.liste:
            formen[s] = GEWICHT_GANZ
        if len(s) < 3:
            return formen
        vokabel = self._vokabeltext()
        pos = vokabel.find(s)
        while pos >= 0 and len(formen) < MAX_FORMEN:
            anfang = vokabel.rfind(" ", 0, pos) + 1
            ende = vokabel.find(" ", pos)
            wort = vokabel[anfang:ende]
            if wort not in formen:
                if anfang == pos:
                    formen[wort] = GEWICHT_ANFANG
                elif v.innen:
                    formen[wort] = GEWICHT_INNEN
            pos = vokabel.find(s, ende)
        return formen

    def _unscharf(self, s: str) -> list[str]:
        """Stämme im Bestand mit genau einem Tippfehler Abstand (Einfügen, Löschen, Ersetzen, Vertauschen)."""
        if len(s) < UNSCHARF_AB:
            return []
        return sorted(
            w for w in self._vokabeltext().split() if abs(len(w) - len(s)) <= 1 and w[0] == s[0] and _ein_fehler(s, w)
        )

    def _zaehlen(self, b: Begriff, arten: frozenset[str] | None) -> dict[int, float]:
        """Gewichtete Häufigkeit eines Begriffs je Eintragsnummer (Titel mit ``GEWICHT_TITEL``). Eine Phrase zählt
        hier wie ihre Wörter zusammen; ob sie als Folge vorkommt, prüft ``woerter`` am Text."""
        tf: dict[int, float] = {}
        if b.phrase:
            nummern: set[int] | None = None
            anzahl: dict[int, float] = {}
            for wort in b.varianten[0].stamm.split():
                gefunden: set[int] = set()
                for postings, faktor in ((self._text.liste, 1.0), (self._titel.liste, GEWICHT_TITEL)):
                    paar = postings.get(wort)
                    if paar is not None:
                        gefunden.update(paar[0])
                        for n, h in zip(paar[0], paar[1], strict=True):
                            anzahl[n] = anzahl.get(n, 0.0) + faktor * h
                nummern = gefunden if nummern is None else nummern & gefunden
            tf = {n: anzahl[n] / max(1, len(b.varianten[0].stamm.split())) for n in nummern or ()}
        else:
            for v in b.varianten:
                for wort, gewicht in self._formen(v).items():
                    for postings, faktor in ((self._text.liste, 1.0), (self._titel.liste, GEWICHT_TITEL)):
                        paar = postings.get(wort)
                        if paar is None:
                            continue
                        g = v.gewicht * gewicht * faktor
                        for n, h in zip(paar[0], paar[1], strict=True):
                            tf[n] = tf.get(n, 0.0) + g * h
        liste = self._liste
        if arten is not None or self._luecken:
            tf = {n: w for n, w in tf.items() if (e := liste[n]) is not None and (arten is None or e.art in arten)}
        return tf

    def woerter(
        self,
        a: Anfrage,
        arten: frozenset[str] | None = None,
        *,
        unscharf: bool = True,
        texte: Textquelle | None = None,
    ) -> list[tuple[Eintrag, float]]:
        """Treffer nach Wörtern, absteigend nach Punkten (BM25 mit Titelgewicht und Abdeckung aller Begriffe).

        Phrasen sind Pflicht. Ihre Folge wird am Text der Kandidaten geprüft, den ``texte`` liefert; ohne
        ``texte`` genügt es, dass alle Wörter der Phrase vorkommen.
        """
        if a.leer or not self.eintraege:
            return []
        begriffe = list(a.begriffe)
        haeufigkeiten = [self._zaehlen(b, arten) for b in begriffe]
        if unscharf:
            for i, b in enumerate(begriffe):
                if haeufigkeiten[i] or b.phrase:
                    continue
                naehe = self._unscharf(b.varianten[0].stamm)[:8]
                if naehe:
                    begriffe[i] = Begriff(b.wort, tuple(Variante(w, GEWICHT_UNSCHARF, False) for w in naehe))
                    haeufigkeiten[i] = self._zaehlen(begriffe[i], arten)
        liste = self._liste
        for i, b in enumerate(begriffe):
            if b.phrase and texte is not None and haeufigkeiten[i]:
                haeufigkeiten[i] = self._phrase_pruefen(b, haeufigkeiten[i], texte)
        anzahl = (
            len(self.eintraege) if arten is None else sum(1 for e in self.eintraege.values() if e.art in arten)
        ) or 1
        mittel = self.mittlere_laenge
        punkte: dict[int, float] = {}
        getroffen: dict[int, int] = {}
        for tf_je in haeufigkeiten:
            df = len(tf_je)
            if not df:
                continue
            idf = math.log(1 + (anzahl - df + 0.5) / (df + 0.5))
            for n, tf in tf_je.items():
                laenge = liste[n].laenge  # type: ignore[union-attr]
                norm = 1 - B + B * laenge / mittel
                punkte[n] = punkte.get(n, 0.0) + idf * tf * (K1 + 1) / (tf + K1 * norm)
                getroffen[n] = getroffen.get(n, 0) + 1
        gesamt = len(begriffe)
        pflicht = [tf for tf, b in zip(haeufigkeiten, begriffe, strict=True) if b.phrase]
        ergebnis: list[tuple[Eintrag, float]] = [
            (e, wert * (getroffen[n] / gesamt) ** 2)
            for n, wert in punkte.items()
            if (e := liste[n]) is not None and all(n in tf for tf in pflicht)
        ]
        ergebnis.sort(key=lambda t: (-t[1], t[0].titel))
        return ergebnis

    def _phrase_pruefen(self, b: Begriff, tf: dict[int, float], texte: Textquelle) -> dict[int, float]:
        """Nur Einträge, deren Text (oder Titel) die Folge enthält; höchstens ``MAX_PHRASE`` Kandidaten, die besten
        zuerst. Die Häufigkeit bleibt die der Wörter (``_zaehlen``)."""
        folge = b.varianten[0].stamm
        nummern = sorted(tf, key=lambda n: -tf[n])[:MAX_PHRASE]
        eintraege = {n: e for n in nummern if (e := self._liste[n]) is not None}
        geladen = texte([e.schluessel for e in eintraege.values()])
        return {
            n: tf[n]
            for n, e in eintraege.items()
            if enthaelt_phrase(e.titel, folge) or enthaelt_phrase(geladen.get(e.schluessel, ""), folge)
        }

    # --- Bedeutung ---

    def _vektorliste(self) -> tuple[list[int], list[Vektor], list[Eintrag]]:
        if self._vektoren is None:
            bits: list[int] = []
            vektoren: list[Vektor] = []
            besitzer: list[Eintrag] = []
            for e in self.eintraege.values():
                for v in e.vektoren:
                    bits.append(v.bits)
                    vektoren.append(v)
                    besitzer.append(e)
            self._vektoren = (bits, vektoren, besitzer)
        return self._vektoren

    def bedeutung(
        self,
        abfrage: Sequence[float],
        modell: str,
        arten: frozenset[str] | None = None,
        *,
        schwelle: float = 0.0,
        anzahl: int = BEDEUTUNG_TREFFER,
    ) -> list[tuple[Eintrag, float, Vektor]]:
        """Treffer nach Bedeutung: Vorauswahl über die Hamming-Distanz, dann Kosinus; je Eintrag der beste Abschnitt."""
        bits, vektoren, besitzer = self._vektorliste()
        if not bits:
            return []
        q_bits, q_werte, q_norm = _abfragevektor(abfrage)
        abstand = [(b ^ q_bits).bit_count() for b in bits]
        if len(abstand) > VORAUSWAHL:
            grenze = sorted(abstand)[VORAUSWAHL]
            naechste = [i for i, d in enumerate(abstand) if d <= grenze][: VORAUSWAHL * 2]
        else:
            naechste = list(range(len(abstand)))
        beste: dict[str, tuple[Eintrag, float, Vektor]] = {}
        for i in naechste:
            e = besitzer[i]
            if e.modell != modell or (arten is not None and e.art not in arten):
                continue
            wert = kosinus(q_werte, q_norm, vektoren[i])
            if wert < schwelle:
                continue
            bisher = beste.get(e.schluessel)
            if bisher is None or wert > bisher[1]:
                beste[e.schluessel] = (e, wert, vektoren[i])
        return sorted(beste.values(), key=lambda t: -t[1])[:anzahl]

    def suchen(
        self,
        a: Anfrage,
        *,
        arten: frozenset[str] | None = None,
        abfragevektor: Sequence[float] | None = None,
        modell: str = "",
        schwelle: float = 0.0,
        texte: Textquelle | None = None,
    ) -> list[Fund]:
        """Wörter und Bedeutung zusammen, verschmolzen nach Reciprocal Rank Fusion."""
        nach_wort = self.woerter(a, arten, texte=texte)
        nach_bedeutung = self.bedeutung(abfragevektor, modell, arten, schwelle=schwelle) if abfragevektor else []
        punkte: dict[str, float] = {}
        quelle: dict[str, str] = {}
        abschnitt: dict[str, Vektor] = {}
        eintraege: dict[str, Eintrag] = {}
        for rang, (e, _wert) in enumerate(nach_wort):
            punkte[e.schluessel] = 1 / (RRF_K + rang + 1)
            quelle[e.schluessel] = "wort"
            eintraege[e.schluessel] = e
        for rang, (e, _wert, v) in enumerate(nach_bedeutung):
            punkte[e.schluessel] = punkte.get(e.schluessel, 0.0) + 1 / (RRF_K + rang + 1)
            quelle[e.schluessel] = "beides" if e.schluessel in quelle else "bedeutung"
            abschnitt[e.schluessel] = v
            eintraege[e.schluessel] = e
        reihenfolge = sorted(punkte, key=lambda k: -punkte[k])
        return [Fund(eintraege[k], punkte[k], quelle[k], abschnitt.get(k)) for k in reihenfolge]


def _ein_fehler(a: str, b: str) -> bool:
    """Genau ein Tippfehler zwischen ``a`` und ``b`` (Damerau-Levenshtein-Abstand 1)."""
    if a == b:
        return False
    if len(a) == len(b):
        unterschiede = [i for i in range(len(a)) if a[i] != b[i]]
        if len(unterschiede) == 1:
            return True
        return (
            len(unterschiede) == 2
            and unterschiede[1] == unterschiede[0] + 1
            and a[unterschiede[0]] == b[unterschiede[1]]
            and a[unterschiede[1]] == b[unterschiede[0]]
        )
    kurz, lang = (a, b) if len(a) < len(b) else (b, a)
    return any(lang[:i] + lang[i + 1 :] == kurz for i in range(len(lang)))


# --- Ausschnitt -----------------------------------------------------------------------------------------------

_ERSATZ: Final = {"a": "(?:a|ä|ae)", "o": "(?:o|ö|oe)", "u": "(?:u|ü|ue)", "s": "(?:s|ß)"}


def _stamm_muster(s: str) -> str:
    return "".join(_ERSATZ.get(z, re.escape(z)) for z in s)


def _phrase_muster(stammfolge: str) -> str:
    """Wörter der Phrase in Folge; dazwischen dürfen bis zu drei Füllwörter stehen, die der Index nicht kennt."""
    woerter = [_stamm_muster(w) + r"\w*" for w in stammfolge.split()]
    return r"\b" + r"(?:\W+\w+){0,3}?\W+".join(woerter)


@lru_cache(maxsize=256)
def _muster_fuer(teile: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile("|".join(teile), re.IGNORECASE)


def _muster(a: Anfrage) -> re.Pattern[str] | None:
    """Muster für die Fundstellen im Originaltext (Umlaute und ß beachtet): Wortanfänge, bei Stämmen ab
    ``INNEN_AB`` Zeichen auch Teile eines Wortes, Phrasen als Ganzes. Getroffen wird nur der Kern; ``_fundstellen``
    erweitert ihn auf das ganze Wort (beliebige Wortzeichen vor dem Kern machten die Suche in langen Texten langsam)."""
    teile: set[str] = set()
    for b in a.begriffe:
        for v in b.varianten:
            if b.phrase:
                teile.add(_phrase_muster(v.stamm))
            elif " " not in v.stamm:
                teile.add(("" if v.innen else r"\b") + _stamm_muster(v.stamm))
    if not teile:
        return None
    return _muster_fuer(tuple(sorted(teile, key=lambda t: (-len(t), t))))


def _fundstellen(text: str, muster: re.Pattern[str]) -> Iterable[tuple[int, int]]:
    """Fundstellen, auf ganze Wörter erweitert, ohne Überlappung."""
    ende_bisher = 0
    for treffer in muster.finditer(text):
        anfang, ende = treffer.start(), treffer.end()
        if anfang == ende or anfang < ende_bisher:
            continue
        while anfang > ende_bisher and text[anfang - 1].isalnum():
            anfang -= 1
        while ende < len(text) and text[ende].isalnum():
            ende += 1
        ende_bisher = ende
        yield anfang, ende


def enthaelt_phrase(text: str, stammfolge: str) -> bool:
    """Steht die Stammfolge einer Phrase im Originaltext (Füllwörter dazwischen erlaubt)?"""
    return _muster_fuer((_phrase_muster(stammfolge),)).search(text) is not None


def markieren(text: str, a: Anfrage) -> list[tuple[str, bool]]:
    """Text in Teile mit Markierung der Fundstellen (für Titel)."""
    muster = _muster(a)
    return _teile(text, muster) if muster else [(text, False)]


def _teile(text: str, muster: re.Pattern[str]) -> list[tuple[str, bool]]:
    teile: list[tuple[str, bool]] = []
    pos = 0
    for anfang, ende in _fundstellen(text, muster):
        if anfang > pos:
            teile.append((text[pos:anfang], False))
        teile.append((text[anfang:ende], True))
        pos = ende
    if pos < len(text):
        teile.append((text[pos:], False))
    return teile


def ausschnitt(
    text: str, a: Anfrage, abschnitt: Vektor | None = None, laenge: int = AUSSCHNITT
) -> list[tuple[str, bool]]:
    """Ausschnitt des Textes um die erste Fundstelle; bei Treffern nur nach Bedeutung der passende Abschnitt."""
    if not text:
        return []
    muster = _muster(a)
    treffer = next(iter(_fundstellen(text, muster)), None) if muster else None
    if treffer is not None:
        mitte = treffer[0]
    elif abschnitt is not None:
        mitte = abschnitt.anfang + laenge // 3
    else:
        mitte = 0
    anfang = max(0, mitte - laenge // 3)
    if anfang:
        leer = text.rfind(" ", 0, anfang)
        anfang = leer + 1 if leer >= 0 and anfang - leer < 30 else anfang
    ende = min(len(text), anfang + laenge)
    if ende < len(text):
        leer = text.rfind(" ", anfang, ende)
        ende = leer if leer > anfang + laenge // 2 else ende
    stueck = " ".join(text[anfang:ende].split())
    teile = _teile(stueck, muster) if muster else [(stueck, False)]
    if anfang > 0:
        teile.insert(0, ("… ", False))
    if ende < len(text):
        teile.append((" …", False))
    return teile
