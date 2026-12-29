# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ergebnis aus der festen Schlussformel eines Beschlusstexts (Issue #2041).

Viele Kommunen halten das Ergebnis am Ende des Beschlusses in einer eigenen Zeile fest („Abstimmungsergebnis: 20
Ja-Stimmen, 12 Nein-Stimmen“) oder im einleitenden Satz („Der Kreistag beschließt einstimmig bei Enthaltung der
Fraktion A: …“). ``ergebnis_aus_formel`` macht daraus einen kurzen Ergebnistext in der Form, die andere Quellen in OParl
``AgendaItem.result`` liefern: „einstimmig beschlossen“, „mehrheitlich abgelehnt (5 Ja-Stimmen, 8 Nein-Stimmen)“,
„zur Kenntnis genommen“.

Leer bleibt das Ergebnis, wenn mehrere Abstimmungen verschieden ausgehen, bei Änderungs- und Verfahrensanträgen und wenn
der Beschluss von einer Vertagung, Verweisung oder Absetzung spricht: „einstimmig“ hieße dort nicht, dass die Sache
beschlossen ist.
"""

from __future__ import annotations

import re
from typing import Final

KENNTNIS: Final = "zur Kenntnis genommen"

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
#: Ausgang des Verfahrens statt der Sache
_VERFAHREN: Final = re.compile(
    r"\b(?:vertagt|vertagen|Vertagung|(?<!Richtung )verschoben|verschieben|zurückgestellt|zurückzustellen|abgesetzt|abzusetzen|"
    r"verwiesen|verweist|verweisen|Verweisung|überwiesen|überweist|zurückgezogen|zurückzuziehen|nicht behandelt|"
    r"nicht beraten|(?:ohne|keine) (?:Beschluss|Empfehlung|Votum|Abstimmung)\w*|entfällt|"
    r"(?:nächsten?|kommenden?|folgenden?) (?:\w+)?sitzung|erneut (?:beraten|behandelt|zu beraten|vorgelegt|vorzulegen|eingebracht))\b",
    re.IGNORECASE,
)
#: Abgestimmt über die Ablehnung („Der Antrag wird abgelehnt. Abstimmungsergebnis: 20 Ja-Stimmen“): Mehr Ja-Stimmen
#: heißen hier das Gegenteil von angenommen
_ABLEHNUNG: Final = re.compile(r"\b(?:abgelehnt|abzulehnen|ablehnen|Ablehnung|lehnt)\b", re.IGNORECASE)
#: Dasselbe ohne das Wort: „Dem Antrag wird nicht entsprochen“, „Der Antrag findet keine Mehrheit“
_NICHT_GEFOLGT: Final = re.compile(
    r"\b(?:\w*antr[aä]g\w*|\w*vorlage|\w*vorschlag\w*|Anregung|Eingabe|Beschwerde)\b[^.:]{0,80}?\b"
    r"(?:nicht\s+(?:\w+\s+){0,2}(?:zuzustimmen|zugestimmt|gefolgt|zu folgen|entsprochen|zu entsprechen|verfolgt|"
    r"weiterverfolgt|zu verfolgen|angenommen|anzunehmen|stattgegeben|stattzugeben|zu)|keine Mehrheit|"
    r"zurückgewiesen|zurückzuweisen)\b|\bstimmt\b[^.:]{0,120}?\bnicht zu\b",
    re.IGNORECASE,
)
#: Danach entscheidet das Gremium doch noch in der Sache: Anregungen zum Bebauungsplan, dann die Satzung
_DANN_BESCHLOSSEN: Final = re.compile(
    r"\b(?:beschließt|beschlossen|Satzung|aufgehoben|aufgestellt|(?<!nicht )gefolgt|(?<!nicht )zugestimmt)\b",
    re.IGNORECASE,
)
_ANREGUNG: Final = re.compile(r"(?:Anregung|Eingabe|Beschwerde)\b", re.IGNORECASE)
#: Verfahren, das nur im Beschlusssatz selbst zählt; in der Aussprache davor kommt es oft vor
_VERFAHREN_SATZ: Final = re.compile(
    r"\b(?:geschoben|zu schieben|von der Tagesordnung|"
    r"(?:Beratung|Debatte|Aussprache|Rednerliste) zu (?:schließen|beenden))\b",
    re.IGNORECASE,
)
_SATZENDE: Final = re.compile(r"(?<!\d)(?<!\b[A-Za-z])(?<!Nr)(?<!Abs)[.“](?=\s+[A-ZÄÖÜ„]|\s*$)")
_LEHNT_AB: Final = re.compile(r"\b(?:abgelehnt|lehnt)\b", re.IGNORECASE)
#: „einstimmig dagegen“, „einstimmig bei 3 Gegenstimmen“: Mehrheit und Richtung passen nicht zusammen
_DAGEGEN: Final = re.compile(r"^\W*(?:\w+\s+){0,4}?(?:dagegen|gegen\s+(?:den|die|das)\s+(?!Stimm))\b", re.IGNORECASE)
_EINSTIMMIG_GEGEN: Final = re.compile(r"\beinstimmig\b[^.]{0,40}?\b[1-9]\d*\s+Gegenstimme", re.IGNORECASE)
#: So viel Text hinter „einstimmig“ in der Zeile kann das Verfahren betreffen („einstimmig in den Rat verwiesen“)
_ZEILE_ANFANG: Final = 60
#: Nein-Stimmen erst hinter den Enthaltungen („12 Ja-Stimmen, 3 Enthaltungen, 15 Nein-Stimmen“)
_NEIN_SPAETER: Final = re.compile(
    r"\W*(?:\w+\W+){0,3}?(?:Nein\s?-?\s?Stimme|Gegenstimme|Stimmen?\s+dagegen)", re.IGNORECASE
)
#: Hinter der Abstimmung folgt ein weiterer Beschluss
_WEITERER: Final = re.compile(r"\bBeschluss(?:vorschlag)?\b[^.:]{0,40}:")
#: Beginn des Beschlusses hinter Sachdarstellung und Aussprache
_BESCHLUSS: Final = re.compile(r"\bBeschluss(?:vorschlag|empfehlung|entwurf)?\b[^.:]{0,60}:")
#: Ohne diese Überschrift gilt so viel Text vor der Abstimmung als Beschluss (Zeichen)
_BESCHLUSS_MAX: Final = 700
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
_ZAHL: Final = rf"(?P<{{0}}>\d{{{{1,3}}}}|{_KEINE}|einstimmig)"
#: „Ja-Stimmen: 24 Nein-Stimmen: - Enthaltungen: 2“
_BENANNT: Final = re.compile(
    rf"[-–\s]*Ja\s?-?\s?Stimmen?\s*:?\s*{_ZAHL.format('ja')}?(?:\s*\([^()]*\))?[\s,;]*"
    rf"Nein\s?-?\s?Stimmen?\s*:?\s*{_ZAHL.format('nein')}?(?:\s*\([^()]*\))?[\s,;]*"
    rf"(?:(?:Stimm)?[Ee]nthaltung(?:en)?\s*:?\s*{_ZAHL.format('enth')}?)?",
    re.IGNORECASE,
)
#: „20 Ja-Stimmen, 12 Nein-Stimmen, 1 Stimmenthaltung“, „15 Stimmen dafür, 2 Stimmen dagegen“
_GEZAEHLT: Final = re.compile(
    r"[-–\s]*(?P<ja>\d{1,3})\s*(?:Ja\s?-?\s?Stimmen?|Stimmen?\s+dafür)[\s,;]*"
    r"(?:(?:und\s+)?(?P<nein>\d{1,3}|keine?)\s*(?:Nein\s?-?\s?Stimmen?|Gegenstimmen?|Stimmen?\s+dagegen)[\s,;]*)?"
    r"(?:(?:und\s+)?(?P<enth>\d{1,3}|keine?)\s*(?:Stimm)?enthaltung(?:en)?)?",
    re.IGNORECASE,
)
#: „12 Stimmen dagegen, 1 Stimme dafür, 2 Enthaltungen“
_UMGEKEHRT: Final = re.compile(
    r"[-–\s]*(?P<nein>\d{1,3})\s*(?:Nein\s?-?\s?Stimmen?|Stimmen?\s+dagegen)[\s,;]*"
    r"(?:und\s+)?(?P<ja>\d{1,3})\s*(?:Ja\s?-?\s?Stimmen?|Stimmen?\s+dafür)[\s,;]*"
    r"(?:(?:und\s+)?(?P<enth>\d{1,3}|keine?)\s*(?:Stimm)?enthaltung(?:en)?)?",
    re.IGNORECASE,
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
_SCHLUSS: Final = re.compile(r"(?:\s*(?:genommen|%\w+%|[\d/]+|[.;,„“\"]))*\s*")
_LEER: Final = " .:;-–"
_ENTSCHEIDET: Final = re.compile(
    r"\b(?:beschlie(?:ß|ss)t|beschlie(?:ß|ss)en|beauftragt|empfiehlt|genehmigt|zugestimmt|abgelehnt|"
    r"stimmt|bestellt|wählt)\b"
)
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


def _anzahl(roh: str | None) -> int | None:
    if roh is None:
        return None
    return int(roh) if roh.isdigit() else None if roh.lower() == "einstimmig" else 0


def _mit_zahlen(ja: int, nein: int, enthaltungen: int | None) -> str | None:
    if ja + nein == 0:
        return None
    teile = [f"{zahl} {art}-Stimme{'' if zahl == 1 else 'n'}" for zahl, art in ((ja, "Ja"), (nein, "Nein")) if zahl]
    if enthaltungen:
        teile.append(f"{enthaltungen} Enthaltung{'' if enthaltungen == 1 else 'en'}")
    wort = "einstimmig" if nein == 0 else "mehrheitlich"
    # Stimmengleichheit ist Ablehnung (§ 50 Abs. 1 GO NRW, ebenso die übrigen Gemeindeordnungen)
    ausgang = "angenommen" if ja > nein else "abgelehnt"
    return f"{wort if ja else 'einstimmig'} {ausgang} ({', '.join(teile)})"


def _aus_zeile(zeile: str) -> str | None:
    """Ergebnis aus dem Text hinter „Abstimmungsergebnis:“."""
    danach = _DANACH.search(zeile)
    genannt = (danach["a"] or danach["b"]).lower().replace("gefasst", "beschlossen") if danach else None
    if (wort := _WORT.match(zeile)) is not None:
        dahinter = zeile[wort.end("mehrheit") :][:_ZEILE_ANFANG]
        if _VERFAHREN.search(dahinter) or _DAGEGEN.match(dahinter) or _EINSTIMMIG_GEGEN.search(zeile[:_ZEILE_ANFANG]):
            return None
        ausgang = (wort["ausgang"] or genannt or "beschlossen").lower()
        if genannt and (genannt == "abgelehnt") != (ausgang == "abgelehnt"):
            return None
        # „mit großer Mehrheit“, „mehrstimmig“
        mehrheit = "einstimmig" if wort["mehrheit"].lower() == "einstimmig" else "mehrheitlich"
        return f"{mehrheit} {ausgang.replace('kenntnis', 'Kenntnis')}"
    zahlen = _BENANNT.match(zeile) or _UMGEKEHRT.match(zeile) or _GEZAEHLT.match(zeile)
    if zahlen is not None:
        if (zahlen["ja"] or "").lower() == "einstimmig":
            return "einstimmig beschlossen"
        ja, nein = _anzahl(zahlen["ja"]), _anzahl(zahlen["nein"])
        if nein is None and _NEIN_SPAETER.match(zeile, zahlen.end()):
            return None
        text = _mit_zahlen(ja, nein or 0, _anzahl(zahlen["enth"])) if ja is not None else None
        if text is None or (genannt and (genannt == "abgelehnt") != ("abgelehnt" in text)):
            return None
        return text
    if genannt:
        mehrheit = danach["am"] or danach["m"] if danach else None
        return f"{mehrheit.lower()} {genannt}" if mehrheit else genannt
    return None


def _beschluss(davor: str) -> str:
    """Wortlaut des Beschlusses im Text vor der Abstimmung, ohne Sachdarstellung und Aussprache."""
    ueberschriften = list(_BESCHLUSS.finditer(davor))
    return davor[ueberschriften[-1].end() :] if ueberschriften else davor[-_BESCHLUSS_MAX:]


def _nicht_gefolgt(text: str) -> bool:
    """Der Beschluss weist das Anliegen ab und entscheidet danach nichts anderes mehr."""
    treffer = list(_NICHT_GEFOLGT.finditer(text))
    return bool(treffer and not _DANN_BESCHLOSSEN.search(text, treffer[-1].end()))


def _satz_dagegen(text: str, satz: re.Match[str]) -> bool:
    """Der Satz „… beschließt einstimmig, …“ lehnt ab oder regelt das Verfahren, oder danach folgt eine Ablehnung."""
    ende = _SATZENDE.search(text, satz.end("mehrheit"))
    wortlaut = text[satz.start("verb") : ende.end() if ende else None]
    return bool(
        _ABLEHNUNG.search(wortlaut)
        or _VERFAHREN_SATZ.search(wortlaut)
        or _DAGEGEN.match(satz["rest"])
        or _LEHNT_AB.search(text, satz.end("mehrheit"))
        or _nicht_gefolgt(text[satz.start("verb") :])
    )


def _nur_kenntnis(text: str) -> bool:
    """Der letzte Satz stellt die Kenntnisnahme fest und entscheidet sonst nichts."""
    saetze = list(_KENNTNIS.finditer(text))
    if saetze and _KEINE_KENNTNIS.search(saetze[-1][0]):
        return False
    return bool(saetze and _SCHLUSS.fullmatch(text, saetze[-1].end()) and not _ENTSCHEIDET.search(saetze[-1][0]))


def _aus_abstimmung(davor: str, zeile: str, *, letzte: bool) -> str | None:
    """Ergebnis einer Abstimmung aus dem Text davor und der Zeile dahinter."""
    beschluss = _beschluss(davor)
    if _VERFAHREN.search(beschluss) or _VERFAHREN_SATZ.search(beschluss):
        return None
    ergebnis = _aus_zeile(zeile)
    kenntnis = _nur_kenntnis(beschluss) and not _ENTSCHEIDET.search(beschluss)
    if ergebnis is None:
        # Zeile ohne Angabe hinter einem Bericht: „… nimmt den Bericht zur Kenntnis. Abstimmungsergebnis:“
        return KENNTNIS if kenntnis and not zeile.strip(_LEER) else None
    if "abgelehnt" in ergebnis:
        return ergebnis
    if _ABLEHNUNG.search(f"{beschluss} {zeile[:200]}"):
        return None
    # Erst über die Anregungen, dann über den Plan: Eine abgewiesene Anregung ändert am Ausgang der Sache nichts
    if _nicht_gefolgt(beschluss) and (letzte or not _ANREGUNG.search(beschluss)):
        return None
    # Nur Kenntnis genommen, wenn auch einstimmig: „beschlossen“ wäre zu viel
    return KENNTNIS if kenntnis else ergebnis


def _aus_abstimmungen(text: str, zeilen: list[re.Match[str]]) -> str | None:
    """
    Ergebnis aus allen Abstimmungen des Punkts; ``None``, wenn eine unklar ist oder sie verschieden ausgehen.

    Mehrere sind üblich, etwa bei Bauleitplänen (Anregungen, Änderung, Satzung). Sind alle angenommen, ist die Sache
    beschlossen; die Stimmen einer einzelnen Abstimmung stehen dann nicht dabei.
    """
    ergebnisse = []
    ende = 0
    for nummer, treffer in enumerate(zeilen):
        letzte = nummer + 1 == len(zeilen)
        zeile = text[treffer.end() : None if letzte else zeilen[nummer + 1].start()]
        weiterer = _WEITERER.search(zeile)
        if weiterer and letzte:
            return None
        zeile = zeile[: weiterer.start()] if weiterer else zeile
        ergebnis = _aus_abstimmung(text[ende : treffer.start()], zeile, letzte=letzte)
        if ergebnis is None:
            return None
        ergebnisse.append(ergebnis)
        ende = treffer.end()
    if len(ergebnisse) == 1:
        return ergebnisse[0]
    if any("abgelehnt" in ergebnis or ergebnis == KENNTNIS for ergebnis in ergebnisse):
        return ergebnisse[0] if len(set(ergebnisse)) == 1 and ergebnisse[0] == KENNTNIS else None
    for wort in ("einstimmig", "mehrheitlich"):
        if all(ergebnis.startswith(wort) for ergebnis in ergebnisse):
            return f"{wort} beschlossen"
    return "beschlossen"


def ergebnis_aus_formel(text: str) -> str | None:
    """Kurzer Ergebnistext aus der Schlussformel oder dem einleitenden Satz; ``None``, wenn er nicht eindeutig ist."""
    text = _GESPERRT.sub(lambda treffer: treffer[0].replace(" ", ""), text)
    if _ANDERE_ABSTIMMUNG.search(text):
        return None
    zeilen = list(_ZEILE.finditer(text))
    if zeilen:
        return _aus_abstimmungen(text, zeilen)
    if _nur_kenntnis(text) and not _ENTSCHIEDEN.search(text):
        return KENNTNIS  # Verweise und Wünsche in der Aussprache davor zählen nicht
    if _VERFAHREN.search(text):
        return None
    saetze = list(_SATZ.finditer(text))
    if len(saetze) == 1:
        satz = saetze[0]
        if _satz_dagegen(text, satz):
            return None
        vermerk = _VERMERK.search(satz["rest"])
        ausgang = _VERB.get(satz["verb"], "beschlossen")
        if _EMPFEHLUNG.match(text, satz.end()):
            ausgang = "empfohlen"
        return f"{satz['mehrheit']} {ausgang}" + (f" {vermerk[1].strip()}" if vermerk else "")
    if not saetze and _KENNTNIS.search(text) and not _ENTSCHEIDET.search(text) and not _KEINE_KENNTNIS.search(text):
        return KENNTNIS
    return None
