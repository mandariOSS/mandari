# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Dokument einer Vorlage aus dem Vorlageneditor (Issue #150).

Das Dokument besteht aus Abschnitten der Hausvorlage, jeder mit gesperrter Überschrift::

    <section data-abschnitt="sachverhalt" data-pflicht="true"><h2 data-abschnitt-titel="">Sachverhalt</h2>…</section>

Platzhalter stehen als ``<span data-platzhalter="vorlagennummer">V/0001/2027</span>`` im Text; die Ausgabe setzt
immer den aktuellen Wert ein (``mit_werten``).

Beim Speichern liest der Server die Abschnitte, bereinigt jeden Inhalt über die Positivliste des Editors
(``apps/common/editor_html.py``) und setzt das Dokument in der Reihenfolge der Gliederung neu zusammen. Daraus leitet
er die bisherigen Textfelder als Klartext ab: Beschlussvorschlag (``resolution_text``, liest die Niederschrift, der
Beschlussauszug und OParl), Sachverhalt (``main_text``, mit den weiteren Abschnitten) und die Erläuterung der
finanziellen Auswirkungen. So bleiben Niederschrift, Beschlussauszug, OParl, Insight und Sitzungsmappe unverändert.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html import unescape
from typing import TYPE_CHECKING

from django.utils.crypto import salted_hmac
from django.utils.html import escape

from apps.common.editor_html import sanitize_editor_html

from .hausvorlage_service import (
    BESCHLUSS,
    FINANZEN,
    KENNUNG_RE,
    PLATZHALTER,
    STANDARD_ABSCHNITTE,
    Abschnitt,
    mustertext_html,
)

if TYPE_CHECKING:
    from apps.session.models import SessionPaper

#: Größe eines Dokuments (wie ein Antrag in Work; eingebettete Bilder zählen mit)
MAX_DOKUMENT_ZEICHEN = 5_000_000

_ABSCHNITT_RE = re.compile(
    r"<section\b[^>]*?\bdata-abschnitt\s*=\s*([\"'])([a-z][a-z_]{0,39})\1[^>]*>(.*?)</section\s*>",
    re.IGNORECASE | re.DOTALL,
)
_TITEL_RE = re.compile(r"^\s*<h2\b[^>]*\bdata-abschnitt-titel\b[^>]*>(.*?)</h2\s*>", re.IGNORECASE | re.DOTALL)
_PLATZHALTER_RE = re.compile(r'<span\b([^>]*?)\bdata-platzhalter="([a-z_]{1,40})"([^>]*)>(.*?)</span>', re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_BLOCKENDE_RE = re.compile(r"</(?:p|h[1-6]|li|tr|blockquote|pre|table|ul|ol)\s*>", re.IGNORECASE)
_ZELLENENDE_RE = re.compile(r"</t[dh]\s*>", re.IGNORECASE)
_LISTENPUNKT_RE = re.compile(r"<li\b[^>]*>", re.IGNORECASE)
_SICHTBAR_RE = re.compile(r"<(?:img|table|hr)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Teil:
    """Gelesener Abschnitt: Kennung, Überschrift aus dem Dokument und bereinigter Inhalt (ohne Überschrift)."""

    key: str
    title: str
    html: str


def klartext(html: str) -> str:
    """Klartext aus Editor-HTML: Absätze durch Leerzeilen getrennt, Zeilenumbrüche bleiben, Listen mit Punkt."""
    text = re.sub(r"<br\s*/?>", "\n", html, flags=re.IGNORECASE)
    text = _LISTENPUNKT_RE.sub("• ", text)
    text = _ZELLENENDE_RE.sub("\t", text)
    text = _BLOCKENDE_RE.sub("\n\n", text)
    text = unescape(_TAG_RE.sub("", text)).replace("\xa0", " ")
    zeilen = [zeile.rstrip() for zeile in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(zeilen)).strip()


def stand(paper: SessionPaper) -> str:
    """
    Stand des gespeicherten Texts für den Editor: Das Speichern nennt den Stand, auf dem es aufbaut, und der Server
    lehnt ab, wenn inzwischen jemand anderes gespeichert hat – im Editor oder, solange die Vorlage noch kein Dokument
    hat, im Formular „Angaben“. Prüfwert mit Schlüssel (HMAC), verrät nichts vom Inhalt.
    """
    teile = (paper.content_html, paper.main_text, paper.resolution_text, paper.financial_impact_note)
    roh = "\x00".join(str(teil or "") for teil in teile)
    return salted_hmac("session.vorlage.stand", roh, algorithm="sha256").hexdigest()[:16]


def ist_leer(html: str) -> bool:
    """Ohne Text, Bild, Tabelle oder Linie (ein leerer Absatz zählt als leer)."""
    return not klartext(html) and not _SICHTBAR_RE.search(html)


def lesen(dokument: str) -> list[Teil]:
    """Abschnitte des Dokuments in ihrer Reihenfolge; jeder Inhalt bereinigt, doppelte Kennungen nur einmal."""
    teile: list[Teil] = []
    for treffer in _ABSCHNITT_RE.finditer(dokument or ""):
        key, inhalt = treffer.group(2).lower(), treffer.group(3)
        if not KENNUNG_RE.fullmatch(key) or any(t.key == key for t in teile):
            continue
        titel = ""
        kopf = _TITEL_RE.match(inhalt)
        if kopf is not None:
            titel = klartext(sanitize_editor_html(kopf.group(1)))[:200]
            inhalt = inhalt[kopf.end() :]
        teile.append(Teil(key=key, title=titel, html=sanitize_editor_html(inhalt).strip()))
    return teile


def in_abschnitten(dokument: str) -> bool:
    """
    Besteht das Dokument aus Abschnitten, ohne Inhalt außerhalb? Sonst ginge beim Zusammensetzen Text still verloren
    (der Editor erzeugt nur Abschnitte; über die Schnittstelle kann anderes kommen).
    """
    return bool(lesen(dokument)) and ist_leer(_ABSCHNITT_RE.sub("", dokument or ""))


def hat_abschnitt(dokument: str, key: str) -> bool:
    """Steht ein Abschnitt mit dieser Kennung im Dokument?"""
    return any(teil.key == key for teil in lesen(dokument))


def abschnitt_html(abschnitt: Abschnitt, inhalt: str) -> str:
    pflicht = "true" if abschnitt.required else "false"
    return (
        f'<section data-abschnitt="{abschnitt.key}" data-pflicht="{pflicht}">'
        f'<h2 data-abschnitt-titel="">{escape(abschnitt.title)}</h2>{inhalt or "<p></p>"}</section>'
    )


def zusammensetzen(gliederung: tuple[Abschnitt, ...], teile: list[Teil]) -> str:
    """
    Dokument in der Reihenfolge der Gliederung. Abschnitte, die das Dokument hat, die Gliederung aber (nicht mehr)
    kennt, bleiben mit ihrer Überschrift am Ende stehen: Eine geänderte Vorlagenart verliert so keinen Text.
    """
    nach_key = {teil.key: teil for teil in teile}
    html = [abschnitt_html(a, nach_key[a.key].html if a.key in nach_key else "") for a in gliederung]
    bekannt = {a.key for a in gliederung}
    for teil in teile:
        if teil.key not in bekannt and not ist_leer(teil.html):
            html.append(abschnitt_html(Abschnitt(teil.key, teil.title or teil.key), teil.html))
    return "".join(html)


def normalisieren(dokument: str, gliederung: tuple[Abschnitt, ...]) -> str:
    """Eingabe aus dem Editor (oder über die Schnittstelle) bereinigt und in der Form der Gliederung."""
    return zusammensetzen(gliederung, lesen(dokument))


def ableiten(dokument: str, gliederung: tuple[Abschnitt, ...], werte: dict[str, str] | None = None) -> dict[str, str]:
    """
    Klartextfelder der Vorlage aus dem Dokument: ``resolution_text`` aus dem Beschlussvorschlag,
    ``financial_impact_note`` aus den finanziellen Auswirkungen (nur, wenn die Gliederung den Abschnitt hat) und
    ``main_text`` aus allen übrigen Abschnitten; ab dem zweiten mit seiner Überschrift.

    ``werte``: aktuelle Werte der Platzhalter. Im Dokument steht der Wert vom Zeitpunkt des Schreibens (etwa „Nummer
    folgt“ vor der Vergabe); Niederschrift, Beschlussauszug und OParl lesen die Felder mit dem aktuellen.
    """
    teile = lesen(mit_werten(dokument, werte) if werte is not None else dokument)
    titel = {a.key: a.title for a in gliederung}
    felder: dict[str, str] = {"resolution_text": "", "main_text": ""}
    uebrige: list[str] = []
    for teil in teile:
        text = klartext(teil.html)
        if teil.key == BESCHLUSS:
            felder["resolution_text"] = text
        elif teil.key == FINANZEN:
            felder["financial_impact_note"] = text
        elif text:
            uebrige.append(text if not uebrige else f"{titel.get(teil.key) or teil.title}\n{text}")
    felder["main_text"] = "\n\n".join(uebrige)
    return felder


def text_als_html(text: str) -> str:
    """Klartext (bisherige Textfelder) als Absätze; Zeilenumbrüche bleiben."""
    absaetze = [a for a in re.split(r"\n\s*\n", (text or "").strip()) if a.strip()]
    return "".join(f"<p>{escape(a.strip()).replace(chr(10), '<br>')}</p>" for a in absaetze)


def grundgeruest(paper: SessionPaper, gliederung: tuple[Abschnitt, ...], werte: dict[str, str]) -> str:
    """
    Dokument zum Öffnen im Editor. Mit gespeichertem Dokument dieses in der aktuellen Gliederung; sonst aus den
    bisherigen Textfeldern (Beschlussvorschlag, Sachverhalt in den ersten übrigen Abschnitt, Finanzen) und den
    Mustertexten der Hausvorlage für alles, was noch leer ist.
    """
    if paper.content_html:
        return normalisieren(paper.content_html, gliederung)
    teile: list[Teil] = []
    ziel_text = next((a.key for a in gliederung if a.key not in (BESCHLUSS, FINANZEN)), None)
    alt = {
        BESCHLUSS: paper.resolution_text or "",
        FINANZEN: paper.financial_impact_note or "",
    }
    if ziel_text is not None:
        alt[ziel_text] = paper.main_text or ""
    for abschnitt in gliederung:
        text = alt.get(abschnitt.key, "")
        inhalt = text_als_html(text) if text.strip() else mustertext_html(abschnitt.template_text, werte)
        teile.append(Teil(abschnitt.key, abschnitt.title, inhalt))
    erhalten = [(k, v) for k, v in alt.items() if v.strip() and all(a.key != k for a in gliederung)]
    if ziel_text is None and paper.main_text:
        erhalten.append(("sachverhalt", paper.main_text))
    standard = {a.key: a.title for a in STANDARD_ABSCHNITTE}
    for key, text in erhalten:
        # Text ohne Abschnitt in der Gliederung (etwa Sachverhalt einer Art nur mit Beschlussvorschlag) bleibt erhalten
        teile.append(Teil(key, standard.get(key, key), text_als_html(text)))
    return zusammensetzen(gliederung, teile)


def mit_werten(dokument: str, werte: dict[str, str]) -> str:
    """Platzhalter mit den aktuellen Werten (Ausgabe, Vorschau und Öffnen im Editor)."""

    def ersetzen(treffer: re.Match[str]) -> str:
        key = treffer.group(2)
        if key not in PLATZHALTER:
            return treffer.group(0)
        return f'<span{treffer.group(1)}data-platzhalter="{key}"{treffer.group(3)}>{escape(werte.get(key, ""))}</span>'

    return _PLATZHALTER_RE.sub(ersetzen, dokument)


def pflichtluecken(dokument: str, gliederung: tuple[Abschnitt, ...]) -> list[str]:
    """Überschriften der Pflichtabschnitte, die im Dokument leer sind."""
    nach_key = {teil.key: teil for teil in lesen(dokument)}
    return [a.title for a in gliederung if a.required and ist_leer(nach_key[a.key].html if a.key in nach_key else "")]


def inhalt_ohne_titel(dokument: str) -> list[tuple[str, str]]:
    """(Überschrift, Inhalt) je Abschnitt; leere Abschnitte entfallen (Sitzungsmappe, Vergleich der Fassungen)."""
    return [(teil.title or teil.key, teil.html) for teil in lesen(dokument) if not ist_leer(teil.html)]
