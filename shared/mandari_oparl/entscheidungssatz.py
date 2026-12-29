# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Was ein Beschluss entscheidet: die Sache selbst, ihre Ablehnung oder nur das weitere Verfahren (Issue #2041).

„Abstimmungsergebnis: einstimmig“ sagt allein nichts über den Ausgang. Lautet der Beschluss „Dem Antrag wird nicht
zugestimmt“, ist der Antrag einstimmig abgelehnt; lautet er „Die Vorlage wird in den Rat verwiesen“, ist sie einstimmig
in den Rat verwiesen. ``entscheid`` liest das aus dem entscheidenden Satz:

- Steht der Beschluss unter einer eigenen Überschrift, müssen alle seine Entscheidungen gleich lauten; nur abgewiesene
  Anregungen vor der Entscheidung über den Plan stören nicht. Sonst ist der Ausgang ``UNKLAR``.
- Ohne Überschrift gehen Sachdarstellung und Aussprache voraus. Es zählt der letzte Satz, in dem das Gremium entscheidet.
- Ein Satz über etwas anderes als den Punkt (Antrag einer Fraktion zu einer Vorlage, anderer Punkt) ist ``FREMD``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

SACHE: Final = "sache"
ABGELEHNT: Final = "abgelehnt"
VERTAGT: Final = "vertagt"
ZURUECKGESTELLT: Final = "zurückgestellt"
VERWIESEN: Final = "verwiesen"
ABGESETZT: Final = "abgesetzt"
#: Entscheidung über einen Antrag oder Punkt, um den es hier nicht geht
FREMD: Final = "fremd"
#: Wunsch oder Meinung aus der Aussprache („Herr A lehnt den Antrag ab“)
AUSSPRACHE: Final = "aussprache"
UNKLAR: Final = "unklar"

#: Längstes Ziel einer Verweisung (Zeichen); darüber ist es kein Gremium mehr, sondern ein Nebensatz
_ZIEL_MAX: Final = 110

_SATZENDE: Final = re.compile(r"(?<!\d)(?<!\b[A-Za-z])(?<!Nr)(?<!Abs)(?<!LINKE)[.“](?=\s+[A-ZÄÖÜ„]|\s*$)")
#: Gremium, Runde oder Sitzung, die weiterberät
_RUNDE: Final = (
    r"(?:\w*[Rr]at(?:e?s)?|\w*[Tt]ag(?:e?s)?|\w*[Aa]ussch[uü]ss(?:es?|en)?|\w*[Vv]ersammlung|\w*[Kk]ommission|"
    r"\w*[Vv]ertretung|\w*[Ff]raktion(?:en)?|\w*[Gg]ruppe|\w*[Kk]reis|\w*[Bb]eirat|\w*[Bb]eratung(?:en)?|\w*-?[Ss]itzung(?:en)?|"
    r"HFA|JHA)"
)
_ZIEL: Final = re.compile(r"\b(?:in|an|auf)\s+(?:den|die|das|einen?|eine)\s+(?=\S)")
#: Ein Gremium, nicht nur eine Sitzung („in die Sitzung am 08.09.2015“)
_GREMIUM: Final = re.compile(
    r"\b\w*(?:[Rr]at(?:e?s)?|[Tt]ag(?:e?s)?|[Aa]ussch[uü]ss(?:es?|en)?|[Vv]ersammlung|[Kk]ommission|[Vv]ertretung|[Ff]raktion(?:en)?|"
    r"[Gg]ruppe|[Bb]eirat|HFA|JHA)\b"
)
#: Hier endet das Ziel: Nebensatz, Zweck, Platzhalter
_ZIEL_ENDE: Final = re.compile(
    r"\s*(?:[;:(%“]|\.(?:\s(?!(?:Jan|Feb|März|Apr|Mai|Jun|Jul|Aug|Sep|Okt|Nov|Dez))|$)|"
    r",\s+(?:der|die|das|um|da|wo|weil|bis|so|nach|nachdem|sobald|sofern|falls|wenn)\b|"
    r"\b(?:zu|zur|zum|um|damit|mit|vertagt|bzw)\b)"
)
#: Ohne Partizip dahinter („verweist … an den Rat und bittet …“) endet es auch hier, nicht in „Haupt- und Finanzausschuss“
_ZIEL_ENDE_OFFEN: Final = re.compile(rf"(?:{_ZIEL_ENDE.pattern}|,|(?<!-)\s+(?:und|sowie)\b)")
_AUF_SITZUNG: Final = re.compile(r"auf\s+\w+\s+(?:\w+\s+){0,2}?\w*[Ss]itzung")
_ZIEL_KLEIN: Final = re.compile(r"\s+für\s+[^A-ZÄÖÜ]*$")
_ZIEL_VERB: Final = re.compile(
    r"\b(?:zurück)?(?:verwiesen|überwiesen|verschoben|geschoben|vertagt)\b(?!\s+(?:den|die|das)\b)|"
    r"\bzu (?:verweisen|überweisen|vertagen|(?:ver)?schieben)\b"
)
#: Was vertagt oder verschoben wird; „Die Baugrenze wird verschoben“ ist Inhalt, kein Verfahren
_PUNKT: Final = re.compile(
    r"\b(?:TOP(?:['’]?s)?|\w*[Pp]unkte?s?|\w*[Aa]ntr(?:ag|äge)s?|\w*[Vv]orlagen?|\w*[Aa]nregung(?:en)?|Angelegenheit|Thema|Thematik|Sache|"
    r"\w*[Bb]eratung(?:en)?|\w*[Bb]eschl(?:uss|üsse|ussfassung)|\w*[Ee]ntscheidung|\w*[Aa]bstimmung|Drucksache|Wahl)\b"
)
_NAECHSTE_SITZUNG: Final = re.compile(
    r"\b(?:nächst|kommend|folgend|späte?r)\w*\s+(?:\w+\s+){0,2}?\w*[Ss]itzung", re.IGNORECASE
)

# Die Muster suchen höchstens 600 Zeichen weit, damit ein langer Text ohne Satzzeichen den Abgleich nicht aufhält
_VERWEISUNG: Final = re.compile(
    r"\b(?:wird|werden)\b[^:]{0,600}?\b(?:zurück)?(?:verwiesen|überwiesen)\b|\bzu (?:verweisen|überweisen)\b|\bzurückzuverweisen\b|"
    r"\b(?:verweist|überweist)\b(?!\s+(?:auf|darauf|hierzu|dazu|bei)\b)(?=.{0,600}?\b(?:in|an)\s+(?:den|die|das)\b)"
)
_VERSCHIEBUNG: Final = re.compile(
    r"\b(?:wird|werden|soll|sollen)\b[^:]{0,600}?\b(?:verschoben|geschoben)\b|\bzu (?:ver)?schieben\b|^\W*Verschiebung\b"
)
_VERTAGUNG: Final = re.compile(
    r"\b(?:wird|werden)\b[^:]{0,600}?\bvertagt\b|\bzu vertagen\b|\bvertagt\s+(?:den|die|das)\b"
)
_ZURUECKSTELLUNG: Final = re.compile(
    r"\b(?:wird|werden)\b[^:]{0,600}?\bzurückgestellt\b|\bzurückzustellen\b|\bstellt\b[^.:]{0,600}?\bzurück\b"
)
_ABSETZUNG: Final = re.compile(
    r"\bvon der (?:heutigen )?Tagesordnung\b[^.:]{0,60}?\b(?:genommen|abgesetzt|gestrichen|zu nehmen|abzusetzen|zu streichen)\b|"
    r"\b(?:wird|werden)\s+(?:\w+\s+){0,2}?abgesetzt\b|\bAbsetzung\b[^.:]{0,60}?\bvon der Tagesordnung\b"
)
#: „wird abgelehnt“, „lehnt den Antrag ab“, „dem Antrag nicht zuzustimmen“, „weist die Eingabe zurück“
_ABLEHNUNG: Final = re.compile(
    r"\b(?:wird|werden)\b[^:]{0,600}?\babgelehnt\b|\babzulehnen\b|\blehnt\b[^.:]{0,600}?\bab\b|\blehnt\b[^.:]{0,600}$|"
    r"\b(?:wird|werden)\b[^:]{0,600}?\b(?:nicht\s+(?:weiter\s+)?(?:gefolgt|zugestimmt|entsprochen|stattgegeben|verfolgt|weiterverfolgt|"
    r"angenommen)|zurückgewiesen)\b|\bnicht\s+(?:weiter\s+)?(?:zuzustimmen|zu folgen|zu entsprechen|zu verfolgen|anzunehmen|"
    r"stattzugeben)\b|\bzurückzuweisen\b|\bweist\b[^.:]{0,600}?\bzurück\b|\bstimmt\b[^.:]{0,600}?\bnicht\s+zu\b|"
    r"\bstimmt\b[^.:]{0,600}?\bgegen\s+(?:den|die|das)\b",
)
#: Was abgelehnt sein kann, damit es der Punkt ist; „Aufnahmen über die Zügigkeit hinaus abzulehnen“ ist Inhalt
_ANLIEGEN: Final = re.compile(
    r"\b(?:\w+-)?\w*(?:[Aa]ntr[aä]g|[Aa]nregung|[Vv]orlage|[Vv]orschl[aä]g|[Vv]oranfrage|[Ee]ingabe|[Bb]eschwerde|[Ee]inwendung|"
    r"[Ee]inspr[uü]ch|[Bb]efreiung|[Bb]auvorhaben|[Aa]nliegen|[Pp]etition|[Rr]esolution|[Bb]ürgerbegehren)\w*"
)
#: Entscheidung in der Sache
_ZUSTIMMUNG: Final = re.compile(
    r"\b(?:beschlie(?:ß|ss)t|beschlossen|zugestimmt|angenommen|genehmigt|gefolgt|entsprochen|stattgegeben|bewilligt|"
    r"zuzustimmen|zu beschließen|Satzung|aufgehoben|aufgestellt|gewählt|bestellt)\b|\bstimmt\b[^.:]{0,600}?\bzu\b"
)
#: Auftrag neben der eigentlichen Entscheidung („Der Antrag wird zurückgestellt. Die Verwaltung wird beauftragt …“)
_AUFTRAG: Final = re.compile(r"\bVerwaltung\s+(?:wird|soll)\b")
_KENNTNIS: Final = re.compile(r"\bKenntnis\b")
_VERNEINT: Final = re.compile(
    r"\bnicht\s+(?:vertagt|verwiesen|überwiesen|abgesetzt|zurückgestellt|abgelehnt|verschoben|zu vertagen)\b"
)
#: Das Gremium selbst entscheidet („Der Rat lehnt …“), nicht eine Person oder Fraktion in der Aussprache
_GREMIUM_ENTSCHEIDET: Final = re.compile(
    r"\b(?:Der|Die|Das|Den|Dem)\s+(?:[\w,.\-/]+\s+){0,12}?(?:\w*[Rr]at|\w*[Tt]ag|Gremium|\w*[Aa]usschuss|\w*[Vv]ersammlung|"
    r"\w*[Kk]ommission|\w*[Bb]eirat|Bezirksvertretung)\b(?:(?!\b(?:Herr|Frau|Fraktion|Rm|Stadtv\w*)\b)[^:]){0,160}?"
    r"\b(?:beschlie(?:ß|ss)t|empfiehlt|stimmt|lehnt|weist|verweist|überweist|vertagt|stellt|genehmigt|fasst|spricht)\b"
)
_BESCHLIESST: Final = re.compile(r"\b(?:Der|Die|Das)\s[^.:]{0,600}?\bbeschlie(?:ß|ss)t\b")
_PASSIV: Final = re.compile(r"\b(?:wird|werden)\b(?!\s+(?:darum\s+)?gebeten)")
#: Antrag zum Verfahren unmittelbar vor der Abstimmung („beantragt, den Punkt in den Rat zu verweisen“)
_BEANTRAGT: Final = re.compile(r"\b(?:beantragte?n?|schlägt vor|schlug vor|lässt\b.{0,300}?\babstimmen)\b")
_EMPFOHLEN: Final = re.compile(r"\bempfiehlt\b|\bempfohlen\b")

#: Punkt über die Tagesordnung selbst: Was dort abgesetzt oder vertagt wird, sind andere Punkte
TITEL_TAGESORDNUNG: Final = re.compile(
    r"\bTagesordnung\b|\bEröffnung\b|\bBegrüßung\b|\bFormalien\b|\bBeschlussfähigkeit\b|\bRegularien\b", re.IGNORECASE
)
_ANDERER_PUNKT: Final = re.compile(
    r"\b(?:TOP(?:['’]?s)?|(?:Tagesordnungsp|P)unkte?s?)\s+((?:[IVX]+\.)?\d+[a-z]?(?:\.\w{1,3})*)"
)
#: Titel eines Punkts, der selbst ein Anliegen ist; sonst gilt ein abgelehnter Antrag nicht dem Punkt
_TITEL_ANLIEGEN: Final = re.compile(
    r"antr[aä]g|anregung|eingabe|beschwerde|vorschl[aä]g|resolution|anfrage|befreiung|§\s*24|petition|"
    r"einwendung|einwand|einspr[uü]ch",
    re.IGNORECASE,
)
#: „Bebauungsplan Nr. 153: I. Beschlussfassung über Anregungen, II. Satzungsbeschluss“ ist ein Plan, kein Anliegen
_TITEL_PLAN: Final = re.compile(r"\w*(?:plan(?:e?s)?|pläne|satzung)\b", re.IGNORECASE)
#: Anregungen zu einem Plan; über den Plan selbst entscheidet erst der Satz danach
_ANREGUNG: Final = re.compile(r"\b(?:Anregung|Stellungnahme|Einwendung|Einwand|Bedenken|Äußerung|Hinweis)\w*")
#: „Die Variante A wird nicht weiter verfolgt“ gehört zum Inhalt eines Beschlusses
_VERWORFEN: Final = re.compile(r"\bnicht\s+(?:weiter\s*)?(?:verfolgt|zu verfolgen)\b")
_ANTRAG: Final = re.compile(r"\b(?!(?:Haushalts|Bau)\w*)(?:\w+-)?[Aa]ntr(?:ag|äge|ages|ägen)\b")
_ANTRAG_VON: Final = re.compile(
    r"\b(?:\w+-)?[Aa]ntr(?:ag|äge|ages|ägen)\s+(?:der|des|von)\s+(?:(?:Fraktion(?:en)?|Ratsfraktion|Kreistagsfraktion)\s+)?([\wÄÖÜäöü/]+)"
)
_KEIN_ZEICHEN: Final = re.compile(r"[\W_]+")


@dataclass(frozen=True)
class Entscheid:
    """Art der Entscheidung, bei einer Verweisung mit Ziel („in den Rat“), und ob sie nur empfohlen ist."""

    art: str
    ziel: str = ""
    empfohlen: bool = False
    #: Der entscheidende Satz
    satz: str = ""


def saetze(text: str) -> list[str]:
    gefunden, anfang = [], 0
    for ende in _SATZENDE.finditer(text):
        gefunden.append(text[anfang : ende.end()].strip())
        anfang = ende.end()
    gefunden.append(text[anfang:].strip())
    return [satz for satz in gefunden if re.search(r"[A-Za-zÄÖÜäöü]{3}", satz)]


def _ziel(satz: str) -> str:
    """„in den Rat“, „auf die nächste Ratssitzung“: das letzte genannte Gremium oder die Sitzung, sonst leer."""
    verb = _ZIEL_VERB.search(satz)
    bereich, schluss = (satz[: verb.start()], _ZIEL_ENDE) if verb else (satz, _ZIEL_ENDE_OFFEN)
    bereich = bereich.rpartition(":")[2]  # „empfiehlt dem Rat: Der Punkt wird in den Ausschuss A verwiesen“
    for stelle in reversed(list(_ZIEL.finditer(bereich))):
        ende = schluss.search(bereich, stelle.end())
        ziel = bereich[stelle.start() : ende.start() if ende else None].strip(' .,-–„“"')
        if len(ziel) > 3 * _ZIEL_MAX:
            continue
        # Aus kleingeschriebenen Alttexten nur „in den Ausschuss“, nicht „in den Ausschuss für schule und sport“
        ziel = _ZIEL_KLEIN.sub("", ziel)
        if len(ziel) <= _ZIEL_MAX and re.search(rf"\b{_RUNDE}\b", ziel) and ziel != ziel.lower():
            return ziel
    return ""


def verfahren(satz: str) -> Entscheid | None:
    """Verweisung, Vertagung, Zurückstellung oder Absetzung in einem Satz, sonst ``None``."""
    ziel = _ziel(satz)
    # „Auf die Niederschrift der Sitzung wird verwiesen“ und „100 € werden überwiesen“ sind keine Verweisung
    weiter = _AUF_SITZUNG.match(ziel) if ziel.startswith("auf") else ziel
    if _VERWEISUNG.search(satz) and (weiter or not re.search(r"\b[Aa]uf\b|überw(?:ie|ei)sen", satz)):
        return Entscheid(VERWIESEN, ziel)
    if _VERSCHIEBUNG.search(satz) and (
        _NAECHSTE_SITZUNG.search(satz) or _PUNKT.search(satz) or satz.startswith("wird ")
    ):
        # In ein anderes Gremium geschoben ist verwiesen, auf die nächste Sitzung verschoben vertagt
        gremium = ziel and not ziel.startswith("auf") and not _NAECHSTE_SITZUNG.search(satz) and _GREMIUM.search(ziel)
        return Entscheid(VERWIESEN if gremium else VERTAGT, ziel)
    if _ABSETZUNG.search(satz):
        return Entscheid(ABGESETZT)
    if _VERTAGUNG.search(satz):
        return Entscheid(VERTAGT, ziel)
    if _ZURUECKSTELLUNG.search(satz):
        return Entscheid(ZURUECKGESTELLT)
    return None


def ist_anliegen(titel: str) -> bool:
    """Ist der Punkt selbst ein Antrag, eine Bürgeranregung oder Ähnliches, das abgelehnt werden kann?"""
    if _TITEL_PLAN.search(titel):
        titel = _ANREGUNG.sub("", titel)
    return _TITEL_ANLIEGEN.search(titel) is not None


def _kern(text: str) -> str:
    return _KEIN_ZEICHEN.sub("", text).lower()


def _fremder_antrag(satz: str, titel: str) -> bool:
    """Lehnt der Satz einen Antrag ab, um den es im Punkt nicht geht (Antrag einer Fraktion zu einer Vorlage)?"""
    if not _ANTRAG.search(satz):
        return False
    von = _ANTRAG_VON.search(satz)
    return not ist_anliegen(titel) or (von is not None and _kern(von[1]) not in _kern(titel))


def _aus_satz(satz: str, titel: str | None, nummer: str, *, foermlich: bool) -> Entscheid | None:
    """
    Entscheidung eines Satzes; ``None``, wenn er keine trifft (Begründung, Aussprache, Kenntnisnahme).

    ``foermlich``: Der Satz kann aus der Aussprache stammen; er zählt nur, wenn das Gremium entscheidet.
    """
    vom_gremium = not foermlich or _PASSIV.search(satz) or _GREMIUM_ENTSCHEIDET.search(satz)
    ablehnung = _ABLEHNUNG.search(satz)
    weiter = verfahren(satz)
    if _VERNEINT.search(satz) or (ablehnung and weiter):
        return Entscheid(UNKLAR, satz=satz)
    if weiter is not None:
        if titel and TITEL_TAGESORDNUNG.search(titel):
            return Entscheid(SACHE, satz=satz)
        anderer = _ANDERER_PUNKT.search(satz)
        if anderer and nummer and not f"{nummer}.".startswith(f"{anderer[1]}."):
            return Entscheid(FREMD, satz=satz)
        if not (vom_gremium or _BEANTRAGT.search(satz)):
            return Entscheid(AUSSPRACHE, satz=satz)
        return Entscheid(weiter.art, weiter.ziel, _EMPFOHLEN.search(satz) is not None, satz)
    if ablehnung is not None:
        return Entscheid(
            _art_der_ablehnung(satz, titel) if vom_gremium else AUSSPRACHE,
            empfohlen=_EMPFOHLEN.search(satz, 0, ablehnung.end()) is not None,
            satz=satz,
        )
    return Entscheid(SACHE, satz=satz) if vom_gremium and _ZUSTIMMUNG.search(satz) else None


def _art_der_ablehnung(satz: str, titel: str | None) -> str:
    """Ist mit dem Satz der Punkt abgelehnt, ein fremder Antrag oder nur eine Anregung zum Plan?"""
    eigenes = titel is None or ist_anliegen(titel)
    if _ANREGUNG.search(satz) and not eigenes:
        return SACHE  # Plan oder Satzung: Die Abwägung der Stellungnahmen ist Teil des Beschlusses
    if titel and _fremder_antrag(satz, titel):
        return FREMD
    if eigenes or _ANLIEGEN.search(satz):
        return ABGELEHNT
    return SACHE if _VERWORFEN.search(satz) else FREMD


def entscheid(text: str, titel: str | None = None, nummer: str = "", *, ab_anfang: bool) -> Entscheid | None:
    """
    Entscheidung eines Beschlusstexts oder ``None``, wenn kein Satz eine förmliche Entscheidung nennt.

    ``ab_anfang``: Der Text ist der Beschluss selbst (hinter „Beschluss:“). Sonst geht ihm die Aussprache voraus, und es
    zählt der letzte Satz mit einer Entscheidung; hinter einer Ablehnung oder Verweisung darf dann nur noch ein Auftrag
    an die Verwaltung stehen.
    """
    alle = [satz for satz in saetze(text) if not _AUFTRAG.search(satz)]
    gefunden = [
        e
        for stelle, satz in enumerate(alle)
        if (e := _aus_satz(satz, titel, nummer, foermlich=stelle > 0 or not ab_anfang))
        and not (ab_anfang and e.art == AUSSPRACHE)
    ]
    if not gefunden:
        return None
    letzter = gefunden[-1]
    if not ab_anfang:
        if letzter.art == ABGELEHNT and any(_BESCHLIESST.search(e.satz) for e in gefunden[:-1] if e.art == SACHE):
            return Entscheid(UNKLAR, satz=letzter.satz)  # „Der Ausschuss beschließt A. Der Antrag zu B wird abgelehnt.“
        return letzter if letzter.art == SACHE or letzter.satz == alle[-1] else Entscheid(UNKLAR, satz=letzter.satz)
    if any(e.art == SACHE for e in gefunden):
        gefunden = [e for e in gefunden if e.art != FREMD]
    if len({(e.art, e.ziel) for e in gefunden}) == 1:
        return gefunden[0]
    plan = titel is not None and not ist_anliegen(titel)
    sache = [e for e in gefunden if e.art == SACHE]
    abgewiesen = [e for e in gefunden if e.art == ABGELEHNT]
    if sache and len(sache) + len(abgewiesen) == len(gefunden):
        nur_anregungen = all(_ANREGUNG.search(e.satz) for e in abgewiesen)
        # Abwägung zum Plan, oder nach ihr die Satzung
        if (plan and nur_anregungen) or (gefunden[-1].art == SACHE and (plan or nur_anregungen)):
            return sache[-1]
    return Entscheid(UNKLAR, satz=letzter.satz)
