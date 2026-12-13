"""
Erkannte Texte prüfen und bereinigen (Issue #940, Suche Stufe 2).

Ein Teil der Texte im Bestand ist erkennbar kaputt, und die Suche findet darin nichts:

- **Zeichensalat:** Eine Textebene ohne gültige Zuordnung der Schriftzeichen liefert Ersatzzeichen, Zeichen aus dem
  privaten Bereich, Steuerzeichen oder Wörter, deren Buchstaben verschoben sind („Gdv Dqwudj“). pypdf liest solche
  Ebenen ohne Fehler, und die Kette hielt sie bisher für ausreichend.
- **Falsche Kodierung:** UTF-8, als Windows-1252 gelesen („Ã¤“ statt „ä“, „â€ž“ statt „„“).
- **Fast leer:** Ein PDF mit Seiten, dessen Text weniger als ``MIN_ZEICHEN_JE_SEITE`` Zeichen je Seite hat (ein
  aufgestempelter Kopf auf einem Scan, eine abgebrochene Erkennung).

``befund`` stellt das fest, ohne Inhalte zu nennen (nur Grund und Kennzahl). ``bereinigen`` repariert die Kodierung
(nur Folgen, die als UTF-8 gültig sind und ein Zeichen aus dem erwarteten Bereich ergeben), löst Ligaturen auf,
entfernt weiche Trennstriche, unsichtbare Zeichen und Steuerzeichen und setzt Umlaute zusammen (NFC).
``textebene_unlesbar`` entscheidet für die Kette, ob eine Textebene trotz Text die Erkennung aus dem Bild braucht;
``besser`` vergleicht danach beide Ergebnisse, damit eine schwache Erkennung nie einen brauchbaren Text ersetzt.

Alle Regeln sind bewusst vorsichtig: Ein falscher Befund kostet eine Erkennung aus dem Bild, deren Ergebnis die Kette
nur übernimmt, wenn es besser ist. Tabellen (Haushaltspläne) und englische Texte gelten nicht als Zeichensalat.
Geprüft wird höchstens ``MAX_PRUEFZEICHEN`` Zeichen vom Anfang.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Final

#: Gründe eines Befunds (auch Werte im Protokoll der Neuerkennung)
ZEICHENSALAT: Final = "zeichensalat"
KODIERUNG: Final = "kodierung"
FAST_LEER: Final = "fast_leer"
GRUENDE: Final = (ZEICHENSALAT, KODIERUNG, FAST_LEER)

#: So viele Zeichen vom Anfang genügen für die Prüfung (der Rest ändert das Bild nicht, kostet aber Zeit)
MAX_PRUEFZEICHEN: Final = 200_000
#: Weniger Zeichen (ohne Leerraum) je Seite gelten als fast leer (wie ``textebene.MIN_PAGE_CHARS``)
MIN_ZEICHEN_JE_SEITE: Final = 20
#: Ab so vielen reparierbaren Folgen ist die Kodierung falsch (einzelne Zeichen kommen auch in echten Texten vor)
MIN_KODIERFEHLER: Final = 3
#: Anteil der Ersatz-, Privat- und Steuerzeichen an den Zeichen ohne Leerraum, ab dem der Text Zeichensalat ist
MAX_ERSATZ_ANTEIL: Final = 0.05
#: Anteil der Zeichen in Wörtern ohne Wortgestalt, ab dem der Text Zeichensalat ist (mit ``MIN_WOERTER``)
MAX_UNFOERMIG_ANTEIL: Final = 0.5
MIN_WOERTER: Final = 50
#: Lange Texte aus Wörtern ohne ein einziges häufiges Funktionswort sind verschoben (``MIN_WORTTEXT`` Wörter), wenn
#: sie wie Fließtext viele klein geschriebene Wörter haben; Namenslisten und Tabellen (fast nur Großschreibung) nicht
MIN_WORTTEXT: Final = 200
MIN_FUNKTIONSWORT_ANTEIL: Final = 0.005
MIN_KLEIN_ANTEIL: Final = 0.3
#: Gesperrter Text („D i e  S t a d t“): ab diesem Anteil einzelner Buchstaben an allen Wörtern (``MIN_WORTTEXT``)
MAX_EINZELBUCHSTABEN_ANTEIL: Final = 0.5
#: Um so viel muss die Erkennung aus dem Bild besser sein, damit sie eine Textebene ersetzt
VORSPRUNG: Final = 0.1

#: Häufige Funktionswörter (deutsch, dazu wenige englische, damit englische Anlagen nicht als Salat gelten)
_FUNKTIONSWOERTER: Final = frozenset(
    {
        "der",
        "die",
        "das",
        "den",
        "dem",
        "des",
        "ein",
        "eine",
        "einer",
        "eines",
        "einem",
        "einen",
        "und",
        "oder",
        "in",
        "im",
        "zu",
        "zum",
        "zur",
        "von",
        "vom",
        "mit",
        "für",
        "auf",
        "an",
        "am",
        "aus",
        "bei",
        "nach",
        "über",
        "ist",
        "sind",
        "wird",
        "werden",
        "wurde",
        "nicht",
        "als",
        "auch",
        "es",
        "sich",
        "dass",
        "the",
        "and",
        "of",
        "to",
        "is",
        "for",
    }
)
_LIGATUREN: Final = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
    "\ufb05": "st",
    "\ufb06": "st",
}
#: Unsichtbar: weicher Trennstrich, Breite null, Wortverbinder, Byte-Order-Mark
_UNSICHTBAR: Final = re.compile(r"[\u00ad\u200b\u200c\u200d\u2060\ufeff]")
#: Steuerzeichen außer Tabulator, Zeilenumbruch, Wagenrücklauf und Seitenvorschub
#: (Escapes im Muster statt Zeichen im String: Die Bereiche sind gewollt, U+000E–U+001F und U+007F–U+009F)
_STEUERZEICHEN: Final = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f-\x9f]")
#: Zeichen, die Windows-1252 für die Bytes 0x80–0x9F einsetzt
_CP1252_80_9F: Final = "€‚ƒ„…†‡ˆ‰Š‹ŒŽ‘’“”•–—˜™š›œžŸ"
#: Eine UTF-8-Folge, als Windows-1252 bzw. Latin-1 gelesen: Startbyte (0xC2–0xF4), dann ein bis drei Folgebytes
_FOLGEBYTE: Final = "\u0080-\u00bf" + re.escape(_CP1252_80_9F)
_KODIERFEHLER: Final = re.compile(f"[\u00c2-\u00f4][{_FOLGEBYTE}]{{1,3}}")
#: C1-Steuerzeichen: In einem richtig dekodierten Text kommen sie nicht vor, in einer falsch gelesenen Folge schon
_C1: Final = re.compile(r"[\x80-\x9f]")
#: Wortgestalt: klein, groß geschrieben, ganz in Großbuchstaben, Zahl, Abkürzung, Bindestrich-Wort
_BUCHSTABE: Final = "A-Za-zÄÖÜäöüßÀ-ÖØ-öø-ÿ"
_KLEIN: Final = "a-zäöüßà-öø-ÿ"
_WORTGESTALT: Final = re.compile(
    rf"^(?:[{_BUCHSTABE}][{_KLEIN}]*|[A-ZÄÖÜÀ-ÖØ-Þ]+[{_KLEIN}]*|[-+\u2212]?\d[\d.,:/%€-]*|[{_BUCHSTABE}]+\.|"
    rf"[{_BUCHSTABE}]+(?:[-/][{_BUCHSTABE}]+)+|[{_BUCHSTABE}]+-|[\d]+[{_BUCHSTABE}]{{1,3}})$"
)
_RAND: Final = "\"'„“”‚‘’«»()[]{}<>.,;:!?*…"
_WORT: Final = re.compile(rf"[{_BUCHSTABE}]{{2,}}")


@dataclass(frozen=True)
class Befund:
    """Grund (``GRUENDE``) und Kennzahl (Anteil bzw. Zeichen je Seite); nie Inhalte."""

    grund: str
    wert: float


@dataclass(frozen=True)
class Kennzahlen:
    """Kennzahlen eines Texts für Befund und Vergleich (``kennzahlen``)."""

    zeichen: int
    ersatz_anteil: float
    unfoermig_anteil: float
    woerter: int
    funktionswort_anteil: float
    kodierfehler: int
    #: Wörter überhaupt (durch Leerraum getrennt) und der Anteil einzelner Buchstaben daran
    teile: int = 0
    einzelbuchstaben_anteil: float = 0.0
    #: Anteil der klein geschriebenen an den Wörtern aus Buchstaben
    klein_anteil: float = 0.0

    @property
    def zeichensalat(self) -> bool:
        if self.zeichen >= 20 and self.ersatz_anteil >= MAX_ERSATZ_ANTEIL:
            return True
        if self.woerter >= MIN_WOERTER and self.unfoermig_anteil >= MAX_UNFOERMIG_ANTEIL:
            return True
        if self.teile >= MIN_WORTTEXT and self.einzelbuchstaben_anteil >= MAX_EINZELBUCHSTABEN_ANTEIL:
            return True
        return (
            self.woerter >= MIN_WORTTEXT
            and self.funktionswort_anteil < MIN_FUNKTIONSWORT_ANTEIL
            and self.klein_anteil >= MIN_KLEIN_ANTEIL
        )

    @property
    def punkte(self) -> float:
        """Brauchbarkeit von 0 (Salat) bis etwa 1,2 für den Vergleich zweier Ergebnisse (``besser``)."""
        if not self.zeichen:
            return 0.0
        return max(
            0.0,
            (1.0 - self.unfoermig_anteil)
            - 2.0 * self.ersatz_anteil
            + min(self.funktionswort_anteil, 0.2)
            - (0.5 if self.zeichensalat else 0.0),
        )


def _ersatzzeichen(zeichen: str) -> bool:
    """Ersatzzeichen, privater Bereich oder Steuerzeichen (außer Leerraum)."""
    if zeichen == "�":
        return True
    code = ord(zeichen)
    if 0xE000 <= code <= 0xF8FF:
        return True
    return unicodedata.category(zeichen) == "Cc" and not zeichen.isspace()


def _als_bytes(folge: str) -> bytes | None:
    """Zeichen zurück in die Bytes, als die sie gelesen wurden (Windows-1252, sonst Latin-1)."""
    roh = bytearray()
    for zeichen in folge:
        try:
            roh += zeichen.encode("cp1252")
        except UnicodeEncodeError:
            if ord(zeichen) > 0xFF:
                return None
            roh.append(ord(zeichen))
    return bytes(roh)


def _erwartet(zeichen: str) -> bool:
    """Ergebnis einer Reparatur, das in deutschen Texten vorkommt: Latin-1, Latin Extended-A, Satzzeichen, €."""
    code = ord(zeichen)
    return 0xA0 <= code <= 0x17F or 0x2010 <= code <= 0x203A or code in (0x20AC, 0x2122)


def _reparatur(folge: str) -> str | None:
    """Das Zeichen hinter einer falsch gelesenen UTF-8-Folge, wenn sie gültig ist und eines aus ``_erwartet``."""
    roh = _als_bytes(folge)
    if roh is None:
        return None
    try:
        neu = roh.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return neu if len(neu) == 1 and _erwartet(neu) else None


def kodierfehler(text: str) -> int:
    """Zahl der reparierbaren Folgen einer falsch gelesenen Kodierung im Text (``_reparatur``)."""
    return sum(1 for treffer in _KODIERFEHLER.finditer(text) if _reparatur(treffer.group(0)) is not None)


def kennzahlen(text: str) -> Kennzahlen:
    """Kennzahlen der ersten ``MAX_PRUEFZEICHEN`` Zeichen."""
    probe = text[:MAX_PRUEFZEICHEN]
    sichtbar = [zeichen for zeichen in probe if not zeichen.isspace()]
    ersatz = sum(1 for zeichen in sichtbar if _ersatzzeichen(zeichen))
    laenge_gesamt = 0
    laenge_unfoermig = 0
    woerter = 0
    funktion = 0
    teile = 0
    einzeln = 0
    klein = 0
    for roh in probe.split():
        wort = roh.strip(_RAND)
        if not wort:
            continue
        teile += 1
        if len(wort) == 1 and wort.isalpha():
            einzeln += 1
        laenge_gesamt += len(wort)
        if not _WORTGESTALT.match(wort):
            laenge_unfoermig += len(wort)
        if _WORT.fullmatch(wort):
            woerter += 1
            klein += wort[0].islower()
            if wort.lower() in _FUNKTIONSWOERTER:
                funktion += 1
    return Kennzahlen(
        zeichen=len(sichtbar),
        ersatz_anteil=ersatz / len(sichtbar) if sichtbar else 0.0,
        unfoermig_anteil=laenge_unfoermig / laenge_gesamt if laenge_gesamt else 0.0,
        woerter=woerter,
        funktionswort_anteil=funktion / woerter if woerter else 0.0,
        kodierfehler=kodierfehler(probe),
        teile=teile,
        einzelbuchstaben_anteil=einzeln / teile if teile else 0.0,
        klein_anteil=klein / woerter if woerter else 0.0,
    )


def befund(text: str, *, seiten: int | None = None, zeichen_gesamt: int | None = None) -> Befund | None:
    """
    Ist der Text erkennbar kaputt? ``seiten``: Seitenzahl eines PDFs (für „fast leer“; ohne sie keine Prüfung darauf),
    ``zeichen_gesamt``: Länge des ganzen Texts, wenn ``text`` nur ein Ausschnitt vom Anfang ist. Reihenfolge: fast
    leer, falsche Kodierung, Zeichensalat (die Kodierung lässt sich ohne Erkennung aus dem Bild reparieren).
    """
    werte = kennzahlen(text)
    if seiten:
        probe = text[:MAX_PRUEFZEICHEN]
        if zeichen_gesamt is None or zeichen_gesamt <= len(probe):
            gesamt = float(werte.zeichen)
        else:
            # Gezählt werden sichtbare Zeichen; ``zeichen_gesamt`` zählt Leerraum mit, also mit dem Anteil der Probe
            gesamt = zeichen_gesamt * (werte.zeichen / len(probe)) if probe else 0.0
        je_seite = gesamt / seiten
        if je_seite < MIN_ZEICHEN_JE_SEITE:
            return Befund(FAST_LEER, round(je_seite, 1))
    if werte.kodierfehler >= MIN_KODIERFEHLER:
        return Befund(KODIERUNG, float(werte.kodierfehler))
    if werte.zeichensalat:
        return Befund(ZEICHENSALAT, round(max(werte.ersatz_anteil, werte.unfoermig_anteil), 3))
    return None


def textebene_unlesbar(text: str) -> bool:
    """
    Braucht eine Textebene trotz Text die Erkennung aus dem Bild? Ja bei Zeichensalat, der nach der Bereinigung bleibt;
    eine falsche Kodierung allein repariert ``bereinigen``.
    """
    probe = text[:MAX_PRUEFZEICHEN]
    if not probe.strip():
        return False
    bereinigt = bereinigen(probe)
    # Bleibt nach der Bereinigung nichts (nur Steuerzeichen, wie pypdf sie liefern kann), ist die Ebene unlesbar
    return not bereinigt.strip() or kennzahlen(bereinigt).zeichensalat


def besser(neu: str, bisher: str) -> bool:
    """Ersetzt ``neu`` (Erkennung aus dem Bild) den Text ``bisher`` (Textebene)? Nur mit ``VORSPRUNG``."""
    if not neu.strip():
        return False
    if not bisher.strip():
        return True
    return kennzahlen(neu).punkte > kennzahlen(bisher).punkte + VORSPRUNG


def bereinigen(text: str) -> str:
    """
    Kodierung reparieren (ab ``MIN_KODIERFEHLER`` reparierbaren Folgen, darunter nur Folgen mit einem C1-Steuerzeichen,
    die das Entfernen der Steuerzeichen sonst zerrisse), Ligaturen auflösen, unsichtbare Zeichen und Steuerzeichen
    entfernen, Umlaute zusammensetzen (NFC). Leerraum und Zeilen bleiben, wie sie sind.
    """
    if not text:
        return text
    alle = kodierfehler(text) >= MIN_KODIERFEHLER

    def reparieren(treffer: re.Match[str]) -> str:
        folge = treffer.group(0)
        if alle or _C1.search(folge):
            return _reparatur(folge) or folge
        return folge

    text = _KODIERFEHLER.sub(reparieren, text)
    for ligatur, ersatz in _LIGATUREN.items():
        if ligatur in text:
            text = text.replace(ligatur, ersatz)
    text = _UNSICHTBAR.sub("", text)
    text = _STEUERZEICHEN.sub("", text)
    return unicodedata.normalize("NFC", text)
