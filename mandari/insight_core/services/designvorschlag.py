# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vorschlag für das Erscheinungsbild eines Kommunenportals aus der Website der Kommune (Epic #2040).

Liest die Startseite der Kommune und ihre Stylesheets und schlägt vor, was dort zu erkennen ist: Hauptfarbe, Farbe von
Kopf und Fuß, Schrift, Ecken, Logo, Symbol und die Pflichtlinks. Der Vorschlag ist ein Ausgangspunkt für die
Einrichtung, keine Kopie: Übernommen wird er erst nach Durchsicht im Admin (``uebernehmen``), danach zeigt ihn die
Vorschau. Ein freigeschaltetes Portal ändert er nie.

Abruf: Eine Person stößt ihn im Admin an, der Auftrag läuft im Worker (``insight_core.background_tasks``). Er holt eine
Seite, höchstens ``MAX_STILE`` Stylesheets und zwei Bilder, mit der Kennung von mandari, höchstens eine Anfrage je
Sekunde, zusammen mit Weiterleitungen höchstens ``MAX_ANFRAGEN`` und nur von öffentlichen Adressen (``safe_fetch``,
streng). Fremdes HTML und CSS wird nur gelesen, nie ausgeliefert; ein SVG-Logo mit aktiven Inhalten fällt weg.
"""

from __future__ import annotations

import html
import logging
import re
import time
from collections import Counter
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass, field
from html.parser import HTMLParser
from io import BytesIO
from itertools import islice
from pathlib import PurePosixPath
from typing import Any, Final
from urllib.parse import urldefrag, urljoin, urlsplit

import httpx
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.validators import URLValidator
from django.db import transaction
from django.utils import timezone

from apps.common import schriften

from ..farbskala import hex_zu_rgb, leuchtdichte
from ..models_portal import ORDNER, Kommunenportal
from .robots import USER_AGENT
from .safe_fetch import DeadlineExceededError, TooLargeError, guarded_client

logger = logging.getLogger(__name__)

MAX_STILE: Final = 6
#: Startseite, Stylesheets und Bilder, dazu Spielraum für Weiterleitungen (etwa auf ``www.``)
MAX_ANFRAGEN: Final = 12
MAX_WEITERLEITUNGEN: Final = 5
MAX_BYTES: Final = 2 * 1024 * 1024
MAX_BILD_BYTES: Final = 1024 * 1024
GESAMT_SEKUNDEN: Final = 60.0
PAUSE_SEKUNDEN: Final = 1.0
_TIMEOUTS: Final = {"connect": 5.0, "read": 15.0, "write": 5.0, "pool": 5.0}
#: Grenzen beim Lesen: Regeln insgesamt und Zeichen je Angabe
MAX_REGELN: Final = 30_000
MAX_WERT: Final = 500

#: Bildarten je Verwendung, passend zu den Dateiarten, die das Feld am Portal annimmt
_LOGOARTEN: Final = {
    "image/svg+xml": ".svg",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}
_SYMBOLARTEN: Final = {
    "image/svg+xml": ".svg",
    "image/png": ".png",
    "image/x-icon": ".ico",
    "image/vnd.microsoft.icon": ".ico",
}
_AKTIVES_SVG: Final = re.compile(
    r"<\s*(?:[\w.-]+:)?(script|foreignobject|iframe|embed|object|handler)\b|\son[a-z]+\s*=|javascript:|<!entity|"
    r"(?:href|src)\s*=\s*[\"']\s*(?!#|data:image/)",
    re.IGNORECASE,
)
_KODIERUNG: Final = re.compile(r"\s*<\?xml[^>]*?\sencoding\s*=\s*[\"']([^\"']*)", re.IGNORECASE)
#: Kodierungen, die die Prüfung genauso liest wie der Browser; ältere Zeichenprogramme schreiben noch ISO-8859-1
_SVG_KODIERUNGEN: Final = {
    "utf-8": "utf-8-sig",
    "us-ascii": "utf-8-sig",
    "iso-8859-1": "latin-1",
    "iso-8859-15": "latin-1",
    "windows-1252": "latin-1",
}


def svg_ist_aktiv(inhalt: bytes) -> bool:
    """
    Trägt ein SVG Skripte, eingebettete Dokumente oder Verweise nach außen? Dann ist es kein Logo für das Portal.

    Ein SVG in einer anderen Kodierung (etwa UTF-16) gilt ebenfalls als aktiv: Die Prüfung läse sonst einen anderen Text
    als der Browser.
    """
    angabe = _KODIERUNG.match(inhalt.removeprefix(b"\xef\xbb\xbf").decode("latin-1"))
    kodierung = _SVG_KODIERUNGEN.get(angabe.group(1).strip().lower() if angabe else "utf-8")
    if kodierung is None or b"\0" in inhalt:
        return True
    try:
        text = inhalt.decode(kodierung)
    except UnicodeDecodeError:
        return True
    return any(_AKTIVES_SVG.search(fassung) is not None for fassung in (text, html.unescape(text)))


#: Linktext auf der Website → Feld des Portals
_LINKFELDER: Final = (
    ("impressum_url", re.compile(r"^impressum\b", re.IGNORECASE)),
    ("datenschutz_url", re.compile(r"^(hinweise? zum )?datenschutz", re.IGNORECASE)),
    ("barrierefreiheit_url", re.compile(r"^(erklärung zur )?(digitalen )?barrierefreiheit", re.IGNORECASE)),
    ("kontakt_url", re.compile(r"^kontakt\b", re.IGNORECASE)),
    ("leichte_sprache_url", re.compile(r"^leichte sprache", re.IGNORECASE)),
    ("gebaerdensprache_url", re.compile(r"^(deutsche )?gebärdensprache", re.IGNORECASE)),
)

#: Vorgabefarben verbreiteter Baukästen: Sie stehen in fast jedem Stylesheet, meist ohne auf der Seite zu erscheinen
_BAUKASTEN: Final = frozenset(
    {
        *("#0d6efd", "#007bff", "#0056b3", "#0069d9", "#0a58ca", "#0b5ed7", "#6610f2", "#6f42c1", "#d63384"),
        *("#e83e8c", "#dc3545", "#fd7e14", "#ffc107", "#28a745", "#198754", "#20c997", "#17a2b8", "#0dcaf0"),
        *("#337ab7", "#23527c", "#5cb85c", "#5bc0de", "#f0ad4e", "#d9534f", "#0000ee", "#551a8b", "#0073aa"),
    }
)
#: Systemschrift des Geräts oder Symbolschrift: keine Schrift, die ein Portal übernehmen könnte
_KEINE_HAUSSCHRIFT: Final = re.compile(
    r"^(system-ui|-apple-system|blinkmacsystemfont|ui-|(sans-)?serif$|segoe ui)|icon|glyph|awesome|symbol",
    re.IGNORECASE,
)
#: Verbreitete Schriften, zu denen mandari eine verwandte mitliefert (Carlito ist aus Lato entstanden, Noto Sans aus
#: Open Sans)
_AEHNLICH: Final = {
    "lato": "Carlito",
    "noto sans": "Open Sans",
    "source sans pro": "Open Sans",
    "source sans 3": "Open Sans",
}
_MARKE: Final = re.compile(r"primary|brand|haupt|main|accent|akzent|marke|corporate|theme", re.IGNORECASE)
_KOPF: Final = re.compile(r"(^|[^a-z])(header|kopf|navbar|masthead|topbar|site-?head|page-?head)", re.IGNORECASE)
_FUSS: Final = re.compile(r"(^|[^a-z])(footer|fuss|site-?foot|page-?foot)", re.IGNORECASE)
_KNOPF: Final = re.compile(r"(^|[^a-z])(button|btn|cta|submit)", re.IGNORECASE)
_LINK: Final = re.compile(r"(^|[\s,>])a(?![\w-])", re.IGNORECASE)
_GRUNDTEXT: Final = re.compile(r"(^|,)\s*(html|body|:root|\*)\s*(,|$)", re.IGNORECASE)
_UEBERSCHRIFT: Final = re.compile(r"(^|[\s,])h[1-3](?![\w-])", re.IGNORECASE)

_VARIABLE: Final = re.compile(r"var\(\s*(--[\w-]+)\s*(?:,([^()]*))?\)")
_FARBWERT: Final = re.compile(r"#[0-9a-f]{3,8}\b|rgba?\([^()]*\)", re.IGNORECASE)
_LAENGE: Final = re.compile(r"^(\d+(?:\.\d+)?|\.\d+)(px|rem|em|%)?")


@dataclass
class _Seite(HTMLParser):
    """Was die Startseite an Hinweisen trägt: Stylesheets, Symbole, Farbe, Logo-Kandidaten und beschriftete Links."""

    stile: list[str] = field(default_factory=list)
    eingebettet: list[str] = field(default_factory=list)
    symbole: list[tuple[int, str]] = field(default_factory=list)
    bilder: list[tuple[int, str]] = field(default_factory=list)
    links: list[tuple[str, str]] = field(default_factory=list)
    farbe: str = ""
    basis: str = ""

    def __post_init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._offen: list[str] = []
        self._im_stil = False
        self._link: str | None = None
        self._text: list[str] = []
        self._ersatz = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        werte = {name: wert or "" for name, wert in attrs}
        kennung = " ".join(werte.get(name, "") for name in ("class", "id", "alt", "src", "title")).lower()
        if tag == "base":
            self.basis = werte.get("href", "")
        elif tag == "link":
            self._verweis(werte)
        elif tag == "meta" and werte.get("name", "").lower() == "theme-color":
            self.farbe = self.farbe or werte.get("content", "")
        elif tag == "style":
            self._im_stil = True
        elif tag == "a" and werte.get("href"):
            self._link, self._text = werte["href"], []
            self._ersatz = werte.get("aria-label") or werte.get("title", "")
        elif tag == "img" and werte.get("src"):
            punkte = 4 * ("logo" in kennung) + 2 * ("wappen" in kennung) + 2 * ("header" in self._offen)
            if punkte >= 2:
                self.bilder.append((punkte + (".svg" in werte["src"].lower()), werte["src"]))
        if tag in ("header", "footer", "nav"):
            self._offen.append(tag)

    def _verweis(self, werte: dict[str, str]) -> None:
        art, ziel = werte.get("rel", "").lower().split(), werte.get("href", "")
        if not ziel:
            return
        if "stylesheet" in art and "print" not in werte.get("media", "").lower():
            self.stile.append(ziel)
        elif "icon" in art or "apple-touch-icon" in art:
            groesse = re.match(r"(\d+)", werte.get("sizes", ""))
            punkte = 1000 if ziel.lower().endswith(".svg") else int(groesse.group(1)) if groesse else 16
            self.symbole.append((punkte, ziel))

    def handle_endtag(self, tag: str) -> None:
        if tag == "style":
            self._im_stil = False
        elif tag == "a" and self._link is not None:
            # Symbol ohne Text („Leichte Sprache“ als Bild): Beschriftung aus aria-label oder title
            text = " ".join(" ".join(self._text).split()) or self._ersatz.strip()
            if text:
                self.links.append((text, self._link))
            self._link = None
        elif self._offen and tag == self._offen[-1]:
            self._offen.pop()

    def handle_data(self, data: str) -> None:
        if self._im_stil:
            self.eingebettet.append(data)
        elif self._link is not None:
            self._text.append(data)


# ---------------------------------------------------------------------------
# Farben, Schrift und Ecken aus dem CSS lesen
# ---------------------------------------------------------------------------


def farbe_lesen(wert: str) -> str | None:
    """Farbe als ``#rrggbb``; ``None`` für durchscheinende und alles, was keine einfache Farbe ist."""
    text = wert.strip().lower()
    if re.fullmatch(r"#[0-9a-f]{3}", text):
        return "#" + "".join(zeichen * 2 for zeichen in text[1:])
    if re.fullmatch(r"#[0-9a-f]{6}(ff)?", text):
        return text[:7]
    treffer = re.fullmatch(r"rgba?\(([^)]*)\)", text)
    if treffer is None:
        return None
    teile = [teil for teil in re.split(r"[\s,/]+", treffer.group(1).strip()) if teil]
    if len(teile) not in (3, 4) or not all(re.fullmatch(r"\d{1,3}", teil) for teil in teile[:3]):
        return None
    if len(teile) == 4 and teile[3] not in ("1", "1.0", "100%"):
        return None
    kanaele = [min(int(teil), 255) for teil in teile[:3]]
    return "#{:02x}{:02x}{:02x}".format(*kanaele)


def _buntheit(farbe: str) -> int:
    """Abstand zwischen stärkstem und schwächstem Kanal: 0 für Grau, 255 für reine Farben."""
    kanaele = hex_zu_rgb(farbe)
    return max(kanaele) - min(kanaele)


def _farbton(farbe: str) -> float:
    import colorsys

    r, g, b = hex_zu_rgb(farbe)
    return colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)[0] * 360


def _abstand(a: str, b: str) -> float:
    unterschied = abs(_farbton(a) - _farbton(b))
    return min(unterschied, 360 - unterschied)


def _ohne_kommentare(css: str) -> str:
    teile, stelle = [], 0
    while (anfang := css.find("/*", stelle)) >= 0:
        teile.append(css[stelle:anfang])
        ende = css.find("*/", anfang + 2)
        # Offener Kommentar: wie im Browser gehört der Rest dazu
        stelle = ende + 2 if ende >= 0 else len(css)
    return "".join([*teile, css[stelle:]])


def _regeln(css: str) -> Iterator[tuple[str, dict[str, str]]]:
    """
    Regeln mit ihren Angaben, auch aus ``@media``-Blöcken; ``@font-face`` und Ähnliches bleiben außen vor.

    Ein Durchgang über den Text, die Laufzeit wächst also nur mit seiner Länge. Angaben über ``MAX_WERT`` Zeichen
    (eingebettete Bilder) fallen weg.
    """
    for block in _ohne_kommentare(css).split("}"):
        davor, klammer, inhalt = block.rpartition("{")
        # Vor der Auswahl können Angaben ohne Block stehen (``@charset "utf-8";``) oder die Klammer von ``@media``
        auswahl = davor.rpartition("{")[2].rpartition(";")[2].strip()
        if not klammer or not auswahl or auswahl.startswith("@"):
            continue
        angaben = {}
        for angabe in inhalt.split(";"):
            name, trenner, wert = angabe.partition(":")
            if trenner and len(wert) <= MAX_WERT:
                angaben[name.strip().lower()] = wert.replace("!important", "").strip()
        yield auswahl, angaben


def _aufloesen(wert: str, variablen: dict[str, str]) -> str:
    """
    ``var(--x)`` durch den Wert der Variablen ersetzen, über höchstens fünf Stufen; leer, wenn der Wert dabei über
    ``MAX_WERT`` Zeichen wächst (Variablen, die sich gegenseitig einsetzen).
    """
    for _ in range(5):
        if "var(" not in wert:
            break
        wert = _VARIABLE.sub(lambda t: variablen.get(t.group(1), (t.group(2) or "").strip()), wert)
        if len(wert) > MAX_WERT:
            return ""
    return wert


@dataclass
class _Funde:
    haupt: Counter[str] = field(default_factory=Counter)
    kopf: Counter[str] = field(default_factory=Counter)
    fuss: Counter[str] = field(default_factory=Counter)
    ecken: Counter[str] = field(default_factory=Counter)
    schrift: str = ""
    ueberschrift: str = ""


def _ecken(wert: str) -> str | None:
    treffer = _LAENGE.match(wert)
    if treffer is None or treffer.group(2) == "%":
        return None
    pixel = float(treffer.group(1)) * (16 if treffer.group(2) in ("rem", "em") else 1)
    if pixel == 0:
        return str(Kommunenportal.Ecken.ECKIG)
    return str(Kommunenportal.Ecken.LEICHT if pixel <= 5 else Kommunenportal.Ecken.RUND)


def css_auswerten(css: str) -> _Funde:
    """Farben nach ihrer Rolle zählen (Marke, Kopf, Fuß), dazu Schriften und die Ecken der Knöpfe."""
    regeln = list(islice(_regeln(css), MAX_REGELN))
    variablen = {name: wert for _, angaben in regeln for name, wert in angaben.items() if name.startswith("--")}
    funde = _Funde()
    for name, wert in variablen.items():
        farbe = farbe_lesen(_aufloesen(wert, variablen))
        if farbe and _MARKE.search(name):
            funde.haupt[farbe] += 6
    for auswahl, angaben in regeln:
        flaeche = _aufloesen(angaben.get("background-color") or angaben.get("background", ""), variablen)
        treffer = _FARBWERT.search(flaeche)
        hintergrund = farbe_lesen(treffer.group(0)) if treffer else None
        text = farbe_lesen(_aufloesen(angaben.get("color", ""), variablen))
        knopf = bool(_KNOPF.search(auswahl))
        if hintergrund:
            if _KOPF.search(auswahl):
                funde.kopf[hintergrund] += 2
            if _FUSS.search(auswahl):
                funde.fuss[hintergrund] += 2
            funde.haupt[hintergrund] += 4 if knopf or _MARKE.search(auswahl) else 1
        if text:
            funde.haupt[text] += 3 if _LINK.search(auswahl) or _UEBERSCHRIFT.search(auswahl) else 1
        if knopf and "border-radius" in angaben:
            ecken = _ecken(_aufloesen(angaben["border-radius"], variablen))
            if ecken:
                funde.ecken[ecken] += 1
        familie = _aufloesen(angaben.get("font-family", ""), variablen)
        if familie and familie not in ("inherit", "initial", "unset"):
            if _GRUNDTEXT.search(auswahl):
                funde.schrift = funde.schrift or familie
            elif _UEBERSCHRIFT.search(auswahl):
                funde.ueberschrift = funde.ueberschrift or familie
    return funde


def _haupt_und_zweite(haeufigkeit: Counter[str], theme: str | None, flaechen: Collection[str] = ()) -> tuple[str, str]:
    """
    Hauptfarbe und eine zweite mit deutlich anderem Farbton; Grau und Baukastenfarben zählen nicht. ``flaechen`` (Kopf
    und Fuß) scheiden als zweite aus: Sie wird der Streifen unter dem Kopf und wäre darauf nicht zu sehen.
    """
    gewichte: Counter[str] = Counter()
    for farbe, anzahl in haeufigkeit.items():
        if farbe not in _BAUKASTEN and _buntheit(farbe) >= 60:
            gewichte[farbe] = anzahl
    if theme and _buntheit(theme) >= 40:
        gewichte[theme] += 10 + max(gewichte.values(), default=0) // 2
    folge = [farbe for farbe, _ in gewichte.most_common()]
    if not folge:
        return "", ""
    haupt = folge[0]
    staerke = gewichte[haupt]
    zweite = next(
        (f for f in folge[1:] if f not in flaechen and _abstand(haupt, f) >= 40 and gewichte[f] * 8 >= staerke), ""
    )
    return haupt, zweite


def _flaeche(haeufigkeit: Counter[str]) -> str:
    """Häufigste Fläche von Kopf oder Fuß; fast weiße heißt: Vorgabe des Portals (leer)."""
    for farbe, _ in haeufigkeit.most_common():
        return "" if leuchtdichte(hex_zu_rgb(farbe)) > 0.85 else farbe
    return ""


def _schrift(stapel: str) -> tuple[str, str]:
    """Mitgelieferte Schrift, die dem Stapel am nächsten kommt, und der Hinweis, wenn es nicht die der Website ist."""
    namen = [teil.strip().strip("\"'") for teil in stapel.split(",") if teil.strip()]
    if not namen or _KEINE_HAUSSCHRIFT.search(namen[0]):
        return "", ""
    gefunden = None
    for name in namen:
        schrift = schriften.finden(_AEHNLICH.get(name.casefold(), name))
        if schrift is not None and schrift.art != "dicktengleich":
            gefunden = schrift
            break
    if gefunden is not None and gefunden == schriften.finden(namen[0]):
        return gefunden.schluessel, ""
    ersatz = f"Vorgeschlagen ist dafür {gefunden.name}. " if gefunden is not None else ""
    hinweis = f"Die Website nutzt die Schrift „{namen[0]}“, die mandari nicht mitliefert. {ersatz}"
    return gefunden.schluessel if gefunden is not None else "", f"{hinweis}Mit Lizenz lässt sie sich hochladen."


# ---------------------------------------------------------------------------
# Abruf
# ---------------------------------------------------------------------------


class AbrufgrenzeError(Exception):
    """Zu viele Anfragen oder Weiterleitungen für einen Vorschlag."""


#: Womit ein Abruf scheitern kann, ohne dass es ein Fehler in mandari wäre
ABRUFFEHLER: Final = (httpx.HTTPError, httpx.InvalidURL, TooLargeError, DeadlineExceededError, AbrufgrenzeError)


class _Abruf:
    """Wenige Abrufe nacheinander, mit Abstand, Größen- und Gesamtzeitgrenze; Weiterleitungen zählen mit."""

    def __init__(
        self,
        transport: httpx.BaseTransport | None = None,
        schlafen: Callable[[float], None] = time.sleep,
        uhr: Callable[[], float] = time.monotonic,
    ) -> None:
        extra: dict[str, Any] = {"transport": transport} if transport is not None else {}
        self._client = guarded_client(
            strict=True,
            follow_redirects=False,
            headers={"User-Agent": USER_AGENT, "Accept-Language": "de"},
            **extra,
        )
        self._uhr = uhr
        self._ende = uhr() + GESAMT_SEKUNDEN
        self._schlafen = schlafen
        self._anfragen = 0

    def __enter__(self) -> _Abruf:
        return self

    def __exit__(self, *args: object) -> None:
        self._client.close()

    def holen(self, url: str, max_bytes: int = MAX_BYTES) -> tuple[bytes, str, str]:
        """Inhalt, Art und endgültige Adresse; wirft einen Fehler aus ``ABRUFFEHLER``."""
        for _ in range(MAX_WEITERLEITUNGEN + 1):
            zeitgrenzen = self._naechste_anfrage()
            with self._client.stream("GET", url, timeout=zeitgrenzen) as antwort:
                # Jede Weiterleitung ist eine eigene Anfrage: mit Abstand, gezählt und mit geprüftem Ziel
                if antwort.next_request is not None:
                    url = str(antwort.next_request.url)
                    continue
                antwort.raise_for_status()
                puffer = BytesIO()
                for stueck in antwort.iter_bytes():
                    puffer.write(stueck)
                    if puffer.tell() > max_bytes:
                        raise TooLargeError
                    self._restzeit()
                art = antwort.headers.get("content-type", "").split(";")[0].strip().lower()
                return puffer.getvalue(), art, str(antwort.url)
        raise AbrufgrenzeError

    def _naechste_anfrage(self) -> httpx.Timeout:
        """Vor jeder Anfrage: zählen, Abstand halten und die Zeitgrenzen auf den Rest der Gesamtzeit kürzen."""
        if self._anfragen >= MAX_ANFRAGEN:
            raise AbrufgrenzeError
        if self._anfragen:
            self._restzeit(PAUSE_SEKUNDEN)
            self._schlafen(PAUSE_SEKUNDEN)
        self._anfragen += 1
        rest = self._restzeit()
        return httpx.Timeout(**{name: min(wert, rest) for name, wert in _TIMEOUTS.items()})

    def _restzeit(self, bedarf: float = 0.0) -> float:
        rest = self._ende - self._uhr()
        if rest <= bedarf:
            raise DeadlineExceededError
        return rest


def _versuchen(abruf: _Abruf, url: str, max_bytes: int = MAX_BYTES) -> tuple[bytes, str] | None:
    """Nebensächliches (Stylesheet, Bild) laden; scheitert es, geht es ohne weiter."""
    try:
        inhalt, art, _ = abruf.holen(url, max_bytes)
    except ABRUFFEHLER as fehler:
        logger.info("Designvorschlag: %s nicht geladen (%s)", urlsplit(url).hostname, type(fehler).__name__)
        return None
    return inhalt, art


def _bild_ablegen(
    abruf: _Abruf, portal: Kommunenportal, zweck: str, arten: dict[str, str], kandidaten: list[tuple[int, str]]
) -> str:
    """Bestes Bild laden, prüfen und beim Portal ablegen; Rückgabe: Name in der Ablage oder leer."""
    for _, url in sorted(kandidaten, key=lambda k: -k[0])[:1]:
        geladen = _versuchen(abruf, url, MAX_BILD_BYTES)
        if geladen is None:
            continue
        inhalt, art = geladen
        endung = arten.get(art)
        if endung is None or (endung == ".svg" and svg_ist_aktiv(inhalt)):
            continue
        name = PurePosixPath(ORDNER) / "vorschlag" / f"{portal.pk}-{zweck}{endung}"
        return str(default_storage.save(str(name), ContentFile(inhalt)))
    return ""


_ADRESSE: Final = URLValidator(schemes=["http", "https"])


def _http(basis: str, ziel: str) -> str:
    """
    Absolute http(s)-Adresse ohne Sprungmarke; leer für ``mailto:``, ``javascript:`` und alles, was die Felder des
    Portals nicht annehmen. Zugangsdaten in der Adresse sind nichts für einen öffentlichen Link.
    """
    try:
        url = urldefrag(urljoin(basis, ziel.strip())).url.replace(" ", "%20")
        _ADRESSE(url)
        return url if len(url) <= 500 and urlsplit(url).username is None else ""
    except (ValueError, ValidationError):
        return ""


def erstellen(
    portal: Kommunenportal,
    *,
    transport: httpx.BaseTransport | None = None,
    schlafen: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Website der Kommune lesen und den Vorschlag am Portal ablegen. Fehler stehen als Hinweis im Vorschlag."""
    adresse = portal.website_url or portal.body.website or ""
    vorschlag: dict[str, Any] = {"adresse": adresse, "felder": {}, "hinweise": []}
    try:
        with _Abruf(transport, schlafen) as abruf:
            _auswerten(abruf, portal, adresse, vorschlag)
    except ABRUFFEHLER as fehler:
        logger.warning("Designvorschlag für %s gescheitert: %s", portal.body_id, type(fehler).__name__)
        vorschlag["hinweise"].append(
            "Die Website ließ sich nicht lesen. Bitte Adresse prüfen oder Werte von Hand eintragen."
        )
    portal.vorschlag = vorschlag
    portal.vorschlag_am = timezone.now()
    portal.save(update_fields=["vorschlag", "vorschlag_am", "geaendert"])
    return vorschlag


def _auswerten(abruf: _Abruf, portal: Kommunenportal, adresse: str, vorschlag: dict[str, Any]) -> None:
    inhalt, _, basis = abruf.holen(adresse)
    seite = _Seite()
    seite.feed(inhalt.decode("utf-8", errors="replace"))
    basis = _http(basis, seite.basis) or basis
    css = list(seite.eingebettet)
    for ziel in [url for url in dict.fromkeys(_http(basis, stil) for stil in seite.stile) if url][:MAX_STILE]:
        geladen = _versuchen(abruf, ziel)
        if geladen is not None:
            css.append(geladen[0].decode("utf-8", errors="replace"))
    funde = css_auswerten("\n".join(css))

    kopf, fuss = _flaeche(funde.kopf), _flaeche(funde.fuss)
    haupt, zweite = _haupt_und_zweite(funde.haupt, farbe_lesen(seite.farbe), (kopf, fuss))
    felder: dict[str, str] = vorschlag["felder"]
    felder.update({"farbe": haupt, "streifen_farbe": zweite, "kopf_farbe": kopf, "fuss_farbe": fuss})
    if funde.ecken:
        felder["ecken"] = funde.ecken.most_common(1)[0][0]
    schrift, hinweis = _schrift(funde.schrift)
    ueberschrift, hinweis_ueberschrift = _schrift(funde.ueberschrift)
    felder["schrift"] = schrift
    felder["schrift_ueberschriften"] = ueberschrift if ueberschrift != schrift else ""
    vorschlag["hinweise"] += [text for text in dict.fromkeys((hinweis, hinweis_ueberschrift)) if text]
    for feld, muster in _LINKFELDER:
        felder[feld] = next(
            (url for text, ziel in seite.links if muster.match(text) and (url := _http(basis, ziel))), ""
        )
    felder["logo"] = _bild_ablegen(abruf, portal, "logo", _LOGOARTEN, _absolut(basis, seite.bilder))
    felder["favicon"] = _bild_ablegen(abruf, portal, "symbol", _SYMBOLARTEN, _absolut(basis, seite.symbole))
    vorschlag["felder"] = {feld: wert for feld, wert in felder.items() if wert}
    if not haupt:
        vorschlag["hinweise"].append(
            "Keine Hauptfarbe erkannt. Bitte aus den Gestaltungsvorgaben der Kommune eintragen."
        )
    if "logo" not in vorschlag["felder"]:
        vorschlag["hinweise"].append("Kein Logo gefunden. Bitte die Datei bei der Kommune anfragen, am besten als SVG.")


def _absolut(basis: str, kandidaten: list[tuple[int, str]]) -> list[tuple[int, str]]:
    return [(punkte, url) for punkte, ziel in kandidaten if (url := _http(basis, ziel))]


#: Felder, die ein Vorschlag setzen darf; Angaben zu Texten, Leistungen und Freischaltung nie
UEBERNEHMBAR: Final = (
    "farbe",
    "kopf_farbe",
    "streifen_farbe",
    "fuss_farbe",
    "ecken",
    "schrift",
    "schrift_ueberschriften",
    "logo",
    "favicon",
    *(feld for feld, _ in _LINKFELDER),
)
#: Diese Felder füllt ein Vorschlag nur, wenn dort noch nichts steht: Hochgeladenes und Eingetragenes geht vor
_NUR_LEERE: Final = frozenset({"logo", "favicon", *(feld for feld, _ in _LINKFELDER)})


@transaction.atomic
def uebernehmen(portal: Kommunenportal) -> list[str]:
    """
    Vorschlag in ein noch nicht freigeschaltetes Portal übernehmen; Rückgabe: Namen der geänderten Felder.

    Es gilt der Stand in der Datenbank, nicht der übergebene: Bis zur Bestätigung kann jemand das Portal freigeschaltet
    oder etwas eingetragen haben. Wirft ``ValueError`` bei einem freigeschalteten Portal: Besucher:innen sollen keine
    ungeprüfte Änderung sehen.
    """
    portal = Kommunenportal.objects.select_for_update().get(pk=portal.pk)
    if portal.aktiv:
        raise ValueError("Das Portal ist freigeschaltet")
    felder = (portal.vorschlag or {}).get("felder", {})
    geaendert = []
    for feld in UEBERNEHMBAR:
        wert = felder.get(feld)
        if not wert or (feld in _NUR_LEERE and getattr(portal, feld)):
            continue
        setattr(portal, feld, wert)
        geaendert.append(feld)
    if geaendert:
        portal.clean_fields(exclude=[f.name for f in portal._meta.fields if f.name not in geaendert])
        portal.save(update_fields=[*geaendert, "geaendert"])
    return geaendert
