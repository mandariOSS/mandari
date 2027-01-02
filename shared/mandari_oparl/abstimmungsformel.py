# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ergebnis aus der festen Schlussformel eines Beschlusstexts (Issue #2041).

Viele Kommunen halten das Ergebnis am Ende des Beschlusses in einer eigenen Zeile fest („Abstimmungsergebnis: 20
Ja-Stimmen, 12 Nein-Stimmen“) oder im einleitenden Satz („Der Kreistag beschließt einstimmig bei Enthaltung der
Fraktion A: …“). ``ergebnis_aus_formel`` macht daraus einen kurzen Ergebnistext in der Form, die andere Quellen in OParl
``AgendaItem.result`` liefern: „einstimmig beschlossen“, „mehrheitlich abgelehnt (5 Ja-Stimmen, 8 Nein-Stimmen)“,
„zur Kenntnis genommen“.

„Einstimmig“ heißt nicht immer, dass die Sache beschlossen ist. Was entschieden wurde, sagt der Beschluss selbst
(``entscheidungssatz``): „Dem Antrag wird nicht zugestimmt. Abstimmungsergebnis: einstimmig“ ergibt „einstimmig
abgelehnt“, „Die Vorlage wird in den Rat verwiesen. Abstimmungsergebnis: einstimmig“ ergibt „einstimmig in den Rat
verwiesen“. Leer bleibt das Ergebnis, wenn mehrere Abstimmungen verschieden ausgehen, bei Änderungsanträgen und wenn der
Beschluss nicht erkennen lässt, worüber abgestimmt wurde.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from mandari_oparl.entscheidungssatz import (
    ABGELEHNT,
    ABGESETZT,
    AUSSPRACHE,
    SACHE,
    TITEL_TAGESORDNUNG,
    UNKLAR,
    VERTAGT,
    VERWIESEN,
    ZURUECKGESTELLT,
    Entscheid,
    entscheid,
    ist_anliegen,
    saetze,
    verfahren,
)

KENNTNIS: Final = "zur Kenntnis genommen"
#: Ausgänge, die ein Beschlusssatz außer der Zustimmung haben kann
_ANDERER_AUSGANG: Final = (ABGELEHNT, VERTAGT, ZURUECKGESTELLT, VERWIESEN, ABGESETZT)
_KEINE_MEHRHEIT: Final = re.compile(r"\b(?:findet|fand|erhält|erhielt) (?:somit |damit )?keine Mehrheit\b")

#: „Abstimmungsergebnis:“, „Abstimmungsergebnis (11.06.2024):“, auch doppelt gesetzt; „Die Beschlussfassung erfolgt …“
_ZEILE: Final = re.compile(
    r"(?:\bAbstimmungsergebnis\b\s*(?:\([^()]{0,30}\))?\s*:?\s*)+|"
    r"\bBeschlussfassung erfolgte?\s+(?=einstimmig|mehrheitlich)"
)
#: Mehr als eine Abstimmung oder eine über etwas anderes als die Sache
_ANDERE_ABSTIMMUNG: Final = re.compile(
    r"(?:Änderungs|Ergänzungs|Zusatz|Geschäftsordnungs|Gegen)antr|\bAntrag\w*\s+(?:auf|zur)\s+(?:\w+\s+)?"
    r"(?:Vertagung|Verweisung|Zurückstellung|Absetzung|Geschäftsordnung|Schluss|Ende|geheime|getrennte|namentliche)|"
    r"\b(?:getrennt|einzeln|absatzweise|punktweise|en bloc)\b\w*\s+(?:abgestimmt|Abstimmung)|\bWahlgang\b",
    re.IGNORECASE,
)
#: Verfahrenswort ohne förmlichen Satz: Worüber abgestimmt wurde, ist nicht sicher
_VERFAHREN: Final = re.compile(
    r"\b(?:vertagt|vertagen|Vertagung|(?<!Richtung )verschoben|verschieben|geschoben|zurückgestellt|zurückzustellen|"
    r"abgesetzt|abzusetzen|verwiesen|verweisen|Verweisung|überwiesen|überweist|zurückgezogen|zurückzuziehen|"
    r"nicht behandelt|nicht beraten|(?:ohne|keine) (?:Beschluss|Empfehlung|Votum|Abstimmung)\w*|"
    r"(?:Beratung|Debatte|Aussprache|Rednerliste) zu (?:schließen|beenden)|"
    r"erneut (?:beraten|behandelt|zu beraten|vorgelegt|vorzulegen|eingebracht))\b",
    re.IGNORECASE,
)
_ABLEHNUNG: Final = re.compile(r"\b(?:abgelehnt|abzulehnen|ablehnen|Ablehnung|lehnt)\b", re.IGNORECASE)
#: „einstimmig dagegen“
_DAGEGEN: Final = re.compile(r"^\W*(?:\w+\s+){0,4}?(?:dagegen|gegen\s+(?:den|die|das)\s+(?!Stimm))\b", re.IGNORECASE)
#: „einstimmig bei 3 Gegenstimmen“: beschlossen ja, einstimmig nicht
_GEGENSTIMMEN: Final = re.compile(r"\beinstimmig\b[^.]{0,40}?\b(?P<zahl>[1-9]\d*)\s+Gegenstimmen?", re.IGNORECASE)
#: „einstimmig ohne Beschlussempfehlung“ (an das nächste Gremium)
_OHNE_EMPFEHLUNG: Final = re.compile(r"\bohne (?:Beschluss)?empfehlung\b", re.IGNORECASE)
#: So viel Text hinter „einstimmig“ in der Zeile kann den Ausgang nennen („einstimmig in den Rat verwiesen“)
_ZEILE_ANFANG: Final = 90
_NEUER_SATZ: Final = re.compile(r"[.%]|\s(?=(?:Der|Die|Das|Dem|Den|Herr|Frau|Rm|Im|Es|Über|Fraktion|Beschluss)\s)")
#: Hinter der Abstimmung folgt ein weiterer Beschluss
_WEITERER: Final = re.compile(r"\bBeschluss(?:vorschlag)?\b[^.:]{0,40}:")
#: Beginn des Beschlusses hinter Sachdarstellung und Aussprache
_BESCHLUSS: Final = re.compile(r"\bBeschluss(?:vorschlag|empfehlung|entwurf)?\b[^.:]{0,60}:")
#: Ohne diese Überschrift gilt so viel Text vor der Abstimmung als Beschluss (Zeichen)
_BESCHLUSS_MAX: Final = 700
_ANREGUNG: Final = re.compile(r"\b(?:Anregung|Stellungnahme|Einwendung|Einwand|Eingabe)\w*")
#: Gesperrt gesetzt: „E i n s t i m m i g“
_GESPERRT: Final = re.compile(r"\b(?:[A-Za-zÄÖÜäöüß]\s){5,}[A-Za-zÄÖÜäöüß]\b")

_MEHRHEIT: Final = r"(?P<mehrheit>einstimmig|mehrheitlich|mehrstimmig|mit (?:\w+ )?Mehrheit)"
_AUSGANG: Final = (
    r"(?P<ausgang>beschlossen|angenommen|zugestimmt|abgelehnt|empfohlen|genehmigt|(?:zur )?Kenntnis genommen)"
)
#: „- Einstimmig -“, „mehrheitlich abgelehnt“, „Einstimmig bei 2 Enthaltungen“ am Anfang der Zeile
_WORT: Final = re.compile(rf"[-–\s\"„]*{_MEHRHEIT}\b(?:\s+{_AUSGANG}\b)?", re.IGNORECASE)
#: Ausgang hinter Zahlen oder einer Tabelle („Der Beschlussvorschlag wurde angenommen“, „einstimmig angenommen“)
_DANACH: Final = re.compile(
    r"\b(?:Beschluss(?:vorschlag|empfehlung|entwurf)?|Antrag)\s+(?:wird|wurde|ist)\s+(?:damit\s+|somit\s+)?"
    r"(?:(?P<am>einstimmig|mehrheitlich)\s+)?(?P<a>angenommen|zugestimmt|abgelehnt|gefasst)\b|"
    r"\b(?P<m>einstimmig|mehrheitlich)\s+(?P<b>angenommen|zugestimmt|beschlossen|abgelehnt)\b",
    re.IGNORECASE,
)
_KEINE: Final = r"(?:-+|–|\./\.|/|keine?|null)"
_JA: Final = r"(?P<ja>Ja\s?-?\s?Stimmen?|Stimmen?\s+dafür)"
_NEIN: Final = r"(?P<nein>Nein\s?-?\s?Stimmen?|Gegenstimmen?|Stimmen?\s+dagegen)"
_ENTHALTUNG: Final = r"(?P<enth>(?:Stimm)?enthaltung(?:en)?)"
#: „Ja-Stimmen: 24 Nein-Stimmen: - Enthaltungen: 2“, in beliebiger Reihenfolge
_BENANNT: Final = re.compile(
    rf"[-–\s,;]*(?:{_JA}|{_NEIN}|{_ENTHALTUNG})\s*:?\s*(?P<zahl>\d{{1,3}}|{_KEINE}(?!\w)|einstimmig)?(?:\s*\([^()]*\))?",
    re.IGNORECASE,
)
#: „20 Ja-Stimmen, 12 Nein-Stimmen, 1 Stimmenthaltung“, „9 Stimmen dafür, 1 Enthaltung, 3 Stimmen dagegen“
_GEZAEHLT: Final = re.compile(
    rf"[-–\s,;]*(?:(?:und|bei)\s+)?(?P<zahl>\d{{1,3}}|keine?)\s*(?:{_JA}|{_NEIN}|{_ENTHALTUNG})", re.IGNORECASE
)
#: „Ja Nein Enthaltung CDU 8 - - SPD - 4 -“: nur mit drei Angaben je Zeile ist klar, was wozu gehört
_TABELLE_KOPF: Final = re.compile(r"\W*(?:Fraktion\s+)?Ja\s+Nein\s+Enth(?:altung(?:en)?|\.)?\s+", re.IGNORECASE)
_TABELLE_ZEILE: Final = re.compile(
    r"(?P<name>[^\d\s-][^\d]{0,60}?)\s+(?:\(\d{1,3}\)\s+)?(?P<ja>\d{1,3}|-+|–)\s+(?P<nein>\d{1,3}|-+|–)\s+(?P<enth>\d{1,3}|-+|–)(?=\s|$)"
)

#: Das Gremium entscheidet im einleitenden Satz: „Der Kreistag beschließt einstimmig bei Enthaltung der FDP: …“
_GREMIUM: Final = (
    r"\b(?:Der|Die|Das)\s+(?:[\w,.\-/]+\s+){0,12}?"
    r"(?:\w*[Rr]at|\w*[Tt]ag|Gremium|\w*[Aa]usschuss(?:\s\d+)?|\w*[Vv]ersammlung|"
    r"\w*[Kk]ommission|Bezirksvertretung(?:\s\w+)?)\s+(?:(?:der|des|für|von)\s+(?:[\w,.\-/]+\s+){1,9}?)?"
)
_SATZ: Final = re.compile(
    rf"{_GREMIUM}(?:nimmt\s[^.:]{{0,200}}?\bKenntnis\s+und\s+)?(?P<verb>beschlie(?:ß|ss)t|fasst|empfiehlt|genehmigt|stimmt)"
    r"\s+(?P<mitte>[^.:]{0,120}?)"
    r"\b(?P<mehrheit>einstimmig|mehrheitlich)\b(?P<rest>[^.:]{0,160})"
)
_KENNTNIS: Final = re.compile(
    rf"(?:{_GREMIUM}|\b\w*[Mm]itglieder\s+(?:[\w,\-/]+\s+){{0,9}}?)"
    r"(?:nimmt|nahm|nehmen|nahmen)\s+[^:]{0,400}?\bKenntnis\b|\bbittet um Kenntnisnahme\b|^\W*Kenntnisnahme\b|"
    r"\b(?:wird|werden|wurden?|hat|haben)\s+(?:[^.:]{0,120}?\s)?zur Kenntnis genommen\b"
)
_KEINE_KENNTNIS: Final = re.compile(r"\bnicht\s+zur\s+Kenntnis\b")
#: Rest hinter dem letzten Satz: Platzhalter und Aktenzeichen der Quelle
_SCHLUSS: Final = re.compile(r"(?:\s*(?:genommen|%\w+%|[\d/]++|[.;,„“\"]))*\s*")
_LEER: Final = " .:;-–"
#: Wörter, an denen die Regeln etwas erkennen oder die im Ergebnis stehen („in die Sitzung am 15. Dezember“)
_KLEIN_NOMEN: Final = re.compile(
    r"\b(?:haupt(?=-)|januar|februar|märz|april|mai|juni|juli|august|september|oktober|november|dezember|anfang|ende|jahre?s?|"
    r"äußerung(?:en)?|einwendung(?:en)?|eingaben?|beschwerden?|abstimmungsergebnis|beschluss\w*|kenntnis\w*|gegenstimmen?|enthaltung(?:en)?|stimmen?|verwaltung|satzung|tagesordnung|"
    r"tagesordnungspunkte?s?|punkte?s?|angelegenheit|thematik|beratung(?:en)?|entscheidung|drucksache|mitglieder|vertagung|verweisung|"
    r"\w*(?:antrag|anträgen?|antrags|anregung(?:en)?|vorlagen?|vorschlag|vorschläge)|stellungnahmen?|bedenken|hinweise?|"
    r"\w*(?:rat|rates|ausschuss|ausschusses|ausschüsse|versammlung|kreistag|kreistags|kommission|fraktion|fraktionen|sitzung))\b"
)
_KLEIN_GREMIUM: Final = re.compile(
    r"\b(?:der|die|das)(?=\s+(?:[\w,.\-/]+\s+){0,12}?(?:\w*[Rr]at|\w*[Tt]ag|\w*[Aa]usschuss|\w*[Vv]ersammlung|\w*[Kk]ommission|"
    r"bezirksvertretung)\s[^.:]{0,160}?\b(?:beschlie(?:ß|ss)t|nimmt|nehmen|empfiehlt|stimmt|lehnt|fasst|verweist|vertagt|genehmigt)\b)"
)
_KLEIN_TOP: Final = re.compile(r"\btop(?=(?:['’]?s)?\b)")
_KLEIN_SATZANFANG: Final = re.compile(r"(?:(?<=[a-zäöüß]{3}\.\s)|(?<=:\s)|(?<=[„“]))[a-zäöü]")
#: Platzhalter und Aktenzeichen am Ende des Textes
_ANHANG: Final = re.compile(r"(?:\s*(?:%\w+%|[\d/]{5,}+|\?\?))+\s*$")
#: Längster Schlusssatz (Zeichen)
_SCHLUSSSATZ_MAX: Final = 450
_RUECKBLICK: Final = re.compile(r"\b(?:bereits|letzten|vergangenen|damals|seinerzeit|wurden?|würden?|am \d)\b")
_MEHRHEITSWORT: Final = re.compile(r"\b(?:einstimmig|mehrheitlich)\b")
_ENTSCHEIDET: Final = re.compile(
    r"\b(?:beschlie(?:ß|ss)t|beschlie(?:ß|ss)en|beauftragt|empfiehlt|empfehlen|genehmigt|zugestimmt|abgelehnt|befürwortet|"
    r"stimmt|bestellt|wählt)\b"
)
_AUSSAGE: Final = re.compile(r"\b(?:wird|werden|tritt|treten|soll|sollen|ist|sind)\b")
#: Förmliche Entscheidung irgendwo im Text
_ENTSCHIEDEN: Final = re.compile(
    rf"{_GREMIUM}(?:beschlie(?:ß|ss)t|beauftragt|empfiehlt|genehmigt|stimmt|bestellt|wählt|fasst|lehnt|benennt|entsendet)\b|"
    r"\bVerwaltung wird (?:\w+ )?(?:beauftragt|gebeten)\b|\b(?:einstimmig|mehrheitlich)\b|\bBeschluss\b[^.:]{0,40}:"
)
#: Enthaltungen und Gegenstimmen im einleitenden Satz („bei Enthaltung der FDP-Fraktion“)
_VERMERK: Final = re.compile(
    r"^\s*,?\s*((?:bei|mit|gegen)\s+(?:[^.:]*?\b)?(?:Enthaltung(?:en)?|Gegenstimmen?|Stimmen)\b[^.:]*?)"
    r"(?=\s+(?:nachfolgend|folgend|den\s+(?:nach)?folgend|die\s+(?:nach)?folgend|,)|\s*$)"
)
#: „beschließt einstimmig: Dem Kreistag wird empfohlen: …“
_EMPFEHLUNG: Final = re.compile(r"[\s:„]*De[mr]\s+(?:\w+\s+){1,4}wird\s+(?:\w+\s+)?empfohlen\b")
_VERB: Final = {"empfiehlt": "empfohlen", "genehmigt": "genehmigt", "stimmt": "zugestimmt"}


@dataclass(frozen=True)
class _Stimmen:
    """Ausgang einer Abstimmung: Mehrheit („einstimmig“ oder leer), ob angenommen, das genannte Wort und die Stimmen."""

    mehrheit: str
    angenommen: bool
    wort: str = ""
    ja: int | None = None
    nein: int = 0
    enthaltungen: int = 0
    vermerk: str = ""
    #: Die Zeile nennt selbst ein Verfahren („einstimmig vertagt“)
    verfahren: Entscheid | None = None


def _anzahl(roh: str | None) -> int:
    return int(roh) if roh and roh.isdigit() else 0


def _mehrzahl(zahl: int, eins: str, viele: str) -> str:
    return f"{zahl} {eins if zahl == 1 else viele}"


def _klammer(stimmen: _Stimmen, *, fuer_ablehnung: bool = False) -> str:
    """„ (20 Ja-Stimmen, 12 Nein-Stimmen, 1 Enthaltung)“ oder leer, wenn die Zeile keine Zahlen nennt."""
    if stimmen.ja is None:
        return ""
    teile = []
    if fuer_ablehnung:
        # Ja-Stimmen galten hier der Ablehnung; „20 Ja-Stimmen“ neben „abgelehnt“ läse sich verkehrt herum
        teile.append(f"{_mehrzahl(stimmen.ja, 'Stimme', 'Stimmen')} für die Ablehnung")
        if stimmen.nein:
            teile.append(f"{stimmen.nein} dagegen")
    else:
        teile += [_mehrzahl(stimmen.ja, "Ja-Stimme", "Ja-Stimmen")] if stimmen.ja else []
        teile += [_mehrzahl(stimmen.nein, "Nein-Stimme", "Nein-Stimmen")] if stimmen.nein else []
    if stimmen.enthaltungen:
        teile.append(_mehrzahl(stimmen.enthaltungen, "Enthaltung", "Enthaltungen"))
    return f" ({', '.join(teile)})"


def _gezaehlt(zeile: str) -> dict[str, str | None] | None:
    """Stimmen je Seite („ja“, „nein“, „enth“) am Anfang der Zeile; ``None``, wenn dort keine stehen."""
    muster = _GEZAEHLT if _GEZAEHLT.match(zeile) else _BENANNT
    seiten: dict[str, str | None] = {}
    stelle = 0
    while (treffer := muster.match(zeile, stelle)) is not None:
        seite = next(name for name in ("ja", "nein", "enth") if treffer[name])
        if seite in seiten:
            break
        seiten[seite] = treffer["zahl"]
        stelle = treffer.end()
    if seiten:
        return seiten
    kopf = _TABELLE_KOPF.match(zeile)
    if kopf is None:
        return None
    summe, stelle = {"ja": 0, "nein": 0, "enth": 0}, kopf.end()
    while (reihe := _TABELLE_ZEILE.match(zeile, stelle)) is not None:
        for seite in summe:
            summe[seite] += _anzahl(reihe[seite])
        stelle = reihe.end()
        stelle += len(zeile[stelle:]) - len(zeile[stelle:].lstrip())
    # Dahinter darf keine Zahl mehr stehen, die zu einer unvollständigen Zeile gehört
    if stelle == kopf.end() or re.match(r"[^.]{0,60}?\s\d{1,3}(?:\s|$)", zeile[stelle:]):
        return None
    return {seite: str(zahl) for seite, zahl in summe.items()}


def _aus_zahlen(zeile: str) -> _Stimmen | None:
    seiten = _gezaehlt(zeile)
    if seiten is None:
        return None
    if (seiten.get("ja") or "").lower() == "einstimmig":
        return _Stimmen("einstimmig", True, "beschlossen")
    if seiten.get("ja") is None:
        return None
    ja, nein, enthaltungen = (_anzahl(seiten.get(seite)) for seite in ("ja", "nein", "enth"))
    if ja + nein == 0:
        return None
    # Stimmengleichheit ist Ablehnung (§ 50 Abs. 1 GO NRW, ebenso die übrigen Gemeindeordnungen)
    mehrheit = "einstimmig" if ja == 0 or nein == 0 else "mehrheitlich"
    return _Stimmen(mehrheit, ja > nein, "angenommen" if ja > nein else ABGELEHNT, ja, nein, enthaltungen)


def _aus_zeile(zeile: str) -> _Stimmen | None:
    """Ausgang aus dem Text hinter „Abstimmungsergebnis:“."""
    danach = _DANACH.search(zeile)
    genannt = (danach["a"] or danach["b"]).lower().replace("gefasst", "beschlossen") if danach else ""
    if (wort := _WORT.match(zeile)) is not None:
        # „mit großer Mehrheit“, „mehrstimmig“
        mehrheit = "einstimmig" if wort["mehrheit"].lower() == "einstimmig" else "mehrheitlich"
        anfang = _NEUER_SATZ.split(zeile[wort.end("mehrheit") :][:_ZEILE_ANFANG], maxsplit=1)[0]
        if wort["ausgang"] is None:
            if _OHNE_EMPFEHLUNG.search(anfang):
                return _Stimmen("", True, "ohne Beschlussempfehlung")
            if _DAGEGEN.match(anfang):
                return _Stimmen(mehrheit, False, ABGELEHNT)
            if weiter := verfahren(f"wird {anfang}"):
                return _Stimmen(mehrheit, True, verfahren=weiter)
            if _VERFAHREN.search(anfang):
                return None
        ausgang = (wort["ausgang"] or genannt or "beschlossen").lower().replace("kenntnis", "Kenntnis")
        if genannt and (genannt == ABGELEHNT) != (ausgang == ABGELEHNT):
            return None
        gegen = _GEGENSTIMMEN.search(zeile[:_ZEILE_ANFANG])
        if gegen and ausgang != ABGELEHNT:
            return _Stimmen(
                "", True, ausgang, vermerk=f" bei {_mehrzahl(int(gegen['zahl']), 'Gegenstimme', 'Gegenstimmen')}"
            )
        return _Stimmen(mehrheit, ausgang != ABGELEHNT, ausgang)
    zahlen = _aus_zahlen(zeile)
    if zahlen is not None and not (genannt and _TABELLE_KOPF.match(zeile)):
        return None if genannt and (genannt == ABGELEHNT) == zahlen.angenommen else zahlen
    if genannt:
        mehrheit = danach["am"] or danach["m"] if danach else None
        return _Stimmen((mehrheit or "").lower(), genannt != ABGELEHNT, genannt)
    return None


def _verbinden(*teile: str) -> str:
    return " ".join(teil for teil in teile if teil)


def _wortlaut(weiter: Entscheid) -> str:
    """„abgelehnt“, „in den Rat verwiesen“, „Ablehnung empfohlen“."""
    if weiter.empfohlen:
        wort = {ABGELEHNT: "Ablehnung", VERWIESEN: "Verweisung", ABGESETZT: "Absetzung"}.get(weiter.art, "Vertagung")
        return _verbinden(wort, weiter.ziel, "empfohlen")
    return _verbinden(weiter.ziel, weiter.art)


def _beschluss(davor: str) -> tuple[str, bool]:
    """Wortlaut des Beschlusses im Text vor der Abstimmung und ob er unter einer eigenen Überschrift steht."""
    ueberschriften = list(_BESCHLUSS.finditer(davor))
    return (davor[ueberschriften[-1].end() :], True) if ueberschriften else (davor[-_BESCHLUSS_MAX:], False)


def _nur_kenntnis(text: str, *, ganz: bool = False) -> bool:
    """
    Der letzte Satz stellt die Kenntnisnahme fest und entscheidet sonst nichts.

    ``ganz``: Der Text ist der Beschluss selbst; dann darf kein Satz etwas anderes sagen („Der Plan tritt in Kraft“).
    """
    stellen = list(_KENNTNIS.finditer(text))
    if stellen and _KEINE_KENNTNIS.search(stellen[-1][0]):
        return False
    if ganz and any(_AUSSAGE.search(satz) and "Kenntnis" not in satz for satz in saetze(text)):
        return False
    return bool(stellen and _SCHLUSS.fullmatch(text, stellen[-1].end()) and not _ENTSCHEIDET.search(stellen[-1][0]))


def _aus_abstimmung(davor: str, zeile: str, titel: str | None, nummer: str, *, letzte: bool) -> str | None:
    """Ergebnis einer Abstimmung aus dem Text davor und der Zeile dahinter."""
    beschluss, mit_ueberschrift = _beschluss(davor)
    stimmen = _aus_zeile(zeile)
    kenntnis = _nur_kenntnis(beschluss, ganz=mit_ueberschrift) and not _ENTSCHEIDET.search(beschluss)
    if stimmen is None:
        # Zeile ohne Angabe hinter einem Bericht: „… nimmt den Bericht zur Kenntnis. Abstimmungsergebnis:“
        return KENNTNIS if kenntnis and not zeile.strip(_LEER) else None
    if stimmen.verfahren is not None:
        return _verbinden(stimmen.mehrheit, _wortlaut(stimmen.verfahren))
    gefunden = entscheid(beschluss, titel, nummer, ab_anfang=mit_ueberschrift)
    plan = titel is None or not ist_anliegen(titel)
    if gefunden is not None and gefunden.art == ABGELEHNT and not letzte and plan and _ANREGUNG.search(gefunden.satz):
        # Erst über die Anregungen, dann über den Plan: Eine abgewiesene Anregung ändert am Ausgang der Sache nichts
        gefunden = Entscheid(SACHE, satz=gefunden.satz)
    if _KEINE_MEHRHEIT.search(beschluss) and stimmen.angenommen:
        return ABGELEHNT  # Die Stimmen galten dem Antrag, nicht seiner Ablehnung
    if gefunden is not None and gefunden.art not in (SACHE, *_ANDERER_AUSGANG):
        # „Herr A lehnt den Antrag ab“ sagt nichts, die Zeile „3 Ja-Stimmen, 15 Nein-Stimmen“ dahinter schon
        durchgefallen = stimmen.wort == ABGELEHNT and (
            gefunden.art == AUSSPRACHE or (gefunden.art == UNKLAR and stimmen.ja is None)
        )
        return _verbinden(stimmen.mehrheit, ABGELEHNT) + _klammer(stimmen) if durchgefallen else None
    if gefunden is not None and gefunden.art != SACHE:
        if gefunden.art == ABGELEHNT and stimmen.wort == ABGELEHNT and stimmen.ja is None:
            return _verbinden(stimmen.mehrheit, ABGELEHNT)
        if not stimmen.angenommen:
            return None  # Ablehnung oder Verweisung nicht durchgekommen: Was aus der Sache wurde, steht nicht da
        ergebnis = _verbinden(stimmen.mehrheit, _wortlaut(gefunden))
        return ergebnis + stimmen.vermerk + _klammer(stimmen, fuer_ablehnung=gefunden.art == ABGELEHNT)
    bereich = beschluss
    if gefunden is not None and not mit_ueberschrift:
        bereich = beschluss[beschluss.rfind(gefunden.satz) :]  # die Aussprache vor dem Beschlusssatz zählt nicht
    if _VERFAHREN.search(bereich) or (stimmen.wort != ABGELEHNT and _ABLEHNUNG.search(f"{bereich} {zeile[:200]}")):
        return None
    if kenntnis and stimmen.angenommen:
        return KENNTNIS  # Nur Kenntnis genommen, wenn auch einstimmig: „beschlossen“ wäre zu viel
    return _verbinden(stimmen.mehrheit, stimmen.wort) + stimmen.vermerk + _klammer(stimmen)


def _aus_abstimmungen(text: str, zeilen: list[re.Match[str]], titel: str | None, nummer: str) -> str | None:
    """
    Ergebnis aus allen Abstimmungen des Punkts; ``None``, wenn eine unklar ist oder sie verschieden ausgehen.

    Mehrere sind üblich, etwa bei Bauleitplänen (Anregungen, Änderung, Satzung). Sind alle angenommen, ist die Sache
    beschlossen; die Stimmen einer einzelnen Abstimmung stehen dann nicht dabei.
    """
    ergebnisse = []
    ende = 0
    for stelle, treffer in enumerate(zeilen):
        letzte = stelle + 1 == len(zeilen)
        zeile = text[treffer.end() : None if letzte else zeilen[stelle + 1].start()]
        weiterer = _WEITERER.search(zeile)
        if weiterer and letzte:
            return None
        zeile = zeile[: weiterer.start()] if weiterer else zeile
        ergebnis = _aus_abstimmung(text[ende : treffer.start()], zeile, titel, nummer, letzte=letzte)
        if ergebnis is None:
            return None
        ergebnisse.append(ergebnis)
        ende = treffer.end()
    if len(ergebnisse) == 1:
        return ergebnisse[0]
    arten = {_art(ergebnis) for ergebnis in ergebnisse}
    if len(arten) > 1:
        return None
    if len(set(ergebnisse)) == 1 and "(" not in ergebnisse[0]:
        return ergebnisse[0]
    if (art := arten.pop()) not in ("beschlossen", ABGELEHNT):
        return art if art == KENNTNIS else None
    for wort in ("einstimmig", "mehrheitlich"):
        if all(ergebnis.startswith(wort) for ergebnis in ergebnisse):
            return f"{wort} {art}"
    return art


def _art(ergebnis: str) -> str:
    """Gleichartige Ergebnisse mehrerer Abstimmungen: beschlossen, abgelehnt, zur Kenntnis genommen, sonst der Wortlaut."""
    if ergebnis == KENNTNIS:
        return KENNTNIS
    if ABGELEHNT in ergebnis:
        return ABGELEHNT
    if re.search(r"vertagt|zurückgestellt|verwiesen|abgesetzt|empfohlen|ohne", ergebnis):
        return re.sub(r"^(?:einstimmig|mehrheitlich)\s+|\s*\(.*$", "", ergebnis)
    return "beschlossen"


def _aus_satz(text: str, satz: re.Match[str], titel: str | None, nummer: str) -> str | None:
    """Ergebnis aus „Der Rat beschließt einstimmig …“: Der Rest des Satzes sagt, was."""
    ab = text[satz.start("verb") :]
    if _DAGEGEN.match(satz["rest"]):
        return f"{satz['mehrheit']} {ABGELEHNT}"
    gefunden = entscheid(ab, titel, nummer, ab_anfang=True)
    if _ABLEHNUNG.search(satz["rest"]) and (gefunden is None or gefunden.art == SACHE):
        return None  # „mehrheitlich bei … und Ablehnung zu Ziffer 1“
    if gefunden is not None and gefunden.art not in (SACHE, *_ANDERER_AUSGANG):
        return None
    vermerk = _VERMERK.search(satz["rest"])
    anhang = f" {vermerk[1].strip()}" if vermerk else ""
    if gefunden is not None and gefunden.art != SACHE:
        return _verbinden(satz["mehrheit"], _wortlaut(gefunden)) + anhang
    inhalt = text[satz.end() :]
    if _nur_kenntnis(inhalt, ganz=True) and not _ENTSCHEIDET.search(inhalt):
        return KENNTNIS  # „… fasst einstimmig folgenden Beschluss: Der Ausschuss nimmt den Bericht zur Kenntnis.“
    if _VERFAHREN.search(saetze(ab)[0]):
        return None
    ausgang = _VERB.get(satz["verb"], "beschlossen")
    if _EMPFEHLUNG.match(text, satz.end()):
        ausgang = "empfohlen"
    return f"{satz['mehrheit']} {ausgang}{anhang}"


def _grossschreiben(text: str) -> str:
    """
    Großschreibung, an der die Regeln Sätze und Gremien erkennen, für durchgehend kleingeschriebene Texte.

    more! rubin liefert Beschlüsse von vor 2014 so („der rat beschließt einstimmig: …“).
    """
    text = _KLEIN_TOP.sub("TOP", text)
    text = _KLEIN_NOMEN.sub(lambda treffer: treffer[0].capitalize(), text)
    text = _KLEIN_GREMIUM.sub(lambda treffer: treffer[0].capitalize(), text)
    return _KLEIN_SATZANFANG.sub(lambda treffer: treffer[0].upper(), text)


def _aus_schlusssatz(text: str, titel: str | None, nummer: str) -> str | None:
    """Ergebnis aus „Der Antrag wird mehrheitlich abgelehnt.“ am Ende des Textes, ohne eigene Zeile."""
    gefunden = entscheid(_ANHANG.sub("", text), titel, nummer, ab_anfang=False)
    if gefunden is None or gefunden.art not in _ANDERER_AUSGANG or _RUECKBLICK.search(gefunden.satz):
        return None
    if len(gefunden.satz) > _SCHLUSSSATZ_MAX:
        return None  # Satzgrenzen nicht erkennbar
    mehrheit = _MEHRHEITSWORT.search(gefunden.satz)
    return _verbinden(mehrheit[0] if mehrheit else "", _wortlaut(gefunden))


def ergebnis_aus_formel(text: str, titel: str | None = None, nummer: str = "") -> str | None:
    """
    Kurzer Ergebnistext aus der Schlussformel oder dem einleitenden Satz; ``None``, wenn er nicht eindeutig ist.

    Mit ``titel`` und ``nummer`` des Punkts zählt ein abgelehnter oder abgesetzter Gegenstand nur, wenn er der Punkt ist.
    """
    text = _GESPERRT.sub(lambda treffer: treffer[0].replace(" ", ""), text)
    if text == text.lower():
        text = _grossschreiben(text)
    ergebnis = _ergebnis(text, titel, nummer)
    if ergebnis and ABGELEHNT in ergebnis and titel and TITEL_TAGESORDNUNG.search(titel) and not ist_anliegen(titel):
        return None  # Abgelehnt ist ein Änderungswunsch, nicht die Tagesordnung
    return ergebnis


def _ergebnis(text: str, titel: str | None, nummer: str) -> str | None:
    if _ANDERE_ABSTIMMUNG.search(text):
        return None
    zeilen = list(_ZEILE.finditer(text))
    if zeilen:
        return _aus_abstimmungen(text, zeilen, titel, nummer)
    if _nur_kenntnis(text) and not _ENTSCHIEDEN.search(text):
        return KENNTNIS  # Verweise und Wünsche in der Aussprache davor zählen nicht
    gefunden = list(_SATZ.finditer(text))
    if len(gefunden) == 1:
        return _aus_satz(text, gefunden[0], titel, nummer)
    if gefunden:
        return None
    if (schluss := _aus_schlusssatz(text, titel, nummer)) is not None:
        return schluss
    if _VERFAHREN.search(text):
        return None
    if _KENNTNIS.search(text) and not _ENTSCHEIDET.search(text) and not _KEINE_KENNTNIS.search(text):
        return KENNTNIS
    return None
