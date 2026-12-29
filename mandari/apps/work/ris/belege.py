# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Antworten mit Fundstellen aus den öffentlichen Ratsdaten (Issue #1488, Schritt 3).

Eine Darstellung für alles, was Work aus den Ratsdaten schreibt: den Antwortentwurf („Anfrage beantworten“,
``apps.work.ris.anfragen``), „Fragen an die Ratsdaten“ (``apps.work.ris.fragen``) und die Recherche der Schreibhilfe im
Editor. Die Antwort des Modells wird ohne zweiten KI-Aufruf aufbereitet:

* **Fußnoten statt Links.** Jeder Markdown-Link auf einen Eintrag, den das Modell in einem Werkzeugergebnis dieser
  Antwort bekommen hat, wird zu einer nummerierten Fundstelle; das Verzeichnis trägt dieselben Nummern. Ein Link auf
  etwas anderes wird nie zur Fundstelle, auch nicht auf einen Eintrag, den ein Werkzeug vorgemerkt, aber aus einem zu
  langen Ergebnis gekürzt hat (``gelieferte_quellen``).
* **Offene Punkte getrennt.** Wozu die Ratsdaten nichts hergeben, steht hinter der Zeile ``OFFEN:`` und erscheint als
  eigener Abschnitt, nicht als Behauptung im Text.
* **Belegprüfung je Absatz.** Zahlen und Daten müssen im Material stehen, das das Modell gesehen hat (Ergebnisse der
  Werkzeuge, ``ToolContext.ergebnisse``), oder in der Anfrage bzw. Frage selbst; geprüft wird mit den Regeln der
  Zusammenfassungen (``insight_ai.services.zusammenfassung_pruefung``, Issue #1271), dazu einstellige Zahlen mit
  Einheit („7 Euro“). Ein Absatz mit Zahlen oder Daten ohne Fundstelle wird ebenfalls markiert. Markiert heißt: Der
  Absatz bleibt stehen, der Grund steht darunter, der Mensch entscheidet. Die Zeile „Belegprüfung“ über der Antwort
  zählt belegte, zu prüfende und Absätze ohne Fundstelle.
* **Was die Prüfung nicht leistet.** Sie arbeitet je Absatz, nicht je Satz: Eine Aussage ohne Zahl und Datum in einem
  Absatz mit Fundstelle fällt nicht auf. Die Oberfläche verspricht deshalb keine belegte Einzelaussage; maßgeblich
  sind die Fundstellen.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.html import escape
from django.utils.safestring import SafeString, mark_safe

from insight_ai.services import chat_tools
from insight_ai.services.chat_tools import UUID_RE, Source, ToolContext
from insight_ai.services.zusammenfassung_pruefung import Quelle, fremde_zahl, fremdes_datum

from . import wissensbasis

logger = logging.getLogger(__name__)

#: Seiten der Werkzeuge → Adressname in Work und Name der Kennung
WORK_SEITEN: Final = {
    "paper_detail": ("work:ris_paper_detail", "paper_id"),
    "meeting_detail": ("work:ris_meeting_detail", "meeting_id"),
    "organization_detail": ("work:ris_organization_detail", "org_id"),
    "person_detail": ("work:ris_person_detail", "person_id"),
}

MAX_OFFEN: Final = 8
MAX_WEITERE: Final = 5

FREMDE_FUNDSTELLE: Final = (
    "Ein Verweis führte nicht zu den abgerufenen Ratsdaten und wurde entfernt. Bitte prüfen Sie die Aussage."
)
OHNE_FUNDSTELLE: Final = "Dieser Absatz nennt Zahlen oder Daten ohne Fundstelle."
PRUEFUNG_GESCHEITERT: Final = "Dieser Absatz konnte nicht automatisch geprüft werden."

#: Art einer Fundstelle für das Verzeichnis (``Source.type`` aus den Werkzeugen)
QUELLENARTEN: Final = {
    "paper": "Vorgang",
    "meeting": "Sitzung",
    "organization": "Gremium",
    "person": "Person",
    wissensbasis.ART: "Eigene Quelle",
}

#: Regeln für Fundstellen und offene Punkte in den Prompts von Frage und Schreibhilfe (der Antwortentwurf hat eigene)
BELEG_REGELN: Final = (
    "- Jede Tatsachenaussage (Beschluss, Datum, Betrag, Zuständigkeit, Stand, Termin) trägt im selben Satz den Link "
    "auf ihre Fundstelle aus den Werkzeugergebnissen als Markdown-Link, z. B. [Rat am 07.10.2026]({beispiel}). "
    "Erfinden Sie keine Links.\n"
    "- Schreiben Sie nur, was in den Werkzeugergebnissen steht. Keine Zahlen, Daten, Namen oder Rechtsgrundlagen aus "
    "dem Gedächtnis, keine eigenen Berechnungen.\n"
    "- Zum Schluss die Zeile „OFFEN:“ und darunter als Liste jeder Teil der Frage, zu dem die Ratsdaten nichts "
    "liefern, je ein Satz. Gibt es keinen, schreiben Sie „OFFEN: nichts“. Offene Punkte gehören nicht in die Antwort "
    "davor.\n"
)


@dataclass
class WorkToolContext(ToolContext):
    """Werkzeugkontext mit Links auf die RIS-Seiten der Organisation in Work statt ins Bürgerportal."""

    org_slug: str = ""

    def link(self, name: str, pk: object) -> str:
        seite = WORK_SEITEN.get(name)
        if seite is None:
            return super().link(name, pk)
        adresse, kennung = seite
        return reverse(adresse, kwargs={"org_slug": self.org_slug, kennung: pk})


#: Zusatz im Systemprompt, wenn die Vorgänge der eigenen Fraktion abrufbar sind (Issue #1488, Schritt 4)
FRAKTION_HINWEIS: Final = (
    "\n\nEIGENE FRAKTION: vorgaenge_der_fraktion liefert öffentliche Anträge und Anfragen der Fraktion, für die Sie "
    "schreiben, aus dem Ratsinformationssystem. Nutzen Sie es, wenn nach früheren Initiativen der Fraktion gefragt "
    "ist oder sie zum Thema passen. Eine Haltung der Fraktion leiten Sie daraus nicht ab."
)


def fraktionen_der_organisation(organization: Any) -> tuple[uuid.UUID, ...]:
    """
    Gremien des RIS, die die Organisation vertritt (``Organization.oparl_organizations``, gepflegt im Admin oder über
    die Bereitstellung): Als antragstellende Fraktion (Issue #1138) sind das die Vorgänge „unserer Fraktion“.
    """
    if organization is None or getattr(organization, "pk", None) is None:
        return ()
    return tuple(organization.oparl_organizations.values_list("pk", flat=True))


@dataclass
class BelegToolContext(WorkToolContext):
    """
    Werkzeugkontext mit Links auf die Seiten in Work und, je Link, der öffentlichen Seite im Bürgerportal: Die
    Fraktion prüft in Work, in kopiertem oder eingefügtem Text stehen Adressen, die alle öffnen können.

    Mit ``fraktionen`` (Kennungen der eigenen Fraktion im RIS) bietet er zusätzlich das Werkzeug
    ``vorgaenge_der_fraktion`` an: öffentliche Anträge und Anfragen der eigenen Fraktion, keine internen Inhalte.
    Mit ``eigene_quellen`` (nur wenn ``wissensbasis.verfuegbar``) dazu ``eigene_quellen``: Abschnitte aus Ordnern, die
    ``organisation`` ausdrücklich als Quelle für Entwürfe freigegeben hat und die ``mitgliedschaft`` sieht (Schritt 4).
    """

    site_url: str = ""
    oeffentlich: dict[str, str] = field(default_factory=dict)
    fraktionen: tuple[uuid.UUID, ...] = ()
    organisation: Any = None
    #: fragende Person: Die Wissensbasis zeigt nur Dokumente, die sie selbst öffnen darf
    mitgliedschaft: Any = None
    eigene_quellen: bool = False
    #: gelesene eigene Quellen dieser Anfrage (``wissensbasis.bestand``), beim ersten Aufruf gefüllt
    wissen: Any = None

    def werkzeuge(self) -> list[dict[str, Any]]:
        werkzeuge = list(chat_tools.werkzeuge(self.bodies))
        if self.fraktionen:
            werkzeuge.append(chat_tools.ZUSATZWERKZEUGE[chat_tools.FRAKTIONSVORGAENGE])
        if self._wissensbasis():
            werkzeuge.append(wissensbasis.BESCHREIBUNG)
        return werkzeuge

    def zusatzwerkzeug(self, name: str) -> Callable[[ToolContext, Mapping[str, Any]], dict[str, Any]] | None:
        if name == chat_tools.FRAKTIONSVORGAENGE and self.fraktionen:
            return chat_tools.vorgaenge_der_fraktion
        if name == wissensbasis.WERKZEUG and self._wissensbasis():
            return wissensbasis.eigene_quellen
        return None

    def prompt_zusatz(self) -> str:
        """Ergänzung des Systemprompts für die Werkzeuge, die nur dieser Kontext anbietet."""
        zusatz = FRAKTION_HINWEIS if self.fraktionen else ""
        if self._wissensbasis():
            zusatz += wissensbasis.HINWEIS
        return zusatz

    def _wissensbasis(self) -> bool:
        return self.eigene_quellen and self.organisation is not None and self.mitgliedschaft is not None

    def link(self, name: str, pk: object) -> str:
        ziel = super().link(name, pk)
        if self.site_url and name in WORK_SEITEN and ziel not in self.oeffentlich:
            with contextlib.suppress(NoReverseMatch):
                self.oeffentlich[ziel] = f"{self.site_url}{reverse(f'insight_core:insight:{name}', args=[pk])}"
        return ziel


@dataclass(frozen=True)
class Fundstelle:
    """Eintrag des Quellenverzeichnisses; ``nummer`` ist dieselbe wie an den Fußnoten im Text."""

    nummer: int
    titel: str
    art: str
    #: Seite in Work (zum Prüfen)
    url: str
    #: Seite im Bürgerportal (für kopierten oder eingefügten Text), leer ohne ``SITE_URL`` und bei eigenen Quellen
    oeffentlich: str = ""
    #: Aus den eigenen Quellen der Fraktion (``wissensbasis``), nicht aus den Ratsdaten
    eigen: bool = False

    @property
    def verzeichnis_titel(self) -> str:
        """Titel im kopierten Verzeichnis; eigene Quellen sind dort als solche erkennbar (ohne Link)."""
        return f"{self.titel} (eigene Quelle)" if self.eigen else self.titel


@dataclass(frozen=True)
class Absatz:
    """Ein Absatz der Antwort: als HTML mit Fußnoten, als Text ohne und mit Fußnoten, dazu die Gründe zum Prüfen."""

    html: SafeString
    text: str
    text_belegt: str
    liste: bool = False
    hinweise: tuple[str, ...] = ()
    #: Zahl der Fußnoten im Absatz
    belege: int = 0
    #: Zwischenüberschrift des Modells (nur in Antworten auf Fragen)
    ueberschrift: bool = False

    @property
    def stand(self) -> str:
        """
        Ergebnis der Belegprüfung für diesen Absatz: ``belegt``, ``pruefen``, ``ohne`` (ohne Fundstelle) oder
        ``ueberschrift`` (zählt nicht mit, solange sie keinen Befund hat).
        """
        if self.hinweise:
            return "pruefen"
        if self.belege:
            return "belegt"
        return "ueberschrift" if self.ueberschrift else "ohne"


@dataclass(frozen=True)
class Block:
    """Aufeinanderfolgende Absätze gleicher Art für die Darstellung: Fließtext oder eine Liste."""

    liste: bool
    absaetze: tuple[Absatz, ...]


@dataclass
class Belegt:
    """Aufbereitete Antwort: Absätze mit Fußnoten, Fundstellen, weitere abgerufene Einträge und offene Punkte."""

    absaetze: list[Absatz] = field(default_factory=list)
    fundstellen: list[Fundstelle] = field(default_factory=list)
    #: abgerufen, aber im Text nicht als Fundstelle genannt (ohne Nummer)
    weitere: list[Fundstelle] = field(default_factory=list)
    offen: list[str] = field(default_factory=list)

    def _zahl(self, stand: str) -> int:
        return sum(1 for absatz in self.absaetze if absatz.stand == stand)

    @property
    def zu_pruefen(self) -> int:
        """Zahl der Absätze, die der Mensch ansehen muss."""
        return self._zahl("pruefen")

    @property
    def geprueft(self) -> bool:
        """Alle Absätze ohne Befund und mindestens eine Fundstelle."""
        return bool(self.fundstellen) and not self.zu_pruefen

    @property
    def belegpruefung(self) -> list[tuple[str, bool]]:
        """
        Teile der Zeile „Belegprüfung“ als (Text, hervorheben): belegte Absätze, zu prüfende, Absätze ohne
        Fundstelle und die Zahl der Fundstellen. Hervorgehoben ist, was der Mensch ansehen muss.
        """
        teile: list[tuple[str, bool]] = []
        if belegt := self._zahl("belegt"):
            teile.append((f"{belegt} belegt", False))
        if self.zu_pruefen:
            teile.append((f"{self.zu_pruefen} bitte prüfen", True))
        if ohne := self._zahl("ohne"):
            teile.append((f"{ohne} ohne Fundstelle", False))
        zahl = len(self.fundstellen)
        if not zahl:
            teile.append(("keine Fundstelle", True))
        else:
            teile.append(("1 Fundstelle" if zahl == 1 else f"{zahl} Fundstellen", False))
        return teile

    @property
    def belegpruefung_text(self) -> str:
        """Die Zeile „Belegprüfung“ als Text (für Bildschirmleser und JSON)."""
        return "Belegprüfung: " + " · ".join(text for text, _hervorheben in self.belegpruefung)

    @property
    def bloecke(self) -> list[Block]:
        """Absätze in Blöcken: aufeinanderfolgende Listenpunkte bilden eine Liste."""
        bloecke: list[Block] = []
        for absatz in self.absaetze:
            if bloecke and bloecke[-1].liste and absatz.liste:
                bloecke[-1] = Block(liste=True, absaetze=(*bloecke[-1].absaetze, absatz))
            else:
                bloecke.append(Block(liste=absatz.liste, absaetze=(absatz,)))
        return bloecke

    def text_belegt(self) -> str:
        """Absätze als Text mit Fußnoten ``[1]``, Listenpunkte mit Gedankenstrich."""
        zeilen: list[str] = []
        for block in self.bloecke:
            if block.liste:
                zeilen.extend(f"– {absatz.text_belegt}" for absatz in block.absaetze)
                zeilen.append("")
            else:
                for absatz in block.absaetze:
                    zeilen.extend([absatz.text_belegt, ""])
        return "\n".join(zeilen).strip()

    def quellenverzeichnis(self) -> list[str]:
        """Zeilen „Quellen“ mit denselben Nummern; Adressen führen auf die öffentlichen Seiten."""
        if not self.fundstellen:
            return []
        zeilen = ["Quellen"]
        for fundstelle in self.fundstellen:
            zeilen.append(f"[{fundstelle.nummer}] {fundstelle.verzeichnis_titel}")
            if fundstelle.oeffentlich:
                zeilen.append(f"    {fundstelle.oeffentlich}")
        return zeilen

    def vorschlagstext(self, max_zeichen: int) -> str:
        """
        Antwort in einem Absatz für einen Änderungsvorschlag der KI am Rand (ein Vorschlag gilt innerhalb eines
        Absatzes): Absätze und Listenpunkte mit Fußnoten hintereinander, dahinter „Quellen:“ mit denselben Nummern und
        den Adressen der öffentlichen Seiten. Leer, wenn das länger als ``max_zeichen`` wird.
        """
        teile = [absatz.text_belegt for absatz in self.absaetze]
        if self.fundstellen:
            quellen = "; ".join(
                f"[{f.nummer}] {f.titel}" + (f", {f.oeffentlich}" if f.oeffentlich else "") for f in self.fundstellen
            )
            teile.append(f"Quellen: {quellen}")
        text = " ".join(" ".join(teile).split())
        return text if len(text) <= max_zeichen else ""

    def kopiertext(self) -> str:
        """Absätze mit Fußnoten und darunter das Quellenverzeichnis (zum Kopieren)."""
        teile = [self.text_belegt(), "\n".join(self.quellenverzeichnis())]
        return "\n\n".join(teil for teil in teile if teil)

    def editor_html(self) -> str:
        """
        Antwort im Format des Editors zum Einfügen: Absätze und Listen mit Fußnoten als ``[1]``, darunter „Quellen“ mit
        den Adressen der öffentlichen Seiten (ausgeschrieben, weil der Export als Word Linkziele nicht mitnimmt).
        """
        from apps.work.sanitize import sanitize_editor_html

        def absatz_html(absatz: Absatz) -> str:
            # Platzhalter („[Position der Fraktion ergänzen]“) hervorgehoben wie im übernommenen Antwortentwurf
            return _PLATZHALTER_TEXT.sub(r"<mark>[\1]</mark>", escape(absatz.text_belegt)).replace("\n", "<br>")

        teile: list[str] = []
        for block in self.bloecke:
            if block.liste:
                punkte = "".join(f"<li><p>{absatz_html(absatz)}</p></li>" for absatz in block.absaetze)
                teile.append(f"<ul>{punkte}</ul>")
            else:
                teile.extend(f"<p>{absatz_html(absatz)}</p>" for absatz in block.absaetze)
        if self.fundstellen:
            teile.append("<p><strong>Quellen</strong></p>")
            for fundstelle in self.fundstellen:
                eintrag = f"[{fundstelle.nummer}] {escape(fundstelle.verzeichnis_titel)}"
                if fundstelle.oeffentlich:
                    ziel = escape(fundstelle.oeffentlich)
                    eintrag += f'<br><a href="{ziel}" target="_blank" rel="noopener noreferrer">{ziel}</a>'
                teile.append(f"<p>{eintrag}</p>")
        return sanitize_editor_html("".join(teile))


# --- Antwort des Modells aufbereiten -------------------------------------------------------------------

LINK: Final = re.compile(r"\[([^\]\n]{1,300})\]\(\s*([^)\s]{1,500})\s*\)")
FETT: Final = re.compile(r"\*\*([^*\n]{1,300})\*\*")
_MONATE: Final = "Januar|Februar|März|April|Mai|Juni|Juli|August|September|Oktober|November|Dezember"
#: Aufzählungszeichen oder Nummer am Zeilenanfang; „12. März …“ ist ein Datum und keine Nummer
LISTE: Final = re.compile(rf"^\s*(?:[-*•–]|\d{{1,2}}[.)](?!\s+(?:{_MONATE})\b))\s+(.*)$")
_UEBERSCHRIFT: Final = re.compile(r"^\s*#{1,6}\s+(.*)$")
_BETREFF: Final = re.compile(r"^\s*(?:#{1,6}\s*)?\**\s*BETREFF\s*\**\s*:\s*\**\s*(.*?)\s*\**\s*$")
#: Trennzeile vor den offenen Punkten: genau das Wort in Großbuchstaben, mit Doppelpunkt oder allein auf der Zeile
_OFFEN: Final = re.compile(r"^\s*(?:#{1,6}\s*)?\**\s*OFFEN\s*\**\s*(?::\s*\**\s*(.*))?$")
_NICHTS: Final = re.compile(r"^(?:nichts|keine?|keine offenen punkte|entfällt|[-–—.]*)\.?$", re.IGNORECASE)
#: Platzhalter, die der Mensch füllt: „[Position der Fraktion ergänzen]“ (kein Link, also ohne Klammer dahinter)
_PLATZHALTER: Final = re.compile(r"\[([^\[\]\n]{3,120})\](?!\()")
#: Dieselben Platzhalter im Text mit Fußnoten; „[12]“ ist eine Fußnote und kein Platzhalter
_PLATZHALTER_TEXT: Final = re.compile(r"\[(?!\d+\])([^\[\]\n]{3,120})\]")
_HOST: Final = re.compile(r"^https?://[^/\s]+")
_SATZZEICHEN: Final = ".,;:!?"
#: Einstellige Zahl, die für sich steht (kein Teil von „7,5“, „7.000“, „07.10.“, „V/7“, „V-7“ oder „3-5“), mit
#: Einheit dahinter; ein Minuszeichen davor gehört als Vorzeichen dazu („-8 Euro“)
_EINSTELLIG: Final = re.compile(
    r"(?<![\w.,:/−-])([-−]?\d)(?![\d.,:]*\d)\s*"
    r"(?:€|%|(?:Euro|EUR|Cent|Prozent|Jahr(?:e|en|es)?|Monat(?:e|en|s)?|Wochen?|Tag(?:e|en|es)?|Stunden?|Minuten?|Uhr"
    r"|Metern?|Kilometern?|Quadratmetern?|Hektar|km|qm|ha)\b)"
)


def _auszeichnen(maskiert: str) -> str:
    """Fettdruck und Platzhalter in bereits maskiertem Text."""
    text = FETT.sub(r"<strong>\1</strong>", maskiert)
    return _PLATZHALTER.sub(r"<mark>[\1]</mark>", text)


def schlicht(text: str) -> str:
    """Text ohne Markdown-Fettdruck (für Kopierfassung und Prüfung)."""
    return FETT.sub(r"\1", text)


def _ohne_sternchen(text: str) -> str:
    """Übrig gebliebene Markdown-Sternchen entfernen, Leerraum an den Zeilen kürzen."""
    return "\n".join(" ".join(zeile.replace("**", "").split()) for zeile in text.strip().split("\n"))


def gelieferte_quellen(ctx: ToolContext) -> dict[str, Source]:
    """
    Einträge, deren Adresse in einem Werkzeugergebnis steht, das das Modell bekommen hat.

    ``ctx.sources`` allein reicht nicht: Die Werkzeuge merken jeden Eintrag vor, bevor ein zu langes Ergebnis gekürzt
    wird (``chat_tools.dump``, etwa die Gremienliste). Ein vorgemerkter, aber weggekürzter Eintrag ist keine
    Fundstelle; das Modell hat ihn nie gesehen. Keine Adresse ist der Anfang einer anderen: Die der Ratsdaten enden auf
    die Kennung und einen Schrägstrich, die der eigenen Quellen nennen Abschnitt und dessen eine Seite
    (``wissensbasis.adresse``).
    """
    return {url: eintrag for url, eintrag in ctx.sources.items() if any(url in roh for roh in ctx.ergebnisse)}


def _quelle(ziel: str, quellen: dict[str, Source]) -> str | None:
    """Adresse des Links, wie sie die Werkzeuge geliefert haben, oder ``None``, wenn sie nicht darunter ist."""
    pfad = _HOST.sub("", ziel.strip())
    for kandidat in (pfad, pfad.rstrip("/") + "/", pfad.rstrip("/")):
        if kandidat in quellen:
            return kandidat
    return None


def _texte(daten: Any) -> Iterator[str]:
    """Alle Texte und Zahlen eines Werkzeugergebnisses (JSON), ohne Feldnamen."""
    if isinstance(daten, dict):
        for wert in daten.values():
            yield from _texte(wert)
    elif isinstance(daten, list):
        for wert in daten:
            yield from _texte(wert)
    elif isinstance(daten, str):
        yield daten
    elif isinstance(daten, int | float) and not isinstance(daten, bool):
        yield str(daten)


def material(ergebnisse: list[str], anfrage: str, now: datetime) -> Quelle:
    """
    Material für die Prüfung: was das Modell gesehen hat (Ergebnisse der Werkzeuge als Text, ohne Kennungen in den
    Links), dazu die Anfrage bzw. Frage und die Daten, die der Systemprompt nennt (heute, Montag und Sonntag dieser
    Woche, ``build_chat_system_prompt``). Was dort steht, darf die Antwort nennen.
    """
    lokal = timezone.localtime(now) if timezone.is_aware(now) else now
    heute = lokal.date()
    wochenbeginn = heute - timedelta(days=heute.weekday())
    tage = (heute, wochenbeginn, wochenbeginn + timedelta(days=6))
    teile = [anfrage, *(tag.strftime("%d.%m.%Y") for tag in tage)]
    for roh in ergebnisse:
        try:
            teile.extend(_texte(json.loads(roh)))
        except ValueError:
            teile.append(roh)
    return Quelle(text=UUID_RE.sub(" ", "\n".join(teile)))


_LEER: Final = Quelle(text="")


def einstellige_angaben(text: str) -> list[tuple[str, Decimal]]:
    """
    Einstellige Zahlen mit Währung, Prozent, Zeit- oder Maßeinheit („7 Euro“, „5 %“, „3 Jahre“) als (Text, Wert).

    Die Regeln der Zusammenfassungen lassen einstellige Zahlen aus, weil sie dort meist für Zahlwörter stehen. Mit
    Einheit ist auch eine einstellige Zahl eine Angabe, die im Material stehen und eine Fundstelle tragen muss. Der
    Wert ist der Betrag ohne Vorzeichen: So führt ihn auch das Material (``Quelle.werte``).
    """
    return [
        (treffer.group(0), abs(Decimal(treffer.group(1).replace("−", "-"))))
        for treffer in _EINSTELLIG.finditer(text or "")
    ]


def gepruefter_betreff(betreff: str, quelle: Quelle) -> str:
    """
    Betreff nur, wenn seine Zahlen und Daten im Material stehen, sonst leer (die Seite zeigt dann „Antwortentwurf“).

    Der Betreff steht über dem Entwurf, gehört aber nicht zum Brief; ein Betreff mit einer fremden Angabe erscheint
    deshalb gar nicht, statt den Entwurf als zu prüfen zu markieren.
    """
    try:
        fremd = (
            fremdes_datum(betreff, quelle)
            or fremde_zahl(betreff, quelle)
            or any(not quelle.hat_wert(wert) for _roh, wert in einstellige_angaben(betreff))
        )
    except Exception:
        logger.exception("Prüfung des Betreffs eines Antwortentwurfs gescheitert")
        return ""
    return "" if fremd else betreff


def _hinweise(text: str, *, belegt: bool, fremd: int, quelle: Quelle, ueberschrift: bool = False) -> tuple[str, ...]:
    """
    Gründe, aus denen ein Absatz geprüft werden muss (leer: kein Befund). Eine Zwischenüberschrift („Sitzungen am
    02.12.2026“) braucht keine eigene Fundstelle; fremde Angaben markieren aber auch sie.
    """
    hinweise: list[str] = []
    if fremd:
        hinweise.append(FREMDE_FUNDSTELLE)
    try:
        datum = fremdes_datum(text, quelle)
        einstellig = einstellige_angaben(text)
        zahl = fremde_zahl(text, quelle) or next((roh for roh, wert in einstellig if not quelle.hat_wert(wert)), None)
        # Gegen eine leere Quelle ist jede Angabe fremd: So zeigt sich, ob der Absatz überhaupt Zahlen oder Daten nennt
        hat_angabe = bool(datum or zahl or einstellig or fremdes_datum(text, _LEER) or fremde_zahl(text, _LEER))
    except Exception:
        logger.exception("Belegprüfung eines Absatzes gescheitert")
        return (*hinweise, PRUEFUNG_GESCHEITERT)
    if datum:
        hinweise.append(f"Das Datum {datum} steht nicht in den abgerufenen Ratsdaten.")
    if zahl:
        hinweise.append(f"Die Angabe {zahl} steht nicht in den abgerufenen Ratsdaten.")
    if hat_angabe and not belegt and not (datum or zahl) and not ueberschrift:
        hinweise.append(OHNE_FUNDSTELLE)
    return tuple(hinweise)


def _fussnote(nummer: int, titel: str, url: str, *, eigen: bool = False) -> str:
    art = "Eigene Quelle" if eigen else "Fundstelle"
    hinweis = escape(f"{art} {nummer}: {titel} (öffnet in neuem Fenster)")
    klasse = ' class="wf-beleg-eigen"' if eigen else ""
    return (
        f'<sup{klasse}><a href="{escape(url)}" target="_blank" rel="noopener noreferrer" title="{escape(titel)}" '
        f'aria-label="{hinweis}">{nummer}</a></sup>'
    )


def _absatz(
    zeile: str,
    *,
    liste: bool,
    quellen: dict[str, Source],
    nummern: dict[str, int],
    quelle: Quelle,
    ueberschrift: bool = False,
) -> Absatz:
    """Eine Zeile des Modells als Absatz: Links auf gelieferte Einträge werden Fußnoten, alle anderen bloßer Text."""
    html: list[str] = []
    text: list[str] = []
    belegt: list[str] = []
    rest = 0
    fremd = 0
    fundstellen = 0
    for treffer in LINK.finditer(zeile):
        davor = zeile[rest : treffer.start()]
        html.append(_auszeichnen(escape(davor)))
        text.append(schlicht(davor))
        belegt.append(schlicht(davor))
        label = treffer.group(1)
        ziel = _quelle(treffer.group(2), quellen)
        html.append(_auszeichnen(escape(label)))
        text.append(schlicht(label))
        belegt.append(schlicht(label))
        rest = treffer.end()
        if ziel is None:
            fremd += 1
            continue
        nummer = nummern.setdefault(ziel, len(nummern) + 1)
        fundstellen += 1
        belegt.append(f" [{nummer}]")
        # Im Blatt steht die Fußnote hinter dem Satzzeichen („… beschlossen.¹“), im reinen Text davor („… [1].“)
        zeichen = zeile[rest : rest + 1]
        if zeichen and zeichen in _SATZZEICHEN:
            html.append(escape(zeichen))
            text.append(zeichen)
            belegt.append(zeichen)
            rest += 1
        html.append(_fussnote(nummer, quellen[ziel]["title"], ziel, eigen=quellen[ziel]["type"] == wissensbasis.ART))
    schluss = zeile[rest:]
    html.append(_auszeichnen(escape(schluss)))
    text.append(schlicht(schluss))
    belegt.append(schlicht(schluss))
    # Fettdruck über einen Link hinweg („**Der [Rat](…) tagt**“) bleibt sonst als Sternchen stehen
    klartext = _ohne_sternchen("".join(text))
    return Absatz(
        # Alles maskiert; HTML ist nur die eigene Auszeichnung (Fett, Platzhalter, Fußnoten auf geprüfte Adressen,
        # Zeilenumbrüche innerhalb eines Absatzes)
        html=mark_safe(_ohne_sternchen("".join(html)).replace("\n", "<br>")),
        text=klartext,
        text_belegt=_ohne_sternchen("".join(belegt)),
        liste=liste,
        hinweise=_hinweise(
            klartext.replace("\n", " "), belegt=bool(fundstellen), fremd=fremd, quelle=quelle, ueberschrift=ueberschrift
        ),
        belege=fundstellen,
        ueberschrift=ueberschrift,
    )


def _offene_punkte(zeilen: list[str]) -> list[str]:
    """Offene Punkte hinter der Trennzeile: je Zeile einer, ohne Aufzählungszeichen und ohne Links."""
    punkte: list[str] = []
    for zeile in zeilen:
        eintrag = LISTE.match(zeile)
        text = schlicht(LINK.sub(r"\1", eintrag.group(1) if eintrag else zeile)).strip()
        if text and not _NICHTS.match(text):
            punkte.append(text[:300])
    return punkte[:MAX_OFFEN]


def aufbereiten(ziel: Belegt, antwort: str, ctx: BelegToolContext, *, anfrage: str, now: datetime) -> str:
    """
    Antwort des Modells in Absätze mit Fußnoten, Quellenverzeichnis und offene Punkte zerlegen (in ``ziel``).

    ``anfrage`` ist der Text, den die Person eingegeben hat: Seine Zahlen und Daten darf die Antwort nennen. Gibt
    einen Betreff zurück, wenn die Antwort vor dem ersten Absatz eine Zeile ``BETREFF:`` hat (geprüft wie in
    ``gepruefter_betreff``), sonst einen leeren Text.
    """
    zeilen = str(antwort or "").replace("\r\n", "\n").split("\n")
    offen_ab = next((i for i, zeile in enumerate(zeilen) if _OFFEN.match(zeile)), None)
    offen: list[str] = []
    if offen_ab is not None:
        trennzeile = _OFFEN.match(zeilen[offen_ab])
        offen = [(trennzeile.group(1) if trennzeile else "") or "", *zeilen[offen_ab + 1 :]]
        zeilen = zeilen[:offen_ab]
    quelle = material(ctx.ergebnisse, anfrage, now)
    quellen = gelieferte_quellen(ctx)
    nummern: dict[str, int] = {}
    absatz: list[str] = []
    betreff = ""
    betreff_gelesen = False

    def als_absatz(text: str, *, liste: bool = False, ueberschrift: bool = False) -> None:
        ziel.absaetze.append(
            _absatz(text, liste=liste, quellen=quellen, nummern=nummern, quelle=quelle, ueberschrift=ueberschrift)
        )

    def absatz_schliessen() -> None:
        if absatz:
            als_absatz("\n".join(absatz))
            absatz.clear()

    for zeile in zeilen:
        if not zeile.strip():
            absatz_schliessen()
            continue
        kopf = _BETREFF.match(zeile)
        if kopf and not betreff_gelesen and not ziel.absaetze and not absatz:
            betreff_gelesen = True
            betreff = gepruefter_betreff(schlicht(LINK.sub(r"\1", kopf.group(1)))[:200], quelle)
            continue
        eintrag = LISTE.match(zeile)
        ueberschrift = _UEBERSCHRIFT.match(zeile)
        if eintrag:
            absatz_schliessen()
            als_absatz(eintrag.group(1), liste=True)
        elif ueberschrift:
            absatz_schliessen()
            als_absatz(ueberschrift.group(1), ueberschrift=True)
        else:
            absatz.append(zeile.strip())
    absatz_schliessen()

    def fundstelle(url: str, nummer: int) -> Fundstelle:
        eintrag = quellen[url]
        return Fundstelle(
            nummer=nummer,
            titel=eintrag["title"],
            art=QUELLENARTEN.get(eintrag["type"], "Eintrag"),
            url=url,
            oeffentlich=ctx.oeffentlich.get(url, ""),
            eigen=eintrag["type"] == wissensbasis.ART,
        )

    ziel.fundstellen = [fundstelle(url, nummer) for url, nummer in nummern.items()]
    ziel.weitere = [fundstelle(url, 0) for url in ctx.detail_urls if url in quellen and url not in nummern][
        :MAX_WEITERE
    ]
    ziel.offen = _offene_punkte(offen)
    return betreff
