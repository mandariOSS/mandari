# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ergebnis eines Tagesordnungspunkts aus dem Text seiner Beschlussdatei.

more! rubin (``*.gremien.info``, etwa Darmstadt) nennt das Ergebnis nicht in OParl ``AgendaItem.result``. Es steht nur in
der Beschlussdatei des Punkts, deren Text die Quelle in ``AgendaItem.resolutionFile.text`` gleich mitliefert.
``ergebnis_aus_beschlussdatei`` liest daraus den förmlichen Beschlusssatz im Wortlaut („Der Vorlage wird zugestimmt.
Gegenstimmen: AfD“). Es braucht keinen Abruf, und eine Angabe der Quelle in ``result`` geht immer vor. ``ergebnistext``
liefert den geltenden Text mit seiner Herkunft; die Spalte ``result_from_file`` hält sie fest.

Drei Formen:

- **Vorlage mit Beschlussfeld** (Magistrat): „Beschluss des Magistrats vom 04.11.2026 Der Vorlage wird zugestimmt.
  Begründung …“. Das Datum muss der Tag der Sitzung sein; andere Daten sind Verweise auf frühere Beschlüsse.
- **Auszug aus der Niederschrift** (alle übrigen Gremien): „Punkt 18: <Titel> (V-Nr. 2026/0289) <Text>“. Nummer und Titel
  (oder die Vorlagennummer hinter dem Titel) müssen zum Punkt passen.
- **Auszug mit fester Formel** (Castrop-Rauxel, Gladbeck, Mettmann, Regionalverband Ruhr …): „TOP 7. <Titel> … Abstimmungs-
  ergebnis: einstimmig“ oder „Der Kreistag beschließt einstimmig: …“ (``abstimmungsformel``). Ob damit die Sache
  beschlossen, abgelehnt, vertagt oder verwiesen ist, sagt der Beschluss davor (``entscheidungssatz``). Dieselbe Formel
  steht bei ALLRIS am Ende von ``resolutionText`` (Herzogenrath); ``ergebnistext`` liest auch diesen Text.

Der Auszug enthält oft die ganze Aussprache. Es zählt deshalb nur ein Satz, der die Entscheidung förmlich feststellt, mit
den Stimmen dahinter. Lieber kein Ergebnis als ein falsches, leer bleibt deshalb:

- Teilabstimmungen („Der Punkt 5 wird abgelehnt“) und mehrere Beschlüsse, außer der letzte gilt der Vorlage selbst;
- Beschlüsse über einen fremden Antrag (Änderungsantrag zu einer Vorlage, Antrag einer nicht im Titel genannten Fraktion);
- Punkte ohne Vorlage, deren Text mehr enthält als den Beschluss: „Feststellung der Beschlussfähigkeit“ nennt, welche
  *anderen* Punkte abgesetzt oder verwiesen sind.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date, datetime
from typing import Any, Final
from zoneinfo import ZoneInfo

from mandari_oparl.abstimmungsformel import ergebnis_aus_formel

#: Längster Text einer Datei, der gelesen wird (Zeichen); Vorlagen mit Begründung haben selten mehr als 60.000. Ein
#: längerer liefert kein Ergebnis: Im abgeschnittenen Teil könnte ein weiterer Beschluss stehen
_TEXT_MAX: Final = 200_000
#: Längstes Ergebnis (Zeichen); darüber ist es kein einzelner Beschlusssatz mehr
_ERGEBNIS_MAX: Final = 400
#: Ohne Vorlage darf der Text höchstens so viele Wörter außerhalb des Beschlusssatzes haben
_RAHMEN_MAX_WOERTER: Final = 3

#: Zeitzone der Sitzungen: Der Kalendertag einer Sitzung ist der vor Ort, auch wenn ihr Beginn in UTC vorliegt
_ORTSZEIT: Final = ZoneInfo("Europe/Berlin")

_STEUERZEICHEN: Final = re.compile(r"[\x00-\x1f\x7f\xa0]+|_+")
#: Silbentrennung am Zeilenende („zurückge- stellt“), nicht der Ergänzungsstrich („Planungs- und Bauausschuss“)
_TRENNUNG: Final = re.compile(r"(?<=[a-zäöüß])- (?!(?:und|u|oder|sowie|bzw|bis|als|an|in)\b)(?=[a-zäöüß])")
_KEIN_ZEICHEN: Final = re.compile(r"[\W_]+")

#: „Beschluss des Magistrats vom 04.11.2026“
_BESCHLUSSFELD: Final = re.compile(
    r"\bBeschlu(?:ss|ß) (?:des|der) [^.:;]{3,120}? vom (\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4})\s*:?"
)
#: „Punkt 18:“ am Anfang des Auszugs
_PUNKT: Final = re.compile(r"\W*Punkt\s+(\d+(?:\.\w+)*)\.?\s*:\s*")
#: „TOP 7. “, „I.9 “, „13.c. “, „16a. “ am Anfang des Auszugs mit fester Formel
_NUMMER: Final = re.compile(r"\W*(?:TOP\s+)?(?:[IVX]+\.)?(\d+[a-z]?(?:\.\w{1,3})*)\.{0,2}\s+")
#: Der Anfang des Titels (Buchstaben und Ziffern) muss im Kopf des Auszugs stehen; dahinter kürzt oder ergänzt die Quelle
_TITEL_ANFANG: Final = 30
_TITEL_MIN: Final = 6
_KOPF_MAX: Final = 500
#: Die Datei enthält die ganze Sitzung („N I E D E R S C H R I F T über die Sitzung …“), nicht den einen Punkt
_GANZE_NIEDERSCHRIFT: Final = re.compile(
    r".*?\bN\s?i\s?e\s?d\s?e\s?r\s?s\s?c\s?h\s?r\s?i\s?f\s?t\s+über\s+die\s+(?:\w+\s+){0,3}Sitzung", re.IGNORECASE
)
#: „(V-Nr. 2026/0289)“, „(V-Nr. SV-2026/0076)“, „(Vorlagen-Nr. 0089)“ hinter dem Titel
_VORLAGENNUMMER: Final = re.compile(r"\((?:V|SV|Vorlagen?)\s?-\s?Nrn?\.?:?\s*[^()]{0,80}\)")
#: Vermerke zwischen Titel und Text
_VERMERK: Final = re.compile(
    r"^(?:\W*(?:Kenntnisnahme|Beschlussfassung)\s*[-–]+)?\s*"
    # Name der berichtenden Person, gesperrt gesetzt: „Bericht: Stadtv. Dr. M i t t m a n n“
    r"(?:Bericht:\s*Stadtv\w*\.\s+(?:Dr\.\s+)?(?:\S\s+){0,40}(?=\S\S))?"
)
#: Ende des Beschlusses: Begründung der Vorlage, Unterschriftszeile, Platzhalter der Vorlage
_ENDE: Final = re.compile(r"\bBegründung(?: zur\b| der\b|:)|\bDarmstadt, den\b|%anl%|\?\? \?\?")
#: Aktenzeichen am Ende des Auszugs („… Stimmenthaltung: AfD 2016/0235“)
#: und Seitenzahlen („… zuzustimmen. 2“)
_AKTENZEICHEN: Final = re.compile(r"(?:\s+(?:\w{2}-)?\d{4}/\d{4}(?:-\d+)?|(?<=\.)\s+-?\s?\d{1,2}\s?-?)\s*$")

#: Satzende: Satzzeichen vor einem Großbuchstaben, nicht nach Abkürzungen („Stadtv.“, „Die Linke.“) und Zahlen
_SATZENDE: Final = re.compile(
    "".join(
        rf"(?<!\b{kurz})"
        for kurz in ("Nr", "Nrn", "Stadtv", "Stadtve", "StR", "Dr", "Prof", "bzw", "ca", "u", "z", "Abs", "Inv")
    )
    + r"(?<!\bbetr)(?<!\bLinke)(?<!\d)[.!?]\)?\s+(?=[A-ZÄÖÜ(„\"])"
    # Hinter den Stimmen fehlt das Satzzeichen oft („Stimmenthaltung: FDP Der Ausschuss empfiehlt …“)
    + r"|\s+(?=(?:Der|Dem)\s(?:\w+\s){0,2}(?:\w*[Vv]orlage|\w*[Aa]ntrag)\swird\b"
    r"|Der\s[^.:]{0,120}?[Aa]usschuss\b[^.:]{0,120}?\bempfiehlt\b)"
)
#: Stimmen hinter dem Beschlusssatz („Gegenstimmen: AfD Stimmenthaltung: SPD“)
_STIMMEN: Final = re.compile(
    r"^\(?\s*(?:\d+\s+)?(?:Gegenstimmen?|Stimmenthaltung(?:en)?|Enthaltung(?:en)?|Ja-Stimmen?|Nein-Stimmen?|"
    r"Gegen die (?:Ablehnung|Zustimmung)|Dagegen|Dafür|Die Beschlussfassung erfolgt)\b[^.]",
    re.IGNORECASE,
)
#: Wortmeldung, die ohne Satzzeichen an die Stimmen anschließt („… UFFBASSE Stadtv. Hang (UFFBASSE) stellt die Frage“)
_WORTMELDUNG: Final = re.compile(
    r"\s(?:Frau|Herr|Stadtve?\.|Stadtverordnete\w*|Stadtr[aä]t\w*|(?:Ober)?[Bb]ürgermeister\w*|(?:Die|Der) Vorsitzende|Zur?)"
    # Ab der letzten genannten Person: Davor stehen noch Namen aus der Abstimmung
    r"\s(?:(?!Frau|Herr|Stadtv)[^:]){0,90}?"
    r"\b(?:stellt|fragt|erklärt|spricht|sprechen|bittet|teilt|weist|gibt|möchte|merkt|beantragt|regt|wünscht)\b"
)

_SACHE: Final = (
    r"(?:\w*[Vv]orlagen?|\w*[Aa]ntr(?:ag|ages|ags|äge|ägen)|Protokolls?|Niederschrift(?:en)?|(?:Tagesordnungsp|P)unkte?s?|"
    r"\w*[Ss]atzung|\w*[Bb]ericht\w*|\w*[Pp]lan\w*|\w*[Bb]eschluss\w*|\w*[Vv]orschlag\w*|Resolution|\w*[Aa]nfragen?)"
)
_FESTSTELLUNG: Final = (
    r"(?:zugestimmt|abgelehnt|zurückgestellt|abgesetzt|vertagt|genehmigt|angenommen|verwiesen|überwiesen|beschlossen|"
    r"zurückgezogen|(?:zur )?Kenntnis genommen)"
)
#: Förmliche Feststellung einer Entscheidung
_FOERMLICH: Final = re.compile(
    "|".join(
        (
            # „Der Vorlage wird – bei Stimmenthaltung der SPD – zugestimmt“, „Der Antrag wird zurückgestellt“
            rf"(?P<feststellung>\b(?:Der|Dem|Die|Den|Das|Dieser|Diesem|Diese)\b[^.]{{0,160}}?\b{_SACHE}\b[^.]{{0,260}}?"
            rf"\b(?:wird|werden|wurde|wurden|ist|sind)\b[^.]{{0,260}}?\b{_FESTSTELLUNG}\b)",
            # „Bei Stimmenthaltung der SPD wird der Vorlage zugestimmt“
            rf"^(?:Einstimmig|Mehrheitlich|Bei|Gegen|Mit)\b.{{0,300}}?\bwird\s(?:der|dem|die|das)\s[^.]{{0,80}}?"
            rf"\b{_SACHE}\b[^.]{{0,160}}?\b{_FESTSTELLUNG}\b",
            # „Der Magistrat nimmt die Vorlage zur Kenntnis“
            r"\b(?:nimmt|nehmen)\b.{0,300}?\bKenntnis\b",
            # „Der Ausschuss empfiehlt der Stadtverordnetenversammlung einstimmig, der Vorlage zuzustimmen“
            r"\bempfiehlt\b.{0,300}?\b(?:zuzustimmen|abzulehnen|anzunehmen)\b",
            # „Einstimmig zugestimmt“
            rf"^(?:Einstimmig|Mehrheitlich)\s+{_FESTSTELLUNG}\b",
        )
    )
)
#: Bericht über anderes statt Feststellung: Möglichkeitsform, Bedingung, Rückblick, Verweis auf einen anderen Tag
_BERICHTET: Final = re.compile(
    r"\b(?:würde|könnte|sollte|soll|sollen|möge|nachdem|falls|wenn|ob|damals|früher|seinerzeit)\b", re.IGNORECASE
)
#: Nur die Reihenfolge der Tagesordnung, kein Ergebnis: „zur Behandlung in Teil I verwiesen“
_TAGESORDNUNGSTEIL: Final = re.compile(r"\bin\s+(?:den\s+)?(?:Teil\s+I|nicht-?\s?öffentlichen Teil)")
#: Antrag zum Verfahren: Wird „der Antrag, die Vorlage zurückzustellen“, abgelehnt, ist über die Sache nichts gesagt
_VERFAHRENSANTRAG: Final = re.compile(
    r"\bAntrag\w*\s+(?:auf|zur)\s+(?:\w+\s+)?(?:Zurückstellung|Absetzung|Vertagung|Verweisung|Geschäftsordnung|Schluss|Ende)\b"
)
_ANTRAG_WORT: Final = re.compile(r"\bAntrag\b")
_VERFAHREN: Final = re.compile(r"\b(?:zurückzustellen|abzusetzen|zu vertagen|zu verweisen|zurückzuverweisen)\b")
#: Vorspann eines Satzes, der zum Beschluss gehört („Bei Stimmenthaltung der SPD …“)
_STIMMEN_VORAUS: Final = re.compile(r"\b(?:Bei|Gegen|Mit|Einstimmig|Mehrheitlich|Auf|Nach)\b")
#: Teil der Sache: „Punkt 2“, „Nr. 25“, „den ersten Absatz“, „Produktbereich 1“, „in Teilen zugestimmt“
_TEIL: Final = re.compile(
    r"\b(?:Punkt(?:e|en|es|s)?|Nrn?\.|Ziffern?|Absatz|Satz|Teil|Produkt\w*|Buchstaben?|Abschnitt)\s+\d"
    r"|\b(?:ersten?|zweiten?|dritten?|letzten?)\s+(?:Absatz|Satz|Punkt|Teil)\b|\bPunkten\b"
    r"|\b(?:in Teilen|zum Teil|teils|teilweise)\b"
)
#: Abstimmung nach Absätzen oder Punkten irgendwo im Text („Der 3. Absatz … wird mit Mehrheit abgelehnt“)
_ABSCHNITTSWEISE: Final = re.compile(
    r"\b(?:\d+\.\s+(?:Absatz|Punkt|Satz)|(?:Punkt|Absatz|Ziffer|Nr\.)\s+\d+)\b.{0,200}?"
    r"\b(?:zugestimmt|abgelehnt|zuzustimmen|abzulehnen)\b"
)
#: Reste einer Stimmentabelle („FDP 4 - - UBWG 2 - -“): Der Satz ist nicht sauber abzugrenzen
_TABELLE: Final = re.compile(r"\s-\s*-\s|\s-\s\d+\s|\s\d+\s-\s")
#: Der Satz gilt der Vorlage selbst, auch geändert, nicht einem Antrag dazu („Der Änderungsantrag zur Vorlage“)
_VORLAGE_SELBST: Final = re.compile(
    r"(?<!\bzu )(?<!\bin )(?<!\ban )\b[Dd](?:er|ie)\s+(?:(?!\w*[Aa]ntr[aä]g)\w+\s+){0,3}(?:Magistratsv|V)orlage\b"
)
#: Schlussabstimmung über die geänderte Fassung („dem so geänderten Antrag zuzustimmen“)
_ENDFASSUNG: Final = re.compile(
    r"\b(?:geänderte|ergänzte|modifizierte|erweiterte)[nmrs]?\s+(?:\w+\s+)?(?:\w*[Vv]orlage|Antrag)"
)
#: Antrag, über den der Satz spricht, mit dem Antragsteller („Antrag der Fraktion UFFBASSE“)
_ANTRAG_VON: Final = re.compile(
    r"\b\w*[Aa]ntrag(?:e?s)?\s+(?:der|des|von)\s+((?:Fraktion(?:en)?\s+|Stadtve?\.\s+)?[\wÄÖÜäöü/.]+(?:-Fraktion)?)"
)
_ANTRAG: Final = re.compile(r"\b(\w*[Aa]ntr(?:ag|ages|ags|äge|ägen))\b")
#: Titel eines Punkts, der selbst ein Antrag ist
_TITEL_ANTRAG: Final = re.compile(r"\b\w*(?:[Aa]ntrag|[Aa]nträge|[Vv]orschlag|[Rr]esolution)\b")
#: Abgestimmt wird über einen Antrag („wird der SPD-Änderungsantrag für die Vorlage abgelehnt“), nicht über die Vorlage
#: „in der Fassung des Änderungsantrags“
_UEBER_ANTRAG: Final = re.compile(
    r"\b(?:[Dd](?:er|em|ie|en)|[Ee]in|[Ee]inem)\s+(?:[\w/-]+\s+){0,3}[\w/-]*[Aa]ntr(?:ag|äge|ägen)\b"
)
_AENDERUNG: Final = re.compile(r"(?:Änderungs|Ergänzungs|Geschäftsordnungs|Ursprungs|Zusatz)antr", re.IGNORECASE)


def _glatt(text: str) -> str:
    return _TRENNUNG.sub("", " ".join(_STEUERZEICHEN.sub(" ", text).split()))


def _kern(text: str) -> str:
    """Nur Buchstaben und Ziffern, klein: Vergleich ohne Zeilenwechsel, Anführungszeichen und Bindestriche."""
    return _KEIN_ZEICHEN.sub("", text).lower()


def _hinter_titel(text: str, titel: str) -> str | None:
    """Rest des Auszugs hinter dem Titel des Punkts, ``None``, wenn er nicht mit dem Titel beginnt."""
    soll = _kern(titel)
    stelle = gelesen = 0
    while gelesen < len(soll):
        if stelle >= len(text):
            return None
        zeichen = _kern(text[stelle])
        if zeichen:
            if not soll.startswith(zeichen, gelesen):
                return None
            gelesen += len(zeichen)
        stelle += 1
    return text[stelle:]


def _aus_auszug(text: str, nummer: str, titel: str) -> str | None:
    """Text eines Auszugs („Punkt 18: Titel (V-Nr. …) …“) ohne Kopf; ``None``, wenn er nicht zum Punkt gehört."""
    kopf = _PUNKT.match(text)
    if kopf is None or not nummer or kopf[1].lower() != nummer.lower():
        return None
    rest = text[kopf.end() :]
    hinter = _hinter_titel(rest, titel) if titel else None
    vorlage = _VORLAGENNUMMER.search(rest)
    if hinter is None:
        # Titel weicht ab (Tippfehler, gekürzt): Die Vorlagennummer steht nur im Kopf und beendet ihn
        return rest[vorlage.end() :] if vorlage is not None else None
    vorlage = _VORLAGENNUMMER.search(hinter)
    if vorlage is not None and vorlage.start() <= 200 and not _FOERMLICH.search(hinter[: vorlage.start()]):
        return hinter[vorlage.end() :]
    return hinter


def _aus_formel(text: str, nummer: str, titel: str) -> str | None:
    """
    Ergebnis eines Auszugs mit fester Formel; ``None``, wenn weder Nummer noch Titel zum Punkt passen.

    Eines genügt: Titel im Auszug sind oft länger oder kürzer als am Punkt, manchmal steht eine Vorbemerkung davor.
    """
    kopf = _NUMMER.match(text)
    gleiche_nummer = kopf is not None and bool(nummer) and kopf[1].casefold() == nummer.casefold()
    anfang = _kern(titel)[:_TITEL_ANFANG]
    gleicher_titel = len(anfang) >= _TITEL_MIN and anfang in _kern(text[:_KOPF_MAX])
    if not (gleiche_nummer or gleicher_titel) or _GANZE_NIEDERSCHRIFT.match(text[:_KOPF_MAX]):
        return None
    return ergebnis_aus_formel(text, titel, nummer)


def _aus_beschlussfeld(text: str, tag: date | None) -> str | None:
    """
    Text hinter „Beschluss des Magistrats vom <Tag der Sitzung>“ bis zur Begründung.

    Ohne ``tag`` (Punkt ohne seine Sitzung geliefert) zählt das Feld nur, wenn der Text ein einziges Datum nennt.
    """
    koepfe = list(_BESCHLUSSFELD.finditer(text))
    felder = []
    for stelle, kopf in enumerate(koepfe):
        # Bis zum nächsten Kopf: Dahinter steht der Beschluss eines anderen Tages oder Gremiums
        ende = koepfe[stelle + 1].start() if stelle + 1 < len(koepfe) else len(text)
        try:
            felder.append((date(int(kopf[3]), int(kopf[2]), int(kopf[1])), text[kopf.end() : ende]))
        except ValueError:
            continue
    if tag is None and len({datum for datum, _ in felder}) == 1:
        tag = felder[0][0]
    treffer = [inhalt for datum, inhalt in felder if datum == tag]
    return treffer[-1] if treffer else None


def _saetze(text: str) -> list[str]:
    saetze, anfang = [], 0
    for ende in _SATZENDE.finditer(text):
        saetze.append(text[anfang : ende.end()].strip())
        anfang = ende.end()
    saetze.append(text[anfang:].strip())
    return [satz for satz in saetze if satz]


def _ohne_wortmeldung(satz: str) -> str:
    treffer = _WORTMELDUNG.search(satz)
    return satz[: treffer.start()].rstrip(" ,;") if treffer is not None else satz


def _verfahrensantrag(satz: str) -> bool:
    """Geht es um einen Antrag zum Verfahren („Der Antrag der Fraktion A, die Vorlage zurückzustellen, …“)?"""
    antrag = _ANTRAG_WORT.search(satz)
    if antrag is not None and _VERFAHREN.search(satz, antrag.end()) is not None:
        return True
    return _VERFAHRENSANTRAG.search(satz) is not None


def _beschluesse(text: str) -> list[str]:
    """Förmliche Beschlusssätze des Textes, je mit den Stimmen dahinter."""
    saetze = _saetze(text)
    gefunden: list[str] = []
    stelle = 0
    while stelle < len(saetze):
        satz = saetze[stelle]
        stelle += 1
        treffer = _FOERMLICH.search(satz)
        if treffer is None or _BERICHTET.search(satz) or _TAGESORDNUNGSTEIL.search(satz) or _verfahrensantrag(satz):
            continue
        # Hinter der Feststellung nur noch Stimmen und Begründung, keine anschließende Wortmeldung
        beginn = (
            treffer.start() if treffer["feststellung"] and not _STIMMEN_VORAUS.search(satz[: treffer.start()]) else 0
        )
        teile = [satz[beginn : treffer.end()] + _ohne_wortmeldung(satz[treffer.end() :])]
        while stelle < len(saetze) and _STIMMEN.match(saetze[stelle]):
            teile.append(_ohne_wortmeldung(saetze[stelle]))
            stelle += 1
        gefunden.append(" ".join(teile))
    return gefunden


def _gilt_der_sache(satz: str, titel: str) -> bool:
    """Entscheidet der Satz über den Punkt selbst und ganz, nicht über einen Teil oder einen fremden Antrag?"""
    if _TEIL.search(satz):
        return False
    vorlage, ueber_antrag = _VORLAGE_SELBST.search(satz), _UEBER_ANTRAG.search(satz)
    if vorlage is not None:
        return ueber_antrag is None or vorlage.start() <= ueber_antrag.start()
    antrag = _ANTRAG.search(satz)
    if antrag is None:
        return True
    if not _TITEL_ANTRAG.search(titel) or _AENDERUNG.search(antrag[1]):
        return False
    von = _ANTRAG_VON.search(satz)
    return von is None or _kern(von[1]) in _kern(titel)


def beschlusssatz(text: str, titel: str, *, mit_vorlage: bool) -> str | None:
    """Der eine Beschlusssatz, der über den Punkt entscheidet, im Wortlaut; ``None``, wenn es ihn nicht eindeutig gibt."""
    ende = _ENDE.search(text)
    if ende is not None:
        text = text[: ende.start()]
    text = _AKTENZEICHEN.sub("", _VERMERK.sub("", text.lstrip(' .)"“”?-').rstrip(" ?"), count=1)).strip(" -?")
    saetze = _beschluesse(text)
    if not saetze:
        return None
    satz = saetze[-1]
    if not _gilt_der_sache(satz, titel):
        return None
    if len(saetze) > 1 and not _ENDFASSUNG.search(satz):
        # Mehrere Beschlüsse: Nur die Abstimmung über die Vorlage am Schluss gilt für den ganzen Punkt
        if not _VORLAGE_SELBST.search(satz) or any(_VORLAGE_SELBST.search(frueher) for frueher in saetze[:-1]):
            return None
    if not _VORLAGE_SELBST.search(satz) and _ABSCHNITTSWEISE.search(text):
        return None
    if not mit_vorlage and len(text.split()) - len(satz.split()) > _RAHMEN_MAX_WOERTER:
        return None
    satz = re.sub(r"(?:\s+(?:und|sowie))?[\s.,;]*$", "", satz)
    return satz if len(satz) <= _ERGEBNIS_MAX and not _TABELLE.search(satz) else None


def _tag(beginn: date | None) -> date | None:
    """Kalendertag der Sitzung vor Ort."""
    if not isinstance(beginn, datetime):
        return beginn
    return (beginn.astimezone(_ORTSZEIT) if beginn.tzinfo is not None else beginn).date()


def ergebnis_aus_beschlussdatei(data: Mapping[str, Any], beginn: date | None = None) -> str | None:
    """
    Wortlaut des Beschlusses aus ``resolutionFile.text`` eines OParl-``AgendaItem`` oder ``None``.

    ``beginn`` ist der Beginn der Sitzung. Nichtöffentliche Punkte und Punkte, zu denen die Quelle selbst ein Ergebnis
    nennt, liefern nichts.
    """
    if data.get("result") or data.get("public") is False:
        return None
    datei = data.get("resolutionFile")
    roh = datei.get("text") if isinstance(datei, Mapping) else None
    if not isinstance(roh, str) or not roh.strip() or len(roh) > _TEXT_MAX:
        return None
    text = _glatt(roh)
    titel = _glatt(str(data.get("name") or ""))
    nummer = str(data.get("number") or "").strip().rstrip(".")
    auszug = _aus_auszug(text, nummer, titel)
    if auszug is not None:
        return beschlusssatz(auszug, titel, mit_vorlage=bool(data.get("consultation")))
    if _PUNKT.match(text):
        return None
    feld = _aus_beschlussfeld(text, _tag(beginn))
    return beschlusssatz(feld, titel, mit_vorlage=True) if feld is not None else _aus_formel(text, nummer, titel)


def ergebnis_aus_beschlusstext(data: Mapping[str, Any]) -> str | None:
    """Ergebnis aus der festen Formel in ``AgendaItem.resolutionText`` oder ``None`` (Regeln wie oben)."""
    text = data.get("resolutionText")
    if data.get("result") or data.get("public") is False or not isinstance(text, str) or len(text) > _TEXT_MAX:
        return None
    return ergebnis_aus_formel(_glatt(text), _glatt(str(data.get("name") or "")), str(data.get("number") or ""))


def ergebnistext(data: Mapping[str, Any], beginn: date | None = None) -> tuple[Any, bool]:
    """Geltender Ergebnistext eines OParl-``AgendaItem`` und ob er aus dem Text des Beschlusses stammt."""
    aus_datei = ergebnis_aus_beschlussdatei(data, beginn) or ergebnis_aus_beschlusstext(data)
    return (aus_datei, True) if aus_datei is not None else (data.get("result"), False)
