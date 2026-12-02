# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Wissensbasis der Fraktion (Issue #1488, Schritt 4): eigene Quellen für Antwortentwurf, Fragen an die Ratsdaten und die
Recherche der Schreibhilfe.

Eine Organisation gibt Ordner in den Dokumenten ausdrücklich als „Quelle für Entwürfe“ frei
(``DocumentFolder.ki_quelle``, Befehl ``work.folder.set_ki_source``): Wahlprogramm, Pressemitteilungen,
Positionspapiere, eigene Anträge. Das Werkzeug ``eigene_quellen`` sucht dann in Abschnitten dieser Dokumente und
liefert die passenden mit Titel und Seite; sie erscheinen als Fundstelle „Eigene Quelle“, im kopierten oder
eingefügten Text ohne Link.

Was hineinfällt, ist eng gefasst:

* **Nur freigegebene Ordner und ihre Unterordner**, nie der Bereich „Nichtöffentliche Vorgänge“ und nichts darunter,
  auch wenn ein Ordner später dorthin wandert (geprüft bei jedem Aufruf).
* **Nur Dokumente, die die ganze Organisation sehen darf** (Sichtbarkeit „Organisation“), keine privaten oder nur
  geteilten, keine Entwürfe (die sieht nur die Person, die sie schreibt), nichts Gelöschtes, Archiviertes oder
  Zurückgezogenes. Stand ist immer der aktuelle Inhalt: Eine neue Fassung ersetzt die ältere.
* **Nur der Text des Dokuments**, keine Notizen, Positionen, Kommentare oder Anhänge.
* **Nur mit einem zugelassenen KI-Endpunkt** (``zugelassen``): Mit dem Endpunkt der Plattform nur, wenn der Betrieb
  „Eigene Quellen der Organisationen zulassen“ eingeschaltet hat (KI-Einstellungen, Issue #950); eine Organisation mit
  eigenem Schlüssel entscheidet selbst. Ohne Zulassung bleibt es bei öffentlichen Ratsdaten.

Gespeichert wird nichts zusätzlich: Die Suche liest die Dokumente bei jedem Aufruf (entschlüsselt im Speicher), es gibt
keinen Index neben den Dokumenten.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from html import unescape
from typing import TYPE_CHECKING, Any, Final

from django.urls import reverse

from insight_ai.services.chat_tools import STOPWORDS, ToolContext, ToolError

if TYPE_CHECKING:
    from apps.work.motions.models import Motion

#: Name des Werkzeugs und Art der Fundstelle
WERKZEUG: Final = "eigene_quellen"
ART: Final = "eigen"
#: So viele Dokumente liest eine Suche höchstens (die zuletzt geänderten)
MAX_DOKUMENTE: Final = 200
#: Treffer je Aufruf und je Dokument; Länge eines Abschnitts
MAX_TREFFER: Final = 4
MAX_JE_DOKUMENT: Final = 2
ABSCHNITT_ZEICHEN: Final = 900
#: Status, deren Dokumente nie zitiert werden (Entwürfe sieht nur, wer sie schreibt)
AUSGESCHLOSSEN: Final = ("draft", "deleted", "archived", "withdrawn")

BESCHREIBUNG: Final[dict[str, Any]] = {
    "type": "function",
    "function": {
        "name": WERKZEUG,
        "description": (
            "Abschnitte aus Dokumenten, die die Fraktion als Quelle freigegeben hat (etwa Wahlprogramm, "
            "Pressemitteilungen, Positionspapiere, eigene Anträge), passend zu Stichworten, mit Titel und Seite."
        ),
        "parameters": {"type": "object", "properties": {"suchtext": {"type": "string"}}, "required": ["suchtext"]},
    },
}

#: Zusatz im Systemprompt, wenn eigene Quellen abrufbar sind
HINWEIS: Final = (
    "\n\nEIGENE QUELLEN: eigene_quellen durchsucht Dokumente, die die Fraktion als Quelle freigegeben hat. Was daraus "
    "stammt, ist Haltung oder Beschluss der Fraktion: Geben Sie es nur mit dem Link auf die Fundstelle wieder und "
    "kennzeichnen Sie es als solche („Unsere Fraktion hat sich im Wahlprogramm … festgelegt“). Fragt jemand nach der "
    "Haltung der Fraktion und steht dazu nichts in den eigenen Quellen, bleibt der Platzhalter [Position der Fraktion "
    "ergänzen]. Vermischen Sie eigene Quellen nicht mit Beschlüssen des Rates."
)

_BLOCK_ENDE: Final = re.compile(r"</(?:p|h[1-6]|li|blockquote|tr|div)>|<br\s*/?>", re.IGNORECASE)
_MARKE: Final = re.compile(r"<[^>]{1,2000}>")
_SEITENUMBRUCH: Final = re.compile(r"<div[^>]*data-page-break[^>]*>\s*</div>", re.IGNORECASE)
_WORT: Final = re.compile(r"[a-zäöüß0-9]{3,}")


def zugelassen(organization: Any) -> bool:
    """
    Dürfen Inhalte dieser Organisation an ihren KI-Endpunkt? Mit eigenem Schlüssel entscheidet sie selbst (sie hat den
    Anbieter gewählt); mit dem Endpunkt der Plattform nur, wenn der Betrieb eigene Quellen zugelassen hat.
    """
    if organization is None or not getattr(organization, "ai_enabled", False):
        return False
    if organization.get_ai_api_key():
        return True
    from apps.common.models import AISettings

    return bool(AISettings.get_settings().work_eigene_quellen)


def freigegebene_ordner(organization: Any) -> set[uuid.UUID]:
    """
    Kennungen der Ordner, deren Dokumente zitiert werden dürfen: freigegebene Ordner und alle Unterordner, ohne den
    Bereich „Nichtöffentliche Vorgänge“ und alles darunter.
    """
    from apps.work.motions.models import DocumentFolder

    ordner = {
        pk: (parent, frei, geschuetzt)
        for pk, parent, frei, geschuetzt in DocumentFolder.objects.filter(organization=organization).values_list(
            "pk", "parent_id", "ki_quelle", "sworn_in_only"
        )
    }

    def kette(pk: uuid.UUID) -> list[tuple[uuid.UUID | None, bool, bool]]:
        eintraege = []
        gesehen: set[uuid.UUID] = set()
        aktuell: uuid.UUID | None = pk
        while aktuell is not None and aktuell in ordner and aktuell not in gesehen:
            gesehen.add(aktuell)
            eintraege.append(ordner[aktuell])
            aktuell = ordner[aktuell][0]
        return eintraege

    ergebnis = set()
    for pk in ordner:
        oben = kette(pk)
        if any(frei for _p, frei, _g in oben) and not any(geschuetzt for _p, _f, geschuetzt in oben):
            ergebnis.add(pk)
    return ergebnis


def verfuegbar(organization: Any) -> bool:
    """Bietet die Recherche das Werkzeug an? Zugelassen und mindestens ein Ordner freigegeben."""
    return zugelassen(organization) and bool(freigegebene_ordner(organization))


def dokumente(organization: Any) -> list[Motion]:
    """Dokumente, die zitiert werden dürfen (siehe Moduldoku), die zuletzt geänderten zuerst."""
    from apps.work.motions.models import Motion

    ordner = freigegebene_ordner(organization)
    if not ordner:
        return []
    return list(
        Motion.objects.filter(
            organization=organization,
            folder_id__in=ordner,
            visibility="organization",
            deleted_at__isnull=True,
        )
        .exclude(status__in=AUSGESCHLOSSEN)
        .order_by("-updated_at")[:MAX_DOKUMENTE]
    )


@dataclass(frozen=True)
class Abschnitt:
    """Ein Abschnitt eines Dokuments: Seite (ab 1, nach Seitenumbrüchen im Editor) und Text."""

    seite: int
    nummer: int
    text: str


def _klartext(html: str) -> str:
    """Text einer Seite: Blöcke als Zeilen, ohne Marken, Leerraum verdichtet."""
    text = _MARKE.sub(" ", _BLOCK_ENDE.sub("\n", html))
    zeilen = (" ".join(unescape(zeile).split()) for zeile in text.split("\n"))
    return "\n".join(zeile for zeile in zeilen if zeile)


def abschnitte(html: str) -> list[Abschnitt]:
    """Abschnitte von höchstens etwa ``ABSCHNITT_ZEICHEN`` Zeichen je Seite, getrennt an Zeilen."""
    ergebnis: list[Abschnitt] = []
    for seite, inhalt in enumerate(_SEITENUMBRUCH.split(html or ""), start=1):
        puffer: list[str] = []
        laenge = 0
        for zeile in _klartext(inhalt).split("\n"):
            if puffer and laenge + len(zeile) > ABSCHNITT_ZEICHEN:
                ergebnis.append(Abschnitt(seite, len(ergebnis) + 1, "\n".join(puffer)))
                puffer, laenge = [], 0
            puffer.append(zeile[: ABSCHNITT_ZEICHEN * 2])
            laenge += len(zeile)
        if puffer:
            ergebnis.append(Abschnitt(seite, len(ergebnis) + 1, "\n".join(puffer)))
    return ergebnis


def suchwoerter(text: str) -> list[str]:
    """Suchwörter (klein, ohne Füllwörter), auf sechs Zeichen gekürzt (einfache Wortstämme wie im Bürgerportal)."""
    return list(dict.fromkeys(wort[:6] for wort in _WORT.findall(text.lower()) if wort not in STOPWORDS))[:12]


@dataclass(frozen=True)
class Treffer:
    dokument: Motion
    abschnitt: Abschnitt
    punkte: int


def suchen(organization: Any, suchtext: str) -> list[Treffer]:
    """Die passendsten Abschnitte der freigegebenen Dokumente: je Suchwort ein Punkt pro Vorkommen, mehr Wörter zuerst."""
    woerter = suchwoerter(suchtext)
    if not woerter:
        return []
    treffer: list[Treffer] = []
    for dokument in dokumente(organization):
        inhalt = str(dokument.get_content_decrypted() or "")
        kopf = dokument.title.lower()
        bewertet = []
        for abschnitt in abschnitte(inhalt):
            klein = abschnitt.text.lower()
            gefunden = [wort for wort in woerter if wort in klein or wort in kopf]
            if not gefunden:
                continue
            # Mehr verschiedene Suchwörter zählen mehr als viele Vorkommen eines Worts
            punkte = len(gefunden) * 100 + sum(klein.count(wort) for wort in woerter)
            bewertet.append(Treffer(dokument, abschnitt, punkte))
        bewertet.sort(key=lambda t: -t.punkte)
        treffer.extend(bewertet[:MAX_JE_DOKUMENT])
    treffer.sort(key=lambda t: -t.punkte)
    return treffer[:MAX_TREFFER]


def adresse(org_slug: str, dokument: Motion, abschnitt: Abschnitt) -> str:
    """
    Adresse der Fundstelle in Work: der Editor des Dokuments, je Abschnitt eindeutig. ``abschnitt`` steht vor ``seite``,
    damit keine Adresse der Anfang einer anderen ist (``belege.gelieferte_quellen`` sucht sie im Ergebnistext).
    """
    editor = reverse("work:document_editor", kwargs={"org_slug": org_slug, "motion_id": dokument.pk})
    return f"{editor}?abschnitt={abschnitt.nummer}&seite={abschnitt.seite}"


def eigene_quellen(ctx: ToolContext, args: Mapping[str, Any]) -> dict[str, Any]:
    """Werkzeug: passende Abschnitte aus den freigegebenen Dokumenten der Organisation des Kontexts."""
    organisation = getattr(ctx, "organisation", None)
    if organisation is None:
        raise ToolError("Für Ihre Organisation sind keine eigenen Quellen freigegeben.")
    suchtext = str(args.get("suchtext") or args.get("text") or "").strip()[:200]
    if not suchtext:
        raise ToolError("Bitte Stichworte angeben.")
    eintraege = []
    for treffer in suchen(organisation, suchtext):
        link = adresse(str(getattr(ctx, "org_slug", "")), treffer.dokument, treffer.abschnitt)
        titel = f"{treffer.dokument.title}, S. {treffer.abschnitt.seite}"
        ctx.note(link, titel, ART, detail=True)
        eintraege.append(
            {
                "titel": treffer.dokument.title[:200],
                "seite": treffer.abschnitt.seite,
                "stand": treffer.dokument.updated_at.date().strftime("%d.%m.%Y"),
                "text": treffer.abschnitt.text,
                "link": link,
            }
        )
    return {
        "suchtext": suchtext,
        "anzahl": len(eintraege),
        "abschnitte": eintraege,
        **({} if eintraege else {"hinweis": "In den freigegebenen Dokumenten steht dazu nichts."}),
    }
