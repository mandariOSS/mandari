# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Word-Dateien mit Platzhaltern füllen (Issue #1902): Hausvorlagen für Einladung, Niederschrift und Beschlussauszug.

Eine Vorlage ist ein gewöhnliches Word-Dokument (.docx), wie es die Verwaltung schon hat: Briefkopf, Schriften, Fußzeile.
Wo Angaben aus mandari stehen sollen, steht ein Platzhalter in geschweiften Klammern, etwa ``{sitzung_datum}``.
Groß- und Kleinschreibung, Leerzeichen und Umlaute sind gleichgültig (``{Sitzung Datum}``).

Drei Regeln genügen für alle Layouts:

- **Tabellenzeile je Punkt:** Steht in einer Zeile ein Platzhalter eines Tagesordnungspunkts (``{top_betreff}``),
  wiederholt sie sich je Punkt; aufeinanderfolgende solche Zeilen gehören zusammen.
- **Abschnitt je Punkt:** Außerhalb von Tabellen umschließen ``{je_top}`` und ``{ende_top}`` in eigenen Absätzen, was sich
  wiederholt.
- **Leer fällt weg:** Ein Absatz und eine Tabellenzeile, deren Platzhalter alle leer sind, entfallen samt Beschriftung
  („Ort: {ort}“).

Es gibt bewusst keine Vorlagensprache: keine Ausdrücke, keine Schleifen, nichts, was eine hochgeladene Datei ausführen
könnte. Welche Platzhalter es gibt, sagt der Katalog des Aufrufers (:class:`Platzhalter`).

:func:`pruefen` meldet beim Hochladen alles, was später schiefginge, in ganzen Sätzen; :func:`bereinigen` nimmt
Verweise nach außen heraus; :func:`fuellen` erzeugt das Dokument.
"""

from __future__ import annotations

import difflib
import io
import re
import zipfile
import zlib
from collections.abc import Collection, Iterator, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Final

from django.utils import timezone
from docx import Document
from docx.enum.text import WD_BREAK
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph as Absatz

#: Grenzen der hochgeladenen Datei nach dem Entpacken (Schutz vor Zip-Bomben)
MAX_ENTPACKT: Final = 100 * 1024 * 1024
MAX_EINTRAEGE: Final = 2000

ANFANG: Final = "je_top"
ENDE: Final = "ende_top"

_MUSTER = re.compile(r"\{([^{}]{1,60})\}")
_UMLAUTE = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})
#: Zeichen, die XML nicht kennt (etwa aus kopiertem Text)
_KEIN_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")

_P, _T, _TR, _TBL, _TC = (qn(f"w:{name}") for name in ("p", "t", "tr", "tbl", "tc"))
_AENDERUNGEN = tuple(qn(f"w:{name}") for name in ("ins", "del", "moveFrom", "moveTo"))
_SICHTBAR = (qn("w:drawing"), qn("w:pict"), qn("w:object"), qn("w:sectPr"))

UNLESBAR: Final = "Die Datei lässt sich nicht als Word-Dokument (.docx) lesen."


@dataclass(frozen=True)
class Platzhalter:
    """Ein Platzhalter des Katalogs."""

    schluessel: str
    titel: str
    #: Angabe je Tagesordnungspunkt: nur in einer Tabellenzeile oder zwischen ``{je_top}`` und ``{ende_top}``
    je_punkt: bool = False
    #: Ohne ihn ist das Dokument unvollständig: Die Datei wird abgelehnt
    pflicht: bool = False
    #: Was fehlt, wenn er nicht vorkommt (Hinweis, keine Ablehnung)
    sonst_fehlt: str = ""
    #: In Kopf- und Fußzeile erlaubt; dort steht für das ganze Dokument derselbe Wert
    in_kopfzeile: bool = True


@dataclass(frozen=True)
class Befund:
    """Ergebnis der Prüfung: ``fehler`` lehnen ab, ``hinweise`` nicht."""

    fehler: list[str] = field(default_factory=list)
    hinweise: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Teil:
    """Inhalt eines Dokuments: Angaben und Tagesordnungspunkte. Mehrere Teile stehen je auf neuer Seite."""

    werte: Mapping[str, str]
    punkte: Sequence[Mapping[str, str]] = ()


def normal(name: str) -> str:
    """``Sitzung Datum`` → ``sitzung_datum``: Schreibweise der Platzhalter ist gleichgültig."""
    return re.sub(r"[\s.\-]+", "_", name.strip().lower().translate(_UMLAUTE))


# --- Lesen -----------------------------------------------------------------------------------------------------------


def _naechster(element: Any, *tags: str) -> Any:
    """Nächstes umschließendes Element mit einem der Tags."""
    eltern = element.getparent()
    while eltern is not None and eltern.tag not in tags:
        eltern = eltern.getparent()
    return eltern


def _texte(absatz: Any) -> list[Any]:
    """Textelemente genau dieses Absatzes; Textfelder im Absatz haben eigene Absätze."""
    return [t for t in absatz.iter(_T) if _naechster(t, _P) is absatz]


def _text(absatz: Any) -> str:
    return "".join(t.text or "" for t in _texte(absatz))


def _namen(text: str) -> list[str]:
    return [normal(treffer.group(1)) for treffer in _MUSTER.finditer(text)]


def _absaetze(element: Any) -> Iterator[Any]:
    if element.tag == _P:
        yield element
    yield from (p for p in list(element.iter(_P)) if p is not element)


def _kopfteile(doc: Any) -> list[Any]:
    """Wurzeln aller Kopf- und Fußzeilen (auch erste Seite und gerade Seiten)."""
    arten = (RELATIONSHIP_TYPE.HEADER, RELATIONSHIP_TYPE.FOOTER)
    return [rel.target_part.element for rel in doc.part.rels.values() if rel.reltype in arten and not rel.is_external]


def _oeffnen(daten: bytes) -> Any:
    try:
        return Document(io.BytesIO(daten))
    except Exception as fehler:  # python-docx wirft je nach Fehler unterschiedliche Ausnahmen
        raise ValueError(UNLESBAR) from fehler


# --- Prüfen ----------------------------------------------------------------------------------------------------------


def _paket_pruefen(daten: bytes) -> list[str]:
    """Was die Datei nicht enthalten darf: Makros, eingebettete Dateien, Verweise nach außen."""
    try:
        with zipfile.ZipFile(io.BytesIO(daten)) as paket:
            eintraege = paket.infolist()
            if len(eintraege) > MAX_EINTRAEGE or sum(e.file_size for e in eintraege) > MAX_ENTPACKT:
                return ["Die Datei ist entpackt zu groß."]
            namen = [e.filename.lower() for e in eintraege]
            arten = paket.read("[Content_Types].xml").lower() if "[content_types].xml" in namen else b""
    except (zipfile.BadZipFile, zlib.error, EOFError, KeyError, NotImplementedError, OSError, RuntimeError, ValueError):
        return [UNLESBAR]
    fehler: list[str] = []
    if any(n.endswith("vbaproject.bin") for n in namen) or b"macroenabled" in arten:
        fehler.append("Die Datei enthält Makros. Bitte speichern Sie sie als Word-Dokument (.docx) ohne Makros.")
    if any("/embeddings/" in n or "/activex/" in n or "/afchunk" in n for n in namen):
        fehler.append("Die Datei enthält eingebettete Dateien oder Steuerelemente. Bitte entfernen Sie diese.")
    return fehler


def _verknuepfte_bilder(doc: Any) -> bool:
    teile = [doc.part, *(rel.target_part for rel in doc.part.rels.values() if not rel.is_external)]
    return any(
        rel.is_external and rel.reltype == RELATIONSHIP_TYPE.IMAGE
        for teil in teile
        for rel in getattr(teil, "rels", {}).values()
    )


def pruefen(daten: bytes, katalog: Sequence[Platzhalter]) -> Befund:
    """Alles, was an der Vorlage nicht passt, in ganzen Sätzen."""
    fehler = _paket_pruefen(daten)
    if fehler:
        return Befund(fehler)
    try:
        doc = _oeffnen(daten)
    except ValueError as unlesbar:
        return Befund([str(unlesbar)])
    body = doc.element.body
    if any(next(body.iter(tag), None) is not None for tag in _AENDERUNGEN):
        fehler.append("Die Datei enthält nachverfolgte Änderungen. Bitte nehmen Sie sie in Word an oder lehnen sie ab.")
    if next(body.iter(qn("w:commentReference")), None) is not None:
        fehler.append("Die Datei enthält Kommentare. Bitte löschen Sie sie, sonst stünden sie in jedem Dokument.")
    if _verknuepfte_bilder(doc):
        fehler.append("Ein Bild ist nur verknüpft. Bitte fügen Sie es in das Dokument ein.")

    bekannt = {p.schluessel: p for p in katalog}
    marken = (ANFANG, ENDE) if any(p.je_punkt for p in katalog) else ()
    gefunden: set[str] = set()
    unbekannt: dict[str, str] = {}
    for wurzel, kopf in [(body, False), *((teil, True) for teil in _kopfteile(doc))]:
        for absatz in _absaetze(wurzel):
            text = _text(absatz)
            if "{" not in text and "}" not in text:
                continue
            rest = _MUSTER.sub("", text)
            if "{" in rest or "}" in rest:
                fehler.append(f"Eine geschweifte Klammer hat kein Gegenstück: „{text.strip()[:80]}“.")
            for treffer in _MUSTER.finditer(text):
                name = normal(treffer.group(1))
                if name in marken:
                    continue
                if name not in bekannt:
                    unbekannt.setdefault(name, treffer.group(0))
                    continue
                gefunden.add(name)
                if kopf and (bekannt[name].je_punkt or not bekannt[name].in_kopfzeile):
                    fehler.append(f"{{{name}}} kann nicht in der Kopf- oder Fußzeile stehen.")
                elif bekannt[name].je_punkt and not _wiederholt(absatz):
                    fehler.append(
                        f"{{{name}}} steht weder in einer Tabellenzeile noch zwischen {{{ANFANG}}} und {{{ENDE}}}."
                    )
    if marken:
        fehler += _klammern_pruefen(body, _kopfteile(doc))
    for name, roh in unbekannt.items():
        naechste = difflib.get_close_matches(name, [*bekannt, *marken], n=1, cutoff=0.6)
        fehler.append(f"Den Platzhalter {roh} gibt es nicht." + (f" Meinen Sie {{{naechste[0]}}}?" if naechste else ""))
    fehler += [
        f"Es fehlt {{{p.schluessel}}} ({p.titel})." for p in katalog if p.pflicht and p.schluessel not in gefunden
    ]
    hinweise = [
        f"{{{p.schluessel}}} kommt nicht vor: {p.sonst_fehlt}"
        for p in katalog
        if p.sonst_fehlt and p.schluessel not in gefunden
    ]
    return Befund(list(dict.fromkeys(fehler)), hinweise)


def _marke(element: Any) -> str:
    """``je_top`` oder ``ende_top``, wenn der Absatz nur daraus besteht."""
    if element.tag != _P:
        return ""
    text = _text(element).strip()
    treffer = _MUSTER.fullmatch(text)
    name = normal(treffer.group(1)) if treffer else ""
    return name if name in (ANFANG, ENDE) else ""


def _wiederholt(absatz: Any) -> bool:
    """Steht der Absatz in einer Tabellenzeile oder in einem Abschnitt je Punkt?"""
    if _naechster(absatz, _TR) is not None:
        return True
    element = absatz
    while element is not None:
        vorher = element.getprevious()
        while vorher is not None:
            if (marke := _marke(vorher)) == ANFANG:
                return True
            if marke == ENDE:
                break
            vorher = vorher.getprevious()
        element = element.getparent()
    return False


def _klammern_pruefen(body: Any, kopfteile: Sequence[Any]) -> list[str]:
    """``{je_top}`` und ``{ende_top}`` stehen allein im Absatz, paarweise und auf derselben Ebene."""
    meldung = f"{{{ANFANG}}} und {{{ENDE}}} stehen paarweise je in einem eigenen Absatz, nicht in Kopf- oder Fußzeile."
    for teil in kopfteile:
        if any(name in (ANFANG, ENDE) for p in _absaetze(teil) for name in _namen(_text(p))):
            return [meldung]
    offen: dict[Any, bool] = {}
    for absatz in _absaetze(body):
        namen = [n for n in _namen(_text(absatz)) if n in (ANFANG, ENDE)]
        if not namen:
            continue
        marke, ebene = _marke(absatz), absatz.getparent()
        if not marke or (marke == ANFANG) == offen.get(ebene, False):
            return [meldung]
        offen[ebene] = marke == ANFANG
    return [meldung] if any(offen.values()) else []


# --- Bereinigen ------------------------------------------------------------------------------------------------------


def bereinigen(daten: bytes) -> bytes:
    """
    Datei ohne Verweis auf die Dokumentvorlage des Absenders (``attachedTemplate``: ein Pfad im Netz der Verwaltung)
    und mit Deutsch als Sprache, falls keine angegeben ist (Vorlesen, PDF/UA).
    """
    doc = _oeffnen(daten)
    einstellungen = doc.settings.element
    for element in list(einstellungen.iter(qn("w:attachedTemplate"))):
        element.getparent().remove(element)
    rels = doc.part.part_related_by(RELATIONSHIP_TYPE.SETTINGS).rels
    for kennung in [k for k, rel in rels.items() if rel.reltype.endswith("/attachedTemplate")]:
        del rels[kennung]
    _sprache(doc)
    ausgabe = io.BytesIO()
    doc.save(ausgabe)
    return ausgabe.getvalue()


def _sprache(doc: Any) -> None:
    stile = doc.styles.element
    if next(stile.iter(qn("w:lang")), None) is not None:
        return
    vorgaben = stile.find(qn("w:docDefaults"))
    if vorgaben is None:
        vorgaben = OxmlElement("w:docDefaults")
        stile.insert(0, vorgaben)
    ebene = vorgaben
    for name in ("w:rPrDefault", "w:rPr"):
        kind = ebene.find(qn(name))
        if kind is None:
            kind = OxmlElement(name)
            ebene.insert(0, kind)
        ebene = kind
    sprache = OxmlElement("w:lang")
    sprache.set(qn("w:val"), "de-DE")
    ebene.append(sprache)


# --- Füllen ----------------------------------------------------------------------------------------------------------


def fuellen(
    daten: bytes, katalog: Sequence[Platzhalter], teile: Sequence[Teil], *, titel: str, verfasser: str
) -> bytes:
    """
    Dokument aus einer geprüften Vorlage. Mehrere ``teile`` (Beschlussauszüge) wiederholen den ganzen Text, jeder auf
    neuer Seite; Kopf- und Fußzeile nehmen die Angaben des ersten. Platzhalter ohne Angabe gelten als leer.
    """
    if not teile:
        raise ValueError("Kein Inhalt für das Dokument.")
    je_punkt = frozenset(p.schluessel for p in katalog if p.je_punkt)
    leer = {p.schluessel: "" for p in katalog}
    teile = [Teil({**leer, **teil.werte}, [{**leer, **teil.werte, **punkt} for punkt in teil.punkte]) for teil in teile]
    doc = _oeffnen(daten)
    body = doc.element.body
    vorlage = [kind for kind in body if kind.tag != qn("w:sectPr")]
    abschluss = body.find(qn("w:sectPr"))
    for nummer, teil in enumerate(teile):
        davor = abschluss.getprevious() if abschluss is not None else body[-1]
        _abschnitte(_einfuegen(body, abschluss, [_kopie(kind) for kind in vorlage]), teil, je_punkt)
        if nummer and (erstes := davor.getnext()) is not None and erstes is not abschluss:
            _neue_seite(erstes)
    for kind in vorlage:
        body.remove(kind)
    for kopfteil in _kopfteile(doc):
        _ersetzen(kopfteil, teile[0].werte)

    angaben = doc.core_properties
    jetzt = timezone.now().replace(tzinfo=None)
    angaben.title, angaben.author, angaben.last_modified_by = titel[:255], verfasser[:255], verfasser[:255]
    angaben.subject = angaben.comments = angaben.keywords = angaben.category = ""
    angaben.created = angaben.modified = jetzt
    angaben.language, angaben.revision = "de-DE", 1
    ausgabe = io.BytesIO()
    doc.save(ausgabe)
    return ausgabe.getvalue()


def _kopie(element: Any) -> Any:
    """Kopie ohne Textmarken: Deren Namen dürfen im Dokument nur einmal vorkommen."""
    kopie = deepcopy(element)
    for tag in (qn("w:bookmarkStart"), qn("w:bookmarkEnd")):
        for marke in list(kopie.iter(tag)):
            if marke is not kopie:
                marke.getparent().remove(marke)
    return kopie


def _einfuegen(eltern: Any, vor: Any, elemente: list[Any]) -> list[Any]:
    for element in elemente:
        if vor is None:
            eltern.append(element)
        else:
            vor.addprevious(element)
    return elemente


def _neue_seite(erstes: Any) -> None:
    if erstes.tag == _P:
        Absatz(erstes, None).paragraph_format.page_break_before = True  # type: ignore[arg-type]
        return
    absatz = OxmlElement("w:p")
    Absatz(absatz, None).add_run().add_break(WD_BREAK.PAGE)  # type: ignore[arg-type]
    erstes.addprevious(absatz)


def _abschnitte(inhalt: list[Any], teil: Teil, je_punkt: Collection[str]) -> None:
    """Abschnitte und Tabellenzeilen je Punkt, danach die übrigen Angaben."""
    for wurzel in inhalt:
        for anfang in [p for p in _absaetze(wurzel) if _marke(p) == ANFANG]:
            _abschnitt(anfang, teil)
    # Marken und Kopien auf oberster Ebene haben die Liste geändert: ab jetzt zählt, was im Dokument steht
    lebend = [e for e in inhalt if e.getparent() is not None]
    for wurzel in lebend:
        for tabelle in list(wurzel.iter(_TBL)):
            _zeilen(tabelle, teil, je_punkt)
    for wurzel in lebend:
        if wurzel.getparent() is not None:
            _ersetzen(wurzel, teil.werte)


def _abschnitt(anfang: Any, teil: Teil) -> None:
    eltern = anfang.getparent()
    muster: list[Any] = []
    ende = anfang.getnext()
    while ende is not None and _marke(ende) != ENDE:
        muster.append(ende)
        ende = ende.getnext()
    for punkt in teil.punkte:
        kopien = _einfuegen(eltern, anfang, [_kopie(element) for element in muster])
        for kopie in kopien:
            _ersetzen(kopie, punkt)
    for element in [anfang, *muster, *([ende] if ende is not None else [])]:
        eltern.remove(element)
    if eltern.tag == _TC and eltern[-1].tag != _P:
        eltern.append(OxmlElement("w:p"))


def _eigene_namen(zeile: Any) -> list[str]:
    """Platzhalter dieser Zeile, ohne die einer Tabelle darin."""
    return [n for p in _absaetze(zeile) if _naechster(p, _TR) is zeile for n in _namen(_text(p))]


def _zeilen(tabelle: Any, teil: Teil, je_punkt: Collection[str]) -> None:
    gruppe: list[Any] = []
    gruppen: list[list[Any]] = []
    for zeile in tabelle.findall(_TR):
        if any(name in je_punkt for name in _eigene_namen(zeile)):
            gruppe.append(zeile)
        elif gruppe:
            gruppen.append(gruppe)
            gruppe = []
    if gruppe:
        gruppen.append(gruppe)
    for muster in gruppen:
        for punkt in teil.punkte:
            for kopie in _einfuegen(tabelle, muster[0], [_kopie(zeile) for zeile in muster]):
                _ersetzen(kopie, punkt)
        for zeile in muster:
            tabelle.remove(zeile)
    if gruppen and tabelle.find(_TR) is None:
        _tabelle_entfernen(tabelle)


def _tabelle_entfernen(tabelle: Any) -> None:
    eltern = tabelle.getparent()
    eltern.remove(tabelle)
    if eltern.tag == _TC and eltern.find(_P) is None:
        eltern.append(OxmlElement("w:p"))


def _ersetzen(wurzel: Any, werte: Mapping[str, str]) -> None:
    """Platzhalter in ``wurzel`` durch ihre Werte; was nur aus leeren besteht, entfällt."""
    zeilen = [wurzel] if wurzel.tag == _TR else []
    for zeile in [*zeilen, *(z for z in list(wurzel.iter(_TR)) if z is not wurzel)]:
        namen = [n for n in _eigene_namen(zeile) if n in werte]
        if namen and not any(werte[n] for n in namen) and next(zeile.iter(_TBL), None) is None:
            tabelle = zeile.getparent()
            tabelle.remove(zeile)
            if tabelle.tag == _TBL and tabelle.find(_TR) is None and tabelle.getparent() is not None:
                _tabelle_entfernen(tabelle)
    if wurzel.getparent() is None and wurzel.tag in (_TR, _TBL):
        return
    for absatz in _absaetze(wurzel):
        _absatz_ersetzen(absatz, werte)


def _absatz_ersetzen(absatz: Any, werte: Mapping[str, str]) -> None:
    texte = _texte(absatz)
    ganz = "".join(t.text or "" for t in texte)
    treffer = [t for t in _MUSTER.finditer(ganz) if normal(t.group(1)) in werte]
    if not treffer:
        return
    if not any(werte[normal(t.group(1))] for t in treffer) and _entfernen(absatz):
        return
    # Word teilt einen Platzhalter oft auf mehrere Läufe auf: Der Wert steht im Lauf, in dem er beginnt
    von = 0
    for element in texte:
        bis = von + len(element.text or "")
        neu: list[str] = []
        stelle = von
        for fund in treffer:
            if fund.end() <= von or fund.start() >= bis:
                continue
            if fund.start() >= von:
                neu += [ganz[stelle : fund.start()], _als_text(werte[normal(fund.group(1))])]
            stelle = min(fund.end(), bis)
        neu.append(ganz[stelle:bis])
        element.text = "".join(neu)
        _umbrueche(element)
        von = bis


def _als_text(wert: str) -> str:
    return _KEIN_XML.sub("", wert).replace("\r\n", "\n").replace("\r", "\n")


def _umbrueche(element: Any) -> None:
    """Zeilenumbrüche im Wert als ``w:br``; Leerzeichen am Rand bleiben erhalten."""
    zeilen = (element.text or "").split("\n")
    leer = "{http://www.w3.org/XML/1998/namespace}space"
    element.set(leer, "preserve")
    element.text = zeilen[0]
    letztes = element
    for zeile in zeilen[1:]:
        umbruch, text = OxmlElement("w:br"), OxmlElement("w:t")
        text.text = zeile
        text.set(leer, "preserve")
        letztes.addnext(umbruch)
        umbruch.addnext(text)
        letztes = text


def _entfernen(absatz: Any) -> bool:
    """Leeren Absatz entfernen; ``False``, wenn er bleiben muss (Bild, Abschnittswechsel, einziger Absatz)."""
    if any(next(absatz.iter(tag), None) is not None for tag in _SICHTBAR):
        return False
    eltern = absatz.getparent()
    if eltern is None:
        return False
    if eltern.tag not in (qn("w:body"),) and len(eltern.findall(_P)) == 1:
        for text in _texte(absatz):
            text.text = ""
        return True
    eltern.remove(absatz)
    return True
